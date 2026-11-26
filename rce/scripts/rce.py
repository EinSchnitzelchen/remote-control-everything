#!/usr/bin/env python3
"""rce - Remote Control Everything. Discover devices on your own LAN and control them.

    rce discover [--json] [--cidr 10.0.0.0/24] [--no-fritz] [--no-ports] [--all]
    rce list                                # inventory from the last scan
    rce show <device>                       # device = id, number from the list, ip or mac
    rce capabilities <device>               # adapters, actions, what is missing
    rce setup <extra> [<extra> ...]         # install an adapter's packages into the venv
    rce pair <device> [--adapter X] [--pin 123456] [--status] [--cancel] [--force]
    rce login <adapter>                     # interactive; run it in YOUR terminal, never via Claude
    rce do <device> <action> [args ...] [--adapter X] [--yes]
    rce rename <device> <name> | rce forget <device> | rce doctor

Output is JSON whenever stdout is not a terminal (that is what Claude reads); add --json to force it.
Runs inside its own virtualenv (scripts/.venv), created automatically on first use.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent


def _reexec_in_venv() -> None:
    if os.environ.get("RCE_NO_VENV") == "1":
        return
    sys.path.insert(0, str(SCRIPTS))
    import bootstrap
    if bootstrap.in_venv():
        return
    py = bootstrap.ensure_venv(quiet="--json" in sys.argv or not sys.stdout.isatty())
    import subprocess
    # subprocess instead of os.execv: execv on Windows mangles paths containing spaces.
    sys.exit(subprocess.call([str(py), str(Path(__file__).resolve()), *sys.argv[1:]]))


_reexec_in_venv()

for _stream in (sys.stdout, sys.stderr):   # Windows consoles default to cp1252; device names are UTF-8
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import argparse  # noqa: E402
import asyncio  # noqa: E402
import json  # noqa: E402

sys.path.insert(0, str(SCRIPTS))
from rce import __version__  # noqa: E402
from rce.inventory import Inventory  # noqa: E402
from rce.output import device_detail, device_table, emit_json  # noqa: E402

JSON_MODE = False


def out(payload: dict, human: str | None = None) -> None:
    """JSON for machines, a line for humans."""
    if JSON_MODE or not sys.stdout.isatty():
        emit_json(payload)
    else:
        print(human if human is not None else json.dumps(payload, indent=1, ensure_ascii=False, default=str))


def _resolve(inv: Inventory, ref: str):
    dev = inv.resolve(ref)
    if dev is None:
        out({"ok": False, "message": f"no device matches '{ref}'", "hint": "run 'rce discover' or 'rce list'"},
            f"No device matches '{ref}'. Run 'rce discover' or 'rce list'.")
        sys.exit(2)
    return dev


def _adapter_instance(dev, inv, name: str):
    from rce.adapters import load
    return load(name)(dev, inv)


# ---- commands -----------------------------------------------------------------------------
def cmd_discover(args) -> int:
    from rce.scan import scan
    devices, meta = scan(cidr=args.cidr, budget=args.budget, use_fritz=not args.no_fritz,
                         probe_ports=not args.no_ports, include_offline=args.all)
    if JSON_MODE or not sys.stdout.isatty():
        emit_json({"devices": [d.to_dict() for d in devices], "meta": meta})
    else:
        device_table(devices, meta, title=f"Devices on {meta['network']}")
    return 0


def cmd_list(args) -> int:
    inv = Inventory()
    order = inv.meta.get("last_order") or list(inv.devices)
    devices = [inv.devices[i] for i in order if i in inv.devices]
    if JSON_MODE or not sys.stdout.isatty():
        emit_json({"devices": [d.to_dict() for d in devices],
                   "meta": {"last_scan": inv.meta.get("last_scan"), "network": inv.meta.get("network")}})
    else:
        device_table(devices, title=f"Inventory (last scan {inv.meta.get('last_scan', 'never')})")
    return 0


def cmd_show(args) -> int:
    inv = Inventory()
    dev = _resolve(inv, args.device)
    if JSON_MODE or not sys.stdout.isatty():
        emit_json(dev.to_dict())
    else:
        device_detail(dev)
    return 0


def cmd_capabilities(args) -> int:
    from rce.adapters import AdapterNotFound, load
    inv = Inventory()
    dev = _resolve(inv, args.device)
    report = {"device": dev.id, "name": dev.name, "class": dev.device_class, "label": dev.label,
              "controllable": dev.controllable, "note": dev.note, "adapters": []}
    for name in dev.adapters:
        entry: dict = {"adapter": name}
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
            label=cls.label, available=missing is None, needs_pairing=cls.needs_pairing,
            needs_login=cls.needs_login, paired=inst.is_paired() if missing is None else None,
            actions=[a.to_dict() for a in inst.capabilities()])
        if missing:
            entry.update(missing_package=missing, install=f"rce setup {cls.extra or name}")
        elif cls.needs_pairing and not inst.is_paired():
            entry["next_step"] = f"rce pair {dev.id} --adapter {name}"
        elif cls.needs_login:
            entry["logged_in"] = inst.is_logged_in()
            if not entry["logged_in"]:
                entry["next_step"] = f"rce login {name}   (user runs this in their own terminal)"
        report["adapters"].append(entry)
    if JSON_MODE or not sys.stdout.isatty():
        emit_json(report)
    else:
        print(f"{dev.name} ({dev.id}) - {dev.label}")
        for a in report["adapters"]:
            flag = "ok" if a.get("available") else f"missing: {a.get('missing_package') or a.get('reason')}"
            print(f"  [{a['adapter']}] {a.get('label', '')}  {flag}  paired={a.get('paired')}  {a.get('next_step', '')}")
            for act in a.get("actions", []):
                argspec = " ".join(f"<{x['name']}>" if x["required"] else f"[{x['name']}]" for x in act["args"])
                print(f"      {act['name']} {argspec}  - {act['description']}{'  (confirm)' if act['confirm'] else ''}")
    return 0


def cmd_setup(args) -> int:
    import bootstrap
    done, missing = [], []
    for extra in args.extras:
        (done if bootstrap.install_extra(extra) else missing).append(extra)
    out({"ok": not missing, "installed": done, "unknown": missing},
        f"installed: {', '.join(done) or '-'}" + (f"  unknown: {', '.join(missing)}" if missing else ""))
    return 0 if not missing else 1


def _pick_pairing_adapter(dev, inv, wanted: str | None):
    from rce.adapters import AdapterNotFound, load
    names = [wanted] if wanted else dev.adapters
    for name in names:
        try:
            cls = load(name)
        except AdapterNotFound:
            continue
        if cls.needs_pairing or wanted:
            return name, cls
    return None, None


def cmd_pair(args) -> int:
    from rce import pairing
    inv = Inventory()
    dev = _resolve(inv, args.device)
    if args.status:
        status = pairing.read_status(dev.id) or {"state": "none", "message": "no pairing session"}
        out(status, f"{status.get('state')}: {status.get('message')}")
        return 0
    if args.cancel:
        pairing.cancel(dev.id)
        out({"ok": True, "message": "cancelled"}, "cancelled")
        return 0
    if args.pin:
        res = pairing.submit_pin(dev.id, args.pin)
        out(res, f"{res.get('state', '')}: {res.get('message')}")
        return 0 if res.get("ok") else 1
    name, cls = _pick_pairing_adapter(dev, inv, args.adapter)
    if not cls:
        out({"ok": True, "message": "no adapter of this device needs pairing", "adapters": dev.adapters},
            "No pairing needed.")
        return 0
    missing = cls.dependency_missing()
    if missing:
        out({"ok": False, "message": f"package '{missing}' missing", "hint": f"rce setup {cls.extra or name}"},
            f"Package '{missing}' missing. Run: rce setup {cls.extra or name}")
        return 4
    inst = cls(dev, inv)
    if inst.is_paired() and not args.force:
        out({"ok": True, "message": "already paired", "adapter": name, "hint": "use --force to pair again"},
            "Already paired (use --force to redo).")
        return 0
    if pairing.is_active(dev.id):
        status = pairing.read_status(dev.id)
        out(status, f"{status.get('state')}: {status.get('message')}")
        return 0
    status = pairing.spawn_worker(dev.id, name)
    out(status, f"{status.get('state')}: {status.get('message')}")
    return 0 if status.get("state") not in ("error",) else 1


def cmd_pair_worker(args) -> int:
    """Internal: runs detached, keeps the pairing session alive, waits for the PIN file."""
    from rce import pairing
    from rce.adapters import load
    from rce.adapters.base import PairContext
    inv = Inventory()
    dev = inv.devices.get(args.device)
    if dev is None:
        pairing.write_status(args.device, "error", "device vanished from inventory")
        return 1
    cls = load(args.adapter)
    inst = cls(dev, inv)

    async def get_pin(prompt: str):
        return await pairing.wait_for_pin(dev.id, prompt)

    def report(state: str, message: str):
        pairing.write_status(dev.id, state, message)

    ctx = PairContext(get_pin=get_pin, report=report)
    try:
        res = asyncio.run(inst.pair(ctx))
    except Exception as exc:
        pairing.write_status(dev.id, "error", f"{type(exc).__name__}: {exc}")
        return 1
    pairing.write_status(dev.id, "done" if res.ok else "error", res.message, hint=res.hint, data=res.data)
    return 0 if res.ok else 1


def cmd_login(args) -> int:
    from rce.adapters import AdapterNotFound, load
    if not sys.stdin.isatty():
        out({"ok": False, "message": "login is interactive and must run in the user's own terminal",
             "hint": f"ask the user to run: python scripts/rce.py login {args.adapter}"},
            "Run this command in your own terminal; it needs to ask for a password.")
        return 5
    try:
        cls = load(args.adapter)
    except AdapterNotFound:
        print(f"unknown adapter '{args.adapter}'")
        return 2
    login = getattr(cls, "login", None)
    if login is None:
        print(f"adapter '{args.adapter}' has no login step")
        return 0
    missing = cls.dependency_missing()
    if missing:
        import bootstrap
        bootstrap.install_extra(cls.extra or args.adapter)
    ok = login()
    return 0 if ok else 1


def cmd_do(args) -> int:
    from rce.adapters import AdapterNotFound, load
    from rce.adapters.base import MissingDependency
    inv = Inventory()
    dev = _resolve(inv, args.device)
    candidates = [args.adapter] if args.adapter else dev.adapters
    chosen = None
    fallback = None          # an adapter that could do it but is not paired / logged in yet
    problems = []
    for name in candidates:
        try:
            cls = load(name)
        except AdapterNotFound:
            problems.append(f"{name}: not implemented")
            continue
        inst = cls(dev, inv)
        if inst.action(args.action) is None:
            continue
        missing = cls.dependency_missing()
        if missing:
            problems.append(f"{name}: needs package {missing} (rce setup {cls.extra or name})")
            continue
        ready = inst.is_paired() and inst.is_logged_in()
        if not ready and not args.adapter:
            if fallback is None:
                fallback = inst
            problems.append(f"{name}: needs {'pairing' if cls.needs_pairing else 'login'} first")
            continue
        chosen = inst
        break
    if chosen is None and fallback is not None:
        chosen = fallback
    if chosen is None:
        out({"ok": False, "message": f"no adapter of {dev.id} can do '{args.action}'", "problems": problems,
             "hint": f"rce capabilities {dev.id}"}, f"No adapter can do '{args.action}'. " + "; ".join(problems))
        return 3
    act = chosen.action(args.action)
    if act.confirm and not args.yes:
        out({"ok": False, "message": f"'{args.action}' needs explicit confirmation", "adapter": chosen.name,
             "hint": "ask the user, then rerun with --yes"},
            f"'{args.action}' is a confirm-first action. Re-run with --yes once the user agreed.")
        return 6
    try:
        res = asyncio.run(chosen.do(args.action, args.args))
    except MissingDependency as exc:
        res_dict = {"ok": False, "message": str(exc), "hint": f"rce setup {exc.extra}"}
        out(res_dict, res_dict["message"])
        return 4
    except Exception as exc:
        res_dict = {"ok": False, "message": f"{type(exc).__name__}: {exc}", "adapter": chosen.name}
        out(res_dict, res_dict["message"])
        return 1
    payload = {**res.to_dict(), "adapter": chosen.name, "device": dev.id, "action": args.action}
    out(payload, res.message + (f"  ({res.hint})" if res.hint and not res.ok else ""))
    return 0 if res.ok else 1


def cmd_rename(args) -> int:
    inv = Inventory()
    dev = _resolve(inv, args.device)
    dev.name = args.name
    dev.extra["user_name"] = args.name
    inv.save()
    out({"ok": True, "id": dev.id, "name": args.name}, f"{dev.id} is now called '{args.name}'")
    return 0


def cmd_forget(args) -> int:
    inv = Inventory()
    dev = _resolve(inv, args.device)
    inv.devices.pop(dev.id, None)
    inv.save()
    from rce.adapters.base import CERTS_DIR
    for p in CERTS_DIR.glob(f"{dev.id}-*"):
        p.unlink(missing_ok=True)
    out({"ok": True, "forgot": dev.id}, f"forgot {dev.id}")
    return 0


def cmd_doctor(args) -> int:
    import platform
    from rce import netinfo
    ctx = netinfo.detect()
    report = {"python": sys.version.split()[0], "platform": platform.platform(), "venv": sys.prefix,
              "network": str(ctx.network), "local_ip": ctx.local_ip, "gateway": ctx.gateway,
              "interface": ctx.interface, "packages": {}}
    for pkg in ("zeroconf", "httpx", "rich", "netaddr", "keyring", "wakeonlan", "pychromecast", "androidtvremote2"):
        try:
            __import__(pkg)
            report["packages"][pkg] = "ok"
        except ImportError:
            report["packages"][pkg] = "missing"
    try:
        from rce.discovery.fritz_tr064 import gateway_has_tr064
        report["fritz_tr064"] = gateway_has_tr064(ctx.gateway)
    except Exception:
        report["fritz_tr064"] = False
    try:
        import keyring
        report["keyring_backend"] = type(keyring.get_keyring()).__name__
    except Exception as exc:
        report["keyring_backend"] = f"unavailable ({type(exc).__name__})"
    out(report, "\n".join(f"{k:>16}: {v}" for k, v in report.items()))
    return 0


# ---- parser -------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rce", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"rce {__version__}")
    p.add_argument("--json", action="store_true", help="force JSON output")
    sub = p.add_subparsers(dest="command", required=True)

    d = sub.add_parser("discover", help="scan the local network")
    d.add_argument("--cidr", help="network to scan instead of the auto-detected one")
    d.add_argument("--budget", type=float, default=6.0, help="seconds to listen for announcements (default 6)")
    d.add_argument("--no-fritz", action="store_true", help="skip the FRITZ!Box host list")
    d.add_argument("--no-ports", action="store_true", help="skip TCP signature port probes")
    d.add_argument("--all", action="store_true", help="include hosts known to ARP but not responding")
    d.set_defaults(func=cmd_discover)

    sub.add_parser("list", help="show the inventory from the last scan").set_defaults(func=cmd_list)

    s = sub.add_parser("show", help="details for one device")
    s.add_argument("device")
    s.set_defaults(func=cmd_show)

    c = sub.add_parser("capabilities", help="adapters and actions for a device")
    c.add_argument("device")
    c.set_defaults(func=cmd_capabilities)

    su = sub.add_parser("setup", help="install adapter packages")
    su.add_argument("extras", nargs="+")
    su.set_defaults(func=cmd_setup)

    pr = sub.add_parser("pair", help="one-time pairing with a device")
    pr.add_argument("device")
    pr.add_argument("--adapter")
    pr.add_argument("--pin", help="submit the code shown on the device")
    pr.add_argument("--status", action="store_true")
    pr.add_argument("--cancel", action="store_true")
    pr.add_argument("--force", action="store_true", help="pair again even if already paired")
    pr.set_defaults(func=cmd_pair)

    pw = sub.add_parser("_pair-worker")
    pw.add_argument("device")
    pw.add_argument("adapter")
    pw.set_defaults(func=cmd_pair_worker)

    lg = sub.add_parser("login", help="interactive vendor/device login (run in your own terminal)")
    lg.add_argument("adapter")
    lg.set_defaults(func=cmd_login)

    do = sub.add_parser("do", help="run an action")
    do.add_argument("device")
    do.add_argument("action")
    do.add_argument("args", nargs=argparse.REMAINDER)
    do.add_argument("--adapter")
    do.add_argument("--yes", action="store_true", help="confirm a confirm-first action")
    do.set_defaults(func=cmd_do)

    r = sub.add_parser("rename", help="give a device a name of your choosing")
    r.add_argument("device")
    r.add_argument("name")
    r.set_defaults(func=cmd_rename)

    f = sub.add_parser("forget", help="remove a device and its tokens")
    f.add_argument("device")
    f.set_defaults(func=cmd_forget)

    sub.add_parser("doctor", help="environment check").set_defaults(func=cmd_doctor)
    for name, sp in sub.choices.items():     # accept --json after the subcommand as well
        if name != "_pair-worker":
            sp.add_argument("--json", action="store_true", dest="json", default=argparse.SUPPRESS)
    return p


def main(argv: list[str] | None = None) -> int:
    global JSON_MODE
    args = build_parser().parse_args(argv)
    JSON_MODE = bool(getattr(args, "json", False))
    if getattr(args, "args", None):
        # argparse.REMAINDER swallows options placed after the action; pull ours back out.
        rest, it = [], iter(args.args)
        for a in it:
            if a == "--":
                continue
            if a == "--adapter":
                args.adapter = next(it, None)
            elif a.startswith("--adapter="):
                args.adapter = a.split("=", 1)[1]
            elif a == "--yes":
                args.yes = True
            elif a == "--json":
                JSON_MODE = True
            else:
                rest.append(a)
        args.args = rest
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
