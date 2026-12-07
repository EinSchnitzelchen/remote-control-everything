"""Helper process for the alexa adapter. Runs inside scripts/.venv-alexa (Python 3.13+), where the
`aioamazondevices` library is installed; rce itself runs on an older Python and talks to this
script over stdin/stdout, one JSON object per line (see rce/sidecar.py).

Requests ("op"):
    hello                                   -> library and Python version
    login   {email, password, otp, home}    -> first login; returns login_data (tokens, no password)
    open    {email, login_data, home}       -> start a session from stored login_data
    devices                                 -> the account's devices
    state   {serial}                        -> online, volume, mute, do-not-disturb, what is playing
    call    {serial, method, args}          -> one command (speak, announce, command, volume, media ...)
    routines                                -> names of the account's routines
    close                                   -> end the session

Every answer may carry "login_data" when the library refreshed the stored tokens; the adapter
stores it. The password is used for the one login request and is not kept anywhere.
This file imports nothing from rce: it must run on its own in the other environment.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
from typing import Any

_out = sys.stdout
sys.stdout = sys.stderr            # a stray print() from a library must not corrupt the protocol
for _stream in (sys.stdin, _out):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:
        pass
logging.basicConfig(level=logging.ERROR)

MEDIA = {"play": "Play", "pause": "Pause", "stop": "Stop", "next": "Next", "previous": "Previous",
         "rewind": "Rewind", "forward": "FastForward"}


class Session:
    def __init__(self) -> None:
        self.api: Any = None
        self.http: Any = None
        self.login_data: dict[str, Any] | None = None
        self._reported = ""
        self.devices: dict[str, Any] = {}
        self.volumes: dict[str, Any] = {}
        self.media: dict[str, Any] = {}
        self.dnd: dict[str, bool] = {}

    async def close(self) -> None:
        http, self.http, self.api = self.http, None, None
        self.devices, self.volumes, self.media, self.dnd = {}, {}, {}, {}
        if http is not None:
            try:
                await http.close()
            except Exception:
                pass

    async def _make(self, email: str, password: str, login_data: dict[str, Any] | None, home: str) -> None:
        import aiohttp
        from aioamazondevices.api import AmazonEchoApi
        from aioamazondevices.structures import AmazonSaveDataConfig
        await self.close()
        self.http = aiohttp.ClientSession()
        # path: where the library keeps its small settings file. No callback = no raw responses on disk.
        self.api = AmazonEchoApi(self.http, email, password, save_data=AmazonSaveDataConfig(path=home),
                                 login_data=login_data)

        async def on_volume(states: dict[str, Any]) -> None:
            self.volumes = dict(states)

        async def on_media(states: dict[str, Any]) -> None:
            self.media = dict(states)

        async def on_dnd(states: dict[str, bool]) -> None:
            self.dnd = dict(states)

        for signal, handler in ((self.api.on_volume_state_event, on_volume),
                                (self.api.on_media_state_event, on_media), (self.api.on_dnd_event, on_dnd)):
            signal.append(handler)
            signal.freeze()

    def changed_login_data(self) -> dict[str, Any] | None:
        """The login data when it differs from what the adapter was last told."""
        if not self.login_data:
            return None
        fingerprint = json.dumps(self.login_data, sort_keys=True, default=str)
        if fingerprint == self._reported:
            return None
        self._reported = fingerprint
        return self.login_data

    def _device(self, serial: str) -> Any:
        dev = self.devices.get(serial)
        if dev is None:
            raise LookupError(f"the Amazon account has no device with serial ending ...{str(serial)[-4:]}")
        return dev

    def _need(self) -> None:
        if self.api is None:
            raise RuntimeError("no session: send 'open' first")

    @staticmethod
    def _describe(dev: Any) -> dict[str, Any]:
        return {"serial": dev.serial_number, "name": dev.account_name, "family": dev.device_family,
                "type": dev.device_type, "model": dev.model, "online": bool(dev.online),
                "voice": bool(dev.voice_control_supported), "media": bool(dev.media_player_supported)}

    # ---- operations ---------------------------------------------------------------------------
    async def op_hello(self, req: dict[str, Any]) -> dict[str, Any]:
        from importlib import metadata
        return {"python": sys.version.split()[0], "library": metadata.version("aioamazondevices")}

    async def op_login(self, req: dict[str, Any]) -> dict[str, Any]:
        await self._make(req["email"], req["password"], None, req["home"])
        self.login_data = await self.api.login.login_mode_interactive(str(req.get("otp") or ""))
        self._reported = ""
        return await self.op_devices(req) | {"domain": self.api.domain}

    async def op_open(self, req: dict[str, Any]) -> dict[str, Any]:
        await self._make(req.get("email") or "", "", req["login_data"], req["home"])
        self.login_data = await self.api.login.login_mode_stored_data()
        self._reported = json.dumps(req["login_data"], sort_keys=True, default=str)
        return await self.op_devices(req) | {"domain": self.api.domain}

    async def op_devices(self, req: dict[str, Any]) -> dict[str, Any]:
        self._need()
        self.devices = dict(await self.api.get_devices_data())
        return {"devices": [self._describe(d) for d in self.devices.values()]}

    async def op_state(self, req: dict[str, Any]) -> dict[str, Any]:
        self._need()
        if not self.devices or req.get("refresh"):
            await self.op_devices(req)
        dev = self._device(req["serial"])
        problems = []
        for name, sync in (("media", self.api.sync_media_state), ("dnd", self.api.sync_dnd_state)):
            try:
                await sync()
            except Exception as exc:            # a part of the state is unavailable; report the rest
                problems.append(f"{name}: {type(exc).__name__}")
        out: dict[str, Any] = self._describe(dev)
        vol = self.volumes.get(dev.serial_number)
        if vol is not None:
            out["volume"], out["muted"] = vol.volume, vol.is_muted
        if dev.serial_number in self.dnd:
            out["do_not_disturb"] = bool(self.dnd[dev.serial_number])
        media = self.media.get(dev.serial_number)
        if media is not None:
            out["player_state"] = media.player_state
            out["title"] = media.now_playing_title
            out["artist"] = media.now_playing_line1
            out["album"] = media.now_playing_line2
        if problems:
            out["partial"] = problems
        return {"state": out}

    async def op_routines(self, req: dict[str, Any]) -> dict[str, Any]:
        self._need()
        await self.api.update_routines()
        return {"routines": sorted(self.api.routines)}

    async def op_call(self, req: dict[str, Any]) -> dict[str, Any]:
        self._need()
        if not self.devices:
            await self.op_devices(req)
        dev = self._device(req["serial"])
        method, args = req["method"], list(req.get("args") or [])
        api = self.api
        if method == "speak":
            await api.call_alexa_speak(dev, args[0])
        elif method == "announce":
            await api.call_alexa_announcement(dev, args[0])
        elif method == "command":
            await api.call_alexa_text_command(dev, args[0])
        elif method == "sound":
            await api.call_alexa_sound(dev, args[0])
        elif method == "volume":
            await api.set_device_volume(dev, int(args[0]))
        elif method == "dnd":
            await api.set_do_not_disturb(dev, bool(args[0]))
        elif method == "media":
            from aioamazondevices.structures import AmazonMediaControls
            await api.send_media_command(dev, AmazonMediaControls[MEDIA[args[0]]])
        elif method == "music":
            providers = await api.music_providers
            wanted = (args[1] if len(args) > 1 else "") or ""
            chosen = None
            for pid, prov in providers.items():
                if wanted and wanted.lower() in (pid.lower(), str(prov.provider_name).lower()):
                    chosen = pid
                    break
                if not wanted and prov.default_provider:
                    chosen = pid
            if chosen is None:
                names = ", ".join(str(p.provider_name) for p in providers.values())
                raise LookupError(f"music provider not found; this account has: {names or 'none'}")
            await api.call_alexa_music(dev, args[0], chosen)
        elif method == "routine":
            await api.update_routines()
            match = next((r for r in api.routines if r.lower() == str(args[0]).lower()), None)
            if match is None:
                raise LookupError("no routine with that name; this account has: "
                                  + (", ".join(sorted(api.routines)) or "none"))
            await api.set_default_device(dev)      # a routine runs "on" a device; use the one addressed
            await api.call_routine(match)
        else:
            raise ValueError(f"unknown method '{method}'")
        return {}

    async def op_close(self, req: dict[str, Any]) -> dict[str, Any]:
        await self.close()
        return {}


async def handle(session: Session, req: dict[str, Any]) -> dict[str, Any]:
    op = getattr(session, f"op_{req.get('op')}", None)
    if op is None:
        return {"ok": False, "error": "UnknownOp", "message": f"unknown op '{req.get('op')}'"}
    try:
        answer = {"ok": True, **(await op(req))}
    except Exception as exc:
        # never echo request fields here: a login request carries the password
        answer = {"ok": False, "error": type(exc).__name__, "message": str(exc)[:300]}
    changed = session.changed_login_data()
    if changed is not None and req.get("op") != "close":
        answer["login_data"] = changed
    return answer


async def main() -> None:
    session = Session()
    loop = asyncio.get_running_loop()
    try:
        while True:
            line = await loop.run_in_executor(None, sys.stdin.readline)
            if not line:
                break                               # the parent closed the pipe
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except ValueError:
                continue
            answer = await handle(session, req if isinstance(req, dict) else {})
            answer["id"] = req.get("id") if isinstance(req, dict) else None
            _out.write(json.dumps(answer, default=str, separators=(",", ":")) + "\n")
            _out.flush()
    finally:
        await session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
