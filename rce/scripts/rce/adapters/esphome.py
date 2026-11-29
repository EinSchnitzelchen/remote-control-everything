"""ESPHome devices over the native API (aioesphomeapi, port 6053).

Every ESPHome device with `api: encryption: key:` needs that 32-byte base64 key. The user enters
it once per device with `rce login esphome`; it goes to the OS keyring under
`device:<id>:esphome`. Devices without encryption connect with an empty key.
"""
from __future__ import annotations

import asyncio

from .base import Action, Arg, BaseAdapter, Result

PORT = 6053
TIMEOUT = 10
# aioesphomeapi EntityInfo class name -> our kind
KINDS = {"SwitchInfo": "switch", "LightInfo": "light", "CoverInfo": "cover", "FanInfo": "fan",
         "ButtonInfo": "button", "SensorInfo": "sensor", "BinarySensorInfo": "binary_sensor",
         "TextSensorInfo": "text_sensor", "NumberInfo": "number", "SelectInfo": "select", "ClimateInfo": "climate",
         "LockInfo": "lock", "ValveInfo": "valve"}


class Adapter(BaseAdapter):
    name = "esphome"
    setup_hint = "The device's YAML needs the `api:` component (with an encryption key)."
    ports = [6053]
    label = "ESPHome device"
    extra = "esphome"
    import_check = "aioesphomeapi"
    needs_pairing = False
    needs_login = True
    login_key = None             # per device: see secret_key (the CLI's class-level check is skipped)
    api_contract = [
        "aioesphomeapi:APIClient(_, _, _, client_info, noise_psk)",
        "await aioesphomeapi:APIClient.connect(login)",
        "await aioesphomeapi:APIClient.device_info()",
        "await aioesphomeapi:APIClient.disconnect(force)",
        "await aioesphomeapi:APIClient.list_entities_services()",
        "aioesphomeapi:APIClient.subscribe_states(_)",
        "aioesphomeapi:APIClient.light_command(_, state, brightness)",
        "aioesphomeapi:APIClient.cover_command(_, stop)",
        "aioesphomeapi:APIClient.cover_command(_, position)",
        "aioesphomeapi:APIClient.button_command(_)",
        "aioesphomeapi:APIClient.switch_command(_, _)",
        "aioesphomeapi:APIClient.fan_command(_, state)",
        "aioesphomeapi:DeviceInfo.name",
        "aioesphomeapi:DeviceInfo.friendly_name",
        "aioesphomeapi:DeviceInfo.model",
        "aioesphomeapi:DeviceInfo.mac_address",
        "aioesphomeapi:DeviceInfo.esphome_version",
        "aioesphomeapi:DeviceInfo.project_name",
        "aioesphomeapi:EntityInfo.key",
        "aioesphomeapi:EntityInfo.name",
        "aioesphomeapi:EntityInfo.object_id",
        "aioesphomeapi:SensorInfo.unit_of_measurement",
        "aioesphomeapi:EntityState.key",
        "aioesphomeapi:LightState.state",
        "aioesphomeapi:LightState.brightness",
        "aioesphomeapi:CoverState.position",
        "aioesphomeapi:CoverState.current_operation",
        "aioesphomeapi:SensorState.state",
        "aioesphomeapi:SensorState.missing_state",
    ]

    @property
    def secret_key(self) -> str:
        return f"device:{self.device.id}:esphome"

    def is_paired(self) -> bool:
        """'Ready' means the encryption key is stored (CLI uses this to pick / report the adapter)."""
        return self._stored() is not None

    def _stored(self) -> dict | None:
        try:
            from ..secrets import get_secret
            return get_secret(self.secret_key)
        except Exception:
            return None

    def capabilities(self) -> list[Action]:
        ent = Arg("entity", "entity name, object_id or key")
        return [
            Action("status", "Device info and all entity states"),
            Action("entities", "List switches, lights, covers, fans, buttons, sensors"),
            Action("on", "Turn a switch, light or fan on", [ent]),
            Action("off", "Turn a switch, light or fan off", [ent]),
            Action("toggle", "Toggle a switch, light or fan", [ent]),
            Action("brightness", "Set a light's brightness 0-100", [Arg("level"), Arg("light", "light entity")]),
            Action("open", "Open a cover", [Arg("cover")]),
            Action("close", "Close a cover", [Arg("cover")]),
            Action("stop", "Stop a cover", [Arg("cover")]),
            Action("press", "Press a button entity", [Arg("button")]),
            Action("sensors", "Current sensor values"),
        ]

    # ---- login ------------------------------------------------------------------------
    @classmethod
    def login(cls) -> bool:
        from ..inventory import Inventory
        from ..secrets import set_secret
        values = cls.prompt_credentials([("device id (from 'rce list')", False), ("encryption key (api: encryption: key:)", True)],
                                        "ESPHome native API key for one device.")
        dev_id = values["device id (from 'rce list')"].strip()
        key = values["encryption key (api: encryption: key:)"].strip()
        inv = Inventory()
        dev = inv.devices.get(dev_id)
        if dev is None:
            print(f"unknown device id '{dev_id}'")
            return False
        inst = cls(dev, inv)
        try:
            info = asyncio.run(inst._verify(key))
        except Exception as exc:
            print(f"could not connect with that key: {type(exc).__name__}: {exc}")
            return False
        set_secret(inst.secret_key, {"noise_psk": key, "name": info.get("name")})
        print(f"stored key for {info.get('name') or dev_id}")
        return True

    async def _verify(self, key: str) -> dict:
        client = self._client(key)
        await asyncio.wait_for(client.connect(login=True), TIMEOUT)
        try:
            info = await asyncio.wait_for(client.device_info(), TIMEOUT)
            return {"name": info.name, "esphome_version": info.esphome_version}
        finally:
            await self._disconnect(client)

    # ---- connection -------------------------------------------------------------------
    def _client(self, key: str | None):
        self.require()
        from aioesphomeapi import APIClient
        return APIClient(self.device.ip, PORT, None, client_info="rce", noise_psk=key or None)

    async def _connect(self):
        stored = self._stored()
        if stored is None:
            raise PermissionError("no key")
        client = self._client(stored.get("noise_psk"))
        try:
            await asyncio.wait_for(client.connect(login=True), TIMEOUT)
        except BaseException:
            await self._disconnect(client)
            raise
        return client

    def _error(self, exc: Exception) -> Result:
        name = type(exc).__name__
        if isinstance(exc, PermissionError):
            return Result(False, "no encryption key stored for this device",
                          hint=f"ask the user to run: rce login esphome  (device id {self.device.id})")
        if "Encryption" in name or "InvalidAuth" in name or "Handshake" in name:
            return Result(False, f"the device rejected the key ({name})",
                          hint=f"re-enter the key: rce login esphome  (device id {self.device.id})")
        if "Timeout" in name or "Socket" in name or "Resolve" in name or "Connection" in name or "OSError" in name:
            return Result(False, f"cannot reach the device ({name})", hint="device powered and on this network?")
        detail = f"{name}: {exc}" if str(exc) else name
        return Result(False, detail,
                      hint="is this an ESPHome device with the native API (port 6053) enabled? check the key with: "
                           f"rce login esphome  (device id {self.device.id})")

    @staticmethod
    async def _disconnect(client) -> None:
        try:
            await asyncio.wait_for(client.disconnect(force=True), 5)
        except Exception:
            pass

    async def _snapshot(self, client, want_states: bool = True) -> tuple[dict, list, dict]:
        info = await asyncio.wait_for(client.device_info(), TIMEOUT)
        entities, _services = await asyncio.wait_for(client.list_entities_services(), TIMEOUT)
        states: dict = {}
        if want_states:
            client.subscribe_states(lambda s: states.__setitem__(s.key, s))
            for _ in range(20):                 # wait up to 2 s for the initial state dump
                await asyncio.sleep(0.1)
                if len(states) >= len(entities):
                    break
        return info, entities, states

    @staticmethod
    def _kind(entity) -> str:
        return KINDS.get(type(entity).__name__, type(entity).__name__.replace("Info", "").lower())

    def _entity_dict(self, entity, states: dict) -> dict:
        kind = self._kind(entity)
        d = {"kind": kind, "key": entity.key, "name": entity.name, "object_id": entity.object_id}
        st = states.get(entity.key)
        if st is not None:
            if kind == "light":
                d.update(on=bool(st.state), brightness=round(st.brightness * 100) if st.state else 0)
            elif kind in ("switch", "fan", "binary_sensor", "lock"):
                d["on"] = bool(getattr(st, "state", None))
            elif kind == "cover":
                d.update(position=getattr(st, "position", None),
                         operation=getattr(getattr(st, "current_operation", None), "name", None))
            elif kind in ("sensor", "text_sensor", "number", "select"):
                val = getattr(st, "state", None)
                if getattr(st, "missing_state", False):
                    val = None
                d["value"] = val
                unit = getattr(entity, "unit_of_measurement", None)
                if unit:
                    d["unit"] = unit
        return d

    @staticmethod
    def _find(entities, wanted: str, kinds: tuple[str, ...] | None = None):
        low = wanted.lower()
        pool = [e for e in entities if kinds is None or Adapter._kind(e) in kinds]
        for e in pool:
            if e.name.lower() == low or e.object_id.lower() == low or str(e.key) == wanted:
                return e
        for e in pool:
            if low in e.name.lower() or low in e.object_id.lower():
                return e
        return None

    # ---- actions ----------------------------------------------------------------------
    async def status(self) -> Result:
        try:
            client = await self._connect()
        except Exception as exc:
            return self._error(exc)
        try:
            info, entities, states = await self._snapshot(client)
            return Result(True, "ok", {
                "name": info.name, "friendly_name": info.friendly_name, "model": info.model, "mac": info.mac_address,
                "esphome_version": info.esphome_version, "project": info.project_name,
                "entities": [self._entity_dict(e, states) for e in entities]})
        except Exception as exc:
            return self._error(exc)
        finally:
            await self._disconnect(client)

    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        try:
            client = await self._connect()
        except Exception as exc:
            return self._error(exc)
        try:
            return await asyncio.wait_for(self._do(client, action, args), 25)
        except Exception as exc:
            return self._error(exc)
        finally:
            await self._disconnect(client)

    async def _do(self, client, action: str, args: list[str]) -> Result:
        info, entities, states = await self._snapshot(client)
        if action == "entities":
            return Result(True, "ok", {"entities": [self._entity_dict(e, states) for e in entities]})
        if action == "sensors":
            sensors = [self._entity_dict(e, states) for e in entities
                       if self._kind(e) in ("sensor", "binary_sensor", "text_sensor")]
            return Result(True, "ok", {"sensors": sensors})
        if not args:
            return Result(False, "entity required", hint="run 'entities' to see names")

        if action == "brightness":
            try:
                level = max(0, min(100, float(args[0])))
            except ValueError:
                return Result(False, f"'{args[0]}' is not a brightness 0-100")
            target = " ".join(args[1:]) or next((e.name for e in entities if self._kind(e) == "light"), "")
            ent = self._find(entities, target, ("light",))
            if ent is None:
                return Result(False, f"no light called '{target}'", hint=self._names(entities, ("light",)))
            client.light_command(ent.key, state=level > 0, brightness=level / 100)
        elif action in ("open", "close", "stop"):
            ent = self._find(entities, " ".join(args), ("cover", "valve"))
            if ent is None:
                return Result(False, f"no cover called '{' '.join(args)}'", hint=self._names(entities, ("cover",)))
            if action == "stop":
                client.cover_command(ent.key, stop=True)
            else:
                client.cover_command(ent.key, position=1.0 if action == "open" else 0.0)
        elif action == "press":
            ent = self._find(entities, " ".join(args), ("button",))
            if ent is None:
                return Result(False, f"no button called '{' '.join(args)}'", hint=self._names(entities, ("button",)))
            client.button_command(ent.key)
        elif action in ("on", "off", "toggle"):
            ent = self._find(entities, " ".join(args), ("switch", "light", "fan"))
            if ent is None:
                return Result(False, f"no switch, light or fan called '{' '.join(args)}'",
                              hint=self._names(entities, ("switch", "light", "fan")))
            kind = self._kind(ent)
            if action == "toggle":
                st = states.get(ent.key)
                new_state = not bool(getattr(st, "state", False))
            else:
                new_state = action == "on"
            if kind == "switch":
                client.switch_command(ent.key, new_state)
            elif kind == "light":
                client.light_command(ent.key, state=new_state)
            else:
                client.fan_command(ent.key, state=new_state)
        else:
            return self.unknown_action(action)
        await asyncio.sleep(0.6)            # state subscription delivers the new value
        return Result(True, f"{action} -> {ent.name}", self._entity_dict(ent, states))

    def _names(self, entities, kinds) -> str:
        names = [e.name for e in entities if self._kind(e) in kinds]
        return "known: " + ", ".join(names) if names else "the device has no such entity"
