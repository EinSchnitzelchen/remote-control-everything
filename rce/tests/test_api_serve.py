"""The shared API layer and the phone web remote server, with a fake adapter."""
from __future__ import annotations

import http.client
import json
import threading

import pytest

from rce import api
from rce.adapters import REGISTRY
from rce.adapters.base import Action, Arg, BaseAdapter, Result


class FakeTv(BaseAdapter):
    name = "faketv"
    label = "Fake TV"
    calls: list[tuple[str, list[str]]] = []

    def capabilities(self):
        return [Action("status", "state"), Action("power", "toggle"), Action("volume", "set", [Arg("level")]),
                Action("shutdown", "danger", confirm=True)]

    async def status(self):
        return Result(True, "ok", {"power": "on", "volume": 12})

    async def do(self, action, args):
        FakeTv.calls.append((action, list(args)))
        if action == "volume":
            return Result(True, "volume set", {"volume": int(args[0])})
        return Result(True, f"{action} done", {"power": "on"})


@pytest.fixture
def fake_registry(monkeypatch):
    import sys
    import types
    mod = types.ModuleType("rce.adapters.faketv")
    mod.Adapter = FakeTv
    monkeypatch.setitem(sys.modules, "rce.adapters.faketv", mod)
    monkeypatch.setitem(REGISTRY, "faketv", "rce.adapters.faketv")
    FakeTv.calls = []


@pytest.fixture
def tv(inventory, make_device, fake_registry):
    dev = make_device(id="tv", name="Living room TV", device_class="vestel_tv", label="Vestel TV",
                      adapter="faketv", adapters=["faketv"], controllable="yes")
    inventory.merge(dev)
    inventory.mark_seen(["tv"])
    inventory.save()
    return dev


def test_list_devices_sorts_controllable_first(inventory, make_device, fake_registry):
    inventory.merge(make_device(id="printer", name="Printer", mac="aa:aa:aa:aa:aa:10", ip="10.0.0.10",
                                device_class="printer", label="Printer", controllable="no"))
    inventory.merge(make_device(id="tv", name="TV", mac="aa:aa:aa:aa:aa:11", ip="10.0.0.11", device_class="vestel_tv",
                                label="TV", adapter="faketv", adapters=["faketv"], controllable="yes"))
    inventory.mark_seen(["printer", "tv"])
    devices = api.list_devices(inventory)
    assert [d["id"] for d in devices] == ["tv", "printer"]
    assert devices[0]["kind"] == "tv"


def test_list_devices_keeps_offline_devices(inventory, make_device, fake_registry):
    inventory.merge(make_device(id="tv", name="TV", mac="aa:aa:aa:aa:aa:11", ip="10.0.0.11", device_class="vestel_tv",
                                label="TV", adapter="faketv", adapters=["faketv"], controllable="yes", alive=False))
    inventory.merge(make_device(id="lamp", name="Lamp", mac="aa:aa:aa:aa:aa:12", ip="10.0.0.12", device_class="shelly",
                                label="Shelly", adapter="faketv", adapters=["faketv"], controllable="yes", alive=True))
    inventory.mark_seen(["lamp", "tv"])
    devices = api.list_devices(inventory)
    assert [d["id"] for d in devices] == ["lamp", "tv"]      # alive first, but the sleeping TV stays listed
    assert devices[1]["alive"] is False


def test_list_devices_live_ping_updates_alive(inventory, make_device, fake_registry, monkeypatch):
    import rce.discovery.ping_sweep as ps

    async def fake_ping(ip, sem, timeout_ms):
        return ip.endswith(".12")
    monkeypatch.setattr(ps, "_ping", fake_ping)
    inventory.merge(make_device(id="tv", name="TV", mac="aa:aa:aa:aa:aa:11", ip="10.0.0.11", device_class="vestel_tv",
                                label="TV", adapter="faketv", adapters=["faketv"], controllable="yes", alive=True))
    inventory.merge(make_device(id="lamp", name="Lamp", mac="aa:aa:aa:aa:aa:12", ip="10.0.0.12", device_class="shelly",
                                label="Shelly", adapter="faketv", adapters=["faketv"], controllable="yes", alive=False))
    inventory.mark_seen(["tv", "lamp"])
    devices = {d["id"]: d for d in api.list_devices(inventory, live=True)}
    assert devices["tv"]["alive"] is False and devices["lamp"]["alive"] is True


