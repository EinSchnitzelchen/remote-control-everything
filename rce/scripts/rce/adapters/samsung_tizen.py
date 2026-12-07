"""Samsung Smart TV (Tizen, 2016+) via samsungtvws.

Control goes over the secure WebSocket on port 8002. The first connection makes the TV show an
Allow/Deny popup; once the user presses Allow the TV hands us a token that we store in
~/.rce/devices.json (and mirror in ~/.rce/certs/<dev>-samsung_tizen.cert.token for the library).
Device info and power state come from the unauthenticated REST API on port 8001.
"""
from __future__ import annotations

import asyncio
import re

from .base import Action, Arg, BaseAdapter, PairContext, Result

# Friendly names -> Tizen app ids (same ids Home Assistant / samsungtvws users report).
# Netflix has two ids depending on the TV year; the newer one is tried first and `launch`
# falls back to matching the installed-app list by name when the id does not exist.
APPS = {
    "netflix": "3201907018807", "netflix_old": "11101200001", "youtube": "111299001912",
    "prime": "3201910019365", "primevideo": "3201910019365", "disney": "3201901017640",
    "disneyplus": "3201901017640", "spotify": "3201606009684", "appletv": "3201807016597",
    "plex": "3201512006963", "twitch": "3202203026841", "internet": "org.tizen.browser",
    "browser": "org.tizen.browser",
}

# Shared vocabulary -> Samsung remote key codes.
KEYS = {
    "volume_up": "KEY_VOLUP", "volume_down": "KEY_VOLDOWN", "mute": "KEY_MUTE",
    "home": "KEY_HOME", "back": "KEY_RETURN", "up": "KEY_UP", "down": "KEY_DOWN",
    "left": "KEY_LEFT", "right": "KEY_RIGHT", "ok": "KEY_ENTER", "menu": "KEY_MENU",
    "source": "KEY_SOURCE", "input": "KEY_SOURCE", "play": "KEY_PLAY", "pause": "KEY_PAUSE",
    "stop": "KEY_STOP", "channel_up": "KEY_CHUP", "channel_down": "KEY_CHDOWN",
    "guide": "KEY_GUIDE", "info": "KEY_INFO", "exit": "KEY_EXIT",
}

PAIR_TIMEOUT = 60.0


