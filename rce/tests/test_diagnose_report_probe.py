"""Self-diagnosis, the anonymised report, and the generic probe toolkit."""
from __future__ import annotations

import asyncio
import json
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from rce import diagnose as diag_mod
from rce import probe, report
from rce.adapters import REGISTRY
from rce.adapters.base import Action, BaseAdapter, Result


class FakeTv(BaseAdapter):
    name = "faketv"
    label = "Fake TV"
    ports = [18009]
    mode = "ok"            # ok | fail | crash
    missing = None

    @classmethod
    def dependency_missing(cls):
        return cls.missing

    def capabilities(self):
        return [Action("status", "state")]

    async def status(self):
        if FakeTv.mode == "crash":
            raise KeyError("boom")
        if FakeTv.mode == "fail":
            return Result(False, "TV refused", hint="pair again")
        return Result(True, "ok", {"power": "on"})


@pytest.fixture
def tv(inventory, make_device, monkeypatch):
    mod = types.ModuleType("rce.adapters.faketv")
    mod.Adapter = FakeTv
    monkeypatch.setitem(sys.modules, "rce.adapters.faketv", mod)
    monkeypatch.setitem(REGISTRY, "faketv", "rce.adapters.faketv")
    FakeTv.mode, FakeTv.missing, FakeTv.needs_pairing = "ok", None, False
    dev = make_device(id="julies-tv", name="Julies Wohnzimmer TV", ip="192.168.178.23", mac="a8:71:16:98:fd:8a",
                      device_class="android_tv", label="Android TV", adapter="faketv", adapters=["faketv"],
                      manufacturer="SkyworthDigital", model="MagentaTV ONE", hostnames=["julies-tv.fritz.box"],
                      services=["_googlecast._tcp.local."], open_ports=[8009],
                      reasons=["mDNS _googlecast._tcp.local. (magentatv-one-8a99dbda6377ce9e1db00feb9f9c6060)"],
                      extra={"mdns": {"_googlecast._tcp.local.": {"md": "MagentaTV ONE", "fn": "Julies Wohnzimmer TV",
                                                                  "id": "8a99dbda6377ce9e1db00feb9f9c6060", "_port": "8009"}},
                             "ssdp_location": "http://192.168.178.23:8008/ssdp/device-desc.xml",
                             "creds": {"faketv": {"token": "SECRET-TOKEN-VALUE"}}})
    inventory.merge(dev)
    return dev


def _net(monkeypatch, ping=True, port=True):
    async def fake_ping(ip):
        return ping

    async def fake_port(ip, p, timeout=1.5):
        return port
    monkeypatch.setattr(diag_mod, "_ping", fake_ping)
    monkeypatch.setattr(diag_mod, "_port_open", fake_port)


def _stage(result, name):
    return next(s for s in result["stages"] if s["stage"] == name)


def test_diagnose_all_good(tv, inventory, monkeypatch):
    _net(monkeypatch)
    res = diag_mod.diagnose(tv, inventory)
    assert res["ok"] and res["failed_stage"] is None
    assert [s["stage"] for s in res["stages"]] == ["known", "reachable", "adapter", "library", "ports", "access", "protocol"]
    assert res["maturity"] == "mock" and "never run against a real device" in res["maturity_note"]


def test_diagnose_unreachable_skips_protocol_and_suggests_wake(tv, inventory, monkeypatch):
    _net(monkeypatch, ping=False, port=False)
    from rce.discovery import arp_table
    monkeypatch.setattr(arp_table, "read", lambda: {})
    res = diag_mod.diagnose(tv, inventory)
    assert res["failed_stage"] == "reachable"
    assert "rce do julies-tv wake" in res["next_step"]
    assert _stage(res, "protocol")["ok"] is None


def test_diagnose_ping_blocked_but_port_open_counts_as_reachable(tv, inventory, monkeypatch):
    _net(monkeypatch, ping=False, port=True)
    res = diag_mod.diagnose(tv, inventory)
    assert _stage(res, "reachable")["ok"] is True and res["ok"]


def test_diagnose_ports_closed_points_at_wrong_device_type(tv, inventory, monkeypatch):
    _net(monkeypatch, ping=True, port=False)
    res = diag_mod.diagnose(tv, inventory)
    assert res["failed_stage"] == "ports"
    assert "different model" in res["next_step"] or "switched off" in res["next_step"]


def test_diagnose_missing_library(tv, inventory, monkeypatch):
    _net(monkeypatch)
    FakeTv.missing = "fakelib"
    res = diag_mod.diagnose(tv, inventory)
    assert res["failed_stage"] == "library" and res["next_step"] == "rce setup faketv"
    assert _stage(res, "protocol")["ok"] is None


def test_diagnose_not_paired(tv, inventory, monkeypatch):
    _net(monkeypatch)
    FakeTv.needs_pairing = True
    tv.extra["creds"] = {}
    res = diag_mod.diagnose(tv, inventory)
    assert res["failed_stage"] == "access" and res["next_step"] == "rce pair julies-tv"
    assert _stage(res, "protocol")["ok"] is None          # no point asking a device we are not paired with


