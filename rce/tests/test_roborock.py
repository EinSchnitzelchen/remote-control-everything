"""Roborock adapter: the local / cloud transports are replaced by a fake RPC channel."""
import asyncio

import pytest

from rce.adapters.roborock import Adapter, FAN_SPEEDS
from tests.helpers import needs

pytestmark = needs("roborock")


class FakeRpc:
    def __init__(self):
        self.sent = []
        self.state = {"msg_ver": 2, "state": 8, "battery": 100, "fan_power": 102, "clean_time": 60, "clean_area": 2_500_000,
                      "error_code": 0, "in_cleaning": 0, "charge_status": 1, "water_box_status": 0}
        self.closed = False

    async def send_command(self, method, *, params=None, response_type=None):
        name = getattr(method, "name", str(method))
        self.sent.append((name, params))
        if name == "GET_STATUS":
            return [dict(self.state)]
        if name == "GET_ROOM_MAPPING":
            return [[16, "123"], [17, "124"]]
        if name == "APP_START":
            self.state.update(state=5, in_cleaning=1)
        if name == "SET_CUSTOM_MODE":
            self.state["fan_power"] = params[0]
        return ["ok"]

    def close(self):
        self.closed = True


LOGIN = {"username": "me@example.com", "base_url": None, "user_data": {"token": "t"},
         "home_data_devices": [{"duid": "D1", "name": "Rocky", "local_key": "k1", "model": "roborock.vacuum.a27", "pv": "1.0"},
                               {"duid": "D2", "name": "Upstairs", "local_key": "k2", "model": "roborock.vacuum.s5", "pv": "1.0"}],
         "rooms": [{"id": 123, "name": "Kitchen"}, {"id": 124, "name": "Office"}]}


@pytest.fixture
def secrets(monkeypatch):
    store = {}
    monkeypatch.setattr("rce.secrets.get_secret", lambda key: store.get(key))
    monkeypatch.setattr("rce.secrets.set_secret", lambda key, data: store.__setitem__(key, data))
    return store


@pytest.fixture
def rpc(monkeypatch):
    fake = FakeRpc()
    fake.local_calls = []

    async def local(self, robot):
        fake.local_calls.append(robot["duid"])
        return fake, fake.close

    async def cloud(self, stored, robot):
        raise AssertionError("cloud fallback must not be used when local works")
    monkeypatch.setattr(Adapter, "_local_rpc", local)
    monkeypatch.setattr(Adapter, "_cloud_rpc", cloud)
    real = asyncio.sleep

    async def fast(_s):
        await real(0)
    monkeypatch.setattr(asyncio, "sleep", fast)
    return fake


@pytest.fixture
def adapter(make_device, inventory, secrets, rpc):
    dev = make_device(id="rr", name="Rocky S7")
    inventory.devices[dev.id] = dev
    return Adapter(dev, inventory)


def test_capabilities(adapter):
    names = [a.name for a in adapter.capabilities()]
    assert names == ["status", "start", "stop", "pause", "resume", "dock", "locate", "fan_speed", "rooms", "clean_room", "devices", "select"]
    assert Adapter.login_key == "roborock" and Adapter.needs_login
    assert not any(a.confirm for a in adapter.capabilities())


def test_not_logged_in(adapter):
    res = asyncio.run(adapter.do("status", []))
    assert res.ok is False and "rce login roborock" in res.hint


def test_status_picks_robot_by_name(adapter, secrets, rpc):
    secrets["roborock"] = LOGIN
    res = asyncio.run(adapter.do("status", []))
    assert res.ok, res.message
    assert rpc.local_calls == ["D1"] and rpc.sent[0][0] == "GET_STATUS"
    assert res.data["state"] == "charging" and res.data["battery"] == 100 and res.data["fan_speed"] == "balanced"
    assert res.data["clean_area_m2"] == 2.5 and res.data["via"] == "local" and res.data["robot"] == "Rocky"
    assert rpc.closed


