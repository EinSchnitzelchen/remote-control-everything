"""Reading a device's traffic: the capture summary (rce/pcap.py), the passive listener and its
decoders (rce/traffic.py). Everything is built in memory or sent over 127.0.0.1."""
from __future__ import annotations

import asyncio
import io
import json
import socket
import struct

import pytest

from rce import pcap, traffic

DEV_IP, DEV_MAC = "192.168.1.50", "aa:bb:cc:dd:ee:ff"
ROUTER_MAC = "02:00:00:00:00:01"


# ---- frame builders ---------------------------------------------------------------------------------
def _mac(text: str) -> bytes:
    return bytes(int(p, 16) for p in text.split(":"))


def eth(src_mac: str, dst_mac: str, ip_packet: bytes) -> bytes:
    return _mac(dst_mac) + _mac(src_mac) + b"\x08\x00" + ip_packet


def ipv4(src: str, dst: str, proto: int, payload: bytes) -> bytes:
    head = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(payload), 1, 0, 64, proto, 0,
                       socket.inet_aton(src), socket.inet_aton(dst))
    return head + payload


def udp(sport: int, dport: int, payload: bytes) -> bytes:
    return struct.pack(">HHHH", sport, dport, 8 + len(payload), 0) + payload


def tcp(sport: int, dport: int, payload: bytes = b"", flags: int = 0x18) -> bytes:
    return struct.pack(">HHIIBBHHH", sport, dport, 1, 1, 5 << 4, flags, 65535, 0, 0) + payload


def out(proto: int, dst: str, segment: bytes) -> bytes:
    return eth(DEV_MAC, ROUTER_MAC, ipv4(DEV_IP, dst, proto, segment))


def incoming(proto: int, src: str, segment: bytes) -> bytes:
    return eth(ROUTER_MAC, DEV_MAC, ipv4(src, DEV_IP, proto, segment))


def qname(name: str) -> bytes:
    return b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\x00"


def dns_query(name: str) -> bytes:
    return struct.pack(">HHHHHH", 7, 0x0100, 1, 0, 0, 0) + qname(name) + struct.pack(">HH", 1, 1)


def dns_answer(name: str, address: str) -> bytes:
    return (struct.pack(">HHHHHH", 7, 0x8180, 1, 1, 0, 0) + qname(name) + struct.pack(">HH", 1, 1)
            + b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 60, 4) + socket.inet_aton(address))


def client_hello(server_name: str) -> bytes:
    name = server_name.encode()
    sni = struct.pack(">HBH", len(name) + 3, 0, len(name)) + name
    extensions = struct.pack(">HH", 0x000a, 2) + b"\x00\x00" + struct.pack(">HH", 0, len(sni)) + sni
    body = b"\x03\x03" + bytes(32) + b"\x00" + struct.pack(">H", 2) + b"\x13\x01" + b"\x01\x00" \
        + struct.pack(">H", len(extensions)) + extensions
    handshake = b"\x01" + struct.pack(">I", len(body))[1:] + body
    return b"\x16\x03\x01" + struct.pack(">H", len(handshake)) + handshake


def pcap_file(frames: list[bytes], order: str = "<", linktype: int = 1) -> bytes:
    magic = b"\xd4\xc3\xb2\xa1" if order == "<" else b"\xa1\xb2\xc3\xd4"
    data = magic + struct.pack(order + "HHiIII", 2, 4, 0, 0, 65535, linktype)
    for i, frame in enumerate(frames):
        data += struct.pack(order + "IIII", 1000 + i, 0, len(frame), len(frame)) + frame
    return data


