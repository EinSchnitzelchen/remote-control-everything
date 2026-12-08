"""The fixed procedure: the same steps in the same order, every time.

    rce baseline   Procedure A, the exact picture: scan everything, settle every device (type, maker,
                   control route), find out what each one can do, set up what can be controlled.
                   Runs once after installation and whenever the user asks for a full scan.
    rce check      Procedure B, every other call: is each device reachable, does each control route
                   answer, is there anything new? New devices go through A's steps at once.

Both are state machines. A call does every automatic step that is due, in order, and stops at the
first thing only the user can do (a login, a code, a decision, an answer). The result then carries
`need`: what to ask and which command continues. Nothing is decided by whoever calls: the order is
here, and `progress` shows where the run stands. A run that is finished returns `overview`, always
with the same sections in the same order.
"""
from __future__ import annotations

import re
import time
from typing import Any

from . import abilities, api, onboard, panels, secrets, survey, traffic
from .inventory import Inventory, now_iso
from .models import Device, Host

UNKNOWN = {"unknown", "iot_unknown"}
LISTEN_SECONDS = 30          # devices that announce themselves do so at least every half minute
LISTEN_AGAIN_SECONDS = 60    # second chance for the ones that stayed unresolved
CAPTURE_SECONDS = 120        # long enough for a device to call home once while the user operates it
STATUS_TIMEOUT = 8           # a TV in standby answers within a few seconds or not at all
BLOCKING = {"no_network", "no_gateway", "vpn_route", "public_profile", "multicast_silent"}

# A class that belongs to one maker names the maker, also when the MAC is a random one.
CLASS_MAKER = {
    "phone_ios": "Apple", "apple_tv": "Apple", "mac": "Apple", "amazon_echo": "Amazon", "fire_tv": "Amazon",
    "blink": "Amazon (Blink)", "ring": "Ring", "hue_bridge": "Signify (Philips Hue)", "sonos": "Sonos",
    "roomba": "iRobot", "roborock": "Roborock", "ecovacs": "Ecovacs", "tuya": "Tuya", "ewelink": "Sonoff / eWeLink",
    "shelly": "Shelly", "playstation": "Sony", "xbox": "Microsoft", "samsung_tv": "Samsung", "lg_tv": "LG",
    "sony_tv": "Sony", "philips_tv": "Philips", "roku": "Roku", "vizio_tv": "Vizio", "cast": "Google",
    "kasa": "TP-Link", "esphome": "ESPHome (self-built)", "tasmota": "Tasmota (self-built)", "wled": "WLED (self-built)",
}
# A host a device calls says who built it: (substring of the name, class key, maker)
DOMAIN_HINTS: list[tuple[str, str, str]] = [
    ("tuya", "tuya", "Tuya"), ("ring.com", "ring", "Ring"), ("immedia-semi", "blink", "Amazon (Blink)"),
    ("meross", "@smart_home", "Meross"), ("xiaomi", "xiaomi_miio", "Xiaomi"), ("mi.com", "xiaomi_miio", "Xiaomi"),
    ("icloud.com", "@phone_ios", "Apple"), ("apple.com", "@phone_ios", "Apple"), ("meethue", "hue", "Signify (Philips Hue)"),
    ("shelly.cloud", "shelly", "Shelly"), ("coolkit", "ewelink", "Sonoff / eWeLink"), ("ewelink", "ewelink", "Sonoff / eWeLink"),
    ("roborock", "roborock", "Roborock"), ("ecovacs", "ecovacs", "Ecovacs"), ("irobot", "roomba", "iRobot"),
    ("nintendo", "@game_console", "Nintendo"), ("playstation", "playstation_network", "Sony"), ("xboxlive", "xbox", "Microsoft"),
    ("sonos", "sonos", "Sonos"), ("netatmo", "@climate", "Netatmo"), ("tado", "@climate", "tado"),
    ("miele", "@appliance", "Miele"), ("home-connect", "@appliance", "BSH (Bosch / Siemens)"), ("dyson", "@appliance", "Dyson"),
    ("alexa", "amazon_device", "Amazon"), ("amazon", "amazon_device", "Amazon"), ("samsung", "samsungtv", "Samsung"),
    ("lgtvsdp", "webostv", "LG"), ("lge.com", "webostv", "LG"), ("epson", "@printer", "Epson"), ("hp.com", "@printer", "HP"),
    ("brother", "@printer", "Brother"), ("canon", "@printer", "Canon"), ("ikea", "@smart_home", "IKEA"),
    ("nuki", "@smart_home", "Nuki"), ("solaredge", "@energy", "SolarEdge"), ("fronius", "@energy", "Fronius"),
    ("sma-", "@energy", "SMA"), ("enphase", "@energy", "Enphase"), ("viessmann", "@climate", "Viessmann"),
    ("vaillant", "@climate", "Vaillant"), ("bosch", "@smart_home", "Bosch"), ("withings", "@smart_home", "Withings"),
    ("googleapis", "@phone_android", "Google / Android"), ("gstatic", "@phone_android", "Google / Android"),
]


