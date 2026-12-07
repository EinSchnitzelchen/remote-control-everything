"""lg_webos adapter with bscpylgtv fully mocked."""
from __future__ import annotations

import asyncio
import sys
import types

import pytest

from rce.adapters.base import PairContext


class PyLGTVPairException(Exception):
    pass


class FakeClient:
    instances: list["FakeClient"] = []
    reject_pairing = False
    unreachable = False
    accept_prompt = True

    def __init__(self, ip, client_key=None, storage=None, **kwargs):
        self.ip, self.client_key, self.storage, self.kwargs = ip, client_key, storage, kwargs
        self.calls: list = []
        self.disconnected = False
        self._power_state = {"state": "Active"}
        self._volume, self._muted = 20, False
        self._current_appId = "netflix"
        self._apps = {"netflix": {"id": "netflix", "title": "Netflix"}, "youtube.leanback.v4": {"id": "youtube.leanback.v4", "title": "YouTube"},
                      "com.webos.app.hdmi2": {"id": "com.webos.app.hdmi2", "title": "HDMI 2"}}
        self._extinputs = {"com.webos.app.hdmi1": {"id": "HDMI_1", "appId": "com.webos.app.hdmi1", "label": "PlayStation"},
                           "com.webos.app.hdmi2": {"id": "HDMI_2", "appId": "com.webos.app.hdmi2", "label": "HDMI 2"}}
        self.system_info = {"modelName": "OLED55C1"}
        FakeClient.instances.append(self)

    @classmethod
    async def create(cls, *args, **kwargs):
        client = cls(*args, **kwargs)
        if client.client_key is None and client.storage is not None:
            client.client_key = await client.storage.get_key(client.ip)
        return client

    async def connect(self):
        if FakeClient.unreachable:
            raise OSError("connect failed")
        if self.client_key is None:
            if FakeClient.reject_pairing:
                raise PyLGTVPairException("Unable to pair")
            if not FakeClient.accept_prompt:
                await asyncio.sleep(3600)
            self.client_key = "client-key-xyz"
            await self.storage.set_key(self.ip, self.client_key)
        return True

    async def disconnect(self):
        self.disconnected = True

    # state
    is_on = property(lambda self: self._power_state.get("state") == "Active")
    power_state = property(lambda self: self._power_state)
    volume = property(lambda self: self._volume)
    muted = property(lambda self: self._muted)
    current_appId = property(lambda self: self._current_appId)
    apps = property(lambda self: self._apps)
    inputs = property(lambda self: self._extinputs)

    # commands
    async def power_off(self):
        self.calls.append(("power_off",))
        self._power_state = {"state": "Power Off"}

    async def set_volume(self, volume):
        self.calls.append(("set_volume", volume))
        self._volume = volume

    async def volume_up(self):
        self.calls.append(("volume_up",))
        self._volume += 1

    async def volume_down(self):
        self.calls.append(("volume_down",))

    async def set_mute(self, mute):
        self.calls.append(("set_mute", mute))
        self._muted = mute

    async def set_input(self, input):
        self.calls.append(("set_input", input))

    async def launch_app(self, app):
        self.calls.append(("launch_app", app))
        self._current_appId = app

    async def button(self, name, checkValid=True):
        self.calls.append(("button", name))

    async def send_message(self, message, icon_path=None):
        self.calls.append(("send_message", message))

    async def play(self):
        self.calls.append(("play",))

    async def pause(self):
        self.calls.append(("pause",))

    async def stop(self):
        self.calls.append(("stop",))

    async def rewind(self):
        self.calls.append(("rewind",))

    async def fast_forward(self):
        self.calls.append(("fast_forward",))


@pytest.fixture
def fake_lib(monkeypatch):
    FakeClient.instances.clear()
    FakeClient.reject_pairing = FakeClient.unreachable = False
    FakeClient.accept_prompt = True
    mod = types.ModuleType("bscpylgtv")
    mod.WebOsClient = FakeClient
    monkeypatch.setitem(sys.modules, "bscpylgtv", mod)
    return mod


@pytest.fixture
def adapter(fake_lib, make_device, inventory):
    from rce.adapters.lg_webos import Adapter
    dev = make_device(id="lgtv", adapter="lg_webos", adapters=["lg_webos"])
    inventory.devices[dev.id] = dev
    return Adapter(dev, inventory)


