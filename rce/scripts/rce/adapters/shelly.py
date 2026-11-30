"""Shelly relays, dimmers and covers over their documented HTTP API (no library).

Gen1 (`/shelly` answers with "type"): `/relay/0?turn=on`, `/light/0?brightness=`, `/roller/0?go=`,
`/status`. Gen2+ (`"gen": 2|3|4`): JSON-RPC `/rpc/Switch.Set`, `Light.Set`, `Cover.Open`,
`Shelly.GetStatus`. Devices without a password need nothing; with a password the user runs
`rce login shelly` once per device (Gen1 basic auth, Gen2 digest auth as user "admin").
"""
from __future__ import annotations

import asyncio
from typing import Any

from .base import Action, Arg, BaseAdapter, Result
from ..http import client as http_client

TIMEOUT = 8


class Adapter(BaseAdapter):
    name = "shelly"
    ports = [80]
    maturity = "simulated"       # Gen1 shelly1/shelly25/dimmer/roller and Gen2 plus1/plus2pm/plus2pm_cover/plus_dimmer sims (tests/sims/shelly.py), from the vendor docs
    label = "Shelly relay / dimmer / cover"
    extra = None
    import_check = None
    needs_pairing = False
    needs_login = False          # password is optional; per-device key below
    login_key = None

    @property
    def secret_key(self) -> str:
        return f"device:{self.device.id}:shelly"

    def capabilities(self) -> list[Action]:
        ch = Arg("channel", "relay / light index, default 0", required=False)
        cover = Arg("cover", "cover index, default 0", required=False)
        return [
            Action("status", "Relay states, brightness, cover position, power"),
            Action("on", "Switch a relay or light on", [ch]),
            Action("off", "Switch a relay or light off", [ch]),
            Action("toggle", "Toggle a relay or light", [ch]),
            Action("brightness", "Set dimmer brightness 0-100", [Arg("level"), ch]),
            Action("open", "Open a cover / roller", [cover]),
            Action("close", "Close a cover / roller", [cover]),
            Action("stop", "Stop a cover / roller", [cover]),
            Action("power", "Current power (W) and energy readings"),
            Action("reboot", "Reboot the Shelly", confirm=True),
        ]

    # ---- login (optional device password) --------------------------------------------
    login_per_device = True
    login_intro = "Only for a Shelly that has a password set (the user is 'admin' on Gen2)."
    login_fields = [{"name": "password", "label": "Shelly device password", "secret": True}]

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
        if not asyncio.run(inst._verify(password)):
            return False, "the device rejected that password"
        set_secret(inst.secret_key, {"password": password})
        return True, f"stored the password for {dev.name}"

    async def _verify(self, password: str) -> bool:
        try:
            info = await self._get_json("/shelly")
            gen = self._gen(info)
            auth = self._auth_for(gen, password)
            if gen == 1:
                await self._get_json("/status", auth=auth)
            else:
                await self._rpc("Shelly.GetStatus", auth=auth)
            return True
        except Exception:
            return False

    def _password(self) -> str | None:
        try:
            from ..secrets import get_secret
            data = get_secret(self.secret_key)
        except Exception:
            return None
        return (data or {}).get("password")

    @staticmethod
    def _auth_for(gen: int, password: str | None):
        if not password:
            return None
        import httpx
        return httpx.BasicAuth("admin", password) if gen == 1 else httpx.DigestAuth("admin", password)

    # ---- HTTP helpers -----------------------------------------------------------------
    @staticmethod
    def _gen(info: dict) -> int:
        gen = info.get("gen")
        if isinstance(gen, int) and gen >= 2:
            return gen
        return 1

    async def _get_json(self, path: str, params: dict | None = None, auth=None) -> Any:
        import httpx
        async with http_client(plain=True, timeout=TIMEOUT, auth=auth) as client:
            r = await client.get(f"http://{self.device.ip}{path}", params=params)
        if r.status_code == 401:
            raise PermissionError("password required")
        r.raise_for_status()
        return r.json()

    async def _rpc(self, method: str, params: dict | None = None, auth=None) -> Any:
        import httpx
        async with http_client(plain=True, timeout=TIMEOUT, auth=auth) as client:
            r = await client.post(f"http://{self.device.ip}/rpc", json={"id": 1, "method": method, "params": params or {}})
        if r.status_code == 401:
            raise PermissionError("password required")
        body = None
        try:
            body = r.json()
        except ValueError:
            pass
        if isinstance(body, dict) and isinstance(body.get("error"), dict):
            # JSON-RPC error object {"code", "message"}, whatever the HTTP status carrying it
            raise RuntimeError(f"{method}: {body['error'].get('message', body['error'])}")
        r.raise_for_status()
        return body.get("result", body) if isinstance(body, dict) else body

    async def _connect(self) -> tuple[int, Any]:
        info = await asyncio.wait_for(self._get_json("/shelly"), TIMEOUT + 2)
        gen = self._gen(info)
        auth = self._auth_for(gen, self._password()) if info.get("auth") or info.get("auth_en") else None
        return gen, auth

    # ---- state ------------------------------------------------------------------------
    async def _state(self, gen: int, auth) -> dict:
        if gen == 1:
            st = await self._get_json("/status", auth=auth)
            relays = [{"channel": i, "on": r.get("ison")} for i, r in enumerate(st.get("relays", []))]
            lights = [{"channel": i, "on": l.get("ison"), "brightness": l.get("brightness")} for i, l in enumerate(st.get("lights", []))]
            covers = [{"cover": i, "state": r.get("state"), "position": r.get("current_pos")} for i, r in enumerate(st.get("rollers", []))]
            meters = [{"power_w": m.get("power"), "energy_wmin": m.get("total")} for m in st.get("meters", [])]
            return {"gen": 1, "relays": relays, "lights": lights, "covers": covers, "meters": meters,
                    "temperature_c": (st.get("tmp") or {}).get("tC"), "uptime_s": st.get("uptime")}
        st = await self._rpc("Shelly.GetStatus", auth=auth)
        relays, lights, covers, meters = [], [], [], []
        for key, val in sorted(st.items()):
            kind, _, idx = key.partition(":")
            if not idx.isdigit() or not isinstance(val, dict):
                continue
            i = int(idx)
            if kind == "switch":
                relays.append({"channel": i, "on": val.get("output")})
                if "apower" in val:
                    meters.append({"channel": i, "power_w": val.get("apower"), "voltage_v": val.get("voltage"),
                                   "energy_wh": (val.get("aenergy") or {}).get("total")})
            elif kind == "light":
                lights.append({"channel": i, "on": val.get("output"), "brightness": val.get("brightness")})
            elif kind == "cover":
                covers.append({"cover": i, "state": val.get("state"), "position": val.get("current_pos")})
                if "apower" in val:
                    meters.append({"cover": i, "power_w": val.get("apower"), "energy_wh": (val.get("aenergy") or {}).get("total")})
            elif kind in ("pm1", "em1"):
                meters.append({"channel": i, "power_w": val.get("apower") or val.get("act_power"),
                               "voltage_v": val.get("voltage"), "energy_wh": (val.get("aenergy") or {}).get("total")})
        return {"gen": gen, "relays": relays, "lights": lights, "covers": covers, "meters": meters,
                "temperature_c": self._gen2_temperature(st),
                "uptime_s": (st.get("sys") or {}).get("uptime")}

    @staticmethod
    def _gen2_temperature(st: dict) -> float | None:
        """Gen2 reports the device temperature per component ("switch:0": {"temperature": {"tC": ..}}),
        not under "sys" (https://shelly-api-docs.shelly.cloud/gen2/ComponentsAndServices/Switch)."""
        for key in sorted(st):
            val = st[key]
            if key.partition(":")[0] in ("switch", "cover", "light") and isinstance(val, dict)                     and isinstance(val.get("temperature"), dict) and val["temperature"].get("tC") is not None:
                return val["temperature"]["tC"]
        return None

    async def status(self) -> Result:
        try:
            gen, auth = await self._connect()
            return Result(True, "ok", await asyncio.wait_for(self._state(gen, auth), TIMEOUT + 2))
        except PermissionError:
            return self._need_password()
        except Exception as exc:
            return Result(False, f"cannot reach the Shelly ({type(exc).__name__}: {exc})",
                          hint="Is it powered and on the same Wi-Fi? Check with 'rce show' that this really is a Shelly.")

    def _need_password(self) -> Result:
        return Result(False, "the Shelly asks for a password",
                      hint=f"ask the user to log in: the form on this device's page in the phone remote, or in their own terminal: rce login shelly  (device id {self.device.id})")

    # ---- actions ----------------------------------------------------------------------
    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        try:
            gen, auth = await self._connect()
        except Exception as exc:
            return Result(False, f"cannot reach the Shelly ({type(exc).__name__}: {exc})",
                          hint="Is it powered and on the same Wi-Fi? Check with 'rce show' that this really is a Shelly.")
        try:
            return await asyncio.wait_for(self._do(gen, auth, action, args), 20)
        except PermissionError:
            return self._need_password()
        except Exception as exc:
            return Result(False, f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__,
                          hint="the Shelly did not answer as expected: check that it is on and reachable, then retry (rce status)")

    @staticmethod
    def _index(args: list[str], pos: int = 0) -> int:
        try:
            return int(args[pos]) if len(args) > pos else 0
        except ValueError:
            return 0

    async def _do(self, gen: int, auth, action: str, args: list[str]) -> Result:
        if action == "power":
            state = await self._state(gen, auth)
            return Result(True, "ok", {"meters": state["meters"]})
        if action == "reboot":
            if gen == 1:
                await self._get_json("/reboot", auth=auth)
            else:
                await self._rpc("Shelly.Reboot", auth=auth)
            return Result(True, "rebooting")
        if action in ("on", "off", "toggle"):
            ch = self._index(args)
            state_now = await self._state(gen, auth)
            is_light = any(l["channel"] == ch for l in state_now["lights"]) and not any(r["channel"] == ch for r in state_now["relays"])
            if gen == 1:
                await self._get_json(f"/{'light' if is_light else 'relay'}/{ch}", {"turn": action}, auth=auth)
            elif action == "toggle":
                await self._rpc("Light.Toggle" if is_light else "Switch.Toggle", {"id": ch}, auth=auth)
            else:
                await self._rpc("Light.Set" if is_light else "Switch.Set", {"id": ch, "on": action == "on"}, auth=auth)
        elif action == "brightness":
            if not args:
                return Result(False, "level 0-100 required")
            try:
                level = max(0, min(100, int(float(args[0]))))
            except ValueError:
                return Result(False, f"'{args[0]}' is not a brightness 0-100")
            ch = self._index(args, 1)
            if gen == 1:
                await self._get_json(f"/light/{ch}", {"brightness": level, "turn": "on" if level > 0 else "off"}, auth=auth)
            else:
                await self._rpc("Light.Set", {"id": ch, "brightness": level, "on": level > 0}, auth=auth)
        elif action in ("open", "close", "stop"):
            ch = self._index(args)
            if gen == 1:
                await self._get_json(f"/roller/{ch}", {"go": action}, auth=auth)
            else:
                await self._rpc(f"Cover.{action.capitalize()}", {"id": ch}, auth=auth)
        else:
            return self.unknown_action(action)
        await asyncio.sleep(0.4)
        return Result(True, f"{action} done", await self._state(gen, auth))
