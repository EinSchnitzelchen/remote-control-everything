"""End to end: the REAL Tasmota adapter (real httpx) against the documentation-based simulator on 127.0.0.1:80."""
from __future__ import annotations

import asyncio

import pytest

from rce.adapters.tasmota import Adapter
from tests.sims.tasmota import TasmotaSim, SimPortBusy


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def sim_factory():
    sims = []

    def _f(variant, **kw):
        s = TasmotaSim(variant, **kw)
        try:
            s.start()
        except SimPortBusy as e:
            pytest.skip(f"port 80 busy: {e}")
        sims.append(s)
        return s
    yield _f
    for s in sims:
        s.stop()


@pytest.fixture
def adapter(make_device, inventory):
    return Adapter(make_device(id="ta1", ip="127.0.0.1"), inventory)


# ---------------------------------------------------------------- single relay

def test_relay_status_on_off_toggle(sim_factory, adapter):
    sim = sim_factory("relay")
    r = run(adapter.do("status", []))
    assert r.ok and r.data["power"] == {"POWER": "OFF"}
    assert r.data["module"] == 1 and r.data["version"] == "13.4.0(tasmota)" and r.data["wifi_rssi"] == 100
    assert r.data["friendly_names"] == ["Tasmota"]

    r = run(adapter.do("on", []))
    assert r.ok and sim.on == [True] and r.data["power"] == {"POWER": "ON"}
    assert "Power ON" in sim.commands
    r = run(adapter.do("toggle", []))
    assert r.ok and sim.on == [False] and r.data["power"] == {"POWER": "OFF"}
    assert "Power TOGGLE" in sim.commands
    run(adapter.do("on", ["1"]))
    assert sim.on == [True] and "Power1 ON" in sim.commands
    r = run(adapter.do("off", []))
    assert r.ok and sim.on == [False] and "Power OFF" in sim.commands


def test_relay_restart_and_confirm_flag(sim_factory, adapter):
    sim = sim_factory("relay")
    assert adapter.action("restart").confirm is True and adapter.action("command").confirm is True
    r = run(adapter.do("restart", []))
    assert r.ok and sim.restarts == 1 and "Restart 1" in sim.commands
    assert r.data["response"] == {"Restart": "Restarting"}


def test_relay_has_no_light_commands_or_energy(sim_factory, adapter):
    sim = sim_factory("relay")
    r = run(adapter.do("brightness", ["50"]))          # Dimmer is unknown on a plain relay
    assert not r.ok and "Dimmer 50" in sim.commands
    r = run(adapter.do("power", []))
    assert not r.ok and "energy" in r.message
    assert "Status 8" in sim.commands or "Status 10" in sim.commands


def test_raw_command_and_unknown_command(sim_factory, adapter):
    sim = sim_factory("relay")
    r = run(adapter.do("command", ["Power1 ON"]))
    assert r.ok and sim.on == [True] and r.data["response"] == {"POWER": "ON"}
    r = run(adapter.do("command", ["Backlog Power1 OFF; Power1 ON"]))
    assert r.ok and sim.on == [True]
    r = run(adapter.do("command", ["Frobnicate 1"]))      # device says {"Command":"Unknown"}
    assert not r.ok and r.data["response"] == {"Command": "Unknown"}


# ---------------------------------------------------------------- two relays

def test_two_relays_channel_selection(sim_factory, adapter):
    sim = sim_factory("relay2")
    r = run(adapter.do("status", []))
    assert r.data["power"] == {"POWER1": "OFF", "POWER2": "OFF"} and len(r.data["friendly_names"]) == 2
    r = run(adapter.do("on", ["2"]))
    assert r.ok and sim.on == [False, True] and "Power2 ON" in sim.commands
    assert r.data["power"] == {"POWER1": "OFF", "POWER2": "ON"}
    r = run(adapter.do("on", []))                      # default relay 1
    assert sim.on == [True, True]
    r = run(adapter.do("toggle", ["1"]))
    assert sim.on == [False, True]
    r = run(adapter.do("off", ["2"]))
    assert sim.on == [False, False]
    r = run(adapter.do("on", ["0"]))                   # Power0 = all outputs (documented)
    assert sim.on == [True, True]


def test_two_relays_unknown_relay(sim_factory, adapter):
    sim = sim_factory("relay2")
    r = run(adapter.do("on", ["3"]))
    assert not r.ok and sim.on == [False, False]


# ---------------------------------------------------------------- RGBCW bulb

