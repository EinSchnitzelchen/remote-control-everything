"""Read the OS neighbour (ARP) cache. Free, instant, no admin rights."""
from __future__ import annotations

import ipaddress
import platform
import re
import subprocess

from ..models import Host

_MAC = re.compile(r"([0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}")
_IP = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")


def normalize_mac(mac: str) -> str:
    return mac.lower().replace("-", ":")


def is_randomized(mac: str) -> bool:
    """Locally administered bit set -> privacy MAC (phones); vendor lookup is pointless."""
    try:
        return bool(int(mac.split(":")[0], 16) & 0x02)
    except ValueError:
        return False


def read() -> dict[str, str]:
    """Return {ip: mac} for every neighbour the OS currently knows."""
    system = platform.system()
    cmd = ["ip", "neigh"] if system == "Linux" else ["arp", "-a"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return {}
    table: dict[str, str] = {}
    for line in out.splitlines():
        ip_m, mac_m = _IP.search(line), _MAC.search(line)
        if not ip_m or not mac_m:
            continue
        mac = normalize_mac(mac_m.group(0))
        if mac == "ff:ff:ff:ff:ff:ff" or mac.startswith("01:00:5e"):
            continue
        if system == "Linux" and "FAILED" in line:
            continue
        table[ip_m.group(1)] = mac
    return table


def apply(hosts: dict[str, Host], network: ipaddress.IPv4Network) -> None:
    for ip, mac in read().items():
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if addr not in network or addr == network.broadcast_address:
            continue
        h = hosts.setdefault(ip, Host(ip=ip))
        h.mac = mac
        h.mac_randomized = is_randomized(mac)
        h.add("arp", "mac", mac)
