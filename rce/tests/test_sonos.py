"""sonos adapter with SoCo fully mocked (sync fakes, exercised through the executor)."""
from __future__ import annotations

import asyncio
import sys
import types

import pytest


class FakeGroup:
    def __init__(self, coordinator, members):
        self.coordinator, self.members = coordinator, members


class FakeResource:
    def __init__(self, uri):
        self.uri = uri


class FakeRef:
    def __init__(self, uri):
        self.resources = [FakeResource(uri)]


class FakeFavorite:
    def __init__(self, title, uri):
        self.title, self.reference, self.resource_meta_data = title, FakeRef(uri), f"<meta>{title}</meta>"


class FakeLibrary:
    def get_sonos_favorites(self):
        return [FakeFavorite("Radio Paradise", "x-rincon-mp3radio://rp.example/stream"),
                FakeFavorite("Jazz Playlist", "x-sonos-spotify:playlist")]


class FakeQueueItem:
    def __init__(self, title, creator):
        self.title, self.creator, self.album = title, creator, None


class FakeQueue(list):
    total_matches = 2


class FakeZone:
    zones: dict[str, "FakeZone"] = {}
    unreachable = False

    def __new__(cls, ip, port=1400):
        if ip not in cls.zones:
            cls.zones[ip] = super().__new__(cls)
            cls.zones[ip]._init(ip)
        return cls.zones[ip]

    def _init(self, ip):
        self.ip_address = ip
        self.player_name = {"192.168.1.50": "Kitchen", "192.168.1.60": "Living Room"}.get(ip, ip)
        self.uid = f"RINCON_{ip}"
        self.calls: list = []
        self._volume, self._mute = 20, False
        self.state = "PAUSED_PLAYBACK"
        self.music_library = FakeLibrary()
        self._group = None

    @property
    def group(self):
        return self._group or FakeGroup(self, [self])

    @property
    def all_zones(self):
        return set(FakeZone.zones.values())

    @property
    def visible_zones(self):
        return self.all_zones

    def _check(self):
        if FakeZone.unreachable:
            raise OSError("no route")

    def get_current_transport_info(self):
        self._check()
        return {"current_transport_state": self.state, "current_transport_status": "OK", "current_transport_speed": "1"}

    def get_current_track_info(self):
        return {"title": "Track", "artist": "Artist", "album": "Album", "position": "0:01:00", "duration": "0:04:00",
                "uri": "x-sonos-spotify:track"}

    @property
    def volume(self):
        return self._volume

    @volume.setter
    def volume(self, value):
        self.calls.append(("volume", value))
        self._volume = value

    @property
    def mute(self):
        return self._mute

    @mute.setter
    def mute(self, value):
        self.calls.append(("mute", value))
        self._mute = value

    def play(self):
        self.calls.append(("play",))
        self.state = "PLAYING"

    def pause(self):
        self.calls.append(("pause",))

    def stop(self):
        self.calls.append(("stop",))

    def next(self):
        self.calls.append(("next",))

    def previous(self):
        self.calls.append(("previous",))

    def play_uri(self, uri="", meta="", title="", start=True, **kw):
        self.calls.append(("play_uri", uri, meta, title))

    def join(self, master):
        self.calls.append(("join", master.player_name))
        self._group = FakeGroup(master, [master, self])

    def unjoin(self):
        self.calls.append(("unjoin",))
        self._group = None

    def partymode(self):
        self.calls.append(("partymode",))

    def set_sleep_timer(self, seconds):
        self.calls.append(("sleep", seconds))
        self._sleep = seconds

    def get_sleep_timer(self):
        return getattr(self, "_sleep", None)

    def get_queue(self, start=0, max_items=100, **kw):
        self.calls.append(("queue", start, max_items))
        return FakeQueue([FakeQueueItem("One", "A"), FakeQueueItem("Two", "B")])


@pytest.fixture
def fake_lib(monkeypatch):
    FakeZone.zones.clear()
    FakeZone.unreachable = False
    mod = types.ModuleType("soco")
    mod.SoCo = FakeZone
    monkeypatch.setitem(sys.modules, "soco", mod)
    return mod


