"""Apple TV / HomePod via pyatv.

Pairing is per protocol: Companion (apps, power, keyboard) and AirPlay (MRP tunnel for remote
keys and now-playing on tvOS 15+). Each shows a 4-digit PIN on the Apple TV screen, which the
user passes with `rce pair <dev> --pin 1234`. The resulting credential strings are stored in
~/.rce/devices.json. HomePods have no Companion service; AirPlay alone still gives playback.
"""
from __future__ import annotations

import asyncio

from .base import Action, Arg, BaseAdapter, PairContext, Result

APPS = {
    "netflix": "com.netflix.Netflix", "youtube": "com.google.ios.youtube", "prime": "com.amazon.aiv.AIVApp",
    "primevideo": "com.amazon.aiv.AIVApp", "disney": "com.disney.disneyplus", "disneyplus": "com.disney.disneyplus",
    "spotify": "com.spotify.client", "appletv": "com.apple.TVWatchList", "tv": "com.apple.TVWatchList",
    "music": "com.apple.TVMusic", "photos": "com.apple.TVPhotos", "settings": "com.apple.TVSettings",
    "plex": "com.plexapp.plex", "twitch": "tv.twitch", "arte": "tv.arte.plus7", "youtubemusic": "com.google.ios.youtubemusic",
    "infuse": "com.firecore.infuse", "appstore": "com.apple.TVAppStore", "podcasts": "com.apple.podcasts",
}

# Shared vocabulary -> pyatv RemoteControl coroutine names.
KEYS = {
    "menu": "menu", "home": "home", "select": "select", "ok": "select", "up": "up", "down": "down",
    "left": "left", "right": "right", "play_pause": "play_pause", "play": "play", "pause": "pause",
    "stop": "stop", "next": "next", "previous": "previous", "skip_forward": "skip_forward",
    "skip_backward": "skip_backward", "volume_up": "volume_up", "volume_down": "volume_down",
    "top_menu": "top_menu", "home_hold": "home_hold", "wakeup": "wakeup", "suspend": "suspend",
    "channel_up": "channel_up", "channel_down": "channel_down", "screensaver": "screensaver",
}
NAV_ACTIONS = ("menu", "home", "select", "ok", "up", "down", "left", "right", "play_pause", "play", "pause",
               "stop", "next", "previous", "skip_forward", "skip_backward", "volume_up", "volume_down")