def test_list_shows_the_live_state_not_the_scan_forecast(inventory, make_device, fake_registry, fake_keyring, monkeypatch):
    """Seen on a real switch: logged in days ago, still listed as 'login first'."""
    monkeypatch.setattr(FakeTv, "needs_login", True)
    monkeypatch.setattr(FakeTv, "login_key", "faketv")
    inventory.merge(make_device(id="sw", name="Switch", device_class="ewelink", label="Switch", adapter="faketv",
                                adapters=["faketv"], controllable="login"))
    inventory.mark_seen(["sw"])
    assert api.list_devices(inventory)[0]["state"] == "needs_login"
    fake_keyring["faketv"] = {"token": "x"}
    listed = api.list_devices(inventory)[0]
    assert listed["state"] == "ready" and listed["controllable"] == "login" and listed["via"] == "faketv"


def test_capabilities_marks_ready(inventory, tv):
    report = api.capabilities(tv, inventory)
    assert report["adapters"][0]["ready"] is True
    assert {a["name"] for a in report["adapters"][0]["actions"]} == {"status", "power", "volume", "shutdown"}


def test_run_action_and_confirmation(inventory, tv):
    payload, code = api.run_action(tv, inventory, "volume", ["30"])
    assert code == 0 and payload["ok"] and payload["data"]["volume"] == 30
    payload, code = api.run_action(tv, inventory, "shutdown", [])
    assert code == 6 and payload["needs_confirmation"]
    assert FakeTv.calls == [("volume", ["30"])]
    payload, code = api.run_action(tv, inventory, "shutdown", [], confirmed=True)
    assert code == 0 and FakeTv.calls[-1] == ("shutdown", [])
    payload, code = api.run_action(tv, inventory, "fly", [])
    assert code == 3


@pytest.fixture
def server(inventory, tv, monkeypatch):
    from rce import serve
    cfg = {"token": "secret-token", "port": 0, "host": "127.0.0.1"}
    httpd = serve.make_server(cfg)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield port
    httpd.shutdown()
    httpd.server_close()


