"""Android TV Remote v2 adapter with androidtvremote2 mocked. Fakes mirror Adapter.api_contract."""
from __future__ import annotations

import asyncio
import sys
import types

import pytest

from rce.adapters.androidtv_remote import Adapter
from rce.adapters.base import PairContext, Result


class InvalidAuth(Exception):
    pass


class CannotConnect(Exception):
    pass


class FakeRemote:
    instances: list["FakeRemote"] = []
    connect_error: Exception | None = None
    start_pairing_error: Exception | None = None
    finish_pairing_error: Exception | None = None
    is_on_value = True

    def __init__(self, client_name, certfile, keyfile, host):
        self.args = (client_name, certfile, keyfile, host)
        self.keys, self.launched, self.texts, self.pin = [], [], [], None
        self.disconnected = False
        self.is_on = FakeRemote.is_on_value
        self.current_app = "com.netflix.ninja"
        self.volume_info = {"level": 20, "max": 100, "muted": False}
        self.device_info = {"model": "Fake TV"}
        FakeRemote.instances.append(self)

    async def async_generate_cert_if_missing(self):
        return False

    async def async_get_name_and_mac(self):
        return "Fake TV", "11:22:33:44:55:66"

    async def async_start_pairing(self):
        if FakeRemote.start_pairing_error:
            raise FakeRemote.start_pairing_error

    async def async_finish_pairing(self, pairing_code):
        if FakeRemote.finish_pairing_error:
            raise FakeRemote.finish_pairing_error
        self.pin = pairing_code

    async def async_connect(self):
        if FakeRemote.connect_error:
            raise FakeRemote.connect_error

    def disconnect(self):
        self.disconnected = True

    def send_key_command(self, key_code, direction="SHORT"):
        self.keys.append(key_code)

    def send_launch_app_command(self, app_link):
        self.launched.append(app_link)

    def send_text(self, text):
        self.texts.append(text)


@pytest.fixture(autouse=True)
def fast_sleep(monkeypatch):
    real = asyncio.sleep

    async def sleep(delay, *a, **kw):
        await real(0)
    monkeypatch.setattr(asyncio, "sleep", sleep)


@pytest.fixture
def tv(make_device, inventory, monkeypatch):
    FakeRemote.instances = []
    FakeRemote.connect_error = FakeRemote.start_pairing_error = FakeRemote.finish_pairing_error = None
    FakeRemote.is_on_value = True
    pkg = types.ModuleType("androidtvremote2")
    pkg.AndroidTVRemote = FakeRemote
    monkeypatch.setitem(sys.modules, "androidtvremote2", pkg)
    dev = make_device(id="atv", ip="192.168.1.70", mac=None, adapter="androidtv_remote", adapters=["androidtv_remote"],
                      name="Android TV")
    inventory.merge(dev)
    return Adapter(dev, inventory)


def pair_files(tv):
    cert, key = tv.cert_paths()
    cert.write_text("cert")
    key.write_text("key")
    tv.creds["paired"] = True


@pytest.fixture
def paired(tv):
    pair_files(tv)
    return tv


def make_ctx(pin, prompts=None):
    async def get_pin(prompt):
        if prompts is not None:
            prompts.append(prompt)
        return pin
    return PairContext(get_pin=get_pin, report=lambda state, msg: None, timeout=1)


def test_capabilities(tv):
    names = {a.name for a in tv.capabilities()}
    assert {"status", "on", "off", "power", "launch", "key", "text", "home", "ok", "volume_up", "mute"} <= names
    assert not any(a.confirm for a in tv.capabilities())


def test_not_paired_gives_hint(tv):
    for action in ("status", "launch", "home"):
        res = asyncio.run(tv.do(action, ["netflix"] if action == "launch" else []))
        assert not res.ok and res.message == "not paired" and "rce pair atv" in res.hint
    assert FakeRemote.instances == []


def test_status_reports_state(paired):
    res = asyncio.run(paired.do("status", []))
    assert res.ok
    assert res.data["on"] is True and res.data["app"] == "com.netflix.ninja" and res.data["volume"] == 20
    remote = FakeRemote.instances[0]
    assert remote.args[0] == "rce" and remote.args[3] == "192.168.1.70" and remote.disconnected


def test_launch_netflix_sends_link(paired):
    res = asyncio.run(paired.do("launch", ["netflix"]))
    assert res.ok
    assert FakeRemote.instances[0].launched == ["https://www.netflix.com/title"]