# ---- capture summary --------------------------------------------------------------------------------
def test_summary_names_the_hosts_a_device_talks_to():
    frames = [
        out(17, "192.168.1.1", udp(40000, 53, dns_query("a1.tuyaeu.com"))),
        incoming(17, "192.168.1.1", udp(53, 40000, dns_answer("a1.tuyaeu.com", "18.156.0.9"))),
        out(6, "18.156.0.9", tcp(40001, 443, client_hello("a1.tuyaeu.com"))),
        out(6, "18.156.0.9", tcp(40001, 443, b"\x17\x03\x03" + bytes(60))),
        out(6, "52.1.2.3", tcp(40002, 8886, bytes(40))),               # no name, no hello seen
    ]
    res = pcap.summarize(io.BytesIO(pcap_file(frames)), ip=DEV_IP, mac=DEV_MAC)
    assert res["lookups"] == ["a1.tuyaeu.com"]
    first = res["remote"][0]
    assert first["name"] == "a1.tuyaeu.com" and first["port"] == 443 and first["encrypted"] is True
    assert {p["address"] for p in res["remote"]} == {"18.156.0.9", "52.1.2.3"}
    assert res["plain"] == [] and res["listening"] == []
    assert any("encrypted to its vendor" in line for line in res["reading"])


def test_summary_reports_readable_requests_without_their_query_string():
    request = b"GET /status?token=SECRET HTTP/1.1\r\nHost: device.example.com\r\nUser-Agent: esp-idf\r\n\r\n"
    frames = [out(6, "93.184.216.34", tcp(40003, 80, request))]
    res = pcap.summarize(io.BytesIO(pcap_file(frames)), ip=DEV_IP)
    assert res["plain"] == [{"proto": "http", "to": "device.example.com", "port": 80, "what": "GET /status",
                             "agent": "esp-idf"}]
    assert "SECRET" not in json.dumps(res)
    assert res["remote"][0]["encrypted"] is False
    assert any("readable http" in line for line in res["reading"])


def test_summary_sees_ports_others_connect_to_and_plain_mqtt():
    connect = b"\x10\x12\x00\x04MQTT\x04\x02\x00\x3c\x00\x06sensor"
    frames = [
        incoming(6, "192.168.1.20", tcp(51000, 6668, flags=0x02)),      # a SYN towards the device
        incoming(6, "192.168.1.20", tcp(51000, 6668, flags=0x10)),      # the ACK is not a second one
        out(6, "192.168.1.30", tcp(40004, 1883, connect)),
    ]
    res = pcap.summarize(io.BytesIO(pcap_file(frames)), mac=DEV_MAC)
    assert res["listening"] == [{"proto": "tcp", "port": 6668}]
    assert res["plain"][0]["proto"] == "mqtt" and "sensor" in res["plain"][0]["what"]
    assert res["local"][0]["address"] == "192.168.1.30"
    assert any("6668" in line for line in res["reading"])


def test_other_devices_packets_are_ignored_and_silence_is_said():
    frames = [eth("11:22:33:44:55:66", ROUTER_MAC, ipv4("192.168.1.77", "8.8.8.8", 17, udp(1, 53, dns_query("x.org"))))]
    res = pcap.summarize(io.BytesIO(pcap_file(frames)), ip=DEV_IP, mac=DEV_MAC)
    assert res["packets"] == 0 and "sent nothing" in res["reading"][0]


@pytest.mark.parametrize("order", ["<", ">"])
def test_read_pcap_both_byte_orders_and_a_cut_off_stream(order):
    data = pcap_file([out(17, "1.1.1.1", udp(1, 53, dns_query("example.org")))] * 3, order)
    assert len(list(pcap.read_pcap(io.BytesIO(data)))) == 3
    assert len(list(pcap.read_pcap(io.BytesIO(data[:-10])))) == 2       # the last record is incomplete
    assert len(list(pcap.read_pcap(io.BytesIO(data), limit=1))) == 1


def test_read_pcap_refuses_other_files():
    with pytest.raises(pcap.NotPcap):
        list(pcap.read_pcap(io.BytesIO(b"<html>login required</html>" + bytes(40))))
    with pytest.raises(pcap.NotPcap):
        list(pcap.read_pcap(io.BytesIO(b"")))