def _req(port, method, path, body=None, token="secret-token"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-RCE-Token"] = token
    conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
    r = conn.getresponse()
    raw = r.read()
    try:
        return r.status, json.loads(raw)
    except Exception:
        return r.status, raw


def test_serve_requires_token(server):
    status, data = _req(server, "GET", "/api/devices", token=None)
    assert status == 401
    status, data = _req(server, "GET", "/api/health", token=None)
    assert status == 200 and data["ok"]


def test_serve_page_and_devices(server):
    status, raw = _req(server, "GET", "/", token=None)
    assert status == 200 and b"<title>rce remote</title>" in raw
    status, data = _req(server, "GET", "/api/devices")
    assert status == 200 and data["devices"][0]["id"] == "tv"
    status, data = _req(server, "GET", "/api/devices/tv/capabilities")
    assert status == 200 and data["adapters"][0]["adapter"] == "faketv"


def test_serve_do_and_confirm_flow(server):
    status, data = _req(server, "POST", "/api/devices/tv/do", {"action": "volume", "args": [7]})
    assert status == 200 and data["ok"] and data["data"]["volume"] == 7
    status, data = _req(server, "POST", "/api/devices/tv/do", {"action": "shutdown"})
    assert status == 409 and data["needs_confirmation"]
    status, data = _req(server, "POST", "/api/devices/tv/do", {"action": "shutdown", "confirmed": True})
    assert status == 200 and data["ok"]
    status, data = _req(server, "POST", "/api/devices/nope/do", {"action": "power"})
    assert status == 404
    status, data = _req(server, "GET", "/api/devices/tv/status")
    assert status == 200 and data["data"]["power"] == "on"


def test_login_form_and_submit_through_server(server, monkeypatch):
    from rce.adapters import ewelink
    monkeypatch.setitem(REGISTRY, "ewelink", "rce.adapters.ewelink")
    seen = {}

    def fake_login_with(cls, values):
        seen.update(values)
        return True, "stored keys for 1 device(s)"
    monkeypatch.setattr(ewelink.Adapter, "login_with", classmethod(fake_login_with))
    monkeypatch.setattr(ewelink.Adapter, "dependency_missing", classmethod(lambda cls: None))    # the library is not the subject
    status, form = _req(server, "GET", "/api/login/ewelink")
    assert status == 200 and [f["name"] for f in form["fields"]] == ["username", "password", "country"]
    assert form["fields"][1]["secret"] is True
    status, res = _req(server, "POST", "/api/login/ewelink", {"values": {"username": "a@b.c", "password": "pw", "country": "+49"}})
    assert status == 200 and res["ok"] and seen["password"] == "pw"
    status, res = _req(server, "GET", "/api/login/wol")
    assert status == 404


def test_pair_endpoints_through_server(server, monkeypatch):
    from rce import api as api_mod
    monkeypatch.setattr(api_mod, "pair_start", lambda dev, inv, adapter=None, force=False:
                        {"ok": True, "state": "waiting_pin", "message": "code on screen"})
    status, res = _req(server, "POST", "/api/devices/tv/pair", {})
    assert status == 200 and res["state"] == "waiting_pin"
    status, res = _req(server, "GET", "/api/devices/tv/pair")
    assert status == 200 and res["state"] in ("none", "waiting_pin")
    status, res = _req(server, "POST", "/api/devices/tv/pair", {"pin": "123456"})
    assert status == 400 and "no pairing session" in res["message"]


def test_diagnose_endpoint(server, monkeypatch):
    from rce import diagnose as diag_mod

    async def fake_ping(ip):
        return True
    monkeypatch.setattr(diag_mod, "_ping", fake_ping)
    status, data = _req(server, "GET", "/api/devices/tv/diagnose")
    assert status == 200 and data["ok"] is True and data["adapter"] == "faketv"
    assert [s["stage"] for s in data["stages"]][-1] == "protocol"
    status, data = _req(server, "GET", "/api/devices/tv/capabilities")
    assert data["adapters"][0]["maturity"] == "mock"


def test_autostart_paths_are_user_level(monkeypatch, tmp_path):
    from rce import serve
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(serve.platform, "system", lambda: "Windows")
    monkeypatch.setattr(serve, "_spawn_detached", lambda cmd: True)
    res = serve.install_autostart()
    target = tmp_path / "Microsoft/Windows/Start Menu/Programs/Startup/rce-remote.vbs"
    assert res["ok"] and target.exists()
    assert "serve" in target.read_text(encoding="utf-8")
    res = serve.uninstall_autostart()
    assert res["ok"] and not target.exists()


def test_qr_page_is_served_to_this_computer_only(server, monkeypatch):
    from rce import serve
    monkeypatch.setattr(serve, "remote_urls", lambda cfg: ["http://192.0.2.7:8765/?token=secret-token"])
    status, raw = _req(server, "GET", "/qr", token=None)            # the test client is 127.0.0.1
    assert status == 200 and b"<svg" in raw and b"192.0.2.7" in raw
    monkeypatch.setattr(serve.RemoteHandler, "client_address", ("192.0.2.50", 5555), raising=False)
    # a handler instance sets client_address itself, so emulate a LAN client through the check directly
    handler = serve.RemoteHandler.__new__(serve.RemoteHandler)
    handler.client_address = ("192.0.2.50", 5555)
    handler.path, handler.cfg, sent = "/qr", {"token": "secret-token", "port": 0}, []
    handler._send = lambda status, payload, content_type="application/json": sent.append((status, payload))
    handler.do_GET()
    assert sent[0][0] == 403 and "secret-token" not in str(sent[0][1])


def test_device_login_through_server_carries_the_device(server, inventory, make_device, monkeypatch):
    from rce.adapters import shelly
    inventory.devices["plug"] = make_device(id="plug", name="Plug", adapters=["shelly"], adapter="shelly")
    inventory.save()
    seen = {}

    def fake_login_with(cls, values):
        seen.update(values)
        return (None, "one more step") if values["password"] == "again" else (True, "stored the password for Plug")
    monkeypatch.setattr(shelly.Adapter, "login_with", classmethod(fake_login_with))
    status, caps = _req(server, "GET", "/api/devices/plug/capabilities")
    entry = next(a for a in caps["adapters"] if a["adapter"] == "shelly")
    assert status == 200 and entry.get("login_optional") is True, "a device password only some owners set"
    status, form = _req(server, "GET", "/api/login/shelly")
    assert status == 200 and form["per_device"] is True and form["intro"]
    status, res = _req(server, "POST", "/api/login/shelly", {"values": {"password": "pw", "device": "tv"}, "device": "plug"})
    assert status == 200 and res["ok"] and seen == {"password": "pw", "device": "plug"}
    status, res = _req(server, "POST", "/api/login/shelly", {"values": {"password": "again"}, "device": "plug"})
    assert status == 200 and res["pending"] is True and res["ok"] is False
    status, res = _req(server, "POST", "/api/login/shelly", {"values": {"password": "pw"}})
    assert status == 400 and "device's page" in res["message"]