# ---- what is known about one device ---------------------------------------------------------------
# A phone with a random MAC still tells its make in the name it gave the router.
NAME_MAKER = [("galaxy", "Samsung"), ("samsung", "Samsung"), ("redmi", "Xiaomi"), ("xiaomi", "Xiaomi"), ("poco", "Xiaomi"),
              ("pixel", "Google"), ("oneplus", "OnePlus"), ("huawei", "Huawei"), ("honor", "Honor"), ("oppo", "Oppo"),
              ("motorola", "Motorola"), ("moto-", "Motorola"), ("nokia", "Nokia"), ("iphone", "Apple"), ("ipad", "Apple"),
              ("macbook", "Apple"), ("surface", "Microsoft"), ("thinkpad", "Lenovo"), ("lenovo", "Lenovo")]


def maker_of(dev: Device) -> str | None:
    declared = (dev.extra.get("declared") or {}).get("maker")
    known = declared or dev.manufacturer or dev.vendor or (dev.extra.get("hint") or {}).get("maker") \
        or CLASS_MAKER.get(dev.device_class)
    if known:
        return known
    names = " ".join([dev.name, *dev.hostnames]).lower()
    return next((maker for needle, maker in NAME_MAKER if needle in names), None)


def resolution(dev: Device) -> dict[str, Any]:
    """resolved = type, maker and a verdict on the control route are known."""
    declared = dev.extra.get("declared") or {}
    kind = declared.get("type") or (None if dev.device_class in UNKNOWN else dev.label)
    maker = maker_of(dev)
    way = (dev.extra.get("survey") or {}).get("verdict")
    if not dev.alive:
        state = "unreachable" if not (kind and maker and way) else "resolved"
    else:
        state = "resolved" if kind and maker and way else "unresolved"
    missing = [name for name, value in (("type", kind), ("maker", maker), ("control route", way)) if not value]
    return {"state": state, "type": kind, "maker": maker, "way": way, "missing": missing}


def reclassify(dev: Device) -> bool:
    """Run identification again on what is stored for a device (names and ports learned after the scan,
    hosts it was seen calling). True when the class improved."""
    if dev.device_class not in UNKNOWN or dev.extra.get("declared"):
        return False
    from . import identify
    host = Host(ip=dev.ip, mac=dev.mac, hostnames=list(dev.hostnames), alive=dev.alive)
    host.vendor = dev.vendor
    for port in dev.open_ports:
        host.add("port", "open_port", str(port))
    traffic_seen = dev.extra.get("traffic") or {}
    for entry in traffic_seen.get("heard") or []:
        fields = entry.get("fields") or {}
        name = fields.get("hostname")
        if name and name not in host.hostnames:
            host.hostnames.append(name)
        # a service type heard while listening is the same evidence as one found by the scan
        for text in (fields.get("announces") or []) + (fields.get("instances") or []):
            for stype in re.findall(r"(_[a-z0-9\-]+\._(?:tcp|udp)\.local)", text.lower()):
                if stype != "_services._dns-sd._udp.local":
                    host.add("mdns", "service_type", stype + ".", instance=text.split("._")[0], props={})
    ident = identify.identify(host)
    hint = None
    capture = traffic_seen.get("capture") or {}
    called = [n.lower() for n in (capture.get("lookups") or [])] + \
        [(p.get("name") or "").lower() for p in capture.get("remote") or []]
    for needle, key, maker in DOMAIN_HINTS:
        hit = next((n for n in called if needle in n), None)
        if hit:
            hint = (key, maker, hit)
            break
    if ident.device_class in UNKNOWN and hint:
        info = identify._info(hint[0])
        dev.device_class, dev.label = info.device_class, info.label
        dev.adapters, dev.adapter = list(info.adapters), (info.adapters[0] if info.adapters else None)
        dev.note = info.note
        dev.reasons = [f"calls {hint[2]}"] + dev.reasons
        dev.extra["hint"] = {"maker": hint[1], "from": f"calls {hint[2]}"}
        return True
    if hint:
        dev.extra["hint"] = {"maker": hint[1], "from": f"calls {hint[2]}"}
    if ident.device_class in UNKNOWN:
        return False
    dev.device_class, dev.label = ident.device_class, ident.label
    dev.adapters, dev.adapter, dev.note = list(ident.adapters), ident.adapter, ident.note
    dev.confidence, dev.reasons = ident.confidence, ident.reasons
    dev.controllable = "no" if not ident.adapters else "login" if ident.needs_login else \
        "pairing" if ident.needs_pairing else "yes"
    return True


