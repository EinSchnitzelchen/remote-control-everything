"""`rce survey`: for every device, look for a way to talk to it.

The scan identifies devices from a short list of signature ports. The survey goes further for one
device or for all of them: a wider port list (or every TCP port with --all-ports), what each open
port says when connected to, what the web server on it is, a few well-known status pages that
answer without a login, plus what the device announced and what a capture showed. The result is a
list of *ways in*, best first, each with its state:

    ready            works now
    readable         answers without a login: values can be read (and shown in a panel)
    needs_pairing    the device's own one-time pairing
    needs_login      the device or its vendor wants a login the user has
    needs_agreement  goes through the vendor's cloud; the user decides
    needs_key        local protocol exists, but only with a key the vendor account hands out
    open             a port is open; nothing known speaks to it yet
    none             no way found

Limits, as everywhere in rce: only devices of the inventory, only connects and GET requests, never
a password, never a guess. An answer of 401/403 is recorded as "needs_login" and left alone.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from . import panels
from .discovery.portprobe import SIGNATURE_PORTS, _probe
from .inventory import Inventory, now_iso
from .models import Device

EXTRA_PORTS: dict[int, str] = {
    21: "ftp", 53: "dns", 81: "http_alt", 139: "netbios", 502: "modbus", 515: "lpd", 548: "afp", 554: "rtsp",
    1502: "modbus_alt", 1883: "mqtt", 2323: "telnet_alt", 3493: "nut_ups", 4840: "opc_ua", 5001: "https_alt",
    5357: "wsd", 5900: "vnc", 6668: "tuya_local", 8000: "http_alt", 8081: "http_alt", 8083: "http_alt",
    8086: "http_alt", 8088: "http_alt", 8089: "http_alt", 8090: "http_alt", 8123: "home_assistant",
    8181: "http_alt", 8200: "dlna_http", 8554: "rtsp_alt", 8883: "mqtt_tls", 8888: "http_alt",
    8889: "luxtronik", 8899: "http_alt", 9000: "http_alt", 9090: "http_alt", 9999: "kasa",
    34567: "dvr", 37777: "dvr", 49152: "upnp_http", 49153: "upnp_http", 50000: "http_alt",
}
WEB_HINT = re.compile(r"http|upnp|rest|dsm|cast_http|roku|vestel|fritz|sonos|plex|home_assistant|samsung_rest|jointspace")
TLS_PORTS = {443, 3001, 5001, 8002, 8443, 8883}
ALL_PORTS_WIDTH = 1024
STATUS_PAGE_PORTS = {80, 8080, 8000, 8081, 8888}      # where the well-known status pages below are looked for

# What a port means as a way in, when no adapter claims the device: (state, what, next step)
PORT_MEANING: dict[str, tuple[str, str, str]] = {
    "modbus": ("readable", "Modbus TCP: registers can be read without a login (heat pumps, inverters, wallboxes, meters)",
               "Find the maker's register list and describe the values in a panel: rce panel <device> set <file>"),
    "modbus_alt": ("readable", "Modbus TCP on port 1502", "As for Modbus: describe the registers in a panel."),
    "mqtt": ("open", "MQTT broker without TLS: devices publish their state here", "Subscribing needs the broker's login, if it has one."),
    "mqtt_tls": ("needs_login", "MQTT broker with TLS", "Needs the broker's login."),
    "rtsp": ("needs_login", "RTSP video stream (camera)", "Needs the camera's own user and password."),
    "rtsp_alt": ("needs_login", "RTSP video stream (camera)", "Needs the camera's own user and password."),
    "ssh": ("needs_login", "SSH", "rce login ssh_host, if this is the user's own computer."),
    "telnet": ("needs_login", "Telnet", "Needs the device's login; rce does not try passwords."),
    "telnet_alt": ("needs_login", "Telnet", "Needs the device's login; rce does not try passwords."),
    "ftp": ("needs_login", "FTP", "Needs the device's login."),
    "vnc": ("needs_login", "VNC remote desktop", "Needs the VNC password."),
    "tuya_local": ("needs_key", "Tuya local protocol", "Every command needs the device's local key from the Tuya account."),
    "luxtronik": ("readable", "Luxtronik heat pump controller (Alpha Innotec, Novelan ...)",
                  "Its binary protocol is documented by the community; an adapter is the way to a panel."),
    "opc_ua": ("open", "OPC UA server (industrial / building automation)", "Usually browsable; no rce adapter yet."),
    "nut_ups": ("readable", "Network UPS Tools: battery state readable", "No rce adapter yet."),
    "home_assistant": ("needs_login", "Home Assistant", "It already controls devices; use its API with a token."),
    "ios_lockdown": ("none", "iOS pairing port", "Phones are listed, not controlled."),
    "jetdirect": ("open", "Raw printing port", "Prints whatever is sent: nothing rce uses."),
    "smb": ("needs_login", "Windows file sharing", "rce login windows_pc, if this is the user's own PC."),
    "rdp": ("needs_login", "Remote Desktop", "rce login windows_pc, if this is the user's own PC."),
    "winrm": ("needs_login", "Windows Remote Management", "rce login windows_pc."),
}

# Status pages that well-known devices answer without a login: (path, test on the parsed JSON, what, next step)
KNOWN_PAGES: list[tuple[str, Any, str, str]] = [
    ("/shelly", lambda j: isinstance(j, dict) and "mac" in j and ("type" in j or "gen" in j),
     "Shelly HTTP API", "This is a Shelly: rce discover again, or use the shelly adapter (--adapter shelly)."),
    ("/cm?cmnd=Status%200", lambda j: isinstance(j, dict) and "Status" in j and "StatusFWR" in j,
     "Tasmota HTTP API", "This is Tasmota: use the tasmota adapter (--adapter tasmota)."),
    ("/json/info", lambda j: isinstance(j, dict) and "leds" in j and "ver" in j,
     "WLED JSON API", "WLED answers /json/state; describe it in a panel or write an adapter."),
    ("/api/v1/data", lambda j: isinstance(j, dict) and any(k in j for k in ("active_power_w", "total_power_import_kwh", "total_liter_m3")),
     "HomeWizard meter API", "Power and energy are in /api/v1/data: describe them in a panel."),
    ("/solar_api/v1/GetAPIVersion.cgi", lambda j: isinstance(j, dict) and "APIVersion" in j,
     "Fronius Solar API", "Readings are in /solar_api/v1/GetPowerFlowRealtimeData.fcgi: describe them in a panel."),
    ("/api/status", lambda j: isinstance(j, dict) and "car" in j and ("amp" in j or "nrg" in j),
     "go-eCharger API", "Charging state and power are in /api/status: describe them in a panel."),
    ("/report", lambda j: isinstance(j, dict) and "relay" in j and "power" in j,
     "myStrom switch API", "Power is in /report: describe it in a panel."),
    ("/status", lambda j: isinstance(j, dict) and "car" in j and "amp" in j,
     "go-eCharger API (v1)", "Charging state is in /status: describe it in a panel."),
]


async def _banner(ip: str, port: int, timeout: float = 0.9) -> str | None:
    """What the service says first, if it speaks first (SSH, FTP, some IoT ports)."""
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout)
    except Exception:
        return None
    try:
        data = await asyncio.wait_for(reader.read(120), timeout)
    except Exception:
        data = b""
    finally:
        writer.close()
    if not data:
        return None
    text = "".join(chr(b) if 32 <= b < 127 else "." for b in data).strip(".")
    return text[:100] if sum(c.isalnum() for c in text) >= 4 else data[:24].hex()


async def _web(ip: str, port: int) -> dict[str, Any] | None:
    """GET / on a port; http first unless the port is a TLS port."""
    import httpx
    schemes = ("https", "http") if port in TLS_PORTS else ("http", "https")
    for scheme in schemes:
        try:
            async with httpx.AsyncClient(timeout=4, verify=False, follow_redirects=False) as client:
                r = await client.get(f"{scheme}://{ip}:{port}/", headers={"User-Agent": "rce-survey/0.1"})
        except Exception:
            continue
        title = re.search(r"<title[^>]*>([^<]{1,80})", r.text or "", re.I)
        return {"port": port, "scheme": scheme, "status": r.status_code, "server": r.headers.get("server"),
                "title": title.group(1).strip() if title else None,
                "auth": (r.headers.get("www-authenticate") or "")[:80] or None,
                "location": r.headers.get("location")}
    return None


async def _known_pages(ip: str, port: int, scheme: str) -> list[dict[str, Any]]:
    import httpx
    hits: list[dict[str, Any]] = []

    async def one(path: str, test, what: str, nxt: str) -> None:
        try:
            async with httpx.AsyncClient(timeout=3, verify=False, follow_redirects=False) as client:
                r = await client.get(f"{scheme}://{ip}:{port}{path}", headers={"User-Agent": "rce-survey/0.1"})
            if r.status_code == 200 and test(json.loads(r.text)):
                hits.append({"port": port, "path": path.split("?")[0], "what": what, "next": nxt})
        except Exception:
            pass
    await asyncio.gather(*(one(*page) for page in KNOWN_PAGES))
    return hits


def _adapter_ways(dev: Device, inv: Inventory) -> list[dict[str, Any]]:
    from . import api
    ways = []
    try:
        report = api.capabilities(dev, inv)
    except Exception:
        return ways
    for a in report["adapters"]:
        if not a.get("available", True) and not a.get("missing_package"):
            continue
        cloud = a.get("cloud") or {}
        via_cloud = cloud.get("use") == "control"
        if a.get("ready"):
            state = "ready"
        elif via_cloud and not cloud.get("consented"):
            state = "needs_agreement"
        elif a.get("needs_pairing") and a.get("paired") is False:
            state = "needs_pairing"
        elif a.get("needs_login") and a.get("logged_in") is False:
            state = "needs_login"
        elif a.get("missing_package"):
            state = "needs_setup"
        else:
            state = "ready"
        nxt = a.get("next_step") or (a.get("install") if a.get("missing_package") else None)
        ways.append({"way": a.get("label") or a["adapter"], "adapter": a["adapter"], "state": state,
                     "via": f"{cloud.get('provider')} cloud" if via_cloud else "local network",
                     "detail": f"{len(a.get('actions') or [])} action(s)", "next": nxt})
    return ways


ORDER = {"ready": 0, "readable": 1, "needs_pairing": 2, "needs_login": 3, "needs_setup": 3, "needs_agreement": 4,
         "needs_key": 5, "open": 6, "none": 9}


async def survey_async(dev: Device, inv: Inventory, all_ports: bool = False) -> dict[str, Any]:
    labels = {**EXTRA_PORTS, **SIGNATURE_PORTS}
    # The labelled ports are always asked gently first: a small device answers a handful of connects
    # but not a thousand at once, and these are the ports that matter most.
    known = sorted(labels)
    sem = asyncio.Semaphore(96)
    results = await asyncio.gather(*(_probe(dev.ip, p, sem, 1.2) for p in known))
    open_ports = [p for p, ok in zip(known, results) if ok]
    targets = known
    if all_ports:
        # Every other port of a device that drops what it does not want: each attempt waits for its
        # timeout, so the width decides the duration. 1024 at a time with 1 s each is about a minute.
        rest = [p for p in range(1, 65536) if p not in labels]
        wide = asyncio.Semaphore(ALL_PORTS_WIDTH)
        results = await asyncio.gather(*(_probe(dev.ip, p, wide, 1.0) for p in rest))
        open_ports = sorted(open_ports + [p for p, ok in zip(rest, results) if ok])
        targets = range(1, 65536)
    reachable = bool(open_ports)

    web_ports = [p for p in open_ports if WEB_HINT.search(labels.get(p, "")) or p not in labels][:10]
    other = [p for p in open_ports if p not in web_ports][:12]
    webs = [w for w in await asyncio.gather(*(_web(dev.ip, p) for p in web_ports)) if w]
    banners = dict(zip(other, await asyncio.gather(*(_banner(dev.ip, p) for p in other))))
    pages: list[dict[str, Any]] = []
    # a server that asked for a login on / is left alone: no further pages are tried on it
    plain = [w for w in webs if w["status"] < 400 and w["port"] in STATUS_PAGE_PORTS]
    ways = _adapter_ways(dev, inv)
    if plain and not any(w["state"] == "ready" for w in ways):
        for group in await asyncio.gather(*(_known_pages(dev.ip, w["port"], w["scheme"]) for w in plain[:2])):
            pages.extend(group)

    spec, origin = panels.spec_for(dev)
    if spec:
        ways.append({"way": f"Readings panel ({spec.get('title') or 'values'})", "state": "readable",
                     "via": "local network", "detail": origin, "next": f"rce panel {dev.id}"})
    for hit in pages:
        ways.append({"way": hit["what"], "state": "readable", "via": "local network", "port": hit["port"],
                     "detail": f"answers {hit['path']} without a login", "next": hit["next"]})
    claimed = {a for w in ways if w.get("adapter") for a in [w["adapter"]]}
    for web in webs:
        if claimed and labels.get(web["port"]) in SIGNATURE_PORTS.values() and web["port"] not in (80, 443, 8080, 8443):
            continue                                       # an adapter above already speaks this port
        needs = web["status"] in (401, 403)
        what = " / ".join(x for x in (web["title"], web["server"]) if x) or "web server"
        ways.append({"way": f"Web interface on port {web['port']} ({web['scheme']})", "port": web["port"],
                     "state": "needs_login" if needs else "open", "via": "local network", "detail": what[:90],
                     "next": "Needs the device's own login; rce does not try passwords." if needs else
                             f"Look for a status page: rce probe {dev.id} http {web['port']} /"})
    for port in other:
        label = labels.get(port, "unknown")
        meaning = PORT_MEANING.get(label)
        if meaning is None and (label in SIGNATURE_PORTS.values() and claimed):
            continue                                       # the adapter above already speaks this port
        state, what, nxt = meaning or ("open", f"Port {port} ({label})", "Nothing in rce speaks this port yet.")
        if state == "none":
            continue
        ways.append({"way": what, "port": port, "state": state, "via": "local network",
                     "detail": banners.get(port), "next": nxt})
    if dev.extra.get("ssdp_location") and not claimed:
        ways.append({"way": "UPnP description", "state": "open", "via": "local network",
                     "detail": dev.extra["ssdp_location"], "next": f"rce probe {dev.id} upnp"})

    traffic = dev.extra.get("traffic") or {}
    heard = traffic.get("heard") or []
    for e in heard:
        if e.get("proto") == "tuya" and not any(w["state"] == "needs_key" for w in ways):
            ways.append({"way": "Tuya local protocol", "state": "needs_key", "via": "local network",
                         "detail": f"device id {(e.get('fields') or {}).get('device_id', '?')}, protocol "
                                   f"{(e.get('fields') or {}).get('protocol', '?')}",
                         "next": "Every command needs the device's local key, which only the Tuya account hands out; "
                                 "a Tuya adapter would be a cloud-assisted route the user has to agree to."})
        if e.get("proto") == "sma-speedwire":
            ways.append({"way": "SMA meter broadcast", "state": "readable", "via": "local network",
                         "detail": "readings are broadcast unencrypted", "next": "rce listen shows the values."})
    ways.sort(key=lambda w: ORDER.get(w["state"], 8))
    best = ways[0]["state"] if ways else "none"

    notes: list[str] = ([dev.note] if dev.note else []) + list(traffic.get("heard_reading") or [])
    capture = traffic.get("capture")
    if capture:
        notes.extend(capture.get("reading") or [])
    if not ways:
        if not reachable and not dev.alive:
            verdict = "The device is off or asleep: nothing answered. Survey it again while it is in use."
        elif not reachable:
            verdict = ("No way in found: none of the probed ports is open. The device opens connections itself "
                       "(to its vendor) and accepts none.")
        else:
            verdict = "Ports are open, but nothing known answers on them."
        from .api import has_capture_router
        nxt = ("The capture is the remaining evidence; see the notes." if capture else
               f"Record what it sends: rce capture {dev.id}" if has_capture_router(inv) else
               "Listen for what it announces: rce listen --seconds 60 (recording all it sends needs a FRITZ!Box as router).")
        if not all_ports and (reachable or dev.alive):
            nxt += f"   A scan of every port: rce survey {dev.id} --all-ports"
    else:
        verdict = {"ready": "Controllable now.", "readable": "Its values can be read without a login.",
                   "needs_pairing": "A one-time pairing opens it.", "needs_login": "A login the user has opens it.",
                   "needs_setup": "Packages have to be installed first.",
                   "needs_agreement": "Reachable through the vendor's cloud only; the user decides.",
                   "needs_key": "A local protocol exists, but it needs a key from the vendor account.",
                   "open": "Something is open, but nothing in rce speaks it yet."}.get(best, "")
        nxt = ways[0].get("next")
    return {"ok": True, "device": dev.id, "name": dev.name, "ip": dev.ip, "at": now_iso(), "best": best,
            "verdict": verdict, "next": nxt, "ways": ways, "notes": notes,
            "open_ports": [{"port": p, "usually": labels.get(p, "unknown"), "says": banners.get(p)} for p in open_ports],
            "web": webs, "all_ports": all_ports, "ports_probed": len(targets)}


def _store(dev: Device, res: dict[str, Any]) -> None:
    dev.extra["survey"] = {k: res[k] for k in ("at", "best", "verdict", "next", "ways", "notes", "all_ports")}
    dev.extra["survey"]["open_ports"] = [p["port"] for p in res["open_ports"]]
    if res["open_ports"]:
        dev.open_ports = sorted(set(dev.open_ports) | {p["port"] for p in res["open_ports"]})


def _quiet(coro):
    """asyncio.run without the noise Windows prints when a probed port resets the connection."""
    async def wrapped():
        loop = asyncio.get_running_loop()
        default = loop.get_exception_handler() or (lambda lp, ctx: lp.default_exception_handler(ctx))
        loop.set_exception_handler(lambda lp, ctx: None if isinstance(ctx.get("exception"), OSError)
                                   else default(lp, ctx))
        return await coro
    return asyncio.run(wrapped())


def survey(dev: Device, inv: Inventory, all_ports: bool = False) -> dict[str, Any]:
    res = _quiet(survey_async(dev, inv, all_ports))
    _store(dev, res)
    inv.save()
    return res


def survey_many(devices: list[Device], inv: Inventory, all_ports: bool = False) -> list[dict[str, Any]]:
    """Survey several devices at once (the unresolved ones of a baseline) and store each result."""
    async def run() -> list[Any]:
        sem = asyncio.Semaphore(3)

        async def one(dev: Device):
            async with sem:
                return await survey_async(dev, inv, all_ports)
        return await asyncio.gather(*(one(d) for d in devices), return_exceptions=True)
    results = _quiet(run())
    out = []
    for dev, res in zip(devices, results):
        if isinstance(res, dict):
            _store(dev, res)
            out.append(res)
    inv.save()
    return out


def survey_all(inv: Inventory, include_offline: bool = False) -> dict[str, Any]:
    devices = [d for d in inv.devices.values() if d.alive or include_offline]

    async def run() -> list[dict[str, Any]]:
        sem = asyncio.Semaphore(6)

        async def one(dev: Device) -> dict[str, Any]:
            async with sem:
                try:
                    return await survey_async(dev, inv)
                except Exception as exc:
                    return {"ok": False, "device": dev.id, "name": dev.name, "best": "none", "ways": [],
                            "verdict": f"survey failed ({type(exc).__name__}: {exc})", "open_ports": [], "notes": []}
        return await asyncio.gather(*(one(d) for d in devices))
    results = _quiet(run())
    for dev, res in zip(devices, results):
        if res.get("ok"):
            _store(dev, res)
    inv.meta["last_survey"] = now_iso()
    inv.save()
    counts: dict[str, int] = {}
    for res in results:
        counts[res["best"]] = counts.get(res["best"], 0) + 1
    rows = [{"device": r["device"], "name": r["name"], "best": r["best"], "verdict": r["verdict"],
             "ways": [f"{w['way']} [{w['state']}]" for w in r["ways"][:4]], "next": r.get("next"),
             "open_ports": [p["port"] for p in r["open_ports"]]} for r in results]
    rows.sort(key=lambda r: ORDER.get(r["best"], 8))
    return {"ok": True, "devices": rows, "counts": counts,
            "message": f"{len(rows)} device(s) surveyed: " + ", ".join(f"{n} {k}" for k, n in sorted(
                counts.items(), key=lambda kv: ORDER.get(kv[0], 8))),
            "hint": "Devices with no way in: `rce listen` shows what they announce"
                    + (", `rce capture <device>` what they send" if _capture_router(inv) else "")
                    + ". Devices that are 'readable' can get a panel (`rce panel`)."}


def _capture_router(inv: Inventory) -> bool:
    from .api import has_capture_router
    return has_capture_router(inv)
