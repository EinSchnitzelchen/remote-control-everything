"""Roborock vacuums via python-roborock: local V1 protocol first, cloud MQTT as fallback.

`rce login roborock` logs into the Roborock account once (e-mail code or password), fetches the
home data and keeps only what local control needs: the user token (`user_data`, for the MQTT
fallback) plus duid / name / local_key / model per robot. The password is never stored.
"""
from __future__ import annotations

import asyncio
import logging

from .base import Action, Arg, BaseAdapter, Result

TIMEOUT = 12
FAN_SPEEDS = {"quiet": 101, "silent": 101, "balanced": 102, "standard": 102, "turbo": 103, "max": 104,
              "gentle": 105, "auto": 106, "custom": 106, "max_plus": 108, "max+": 108}
_LOGGER = logging.getLogger(__name__)


class Adapter(BaseAdapter):
    name = "roborock"
    ports = [58867]
    label = "Roborock vacuum"
    extra = "roborock"
    import_check = "roborock"
    needs_login = True
    login_key = "roborock"
    cloud = {
        "use": "fallback",
        "provider": "Roborock",
        "official": False,
        "why": "The robot's local key is only available from the Roborock account.",
        "summary": ("The login fetches the robot's local key from the Roborock account once; after that rce "
                    "talks to the robot directly in the home network. Only when the robot does not answer "
                    "locally can commands go through Roborock's servers (MQTT, the route the Roborock app "
                    "uses) instead, and only if the user agreed to that."),
    }
    # Several of these modules are semi-internal (roborock.devices.*, v1_protocol): they are exactly
    # what a python-roborock upgrade is most likely to break, so every one is listed.
    api_contract = [
        # account login (rce login roborock)
        "roborock.web_api:RoborockApiClient(_)",
        "await roborock.web_api:RoborockApiClient.pass_login(_)",
        "await roborock.web_api:RoborockApiClient.request_code()",
        "await roborock.web_api:RoborockApiClient.code_login(_)",
        "await roborock.web_api:RoborockApiClient.get_home_data_v3(_)",
        "await roborock.web_api:RoborockApiClient.get_home_data_v2(_)",
        "await roborock.web_api:RoborockApiClient.get_home_data(_)",
        "roborock.web_api:RoborockApiClient.base_url  #instance",
        "roborock.data:UserData.as_dict()",
        "roborock.data:UserData.from_dict(_)",
        "roborock.data:HomeData.products",
        "roborock.data:HomeData.devices",
        "roborock.data:HomeData.received_devices",
        "roborock.data:HomeData.rooms",
        "roborock.data:HomeDataProduct.id",
        "roborock.data:HomeDataProduct.model",
        "roborock.data:HomeDataDevice.duid",
        "roborock.data:HomeDataDevice.name",
        "roborock.data:HomeDataDevice.local_key",
        "roborock.data:HomeDataDevice.product_id",
        "roborock.data:HomeDataDevice.pv",
        "roborock.data:HomeDataRoom.id",
        "roborock.data:HomeDataRoom.name",
        # local V1 channel
        "roborock.devices.transport.local_channel:LocalChannel(_, _, _)",
        "await roborock.devices.transport.local_channel:LocalChannel.connect()",
        "roborock.devices.transport.local_channel:LocalChannel.close",
        "roborock.devices.transport.local_channel:LocalChannel.protocol_version",
        "roborock.devices.rpc.v1_channel:RpcStrategy(name, channel, encoder, decoder)",
        "roborock.devices.rpc.v1_channel:RpcChannel(_, _)",
        "await roborock.devices.rpc.v1_channel:RpcChannel.send_command(_, params)",
        "roborock.protocols.v1_protocol:decode_rpc_response",
        "roborock.protocols.v1_protocol:RequestMessage.encode_message(_, version)",
        "roborock.roborock_message:RoborockMessageProtocol.GENERAL_REQUEST",
        "roborock.util:RoborockLoggerAdapter(duid, logger)",
        # cloud (MQTT) fallback through the device manager
        "roborock.devices.device_manager:UserParams(_, _, _)",
        "await roborock.devices.device_manager:create_device_manager(_)",
        "await roborock.devices.device_manager:DeviceManager.get_device(_)",
        "await roborock.devices.device_manager:DeviceManager.close()",
        "await roborock.devices.device:RoborockDevice.connect()",
        "await roborock.devices.device:RoborockDevice.close()",
        "roborock.devices.device:RoborockDevice.v1_properties",
        "roborock.devices.traits.v1:PropertiesApi.command",
        "await roborock.devices.traits.v1.command:CommandTrait.send(_, _)",
        # commands and status
        "roborock:RoborockCommand.GET_STATUS",
        "roborock:RoborockCommand.SET_CUSTOM_MODE",
        "roborock:RoborockCommand.APP_SEGMENT_CLEAN",
        "roborock:RoborockCommand.APP_START",
        "roborock:RoborockCommand.APP_STOP",
        "roborock:RoborockCommand.APP_PAUSE",
        "roborock:RoborockCommand.APP_CHARGE",
        "roborock:RoborockCommand.FIND_ME",
        "roborock:RoborockCommand.GET_ROOM_MAPPING",
        "roborock.data:StatusV2.from_dict(_)",
        "roborock.data:StatusV2.fan_power",
        "roborock.data:StatusV2.state",
        "roborock.data:StatusV2.battery",
        "roborock.data:StatusV2.clean_time",
        "roborock.data:StatusV2.clean_area",
        "roborock.data:StatusV2.error_code",
        "roborock.data:StatusV2.in_cleaning",
        "roborock.data:StatusV2.charge_status",
        "roborock.data:StatusV2.water_box_status",
        "roborock.data:StatusV2.dock_type",
    ]

    def capabilities(self) -> list[Action]:
        return [
            Action("status", "State, battery, fan speed, cleaning time and area"),
            Action("start", "Start cleaning"), Action("stop", "Stop cleaning"),
            Action("pause", "Pause"), Action("resume", "Resume"),
            Action("dock", "Return to the dock"), Action("locate", "Make the robot say where it is"),
            Action("fan_speed", "Set suction power", [Arg("level", choices=["quiet", "balanced", "turbo", "max"])]),
            Action("rooms", "List rooms (map segments)"),
            Action("clean_room", "Clean one room by name or segment id", [Arg("room")]),
            Action("devices", "List robots stored at login and which one this entry controls"),
            Action("select", "Bind this network device to one robot of the account", [Arg("robot", "name or duid")]),
        ]

    # ---- login ------------------------------------------------------------------------
    login_intro = ("Roborock account, used once to fetch the robots' local keys. Leave code and password empty "
                   "to get a login code by e-mail, then enter the code.")
    login_fields = [
        {"name": "email", "label": "Roborock account e-mail", "secret": False},
        {"name": "code", "label": "code from the e-mail", "secret": False, "numeric": True, "optional": True},
        {"name": "password", "label": "or your Roborock password instead of a code", "secret": True, "optional": True},
    ]
    # Roborock ties an e-mailed code to the client that asked for it, so that client is kept until
    # the code comes back (same process: one `rce login`, or the phone remote's server).
    _pending_clients: dict = {}

    @classmethod
    def login_with(cls, values: dict[str, str]) -> tuple[bool | None, str]:
        from ..secrets import set_secret
        email = values.get("email", "").strip()
        code = "".join(values.get("code", "").split())
        password = values.get("password", "")
        if not email:
            return False, "e-mail required"
        try:
            if not code and not password:
                asyncio.run(cls._client(email).request_code())
                return None, f"A login code was e-mailed to {email}. Enter it and log in again."
            data = asyncio.run(cls._cloud_login(email, password=password or None, code=code or None))
        except Exception as exc:
            return False, f"login failed: {type(exc).__name__}: {exc}"
        set_secret(cls.login_key, data)
        names = ", ".join(d["name"] for d in data["home_data_devices"]) or "none"
        return True, f"stored credentials for {len(data['home_data_devices'])} robot(s): {names}"

    @classmethod
    def _client(cls, email: str):
        from roborock.web_api import RoborockApiClient
        client = cls._pending_clients.get(email)
        if client is None:
            client = cls._pending_clients[email] = RoborockApiClient(email)
        return client

    @classmethod
    async def _cloud_login(cls, email: str, password: str | None = None, code: str | None = None) -> dict:
        client = cls._client(email)
        if password:
            user_data = await client.pass_login(password)
        else:
            user_data = await client.code_login(code)
        cls._pending_clients.pop(email, None)
        home = None
        for getter in ("get_home_data_v3", "get_home_data_v2", "get_home_data"):
            try:
                home = await getattr(client, getter)(user_data)
                break
            except Exception as exc:              # older accounts / regions
                _LOGGER.debug("%s failed: %s", getter, exc)
        if home is None:
            raise RuntimeError("could not fetch the home data")
        products = {p.id: p for p in (home.products or [])}
        devices = []
        for dev in list(home.devices or []) + list(home.received_devices or []):
            product = products.get(dev.product_id)
            devices.append({"duid": dev.duid, "name": dev.name, "local_key": dev.local_key,
                            "model": getattr(product, "model", None), "pv": dev.pv})
        rooms = [{"id": r.id, "name": r.name} for r in (home.rooms or [])]
        return {"username": email, "base_url": client.base_url, "user_data": user_data.as_dict(),
                "home_data_devices": devices, "rooms": rooms}

    # ---- device selection -------------------------------------------------------------
    def _stored(self) -> dict | None:
        try:
            return self.load_login()
        except Exception:
            return None

    def _pick(self, stored: dict) -> dict | None:
        devices = stored.get("home_data_devices") or []
        if not devices:
            return None
        duid = self.creds.get("duid")
        if duid:
            hit = next((d for d in devices if d["duid"] == duid), None)
            if hit:
                return hit
        if len(devices) == 1:
            return devices[0]
        low = (self.device.name or "").lower()
        return next((d for d in devices if d["name"] and (d["name"].lower() in low or low in d["name"].lower())), None)

    def _not_logged_in(self) -> Result:
        return Result(False, "not logged in to the Roborock account",
                      hint="ask the user to run: rce login roborock")

    # ---- transport --------------------------------------------------------------------
    async def _local_rpc(self, robot: dict):
        """Local V1 channel + RPC wrapper (no cloud involved). Returns (rpc, closer)."""
        from roborock.devices.rpc.v1_channel import RpcChannel, RpcStrategy
        from roborock.devices.transport.local_channel import LocalChannel
        from roborock.protocols.v1_protocol import decode_rpc_response
        from roborock.roborock_message import RoborockMessageProtocol
        from roborock.util import RoborockLoggerAdapter
        local = LocalChannel(self.device.ip, robot["local_key"], robot["duid"])
        await asyncio.wait_for(local.connect(), TIMEOUT)
        strategy = RpcStrategy(
            name="local", channel=local,
            encoder=lambda req: req.encode_message(RoborockMessageProtocol.GENERAL_REQUEST, version=local.protocol_version),
            decoder=decode_rpc_response)
        rpc = RpcChannel(lambda: [strategy], RoborockLoggerAdapter(duid=robot["duid"], logger=_LOGGER))
        return rpc, local.close

    async def _cloud_rpc(self, stored: dict, robot: dict):
        """MQTT fallback through the official device manager. Returns (rpc, closer)."""
        from roborock.data import UserData
        from roborock.devices.device_manager import UserParams, create_device_manager
        params = UserParams(stored["username"], UserData.from_dict(stored["user_data"]), stored.get("base_url"))
        manager = await asyncio.wait_for(create_device_manager(params), 30)
        device = await manager.get_device(robot["duid"])
        if device is None:
            await manager.close()
            raise LookupError(f"robot {robot['duid']} is not in the account any more")
        await asyncio.wait_for(device.connect(), 20)
        props = device.v1_properties
        if props is None:
            await manager.close()
            raise RuntimeError("this robot is not a V1 vacuum (Dyad/Zeo are not supported by rce)")

        class _Rpc:
            async def send_command(self, method, *, params=None, response_type=None):
                return await props.command.send(method, params)

        async def close():
            try:
                await device.close()
            finally:
                await manager.close()
        return _Rpc(), close

    async def _rpc(self, stored: dict, robot: dict):
        try:
            rpc, closer = await self._local_rpc(robot)
            return rpc, closer, "local"
        except Exception as exc:
            from .. import cloud
            if not cloud.is_allowed(self.name):
                raise ConnectionError(
                    f"the robot does not answer in the local network ({type(exc).__name__}); the route through "
                    f"Roborock's cloud is off until the user agreed (rce cloud allow roborock)") from exc
            _LOGGER.debug("local connection failed (%s), trying MQTT", exc)
        rpc, closer = await self._cloud_rpc(stored, robot)
        return rpc, closer, "mqtt"

    async def _send(self, rpc, command, params=None):
        from roborock import RoborockCommand
        cmd = getattr(RoborockCommand, command) if isinstance(command, str) and command.isupper() else command
        return await asyncio.wait_for(rpc.send_command(cmd, params=params), TIMEOUT)

    async def _status_dict(self, rpc) -> dict:
        from roborock.data import StatusV2
        raw = await self._send(rpc, "GET_STATUS")
        if isinstance(raw, list):
            raw = raw[0] if raw else {}
        st = StatusV2.from_dict(raw) if isinstance(raw, dict) else None
        if st is None:
            return {"raw": raw}
        fan_name = next((n for n, v in FAN_SPEEDS.items() if v == st.fan_power), st.fan_power)
        return {"state": getattr(st.state, "name", st.state), "state_code": getattr(st.state, "value", st.state),
                "battery": st.battery, "fan_speed": fan_name, "fan_power": st.fan_power,
                "clean_time_s": st.clean_time, "clean_area_m2": round((st.clean_area or 0) / 1_000_000, 2),
                "error_code": getattr(st.error_code, "name", st.error_code), "in_cleaning": st.in_cleaning,
                "charging": st.charge_status, "water_box": st.water_box_status, "dock_type": getattr(st.dock_type, "name", st.dock_type)}

    # ---- actions ----------------------------------------------------------------------
    async def status(self) -> Result:
        return await self.do("status", [])

    async def do(self, action: str, args: list[str]) -> Result:
        if self.action(action) is None:
            return self.unknown_action(action)
        stored = self._stored()
        if not stored:
            return self._not_logged_in()
        devices = stored.get("home_data_devices") or []
        if action == "devices":
            robot = self._pick(stored)
            return Result(True, "ok", {"robots": [{k: v for k, v in d.items() if k != "local_key"} for d in devices],
                                       "selected": robot["duid"] if robot else None})
        if action == "select":
            if not args:
                return Result(False, "robot name or duid required")
            wanted = " ".join(args).lower()
            hit = next((d for d in devices if d["duid"].lower() == wanted or (d["name"] or "").lower() == wanted), None) \
                or next((d for d in devices if wanted in (d["name"] or "").lower()), None)
            if hit is None:
                return Result(False, f"no robot called '{wanted}'", hint=f"known: {', '.join(d['name'] for d in devices)}")
            self.save_creds(duid=hit["duid"], robot_name=hit["name"], model=hit["model"])
            return Result(True, f"this device now controls {hit['name']}", {"duid": hit["duid"], "model": hit["model"]})
        robot = self._pick(stored)
        if robot is None:
            return Result(False, "cannot tell which robot of the account this is",
                          hint=f"rce do {self.device.id} select <name>   (see 'devices')")
        try:
            rpc, closer, via = await self._rpc(stored, robot)
        except Exception as exc:
            return Result(False, f"cannot reach {robot['name']} ({type(exc).__name__}: {exc})",
                          hint="robot online? local port 58867 reachable, or cloud login expired (rce login roborock)")
        try:
            res = await self._do(rpc, stored, robot, action, args)
            res.data.setdefault("via", via)
            res.data.setdefault("robot", robot["name"])
            return res
        except Exception as exc:
            return Result(False, f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__,
                          hint="the robot did not answer the command: is it awake, and is the iRobot-style app closed? retry in a moment")
        finally:
            try:
                r = closer()
                if asyncio.iscoroutine(r):
                    await r
            except Exception:
                pass

    async def _do(self, rpc, stored: dict, robot: dict, action: str, args: list[str]) -> Result:
        if action == "status":
            return Result(True, "ok", await self._status_dict(rpc))
        if action == "rooms":
            return Result(True, "ok", {"rooms": await self._rooms(rpc, stored)})
        if action == "fan_speed":
            if not args or args[0].lower() not in FAN_SPEEDS:
                return Result(False, "level required", hint=f"one of: {', '.join(FAN_SPEEDS)}")
            await self._send(rpc, "SET_CUSTOM_MODE", [FAN_SPEEDS[args[0].lower()]])
        elif action == "clean_room":
            if not args:
                return Result(False, "room name or segment id required", hint="run 'rooms' first")
            rooms = await self._rooms(rpc, stored)
            wanted = " ".join(args).lower()
            hit = next((r for r in rooms if str(r["segment"]) == wanted or (r["name"] or "").lower() == wanted), None) \
                or next((r for r in rooms if wanted in (r["name"] or "").lower()), None)
            if hit is None:
                return Result(False, f"no room called '{wanted}'", hint=f"known: {', '.join(str(r['name'] or r['segment']) for r in rooms)}")
            await self._send(rpc, "APP_SEGMENT_CLEAN", [{"segments": [hit["segment"]], "repeat": 1}])
            await asyncio.sleep(1)
            return Result(True, f"cleaning {hit['name'] or hit['segment']}", {"room": hit, **await self._status_dict(rpc)})
        else:
            command = {"start": "APP_START", "resume": "APP_START", "stop": "APP_STOP", "pause": "APP_PAUSE",
                       "dock": "APP_CHARGE", "locate": "FIND_ME"}.get(action)
            if command is None:
                return self.unknown_action(action)
            await self._send(rpc, command)
        await asyncio.sleep(1)
        return Result(True, f"{action} sent", await self._status_dict(rpc))

    async def _rooms(self, rpc, stored: dict) -> list[dict]:
        names = {str(r["id"]): r["name"] for r in stored.get("rooms") or []}
        raw = await self._send(rpc, "GET_ROOM_MAPPING")
        rooms = []
        for entry in raw or []:
            if isinstance(entry, (list, tuple)) and entry:
                seg = entry[0]
                iot = str(entry[1]) if len(entry) > 1 else None
                rooms.append({"segment": seg, "iot_id": iot, "name": names.get(iot)})
            elif isinstance(entry, int):
                rooms.append({"segment": entry, "iot_id": None, "name": None})
        return rooms
