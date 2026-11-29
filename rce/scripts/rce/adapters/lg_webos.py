"""LG webOS TV via bscpylgtv (secure WebSocket on port 3001).

The first connection makes the TV show an "accept connection" prompt; the client key the TV
returns is stored in ~/.rce/devices.json through a small StorageProto shim, so bscpylgtv never
writes its own sqlite file. Power-on is Wake-on-LAN only (the TV's network stack is off in
standby unless "Turn on via Wi-Fi" is enabled).
"""
from __future__ import annotations

import asyncio
import re

from .base import Action, Arg, BaseAdapter, PairContext, Result

APPS = {
    "netflix": "netflix", "youtube": "youtube.leanback.v4", "prime": "amazon", "primevideo": "amazon",
    "disney": "com.disney.disneyplus-prod", "disneyplus": "com.disney.disneyplus-prod",
    "spotify": "spotify-beehive", "appletv": "com.apple.appletv", "plex": "cdp-30",
    "browser": "com.webos.app.browser", "livetv": "com.webos.app.livetv", "tv": "com.webos.app.livetv",
    "hdmi1": "com.webos.app.hdmi1", "hdmi2": "com.webos.app.hdmi2", "hdmi3": "com.webos.app.hdmi3",
    "hdmi4": "com.webos.app.hdmi4", "settings": "com.palm.app.settings", "gallery": "com.webos.app.igallery",
}

# Shared vocabulary -> webOS remote button names (bscpylgtv.buttons.BUTTONS).
NAV = {
    "home": "HOME", "back": "BACK", "up": "UP", "down": "DOWN", "left": "LEFT", "right": "RIGHT",
    "ok": "ENTER", "menu": "MENU", "exit": "EXIT", "info": "INFO", "guide": "GUIDE",
    "channel_up": "CHANNELUP", "channel_down": "CHANNELDOWN",
}
MEDIA = ("play", "pause", "stop", "rewind", "fast_forward")

PAIR_TIMEOUT = 90.0


class _CredStorage:
    """bscpylgtv StorageProto that keeps the client key in the adapter's creds."""

    def __init__(self, adapter: "Adapter"):
        self.adapter = adapter

    async def set_key(self, key, val):
        if key is not None and val is not None:
            self.adapter.save_creds(client_key=val)

    async def get_key(self, key):
        return self.adapter.creds.get("client_key")

    async def list_keys(self) -> dict:
        return {self.adapter.device.ip: self.adapter.creds.get("client_key")}


