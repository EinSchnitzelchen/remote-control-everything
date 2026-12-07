"""fritz adapter with a fake `fritzconnection` package tree in sys.modules."""
from __future__ import annotations

import asyncio
import sys
import types

import pytest

from rce.adapters.fritz import Adapter


class FakeService:
    def __init__(self, actions):
        self.actions = {a: object() for a in actions}


class FakeFC:
    instances: list["FakeFC"] = []
    hosts_actions = ["GetGenericHostEntry", "X_AVM-DE_WakeOnLANByMACAddress"]
    raise_on_call: Exception | None = None

    def __init__(self, address=None, port=None, user=None, password=None, timeout=None, **kw):
        self.address, self.user, self.password, self.timeout = address, user, password, timeout
        self.calls: list[tuple] = []
        self.services = {"Hosts1": FakeService(FakeFC.hosts_actions), "WLANConfiguration1": FakeService([]),
                         "WLANConfiguration2": FakeService([]), "WLANConfiguration3": FakeService([])}
        self.system_version = "7.80"
        FakeFC.instances.append(self)

    def call_action(self, service, action, arguments=None, **kwargs):
        if FakeFC.raise_on_call:
            raise FakeFC.raise_on_call
        self.calls.append((service, action, kwargs))
        if action == "GetInfo":
            return {"NewModelName": "FRITZ!Box 7590", "NewSoftwareVersion": "7.80"}
        return {}

    def reboot(self):
        self.call_action("DeviceConfig1", "Reboot")

    def reconnect(self):
        self.call_action("WANIPConn1", "ForceTermination")


class FakeStatus:
    def __init__(self, fc):
        self.fc = fc
        self.modelname, self.device_uptime, self.connection_uptime = "FRITZ!Box 7590", 90061, 500
        self.is_connected, self.is_linked, self.external_ip, self.external_ipv6 = True, True, "203.0.113.5", "2001:db8::1"
        self.update_available = False


class FakeHosts:
    entries = [{"ip": "192.168.178.20", "name": "tv", "mac": "AA:BB:CC:DD:EE:FF", "status": True, "interface_type": "Ethernet"},
               {"ip": "192.168.178.21", "name": "phone", "mac": "11-22-33-44-55-66", "status": False, "interface_type": "802.11"}]

    def __init__(self, fc):
        self.fc = fc

    def get_hosts_info(self):
        return list(FakeHosts.entries)


class FakeWLAN:
    def __init__(self, fc, service=1):
        self.fc, self.service = fc, service
        self.host_number = service

    def get_info(self):
        return {"NewSSID": f"net{self.service}", "NewEnable": True, "NewStatus": "Up", "NewChannel": 6, "NewStandard": "ax"}


class FakeGuest(FakeWLAN):
    switched: list[str] = []

    def __init__(self, fc):
        super().__init__(fc, service=3)
        self.ssid, self.is_enabled = "FRITZ!Box Gastzugang", False

    def enable(self):
        FakeGuest.switched.append("enable")
        self.is_enabled = True

    def disable(self):
        FakeGuest.switched.append("disable")
        self.is_enabled = False


class FakeCallObj:
    def __init__(self, t, caller):
        self.type, self.Type, self.Date, self.Caller, self.Called = t, str(t), "26.11.26 10:00", caller, None
        self.Name, self.Duration, self.Device = "Mum", "0:05", "Phone"


class FakeCall:
    def __init__(self, fc):
        self.fc = fc

    def get_calls(self, calltype=0, update=True, num=None, days=None):
        return [FakeCallObj(1, "0301234")] * min(num or 3, 3)


@pytest.fixture
def fake_lib(monkeypatch):
    root = types.ModuleType("fritzconnection")
    root.FritzConnection = FakeFC
    lib = types.ModuleType("fritzconnection.lib")
    mods = {"fritzstatus": {"FritzStatus": FakeStatus}, "fritzhosts": {"FritzHosts": FakeHosts},
            "fritzwlan": {"FritzWLAN": FakeWLAN, "FritzGuestWLAN": FakeGuest}, "fritzcall": {"FritzCall": FakeCall}}
    monkeypatch.setitem(sys.modules, "fritzconnection", root)
    monkeypatch.setitem(sys.modules, "fritzconnection.lib", lib)
    for name, attrs in mods.items():
        m = types.ModuleType(f"fritzconnection.lib.{name}")
        for k, v in attrs.items():
            setattr(m, k, v)
        monkeypatch.setitem(sys.modules, f"fritzconnection.lib.{name}", m)
    FakeFC.instances, FakeFC.raise_on_call, FakeGuest.switched = [], None, []
    FakeFC.hosts_actions = ["GetGenericHostEntry", "X_AVM-DE_WakeOnLANByMACAddress"]
    return FakeFC


