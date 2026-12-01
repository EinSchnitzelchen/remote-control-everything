"""End to end: the REAL eWeLink adapter (real httpx, real crypto) against a documentation-based device simulator.

Only zeroconf's two classes are replaced (multicast is forbidden in tests); they hand back the simulator's TXT record.
Assertions look at the adapter's Result AND at the simulator's state / recorded requests.
"""
from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("cryptography", reason="needs cryptography (the ewelink extra)")

from sims.ewelink import EweLinkSim, PortBusy  # noqa: E402

SERVICE = "_ewelink._tcp.local."
KEY = "sim-device-key-0001"
DID = "1000abcdef"


@pytest.fixture
def mk(make_device, inventory, monkeypatch):
    """Factory: start a simulator of `kind`, return (adapter, sim). Simulators are stopped at teardown."""
    sims: list[EweLinkSim] = []
    state = {"sim": None}

    import zeroconf.asyncio as zc

    class FakeZeroconf:
        zeroconf = object()

        async def async_close(self):
            pass

    class FakeInfo:
        def __init__(self, *a, **kw):
            self.properties = {}

        async def async_request(self, zeroconf, timeout, question_type=None):
            self.properties = state["sim"].properties()
            return True

    monkeypatch.setattr(zc, "AsyncZeroconf", FakeZeroconf)
    monkeypatch.setattr(zc, "AsyncServiceInfo", FakeInfo)

    def _mk(kind="plug", devicekey=KEY, sim_key=KEY, deviceid=DID, adapter_deviceid=DID, uiid=None):
        from rce.adapters.ewelink import Adapter
        sim = EweLinkSim(kind, deviceid=deviceid, devicekey=sim_key)
        try:
            sim.start()
        except PortBusy as exc:
            pytest.skip(str(exc))
        sims.append(sim)
        state["sim"] = sim
        mdns = {"id": adapter_deviceid, "type": sim.TYPES[kind], "_port": str(sim.port)}
        if sim.encrypt:
            mdns["encrypt"] = "true"
        dev = make_device(id="ewelink-" + adapter_deviceid, ip="127.0.0.1", name="eWeLink_" + adapter_deviceid,
                          device_class="ewelink", adapter="ewelink", adapters=["ewelink"],
                          extra={"mdns": {SERVICE: mdns}})
        inventory.merge(dev)
        ad = Adapter(dev, inventory)
        ad.creds.update(deviceid=adapter_deviceid, devicekey=devicekey, port=sim.port)
        if uiid:
            ad.creds["uiid"] = uiid
        return ad, sim

    yield _mk
    for s in sims:
        s.stop()


def run(ad, action, *args):
    return asyncio.run(ad.do(action, list(args)))


def posts(sim):
    return [r for r in sim.requests if r["command"] not in ("info",)]


# ---- state through mDNS ----------------------------------------------------------------
def test_txt_record_is_encrypted_and_chunked():
    sim = EweLinkSim("strip4")
    txt = sim.txt_record()
    assert txt["encrypt"] == "true" and "iv" in txt and "data1" in txt
    assert all(len(txt[k]) <= 249 for k in txt if k.startswith("data"))
    assert "switch" not in txt["data1"]  # really ciphertext


def test_status_decrypts_single_switch(mk):
    ad, sim = mk("plug")
    sim.switches[0] = "on"
    res = asyncio.run(ad.status())
    assert res.ok and res.data["switch"] == "on" and res.data["startup"] == "off"


def test_status_strip_reports_channels(mk):
    ad, sim = mk("strip4")
    sim.switches[:] = ["on", "off", "on", "off"]
    res = asyncio.run(ad.status())
    assert res.ok
    assert res.data["channels"] == {0: "on", 1: "off", 2: "on", 3: "off"}


def test_status_wrong_key_fails_cleanly(mk):
    ad, sim = mk("plug", devicekey="some-other-key")
    res = asyncio.run(ad.status())
    assert not res.ok and res.hint


# ---- single switch ----------------------------------------------------------------------
def test_on_off_toggle_single(mk):
    ad, sim = mk("plug")
    res = run(ad, "on")
    assert res.ok and sim.switches == ["on"]
    assert res.data.get("switch") == "on"  # adapter re-read the state from the TXT record
    assert run(ad, "off").ok and sim.switches == ["off"]
    assert run(ad, "toggle").ok and sim.switches == ["on"]
    assert run(ad, "toggle").ok and sim.switches == ["off"]
    cmds = [r["command"] for r in posts(sim)]
    assert set(cmds) == {"switch"}
    # every request was really encrypted and decrypted by the simulator
    assert all(r["encrypted"] and r["data"] is not None and r["error"] == 0 for r in sim.requests)
    body = json.loads(sim.requests[0]["raw"])
    assert body["deviceid"] == DID and "sequence" in body and "selfApikey" in body and "iv" in body
    assert isinstance(body["data"], str)


