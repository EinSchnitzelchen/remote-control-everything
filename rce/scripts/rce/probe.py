"""`rce probe <device> ...`: look at what a device offers over open, documented, unauthenticated
protocols. This is the toolkit for devices rce has no adapter for (or whose adapter fails):

    ports                 which well-known device ports are open
    mdns                  the TXT records the device announced
    upnp                  UPnP description: services and their actions with arguments
    upnp-call S A [k=v]   invoke one UPnP action (state-changing ones need --yes)
    dial                  DIAL app launcher: which apps the device knows and their state
    http PORT PATH        one HTTP GET, body truncated

Limits by design: only devices from the inventory (i.e. found on the user's own network), only
GET requests and standard UPnP/DIAL calls, never credentials. A 401/403 answer is the end of
the road for probing; the way forward is the device's official pairing.
"""
from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import urljoin
from xml.sax.saxutils import escape

from .models import Device

READ_ONLY_ACTION = re.compile(r"^(X_)?(Get|List|Browse|Search|Query|Is|Has)", re.I)
DIAL_APPS = ["YouTube", "Netflix", "AmazonInstantVideo", "Disney", "Spotify", "Plex", "Twitch", "com.spotify.Spotify.TVv2"]
MAX_BODY = 2000


def _strip(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def _child_text(el: ET.Element, name: str) -> str | None:
    for c in el:
        if _strip(c.tag) == name:
            return (c.text or "").strip()
    return None


async def _get(url: str, timeout: float = 5.0):
    import httpx
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        return await client.get(url, headers={"User-Agent": "rce-probe/0.1"})


def _auth_stop(status: int) -> dict[str, Any] | None:
    if status in (401, 403):
        return {"ok": False, "message": f"the device answered HTTP {status}: this interface needs authorisation",
                "hint": "Stop probing here. Use the device's official pairing or its vendor's app; "
                        "rce does not try passwords."}
    return None


# ---- ports / mdns ---------------------------------------------------------------------------
async def ports(dev: Device) -> dict[str, Any]:
    from .discovery.portprobe import SIGNATURE_PORTS, _probe
    sem = asyncio.Semaphore(64)
    results = await asyncio.gather(*(_probe(dev.ip, p, sem, 1.2) for p in SIGNATURE_PORTS))
    open_ports = [{"port": p, "usually": SIGNATURE_PORTS[p]} for p, ok in zip(SIGNATURE_PORTS, results) if ok]
    return {"ok": True, "message": f"{len(open_ports)} of {len(SIGNATURE_PORTS)} well-known device ports are open",
            "data": {"open": open_ports}}


async def mdns(dev: Device) -> dict[str, Any]:
    records = dev.extra.get("mdns") or {}
    if not records:
        return {"ok": True, "message": "the device announced no mDNS services in the last scan",
                "hint": "Run `rce discover --budget 10` to listen longer.", "data": {"services": dev.services}}
    return {"ok": True, "message": f"{len(records)} mDNS service(s)", "data": {"txt": records}}


# ---- UPnP -------------------------------------------------------------------------------------
async def _location(dev: Device) -> str | None:
    loc = dev.extra.get("ssdp_location")
    if loc:
        return loc
    loop = asyncio.get_running_loop()
    found: asyncio.Future = loop.create_future()

    class Proto(asyncio.DatagramProtocol):
        def datagram_received(self, data, addr):
            m = re.search(rb"(?im)^location:\s*(\S+)", data)
            if m and not found.done():
                found.set_result(m.group(1).decode(errors="replace"))

    try:
        transport, _ = await loop.create_datagram_endpoint(Proto, local_addr=("0.0.0.0", 0))
    except OSError:
        return None
    try:
        msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
               "MX: 1\r\nST: upnp:rootdevice\r\n\r\n").encode()
        transport.sendto(msg, (dev.ip, 1900))      # unicast to the device only
        return await asyncio.wait_for(found, 3)
    except Exception:
        return None
    finally:
        transport.close()


