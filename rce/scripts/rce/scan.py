"""Orchestrates one network scan: discovery sources in parallel, then identification."""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from . import identify as ident_mod
from . import netinfo, oui
from .discovery import arp_table, fritz_tr064, mdns, names, ping_sweep, portprobe, quiet, ssdp
from .inventory import Inventory, now_iso
from .models import Device, Host


_HEXISH = re.compile(r"^[0-9a-f\-:_]{12,}$", re.I)
_SKIP_FRIENDLY = ("mediaserver", "internetgatewaydevice", "wanconnectiondevice", "landevice")


def _looks_like_name(text: str | None) -> bool:
    if not text:
        return False
    t = text.strip()
    if len(t) > 48 or _HEXISH.match(t.replace(" ", "")):
        return False
    if t.lower().startswith(("_", "uuid:")) or "._" in t or re.match(r"^[0-9A-Fa-f]{12,}", t):
        return False
    letters = sum(c.isalpha() for c in t)
    return letters >= 2 and letters >= len(t) * 0.3


def _display_name(host: Host, label: str) -> str:
    fritz = host.first("host", "fritz")
    if fritz:
        return fritz
    if host.is_gateway and host.first("modelName"):
        return host.first("modelName")
    friendlies = [f for f in host.values("friendlyName") if _looks_like_name(f)
                  and not any(k in f.lower() for k in _SKIP_FRIENDLY)]
    if friendlies:
        return min(friendlies, key=len)
    for det in host.details("service_type"):
        inst = det.get("instance")
        if _looks_like_name(inst):
            return inst
    for hn in host.hostnames:
        short = hn.split(".")[0]
        if _looks_like_name(short) and short.lower() not in ("localhost", "linux", "android", "none"):
            return short
    suffix = host.ip.rsplit(".", 1)[-1]
    if host.vendor:
        words = host.vendor.split()
        short_vendor = " ".join(words[:2]).rstrip(".,")
        if words[0].lower() in label.lower():
            return f"{label} {suffix}"
        if "unknown" in label.lower():
            return f"{short_vendor} device {suffix}"
        return f"{short_vendor} {label} {suffix}"
    return f"{label} {suffix}"


def _controllable(identification, host: Host) -> str:
    if not identification.adapters or identification.adapters == ["wol"] and not host.mac:
        return "no"
    if identification.needs_login:
        return "login"
    if identification.needs_pairing:
        return "pairing"
    return "yes"


def build_device(host: Host, inv: Inventory) -> Device:
    identification = ident_mod.identify(host)
    name = _display_name(host, identification.label)
    dev_id = inv.unique_id(name, host.mac)
    services = sorted(set(host.values("service_type") + host.values("st")))
    ports = sorted({int(p) for p in host.values("open_port")})
    extra: dict = {"mac_randomized": host.mac_randomized, "is_gateway": host.is_gateway}
    locations = [d.get("location") for d in host.details("friendlyName") + host.details("modelName") if d.get("location")]
    if locations:
        extra["ssdp_location"] = locations[0]
    mdns_props = {}
    for det, stype in zip(host.details("service_type"), host.values("service_type")):
        if det.get("props") or det.get("port"):
            props = {k: v for k, v in (det.get("props") or {}).items() if len(v) < 400}
            if det.get("port"):
                props["_port"] = str(det["port"])
            if det.get("instance"):
                props["_instance"] = str(det["instance"])
            mdns_props[stype] = props
    if mdns_props:
        extra["mdns"] = mdns_props
    return Device(
        id=dev_id, ip=host.ip, mac=host.mac, name=name, vendor=host.vendor,
        device_class=identification.device_class, label=identification.label,
        adapter=identification.adapter, adapters=identification.adapters,
        confidence=identification.confidence, controllable=_controllable(identification, host),
        alive=host.alive, reasons=identification.reasons, note=identification.note,
        hostnames=host.hostnames[:6], services=services[:12], open_ports=ports,
        model=host.first("modelName"), manufacturer=host.first("manufacturer"),
        last_seen=now_iso() if host.alive else None,
        extra=extra,
    )


def other_network(inv: Inventory, gateway_mac: str | None) -> dict[str, Any] | None:
    """Set when this scan ran behind another router than the one the inventory belongs to."""
    known = inv.meta.get("gateway_mac")
    if not gateway_mac or not known or gateway_mac == known or not inv.devices:
        return None
    return {"message": "This is a different network than the one this inventory belongs to (another router "
                       "answered as gateway). Nothing was saved.",
            "known_network": inv.meta.get("network"),
            "hint": "Somewhere else (a friend's home, the office): `rce place use <name>` keeps that network's "
                    "devices, pairings and logins apart from home; then scan again. Router replaced at home: "
                    "`rce discover --same-place`."}


