"""Amazon Echo / Alexa devices, through the Amazon cloud.

Echo devices have no local control interface: the only open port (55443) wants a client
certificate that only Amazon's own services hold. What the Alexa app can do, it does through
Amazon's servers, and so does this adapter, with the `aioamazondevices` library (the one Home
Assistant's "Alexa Devices" integration uses). That makes it a CLOUD adapter:

  - every command goes PC -> Amazon -> Echo; it needs internet and the user's Amazon account
  - the interface is the Alexa app's, not a published API; Amazon can change or block it
  - it is refused until the user agreed (`rce cloud allow alexa`, see rce/cloud.py and SKILL.md rule 3)

Login (the form on the Echo's page in the phone remote, or `rce login alexa` in the user's own terminal): e-mail, password and the 6-digit code of an
authenticator app (Amazon two-step verification must use an app; SMS codes do not work here).
The password is used for that one request. Stored in the OS credential store: the tokens and
cookies Amazon issued for this "device registration", and the account's device list.

The library needs Python 3.13+, so it lives in its own environment (scripts/.venv-alexa) and this
adapter talks to rce/sidecars/alexa_helper.py running there (see rce/sidecar.py).

A device found on the LAN is tied to a device of the Amazon account by name (`link`); with a
single Echo on both sides that happens by itself.
"""
from __future__ import annotations

import re
import time
from typing import Any

from .. import cloud, sidecar
from .base import Action, Arg, BaseAdapter, Result

SIDECAR = "alexa"
LOGIN_HINT = ("the user logs in on the Echo's page in the phone remote, or runs `rce login alexa` in "
              "their own terminal")
_MEDIA = {"play": "play", "pause": "pause", "stop": "stop", "next": "next", "previous": "previous"}
_ERRORS = {
    "CannotAuthenticate": ("Amazon did not accept the login", LOGIN_HINT + " again (password, or the code expired)"),
    "CannotConnect": ("Amazon's servers could not be reached", "check the internet connection, then try again"),
    "CannotRetrieveData": ("Amazon answered, but not with usable data",
                           "try again in a minute; if it stays, Amazon changed something: `rce report`"),
    "CannotRegisterDevice": ("Amazon refused to register this login", LOGIN_HINT + " again"),
    "WrongMethod": ("the stored login is incomplete", LOGIN_HINT + " again"),
    "NoOnlineDevicesError": ("no device of this Amazon account is online",
                             "check that the Echo has power and Wi-Fi (Alexa app)"),
    "MissingCountryError": ("Amazon did not say which country this account belongs to", LOGIN_HINT + " again"),
    "InvalidInputError": (None, "check the value and try again"),
    "LookupError": (None, "`devices`, `routines` list what this account has"),
}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