class Adapter(BaseAdapter):
    name = "samsung_tizen"
    setup_hint = "The TV must be on. In Settings > General > External Device Manager > Device Connection Manager set Access Notification to 'First Time Only'."
    ports = [8001, 8002]
    label = "Samsung TV (Tizen)"
    extra = "samsung_tizen"
    import_check = "samsungtvws"
    needs_pairing = True
    api_contract = [
        "samsungtvws.async_remote:SamsungTVWSAsyncRemote(_, token, token_file, port, timeout, key_press_delay, name)",
        "await samsungtvws.async_remote:SamsungTVWSAsyncRemote.start_listening()",
        "await samsungtvws.async_remote:SamsungTVWSAsyncRemote.close()",
        "await samsungtvws.async_remote:SamsungTVWSAsyncRemote.send_command(_)",
        "await samsungtvws.async_remote:SamsungTVWSAsyncRemote.app_list()",
        "samsungtvws.async_remote:SamsungTVWSAsyncRemote.token  #instance",
        "samsungtvws.async_rest:SamsungTVAsyncRest(_, session, port, timeout)",
        "await samsungtvws.async_rest:SamsungTVAsyncRest.rest_device_info()",
        "samsungtvws.remote:SendRemoteKey.click(_)",
        "samsungtvws.remote:ChannelEmitCommand.launch_app(_, _)",
    ]

    def capabilities(self) -> list[Action]:
        keys = [Action(k, f"Press {v}") for k, v in KEYS.items()]
        return [
            Action("status", "Power state, model and TV name (REST, no pairing needed)"),
            Action("on", "Turn on via Wake-on-LAN (the TV must have 'Power On with Mobile' enabled)"),
            Action("off", "Turn off (KEY_POWER)"),
            Action("power", "Toggle power (KEY_POWER when on, Wake-on-LAN when off)"),
            Action("key", "Send any Samsung remote key", [Arg("key", "e.g. KEY_VOLUP, KEY_HOME, KEY_HDMI1")]),
            Action("launch", "Open an app", [Arg("app", "netflix, youtube, prime, disney, spotify ... or a Tizen app id")]),
            Action("apps", "List installed apps"),
            *keys,
        ]

    # ---- helpers ----------------------------------------------------------------------
    def _token_file(self):
        return self.cert_paths()[0].with_suffix(".token")

    def is_paired(self) -> bool:
        return bool(self.creds.get("token"))

    def _remote(self, token: str | None, token_file: str | None = None, timeout: float = 8.0):
        self.require()
        from samsungtvws.async_remote import SamsungTVWSAsyncRemote
        return SamsungTVWSAsyncRemote(self.device.ip, token=token, token_file=token_file, port=8002,
                                      timeout=timeout, key_press_delay=0.4, name="rce")

    async def _rest_info(self) -> dict | None:
        """Device info from http://ip:8001/api/v2/ (works without pairing). None when unreachable."""
        self.require()
        import aiohttp
        from samsungtvws.async_rest import SamsungTVAsyncRest
        try:
            async with aiohttp.ClientSession() as session:
                rest = SamsungTVAsyncRest(self.device.ip, session=session, port=8001, timeout=5)
                return await asyncio.wait_for(rest.rest_device_info(), 6)
        except Exception:
            return None

    @staticmethod
    def _state(info: dict | None) -> dict:
        dev = (info or {}).get("device", {}) if isinstance(info, dict) else {}
        power = dev.get("PowerState")
        return {
            "reachable": info is not None,
            "on": (power == "on") if power else (info is not None),
            "power_state": power, "tv_name": dev.get("name"), "model": dev.get("modelName"),
            "frame_tv": dev.get("FrameTVSupport") == "true", "token_support": dev.get("TokenAuthSupport") == "true",
            "wifi_mac": dev.get("wifiMac"), "os": dev.get("OS"),
        }

    async def _connect(self):
        if not self.is_paired():
            raise PermissionError("not paired")
        remote = self._remote(self.creds["token"])
        await asyncio.wait_for(remote.start_listening(), 12)
        if remote.token and remote.token != self.creds["token"]:   # the TV rotated the token
            self.save_creds(token=remote.token)
        return remote

    # ---- pairing ----------------------------------------------------------------------
    async def pair(self, ctx: PairContext) -> Result:
        info = await self._rest_info()
        state = self._state(info)
        if info is None:
            return Result(False, "the TV does not answer on port 8001",
                          hint="Turn the TV on (not standby) and make sure it is on the same network, then retry.")
        token_file = self._token_file()
        token_file.parent.mkdir(parents=True, exist_ok=True)
        ctx.report("waiting_confirm", f"Press Allow on the TV '{state.get('tv_name') or self.device.name}'")
        remote = self._remote(None, token_file=str(token_file), timeout=PAIR_TIMEOUT)
        try:
            await asyncio.wait_for(remote.start_listening(), PAIR_TIMEOUT + 5)
        except asyncio.TimeoutError:
            return Result(False, "no answer from the TV within 60 s",
                          hint="Run the pairing again and press Allow on the popup while it is shown.")
        except Exception as exc:
            if "Unauthorized" in type(exc).__name__:
                return Result(False, "the TV denied the connection",
                              hint="Run the pairing again and press Allow. If no popup appears, check "
                                   "Settings > General > External Device Manager > Device Connection Manager.")
            return Result(False, f"could not connect: {type(exc).__name__}: {exc}")
        try:
            token = remote.token or (token_file.read_text(encoding="utf-8").strip() if token_file.exists() else None)
        finally:
            await remote.close()
        if not token:
            return Result(False, "the TV accepted the connection but sent no token",
                          hint="Older Tizen models without token auth are not supported; try the 'cast' or 'dlna' adapter.")
        self.save_creds(token=token, tv_name=state.get("tv_name"), model=state.get("model"))
        if state.get("wifi_mac") and not self.device.mac:
            self.device.mac = state["wifi_mac"]
            self.inventory.save()
        return Result(True, f"paired with {state.get('tv_name') or self.device.name}",
                      {"tv_name": state.get("tv_name"), "model": state.get("model")},
                      hint="If the popup comes back every time, set Device Connection Manager > Access Notification "
                           "to 'First Time Only' on the TV.")

    # ---- actions ----------------------------------------------------------------------
    async def status(self) -> Result:
        info = await self._rest_info()
        if info is None:
            return Result(False, "TV not reachable (off or in deep standby)",
                          {"reachable": False, "on": False}, hint="try 'on' (Wake-on-LAN)")
        return Result(True, "ok", self._state(info))

    async def _wake(self) -> Result:
        from .wol import Adapter as Wol
        res = await Wol(self.device, self.inventory).do("wake", [])
        if res.ok:
            res.message = "Wake-on-LAN sent; the TV should turn on within a few seconds. " + res.message
        return res

    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        if action in ("on", "power"):
            state = self._state(await self._rest_info())
            if action == "on":
                if state["on"]:
                    return Result(True, "already on", state)
                return await self._wake()
            if not state["on"]:
                return await self._wake()
        if action == "apps":
            return await self._apps()
        if action == "launch":
            if not args:
                return Result(False, "app required", hint=f"known: {', '.join(sorted(k for k in APPS if not k.endswith('_old')))}")
            return await self._launch(args[0])
        if action == "key":
            if not args:
                return Result(False, "key required", hint="e.g. KEY_VOLUP, KEY_HOME, KEY_HDMI1")
            key = args[0].upper()
            key = key if key.startswith("KEY_") else f"KEY_{key}"
        elif action in ("off", "power"):
            key = "KEY_POWER"
        else:
            key = KEYS[action]
        return await self._send_key(key, action)

    async def _send_key(self, key: str, action: str) -> Result:
        try:
            remote = await self._connect()
        except PermissionError:
            return Result(False, "not paired", hint=f"rce pair {self.device.id}")
        except Exception as exc:
            return self._connect_error(exc)
        try:
            from samsungtvws.remote import SendRemoteKey
            await remote.send_command(SendRemoteKey.click(key))
        finally:
            await remote.close()
        state = self._state(await self._rest_info()) if action in ("off", "power") else {}
        return Result(True, f"{key} sent", {"key": key, **state})

    async def _apps(self) -> Result:
        try:
            remote = await self._connect()
        except PermissionError:
            return Result(False, "not paired", hint=f"rce pair {self.device.id}")
        except Exception as exc:
            return self._connect_error(exc)
        try:
            apps = await remote.app_list()
        finally:
            await remote.close()
        if apps is None:
            return Result(False, "the TV did not return its app list",
                          hint="Not every Tizen version supports it; launch apps by id instead.")
        items = [{"id": a.get("appId"), "name": a.get("name"), "type": a.get("app_type")} for a in apps]
        return Result(True, f"{len(items)} apps", {"apps": items})

    async def _launch(self, app: str) -> Result:
        try:
            remote = await self._connect()
        except PermissionError:
            return Result(False, "not paired", hint=f"rce pair {self.device.id}")
        except Exception as exc:
            return self._connect_error(exc)
        try:
            from samsungtvws.remote import ChannelEmitCommand
            app_id, label = APPS.get(app.lower()), app
            if app_id is None and re.fullmatch(r"[0-9]{8,}|[a-zA-Z0-9_.-]+\.[a-zA-Z0-9_.-]+", app):
                app_id = app                                        # raw Tizen id / package
            if app_id is None or app.lower() in APPS:
                installed = await remote.app_list() or []
                match = next((a for a in installed if app.lower() in a.get("name", "").lower()), None)
                if match:
                    app_id, label = match["appId"], match.get("name", app)
                elif app_id is None:
                    return Result(False, f"unknown app '{app}'",
                                  hint=f"known: {', '.join(sorted(k for k in APPS if not k.endswith('_old')))}; "
                                       "or use 'apps' to list what is installed")
            app_type = "NATIVE_LAUNCH" if not str(app_id).isdigit() else "DEEP_LINK"
            await remote.send_command(ChannelEmitCommand.launch_app(str(app_id), app_type))
        finally:
            await remote.close()
        return Result(True, f"launched {label} ({app_id})", {"app_id": app_id, "name": label})

    def _connect_error(self, exc: Exception) -> Result:
        name = type(exc).__name__
        if "Unauthorized" in name:
            return Result(False, "the TV no longer accepts our token (Deny was pressed or the TV was reset)",
                          hint=f"pair again: rce pair {self.device.id} --force")
        return Result(False, f"cannot reach the TV ({name})",
                      hint="TV off or in deep standby? Try 'on' (Wake-on-LAN) first.")
