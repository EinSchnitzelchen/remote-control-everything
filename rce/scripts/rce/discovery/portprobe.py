"""Cheap TCP connect probes on a handful of signature ports.

Only used for hosts that are alive but announced nothing via mDNS/SSDP, so we still
get a hint (Samsung :8001, Cast :8008, LG :3000, ADB :5555, RDP :3389 ...).
"""
from __future__ import annotations

import asyncio

from ..models import Host

SIGNATURE_PORTS: dict[int, str] = {
    22: "ssh", 23: "telnet", 80: "http", 443: "https", 445: "smb", 502: "modbus", 631: "ipp", 1255: "heos",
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


# ---- TLS certificate names -----------------------------------------------------------------------
# A device that announces nothing and only has an HTTPS port open still presents a certificate, and
# its subject often names the product (a Blink camera says O=Blink, CN=lcc.immedia-semi.com). One
# handshake, nothing is sent after it, the certificate is not trusted for anything.
TLS_PORTS = (443, 8443)
_OIDS = {b"\x55\x04\x03": "CN", b"\x55\x04\x0a": "O", b"\x55\x04\x0b": "OU"}


def subject_names(der: bytes) -> list[str]:
    """CN / O / OU strings found in a DER certificate (issuer and subject), without an ASN.1 library."""
    out: list[str] = []
    for oid, label in _OIDS.items():
        start = 0
        while True:
            i = der.find(oid, start)
            if i < 0:
                break
            start = i + 3
            tag_at = i + 3
            if tag_at + 2 > len(der) or der[tag_at] not in (0x0C, 0x13, 0x14, 0x16, 0x1E):
                continue
            length = der[tag_at + 1]
            if length >= 0x80:
                continue
            raw = der[tag_at + 2:tag_at + 2 + length]
            try:
                text = raw.decode("utf-16-be" if der[tag_at] == 0x1E else "utf-8", errors="replace").strip()
            except Exception:
                continue
            entry = f"{label}={text}"
            if text and entry not in out:
                out.append(entry)
    return out


def _tls_names_blocking(ip: str, port: int, timeout: float) -> list[str]:
    import socket
    import ssl
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((ip, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock) as tls:
                der = tls.getpeercert(True) or b""
    except Exception:
        return []
    return subject_names(der)


async def tls_subjects(hosts: dict[str, Host], ips: list[str], timeout: float = 2.5) -> None:
    """Add `tls_subject` evidence for hosts in `ips` that have an HTTPS port open."""
    loop = asyncio.get_running_loop()
    jobs = []
    for ip in ips:
        open_ports = {int(p) for p in hosts[ip].values("open_port")}
        port = next((p for p in TLS_PORTS if p in open_ports), None)
        if port:
            jobs.append((ip, port, loop.run_in_executor(None, _tls_names_blocking, ip, port, timeout)))
    if not jobs:
        return
    results = await asyncio.gather(*(j for _, _, j in jobs), return_exceptions=True)
    for (ip, port, _), names in zip(jobs, results):
        if isinstance(names, list):
            for name in names:
                hosts[ip].add("tls", "tls_subject", name, port=port)
