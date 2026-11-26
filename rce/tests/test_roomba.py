"""Roomba adapter with roombapy replaced by fakes."""
import asyncio
import sys
import types
from types import SimpleNamespace as NS

import pytest

from rce.adapters.base import PairContext
from rce.adapters.roomba import Adapter


class RoombaAuthError(Exception):
    pass


class FakeClient:
    instances = []
    reject = False

    def __init__(self, address, blid, password, *, transport=None):
        self.address, self.blid, self.password = address, blid, password
        self.commands, self.prefs = [], []
        self.disconnected = False
        self.reported = {"name": "Dusty", "batPct": 87, "bin": {"present": True, "full": False},
                         "cleanMissionStatus": {"phase": "charge", "cycle": "none", "mssnM": 0, "sqft": 0},
                         "pose": {"theta": 90, "point": {"x": 10, "y": -3}}, "dock": {"known": True}, "softwareVer": "v2.4"}
        self.current_state = "Charging"
        self.error_code = None
        self.error_message = None
        FakeClient.instances.append(self)

    async def connect(self):
        if FakeClient.reject:
            raise RoombaAuthError("bad password")

    async def disconnect(self):
        self.disconnected = True

    async def send_command(self, command, params=None):
        self.commands.append(command)
        if command == "start":
            self.reported["cleanMissionStatus"]["phase"] = "run"
            self.current_state = "Running"

    async def set_preference(self, name, value):
        self.prefs.append((name, value))


class FakePassword:
    answers = []

    def __init__(self, ip, **kw):
        self.ip = ip

    async def get_password(self, timeout=10.0):
        return FakePassword.answers.pop(0) if FakePassword.answers else None


class FakeDiscovery:
    info = None

    def __init__(self, **kw):
        pass

    async def get(self, ip, timeout=5.0):
        return FakeDiscovery.info

    async def aclose(self):
        pass


@pytest.fixture
def fake_lib(monkeypatch):
    mod = types.ModuleType("roombapy")
    mod.RoombaClient, mod.RoombaPassword, mod.RoombaDiscovery = FakeClient, FakePassword, FakeDiscovery
    mod.RoombaAuthError = RoombaAuthError
    monkeypatch.setitem(sys.modules, "roombapy", mod)
    FakeClient.instances.clear()
    FakeClient.reject = False
    FakePassword.answers = []
    FakeDiscovery.info = NS(blid="ABC123", robot_name="Dusty", sku="i755840", firmware="v2.4.8")
    real = asyncio.sleep

    async def fast(_s):
        await real(0)
    monkeypatch.setattr(asyncio, "sleep", fast)
    return mod


@pytest.fixture
def paired(make_device, inventory, fake_lib):
    dev = make_device(id="roomba", hostnames=["iRobot-ABC123.local"])
    inventory.devices[dev.id] = dev
    ad = Adapter(dev, inventory)
    ad.save_creds(blid="ABC123", password="secret")
    return ad


def test_capabilities(make_device, inventory):
    ad = Adapter(make_device(), inventory)
    assert [a.name for a in ad.capabilities()] == ["status", "start", "stop", "pause", "resume", "dock", "locate", "preference"]
    assert Adapter.needs_pairing and not any(a.confirm for a in ad.capabilities())


def test_not_paired(make_device, inventory, fake_lib):
    res = asyncio.run(Adapter(make_device(), inventory).do("start", []))
    assert res.ok is False and "rce pair" in res.hint


def test_pair_polls_password(make_device, inventory, fake_lib):
    dev = make_device(id="roomba")
    inventory.devices[dev.id] = dev
    ad = Adapter(dev, inventory)
    FakePassword.answers = [None, None, ":1:1234:abcdef"]
    reports = []

    async def get_pin(prompt):
        return None
    res = asyncio.run(ad.pair(PairContext(get_pin=get_pin, report=lambda s, m: reports.append((s, m)), timeout=60)))
    assert res.ok, res.message
    assert reports[0][0] == "waiting_confirm" and "Home button" in reports[0][1]
    assert ad.creds["blid"] == "ABC123" and ad.creds["password"] == ":1:1234:abcdef" and ad.creds["robot_name"] == "Dusty"
    assert ad.is_paired()


def test_pair_blid_from_hostname_when_discovery_silent(make_device, inventory, fake_lib):
    FakeDiscovery.info = None
    dev = make_device(id="roomba", hostnames=["Roomba-DEADBEEF.local"])
    inventory.devices[dev.id] = dev
    ad = Adapter(dev, inventory)
    FakePassword.answers = ["pw"]

    async def get_pin(prompt):
        return None
    res = asyncio.run(ad.pair(PairContext(get_pin=get_pin, report=lambda s, m: None, timeout=10)))
    assert res.ok and ad.creds["blid"] == "DEADBEEF"


def test_pair_timeout(make_device, inventory, fake_lib, monkeypatch):
    dev = make_device(id="roomba")
    inventory.devices[dev.id] = dev
    ad = Adapter(dev, inventory)
    import itertools
    import rce.adapters.roomba as mod
    clock = itertools.chain([0, 0, 50, 100], itertools.repeat(200))     # deadline passes after 2 polls
    monkeypatch.setattr(mod, "_now", lambda: next(clock))

    async def get_pin(prompt):
        return None
    res = asyncio.run(ad.pair(PairContext(get_pin=get_pin, report=lambda s, m: None, timeout=90)))
    assert res.ok is False and not ad.is_paired()


def test_status(paired):
    res = asyncio.run(paired.do("status", []))
    assert res.ok, res.message
    assert res.data["phase"] == "charge" and res.data["battery"] == 87 and res.data["position"] == {"x": 10, "y": -3, "theta": 90}
    client = FakeClient.instances[-1]
    assert (client.address, client.blid, client.password) == ("192.168.1.50", "ABC123", "secret") and client.disconnected


def test_start_and_locate(paired):
    res = asyncio.run(paired.do("start", []))
    assert res.ok and FakeClient.instances[-1].commands == ["start"] and res.data["phase"] == "run"
    res = asyncio.run(paired.do("locate", []))
    assert FakeClient.instances[-1].commands == ["find"]
    res = asyncio.run(paired.do("dock", []))
    assert FakeClient.instances[-1].commands == ["dock"]


def test_preference(paired):
    res = asyncio.run(paired.do("preference", ["carpetBoost", "true"]))
    assert res.ok and FakeClient.instances[-1].prefs == [("carpetBoost", True)]
    assert asyncio.run(paired.do("preference", ["x"])).ok is False


def test_auth_error_hint(paired):
    FakeClient.reject = True
    res = asyncio.run(paired.do("start", []))
    assert res.ok is False and "--force" in res.hint


def test_unknown_action(paired):
    res = asyncio.run(paired.do("mop", []))
    assert res.ok is False and "available:" in res.hint
