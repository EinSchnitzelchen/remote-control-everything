"""Android TV / Google TV via the Remote protocol v2 (androidtvremote2).

First use shows a 6-digit code on the TV; the user reads it to Claude, Claude passes it with
`rce pair <dev> --pin 123456`. The resulting client certificate lives in ~/.rce/certs/.
"""
from __future__ import annotations

import asyncio

from .base import Action, Arg, BaseAdapter, PairContext, Result

CONNECT_TIMEOUT = 8.0

# Friendly names -> deep links the TV resolves to the installed app.
APP_LINKS = {
    "netflix": "https://www.netflix.com/title", "youtube": "https://www.youtube.com",
    "prime": "https://app.primevideo.com", "primevideo": "https://app.primevideo.com",
    "disney": "https://www.disneyplus.com", "disneyplus": "https://www.disneyplus.com",
    "spotify": "https://open.spotify.com", "twitch": "https://www.twitch.tv",
    "plex": "https://app.plex.tv", "youtubemusic": "https://music.youtube.com",
    "appletv": "https://tv.apple.com", "paramount": "https://www.paramountplus.com",
    "arte": "https://www.arte.tv", "zdf": "https://www.zdf.de", "ard": "https://www.ardmediathek.de",
    "wow": "https://www.wowtv.de", "dazn": "https://www.dazn.com", "joyn": "https://www.joyn.de",
    "magentatv": "https://web.magentatv.de", "rtlplus": "https://plus.rtl.de", "waipu": "https://www.waipu.tv",
}

NAV_KEYS = {
    "home": "HOME", "back": "BACK", "up": "DPAD_UP", "down": "DPAD_DOWN", "left": "DPAD_LEFT",
    "right": "DPAD_RIGHT", "ok": "DPAD_CENTER", "select": "DPAD_CENTER", "menu": "MENU",
    "play_pause": "MEDIA_PLAY_PAUSE", "play": "MEDIA_PLAY", "pause": "MEDIA_PAUSE", "stop": "MEDIA_STOP",
    "next": "MEDIA_NEXT", "previous": "MEDIA_PREVIOUS", "rewind": "MEDIA_REWIND",
    "fast_forward": "MEDIA_FAST_FORWARD", "volume_up": "VOLUME_UP", "volume_down": "VOLUME_DOWN",
    "mute": "VOLUME_MUTE", "channel_up": "CHANNEL_UP", "channel_down": "CHANNEL_DOWN",
    "input": "TV_INPUT", "settings": "SETTINGS", "search": "SEARCH", "info": "INFO", "guide": "GUIDE",
}


