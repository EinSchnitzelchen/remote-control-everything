"""End to end: the REAL Shelly adapter (real httpx) against the documentation-based simulator on 127.0.0.1:80."""
from __future__ import annotations

import asyncio

import pytest

from rce.adapters.shelly import Adapter
from tests.sims.shelly import ShellySim, SimPortBusy

GEN1 = ["shelly1", "shelly25", "dimmer", "roller"]
GEN2 = ["plus1", "plus2pm", "plus2pm_cover", "plus_dimmer"]


def run(coro):
    return asyncio.run(coro)


def start(variant, **kw):
    sim = ShellySim(variant, **kw)
    try:
        return sim.start()
    except SimPortBusy as e:
        pytest.skip(f"port 80 busy: {e}")


@pytest.fixture
def sim_factory():
    sims = []

    def _f(variant, **kw):
        s = start(variant, **kw)
        sims.append(s)
        return s
    yield _f
    for s in sims:
        s.stop()


@pytest.fixture
def adapter(make_device, inventory):
    return Adapter(make_device(id="sh1", ip="127.0.0.1"), inventory)


def rpc_calls(sim):
    """(method, params) of every JSON-RPC frame the adapter POSTed to /rpc."""
    import json
    out = []
    for r in sim.requests:
        if r["path"] == "/rpc" and r["method"] == "POST":
            f = json.loads(r["body"])
            out.append((f["method"], f.get("params") or {}))
    return out


# ---------------------------------------------------------------- Gen1 relay

def test_gen1_shelly1_status_on_off_toggle_power_reboot(sim_factory, adapter):
    sim = sim_factory("shelly1")
    r = run(adapter.do("status", []))
    assert r.ok and r.data["gen"] == 1
    assert r.data["relays"] == [{"channel": 0, "on": False}]
    assert r.data["meters"][0]["power_w"] == 0

    r = run(adapter.do("on", []))
    assert r.ok and sim.on == [True]
    assert r.data["relays"][0]["on"] is True
    assert any(q["path"] == "/relay/0" and q["query"] == {"turn": "on"} for q in sim.requests)

    r = run(adapter.do("toggle", []))
    assert r.ok and sim.on == [False] and r.data["relays"][0]["on"] is False
    assert any(q["path"] == "/relay/0" and q["query"] == {"turn": "toggle"} for q in sim.requests)

    run(adapter.do("on", []))
    r = run(adapter.do("off", []))
    assert r.ok and sim.on == [False]

    r = run(adapter.do("power", []))
    assert r.ok and r.data["meters"][0]["power_w"] == 0

    before = sim.reboots
    r = run(adapter.do("reboot", []))
    assert r.ok and sim.reboots == before + 1
    assert any(q["path"] == "/reboot" for q in sim.requests)


def test_reboot_requires_confirmation_flag(adapter):
    assert adapter.action("reboot").confirm is True


def test_gen1_unknown_channel(sim_factory, adapter):
    sim = sim_factory("shelly1")
    r = run(adapter.do("on", ["5"]))
    assert not r.ok and r.hint
    assert sim.on == [False]


def test_gen1_two_channels_and_power(sim_factory, adapter):
    sim = sim_factory("shelly25")
    r = run(adapter.do("on", ["1"]))
    assert r.ok and sim.on == [False, True]
    assert [x["on"] for x in r.data["relays"]] == [False, True]
    assert any(q["path"] == "/relay/1" for q in sim.requests)
    r = run(adapter.do("toggle", ["0"]))
    assert sim.on == [True, True]
    r = run(adapter.do("off", ["1"]))
    assert sim.on == [True, False]
    r = run(adapter.do("power", []))
    assert r.ok and len(r.data["meters"]) == 2
    assert r.data["meters"][0]["power_w"] == 60.0 and r.data["meters"][1]["power_w"] == 0


# ---------------------------------------------------------------- Gen1 dimmer

def test_gen1_dimmer(sim_factory, adapter):
    sim = sim_factory("dimmer")
    r = run(adapter.do("status", []))
    assert r.ok and r.data["lights"][0]["on"] is False and r.data["relays"] == []
    r = run(adapter.do("on", []))
    assert r.ok and sim.lights[0]["ison"] is True
    assert any(q["path"] == "/light/0" and q["query"].get("turn") == "on" for q in sim.requests)
    r = run(adapter.do("brightness", ["40"]))
    assert r.ok and sim.brightness == 40 and sim.lights[0]["ison"] is True
    assert r.data["lights"][0]["brightness"] == 40
    r = run(adapter.do("toggle", []))
    assert sim.lights[0]["ison"] is False
    r = run(adapter.do("brightness", ["75"]))          # must switch it on again as well
    assert sim.lights[0]["ison"] is True and sim.brightness == 75
    r = run(adapter.do("brightness", ["0"]))
    assert r.ok and sim.lights[0]["ison"] is False
    r = run(adapter.do("brightness", ["abc"]))
    assert not r.ok
    r = run(adapter.do("power", []))
    assert r.ok and r.data["meters"]


