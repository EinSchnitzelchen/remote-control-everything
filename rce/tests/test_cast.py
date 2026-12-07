"""Google Cast adapter with pychromecast mocked. The fakes mirror the signatures in Adapter.api_contract."""
from __future__ import annotations

import asyncio
import sys
import time
import types
import uuid

import pytest

from rce.adapters.cast import Adapter, _guess_type, _youtube_id


class FakeStatus:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class FakeReceiver:
    def __init__(self):
        self.status = FakeStatus(volume_level=0.5, volume_muted=False)
        self.calls = []

    def set_volume(self, volume):
        self.calls.append(("set_volume", volume))

    def set_volume_muted(self, muted):
        self.calls.append(("set_volume_muted", muted))


class FakeMedia:
    def __init__(self):
        self.status = FakeStatus(player_state="PLAYING", title="Clip", content_id="http://x/y.mp4", current_time=12.0)
        self.calls = []

    def play_media(self, url, content_type, **kw):
        self.calls.append(("play_media", url, content_type))

    def block_until_active(self, timeout=None):
        self.calls.append(("block_until_active", timeout))

    def play(self):
        self.calls.append(("play",))

    def pause(self):
        self.calls.append(("pause",))

    def stop(self):
        self.calls.append(("stop",))

    def seek(self, position):
        self.calls.append(("seek", position))


class FakeCast:
    instances: list["FakeCast"] = []

    def __init__(self):
        self.receiver = FakeReceiver()
        self.media_controller = FakeMedia()
        self.socket_client = types.SimpleNamespace(receiver_controller=self.receiver)
        self.app_display_name, self.app_id, self.is_idle = "Backdrop", "E8C28D3C", True
        self.calls, self.handlers, self.disconnected = [], [], False
        FakeCast.instances.append(self)

    def wait(self, timeout=None):
        pass

    def disconnect(self, timeout=None, blocking=True):
        self.disconnected = True

    def start_app(self, app_id, force_launch=False, timeout=10):
        self.calls.append(("start_app", app_id))

    def quit_app(self):
        self.calls.append(("quit_app",))

    def volume_up(self, delta=0.1):
        self.calls.append(("volume_up",))

    def volume_down(self, delta=0.1):
        self.calls.append(("volume_down",))

    def register_handler(self, handler):
        self.handlers.append(handler)


class FakeYouTube:
    played: list[str] = []

    def play_video(self, video_id, playlist_id=None):
        FakeYouTube.played.append(video_id)


@pytest.fixture
def tv(make_device, inventory, monkeypatch):
    FakeCast.instances, FakeYouTube.played = [], []
    hosts = []

    def get_chromecast_from_host(host, tries=None, retry_wait=None, timeout=None, zconf=None):
        hosts.append((host, tries, timeout))
        return FakeCast()
    pkg = types.ModuleType("pychromecast")
    pkg.get_chromecast_from_host = get_chromecast_from_host
    controllers = types.ModuleType("pychromecast.controllers")
    yt_mod = types.ModuleType("pychromecast.controllers.youtube")
    yt_mod.YouTubeController = FakeYouTube
    pkg.controllers, controllers.youtube = controllers, yt_mod
    monkeypatch.setitem(sys.modules, "pychromecast", pkg)
    monkeypatch.setitem(sys.modules, "pychromecast.controllers", controllers)
    monkeypatch.setitem(sys.modules, "pychromecast.controllers.youtube", yt_mod)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    dev = make_device(id="cast-tv", ip="192.168.1.60", adapter="cast", adapters=["cast"], name="Living room")
    inventory.merge(dev)
    adapter = Adapter(dev, inventory)
    adapter.creds["uuid"] = str(uuid.uuid4())          # skips the HTTP lookup of the device id
    adapter.hosts = hosts
    return adapter


def test_capabilities(tv):
    names = {a.name for a in tv.capabilities()}
    assert {"status", "play_url", "youtube", "launch", "quit_app", "volume", "mute", "unmute", "volume_up"} <= names
    assert not any(a.confirm for a in tv.capabilities())


