"""Vestel-based Smart TVs (Telefunken, Toshiba EU, JVC, Hitachi, Finlux, Medion, Techwood ...).

Community-documented "SmartCenter" protocol, no library needed:
- keys:   POST http://tv:56789/apps/SmartCenter  body <?xml version='1.0' ?><remote><key code='1012'/></remote>
- apps:   DIAL on the same port: GET/POST /apps/<Name>  (Netflix, AmazonInstantVideo, YouTube ...)
- info:   GET http://tv:56790/dd.xml  (model, software version, MAC)
- events: WebSocket ws://tv:7681/  broadcasts tv_status:0|1 and <tv_state value='STANDBY'/>
- volume: read/set reliably only via the DLNA RenderingControl on port 2870 (we reuse the dlna adapter)
The TV must have "Virtual Remote" enabled. Standby entered over the network keeps Wi-Fi on, so key 1012
wakes it again; a physical power-off drops to deep standby where only Wake-on-LAN (TV setting
"Wake On" / "Netzwerk-Standby") can help. Sources: see references/protocols.md (Vestel section).
"""
from __future__ import annotations

import asyncio
import base64
import os
import re

from .base import Action, Arg, BaseAdapter, Result
from ..http import client as http_client

KEYS: dict[str, int] = {
    "power": 1012, "mute": 1013, "volume_up": 1016, "volume_down": 1017, "channel_up": 1032, "channel_down": 1033,
    "up": 1020, "down": 1019, "left": 1021, "right": 1022, "ok": 1053, "back": 1010, "exit": 1037,
    "menu": 1048, "home": 1046, "quick_menu": 1043, "source": 1056, "input": 1056, "media": 1057,
    "play": 1025, "pause": 1049, "stop": 1024, "rewind": 1027, "fast_forward": 1028, "record": 1051,
    "previous": 1034, "red": 1055, "green": 1054, "yellow": 1050, "blue": 1052,
    "info": 1018, "guide": 1047, "text": 1255, "subtitle": 1031, "language": 1015, "favorites": 1040,
    "sleep": 1042, "presets": 1014, "aspect": 1011, "channel_list": 1045,
    "youtube": 1062, "netflix": 1064, "disney": 1077, "settings": 1067,
}
DIGITS = {str(d): 1000 + d for d in range(10)}

# DIAL application names. YouTube often answers 403 to DIAL; then the remote key is used.
DIAL_APPS = {"netflix": "Netflix", "prime": "AmazonInstantVideo", "primevideo": "AmazonInstantVideo",
             "youtube": "YouTube", "smartcenter": "SmartCenter"}
KEY_APPS = {"youtube": 1062, "netflix": 1064, "disney": 1077, "disneyplus": 1077}

PORT_REMOTE = 56789
PORT_DD = 56790
PORT_WS = 7681


