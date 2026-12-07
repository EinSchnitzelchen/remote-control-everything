"""SSDP M-SEARCH with a plain UDP socket, then fetch each device description XML."""
from __future__ import annotations

import asyncio
import ipaddress
import socket
import xml.etree.ElementTree as ET

from ..models import Host
from ..http import client as http_client

MCAST = ("239.255.255.250", 1900)
_MSEARCH = (
    "M-SEARCH * HTTP/1.1\r\n"
    "HOST: 239.255.255.250:1900\r\n"
    'MAN: "ssdp:discover"\r\n'
    "MX: 2\r\n"
    "ST: ssdp:all\r\n\r\n"
).encode()

_DESC_FIELDS = ("friendlyName", "manufacturer", "modelName", "modelDescription", "deviceType",
                "modelNumber", "serialNumber", "UDN", "presentationURL")


def _parse_headers(data: bytes) -> dict[str, str]:
    headers: dict[str, str] = {}
    for line in data.decode(errors="replace").split("\r\n")[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return headers


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def parse_description(xml_text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out
    dev = next((el for el in root.iter() if _strip_ns(el.tag) == "device"), None)
    if dev is None:
        return out
    for child in dev:
        tag = _strip_ns(child.tag)
        if tag in _DESC_FIELDS:
            out[tag] = (child.text or "").strip()
    services = [el.text.strip() for el in dev.iter() if _strip_ns(el.tag) == "serviceType" and el.text]
    if services:
        out["services"] = ";".join(services)
    return out


async def _fetch(url: str, timeout: float = 3.0) -> str | None:
    try:
        import httpx
        async with http_client(plain=True, timeout=timeout, follow_redirects=True) as client:
            r = await client.get(url, headers={"User-Agent": "rce/0.1"})
            if r.status_code == 200 and len(r.content) < 512_000:
                return r.text
    except Exception:
        return None
    return None


async def run(ctx, hosts: dict[str, Host], budget: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    try:
        sock.bind((ctx.local_ip, 0))
    except OSError:
        sock.bind(("", 0))
    sock.setblocking(False)
    responses: dict[tuple[str, str], dict[str, str]] = {}
    try:
        for _ in range(2):
            sock.sendto(_MSEARCH, MCAST)
            await asyncio.sleep(0.2)
        end = loop.time() + budget
        while loop.time() < end:
            try:
                data, addr = await asyncio.wait_for(
                    loop.sock_recvfrom(sock, 65535), timeout=max(0.05, end - loop.time()))
            except (asyncio.TimeoutError, OSError):
                break
            headers = _parse_headers(data)
            ip = addr[0]
            try:
                if ipaddress.ip_address(ip) not in ctx.network:
                    continue
            except ValueError:
                continue
            key = (ip, headers.get("location", ""))
            responses.setdefault(key, headers)
            h = hosts.setdefault(ip, Host(ip=ip))
            h.alive = True
            if st := headers.get("st"):
                h.add("ssdp", "st", st, usn=headers.get("usn", ""), server=headers.get("server", ""))
            if server := headers.get("server"):
                h.add("ssdp", "server", server)
    finally:
        sock.close()

    locations = {loc: ip for (ip, loc) in responses if loc}
    texts = await asyncio.gather(*(_fetch(loc) for loc in locations), return_exceptions=True)
    for (loc, ip), text in zip(locations.items(), texts):
        if not isinstance(text, str):
            continue
        desc = parse_description(text)
        if not desc:
            continue
        h = hosts[ip]
        for k in ("friendlyName", "manufacturer", "modelName", "modelDescription", "deviceType", "modelNumber"):
            if desc.get(k):
                h.add("ssdp", k, desc[k], location=loc)
        for s in desc.get("services", "").split(";"):
            if s:
                h.add("ssdp", "service", s)
        if desc.get("friendlyName") and desc["friendlyName"] not in h.hostnames:
            h.hostnames.append(desc["friendlyName"])
