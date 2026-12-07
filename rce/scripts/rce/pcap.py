"""Read a packet capture and say what ONE device talked to: which names it looked up, which hosts
it reached on which ports, and whether that was readable or encrypted.

Only metadata is kept: names, addresses, ports, sizes and the first line of a plain-text request.
Payloads are never stored, and nothing here decrypts anything. No dependency: classic pcap, Ethernet,
IPv4/IPv6, TCP/UDP, DNS, the TLS ClientHello and HTTP request lines are parsed by hand.
"""
from __future__ import annotations

import ipaddress
import struct
from collections import Counter
from typing import Any, BinaryIO, Iterator

# port -> (name, encrypted?)  None = depends on the payload
WELL_KNOWN: dict[int, tuple[str, bool | None]] = {
    53: ("dns", False), 67: ("dhcp", False), 68: ("dhcp", False), 80: ("http", False), 123: ("ntp", False),
    443: ("https", True), 502: ("modbus", False), 554: ("rtsp", False), 853: ("dns-over-tls", True),
    1883: ("mqtt", False), 1900: ("ssdp", False), 3478: ("stun", False), 5222: ("xmpp", None),
    5353: ("mdns", False), 5683: ("coap", False), 5684: ("coaps", True), 6667: ("tuya", None),
    6668: ("tuya", True), 8080: ("http", False), 8443: ("https", True), 8883: ("mqtt-tls", True),
    8886: ("tuya-mqtt", True), 9999: ("kasa", None),
}


class NotPcap(ValueError):
    pass


def read_pcap(stream: BinaryIO, limit: int | None = None) -> Iterator[tuple[float, int, bytes]]:
    """Yield (timestamp, linktype, frame) from a classic pcap stream. Works on a live HTTP stream:
    it only ever asks for the bytes of the next record, and ends quietly when the stream ends."""
    head = _exactly(stream, 24)
    if head is None:
        raise NotPcap("empty capture")
    magic = head[:4]
    if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
        order = "<"
    elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
        order = ">"
    else:
        raise NotPcap("not a pcap file (pcapng and other formats are not supported)")
    nanos = magic in (b"\x4d\x3c\xb2\xa1", b"\xa1\xb2\x3c\x4d")
    linktype = struct.unpack(order + "I", head[20:24])[0] & 0xFFFF
    count = 0
    while limit is None or count < limit:
        rec = _exactly(stream, 16)
        if rec is None:
            return
        sec, frac, caplen, _orig = struct.unpack(order + "IIII", rec)
        if caplen > 262144:                      # a broken record: stop instead of reading garbage
            return
        data = _exactly(stream, caplen)
        if data is None:
            return
        count += 1
        yield sec + frac / (1e9 if nanos else 1e6), linktype, data


def _exactly(stream: BinaryIO, n: int) -> bytes | None:
    buf = b""
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


def _mac(raw: bytes) -> str:
    return ":".join(f"{b:02x}" for b in raw)


def parse_frame(linktype: int, data: bytes) -> dict[str, Any] | None:
    """One frame as {src_mac, dst_mac, src, dst, proto, sport, dport, payload, size}; None when it
    is not IP over TCP/UDP (ARP, ICMP ...)."""
    pkt: dict[str, Any] = {"size": len(data), "src_mac": None, "dst_mac": None}
    if linktype == 1:                            # Ethernet
        if len(data) < 14:
            return None
        pkt["dst_mac"], pkt["src_mac"] = _mac(data[0:6]), _mac(data[6:12])
        ethertype = struct.unpack(">H", data[12:14])[0]
        off = 14
        while ethertype in (0x8100, 0x88A8) and len(data) >= off + 4:      # VLAN tags
            ethertype = struct.unpack(">H", data[off + 2:off + 4])[0]
            off += 4
        ip = data[off:]
    elif linktype == 113:                        # Linux cooked capture
        if len(data) < 16:
            return None
        ethertype = struct.unpack(">H", data[14:16])[0]
        ip = data[16:]
    elif linktype in (101, 228, 229, 12, 14):    # raw IP
        ip = data
        ethertype = 0x86DD if ip[:1] and ip[0] >> 4 == 6 else 0x0800
    else:
        return None
    if ethertype == 0x0800:
        if len(ip) < 20 or ip[0] >> 4 != 4:
            return None
        ihl = (ip[0] & 0x0F) * 4
        proto = ip[9]
        pkt["src"], pkt["dst"] = ".".join(map(str, ip[12:16])), ".".join(map(str, ip[16:20]))
        if struct.unpack(">H", ip[6:8])[0] & 0x1FFF:      # a later fragment has no ports
            return None
        l4 = ip[ihl:]
    elif ethertype == 0x86DD:
        if len(ip) < 40:
            return None
        proto = ip[6]
        pkt["src"] = str(ipaddress.IPv6Address(ip[8:24]))
        pkt["dst"] = str(ipaddress.IPv6Address(ip[24:40]))
        l4 = ip[40:]
    else:
        return None
    if proto == 6 and len(l4) >= 20:
        pkt["proto"] = "tcp"
        pkt["sport"], pkt["dport"] = struct.unpack(">HH", l4[:4])
        pkt["payload"] = l4[(l4[12] >> 4) * 4:]
        pkt["syn"] = bool(l4[13] & 0x02) and not l4[13] & 0x10
    elif proto == 17 and len(l4) >= 8:
        pkt["proto"] = "udp"
        pkt["sport"], pkt["dport"] = struct.unpack(">HH", l4[:4])
        pkt["payload"] = l4[8:]
    else:
        return None
    return pkt


