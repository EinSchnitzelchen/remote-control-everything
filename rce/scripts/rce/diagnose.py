"""`rce diagnose <device>`: find out at which layer talking to a device breaks.

Stages, in order. Each returns ok / detail / hint, so the answer to "why does it not work" is the
first failed stage plus what to do about it:

    known      the device is in the inventory (has an address)
    reachable  it answers ping, shows up in the ARP table, or accepts a connection
    adapter    an adapter exists for it and can be loaded
    library    the adapter's package is installed and still matches the adapter's API contract
    ports      the ports this protocol needs are open on the device
    access     pairing / login for this device is in place
    protocol   a real status request through the adapter succeeds

The same report feeds `rce report`, the anonymised bundle a user can attach to an issue.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from . import contract
from .adapters import AdapterNotFound, load
from .inventory import Inventory
from .models import Device

MATURITY_NOTE = {
    "verified": None,
    "replay": "Tested against recorded traffic of a real device, not yet confirmed by a user on this model.",
    "simulated": "Tested against a protocol simulator written from the vendor documentation; never run on a real device.",
    "mock": "Only unit-tested with a mocked library; never run against a real device or a simulator.",
}


def _stage(name: str, ok: bool | None, detail: str, hint: str | None = None, **data: Any) -> dict[str, Any]:
    return {"stage": name, "ok": ok, "detail": detail, "hint": hint, **({"data": data} if data else {})}


async def _port_open(ip: str, port: int, timeout: float = 1.5) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout)
        writer.close()
        return True
    except Exception:
        return False


async def _ping(ip: str) -> bool:
    from .discovery.ping_sweep import _ping as ping_once
    return await ping_once(ip, asyncio.Semaphore(1), 900)


async def diagnose_async(dev: Device, inv: Inventory, adapter_name: str | None = None,
                         runtime=None) -> dict[str, Any]:
    stages: list[dict[str, Any]] = []

    # 1 known ------------------------------------------------------------------------------
    stages.append(_stage("known", True, f"{dev.name} ({dev.label}) at {dev.ip}",
                         class_=dev.device_class, confidence=dev.confidence, adapters=dev.adapters,
                         last_seen=dev.last_seen, has_mac=bool(dev.mac)))

    # 3 adapter (resolved early: the port list comes from it) ---------------------------------
    name = adapter_name or dev.adapter
    cls = None
    adapter_stage: dict[str, Any]
    if not name:
        adapter_stage = _stage("adapter", False, "rce has no adapter for this device class",
                               dev.note or "See references/protocols.md for what is supported; `rce probe` shows what "
                                           "the device offers over generic protocols.")
    else:
        try:
            cls = load(name)
            adapter_stage = _stage("adapter", True, f"{name} ({cls.label})", maturity=cls.maturity)
        except AdapterNotFound:
            adapter_stage = _stage("adapter", False, f"adapter '{name}' is not part of this build")
        except Exception as exc:
            adapter_stage = _stage("adapter", False, f"adapter '{name}' failed to load: {type(exc).__name__}: {exc}",
                                   "Run `rce doctor --deep`.")

    # 2 reachable --------------------------------------------------------------------------
    ports: list[int] = []
    if cls:
        try:
            ports = list(cls(dev, inv).device_ports())
        except Exception:
            ports = list(getattr(cls, "ports", []) or [])
    ping_ok = await _ping(dev.ip)
    open_ports = [p for p, ok in zip(ports, await asyncio.gather(*(_port_open(dev.ip, p) for p in ports))) if ok] \
        if ports else []
    arp_ok = False
    if not ping_ok and not open_ports:
        try:
            from .discovery import arp_table
            arp_ok = dev.ip in arp_table.read()
        except Exception:
            arp_ok = False
    reachable = ping_ok or bool(open_ports) or arp_ok
    if reachable:
        how = "answers ping" if ping_ok else "accepts connections" if open_ports else "is in the ARP table (ping blocked)"
        stages.append(_stage("reachable", True, f"{dev.ip} {how}"))
    else:
        hint = "The device is off, asleep, or has a new address. "
        hint += f"Try `rce do {dev.id} wake`, then `rce discover`." if dev.mac else \
            "Switch it on and run `rce discover` (its address may have changed)."
        hint += " If it is on: are this computer and the device in the same network (no VPN, no guest Wi-Fi)?"
        stages.append(_stage("reachable", False, f"{dev.ip} does not answer", hint))
    stages.append(adapter_stage)

    if cls is None:
        return _finish(dev, stages, None)

    inst = cls(dev, inv)

    # 4 library ----------------------------------------------------------------------------
    missing = cls.dependency_missing()
    if missing:
        stages.append(_stage("library", False, f"package '{missing}' is not installed",
                             f"rce setup {cls.extra or name}"))
    else:
        summary = contract.summarize(contract.check_adapter(cls))
        if summary["missing"]:
            first = summary["missing"][0]
            stages.append(_stage("library", False,
                                 f"the installed library no longer matches the adapter ({len(summary['missing'])} "
                                 f"symbol(s)), e.g. {first['entry']}: {first['detail']}",
                                 "The library was updated past what this adapter supports. Reinstall the tested "
                                 f"version: delete scripts/.venv/.extra-{cls.extra or name} and run "
                                 f"`rce setup {cls.extra or name}`; report this with `rce report {dev.id}`.",
                                 mismatches=summary["missing"]))
        else:
            stages.append(_stage("library", True, f"installed, {summary['total']} API symbols checked"
                                 if summary["total"] else "no third-party library needed"))

    # 5 ports ------------------------------------------------------------------------------
    if not ports:
        stages.append(_stage("ports", None, "this adapter uses no fixed TCP port (UDP, mDNS or dynamic ports)"))
    elif not reachable:
        stages.append(_stage("ports", None, "skipped: device not reachable"))
    elif open_ports:
        stages.append(_stage("ports", True, f"open: {', '.join(map(str, open_ports))}"
                             + (f"; closed: {', '.join(str(p) for p in ports if p not in open_ports)}"
                                if len(open_ports) < len(ports) else ""), open=open_ports, expected=ports))
    else:
        stages.append(_stage("ports", False, f"none of the ports this protocol needs is open ({', '.join(map(str, ports))})",
                             getattr(cls, "setup_hint", None) or
                             "The device answers, but not as this kind of device: it may be a different model than "
                             f"identified (`rce show {dev.id}`), or the feature is switched off in the device's settings.",
                             expected=ports))

    # 6 access -----------------------------------------------------------------------------
    try:
        paired, logged_in = inst.is_paired(), inst.is_logged_in()
    except Exception as exc:
        paired = logged_in = False
        stages.append(_stage("access", False, f"could not read stored credentials ({type(exc).__name__}: {exc})",
                             "Run `rce doctor`: the OS credential store may be unavailable."))
    else:
        from . import cloud
        if cloud.blocked(cls):
            info = cloud.describe(cls) or {}
            stages.append(_stage("access", False,
                                 f"this device is only reachable through {info.get('provider')}, and that has not "
                                 f"been agreed with the user", info.get("next_step"), cloud=info))
        elif cls.needs_pairing and not paired:
            stages.append(_stage("access", False, "not paired with this device yet", f"rce pair {dev.id}"))
        elif cls.needs_login and not logged_in:
            where = f"the user runs `rce login {name}` in their own terminal"
            if getattr(cls, "login_fields", None) and cls.login_on_phone:
                where += ", or fills in the login form on this device's page in the phone remote"
            stages.append(_stage("access", False, "no login stored for this adapter", where))
        else:
            stages.append(_stage("access", True, "paired" if cls.needs_pairing else
                                 "logged in" if cls.needs_login else "no pairing or login needed"))

    # 7 protocol ---------------------------------------------------------------------------
    blocked = next((s for s in stages if s["ok"] is False and s["stage"] in ("reachable", "library", "access")), None)
    if blocked:
        stages.append(_stage("protocol", None, f"skipped: fix '{blocked['stage']}' first"))
        return _finish(dev, stages, cls)
    t0 = time.perf_counter()
    try:
        if runtime is not None:
            loop = asyncio.get_running_loop()
            res = await asyncio.wait_for(loop.run_in_executor(None, runtime.status, cls, dev, inv), 30)
        else:
            res = await asyncio.wait_for(inst.status(), 25)
        took = round(time.perf_counter() - t0, 1)
        if res.ok:
            stages.append(_stage("protocol", True, f"status request answered in {took} s", status=res.data))
        else:
            stages.append(_stage("protocol", False, res.message, res.hint, seconds=took))
    except asyncio.TimeoutError:
        stages.append(_stage("protocol", False, "the status request hung for more than 25 s",
                             f"That is a bug in the adapter. Please send `rce report {dev.id}`."))
    except Exception as exc:
        stages.append(_stage("protocol", False, f"the adapter crashed: {type(exc).__name__}: {exc}",
                             f"That is a bug in the adapter (run `rce doctor --deep`). Please send `rce report {dev.id}`.",
                             exception=type(exc).__name__))
    return _finish(dev, stages, cls)


def _finish(dev: Device, stages: list[dict[str, Any]], cls) -> dict[str, Any]:
    failed = next((s for s in stages if s["ok"] is False), None)
    maturity = cls.maturity if cls else None
    note = MATURITY_NOTE.get(maturity or "", None)
    if failed:
        summary = f"Fails at '{failed['stage']}': {failed['detail']}"
    else:
        summary = "Everything works: the device answers through its adapter."
    return {
        "device": dev.id, "name": dev.name, "adapter": cls.name if cls else None, "maturity": maturity,
        "ok": failed is None, "failed_stage": failed["stage"] if failed else None, "summary": summary,
        "next_step": failed["hint"] if failed else None, "maturity_note": note, "stages": stages,
    }


def diagnose(dev: Device, inv: Inventory, adapter_name: str | None = None, runtime=None) -> dict[str, Any]:
    return asyncio.run(diagnose_async(dev, inv, adapter_name, runtime))