def test_diagnose_adapter_failure_and_crash(tv, inventory, monkeypatch):
    _net(monkeypatch)
    FakeTv.mode = "fail"
    res = diag_mod.diagnose(tv, inventory)
    assert res["failed_stage"] == "protocol" and res["next_step"] == "pair again"
    FakeTv.mode = "crash"
    res = diag_mod.diagnose(tv, inventory)
    assert res["failed_stage"] == "protocol" and "KeyError" in _stage(res, "protocol")["detail"]
    assert "rce report julies-tv" in res["next_step"]


def test_diagnose_device_without_adapter(inventory, make_device, monkeypatch):
    _net(monkeypatch)
    dev = make_device(id="echo", name="Echo", device_class="amazon_echo", label="Amazon Echo", adapter=None,
                      adapters=[], controllable="no", note="No local API; Alexa devices are cloud-controlled.")
    res = diag_mod.diagnose(dev, inventory)
    assert res["failed_stage"] == "adapter" and "No local API" in res["next_step"]


# ---- report -----------------------------------------------------------------------------------
def test_report_is_anonymised(tv, inventory, monkeypatch, isolated_home):
    _net(monkeypatch)
    FakeTv.mode = "fail"
    diagnosis = diag_mod.diagnose(tv, inventory)
    diagnosis["stages"].append({"stage": "extra", "ok": False, "hint": None,
                                "detail": f"error talking to 192.168.178.23 from {Path.home()}\\x serial ABC123DEF456GH"})
    out = report.write(tv, inventory, diagnosis, note="volume keys do nothing")
    text = out["markdown"]
    for secret in ("192.168.178.23", "98:fd:8a", "Julies", "julies", "8a99dbda6377ce9e1db00feb9f9c6060",
                   "SECRET-TOKEN-VALUE", str(Path.home()), "ABC123DEF456GH", "fritz.box"):
        assert secret not in text, f"report leaks {secret!r}"
    assert "a8:71:16:xx:xx:xx" in text            # vendor prefix kept
    assert "192.0.2.1" in text                    # address mapped into the documentation range
    assert "MagentaTV ONE" in text and "SkyworthDigital" in text      # product identity kept
    assert "_googlecast._tcp.local." in text and "volume keys do nothing" in text
    assert "fails at **protocol**" in text
    assert Path(out["path"]).exists() and Path(out["path"]).parent == isolated_home / "reports" \
        or Path(out["path"]).exists()
    data = out["report"]
    assert data["device"]["mdns_txt"]["_googlecast._tcp.local."]["md"] == "MagentaTV ONE"
    assert data["device"]["mdns_txt"]["_googlecast._tcp.local."]["fn"] == "<redacted>"
    assert "creds" not in json.dumps(data)


def test_redactor_is_consistent():
    r = report.Redactor()
    a = r.text("10.0.0.5 talks to 10.0.0.9 and again 10.0.0.5; multicast 239.255.255.250 stays")
    assert a == "192.0.2.1 talks to 192.0.2.2 and again 192.0.2.1; multicast 239.255.255.250 stays"
    assert r.text("uuid:8da6c5f3-edcb-ddea-3a13-3d831d414aaa") == "uuid:<id-1>"
    # found in a real report: vendor-specific ids after "uuid:" were only partly masked
    assert r.text("uuid:SHRD18OE==00000000000000000000000000354640") == "uuid:<id-2>"
    assert r.text('"uuid:NFANDROID2-PRV-FTVESHOW2022-AMAZOAEOHY-22075-9935B88B1822AF40",') == '"uuid:<id-3>",'
    assert r.text("AA-BB-CC-DD-EE-FF") == "aa:bb:cc:xx:xx:xx"


# ---- probe ------------------------------------------------------------------------------------
DESC = """<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0"><device>
<deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType><friendlyName>Fake Renderer</friendlyName>
<manufacturer>ACME</manufacturer><modelName>R1</modelName><serviceList><service>
<serviceType>urn:schemas-upnp-org:service:RenderingControl:1</serviceType>
<serviceId>urn:upnp-org:serviceId:RenderingControl</serviceId>
<controlURL>/rc/control</controlURL><SCPDURL>/rc/scpd.xml</SCPDURL></service></serviceList></device></root>"""
SCPD = """<?xml version="1.0"?><scpd xmlns="urn:schemas-upnp-org:service-1-0"><actionList>
<action><name>GetVolume</name><argumentList>
<argument><name>InstanceID</name><direction>in</direction></argument>
<argument><name>Channel</name><direction>in</direction></argument>
<argument><name>CurrentVolume</name><direction>out</direction></argument></argumentList></action>
<action><name>SetVolume</name><argumentList>
<argument><name>InstanceID</name><direction>in</direction></argument>
<argument><name>DesiredVolume</name><direction>in</direction></argument></argumentList></action>
</actionList></scpd>"""
SOAP_OK = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
           '<u:GetVolumeResponse xmlns:u="urn:schemas-upnp-org:service:RenderingControl:1">'
           '<CurrentVolume>23</CurrentVolume></u:GetVolumeResponse></s:Body></s:Envelope>')


