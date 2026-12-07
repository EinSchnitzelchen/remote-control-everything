"""Shared application layer used by the CLI (rce.py) and the web remote (serve.py).

Everything returns plain dicts so both front ends can serialise them as JSON.
"""
from __future__ import annotations

import asyncio
from typing import Any

from . import cloud
from .adapters import AdapterNotFound, load
from .adapters.base import MissingDependency
from .inventory import Inventory
from .models import Device

TV_CLASSES = {"android_tv", "android_tv_adb", "samsung_tv", "lg_tv", "sony_tv", "vestel_tv", "fire_tv",
              "apple_tv", "philips_tv", "roku", "vizio_tv", "smart_tv", "media_player"}
AUDIO_CLASSES = {"sonos", "denon", "dlna_renderer", "cast", "amazon_echo", "speaker"}


def device_summary(dev: Device) -> dict[str, Any]:
    kind = "tv" if dev.device_class in TV_CLASSES else "audio" if dev.device_class in AUDIO_CLASSES else \
        "light" if dev.device_class in ("hue_bridge", "shelly", "tasmota", "esphome", "kasa", "wled", "ewelink") else \
        "vacuum" if dev.device_class in ("roborock", "roomba", "miio") else \
        "computer" if dev.device_class in ("windows_pc", "linux_host", "mac", "gamestream_pc") else \
        "console" if dev.device_class in ("playstation", "xbox", "game_console") else \
        "network" if dev.device_class in ("router", "access_point") else "other"
    return {
        "id": dev.id, "name": dev.name, "ip": dev.ip, "label": dev.label, "class": dev.device_class,
        "kind": kind, "controllable": dev.controllable, "paired": dev.paired, "alive": dev.alive,
        "adapters": dev.adapters, "model": dev.model, "manufacturer": dev.manufacturer or dev.vendor,
        "note": dev.note, "last_seen": dev.last_seen,
        "favorite": bool(dev.extra.get("favorite")), "room": dev.extra.get("room") or None,
        "hidden": bool(dev.extra.get("hidden")),
        "panel": _has_panel(dev),
    }


def _has_panel(dev: Device) -> bool:
    try:
        from . import panels
        return panels.has_panel(dev)
    except Exception:
        return False


def insight(dev: Device) -> dict[str, Any]:
    """What rce found out about reaching a device: the stored survey and what it was seen sending."""
    from . import secrets
    traffic = dev.extra.get("traffic") or {}
    return {"ok": True, "device": dev.id, "survey": dev.extra.get("survey"),
            "heard": traffic.get("heard") or [], "heard_at": traffic.get("heard_at"),
            "heard_reading": traffic.get("heard_reading") or [],
            "capture": traffic.get("capture"), "captured_at": traffic.get("captured_at"),
            "can_capture": bool(secrets.get_secret("fritz")),
            "capture_router": has_capture_router()}


def has_capture_router(inv: Inventory | None = None) -> bool:
    """Recording what a device sends needs a router that offers it; today that is a FRITZ!Box."""
    inv = inv or Inventory()
    return any("fritz" in d.adapters for d in inv.devices.values())


def refresh_alive(inv: Inventory, devices: list[Device], timeout_ms: int = 700) -> None:
    """Ping every device in parallel and update `alive` (a scan is 15 s; this is under 1 s)."""
    from .discovery.ping_sweep import _ping

    async def _run():
        sem = asyncio.Semaphore(64)
        results = await asyncio.gather(*(_ping(d.ip, sem, timeout_ms) for d in devices), return_exceptions=True)
        for dev, ok in zip(devices, results):
            dev.alive = ok is True
        # phones, doorbells and firewalled PCs never answer a ping: ask them another way before
        # showing them as offline
        silent = [d for d in devices if not d.alive and d.mac]
        if silent:
            from .discovery import quiet
            there = await quiet.still_there([d.ip for d in silent])
            for dev in silent:
                dev.alive = dev.ip in there
    try:
        asyncio.run(_run())
        inv.save()
    except Exception:
        pass


def list_devices(inv: Inventory, live: bool = False) -> list[dict[str, Any]]:
    order = inv.meta.get("last_order") or list(inv.devices)
    devices = [inv.devices[i] for i in order if i in inv.devices]
    if live and devices:
        refresh_alive(inv, devices)
    rank = {"yes": 0, "pairing": 1, "login": 2, "no": 3}
    devices.sort(key=lambda d: (not d.extra.get("favorite"), rank.get(d.controllable, 9), not d.alive,
                                d.name.lower()))
    out = []
    from . import onboard
    for d in devices:
        summary = device_summary(d)
        # `controllable` is the scan's forecast ("will need a login"); `state` is where the device stands
        # NOW: after the user logged in or paired, or when a second adapter already works without it.
        try:
            st = onboard.device_state(d, inv)
            summary["state"] = st["state"]
            summary["via"] = st.get("adapter")
            summary["more_with"] = (st.get("more_with") or {}).get("adapter")
        except Exception:
            summary["state"] = {"yes": "ready", "pairing": "needs_pairing", "login": "needs_login"}.get(
                d.controllable, "unsupported")
        out.append(summary)
    return out


