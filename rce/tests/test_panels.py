"""Panels: a device's readings as its own view (rce/panels.py). Sources are read from simulators
on 127.0.0.1; the shipped profiles are checked for being valid and reading-only."""
from __future__ import annotations

import http.client
import json
import threading

import pytest

from rce import panels
from tests.sims._server import BaseSim
from tests.sims.modbus import HEAT_PUMP_SPEC, ModbusSim


class PageSim(BaseSim):
    """Serves fixed bodies per path; anything under /private wants a login."""

    def __init__(self, pages: dict[str, str]):
        super().__init__(port=0)
        self.pages = pages

    def handle(self, handler, method, path, query, body):
        if path.startswith("/private"):
            return 401, {"WWW-Authenticate": 'Basic realm="device"'}, b""
        if path in self.pages:
            return 200, {"Content-Type": "text/plain"}, self.pages[path].encode()
        return 404, {}, b""


def with_port(spec: dict, port: int) -> dict:
    spec = json.loads(json.dumps(spec))
    for r in spec["readings"]:
        (r.get("source") or r.get("each"))["port"] = port
    return spec


@pytest.fixture
def pump(inventory, make_device):
    with ModbusSim() as sim:
        dev = inventory.merge(make_device(id="pump", ip="127.0.0.1", name="Heat pump", open_ports=[sim.port]))
        yield dev, sim, with_port(HEAT_PUMP_SPEC, sim.port)


# ---- reading ------------------------------------------------------------------------------------------
def test_heat_pump_over_modbus_reads_and_never_writes(pump, inventory):
    dev, sim, spec = pump
    panel = panels.read(dev, inventory, spec=spec)
    values = {r["key"]: r["value"] for r in panel["readings"]}
    assert panel["ok"] and panel["layout"] == "heat_pump" and panel["message"] == "9 of 9 reading(s)"
    assert values == {"outside": 3.5, "flow": 42.5, "return": 36.1, "hot_water": 48.2, "room": 21.5,
                      "compressor": "on", "power": 1840, "buffer": 38.8, "hot_water_target": 48}
    assert set(sim.functions) == {3, 4}                                  # read holding / read input, nothing else
    roles = {r["key"]: r.get("role") for r in panel["readings"]}
    assert roles["flow"] == "flow" and roles["hot_water_target"] is None


def test_negative_and_wide_modbus_values():
    assert panels.modbus_value([0xFFDD], "int16") == -35                 # -3.5 degrees in tenths
    assert panels.modbus_value([0x0001, 0x86A0], "uint32") == 100000
    assert panels.modbus_value([0x86A0, 0x0001], "uint32", "little") == 100000
    assert panels.modbus_value([0x41B4, 0x0000], "float32") == 22.5


def test_a_missing_register_is_an_error_on_that_reading_only(pump, inventory):
    dev, sim, spec = pump
    spec["readings"].append({"key": "ghost", "label": "Ghost", "source": {"type": "modbus", "port": sim.port,
                                                                           "table": "input", "address": 900}})
    spec["readings"].append({"key": "maybe", "optional": True, "source": {"type": "modbus", "port": sim.port,
                                                                           "table": "input", "address": 901}})
    panel = panels.read(dev, inventory, spec=spec)
    by_key = {r["key"]: r for r in panel["readings"]}
    assert "Modbus exception 2" in by_key["ghost"]["error"] and by_key["ghost"]["value"] is None
    assert "maybe" not in by_key and by_key["flow"]["value"] == 42.5 and panel["ok"]