def clues(dev: Device) -> dict[str, Any]:
    """Everything known about a device the user is asked to name."""
    traffic_seen = dev.extra.get("traffic") or {}
    capture = traffic_seen.get("capture") or {}
    sv = dev.extra.get("survey") or {}
    return {
        "id": dev.id, "name": dev.name, "ip": dev.ip, "mac": dev.mac, "last_seen": dev.last_seen,
        "random_mac": bool(dev.extra.get("mac_randomized")),
        "maker_hint": maker_of(dev), "host_names": dev.hostnames[:4], "open_ports": dev.open_ports[:12],
        "announces": [e["summary"] for e in (traffic_seen.get("heard") or [])[:4]],
        "calls": (capture.get("lookups") or [])[:8] or sorted({p.get("name") or p["address"] for p in capture.get("remote") or []})[:8],
        "survey": sv.get("verdict"), "missing": resolution(dev)["missing"],
    }


def declare(dev: Device, inv: Inventory, kind: str | None, maker: str | None, name: str | None) -> dict[str, Any]:
    """Store what the user said a device is. It is kept for good and never asked again."""
    from . import identify
    if not kind and not maker and not name:
        return {"ok": False, "message": "say at least one of --type, --maker, --name"}
    declared = dict(dev.extra.get("declared") or {})
    if kind:
        text = kind.strip()
        key = text.lower().replace(" ", "_").replace("-", "_")
        info = identify.GENERIC.get(key) or next((c for c in identify.CLASSES.values() if c.device_class == key), None)
        declared["type"] = info.label if info else text
        if info and dev.device_class in UNKNOWN:
            dev.device_class, dev.label, dev.note = info.device_class, info.label, info.note
            dev.adapters, dev.adapter = list(info.adapters), (info.adapters[0] if info.adapters else None)
        elif dev.device_class in UNKNOWN:
            dev.device_class, dev.label = "declared", text
    if maker:
        declared["maker"] = maker.strip()
        dev.manufacturer = dev.manufacturer or maker.strip()
    if name:
        dev.extra.setdefault("auto_name", dev.name)
        dev.extra["user_name"] = dev.name = declared["name"] = name.strip()
    declared["at"] = now_iso()
    dev.extra["declared"] = declared
    inv.devices[dev.id] = dev
    inv.save()
    res = resolution(dev)
    return {"ok": True, "device": dev.id, "declared": declared, "resolution": res,
            "message": f"{dev.name}: {res['type'] or 'type open'}, {res['maker'] or 'maker open'}"
                       + ("" if res["state"] == "resolved" else f"; still missing: {', '.join(res['missing'])}")}


# ---- the fixed overview ---------------------------------------------------------------------------
SECTIONS = [("controllable", "Controllable"), ("needs_step", "Needs one more step"), ("readings", "Readable values"),
            ("not_controllable", "Not controllable"), ("unresolved", "Not identified"), ("unreachable", "Not reachable")]


