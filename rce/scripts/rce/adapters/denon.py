"""Denon / Marantz AV receivers via denonavr (HTTP on port 8080/80). No pairing.

Volume accepts either a 0-100 percentage or an absolute dB value ("-35", "-35db"). The receiver
speaks dB from -80 (silent) to +18; 0-100 maps linearly to -80..+18 so "volume 50" is -31 dB.
"""
from __future__ import annotations

import asyncio
import re

from .base import Action, Arg, BaseAdapter, Result

DB_MIN, DB_MAX = -80.0, 18.0


def pct_to_db(pct: float) -> float:
    pct = max(0.0, min(100.0, pct))
    return round((DB_MIN + (DB_MAX - DB_MIN) * pct / 100.0) * 2) / 2      # receivers step in 0.5 dB


def db_to_pct(db: float | None) -> int | None:
    if db is None:
        return None
    return round((db - DB_MIN) / (DB_MAX - DB_MIN) * 100)


class Adapter(BaseAdapter):
    name = "denon"
    setup_hint = "On the receiver: Network > Network Control: 'Always On', otherwise it leaves the network in standby."
    ports = [80, 8080]
    label = "Denon / Marantz receiver"
    extra = "denon"
    import_check = "denonavr"
    api_contract = [
        "denonavr:DenonAVR(_, timeout)",
        "await denonavr:DenonAVR.async_setup()",
        "await denonavr:DenonAVR.async_update()",
        "await denonavr:DenonAVR.async_power_on()",
        "await denonavr:DenonAVR.async_power_off()",
        "await denonavr:DenonAVR.async_set_volume(_)",
        "await denonavr:DenonAVR.async_mute(_)",
        "await denonavr:DenonAVR.async_set_input_func(_)",
        "await denonavr:DenonAVR.async_set_sound_mode(_)",
        "await denonavr:DenonAVR.async_volume_up()",
        "await denonavr:DenonAVR.async_volume_down()",
        "await denonavr:DenonAVR.async_play()",
        "await denonavr:DenonAVR.async_pause()",
        "await denonavr:DenonAVR.async_next_track()",
        "await denonavr:DenonAVR.async_previous_track()",
        "denonavr:DenonAVR.power",
        "denonavr:DenonAVR.volume",
        "denonavr:DenonAVR.muted",
        "denonavr:DenonAVR.input_func",
        "denonavr:DenonAVR.input_func_list",
        "denonavr:DenonAVR.sound_mode",
        "denonavr:DenonAVR.sound_mode_list",
        "denonavr:DenonAVR.support_sound_mode",
        "denonavr:DenonAVR.state",
        "denonavr:DenonAVR.title",
        "denonavr:DenonAVR.artist",
        "denonavr:DenonAVR.album",
        "denonavr:DenonAVR.station",
        "denonavr:DenonAVR.name",
        "denonavr:DenonAVR.model_name",
        "denonavr:DenonAVR.manufacturer",
    ]

    def capabilities(self) -> list[Action]:
        return [
            Action("status", "Power, volume, input, sound mode, what is playing"),
            Action("on", "Power on (needs 'Network Control: Always On'; falls back to Wake-on-LAN)"),
            Action("off", "Power off (standby)"),
            Action("power", "Toggle power"),
            Action("volume", "Set volume", [Arg("level", "0-100, or dB like -35 / -35db")]),
            Action("volume_up", "Volume up a step"), Action("volume_down", "Volume down a step"),
            Action("mute", "Mute"), Action("unmute", "Unmute"),
            Action("input", "Select input source", [Arg("name", "as listed by 'inputs', e.g. TV Audio, Blu-ray, HEOS Music")]),
            Action("inputs", "List input sources"),
            Action("sound_mode", "Select sound mode", [Arg("name", "as listed by 'sound_modes', e.g. STEREO, DOLBY DIGITAL, AUTO")]),
            Action("sound_modes", "List sound modes"),
            Action("play", "Play (network sources)"), Action("pause", "Pause (network sources)"),
            Action("next", "Next track"), Action("previous", "Previous track"),
        ]

    # ---- connection -------------------------------------------------------------------
    async def _receiver(self):
        self.require()
        import denonavr
        recv = denonavr.DenonAVR(self.device.ip, timeout=5)
        await asyncio.wait_for(recv.async_setup(), 15)
        await asyncio.wait_for(recv.async_update(), 15)
        return recv

    @staticmethod
    def _state(recv) -> dict:
        vol = recv.volume
        return {
            "on": recv.power == "ON", "power": recv.power, "state": recv.state, "volume_db": vol,
            "volume": db_to_pct(vol), "muted": recv.muted, "input": recv.input_func, "sound_mode": recv.sound_mode,
            "title": recv.title, "artist": recv.artist, "album": recv.album, "station": recv.station,
            "name": recv.name, "model": recv.model_name, "manufacturer": recv.manufacturer,
        }

    async def status(self) -> Result:
        try:
            recv = await self._receiver()
        except Exception as exc:
            return self._connect_error(exc)
        return Result(True, "ok", self._state(recv))

    # ---- actions ----------------------------------------------------------------------
    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        try:
            recv = await self._receiver()
        except Exception as exc:
            if action == "on" and self.device.mac:
                from .wol import Adapter as Wol
                res = await Wol(self.device, self.inventory).do("wake", [])
                res.message = "receiver not reachable; sent Wake-on-LAN instead. " + res.message
                return res
            return self._connect_error(exc)
        try:
            return await self._run(recv, action, args)
        except Exception as exc:
            return Result(False, f"{type(exc).__name__}: {exc}")

    async def _run(self, recv, action: str, args: list[str]) -> Result:
        if action == "on":
            await recv.async_power_on()
        elif action == "off":
            await recv.async_power_off()
        elif action == "power":
            if recv.power == "ON":
                await recv.async_power_off()
            else:
                await recv.async_power_on()
        elif action == "volume":
            if not args:
                return Result(False, "level required", hint="0-100, or dB like -35")
            db = parse_volume(args[0])
            if db is None:
                return Result(False, f"cannot parse volume '{args[0]}'", hint="0-100, or dB like -35 / -35db")
            await recv.async_set_volume(db)
        elif action == "volume_up":
            await recv.async_volume_up()
        elif action == "volume_down":
            await recv.async_volume_down()
        elif action == "mute":
            await recv.async_mute(True)
        elif action == "unmute":
            await recv.async_mute(False)
        elif action == "inputs":
            return Result(True, f"{len(recv.input_func_list or [])} inputs",
                          {"inputs": list(recv.input_func_list or []), "current": recv.input_func})
        elif action == "input":
            if not args:
                return Result(False, "input name required", hint="use 'inputs' to list them")
            name = _match(" ".join(args), recv.input_func_list or [])
            if name is None:
                return Result(False, f"unknown input '{' '.join(args)}'", hint="known: " + ", ".join(recv.input_func_list or []))
            await recv.async_set_input_func(name)
        elif action == "sound_modes":
            return Result(True, f"{len(recv.sound_mode_list or [])} sound modes",
                          {"sound_modes": list(recv.sound_mode_list or []), "current": recv.sound_mode})
        elif action == "sound_mode":
            if not args:
                return Result(False, "sound mode required", hint="use 'sound_modes' to list them")
            if not recv.support_sound_mode:
                return Result(False, "this receiver does not expose sound modes over the network")
            name = _match(" ".join(args), recv.sound_mode_list or [])
            if name is None:
                return Result(False, f"unknown sound mode '{' '.join(args)}'", hint="known: " + ", ".join(recv.sound_mode_list or []))
            await recv.async_set_sound_mode(name)
        elif action == "play":
            await recv.async_play()
        elif action == "pause":
            await recv.async_pause()
        elif action == "next":
            await recv.async_next_track()
        elif action == "previous":
            await recv.async_previous_track()
        else:
            return self.unknown_action(action)
        await asyncio.sleep(1.0)
        try:
            await asyncio.wait_for(recv.async_update(), 10)
        except Exception:
            pass
        return Result(True, f"{action} done", self._state(recv))

    def _connect_error(self, exc: Exception) -> Result:
        return Result(False, f"cannot reach the receiver ({type(exc).__name__})",
                      hint="Receiver in standby without 'Network Control: Always On'? Try 'on' (Wake-on-LAN).")


def parse_volume(text: str) -> float | None:
    t = text.strip().lower().replace(" ", "")
    m = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)(db)?", t)
    if not m:
        return None
    value = float(m.group(1))
    if m.group(2) or value < 0 or t.startswith("+"):
        return max(DB_MIN, min(DB_MAX, round(value * 2) / 2))
    return pct_to_db(value)


def _match(name: str, options: list[str]) -> str | None:
    low = name.lower()
    norm = re.sub(r"[^a-z0-9]", "", low)
    for opt in options:
        if opt.lower() == low:
            return opt
    for opt in options:
        if re.sub(r"[^a-z0-9]", "", opt.lower()) == norm:
            return opt
    for opt in options:
        if norm and norm in re.sub(r"[^a-z0-9]", "", opt.lower()):
            return opt
    return None
