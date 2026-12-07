"""Kasa adapter with python-kasa replaced by a fake module."""
import asyncio
import sys
import types
from types import SimpleNamespace as NS

import pytest

from rce.adapters.kasa import Adapter


class AuthenticationError(Exception):
    pass


class Credentials:
    def __init__(self, username="", password=""):
        self.username, self.password = username, password


class Module:
    Light = "Light"
    Energy = "Energy"
    Led = "Led"


class FakeLight:
    def __init__(self):
        self.brightness = 60
        self.color_temp = 3000
        self.hsv = NS(hue=0, saturation=0, value=60)
        self.calls = []

    def has_feature(self, name):
        return name in ("brightness", "color_temp", "hsv")

    async def set_brightness(self, level, **kw):
        self.calls.append(("brightness", level))
        self.brightness = level

    async def set_hsv(self, h, s, v, **kw):
        self.calls.append(("hsv", h, s, v))
        self.hsv = NS(hue=h, saturation=s, value=v)

    async def set_color_temp(self, temp, **kw):
        self.calls.append(("ct", temp))
        self.color_temp = temp


class FakeEnergy:
    current_consumption = 4.2
    consumption_today = 0.5
    consumption_this_month = 3.0
    consumption_total = 99.0
    voltage = 230.0
    current = 0.02


class FakeDevice:
    requires_auth = False
    last = None

    def __init__(self, credentials):
        self.credentials = credentials
        self.alias, self.model, self.mac = "Lamp", "KL130", "aa:bb"
        self.device_type = NS(value="Bulb")
        self.is_on = False
        self.light = FakeLight()
        self.modules = {Module.Light: self.light, Module.Energy: FakeEnergy()}
        self.children = []
        self.updates = 0
        self.disconnected = False
        FakeDevice.last = self

    async def update(self):
        if FakeDevice.requires_auth and self.credentials is None:
            raise AuthenticationError("needs login")
        self.updates += 1

    async def turn_on(self):
        self.is_on = True

    async def turn_off(self):
        self.is_on = False

    async def disconnect(self):
        self.disconnected = True


class Discover:
    calls = []

    @staticmethod
    async def discover_single(host, *, credentials=None, timeout=None, discovery_timeout=None, **kw):
        Discover.calls.append((host, credentials))
        return FakeDevice(credentials)


@pytest.fixture
def fake_kasa(monkeypatch):
    mod = types.ModuleType("kasa")
    mod.Discover, mod.Credentials, mod.Module = Discover, Credentials, Module
    monkeypatch.setitem(sys.modules, "kasa", mod)
    Discover.calls = []
    FakeDevice.requires_auth = False
    real = asyncio.sleep

    async def fast(_s):
        await real(0)
    monkeypatch.setattr(asyncio, "sleep", fast)
    return mod


@pytest.fixture
def secrets(monkeypatch):
    store = {}
    monkeypatch.setattr("rce.secrets.get_secret", lambda key: store.get(key))
    monkeypatch.setattr("rce.secrets.set_secret", lambda key, data: store.__setitem__(key, data))
    return store


@pytest.fixture
def adapter(make_device, inventory, fake_kasa, secrets):
    return Adapter(make_device(id="plug"), inventory)


def test_capabilities(adapter):
    names = [a.name for a in adapter.capabilities()]
    assert names == ["status", "on", "off", "toggle", "brightness", "color", "temperature", "children", "energy", "led"]
    assert Adapter.login_key == "kasa" and Adapter.needs_login is True
    assert not any(a.confirm for a in adapter.capabilities())


def test_legacy_device_works_without_credentials(adapter):
    res = asyncio.run(adapter.do("on", []))
    assert res.ok, res.message
    assert Discover.calls == [("192.168.1.50", None)]
    assert res.data["on"] is True and res.data["brightness"] == 60 and res.data["power_w"] == 4.2
    assert FakeDevice.last.disconnected


def test_needs_login_hint(adapter):
    FakeDevice.requires_auth = True
    res = asyncio.run(adapter.do("status", []))
    assert res.ok is False and "rce login kasa" in res.hint


def test_stored_credentials_are_passed(adapter, secrets):
    FakeDevice.requires_auth = True
    secrets["kasa"] = {"email": "me@example.com", "password": "pw"}
    res = asyncio.run(adapter.do("status", []))
    assert res.ok, res.message
    creds = Discover.calls[0][1]
    assert creds.username == "me@example.com" and creds.password == "pw"


def test_light_actions(adapter):
    assert asyncio.run(adapter.do("brightness", ["35"])).ok
    assert FakeDevice.last.light.calls == [("brightness", 35)]
    assert asyncio.run(adapter.do("color", ["blue"])).ok
    assert FakeDevice.last.light.calls == [("hsv", 240, 100, 100)]
    assert asyncio.run(adapter.do("temperature", ["4000"])).ok
    assert FakeDevice.last.light.calls == [("ct", 4000)]
    assert asyncio.run(adapter.do("color", ["?"])).ok is False


def test_energy_children_led(adapter):
    res = asyncio.run(adapter.do("energy", []))
    assert res.ok and res.data["total_kwh"] == 99.0
    res = asyncio.run(adapter.do("children", []))
    assert res.ok and res.data["children"] == []
    res = asyncio.run(adapter.do("led", ["on"]))
    assert res.ok is False and "LED" in res.message


def test_unknown_action(adapter):
    res = asyncio.run(adapter.do("warp", []))
    assert res.ok is False and "available:" in res.hint
