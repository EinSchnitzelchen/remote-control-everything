"""Android TV / Fire TV over ADB (TCP 5555) via the `androidtv` library (pure-Python adb-shell).

The user enables Developer options > ADB/USB debugging on the device. Pairing generates an RSA
key pair in ~/.rce/certs/ and connects; the device shows "Allow USB debugging?" and the user
ticks "Always allow". Fire TV sticks stay reachable in sleep, so `on` works over ADB.
"""
from __future__ import annotations

import asyncio
import re
import time

from .base import Action, Arg, BaseAdapter, PairContext, Result

APPS = {
    "netflix": "com.netflix.ninja", "youtube": "com.google.android.youtube.tv", "prime": "com.amazon.amazonvideo.livingroom",
    "primevideo": "com.amazon.amazonvideo.livingroom", "disney": "com.disney.disneyplus", "disneyplus": "com.disney.disneyplus",
    "spotify": "com.spotify.tv.android", "plex": "com.plexapp.android", "twitch": "tv.twitch.android.app",
    "kodi": "org.xbmc.kodi", "vlc": "org.videolan.vlc", "youtubemusic": "com.google.android.youtube.tvmusic",
    "appletv": "com.apple.atve.androidtv.appletv", "settings": "com.android.tv.settings", "arte": "tv.arte.plus7",
    "zdf": "com.zdf.android.mediathek", "ard": "de.swr.avp.ard.tv", "dazn": "com.dazn", "joyn": "de.prosiebensat1digital.seventv",
    "magentatv": "de.telekom.magentatv.tv", "waipu": "de.exaring.waipu.firetv.live", "wow": "de.sky.bw",
}
# Fire OS ships different packages for a few services.
FIRE_APPS = {"youtube": "com.amazon.firetv.youtube", "prime": "com.amazon.avod", "primevideo": "com.amazon.avod",
             "appletv": "com.apple.atve.amazon.appletv", "settings": "com.amazon.tv.settings"}

# Shared vocabulary -> AndroidTVAsync coroutine names.
NAV = {
    "home": "home", "back": "back", "up": "up", "down": "down", "left": "left", "right": "right", "ok": "enter",
    "menu": "menu", "volume_up": "volume_up", "volume_down": "volume_down", "mute": "mute_volume",
    "play": "media_play", "pause": "media_pause", "stop": "media_stop", "play_pause": "media_play_pause",
    "next": "media_next_track", "previous": "media_previous_track", "sleep": "sleep",
}

PAIR_TIMEOUT = 90.0