def test_status_reports_state_and_disconnects(tv):
    res = asyncio.run(tv.do("status", []))
    assert res.ok
    assert res.data["volume"] == 50 and res.data["muted"] is False and res.data["app"] == "Backdrop"
    assert res.data["player_state"] == "PLAYING"
    assert tv.hosts[0][0][:2] == ("192.168.1.60", 8009)
    assert FakeCast.instances[0].disconnected


def test_volume_30_sets_fraction(tv):
    res = asyncio.run(tv.do("volume", ["30"]))
    assert res.ok
    assert FakeCast.instances[0].receiver.calls == [("set_volume", 0.3)]


def test_volume_is_clamped(tv):
    asyncio.run(tv.do("volume", ["250"]))
    assert FakeCast.instances[0].receiver.calls == [("set_volume", 1.0)]


def test_launch_netflix_starts_app(tv):
    res = asyncio.run(tv.do("launch", ["netflix"]))
    assert res.ok
    assert FakeCast.instances[0].calls == [("start_app", "CA5E8412")]


def test_launch_accepts_raw_app_id_and_rejects_unknown(tv):
    assert asyncio.run(tv.do("launch", ["ca5e8412"])).ok
    assert FakeCast.instances[0].calls == [("start_app", "CA5E8412")]
    res = asyncio.run(tv.do("launch", ["nosuchapp"]))
    assert not res.ok and res.hint


def test_play_url_guesses_content_type(tv):
    res = asyncio.run(tv.do("play_url", ["http://nas/movie.mp4"]))
    assert res.ok
    assert FakeCast.instances[0].media_controller.calls[:2] == [("play_media", "http://nas/movie.mp4", "video/mp4"),
                                                                ("block_until_active", 10)]
    asyncio.run(tv.do("play_url", ["http://nas/song.mp3?token=1"]))
    assert FakeCast.instances[1].media_controller.calls[0][2] == "audio/mpeg"
    asyncio.run(tv.do("play_url", ["http://nas/x", "video/webm"]))
    assert FakeCast.instances[2].media_controller.calls[0][2] == "video/webm"


def test_play_url_needs_a_url(tv):
    assert not asyncio.run(tv.do("play_url", [])).ok


@pytest.mark.parametrize("text,vid", [
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=5", "dQw4w9WgXcQ"),
    ("https://youtu.be/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
    ("https://www.youtube.com/shorts/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
    ("dQw4w9WgXcQ", "dQw4w9WgXcQ"),
])
def test_youtube_id_parsing(text, vid):
    assert _youtube_id(text) == vid


def test_youtube_registers_controller_and_plays(tv):
    res = asyncio.run(tv.do("youtube", ["https://youtu.be/dQw4w9WgXcQ"]))
    assert res.ok
    assert FakeYouTube.played == ["dQw4w9WgXcQ"]
    assert isinstance(FakeCast.instances[0].handlers[0], FakeYouTube)


def test_transport_and_volume_steps(tv):
    asyncio.run(tv.do("pause", []))
    asyncio.run(tv.do("seek", ["90"]))
    asyncio.run(tv.do("volume_up", []))
    asyncio.run(tv.do("mute", []))
    assert FakeCast.instances[0].media_controller.calls == [("pause",)]
    assert FakeCast.instances[1].media_controller.calls == [("seek", 90.0)]
    assert FakeCast.instances[2].calls == [("volume_up",)]
    assert FakeCast.instances[3].receiver.calls == [("set_volume_muted", True)]


def test_unreachable_device_gives_hint(tv, monkeypatch):
    import pychromecast

    def boom(*a, **kw):
        raise OSError("no route")
    monkeypatch.setattr(pychromecast, "get_chromecast_from_host", boom)
    res = asyncio.run(tv.do("volume", ["10"]))
    assert not res.ok and res.hint and "OSError" in res.message


def test_unknown_action(tv):
    res = asyncio.run(tv.do("dance", []))
    assert not res.ok and res.hint
    assert FakeCast.instances == []                         # no connection for an unknown action


def test_guess_type_defaults():
    assert _guess_type("http://x/stream.m3u8") == "application/x-mpegURL"
    assert _guess_type("http://x/unknown") == "video/mp4"
