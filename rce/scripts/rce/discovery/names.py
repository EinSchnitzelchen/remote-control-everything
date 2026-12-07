"""Names for hosts, from sources every network has.

A FRITZ!Box hands out its host list (fritz_tr064.py); other routers do not. Two questions work
almost everywhere and need no login:

  reverse DNS   the router is the network's DNS server and usually knows the name each device
                gave when it asked for its address ("Galaxy-S23", "LAPTOP-7F3K", "BRW1234").
                One PTR question per host, sent to the gateway.
  NetBIOS       Windows PCs, NAS boxes and many printers answer a node status question on UDP 137
                with the name they use on the network.

Both are single small UDP questions to addresses of the scanned network. A name is evidence for
identification (hostname rules) and what the user sees instead of "Unknown device 51".
"""
from __future__ import annotations

import asyncio
import struct

from ..models import Host
from ..pcap import parse_dns

NBSTAT = (b"\x00\x00\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00" + b"\x20CKAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\x00"
          + b"\x00\x21\x00\x01")
_JUNK = ("localhost", "unknown", "none", "android", "linux", "espressif")


def ptr_question(ip: str, ident: int) -> bytes:
    name = b"".join(bytes([len(p)]) + p.encode() for p in reversed(ip.split("."))) + b"\x07in-addr\x04arpa\x00"
    return struct.pack(">HHHHHH", ident, 0x0100, 1, 0, 0, 0) + name + struct.pack(">HH", 12, 1)


def ptr_answer(data: bytes) -> tuple[int, str] | None:
    """(question id, name) from a PTR reply; None for errors and empty answers."""
    if len(data) < 12:
        return None
    dns = parse_dns(data)
    if not dns or not dns["response"]:
        return None
    for _owner, rtype, value in dns["answers"]:
        if rtype == 12 and value:
            return struct.unpack(">H", data[:2])[0], value.rstrip(".")
    return None


def netbios_name(data: bytes) -> str | None:
    """The machine's own name from a node status reply (first unique name with suffix 0x00)."""
    if len(data) < 57 or not data[2] & 0x80:
        return None
    count, off = data[56], 57
    for _ in range(count):
        entry = data[off:off + 18]
        if len(entry) < 18:
            break
        name, suffix, flags = entry[:15], entry[15], struct.unpack(">H", entry[16:18])[0]
        if suffix == 0x00 and not flags & 0x8000:
            text = name.decode("ascii", "replace").strip()
            if text and text.isprintable():
                return text
        off += 18
    return None


def usable(name: str, ip: str) -> bool:
    short = name.split(".")[0].lower()
    if not short or short in _JUNK or len(short) > 48:
        return False
    digits = ip.replace(".", "-")
    return digits not in name and ip not in name and not short.replace("-", "").isdigit()


async def run(hosts: dict[str, Host], gateway: str | None, budget: float = 2.0, limit: int = 400,
              dns_port: int = 53, netbios_port: int = 137) -> dict[str, int]:
    """Ask the gateway (PTR) and each host (NetBIOS) for names. Returns how many names each source gave."""
    targets = [h for h in hosts.values() if h.alive or h.mac][:limit]
    counts = {"dns": 0, "netbios": 0}
    if not targets:
        return counts
    loop = asyncio.get_running_loop()
    by_id = {i + 1: h for i, h in enumerate(targets)}
    by_ip = {h.ip: h for h in targets}

    def learned(host: Host, name: str, source: str) -> None:
        if not usable(name, host.ip) or name in host.hostnames:
            return
        host.hostnames.append(name)
        host.add(source, "hostname", name)
        counts[source] += 1
        if source == "netbios":
            host.alive = True                    # it answered us directly

    class Dns(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr) -> None:
            got = ptr_answer(data)
            if got and got[0] in by_id:
                learned(by_id[got[0]], got[1], "dns")

    class NetBios(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr) -> None:
            host = by_ip.get(addr[0])
            name = netbios_name(data)
            if host is not None and name:
                learned(host, name, "netbios")

    transports = []
    try:
        if gateway:
            dns_t, _ = await loop.create_datagram_endpoint(Dns, local_addr=("0.0.0.0", 0))
            transports.append(dns_t)
            for ident, host in by_id.items():
                dns_t.sendto(ptr_question(host.ip, ident), (gateway, dns_port))
        nb_t, _ = await loop.create_datagram_endpoint(NetBios, local_addr=("0.0.0.0", 0))
        transports.append(nb_t)
        for host in targets:
            nb_t.sendto(NBSTAT, (host.ip, netbios_port))
        await asyncio.sleep(budget)
    except OSError:
        pass
    finally:
        for transport in transports:
            transport.close()
    return counts