class Adapter(BaseAdapter):
    name = "vestel"
    setup_hint = "On the TV: enable 'Virtual Remote' (Settings > System / Network); for power-on over the network also 'Wake On' / 'Netzwerk-Standby'."
    ports = [56789, 56790, 7681, 2870]
    label = "Vestel SmartCenter (Telefunken, Toshiba, JVC, Hitachi ...)"
    extra = None
    import_check = None
    maturity = "verified"          # keys, DIAL apps, DLNA volume, standby + Wake-on-LAN on a Telefunken (Vestel MB211)

    def capabilities(self) -> list[Action]:
        nav = [Action(k, f"Remote key {k} ({code})") for k, code in KEYS.items()
               if k not in ("power", "netflix", "youtube", "disney", "volume_up", "volume_down", "mute")]
        return [
            Action("status", "Power state (via event socket), volume, model"),
            Action("on", "Turn on: key 1012 if the TV is in light standby, else Wake-on-LAN"),
            Action("off", "Standby (key 1012; the TV stays reachable for 'on')"),
            Action("power", "Toggle power (key 1012)"),
            Action("volume", "Set volume 0-100 (via DLNA)", [Arg("level")]),
            Action("volume_up", "Volume up one step"), Action("volume_down", "Volume down one step"),
            Action("mute", "Mute (via DLNA)"), Action("unmute", "Unmute (via DLNA)"),
            Action("channel", "Switch to a channel number", [Arg("number")]),
            Action("launch", "Open an app", [Arg("app", "netflix, prime, youtube, disney or a DIAL app name")]),
            Action("apps", "Running state of the known DIAL apps"),
            Action("key", "Send a raw key code or key name", [Arg("code", "e.g. 1053 or ok")]),
            *nav,
        ]

    # ---- transport ------------------------------------------------------------------
    async def _post_key(self, code: int) -> Result:
        import httpx
        body = f"<?xml version='1.0' ?><remote><key code='{code}'/></remote>"
        attempts = [("/apps/SmartCenter", body, "text/plain; charset=ISO-8859-1"),
                    ("/apps/SmartCenter", f"<remote><key code={code} /></remote>", "application/xml"),
                    ("/apps/vr/remote", body, "text/plain; charset=ISO-8859-1")]
        # A firmware that needed one of the fallback forms keeps needing it: try the remembered one first.
        remembered = self.creds.get("key_variant")
        if remembered:
            attempts.sort(key=lambda a: [a[0], a[2]] != list(remembered))
        last = None
        async with http_client(plain=True, timeout=5) as client:
            for path, payload, ctype in attempts:
                try:
                    r = await client.post(f"http://{self.device.ip}:{PORT_REMOTE}{path}", content=payload,
                                          headers={"Content-Type": ctype, "Connection": "Keep-Alive"})
                except httpx.HTTPError as exc:
                    return Result(False, f"TV not reachable on port {PORT_REMOTE} ({type(exc).__name__})",
                                  hint="TV in deep standby? Try 'on' (Wake-on-LAN). Also check that 'Virtual Remote' is enabled in the TV's settings.")
                if r.status_code < 300:
                    if [path, ctype] != list(remembered or ["/apps/SmartCenter", "text/plain; charset=ISO-8859-1"]):
                        self.creds["key_variant"] = [path, ctype]
                        self.inventory.save()
                    return Result(True, f"key {code} sent", {"code": code})
                last = r.status_code
        return Result(False, f"TV rejected the key (HTTP {last})",
                      hint="Enable 'Virtual Remote' in the TV settings; some firmwares need the SmartCenter app paired once.")

    async def _dial(self, method: str, app: str, headers: dict | None = None):
        import httpx
        async with http_client(plain=True, timeout=6) as client:
            return await client.request(method, f"http://{self.device.ip}:{PORT_REMOTE}/apps/{app}",
                                        headers={"Content-Type": "text/plain", **(headers or {})}, content="")

    async def _device_description(self) -> dict:
        if self.creds.get("dd"):
            return self.creds["dd"]
        import httpx
        try:
            async with http_client(plain=True, timeout=4) as client:
                r = await client.get(f"http://{self.device.ip}:{PORT_DD}/dd.xml")
        except httpx.HTTPError:
            return {}
        info = {}
        for tag in ("manufacturer", "modelName", "friendlyName", "software_version", "tv_version", "mac", "dial_version"):
            m = re.search(rf"<{tag}>([^<]*)</{tag}>", r.text)
            if m:
                info[tag] = m.group(1).strip()
        if info:
            self.creds["dd"] = info
            self.inventory.save()
        return info

    async def _query(self, command: str) -> None:
        """SmartCenter query (`tvstate`, `volume`, `program`); the answer arrives on the event socket."""
        import httpx
        try:
            async with http_client(plain=True, timeout=4) as client:
                await client.post(f"http://{self.device.ip}:{PORT_REMOTE}/apps/SmartCenter",
                                  content=f"<command>{command}</command>",
                                  headers={"Content-Type": "text/plain; charset=ISO-8859-1"})
        except httpx.HTTPError:
            pass

    async def _power_state(self, listen: float = 2.5) -> str | None:
        """Open the event WebSocket, ask for `tvstate`, read the answer.
        Returns 'on', 'standby' or None (unknown); the raw state lands in self.last_tv_state."""
        self.last_tv_state: str | None = None
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(self.device.ip, PORT_WS), timeout=3)
        except Exception:
            return None
        try:
            key = base64.b64encode(os.urandom(16)).decode()
            writer.write((f"GET / HTTP/1.1\r\nHost: {self.device.ip}:{PORT_WS}\r\nUpgrade: websocket\r\n"
                          f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
            await writer.drain()
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=3)
            if b" 101 " not in head.split(b"\r\n")[0]:
                return None
            await self._query("tvstate")
            state = None
            deadline = asyncio.get_running_loop().time() + listen
            while asyncio.get_running_loop().time() < deadline:
                try:
                    hdr = await asyncio.wait_for(reader.readexactly(2), timeout=max(0.1, deadline - asyncio.get_running_loop().time()))
                except Exception:
                    break
                length = hdr[1] & 0x7F
                if length == 126:
                    length = int.from_bytes(await reader.readexactly(2), "big")
                elif length == 127:
                    length = int.from_bytes(await reader.readexactly(8), "big")
                if hdr[1] & 0x80:
                    await reader.readexactly(4)
                payload = (await reader.readexactly(length)).decode(errors="replace") if length else ""
                low = payload.lower()
                if "tv_status:1" in low:
                    state = "on"
                elif "tv_status:0" in low:
                    state = "standby"
                elif "tv_state" in low:
                    m = re.search(r"value='([^']*)'", payload)
                    self.last_tv_state = m.group(1) if m else payload.strip()
                    state = "standby" if "standby" in low or "backlight_off" in low else "on"
                    break
            return state
        except Exception:
            return None
        finally:
            writer.close()

    async def _reachable(self) -> bool:
        import httpx
        try:
            async with http_client(plain=True, timeout=3) as client:
                r = await client.get(f"http://{self.device.ip}:{PORT_REMOTE}/apps/SmartCenter")
            return r.status_code < 500
        except httpx.HTTPError:
            return False

    async def _dlna(self):
        from .dlna import Adapter as Dlna
        return Dlna(self.device, self.inventory)

    # ---- actions ---------------------------------------------------------------------
    async def status(self) -> Result:
        reachable = await self._reachable()
        data: dict = {"reachable": reachable, "ip": self.device.ip}
        if not reachable:
            data["power"] = "off (deep standby or unplugged)"
            return Result(True, "TV is not reachable", data, hint="use 'on' to send Wake-on-LAN")
        async def volume() -> dict:
            # Volume lives in the TV's DLNA renderer. Only ask when the scan recorded where it is:
            # searching for it costs seconds and belongs to discovery, not to a status request.
            if not (self.device.extra.get("ssdp_location") or (self.device.extra.get("creds") or {}).get("dlna")):
                return {}
            try:
                dlna = await asyncio.wait_for((await self._dlna()).status(), 4)
            except Exception:
                return {}
            if not dlna.ok:
                return {}
            return {"volume": dlna.data.get("volume"), "muted": dlna.data.get("muted"),
                    "media_state": dlna.data.get("state")}

        power, description, vol = await asyncio.gather(self._power_state(), self._device_description(), volume())
        data["power"] = power or "unknown (event socket silent)"
        if getattr(self, "last_tv_state", None):
            data["tv_state"] = self.last_tv_state      # e.g. PLAYER_PORTAL, NETFLIX, STANDBY, NOSIGNAL
        data.update({k: v for k, v in description.items() if k in ("modelName", "software_version")})
        data.update(vol)
        return Result(True, "ok", data)

    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None and action not in DIGITS:
            return self.unknown_action(action)

        if action in ("volume", "mute", "unmute"):
            dlna = await self._dlna()
            res = await dlna.do(action, args)
            res.data.setdefault("via", "dlna")
            return res

        if action == "on":
            if not await self._reachable():
                if not self.device.mac:
                    return Result(False, "TV is off and no MAC is known for Wake-on-LAN",
                                  hint="Switch the TV on once and run 'rce discover' so its MAC address is recorded; "
                                       "after that 'on' can wake it.")
                from .wol import Adapter as Wol
                res = await Wol(self.device, self.inventory).do("wake", [])
                res.message = "TV in deep standby; sent Wake-on-LAN. " + res.message
                res.hint = "Works only if 'Wake On' / 'Netzwerk-Standby' is enabled in the TV's network settings."
                return res
            state = await self._power_state()
            if state == "on":
                return Result(True, "already on", {"power": "on"})
            res = await self._post_key(KEYS["power"])
            if res.ok:
                res.message = "power key sent (TV was in light standby)" if state == "standby" else \
                    "power key sent; the TV's state was unknown, so this may have toggled it off"
            return res

        if action == "off":
            state = await self._power_state()
            if state == "standby":
                return Result(True, "already in standby", {"power": "standby"})
            res = await self._post_key(KEYS["power"])
            if res.ok:
                res.message = "standby key sent"
                res.hint = ("'on' wakes it again: via the same key if the TV keeps its network up, otherwise via "
                            "Wake-on-LAN (needs 'Wake On' / 'Netzwerk-Standby' enabled; takes ~15 s).")
            return res

        if action == "power":
            if not await self._reachable():          # toggling an off TV means: wake it
                return await self.do("on", [])
            return await self._post_key(KEYS["power"])

        if action == "channel":
            if not args or not args[0].isdigit():
                return Result(False, "channel number required")
            for d in args[0]:
                res = await self._post_key(DIGITS[d])
                if not res.ok:
                    return res
                await asyncio.sleep(0.3)
            return Result(True, f"channel {args[0]} entered", {"channel": args[0]})

        if action == "launch":
            if not args:
                return Result(False, "app required", hint=f"known: {', '.join(sorted(set(DIAL_APPS) | set(KEY_APPS)))}")
            return await self._launch(args[0])

        if action == "apps":
            states = {}
            for name in ("Netflix", "YouTube", "AmazonInstantVideo", "SmartCenter"):
                try:
                    r = await self._dial("GET", name)
                    m = re.search(r"<state>([^<]+)</state>", r.text)
                    states[name] = m.group(1) if m else f"HTTP {r.status_code}"
                except Exception as exc:
                    states[name] = f"error {type(exc).__name__}"
            return Result(True, "ok", {"apps": states})

        if action == "key":
            if not args:
                return Result(False, "key code or name required", hint=f"names: {', '.join(sorted(KEYS))}")
            raw = args[0].lower()
            code = KEYS.get(raw) or DIGITS.get(raw) or (int(raw) if raw.isdigit() else None)
            if code is None:
                return Result(False, f"unknown key '{args[0]}'", hint=f"names: {', '.join(sorted(KEYS))}")
            return await self._post_key(code)

        if action in KEYS:
            return await self._post_key(KEYS[action])
        if action in DIGITS:
            return await self._post_key(DIGITS[action])
        return self.unknown_action(action)

    async def _launch(self, app: str) -> Result:
        low = app.lower()
        dial_name = DIAL_APPS.get(low, app if app[:1].isupper() else None)
        if dial_name:
            headers = {"Origin": "https://www.youtube.com"} if dial_name == "YouTube" else {}
            try:
                r = await self._dial("POST", dial_name, headers)
            except Exception as exc:
                return Result(False, f"TV not reachable ({type(exc).__name__})", hint="try 'on' first")
            if r.status_code in (200, 201):
                return Result(True, f"{dial_name} launched via DIAL", {"app": dial_name, "status": r.status_code})
            if low not in KEY_APPS:
                return Result(False, f"TV refused to launch {dial_name} (HTTP {r.status_code})",
                              hint="the app may not be installed; use 'apps' to see what the TV knows")
        if low in KEY_APPS:
            res = await self._post_key(KEY_APPS[low])
            if res.ok:
                res.message = f"{app} button pressed (key {KEY_APPS[low]})"
            return res
        return Result(False, f"unknown app '{app}'", hint=f"known: {', '.join(sorted(set(DIAL_APPS) | set(KEY_APPS)))}")