class _Upnp(BaseHTTPRequestHandler):
    posts: list[tuple[str, str, str]] = []

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="text/xml"):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if self.path == "/desc.xml":
            self.send_header("Application-URL", f"http://127.0.0.1:{self.server.server_address[1]}/apps/")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/desc.xml":
            self._send(200, DESC)
        elif self.path == "/rc/scpd.xml":
            self._send(200, SCPD)
        elif self.path == "/apps/Netflix":
            self._send(200, "<service><name>Netflix</name><state>stopped</state></service>")
        elif self.path == "/secret":
            self._send(401, "no")
        elif self.path == "/hello":
            self._send(200, "x" * 5000, "text/plain")
        else:
            self._send(404, "nope", "text/plain")

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        _Upnp.posts.append((self.path, self.headers.get("SOAPACTION", ""), body))
        self._send(200, SOAP_OK)


@pytest.fixture
def renderer(make_device):
    _Upnp.posts = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Upnp)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    dev = make_device(id="renderer", ip="127.0.0.1", name="Renderer",
                      extra={"ssdp_location": f"http://127.0.0.1:{port}/desc.xml"})
    yield dev, port
    srv.shutdown()
    srv.server_close()


def test_probe_upnp_lists_services_and_actions(renderer):
    dev, _ = renderer
    res = asyncio.run(probe.upnp(dev))
    assert res["ok"] and res["data"]["modelName"] == "R1"
    actions = {a["name"]: a for a in res["data"]["services"][0]["actions"]}
    assert actions["GetVolume"]["in"] == ["InstanceID", "Channel"] and actions["GetVolume"]["out"] == ["CurrentVolume"]
    assert actions["GetVolume"]["read_only"] is True and actions["SetVolume"]["read_only"] is False


def test_probe_upnp_call_builds_soap_and_parses_reply(renderer):
    dev, _ = renderer
    res = asyncio.run(probe.upnp_call(dev, "RenderingControl", "getvolume", {"InstanceID": "0", "Channel": "Master"}))
    assert res["ok"] and res["data"]["out"] == {"CurrentVolume": "23"}
    path, soapaction, body = _Upnp.posts[-1]
    assert path == "/rc/control" and soapaction == '"urn:schemas-upnp-org:service:RenderingControl:1#GetVolume"'
    assert "<InstanceID>0</InstanceID><Channel>Master</Channel>" in body
    assert not asyncio.run(probe.upnp_call(dev, "RenderingControl", "Explode", {}))["ok"]
    assert not asyncio.run(probe.upnp_call(dev, "NoSuchService", "GetVolume", {}))["ok"]


def test_probe_confirmation_rule():
    assert not probe.needs_confirmation("GetVolume") and not probe.needs_confirmation("X_GetState")
    assert probe.needs_confirmation("SetVolume") and probe.needs_confirmation("Play") and probe.needs_confirmation("Reboot")


def test_probe_http_truncates_and_stops_at_auth(renderer):
    dev, port = renderer
    res = asyncio.run(probe.http(dev, port, "hello"))
    assert res["ok"] and len(res["data"]["body"]) == probe.MAX_BODY and res["data"]["truncated"]
    res = asyncio.run(probe.http(dev, port, "/secret"))
    assert not res["ok"] and "does not try passwords" in res["hint"]
    res = asyncio.run(probe.http(dev, 9, "/"))
    assert not res["ok"]


def test_probe_dial_uses_application_url(renderer):
    dev, port = renderer
    res = asyncio.run(probe.dial(dev))
    assert res["ok"] and res["data"]["application_url"] == f"http://127.0.0.1:{port}/apps/"
    assert res["data"]["apps"]["Netflix"] == "stopped" and res["data"]["apps"]["YouTube"] == "not installed"


def test_probe_mdns_reads_inventory(make_device):
    dev = make_device(extra={"mdns": {"_hue._tcp.local.": {"bridgeid": "x"}}})
    assert asyncio.run(probe.mdns(dev))["data"]["txt"] == {"_hue._tcp.local.": {"bridgeid": "x"}}
    assert "no mDNS" in asyncio.run(probe.mdns(make_device()))["message"]


def test_diagnose_uses_the_port_the_device_announced(inventory, make_device, monkeypatch, fake_keyring):
    """Found on a real Sonoff: it announces port 8080, the protocol default is 8081."""
    probed = []

    async def fake_ping(ip):
        return True

    async def fake_port(ip, p, timeout=1.5):
        probed.append(p)
        return p == 8080
    monkeypatch.setattr(diag_mod, "_ping", fake_ping)
    monkeypatch.setattr(diag_mod, "_port_open", fake_port)
    dev = make_device(id="switch", name="eWeLink_10014a7dde", adapter="ewelink", adapters=["ewelink"],
                      extra={"mdns": {"_ewelink._tcp.local.": {"id": "10014a7dde", "encrypt": "true", "_port": "8080"}}})
    inventory.merge(dev)
    res = diag_mod.diagnose(dev, inventory)
    assert probed == [8080]
    assert _stage(res, "ports")["ok"] is True
