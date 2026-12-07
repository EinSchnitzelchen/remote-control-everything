"""What the devices in the network send on their own.

Two sources, both passive towards the device:

    listen()   the announcements every host in the network receives anyway: broadcasts and
               multicast (mDNS, SSDP, DHCP requests, Tuya / Shelly / SMA beacons ...). No rights
               needed, nothing is sent.
    capture    everything a device sends, recorded by the user's own FRITZ!Box (rce/fritzcap.py)
               and summarised by rce/pcap.py.

A normal computer on a switched network or Wi-Fi does not see other devices' unicast traffic, and
rce does not redirect it (no ARP spoofing): the router that carries the traffic anyway is the one
place where the owner may record it.

Results are kept per device in the inventory (`extra["traffic"]`): metadata only, never payloads.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import socket
import struct
import time
from typing import Any

from . import pcap
from .inventory import Inventory, now_iso

# UDP port -> (protocol name, multicast group to join or None for broadcast)
LISTEN_PORTS: dict[int, tuple[str, str | None]] = {
    67: ("dhcp", None), 137: ("netbios", None), 138: ("netbios", None),
    1900: ("ssdp", "239.255.255.250"), 1982: ("yeelight", "239.255.255.250"),
    3671: ("knx", "224.0.23.12"), 3702: ("ws-discovery", "239.255.255.250"),
    5353: ("mdns", "224.0.0.251"), 5355: ("llmnr", "224.0.0.252"), 5683: ("coiot", "224.0.1.187"),
    6666: ("tuya", None), 6667: ("tuya", None), 7000: ("tuya", None),
    9522: ("sma-speedwire", "239.12.255.254"), 9999: ("kasa", None), 20002: ("kasa", None),
    38899: ("wiz", None), 54321: ("miio", None), 56700: ("lifx", None),
}
MAX_PER_DEVICE = 24

TUYA_UDP_KEY = hashlib.md5(b"yGAdlopoPVldABfn").digest()      # published; identical for every Tuya device


# ---- decoders: payload -> (summary, fields) -----------------------------------------------------------
def _printable(data: bytes, n: int = 60) -> str:
    text = "".join(chr(b) if 32 <= b < 127 else "." for b in data[:n])
    return text if sum(c != "." for c in text) >= len(text) * 0.6 else data[:16].hex()


def _dec_mdns(data: bytes) -> tuple[str, dict[str, Any]] | None:
    dns = pcap.parse_dns(data)
    if not dns:
        return None
    asked = sorted({n for n, _ in dns["questions"] if n})
    offered = sorted({n for n, t, _ in dns["answers"] if t in (12, 33, 16) and n})
    targets = sorted({v for _, t, v in dns["answers"] if t == 12 and v})
    fields: dict[str, Any] = {}
    if asked:
        fields["asks_for"] = asked[:12]
    if offered:
        fields["announces"] = offered[:12]
    if targets:
        fields["instances"] = targets[:12]
    hosts = sorted({n for n, t, _ in dns["answers"] if t in (1, 28) and n})
    if hosts:
        fields["host_names"] = hosts[:6]
    txt = [v for _, t, v in dns["answers"] if t == 16 and v]
    if txt:
        fields["txt"] = txt[0][:200]
    if not fields:
        return None
    if offered:
        return "announces " + ", ".join(offered[:3]), fields
    if asked:
        return "looks for " + ", ".join(asked[:3]), fields
    return "answers to the name " + ", ".join(hosts[:2]), fields


def _dec_ssdp(data: bytes) -> tuple[str, dict[str, Any]] | None:
    text = data.decode("latin-1", "replace")
    first = text.split("\r\n", 1)[0]
    head = {m.group(1).lower(): m.group(2).strip() for m in re.finditer(r"(?m)^([A-Za-z\-\.]+):\s*(.*?)\r?$", text)}
    fields = {k: head[k][:160] for k in ("nt", "st", "server", "location", "usn", "user-agent") if head.get(k)}
    if first.startswith("NOTIFY"):
        return f"announces {head.get('nt', 'a UPnP service')}", fields
    if first.startswith("M-SEARCH"):
        return f"searches for {head.get('st', 'UPnP devices')}", fields
    return None


def _dec_dhcp(data: bytes) -> tuple[str, dict[str, Any]] | None:
    if len(data) < 240 or data[236:240] != b"\x63\x82\x53\x63":
        return None
    fields: dict[str, Any] = {"mac": ":".join(f"{b:02x}" for b in data[28:34])}
    kinds = {1: "discover", 3: "request", 4: "decline", 7: "release", 8: "inform"}
    kind, i = None, 240
    while i + 1 < len(data) and data[i] != 255:
        if data[i] == 0:
            i += 1
            continue
        opt, ln = data[i], data[i + 1]
        val = data[i + 2:i + 2 + ln]
        if opt == 53 and val:
            kind = kinds.get(val[0])
        elif opt == 12:
            fields["hostname"] = val.decode("utf-8", "replace")
        elif opt == 60:
            fields["vendor_class"] = val.decode("utf-8", "replace")
        elif opt == 55:
            fields["asks_options"] = list(val)[:24]
        i += 2 + ln
    if kind is None:
        return None
    who = fields.get("hostname") or fields.get("vendor_class") or fields["mac"]
    return f"joins the network (DHCP {kind}) as '{who}'", fields


def _dec_tuya(data: bytes) -> tuple[str, dict[str, Any]] | None:
    if len(data) < 28 or data[:4] not in (b"\x00\x00\x55\xaa", b"\x00\x00\x66\x99"):
        return None
    fields: dict[str, Any] = {}
    body = data[20:-8]
    info = None
    try:
        info = json.loads(body.decode("utf-8"))
        fields["encrypted"] = False
    except Exception:
        try:
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
            if data[:4] == b"\x00\x00\x55\xaa" and len(body) % 16 == 0:
                dec = Cipher(algorithms.AES(TUYA_UDP_KEY), modes.ECB()).decryptor()
                plain = dec.update(body) + dec.finalize()
                info = json.loads(plain[:-plain[-1]].decode("utf-8"))
            elif data[:4] == b"\x00\x00\x66\x99":          # protocol 3.5: AES-GCM, header is the AAD
                from cryptography.hazmat.primitives.ciphers.aead import AESGCM
                plain = AESGCM(TUYA_UDP_KEY).decrypt(data[18:30], data[30:-4], data[4:18])
                info = json.loads(plain[plain.find(b"{"):].decode("utf-8"))
        except Exception:
            info = None
    if isinstance(info, dict):
        for src, dst in (("gwId", "device_id"), ("productKey", "product_key"), ("version", "protocol"),
                         ("ip", "ip"), ("encrypt", "local_key_needed")):
            if src in info:
                fields[dst] = info[src]
        return f"Tuya beacon, protocol {info.get('version', '?')}", fields
    return "Tuya beacon (not decoded)", fields


def _dec_json(name: str):
    def dec(data: bytes) -> tuple[str, dict[str, Any]] | None:
        try:
            obj = json.loads(data.decode("utf-8"))
        except Exception:
            return None
        if not isinstance(obj, dict):
            return None
        flat = {k: v for k, v in obj.items() if isinstance(v, (str, int, float, bool))}
        return f"{name} message" + (f" ({obj['method']})" if isinstance(obj.get("method"), str) else ""), \
            dict(list(flat.items())[:10])
    return dec


def _dec_sma(data: bytes) -> tuple[str, dict[str, Any]] | None:
    """SMA Energy Meter / Home Manager: OBIS values, sent unencrypted every second."""
    if not data.startswith(b"SMA\x00") or len(data) < 28:
        return None
    fields: dict[str, Any] = {"serial": struct.unpack(">I", data[20:24])[0]}
    i = 28
    while i + 8 <= len(data):
        channel, kind = data[i + 1], data[i + 2]
        if data[i:i + 4] == b"\x90\x00\x00\x00":           # software version
            i += 8
            continue
        if kind == 4 and i + 8 <= len(data):
            value = struct.unpack(">I", data[i + 4:i + 8])[0]
            if channel == 1:
                fields["power_from_grid_w"] = value / 10
            elif channel == 2:
                fields["power_to_grid_w"] = value / 10
            i += 8
        elif kind == 8 and i + 12 <= len(data):
            value = struct.unpack(">Q", data[i + 4:i + 12])[0]
            if channel == 1:
                fields["energy_from_grid_kwh"] = round(value / 3600000, 2)
            elif channel == 2:
                fields["energy_to_grid_kwh"] = round(value / 3600000, 2)
            i += 12
        else:
            break
    return "SMA energy meter reading", fields


def _dec_coiot(data: bytes) -> tuple[str, dict[str, Any]] | None:
    i = data.find(b"{")
    if i < 0:
        return None
    try:
        obj = json.loads(data[i:].decode("utf-8", "replace"))
    except Exception:
        return "Shelly CoIoT status", {}
    values = obj.get("G") if isinstance(obj, dict) else None
    return "Shelly CoIoT status", {"values": len(values)} if isinstance(values, list) else {}


def _dec_netbios(data: bytes) -> tuple[str, dict[str, Any]] | None:
    m = re.search(rb"\x20([A-P]{32})\x00", data)
    if not m:
        return None
    raw = m.group(1)
    name = "".join(chr(((raw[i] - 65) << 4) | (raw[i + 1] - 65)) for i in range(0, 30, 2)).strip()
    return f"NetBIOS name '{name}'", {"name": name}


def _dec_llmnr(data: bytes) -> tuple[str, dict[str, Any]] | None:
    dns = pcap.parse_dns(data)
    names = sorted({n for n, _ in (dns or {}).get("questions", []) if n})
    return (f"looks for the host '{names[0]}'", {"asks_for": names}) if names else None


DECODERS = {
    "mdns": _dec_mdns, "ssdp": _dec_ssdp, "yeelight": _dec_ssdp, "dhcp": _dec_dhcp, "tuya": _dec_tuya,
    "wiz": _dec_json("WiZ"), "kasa": _dec_json("Kasa"), "sma-speedwire": _dec_sma, "coiot": _dec_coiot,
    "netbios": _dec_netbios, "llmnr": _dec_llmnr,
}


def decode(proto: str, data: bytes) -> tuple[str, dict[str, Any]]:
    fn = DECODERS.get(proto)
    if fn:
        try:
            res = fn(data)
            if res:
                return res
        except Exception:
            pass
    return f"{proto} datagram, {len(data)} bytes ({_printable(data)})", {}


# ---- listening ------------------------------------------------------------------------------------------
def _socket(port: int, group: str | None, local_ip: str) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except OSError:
            pass
    sock.bind(("", port))
    if group:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                        socket.inet_aton(group) + socket.inet_aton(local_ip))
    sock.setblocking(False)
    return sock


async def listen(seconds: float = 20.0, local_ip: str | None = None,
                 ports: dict[int, tuple[str, str | None]] | None = None) -> dict[str, Any]:
    """Collect announcements for `seconds`. Returns {heard: {ip: [observation]}, ports, deaf}."""
    if local_ip is None:
        from . import netinfo
        local_ip = netinfo.detect().local_ip
    ports = LISTEN_PORTS if ports is None else ports
    loop = asyncio.get_running_loop()
    heard: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    opened: list[int] = []
    deaf: list[dict[str, Any]] = []
    transports = []

    class Proto(asyncio.DatagramProtocol):
        def __init__(self, port: int, name: str):
            self.port, self.name = port, name

        def datagram_received(self, data: bytes, addr) -> None:
            src = addr[0]
            if src == local_ip:
                return
            summary, fields = decode(self.name, data)
            per = heard.setdefault(src, {})
            entry = per.get((self.name, summary))
            if entry is None:
                if len(per) >= MAX_PER_DEVICE:
                    return
                entry = per[(self.name, summary)] = {"proto": self.name, "port": self.port, "summary": summary,
                                                     "fields": fields, "count": 0, "bytes": 0}
            entry["count"] += 1
            entry["bytes"] += len(data)

    for port, (name, group) in ports.items():
        try:
            sock = _socket(port, group, local_ip)
            transport, _ = await loop.create_datagram_endpoint(lambda p=port, n=name: Proto(p, n), sock=sock)
            transports.append(transport)
            opened.append(port)
        except OSError as exc:
            deaf.append({"port": port, "proto": name, "why": exc.strerror or type(exc).__name__})
    try:
        await asyncio.sleep(seconds)
    finally:
        for transport in transports:
            transport.close()
    return {"heard": {ip: sorted(per.values(), key=lambda e: -e["count"]) for ip, per in heard.items()},
            "ports": opened, "deaf": deaf, "seconds": seconds, "local_ip": local_ip}


def reading(entries: list[dict[str, Any]]) -> list[str]:
    """Plain sentences about what the announcements of one device mean for reaching it."""
    out: list[str] = []
    protos = {e["proto"] for e in entries}
    for e in entries:
        f = e.get("fields") or {}
        if e["proto"] == "tuya":
            out.append("Tuya device: it speaks a local protocol on TCP 6668, but every command needs the device's "
                       "local key, which only the Tuya account hands out"
                       + (f" (device id {f['device_id']})." if f.get("device_id") else "."))
            break
    if "sma-speedwire" in protos:
        out.append("SMA meter: it broadcasts its readings unencrypted; they can be shown without any login.")
    if "coiot" in protos:
        out.append("Shelly (first generation): it broadcasts its state; the HTTP API on port 80 controls it.")
    for e in entries:
        if e["proto"] == "ssdp" and (e.get("fields") or {}).get("location"):
            out.append(f"Offers a UPnP description at {e['fields']['location']} (rce probe ... upnp).")
            break
    if "mdns" in protos:
        kinds = sorted({a for e in entries if e["proto"] == "mdns" for a in (e["fields"].get("announces") or [])})
        if kinds:
            out.append("Announces over mDNS: " + ", ".join(kinds[:5]) + ".")
    for e in entries:
        if e["proto"] == "dhcp":
            f = e["fields"]
            out.append("Introduced itself to the router as "
                       + ", ".join(f"{k} '{f[k]}'" for k in ("hostname", "vendor_class") if f.get(k)) + "."
                       if f.get("hostname") or f.get("vendor_class") else "Asked the router for an address.")
            break
    return out


def store(result: dict[str, Any], inv: Inventory) -> dict[str, Any]:
    """Attach what was heard to the devices of the inventory. Returns {device_id: entries}."""
    by_device: dict[str, Any] = {}
    unknown: dict[str, Any] = {}
    for ip, entries in result.get("heard", {}).items():
        dev = inv.by_ip(ip)
        if dev is None:
            unknown[ip] = entries
            continue
        traffic = dev.extra.setdefault("traffic", {})
        traffic["heard"] = entries[:MAX_PER_DEVICE]
        traffic["heard_at"] = now_iso()
        traffic["heard_reading"] = reading(entries)
        by_device[dev.id] = entries
    inv.meta["last_listen"] = now_iso()
    inv.save()
    return {"devices": by_device, "unknown": unknown}


def listen_and_store(seconds: float = 20.0, inv: Inventory | None = None) -> dict[str, Any]:
    inv = inv or Inventory()
    t0 = time.monotonic()
    result = asyncio.run(listen(seconds))
    stored = store(result, inv)
    silent = [d.id for d in inv.devices.values() if d.alive and d.id not in stored["devices"]]
    return {"ok": True, "seconds": round(time.monotonic() - t0, 1), "listened_on": result["ports"],
            "not_listening": result["deaf"], "devices": stored["devices"], "unknown_senders": stored["unknown"],
            "silent": silent,
            "message": f"{len(stored['devices'])} device(s) announced something in {int(seconds)} s; "
                       f"{len(silent)} stayed silent",
            "hint": "A silent device talks only to its vendor or only when used."
                    + (" `rce capture <device>` records everything it sends through the FRITZ!Box (needs its login)."
                       if any("fritz" in d.adapters for d in inv.devices.values()) else
                       " Listening longer (--seconds 120) or while the device is in use shows more.")}


def stored(dev) -> dict[str, Any]:
    return dict(dev.extra.get("traffic") or {})