def overview(inv: Inventory, changes: dict[str, list[str]] | None = None, remote: dict[str, Any] | None = None) -> dict[str, Any]:
    """Every device in exactly one section; sections always in the same order."""
    rows: dict[str, list[dict[str, Any]]] = {key: [] for key, _ in SECTIONS}
    order = inv.meta.get("last_order") or list(inv.devices)
    devices = [inv.devices[i] for i in order if i in inv.devices] + [d for i, d in inv.devices.items() if i not in order]
    for dev in devices:
        if dev.extra.get("hidden"):
            continue
        res = resolution(dev)
        row: dict[str, Any] = {"id": dev.id, "name": dev.name, "type": res["type"] or "unknown", "maker": res["maker"]}
        if not dev.alive:
            rows["unreachable"].append({**row, "detail": f"last seen {dev.last_seen or 'never'}"})
            continue
        state = onboard.device_state(dev, inv)
        if state["state"] == "ready" and (dev.extra.get("control") or {}).get("ok") is False:
            rows["needs_step"].append({**row, "detail": f"its control route ({state.get('adapter')}) does not answer: "
                                                         f"rce diagnose {dev.id}"})
        elif state["state"] == "ready":
            row["detail"] = f"via {state.get('adapter')}"
            if state.get("more_with"):
                row["detail"] += f"; more after: {state['more_with']['step']}"
            rows["controllable"].append(row)
        elif state["state"] in ("needs_pairing", "needs_login", "needs_cloud", "unavailable"):
            what = {"needs_pairing": "pairing", "needs_login": "login (the user types it in the phone remote)",
                    "needs_cloud": "the user's decision about the vendor cloud", "unavailable": "packages"}[state["state"]]
            rows["needs_step"].append({**row, "detail": f"{what}: {state.get('step')}"})
        elif res["state"] == "unresolved":
            rows["unresolved"].append({**row, "detail": "missing: " + ", ".join(res["missing"])})
        elif panels.has_panel(dev):
            rows["readings"].append({**row, "detail": f"rce panel {dev.id}"})
        else:
            best = (dev.extra.get("survey") or {}).get("best")
            reason = dev.note if dev.note and best in (None, "none", "open") else res["way"]
            rows["not_controllable"].append({**row, "detail": reason or dev.note or "no control route"})
    changes = {k: v for k, v in (changes or {}).items() if v}
    total = sum(len(v) for v in rows.values())
    baseline_at = (inv.meta.get("baseline") or {}).get("at")
    lines = [f"Network {inv.meta.get('network') or '?'} - baseline of {(baseline_at or 'none')[:10]} - {total} device(s)"]
    if changes:
        lines += ["", "Changed since last time"] + [f"  {kind}: {', '.join(names)}" for kind, names in changes.items()]
    for key, title in SECTIONS:
        if rows[key]:
            lines += ["", f"{title} ({len(rows[key])})"]
            lines += [f"  {r['name'][:26]:26} {(r['type'] or '')[:30]:30} {r['detail']}" for r in rows[key]]
    link = (remote or {}).get("urls") or []
    lines += ["", "Phone remote: " + (link[0] if link else "not running")]
    return {"sections": [{"key": key, "title": title, "devices": rows[key]} for key, title in SECTIONS if rows[key]],
            "changes": changes, "counts": {key: len(rows[key]) for key, _ in SECTIONS}, "devices": total,
            "baseline": baseline_at, "phone_remote": link[0] if link else None, "text": "\n".join(lines)}


# ---- shared steps -----------------------------------------------------------------------------------
def ensure_remote() -> dict[str, Any]:
    """Start the phone remote if it does not run (login forms and the overview's link need it)."""
    from . import serve
    cfg = serve.load_config()
    if not serve.is_running(cfg):
        serve._spawn_detached([str(serve._venv_pythonw()), str(serve._rce_script()), "serve"])
        for _ in range(32):
            time.sleep(0.25)
            if serve.is_running(cfg):
                break
    return {"running": serve.is_running(cfg), "urls": serve.remote_urls(cfg), "autostart": serve.autostart_path().exists()}


def autostart(what: str = "status") -> dict[str, Any]:
    """A8: the phone remote at every logon. The decision is remembered, so the baseline asks once.
    `off` is the command the user is given for removing it again."""
    from . import serve
    inv = Inventory()
    target = serve.autostart_path()
    if what == "on":
        res = serve.install_autostart()
        inv.meta["autostart_decision"] = "on"
        inv.save()
        return {**res, "autostart": True, "urls": serve.remote_urls(serve.load_config()),
                "message": f"The phone remote now starts at every logon. One file was created: {res.get('installed')}",
                "remove_with": "rce autostart off"}
    if what == "off":
        res = serve.uninstall_autostart()
        inv.meta["autostart_decision"] = "off"
        inv.save()
        return {**res, "autostart": False, "start_again_with": "rce autostart on",
                "message": ("Autostart removed: " + res["removed"]) if res.get("removed") else
                           "The phone remote does not start by itself (no autostart entry exists)."}
    if what == "status":
        return {"ok": True, "autostart": target.exists(), "file": str(target) if target.exists() else None,
                "decision": inv.meta.get("autostart_decision"), "running": serve.is_running(serve.load_config()),
                "message": f"autostart is {'on' if target.exists() else 'off'}",
                "remove_with": "rce autostart off", "start_with": "rce autostart on"}
    return {"ok": False, "message": "usage: rce autostart [status | on | off]"}


def _pending(inv: Inventory, only: set[str] | None = None) -> list[Device]:
    return [d for d in inv.devices.values() if d.alive and not d.extra.get("hidden")
            and (only is None or d.id in only) and resolution(d)["state"] == "unresolved"]


def _can_capture(inv: Inventory) -> bool:
    return api.has_capture_router(inv) and bool(secrets.get_secret("fritz"))


