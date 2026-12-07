"""androidtv_adb adapter with the androidtv / adb_shell libraries fully mocked."""
from __future__ import annotations

import asyncio
import sys
import types

import pytest

from rce.adapters.base import PairContext


class FakeTV:
    instances: list["FakeTV"] = []
    accept = True              # device accepts the ADB key
    accept_after = 0           # number of failed connect attempts before accepting (pairing poll)
    manufacturer = "Google"

    def __init__(self, host, port=5555, adbkey="", adb_server_ip="", adb_server_port=5037, state_detection_rules=None,
                 signer=None):
        self.host, self.port, self.adbkey = host, port, adbkey
        self.calls: list = []
        self.available = False
        self.closed = False
        self.attempts = 0
        self.device_properties = {"manufacturer": FakeTV.manufacturer, "model": "Chromecast", "serialno": "123",
                                  "ethmac": None}
        self.installed_apps = ["com.netflix.ninja", "org.xbmc.kodi"]
        FakeTV.instances.append(self)

    async def adb_connect(self, log_errors=True, auth_timeout_s=10.0, transport_timeout_s=1.0):
        self.attempts += 1
        self.available = FakeTV.accept and self.attempts > FakeTV.accept_after
        return self.available

    async def adb_close(self):
        self.closed = True

    async def get_device_properties(self):
        return self.device_properties

    async def update(self, get_running_apps=True, lazy=True):
        if self.device_properties["manufacturer"] == "Amazon":     # real FireTVAsync.update returns 4 values
            return ("playing", "com.netflix.ninja", ["com.netflix.ninja"] if get_running_apps else None, "HW1")
        return ("playing", "com.netflix.ninja", ["com.netflix.ninja"] if get_running_apps else None,
                "hdmi", False, 0.4, "HW1")

    async def adb_shell(self, cmd):
        self.calls.append(("shell", cmd))
        return "ok\n"

    async def get_installed_apps(self):
        return list(self.installed_apps)

    async def running_apps(self):
        return ["com.netflix.ninja"]

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        async def call(*args):
            self.calls.append((name, *args))
        return call


async def fake_setup(host, port=5555, adbkey="", adb_server_ip="", adb_server_port=5037, state_detection_rules=None,
                     device_class="auto", auth_timeout_s=10.0, signer=None, transport_timeout_s=1.0, log_errors=True):
    tv = FakeTV(host, port, adbkey=adbkey)
    await tv.adb_connect(log_errors, auth_timeout_s, transport_timeout_s)
    return tv


def fake_keygen(filepath):
    open(filepath, "w").write("PRIVATE")
    open(filepath + ".pub", "w").write("PUBLIC")


@pytest.fixture
def fake_lib(monkeypatch):
    FakeTV.instances.clear()
    FakeTV.accept, FakeTV.accept_after, FakeTV.manufacturer = True, 0, "Google"
    pkg = types.ModuleType("androidtv")
    pkg.__path__ = []
    setup_async = types.ModuleType("androidtv.setup_async")
    setup_async.setup = fake_setup
    sub = types.ModuleType("androidtv.androidtv")
    sub.__path__ = []
    atv_async = types.ModuleType("androidtv.androidtv.androidtv_async")
    atv_async.AndroidTVAsync = FakeTV
    adb_shell = types.ModuleType("adb_shell")
    adb_shell.__path__ = []
    auth = types.ModuleType("adb_shell.auth")
    auth.__path__ = []
    keygen = types.ModuleType("adb_shell.auth.keygen")
    keygen.keygen = fake_keygen
    for name, mod in (("androidtv", pkg), ("androidtv.setup_async", setup_async), ("androidtv.androidtv", sub),
                      ("androidtv.androidtv.androidtv_async", atv_async), ("adb_shell", adb_shell),
                      ("adb_shell.auth", auth), ("adb_shell.auth.keygen", keygen)):
        monkeypatch.setitem(sys.modules, name, mod)
    return pkg


@pytest.fixture
def adapter(fake_lib, make_device, inventory):
    from rce.adapters.androidtv_adb import Adapter
    dev = make_device(id="firetv", adapter="androidtv_adb", adapters=["androidtv_adb"])
    inventory.devices[dev.id] = dev
    return Adapter(dev, inventory)


def _paired(adapter):
    adapter._key_path().parent.mkdir(parents=True, exist_ok=True)
    fake_keygen(str(adapter._key_path()))
    adapter.save_creds(paired=True)


def test_capabilities(adapter):
    caps = {a.name: a for a in adapter.capabilities()}
    for n in ("status", "on", "off", "power", "key", "home", "back", "up", "down", "left", "right", "ok", "volume_up",
              "volume_down", "mute", "launch", "apps", "play", "pause", "stop", "shell"):
        assert n in caps
    assert caps["shell"].confirm is True
    assert [n for n, a in caps.items() if a.confirm] == ["shell"]
    assert adapter.needs_pairing


