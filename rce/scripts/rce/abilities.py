"""What a device can do, found out from the device itself.

Not from the maker's documentation: every entry comes from something the device said or answered
on the network, and names that source.

    announcement   what it broadcasts about itself (mDNS records, SSDP)
    description    its own UPnP description: services and their actions
    apps           its DIAL app list
    interface      open ports, web pages and status pages the survey found
    heard          what it sent while rce listened
    capture        who it talked to while the router recorded
    control        an rce adapter, confirmed by a reading status query where that is possible
    readings       values its panel reads

Everything here reads. Stored per device in `extra["abilities"]`.
"""
from __future__ import annotations

import asyncio
from typing import Any

from .inventory import Inventory, now_iso
from .models import Device

DIAL_PORTS = {8008, 8060, 56789}
MAX_ENTRIES = 60


def _entry(what: str, source: str, **detail: Any) -> dict[str, Any]:
    return {"what": what, "source": source, **{k: v for k, v in detail.items() if v not in (None, [], {}, "")}}


def from_announcements(dev: Device) -> list[dict[str, Any]]:
    out = []
    for stype, props in (dev.extra.get("mdns") or {}).items():
        facts = {k: v for k, v in props.items() if not k.startswith("_") and v and len(str(v)) <= 80}
        service = stype.rstrip(".").removesuffix(".local")
        out.append(_entry(f"announces the service {service}" + (f" on port {props['_port']}" if props.get("_port") else ""),
                          "announcement", says=dict(list(facts.items())[:10])))
    for service in dev.services:
        if service.startswith("urn:") and "service:" in service:
            out.append(_entry(f"offers the UPnP service {service.split(':')[-2]}", "announcement"))
    return out


def from_survey(dev: Device) -> list[dict[str, Any]]:
    out = []
    for way in (dev.extra.get("survey") or {}).get("ways") or []:
        if way.get("adapter"):
            continue                                  # adapters are listed under "control"
        out.append(_entry(way["way"], "interface", state=way.get("state"), port=way.get("port"), says=way.get("detail")))
    return out


def from_traffic(dev: Device) -> list[dict[str, Any]]:
    traffic = dev.extra.get("traffic") or {}
    out = [_entry(e["summary"], "heard", protocol=e.get("proto"), says=e.get("fields"))
           for e in (traffic.get("heard") or [])[:8]]
    capture = traffic.get("capture") or {}
    hosts = sorted({p.get("name") or p["address"] for p in capture.get("remote") or []})
    if hosts:
        out.append(_entry(f"talks to {len(hosts)} host(s) on the internet", "capture", hosts=hosts[:12]))
    for plain in (capture.get("plain") or [])[:6]:
        out.append(_entry(f"sends readable {plain['proto']}: {plain['what']}", "capture", to=plain.get("to"), port=plain.get("port")))
    for port in (capture.get("listening") or [])[:6]:
        out.append(_entry(f"accepts connections on port {port['port']}", "capture"))
    return out


async def from_description(dev: Device) -> list[dict[str, Any]]:
    """The device's own UPnP description, if it has one."""
    if not dev.extra.get("ssdp_location") and not any("upnp" in s or s.startswith("urn:") for s in dev.services):
        return []
    from . import probe
    try:
        res = await asyncio.wait_for(probe.upnp(dev), 10)
    except Exception:
        return []
    out = []
    for service in (res.get("data") or {}).get("services", []) if res.get("ok") else []:
        actions = [a["name"] for a in service.get("actions") or [] if a.get("name")]
        if actions:
            name = (service.get("type") or "").split(":")[-2] if ":" in (service.get("type") or "") else service.get("type")
            reading = [a["name"] for a in service["actions"] if a.get("read_only")]
            out.append(_entry(f"UPnP {name}: {len(actions)} action(s)", "description", actions=actions[:40],
                              reading_only=reading[:20]))
    return out