def resolve_steps(inv: Inventory, run: dict[str, Any], then: str, only: set[str] | None = None,
                  capture_now: bool = False) -> dict[str, Any] | None:
    """A5: settle devices that are still unresolved. Stages in order; returns a `need` when the user
    has to do something, None when nothing is left to do."""
    for dev in _pending(inv, only):                      # what was learned since may already settle it
        reclassify(dev)
    pending = _pending(inv, only)
    if pending and not run.get("all_ports"):
        survey.survey_many(pending, inv, all_ports=True)    # stage 1: every TCP port
        for dev in pending:
            reclassify(dev)
        run["all_ports"] = True
        inv.save()
        pending = _pending(inv, only)
    if pending and not run.get("listened_again"):        # stage 2: listen longer
        traffic.listen_and_store(seconds=LISTEN_AGAIN_SECONDS, inv=inv)
        for dev in pending:
            reclassify(dev)
        run["listened_again"] = True
        inv.save()
        pending = _pending(inv, only)
    if pending and not run.get("captured") and _can_capture(inv):      # stage 3: record through the router
        if not capture_now:
            names = ", ".join(d.name for d in pending)
            return {"id": "capture", "devices": [d.id for d in pending],
                    "ask": f"These devices could not be identified: {names}. Tell the user that their traffic is "
                           f"recorded for {CAPTURE_SECONDS // 60} minutes now (only who they talk to, no contents) "
                           "and ask them to use each of these devices once during that time. Start right after "
                           "telling them; no answer is needed.",
                    "run": f"{then} --capture", "takes_seconds": CAPTURE_SECONDS + 20,
                    "note": f"the command blocks for {CAPTURE_SECONDS} s: allow at least {CAPTURE_SECONDS + 60} s"}
        from . import fritzcap
        res = fritzcap.capture_and_store(pending, inv, seconds=CAPTURE_SECONDS)
        run["captured"] = True
        run["capture_result"] = res.get("message")
        for dev in pending:
            reclassify(dev)
            survey.survey(dev, inv)                      # the verdict now includes what the capture showed
        inv.save()
        pending = _pending(inv, only)
    if pending:                                          # stage 4: ask the user
        from . import identify
        return {"id": "identify", "devices": [clues(d) for d in pending],
                "ask": "For each device, show the user what is known (address, maker hint, names, what it announces, "
                       "which hosts it calls) and ask what it is. Store every answer with the command below; it is "
                       "kept for good and not asked again. If the user does not know a device, store "
                       "--type \"unknown to the user\" --maker \"unknown\" so the run can finish.",
                "answer": "rce identify <device> --type \"<what it is>\" --maker \"<who made it>\" [--name \"<name>\"]",
                "types": sorted(identify.GENERIC), "run": then}
    return None


def thorough(inv: Inventory, devices: list[Device], runtime=None) -> None:
    """A4 and A6 for a set of devices: control route, verdict, abilities."""
    for dev in devices:
        if not dev.alive:
            continue
        survey.survey(dev, inv)
        reclassify(dev)
    inv.save()


def collect_abilities(inv: Inventory, devices: list[Device]) -> None:
    for dev in devices:
        abilities.collect(dev, inv)
    inv.save()


def setup_steps(inv: Inventory, skipped: list[str]) -> list[dict[str, Any]]:
    """A7: what only the user can do, in fixed order: pairings, logins, cloud decisions, then the optional ones."""
    devices = [d for d in inv.devices.values() if d.alive and not d.extra.get("hidden")]
    report = onboard.build(devices, inv)
    order = {"pair": 0, "login": 1, "cloud": 2, "optional": 3}
    steps = []
    for step in report["next_steps"]:
        if step["kind"] not in order:
            continue
        key = f"{step['kind']}:{step.get('device') or step.get('adapter')}"
        if key in skipped:
            continue
        steps.append({**step, "key": key})
    steps.sort(key=lambda s: order[s["kind"]])
    return steps


def _snapshot(inv: Inventory) -> dict[str, bool]:
    return {d.id: bool(d.alive) for d in inv.devices.values()}


def _progress(run: dict[str, Any], steps: list[tuple[str, str]]) -> list[dict[str, str]]:
    return [{"step": key, "title": title, "state": "done" if run.get(key) else "open"} for key, title in steps]


BASELINE_STEPS = [
    ("checked", "A1 check the network"), ("scanned", "A3 scan everything and listen"),
    ("surveyed", "A4 control route and verdict for every device"), ("router", "A2 router login for captures"),
    ("resolved", "A5 settle devices that are unresolved"), ("abilities", "A6 what each device can do"),
    ("installed", "A7 install packages"), ("setup", "A7 pairings, logins, cloud decisions"),
    ("autostart", "A8 phone remote and autostart"), ("finished", "A9 save the baseline"),
]


