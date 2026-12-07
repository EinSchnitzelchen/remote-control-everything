"""Find the interface, subnet and gateway we should scan. No admin rights needed."""
from __future__ import annotations

import ipaddress
import json
import platform
import socket
import subprocess
from dataclasses import dataclass

from .proc import HIDDEN


@dataclass
class NetContext:
    local_ip: str
    network: ipaddress.IPv4Network
    gateway: str | None
    interface: str | None

    @property
    def hosts(self) -> list[str]:
        """Addresses the ping sweep asks. A network of more than 1022 hosts is not swept whole: only
        the /24 this computer is in and the /24 of the gateway, where a home's devices usually are."""
        if self.network.prefixlen >= 22:
            return [str(h) for h in self.network.hosts()]
        out: list[str] = []
        for anchor in (self.local_ip, self.gateway):
            if not anchor:
                continue
            try:
                segment = ipaddress.ip_interface(f"{anchor}/24").network
            except ValueError:
                continue
            for h in segment.hosts():
                if h in self.network and str(h) not in out:
                    out.append(str(h))
        return out


def _default_local_ip() -> str:
    """The IP the OS picks to reach the internet; works without actually sending data."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))          # TEST-NET, nothing is sent for UDP connect
        return s.getsockname()[0]
    finally:
        s.close()


def _windows() -> NetContext | None:
    ps = (
        "Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq 'Up' } | "
        "ForEach-Object { [pscustomobject]@{ alias=$_.InterfaceAlias; ip=$_.IPv4Address[0].IPAddress; "
        "prefix=$_.IPv4Address[0].PrefixLength; gw=$_.IPv4DefaultGateway[0].NextHop } } | ConvertTo-Json -Compress"
    )
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                             capture_output=True, text=True, timeout=15, **HIDDEN).stdout.strip()
    except Exception:
        return None
    if not out:
        return None
    data = json.loads(out)
    if isinstance(data, dict):
        data = [data]
    local = _default_local_ip()
    chosen = next((d for d in data if d["ip"] == local), data[0])
    net = ipaddress.ip_interface(f"{chosen['ip']}/{chosen['prefix']}").network
    return NetContext(chosen["ip"], net, chosen.get("gw"), chosen.get("alias"))


def _linux() -> NetContext | None:
    try:
        route = json.loads(subprocess.run(["ip", "-j", "route", "show", "default"],
                                          capture_output=True, text=True, timeout=5, **HIDDEN).stdout or "[]")
        addrs = json.loads(subprocess.run(["ip", "-j", "-4", "addr"],
                                          capture_output=True, text=True, timeout=5, **HIDDEN).stdout or "[]")
    except Exception:
        return None
    if not route:
        return None
    dev, gw = route[0].get("dev"), route[0].get("gateway")
    for a in addrs:
        if a.get("ifname") == dev:
            for info in a.get("addr_info", []):
                if info.get("family") == "inet":
                    net = ipaddress.ip_interface(f"{info['local']}/{info['prefixlen']}").network
                    return NetContext(info["local"], net, gw, dev)
    return None


def _darwin() -> NetContext | None:
    """macOS: `route -n get default` names gateway and interface, `ifconfig <if>` the hex netmask."""
    try:
        route = subprocess.run(["route", "-n", "get", "default"], capture_output=True, text=True, timeout=5, **HIDDEN).stdout
    except Exception:
        return None
    gw = iface = None
    for line in route.splitlines():
        key, _, value = line.strip().partition(":")
        if key == "gateway":
            gw = value.strip()
        elif key == "interface":
            iface = value.strip()
    if not iface:
        return None
    try:
        ifc = subprocess.run(["ifconfig", iface], capture_output=True, text=True, timeout=5, **HIDDEN).stdout
    except Exception:
        return None
    for line in ifc.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[0] == "inet" and parts[2] == "netmask":
            mask = parts[3]
            try:
                prefix = bin(int(mask, 16)).count("1") if mask.startswith("0x") else \
                    ipaddress.ip_network(f"0.0.0.0/{mask}").prefixlen
                net = ipaddress.ip_interface(f"{parts[1]}/{prefix}").network
            except ValueError:
                continue
            return NetContext(parts[1], net, gw, iface)
    return None


def _fallback() -> NetContext:
    local = _default_local_ip()
    return NetContext(local, ipaddress.ip_interface(f"{local}/24").network, None, None)


def detect(cidr: str | None = None) -> NetContext:
    """Return the network to scan. `cidr` overrides auto-detection (e.g. '10.0.0.0/24')."""
    ctx = None
    system = platform.system()
    try:
        if system == "Windows":
            ctx = _windows()
        elif system == "Linux":
            ctx = _linux()
        elif system == "Darwin":
            ctx = _darwin()
    except Exception:
        ctx = None
    if ctx is None:
        ctx = _fallback()
    if cidr:
        ctx.network = ipaddress.ip_network(cidr, strict=False)
    return ctx