class Adapter(BaseAdapter):
    name = "apple_tv"
    setup_hint = "Apple TV: Settings > AirPlay and HomeKit > Allow Access: 'Anyone on the Same Network'."
    udp_ports = [5353]
    label = "Apple TV"
    extra = "apple_tv"
    import_check = "pyatv"
    needs_pairing = True
    api_contract = [
        "await pyatv:scan(_, timeout, hosts)",
        "await pyatv:connect(_, _)",
        "await pyatv:pair(_, _, _, name)",
        "pyatv.const:Protocol.Companion",
        "pyatv.const:Protocol.AirPlay",
        "pyatv.const:Protocol.MRP",
        "pyatv.const:Protocol.RAOP",
        "pyatv.interface:BaseConfig.set_credentials(_, _)",
        "pyatv.interface:BaseConfig.get_service(_)",
        "pyatv.interface:BaseConfig.identifier",
        "pyatv.interface:BaseConfig.name",
        "pyatv.interface:AppleTV.close()",
        "pyatv.interface:AppleTV.power",
        "pyatv.interface:AppleTV.metadata",
        "pyatv.interface:AppleTV.remote_control",
        "pyatv.interface:AppleTV.apps",
        "pyatv.interface:AppleTV.keyboard",
        "await pyatv.interface:PairingHandler.begin()",
        "await pyatv.interface:PairingHandler.finish()",
        "pyatv.interface:PairingHandler.pin(_)",
        "await pyatv.interface:PairingHandler.close()",
        "pyatv.interface:PairingHandler.has_paired",
        "pyatv.interface:PairingHandler.service",
        "pyatv.interface:PairingHandler.device_provides_pin",
        "pyatv.interface:Power.power_state",
        "await pyatv.interface:Power.turn_on()",
        "await pyatv.interface:Power.turn_off()",
        "await pyatv.interface:Metadata.playing()",
        "pyatv.interface:Metadata.app",
        "await pyatv.interface:Apps.app_list()",
        "await pyatv.interface:Apps.launch_app(_)",
        "await pyatv.interface:Keyboard.text_set(_)",
        "pyatv.interface:Playing.device_state",
        "pyatv.interface:Playing.title",
        "pyatv.interface:Playing.artist",
        "pyatv.interface:Playing.album",
        "pyatv.interface:Playing.series_name",
        "pyatv.interface:Playing.position",
        "pyatv.interface:Playing.total_time",
        "pyatv.interface:App.name",
        "pyatv.interface:App.identifier",
        "await pyatv.interface:RemoteControl.menu()",
        "await pyatv.interface:RemoteControl.home()",
        "await pyatv.interface:RemoteControl.select()",
        "await pyatv.interface:RemoteControl.up()",
        "await pyatv.interface:RemoteControl.down()",
        "await pyatv.interface:RemoteControl.left()",
        "await pyatv.interface:RemoteControl.right()",
        "await pyatv.interface:RemoteControl.play_pause()",
        "await pyatv.interface:RemoteControl.play()",
        "await pyatv.interface:RemoteControl.pause()",
        "await pyatv.interface:RemoteControl.stop()",
        "await pyatv.interface:RemoteControl.next()",
        "await pyatv.interface:RemoteControl.previous()",
        "await pyatv.interface:RemoteControl.skip_forward()",
        "await pyatv.interface:RemoteControl.skip_backward()",
        "await pyatv.interface:RemoteControl.volume_up()",
        "await pyatv.interface:RemoteControl.volume_down()",
        "await pyatv.interface:RemoteControl.top_menu()",
        "await pyatv.interface:RemoteControl.home_hold()",
        "await pyatv.interface:RemoteControl.wakeup()",
        "await pyatv.interface:RemoteControl.suspend()",
        "await pyatv.interface:RemoteControl.channel_up()",
        "await pyatv.interface:RemoteControl.channel_down()",
        "await pyatv.interface:RemoteControl.screensaver()",
    ]

    def capabilities(self) -> list[Action]:
        nav = [Action(k, f"Remote: {KEYS[k].replace('_', ' ')}") for k in NAV_ACTIONS]
        return [
            Action("status", "Power state, what is playing, current app"),
            Action("on", "Wake up / turn on"),
            Action("off", "Put to sleep"),
            Action("key", "Press a remote key", [Arg("name", ", ".join(KEYS))]),
            Action("launch", "Open an app", [Arg("app", "netflix, youtube, prime, disney, spotify ... or a bundle id")]),
            Action("apps", "List installed apps (Companion)"),
            Action("text", "Type text into the focused field", [Arg("text")]),
            *nav,
        ]

    # ---- connection -------------------------------------------------------------------
    def is_paired(self) -> bool:
        return bool(self.creds.get("companion") or self.creds.get("airplay") or self.creds.get("mrp"))

    async def _config(self):
        self.require()
        import pyatv
        loop = asyncio.get_running_loop()
        found = await pyatv.scan(loop, timeout=5, hosts=[self.device.ip])
        if not found:
            raise ConnectionError("no Apple TV answered at this address")
        conf = found[0]
        from pyatv.const import Protocol
        for key, proto in (("companion", Protocol.Companion), ("airplay", Protocol.AirPlay), ("mrp", Protocol.MRP),
                           ("raop", Protocol.RAOP)):
            if self.creds.get(key):
                conf.set_credentials(proto, self.creds[key])
        return conf

    async def _connect(self):
        if not self.is_paired():
            raise PermissionError("not paired")
        import pyatv
        conf = await self._config()
        return await asyncio.wait_for(pyatv.connect(conf, asyncio.get_running_loop()), 15)

    @staticmethod
    def _close(atv) -> None:
        try:
            atv.close()
        except Exception:
            pass

    # ---- pairing ----------------------------------------------------------------------
    async def pair(self, ctx: PairContext) -> Result:
        try:
            conf = await self._config()
        except Exception as exc:
            return Result(False, f"could not find the Apple TV: {exc}",
                          hint="Is it awake and on the same network? Bonjour (mDNS) must not be blocked.")
        import pyatv
        from pyatv.const import Protocol
        loop = asyncio.get_running_loop()
        got: dict[str, str] = {}
        errors: list[str] = []
        for key, proto in (("companion", Protocol.Companion), ("airplay", Protocol.AirPlay)):
            if conf.get_service(proto) is None:
                continue
            try:
                handler = await pyatv.pair(conf, proto, loop, name="rce")
            except Exception as exc:
                errors.append(f"{proto.name}: {type(exc).__name__}: {exc}")
                continue
            try:
                await asyncio.wait_for(handler.begin(), 20)
                if handler.device_provides_pin:
                    pin = await ctx.get_pin(f"{proto.name}: a 4-digit PIN is shown on '{conf.name}'. "
                                            f"Submit it with: rce pair {self.device.id} --pin <code>")
                    if not pin:
                        errors.append(f"{proto.name}: no PIN received before the timeout")
                        continue
                    handler.pin(int(pin) if pin.isdigit() else pin)
                else:
                    handler.pin(1234)
                    ctx.report("waiting_confirm", f"{proto.name}: enter 1234 on the Apple TV if it asks for a code")
                await asyncio.wait_for(handler.finish(), 30)
                if handler.has_paired and handler.service.credentials:
                    got[key] = handler.service.credentials
                else:
                    errors.append(f"{proto.name}: pairing did not complete")
            except Exception as exc:
                errors.append(f"{proto.name}: {type(exc).__name__}: {exc}")
            finally:
                try:
                    await handler.close()
                except Exception:
                    pass
        if not got:
            return Result(False, "pairing failed", {"errors": errors},
                          hint="Wake the Apple TV, run the pairing again and read the PIN carefully.")
        self.save_creds(**got, identifier=conf.identifier, name=conf.name)
        msg = f"paired {', '.join(sorted(got))} with {conf.name}"
        if errors:
            msg += f" (skipped: {'; '.join(errors)})"
        return Result(True, msg, {"protocols": sorted(got), "identifier": conf.identifier, "errors": errors})

    # ---- state ------------------------------------------------------------------------
    async def _state(self, atv) -> dict:
        state: dict = {}
        try:
            state["power"] = atv.power.power_state.name.lower()
            state["on"] = state["power"] == "on"
        except Exception:
            pass
        try:
            playing = await asyncio.wait_for(atv.metadata.playing(), 6)
            state.update(device_state=playing.device_state.name.lower(), title=playing.title, artist=playing.artist,
                         album=playing.album, series=playing.series_name, position_s=playing.position,
                         duration_s=playing.total_time)
        except Exception:
            pass
        try:
            app = atv.metadata.app
            if app:
                state.update(app=app.name, app_id=app.identifier)
        except Exception:
            pass
        return state

    async def status(self) -> Result:
        try:
            atv = await self._connect()
        except PermissionError:
            return Result(False, "not paired", hint=f"rce pair {self.device.id}")
        except Exception as exc:
            return self._connect_error(exc)
        try:
            return Result(True, "ok", await self._state(atv))
        finally:
            self._close(atv)

    # ---- actions ----------------------------------------------------------------------
    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        try:
            atv = await self._connect()
        except PermissionError:
            return Result(False, "not paired", hint=f"rce pair {self.device.id}")
        except Exception as exc:
            return self._connect_error(exc)
        try:
            return await self._run(atv, action, args)
        except Exception as exc:
            return Result(False, f"{type(exc).__name__}: {exc}",
                          hint="Some features need the Companion credential; pair again with --force if it is missing.")
        finally:
            self._close(atv)

    async def _run(self, atv, action: str, args: list[str]) -> Result:
        if action == "on":
            await atv.power.turn_on()
        elif action == "off":
            await atv.power.turn_off()
        elif action == "key":
            if not args or args[0].lower() not in KEYS:
                return Result(False, "key name required", hint=f"known: {', '.join(KEYS)}")
            await getattr(atv.remote_control, KEYS[args[0].lower()])()
        elif action == "launch":
            if not args:
                return Result(False, "app required", hint=f"known: {', '.join(sorted(APPS))}")
            target = APPS.get(args[0].lower())
            if target is None and "." not in args[0]:
                apps = await atv.apps.app_list()
                match = next((a for a in apps if a.name and args[0].lower() in a.name.lower()), None)
                target = match.identifier if match else None
            if target is None:
                return Result(False, f"unknown app '{args[0]}'", hint="use 'apps' to list installed apps or pass a bundle id")
            await atv.apps.launch_app(target)
            return Result(True, f"launched {args[0]} ({target})", {"app_id": target})
        elif action == "apps":
            apps = await atv.apps.app_list()
            items = sorted(({"name": a.name, "id": a.identifier} for a in apps), key=lambda a: (a["name"] or ""))
            return Result(True, f"{len(items)} apps", {"apps": items})
        elif action == "text":
            if not args:
                return Result(False, "text required")
            await atv.keyboard.text_set(" ".join(args))
            return Result(True, "text entered")
        elif action in KEYS:
            await getattr(atv.remote_control, KEYS[action])()
        else:
            return self.unknown_action(action)
        await asyncio.sleep(0.5)
        return Result(True, f"{action} done", await self._state(atv))

    def _connect_error(self, exc: Exception) -> Result:
        name = type(exc).__name__
        if "Auth" in name or "Pairing" in name:
            return Result(False, "the Apple TV rejected our credentials", hint=f"pair again: rce pair {self.device.id} --force")
        return Result(False, f"cannot reach the Apple TV ({name}: {exc})",
                      hint="Deep sleep? Press a button on the Siri remote or try 'on'.")