class Adapter(BaseAdapter):
    name = "alexa"
    label = "Amazon Echo / Alexa (via the Amazon cloud)"
    extra = "alexa"
    sidecar = SIDECAR                 # library lives in scripts/.venv-alexa, see requirements-alexa.txt
    needs_login = True
    login_key = "alexa"
    maturity = "mock"                 # helper tested against a stand-in library; no real account yet
    cloud = {
        "use": "control",
        "provider": "Amazon (Alexa)",
        "official": False,
        "why": "Echo devices have no local control interface.",
        "summary": ("Echo devices cannot be controlled inside the home network. Commands would go from this PC "
                    "to Amazon's servers and from there to the Echo, the same way the Alexa app works, so it needs "
                    "internet. rce signs in to the Amazon account once (e-mail, password and the code of an "
                    "authenticator app, typed by the user themselves in the phone remote's form or in their own "
                    "terminal, never in chat) and keeps the sign-in tokens "
                    "Amazon issues, not the password. Amazon lists this as a device in the account, where it can "
                    "be removed at any time. This is the Alexa app's interface, not an official public one: "
                    "Amazon may change it, ask for a new login, or object to it."),
        "needs": "Amazon account with two-step verification through an authenticator app",
    }
    api_contract = [
        "aiohttp:ClientSession()",
        "await aiohttp:ClientSession.close()",
        "aioamazondevices.api:AmazonEchoApi(_, _, _, save_data, login_data)",
        "aioamazondevices.structures:AmazonSaveDataConfig(path)",
        "aioamazondevices.api:AmazonEchoApi.login",
        "aioamazondevices.api:AmazonEchoApi.domain",
        "aioamazondevices.api:AmazonEchoApi.routines",
        "aioamazondevices.api:AmazonEchoApi.music_providers",
        "aioamazondevices.api:AmazonEchoApi.on_volume_state_event  #instance",
        "aioamazondevices.api:AmazonEchoApi.on_media_state_event  #instance",
        "aioamazondevices.api:AmazonEchoApi.on_dnd_event  #instance",
        "aiosignal:Signal.freeze()",
        "await aioamazondevices.login:AmazonLogin.login_mode_interactive(_)",
        "await aioamazondevices.login:AmazonLogin.login_mode_stored_data()",
        "await aioamazondevices.api:AmazonEchoApi.get_devices_data()",
        "await aioamazondevices.api:AmazonEchoApi.sync_media_state()",
        "await aioamazondevices.api:AmazonEchoApi.sync_dnd_state()",
        "await aioamazondevices.api:AmazonEchoApi.update_routines()",
        "await aioamazondevices.api:AmazonEchoApi.call_routine(_)",
        "await aioamazondevices.api:AmazonEchoApi.set_default_device(_)",
        "await aioamazondevices.api:AmazonEchoApi.call_alexa_speak(_, _)",
        "await aioamazondevices.api:AmazonEchoApi.call_alexa_announcement(_, _)",
        "await aioamazondevices.api:AmazonEchoApi.call_alexa_text_command(_, _)",
        "await aioamazondevices.api:AmazonEchoApi.call_alexa_sound(_, _)",
        "await aioamazondevices.api:AmazonEchoApi.call_alexa_music(_, _, _)",
        "await aioamazondevices.api:AmazonEchoApi.set_device_volume(_, _)",
        "await aioamazondevices.api:AmazonEchoApi.set_do_not_disturb(_, _)",
        "await aioamazondevices.api:AmazonEchoApi.send_media_command(_, _)",
        "aioamazondevices.structures:AmazonMediaControls.Play",
        "aioamazondevices.structures:AmazonMediaControls.Pause",
        "aioamazondevices.structures:AmazonMediaControls.Stop",
        "aioamazondevices.structures:AmazonMediaControls.Next",
        "aioamazondevices.structures:AmazonMediaControls.Previous",
        "aioamazondevices.structures:AmazonDevice.serial_number",
        "aioamazondevices.structures:AmazonDevice.account_name",
        "aioamazondevices.structures:AmazonDevice.device_family",
        "aioamazondevices.structures:AmazonDevice.device_type",
        "aioamazondevices.structures:AmazonDevice.model",
        "aioamazondevices.structures:AmazonDevice.online",
        "aioamazondevices.structures:AmazonDevice.voice_control_supported",
        "aioamazondevices.structures:AmazonDevice.media_player_supported",
        "aioamazondevices.structures:AmazonVolumeState.volume",
        "aioamazondevices.structures:AmazonVolumeState.is_muted",
        "aioamazondevices.structures:AmazonMediaState.player_state",
        "aioamazondevices.structures:AmazonMediaState.now_playing_title",
        "aioamazondevices.structures:AmazonMediaState.now_playing_line1",
        "aioamazondevices.structures:AmazonMediaState.now_playing_line2",
        "aioamazondevices.structures:AmazonMusicProvider.provider_name",
        "aioamazondevices.structures:AmazonMusicProvider.default_provider",
    ]

    # ---- environment ---------------------------------------------------------------------------
    @classmethod
    def dependency_missing(cls) -> str | None:
        return None if sidecar.ready(SIDECAR) else "aioamazondevices"

    @staticmethod
    def _home() -> str:
        from .. import inventory
        home = inventory.RCE_HOME / "alexa"
        home.mkdir(parents=True, exist_ok=True)
        return str(home)

    # ---- login -----------------------------------------------------------------------------------
    login_fields = [
        {"name": "email", "label": "Amazon e-mail", "secret": False},
        {"name": "password", "label": "Amazon password (not stored)", "secret": True},
        {"name": "otp", "label": "6-digit code from your authenticator app", "secret": False, "numeric": True},
    ]

    @classmethod
    def login_with(cls, values: dict[str, str]) -> tuple[bool, str]:
        if cloud.blocked(cls):
            return False, ("Cloud control through Amazon has not been agreed yet. "
                           "Run `rce cloud allow alexa` first (it explains what that means).")
        email, password = values.get("email", "").strip(), values.get("password", "")
        otp = re.sub(r"\s+", "", values.get("otp", ""))
        if not email or not password:
            return False, "e-mail and password are both needed"
        if not re.fullmatch(r"\d{6}", otp):
            return False, ("The code must be the 6 digits your authenticator app shows for Amazon. Amazon's "
                           "two-step verification has to use an authenticator app for this (codes by SMS do not "
                           "work): Amazon account > Login & security > Two-step verification.")
        car = sidecar.shared(SIDECAR)
        try:
            answer = car.request("login", timeout=120, email=email, password=password, otp=otp, home=cls._home())
        except sidecar.SidecarMissing:
            return False, "The Alexa library is not installed yet: run `rce setup alexa`."
        except sidecar.SidecarError as exc:
            return False, f"The login helper failed: {exc}"
        if not answer.get("ok"):
            text, hint = _ERRORS.get(answer.get("error"), (None, None))
            detail = text or answer.get("message") or answer.get("error") or "unknown error"
            if answer.get("error") == "CannotAuthenticate":
                detail += (". Check the password and use a fresh code. Amazon sometimes asks to approve a new "
                           "sign-in by e-mail or in the app first: approve it, then run the login again.")
            return False, f"Login failed: {detail}"
        devices = answer.get("devices") or []
        cls.store_login({"email": email, "login_data": answer.get("login_data") or {}, "devices": devices,
                         "domain": answer.get("domain"), "fetched": int(time.time())})
        car.state["opened"] = True
        names = ", ".join(d["name"] for d in devices if d.get("voice")) or "none that can speak"
        return True, f"logged in to {answer.get('domain') or 'Amazon'}; {len(devices)} device(s) in the account: {names}"

    # ---- session -----------------------------------------------------------------------------
    def _absorb(self, answer: dict[str, Any], stored: dict[str, Any]) -> None:
        """Keep what the helper refreshed: Amazon rotates tokens, and the device list may have changed."""
        changed = False
        if isinstance(answer.get("login_data"), dict) and answer["login_data"] != stored.get("login_data"):
            stored["login_data"], changed = answer["login_data"], True
        if isinstance(answer.get("devices"), list) and answer["devices"] != stored.get("devices"):
            stored["devices"], changed = answer["devices"], True
        if changed:
            try:
                self.store_login(stored)
            except Exception:
                pass

    def _failure(self, answer: dict[str, Any]) -> Result:
        error = answer.get("error") or "error"
        text, hint = _ERRORS.get(error, (None, None))
        return Result(False, text or answer.get("message") or error,
                      hint=hint or "try again; `rce diagnose` shows where it breaks", data={"error": error})

    async def _request(self, op: str, timeout: float = 45.0, **fields: Any) -> dict[str, Any] | Result:
        """One helper request inside an open session. Returns the answer dict, or a failed Result."""
        if cloud.blocked(type(self)):
            return Result(False, "cloud control through Amazon has not been agreed with the user yet",
                          hint="explain what it means (rce capabilities), then `rce cloud allow alexa`")
        try:
            stored = self.load_login()
        except Exception as exc:
            return Result(False, f"could not read the stored login ({type(exc).__name__})", hint="rce doctor")
        if not stored or not stored.get("login_data"):
            return Result(False, "not logged in to Amazon", hint=LOGIN_HINT)
        car = sidecar.shared(SIDECAR)
        try:
            if not (car.running() and car.state.get("opened")):
                opened = await car.arequest("open", timeout=60, email=stored.get("email") or "",
                                            login_data=stored["login_data"], home=self._home())
                self._absorb(opened, stored)
                if not opened.get("ok"):
                    return self._failure(opened)
                car.state["opened"] = True
            answer = await car.arequest(op, timeout=timeout, **fields)
        except sidecar.SidecarMissing:
            return Result(False, "the Alexa library is not installed", hint="rce setup alexa")
        except sidecar.SidecarError as exc:
            return Result(False, str(exc), hint="try again; if it repeats: rce doctor --deep")
        self._absorb(answer, stored)
        if not answer.get("ok"):
            if answer.get("error") == "CannotAuthenticate":
                car.state.pop("opened", None)
            return self._failure(answer)
        return answer

    # ---- which account device is this? -------------------------------------------------------------
    def _account_devices(self) -> list[dict[str, Any]]:
        try:
            return list((self.load_login() or {}).get("devices") or [])
        except Exception:
            return []

    def _linked_elsewhere(self) -> set[str]:
        taken = set()
        for other in self.inventory.devices.values():
            if other.id != self.device.id:
                serial = ((other.extra.get("creds") or {}).get(self.name) or {}).get("serial")
                if serial:
                    taken.add(serial)
        return taken

    def _guess(self) -> dict[str, Any] | None:
        """The account device this LAN device most plausibly is, or None when that is not clear."""
        free = [d for d in self._account_devices() if d.get("voice") and d["serial"] not in self._linked_elsewhere()]
        if not free:
            return None
        mdns = self.device.extra.get("mdns") or {}
        own = [self.device.name, *self.device.hostnames, *(p.get("_instance", "") for p in mdns.values())]
        own_norm = [n for n in (_norm(x) for x in own) if len(n) >= 3]
        hits = [d for d in free if len(_norm(d["name"])) >= 3
                and any(_norm(d["name"]) in o or o in _norm(d["name"]) for o in own_norm)]
        if len(hits) == 1:
            return hits[0]
        echoes_here = [d for d in self.inventory.devices.values() if self.name in d.adapters]
        if len(free) == 1 and len(echoes_here) <= 1:
            return free[0]
        return None

    def _target(self) -> tuple[str, str] | Result:
        serial = self.creds.get("serial")
        if serial:
            return serial, self.creds.get("name") or "Echo"
        guess = self._guess()
        if guess:
            self.save_creds(serial=guess["serial"], name=guess["name"])
            return guess["serial"], guess["name"]
        names = [d["name"] for d in self._account_devices() if d.get("voice")]
        if not names:
            return Result(False, "the Amazon account lists no Echo device", hint=LOGIN_HINT + " to refresh the list")
        return Result(False, "not known yet which Echo of the Amazon account this is",
                      hint=f"rce do {self.device.id} link \"<name>\"  - one of: " + ", ".join(names),
                      data={"devices": names})

    def _find(self, wanted: str) -> dict[str, Any] | None:
        devices = self._account_devices()
        w = _norm(wanted)
        exact = [d for d in devices if _norm(d["name"]) == w]
        if exact:
            return exact[0]
        partial = [d for d in devices if w and w in _norm(d["name"])]
        return partial[0] if len(partial) == 1 else None

    # ---- contract -----------------------------------------------------------------------------
    def capabilities(self) -> list[Action]:
        text = [Arg("text", "what to say")]
        return [
            Action("status", "online, volume, do-not-disturb and what is playing"),
            Action("speak", "say a text on this Echo", text),
            Action("announce", "announce a text on all Echos of the account (with chime)", text),
            Action("ask", "send a request as if spoken to Alexa, e.g. 'turn on the kitchen light' "
                          "(reaches everything linked in the Alexa app)", [Arg("text", "the request, without 'Alexa'")]),
            Action("volume", "set the volume", [Arg("level", "0-100")]),
            Action("volume_up", "volume +10"),
            Action("volume_down", "volume -10"),
            Action("play", "resume playback"),
            Action("pause", "pause playback"),
            Action("stop", "stop playback and whatever Alexa is doing"),
            Action("next", "next track"),
            Action("previous", "previous track"),
            Action("music", "play music by search phrase", [Arg("phrase", "artist, title, station ..."),
                                                            Arg("provider", "music service; default: the account's", False)]),
            Action("routine", "run an Alexa routine by name", [Arg("name", "routine name as in the Alexa app")]),
            Action("routines", "list the account's Alexa routines"),
            Action("do_not_disturb", "switch do-not-disturb", [Arg("state", "on or off", True, ["on", "off"])]),
            Action("devices", "list the devices of the Amazon account"),
            Action("link", "say which device of the Amazon account this one is", [Arg("name", "name in the Alexa app")]),
        ]

    async def status(self) -> Result:
        target = self._target() if not cloud.blocked(type(self)) and self.is_logged_in() else None
        if isinstance(target, Result):
            return target
        answer = await self._request("state", serial=target[0] if target else "")
        if isinstance(answer, Result):
            return answer
        state = dict(answer.get("state") or {})
        state.pop("serial", None)                     # an account identifier; nothing the user needs to see
        state["via"] = "Amazon cloud"
        if not state.get("online"):
            return Result(False, f"{state.get('name', 'the Echo')} is offline according to Amazon", state,
                          hint="check power and Wi-Fi of the Echo (the Alexa app shows the same)")
        bits = [f"volume {state['volume']}" if state.get("volume") is not None else None,
                "do not disturb" if state.get("do_not_disturb") else None,
                f"playing {state['title']}" if state.get("title") and state.get("player_state") == "PLAYING" else None]
        return Result(True, f"{state.get('name')}: online" + "".join(f", {b}" for b in bits if b), state)

    async def do(self, action: str, args: list[str]) -> Result:
        if self.action(action) is None:
            return self.unknown_action(action)
        if action == "status":
            return await self.status()
        text = " ".join(args).strip()

        if action == "devices":
            devices = self._account_devices()
            if not devices:
                return Result(False, "no device list stored", hint=LOGIN_HINT)
            linked = self.creds.get("serial")
            rows = [{"name": d["name"], "model": d.get("model") or d.get("family"), "online": d.get("online"),
                     "speaks": bool(d.get("voice")), "this_device": d["serial"] == linked} for d in devices]
            return Result(True, f"{len(rows)} device(s) in the Amazon account", {"devices": rows})
        if action == "link":
            if not text:
                return Result(False, "which device?", hint=f"rce do {self.device.id} devices")
            found = self._find(text)
            if found is None:
                names = ", ".join(d["name"] for d in self._account_devices()) or "none (log in first)"
                return Result(False, f"the Amazon account has no single device matching '{text}'",
                              hint=f"names in the account: {names}")
            self.save_creds(serial=found["serial"], name=found["name"])
            return Result(True, f"this device is '{found['name']}' in the Amazon account", {"name": found["name"]})

        if action == "routines":
            answer = await self._request("routines")
            if isinstance(answer, Result):
                return answer
            names = answer.get("routines") or []
            return Result(True, f"{len(names)} routine(s)", {"routines": names})

        target = self._target() if not cloud.blocked(type(self)) and self.is_logged_in() else ("", "")
        if isinstance(target, Result):
            return target
        serial, name = target

        if action in ("speak", "announce", "ask", "music", "routine") and not text:
            return Result(False, f"'{action}' needs a text", hint=f"rce do {self.device.id} {action} <text>")
        if action in ("speak", "announce"):
            call, call_args, done = action, [text], f"{name} says: {text}" if action == "speak" else f"announced: {text}"
        elif action == "ask":
            call, call_args, done = "command", [text], f"asked {name}: {text}"
        elif action == "music":
            phrase, provider = (args[0], " ".join(args[1:])) if len(args) > 1 else (text, "")
            call, call_args, done = "music", [phrase, provider], f"playing '{phrase}' on {name}"
        elif action == "routine":
            call, call_args, done = "routine", [text], f"routine '{text}' started"
        elif action in _MEDIA:
            call, call_args, done = "media", [_MEDIA[action]], f"{action} sent to {name}"
        elif action == "do_not_disturb":
            if text.lower() not in ("on", "off"):
                return Result(False, "say on or off", hint=f"rce do {self.device.id} do_not_disturb on")
            call, call_args, done = "dnd", [text.lower() == "on"], f"do not disturb {text.lower()} for {name}"
        elif action in ("volume", "volume_up", "volume_down"):
            if action == "volume":
                try:
                    level = int(float(text))
                except ValueError:
                    return Result(False, "the volume must be a number from 0 to 100",
                                  hint=f"rce do {self.device.id} volume 30")
            else:
                state = await self._request("state", serial=serial)
                if isinstance(state, Result):
                    return state
                current = (state.get("state") or {}).get("volume")
                if current is None:
                    return Result(False, "Amazon did not report the current volume",
                                  hint=f"set it directly: rce do {self.device.id} volume 30")
                level = int(current) + (10 if action == "volume_up" else -10)
            level = max(0, min(100, level))
            call, call_args, done = "volume", [level], f"volume of {name} set to {level}"
        else:                                                  # pragma: no cover - guarded by action() above
            return self.unknown_action(action)

        answer = await self._request("call", serial=serial, method=call, args=call_args)
        if isinstance(answer, Result):
            return answer
        return Result(True, done, {"device": name, "via": "Amazon cloud"})

    async def close(self) -> None:
        car = sidecar.shared(SIDECAR)
        if car.running() and time.monotonic() - car.last_used > 30:
            car.stop()
