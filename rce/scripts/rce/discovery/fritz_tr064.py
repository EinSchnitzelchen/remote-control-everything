"""Optional: ask an AVM FRITZ!Box for its host list (names for everything it has ever seen).

Needs the `fritzconnection` package and router credentials. Credentials come from the OS
keyring (stored by `rce login fritz`) or the FRITZ_USERNAME / FRITZ_PASSWORD env vars.
Without them this source silently does nothing; the scan works fine without it.
"""
from __future__ import annotations

import asyncio
import ipaddress
import os

from ..models import Host
from .arp_table import is_randomized, normalize_mac


def gateway_has_tr064(gateway: str | None, timeout: float = 2.0) -> bool:
    if not gateway:
        return False
    try:
        import httpx
        r = httpx.get(f"http://{gateway}:49000/tr64desc.xml", timeout=timeout)
        return r.status_code == 200 and "fritz" in r.text.lower()
    except Exception:
        return False


def _credentials() -> tuple[str | None, str | None]:
    user = os.environ.get("FRITZ_USERNAME")
    password = os.environ.get("FRITZ_PASSWORD")
    if password:
        return user, password
    try:
        from ..secrets import get_secret
        stored = get_secret("fritz")
        if stored:
            return stored.get("username"), stored.get("password")
    except Exception:
        pass
    return None, None


def _fetch_hosts(gateway: str, user: str | None, password: str) -> list[dict]:
    from fritzconnection.lib.fritzhosts import FritzHosts
    fh = FritzHosts(address=gateway, user=user, password=password, timeout=8)
    return fh.get_hosts_info()


async def run(ctx, hosts: dict[str, Host], budget: float = 8.0) -> str:
    """Returns a short status string for the summary line."""
    if not gateway_has_tr064(ctx.gateway):
        return "no TR-064 gateway"
    try:
        import fritzconnection  # noqa: F401
    except ImportError:
        return "fritzconnection not installed"
    user, password = _credentials()
    if not password:
        return "no credentials (run: rce login fritz)"
    loop = asyncio.get_running_loop()
    try:
        entries = await asyncio.wait_for(
            loop.run_in_executor(None, _fetch_hosts, ctx.gateway, user, password), timeout=budget)
    except Exception as exc:  # auth failure, timeout
        return f"error: {type(exc).__name__}"
    added = 0
    for e in entries:
        ip, mac, name = e.get("ip"), e.get("mac"), e.get("name")
        if not ip:
            continue
        try:
            if ipaddress.ip_address(ip) not in ctx.network:
                continue
        except ValueError:
            continue
        h = hosts.setdefault(ip, Host(ip=ip))
        if mac:
            mac = normalize_mac(mac)
            h.mac = h.mac or mac
            h.mac_randomized = is_randomized(mac)
        if name and name not in h.hostnames:
            h.hostnames.insert(0, name)
        if e.get("status"):
            h.alive = True
        h.add("fritz", "host", name or ip, interface=e.get("interface_type", ""), active=bool(e.get("status")))
        added += 1
    return f"{added} hosts from FRITZ!Box"
