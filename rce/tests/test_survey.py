"""`rce survey`: the ways to talk to a device (rce/survey.py). Devices are simulators on 127.0.0.1;
the port tables are narrowed to the simulators' ports so nothing else on this computer is probed."""
from __future__ import annotations

import json

import pytest

from rce import survey
from tests.sims._server import BaseSim
from tests.sims.modbus import ModbusSim


class WebSim(BaseSim):
    def __init__(self, mode: str):
        super().__init__(port=0)
        self.mode = mode

    def handle(self, handler, method, path, query, body):
        if self.mode == "locked":
            return 401, {"WWW-Authenticate": 'Basic realm="camera"', "Server": "cam/1.0"}, b""
        if path == "/":
            return 200, {"Server": "meter/2.1", "Content-Type": "text/html"}, b"<html><title>Energy meter</title></html>"
        if path == "/api/v1/data" and self.mode == "homewizard":
            return 200, {"Content-Type": "application/json"}, json.dumps({"active_power_w": 512, "total_power_import_kwh": 1.5}).encode()
        return 404, {}, b""


@pytest.fixture
def narrow(monkeypatch):
    """Probe only the given ports: {port: label}."""
    def _set(ports: dict[int, str]):
        monkeypatch.setattr(survey, "SIGNATURE_PORTS", {})
        monkeypatch.setattr(survey, "EXTRA_PORTS", dict(ports))
        monkeypatch.setattr(survey, "STATUS_PAGE_PORTS", set(ports))
    return _set


def test_status_page_without_login_is_a_readable_way(inventory, make_device, narrow):
    with WebSim("homewizard") as sim:
        narrow({sim.port: "http_alt"})
        dev = inventory.merge(make_device(id="meter", ip="127.0.0.1"))
        res = survey.survey(dev, inventory)
        assert res["best"] == "readable" and res["verdict"] == "Its values can be read without a login."
        first = res["ways"][0]
        assert first["way"] == "HomeWizard meter API" and "/api/v1/data" in first["detail"] and "panel" in first["next"]
        web = next(w for w in res["ways"] if w["way"].startswith("Web interface"))
        assert web["state"] == "open" and "Energy meter" in web["detail"]
        assert all(r["method"] == "GET" for r in sim.requests)
        kept = inventory.devices["meter"].extra["survey"]
        assert kept["best"] == "readable" and kept["open_ports"] == [sim.port]
        assert sim.port in inventory.devices["meter"].open_ports


def test_a_login_wall_is_recorded_and_left_alone(inventory, make_device, narrow):
    with WebSim("locked") as sim:
        narrow({sim.port: "http_alt"})
        dev = inventory.merge(make_device(id="cam", ip="127.0.0.1"))
        res = survey.survey(dev, inventory)
        assert res["best"] == "needs_login" and "does not try passwords" in res["ways"][0]["next"]
        assert len(sim.requests) == 1 and sim.requests[0]["authorization"] is None      # one look, no attempt


def test_modbus_port_and_panel_show_up_as_ways(inventory, make_device, narrow):
    with ModbusSim() as sim:
        narrow({sim.port: "modbus"})
        dev = inventory.merge(make_device(id="pump", ip="127.0.0.1"))
        res = survey.survey(dev, inventory)
        assert res["best"] == "readable" and res["ways"][0]["way"].startswith("Modbus TCP")
        assert sim.functions == []                                       # the survey connects, it does not read registers
        from rce import panels
        panels.install(dev, {"title": "Pump", "readings": [{"key": "a", "source": {"type": "modbus", "port": sim.port, "address": 100}}]})
        res = survey.survey(dev, inventory)
        assert res["ways"][0]["way"] == "Readings panel (Pump)" and res["next"] == "rce panel pump"