class Adapter(BaseAdapter):
    name = "androidtv_remote"
    setup_hint = "The TV must be on (or in network standby). Some models need 'Remote control over network' or similar enabled in their settings."
    ports = [6466, 6467]
    label = "Android TV remote"
    extra = "androidtv_remote"
    import_check = "androidtvremote2"
    needs_pairing = True
    api_contract = [
        "androidtvremote2:AndroidTVRemote(_, _, _, _)",
        "await androidtvremote2:AndroidTVRemote.async_generate_cert_if_missing()",
        "await androidtvremote2:AndroidTVRemote.async_get_name_and_mac()",
        "await androidtvremote2:AndroidTVRemote.async_start_pairing()",
        "await androidtvremote2:AndroidTVRemote.async_finish_pairing(_)",
        "await androidtvremote2:AndroidTVRemote.async_connect()",
        "androidtvremote2:AndroidTVRemote.disconnect()",
        "androidtvremote2:AndroidTVRemote.keep_reconnecting()",
        "androidtvremote2:AndroidTVRemote.send_key_command(_)",
        "androidtvremote2:AndroidTVRemote.send_launch_app_command(_)",
        "androidtvremote2:AndroidTVRemote.send_text(_)",
        "androidtvremote2:AndroidTVRemote.is_on",
        "androidtvremote2:AndroidTVRemote.current_app",
        "androidtvremote2:AndroidTVRemote.volume_info",
        "androidtvremote2:AndroidTVRemote.device_info",
    ]

    def capabilities(self) -> list[Action]:
        nav = [Action(k, f"Press {v}") for k, v in NAV_KEYS.items()]
        return [
            Action("status", "Power state, current app, volume"),
            Action("on", "Turn on (network standby) - falls back to Wake-on-LAN"),
            Action("off", "Turn off (standby)"),
            Action("power", "Toggle power"),
            Action("launch", "Open an app", [Arg("app", "netflix, youtube, prime, disney, spotify ... or a URL / package name")]),
            Action("key", "Send any Android key code", [Arg("keycode", "e.g. DPAD_CENTER, HOME, MEDIA_PLAY_PAUSE")]),
            Action("text", "Type text into the focused field", [Arg("text")]),
            *nav,
        ]

    def _remote(self):
        self.require()
        from androidtvremote2 import AndroidTVRemote
        cert, key = self.cert_paths()
        return AndroidTVRemote("rce", str(cert), str(key), self.device.ip)

    def is_paired(self) -> bool:
        cert, key = self.cert_paths()
        return bool(self.creds.get("paired")) and cert.exists() and key.exists()

    async def pair(self, ctx: PairContext) -> Result:
        remote = self._remote()
        await remote.async_generate_cert_if_missing()
        try:
            name, mac = await remote.async_get_name_and_mac()
        except Exception:
            name, mac = self.device.name, self.device.mac
        try:
            await remote.async_start_pairing()
        except Exception as exc:
            return Result(False, f"could not start pairing: {exc}",
                          hint="Is the TV on and on the same network? Some TVs need 'Remote control over network' enabled.")
        pin = await ctx.get_pin(f"A 6-digit code is now shown on '{name}'. Submit it with: rce pair {self.device.id} --pin <code>")
        if not pin:
            return Result(False, "no code received before the timeout")
        try:
            await remote.async_finish_pairing(pin)
        except Exception as exc:
            return Result(False, f"the TV rejected the code: {exc}", hint="run the pairing again and read the code carefully")
        self.save_creds(paired=True, tv_name=name, tv_mac=mac)
        if mac and not self.device.mac:
            self.device.mac = mac
            self.inventory.save()
        return Result(True, f"paired with {name}", {"name": name, "mac": mac})

    session_bound = True          # one TLS session; status and keys share it in the remote server

    async def _connected(self):
        """A connected client. In the remote server (persistent) the session is kept between calls:
        a key press then costs one small message instead of a TLS handshake."""
        if not self.is_paired():
            raise PermissionError("not paired")
        kept = getattr(self, "_session", None)
        if self.persistent and kept is not None:
            return kept
        remote = self._remote()
        # Without a limit of our own, a TV that is off answers nothing and the connect waits for the
        # operating system to give up: about 20 s on Windows, two minutes on Linux and macOS.
        await asyncio.wait_for(remote.async_connect(), CONNECT_TIMEOUT)
        if self.persistent:
            self._session = remote
            remote.keep_reconnecting()    # the library re-opens the session if the TV drops it
            await asyncio.sleep(0.3)      # the TV pushes power / app / volume right after connecting
        return remote

    def _release(self, remote) -> None:
        if not self.persistent:
            remote.disconnect()

    def _drop_session(self) -> None:
        kept, self._session = getattr(self, "_session", None), None
        if kept is not None:
            try:
                kept.disconnect()
            except Exception:
                pass

    async def close(self) -> None:
        self._drop_session()

    def _state(self, remote) -> dict:
        vol = remote.volume_info or {}
        return {"on": remote.is_on, "app": remote.current_app, "volume": vol.get("level"),
                "volume_max": vol.get("max"), "muted": vol.get("muted"), "device_info": remote.device_info}

    async def status(self) -> Result:
        try:
            remote = await self._connected()
        except PermissionError:
            return Result(False, "not paired", hint=f"rce pair {self.device.id}")
        except Exception as exc:
            return _connect_error(exc, self.device.id)
        try:
            if not self.persistent:
                await asyncio.sleep(0.5)
            return Result(True, "ok", self._state(remote))
        finally:
            self._release(remote)

    async def do(self, action: str, args: list[str], _retry: bool = False) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        try:
            remote = await self._connected()
        except PermissionError:
            return Result(False, "not paired", hint=f"rce pair {self.device.id}")
        except Exception as exc:
            if action == "on" and self.device.mac:
                from .wol import Adapter as Wol
                res = await Wol(self.device, self.inventory).do("wake", [])
                res.message = "TV not reachable; sent Wake-on-LAN instead. " + res.message
                return res
            return _connect_error(exc, self.device.id)
        try:
            if not self.persistent:
                await asyncio.sleep(0.3)
            if action == "on":
                if remote.is_on:
                    return Result(True, "already on", self._state(remote))
                remote.send_key_command("POWER")
            elif action == "off":
                if not remote.is_on:
                    return Result(True, "already off", self._state(remote))
                remote.send_key_command("POWER")
            elif action == "power":
                remote.send_key_command("POWER")
            elif action == "launch":
                if not args:
                    return Result(False, "app required", hint=f"known: {', '.join(sorted(APP_LINKS))}")
                link = APP_LINKS.get(args[0].lower(), args[0])
                remote.send_launch_app_command(link)
            elif action == "key":
                if not args:
                    return Result(False, "keycode required")
                remote.send_key_command(args[0].upper())
            elif action == "text":
                remote.send_text(" ".join(args))
            elif action in NAV_KEYS:
                remote.send_key_command(NAV_KEYS[action])
            else:
                return self.unknown_action(action)
            await asyncio.sleep(0.05 if self.persistent else 0.8)
            return Result(True, f"{action} sent", self._state(remote))
        except Exception as exc:
            # a kept session can have died (TV rebooted, Wi-Fi dropped): reconnect once, then report
            if self.persistent and not _retry:
                self._drop_session()
                return await self.do(action, args, _retry=True)
            return _connect_error(exc, self.device.id)
        finally:
            self._release(remote)


def _connect_error(exc: Exception, device_id: str) -> Result:
    name = type(exc).__name__
    if "InvalidAuth" in name:
        return Result(False, "the TV no longer accepts our certificate", hint=f"pair again: rce pair {device_id} --force")
    if "CannotConnect" in name or "ConnectionClosed" in name or "OSError" in name or "Timeout" in name:
        return Result(False, f"cannot reach the TV ({name})", hint="TV off or in deep standby? Try 'on' (Wake-on-LAN) first.")
    return Result(False, f"unexpected reply from the TV ({name}: {exc})",
                  hint="Is this really an Android TV / Google TV? Check with 'rce show'; if it is, pair again with --force.")