# ---- Procedure A ------------------------------------------------------------------------------------
def baseline(fresh: bool = False, accept_network: bool = False, no_capture: bool = False, capture: bool = False,
             skip: str | None = None, start_remote: bool = True) -> tuple[dict[str, Any], int]:
    """Advance the baseline as far as it goes without the user. Returns (payload, exit code)."""
    from . import preflight
    from .scan import scan
    inv = Inventory()
    if fresh or "baseline_run" not in inv.meta:
        inv.meta["baseline_run"] = {"started": now_iso(), "skipped": []}
    run = inv.meta["baseline_run"]
    if accept_network:
        run["network_accepted"] = True
    if no_capture:
        run["capture_declined"] = True
        # the router login was declined: the same login is not asked a second time as a setup step
        if "login:fritz" not in run["skipped"]:
            run["skipped"].append("login:fritz")
    if skip and skip not in run["skipped"]:
        run["skipped"].append(skip)
    inv.save()

    def stop(need: dict[str, Any], code: int = 0) -> tuple[dict[str, Any], int]:
        inv.meta["baseline_run"] = run
        inv.save()
        return ({"ok": True, "done": False, "procedure": "baseline", "progress": _progress(run, BASELINE_STEPS),
                 "need": need, "message": f"waiting for: {need['id']}"}, code)

    def blocked(warnings: list[dict[str, Any]]) -> dict[str, Any] | None:
        hits = [w for w in warnings if w.get("code") in BLOCKING]
        if not hits or run.get("network_accepted"):
            return None
        return {"id": "network", "findings": [{"code": w["code"], "problem": w["message"], "fix": w.get("hint")} for w in hits],
                "ask": "Tell the user what stands in the way and how to fix it. The picture would have gaps otherwise. "
                       "When it is fixed, run the baseline again. Only if the user says to go on anyway, add --accept-network.",
                "run": "rce baseline", "run_anyway": "rce baseline --accept-network"}

    # A1
    if not run.get("checked"):
        need = blocked(preflight.check())
        if need:
            return stop(need)
        run["checked"] = True
    # A3
    if not run.get("scanned"):
        _, meta = scan(budget=10.0)
        if meta.get("other_network"):
            return stop({"id": "other_network", **meta["other_network"],
                         "ask": "Ask the user where they are; then `rce place use <name>` and run the baseline again.",
                         "run": "rce baseline"}, 8)
        need = blocked(meta.get("warnings") or [])
        if need:
            return stop(need)
        inv = Inventory()
        inv.meta["baseline_run"] = run
        heard = traffic.listen_and_store(seconds=LISTEN_SECONDS, inv=inv)
        run["scanned"] = True
        run["scan"] = {"network": meta.get("network"), "seconds": meta.get("duration_s"),
                       "heard_from": len(heard["devices"]), "not_answering": meta.get("not_answering") or []}
    # A4
    if not run.get("surveyed"):
        survey.survey_all(inv)
        for dev in inv.devices.values():
            reclassify(dev)
        run["surveyed"] = True
        inv.save()
    remote = ensure_remote() if start_remote else {"running": False, "urls": []}
    # A2 (after the scan: the login form lives on the router's page, which exists only now)
    if not run.get("router"):
        router = next((d for d in inv.devices.values() if "fritz" in d.adapters and d.extra.get("is_gateway")), None) \
            or next((d for d in inv.devices.values() if "fritz" in d.adapters), None)
        if router is not None and not secrets.get_secret("fritz") and not run.get("capture_declined"):
            return stop({"id": "router_login", "device": router.id, "phone_remote": (remote.get("urls") or [None])[0],
                         "ask": f"Ask the user to log in to the router once: open '{router.name}' in the phone remote and "
                                "fill in the login form there (the password is typed by the user, never in chat). Say why: "
                                "with it the router's device names are read, and what silent devices send can be recorded. "
                                "If the user declines, go on without it.",
                         "run": "rce baseline", "declined": "rce baseline --no-capture"})
        if router is not None and secrets.get_secret("fritz") and not run.get("names_from_router"):
            scan(budget=6.0)                             # once more: now with the router's own list of names
            inv = Inventory()
            inv.meta["baseline_run"] = run
            run["names_from_router"] = True
        run["router"] = "logged in" if secrets.get_secret("fritz") and router is not None else \
            "declined" if run.get("capture_declined") else "no router that records"
    # A5
    if not run.get("resolved"):
        need = resolve_steps(inv, run, "rce baseline", capture_now=capture)
        if need:
            return stop(need)
        run["resolved"] = True
    # A6
    if not run.get("abilities"):
        collect_abilities(inv, [d for d in inv.devices.values() if d.alive])
        run["abilities"] = True
    # A7
    if not run.get("installed"):
        import bootstrap
        needed = onboard.needed_extras([d for d in inv.devices.values() if d.alive])
        installed, failed = bootstrap.install_extras(sorted(needed)) if needed else ([], [])
        import importlib
        importlib.invalidate_caches()
        run["installed"] = {"packages": installed, "failed": [f["extra"] for f in failed]}
    if not run.get("setup"):
        steps = setup_steps(inv, run["skipped"])
        if steps:
            first = steps[0]
            return stop({"id": "setup", "step": first, "remaining": len(steps), "phone_remote": (remote.get("urls") or [None])[0],
                         "ask": "Do this one step with the user, then run the baseline again. A code shown on a device "
                                "may come through chat; a login is typed by the user in the phone remote; a cloud route "
                                "is the user's decision. If the user does not want this step, skip it.",
                         "run": "rce baseline", "skip": f"rce baseline --skip {first['key']}"})
        run["setup"] = True
    # A8
    if not run.get("autostart"):
        if inv.meta.get("autostart_decision") is None and remote.get("autostart"):
            inv.meta["autostart_decision"] = "on"        # set up before this question existed: nothing to ask
        if inv.meta.get("autostart_decision") is None:
            return stop({"id": "autostart", "phone_remote": (remote.get("urls") or [None])[0],
                         "ask": "Ask the user once, with all of this: Should the phone remote keep running? Then it starts "
                                "by itself, invisibly, at every logon of this computer. For that one file is placed in "
                                "the user's own autostart folder (no administrator rights). It is reachable in the home "
                                "network only. It can be removed at any time with: rce autostart off",
                         "yes": "rce autostart on", "no": "rce autostart off", "run": "rce baseline"})
        run["autostart"] = inv.meta["autostart_decision"]
    # A9
    confirm_control(inv)
    run["finished"] = True
    inv.meta["baseline"] = {"at": now_iso(), "devices": len(inv.devices), "router": run.get("router"),
                            "installed": run.get("installed")}
    inv.meta["last_alive"] = _snapshot(inv)
    progress = _progress(run, BASELINE_STEPS)
    inv.meta.pop("baseline_run", None)
    inv.save()
    return ({"ok": True, "done": True, "procedure": "baseline", "progress": progress,
             "overview": overview(inv, remote=remote), "message": "baseline complete",
             "hint": "Present the overview: same sections, same order, in the user's language, the phone remote link last."}, 0)