# ---- DNS ------------------------------------------------------------------------------------------
def _dns_name(msg: bytes, off: int, depth: int = 0) -> tuple[str, int]:
    labels: list[str] = []
    end = None
    while off < len(msg) and depth < 12:
        n = msg[off]
        if n == 0:
            off += 1
            break
        if n & 0xC0 == 0xC0:
            if off + 1 >= len(msg):
                break
            ptr = ((n & 0x3F) << 8) | msg[off + 1]
            if end is None:
                end = off + 2
            off, depth = ptr, depth + 1
            continue
        labels.append(msg[off + 1:off + 1 + n].decode("utf-8", "replace"))
        off += 1 + n
    return ".".join(labels), (end if end is not None else off)


def parse_dns(msg: bytes) -> dict[str, Any] | None:
    """{response, questions: [(name, type)], answers: [(name, type, value)]} or None."""
    if len(msg) < 12:
        return None
    flags, qd, an, ns, ar = struct.unpack(">HHHHH", msg[2:12])
    if qd > 64 or an + ns + ar > 512:
        return None
    off = 12
    out: dict[str, Any] = {"response": bool(flags & 0x8000), "questions": [], "answers": []}
    try:
        for _ in range(qd):
            name, off = _dns_name(msg, off)
            qtype = struct.unpack(">H", msg[off:off + 2])[0]
            off += 4
            out["questions"].append((name, qtype))
        for _ in range(an + ns + ar):
            name, off = _dns_name(msg, off)
            rtype, _cls, _ttl, rdlen = struct.unpack(">HHIH", msg[off:off + 10])
            off += 10
            rdata = msg[off:off + rdlen]
            if rtype == 1 and rdlen == 4:
                value = ".".join(map(str, rdata))
            elif rtype == 28 and rdlen == 16:
                value = str(ipaddress.IPv6Address(rdata))
            elif rtype in (5, 12):                         # CNAME, PTR
                value, _ = _dns_name(msg, off)
            elif rtype == 33 and rdlen > 6:                # SRV: priority, weight, port, target
                target, _ = _dns_name(msg, off + 6)
                value = f"{target}:{struct.unpack('>H', rdata[4:6])[0]}"
            elif rtype == 16:                              # TXT
                parts, i = [], 0
                while i < len(rdata):
                    n = rdata[i]
                    parts.append(rdata[i + 1:i + 1 + n].decode("utf-8", "replace"))
                    i += 1 + n
                value = "; ".join(p for p in parts if p)[:300]
            else:
                value = ""
            off += rdlen
            out["answers"].append((name, rtype, value))
    except (struct.error, IndexError):
        pass
    return out


# ---- TLS / HTTP -----------------------------------------------------------------------------------
def tls_sni(payload: bytes) -> str | None:
    """Server name in a TLS ClientHello, if this payload is one."""
    if len(payload) < 43 or payload[0] != 0x16 or payload[1] != 0x03 or payload[5] != 0x01:
        return None
    try:
        off = 9 + 2 + 32                                   # record + handshake header, version, random
        off += 1 + payload[off]                            # session id
        off += 2 + struct.unpack(">H", payload[off:off + 2])[0]     # cipher suites
        off += 1 + payload[off]                            # compression
        end = off + 2 + struct.unpack(">H", payload[off:off + 2])[0]
        off += 2
        while off + 4 <= min(end, len(payload)):
            etype, elen = struct.unpack(">HH", payload[off:off + 4])
            off += 4
            if etype == 0 and elen >= 5:
                nlen = struct.unpack(">H", payload[off + 3:off + 5])[0]
                return payload[off + 5:off + 5 + nlen].decode("ascii", "replace") or None
            off += elen
    except (struct.error, IndexError):
        return None
    return None