async def _describe(dev: Device) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    loc = await _location(dev)
    if not loc:
        return None, {"ok": False, "message": "no UPnP description found for this device",
                      "hint": "It did not answer an SSDP search. Not every device speaks UPnP; try `probe ports`."}
    try:
        r = await _get(loc)
    except Exception as exc:
        return None, {"ok": False, "message": f"could not fetch {loc} ({type(exc).__name__})",
                      "hint": "The device may be off; `rce diagnose` tells."}
    stop = _auth_stop(r.status_code)
    if stop:
        return None, stop
    try:
        root = ET.fromstring(r.text)
    except ET.ParseError:
        return None, {"ok": False, "message": "the description is not valid XML",
                      "hint": "This is not a UPnP device description."}
    info: dict[str, Any] = {"location": loc, "services": [], "application_url": r.headers.get("Application-URL")}
    device = next((el for el in root.iter() if _strip(el.tag) == "device"), None)
    if device is not None:
        for key in ("friendlyName", "manufacturer", "modelName", "modelNumber", "deviceType"):
            info[key] = _child_text(device, key)
    for svc in (el for el in root.iter() if _strip(el.tag) == "service"):
        info["services"].append({
            "type": _child_text(svc, "serviceType"), "id": _child_text(svc, "serviceId"),
            "control_url": urljoin(loc, _child_text(svc, "controlURL") or ""),
            "scpd_url": urljoin(loc, _child_text(svc, "SCPDURL") or ""),
        })
    return info, None


async def _actions(scpd_url: str) -> list[dict[str, Any]]:
    try:
        r = await _get(scpd_url)
        root = ET.fromstring(r.text)
    except Exception:
        return []
    out = []
    for act in (el for el in root.iter() if _strip(el.tag) == "action"):
        name = _child_text(act, "name")
        ins, outs = [], []
        for arg in (el for el in act.iter() if _strip(el.tag) == "argument"):
            (ins if (_child_text(arg, "direction") or "").lower() == "in" else outs).append(_child_text(arg, "name"))
        out.append({"name": name, "in": ins, "out": outs, "read_only": bool(READ_ONLY_ACTION.match(name or ""))})
    return out


async def upnp(dev: Device) -> dict[str, Any]:
    info, err = await _describe(dev)
    if err:
        return err
    lists = await asyncio.gather(*(_actions(s["scpd_url"]) for s in info["services"]))
    for svc, actions in zip(info["services"], lists):
        svc["actions"] = actions
    total = sum(len(a) for a in lists)
    return {"ok": True, "message": f"{len(info['services'])} UPnP service(s), {total} action(s)", "data": info,
            "hint": "Call one with: rce probe <device> upnp-call <service-id-or-type-fragment> <Action> [Name=value ...]"}


def needs_confirmation(action: str) -> bool:
    return not READ_ONLY_ACTION.match(action)


