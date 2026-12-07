"""Finding and naming devices in a network that is not the developer's.

From the first field test: devices that do not answer a ping were dropped, devices behind a router
other than a FRITZ!Box had no names, and makers outside a short list stayed "unknown"."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import struct
from pathlib import Path

import pytest

from rce import identify
from rce.discovery import arp_table, names, quiet
from rce.models import Host


def _free_port(kind=socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---- quiet hosts ----------------------------------------------------------------------------------
def test_a_refusal_is_an_answer_and_silence_is_not(monkeypatch):
    closed = _free_port()                                   # nothing listens: the connect is refused at once
    monkeypatch.setattr(quiet, "KNOCK_PORTS", (closed,))
    assert asyncio.run(quiet.answers_tcp("127.0.0.1", 4)) is True
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        monkeypatch.setattr(quiet, "KNOCK_PORTS", (listener.getsockname()[1],))
        assert asyncio.run(quiet.answers_tcp("127.0.0.1", 4)) is True

    async def never(ip, port, timeout):
        return False
    monkeypatch.setattr(quiet, "_knock", never)
    assert asyncio.run(quiet.answers_tcp("127.0.0.1", 0.2)) is False


def _hosts(*specs) -> dict[str, Host]:
    return {ip: Host(ip=ip, mac=mac, alive=alive) for ip, mac, alive in specs}


def test_quiet_run_marks_hosts_that_answer_arp_or_tcp(monkeypatch):
    hosts = _hosts(("10.0.0.2", "aa:00:00:00:00:02", True),      # answered the ping: untouched
                   ("10.0.0.3", "aa:00:00:00:00:03", False),     # fresh neighbour entry
                   ("10.0.0.4", "aa:00:00:00:00:04", False),     # stale entry, answers TCP
                   ("10.0.0.5", "aa:00:00:00:00:05", False),     # stale entry, silent
                   ("10.0.0.6", "aa:00:00:00:00:06", False),     # the OS says: gone
                   ("10.0.0.7", None, False))                    # never seen on the wire
    monkeypatch.setattr(arp_table, "apply", lambda hosts, network: None)
    monkeypatch.setattr(arp_table, "states", lambda: {"10.0.0.3": "reachable", "10.0.0.4": "stale",
                                                      "10.0.0.5": "stale", "10.0.0.6": "unreachable"})
    asked = []

    async def fake_tcp(ip, timeout=2.3):
        asked.append(ip)
        return ip == "10.0.0.4"
    monkeypatch.setattr(quiet, "answers_tcp", fake_tcp)
    found = asyncio.run(quiet.run(hosts, ipaddress.ip_network("10.0.0.0/24")))
    assert found == 2 and sorted(asked) == ["10.0.0.4", "10.0.0.5"]          # no knock where the OS already knows
    assert [ip for ip, h in hosts.items() if h.alive] == ["10.0.0.2", "10.0.0.3", "10.0.0.4"]
    assert hosts["10.0.0.3"].first("alive") == "answers ARP, not ping"
    assert hosts["10.0.0.4"].first("alive") == "answers TCP, not ping"


def test_quiet_run_looks_again_while_the_os_is_still_checking(monkeypatch):
    hosts = _hosts(("10.0.0.3", "aa:00:00:00:00:03", False))
    replies = iter([{"10.0.0.3": "probe"}, {"10.0.0.3": "reachable"}])
    monkeypatch.setattr(arp_table, "apply", lambda hosts, network: None)
    monkeypatch.setattr(arp_table, "states", lambda: next(replies))

    async def no_tcp(ip, timeout=2.3):
        return False
    monkeypatch.setattr(quiet, "answers_tcp", no_tcp)

    async def no_wait(seconds):
        return None
    monkeypatch.setattr(quiet.asyncio, "sleep", no_wait)
    assert asyncio.run(quiet.run(hosts, ipaddress.ip_network("10.0.0.0/24"))) == 1 and hosts["10.0.0.3"].alive


def test_still_there_keeps_known_devices_online_unless_the_os_says_gone(monkeypatch):
    async def tcp(ip, timeout=0.7):
        return ip == "10.0.0.2"
    monkeypatch.setattr(quiet, "answers_tcp", tcp)
    monkeypatch.setattr(arp_table, "states", lambda: {"10.0.0.3": "stale", "10.0.0.4": "unreachable", "10.0.0.5": "probe"})
    there = asyncio.run(quiet.still_there(["10.0.0.2", "10.0.0.3", "10.0.0.4", "10.0.0.5", "10.0.0.6"]))
    assert there == {"10.0.0.2", "10.0.0.3", "10.0.0.5"}
    assert asyncio.run(quiet.still_there([])) == set()


def test_neighbour_states_are_read_on_windows_and_linux(monkeypatch):
    class Done:
        def __init__(self, stdout):
            self.stdout = stdout
    outputs = {"Windows": "192.168.1.5 Reachable\n192.168.1.6 Stale\n192.168.1.7 Unreachable\n224.0.0.22 Permanent\nnonsense\n",
               "Linux": "192.168.1.5 dev wlan0 lladdr aa:bb:cc:dd:ee:01 REACHABLE\n192.168.1.6 dev wlan0 lladdr aa:bb:cc:dd:ee:02 STALE\n"
                        "192.168.1.7 dev wlan0  FAILED\n"}
    for system, text in outputs.items():
        monkeypatch.setattr(arp_table.platform, "system", lambda s=system: s)
        monkeypatch.setattr(arp_table.subprocess, "run", lambda cmd, **kw: Done(text))
        states = arp_table.states()
        assert states["192.168.1.5"] == "reachable" and states["192.168.1.6"] == "stale"
        assert states["192.168.1.7"] == "unreachable"
    monkeypatch.setattr(arp_table.platform, "system", lambda: "Darwin")
    assert arp_table.states() == {}                         # macOS does not tell; TCP decides there


def test_the_page_refresh_does_not_show_ping_silent_devices_as_offline(inventory, make_device, monkeypatch):
    from rce import api
    from rce.discovery import ping_sweep
    inventory.merge(make_device(id="tv", ip="10.0.0.2", mac="aa:00:00:00:00:02"))
    inventory.merge(make_device(id="phone", ip="10.0.0.3", mac="aa:00:00:00:00:03"))
    inventory.merge(make_device(id="gone", ip="10.0.0.4", mac="aa:00:00:00:00:04"))

    async def ping(ip, sem, timeout_ms):
        return ip == "10.0.0.2"

    async def there(ips):
        assert sorted(ips) == ["10.0.0.3", "10.0.0.4"]      # only the ones the ping did not reach
        return {"10.0.0.3"}
    monkeypatch.setattr(ping_sweep, "_ping", ping)
    monkeypatch.setattr(quiet, "still_there", there)
    api.refresh_alive(inventory, list(inventory.devices.values()))
    assert {d.id: d.alive for d in inventory.devices.values()} == {"tv": True, "phone": True, "gone": False}


# ---- names ----------------------------------------------------------------------------------------
def _ptr_reply(question: bytes, name: str) -> bytes:
    labels = b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\x00"
    return question[:2] + struct.pack(">HHHHH", 0x8180, 1, 1, 0, 0) + question[12:] + b"\xc0\x0c" \
        + struct.pack(">HHIH", 12, 1, 60, len(labels)) + labels


def _nbstat_reply(*entries: tuple[str, int, int]) -> bytes:
    body = b"".join(name.ljust(15).encode() + bytes([suffix]) + struct.pack(">H", flags) for name, suffix, flags in entries)
    return b"\x00\x00\x84\x00" + bytes(8) + names.NBSTAT[12:46] + struct.pack(">HHIH", 0x21, 1, 0, len(body) + 1) \
        + bytes([len(entries)]) + body


def test_ptr_question_and_answer_round_trip():
    q = names.ptr_question("192.168.1.57", 7)
    assert b"\x0257\x011\x03168\x03192\x07in-addr\x04arpa\x00" in q
    assert names.ptr_answer(_ptr_reply(q, "Galaxy-S23.speedport.ip")) == (7, "Galaxy-S23.speedport.ip")
    refused = q[:2] + struct.pack(">HHHHH", 0x8183, 1, 0, 0, 0) + q[12:]          # NXDOMAIN
    assert names.ptr_answer(refused) is None and names.ptr_answer(b"short") is None
    assert names.ptr_answer(q) is None                                             # a question is not an answer


def test_netbios_name_is_the_unique_workstation_name():
    reply = _nbstat_reply(("WORKGROUP", 0x00, 0x8400), ("DESKTOP-7F3K", 0x00, 0x0400), ("DESKTOP-7F3K", 0x20, 0x0400))
    assert names.netbios_name(reply) == "DESKTOP-7F3K"
    assert names.netbios_name(_nbstat_reply(("WORKGROUP", 0x00, 0x8400))) is None  # only a group name
    assert names.netbios_name(b"\x00" * 20) is None


@pytest.mark.parametrize("name,ok", [("Galaxy-S23.fritz.box", True), ("LAPTOP-7F3K", True), ("192-168-1-57.local", False),
                                     ("localhost", False), ("unknown.lan", False), ("57", False), ("x" * 60, False)])
def test_only_names_that_say_something_are_kept(name, ok):
    assert names.usable(name, "192.168.1.57") is ok


def test_names_run_asks_router_and_hosts(monkeypatch):
    """A stand-in on 127.0.0.1 plays the router's DNS and a PC's NetBIOS."""
    dns_port, nb_port = _free_port(socket.SOCK_DGRAM), _free_port(socket.SOCK_DGRAM)
    seen = {"dns": 0, "nb": 0}

    class Dns(asyncio.DatagramProtocol):
        def connection_made(self, transport):
            self.transport = transport

        def datagram_received(self, data, addr):
            seen["dns"] += 1
            if b"\x011\x010\x010\x03127" in data:                                 # 127.0.0.1 only
                self.transport.sendto(_ptr_reply(data, "Kitchen-Radio.lan"), addr)

    class NetBios(asyncio.DatagramProtocol):
        def connection_made(self, transport):
            self.transport = transport

        def datagram_received(self, data, addr):
            seen["nb"] += 1
            self.transport.sendto(_nbstat_reply(("OFFICE-PC", 0x00, 0x0400)), addr)

    hosts = {"127.0.0.1": Host(ip="127.0.0.1", mac="aa:00:00:00:00:01"), "127.0.0.9": Host(ip="127.0.0.9")}

    async def run():
        loop = asyncio.get_running_loop()
        d, _ = await loop.create_datagram_endpoint(Dns, local_addr=("127.0.0.1", dns_port))
        n, _ = await loop.create_datagram_endpoint(NetBios, local_addr=("127.0.0.1", nb_port))
        try:
            return await names.run(hosts, "127.0.0.1", budget=0.5, dns_port=dns_port, netbios_port=nb_port)
        finally:
            d.close()
            n.close()
    counts = asyncio.run(run())
    assert counts == {"dns": 1, "netbios": 1} and seen == {"dns": 1, "nb": 1}      # the host without MAC is not asked
    host = hosts["127.0.0.1"]
    assert host.hostnames == ["Kitchen-Radio.lan", "OFFICE-PC"] or host.hostnames == ["OFFICE-PC", "Kitchen-Radio.lan"]
    assert host.alive is True                                                      # NetBIOS answered directly
    assert asyncio.run(names.run({}, "127.0.0.1")) == {"dns": 0, "netbios": 0}


def test_a_name_from_the_router_identifies_the_device():
    host = Host(ip="192.168.1.57", mac="aa:bb:cc:00:00:01", alive=True, hostnames=["Galaxy-S23.speedport.ip"])
    assert identify.identify(host).device_class == "phone_android"
    host = Host(ip="192.168.1.58", mac="aa:bb:cc:00:00:02", alive=True, hostnames=["DESKTOP-7F3K"])
    assert identify.identify(host).device_class == "windows_pc"


# ---- makers ---------------------------------------------------------------------------------------
def _by_vendor(vendor: str):
    host = Host(ip="10.0.0.5", mac="aa:bb:cc:00:00:01", alive=True)
    host.vendor = vendor
    return identify.identify(host)


@pytest.mark.parametrize("vendor,expected", [
    ("Nintendo Co.,Ltd", "game_console"), ("Miele & Cie. KG", "appliance"), ("Bose Corporation", "speaker"),
    ("SMA Solar Technology AG", "energy"), ("Hangzhou Hikvision Digital Technology", "camera"),
    ("tado GmbH", "climate"), ("Viessmann Elektronik GmbH", "climate"), ("Arcadyan Corporation", "router"),
    ("Ubiquiti Inc", "access_point"), ("IKEA of Sweden AB", "smart_home"), ("Loewe Technology GmbH", "smart_tv"),
    ("Ring LLC", "ring"), ("Seiko Epson", "printer"), ("OnePlus Technology (Shenzhen)", "phone_android"),
])
def test_makers_get_a_class_of_their_own(vendor, expected):
    ident = _by_vendor(vendor)
    assert ident.device_class == expected and ident.confidence < 0.7
    assert ident.note or ident.adapters, "a class without adapters must say what the user can do"


@pytest.mark.parametrize("vendor", ["Murata Manufacturing Co., Ltd.", "Intelbras", "Texas Instruments",
                                    "Hon Hai Precision Ind. Co.,Ltd.", "Wistron Neweb Corporation", "Shenzhen Manufacturing Ltd"])
def test_a_maker_name_only_matches_whole_words(vendor):
    # "ring" inside "Manufacturing" once made every such device a Ring doorbell
    assert _by_vendor(vendor).device_class == "unknown"


def test_vendor_table_is_sound():
    data = json.loads((Path(identify.__file__).parent / "fingerprints" / "vendors.json").read_text(encoding="utf-8"))
    seen = set()
    for needle, key, conf in data["rules"]:
        assert needle == needle.lower() and needle.strip() == needle and len(needle) >= 4, needle
        assert needle not in seen, f"{needle} listed twice"
        seen.add(needle)
        assert 0.2 <= conf < 0.7, f"{needle}: a MAC vendor is weak evidence"
        assert (key[1:] in identify.GENERIC) if key.startswith("@") else (key in identify.CLASSES), f"{needle}: unknown class {key}"
    assert len(seen) > 150


def test_stronger_evidence_beats_the_maker():
    host = Host(ip="10.0.0.5", mac="aa:bb:cc:00:00:01", alive=True)
    host.vendor = "Bose Corporation"
    host.add("mdns", "service_type", "_googlecast._tcp.local.", instance="soundbar", port=8009, props={})
    assert identify.identify(host).device_class == "cast"


# ---- nothing here assumes the developer's router ----------------------------------------------------
def test_capture_is_only_offered_where_a_router_can_record(inventory, make_device, fake_keyring):
    from rce import api, traffic
    dev = inventory.merge(make_device(id="plug", ip="10.0.0.9"))
    inventory.save()
    assert api.has_capture_router(inventory) is False and api.insight(dev)["capture_router"] is False
    hint = traffic.listen_and_store.__doc__ or ""
    stored = traffic.store({"heard": {}}, inventory)
    assert stored == {"devices": {}, "unknown": {}} and "FRITZ" not in hint
    inventory.merge(make_device(id="box", ip="10.0.0.1", mac="aa:aa:aa:aa:aa:99", device_class="router", adapters=["fritz"]))
    inventory.save()
    assert api.has_capture_router(inventory) is True and api.insight(dev)["capture_router"] is True
