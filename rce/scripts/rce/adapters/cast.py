"""Google Cast (Chromecast, Android TV, Nest speakers) via PyChromecast. No pairing needed."""
from __future__ import annotations

import asyncio
import re
import uuid as uuidlib

from .base import Action, Arg, BaseAdapter, Result
from ..http import client as http_client

# Cast receiver app ids (same table Home Assistant uses).
APPS = {
    "youtube": "233637DE", "netflix": "CA5E8412", "spotify": "CC32E753", "prime": "17608BC8",
    "primevideo": "17608BC8", "disney": "C3DE6BC2", "disneyplus": "C3DE6BC2", "twitch": "B3DCF968",
    "plex": "9AC194DC", "default": "CC1AD845", "media": "CC1AD845", "backdrop": "E8C28D3C",
    "youtubemusic": "2DB7CC49", "tidal": "CD7D0C0F", "deezer": "1B2E4BBC", "pandora": "7B1EBF26",
}
_HEX8 = re.compile(r"^[0-9A-F]{8}$")


class Adapter(BaseAdapter):
    name = "cast"
    ports = [8008, 8009]
    label = "Google Cast"
    extra = "cast"
    import_check = "pychromecast"
    maturity = "verified"          # status, volume, mute on a MagentaTV ONE and a Sony Bravia
    api_contract = [
        "pychromecast:get_chromecast_from_host(_, tries, timeout)",
        "pychromecast:Chromecast.wait(timeout)",
        "pychromecast:Chromecast.disconnect()",
        "pychromecast:Chromecast.start_app(_)",
        "pychromecast:Chromecast.quit_app()",
        "pychromecast:Chromecast.volume_up()",
        "pychromecast:Chromecast.volume_down()",
        "pychromecast:Chromecast.register_handler(_)",
        "pychromecast:Chromecast.app_display_name",
        "pychromecast:Chromecast.app_id",
        "pychromecast:Chromecast.is_idle",
        "pychromecast:Chromecast.media_controller  #instance",
        "pychromecast:Chromecast.socket_client  #instance",
        "pychromecast.socket_client:SocketClient.receiver_controller  #instance",
        "pychromecast.controllers.receiver:ReceiverController.status  #instance",
        "pychromecast.controllers.receiver:ReceiverController.set_volume(_)",
        "pychromecast.controllers.receiver:ReceiverController.set_volume_muted(_)",
        "pychromecast.controllers.receiver:CastStatus.volume_level",
        "pychromecast.controllers.receiver:CastStatus.volume_muted",
        "pychromecast.controllers.media:MediaController.status  #instance",
        "pychromecast.controllers.media:MediaController.play_media(_, _)",
        "pychromecast.controllers.media:MediaController.block_until_active(timeout)",
        "pychromecast.controllers.media:MediaController.play()",
        "pychromecast.controllers.media:MediaController.pause()",
        "pychromecast.controllers.media:MediaController.stop()",
        "pychromecast.controllers.media:MediaController.seek(_)",
        "pychromecast.controllers.media:MediaStatus.player_state  #instance",
        "pychromecast.controllers.media:MediaStatus.title",
        "pychromecast.controllers.media:MediaStatus.content_id  #instance",
        "pychromecast.controllers.media:MediaStatus.current_time  #instance",
        "pychromecast.controllers.youtube:YouTubeController()",
        "pychromecast.controllers.youtube:YouTubeController.play_video(_)",
    ]

    def capabilities(self) -> list[Action]:
        return [
            Action("status", "Current app, volume, playback state"),
            Action("play_url", "Play a media URL (mp4, mp3, HLS ...)",
                   [Arg("url"), Arg("content_type", "e.g. video/mp4 (guessed when omitted)", required=False)]),
            Action("youtube", "Play a YouTube video", [Arg("video", "video id or URL")]),
            Action("launch", "Launch a Cast app", [Arg("app", "youtube, netflix, spotify, prime, disney, twitch, plex or an 8-hex app id")]),
            Action("quit_app", "Quit the running app (back to idle screen)"),
            Action("play", "Resume playback"), Action("pause", "Pause playback"), Action("stop", "Stop playback"),
            Action("seek", "Seek to a position in seconds", [Arg("seconds")]),
            Action("volume", "Set volume 0-100", [Arg("level")]),
            Action("volume_up", "Volume up a step"), Action("volume_down", "Volume down a step"),
            Action("mute", "Mute"), Action("unmute", "Unmute"),
        ]

    # ---- connection -------------------------------------------------------------------
    async def _uuid(self) -> uuidlib.UUID:
        if self.creds.get("uuid"):
            return uuidlib.UUID(self.creds["uuid"])
        import httpx
        async with http_client(plain=True, timeout=4) as client:
            r = await client.get(f"http://{self.device.ip}:8008/ssdp/device-desc.xml")
        m = re.search(r"uuid:([0-9a-fA-F-]{36})", r.text)
        if not m:
            raise RuntimeError("could not read the Cast device id")
        self.creds["uuid"] = m.group(1)
        self.inventory.save()
        return uuidlib.UUID(m.group(1))

    async def _connect(self):
        self.require()
        import pychromecast
        cast_uuid = await self._uuid()
        loop = asyncio.get_running_loop()

        def connect():
            cast = pychromecast.get_chromecast_from_host(
                (self.device.ip, 8009, cast_uuid, self.device.model, self.device.name), tries=1, timeout=10)
            cast.wait(timeout=10)
            return cast
        return await loop.run_in_executor(None, connect)

    def _status(self, cast) -> dict:
        rc = cast.socket_client.receiver_controller.status
        mc = cast.media_controller.status
        return {
            "app": cast.app_display_name, "app_id": cast.app_id, "idle": cast.is_idle,
            "volume": round((rc.volume_level if rc else 0) * 100), "muted": bool(rc and rc.volume_muted),
            "player_state": getattr(mc, "player_state", None), "title": getattr(mc, "title", None),
            "content": getattr(mc, "content_id", None), "position_s": getattr(mc, "current_time", None),
        }

    # ---- actions ----------------------------------------------------------------------
    async def _connect_or_result(self):
        """Returns (cast, None) or (None, Result) - never raises for an unreachable or foreign device."""
        try:
            return await self._connect(), None
        except Exception as exc:
            name = type(exc).__name__
            if isinstance(exc, RuntimeError) and "device id" in str(exc):
                return None, Result(False, "this device does not answer like a Cast device",
                                    hint="Check with 'rce show' what it is; Cast needs ports 8008/8009.")
            return None, Result(False, f"cannot reach the Cast device ({name})",
                                hint="Is it powered on and in the same network? Cast does not cross subnets or guest Wi-Fi.")

    async def status(self) -> Result:
        cast, err = await self._connect_or_result()
        if err:
            return err
        try:
            return Result(True, "ok", self._status(cast))
        finally:
            cast.disconnect()

    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        cast, err = await self._connect_or_result()
        if err:
            return err
        loop = asyncio.get_running_loop()
        try:
            return await loop.run_in_executor(None, self._do_sync, cast, action, args)
        finally:
            cast.disconnect()

    def _do_sync(self, cast, action: str, args: list[str]) -> Result:
        rc = cast.socket_client.receiver_controller
        mc = cast.media_controller
        if action == "play_url":
            if not args:
                return Result(False, "url required")
            url = args[0]
            ctype = args[1] if len(args) > 1 else _guess_type(url)
            mc.play_media(url, ctype)
            mc.block_until_active(timeout=10)
            return Result(True, f"playing {url}", self._status(cast))
        if action == "youtube":
            if not args:
                return Result(False, "video id or URL required")
            from pychromecast.controllers.youtube import YouTubeController
            yt = YouTubeController()
            cast.register_handler(yt)
            yt.play_video(_youtube_id(args[0]))
            return Result(True, f"YouTube video {_youtube_id(args[0])} started")
        if action == "launch":
            if not args:
                return Result(False, "app name or id required", hint=f"known: {', '.join(sorted(APPS))}")
            app_id = APPS.get(args[0].lower()) or (args[0].upper() if _HEX8.match(args[0].upper()) else None)
            if not app_id:
                return Result(False, f"unknown app '{args[0]}'", hint=f"known: {', '.join(sorted(APPS))}")
            cast.start_app(app_id)
            return Result(True, f"launched {args[0]} ({app_id})")
        if action == "quit_app":
            cast.quit_app()
            return Result(True, "app closed")
        if action == "play":
            mc.play()
        elif action == "pause":
            mc.pause()
        elif action == "stop":
            mc.stop()
        elif action == "seek":
            if not args:
                return Result(False, "seconds required")
            mc.seek(float(args[0]))
        elif action == "volume":
            if not args:
                return Result(False, "level 0-100 required")
            level = max(0, min(100, int(float(args[0])))) / 100
            rc.set_volume(level)
        elif action == "volume_up":
            cast.volume_up()
        elif action == "volume_down":
            cast.volume_down()
        elif action == "mute":
            rc.set_volume_muted(True)
        elif action == "unmute":
            rc.set_volume_muted(False)
        else:
            return self.unknown_action(action)
        import time
        time.sleep(0.6)
        return Result(True, f"{action} done", self._status(cast))


def _guess_type(url: str) -> str:
    low = url.lower().split("?")[0]
    for ext, ctype in ((".mp4", "video/mp4"), (".webm", "video/webm"), (".mkv", "video/x-matroska"),
                       (".mp3", "audio/mpeg"), (".aac", "audio/aac"), (".flac", "audio/flac"), (".wav", "audio/wav"),
                       (".m3u8", "application/x-mpegURL"), (".mpd", "application/dash+xml"),
                       (".jpg", "image/jpeg"), (".jpeg", "image/jpeg"), (".png", "image/png"), (".gif", "image/gif")):
        if low.endswith(ext):
            return ctype
    return "video/mp4"


def _youtube_id(text: str) -> str:
    m = re.search(r"(?:v=|youtu\.be/|shorts/|embed/)([A-Za-z0-9_-]{11})", text)
    return m.group(1) if m else text
