"""Hue adapter with aiohue replaced by fakes (no bridge, no network)."""
import asyncio
import sys
import types
from types import SimpleNamespace as NS

import pytest

from rce.adapters.hue import Adapter, parse_color, parse_kelvin, rgb_to_xy, kelvin_to_mirek


class FakeLights:
    def __init__(self, lights):
        self.items = lights
        self.calls = []

    def get(self, lid, default=None):
        return next((l for l in self.items if l.id == lid), default)

    async def set_state(self, lid, **state):
        self.calls.append((lid, state))


class FakeGroupedLight(FakeLights):
    pass


class FakeRooms:
    def __init__(self, rooms, lights):
        self.items = rooms
        self._lights = lights

    def get_lights(self, rid):
        return self._lights


class FakeGroups:
    def __init__(self, rooms, grouped):
        self.room = rooms
        self.zone = NS(items=[], get_lights=lambda rid: [])
        self.grouped_light = grouped

    def get(self, gid, default=None):
        return next((r for r in self.room.items if r.id == gid), None) or self.grouped_light.get(gid, default)


class FakeScenes:
    def __init__(self, scenes):
        self.items = scenes
        self.recalled = []

    async def recall(self, sid):
        self.recalled.append(sid)


def _light(lid, name, on, bri):
    return NS(id=lid, metadata=NS(name=name), on=NS(on=on), dimming=NS(brightness=bri), color=None, color_temperature=NS(mirek=300))


class FakeBridgeV2:
    instances = []

    def __init__(self, host, app_key):
        self.host, self.app_key = host, app_key
        self.lights = FakeLights([_light("l1", "Desk", True, 80.0), _light("l2", "Couch", False, 0.0)])
        home = NS(id="gl-home", owner=NS(rtype=NS(value="bridge_home")), on=NS(on=True))
        gl_living = NS(id="gl-living", owner=NS(rtype=NS(value="room")), on=NS(on=True))
        room = NS(id="r1", metadata=NS(name="Living room"), type=NS(value="room"), grouped_light="gl-living")
        self.groups = FakeGroups(FakeRooms([room], self.lights.items), FakeGroupedLight([home, gl_living]))
        self.scenes = FakeScenes([NS(id="s1", metadata=NS(name="Relax"), group=NS(rid="r1"))])
        self.fetched = self.closed = False
        FakeBridgeV2.instances.append(self)

    async def fetch_full_state(self):
        self.fetched = True

    async def close(self):
        self.closed = True


class LinkButtonNotPressed(Exception):
    pass


@pytest.fixture
def fake_aiohue(monkeypatch):
    mod = types.ModuleType("aiohue")
    mod.HueBridgeV2 = FakeBridgeV2
    mod.HueBridgeV1 = FakeBridgeV2
    mod.LinkButtonNotPressed = LinkButtonNotPressed
    mod.presses_left = 2

    async def create_app_key(host, device_type, websession=None):
        if mod.presses_left > 0:
            mod.presses_left -= 1
            raise LinkButtonNotPressed()
        return "app-key-123"
    mod.create_app_key = create_app_key
    monkeypatch.setitem(sys.modules, "aiohue", mod)
    FakeBridgeV2.instances.clear()
    return mod


@pytest.fixture
def paired(make_device, inventory, fake_aiohue):
    dev = make_device(id="hue", adapters=["hue"])
    inv = inventory
    inv.devices[dev.id] = dev
    ad = Adapter(dev, inv)
    ad.save_creds(app_key="k", api_version=2)
    return ad


def test_capabilities_names(make_device, inventory):
    names = [a.name for a in Adapter(make_device(), inventory).capabilities()]
    assert names == ["status", "lights", "rooms", "scenes", "on", "off", "brightness", "color", "temperature", "scene"]
    assert not any(a.confirm for a in Adapter(make_device(), inventory).capabilities())


