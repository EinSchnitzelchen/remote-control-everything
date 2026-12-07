"""Preflight checks: find out WHY a scan found little or why the phone cannot reach the remote.

    check(scan_meta=None, devices=None) -> list[{"code", "message", "hint"}]

Every check is a small pure function that takes the facts it needs as arguments (so it is testable
with injected data); `check()` only gathers those facts (short subprocess timeouts, never raises) and
calls them. A fact that cannot be determined means "no warning" for that check, never a guess.

`scan_meta` (all keys optional; a check whose keys are missing stays silent):
    found_ping    int   hosts that answered ping / ARP in the scan
    found_mdns    int   hosts that sent at least one mDNS (Bonjour) answer
    found_ssdp    int   hosts that sent at least one SSDP/UPnP answer
    network       str   CIDR that was scanned, e.g. "10.0.0.0/16" (default: auto-detected)
    local_ip      str   this computer's address on that network (default: auto-detected)
    gateway       str   default gateway (default: auto-detected)
    interface     str   network interface used (default: auto-detected)
`devices` (Device objects or dicts of the scan) is accepted for the callers' convenience and not needed
by any check today.

Codes: no_network, no_gateway, vpn_route, public_profile, large_subnet, multicast_silent,
python_untested, remote_port_busy.
"""
from __future__ import annotations

import errno
import ipaddress
import json
import platform
import re
import socket
import subprocess
import sys
from typing import Any

from .proc import HIDDEN

REMOTE_PORT = 8765
SUBPROCESS_TIMEOUT = 8
SEVERAL = 3                          # "several devices answered ping" means at least this many

_VPN_SUBSTRINGS = ("vpn", "wireguard", "tailscale", "zerotier", "utun", "nordlynx", "openvpn", "anyconnect",
                   "hyper-v", "vethernet", "docker", "wsl")
_VPN_SHORT = re.compile(r"(?<![a-z])(wg|tun|tap|ppp)(?![a-z])")        # only as a whole token: "tun0", "TAP-Windows"


def warning(code: str, message: str, hint: str) -> dict[str, str]:
    return {"code": code, "message": message, "hint": hint}


# ---- pure checks ------------------------------------------------------------------------------------
def check_connectivity(local_ip: str | None, gateway: str | None, detect_failed: bool = False,
                       interface_known: bool = True) -> dict | None:
    """no_network: no usable address (detection failed or 169.254.x.x self-assigned). no_gateway: an address but
    no default route. `interface_known=False` means detection fell back to a guess, so a missing gateway is not
    reported (unknown -> silent)."""
    if detect_failed:
        return warning("no_network", "This computer has no working network connection.",
                       "Connect to the same Wi-Fi or LAN as your devices, then scan again.")
    if local_ip and local_ip.startswith("169.254."):
        return warning("no_network", f"This computer only has a self-assigned address ({local_ip}), so it never got "
                       "an address from the router.",
                       "Check the cable or Wi-Fi connection and that the router's DHCP is on; reconnect and scan again.")
    if local_ip and not gateway and interface_known:
        return warning("no_gateway", "This computer has an address but no default route (no gateway).",
                       "Connect to the router's network. A network without a gateway can only be scanned when you "
                       "name it with --cidr.")
    return None


def check_vpn_route(interface: str | None, description: str | None = None) -> dict | None:
    """vpn_route: the default route leaves through a VPN / virtual adapter (by interface name or description)."""
    for text in (interface, description):
        low = (text or "").lower()
        if any(s in low for s in _VPN_SUBSTRINGS) or _VPN_SHORT.search(low):
            shown = interface or description
            if description and interface and description.lower() != interface.lower():
                shown = f"{interface} ({description})"
            return warning("vpn_route", f"Your network traffic leaves through a VPN or virtual adapter: {shown}. "
                           "Devices on your home network usually cannot be reached from there.",
                           "Switch the VPN off (or allow local network access / split tunneling), or name the home "
                           "network explicitly: --cidr 192.168.x.0/24.")
    return None


def _is_public(category: Any) -> bool:
    return category in (0, "0") or str(category).strip().lower() in ("public", "öffentlich", "oeffentlich")