# ---------------------------------------------------------------- Gen1 roller

def test_gen1_roller(sim_factory, adapter):
    sim = sim_factory("roller")
    r = run(adapter.do("status", []))
    assert r.ok and r.data["covers"] == [{"cover": 0, "state": "stop", "position": 50}]
    r = run(adapter.do("close", []))
    assert r.ok and sim.covers[0]["moving"] == "close"
    assert any(q["path"] == "/roller/0" and q["query"] == {"go": "close"} for q in sim.requests)
    assert r.data["covers"][0]["state"] == "close"
    sim.settle()
    r = run(adapter.do("status", []))
    assert r.data["covers"][0]["position"] == 0
    r = run(adapter.do("open", []))
    assert sim.covers[0]["moving"] == "open"
    r = run(adapter.do("stop", []))
    assert r.ok and sim.covers[0]["moving"] is None and sim.cover_state == "stop"
    assert any(q["query"] == {"go": "stop"} for q in sim.requests)
    r = run(adapter.do("open", ["3"]))
    assert not r.ok


# ---------------------------------------------------------------- Gen1 auth

def test_gen1_auth(sim_factory, adapter, fake_keyring):
    sim = sim_factory("shelly1", password="s3cret")
    r = run(adapter.do("on", []))                                  # no stored password
    assert not r.ok and "password" in r.message and "rce login shelly" in (r.hint or "")
    assert sim.on == [False]
    fake_keyring[adapter.secret_key] = {"password": "wrong"}
    r = run(adapter.do("status", []))
    assert not r.ok and "rce login shelly" in (r.hint or "")
    assert sim.on == [False]
    fake_keyring[adapter.secret_key] = {"password": "s3cret"}
    r = run(adapter.do("on", []))
    assert r.ok and sim.on == [True]
    assert any((q["authorization"] or "").startswith("Basic ") for q in sim.requests if q["path"] == "/relay/0")
    assert run(adapter.status()).ok


# ---------------------------------------------------------------- Gen2 switches

def test_gen2_plus1(sim_factory, adapter):
    sim = sim_factory("plus1")
    r = run(adapter.do("status", []))
    assert r.ok and r.data["gen"] == 2 and r.data["relays"] == [{"channel": 0, "on": False}]
    assert r.data["meters"] == []                              # Plus 1 has no power meter
    r = run(adapter.do("on", []))
    assert r.ok and sim.on == [True] and r.data["relays"][0]["on"] is True
    assert ("Switch.Set", {"id": 0, "on": True}) in rpc_calls(sim)
    r = run(adapter.do("toggle", []))
    assert sim.on == [False]
    r = run(adapter.do("on", []))
    r = run(adapter.do("off", []))
    assert r.ok and sim.on == [False]
    before = sim.reboots
    assert run(adapter.do("reboot", [])).ok and sim.reboots == before + 1
    assert ("Shelly.Reboot", {}) in rpc_calls(sim)


def test_gen2_plus1_null_result_documented_as_params(sim_factory, adapter):
    """The docs show {"id","src","params": null} for null results; the adapter must not care."""
    sim = sim_factory("plus1", null_result_key="params")
    assert run(adapter.do("reboot", [])).ok and sim.reboots == 1


def test_gen2_plus2pm_channels_and_energy(sim_factory, adapter):
    sim = sim_factory("plus2pm", load_watts=40.0)
    r = run(adapter.do("on", ["1"]))
    assert r.ok and sim.on == [False, True]
    assert ("Switch.Set", {"id": 1, "on": True}) in rpc_calls(sim)
    r = run(adapter.do("toggle", ["0"]))
    assert sim.on == [True, True]
    r = run(adapter.do("power", []))
    assert r.ok
    m = {x["channel"]: x for x in r.data["meters"]}
    assert m[0]["power_w"] == 40.0 and m[1]["power_w"] == 41.0
    assert m[0]["voltage_v"] == 230.1 and m[0]["energy_wh"] == pytest.approx(11.679)
    r = run(adapter.do("off", ["0"]))
    assert sim.on == [False, True]
    r = run(adapter.do("power", []))
    assert {x["channel"]: x["power_w"] for x in r.data["meters"]}[0] == 0


def test_gen2_unknown_channel_error_reply(sim_factory, adapter):
    sim = sim_factory("plus2pm")
    r = run(adapter.do("on", ["7"]))
    assert not r.ok and r.hint
    assert sim.on == [False, False]