def test_http_json_text_and_each(inventory, make_device):
    pages = {
        "/api/status": json.dumps({"meters": [{"power": 1234.56}], "relay": True, "name": "Boiler"}),
        "/ink": "<i style='h:64%;c:#000000'>BK</i><i style='h:8%;c:#FFF200'>Y</i> state: <b>Ready</b>",
    }
    with PageSim(pages) as sim:
        dev = inventory.merge(make_device(id="thing", ip="127.0.0.1"))
        spec = {"title": "Thing", "readings": [
            {"key": "power", "label": "Power", "kind": "power", "unit": "W", "scale": 0.001, "round": 2,
             "source": {"type": "http_json", "port": sim.port, "path": "/api/status", "pointer": "/meters/0/power"}},
            {"key": "relay", "label": "Relay", "kind": "state",
             "source": {"type": "http_json", "port": sim.port, "path": "/api/status", "pointer": "/relay"}},
            {"key": "gone", "optional": True,
             "source": {"type": "http_json", "port": sim.port, "path": "/api/status", "pointer": "/meters/3/power"}},
            {"key": "state", "label": "State", "kind": "state",
             "source": {"type": "http_text", "port": sim.port, "path": "/ink", "regex": "state: <b>(\\w+)</b>"}},
            {"key": "ink", "kind": "level", "unit": "%",
             "each": {"type": "http_text", "port": sim.port, "path": "/ink", "regex": "h:(\\d+)%;c:(#\\w+)'>(\\w+)<"},
             "fields": {"value": 1, "color": 2, "label": 3}},
            {"key": "locked", "label": "Locked",
             "source": {"type": "http_json", "port": sim.port, "path": "/private/x", "pointer": "/a"}},
        ]}
        assert panels.validate(spec) == []
        panel = panels.read(dev, inventory, spec=spec)
        by_key = {r["key"]: r for r in panel["readings"]}
        assert by_key["power"]["value"] == 1.23 and by_key["relay"]["value"] == "on" and by_key["state"]["value"] == "Ready"
        assert (by_key["ink_bk"]["value"], by_key["ink_bk"]["color"], by_key["ink_bk"]["label"]) == (64, "#000000", "BK")
        assert by_key["ink_y"]["value"] == 8 and "gone" not in by_key
        assert "wants a login" in by_key["locked"]["error"]
        assert panel["layout"] == "printer"                               # levels decide when no layout is given
        assert [r["path"] for r in sim.requests].count("/api/status") == 1     # one fetch feeds three readings
        assert all(r["method"] == "GET" for r in sim.requests)


def test_status_source_and_history(inventory, make_device, monkeypatch):
    from rce import api
    calls = []

    def fake_status(dev, inv, adapter=None, runtime=None):
        calls.append(dev.id)
        return {"ok": True, "data": {"meters": [{"power_w": 40.0 + len(calls)}], "temperature_c": 31.26}}
    monkeypatch.setattr(api, "status", fake_status)
    dev = inventory.merge(make_device(id="plug", ip="127.0.0.1", adapters=["shelly"], adapter="shelly", device_class="shelly"))
    spec, origin = panels.spec_for(dev)
    assert origin == "profile:shelly_meter"
    first = panels.read(dev, inventory, remember=True)
    second = panels.read(dev, inventory, remember=True)
    by_key = {r["key"]: r for r in second["readings"]}
    assert first["layout"] == "energy" and by_key["power"]["value"] == 42 and by_key["temperature"]["value"] == 31.3
    assert by_key["power"]["history"] == [41, 42] and "voltage" not in by_key
    assert calls == ["plug", "plug"]                                      # one status call per read, not per reading

    monkeypatch.setattr(api, "status", lambda *a, **k: {"ok": True, "data": {"relays": [{"on": True}]}})
    plain = panels.read(dev, inventory)
    assert plain["readings"] == [] and plain["ok"] is False and plain["has_panel"]      # a Shelly without a meter


def test_no_panel_says_how_to_get_one(inventory, make_device):
    res = panels.read(make_device(id="lamp"), inventory)
    assert res["ok"] is False and res["has_panel"] is False and "rce panel" in res["hint"]


# ---- specs --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("profile", panels.profiles(), ids=lambda p: p["_name"])
def test_shipped_profiles_are_valid_and_matchable(profile):
    assert panels.validate(profile) == []
    assert profile.get("match"), "a profile without 'match' would never be used"
    assert profile.get("title") and profile.get("note")


def test_validate_refuses_what_a_panel_must_not_do():
    def problems(reading):
        return " | ".join(panels.validate({"readings": [reading]}))
    assert "cannot name a host" in problems({"key": "a", "source": {"type": "http_json", "host": "10.0.0.9", "path": "/", "pointer": "/x"}})
    assert "holding' or 'input'" in problems({"key": "a", "source": {"type": "modbus", "table": "coil", "address": 1}})
    assert "only reading UPnP actions" in problems({"key": "a", "source": {"type": "upnp", "service": "x", "action": "SetVolume", "out": "y"}})
    assert "must start with /" in problems({"key": "a", "source": {"type": "http_text", "path": "x", "regex": "(a)"}})
    assert "regex' with a group" in problems({"key": "a", "source": {"type": "http_text", "path": "/x", "regex": "abc"}})
    assert "is unknown" in problems({"key": "a", "source": {"type": "mqtt_publish"}})
    assert "needs a 'source'" in problems({"key": "a"})
    assert "kind 'vibes'" in problems({"key": "a", "kind": "vibes", "source": {"type": "status", "field": "x"}})
    assert "key used twice" in " | ".join(panels.validate({"readings": [
        {"key": "a", "source": {"type": "status", "field": "x"}}, {"key": "a", "source": {"type": "status", "field": "y"}}]}))
    assert panels.validate([]) == ["the spec must be a JSON object"]
    assert "non-empty list" in panels.validate({"readings": []})[0]
    assert "layout 'disco'" in panels.validate({"layout": "disco", "readings": [{"key": "a", "source": {"type": "status", "field": "x"}}]})[0]


