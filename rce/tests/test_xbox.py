"""xbox adapter with a fake `xbox.sg.console.Console`; nothing touches the network."""
from __future__ import annotations

import asyncio
import enum
import sys
import types

import pytest

from rce.adapters import xbox as xbox_mod
from rce.adapters.xbox import Adapter

LIVEID = "FD00112233445566"


class State(enum.Enum):
    Available = 1
    Connected = 2


class FakeConsole:
    found: list["FakeConsole"] = []
    power_on_calls: list[tuple] = []
    discover_calls: list[dict] = []
    __protocol__ = None

    def __init__(self, name="Living room", address="192.168.1.50", liveid=LIVEID, anonymous=False):
        self.name, self.address, self.liveid, self.uuid = name, address, liveid, "u-1"
        self.device_status, self.connection_state, self.pairing_state = State.Available, None, None
        self.anonymous_connection_allowed = anonymous
        self.connected = False
        self.events: list[str] = []

    @classmethod
    async def discover(cls, addr=None, timeout=5, tries=2, **kw):
        cls.discover_calls.append({"addr": addr, "timeout": timeout})
        return [c for c in cls.found if addr is None or c.address == addr]

    @classmethod
    async def power_on(cls, liveid, addr=None, tries=2):
        cls.power_on_calls.append((liveid, addr, tries))

    async def connect(self, userhash=None, xsts_token=None):
        self.events.append("connect")
        self.connected = True
        return State.Connected

    async def wait(self, s):
        return None

    async def power_off(self):
        self.events.append("power_off")

    async def disconnect(self):
        self.events.append("disconnect")
        self.connected = False


@pytest.fixture
def fake_lib(monkeypatch):
    pkg = types.ModuleType("xbox")
    sg = types.ModuleType("xbox.sg")
    console = types.ModuleType("xbox.sg.console")
    console.Console = FakeConsole
    monkeypatch.setitem(sys.modules, "xbox", pkg)
    monkeypatch.setitem(sys.modules, "xbox.sg", sg)
    monkeypatch.setitem(sys.modules, "xbox.sg.console", console)
    monkeypatch.setattr(xbox_mod.asyncio, "sleep", _nosleep)
    FakeConsole.found, FakeConsole.power_on_calls, FakeConsole.discover_calls = [], [], []
    return FakeConsole


async def _nosleep(_s):
    return None


@pytest.fixture
def secrets(monkeypatch):
    store: dict[str, dict] = {}
    import rce.secrets as sec
    monkeypatch.setattr(sec, "get_secret", lambda key: store.get(key))
    monkeypatch.setattr(sec, "set_secret", lambda key, data: store.__setitem__(key, data))
    return store


@pytest.fixture
def logged_in(secrets):
    secrets["device:dev:xbox"] = {"liveid": LIVEID}
    return secrets


def test_capabilities(make_device, inventory):
    caps = {a.name: a for a in Adapter(make_device(), inventory).capabilities()}
    assert {"status", "on", "off", "discover"} == set(caps)
    assert not any(a.confirm for a in caps.values())
    assert Adapter.needs_login and Adapter.import_check == "xbox.sg" and Adapter.extra == "xbox"


def test_not_logged_in(make_device, inventory, secrets, fake_lib):
    res = asyncio.run(Adapter(make_device(), inventory).do("on", []))
    assert not res.ok and "rce login xbox" in res.hint and "Console info" in res.hint
    assert fake_lib.power_on_calls == []


def test_on_sends_power_on_with_liveid_and_ip(make_device, inventory, logged_in, fake_lib):
    res = asyncio.run(Adapter(make_device(), inventory).do("on", []))
    assert fake_lib.power_on_calls == [(LIVEID, "192.168.1.50", 3)]
    assert res.ok and res.data["power"] == "unknown" and "Instant-on" in res.hint
    fake_lib.found = [FakeConsole()]
    res = asyncio.run(Adapter(make_device(), inventory).do("on", []))
    assert res.ok and res.data["power"] == "on" and res.data["name"] == "Living room"


