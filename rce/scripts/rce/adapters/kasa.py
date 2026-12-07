"""TP-Link Kasa / Tapo plugs, bulbs and strips via python-kasa.

Legacy Kasa firmware answers without credentials. Newer Kasa and all Tapo devices (KLAP/AES)
need the TP-Link account e-mail and password on every connection, so `rce login kasa` stores
them in the OS keyring (account-wide key "kasa"). `do()` first tries without credentials when
none are stored and reports the login step if the device insists.
"""
from __future__ import annotations

import asyncio
import colorsys

from .base import Action, Arg, BaseAdapter, Result
from .hue import COLOR_NAMES, parse_color, parse_kelvin

TIMEOUT = 10


class Adapter(BaseAdapter):
    name = "kasa"
    ports = [80, 9999]
    udp_ports = [9999, 20002]
    label = "TP-Link Kasa / Tapo"
    extra = "kasa"
    import_check = "kasa"
    needs_login = True
    login_key = "kasa"
    api_contract = [
        "kasa:Credentials(_, _)",
        "await kasa:Discover.discover_single(_, credentials, timeout, discovery_timeout)",
        "kasa:Module.Light",
        "kasa:Module.Energy",
        "kasa:Module.Led",
        "await kasa:Device.update()",
        "await kasa:Device.disconnect()",
        "await kasa:Device.turn_on()",
        "await kasa:Device.turn_off()",
        "kasa:Device.alias",
        "kasa:Device.model",
        "kasa:Device.device_type",
        "kasa:Device.is_on",
        "kasa:Device.mac",
        "kasa:Device.modules",
        "kasa:Device.children",
        "kasa:Device.device_id",
        "kasa:Module.has_feature(_)",
        "kasa.interfaces:Light.brightness",
        "kasa.interfaces:Light.color_temp",
        "kasa.interfaces:Light.hsv",
        "await kasa.interfaces:Light.set_brightness(_)",
        "await kasa.interfaces:Light.set_hsv(_, _, _)",
        "await kasa.interfaces:Light.set_color_temp(_)",
        "kasa.interfaces:Energy.current_consumption",
        "kasa.interfaces:Energy.consumption_today",
        "kasa.interfaces:Energy.consumption_this_month",
        "kasa.interfaces:Energy.consumption_total",
        "kasa.interfaces:Energy.voltage",
        "kasa.interfaces:Energy.current",
        "kasa.interfaces:Led.led",
        "await kasa.interfaces:Led.set_led(_)",
        "kasa.interfaces.light:HSV.hue",
        "kasa.interfaces.light:HSV.saturation",
        "kasa.interfaces.light:HSV.value",
    ]

    def capabilities(self) -> list[Action]:
        return [
            Action("status", "Power state, brightness, colour, energy, child plugs"),
            Action("on", "Turn on"), Action("off", "Turn off"), Action("toggle", "Toggle"),
            Action("brightness", "Set brightness 0-100 (bulbs, dimmers)", [Arg("level")]),
            Action("color", "Set colour by name or hex (colour bulbs)", [Arg("color", "red, blue, ... or #ff8800")]),
            Action("temperature", "Set white colour temperature in Kelvin", [Arg("kelvin", "2500-6500, warm, neutral, cool")]),
            Action("children", "List child plugs of a power strip"),
            Action("energy", "Energy meter readings"),
            Action("led", "Status LED on/off", [Arg("state", choices=["on", "off"])]),
        ]

    # ---- login ------------------------------------------------------------------------
    login_intro = ("TP-Link / Tapo account. Newer Kasa and all Tapo devices ask for it on every connection, so "
                   "e-mail and password are stored in the OS credential store.")
    login_fields = [{"name": "email", "label": "TP-Link account e-mail", "secret": False},
                    {"name": "password", "label": "TP-Link password", "secret": True}]

    @classmethod
    def login_with(cls, values: dict[str, str]) -> tuple[bool, str]:
        from ..inventory import Inventory
        email, password = values.get("email", "").strip(), values.get("password", "")
        if not email or not password:
            return False, "e-mail and password required"
        inv = Inventory()
        probe = next((d for d in inv.devices.values() if "kasa" in (d.adapters or []) or d.adapter == "kasa"), None)
        note = "stored (no Kasa device in the inventory to verify against)"
        if probe is not None:
            try:
                asyncio.run(cls(probe, inv)._verify(email, password))
                note = f"verified against {probe.name} ({probe.ip}) and stored"
            except Exception as exc:
                name = type(exc).__name__
                if "Authentication" in name:
                    return False, f"the device at {probe.ip} rejected these credentials ({exc})"
                note = f"could not verify against {probe.ip} ({name}); stored anyway"
        cls.store_login({"email": email, "password": password})
        return True, note

    async def _verify(self, email: str, password: str) -> None:
        from kasa import Credentials
        dev = await self._discover(Credentials(email, password))
        try:
            await asyncio.wait_for(dev.update(), TIMEOUT)
        finally:
            await dev.disconnect()

    # ---- connection -------------------------------------------------------------------
    async def _discover(self, credentials):
        self.require()
        from kasa import Discover
        dev = await asyncio.wait_for(
            Discover.discover_single(self.device.ip, credentials=credentials, timeout=5, discovery_timeout=5), TIMEOUT + 5)
        if dev is None:
            raise ConnectionError("no answer from the device")
        return dev

    async def _connect(self):
        from kasa import Credentials
        stored = None
        try:
            stored = self.load_login()
        except Exception:
            stored = None
        creds = Credentials(stored["email"], stored["password"]) if stored and stored.get("email") else None
        dev = await self._discover(creds)
        try:
            await asyncio.wait_for(dev.update(), TIMEOUT)
        except Exception:
            await self._disconnect(dev)
            raise
        return dev

    def _error(self, exc: Exception) -> Result:
        name = type(exc).__name__
        if "Authentication" in name:
            return Result(False, "the device needs the TP-Link account credentials",
                          hint="ask the user to run: rce login kasa   (then retry)")
        if "Unsupported" in name:
            return Result(False, f"python-kasa does not support this device yet ({exc})",
                          hint="update python-kasa (rce setup kasa) or use the vendor app for this model")
        if "Timeout" in name or "Connection" in name or "OSError" in name or "Kasa" in name:
            return Result(False, f"cannot reach the device ({name}: {exc})", hint="device powered and on this network?")
        return Result(False, f"{name}: {exc}" if str(exc) else name,
                      hint="is this really a Kasa/Tapo device, powered and reachable? try: rce show " + self.device.id)

    @staticmethod
    async def _disconnect(dev) -> None:
        try:
            await asyncio.wait_for(dev.disconnect(), 5)
        except Exception:
            pass

    # ---- state ------------------------------------------------------------------------
    def _state(self, dev) -> dict:
        from kasa import Module
        d = {"alias": dev.alias, "model": dev.model, "type": str(getattr(dev.device_type, "value", dev.device_type)),
             "on": dev.is_on, "mac": dev.mac}
        light = dev.modules.get(Module.Light)
        if light is not None:
            if light.has_feature("brightness"):
                d["brightness"] = light.brightness
            if light.has_feature("color_temp"):
                d["color_temp"] = light.color_temp
            if light.has_feature("hsv"):
                hsv = light.hsv
                d["hsv"] = {"hue": hsv.hue, "saturation": hsv.saturation, "value": hsv.value}
        energy = dev.modules.get(Module.Energy)
        if energy is not None:
            d["power_w"] = energy.current_consumption
            d["today_kwh"] = energy.consumption_today
            d["total_kwh"] = energy.consumption_total
        led = dev.modules.get(Module.Led)
        if led is not None:
            d["led"] = led.led
        if dev.children:
            d["children"] = [{"alias": c.alias, "on": c.is_on, "id": c.device_id} for c in dev.children]
        return d

    async def status(self) -> Result:
        try:
            dev = await self._connect()
        except Exception as exc:
            return self._error(exc)
        try:
            return Result(True, "ok", self._state(dev))
        except Exception as exc:
            return self._error(exc)
        finally:
            await self._disconnect(dev)

    # ---- actions ----------------------------------------------------------------------
    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        try:
            dev = await self._connect()
        except Exception as exc:
            return self._error(exc)
        try:
            return await asyncio.wait_for(self._do(dev, action, args), 20)
        except Exception as exc:
            return self._error(exc)
        finally:
            await self._disconnect(dev)

    async def _do(self, dev, action: str, args: list[str]) -> Result:
        from kasa import Module
        light = dev.modules.get(Module.Light)
        if action == "children":
            return Result(True, "ok", {"children": [{"alias": c.alias, "on": c.is_on, "id": c.device_id, "model": c.model}
                                                    for c in dev.children]})
        if action == "energy":
            energy = dev.modules.get(Module.Energy)
            if energy is None:
                return Result(False, "this device has no energy meter")
            return Result(True, "ok", {"power_w": energy.current_consumption, "today_kwh": energy.consumption_today,
                                       "month_kwh": energy.consumption_this_month, "total_kwh": energy.consumption_total,
                                       "voltage_v": energy.voltage, "current_a": energy.current})
        if action == "on":
            await dev.turn_on()
        elif action == "off":
            await dev.turn_off()
        elif action == "toggle":
            await (dev.turn_off() if dev.is_on else dev.turn_on())
        elif action == "brightness":
            if not args:
                return Result(False, "level 0-100 required")
            if light is None or not light.has_feature("brightness"):
                return Result(False, "this device is not dimmable")
            try:
                level = max(0, min(100, int(float(args[0]))))
            except ValueError:
                return Result(False, f"'{args[0]}' is not a brightness 0-100")
            await light.set_brightness(level)
        elif action == "color":
            if not args:
                return Result(False, "colour required", hint=f"names: {', '.join(sorted(COLOR_NAMES))} or #rrggbb")
            if light is None or not light.has_feature("hsv"):
                return Result(False, "this device has no colour support")
            rgb = parse_color(args[0])
            if rgb is None:
                return Result(False, f"unknown colour '{args[0]}'", hint=f"names: {', '.join(sorted(COLOR_NAMES))} or #rrggbb")
            h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in rgb))
            await light.set_hsv(round(h * 360) % 360, round(s * 100), max(1, round(v * 100)))
        elif action == "temperature":
            if not args:
                return Result(False, "kelvin or warm/neutral/cool required")
            if light is None or not light.has_feature("color_temp"):
                return Result(False, "this device has no tunable white")
            kelvin = parse_kelvin(args[0])
            if kelvin is None:
                return Result(False, f"'{args[0]}' is not a colour temperature", hint="use 2500-6500 or warm/neutral/cool")
            await light.set_color_temp(kelvin)
        elif action == "led":
            led = dev.modules.get(Module.Led)
            if led is None:
                return Result(False, "this device has no controllable status LED")
            if not args or args[0].lower() not in ("on", "off"):
                return Result(False, "state on|off required")
            await led.set_led(args[0].lower() == "on")
        else:
            return self.unknown_action(action)
        await asyncio.sleep(0.3)
        await asyncio.wait_for(dev.update(), TIMEOUT)
        return Result(True, f"{action} done", self._state(dev))
