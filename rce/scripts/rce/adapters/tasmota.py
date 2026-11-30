"""Tasmota devices over the HTTP command endpoint `/cm?cmnd=<command>` (no library).

Optional web password: `rce login tasmota` stores it per device; it is sent as
`user=admin&password=...` query parameters as Tasmota documents.
"""
from __future__ import annotations

import asyncio
from typing import Any

from .base import Action, Arg, BaseAdapter, Result
from .hue import COLOR_NAMES, WHITE_NAMES, parse_color, parse_kelvin
from ..http import client as http_client

TIMEOUT = 8


def kelvin_to_ct(kelvin: int) -> int:
    """Kelvin -> Tasmota CT (mireds 153-500)."""
    return max(153, min(500, round(1_000_000 / kelvin)))


class Adapter(BaseAdapter):
    name = "tasmota"
    ports = [80]
    maturity = "simulated"       # relay/relay2/bulb (RGBCW)/plug_energy sims (tests/sims/tasmota.py), from the vendor docs
    label = "Tasmota device"
    extra = None
    import_check = None
    needs_pairing = False
    needs_login = False          # web password optional; per-device key below
    login_key = None

    @property
    def secret_key(self) -> str:
        return f"device:{self.device.id}:tasmota"

    def capabilities(self) -> list[Action]:
        n = Arg("n", "relay number 1-8, default 1", required=False)
        return [
            Action("status", "Module, friendly name and power states"),
            Action("on", "Power on", [n]),
            Action("off", "Power off", [n]),
            Action("toggle", "Toggle power", [n]),
            Action("brightness", "Set dimmer 0-100", [Arg("level")]),
            Action("color", "Set colour by name or hex", [Arg("color", "red, blue, ... or #ff8800")]),
            Action("temperature", "Set white colour temperature", [Arg("kelvin", "2000-6500, warm, neutral, cool")]),
            Action("power", "Energy readings (Status 8)"),
            Action("command", "Send a raw Tasmota command", [Arg("command", "e.g. 'Backlog Power1 ON; Delay 10; Power1 OFF'")], confirm=True),
            Action("restart", "Restart the device", confirm=True),
        ]

    # ---- login (optional web password) ---------------------------------------------
    login_per_device = True
    login_intro = "Only for a Tasmota device with a web password (the user is always 'admin')."
    login_fields = [{"name": "password", "label": "Tasmota web password", "secret": True}]

    @classmethod
    def login_with(cls, values: dict[str, str]) -> tuple[bool, str]:
        from ..secrets import set_secret
        found = cls.login_device(values)
        if found is None:
            return False, f"unknown device id '{values.get('device', '')}'"
        inv, dev = found
        password = values.get("password", "")
        if not password:
            return False, "the password is empty"
        inst = cls(dev, inv)
        try:
            res = asyncio.run(inst._cmd("Status", password=password))
        except Exception as exc:
            return False, f"could not verify: {type(exc).__name__}: {exc}"
        if "WARNING" in res:
            return False, f"the device rejected the password: {res['WARNING']}"
        set_secret(inst.secret_key, {"password": password})
        return True, f"stored the password for {dev.name}"

    def _password(self) -> str | None:
        try:
            from ..secrets import get_secret
            data = get_secret(self.secret_key)
        except Exception:
            return None
        return (data or {}).get("password")

    # ---- HTTP -------------------------------------------------------------------------
    async def _cmd(self, command: str, password: str | None = None) -> dict[str, Any]:
        import httpx
        params: dict[str, str] = {"cmnd": command}
        password = password if password is not None else self._password()
        if password:
            params.update(user="admin", password=password)
        async with http_client(plain=True, timeout=TIMEOUT) as client:
            r = await client.get(f"http://{self.device.ip}/cm", params=params)   # httpx URL-encodes
        if r.status_code == 401:
            raise PermissionError("password required")
        r.raise_for_status()
        body = r.json()
        if isinstance(body, dict) and body.get("WARNING") and "Need user=" in str(body["WARNING"]):
            raise PermissionError(body["WARNING"])
        return body if isinstance(body, dict) else {"result": body}

    def _need_password(self) -> Result:
        return Result(False, "the device asks for its web password",
                      hint=f"ask the user to log in: the form on this device's page in the phone remote, or in their own terminal: rce login tasmota  (device id {self.device.id})")

    # ---- state ------------------------------------------------------------------------
    async def _state(self) -> dict:
        st = await self._cmd("Status 0")
        status = st.get("Status", {})
        sts = st.get("StatusSTS", {})
        powers = {k: v for k, v in sts.items() if k.startswith("POWER")}
        if not powers and "POWER" in st:
            powers = {"POWER": st["POWER"]}
        names = status.get("FriendlyName") or []
        out = {
            "module": status.get("Module"), "device_name": status.get("DeviceName"), "friendly_names": names,
            "power": powers, "dimmer": sts.get("Dimmer"), "color": sts.get("Color"), "ct": sts.get("CT"),
            "uptime": sts.get("Uptime"), "wifi_rssi": (sts.get("Wifi") or {}).get("RSSI"),
            "version": (st.get("StatusFWR") or {}).get("Version"),
        }
        energy = (st.get("StatusSNS") or {}).get("ENERGY")
        if energy:
            out["energy"] = {"power_w": energy.get("Power"), "today_kwh": energy.get("Today"),
                             "total_kwh": energy.get("Total"), "voltage_v": energy.get("Voltage"), "current_a": energy.get("Current")}
        return out

    async def status(self) -> Result:
        try:
            return Result(True, "ok", await asyncio.wait_for(self._state(), TIMEOUT + 2))
        except PermissionError:
            return self._need_password()
        except Exception as exc:
            return Result(False, f"cannot reach the device ({type(exc).__name__}: {exc})",
                          hint="Is this really Tasmota? GET http://<ip>/cm?cmnd=Status should answer JSON.")

    # ---- actions ----------------------------------------------------------------------
    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        try:
            return await asyncio.wait_for(self._do(action, args), 20)
        except PermissionError:
            return self._need_password()
        except Exception as exc:
            return Result(False, f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__,
                          hint="the device did not answer as expected: check that it is on and reachable, then retry (rce status)")

    async def _do(self, action: str, args: list[str]) -> Result:
        if action in ("on", "off", "toggle"):
            n = args[0] if args and args[0].isdigit() else ""
            res = await self._cmd(f"Power{n} {action.upper()}")
        elif action == "brightness":
            if not args:
                return Result(False, "level 0-100 required")
            try:
                level = max(0, min(100, int(float(args[0]))))
            except ValueError:
                return Result(False, f"'{args[0]}' is not a brightness 0-100")
            res = await self._cmd(f"Dimmer {level}")
        elif action == "color":
            if not args:
                return Result(False, "colour required", hint=f"names: {', '.join(sorted(COLOR_NAMES))} or #rrggbb")
            if args[0].lower() in WHITE_NAMES:
                res = await self._cmd(f"CT {kelvin_to_ct(parse_kelvin(args[0]))}")
            else:
                rgb = parse_color(args[0])
                if rgb is None:
                    return Result(False, f"unknown colour '{args[0]}'", hint=f"names: {', '.join(sorted(COLOR_NAMES))} or #rrggbb")
                # docs list only the "#RRGGBB" spelling (https://tasmota.github.io/docs/Commands/); httpx encodes '#' as %23
                res = await self._cmd("Color #%02X%02X%02X" % rgb)
        elif action == "temperature":
            if not args:
                return Result(False, "kelvin or warm/neutral/cool required")
            kelvin = parse_kelvin(args[0])
            if kelvin is None:
                return Result(False, f"'{args[0]}' is not a colour temperature", hint="use 2000-6500 or warm/neutral/cool")
            res = await self._cmd(f"CT {kelvin_to_ct(kelvin)}")
        elif action == "power":
            res = await self._cmd("Status 8")
            energy = (res.get("StatusSNS") or {}).get("ENERGY") or {}
            if not energy:
                return Result(False, "this device reports no energy data", {"raw": res})
            return Result(True, "ok", {"power_w": energy.get("Power"), "apparent_power_va": energy.get("ApparentPower"),
                                       "voltage_v": energy.get("Voltage"), "current_a": energy.get("Current"),
                                       "today_kwh": energy.get("Today"), "yesterday_kwh": energy.get("Yesterday"),
                                       "total_kwh": energy.get("Total"), "raw": energy})
        elif action == "command":
            if not args:
                return Result(False, "command required", hint="e.g. rce do <dev> command 'Power1 ON' --yes")
            res = await self._cmd(" ".join(args))
            if res.get("Command") == "Unknown":          # documented reply for a command the firmware does not have
                return Result(False, "the device does not know that command", {"response": res})
            return Result(True, "command sent", {"response": res})
        elif action == "restart":
            res = await self._cmd("Restart 1")
            return Result(True, "restarting", {"response": res})
        else:
            return self.unknown_action(action)
        if "Command" in res and res["Command"] == "Unknown":
            return Result(False, "the device does not know that command", {"response": res})
        await asyncio.sleep(0.3)
        return Result(True, f"{action} done", {"response": res, **await self._state()})