def check_public_profile(profiles: list[dict] | None, interface: str | None = None) -> dict | None:
    """public_profile (Windows): the active network is categorised "Public". Each profile is
    {"alias": InterfaceAlias, "name": network name, "category": 0|1|2 or "Public"|"Private"|"DomainAuthenticated"}.
    With a known `interface` only the profile of that interface counts (all profiles when there is just one)."""
    if not profiles:
        return None
    mine = [p for p in profiles if interface and str(p.get("alias") or "").lower() == interface.lower()]
    candidates = mine or (profiles if len(profiles) == 1 or not interface else [])
    for p in candidates:
        if _is_public(p.get("category")):
            alias = p.get("alias") or interface or "Ethernet"
            return warning("public_profile", f"Windows treats the network '{p.get('name') or alias}' as Public, "
                           "which can block device discovery and connections from your phone to the remote.",
                           "Settings > Network & internet > Wi-Fi (or Ethernet) > your network > set 'Network profile "
                           "type' to Private network (German: Netzwerkprofil > Privat). Or in an administrator "
                           f"PowerShell: Set-NetConnectionProfile -InterfaceAlias '{alias}' -NetworkCategory Private")
    return None


def check_multicast_silent(found_ping: int | None, found_mdns: int | None, found_ssdp: int | None) -> dict | None:
    """multicast_silent: several hosts answered ping but none answered mDNS or SSDP."""
    if found_ping is None or found_mdns is None or found_ssdp is None:
        return None
    if found_ping >= SEVERAL and found_mdns == 0 and found_ssdp == 0:
        return warning("multicast_silent", f"{found_ping} devices answered ping but none answered mDNS or SSDP: "
                       "multicast traffic is being blocked, so most smart devices stay invisible.",
                       "On this PC: Windows Security > Firewall & network protection > Allow an app through firewall "
                       "> Change settings > tick 'Private' for Python (python.exe in scripts\\.venv). On the router: "
                       "turn off 'client isolation' / 'AP isolation' and do not use the guest Wi-Fi (FRITZ!Box: "
                       "Home Network > Network > Network settings > allow Wi-Fi devices to talk to each other).")
    return None


def check_large_subnet(network: Any, local_ip: str | None = None) -> dict | None:
    """large_subnet: the network is bigger than /22, so the ping sweep covers only two /24 segments."""
    try:
        net = ipaddress.ip_network(str(network), strict=False) if network is not None else None
    except ValueError:
        return None
    if net is None or net.version != 4 or net.prefixlen >= 22:
        return None
    suggest = "192.168.1.0/24"
    try:
        if local_ip:
            suggest = str(ipaddress.ip_interface(f"{local_ip}/24").network)
    except ValueError:
        pass
    return warning("large_subnet", f"The network {net} has {net.num_addresses - 2} addresses, too many to ping one by one. "
                   f"Only this computer's segment ({suggest}) and the router's were asked; elsewhere only devices "
                   "that announce themselves were found.",
                   "Devices in another segment: scan it with --cidr <that segment>, e.g. --cidr 10.0.7.0/24")


def check_python(version: tuple, tested: tuple) -> dict | None:
    """python_untested: the interpreter is newer than the upper bound of the test matrix (bootstrap.TESTED_PY)."""
    try:
        top = tuple(tested[1])
        if tuple(version[:2]) > top:
            return warning("python_untested", f"Python {version[0]}.{version[1]} is newer than the tested "
                           f"{top[0]}.{top[1]}; some adapter libraries may not have packages for it yet.",
                           f"If an adapter fails to install, recreate scripts/.venv with Python "
                           f"{tested[0][0]}.{tested[0][1]}-{top[0]}.{top[1]}.")
    except (TypeError, IndexError):
        return None
    return None


def check_remote_port(state: str | None, port: int = REMOTE_PORT) -> dict | None:
    """remote_port_busy: `state` is "free", "rce" (our server answers /api/health) or "other"; None = unknown."""
    if state == "other":
        return warning("remote_port_busy", f"Port {port} on this computer is used by another program, so the phone "
                       "remote cannot start there.",
                       f"Close that program or start the remote on another port (rce serve --port {port + 1}).")
    return None


# ---- gathering (never raises) -----------------------------------------------------------------------
def _run(cmd: list[str], timeout: float = SUBPROCESS_TIMEOUT) -> str | None:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **HIDDEN)
    except Exception:
        return None
    out = (res.stdout or "").strip()
    return out or None


def _powershell(script: str) -> str | None:
    return _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script])


def parse_adapter_description(output: str | None) -> str | None:
    """Output of `(Get-NetAdapter -Name <alias>).InterfaceDescription` (vendor text, same in every locale)."""
    lines = [ln.strip() for ln in (output or "").splitlines() if ln.strip()]
    return lines[0] if lines else None