def test_nothing_open_points_to_the_capture(inventory, make_device, narrow):
    narrow({1: "tcpmux"})
    dev = inventory.merge(make_device(id="quiet", ip="127.0.0.1", note="Cloud only."))
    res = survey.survey(dev, inventory)
    assert res["best"] == "none" and res["ways"] == [] and "No way in found" in res["verdict"]
    # recording needs a router that offers it; without one the advice is to listen
    assert "rce listen" in res["next"] and "rce capture" not in res["next"] and "--all-ports" in res["next"]
    assert res["notes"] == ["Cloud only."]
    inventory.merge(make_device(id="box", ip="127.0.0.9", mac="aa:aa:aa:aa:aa:99", device_class="router", adapters=["fritz"]))
    assert "rce capture quiet" in survey.survey(dev, inventory)["next"]
    dev.alive = False
    assert "off or asleep" in survey.survey(dev, inventory)["verdict"]


def test_what_was_heard_becomes_a_way_and_notes(inventory, make_device, narrow):
    narrow({1: "tcpmux"})
    dev = inventory.merge(make_device(id="plug", ip="127.0.0.1"))
    dev.extra["traffic"] = {
        "heard": [{"proto": "tuya", "summary": "Tuya beacon, protocol 3.3", "fields": {"device_id": "bf1", "protocol": "3.3"}}],
        "heard_reading": ["Tuya device: needs the local key."],
        "capture": {"reading": ["Everything it does goes encrypted to its vendor."]}}
    res = survey.survey(dev, inventory)
    assert res["best"] == "needs_key" and "bf1" in res["ways"][0]["detail"]
    assert res["notes"] == ["Tuya device: needs the local key.", "Everything it does goes encrypted to its vendor."]


def test_adapters_are_ways_with_their_state(inventory, make_device, narrow, monkeypatch):
    from rce import api
    narrow({1: "tcpmux"})
    monkeypatch.setattr(api, "capabilities", lambda dev, inv: {"adapters": [
        {"adapter": "alexa", "label": "Alexa", "available": True, "ready": False, "needs_login": True, "logged_in": False,
         "cloud": {"use": "control", "provider": "Amazon", "consented": False}, "next_step": "rce cloud allow alexa", "actions": []},
        {"adapter": "cast", "label": "Google Cast", "available": True, "ready": True, "actions": [{}, {}]},
        {"adapter": "atv", "label": "Android TV", "available": True, "ready": False, "needs_pairing": True, "paired": False,
         "next_step": "rce pair tv", "actions": []}]})
    res = survey.survey(inventory.merge(make_device(id="tv", ip="127.0.0.1")), inventory)
    assert [(w["adapter"], w["state"]) for w in res["ways"]] == [("cast", "ready"), ("atv", "needs_pairing"), ("alexa", "needs_agreement")]
    assert res["ways"][2]["via"] == "Amazon cloud" and res["verdict"] == "Controllable now."


def test_survey_all_counts_and_skips_offline(inventory, make_device, narrow):
    narrow({1: "tcpmux"})
    inventory.merge(make_device(id="a", ip="127.0.0.1", mac="aa:aa:aa:aa:aa:01"))
    off = inventory.merge(make_device(id="b", ip="127.0.0.2", mac="aa:aa:aa:aa:aa:02"))
    off.alive = False
    res = survey.survey_all(inventory)
    assert [d["device"] for d in res["devices"]] == ["a"] and res["counts"] == {"none": 1}
    assert "1 device(s) surveyed" in res["message"] and inventory.meta["last_survey"]
    assert len(survey.survey_all(inventory, include_offline=True)["devices"]) == 2


def test_all_ports_probes_every_port(inventory, make_device, monkeypatch):
    seen = []

    async def fake_probe(ip, port, sem, timeout):
        seen.append(port)
        return port == 50123
    monkeypatch.setattr(survey, "_probe", fake_probe)

    async def no_web(ip, port):
        return None
    monkeypatch.setattr(survey, "_web", no_web)
    res = survey.survey(inventory.merge(make_device(id="x", ip="127.0.0.1")), inventory, all_ports=True)
    assert len(seen) == 65535 and res["ports_probed"] == 65535
    assert res["open_ports"] == [{"port": 50123, "usually": "unknown", "says": None}]