_HTTP_METHODS = (b"GET ", b"POST ", b"PUT ", b"HEAD ", b"DELETE ", b"PATCH ", b"OPTIONS ", b"NOTIFY ",
                 b"SUBSCRIBE ", b"M-SEARCH ")


def http_request(payload: bytes) -> dict[str, str] | None:
    """{method, path, host} of a plain HTTP request; the path loses its query string (it may carry
    tokens and is nobody's business)."""
    if not payload.startswith(_HTTP_METHODS):
        return None
    head = payload.split(b"\r\n\r\n", 1)[0].decode("latin-1", "replace")
    lines = head.split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) < 2:
        return None
    host = next((ln.split(":", 1)[1].strip() for ln in lines[1:] if ln.lower().startswith("host:")), "")
    agent = next((ln.split(":", 1)[1].strip() for ln in lines[1:] if ln.lower().startswith("user-agent:")), "")
    return {"method": parts[0], "path": parts[1].split("?", 1)[0][:120], "host": host[:120], "agent": agent[:120]}


def mqtt_connect(payload: bytes) -> str | None:
    """Client id of a plain MQTT CONNECT packet, if this is one."""
    if len(payload) < 14 or payload[0] != 0x10:
        return None
    i = 1
    while i < 5 and payload[i] & 0x80:
        i += 1
    i += 1
    try:
        plen = struct.unpack(">H", payload[i:i + 2])[0]
        name = payload[i + 2:i + 2 + plen]
        if name not in (b"MQTT", b"MQIsdp"):
            return None
        i += 2 + plen + 4                                  # level, flags, keep-alive
        clen = struct.unpack(">H", payload[i:i + 2])[0]
        return payload[i + 2:i + 2 + clen].decode("utf-8", "replace")[:80]
    except (struct.error, IndexError):
        return None