def capabilities(dev: Device, inv: Inventory) -> dict[str, Any]:
    report: dict[str, Any] = {**device_summary(dev), "adapters": []}
    for name in dev.adapters:
        entry: dict[str, Any] = {"adapter": name}
        try:
            cls = load(name)
        except AdapterNotFound:
            entry.update(available=False, reason="adapter not implemented in this build")
            report["adapters"].append(entry)
            continue
        except Exception as exc:
            entry.update(available=False, reason=f"adapter failed to import: {type(exc).__name__}: {exc}")
            report["adapters"].append(entry)
            continue
        inst = cls(dev, inv)
        missing = cls.dependency_missing()
        entry.update(
            label=cls.label, maturity=cls.maturity, available=missing is None, needs_pairing=cls.needs_pairing,
            needs_login=cls.needs_login, paired=inst.is_paired() if missing is None else None,
            actions=[a.to_dict() for a in inst.capabilities()])
        cloud_info = cloud.describe(cls)
        if cloud_info:
            entry["cloud"] = cloud_info
        cloud_blocked = cloud.blocked(cls)
        if cloud_blocked:
            # first the user's agreement, then packages and login: nothing is installed for a route nobody chose
            entry["next_step"] = cloud_info["next_step"]
        elif missing:
            entry.update(missing_package=missing, install=f"rce setup {cls.extra or name}")
        elif cls.needs_pairing and not inst.is_paired():
            entry["next_step"] = f"rce pair {dev.id} --adapter {name}"
        elif cls.needs_login:
            entry["logged_in"] = inst.is_logged_in()
            if not entry["logged_in"]:
                entry["next_step"] = (f"rce login {name}   (the user does this: the login form on this device's page in the "
                                      f"phone remote, or this command in their own terminal)")
        if missing and cloud_blocked:
            entry.update(missing_package=missing, install=f"rce setup {cls.extra or name}")
        entry["ready"] = bool(entry.get("available")) and (entry.get("paired") is not False) and \
            (entry.get("logged_in", True) is not False) and not cloud_blocked
        report["adapters"].append(entry)
    return report


def choose_adapter(dev: Device, inv: Inventory, action: str, wanted: str | None = None):
    """Pick the adapter instance that should run `action`. Returns (instance|None, problems)."""
    candidates = [wanted] if wanted else dev.adapters
    chosen = fallback = None
    problems: list[str] = []
    for name in candidates:
        try:
            cls = load(name)
        except AdapterNotFound:
            problems.append(f"{name}: not implemented")
            continue
        inst = cls(dev, inv)
        if inst.action(action) is None:
            continue
        if cloud.blocked(cls):
            # still returned as a fallback: run_action answers with what the user has to agree to
            fallback = fallback or inst
            problems.append(f"{name}: goes through {cls.cloud.get('provider')}; needs the user's agreement "
                            f"(rce cloud allow {name})")
            continue
        missing = cls.dependency_missing()
        if missing:
            problems.append(f"{name}: needs package {missing} (rce setup {cls.extra or name})")
            continue
        ready = inst.is_paired() and inst.is_logged_in()
        if not ready and not wanted:
            fallback = fallback or inst
            problems.append(f"{name}: needs {'pairing' if cls.needs_pairing else 'login'} first")
            continue
        chosen = inst
        break
    return chosen or fallback, problems


def run_action(dev: Device, inv: Inventory, action: str, args: list[str], adapter: str | None = None,
               confirmed: bool = False, runtime=None) -> tuple[dict[str, Any], int]:
    """Execute one action. Returns (payload, exit_code) where exit_code follows the CLI convention:
    0 ok, 1 failed, 3 no adapter, 4 missing dependency, 6 needs confirmation, 7 cloud use not agreed."""
    chosen, problems = choose_adapter(dev, inv, action, adapter)
    if chosen is None:
        return ({"ok": False, "message": f"no adapter of {dev.id} can do '{action}'", "problems": problems,
                 "hint": f"rce capabilities {dev.id}", "device": dev.id, "action": action}, 3)
    if cloud.blocked(type(chosen)):
        return cloud.refusal(type(chosen), dev.id, action), cloud.EXIT_NEEDS_CONSENT
    if type(chosen).dependency_missing():
        missing_extra = type(chosen).extra or chosen.name
        return ({"ok": False, "message": f"packages for '{chosen.name}' are not installed",
                 "hint": f"rce setup {missing_extra}", "device": dev.id, "action": action,
                 "adapter": chosen.name}, 4)
    act = chosen.action(action)
    if act.confirm and not confirmed:
        return ({"ok": False, "message": f"'{action}' needs explicit confirmation", "adapter": chosen.name,
                 "needs_confirmation": True, "device": dev.id, "action": action,
                 "hint": "ask the user, then rerun with --yes"}, 6)
    try:
        if runtime is not None:
            res = runtime.do(type(chosen), dev, inv, action, list(args))
        else:
            res = asyncio.run(chosen.do(action, list(args)))
    except MissingDependency as exc:
        return ({"ok": False, "message": str(exc), "hint": f"rce setup {exc.extra}", "device": dev.id,
                 "action": action, "adapter": chosen.name}, 4)
    except Exception as exc:
        return ({"ok": False, "message": f"{type(exc).__name__}: {exc}", "adapter": chosen.name,
                 "device": dev.id, "action": action}, 1)
    payload = {**res.to_dict(), "adapter": chosen.name, "device": dev.id, "action": action}
    return payload, 0 if res.ok else 1