class Adapter(BaseAdapter):
    name = "lg_webos"
    setup_hint = "The TV must be on. Enable 'LG Connect Apps' / 'Mobile TV On' in Network settings."
    ports = [3001]
    label = "LG webOS TV"
    extra = "lg_webos"
    import_check = "bscpylgtv"
    needs_pairing = True
    api_contract = [
        "await bscpylgtv:WebOsClient.create(_, client_key, storage, timeout_connect, connect_retry_attempts, "
        "ping_interval, ping_timeout, states)",
        "await bscpylgtv:WebOsClient.connect()",
        "await bscpylgtv:WebOsClient.disconnect()",
        "await bscpylgtv:WebOsClient.power_off()",
        "await bscpylgtv:WebOsClient.set_volume(_)",
        "await bscpylgtv:WebOsClient.volume_up()",
        "await bscpylgtv:WebOsClient.volume_down()",
        "await bscpylgtv:WebOsClient.set_mute(_)",
        "await bscpylgtv:WebOsClient.set_input(_)",
        "await bscpylgtv:WebOsClient.launch_app(_)",
        "await bscpylgtv:WebOsClient.button(_, checkValid)",
        "await bscpylgtv:WebOsClient.send_message(_)",
        "await bscpylgtv:WebOsClient.play()",
        "await bscpylgtv:WebOsClient.pause()",
        "await bscpylgtv:WebOsClient.stop()",
        "await bscpylgtv:WebOsClient.rewind()",
        "await bscpylgtv:WebOsClient.fast_forward()",
        "bscpylgtv:WebOsClient.client_key  #instance",
        "bscpylgtv:WebOsClient.system_info",
        "bscpylgtv:WebOsClient.current_appId",
        "bscpylgtv:WebOsClient.apps",
        "bscpylgtv:WebOsClient.inputs",
        "bscpylgtv:WebOsClient.is_on",
        "bscpylgtv:WebOsClient.power_state",
        "bscpylgtv:WebOsClient.volume",
        "bscpylgtv:WebOsClient.muted",
    ]

    def capabilities(self) -> list[Action]:
        nav = [Action(k, f"Press {v}") for k, v in NAV.items()]
        media = [Action(k, f"Media {k.replace('_', ' ')}") for k in MEDIA]
        return [
            Action("status", "Power state, volume, current app, input"),
            Action("on", "Turn on via Wake-on-LAN (needs 'Turn on via Wi-Fi' / 'Mobile TV On' enabled)"),
            Action("off", "Turn off (standby)"),
            Action("volume", "Set volume 0-100", [Arg("level")]),
            Action("volume_up", "Volume up a step"), Action("volume_down", "Volume down a step"),
            Action("mute", "Mute"), Action("unmute", "Unmute"),
            Action("input", "Switch input", [Arg("name", "hdmi1 .. hdmi4, or an id/label from 'inputs'")]),
            Action("inputs", "List inputs"),
            Action("launch", "Open an app", [Arg("app", "netflix, youtube, prime, disney, spotify ... or a webOS app id")]),
            Action("apps", "List installed apps"),
            Action("key", "Press a remote button", [Arg("button", "HOME, BACK, UP, DOWN, LEFT, RIGHT, ENTER, MENU, EXIT, RED ...")]),
            Action("notify", "Show a toast message on the TV", [Arg("text")]),
            *nav, *media,
        ]

    # ---- connection -------------------------------------------------------------------
    def is_paired(self) -> bool:
        return bool(self.creds.get("client_key"))

    async def _client(self, client_key: str | None, timeout: float):
        self.require()
        from bscpylgtv import WebOsClient
        client = await WebOsClient.create(
            self.device.ip, client_key=client_key, storage=_CredStorage(self), timeout_connect=3,
            connect_retry_attempts=2, ping_interval=None, ping_timeout=None,
            states=["system_info", "power", "current_app", "muted", "volume", "apps", "inputs"])
        await asyncio.wait_for(client.connect(), timeout)
        return client

    async def _connected(self):
        if not self.is_paired():
            raise PermissionError("not paired")
        return await self._client(self.creds["client_key"], 15)

    async def pair(self, ctx: PairContext) -> Result:
        ctx.report("waiting_confirm", f"Accept the connection request shown on '{self.device.name}'")
        try:
            client = await self._client(None, PAIR_TIMEOUT)
        except asyncio.TimeoutError:
            return Result(False, "no answer from the TV within 90 s",
                          hint="Is the TV on? Run the pairing again and accept the prompt with the remote.")
        except Exception as exc:
            name = type(exc).__name__
            if "Pair" in name:
                return Result(False, "the TV rejected the pairing (Deny pressed or prompt timed out)",
                              hint="Run the pairing again and choose Yes on the TV.")
            return Result(False, f"could not connect: {name}: {exc}",
                          hint="The TV must be on and on the same network; port 3001 must not be blocked.")
        try:
            key = client.client_key
            info = client.system_info or {}
        finally:
            await client.disconnect()
        if not key:
            return Result(False, "connected but the TV sent no client key")
        self.save_creds(client_key=key, model=info.get("modelName"))
        return Result(True, f"paired with {self.device.name}", {"model": info.get("modelName")})

    # ---- state ------------------------------------------------------------------------
    def _state(self, client) -> dict:
        app_id = client.current_appId
        app = (client.apps or {}).get(app_id, {})
        inp = next((i for i in (client.inputs or {}).values() if i.get("appId") == app_id), None)
        return {
            "on": bool(client.is_on), "power_state": (client.power_state or {}).get("state"),
            "volume": client.volume, "muted": client.muted,
            "app_id": app_id, "app": app.get("title"),
            "input": (inp or {}).get("id"), "input_label": (inp or {}).get("label"),
        }

    async def status(self) -> Result:
        try:
            client = await self._connected()
        except PermissionError:
            return Result(False, "not paired", hint=f"rce pair {self.device.id}")
        except Exception as exc:
            return self._connect_error(exc)
        try:
            return Result(True, "ok", self._state(client))
        finally:
            await client.disconnect()

    async def _wake(self) -> Result:
        from .wol import Adapter as Wol
        res = await Wol(self.device, self.inventory).do("wake", [])
        if res.ok:
            res.message = "TV not reachable; sent Wake-on-LAN. " + res.message
        return res

    # ---- actions ----------------------------------------------------------------------
    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        try:
            client = await self._connected()
        except PermissionError:
            return Result(False, "not paired", hint=f"rce pair {self.device.id}")
        except Exception as exc:
            if action == "on":
                return await self._wake()
            return self._connect_error(exc)
        try:
            return await self._run(client, action, args)
        finally:
            await client.disconnect()

    async def _run(self, client, action: str, args: list[str]) -> Result:
        if action == "on":
            if client.is_on:
                return Result(True, "already on", self._state(client))
            return await self._wake()
        if action == "off":
            await client.power_off()
            return Result(True, "turned off", {"on": False})
        if action == "volume":
            if not args:
                return Result(False, "level 0-100 required")
            await client.set_volume(max(0, min(100, int(float(args[0])))))
        elif action == "volume_up":
            await client.volume_up()
        elif action == "volume_down":
            await client.volume_down()
        elif action == "mute":
            await client.set_mute(True)
        elif action == "unmute":
            await client.set_mute(False)
        elif action == "inputs":
            items = [{"id": i.get("id"), "label": i.get("label"), "app_id": i.get("appId"),
                      "connected": i.get("connected")} for i in (client.inputs or {}).values()]
            return Result(True, f"{len(items)} inputs", {"inputs": items})
        elif action == "input":
            if not args:
                return Result(False, "input name required", hint="use 'inputs' to list them")
            inp = _match_input(args[0], client.inputs or {})
            if not inp:
                return Result(False, f"unknown input '{args[0]}'",
                              hint="known: " + ", ".join(i.get("id", "?") for i in (client.inputs or {}).values()))
            await client.set_input(inp["id"])
        elif action == "apps":
            items = [{"id": a.get("id"), "title": a.get("title")} for a in (client.apps or {}).values()]
            return Result(True, f"{len(items)} apps", {"apps": items})
        elif action == "launch":
            if not args:
                return Result(False, "app required", hint=f"known: {', '.join(sorted(APPS))}")
            app_id = _match_app(args[0], client.apps or {})
            if not app_id:
                return Result(False, f"unknown app '{args[0]}'",
                              hint=f"known: {', '.join(sorted(APPS))}; or use 'apps' to list what is installed")
            await client.launch_app(app_id)
        elif action == "key":
            if not args:
                return Result(False, "button name required", hint="e.g. HOME, BACK, ENTER, MENU")
            await client.button(args[0].upper(), checkValid=False)
        elif action == "notify":
            if not args:
                return Result(False, "text required")
            await client.send_message(" ".join(args))
            return Result(True, "message shown")
        elif action in NAV:
            await client.button(NAV[action])
        elif action in MEDIA:
            await getattr(client, action)()
        else:
            return self.unknown_action(action)
        await asyncio.sleep(0.5)
        return Result(True, f"{action} done", self._state(client))

    def _connect_error(self, exc: Exception) -> Result:
        name = type(exc).__name__
        if "Pair" in name:
            return Result(False, "the TV no longer accepts our client key",
                          hint=f"pair again: rce pair {self.device.id} --force")
        return Result(False, f"cannot reach the TV ({name})",
                      hint="TV off? webOS is unreachable in standby; try 'on' (Wake-on-LAN) first.")


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _match_input(name: str, inputs: dict) -> dict | None:
    want = _norm(name)
    for inp in inputs.values():
        if want in {_norm(str(inp.get(k, ""))) for k in ("id", "appId", "label")}:
            return inp
    m = re.fullmatch(r"hdmi(\d)", want)
    if m:
        return {"id": f"HDMI_{m.group(1)}"}
    return None


def _match_app(name: str, apps: dict) -> str | None:
    if name in apps:
        return name
    if name.lower() in APPS:
        return APPS[name.lower()]
    want = _norm(name)
    for app_id, app in apps.items():
        if want and (want == _norm(app.get("title", "")) or want in _norm(app.get("title", ""))):
            return app_id
    return name if "." in name else None
