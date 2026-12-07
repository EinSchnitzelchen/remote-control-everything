"""Wake-on-LAN adapter with the wakeonlan library mocked."""
from __future__ import annotations

import asyncio
import sys
import types

import pytest

from rce.adapters.wol import Adapter


@pytest.fixture
def sent(monkeypatch):
    """Fake `wakeonlan` module whose send_magic_packet has the signature the api_contract declares."""
    packets: list[tuple] = []
    mod = types.ModuleType("wakeonlan")

    def send_magic_packet(*macs, ip_address="255.255.255.255", port=9, interface=None):
        packets.append((macs[0], ip_address, port))
    mod.send_magic_packet = send_magic_packet
    monkeypatch.setitem(sys.modules, "wakeonlan", mod)
    return packets


def make(make_device, inventory, **kw):
    dev = make_device(id="tv", ip="192.168.1.50", adapter="wol", adapters=["wol"], **kw)
    inventory.merge(dev)
    return Adapter(dev, inventory)


def test_capabilities(make_device, inventory):
    caps = make(make_device, inventory).capabilities()
    assert [a.name for a in caps] == ["wake"]
    assert not caps[0].confirm


def test_no_mac_gives_a_hint(make_device, inventory, sent):
    res = asyncio.run(make(make_device, inventory, mac=None).do("wake", []))
    assert not res.ok and res.hint and "MAC" in res.message
    assert sent == []


def test_packet_targets_include_broadcast_subnet_and_unicast(make_device, inventory, sent):
    inventory.meta["network"] = "192.168.1.0/24"
    res = asyncio.run(make(make_device, inventory).do("wake", []))
    assert res.ok and res.data["mac"] == "aa:bb:cc:dd:ee:ff"
    targets = {(ip, port) for _, ip, port in sent}
    assert {("255.255.255.255", 9), ("255.255.255.255", 7)} <= targets
    assert {("192.168.1.255", 9), ("192.168.1.255", 7)} <= targets
    assert {("192.168.1.50", 9), ("192.168.1.50", 7), ("192.168.1.50", 50)} <= targets
    assert all(mac == "aa:bb:cc:dd:ee:ff" for mac, _, _ in sent)
    assert len(sent) == 3 * len(res.data["targets"])          # every target is tried three times
    assert "192.168.1.255:9" in res.data["targets"]


def test_without_known_network_only_limited_broadcast_and_unicast(make_device, inventory, sent):
    asyncio.run(make(make_device, inventory).do("wake", []))
    assert {ip for _, ip, _ in sent} == {"255.255.255.255", "192.168.1.50"}


def test_send_failure_becomes_a_result(make_device, inventory, monkeypatch):
    mod = types.ModuleType("wakeonlan")

    def boom(*a, **kw):
        raise OSError("network unreachable")
    mod.send_magic_packet = boom
    monkeypatch.setitem(sys.modules, "wakeonlan", mod)
    res = asyncio.run(make(make_device, inventory).do("wake", []))
    assert not res.ok and "network unreachable" in res.message


def test_unknown_action(make_device, inventory, sent):
    res = asyncio.run(make(make_device, inventory).do("dance", []))
    assert not res.ok and res.hint
    assert sent == []