def test_gen2_device_answers_error(sim_factory, adapter):
    """Cover-profile device has no switch component: Switch.Set -> -105 error."""
    sim = sim_factory("plus2pm_cover")
    r = run(adapter.do("on", []))
    assert not r.ok and r.hint
    assert ("Switch.Set", {"id": 0, "on": True}) in rpc_calls(sim)


# ---------------------------------------------------------------- Gen2 dimmer / cover

def test_gen2_light(sim_factory, adapter):
    sim = sim_factory("plus_dimmer")
    r = run(adapter.do("status", []))
    assert r.ok and r.data["lights"] == [{"channel": 0, "on": False, "brightness": 100}]
    r = run(adapter.do("on", []))
    assert r.ok and sim.lights[0]["ison"]
    r = run(adapter.do("brightness", ["30"]))
    assert r.ok and sim.brightness == 30 and sim.lights[0]["ison"]
    assert r.data["lights"][0]["brightness"] == 30
    r = run(adapter.do("toggle", []))
    assert not sim.lights[0]["ison"]
    r = run(adapter.do("brightness", ["60"]))
    assert sim.lights[0]["ison"] and sim.brightness == 60
    r = run(adapter.do("off", []))
    assert not sim.lights[0]["ison"]
    calls = rpc_calls(sim)
    assert ("Light.Set", {"id": 0, "brightness": 30, "on": True}) in calls
    assert ("Light.Toggle", {"id": 0}) in calls


def test_gen2_cover(sim_factory, adapter):
    sim = sim_factory("plus2pm_cover")
    r = run(adapter.do("status", []))
    assert r.ok and r.data["covers"] == [{"cover": 0, "state": "open", "position": 100}]
    r = run(adapter.do("close", []))
    assert r.ok and sim.covers[0]["moving"] == "close" and r.data["covers"][0]["state"] == "closing"
    sim.settle()
    r = run(adapter.do("status", []))
    assert r.data["covers"][0] == {"cover": 0, "state": "closed", "position": 0}
    r = run(adapter.do("open", []))
    assert sim.cover_state == "opening"
    r = run(adapter.do("stop", []))
    assert r.ok and sim.cover_state == "stopped"
    calls = rpc_calls(sim)
    for m in ("Cover.Close", "Cover.Open", "Cover.Stop"):
        assert (m, {"id": 0}) in calls
    assert not run(adapter.do("open", ["4"])).ok
    r = run(adapter.do("power", []))
    assert r.ok and r.data["meters"][0]["power_w"] == 0


def test_gen2_uncalibrated_cover_has_no_position(sim_factory, adapter):
    sim_factory("plus2pm_cover", calibrated=False)
    r = run(adapter.do("status", []))
    assert r.ok and r.data["covers"][0]["position"] is None


# ---------------------------------------------------------------- Gen2 auth (digest SHA-256)

def test_gen2_digest_auth(sim_factory, adapter, fake_keyring):
    sim = sim_factory("plus1", password="s3cret")
    r = run(adapter.do("on", []))
    assert not r.ok and "password" in r.message and "rce login shelly" in (r.hint or "")
    assert sim.on == [False]
    fake_keyring[adapter.secret_key] = {"password": "wrong"}
    r = run(adapter.do("on", []))
    assert not r.ok and "rce login shelly" in (r.hint or "")
    assert sim.on == [False]
    fake_keyring[adapter.secret_key] = {"password": "s3cret"}
    r = run(adapter.do("on", []))
    assert r.ok, r
    assert sim.on == [True]
    assert any((q["authorization"] or "").startswith("Digest ") and q["status"] == 200 for q in sim.requests)
    assert run(adapter.status()).ok


def test_gen2_auth_enabled_reported_by_shelly_endpoint(sim_factory, adapter):
    sim = sim_factory("plus1", password="x")
    import httpx
    info = httpx.get("http://127.0.0.1/shelly").json()
    assert info["gen"] == 2 and info["auth_en"] is True and info["auth_domain"] == sim.device_id


def test_unreachable_device_reports_hint(adapter):
    r = run(adapter.do("on", []))              # nothing listens (or: whatever listens is not a Shelly)
    assert not r.ok and r.hint


def test_login_verifies_password(sim_factory, adapter):
    sim = sim_factory("plus1", password="s3cret")
    assert run(adapter._verify("s3cret")) is True
    assert run(adapter._verify("nope")) is False


def test_temperature_reported(sim_factory, adapter):
    sim_factory("plus1")
    assert run(adapter.status()).data["temperature_c"] == 53.3           # docs: switch:0.temperature.tC


def test_gen1_temperature_reported(sim_factory, adapter):
    sim_factory("shelly25")
    assert run(adapter.status()).data["temperature_c"] == 43.8           # docs: /status "tmp".tC