def test_not_paired(adapter):
    res = asyncio.run(adapter.do("home", []))
    assert not res.ok and "rce pair firetv" in res.hint
    assert FakeTV.instances == []


def test_unknown_action(adapter):
    _paired(adapter)
    res = asyncio.run(adapter.do("juggle", []))
    assert not res.ok and "unknown action" in res.message


def test_home_and_status(adapter):
    _paired(adapter)
    res = asyncio.run(adapter.do("home", []))
    assert res.ok, res.message
    tv = FakeTV.instances[-1]
    assert ("home",) in tv.calls and tv.closed and tv.port == 5555 and tv.adbkey.endswith(".adbkey")
    assert res.data["state"] == "playing" and res.data["app"] == "com.netflix.ninja" and res.data["volume"] == 40
    res = asyncio.run(adapter.status())
    assert res.ok and res.data["on"]


def test_key_launch_apps_shell(adapter):
    _paired(adapter)
    asyncio.run(adapter.do("key", ["dpad_center"]))
    assert ("shell", "input keyevent KEYCODE_DPAD_CENTER") in FakeTV.instances[-1].calls
    asyncio.run(adapter.do("key", ["26"]))
    assert ("shell", "input keyevent 26") in FakeTV.instances[-1].calls
    res = asyncio.run(adapter.do("launch", ["youtube"]))
    assert res.ok and ("launch_app", "com.google.android.youtube.tv") in FakeTV.instances[-1].calls
    asyncio.run(adapter.do("launch", ["kodi"]))
    assert ("launch_app", "org.xbmc.kodi") in FakeTV.instances[-1].calls
    asyncio.run(adapter.do("launch", ["com.example.app"]))
    assert ("launch_app", "com.example.app") in FakeTV.instances[-1].calls
    res = asyncio.run(adapter.do("apps", []))
    assert res.ok and res.data["installed"] == ["com.netflix.ninja", "org.xbmc.kodi"] and res.data["running"]
    res = asyncio.run(adapter.do("shell", ["ls", "/sdcard"]))
    assert res.ok and res.data["output"] == "ok" and ("shell", "ls /sdcard") in FakeTV.instances[-1].calls
    asyncio.run(adapter.do("off", []))
    assert ("turn_off",) in FakeTV.instances[-1].calls


def test_fire_tv_package_map(adapter):
    _paired(adapter)
    FakeTV.manufacturer = "Amazon"
    asyncio.run(adapter.do("launch", ["youtube"]))
    assert ("launch_app", "com.amazon.firetv.youtube") in FakeTV.instances[-1].calls
    res = asyncio.run(adapter.status())          # FireTVAsync.update() has no volume / audio fields
    assert res.ok and res.data["state"] == "playing" and res.data["volume"] is None and res.data["hdmi_input"] == "HW1"


def test_unreachable_and_on_wol(adapter, monkeypatch):
    from rce.adapters import wol
    from rce.adapters.base import Result
    calls = []

    async def fake_do(self, action, args):
        calls.append(action)
        return Result(True, "sent")
    monkeypatch.setattr(wol.Adapter, "do", fake_do)
    _paired(adapter)
    FakeTV.accept = False
    res = asyncio.run(adapter.do("home", []))
    assert not res.ok and "--force" in res.hint
    res = asyncio.run(adapter.do("on", []))
    assert res.ok and calls == ["wake"]


def test_pair_generates_key_and_polls(adapter, monkeypatch):
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep(asyncio.sleep))
    FakeTV.accept_after = 2
    reports = []
    res = asyncio.run(adapter.pair(PairContext(get_pin=None, report=lambda s, m: reports.append((s, m)))))
    assert res.ok, res.message
    assert reports[0][0] == "waiting_confirm" and "Always allow" in reports[0][1]
    assert adapter._key_path().exists() and adapter._key_path().with_name(adapter._key_path().name + ".pub").exists()
    tv = FakeTV.instances[-1]
    assert tv.attempts == 3 and tv.closed
    assert adapter.is_paired() and adapter.creds["model"] == "Chromecast"


def test_pair_timeout(adapter, monkeypatch):
    import rce.adapters.androidtv_adb as mod
    monkeypatch.setattr(mod, "PAIR_TIMEOUT", 0.01)
    FakeTV.accept = False
    res = asyncio.run(adapter.pair(PairContext(get_pin=None, report=lambda s, m: None)))
    assert not res.ok and "ADB debugging" in res.hint and not adapter.is_paired()


def _fast_sleep(real):
    async def sleep(seconds, *a, **kw):
        await real(0)
    return sleep
