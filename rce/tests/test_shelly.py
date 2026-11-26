"""Shelly adapter against a fake httpx.AsyncClient serving canned Gen1 / Gen2 answers."""
import asyncio

import httpx
import pytest

from rce.adapters.shelly import Adapter


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("boom", request=None, response=None)


class FakeClient:
    """Routes by path; records every call in `log`."""
    log = []
    routes = {}
    auth_seen = []

    def __init__(self, **kwargs):
        FakeClient.auth_seen.append(kwargs.get("auth"))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def _route(self, url, params=None, json=None):
        path = url.split("/", 3)[3] if url.count("/") >= 3 else ""
        path = "/" + path
        FakeClient.log.append((path, params, json))
        handler = FakeClient.routes.get(path)
        if handler is None:
            return FakeResponse(404, {})
        body = handler(params, json) if callable(handler) else handler
        if isinstance(body, FakeResponse):
            return body
        return FakeResponse(200, body)

    async def get(self, url, params=None):
        return self._route(url, params=params)

    async def post(self, url, json=None):
        return self._route(url, json=json)


@pytest.fixture
def fake_http(monkeypatch):
    FakeClient.log = []
    FakeClient.routes = {}
    FakeClient.auth_seen = []
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr("rce.secrets.get_secret", lambda key: None)
    real = asyncio.sleep

    async def fast(_s):
        await real(0)
    monkeypatch.setattr(asyncio, "sleep", fast)
    return FakeClient


@pytest.fixture
def adapter(make_device, inventory):
    return Adapter(make_device(id="sh1"), inventory)


def gen1_routes():
    state = {"on": False, "bri": 50}
    return {
        "/shelly": {"type": "SHSW-1", "mac": "AABBCC", "auth": False},
        "/status": lambda p, j: {"relays": [{"ison": state["on"]}], "meters": [{"power": 12.5, "total": 300}],
                                 "lights": [], "rollers": [], "tmp": {"tC": 41.0}, "uptime": 10},
        "/relay/0": lambda p, j: state.update(on=p["turn"] == "on") or {"ison": state["on"]},
        "/reboot": {"ok": True},
    }


def gen2_routes():
    state = {"on": True}

    def rpc(params, body):
        method = body["method"]
        if method == "Shelly.GetStatus":
            return {"id": 1, "result": {"switch:0": {"output": state["on"], "apower": 5.5, "voltage": 230.1, "aenergy": {"total": 1234.5}},
                                        "cover:0": {"state": "open", "current_pos": 100},
                                        "sys": {"uptime": 5, "temperature": {"tC": 39.9}}}}
        if method == "Switch.Set":
            state["on"] = body["params"]["on"]
            return {"id": 1, "result": {"was_on": True}}
        if method == "Switch.Toggle":
            state["on"] = not state["on"]
            return {"id": 1, "result": {"was_on": True}}
        if method in ("Cover.Open", "Cover.Close", "Cover.Stop", "Shelly.Reboot", "Light.Set"):
            return {"id": 1, "result": None}
        return {"id": 1, "error": {"code": 404, "message": f"No handler for {method}"}}
    return {"/shelly": {"id": "shellyplus1-aabbcc", "gen": 2, "auth_en": False}, "/rpc": rpc}


def test_capabilities(adapter):
    names = [a.name for a in adapter.capabilities()]
    assert names == ["status", "on", "off", "toggle", "brightness", "open", "close", "stop", "power", "reboot"]
    assert adapter.action("reboot").confirm is True
    assert Adapter.import_check is None and Adapter.extra is None and Adapter.needs_login is False


def test_gen1_status_and_on(adapter, fake_http):
    fake_http.routes = gen1_routes()
    res = asyncio.run(adapter.status())
    assert res.ok and res.data["gen"] == 1 and res.data["relays"] == [{"channel": 0, "on": False}]
    assert res.data["meters"][0]["power_w"] == 12.5
    res = asyncio.run(adapter.do("on", []))
    assert res.ok and res.data["relays"][0]["on"] is True
    assert ("/relay/0", {"turn": "on"}, None) in fake_http.log


def test_gen2_toggle_and_cover(adapter, fake_http):
    fake_http.routes = gen2_routes()
    res = asyncio.run(adapter.do("toggle", []))
    assert res.ok, res.message
    rpc_calls = [j["method"] for p, prm, j in fake_http.log if p == "/rpc"]
    assert "Switch.Toggle" in rpc_calls
    assert res.data["relays"] == [{"channel": 0, "on": False}]
    res = asyncio.run(adapter.do("close", ["0"]))
    assert res.ok
    assert any(j and j["method"] == "Cover.Close" and j["params"] == {"id": 0} for _, _, j in fake_http.log)


def test_gen2_power_reading(adapter, fake_http):
    fake_http.routes = gen2_routes()
    res = asyncio.run(adapter.do("power", []))
    assert res.ok and res.data["meters"][0]["power_w"] == 5.5 and res.data["meters"][0]["energy_wh"] == 1234.5


def test_password_required_hint(adapter, fake_http):
    fake_http.routes = {"/shelly": {"type": "SHSW-1", "auth": True}, "/status": FakeResponse(401, {})}
    res = asyncio.run(adapter.do("status", []))
    assert res.ok is False and "rce login shelly" in res.hint


def test_stored_password_used_as_digest_for_gen2(adapter, fake_http, monkeypatch):
    fake_http.routes = gen2_routes()
    fake_http.routes["/shelly"] = {"id": "x", "gen": 2, "auth_en": True}
    monkeypatch.setattr("rce.secrets.get_secret", lambda key: {"password": "pw"} if key == "device:sh1:shelly" else None)
    res = asyncio.run(adapter.do("status", []))
    assert res.ok
    assert any(isinstance(a, httpx.DigestAuth) for a in fake_http.auth_seen)


def test_unknown_action_and_unreachable(adapter, fake_http):
    res = asyncio.run(adapter.do("fly", []))
    assert res.ok is False and "available:" in res.hint
    fake_http.routes = {}
    res = asyncio.run(adapter.do("on", []))
    assert res.ok is False and "cannot reach" in res.message


def test_reboot_gen1(adapter, fake_http):
    fake_http.routes = gen1_routes()
    res = asyncio.run(adapter.do("reboot", []))
    assert res.ok and ("/reboot", None, None) in fake_http.log