@pytest.fixture
def adapter(fake_lib, make_device, inventory):
    from rce.adapters.sonos import Adapter
    dev = make_device(id="kitchen", name="Kitchen", adapter="sonos", adapters=["sonos"])
    other = make_device(id="living", name="Living Room", ip="192.168.1.60", mac="11:22:33:44:55:66", adapter="sonos",
                        adapters=["sonos"])
    inventory.devices[dev.id] = dev
    inventory.devices[other.id] = other
    return Adapter(dev, inventory)


def test_capabilities(adapter):
    names = {a.name for a in adapter.capabilities()}
    for n in ("status", "play", "pause", "stop", "next", "previous", "volume", "volume_up", "volume_down", "mute",
              "unmute", "play_url", "favorites", "favorite", "group", "ungroup", "party", "sleep_timer", "queue"):
        assert n in names
    assert not any(a.confirm for a in adapter.capabilities())
    assert not adapter.needs_pairing and adapter.is_paired()


def test_unknown_action(adapter):
    res = asyncio.run(adapter.do("dance", []))
    assert not res.ok and "unknown action" in res.message


def test_play_and_volume(adapter):
    res = asyncio.run(adapter.do("play", []))
    zone = FakeZone.zones["192.168.1.50"]
    assert res.ok and ("play",) in zone.calls and res.data["state"] == "PLAYING" and res.data["room"] == "Kitchen"
    res = asyncio.run(adapter.do("volume", ["45"]))
    assert res.ok and ("volume", 45) in zone.calls and res.data["volume"] == 45
    asyncio.run(adapter.do("volume_up", []))
    assert zone.volume == 50
    res = asyncio.run(adapter.do("mute", []))
    assert res.data["muted"] is True


def test_status(adapter):
    res = asyncio.run(adapter.status())
    assert res.ok and res.data["title"] == "Track" and res.data["group"] == ["Kitchen"]
    FakeZone.unreachable = True
    res = asyncio.run(adapter.status())
    assert not res.ok and "cannot reach" in res.message


def test_favorites_and_play_url(adapter):
    res = asyncio.run(adapter.do("favorites", []))
    assert res.ok and res.data["favorites"] == ["Radio Paradise", "Jazz Playlist"]
    res = asyncio.run(adapter.do("favorite", ["radio", "paradise"]))
    zone = FakeZone.zones["192.168.1.50"]
    assert res.ok and ("play_uri", "x-rincon-mp3radio://rp.example/stream", "<meta>Radio Paradise</meta>", "Radio Paradise") in zone.calls
    res = asyncio.run(adapter.do("favorite", ["nope"]))
    assert not res.ok and "Radio Paradise" in res.hint
    asyncio.run(adapter.do("play_url", ["http://x/a.mp3", "Tune"]))
    assert ("play_uri", "http://x/a.mp3", "", "Tune") in zone.calls


def test_group_by_inventory_id_and_room_name(adapter):
    res = asyncio.run(adapter.do("group", ["living"]))
    zone = FakeZone.zones["192.168.1.50"]
    assert res.ok and ("join", "Living Room") in zone.calls and res.data["coordinator"] == "Living Room"
    assert set(res.data["group"]) == {"Living Room", "Kitchen"}
    asyncio.run(adapter.do("ungroup", []))
    assert ("unjoin",) in zone.calls
    res = asyncio.run(adapter.do("group", ["Living Room"]))
    assert res.ok
    res = asyncio.run(adapter.do("group", ["Attic"]))
    assert not res.ok and "Living Room" in res.hint
    asyncio.run(adapter.do("party", []))
    assert ("partymode",) in zone.calls


def test_grouped_transport_goes_to_coordinator(adapter):
    asyncio.run(adapter.do("group", ["living"]))
    asyncio.run(adapter.do("pause", []))
    assert ("pause",) in FakeZone.zones["192.168.1.60"].calls
    assert ("pause",) not in FakeZone.zones["192.168.1.50"].calls


def test_sleep_timer_and_queue(adapter):
    res = asyncio.run(adapter.do("sleep_timer", ["30"]))
    zone = FakeZone.zones["192.168.1.50"]
    assert res.ok and ("sleep", 1800) in zone.calls and res.data["sleep_timer_s"] == 1800
    res = asyncio.run(adapter.do("sleep_timer", ["0"]))
    assert res.ok and ("sleep", None) in zone.calls
    res = asyncio.run(adapter.do("queue", []))
    assert res.ok and [q["title"] for q in res.data["queue"]] == ["One", "Two"] and ("queue", 0, 20) in zone.calls
