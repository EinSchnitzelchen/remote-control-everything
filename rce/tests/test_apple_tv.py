"""apple_tv adapter with pyatv fully mocked (pyatv cannot even import in the venv: pydantic v1)."""
from __future__ import annotations

import asyncio
import enum
import sys
import types

import pytest

from rce.adapters.base import PairContext


class Protocol(enum.Enum):
    DMAP = 1
    MRP = 2
    AirPlay = 3
    Companion = 4
    RAOP = 5


class PowerState(enum.Enum):
    Unknown = 0
    Off = 1
    On = 2


class DeviceState(enum.Enum):
    Idle = 0
    Playing = 3


class FakeService:
    def __init__(self, protocol):
        self.protocol = protocol
        self.credentials = None


class FakeConfig:
    def __init__(self, protocols):
        self.name, self.identifier, self.address = "Living Room", "AA:BB", "192.168.1.50"
        self.services = [FakeService(p) for p in protocols]

    def get_service(self, protocol):
        return next((s for s in self.services if s.protocol == protocol), None)

    def set_credentials(self, protocol, credentials):
        svc = self.get_service(protocol)
        if svc:
            svc.credentials = credentials
            return True
        return False


class FakePairing:
    reject_pin = False

    def __init__(self, conf, protocol):
        self.service = conf.get_service(protocol)
        self.protocol = protocol
        self._pin = None
        self.has_paired = False
        self.closed = False
        self.device_provides_pin = True

    async def begin(self):
        pass

    def pin(self, pin):
        self._pin = pin

    async def finish(self):
        if FakePairing.reject_pin or self._pin != 1234:
            raise RuntimeError("PairingError: wrong pin")
        self.has_paired = True
        self.service.credentials = f"{self.protocol.name.lower()}-cred"

    async def close(self):
        self.closed = True


class App:
    def __init__(self, name, identifier):
        self.name, self.identifier = name, identifier


class FakePlaying:
    device_state = DeviceState.Playing
    title, artist, album, series_name, position, total_time = "Episode 1", None, None, "Show", 10, 2000


class Recorder:
    def __init__(self, log, prefix):
        self._log, self._prefix = log, prefix

    def __getattr__(self, name):
        async def call(*args, **kwargs):
            self._log.append((self._prefix, name, args))
        return call


class FakePower(Recorder):
    power_state = PowerState.On


class FakeMetadata:
    app = App("Netflix", "com.netflix.Netflix")

    async def playing(self):
        return FakePlaying()


class FakeApps(Recorder):
    async def app_list(self):
        return [App("YouTube", "com.google.ios.youtube"), App("Infuse", "com.firecore.infuse")]


class FakeAtv:
    instances: list["FakeAtv"] = []

    def __init__(self, conf):
        self.conf = conf
        self.log: list = []
        self.remote_control = Recorder(self.log, "rc")
        self.power = FakePower(self.log, "power")
        self.apps = FakeApps(self.log, "apps")
        self.keyboard = Recorder(self.log, "kb")
        self.metadata = FakeMetadata()
        self.closed = False
        FakeAtv.instances.append(self)

    def close(self):
        self.closed = True
        return set()


class State:
    found = True
    protocols = (Protocol.Companion, Protocol.AirPlay)
    scanned_hosts: list = []
    connected_confs: list = []
    pair_kwargs: list = []


async def fake_scan(loop, timeout=5, identifier=None, protocol=None, hosts=None, **kw):
    State.scanned_hosts.append(hosts)
    return [FakeConfig(State.protocols)] if State.found else []


async def fake_connect(config, loop, protocol=None, session=None, storage=None):
    State.connected_confs.append(config)
    return FakeAtv(config)


async def fake_pair(config, protocol, loop, session=None, storage=None, **kwargs):
    State.pair_kwargs.append(kwargs)
    return FakePairing(config, protocol)


@pytest.fixture
def fake_lib(monkeypatch):
    FakeAtv.instances.clear()
    FakePairing.reject_pin = False
    State.found, State.protocols = True, (Protocol.Companion, Protocol.AirPlay)
    State.scanned_hosts, State.connected_confs, State.pair_kwargs = [], [], []
    pkg = types.ModuleType("pyatv")
    pkg.__path__ = []
    pkg.scan, pkg.connect, pkg.pair = fake_scan, fake_connect, fake_pair
    const = types.ModuleType("pyatv.const")
    const.Protocol, const.PowerState, const.DeviceState = Protocol, PowerState, DeviceState
    pkg.const = const
    monkeypatch.setitem(sys.modules, "pyatv", pkg)
    monkeypatch.setitem(sys.modules, "pyatv.const", const)
    return pkg