def parse_connection_profiles(output: str | None) -> list[dict]:
    """Output of `Get-NetConnectionProfile | Select InterfaceAlias,Name,@{category=[int]NetworkCategory} |
    ConvertTo-Json -Compress` (one object or a list). The category is the enum number (0 Public, 1 Private,
    2 Domain) or its English name, so it does not depend on the Windows display language; alias and network
    name are whatever the user's system calls them ("WLAN", "Netzwerk 2")."""
    try:
        data = json.loads(output) if output else []
    except ValueError:
        return []
    if isinstance(data, dict):
        data = [data]
    profiles = []
    for d in data if isinstance(data, list) else []:
        if isinstance(d, dict):
            profiles.append({"alias": d.get("InterfaceAlias") or d.get("alias"), "name": d.get("Name") or d.get("name"),
                             "category": d.get("category", d.get("NetworkCategory"))})
    return profiles


def _adapter_description(interface: str | None) -> str | None:
    if not interface or platform.system() != "Windows":
        return None
    alias = interface.replace("'", "''")
    return parse_adapter_description(_powershell(
        f"(Get-NetAdapter -Name '{alias}' -ErrorAction SilentlyContinue).InterfaceDescription"))


def _connection_profiles() -> list[dict]:
    if platform.system() != "Windows":
        return []
    return parse_connection_profiles(_powershell(
        "Get-NetConnectionProfile | Select-Object InterfaceAlias,Name,@{n='category';e={[int]$_.NetworkCategory}} "
        "| ConvertTo-Json -Compress"))


def probe_remote_port(port: int = REMOTE_PORT) -> str | None:
    """"free" (nothing listens), "rce" (answers GET /api/health with ok:true) or "other"; None if undecidable."""
    try:                                           # binding is instant and answers "does anything hold it?"
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", port))
        return "free"
    except OSError as exc:
        if getattr(exc, "errno", None) not in (errno.EADDRINUSE, errno.EACCES, getattr(errno, "WSAEADDRINUSE", -1),
                                               getattr(errno, "WSAEACCES", -1)):
            return None
    try:
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as resp:
            body = json.loads(resp.read(4096).decode("utf-8", "replace"))
        return "rce" if isinstance(body, dict) and body.get("ok") is True else "other"
    except Exception:
        return "other"


def _net_facts(meta: dict) -> dict:
    """Network facts: from scan_meta where given, else netinfo.detect()."""
    facts: dict[str, Any] = {k: meta.get(k) for k in ("network", "local_ip", "gateway", "interface")}
    facts["detect_failed"] = False
    facts["interface_known"] = bool(facts["interface"])
    if facts["network"] and facts["local_ip"] and facts["interface"] and "gateway" in meta:
        return facts
    try:
        from . import netinfo
        ctx = netinfo.detect()
    except OSError:
        facts["detect_failed"] = True
        return facts
    except Exception:
        return facts                              # unknown: stay silent
    facts["network"] = facts["network"] or ctx.network
    facts["local_ip"] = facts["local_ip"] or ctx.local_ip
    if "gateway" not in meta:
        facts["gateway"] = ctx.gateway
    facts["interface"] = facts["interface"] or ctx.interface
    facts["interface_known"] = bool(facts["interface"])
    return facts


def _tested_python() -> tuple:
    try:
        import bootstrap
        return tuple(bootstrap.TESTED_PY)
    except Exception:
        return ((3, 11), (3, 13))


def check(scan_meta: dict | None = None, devices: list | None = None) -> list[dict]:
    """Run every check; returns the warnings (possibly empty). Never raises."""
    meta = scan_meta if isinstance(scan_meta, dict) else {}
    out: list[dict] = []

    def add(fn, *args):
        try:
            w = fn(*args)
        except Exception:
            return
        if w:
            out.append(w)

    try:
        net = _net_facts(meta)
    except Exception:
        net = {"network": None, "local_ip": None, "gateway": None, "interface": None, "detect_failed": False,
               "interface_known": False}
    add(check_connectivity, net["local_ip"], net["gateway"], net["detect_failed"], net["interface_known"])
    add(lambda: check_vpn_route(net["interface"], _adapter_description(net["interface"])))
    if platform.system() == "Windows":
        add(lambda: check_public_profile(_connection_profiles(), net["interface"]))
    add(check_large_subnet, net["network"], net["local_ip"])
    add(check_multicast_silent, meta.get("found_ping"), meta.get("found_mdns"), meta.get("found_ssdp"))
    add(check_python, tuple(sys.version_info[:2]), _tested_python())
    add(lambda: check_remote_port(probe_remote_port()))
    return out