def test_bulb_on_off_brightness_color_ct(sim_factory, adapter):
    sim = sim_factory("bulb")
    r = run(adapter.do("status", []))
    assert r.ok and r.data["power"] == {"POWER": "OFF"} and r.data["dimmer"] == 100 and r.data["ct"] == 327
    r = run(adapter.do("on", []))
    assert sim.on == [True]
    r = run(adapter.do("brightness", ["35"]))
    assert r.ok and sim.dimmer == 35 and r.data["dimmer"] == 35 and "Dimmer 35" in sim.commands
    r = run(adapter.do("color", ["red"]))
    assert r.ok and sim.rgb == (255, 0, 0)
    assert r.data["color"].startswith("FF0000") and "Color #FF0000" in sim.commands
    r = run(adapter.do("color", ["#00ff80"]))
    assert r.ok and sim.rgb == (0, 255, 128)
    r = run(adapter.do("temperature", ["2700"]))
    assert r.ok and sim.ct == 370 and r.data["ct"] == 370          # 1e6 / 2700 mireds
    r = run(adapter.do("temperature", ["cool"]))
    assert r.ok and 153 <= sim.ct <= 200
    r = run(adapter.do("off", []))
    assert sim.on == [False]


def test_bulb_brightness_switches_a_dark_light_on(sim_factory, adapter):
    """Docs (SetOption20 default 0): Dimmer/Color/CT turn the light on."""
    sim = sim_factory("bulb")
    assert run(adapter.do("brightness", ["60"])).ok
    assert sim.on == [True] and sim.dimmer == 60
    run(adapter.do("off", []))
    assert run(adapter.do("color", ["blue"])).ok and sim.on == [True]


def test_bulb_brightness_zero_and_bad_input(sim_factory, adapter):
    sim = sim_factory("bulb")
    run(adapter.do("on", []))
    r = run(adapter.do("brightness", ["0"]))
    assert r.ok and sim.on == [False]
    assert not run(adapter.do("brightness", ["abc"])).ok
    assert not run(adapter.do("color", ["notacolour"])).ok
    assert not run(adapter.do("temperature", ["xyz"])).ok


# ---------------------------------------------------------------- plug with energy

def test_plug_energy_readings(sim_factory, adapter):
    sim = sim_factory("plug_energy", load_watts=55.0)
    r = run(adapter.do("status", []))
    assert r.ok and r.data["energy"]["power_w"] == 0 and r.data["energy"]["total_kwh"] == 3.185
    run(adapter.do("on", []))
    r = run(adapter.do("power", []))
    assert r.ok and r.data["power_w"] == 55.0 and r.data["voltage_v"] == 231
    assert r.data["today_kwh"] == 0.127 and r.data["yesterday_kwh"] == 3.058 and r.data["total_kwh"] == 3.185
    assert r.data["current_a"] == pytest.approx(55.0 / 231, abs=1e-3)
    assert r.data["apparent_power_va"] == 55.0
    r = run(adapter.do("status", []))
    assert r.data["energy"]["power_w"] == 55.0 and r.data["energy"]["voltage_v"] == 231
    run(adapter.do("off", []))
    assert run(adapter.do("power", [])).data["power_w"] == 0


# ---------------------------------------------------------------- auth

@pytest.mark.parametrize("auth_status", [401, 200])
def test_web_password(sim_factory, adapter, fake_keyring, auth_status):
    sim = sim_factory("relay", password="s3cret", auth_status=auth_status)
    r = run(adapter.do("on", []))                                  # nothing stored
    assert not r.ok and "rce login tasmota" in (r.hint or "") and sim.on == [False]
    assert not run(adapter.status()).ok
    fake_keyring[adapter.secret_key] = {"password": "wrong"}
    r = run(adapter.do("on", []))
    assert not r.ok and "rce login tasmota" in (r.hint or "") and sim.on == [False]
    assert sim.commands == []                                       # nothing got through
    fake_keyring[adapter.secret_key] = {"password": "s3cret"}
    r = run(adapter.do("on", []))
    assert r.ok and sim.on == [True]
    assert any(q["query"].get("user") == "admin" and q["query"].get("password") == "s3cret"
               and q["query"].get("cmnd") == "Power ON" for q in sim.requests)
    assert run(adapter.status()).ok


def test_password_with_special_characters(sim_factory, adapter, fake_keyring):
    sim = sim_factory("relay", password="p&ss w=rd#1%")
    fake_keyring[adapter.secret_key] = {"password": "p&ss w=rd#1%"}
    assert run(adapter.do("on", [])).ok and sim.on == [True]


def test_unreachable_or_not_tasmota(adapter):
    r = run(adapter.do("on", []))
    assert not r.ok and r.hint