def login_form(adapter_name: str) -> dict[str, Any] | None:
    """Fields the phone remote should render for `rce login <adapter>`; None when the adapter
    only supports the terminal flow."""
    try:
        cls = load(adapter_name)
    except Exception:
        return None
    if not getattr(cls, "login_fields", None) or not cls.login_on_phone:
        return None
    return {"adapter": adapter_name, "label": cls.label, "cloud": cloud.describe(cls),
            "intro": cls.login_intro or None, "per_device": cls.login_per_device,
            "fields": [{k: v for k, v in f.items() if k != "default"} | ({"default": f["default"]} if f.get("default") else {})
                       for f in cls.login_fields]}


def login_submit(adapter_name: str, values: dict[str, str], device_id: str | None = None) -> dict[str, Any]:
    """Run an adapter's login with the values of the phone form. `device_id` is the device page the
    form was on; a per-device login is stored for that device."""
    try:
        cls = load(adapter_name)
    except AdapterNotFound:
        return {"ok": False, "message": f"unknown adapter '{adapter_name}'"}
    missing = cls.dependency_missing()
    if missing:
        return {"ok": False, "message": f"package '{missing}' missing", "hint": f"rce setup {cls.extra or adapter_name}"}
    if not getattr(cls, "login_fields", None) or not cls.login_on_phone:
        return {"ok": False, "message": "this adapter can only be set up from the PC's terminal",
                "hint": f"rce login {adapter_name}"}
    if cloud.blocked(cls):
        return cloud.refusal(cls)
    clean = {k: str(v) for k, v in values.items() if k != "device"}
    if cls.login_per_device:
        if not device_id:
            return {"ok": False, "message": "this login belongs to one device: open it on that device's page"}
        clean["device"] = str(device_id)
    try:
        ok, message = cls.login_with(clean)
    except Exception as exc:
        return {"ok": False, "message": f"{type(exc).__name__}: {exc}"}
    if ok is None:                            # one more step: the form stays open
        return {"ok": False, "pending": True, "message": message}
    return {"ok": bool(ok), "message": message}


def pair_start(dev: Device, inv: Inventory, adapter: str | None = None, force: bool = False) -> dict[str, Any]:
    from . import pairing
    chosen_name, cls = None, None
    for name in ([adapter] if adapter else dev.adapters):
        try:
            c = load(name)
        except AdapterNotFound:
            continue
        if c.needs_pairing or adapter:
            chosen_name, cls = name, c
            break
    if cls is None:
        return {"ok": True, "state": "none", "message": "no adapter of this device needs pairing"}
    missing = cls.dependency_missing()
    if missing:
        return {"ok": False, "state": "error", "message": f"package '{missing}' missing", "hint": f"rce setup {cls.extra or chosen_name}"}
    inst = cls(dev, inv)
    if inst.is_paired() and not force:
        return {"ok": True, "state": "done", "message": "already paired", "adapter": chosen_name}
    if pairing.is_active(dev.id):
        return {"ok": True, **(pairing.read_status(dev.id) or {})}
    return {"ok": True, **pairing.spawn_worker(dev.id, chosen_name)}


def status(dev: Device, inv: Inventory, adapter: str | None = None, runtime=None) -> dict[str, Any]:
    chosen, problems = choose_adapter(dev, inv, "status", adapter)
    if chosen is None:
        return {"ok": False, "message": "no adapter offers status", "problems": problems, "device": dev.id}
    if cloud.blocked(type(chosen)):
        return cloud.refusal(type(chosen), dev.id, "status")
    try:
        res = runtime.status(type(chosen), dev, inv) if runtime is not None else asyncio.run(chosen.status())
    except Exception as exc:
        return {"ok": False, "message": f"{type(exc).__name__}: {exc}", "adapter": chosen.name, "device": dev.id}
    return {**res.to_dict(), "adapter": chosen.name, "device": dev.id}