def test_launch_passes_unknown_names_through(paired):
    asyncio.run(paired.do("launch", ["com.example.app"]))
    assert FakeRemote.instances[0].launched == ["com.example.app"]
    assert not asyncio.run(paired.do("launch", [])).ok


def test_key_is_uppercased_and_nav_keys_map(paired):
    assert asyncio.run(paired.do("key", ["media_play_pause"])).ok
    assert FakeRemote.instances[0].keys == ["MEDIA_PLAY_PAUSE"]
    asyncio.run(paired.do("ok", []))
    assert FakeRemote.instances[1].keys == ["DPAD_CENTER"]
    assert not asyncio.run(paired.do("key", [])).ok


def test_text(paired):
    asyncio.run(paired.do("text", ["hello", "world"]))
    assert FakeRemote.instances[0].texts == ["hello world"]


def test_on_when_already_on_sends_nothing(paired):
    res = asyncio.run(paired.do("on", []))
    assert res.ok and res.message == "already on"
    assert FakeRemote.instances[0].keys == []


def test_on_when_off_presses_power(paired):
    FakeRemote.is_on_value = False
    res = asyncio.run(paired.do("on", []))
    assert res.ok
    assert FakeRemote.instances[0].keys == ["POWER"]


def test_off_when_already_off(paired):
    FakeRemote.is_on_value = False
    res = asyncio.run(paired.do("off", []))
    assert res.ok and res.message == "already off"
    assert FakeRemote.instances[0].keys == []


def test_invalid_auth_asks_for_repairing(paired):
    FakeRemote.connect_error = InvalidAuth()
    res = asyncio.run(paired.do("home", []))
    assert not res.ok and "certificate" in res.message and "--force" in res.hint


def test_unreachable_tv_gives_hint(paired):
    FakeRemote.connect_error = CannotConnect()
    res = asyncio.run(paired.do("home", []))
    assert not res.ok and "cannot reach" in res.message and "Wake-on-LAN" in res.hint


def test_on_falls_back_to_wake_on_lan_when_unreachable(paired, monkeypatch):
    paired.device.mac = "aa:bb:cc:dd:ee:ff"
    FakeRemote.connect_error = CannotConnect()
    woken = []

    async def fake_do(self, action, args):
        woken.append((self.device.mac, action))
        return Result(True, "magic packet sent")
    from rce.adapters.wol import Adapter as Wol
    monkeypatch.setattr(Wol, "do", fake_do)
    res = asyncio.run(paired.do("on", []))
    assert res.ok and res.message.startswith("TV not reachable; sent Wake-on-LAN instead.")
    assert woken == [("aa:bb:cc:dd:ee:ff", "wake")]


def test_on_without_mac_does_not_wake(paired):
    FakeRemote.connect_error = CannotConnect()
    res = asyncio.run(paired.do("on", []))
    assert not res.ok and res.hint


def test_unknown_action(paired):
    res = asyncio.run(paired.do("dance", []))
    assert not res.ok and res.hint
    assert FakeRemote.instances == []


# ---- pairing -------------------------------------------------------------------------------
def test_pairing_success_stores_credentials_and_mac(tv):
    prompts = []
    res = asyncio.run(tv.pair(make_ctx("123456", prompts)))
    assert res.ok and res.data == {"name": "Fake TV", "mac": "11:22:33:44:55:66"}
    assert FakeRemote.instances[0].pin == "123456"
    assert "6-digit" in prompts[0] and "--pin" in prompts[0]
    assert tv.creds["paired"] and tv.creds["tv_name"] == "Fake TV"
    assert tv.device.mac == "11:22:33:44:55:66"
    assert tv.inventory.devices["atv"].paired


def test_pairing_timeout(tv):
    res = asyncio.run(tv.pair(make_ctx(None)))
    assert not res.ok and "timeout" in res.message
    assert not tv.creds.get("paired")


def test_pairing_wrong_code(tv):
    FakeRemote.finish_pairing_error = InvalidAuth("bad code")
    res = asyncio.run(tv.pair(make_ctx("000000")))
    assert not res.ok and "rejected" in res.message and res.hint
    assert not tv.creds.get("paired")


def test_pairing_cannot_start(tv):
    FakeRemote.start_pairing_error = CannotConnect("refused")
    res = asyncio.run(tv.pair(make_ctx("123456")))
    assert not res.ok and "could not start pairing" in res.message and res.hint


def test_is_paired_needs_certificate_files(tv):
    tv.creds["paired"] = True
    assert not tv.is_paired()
    pair_files(tv)
    assert tv.is_paired()
