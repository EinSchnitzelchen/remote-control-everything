"""Tasmota adapter against a fake httpx.AsyncClient answering /cm?cmnd=..."""
import asyncio

import httpx
import pytest

from rce.adapters.tasmota import Adapter, kelvin_to_ct


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code, self._body = status_code, body

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("boom", request=None, response=None)


class FakeClient:
    commands = []
    state = {}
    unauthorized = False

    def __init__(self, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, params=None):
        assert url.endswith("/cm")
        cmd = params["cmnd"]
        FakeClient.commands.append((cmd, params.get("user"), params.get("password")))
        if FakeClient.unauthorized and not params.get("password"):
            return FakeResponse(200, {"WARNING": "Need user=<username>&password=<password>"})
        st = FakeClient.state
        if cmd == "Status 0":
            return FakeResponse(200, {"Status": {"Module": 18, "DeviceName": "Lamp", "FriendlyName": ["Lamp"]},
                                      "StatusFWR": {"Version": "14.1.0"},
                                      "StatusSTS": {"POWER": st["power"], "Dimmer": st["dimmer"], "Uptime": "0T01:00:00",
                                                    "Wifi": {"RSSI": 70}}})
        if cmd == "Status 8":
            return FakeResponse(200, {"StatusSNS": {"ENERGY": {"Power": 7, "Voltage": 231, "Current": 0.03, "Today": 0.1, "Total": 12.3}}})
        if cmd.startswith("Power"):
            arg = cmd.split()[-1]
            st["power"] = {"ON": "ON", "OFF": "OFF", "TOGGLE": "OFF" if st["power"] == "ON" else "ON"}[arg]
            return FakeResponse(200, {"POWER": st["power"]})
        if cmd.startswith("Dimmer"):
            st["dimmer"] = int(cmd.split()[1])
            return FakeResponse(200, {"POWER": "ON", "Dimmer": st["dimmer"]})
        if cmd.startswith("Color") or cmd.startswith("CT"):
            return FakeResponse(200, {"POWER": "ON", cmd.split()[0]: cmd.split()[1]})
        if cmd.startswith("Backlog"):
            return FakeResponse(200, {"POWER1": "ON"})
        if cmd.startswith("Restart"):
            return FakeResponse(200, {"Restart": "Restarting"})
        return FakeResponse(200, {"Command": "Unknown"})


@pytest.fixture
def fake_http(monkeypatch):
    FakeClient.commands = []
    FakeClient.state = {"power": "OFF", "dimmer": 30}
    FakeClient.unauthorized = False
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr("rce.secrets.get_secret", lambda key: None)
    real = asyncio.sleep

    async def fast(_s):
        await real(0)
    monkeypatch.setattr(asyncio, "sleep", fast)
    return FakeClient


@pytest.fixture
def adapter(make_device, inventory):
    return Adapter(make_device(id="t1"), inventory)


def test_capabilities(adapter):
    names = [a.name for a in adapter.capabilities()]
    assert names == ["status", "on", "off", "toggle", "brightness", "color", "temperature", "power", "command", "restart"]
    assert adapter.action("command").confirm and adapter.action("restart").confirm
    assert not adapter.action("on").confirm


def test_status(adapter, fake_http):
    res = asyncio.run(adapter.do("status", []))
    assert res.ok and res.data["module"] == 18 and res.data["friendly_names"] == ["Lamp"]
    assert res.data["power"] == {"POWER": "OFF"} and res.data["dimmer"] == 30
    assert fake_http.commands[0][0] == "Status 0"


def test_on_with_channel(adapter, fake_http):
    res = asyncio.run(adapter.do("on", ["2"]))
    assert res.ok and fake_http.commands[0][0] == "Power2 ON"
    assert res.data["power"] == {"POWER": "ON"}


def test_brightness_color_temperature(adapter, fake_http):
    assert asyncio.run(adapter.do("brightness", ["150"])).ok
    assert fake_http.commands[0][0] == "Dimmer 100"
    assert asyncio.run(adapter.do("color", ["red"])).ok
    assert any(c[0] == "Color #FF0000" for c in fake_http.commands)
    assert asyncio.run(adapter.do("color", ["#00ff80"])).ok
    assert any(c[0] == "Color #00FF80" for c in fake_http.commands)
    assert asyncio.run(adapter.do("temperature", ["warm"])).ok
    assert any(c[0] == f"CT {kelvin_to_ct(2700)}" for c in fake_http.commands)
    assert asyncio.run(adapter.do("color", ["blurple"])).ok is False


def test_power_readings(adapter, fake_http):
    res = asyncio.run(adapter.do("power", []))
    assert res.ok and res.data["power_w"] == 7 and res.data["total_kwh"] == 12.3


def test_raw_command_and_restart(adapter, fake_http):
    res = asyncio.run(adapter.do("command", ["Backlog", "Power1", "ON;", "Delay", "10"]))
    assert res.ok and fake_http.commands[0][0] == "Backlog Power1 ON; Delay 10"
    res = asyncio.run(adapter.do("restart", []))
    assert res.ok and fake_http.commands[-1][0] == "Restart 1"


def test_password_hint_and_stored_password(adapter, fake_http, monkeypatch):
    fake_http.unauthorized = True
    res = asyncio.run(adapter.do("on", []))
    assert res.ok is False and "rce login tasmota" in res.hint
    monkeypatch.setattr("rce.secrets.get_secret", lambda key: {"password": "s3cret"} if key == "device:t1:tasmota" else None)
    res = asyncio.run(adapter.do("on", []))
    assert res.ok and fake_http.commands[-1][1:] == ("admin", "s3cret")


def test_unknown_action(adapter, fake_http):
    res = asyncio.run(adapter.do("explode", []))
    assert res.ok is False and "available:" in res.hint
