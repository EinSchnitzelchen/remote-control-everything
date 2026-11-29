"""dlna adapter with async_upnp_client fully mocked; the SSDP unicast search is stubbed."""
from __future__ import annotations

import asyncio
import enum
import sys
import types

import pytest


class TransportState(enum.Enum):
    STOPPED = "STOPPED"
    PLAYING = "PLAYING"
    PAUSED_PLAYBACK = "PAUSED_PLAYBACK"


class FakeRequester:
    def __init__(self, timeout=5, http_headers=None):
        self.timeout = timeout


class FakeUpnpDevice:
    def __init__(self, url):
        self.device_url = url


class FakeFactory:
    fail = False
    created: list[str] = []

    def __init__(self, requester, non_strict=False, **kw):
        self.requester = requester

    async def async_create_device(self, description_url):
        FakeFactory.created.append(description_url)
        if FakeFactory.fail:
            raise OSError("connection refused")
        return FakeUpnpDevice(description_url)


class FakeService:
    def __init__(self, dmr):
        self.dmr = dmr

    async def async_call_action(self, name, **kw):
        self.dmr.calls.append((name.lower(), kw))


class FakeDevice:
    def __init__(self, dmr):
        self.dmr = dmr

    def service(self, service_type):
        return FakeService(self.dmr)


class FakeDmr:
    instances: list["FakeDmr"] = []

    def __init__(self, device, event_handler):
        self.device = FakeDevice(self)
        self.calls: list = []
        self.transport_state = TransportState.STOPPED
        self.volume_level = 0.3
        self.is_volume_muted = False
        self.media_title, self.media_artist, self.media_album_name = "Song", "Band", None
        self.current_track_uri, self.media_position, self.media_duration = "http://x/song.mp3", 5, 200
        self.name, self.model_name, self.manufacturer = "Renderer", "M1", "Acme"
        self.updates = 0
        FakeDmr.instances.append(self)

    async def async_update(self, do_ping=True):
        self.updates += 1

    async def construct_play_media_metadata(self, media_url, media_title, **kw):
        return f"<DIDL>{media_title}</DIDL>"

    async def async_set_transport_uri(self, media_url, media_title, meta_data=None):
        self.calls.append(("set_uri", media_url, media_title, meta_data))

    async def async_wait_for_can_play(self, max_wait_time=5):
        self.calls.append(("wait",))

    async def async_play(self):
        self.calls.append(("play",))
        self.transport_state = TransportState.PLAYING

    async def async_pause(self):
        self.calls.append(("pause",))
        self.transport_state = TransportState.PAUSED_PLAYBACK

    async def async_stop(self):
        self.calls.append(("stop",))

    async def async_seek_abs_time(self, time):
        self.calls.append(("seek", time))

    async def async_set_volume_level(self, volume):
        self.calls.append(("volume", volume))
        self.volume_level = volume

    async def async_mute_volume(self, mute):
        self.calls.append(("mute", mute))
        self.is_volume_muted = mute

    async def async_next(self):
        self.calls.append(("next",))

    async def async_previous(self):
        self.calls.append(("previous",))


@pytest.fixture
def fake_lib(monkeypatch):
    FakeDmr.instances.clear()
    FakeFactory.created.clear()
    FakeFactory.fail = False
    pkg = types.ModuleType("async_upnp_client")
    pkg.__path__ = []
    aiohttp_mod = types.ModuleType("async_upnp_client.aiohttp")
    aiohttp_mod.AiohttpRequester = FakeRequester
    factory_mod = types.ModuleType("async_upnp_client.client_factory")
    factory_mod.UpnpFactory = FakeFactory
    profiles = types.ModuleType("async_upnp_client.profiles")
    profiles.__path__ = []
    dlna_mod = types.ModuleType("async_upnp_client.profiles.dlna")
    dlna_mod.DmrDevice, dlna_mod.TransportState = FakeDmr, TransportState
    for name, mod in (("async_upnp_client", pkg), ("async_upnp_client.aiohttp", aiohttp_mod),
                      ("async_upnp_client.client_factory", factory_mod), ("async_upnp_client.profiles", profiles),
                      ("async_upnp_client.profiles.dlna", dlna_mod)):
        monkeypatch.setitem(sys.modules, name, mod)
    return pkg