async def scan_async(cidr: str | None = None, budget: float = 6.0, use_fritz: bool = True,
                     probe_ports: bool = True, include_offline: bool = False,
                     same_place: bool = False) -> tuple[list[Device], dict[str, Any]]:
    t0 = time.perf_counter()
    ctx = netinfo.detect(cidr)
    hosts: dict[str, Host] = {}
    arp_table.apply(hosts, ctx.network)

    tasks = {
        "ping": ping_sweep.run(ctx, hosts, budget=budget),
        "mdns": mdns.run(ctx, hosts, budget=min(budget, 5.0)),
        "ssdp": ssdp.run(ctx, hosts, budget=min(budget, 3.5)),
    }
    if use_fritz:
        tasks["fritz"] = fritz_tr064.run(ctx, hosts, budget=budget + 2)
    results = await asyncio.gather(*tasks.values(), return_exceptions=True)
    status = {k: (r if isinstance(r, str) else ("error: " + type(r).__name__ if isinstance(r, Exception) else "ok"))
              for k, r in zip(tasks, results)}

    arp_table.apply(hosts, ctx.network)   # ping filled the neighbour cache
    if ctx.gateway and ctx.gateway in hosts:
        hosts[ctx.gateway].is_gateway = True
        hosts[ctx.gateway].alive = True
    if ctx.local_ip in hosts:
        hosts[ctx.local_ip].add("local", "self", "true")

    # devices that answer ARP or TCP but not ping, and names from the router's DNS and NetBIOS
    try:
        status["quiet"] = f"{await asyncio.wait_for(quiet.run(hosts, ctx.network, skip={ctx.local_ip}), 14)} found without ping"
    except Exception as exc:
        status["quiet"] = f"error: {type(exc).__name__}"
    try:
        got = await asyncio.wait_for(names.run(hosts, ctx.gateway), 5)
        status["names"] = f"{got['dns']} from the router's DNS, {got['netbios']} from NetBIOS"
    except Exception as exc:
        status["names"] = f"error: {type(exc).__name__}"

    if probe_ports:
        alive = [ip for ip, h in hosts.items() if h.alive and ip != ctx.local_ip]
        try:
            await portprobe.run(ctx, hosts, budget=3.0, only_ips=alive)
            status["ports"] = f"{len(alive)} hosts probed"
            # hosts that announced nothing: their HTTPS certificate may still say what they are
            unannounced = [ip for ip in alive if not hosts[ip].values("service_type") and not hosts[ip].values("st")]
            await asyncio.wait_for(portprobe.tls_subjects(hosts, unannounced), timeout=8)
        except Exception as exc:
            status["ports"] = f"error: {type(exc).__name__}"

    # a router often answers on more than one address; those are not further devices
    router_mac = hosts[ctx.gateway].mac if ctx.gateway and ctx.gateway in hosts else None
    for ip in [ip for ip, h in hosts.items() if router_mac and h.mac == router_mac and ip != ctx.gateway]:
        del hosts[ip]

    for h in hosts.values():
        if h.mac and not h.mac_randomized:
            h.vendor = oui.vendor(h.mac)

    inv = Inventory()
    gateway_mac = hosts[ctx.gateway].mac if ctx.gateway and ctx.gateway in hosts else None
    foreign = None if (same_place or cidr) else other_network(inv, gateway_mac)
    devices: list[Device] = []
    for ip in sorted(hosts, key=lambda s: tuple(int(x) for x in s.split("."))):
        h = hosts[ip]
        if ip == ctx.local_ip:
            continue
        if not h.alive and not include_offline:
            continue
        dev = build_device(h, inv)
        devices.append(dev if foreign else inv.merge(dev))
    if foreign:
        # another network: show what is here, keep the inventory (and its logins) out of it
        return devices, {"network": str(ctx.network), "local_ip": ctx.local_ip, "gateway": ctx.gateway,
                         "interface": ctx.interface, "duration_s": round(time.perf_counter() - t0, 1),
                         "sources": status, "hosts_seen": len(hosts), "warnings": [], "other_network": foreign}
    if gateway_mac and not cidr:
        inv.meta["gateway_mac"] = gateway_mac
    # Devices we knew but did not hear from are asleep, not gone: keep them, marked offline,
    # so the user can still wake them.
    seen_ids = {d.id for d in devices}
    offline: list[Device] = []
    for dev in inv.devices.values():
        if dev.id not in seen_ids:
            dev.alive = False
            offline.append(dev)
    inv.mark_seen([d.id for d in devices] + [d.id for d in offline])
    if include_offline:
        devices.extend(offline)
    inv.meta["network"] = str(ctx.network)
    inv.save()

    meta = {
        "network": str(ctx.network), "local_ip": ctx.local_ip, "gateway": ctx.gateway,
        "interface": ctx.interface, "duration_s": round(time.perf_counter() - t0, 1),
        "sources": status, "fritz": status.get("fritz"), "hosts_seen": len(hosts),
        "found_ping": sum(1 for h in hosts.values() if any(e.source == "ping" for e in h.evidence)),
        "found_mdns": sum(1 for h in hosts.values() if any(e.source == "mdns" for e in h.evidence)),
        "found_ssdp": sum(1 for h in hosts.values() if any(e.source == "ssdp" for e in h.evidence)),
        "found_quiet": sum(1 for h in hosts.values() if any(e.kind == "alive" and e.source in ("arp", "tcp") for e in h.evidence)),
        "not_answering": sorted(ip for ip, h in hosts.items() if h.mac and not h.alive),
    }
    try:                                    # things that explain a thin scan: VPN, public profile, blocked multicast
        from . import preflight
        meta["warnings"] = preflight.check(scan_meta=meta, devices=devices)
    except Exception:
        meta["warnings"] = []
    return devices, meta


def scan(**kwargs) -> tuple[list[Device], dict[str, Any]]:
    return asyncio.run(scan_async(**kwargs))


async def sweep_async() -> dict[str, Any]:
    """The quick look of `rce check`: who is on the network right now? One datagram per address makes
    the OS ask for each hardware address; the answers are read from the neighbour table. A few
    seconds, finds devices that ignore pings, saves nothing."""
    from .discovery import arp_sweep
    ctx = netinfo.detect()
    present = await arp_sweep.run(ctx)
    gateway_mac = present.get(ctx.gateway) if ctx.gateway else None
    alive = {ip: mac for ip, mac in present.items()
             if ip != ctx.local_ip and not (gateway_mac and mac == gateway_mac and ip != ctx.gateway)}
    return {"alive": alive, "gateway": ctx.gateway, "gateway_mac": gateway_mac, "network": str(ctx.network)}


def sweep() -> dict[str, Any]:
    return asyncio.run(sweep_async())