async def upnp_call(dev: Device, service: str, action: str, params: dict[str, str]) -> dict[str, Any]:
    info, err = await _describe(dev)
    if err:
        return err
    svc = next((s for s in info["services"]
                if service.lower() in (s["type"] or "").lower() or service.lower() in (s["id"] or "").lower()), None)
    if svc is None:
        return {"ok": False, "message": f"no service matches '{service}'",
                "hint": "services: " + ", ".join((s["id"] or s["type"] or "?") for s in info["services"])}
    known = await _actions(svc["scpd_url"])
    spec = next((a for a in known if (a["name"] or "").lower() == action.lower()), None)
    if known and spec is None:
        return {"ok": False, "message": f"service has no action '{action}'",
                "hint": "actions: " + ", ".join(a["name"] for a in known)}
    name = spec["name"] if spec else action
    args = "".join(f"<{escape(k)}>{escape(str(v))}</{escape(k)}>" for k, v in params.items())
    body = ('<?xml version="1.0" encoding="utf-8"?>'
            '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:{name} xmlns:u="{svc["type"]}">{args}</u:{name}></s:Body></s:Envelope>')
    import httpx
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            r = await client.post(svc["control_url"], content=body.encode(), headers={
                "Content-Type": 'text/xml; charset="utf-8"', "SOAPACTION": f'"{svc["type"]}#{name}"'})
    except Exception as exc:
        return {"ok": False, "message": f"call failed ({type(exc).__name__})", "hint": "Is the device still on?"}
    stop = _auth_stop(r.status_code)
    if stop:
        return stop
    values: dict[str, str] = {}
    fault = None
    try:
        root = ET.fromstring(r.text)
        for el in root.iter():
            tag = _strip(el.tag)
            if tag == "errorDescription" or tag == "errorCode":
                fault = (fault or "") + f"{tag}={(el.text or '').strip()} "
            elif spec and tag in spec["out"]:
                values[tag] = (el.text or "").strip()
    except ET.ParseError:
        pass
    if r.status_code >= 400 or fault:
        return {"ok": False, "message": f"the device rejected {name}: {(fault or f'HTTP {r.status_code}').strip()}",
                "hint": f"expected arguments: {', '.join(spec['in']) if spec else 'unknown'}"}
    return {"ok": True, "message": f"{name} ok", "data": {"out": values, "service": svc["type"]}}


# ---- DIAL -------------------------------------------------------------------------------------
async def dial(dev: Device) -> dict[str, Any]:
    info, err = await _describe(dev)
    base = info.get("application_url") if info else None
    if not base:
        for port in (8008, 56789, 8060, 8080):       # Cast, Vestel, Roku, generic
            try:
                r = await _get(f"http://{dev.ip}:{port}/apps/YouTube", timeout=2.5)
            except Exception:
                continue
            if r.status_code in (200, 404) and ("<service" in r.text or r.status_code == 404):
                base = f"http://{dev.ip}:{port}/apps/"
                break
    if not base:
        return {"ok": False, "message": "no DIAL app launcher found",
                "hint": "DIAL lives on TVs and streaming boxes; this device does not seem to offer it."}
    if not base.endswith("/"):
        base += "/"
    apps = {}
    for name in DIAL_APPS:
        try:
            r = await _get(base + name, timeout=3)
        except Exception as exc:
            apps[name] = f"error {type(exc).__name__}"
            continue
        m = re.search(r"<state>([^<]+)</state>", r.text)
        apps[name] = m.group(1) if m else ("not installed" if r.status_code == 404 else f"HTTP {r.status_code}")
    known = {k: v for k, v in apps.items() if v not in ("not installed",) and not v.startswith("error")}
    return {"ok": True, "message": f"DIAL launcher at {base}; {len(known)} known app(s)",
            "data": {"application_url": base, "apps": apps},
            "hint": "An app is started with an empty HTTP POST to <application_url><AppName>."}


# ---- one HTTP GET -----------------------------------------------------------------------------
async def http(dev: Device, port: int, path: str) -> dict[str, Any]:
    if not path.startswith("/"):
        path = "/" + path
    scheme = "https" if port in (443, 8443) else "http"
    import httpx
    try:
        async with httpx.AsyncClient(timeout=5, follow_redirects=False, verify=False) as client:
            r = await client.get(f"{scheme}://{dev.ip}:{port}{path}", headers={"User-Agent": "rce-probe/0.1"})
    except Exception as exc:
        return {"ok": False, "message": f"no answer on port {port} ({type(exc).__name__})",
                "hint": "`rce probe <device> ports` lists the open ports."}
    stop = _auth_stop(r.status_code)
    if stop:
        return stop
    body = r.text[:MAX_BODY]
    return {"ok": True, "message": f"HTTP {r.status_code}, {len(r.content)} bytes",
            "data": {"status": r.status_code, "content_type": r.headers.get("content-type"),
                     "server": r.headers.get("server"), "location": r.headers.get("location"),
                     "body": body, "truncated": len(r.text) > MAX_BODY}}