# ---- Procedure B ------------------------------------------------------------------------------------
def confirm_control(inv: Inventory) -> tuple[list[Device], dict[str, dict[str, Any]]]:
    """Ask every device whose adapter is ready for its status and remember whether it answered: only
    a control route that answers is shown as controllable."""
    ready = [d for d in inv.devices.values() if d.alive and not d.extra.get("hidden")
             and onboard.device_state(d, inv)["state"] == "ready"]
    answers = _status_round(inv, ready)
    for dev in ready:
        ok = bool(answers.get(dev.id, {}).get("ok"))
        before = dev.extra.get("control") or {}
        dev.extra["control"] = {"ok": ok, "at": now_iso(), "said": answers.get(dev.id, {}).get("message")}
        if not ok and before.get("ok") is False and before.get("diagnosis"):
            dev.extra["control"]["diagnosis"] = before["diagnosis"]     # still the same failure: no second diagnosis
    return ready, answers


def _status_round(inv: Inventory, devices: list[Device]) -> dict[str, dict[str, Any]]:
    """Ask every controllable device for its status, in parallel."""
    from concurrent.futures import ThreadPoolExecutor, wait
    results: dict[str, dict[str, Any]] = {}
    if not devices:
        return results
    pool = ThreadPoolExecutor(max_workers=min(8, len(devices)))
    futures = {pool.submit(api.status, dev, inv): dev for dev in devices}
    done, late = wait(futures, timeout=STATUS_TIMEOUT)
    for fut in done:
        dev = futures[fut]
        try:
            res = fut.result()
        except Exception as exc:
            res = {"ok": False, "message": f"{type(exc).__name__}: {exc}"}
        results[dev.id] = {"ok": bool(res.get("ok")), "message": res.get("message"), "adapter": res.get("adapter")}
    for fut in late:
        results[futures[fut].id] = {"ok": False, "message": f"no answer within {STATUS_TIMEOUT} s"}
    pool.shutdown(wait=False, cancel_futures=True)
    return results