def test_parsers_survive_garbage():
    assert pcap.tls_sni(b"\x16\x03\x01" + bytes(50)) is None
    assert pcap.tls_sni(bytes(100)) is None
    assert pcap.parse_dns(b"\x00" * 5) is None
    assert pcap.http_request(b"\x00\x01\x02") is None
    assert pcap.mqtt_connect(b"\x10\x05abc") is None
    assert pcap.parse_frame(1, b"\x00" * 9) is None
    assert pcap.parse_frame(1, eth(DEV_MAC, ROUTER_MAC, b"\x45" + bytes(5))) is None
    assert pcap.parse_frame(999, bytes(60)) is None


def test_ipv6_and_vlan_frames_are_read():
    v6 = bytes([0x60, 0, 0, 0]) + struct.pack(">HBB", 8 + 4, 17, 64) + bytes(15) + b"\x01" + bytes(15) + b"\x02" \
        + udp(5353, 5353, b"abcd")
    frame = _mac(ROUTER_MAC) + _mac(DEV_MAC) + b"\x81\x00\x00\x05\x86\xdd" + v6
    pkt = pcap.parse_frame(1, frame)
    assert pkt["src"] == "::1" and pkt["dst"] == "::2" and pkt["dport"] == 5353 and pkt["src_mac"] == DEV_MAC


# ---- decoders of the passive listener ---------------------------------------------------------------
def _tuya_frame(body: bytes) -> bytes:
    return b"\x00\x00\x55\xaa" + struct.pack(">III", 0, 0x13, len(body) + 12) + bytes(4) + body + bytes(4) + b"\x00\x00\xaa\x55"


def test_tuya_beacon_plain_and_encrypted():
    info = {"ip": "192.168.1.45", "gwId": "bf00aa", "productKey": "keyabc", "version": "3.3", "encrypt": True}
    summary, fields = traffic.decode("tuya", _tuya_frame(json.dumps(info).encode()))
    assert summary == "Tuya beacon, protocol 3.3" and fields["device_id"] == "bf00aa" and fields["encrypted"] is False

    # the encrypted form is only decoded where an adapter extra brought `cryptography` along
    pytest.importorskip("cryptography", reason="needs cryptography (an adapter extra)")
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    raw = json.dumps(info).encode()
    pad = 16 - len(raw) % 16
    enc = Cipher(algorithms.AES(traffic.TUYA_UDP_KEY), modes.ECB()).encryptor()
    body = enc.update(raw + bytes([pad]) * pad) + enc.finalize()
    summary, fields = traffic.decode("tuya", _tuya_frame(body))
    assert fields["device_id"] == "bf00aa" and fields["local_key_needed"] is True
    assert "local key" in traffic.reading([{"proto": "tuya", "fields": fields}])[0]


def test_dhcp_request_tells_how_a_device_introduces_itself():
    packet = bytes([1, 1, 6, 0]) + bytes(24) + _mac(DEV_MAC) + bytes(10) + bytes(192) + b"\x63\x82\x53\x63" \
        + b"\x35\x01\x03" + b"\x0c\x07ESP_123" + b"\x3c\x08udhcp 1." + b"\x37\x03\x01\x03\x06" + b"\xff"
    summary, fields = traffic.decode("dhcp", packet)
    assert "ESP_123" in summary and "request" in summary
    assert fields == {"mac": DEV_MAC, "hostname": "ESP_123", "vendor_class": "udhcp 1.", "asks_options": [1, 3, 6]}


def test_ssdp_mdns_netbios_and_unknown_payloads():
    notify = (b"NOTIFY * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nNT: urn:schemas-upnp-org:device:MediaRenderer:1\r\n"
              b"LOCATION: http://192.168.1.50:8080/desc.xml\r\nSERVER: Linux UPnP/1.0 Acme/1\r\n\r\n")
    summary, fields = traffic.decode("ssdp", notify)
    assert summary == "announces urn:schemas-upnp-org:device:MediaRenderer:1"
    assert fields["location"] == "http://192.168.1.50:8080/desc.xml"
    assert "UPnP description" in traffic.reading([{"proto": "ssdp", "fields": fields}])[0]

    answer = struct.pack(">HHHHHH", 0, 0x8400, 0, 1, 0, 0) + qname("_hap._tcp.local") + struct.pack(">HHIH", 12, 1, 120, 0)
    ptr = qname("Lamp._hap._tcp.local")
    answer = answer[:-2] + struct.pack(">H", len(ptr)) + ptr
    summary, fields = traffic.decode("mdns", answer)
    assert summary == "announces _hap._tcp.local" and fields["instances"] == ["Lamp._hap._tcp.local"]

    encoded = "".join(chr(65 + (ord(c) >> 4)) + chr(65 + (ord(c) & 15)) for c in "LIVINGROOM".ljust(16))
    summary, fields = traffic.decode("netbios", bytes(12) + b"\x20" + encoded.encode() + b"\x00\x00\x20\x00\x01")
    assert fields["name"] == "LIVINGROOM"

    summary, fields = traffic.decode("lifx", bytes(range(40)))
    assert summary.startswith("lifx datagram, 40 bytes") and fields == {}
    assert traffic.decode("tuya", b"hello")[0].startswith("tuya datagram")      # a decoder that says no