def test_color_helpers():
    assert parse_color("red") == (255, 0, 0)
    assert parse_color("#00ff00") == (0, 255, 0)
    assert parse_color("nope") is None
    assert parse_kelvin("warm") == 2700 and parse_kelvin("4000") == 4000 and parse_kelvin("x") is None
    x, y = rgb_to_xy(255, 255, 255)
    assert abs(x - 0.3127) < 0.02 and abs(y - 0.329) < 0.02      # Hue's wide-gamut matrix, near D65
    assert kelvin_to_mirek(2700) == 370


def test_not_paired(make_device, inventory, fake_aiohue):
    res = asyncio.run(Adapter(make_device(), inventory).do("on", []))
    assert res.ok is False and "rce pair" in res.hint


def test_unknown_action(paired):
    res = asyncio.run(paired.do("dance", []))
    assert res.ok is False and "available:" in res.hint


def test_pair_polls_until_button_pressed(make_device, inventory, fake_aiohue, monkeypatch):
    from rce.adapters.base import PairContext
    dev = make_device(id="hue")
    inventory.devices[dev.id] = dev
    ad = Adapter(dev, inventory)
    reports = []

    async def probe():
        return 2
    monkeypatch.setattr(ad, "_probe_version", probe)
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep(monkeypatch))

    async def get_pin(prompt):
        return None
    res = asyncio.run(ad.pair(PairContext(get_pin=get_pin, report=lambda s, m: reports.append((s, m)), timeout=30)))
    assert res.ok, res.message
    assert reports[0][0] == "waiting_confirm" and "link button" in reports[0][1]
    assert ad.creds == {"app_key": "app-key-123", "api_version": 2}
    assert ad.is_paired()


def _fast_sleep(monkeypatch):
    real = asyncio.sleep

    async def fast(_seconds):
        await real(0)
    return fast


def test_status_counts_lights(paired):
    res = asyncio.run(paired.status())
    assert res.ok and res.data["lights"] == 2 and res.data["on"] == 1 and res.data["on_names"] == ["Desk"]
    assert FakeBridgeV2.instances[-1].fetched and FakeBridgeV2.instances[-1].closed


def test_on_single_light_by_name(paired, monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep(monkeypatch))
    res = asyncio.run(paired.do("on", ["couch"]))
    assert res.ok, res.message
    assert FakeBridgeV2.instances[-1].lights.calls == [("l2", {"on": True})]


def test_brightness_on_room_uses_grouped_light(paired, monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep(monkeypatch))
    res = asyncio.run(paired.do("brightness", ["40", "Living", "room"]))
    assert res.ok, res.message
    assert FakeBridgeV2.instances[-1].groups.grouped_light.calls == [("gl-living", {"brightness": 40.0, "on": True})]


def test_off_all_targets_bridge_home(paired, monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep(monkeypatch))
    res = asyncio.run(paired.do("off", []))
    assert res.ok
    assert FakeBridgeV2.instances[-1].groups.grouped_light.calls == [("gl-home", {"on": False})]


def test_color_and_temperature(paired, monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep(monkeypatch))
    res = asyncio.run(paired.do("color", ["red", "desk"]))
    assert res.ok
    lid, state = FakeBridgeV2.instances[-1].lights.calls[0]
    assert lid == "l1" and state["on"] is True and state["color_xy"][0] > 0.6
    res = asyncio.run(paired.do("temperature", ["warm", "desk"]))
    assert FakeBridgeV2.instances[-1].lights.calls[0] == ("l1", {"color_temp": 370, "on": True})
    res = asyncio.run(paired.do("color", ["ultraviolet"]))
    assert res.ok is False


def test_scene_by_name(paired):
    res = asyncio.run(paired.do("scene", ["relax"]))
    assert res.ok and FakeBridgeV2.instances[-1].scenes.recalled == ["s1"]
    res = asyncio.run(paired.do("scenes", []))
    assert res.data["scenes"][0] == {"id": "s1", "name": "Relax", "room": "Living room"}


def test_unknown_target(paired):
    res = asyncio.run(paired.do("on", ["garage"]))
    assert res.ok is False and "Desk" in res.hint and "Living room" in res.hint
