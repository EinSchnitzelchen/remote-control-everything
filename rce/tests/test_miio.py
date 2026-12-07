"""miIO adapter with python-miio replaced by fakes (sync library, run in the executor)."""
import asyncio
import sys
import types
from types import SimpleNamespace as NS

import pytest

from rce.adapters.miio import Adapter, is_vacuum_model


class DeviceException(Exception):
    pass


class FakeDevice:
    instances = []
    bad_token = "0" * 32

    def __init__(self, ip, token=None, *args, model=None, **kw):
        self.ip, self.token, self.model_arg = ip, token, model
        self.sent = []
        FakeDevice.instances.append(self)

    def info(self):
        if self.token == FakeDevice.bad_token:
            raise DeviceException("Unable to discover the device")
        return NS(model="chuangmi.plug.m1", firmware_version="1.2", hardware_version="MW300", mac_address="aa", ip_address=self.ip)

    def send(self, command, parameters=None, **kw):
        self.sent.append((command, parameters))
        return ["ok"]


class FakeVacuum(FakeDevice):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._state = 8

    def info(self):
        return NS(model="roborock.vacuum.s5", firmware_version="3.5", hardware_version="x", mac_address="bb", ip_address=self.ip)

    def status(self):
        s = self._state
        return NS(state={5: "Cleaning", 8: "Charging", 10: "Paused"}[s], state_code=s, battery=95, fanspeed=102,
                  clean_time="0:10:00", clean_area=12.5, got_error=False, error=None, is_on=s == 5, is_paused=s == 10,
                  is_water_box_attached=False)

    def start(self):
        self.sent.append(("app_start", None))
        self._state = 5

    def stop(self):
        self.sent.append(("app_stop", None))
        self._state = 8

    def pause(self):
        self.sent.append(("app_pause", None))
        self._state = 10

    def home(self):
        self.sent.append(("app_charge", None))

    def find(self):
        self.sent.append(("find_me", None))

    def fan_speed_presets(self):
        return {"Silent": 101, "Standard": 102, "Medium": 103, "Turbo": 104}

    def set_fan_speed_preset(self, preset):
        self.sent.append(("set_custom_mode", [preset]))

    def set_fan_speed(self, speed):
        self.sent.append(("set_custom_mode", [speed]))


@pytest.fixture
def fake_miio(monkeypatch):
    mod = types.ModuleType("miio")
    mod.Device, mod.RoborockVacuum, mod.DeviceException = FakeDevice, FakeVacuum, DeviceException
    monkeypatch.setitem(sys.modules, "miio", mod)
    FakeDevice.instances.clear()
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


TOKEN = "a" * 32


def test_capabilities(make_device, inventory):
    ad = Adapter(make_device(), inventory)
    assert [a.name for a in ad.capabilities()] == ["status", "start", "stop", "pause", "dock", "fan_speed", "locate", "on", "off", "raw"]
    assert ad.action("raw").confirm is True and not ad.action("start").confirm
    assert is_vacuum_model("roborock.vacuum.s5") and is_vacuum_model("dreame.vacuum.p2008") and not is_vacuum_model("chuangmi.plug.m1")


def test_not_logged_in(make_device, inventory, fake_miio, secrets):
    ad = Adapter(make_device(id="m1"), inventory)
    assert ad.is_paired() is False
    res = asyncio.run(ad.do("status", []))
    assert res.ok is False and "rce login miio" in res.hint


def test_plug_status_and_power(make_device, inventory, fake_miio, secrets):
    secrets["device:m1:miio"] = {"token": TOKEN, "model": "chuangmi.plug.m1"}
    ad = Adapter(make_device(id="m1"), inventory)
    res = asyncio.run(ad.do("status", []))
    assert res.ok and res.data["model"] == "chuangmi.plug.m1" and "state" not in res.data
    assert type(FakeDevice.instances[-1]) is FakeDevice and FakeDevice.instances[-1].token == TOKEN
    res = asyncio.run(ad.do("on", []))
    assert res.ok and FakeDevice.instances[-1].sent == [("set_power", ["on"])]
    res = asyncio.run(ad.do("start", []))
    assert res.ok is False and "not a vacuum" in res.message


def test_vacuum_actions(make_device, inventory, fake_miio, secrets):
    secrets["device:m1:miio"] = {"token": TOKEN, "model": "roborock.vacuum.s5"}
    ad = Adapter(make_device(id="m1"), inventory)
    res = asyncio.run(ad.do("status", []))
    assert res.ok and res.data["state"] == "Charging" and res.data["battery"] == 95
    assert type(FakeDevice.instances[-1]) is FakeVacuum
    res = asyncio.run(ad.do("start", []))
    assert res.ok and res.data["state"] == "Cleaning" and FakeDevice.instances[-1].sent == [("app_start", None)]
    res = asyncio.run(ad.do("fan_speed", ["quiet"]))
    assert res.ok and FakeDevice.instances[-1].sent == [("set_custom_mode", [101])]
    res = asyncio.run(ad.do("fan_speed", ["77"]))
    assert FakeDevice.instances[-1].sent == [("set_custom_mode", [77])]
    assert asyncio.run(ad.do("fan_speed", ["hyper"])).ok is False
    res = asyncio.run(ad.do("dock", []))
    assert FakeDevice.instances[-1].sent == [("app_charge", None)]
    res = asyncio.run(ad.do("on", []))
    assert res.ok is False


def test_raw_command(make_device, inventory, fake_miio, secrets):
    secrets["device:m1:miio"] = {"token": TOKEN, "model": "yeelink.light.color1"}
    ad = Adapter(make_device(id="m1"), inventory)
    res = asyncio.run(ad.do("raw", ["set_bright", "[50]"]))
    assert res.ok and FakeDevice.instances[-1].sent == [("set_bright", [50])]
    assert asyncio.run(ad.do("raw", ["set_bright", "{bad"])).ok is False


def test_bad_token_reports_hint(make_device, inventory, fake_miio, secrets):
    secrets["device:m1:miio"] = {"token": FakeDevice.bad_token, "model": "chuangmi.plug.m1"}
    ad = Adapter(make_device(id="m1"), inventory)
    res = asyncio.run(ad.do("status", []))
    assert res.ok is False and "rce login miio" in res.hint


def test_unknown_action(make_device, inventory, fake_miio, secrets):
    res = asyncio.run(Adapter(make_device(id="m1"), inventory).do("fly", []))
    assert res.ok is False and "available:" in res.hint