class Adapter(BaseAdapter):
    name = "androidtv_adb"
    setup_hint = 'On the device: Settings > Developer options > ADB debugging (Fire TV: My Fire TV > Developer options). Developer options appear after tapping the build number 7 times.'
    ports = [5555]
    label = "Android TV / Fire TV (ADB)"
    extra = "androidtv_adb"
    import_check = "androidtv"
    needs_pairing = True
    api_contract = [
        "adb_shell.auth.keygen:keygen(_)",
        "await androidtv.setup_async:setup(_, _, adbkey, auth_timeout_s, transport_timeout_s, log_errors)",
        "androidtv.androidtv.androidtv_async:AndroidTVAsync(_, _, adbkey)",
        "androidtv.androidtv.androidtv_async:AndroidTVAsync.available",
        "androidtv.androidtv.androidtv_async:AndroidTVAsync.device_properties  #instance",
        "androidtv.androidtv.androidtv_async:AndroidTVAsync.installed_apps  #instance",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.adb_connect(log_errors, auth_timeout_s, transport_timeout_s)",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.adb_close()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.adb_shell(_)",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.get_device_properties()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.update(get_running_apps)",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.turn_on()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.turn_off()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.power()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.launch_app(_)",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.stop_app(_)",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.get_installed_apps()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.running_apps()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.home()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.back()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.up()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.down()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.left()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.right()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.enter()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.menu()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.volume_up()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.volume_down()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.mute_volume()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.media_play()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.media_pause()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.media_stop()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.media_play_pause()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.media_next_track()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.media_previous_track()",
        "await androidtv.androidtv.androidtv_async:AndroidTVAsync.sleep()",
        "await androidtv.firetv.firetv_async:FireTVAsync.update(get_running_apps)",
        "await androidtv.firetv.firetv_async:FireTVAsync.adb_close()",
        "androidtv.firetv.firetv_async:FireTVAsync.device_properties  #instance",
        "androidtv.firetv.firetv_async:FireTVAsync.installed_apps  #instance",
        "androidtv.firetv.firetv_async:FireTVAsync.available",
    ]

    def capabilities(self) -> list[Action]:
        nav = [Action(k, f"Send {v.replace('_', ' ')}") for k, v in NAV.items()]
        return [
            Action("status", "Power/playback state, current app, volume"),
            Action("on", "Wake the device"),
            Action("off", "Put the device to sleep"),
            Action("power", "Toggle power (KEYCODE_POWER)"),
            Action("key", "Send an Android key event", [Arg("code", "KEYCODE_* name, short name (HOME, DPAD_UP) or number")]),
            Action("launch", "Open an app", [Arg("app", "netflix, youtube, prime, disney, spotify ... or a package name")]),
            Action("apps", "List installed (third-party) and running apps"),
            Action("stop_app", "Force-stop an app", [Arg("app", "friendly name or package")]),
            Action("shell", "Run an ADB shell command on the device", [Arg("command")], confirm=True),
            *nav,
        ]

    # ---- keys / connection -------------------------------------------------------------
    def _key_path(self):
        cert, _ = self.cert_paths()
        return cert.parent / f"{self.device.id}-{self.name}.adbkey"

    def is_paired(self) -> bool:
        return bool(self.creds.get("paired")) and self._key_path().exists()

    async def _ensure_key(self) -> str:
        path = self._key_path()
        if not path.exists():
            from adb_shell.auth.keygen import keygen
            path.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.get_running_loop().run_in_executor(None, keygen, str(path))
        return str(path)

    def _port(self) -> int:
        return int(self.creds.get("port") or self.device.extra.get("adb_port") or 5555)

    async def _device(self, auth_timeout: float = 10.0):
        """Connect and return an AndroidTVAsync/FireTVAsync, or raise ConnectionError."""
        self.require()
        from androidtv.setup_async import setup
        key = await self._ensure_key()
        tv = await asyncio.wait_for(
            setup(self.device.ip, self._port(), adbkey=key, auth_timeout_s=auth_timeout,
                  transport_timeout_s=3.0, log_errors=False), auth_timeout + 15)
        if not tv.available:
            raise ConnectionError("ADB connection failed")
        return tv

    async def _connected(self):
        if not self.is_paired():
            raise PermissionError("not paired")
        return await self._device()

    # ---- pairing ----------------------------------------------------------------------
    async def pair(self, ctx: PairContext) -> Result:
        self.require()
        from androidtv.androidtv.androidtv_async import AndroidTVAsync
        key = await self._ensure_key()
        tv = AndroidTVAsync(self.device.ip, self._port(), adbkey=key)
        ctx.report("waiting_confirm", f"On '{self.device.name}' choose 'Always allow' in the 'Allow USB debugging?' dialog")
        deadline = time.monotonic() + PAIR_TIMEOUT
        connected = False
        while time.monotonic() < deadline:
            try:
                connected = await tv.adb_connect(log_errors=False, auth_timeout_s=30.0, transport_timeout_s=3.0)
            except Exception:
                connected = False
            if connected:
                break
            await asyncio.sleep(2)
        if not connected:
            return Result(False, "the device did not accept the ADB connection within 90 s",
                          hint="Enable Developer options > USB/ADB debugging (Fire TV: My Fire TV > Developer options > "
                               "ADB debugging), then run the pairing again and confirm the dialog on screen.")
        try:
            props = await asyncio.wait_for(tv.get_device_properties(), 15)
        except Exception:
            props = {}
        finally:
            await tv.adb_close()
        self.save_creds(paired=True, port=self._port(), manufacturer=props.get("manufacturer"),
                        model=props.get("model"), serial=props.get("serialno"))
        if props.get("ethmac") and not self.device.mac:
            self.device.mac = props["ethmac"]
            self.inventory.save()
        return Result(True, f"paired with {props.get('manufacturer', '')} {props.get('model', self.device.name)}".strip(),
                      {"manufacturer": props.get("manufacturer"), "model": props.get("model")})

    # ---- state ------------------------------------------------------------------------
    async def _state(self, tv, running: bool = False) -> dict:
        update = await asyncio.wait_for(tv.update(get_running_apps=running), 15)
        if len(update) == 4:             # FireTVAsync: (state, app, running_apps, hdmi_input)
            state, app, running_apps, hdmi = update
            audio_out = muted = volume = None
        else:                            # AndroidTVAsync: (state, app, running_apps, audio_out, muted, volume, hdmi)
            state, app, running_apps, audio_out, muted, volume, hdmi = update
        return {"state": state, "on": state not in ("off", None), "app": app, "running_apps": running_apps if running else None,
                "volume": round(volume * 100) if isinstance(volume, (int, float)) else None, "muted": muted,
                "audio_output": audio_out, "hdmi_input": hdmi,
                "manufacturer": tv.device_properties.get("manufacturer"), "model": tv.device_properties.get("model")}

    async def status(self) -> Result:
        try:
            tv = await self._connected()
        except PermissionError:
            return Result(False, "not paired", hint=f"rce pair {self.device.id}")
        except Exception as exc:
            return self._connect_error(exc)
        try:
            return Result(True, "ok", await self._state(tv))
        except Exception as exc:
            return Result(False, f"connected, but the state could not be read ({type(exc).__name__}: {exc})",
                          hint="Is the device awake? Try 'on' first.")
        finally:
            try:
                await asyncio.wait_for(tv.adb_close(), 5)
            except Exception:
                pass

    # ---- actions ----------------------------------------------------------------------
    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        try:
            tv = await self._connected()
        except PermissionError:
            return Result(False, "not paired", hint=f"rce pair {self.device.id}")
        except Exception as exc:
            if action == "on" and self.device.mac:
                from .wol import Adapter as Wol
                res = await Wol(self.device, self.inventory).do("wake", [])
                res.message = "ADB not reachable; sent Wake-on-LAN instead. " + res.message
                return res
            return self._connect_error(exc)
        try:
            return await self._run(tv, action, args)
        except Exception as exc:
            return Result(False, f"the device did not complete '{action}' ({type(exc).__name__}: {exc})",
                          hint="Is the device still awake and ADB debugging enabled? Try 'on' first, or pair again with --force.")
        finally:
            try:
                await asyncio.wait_for(tv.adb_close(), 5)
            except Exception:
                pass

    def _package(self, tv, name: str) -> str:
        if _is_package(name):
            return name
        low = name.lower()
        if tv.device_properties.get("manufacturer") == "Amazon" and low in FIRE_APPS:
            return FIRE_APPS[low]
        if low in APPS:
            return APPS[low]
        match = next((p for p in (tv.installed_apps or []) if low in p.lower()), None)
        return match or name

    async def _run(self, tv, action: str, args: list[str]) -> Result:
        if action == "on":
            await tv.turn_on()
        elif action == "off":
            await tv.turn_off()
        elif action == "power":
            await tv.power()
        elif action == "key":
            if not args:
                return Result(False, "key code required", hint="e.g. HOME, DPAD_CENTER, KEYCODE_MEDIA_PLAY_PAUSE or 26")
            code = args[0].upper()
            if not code.isdigit() and not code.startswith("KEYCODE_"):
                code = f"KEYCODE_{code}"
            await tv.adb_shell(f"input keyevent {code}")
        elif action == "launch":
            if not args:
                return Result(False, "app required", hint=f"known: {', '.join(sorted(APPS))}")
            pkg = self._package(tv, args[0])
            await tv.launch_app(pkg)
            await asyncio.sleep(1.5)
            return Result(True, f"launched {pkg}", await self._state(tv))
        elif action == "stop_app":
            if not args:
                return Result(False, "app required")
            pkg = self._package(tv, args[0])
            await tv.stop_app(pkg)
            return Result(True, f"stopped {pkg}", await self._state(tv))
        elif action == "apps":
            installed = await tv.get_installed_apps()
            running = await tv.running_apps()
            return Result(True, f"{len(installed or [])} installed apps",
                          {"installed": sorted(installed or []), "running": running or []})
        elif action == "shell":
            if not args:
                return Result(False, "command required")
            out = await asyncio.wait_for(tv.adb_shell(" ".join(args)), 30)
            return Result(True, "command executed", {"output": (out or "").strip()})
        elif action in NAV:
            await getattr(tv, NAV[action])()
        else:
            return self.unknown_action(action)
        await asyncio.sleep(0.8)
        return Result(True, f"{action} done", await self._state(tv))

    def _connect_error(self, exc: Exception) -> Result:
        return Result(False, f"cannot connect over ADB ({type(exc).__name__})",
                      hint="Is ADB debugging still enabled and the device awake? If it shows the 'Allow USB debugging' "
                           f"dialog again, run: rce pair {self.device.id} --force")


def _is_package(text: str) -> bool:
    return bool(re.fullmatch(r"[a-zA-Z][\w]*(\.[a-zA-Z][\w]*)+", text))
