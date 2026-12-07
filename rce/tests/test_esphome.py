"""ESPHome adapter with aioesphomeapi replaced by a fake APIClient."""
import asyncio
import sys
import types
from types import SimpleNamespace as NS

import pytest

from rce.adapters.esphome import Adapter


# Entity classes must carry the aioesphomeapi names: the adapter maps type(e).__name__ -> kind.
class SwitchInfo(NS):
    pass


class LightInfo(NS):
    pass


class CoverInfo(NS):
    pass


class ButtonInfo(NS):
    pass


class SensorInfo(NS):
    pass


class InvalidEncryptionKeyAPIError(Exception):
    pass


class FakeAPIClient:
    instances = []
    good_key = "Zm9vYmFyYmF6"

    def __init__(self, address, port, password, *, client_info="x", noise_psk=None, **kw):
        self.address, self.port, self.noise_psk = address, port, noise_psk
        self.calls = []
        self.connected = self.disconnected = False
        self.states = {
            1: NS(key=1, state=False),
            2: NS(key=2, state=True, brightness=0.5),
            3: NS(key=3, position=1.0, current_operation=NS(name="IDLE")),
            5: NS(key=5, state=21.5, missing_state=False),
        }
        FakeAPIClient.instances.append(self)

    async def connect(self, login=False, **kw):
        if self.noise_psk != self.good_key:
            raise InvalidEncryptionKeyAPIError("bad key")
        self.connected = True

    async def disconnect(self, force=False):
        self.disconnected = True

    async def device_info(self):
        return NS(name="kitchen", friendly_name="Kitchen", model="esp32", mac_address="aa", esphome_version="2026.1", project_name=None)

    async def list_entities_services(self):
        return [SwitchInfo(key=1, name="Plug", object_id="plug"),
                LightInfo(key=2, name="Ceiling", object_id="ceiling"),
                CoverInfo(key=3, name="Blinds", object_id="blinds"),
                ButtonInfo(key=4, name="Restart", object_id="restart"),
                SensorInfo(key=5, name="Temperature", object_id="temperature", unit_of_measurement="°C")], []

    def subscribe_states(self, cb):
        self._cb = cb                       # the real library pushes every state change through this
        for s in self.states.values():
            cb(s)

    def _push(self, key, state):
        self.states[key] = state
        self._cb(state)

    def switch_command(self, key, state, device_id=0):
        self.calls.append(("switch", key, state))
        self._push(key, NS(key=key, state=state))

    def light_command(self, key, state=None, brightness=None, **kw):
        self.calls.append(("light", key, state, brightness))
        self._push(key, NS(key=key, state=state, brightness=brightness if brightness is not None else 0.5))

    def cover_command(self, key, position=None, tilt=None, stop=False, **kw):
        self.calls.append(("cover", key, position, stop))

    def button_command(self, key, device_id=0):
        self.calls.append(("button", key))


@pytest.fixture
def fake_lib(monkeypatch):
    mod = types.ModuleType("aioesphomeapi")
    mod.APIClient = FakeAPIClient
    mod.InvalidEncryptionKeyAPIError = InvalidEncryptionKeyAPIError
    monkeypatch.setitem(sys.modules, "aioesphomeapi", mod)
    FakeAPIClient.instances.clear()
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


@pytest.fixture
def adapter(make_device, inventory, fake_lib, secrets):
    return Adapter(make_device(id="esp1"), inventory)


def test_capabilities(adapter):
    names = [a.name for a in adapter.capabilities()]
    assert names == ["status", "entities", "on", "off", "toggle", "brightness", "open", "close", "stop", "press", "sensors"]
    assert Adapter.needs_login is True and not any(a.confirm for a in adapter.capabilities())


def test_not_logged_in(adapter, secrets):
    assert adapter.is_paired() is False
    res = asyncio.run(adapter.do("on", ["plug"]))
    assert res.ok is False and "rce login esphome" in res.hint


def test_bad_key_hint(adapter, secrets):
    secrets["device:esp1:esphome"] = {"noise_psk": "wrong"}
    res = asyncio.run(adapter.do("status", []))
    assert res.ok is False and "rejected the key" in res.message and "rce login esphome" in res.hint


def test_status_lists_entities(adapter, secrets):
    secrets["device:esp1:esphome"] = {"noise_psk": FakeAPIClient.good_key}
    assert adapter.is_paired()
    res = asyncio.run(adapter.do("status", []))
    assert res.ok, res.message
    assert res.data["name"] == "kitchen"
    kinds = {e["name"]: e["kind"] for e in res.data["entities"]}
    assert kinds == {"Plug": "switch", "Ceiling": "light", "Blinds": "cover", "Restart": "button", "Temperature": "sensor"}
    light = next(e for e in res.data["entities"] if e["kind"] == "light")
    assert light["on"] is True and light["brightness"] == 50
    assert FakeAPIClient.instances[-1].port == 6053 and FakeAPIClient.instances[-1].disconnected


def test_on_switch_and_toggle(adapter, secrets):
    secrets["device:esp1:esphome"] = {"noise_psk": FakeAPIClient.good_key}
    res = asyncio.run(adapter.do("on", ["plug"]))
    assert res.ok and FakeAPIClient.instances[-1].calls == [("switch", 1, True)] and res.data["on"] is True
    res = asyncio.run(adapter.do("toggle", ["Ceiling"]))
    assert FakeAPIClient.instances[-1].calls == [("light", 2, False, None)]


def test_brightness_cover_button_sensors(adapter, secrets):
    secrets["device:esp1:esphome"] = {"noise_psk": FakeAPIClient.good_key}
    res = asyncio.run(adapter.do("brightness", ["25", "ceiling"]))
    assert res.ok and FakeAPIClient.instances[-1].calls == [("light", 2, True, 0.25)]
    res = asyncio.run(adapter.do("close", ["blinds"]))
    assert res.ok and FakeAPIClient.instances[-1].calls == [("cover", 3, 0.0, False)]
    res = asyncio.run(adapter.do("stop", ["blinds"]))
    assert FakeAPIClient.instances[-1].calls == [("cover", 3, None, True)]
    res = asyncio.run(adapter.do("press", ["restart"]))
    assert res.ok and FakeAPIClient.instances[-1].calls == [("button", 4)]
    res = asyncio.run(adapter.do("sensors", []))
    assert res.data["sensors"] == [{"kind": "sensor", "key": 5, "name": "Temperature", "object_id": "temperature", "value": 21.5, "unit": "°C"}]


def test_unknown_entity_and_action(adapter, secrets):
    secrets["device:esp1:esphome"] = {"noise_psk": FakeAPIClient.good_key}
    res = asyncio.run(adapter.do("on", ["toaster"]))
    assert res.ok is False and "Plug" in res.hint
    res = asyncio.run(adapter.do("reboot", []))
    assert res.ok is False and "available:" in res.hint
