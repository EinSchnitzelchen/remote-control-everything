"""Vestel adapter end to end against the replay simulator (real httpx, real sockets, no mocks)."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from sims.vestel import PortBusy, VestelTv  # noqa: E402

from rce.adapters.vestel import KEYS, Adapter  # noqa: E402


RUNNING: list[VestelTv] = []          # simulators of the current test; do() waits for them to settle


@pytest.fixture
def tv_factory(make_device, inventory):
    started = RUNNING
    started.clear()

    def make(**kwargs):
        sim = VestelTv(**kwargs)
        try:
            sim.start()
        except PortBusy as exc:
            pytest.skip(str(exc))
        started.append(sim)
        dev = make_device(id="telefunken-tv", ip="127.0.0.1", mac=None, name="TELEFUNKEN TV",
                          device_class="vestel_tv", label="Vestel TV", adapter="vestel", adapters=["vestel", "dlna", "wol"])
        inventory.merge(dev)
        return sim, Adapter(dev, inventory)
    yield make
    for sim in started:
        sim.stop()
    started.clear()


def do(adapter, action, *args):
    res = asyncio.run(adapter.do(action, list(args)))
    for sim in RUNNING:
        sim.wait_idle()            # like the TV, the simulator acts a moment after it answered
    return res


def test_status_reads_power_state_and_model(tv_factory):
    sim, tv = tv_factory()
    res = asyncio.run(tv.status())
    assert res.ok
    assert res.data["power"] == "on" and res.data["tv_state"] == "PLAYER_PORTAL"
    assert res.data["modelName"] == "Vestel_MB211" and res.data["software_version"] == "3.33.21.0"
    assert any("<command>tvstate</command>" in body for _, _, _, body in sim.requests)


def test_keys_arrive_in_the_documented_form(tv_factory):
    sim, tv = tv_factory()
    assert do(tv, "ok").ok and do(tv, "home").ok and do(tv, "key", "1048").ok
    assert sim.keys == [KEYS["ok"], KEYS["home"], 1048]
    method, path, ctype, body = sim.requests[0]
    assert (method, path) == ("POST", "/apps/SmartCenter")
    assert body == "<?xml version='1.0' ?><remote><key code='1053'/></remote>"


def test_volume_keys_change_the_tv(tv_factory):
    sim, tv = tv_factory(volume=9)
    do(tv, "volume_up"), do(tv, "volume_up"), do(tv, "volume_down")
    assert sim.volume == 10


def test_channel_number_is_typed_digit_by_digit(tv_factory):
    sim, tv = tv_factory()
    assert do(tv, "channel", "12").ok
    assert sim.keys == [1001, 1002]


def test_launch_netflix_uses_dial(tv_factory):
    sim, tv = tv_factory()
    res = do(tv, "launch", "netflix")
    assert res.ok and sim.apps["Netflix"] == "running" and sim.keys == []
    assert do(tv, "apps").data["apps"]["Netflix"] == "running"
    assert asyncio.run(tv.status()).data["tv_state"] == "NETFLIX"


def test_youtube_falls_back_to_the_remote_key_when_dial_refuses(tv_factory):
    sim, tv = tv_factory(youtube_dial=403)
    res = do(tv, "launch", "youtube")
    assert res.ok and sim.keys == [1062] and sim.apps["YouTube"] == "running"


def test_unknown_app_is_refused_with_a_hint(tv_factory):
    _, tv = tv_factory()
    res = do(tv, "launch", "Teletubbies")
    assert not res.ok and res.hint


def test_light_standby_round_trip(tv_factory):
    sim, tv = tv_factory(standby="light")
    assert do(tv, "off").ok and sim.power == "standby" and sim.keys == [1012]
    assert asyncio.run(tv.status()).data["power"] == "standby"
    res = do(tv, "off")
    assert res.ok and res.message == "already in standby" and sim.keys == [1012]      # no second toggle
    assert do(tv, "on").ok and sim.power == "on" and sim.keys == [1012, 1012]
    res = do(tv, "on")
    assert res.ok and res.message == "already on" and sim.keys == [1012, 1012]


def test_deep_standby_tv_leaves_the_network_and_on_needs_a_mac(tv_factory):
    sim, tv = tv_factory(standby="deep")
    assert do(tv, "off").ok
    for _ in range(40):                      # the TV drops off shortly after the key
        if not sim._servers:
            break
        asyncio.run(asyncio.sleep(0.05))
    status = asyncio.run(tv.status())
    assert status.ok and status.data["reachable"] is False
    res = do(tv, "on")                       # the test device has no MAC: Wake-on-LAN is impossible
    assert not res.ok and "MAC" in res.message and res.hint


@pytest.mark.parametrize("variant,expected_path", [("unquoted", "/apps/SmartCenter"), ("legacy", "/apps/vr/remote")])
def test_firmware_variants_are_found_and_remembered(tv_factory, variant, expected_path):
    sim, tv = tv_factory(key_variant=variant)
    assert do(tv, "ok").ok and sim.keys == [1053]
    assert tv.creds["key_variant"][0] == expected_path
    before = len(sim.requests)
    assert do(tv, "menu").ok and sim.keys == [1053, 1048]
    assert len(sim.requests) - before == 1, "the remembered variant must be tried first"