@pytest.fixture
def adapter(fake_lib, make_device, inventory):
    from rce.adapters.apple_tv import Adapter
    dev = make_device(id="atv", adapter="apple_tv", adapters=["apple_tv"])
    inventory.devices[dev.id] = dev
    return Adapter(dev, inventory)


def test_capabilities(adapter):
    names = {a.name for a in adapter.capabilities()}
    for n in ("status", "on", "off", "key", "launch", "apps", "text", "menu", "home", "select", "up", "down", "left",
              "right", "play_pause", "play", "pause", "stop", "next", "previous", "skip_forward", "skip_backward",
              "volume_up", "volume_down"):
        assert n in names
    assert not any(a.confirm for a in adapter.capabilities())
    assert adapter.needs_pairing and adapter.dependency_missing() is None


def test_not_paired(adapter):
    res = asyncio.run(adapter.do("menu", []))
    assert not res.ok and "rce pair atv" in res.hint
    assert FakeAtv.instances == []


def test_unknown_action(adapter):
    adapter.save_creds(companion="c")
    res = asyncio.run(adapter.do("levitate", []))
    assert not res.ok and "unknown action" in res.message


def test_key_and_credentials(adapter):
    adapter.save_creds(companion="comp-cred", airplay="ap-cred")
    res = asyncio.run(adapter.do("select", []))
    assert res.ok, res.message
    atv = FakeAtv.instances[-1]
    assert ("rc", "select", ()) in atv.log and atv.closed
    assert State.scanned_hosts == [["192.168.1.50"]]
    conf = State.connected_confs[-1]
    assert conf.get_service(Protocol.Companion).credentials == "comp-cred"
    assert conf.get_service(Protocol.AirPlay).credentials == "ap-cred"
    assert res.data["on"] and res.data["title"] == "Episode 1" and res.data["app"] == "Netflix"
    res = asyncio.run(adapter.do("key", ["skip_forward"]))
    assert res.ok and ("rc", "skip_forward", ()) in FakeAtv.instances[-1].log
    res = asyncio.run(adapter.do("key", ["nope"]))
    assert not res.ok


def test_launch_apps_text_power(adapter):
    adapter.save_creds(companion="c")
    res = asyncio.run(adapter.do("launch", ["netflix"]))
    assert res.ok and ("apps", "launch_app", ("com.netflix.Netflix",)) in FakeAtv.instances[-1].log
    res = asyncio.run(adapter.do("launch", ["infuse"]))
    assert res.ok and res.data["app_id"] == "com.firecore.infuse"
    res = asyncio.run(adapter.do("apps", []))
    assert res.ok and [a["name"] for a in res.data["apps"]] == ["Infuse", "YouTube"]
    res = asyncio.run(adapter.do("text", ["hello", "there"]))
    assert res.ok and ("kb", "text_set", ("hello there",)) in FakeAtv.instances[-1].log
    res = asyncio.run(adapter.do("off", []))
    assert res.ok and ("power", "turn_off", ()) in FakeAtv.instances[-1].log


def test_not_found(adapter):
    adapter.save_creds(companion="c")
    State.found = False
    res = asyncio.run(adapter.status())
    assert not res.ok and "cannot reach" in res.message


def test_pair_both_protocols(adapter):
    prompts, reports = [], []

    async def get_pin(prompt):
        prompts.append(prompt)
        return "1234"
    res = asyncio.run(adapter.pair(PairContext(get_pin=get_pin, report=lambda s, m: reports.append(s))))
    assert res.ok, res.message
    assert len(prompts) == 2 and "Companion" in prompts[0] and "AirPlay" in prompts[1]
    assert adapter.creds["companion"] == "companion-cred" and adapter.creds["airplay"] == "airplay-cred"
    assert adapter.is_paired() and State.pair_kwargs[0].get("name") == "rce"


def test_pair_homepod_airplay_only(adapter):
    State.protocols = (Protocol.AirPlay, Protocol.RAOP)

    async def get_pin(prompt):
        return "1234"
    res = asyncio.run(adapter.pair(PairContext(get_pin=get_pin, report=lambda s, m: None)))
    assert res.ok and res.data["protocols"] == ["airplay"] and "companion" not in adapter.creds


def test_pair_wrong_pin_and_timeout(adapter):
    async def get_pin(prompt):
        return "0000"
    res = asyncio.run(adapter.pair(PairContext(get_pin=get_pin, report=lambda s, m: None)))
    assert not res.ok and not adapter.is_paired() and len(res.data["errors"]) == 2

    async def no_pin(prompt):
        return None
    res = asyncio.run(adapter.pair(PairContext(get_pin=no_pin, report=lambda s, m: None)))
    assert not res.ok and "no PIN" in res.data["errors"][0]
