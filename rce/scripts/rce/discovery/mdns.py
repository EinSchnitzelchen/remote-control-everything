"""mDNS / DNS-SD browse. This is the richest source: devices announce what they are."""
from __future__ import annotations

import asyncio
import ipaddress
from typing import Any

from ..models import Host

# Types we always browse even if the enumeration query misses them.
KNOWN_TYPES = [
    "_googlecast._tcp.local.", "_androidtvremote2._tcp.local.", "_airplay._tcp.local.",
    "_raop._tcp.local.", "_mediaremotetv._tcp.local.", "_companion-link._tcp.local.",
    "_hue._tcp.local.", "_shelly._tcp.local.", "_esphomelib._tcp.local.", "_sonos._tcp.local.",
    "_heos-audio._tcp.local.", "_hap._tcp.local.", "_matter._tcp.local.", "_matterc._udp.local.",
    "_miio._udp.local.", "_amzn-wplay._tcp.local.", "_amzn-alexa._tcp.local.", "_ipp._tcp.local.",
    "_ipps._tcp.local.", "_printer._tcp.local.", "_pdl-datastream._tcp.local.", "_http._tcp.local.",
    "_https._tcp.local.", "_smb._tcp.local.", "_ssh._tcp.local.", "_sftp-ssh._tcp.local.",
    "_workstation._tcp.local.", "_device-info._tcp.local.", "_spotify-connect._tcp.local.",
    "_homekit._tcp.local.", "_adb-tls-connect._tcp.local.", "_rdlink._tcp.local.",
    "_nvstream._tcp.local.", "_octoprint._tcp.local.", "_viziocast._tcp.local.",
    "_lg-smart-device._tcp.local.", "_philipstv._tcp.local.", "_roku._tcp.local.",
]


def _decode_props(props: dict[Any, Any] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in (props or {}).items():
        try:
            key = k.decode() if isinstance(k, bytes) else str(k)
            val = v.decode(errors="replace") if isinstance(v, bytes) else ("" if v is None else str(v))
        except Exception:
            continue
        out[key] = val
    return out


async def run(ctx, hosts: dict[str, Host], budget: float = 5.0) -> None:
    try:
        from zeroconf import ServiceStateChange, ZeroconfServiceTypes
        from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf
    except ImportError:
        return

    aiozc = AsyncZeroconf()
    found: set[tuple[str, str]] = set()
    loop = asyncio.get_running_loop()

    def on_change(zeroconf, service_type, name, state_change):
        if state_change in (ServiceStateChange.Added, ServiceStateChange.Updated):
            found.add((service_type, name))

    try:
        types: set[str] = set(KNOWN_TYPES)
        try:
            enumerated = await loop.run_in_executor(
                None, lambda: ZeroconfServiceTypes.find(zc=aiozc.zeroconf, timeout=min(2.0, budget / 2)))
            types.update(enumerated)
        except Exception:
            pass
        browser = AsyncServiceBrowser(aiozc.zeroconf, sorted(types), handlers=[on_change])
        await asyncio.sleep(budget)
        await browser.async_cancel()

        infos = [(stype, name, AsyncServiceInfo(stype, name)) for stype, name in found]
        # QM: multicast answers reach every mDNS listener on this computer (see adapters/ewelink.py)
        from zeroconf import DNSQuestionType
        await asyncio.gather(*(i.async_request(aiozc.zeroconf, 1500, question_type=DNSQuestionType.QM)
                               for _, _, i in infos),
                             return_exceptions=True)
        for stype, name, info in infos:
            try:
                addrs = info.parsed_addresses()
            except Exception:
                addrs = []
            v4 = [a for a in addrs if ":" not in a]
            if not v4:
                continue
            props = _decode_props(info.properties)
            instance = name[: -len(stype) - 1] if name.endswith("." + stype) else name
            for ip in v4:
                try:
                    if ipaddress.ip_address(ip) not in ctx.network:
                        continue
                except ValueError:
                    continue
                h = hosts.setdefault(ip, Host(ip=ip))
                h.alive = True
                h.add("mdns", "service_type", stype, instance=instance, port=info.port, props=props)
                server = (info.server or "").rstrip(".")
                if server and server not in h.hostnames:
                    h.hostnames.append(server)
                if instance:
                    h.add("mdns", "instance", instance, service_type=stype)
    finally:
        await aiozc.async_close()