def test_status_off_and_on(make_device, inventory, logged_in, fake_lib):
    res = asyncio.run(Adapter(make_device(), inventory).status())
    assert res.ok and res.data["power"] == "off_or_unreachable" and res.data["logged_in"] is True
    assert fake_lib.discover_calls[0]["addr"] == "192.168.1.50"
    fake_lib.found = [FakeConsole(liveid="FD00AAAAAAAAAAAA")]
    res = asyncio.run(Adapter(make_device(), inventory).status())
    assert res.ok and res.data["power"] == "on" and res.data["device_status"] == "Available"
    assert res.data["liveid_mismatch"] is True


def test_off_needs_token_on_most_consoles(make_device, inventory, logged_in, fake_lib):
    c = FakeConsole(anonymous=False)
    fake_lib.found = [c]
    res = asyncio.run(Adapter(make_device(), inventory).do("off", []))
    assert not res.ok and "anonymous" in res.message and "Xbox Live" in res.hint
    assert c.events == []


def test_off_with_anonymous_connection(make_device, inventory, logged_in, fake_lib):
    c = FakeConsole(anonymous=True)
    fake_lib.found = [c]
    res = asyncio.run(Adapter(make_device(), inventory).do("off", []))
    assert res.ok and c.events == ["connect", "power_off", "disconnect"]
    fake_lib.found = []
    res = asyncio.run(Adapter(make_device(), inventory).do("off", []))
    assert res.ok and res.data["power"] == "off_or_unreachable"


def test_discover_broadcasts(make_device, inventory, secrets, fake_lib):
    fake_lib.found = [FakeConsole(), FakeConsole(name="Bedroom", address="192.168.1.60", liveid="FD00BBBBBBBBBBBB")]
    res = asyncio.run(Adapter(make_device(), inventory).do("discover", []))
    assert res.ok and len(res.data["consoles"]) == 2 and fake_lib.discover_calls[0]["addr"] is None
    assert res.data["consoles"][1]["liveid"] == "FD00BBBBBBBBBBBB"


def test_import_failure_degrades_to_result(make_device, inventory, logged_in, fake_lib, monkeypatch):
    monkeypatch.setattr(xbox_mod, "_load_console", lambda: (None, "ImportError: no module named 'construct'"))
    res = asyncio.run(Adapter(make_device(), inventory).status())
    assert not res.ok and "does not import" in res.message and res.hint
    res = asyncio.run(Adapter(make_device(), inventory).do("on", []))
    assert not res.ok and "does not import" in res.message


def test_library_errors_are_results(make_device, inventory, logged_in, fake_lib):
    async def boom(cls, *a, **kw):
        raise OSError("socket busy")
    fake_lib.discover = classmethod(boom)
    res = asyncio.run(Adapter(make_device(), inventory).status())
    assert not res.ok and "OSError" in res.message


def test_unknown_action(make_device, inventory):
    res = asyncio.run(Adapter(make_device(), inventory).do("launch", ["halo"]))
    assert not res.ok and "unknown action" in res.message


def test_login_stores_liveid_after_discovery_check(make_device, inventory, secrets, fake_lib, monkeypatch):
    dev = make_device(adapters=["xbox"])
    inventory.devices[dev.id] = dev
    inventory.save()
    fake_lib.found = [FakeConsole()]
    answers = iter(["dev", LIVEID.lower()])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert Adapter.login() is True
    assert secrets["device:dev:xbox"] == {"liveid": LIVEID}
    assert secrets["xbox"] == {"devices": ["dev"]}


def test_login_rejects_malformed_liveid(make_device, inventory, secrets, fake_lib, monkeypatch):
    dev = make_device(adapters=["xbox"])
    inventory.devices[dev.id] = dev
    inventory.save()
    answers = iter(["dev", "not-a-liveid"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert Adapter.login() is False and not secrets