@pytest.fixture
def secrets(monkeypatch):
    store: dict[str, dict] = {}
    import rce.secrets as sec
    monkeypatch.setattr(sec, "get_secret", lambda key: store.get(key))
    monkeypatch.setattr(sec, "set_secret", lambda key, data: store.__setitem__(key, data))
    return store


@pytest.fixture
def logged_in(secrets):
    secrets["fritz"] = {"username": "rce", "password": "pw", "address": "192.168.178.1"}
    return secrets


@pytest.fixture
def router(make_device):
    return make_device(id="fritz-box", ip="192.168.178.1", mac="04:b4:fe:00:00:50", name="fritz.box", device_class="router",
                       adapter="fritz", adapters=["fritz"])


def test_capabilities_and_confirm_flags(router, inventory):
    caps = {a.name: a for a in Adapter(router, inventory).capabilities()}
    assert {"status", "hosts", "wol", "guest_wifi", "wifi_status", "calls", "reconnect", "reboot"} == set(caps)
    assert caps["reconnect"].confirm and caps["reboot"].confirm
    assert not caps["hosts"].confirm and not caps["guest_wifi"].confirm
    assert Adapter.needs_login and Adapter.login_key == "fritz" and Adapter.import_check == "fritzconnection"


def test_not_logged_in(router, inventory, secrets, fake_lib):
    res = asyncio.run(Adapter(router, inventory).do("hosts", []))
    assert not res.ok and "rce login fritz" in res.hint
    assert asyncio.run(Adapter(router, inventory).status()).ok is False
    assert fake_lib.instances == []


def test_status(router, inventory, logged_in, fake_lib):
    res = asyncio.run(Adapter(router, inventory).status())
    assert res.ok and res.data["model"] == "FRITZ!Box 7590" and res.data["uptime"] == "1d 1h 1m"
    assert res.data["wan_connected"] and res.data["external_ip"] == "203.0.113.5"
    fc = fake_lib.instances[0]
    assert (fc.address, fc.user, fc.password) == ("192.168.178.1", "rce", "pw")


def test_hosts_normalizes_macs(router, inventory, logged_in, fake_lib):
    res = asyncio.run(Adapter(router, inventory).do("hosts", []))
    assert res.ok and "2 known hosts, 1 active" in res.message
    assert [h["mac"] for h in res.data["hosts"]] == ["aa:bb:cc:dd:ee:ff", "11:22:33:44:55:66"]
    assert res.data["hosts"][0]["active"] is True and res.data["hosts"][1]["active"] is False


def test_wol_uses_router_action_with_mac_or_device_id(router, inventory, logged_in, fake_lib, make_device):
    res = asyncio.run(Adapter(router, inventory).do("wol", ["aa-bb-cc-dd-ee-ff"]))
    assert res.ok and res.data["via"] == "tr064"
    assert fake_lib.instances[-1].calls == [("Hosts1", "X_AVM-DE_WakeOnLANByMACAddress", {"NewMACAddress": "AA:BB:CC:DD:EE:FF"})]
    pc = make_device(id="pc", mac="de:ad:be:ef:00:01")
    inventory.devices[pc.id] = pc
    res = asyncio.run(Adapter(router, inventory).do("wol", ["pc"]))
    assert res.ok and fake_lib.instances[-1].calls[0][2] == {"NewMACAddress": "DE:AD:BE:EF:00:01"}
    res = asyncio.run(Adapter(router, inventory).do("wol", ["nobody"]))
    assert not res.ok
    assert not asyncio.run(Adapter(router, inventory).do("wol", [])).ok