def test_matching(make_device):
    printer = make_device(device_class="printer", vendor="Seiko Epson", open_ports=[80, 443])
    assert panels.spec_for(printer)[1] == "profile:epson_printer"
    assert panels.spec_for(make_device(device_class="printer", vendor="Brother"))[0] is None
    router = make_device(device_class="router", open_ports=[49000], extra={"is_gateway": True})
    assert panels.spec_for(router)[1] == "profile:fritzbox"
    repeater = make_device(device_class="router", open_ports=[49000], extra={"is_gateway": False})
    assert panels.spec_for(repeater)[0] is None                           # a mesh repeater has no line of its own
    assert panels.matches({}, printer) is False
    assert panels.matches({"model": "xp-2200", "service": "_ipp"}, make_device(model="XP-2200 Series", services=["_ipp._tcp.local."]))


def test_install_puts_the_users_panel_first_and_remove_brings_the_profile_back(inventory, make_device):
    dev = inventory.merge(make_device(id="printer", device_class="printer", vendor="Seiko Epson"))
    bad = panels.install(dev, {"readings": [{"key": "a", "source": {"type": "modbus", "table": "coil", "address": 1}}]})
    assert bad["ok"] is False and bad["problems"]
    spec = {"title": "Mine", "match": {"class": ["x"]}, "readings": [{"key": "a", "source": {"type": "status", "field": "x"}}]}
    res = panels.install(dev, spec)
    assert res["ok"] and panels.spec_for(dev) == ({"title": "Mine", "readings": spec["readings"]}, "user")
    assert str(panels.user_dir()) in res["path"] and "rce-home" in res["path"]       # inside the test home
    assert panels.remove(dev)["ok"] and panels.spec_for(dev)[1] == "profile:epson_printer"
    assert panels.remove(dev)["ok"] is False


# ---- through the CLI layer and the phone server -------------------------------------------------------
def _req(port, method, path, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request(method, path, body=json.dumps(body) if body is not None else None,
                 headers={"Content-Type": "application/json", "X-RCE-Token": "secret-token"})
    r = conn.getresponse()
    return r.status, json.loads(r.read())


@pytest.fixture
def server(inventory):
    from rce import serve
    httpd = serve.make_server({"token": "secret-token", "port": 0, "host": "127.0.0.1"})
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


def test_panel_and_insight_through_the_phone_server(pump, inventory, server, fake_keyring):
    dev, sim, spec = pump
    assert panels.install(dev, spec)["ok"]
    inventory.mark_seen(["pump"])
    inventory.save()
    status, listing = _req(server, "GET", "/api/devices?live=0")
    assert status == 200 and listing["devices"][0]["panel"] is True
    for _ in range(2):
        status, panel = _req(server, "GET", "/api/devices/pump/panel")
    assert status == 200 and panel["layout"] == "heat_pump" and panel["origin"] == "user"
    flow = next(r for r in panel["readings"] if r["key"] == "flow")
    assert flow["value"] == 42.5 and flow["history"] == [42.5, 42.5]      # the server remembers the course

    status, insight = _req(server, "GET", "/api/devices/pump/insight")
    assert status == 200 and insight["survey"] is None and insight["can_capture"] is False
    status, refused = _req(server, "POST", "/api/devices/pump/capture", {"seconds": 5})
    assert status == 400 and "no FRITZ!Box login" in refused["message"]
    fake_keyring["fritz"] = {"address": "127.0.0.1:1", "password": "x"}
    assert _req(server, "GET", "/api/devices/pump/insight")[1]["can_capture"] is True


def test_page_carries_the_panel_layouts_and_german_texts():
    from pathlib import Path
    page = (Path(panels.__file__).parent / "web" / "remote.html").read_text(encoding="utf-8")
    for needle in ("function heatPump(", "function energy(", "function network(", "function printer(",
                   "refreshPanel", "loadInsight", "'Flow': 'Vorlauf'", "'Hot water': 'Warmwasser'",
                   "Verbindungswege suchen", "Datenverkehr mitschneiden"):
        assert needle in page, needle
    labels = {r["label"] for p in panels.profiles() for r in p["readings"] if r.get("label")} | {p["title"] for p in panels.profiles()}
    german = page[page.index("  de: {"):]
    missing = sorted(label for label in labels if f"'{label}':" not in german)
    assert missing == [], f"labels of shipped profiles without German text in the page: {missing}"
