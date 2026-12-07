"""samsung_tizen adapter with samsungtvws fully mocked."""
from __future__ import annotations

import asyncio
import sys
import types

import pytest

from rce.adapters.base import PairContext
from tests.helpers import needs

pytestmark = needs("aiohttp")          # samsungtvws itself is mocked; the adapter also imports aiohttp


class FakeRemote:
    instances: list["FakeRemote"] = []
    deny = False

    def __init__(self, host, token=None, token_file=None, port=8001, timeout=None, key_press_delay=1, name="x"):
        self.host, self.token, self.token_file, self.port = host, token, token_file, port
        self.commands: list = []
        self.closed = False
        self.apps = [{"appId": "111299001912", "name": "YouTube", "app_type": 2},
                     {"appId": "3201907018807", "name": "Netflix", "app_type": 2}]
        FakeRemote.instances.append(self)

    async def start_listening(self, callback=None):
        if FakeRemote.deny:
            raise UnauthorizedError("denied")
        if self.token is None:                       # pairing: TV hands out a token
            self.token = "tok-123"
            if self.token_file:
                open(self.token_file, "w").write(self.token)

    async def send_command(self, command, key_press_delay=None):
        self.commands.append(command)

    async def app_list(self):
        return self.apps

    async def close(self):
        self.closed = True


class UnauthorizedError(Exception):
    pass


class FakeRest:
    info: dict | None = {"device": {"PowerState": "on", "name": "[TV] Living", "modelName": "QE55Q80", "wifiMac": "aa:bb"}}

    def __init__(self, host, *, session, port=8001, timeout=None):
        self.host = host

    async def rest_device_info(self):
        if FakeRest.info is None:
            raise OSError("unreachable")
        return FakeRest.info


class FakeKey:
    def __init__(self, params):
        self.params = params

    @staticmethod
    def click(key):
        return FakeKey({"Cmd": "Click", "DataOfCmd": key})


class FakeEmit:
    def __init__(self, params):
        self.params = params

    @staticmethod
    def launch_app(app_id, app_type="DEEP_LINK", meta_tag=""):
        return FakeEmit({"event": "ed.apps.launch", "data": {"appId": app_id, "action_type": app_type}})


@pytest.fixture
def fake_lib(monkeypatch):
    FakeRemote.instances.clear()
    FakeRemote.deny = False
    FakeRest.info = {"device": {"PowerState": "on", "name": "[TV] Living", "modelName": "QE55Q80", "wifiMac": "aa:bb"}}
    pkg = types.ModuleType("samsungtvws")
    pkg.__path__ = []
    async_remote = types.ModuleType("samsungtvws.async_remote")
    async_remote.SamsungTVWSAsyncRemote = FakeRemote
    async_rest = types.ModuleType("samsungtvws.async_rest")
    async_rest.SamsungTVAsyncRest = FakeRest
    remote = types.ModuleType("samsungtvws.remote")
    remote.SendRemoteKey, remote.ChannelEmitCommand = FakeKey, FakeEmit
    for name, mod in (("samsungtvws", pkg), ("samsungtvws.async_remote", async_remote),
                      ("samsungtvws.async_rest", async_rest), ("samsungtvws.remote", remote)):
        monkeypatch.setitem(sys.modules, name, mod)
    return pkg


@pytest.fixture
def adapter(fake_lib, make_device, inventory):
    from rce.adapters.samsung_tizen import Adapter
    dev = make_device(id="tv", adapter="samsung_tizen", adapters=["samsung_tizen"])
    inventory.devices[dev.id] = dev
    return Adapter(dev, inventory)


def test_capabilities(adapter):
    names = {a.name for a in adapter.capabilities()}
    for n in ("status", "on", "off", "power", "key", "launch", "apps", "volume_up", "volume_down", "mute", "home",
              "back", "up", "down", "left", "right", "ok", "menu", "source", "input", "play", "pause", "stop"):
        assert n in names
    assert not any(a.confirm for a in adapter.capabilities())
    assert adapter.needs_pairing and adapter.extra == "samsung_tizen"


