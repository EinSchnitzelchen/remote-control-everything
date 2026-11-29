"""Xiaomi / Roborock (old) / Dreame / Yeelight devices over miIO (python-miio, sync -> executor).

Every device needs its 32-hex token. The user obtains it with `miiocli cloud` (Xiaomi account)
or an app backup and enters it once per device with `rce login miio`; it is stored in the OS
keyring under `device:<id>:miio`. Vacuums get the vacuum verbs; everything else gets generic
on/off via `set_power` and a raw `send` with confirmation.
"""
from __future__ import annotations

import asyncio
import json
import re

from .base import Action, Arg, BaseAdapter, Result

TIMEOUT = 15
_TOKEN = re.compile(r"^[0-9a-fA-F]{32}$")
VACUUM_HINTS = ("vacuum", "roborock.", "rockrobo.", "dreame.", "viomi.", "roidmi.", "ijai.")


def is_vacuum_model(model: str | None) -> bool:
    low = (model or "").lower()
    return any(h in low for h in VACUUM_HINTS)


class Adapter(BaseAdapter):
    name = "miio"
    udp_ports = [54321]
    label = "Xiaomi miIO device"
    extra = "miio"
    import_check = "miio"
    needs_login = True
    login_key = None             # per device: see secret_key
    api_contract = [
        "miio:Device(_, _, model)",
        "miio:RoborockVacuum(_, _, model)",
        "miio:Device.info()",
        "miio:Device.send(_, _)",
        "miio:DeviceInfo.model",
        "miio:DeviceInfo.firmware_version",
        "miio:DeviceInfo.hardware_version",
        "miio:DeviceInfo.mac_address",
        "miio:DeviceInfo.ip_address",
        "miio:RoborockVacuum.status()",
        "miio:RoborockVacuum.start()",
        "miio:RoborockVacuum.stop()",
        "miio:RoborockVacuum.pause()",
        "miio:RoborockVacuum.home()",
        "miio:RoborockVacuum.find()",
        "miio:RoborockVacuum.set_fan_speed(_)",
        "miio:RoborockVacuum.fan_speed_presets()",
        "miio:RoborockVacuum.set_fan_speed_preset(_)",
        "miio.integrations.vacuum.roborock.vacuumcontainers:VacuumStatus.state",
        "miio.integrations.vacuum.roborock.vacuumcontainers:VacuumStatus.state_code",
        "miio.integrations.vacuum.roborock.vacuumcontainers:VacuumStatus.battery",
        "miio.integrations.vacuum.roborock.vacuumcontainers:VacuumStatus.fanspeed",
        "miio.integrations.vacuum.roborock.vacuumcontainers:VacuumStatus.clean_time",
        "miio.integrations.vacuum.roborock.vacuumcontainers:VacuumStatus.clean_area",
        "miio.integrations.vacuum.roborock.vacuumcontainers:VacuumStatus.error",
        "miio.integrations.vacuum.roborock.vacuumcontainers:VacuumStatus.got_error",
        "miio.integrations.vacuum.roborock.vacuumcontainers:VacuumStatus.is_on",
        "miio.integrations.vacuum.roborock.vacuumcontainers:VacuumStatus.is_paused",
        "miio.integrations.vacuum.roborock.vacuumcontainers:VacuumStatus.is_water_box_attached",
    ]

    @property
    def secret_key(self) -> str:
        return f"device:{self.device.id}:miio"

    def is_paired(self) -> bool:
        return self._stored() is not None

    def _stored(self) -> dict | None:
        try:
            from ..secrets import get_secret
            return get_secret(self.secret_key)
        except Exception:
            return None

    def capabilities(self) -> list[Action]:
        return [
            Action("status", "Device info; vacuum state, battery, fan speed when it is a vacuum"),
            Action("start", "Start cleaning (vacuum)"), Action("stop", "Stop cleaning (vacuum)"),
            Action("pause", "Pause (vacuum)"), Action("dock", "Return home (vacuum)"),
            Action("fan_speed", "Set vacuum fan speed (preset name or level)", [Arg("level", "quiet, balanced, turbo, max or a number")]),
            Action("locate", "Find me (vacuum)"),
            Action("on", "Power on (plugs, lights: set_power on)"), Action("off", "Power off (set_power off)"),
            Action("raw", "Send a raw miIO method with JSON params", [Arg("method"), Arg("params", "JSON list/dict", required=False)], confirm=True),
        ]

    # ---- login ------------------------------------------------------------------------
    @classmethod
    def login(cls) -> bool:
        from ..inventory import Inventory
        from ..secrets import set_secret
        values = cls.prompt_credentials([("device id (from 'rce list')", False), ("32-hex token", True)],
                                        "miIO device token. Get it with 'miiocli cloud' (Xiaomi account) or an app backup.")
        dev_id = values["device id (from 'rce list')"].strip()
        token = values["32-hex token"].strip()
        if not _TOKEN.match(token):
            print("the token must be 32 hex characters")
            return False
        inv = Inventory()
        dev = inv.devices.get(dev_id)
        if dev is None:
            print(f"unknown device id '{dev_id}'")
            return False
        inst = cls(dev, inv)
        try:
            info = asyncio.run(inst._verify(token))
        except Exception as exc:
            print(f"the device did not accept the token: {type(exc).__name__}: {exc}")
            return False
        set_secret(inst.secret_key, {"token": token, "model": info.get("model")})
        print(f"stored token for {info.get('model') or dev_id}")
        return True

    async def _verify(self, token: str) -> dict:
        self.require()
        from miio import Device
        return await self._run(lambda: _info_dict(Device(self.device.ip, token).info()))

    # ---- helpers ----------------------------------------------------------------------
    async def _run(self, fn):
        loop = asyncio.get_running_loop()
        return await asyncio.wait_for(loop.run_in_executor(None, fn), TIMEOUT)

    def _device(self):
        stored = self._stored()
        if not stored or not stored.get("token"):
            raise PermissionError("no token")
        self.require()
        model = stored.get("model") or self.device.model
        if is_vacuum_model(model):
            from miio import RoborockVacuum
            return RoborockVacuum(self.device.ip, stored["token"], model=model), True
        from miio import Device
        return Device(self.device.ip, stored["token"], model=model), False

    def _error(self, exc: Exception) -> Result:
        name = type(exc).__name__
        if isinstance(exc, PermissionError):
            return Result(False, "no token stored for this device",
                          hint=f"ask the user to run: rce login miio  (device id {self.device.id})")
        if "Timeout" in name or "DeviceException" in name or "DeviceInfoUnavailable" in name:
            return Result(False, f"the device did not answer ({name}: {exc})",
                          hint="wrong token or device offline; tokens change after a reset (rce login miio)")
        return Result(False, f"{name}: {exc}" if str(exc) else name,
                      hint="the device did not answer as expected: check it is on, on this network and the token is current (rce login miio)")

    # ---- actions ----------------------------------------------------------------------
    async def status(self) -> Result:
        try:
            dev, vacuum = self._device()
        except Exception as exc:
            return self._error(exc)
        try:
            data = await self._run(lambda: _info_dict(dev.info()))
            if vacuum:
                data.update(await self._run(lambda: _vacuum_status(dev)))
            return Result(True, "ok", data)
        except Exception as exc:
            return self._error(exc)

    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        try:
            dev, vacuum = self._device()
        except Exception as exc:
            return self._error(exc)
        try:
            return await self._do(dev, vacuum, action, args)
        except Exception as exc:
            return self._error(exc)

    async def _do(self, dev, vacuum: bool, action: str, args: list[str]) -> Result:
        if action == "raw":
            if not args:
                return Result(False, "method required", hint="e.g. raw get_prop '[\"power\"]'")
            params = None
            if len(args) > 1:
                try:
                    params = json.loads(" ".join(args[1:]))
                except json.JSONDecodeError:
                    return Result(False, "params must be JSON", hint="e.g. '[\"on\"]'")
            res = await self._run(lambda: dev.send(args[0], params))
            return Result(True, f"{args[0]} sent", {"response": res})
        if action in ("on", "off"):
            if vacuum:
                return Result(False, "vacuums have no power switch; use start/stop/dock")
            res = await self._run(lambda: dev.send("set_power", [action]))
            return Result(True, f"power {action}", {"response": res})
        if not vacuum:
            return Result(False, f"'{action}' is a vacuum action; this device ({self.device.model or 'unknown model'}) is not a vacuum",
                          hint="use on/off or raw <method>")
        if action == "fan_speed":
            if not args:
                return Result(False, "level required", hint="quiet, balanced, turbo, max or a number")
            level = args[0].lower()
            if level.isdigit():
                await self._run(lambda: dev.set_fan_speed(int(level)))
            else:
                presets = await self._run(dev.fan_speed_presets)
                level = {"quiet": "silent", "balanced": "standard"}.get(level, level)
                match = next((k for k in presets if k.lower() == level), None) \
                    or next((k for k in presets if level in k.lower()), None)
                if match is None:
                    return Result(False, f"unknown preset '{level}'", hint=f"known: {', '.join(presets)}")
                await self._run(lambda: dev.set_fan_speed_preset(presets[match]))
        else:
            method = {"start": dev.start, "stop": dev.stop, "pause": dev.pause, "dock": dev.home, "locate": dev.find}[action]
            await self._run(method)
        await asyncio.sleep(0.5)
        return Result(True, f"{action} sent", await self._run(lambda: _vacuum_status(dev)))


def _info_dict(info) -> dict:
    return {"model": info.model, "firmware": info.firmware_version, "hardware": info.hardware_version,
            "mac": info.mac_address, "ip": info.ip_address}


def _vacuum_status(dev) -> dict:
    st = dev.status()
    out = {"state": st.state, "state_code": st.state_code, "battery": st.battery, "fan_speed": st.fanspeed,
           "clean_time": str(st.clean_time), "clean_area_m2": st.clean_area, "error": st.error if st.got_error else None,
           "is_on": st.is_on, "is_paused": st.is_paused}
    try:
        out["water_box"] = st.is_water_box_attached
    except Exception:
        pass
    return out