@pytest.fixture
def ssdp(monkeypatch):
    """Stub the unicast M-SEARCH; returns a mutable holder so tests can change the answer."""
    import rce.adapters.dlna as mod
    holder = {"location": "http://192.168.1.50:49152/description.xml", "calls": 0}

    async def fake_search(ip, timeout=2.5):
        holder["calls"] += 1
        return holder["location"]
    monkeypatch.setattr(mod, "ssdp_unicast_location", fake_search)
    return holder


@pytest.fixture
def adapter(fake_lib, ssdp, make_device, inventory):
    from rce.adapters.dlna import Adapter
    dev = make_device(id="renderer", adapter="dlna", adapters=["dlna"])
    inventory.devices[dev.id] = dev
    return Adapter(dev, inventory)


def test_capabilities(adapter):
    names = {a.name for a in adapter.capabilities()}
    assert names == {"status", "play_url", "play", "pause", "stop", "seek", "volume", "mute", "unmute", "next", "previous"}
    assert not any(a.confirm for a in adapter.capabilities())
    assert not adapter.needs_pairing and adapter.is_paired() and adapter.extra == "dlna"


def test_unknown_action(adapter):
    res = asyncio.run(adapter.do("explode", []))
    assert not res.ok and "unknown action" in res.message


def test_play_url_discovers_and_caches_location(adapter, ssdp):
    res = asyncio.run(adapter.do("play_url", ["http://x/clip.mp4", "Clip"]))
    assert res.ok, res.message
    dmr = FakeDmr.instances[-1]
    assert dmr.calls[0] == ("set_uri", "http://x/clip.mp4", "Clip", "<DIDL>Clip</DIDL>")
    assert ("wait",) in dmr.calls and ("play",) in dmr.calls
    assert res.data["state"] == "PLAYING" and res.data["volume"] == 30
    assert FakeFactory.created == ["http://192.168.1.50:49152/description.xml"]
    assert adapter.creds["location"] == "http://192.168.1.50:49152/description.xml"
    asyncio.run(adapter.do("pause", []))
    assert ssdp["calls"] == 1                       # cached, no second search


def test_uses_scanner_ssdp_location(adapter, ssdp):
    adapter.device.extra["ssdp_location"] = "http://192.168.1.50:8080/desc.xml"
    res = asyncio.run(adapter.status())
    assert res.ok and FakeFactory.created == ["http://192.168.1.50:8080/desc.xml"] and ssdp["calls"] == 0


def test_no_location(adapter, ssdp):
    ssdp["location"] = None
    res = asyncio.run(adapter.do("play", []))
    assert not res.ok and "description" in res.message and "ssdp_location" in res.hint


def test_volume_seek_mute(adapter):
    res = asyncio.run(adapter.do("volume", ["55"]))
    assert res.ok and ("volume", 0.55) in FakeDmr.instances[-1].calls and res.data["volume"] == 55
    asyncio.run(adapter.do("seek", ["90"]))
    # AVTransport time format is H+:MM:SS (the library's own helper sends unpadded "0:1:30")
    assert ("seek", {"InstanceID": 0, "Unit": "ABS_TIME", "Target": "0:01:30"}) in FakeDmr.instances[-1].calls
    res = asyncio.run(adapter.do("mute", []))
    assert ("mute", True) in FakeDmr.instances[-1].calls and res.data["muted"] is True
    asyncio.run(adapter.do("next", []))
    assert ("next",) in FakeDmr.instances[-1].calls


def test_stale_location_is_forgotten(adapter):
    adapter.creds["location"] = "http://192.168.1.50:1/old.xml"
    FakeFactory.fail = True
    res = asyncio.run(adapter.status())
    assert not res.ok and "cannot reach" in res.message
    assert "location" not in adapter.creds


def test_ssdp_parser():
    from rce.adapters.dlna import _SsdpProtocol
    proto = _SsdpProtocol()
    proto.datagram_received(b"HTTP/1.1 200 OK\r\nST: urn:schemas-upnp-org:device:MediaRenderer:1\r\n"
                            b"Location: http://10.0.0.5:52323/dmr.xml\r\n\r\n", ("10.0.0.5", 1900))
    assert proto.locations == ["http://10.0.0.5:52323/dmr.xml"]