def test_start_and_fan_speed(adapter, secrets, rpc):
    secrets["roborock"] = LOGIN
    res = asyncio.run(adapter.do("start", []))
    assert res.ok and rpc.sent[0] == ("APP_START", None) and res.data["state"] == "cleaning"
    res = asyncio.run(adapter.do("fan_speed", ["turbo"]))
    assert res.ok and ("SET_CUSTOM_MODE", [FAN_SPEEDS["turbo"]]) in rpc.sent and res.data["fan_speed"] == "turbo"
    assert asyncio.run(adapter.do("fan_speed", ["ludicrous"])).ok is False
    res = asyncio.run(adapter.do("dock", []))
    assert ("APP_CHARGE", None) in rpc.sent
    res = asyncio.run(adapter.do("locate", []))
    assert ("FIND_ME", None) in rpc.sent


def test_rooms_and_clean_room(adapter, secrets, rpc):
    secrets["roborock"] = LOGIN
    res = asyncio.run(adapter.do("rooms", []))
    assert res.ok and res.data["rooms"] == [{"segment": 16, "iot_id": "123", "name": "Kitchen"},
                                            {"segment": 17, "iot_id": "124", "name": "Office"}]
    res = asyncio.run(adapter.do("clean_room", ["office"]))
    assert res.ok and ("APP_SEGMENT_CLEAN", [{"segments": [17], "repeat": 1}]) in rpc.sent
    assert asyncio.run(adapter.do("clean_room", ["attic"])).ok is False


def test_select_binds_duid(make_device, inventory, secrets, rpc):
    secrets["roborock"] = LOGIN
    dev = make_device(id="rr2", name="Vacuum")          # name matches no robot -> ambiguous
    inventory.devices[dev.id] = dev
    ad = Adapter(dev, inventory)
    res = asyncio.run(ad.do("status", []))
    assert res.ok is False and "select" in res.hint
    res = asyncio.run(ad.do("devices", []))
    assert res.ok and [r["name"] for r in res.data["robots"]] == ["Rocky", "Upstairs"] and "local_key" not in res.data["robots"][0]
    res = asyncio.run(ad.do("select", ["upstairs"]))
    assert res.ok and ad.creds["duid"] == "D2"
    res = asyncio.run(ad.do("status", []))
    assert res.ok and rpc.local_calls[-1] == "D2"


def test_cloud_fallback_is_off_until_the_user_agreed(adapter, secrets, rpc, monkeypatch):
    secrets["roborock"] = LOGIN
    used = []

    async def local(self, robot):
        raise ConnectionError("no route")

    async def cloud(self, stored, robot):
        used.append(robot["duid"])
        return rpc, None
    monkeypatch.setattr(Adapter, "_local_rpc", local)
    monkeypatch.setattr(Adapter, "_cloud_rpc", cloud)
    res = asyncio.run(adapter.do("pause", []))
    assert not res.ok and used == [] and "rce cloud allow roborock" in res.message and res.hint


def test_cloud_fallback_when_local_fails(adapter, secrets, rpc, monkeypatch):
    from rce import cloud as consent
    consent.allow("roborock", via="test")
    secrets["roborock"] = LOGIN
    used = []

    async def local(self, robot):
        raise ConnectionError("no route")

    async def cloud(self, stored, robot):
        used.append(robot["duid"])

        async def close():
            rpc.closed = True
        return rpc, close
    monkeypatch.setattr(Adapter, "_local_rpc", local)
    monkeypatch.setattr(Adapter, "_cloud_rpc", cloud)
    res = asyncio.run(adapter.do("pause", []))
    assert res.ok and used == ["D1"] and res.data["via"] == "mqtt" and ("APP_PAUSE", None) in rpc.sent and rpc.closed


def test_unknown_action(adapter):
    res = asyncio.run(adapter.do("mow", []))
    assert res.ok is False and "available:" in res.hint