def _is_private(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_loopback or addr == "255.255.255.255"


class Summary:
    """What one device (by IP and/or MAC) did in a capture."""

    def __init__(self, ip: str | None = None, mac: str | None = None):
        self.ip, self.mac = ip, (mac or "").lower() or None
        self.packets = self.bytes_out = self.bytes_in = 0
        self.first = self.last = None
        self.lookups: Counter[str] = Counter()
        self.names: dict[str, str] = {}                    # address -> name the device asked for
        self.peers: dict[tuple[str, str, int], dict[str, Any]] = {}
        self.plain: list[dict[str, Any]] = []
        self.listening: Counter[tuple[str, int]] = Counter()

    def _mine(self, pkt: dict[str, Any], side: str) -> bool:
        if self.mac and pkt.get(f"{side}_mac"):
            return pkt[f"{side}_mac"] == self.mac
        return bool(self.ip) and pkt.get(side) == self.ip

    def add(self, ts: float, pkt: dict[str, Any]) -> None:
        outgoing, incoming = self._mine(pkt, "src"), self._mine(pkt, "dst")
        if not outgoing and not incoming:
            return
        self.packets += 1
        self.first = ts if self.first is None else self.first
        self.last = ts
        payload: bytes = pkt.get("payload") or b""
        if outgoing:
            self.bytes_out += pkt["size"]
        else:
            self.bytes_in += pkt["size"]
        # DNS: questions the device asks, answers it gets (they give its peers a name)
        if pkt["proto"] == "udp" and 53 in (pkt["sport"], pkt["dport"]) or \
                pkt["proto"] == "udp" and 5353 in (pkt["sport"], pkt["dport"]) and outgoing:
            dns = parse_dns(payload)
            if dns:
                if outgoing and not dns["response"]:
                    for name, _qtype in dns["questions"]:
                        if name:
                            self.lookups[name.lower()] += 1
                for name, rtype, value in dns["answers"]:
                    if rtype in (1, 28) and value and incoming:
                        self.names.setdefault(value, name.lower())
        if not outgoing:
            # somebody opened a connection TO the device: that port is a way in
            if pkt["proto"] == "tcp" and pkt.get("syn"):
                self.listening[("tcp", pkt["dport"])] += 1
            return
        key = (pkt["dst"], pkt["proto"], pkt["dport"])
        peer = self.peers.setdefault(key, {"packets": 0, "bytes": 0, "sni": None, "plain": None})
        peer["packets"] += 1
        peer["bytes"] += pkt["size"]
        if not payload:
            return
        if pkt["proto"] == "tcp":
            sni = tls_sni(payload)
            if sni:
                peer["sni"] = sni
                return
            req = http_request(payload)
            if req:
                peer["plain"] = "http"
                if len(self.plain) < 40:
                    self.plain.append({"proto": "http", "to": req["host"] or pkt["dst"], "port": pkt["dport"],
                                       "what": f"{req['method']} {req['path']}", "agent": req["agent"] or None})
                return
            client = mqtt_connect(payload)
            if client is not None:
                peer["plain"] = "mqtt"
                if len(self.plain) < 40:
                    self.plain.append({"proto": "mqtt", "to": pkt["dst"], "port": pkt["dport"],
                                       "what": f"CONNECT as '{client}'"})

    def result(self) -> dict[str, Any]:
        peers = []
        for (addr, proto, port), info in sorted(self.peers.items(), key=lambda kv: -kv[1]["bytes"]):
            known = WELL_KNOWN.get(port)
            encrypted = True if info["sni"] else False if info["plain"] else (known[1] if known else None)
            peers.append({
                "address": addr, "name": info["sni"] or self.names.get(addr), "proto": proto, "port": port,
                "service": info["plain"] or ("tls" if info["sni"] and port not in WELL_KNOWN else known[0] if known else None),
                "local": _is_private(addr), "encrypted": encrypted, "packets": info["packets"], "bytes": info["bytes"],
            })
        remote = [p for p in peers if not p["local"]]
        local = [p for p in peers if p["local"] and p["service"] not in ("dns", "dhcp", "mdns", "ssdp", "ntp")]
        return {
            "packets": self.packets, "bytes_out": self.bytes_out, "bytes_in": self.bytes_in,
            "seconds": round((self.last - self.first), 1) if self.first is not None else 0,
            "lookups": [n for n, _ in self.lookups.most_common(40)],
            "remote": remote[:30], "local": local[:30],
            "plain": self.plain,
            "listening": [{"proto": p, "port": port} for (p, port), _ in self.listening.most_common(20)],
            "reading": self._reading(remote, local),
        }

    def _reading(self, remote: list[dict[str, Any]], local: list[dict[str, Any]]) -> list[str]:
        """Plain sentences: what the capture says about ways to talk to this device."""
        out: list[str] = []
        if not self.packets:
            return ["The device sent nothing while the capture ran. It may be asleep; try a longer capture "
                    "or use the device while it runs."]
        hosts = sorted({p["name"] or p["address"] for p in remote})
        if hosts:
            enc = all(p["encrypted"] for p in remote if p["encrypted"] is not None) and any(p["encrypted"] for p in remote)
            out.append(f"Talks to {len(hosts)} host(s) on the internet ({', '.join(hosts[:4])}"
                       f"{' ...' if len(hosts) > 4 else ''}), {'all encrypted' if enc else 'partly readable'}.")
        else:
            out.append("Did not talk to the internet during the capture.")
        if self.plain:
            kinds = sorted({p["proto"] for p in self.plain})
            out.append(f"Sends readable {' and '.join(kinds)} traffic: its requests can be read and often repeated "
                       "(rce probe ... http).")
        if self.listening:
            ports = ", ".join(str(port) for (_p, port), _ in self.listening.most_common(6))
            out.append(f"Something in the network connects to it on port(s) {ports}: these are open ways in.")
        if local:
            names = sorted({f"{p['address']}:{p['port']}" for p in local})
            out.append(f"Talks to {len(names)} local endpoint(s) ({', '.join(names[:4])}).")
        if remote and not self.plain and not self.listening and not local:
            out.append("Everything it does goes encrypted to its vendor: no local way in is visible in this capture.")
        return out


def summarize(stream: BinaryIO, ip: str | None = None, mac: str | None = None,
              limit: int | None = None) -> dict[str, Any]:
    summary = Summary(ip, mac)
    for ts, linktype, frame in read_pcap(stream, limit):
        pkt = parse_frame(linktype, frame)
        if pkt:
            summary.add(ts, pkt)
    return summary.result()