def test_capabilities(adapter):
    names = {a.name for a in adapter.capabilities()}
    for n in ("status", "on", "off", "volume", "volume_up", "volume_down", "mute", "unmute", "input", "inputs",
              "launch", "apps", "play", "pause", "stop", "rewind", "fast_forward", "key", "notify", "home", "back",
              "up", "down", "left", "right", "ok", "menu"):
        assert n in names
    assert not any(a.confirm for a in adapter.capabilities())
    assert adapter.needs_pairing


def test_not_paired(adapter):
    res = asyncio.run(adapter.do("volume", ["30"]))
    assert not res.ok and "rce pair lgtv" in res.hint
    assert FakeClient.instances == []


def test_unknown_action(adapter):
    adapter.save_creds(client_key="k")
    res = asyncio.run(adapter.do("teleport", []))
    assert not res.ok and "unknown action" in res.message


def test_volume_uses_client_key(adapter):
    adapter.save_creds(client_key="stored-key")
    res = asyncio.run(adapter.do("volume", ["35"]))
    assert res.ok and res.data["volume"] == 35
    client = FakeClient.instances[-1]
    assert client.client_key == "stored-key" and ("set_volume", 35) in client.calls and client.disconnected


def test_input_matching(adapter):
    adapter.save_creds(client_key="k")
    asyncio.run(adapter.do("input", ["hdmi1"]))
    assert ("set_input", "HDMI_1") in FakeClient.instances[-1].calls
    asyncio.run(adapter.do("input", ["playstation"]))
    assert ("set_input", "HDMI_1") in FakeClient.instances[-1].calls
    res = asyncio.run(adapter.do("inputs", []))
    assert res.ok and [i["id"] for i in res.data["inputs"]] == ["HDMI_1", "HDMI_2"]


def test_launch_and_keys(adapter):
    adapter.save_creds(client_key="k")
    res = asyncio.run(adapter.do("launch", ["youtube"]))
    assert res.ok and ("launch_app", "youtube.leanback.v4") in FakeClient.instances[-1].calls
    assert res.data["app"] == "YouTube"
    asyncio.run(adapter.do("home", []))
    assert ("button", "HOME") in FakeClient.instances[-1].calls
    asyncio.run(adapter.do("key", ["red"]))
    assert ("button", "RED") in FakeClient.instances[-1].calls
    asyncio.run(adapter.do("notify", ["hello", "world"]))
    assert ("send_message", "hello world") in FakeClient.instances[-1].calls
    asyncio.run(adapter.do("off", []))
    assert ("power_off",) in FakeClient.instances[-1].calls


def test_status(adapter):
    adapter.save_creds(client_key="k")
    res = asyncio.run(adapter.status())
    assert res.ok and res.data["on"] and res.data["app"] == "Netflix" and res.data["volume"] == 20


def test_on_unreachable_sends_wol(adapter, monkeypatch):
    from rce.adapters import wol
    from rce.adapters.base import Result
    calls = []

    async def fake_do(self, action, args):
        calls.append(action)
        return Result(True, "sent")
    monkeypatch.setattr(wol.Adapter, "do", fake_do)
    adapter.save_creds(client_key="k")
    FakeClient.unreachable = True
    res = asyncio.run(adapter.do("on", []))
    assert res.ok and calls == ["wake"]
    res = asyncio.run(adapter.do("volume_up", []))
    assert not res.ok and "cannot reach" in res.message


def test_pair_stores_client_key(adapter):
    reports = []
    ctx = PairContext(get_pin=None, report=lambda s, m: reports.append((s, m)))
    res = asyncio.run(adapter.pair(ctx))
    assert res.ok, res.message
    assert reports[0][0] == "waiting_confirm"
    assert adapter.creds["client_key"] == "client-key-xyz" and adapter.is_paired()
    assert FakeClient.instances[-1].disconnected


def test_pair_rejected(adapter):
    FakeClient.reject_pairing = True
    res = asyncio.run(adapter.pair(PairContext(get_pin=None, report=lambda s, m: None)))
    assert not res.ok and "rejected" in res.message and not adapter.is_paired()


def test_pair_timeout(adapter, monkeypatch):
    import rce.adapters.lg_webos as mod
    monkeypatch.setattr(mod, "PAIR_TIMEOUT", 0.05)
    FakeClient.accept_prompt = False
    res = asyncio.run(adapter.pair(PairContext(get_pin=None, report=lambda s, m: None)))
    assert not res.ok and "no answer" in res.message