def test_not_paired(adapter):
    res = asyncio.run(adapter.do("volume_up", []))
    assert not res.ok and "rce pair tv" in res.hint
    assert FakeRemote.instances == []


def test_unknown_action(adapter):
    adapter.save_creds(token="t")
    res = asyncio.run(adapter.do("fly", []))
    assert not res.ok and "unknown action" in res.message


def test_volume_up_sends_key(adapter):
    adapter.save_creds(token="tok")
    res = asyncio.run(adapter.do("volume_up", []))
    assert res.ok
    remote = FakeRemote.instances[-1]
    assert remote.port == 8002 and remote.token == "tok"
    assert [c.params["DataOfCmd"] for c in remote.commands] == ["KEY_VOLUP"]
    assert remote.closed


def test_key_prefix_and_off(adapter):
    adapter.save_creds(token="tok")
    asyncio.run(adapter.do("key", ["hdmi1"]))
    assert FakeRemote.instances[-1].commands[0].params["DataOfCmd"] == "KEY_HDMI1"
    res = asyncio.run(adapter.do("off", []))
    assert res.ok and FakeRemote.instances[-1].commands[0].params["DataOfCmd"] == "KEY_POWER"


def test_launch_by_friendly_name_and_apps(adapter):
    adapter.save_creds(token="tok")
    res = asyncio.run(adapter.do("launch", ["youtube"]))
    assert res.ok and res.data["app_id"] == "111299001912"
    emit = FakeRemote.instances[-1].commands[0]
    assert emit.params["data"]["appId"] == "111299001912"
    res = asyncio.run(adapter.do("apps", []))
    assert res.ok and {a["name"] for a in res.data["apps"]} == {"YouTube", "Netflix"}
    res = asyncio.run(adapter.do("launch", ["nosuchapp"]))
    assert not res.ok


def test_status_from_rest(adapter):
    res = asyncio.run(adapter.status())
    assert res.ok and res.data["on"] and res.data["model"] == "QE55Q80"
    FakeRest.info = None
    res = asyncio.run(adapter.status())
    assert not res.ok and res.data["reachable"] is False


def test_on_falls_back_to_wol(adapter, monkeypatch):
    from rce.adapters import wol
    from rce.adapters.base import Result
    calls = []

    async def fake_do(self, action, args):
        calls.append(action)
        return Result(True, "magic packet sent")
    monkeypatch.setattr(wol.Adapter, "do", fake_do)
    FakeRest.info = {"device": {"PowerState": "standby"}}
    res = asyncio.run(adapter.do("on", []))
    assert res.ok and calls == ["wake"] and "Wake-on-LAN" in res.message
    FakeRest.info = {"device": {"PowerState": "on"}}
    res = asyncio.run(adapter.do("on", []))
    assert res.ok and res.message == "already on"


def test_pair_flow_stores_token(adapter):
    reports = []

    async def get_pin(prompt):
        return None
    ctx = PairContext(get_pin=get_pin, report=lambda s, m: reports.append((s, m)))
    res = asyncio.run(adapter.pair(ctx))
    assert res.ok, res.message
    assert reports and reports[0][0] == "waiting_confirm" and "Allow" in reports[0][1]
    assert adapter.creds["token"] == "tok-123" and adapter.is_paired()
    assert FakeRemote.instances[-1].port == 8002 and FakeRemote.instances[-1].token_file.endswith(".token")


def test_pair_denied(adapter):
    FakeRemote.deny = True
    ctx = PairContext(get_pin=None, report=lambda s, m: None)
    res = asyncio.run(adapter.pair(ctx))
    assert not res.ok and "denied" in res.message and not adapter.is_paired()


def test_token_rejected_hint(adapter):
    adapter.save_creds(token="old")
    FakeRemote.deny = True
    res = asyncio.run(adapter.do("home", []))
    assert not res.ok and "--force" in res.hint
