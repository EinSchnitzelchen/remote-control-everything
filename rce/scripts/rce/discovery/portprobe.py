"""Cheap TCP connect probes on a handful of signature ports.

Only used for hosts that are alive but announced nothing via mDNS/SSDP, so we still
get a hint (Samsung :8001, Cast :8008, LG :3000, ADB :5555, RDP :3389 ...).
"""
from __future__ import annotations

import asyncio

from ..models import Host

SIGNATURE_PORTS: dict[int, str] = {
    22: "ssh", 23: "telnet", 80: "http", 443: "https", 445: "smb", 631: "ipp", 1255: "heos",
    1400: "sonos", 1925: "philips_jointspace", 2870: "vestel_dlna", 3000: "lg_webos", 3001: "lg_webos_tls",
    3389: "rdp", 5000: "synology_dsm", 5555: "adb", 5985: "winrm", 6053: "esphome",
    6466: "androidtv_remote", 7000: "airplay", 8001: "samsung_rest", 8002: "samsung_ws",
    8008: "cast_http", 8009: "cast", 8060: "roku_ecp", 8080: "http_alt", 8443: "https_alt",
    9100: "jetdirect", 32400: "plex", 49000: "fritz_tr064", 55443: "amazon_echo", 56789: "vestel_smartcenter",
    58867: "roborock_local", 62078: "ios_lockdown",
}


async def _probe(ip: str, port: int, sem: asyncio.Semaphore, timeout: float) -> bool:
    async with sem:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout=timeout)
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            return True
        except Exception:
            return False


async def run(ctx, hosts: dict[str, Host], budget: float = 3.0, only_ips: list[str] | None = None,
              concurrency: int = 200) -> None:
    targets = only_ips if only_ips is not None else [ip for ip, h in hosts.items() if h.alive]
    if not targets:
        return
    sem = asyncio.Semaphore(concurrency)
    tasks = [(ip, port, _probe(ip, port, sem, 1.2)) for ip in targets for port in SIGNATURE_PORTS]
    try:
        results = await asyncio.wait_for(asyncio.gather(*(t for _, _, t in tasks), return_exceptions=True),
                                         timeout=budget + 6)
    except asyncio.TimeoutError:
        return
    for (ip, port, _), ok in zip(tasks, results):
        if ok is True:
            hosts[ip].add("port", "open_port", str(port), label=SIGNATURE_PORTS[port])