def test_lan_mode_rejects_unencrypted_request(mk):
    import httpx
    ad, sim = mk("plug")
    r = httpx.post(f"http://127.0.0.1:{sim.port}/zeroconf/switch",
                   json={"sequence": "1", "deviceid": DID, "selfApikey": "123", "data": {"switch": "on"}})
    assert r.json()["error"] == 401
    assert sim.switches == ["off"]
    # and the adapter's own request is accepted, proving it encrypts
    assert run(ad, "on").ok and sim.switches == ["on"]


# ---- multi channel ----------------------------------------------------------------------
def test_strip_single_channel(mk):
    ad, sim = mk("strip4")
    assert run(ad, "on", "2").ok
    assert sim.switches == ["off", "off", "on", "off"]
    assert [r["command"] for r in posts(sim)] == ["switches"]
    assert run(ad, "off", "2").ok and sim.switches == ["off"] * 4


def test_strip_all_channels(mk):
    ad, sim = mk("strip4")
    assert run(ad, "on").ok and sim.switches == ["on"] * 4
    assert run(ad, "off").ok and sim.switches == ["off"] * 4


def test_strip_toggle_channel(mk):
    ad, sim = mk("strip2")
    sim.switches[:] = ["off", "on"]
    assert run(ad, "toggle", "1").ok
    assert sim.switches == ["off", "off"]
    assert run(ad, "toggle", "0").ok
    assert sim.switches == ["on", "off"]


def test_channels_action(mk):
    ad, sim = mk("strip4")
    sim.switches[:] = ["on", "off", "off", "on"]
    res = run(ad, "channels")
    assert res.ok and res.data["channels"] == {0: "on", 1: "off", 2: "off", 3: "on"}


# ---- DIY (plain) ------------------------------------------------------------------------
def test_diy_plain_requests(mk):
    ad, sim = mk("diy", devicekey="")
    assert not sim.encrypt
    ad.creds.pop("devicekey")
    res = asyncio.run(ad.status())
    assert res.ok and res.data["switch"] == "off"
    assert run(ad, "on").ok
    assert sim.switches == ["on"]
    body = json.loads(sim.requests[-1]["raw"])
    assert body["data"] == {"switch": "on"} and not body.get("encrypt") and "iv" not in body
    assert run(ad, "toggle").ok and sim.switches == ["off"]
    assert run(ad, "pulse", "2000").ok and sim.pulses[0] == ("on", 2000)
    assert run(ad, "startup", "stay").ok and sim.startups[0] == "stay"


# ---- errors -----------------------------------------------------------------------------
def test_wrong_key_gives_401_relogin_hint(mk):
    ad, sim = mk("plug", devicekey="the-wrong-key")
    res = run(ad, "on")
    assert not res.ok and "401" in res.message
    assert "login" in (res.hint or "")
    assert sim.switches == ["off"]
    assert sim.requests[-1]["error"] == 401


def test_deviceid_mismatch_404_hint(mk):
    ad, sim = mk("plug", adapter_deviceid="1000ffffff")
    res = run(ad, "on")
    assert not res.ok and "404" in res.message and "mismatch" in (res.hint or "")
    assert sim.switches == ["off"]


# ---- dimmer, startup, pulse -------------------------------------------------------------
def test_brightness_d1_dimmer(mk):
    ad, sim = mk("dimmer", uiid=44)
    res = run(ad, "brightness", "70")
    assert res.ok and sim.bright == 70 and sim.switches == ["on"]
    assert sim.requests[-1]["command"] == "dimmable"
    assert run(ad, "brightness", "500").ok and sim.bright == 100


def test_brightness_uiid36_dimmer(mk):
    ad, sim = mk("dimmer36", uiid=36)
    res = run(ad, "brightness", "40")
    assert res.ok and sim.bright == 40 and sim.switches == ["on"]
    assert run(ad, "brightness", "1").ok and sim.bright == 10  # this model's minimum is 10


def test_startup_single(mk):
    ad, sim = mk("plug")
    assert run(ad, "startup", "stay").ok and sim.startups == ["stay"]
    assert sim.requests[-1]["command"] == "startup"
    res = run(ad, "startup", "bogus")
    assert not res.ok and sim.startups == ["stay"]


def test_startup_per_channel(mk):
    ad, sim = mk("strip4")
    assert run(ad, "startup", "on", "3").ok
    assert sim.startups == ["off", "off", "off", "on"]
    assert sim.requests[-1]["command"] == "startups"


def test_pulse_single(mk):
    ad, sim = mk("plug")
    assert run(ad, "pulse", "3000").ok and sim.pulses[0] == ("on", 3000)
    assert run(ad, "pulse", "0").ok and sim.pulses[0][0] == "off"


def test_pulse_width_rounded_to_500(mk):
    ad, sim = mk("plug")
    res = run(ad, "pulse", "700")  # the device only accepts multiples of 500
    assert res.ok and sim.pulses[0] == ("on", 500)


def test_pulse_per_channel(mk):
    ad, sim = mk("strip2")
    assert run(ad, "pulse", "1500", "1").ok
    assert sim.pulses == [("off", 1000), ("on", 1500)]
    assert sim.requests[-1]["command"] == "pulses"