def check(capture: bool = False, start_remote: bool = True) -> tuple[dict[str, Any], int]:
    """The quick round of every call. Returns (payload, exit code)."""
    from . import diagnose
    from .scan import scan, sweep
    inv = Inventory()
    if "baseline" not in inv.meta:
        return ({"ok": False, "done": False, "procedure": "check", "needs_baseline": True,
                 "message": "there is no baseline yet", "need": {"id": "baseline", "run": "rce baseline"}}, 9)
    run = inv.meta.setdefault("check_run", {})
    before = dict(inv.meta.get("last_alive") or {})

    def stop(need: dict[str, Any], code: int = 0) -> tuple[dict[str, Any], int]:
        inv.meta["check_run"] = run
        inv.save()
        return ({"ok": True, "done": False, "procedure": "check", "need": need, "message": f"waiting for: {need['id']}"}, code)

    if not run.get("swept"):
        seen = sweep()
        known_gateway = inv.meta.get("gateway_mac")
        if seen.get("gateway_mac") and known_gateway and seen["gateway_mac"] != known_gateway:
            return ({"ok": False, "done": False, "procedure": "check", "other_network": True,
                     "message": "This is a different network than the one this inventory belongs to.",
                     "need": {"id": "other_network", "ask": "Ask the user where they are; then `rce place use <name>` "
                              "and `rce baseline` there, or `rce place use home` when they are back.", "run": "rce check"}}, 8)
        by_mac = {mac: ip for ip, mac in seen["alive"].items() if mac}
        for dev in inv.devices.values():
            dev.alive = (dev.mac in by_mac) if dev.mac else (dev.ip in seen["alive"])
            if dev.alive:
                dev.last_seen = now_iso()
                if dev.mac and by_mac[dev.mac] != dev.ip:
                    dev.ip = by_mac[dev.mac]            # the router gave it another address
        known = {d.mac for d in inv.devices.values() if d.mac}
        strangers = [ip for ip, mac in seen["alive"].items() if mac and mac not in known]
        new_ids: list[str] = []
        if strangers:
            have = set(inv.devices)
            inv.save()
            scan(budget=6.0)                             # identify what is new, with everything a scan knows
            inv = Inventory()
            new_ids = [i for i in inv.devices if i not in have]
        # devices that were off when the baseline was made get their thorough look now
        late = [d.id for d in inv.devices.values() if d.alive and d.id not in new_ids
                and not (d.extra.get("survey") or {}).get("verdict")]
        run.update(swept=True, new=new_ids, thorough=new_ids + late)
        inv.meta["check_run"] = run
        fresh = [inv.devices[i] for i in run["thorough"] if i in inv.devices]
        if fresh:
            thorough(inv, fresh)
    only = set(run.get("thorough") or [])
    if only and not run.get("resolved"):
        need = resolve_steps(inv, run, "rce check", only=only, capture_now=capture)
        if need:
            return stop(need)
        collect_abilities(inv, [inv.devices[i] for i in only if i in inv.devices and inv.devices[i].alive])
        run["resolved"] = True

    ready, answers = confirm_control(inv)
    problems = []
    for dev in ready:
        if answers.get(dev.id, {}).get("ok"):
            continue
        found = dev.extra["control"].get("diagnosis")
        known = bool(found)
        if not found:
            try:
                res = diagnose.diagnose(dev, inv)
            except Exception as exc:
                res = {"summary": f"diagnosis failed ({type(exc).__name__})", "next_step": f"rce diagnose {dev.id}"}
            found = {k: res.get(k) for k in ("failed_stage", "summary", "next_step")}
            dev.extra["control"]["diagnosis"] = found
        problems.append({"device": dev.id, "name": dev.name, "said": answers.get(dev.id, {}).get("message"),
                         "known_since_last_time": known, **found})
    now = _snapshot(inv)
    name = lambda i: inv.devices[i].name                                            # noqa: E731
    changes = {
        "new": [name(i) for i in run.get("new") or [] if i in inv.devices],
        "back": [name(i) for i, alive in now.items() if alive and before.get(i) is False],
        "no longer reachable": [name(i) for i, alive in now.items() if not alive and before.get(i)],
        "control stopped answering": [p["name"] for p in problems if not p["known_since_last_time"]],
    }
    remote = ensure_remote() if start_remote else {"running": False, "urls": []}
    inv.meta["last_alive"] = now
    inv.meta["last_check"] = now_iso()
    inv.meta.pop("check_run", None)
    inv.save()
    open_steps = setup_steps(inv, [])
    return ({"ok": True, "done": True, "procedure": "check", "tested": len(ready),
             "answered": sum(1 for a in answers.values() if a["ok"]), "problems": problems,
             "open_steps": [{"key": s["key"], "text": s["text"]} for s in open_steps if s["kind"] != "optional"],
             "overview": overview(inv, changes, remote), "message": f"{len(now)} device(s) checked",
             "hint": "Present the overview: same sections, same order, in the user's language, the phone remote link last. "
                     "Then do what the user asked for."}, 0)
