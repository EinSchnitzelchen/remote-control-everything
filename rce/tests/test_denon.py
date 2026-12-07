"""denon adapter with denonavr fully mocked."""
from __future__ import annotations

import asyncio
import sys
import types

import pytest


class FakeReceiver:
    instances: list["FakeReceiver"] = []
    unreachable = False

    def __init__(self, host, name=None, show_all_inputs=False, add_zones=None, timeout=2.0, **kw):
        self.host, self.timeout = host, timeout
        self.calls: list = []
        self.power, self.state = "ON", "playing"
        self.volume, self.muted = -40.0, False
        self.input_func, self.input_func_list = "TV Audio", ["TV Audio", "Blu-ray", "HEOS Music", "Game"]
        self.sound_mode, self.sound_mode_list, self.support_sound_mode = "STEREO", ["STEREO", "DOLBY DIGITAL", "AUTO"], True
        self.title, self.artist, self.album, self.station = None, None, None, None
        self.name, self.model_name, self.manufacturer = "Denon AVR", "AVR-X2700H", "Denon"
        self.updates = 0
        FakeReceiver.instances.append(self)

    async def async_setup(self):
        if FakeReceiver.unreachable:
            raise OSError("timeout")

    async def async_update(self):
        self.updates += 1

    async def async_power_on(self):
        self.calls.append(("power_on",))
        self.power = "ON"

    async def async_power_off(self):
        self.calls.append(("power_off",))
        self.power = "STANDBY"

    async def async_set_volume(self, volume):
        self.calls.append(("set_volume", volume))
        self.volume = volume

    async def async_volume_up(self):
        self.calls.append(("volume_up",))
        self.volume += 0.5

    async def async_volume_down(self):
        self.calls.append(("volume_down",))

    async def async_mute(self, mute):
        self.calls.append(("mute", mute))
        self.muted = mute

    async def async_set_input_func(self, input_func):
        self.calls.append(("input", input_func))
        self.input_func = input_func

    async def async_set_sound_mode(self, sound_mode):
        self.calls.append(("sound_mode", sound_mode))
        self.sound_mode = sound_mode

    async def async_play(self):
        self.calls.append(("play",))

    async def async_pause(self):
        self.calls.append(("pause",))

    async def async_next_track(self):
        self.calls.append(("next",))

    async def async_previous_track(self):
        self.calls.append(("previous",))


@pytest.fixture
def fake_lib(monkeypatch):
    FakeReceiver.instances.clear()
    FakeReceiver.unreachable = False
    mod = types.ModuleType("denonavr")
    mod.DenonAVR = FakeReceiver
    monkeypatch.setitem(sys.modules, "denonavr", mod)
    return mod


@pytest.fixture
def adapter(fake_lib, make_device, inventory, monkeypatch):
    import rce.adapters.denon as mod
    real_sleep = asyncio.sleep

    async def fast_sleep(seconds, *a, **kw):
        await real_sleep(0)
    monkeypatch.setattr(mod.asyncio, "sleep", fast_sleep)
    from rce.adapters.denon import Adapter
    dev = make_device(id="avr", adapter="denon", adapters=["denon"])
    inventory.devices[dev.id] = dev
    return Adapter(dev, inventory)


def test_capabilities(adapter):
    names = {a.name for a in adapter.capabilities()}
    for n in ("status", "on", "off", "power", "volume", "volume_up", "volume_down", "mute", "unmute", "input", "inputs",
              "sound_mode", "sound_modes"):
        assert n in names
    assert not any(a.confirm for a in adapter.capabilities())
    assert not adapter.needs_pairing and adapter.is_paired()


def test_unknown_action(adapter):
    res = asyncio.run(adapter.do("spin", []))
    assert not res.ok and "unknown action" in res.message


def test_volume_percent_and_db(adapter):
    res = asyncio.run(adapter.do("volume", ["50"]))
    recv = FakeReceiver.instances[-1]
    assert res.ok and ("set_volume", -31.0) in recv.calls and res.data["volume_db"] == -31.0 and res.data["volume"] == 50
    assert recv.updates == 2                      # once on connect, once after the command
    asyncio.run(adapter.do("volume", ["-35"]))
    assert ("set_volume", -35.0) in FakeReceiver.instances[-1].calls
    asyncio.run(adapter.do("volume", ["-20.5db"]))
    assert ("set_volume", -20.5) in FakeReceiver.instances[-1].calls
    asyncio.run(adapter.do("volume", ["100"]))
    assert ("set_volume", 18.0) in FakeReceiver.instances[-1].calls
    res = asyncio.run(adapter.do("volume", ["loud"]))
    assert not res.ok


def test_volume_helpers():
    from rce.adapters.denon import db_to_pct, parse_volume, pct_to_db
    assert pct_to_db(0) == -80.0 and pct_to_db(100) == 18.0
    assert db_to_pct(-80.0) == 0 and db_to_pct(18.0) == 100 and db_to_pct(None) is None
    assert parse_volume("+5") == 5.0 and parse_volume("-90") == -80.0 and parse_volume("x") is None


def test_input_and_sound_mode_matching(adapter):
    res = asyncio.run(adapter.do("input", ["blu-ray"]))
    assert res.ok and ("input", "Blu-ray") in FakeReceiver.instances[-1].calls and res.data["input"] == "Blu-ray"
    asyncio.run(adapter.do("input", ["heos"]))
    assert ("input", "HEOS Music") in FakeReceiver.instances[-1].calls
    res = asyncio.run(adapter.do("input", ["Phono"]))
    assert not res.ok and "Blu-ray" in res.hint
    res = asyncio.run(adapter.do("sound_mode", ["dolby", "digital"]))
    assert res.ok and ("sound_mode", "DOLBY DIGITAL") in FakeReceiver.instances[-1].calls
    res = asyncio.run(adapter.do("inputs", []))
    assert res.ok and res.data["inputs"] == ["TV Audio", "Blu-ray", "HEOS Music", "Game"] and res.data["current"] == "TV Audio"
    res = asyncio.run(adapter.do("sound_modes", []))
    assert res.ok and res.data["current"] == "STEREO"


def test_power_and_mute(adapter):
    res = asyncio.run(adapter.do("power", []))
    assert res.ok and ("power_off",) in FakeReceiver.instances[-1].calls and res.data["on"] is False
    res = asyncio.run(adapter.do("off", []))
    assert ("power_off",) in FakeReceiver.instances[-1].calls
    res = asyncio.run(adapter.do("mute", []))
    assert res.ok and res.data["muted"] is True
    res = asyncio.run(adapter.status())
    assert res.ok and res.data["model"] == "AVR-X2700H" and res.data["volume"] == 41


def test_unreachable_and_wol(adapter, monkeypatch):
    from rce.adapters import wol
    from rce.adapters.base import Result
    calls = []

    async def fake_do(self, action, args):
        calls.append(action)
        return Result(True, "sent")
    monkeypatch.setattr(wol.Adapter, "do", fake_do)
    FakeReceiver.unreachable = True
    res = asyncio.run(adapter.do("volume_up", []))
    assert not res.ok and "cannot reach" in res.message
    res = asyncio.run(adapter.do("on", []))
    assert res.ok and calls == ["wake"]
