"""sony_bravia adapter with pybravia and the OS keyring mocked."""
from __future__ import annotations

import asyncio
import sys
import types

import pytest


class BraviaError(Exception):
    pass


class BraviaAuthError(BraviaError):
    pass


class BraviaConnectionError(BraviaError):
    pass


class BraviaTurnedOff(BraviaError):
    pass


class FakeClient:
    instances: list["FakeClient"] = []
    unreachable = False
    good_psk = "secret123"

    def __init__(self, host, mac=None, session=None, ssl=False, ssl_verify=False):
        self.host, self.mac = host, mac
        self.calls: list = []
        self.power = "active"
        self.disconnected = False
        FakeClient.instances.append(self)

    async def connect(self, pin=None, psk=None, clientid=None, nickname=None):
        if FakeClient.unreachable:
            raise BraviaConnectionError("timeout")
        if psk != FakeClient.good_psk:
            raise BraviaAuthError("401")
        self.psk = psk

    async def disconnect(self):
        self.disconnected = True

    async def get_system_info(self):
        return {"model": "KD-55X85J", "name": "BRAVIA"}

    async def get_power_status(self):
        return self.power

    async def get_volume_info(self, target="speaker"):
        return {"volume": 12, "mute": False, "maxVolume": 100}

    async def get_playing_info(self):
        return {"source": "extInput:hdmi", "title": "HDMI 1", "uri": "extInput:hdmi?port=1"}

    async def turn_on(self):
        self.calls.append(("turn_on",))
        self.power = "active"
        return True

    async def turn_off(self):
        self.calls.append(("turn_off",))
        self.power = "standby"
        return True

    async def volume_level(self, level, **kw):
        self.calls.append(("volume_level", level))
        return True

    async def volume_up(self, step=1, **kw):
        self.calls.append(("volume_up",))
        return True

    async def volume_down(self, step=1, **kw):
        self.calls.append(("volume_down",))
        return True

    async def volume_mute(self, mute=None):
        self.calls.append(("volume_mute", mute))
        return True

    async def get_external_status(self, version="1.0"):
        return [{"uri": "extInput:hdmi?port=1", "title": "HDMI 1", "label": "Console", "connection": True},
                {"uri": "extInput:hdmi?port=2", "title": "HDMI 2", "label": "", "connection": False}]

    async def set_play_content(self, uri):
        self.calls.append(("set_play_content", uri))
        return True

    async def get_app_list(self):
        return [{"title": "Netflix", "uri": "com.sony.dtv.com.netflix.ninja.MainActivity"},
                {"title": "Prime Video", "uri": "com.sony.dtv.com.amazon.aiv.MainActivity"}]

    async def set_active_app(self, uri):
        self.calls.append(("set_active_app", uri))
        return True

    async def get_command_list(self):
        return {"Home": "AAAAAQAAAAEAAABgAw==", "Return": "x", "Confirm": "y", "Netflix": "z"}

    async def send_command(self, command):
        self.calls.append(("send_command", command))
        return command in await self.get_command_list()

    async def play(self):
        self.calls.append(("play",))
        return True

    async def pause(self):
        self.calls.append(("pause",))
        return True

    async def stop(self):
        self.calls.append(("stop",))
        return True


@pytest.fixture
def fake_lib(monkeypatch):
    FakeClient.instances.clear()
    FakeClient.unreachable = False
    mod = types.ModuleType("pybravia")
    mod.BraviaClient = FakeClient
    for name in ("BraviaError", "BraviaAuthError", "BraviaConnectionError", "BraviaTurnedOff"):
        setattr(mod, name, globals()[name])
    monkeypatch.setitem(sys.modules, "pybravia", mod)
    return mod


@pytest.fixture
def keyring(monkeypatch):
    """Replace the OS credential store with a dict."""
    store: dict[str, dict] = {}
    import rce.secrets as secrets
    monkeypatch.setattr(secrets, "get_secret", lambda key: store.get(key))
    monkeypatch.setattr(secrets, "set_secret", lambda key, data: store.__setitem__(key, data))
    return store


@pytest.fixture
def adapter(fake_lib, keyring, make_device, inventory):
    from rce.adapters.sony_bravia import Adapter
    dev = make_device(id="bravia", adapter="sony_bravia", adapters=["sony_bravia"])
    inventory.devices[dev.id] = dev
    return Adapter(dev, inventory)