def test_sma_meter_reading():
    def obis(channel: int, kind: int, value: int) -> bytes:
        return bytes([0, channel, kind, 0]) + (struct.pack(">I", value) if kind == 4 else struct.pack(">Q", value))
    packet = b"SMA\x00" + bytes(16) + struct.pack(">I", 3001234567) + bytes(4) \
        + obis(1, 4, 12345) + obis(1, 8, 36_000_000_000) + obis(2, 4, 0)
    summary, fields = traffic.decode("sma-speedwire", packet)
    assert summary == "SMA energy meter reading"
    assert fields["power_from_grid_w"] == 1234.5 and fields["energy_from_grid_kwh"] == 10000.0
    assert fields["power_to_grid_w"] == 0


# ---- listening and storing --------------------------------------------------------------------------
def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_listen_groups_what_a_sender_says(inventory, make_device):
    port = _free_udp_port()
    beacon = _tuya_frame(json.dumps({"gwId": "bf1", "version": "3.3", "ip": "127.0.0.1"}).encode())

    async def run():
        task = asyncio.ensure_future(traffic.listen(0.6, local_ip="10.255.255.1", ports={port: ("tuya", None)}))
        await asyncio.sleep(0.15)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            for _ in range(3):
                s.sendto(beacon, ("127.0.0.1", port))
        return await task
    result = asyncio.run(run())
    assert result["ports"] == [port] and result["deaf"] == []
    entry = result["heard"]["127.0.0.1"][0]
    assert entry["count"] == 3 and entry["proto"] == "tuya" and entry["fields"]["device_id"] == "bf1"

    inventory.merge(make_device(id="plug", ip="127.0.0.1"))
    stored = traffic.store(result, inventory)
    assert list(stored["devices"]) == ["plug"] and stored["unknown"] == {}
    kept = inventory.devices["plug"].extra["traffic"]
    assert kept["heard"][0]["summary"] == "Tuya beacon, protocol 3.3" and "local key" in kept["heard_reading"][0]


def test_listen_ignores_what_this_computer_sends_itself():
    port = _free_udp_port()

    async def run():
        task = asyncio.ensure_future(traffic.listen(0.4, local_ip="127.0.0.1", ports={port: ("wiz", None)}))
        await asyncio.sleep(0.1)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.sendto(b'{"method":"getPilot"}', ("127.0.0.1", port))
        return await task
    assert asyncio.run(run())["heard"] == {}


def test_listen_reports_ports_it_cannot_open(monkeypatch):
    port = _free_udp_port()

    def refuse(p, group, local_ip):
        raise OSError(13, "permission denied")
    monkeypatch.setattr(traffic, "_socket", refuse)
    result = asyncio.run(traffic.listen(0.05, local_ip="127.0.0.1", ports={port: ("mdns", None)}))
    assert result["ports"] == [] and result["deaf"][0]["port"] == port and result["heard"] == {}


def test_store_keeps_senders_that_are_not_in_the_inventory(inventory):
    res = traffic.store({"heard": {"192.168.1.99": [{"proto": "mdns", "summary": "x", "fields": {}, "count": 1}]}}, inventory)
    assert res["devices"] == {} and "192.168.1.99" in res["unknown"]
