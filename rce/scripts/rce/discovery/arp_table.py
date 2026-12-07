"""Read the OS neighbour (ARP) cache. Free, instant, no admin rights."""
from __future__ import annotations

import ipaddress
import platform
import re
import subprocess

from ..models import Host
from ..proc import HIDDEN

# macOS prints MAC octets without leading zeros ("0:1c:b3:9:85:15"), so accept 1-2 hex digits.
_MAC = re.compile(r"(?<![0-9a-fA-F:.-])[0-9a-fA-F]{1,2}(?:[:-][0-9a-fA-F]{1,2}){5}(?![0-9a-fA-F:-])")
_IP = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")


def normalize_mac(mac: str) -> str:
    """Lower case, colon separated, every octet two digits."""
    parts = re.split(r"[:-]", mac.strip().lower())
    if len(parts) != 6:
        return mac.lower().replace("-", ":")
    return ":".join(p.zfill(2) for p in parts)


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
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10, **HIDDEN).stdout
    except Exception:
        return {}
    table: dict[str, str] = {}
    for line in out.splitlines():
        ip_m, mac_m = _IP.search(line), _MAC.search(line)
        if not ip_m or not mac_m:
            continue
        mac = normalize_mac(mac_m.group(0))
        if mac in ("ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00") or mac.startswith(("01:00:5e", "33:33")):
            continue
        if any(word in line for word in ("FAILED", "INCOMPLETE", "(incomplete)")):
            continue
        table[ip_m.group(1)] = mac
    return table


REACHABLE, UNREACHABLE = "reachable", "unreachable"


def states() -> dict[str, str]:
    """{ip: state} where the OS tells how fresh a neighbour entry is (Windows, Linux); {} elsewhere.
    "reachable" = the device answered within the last half minute."""
    system = platform.system()
    if system == "Windows":
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
               "Get-NetNeighbor -AddressFamily IPv4 | ForEach-Object { \"$($_.IPAddress) $($_.State)\" }"]
    elif system == "Linux":
        cmd = ["ip", "-4", "neigh"]
    else:
        return {}
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=12, **HIDDEN).stdout
    except Exception:
        return {}
    table: dict[str, str] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 2 or not _IP.fullmatch(parts[0]):
            continue
        word = parts[-1].lower()
        table[parts[0]] = REACHABLE if word == "reachable" else \
            UNREACHABLE if word in ("unreachable", "failed", "incomplete") else word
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