async def from_apps(dev: Device) -> list[dict[str, Any]]:
    if not (set(dev.open_ports) & DIAL_PORTS or any("dial" in s for s in dev.services)):
        return []
    from . import probe
    try:
        res = await asyncio.wait_for(probe.dial(dev), 12)
    except Exception:
        return []
    apps = {k: v for k, v in ((res.get("data") or {}).get("apps") or {}).items()
            if v != "not installed" and not str(v).startswith(("error", "HTTP"))} if res.get("ok") else {}
    return [_entry(f"starts apps over DIAL: {', '.join(sorted(apps))}", "apps", states=apps)] if apps else []


def from_control(dev: Device, inv: Inventory, runtime=None) -> list[dict[str, Any]]:
    """rce's adapters for this device. A ready adapter is asked for its status once: an answer
    confirms that the route works, and what it returns is listed."""
    from . import api
    out = []
    try:
        report = api.capabilities(dev, inv)
    except Exception:
        return out
    for adapter in report["adapters"]:
        actions = [a["name"] for a in adapter.get("actions") or []]
        if not actions:
            continue
        label = adapter.get("label") or adapter["adapter"]
        if adapter.get("ready") and "status" in actions and dev.alive:
            try:
                status = api.status(dev, inv, adapter["adapter"], runtime=runtime)
            except Exception as exc:
                status = {"ok": False, "message": type(exc).__name__}
            if status.get("ok"):
                out.append(_entry(f"controllable through {label}", "control", confirmed=True, actions=actions,
                                  reports=sorted((status.get("data") or {}).keys())[:20]))
                continue
            out.append(_entry(f"control through {label} did not answer", "control", confirmed=False, actions=actions,
                              says=status.get("message")))
            continue
        why = "needs the user's agreement to a vendor cloud" if (adapter.get("cloud") or {}).get("use") == "control" \
            and not (adapter.get("cloud") or {}).get("consented") else \
            "needs pairing" if adapter.get("paired") is False else \
            "needs a login" if adapter.get("logged_in") is False else \
            "packages not installed" if adapter.get("missing_package") else "not confirmed"
        out.append(_entry(f"controllable through {label} ({why})", "control", confirmed=False, actions=actions))
    return out


def from_readings(dev: Device, inv: Inventory, runtime=None) -> list[dict[str, Any]]:
    from . import panels
    if not panels.has_panel(dev) or not dev.alive:
        return []
    try:
        panel = panels.read(dev, inv, runtime=runtime)
    except Exception:
        return []
    values = [f"{r.get('label', r['key'])}: {r['value']}{' ' + r['unit'] if r.get('unit') else ''}"
              for r in panel.get("readings") or [] if r.get("value") is not None]
    return [_entry(f"readable values: {len(values)}", "readings", values=values[:20])] if values else []


def collect(dev: Device, inv: Inventory, runtime=None) -> dict[str, Any]:
    """Gather everything for one device and store it."""
    async def probes() -> list[list[dict[str, Any]]]:
        if not dev.alive:
            return [[], []]
        return list(await asyncio.gather(from_description(dev), from_apps(dev)))
    try:
        described, apps = asyncio.run(probes())
    except Exception:
        described, apps = [], []
    entries = (from_control(dev, inv, runtime) + from_readings(dev, inv, runtime) + described + apps
               + from_announcements(dev) + from_survey(dev) + from_traffic(dev))[:MAX_ENTRIES]
    sources = sorted({e["source"] for e in entries})
    confirmed = [e for e in entries if e.get("confirmed")]
    if confirmed:
        summary = f"{confirmed[0]['what']}; {len(entries)} finding(s) from {', '.join(sources)}"
    elif entries:
        summary = f"{len(entries)} finding(s) from {', '.join(sources)}"
    elif not dev.alive:
        summary = "the device is off or asleep: nothing could be asked"
    else:
        summary = ("the device reveals nothing: it announces nothing, accepts no connection and was not seen "
                   "sending anything readable")
    result = {"at": now_iso(), "summary": summary, "entries": entries}
    dev.extra["abilities"] = result
    inv.devices[dev.id] = dev
    return result