def test_wol_falls_back_to_local_magic_packet(router, inventory, logged_in, fake_lib, monkeypatch):
    fake_lib.hosts_actions = ["GetGenericHostEntry"]
    from rce.adapters import wol
    from rce.adapters.base import Result
    seen = []

    async def fake_do(self, action, args):
        seen.append(self.device.mac)
        return Result(True, "magic packet sent")
    monkeypatch.setattr(wol.Adapter, "do", fake_do)
    res = asyncio.run(Adapter(router, inventory).do("wol", ["AA:BB:CC:DD:EE:01"]))
    assert res.ok and seen == ["aa:bb:cc:dd:ee:01"] and "magic packet" in res.message
    assert fake_lib.instances[-1].calls == []


def test_guest_wifi_on_off(router, inventory, logged_in, fake_lib):
    res = asyncio.run(Adapter(router, inventory).do("guest_wifi", ["on"]))
    assert res.ok and res.data["enabled"] is True and res.data["service_index"] == 3
    res = asyncio.run(Adapter(router, inventory).do("guest_wifi", ["off"]))
    assert res.ok and res.data["enabled"] is False
    assert FakeGuest.switched == ["enable", "disable"]
    assert not asyncio.run(Adapter(router, inventory).do("guest_wifi", ["maybe"])).ok


def test_wifi_status_marks_guest_network(router, inventory, logged_in, fake_lib):
    res = asyncio.run(Adapter(router, inventory).do("wifi_status", []))
    assert res.ok and len(res.data["networks"]) == 3
    assert [n["guest"] for n in res.data["networks"]] == [False, False, True]
    assert res.data["networks"][0]["ssid"] == "net1" and res.data["networks"][1]["clients"] == 2


def test_calls(router, inventory, logged_in, fake_lib):
    res = asyncio.run(Adapter(router, inventory).do("calls", []))
    assert res.ok and len(res.data["calls"]) == 3
    assert res.data["calls"][0]["type"] == "incoming" and res.data["calls"][0]["caller"] == "0301234"


def test_reconnect_and_reboot_call_the_right_actions(router, inventory, logged_in, fake_lib):
    assert asyncio.run(Adapter(router, inventory).do("reconnect", [])).ok
    assert fake_lib.instances[-1].calls == [("WANIPConn1", "ForceTermination", {})]
    assert asyncio.run(Adapter(router, inventory).do("reboot", [])).ok
    assert fake_lib.instances[-1].calls == [("DeviceConfig1", "Reboot", {})]


def test_auth_error_is_a_result(router, inventory, logged_in, fake_lib):
    class FritzAuthorizationError(Exception):
        pass
    fake_lib.raise_on_call = FritzAuthorizationError("401")
    res = asyncio.run(Adapter(router, inventory).do("reconnect", []))
    assert not res.ok and "rejected" in res.message and "rce login fritz" in res.hint


def test_unknown_action(router, inventory):
    res = asyncio.run(Adapter(router, inventory).do("dance", []))
    assert not res.ok and "unknown action" in res.message


def test_login_verifies_and_stores_contract_for_discovery(router, inventory, secrets, fake_lib, monkeypatch):
    import rce.netinfo as netinfo
    monkeypatch.setattr(netinfo, "detect", lambda cidr=None: types.SimpleNamespace(gateway="192.168.178.1"))
    monkeypatch.setattr(Adapter, "prompt_credentials", classmethod(lambda cls, fields, intro="": {
        fields[0][0]: "", "username": "rce", "password": "pw"}))
    assert Adapter.login() is True
    assert secrets["fritz"] == {"username": "rce", "password": "pw", "address": "192.168.178.1"}
    assert fake_lib.instances[0].calls == [("DeviceInfo1", "GetInfo", {})]
    # the discovery source reads the same entry
    monkeypatch.delenv("FRITZ_USERNAME", raising=False)
    monkeypatch.delenv("FRITZ_PASSWORD", raising=False)
    from rce.discovery.fritz_tr064 import _credentials
    assert _credentials() == ("rce", "pw")


def test_login_rejects_bad_password(router, inventory, secrets, fake_lib, monkeypatch):
    class FritzAuthorizationError(Exception):
        pass
    fake_lib.raise_on_call = FritzAuthorizationError("401")
    monkeypatch.setattr(Adapter, "prompt_credentials", classmethod(lambda cls, fields, intro="": {
        fields[0][0]: "10.0.0.1", "username": "rce", "password": "bad"}))
    assert Adapter.login() is False
    assert "fritz" not in secrets