def test_capabilities(adapter):
    names = {a.name for a in adapter.capabilities()}
    for n in ("status", "on", "off", "power", "volume", "volume_up", "volume_down", "mute", "unmute", "input", "inputs",
              "launch", "apps", "key", "play", "pause", "stop", "home", "back", "up", "down", "left", "right", "ok"):
        assert n in names
    assert not any(a.confirm for a in adapter.capabilities())
    assert adapter.needs_login and adapter.login_key == "sony_bravia"
    assert adapter.device_login_key == "device:bravia:sony_bravia"


def test_not_logged_in(adapter):
    assert not adapter.is_paired()
    res = asyncio.run(adapter.do("volume", ["10"]))
    assert not res.ok and "rce login sony_bravia" in res.hint
    assert FakeClient.instances == []


def test_unknown_action(adapter, keyring):
    keyring["device:bravia:sony_bravia"] = {"psk": "secret123"}
    res = asyncio.run(adapter.do("warp", []))
    assert not res.ok and "unknown action" in res.message


def test_volume_with_psk(adapter, keyring):
    keyring["device:bravia:sony_bravia"] = {"psk": "secret123"}
    assert adapter.is_paired()
    res = asyncio.run(adapter.do("volume", ["40"]))
    assert res.ok, res.message
    client = FakeClient.instances[-1]
    assert client.psk == "secret123" and ("volume_level", 40) in client.calls and client.disconnected
    assert res.data["on"] and res.data["volume"] == 12


def test_wrong_psk(adapter, keyring):
    keyring["device:bravia:sony_bravia"] = {"psk": "wrong"}
    res = asyncio.run(adapter.do("mute", []))
    assert not res.ok and "rejected" in res.message and "rce login" in res.hint


def test_inputs_apps_keys(adapter, keyring):
    keyring["device:bravia:sony_bravia"] = {"psk": "secret123"}
    asyncio.run(adapter.do("input", ["hdmi2"]))
    assert ("set_play_content", "extInput:hdmi?port=2") in FakeClient.instances[-1].calls
    asyncio.run(adapter.do("input", ["console"]))
    assert ("set_play_content", "extInput:hdmi?port=1") in FakeClient.instances[-1].calls
    res = asyncio.run(adapter.do("launch", ["prime"]))
    assert res.ok and ("set_active_app", "com.sony.dtv.com.amazon.aiv.MainActivity") in FakeClient.instances[-1].calls
    asyncio.run(adapter.do("home", []))
    assert ("send_command", "Home") in FakeClient.instances[-1].calls
    res = asyncio.run(adapter.do("key", ["Bogus"]))
    assert not res.ok and "does not know" in res.message
    res = asyncio.run(adapter.do("inputs", []))
    assert res.ok and len(res.data["inputs"]) == 2
    res = asyncio.run(adapter.do("apps", []))
    assert res.ok and res.data["apps"][0]["title"] == "Netflix"


def test_power_toggle(adapter, keyring):
    keyring["device:bravia:sony_bravia"] = {"psk": "secret123"}
    res = asyncio.run(adapter.do("power", []))
    assert res.ok and ("turn_off",) in FakeClient.instances[-1].calls and res.data["on"] is False


def test_on_unreachable_sends_wol(adapter, keyring, monkeypatch):
    from rce.adapters import wol
    from rce.adapters.base import Result
    calls = []

    async def fake_do(self, action, args):
        calls.append(action)
        return Result(True, "sent")
    monkeypatch.setattr(wol.Adapter, "do", fake_do)
    keyring["device:bravia:sony_bravia"] = {"psk": "secret123"}
    FakeClient.unreachable = True
    res = asyncio.run(adapter.do("on", []))
    assert res.ok and calls == ["wake"]
    res = asyncio.run(adapter.status())
    assert not res.ok and "cannot reach" in res.message


def test_login_flow(adapter, keyring, monkeypatch, inventory):
    from rce.adapters.sony_bravia import Adapter
    import rce.adapters.sony_bravia as mod
    monkeypatch.setattr(mod, "Inventory", lambda: inventory, raising=False)
    import rce.inventory
    monkeypatch.setattr(rce.inventory, "Inventory", lambda: inventory)
    monkeypatch.setattr("builtins.input", lambda prompt="": "bravia")
    monkeypatch.setattr(Adapter, "prompt_credentials", classmethod(lambda cls, fields, intro="": {"psk": "secret123"}))
    assert Adapter.login() is True
    assert keyring["device:bravia:sony_bravia"] == {"psk": "secret123"}
    assert keyring["sony_bravia"] == {"devices": ["bravia"]}
    assert Adapter.load_login() is not None

    monkeypatch.setattr(Adapter, "prompt_credentials", classmethod(lambda cls, fields, intro="": {"psk": "nope"}))
    assert Adapter.login() is False
