#!/usr/bin/env python3
"""rce - Remote Control Everything. Discover devices on your own LAN and control them.

    rce onboard [--no-install]              # first-time setup in one go: scan, install, checklist
    rce discover [--json] [--cidr 10.0.0.0/24] [--no-fritz] [--no-ports] [--all] [--deep]
    rce list                                # inventory from the last scan
    rce show <device>                       # device = id, number from the list, ip or mac
    rce capabilities <device>               # adapters, actions, what is missing
    rce setup <extra> [<extra> ...]         # install an adapter's packages into the venv
    rce pair <device> [--adapter X] [--pin 123456] [--status] [--cancel] [--force]
    rce login <adapter>                     # interactive; run it in YOUR terminal, never via Claude
    rce do <device> <action> [args ...] [--adapter X] [--yes]
    rce rename <device> <name> | rce forget <device> | rce doctor [--deep]
    rce serve [--background] [--install|--uninstall|--url|--qr|--stop]   # phone web remote
    rce diagnose <device>                   # at which layer does it fail, and what to do
    rce report <device> [--note "..."]      # anonymised report for an issue
    rce probe <device> ports|mdns|upnp|dial|http <port> [path]|upnp-call <svc> <Action> [k=v]
    rce survey [<device>] [--all-ports]     # ways to talk to a device (all devices without an argument)
    rce listen [--seconds 20]               # what the devices announce on their own (passive)
    rce capture [<device> ...] [--seconds 30]   # what devices send, recorded by the FRITZ!Box
    rce traffic <device>                    # what was heard and captured for one device
    rce panel <device> [spec | set <file.json> | remove]   # a device's readings (heat, power, ink ...)
    rce place [list] | use <name> | use home | remove <name> --yes   # another network: its own data folder
    rce check                               # the quick round of every call: reachable? control answers? anything new?
    rce baseline [--fresh]                  # the exact picture: every device settled; follow `need` until done
    rce identify <device> --type T --maker M [--name N]   # store what the user says a device is
    rce abilities <device>                  # what the device can do, found out from the device itself
    rce autostart [status | on | off]       # phone remote at every logon; `off` removes it again
    rce scene list | save <name> "<device> <action> [args]" ... | run <name> | show <name> | delete <name>
    rce adapter scaffold <name> [--library pkg] [--port N] [--pairing] [--login]   # development

Output is JSON whenever stdout is not a terminal (that is what Claude reads); add --json to force it.
Runs inside its own virtualenv (scripts/.venv), created automatically on first use.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent

# pythonw.exe (used by the Windows autostart entry) starts without console streams: sys.stdout
# and sys.stderr are None and the first write would kill the process silently.
for _name in ("stdout", "stderr"):
    if getattr(sys, _name) is None:
        setattr(sys, _name, open(os.devnull, "w", encoding="utf-8"))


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
    # Deliberately not hidden (rce/proc.py): this child must write to the caller's terminal.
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
from rce.proc import HIDDEN  # noqa: E402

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
def _deep(inv: Inventory, listen_seconds: float = 12.0) -> dict:
    """The second look at every device: what it announces on its own, then the ways to talk to it."""
    from rce import survey, traffic
    heard = traffic.listen_and_store(seconds=listen_seconds, inv=inv)
    ways = survey.survey_all(inv)
    return {"message": ways["message"], "counts": ways["counts"], "devices": ways["devices"],
            "heard_from": sorted(heard["devices"]), "silent": heard["silent"], "hint": ways["hint"]}


def cmd_discover(args) -> int:
    from rce.scan import scan
    devices, meta = scan(cidr=args.cidr, budget=args.budget, use_fritz=not args.no_fritz,
                         probe_ports=not args.no_ports, include_offline=args.all, same_place=args.same_place)
    if meta.get("other_network"):
        other = meta["other_network"]
        out({"ok": False, **other, "devices": [d.to_dict() for d in devices], "meta": meta},
            f"{other['message']}\n{len(devices)} device(s) seen here.\n({other['hint']})")
        return 8
    deep = _deep(Inventory()) if args.deep else None
    if JSON_MODE or not sys.stdout.isatty():
        emit_json({"devices": [d.to_dict() for d in devices], "meta": meta, **({"ways": deep} if deep else {})})
    else:
        device_table(devices, meta, title=f"Devices on {meta['network']}")
        if deep:
            print()
            print(deep["message"])
            for row in deep["devices"]:
                print(f"  {row['name'][:30]:30} {row['best']:15} {row['verdict']}")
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
    from rce import api
    inv = Inventory()
    dev = _resolve(inv, args.device)
    report = api.capabilities(dev, inv)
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
    known = set(bootstrap.available_extras())
    missing = [e for e in args.extras if e not in known]
    done, failed = bootstrap.install_extras([e for e in args.extras if e in known])
    ok = not missing and not failed
    human = f"installed: {', '.join(done) or '-'}"
    if missing:
        human += f"\nunknown: {', '.join(missing)}  (known: {', '.join(bootstrap.available_extras())})"
    for f in failed:
        human += f"\nFAILED {f['extra']}: {f['hint'] or f['detail']}"
    out({"ok": ok, "installed": done, "unknown": missing, "failed": failed,
         "hint": None if ok else "the adapter stays listed but unavailable; other adapters are not affected"}, human)
    return 0 if ok else 1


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
        out({"ok": False, "message": "a login is typed by the user, never passed through chat",
             "hint": (f"the user fills in the login form on the device's page in the phone remote (`rce serve "
                      f"--url` prints the link), or runs in their own terminal: python scripts/rce.py login {args.adapter}")},
            "Run this command in your own terminal, or use the login form on the device's page in the phone "
            "remote; it needs to ask for a password.")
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
    from rce import cloud
    if cloud.blocked(cls):
        import textwrap
        info = cloud.describe(cls) or {}
        print(f"{cls.label}\n")
        print(textwrap.fill(info.get("summary", ""), 92))
        try:
            answer = input(f"\nControl these devices through {info.get('provider')}? [y/N] ").strip().lower()
        except EOFError:                      # nobody there to answer (NUL counts as a terminal on Windows): a no
            answer = ""
        if answer not in ("y", "yes", "j", "ja"):
            print("Nothing was changed.")
            return 1
        cloud.allow(args.adapter, via="terminal")
        print()
    missing = cls.dependency_missing()
    if missing:
        import bootstrap
        bootstrap.install_extra(cls.extra or args.adapter)
    ok = login()
    return 0 if ok else 1


def cmd_logout(args) -> int:
    """Remove the stored login of an adapter (tokens, keys). A cloud consent is revoked separately."""
    from rce import secrets, sidecar
    from rce.adapters import AdapterNotFound, load
    try:
        cls = load(args.adapter)
    except AdapterNotFound:
        out({"ok": False, "message": f"unknown adapter '{args.adapter}'"}, f"unknown adapter '{args.adapter}'")
        return 2
    if not cls.login_key:
        out({"ok": True, "message": f"adapter '{args.adapter}' stores no account login"},
            f"adapter '{args.adapter}' stores no account login")
        return 0
    if cls.sidecar:
        sidecar.shared(cls.sidecar).stop()
    removed = secrets.delete_secret(cls.login_key)
    text = f"stored login for '{args.adapter}' removed" if removed else f"no stored login for '{args.adapter}'"
    hint = None
    if removed and cls.cloud:
        hint = (f"The sign-in also exists on {cls.cloud.get('provider')}'s side (listed as a device or app in the "
                f"account); remove it there to end it completely.")
    out({"ok": True, "removed": removed, "message": text, "hint": hint}, text + (f"\n{hint}" if hint else ""))
    return 0


def cmd_cloud(args) -> int:
    """Which adapters use a vendor cloud, and the user's consent for them (SKILL.md rule 3)."""
    import textwrap
    from rce import cloud
    if args.cloud_cmd == "list":
        rows = cloud.listing()
        lines = []
        for r in rows:
            state = {"control": "all control through the cloud", "fallback": "local first, cloud as fallback",
                     "setup": "cloud only for the one-time login"}.get(r["use"], r["use"])
            consent = ("allowed" if r.get("consented") else "NOT allowed") if r["consent_required"] else "no consent needed"
            lines.append(f"{r['adapter']:<12} {r['provider']:<22} {state:<34} {consent}")
        out({"ok": True, "adapters": rows}, "\n".join(lines) or "no adapter uses a cloud")
        return 0
    if args.cloud_cmd == "allow":
        res = cloud.allow(args.adapter, via="cli")
        if res.get("ok") and (res.get("cloud") or {}).get("consented"):
            from rce.adapters import load
            cls = load(args.adapter)
            steps = []
            if cls.dependency_missing():
                steps.append(f"rce setup {cls.extra or args.adapter}")
            if cls.needs_login:
                steps.append(f"rce login {args.adapter}   (the user: login form on the device's page in the phone "
                             f"remote, or this command in their own terminal)")
            res["next_steps"] = steps
        human = res["message"] + "".join(f"\nnext: {s}" for s in res.get("next_steps", []))
        out(res, human)
        return 0 if res.get("ok") else 2
    if args.cloud_cmd == "revoke":
        res = cloud.revoke(args.adapter)
        out(res, res["message"] + (f"\n{res['hint']}" if res.get("hint") else ""))
        return 0
    if args.cloud_cmd == "show":
        from rce.adapters import AdapterNotFound, load
        try:
            info = cloud.describe(load(args.adapter))
        except AdapterNotFound:
            info = None
        if info is None:
            out({"ok": False, "message": f"'{args.adapter}' is unknown or uses no cloud"},
                f"'{args.adapter}' is unknown or uses no cloud")
            return 2
        out({"ok": True, **info}, f"{info['provider']} ({'official API' if info.get('official') else 'unofficial interface'})"
                                  f"\n\n{textwrap.fill(info.get('summary', ''), 92)}")
        return 0
    return 2


def cmd_do(args) -> int:
    from rce import api
    inv = Inventory()
    dev = _resolve(inv, args.device)
    payload, code = api.run_action(dev, inv, args.action, args.args, args.adapter, confirmed=args.yes)
    if code == 6:
        out(payload, f"'{args.action}' is a confirm-first action. Re-run with --yes once the user agreed.")
    elif code == 3:
        out(payload, f"No adapter can do '{args.action}'. " + "; ".join(payload.get("problems", [])))
    elif code == 7:
        out(payload, f"{payload['message']}.\n\n{(payload.get('cloud') or {}).get('summary', '')}\n\n"
                     f"If you agree: rce cloud allow {payload['adapter']}")
    else:
        out(payload, payload.get("message", "") + (f"  ({payload['hint']})" if payload.get("hint") and not payload.get("ok") else ""))
    return code


def cmd_diagnose(args) -> int:
    from rce import diagnose
    inv = Inventory()
    dev = _resolve(inv, args.device)
    res = diagnose.diagnose(dev, inv, args.adapter)
    lines = [f"{dev.name} ({dev.id}) via {res['adapter'] or 'no adapter'}"]
    for s in res["stages"]:
        mark = "ok  " if s["ok"] is True else "FAIL" if s["ok"] is False else "-   "
        lines.append(f"  {mark} {s['stage']:<10} {s['detail']}")
    lines.append(res["summary"])
    if res["next_step"]:
        lines.append(f"next: {res['next_step']}")
    if res["maturity_note"]:
        lines.append(f"note: {res['maturity_note']}")
    out(res, "\n".join(lines))
    return 0 if res["ok"] else 1


def cmd_report(args) -> int:
    from rce import diagnose, report
    inv = Inventory()
    dev = _resolve(inv, args.device)
    res = report.write(dev, inv, diagnose.diagnose(dev, inv, args.adapter), args.note)
    out({"ok": True, "path": res["path"], "markdown": res["markdown"],
         "hint": "Show the user the text and where the file is; they decide whether to post it. "
                 "It is anonymised (addresses, names, serials), but let them read it first."},
        f"{res['markdown']}\nsaved to {res['path']}")
    return 0


def cmd_probe(args) -> int:
    from rce import probe
    inv = Inventory()
    dev = _resolve(inv, args.device)
    what, rest = args.what, args.args
    if what == "ports":
        res = asyncio.run(probe.ports(dev))
    elif what == "mdns":
        res = asyncio.run(probe.mdns(dev))
    elif what == "upnp":
        res = asyncio.run(probe.upnp(dev))
    elif what == "dial":
        res = asyncio.run(probe.dial(dev))
    elif what == "http":
        if len(rest) < 1 or not rest[0].isdigit():
            res = {"ok": False, "message": "usage: rce probe <device> http <port> [path]"}
        else:
            res = asyncio.run(probe.http(dev, int(rest[0]), rest[1] if len(rest) > 1 else "/"))
    elif what == "upnp-call":
        if len(rest) < 2:
            res = {"ok": False, "message": "usage: rce probe <device> upnp-call <service> <Action> [Name=value ...]"}
        else:
            service, action, params = rest[0], rest[1], dict(p.split("=", 1) for p in rest[2:] if "=" in p)
            if probe.needs_confirmation(action) and not args.yes:
                res = {"ok": False, "needs_confirmation": True,
                       "message": f"'{action}' changes the device's state and needs explicit confirmation",
                       "hint": "show the user the exact call, then rerun with --yes"}
                out(res, res["message"])
                return 6
            res = asyncio.run(probe.upnp_call(dev, service, action, params))
    else:
        res = {"ok": False, "message": f"unknown probe '{what}'", "hint": "ports, mdns, upnp, upnp-call, dial, http"}
    out({**res, "device": dev.id, "probe": what},
        res.get("message", "") + (f"\n{json.dumps(res.get('data'), indent=1, ensure_ascii=False)}" if res.get("data") else "")
        + (f"\n({res['hint']})" if res.get("hint") else ""))
    return 0 if res.get("ok") else 1


def cmd_survey(args) -> int:
    from rce import survey
    inv = Inventory()
    if not args.device:
        res = survey.survey_all(inv, include_offline=args.all)
        lines = [res["message"]]
        for r in res["devices"]:
            lines.append(f"  {r['name'][:30]:30} {r['best']:15} {r['verdict']}")
        out(res, "\n".join(lines) + f"\n({res['hint']})")
        return 0
    dev = _resolve(inv, args.device)
    res = survey.survey(dev, inv, all_ports=args.all_ports)
    lines = [f"{dev.name}: {res['verdict']}"]
    for w in res["ways"]:
        lines.append(f"  [{w['state']}] {w['way']}" + (f" - {w['detail']}" if w.get("detail") else ""))
    lines += [f"  note: {n}" for n in res["notes"]]
    if res.get("next"):
        lines.append(f"next: {res['next']}")
    out(res, "\n".join(lines))
    return 0


def cmd_listen(args) -> int:
    from rce import traffic
    res = traffic.listen_and_store(seconds=max(3.0, min(args.seconds, 300.0)), inv=Inventory())
    lines = [res["message"]]
    for dev_id, entries in res["devices"].items():
        lines.append(f"  {dev_id}: " + "; ".join(e["summary"] for e in entries[:3]))
    out(res, "\n".join(lines) + f"\n({res['hint']})")
    return 0


def cmd_capture(args) -> int:
    from rce import fritzcap
    inv = Inventory()
    devices = [_resolve(inv, ref) for ref in args.devices] or [d for d in inv.devices.values() if d.alive]
    res = fritzcap.capture_and_store(devices, inv, seconds=max(5.0, min(args.seconds, 300.0)), iface=args.iface)
    lines = [res["message"]]
    for dev_id, summary in (res.get("devices") or {}).items():
        lines += [f"  {dev_id}: {line}" for line in summary["reading"]]
    out(res, "\n".join(lines) + (f"\n({res['hint']})" if res.get("hint") else ""))
    return 0 if res.get("ok") else 1


def cmd_traffic(args) -> int:
    from rce import traffic
    inv = Inventory()
    dev = _resolve(inv, args.device)
    data = traffic.stored(dev)
    res = {"ok": True, "device": dev.id, **data,
           "message": "nothing recorded yet for this device" if not data else "stored observations",
           "hint": None if data else "rce listen   (announcements)   or   rce capture " + dev.id}
    out(res)
    return 0


def cmd_panel(args) -> int:
    from rce import panels
    inv = Inventory()
    dev = _resolve(inv, args.device)
    what = args.what or "show"
    if what == "spec":
        spec, origin = panels.spec_for(dev)
        res = {"ok": spec is not None, "device": dev.id, "origin": origin, "spec": spec,
               "message": f"panel spec from {origin}" if spec else "no panel for this device"}
    elif what == "set":
        if not args.file:
            res = {"ok": False, "message": "usage: rce panel <device> set <file.json>"}
        else:
            try:
                spec = json.loads(Path(args.file).read_text(encoding="utf-8"))
            except Exception as exc:
                spec, res = None, {"ok": False, "message": f"cannot read {args.file} ({type(exc).__name__}: {exc})"}
            if spec is not None:
                res = panels.install(dev, spec)
                if res["ok"]:
                    res["reading"] = panels.read(dev, inv)
                    res["message"] += "; first read: " + res["reading"]["message"]
    elif what == "remove":
        res = panels.remove(dev)
    elif what == "show":
        res = panels.read(dev, inv)
    else:
        res = {"ok": False, "message": f"unknown panel command '{what}'", "hint": "show, spec, set <file>, remove"}
    lines = [res.get("message", "")]
    for r in res.get("readings") or (res.get("reading") or {}).get("readings") or []:
        value = "-" if r.get("value") is None else f"{r['value']} {r.get('unit') or ''}".strip()
        lines.append(f"  {r.get('label', r['key']):24} {value}" + (f"   ({r['error']})" if r.get("error") else ""))
    lines += [f"  problem: {p}" for p in res.get("problems") or []]
    out(res, "\n".join(lines) + (f"\n({res['hint']})" if res.get("hint") else ""))
    return 0 if res.get("ok") else 1


def _procedure_out(payload: dict, code: int) -> int:
    lines = [payload.get("message", "")]
    need = payload.get("need")
    if need:
        lines.append(f"needed: {need['id']}")
        if need.get("ask"):
            lines.append(need["ask"])
        lines += [f"  {key}: {need[key]}" for key in ("run", "answer", "yes", "no", "skip", "declined", "run_anyway") if need.get(key)]
    if payload.get("overview"):
        lines += ["", payload["overview"]["text"]]
    for problem in payload.get("problems") or []:
        lines.append(f"! {problem['name']}: {problem.get('summary')}  -> {problem.get('next_step')}")
    out(payload, "\n".join(lines))
    return code


def cmd_baseline(args) -> int:
    from rce import procedure
    return _procedure_out(*procedure.baseline(fresh=args.fresh, accept_network=args.accept_network,
                                              no_capture=args.no_capture, capture=args.capture, skip=args.skip))


def cmd_check(args) -> int:
    from rce import procedure
    return _procedure_out(*procedure.check(capture=args.capture))


def cmd_identify(args) -> int:
    from rce import procedure
    inv = Inventory()
    dev = _resolve(inv, args.device)
    res = procedure.declare(dev, inv, args.type, args.maker, args.name)
    out(res, res["message"])
    return 0 if res["ok"] else 1


def cmd_abilities(args) -> int:
    from rce import abilities
    inv = Inventory()
    dev = _resolve(inv, args.device)
    res = abilities.collect(dev, inv)
    inv.save()
    lines = [f"{dev.name}: {res['summary']}"] + [f"  [{e['source']}] {e['what']}" for e in res["entries"]]
    out({"ok": True, "device": dev.id, **res}, "\n".join(lines))
    return 0


def cmd_autostart(args) -> int:
    from rce import procedure
    res = procedure.autostart(args.what or "status")
    lines = [res["message"]] + ([f"remove it again with: {res['remove_with']}"] if res.get("autostart") else [])
    out(res, "\n".join(lines))
    return 0 if res.get("ok") else 1


def cmd_place(args) -> int:
    """Places keep each network's devices, pairings and logins apart (rce/places.py)."""
    from rce import places, serve
    what = args.what or "list"
    if what == "list":
        res = places.listing()
    elif what == "use" and args.name:
        cfg = serve.load_config()
        was_running = serve.is_running(cfg)
        res = places.use(args.name)
        if res["ok"] and was_running:
            # the phone remote belongs to a place: stop the old one, start it for the new place
            serve.stop_running(cfg)
            import subprocess
            started = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--json", "serve", "--background"],
                                     capture_output=True, text=True, timeout=60, **HIDDEN)
            try:
                res["remote"] = json.loads(started.stdout)
            except Exception:
                res["remote"] = {"ok": False, "message": "the phone remote did not restart; run: rce serve --background"}
        if res["ok"]:
            res["hint"] = ("An empty place: run `rce onboard` to scan this network." if res.get("new") else
                           "Run `rce discover` to see what is on now.")
            if res.get("remote", {}).get("urls"):
                res["hint"] += " The phone remote's link at this place: " + res["remote"]["urls"][0]
    elif what == "remove" and args.name:
        if not args.yes:
            res = {"ok": False, "needs_confirmation": True,
                   "message": f"removing '{args.name}' deletes its devices, pairings, scenes and panels",
                   "hint": "ask the user, then rerun with --yes"}
            out(res, res["message"])
            return 6
        res = places.remove(args.name)
    else:
        res = {"ok": False, "message": "usage: rce place [list] | use <name> | use home | remove <name> --yes"}
    out(res, res["message"] + (f"\n({res['hint']})" if res.get("hint") else ""))
    return 0 if res.get("ok") else 1


def cmd_onboard(args) -> int:
    """Scan, install what the found devices need, and say what is left to do."""
    import bootstrap
    from rce import onboard, serve
    from rce.scan import scan
    devices, meta = scan(cidr=args.cidr, budget=args.budget)
    if meta.get("other_network"):
        other = meta["other_network"]
        out({"ok": False, **other, "devices_seen": len(devices)}, f"{other['message']} ({other['hint']})")
        return 8
    warnings: list[dict] = meta.get("warnings") or []
    installed: list[str] = []
    failed: list[dict] = []
    needed = onboard.needed_extras(devices)
    if needed and not args.no_install:
        installed, failed = bootstrap.install_extras(sorted(needed))
        import importlib
        importlib.invalidate_caches()
    inv = Inventory()
    order = inv.meta.get("last_order") or list(inv.devices)
    devices = [inv.devices[i] for i in order if i in inv.devices]
    cfg = serve.load_config()
    remote = {"running": serve.is_running(cfg), "urls": serve.remote_urls(cfg), "autostart": serve.autostart_path().exists()}
    report = onboard.build(devices, inv, installed=installed, failed=failed, warnings=warnings, remote=remote,
                           scan_meta={k: meta.get(k) for k in ("network", "duration_s", "hosts_seen")})
    if needed and args.no_install:
        report["not_installed"] = needed
    if not args.quick:
        # every device, also the ones without an adapter: what does it announce, how could it be reached?
        from rce import panels
        report["ways"] = _deep(inv)
        report["panels"] = [d.id for d in inv.devices.values() if d.alive and panels.has_panel(d)]
    ways_line = [f"Ways in: {report['ways']['message']}"] if report.get("ways") else []
    out(report, "\n\n".join([onboard.human(report), *ways_line]))
    return 0


def cmd_scene(args) -> int:
    from rce import scenes
    return scenes.cli(args, out)


def cmd_adapter(args) -> int:
    from rce import scaffold
    res = scaffold.scaffold(args.name, label=args.label, library=args.library, port=args.port,
                            pairing=args.pairing, login=args.login)
    human = res["message"]
    for f in res.get("created", []):
        human += f"\n  created {f}"
    for f in res.get("existing", []):
        human += f"\n  exists  {f}"
    for step in res.get("next_steps", []):
        human += f"\n  next: {step}"
    out(res, human)
    return 0 if res["ok"] else 1


def cmd_serve(args) -> int:
    from rce import serve
    cfg = serve.load_config()
    if args.install:
        res = serve.install_autostart()
        res["urls"] = serve.remote_urls(cfg)
        out(res, f"Autostart installed: {res.get('installed')}\nOpen on your phone: " + "\n  ".join(res["urls"]) +
            (f"\n{res.get('note')}" if res.get("note") else ""))
        return 0 if res.get("ok") else 1
    if args.uninstall:
        res = serve.uninstall_autostart()
        out(res, f"Autostart removed: {res.get('removed') or 'nothing to remove'}")
        return 0
    if args.url or args.qr:
        running = serve.is_running(cfg)
        urls = serve.remote_urls(cfg)
        res = {"running": running, "urls": urls, "port": cfg["port"],
               "qr_page": f"http://localhost:{cfg['port']}/qr  (open on this PC, scan with the phone)"}
        human = ("running" if running else "not running") + "\n" + "\n".join(urls)
        if args.qr and urls:
            try:
                from rce import qr
                from rce.inventory import RCE_HOME
                res["qr_svg"] = str(qr.save_svg(urls[0], RCE_HOME / "remote-qr.svg"))
                res["qr_terminal"] = qr.terminal(urls[0])
                human += "\n\n" + res["qr_terminal"] + f"\n\nalso saved as {res['qr_svg']}"
            except Exception as exc:
                res["qr_error"] = f"{type(exc).__name__}: {exc}"
                human += f"\n(QR code unavailable: {exc})"
        if not running:
            human += "\nstart it with: rce serve --background   (or --install for every logon)"
        out(res, human)
        return 0
    if args.stop:
        ok = serve.stop_running(cfg)
        out({"ok": ok}, "stopped" if ok else "no server was running")
        return 0 if ok else 1
    if args.background:
        if serve.is_running(cfg):
            out({"ok": True, "message": "already running", "urls": serve.remote_urls(cfg)}, "already running")
            return 0
        started = serve._spawn_detached([str(serve._venv_pythonw()), str(serve._rce_script()), "serve"] +
                                        (["--port", str(args.port)] if args.port else []))
        import time
        for _ in range(20):
            time.sleep(0.25)
            if serve.is_running(cfg):
                break
        res = {"ok": serve.is_running(cfg), "started": started, "urls": serve.remote_urls(cfg)}
        out(res, ("running in the background\n" if res["ok"] else "failed to start\n") + "\n".join(res["urls"]))
        return 0 if res["ok"] else 1
    return serve.run(port=args.port, host=args.host)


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
    try:
        from rce import preflight
        report["warnings"] = preflight.check()
    except Exception:
        report["warnings"] = []
    human = "\n".join(f"{k:>16}: {v}" for k, v in report.items() if k != "warnings")
    for w in report["warnings"]:
        human += f"\n! {w.get('message')}" + (f"\n  {w.get('hint')}" if w.get("hint") else "")
    if getattr(args, "deep", False):
        report["adapters"] = _adapter_health()
        human += "\n\nadapters (library installed / contract against the installed version / maturity):"
        for a in report["adapters"]:
            state = "not installed" if not a["installed"] else \
                ("compatible" if a["compatible"] else f"INCOMPATIBLE ({len(a['mismatches'])} symbols)")
            human += f"\n  {a['adapter']:<18} {a.get('version') or '-':<10} {state:<28} {a['maturity']}"
            for m in a["mismatches"][:3]:
                human += f"\n      {m['entry']}  ->  {m['detail']}"
    out(report, human)
    return 0


def _adapter_health() -> list[dict]:
    """Per adapter: is its library installed, which version, and does it still match the adapter's contract?"""
    from importlib import metadata
    from rce import contract
    from rce.adapters import REGISTRY, load
    rows = []
    for name in sorted(REGISTRY):
        row = {"adapter": name, "installed": True, "compatible": True, "mismatches": [], "version": None,
               "maturity": "mock"}
        try:
            cls = load(name)
        except Exception as exc:
            row.update(installed=False, compatible=False,
                       mismatches=[{"entry": "import", "detail": f"{type(exc).__name__}: {exc}"}])
            rows.append(row)
            continue
        row["maturity"] = cls.maturity
        if cls.dependency_missing():
            row.update(installed=False, compatible=False, install=f"rce setup {cls.extra or name}")
            rows.append(row)
            continue
        if cls.import_check:
            root = cls.import_check.split(".")[0]
            try:
                dists = metadata.packages_distributions().get(root) or []
                row["version"] = metadata.version(dists[0]) if dists else None
            except Exception:
                pass
        summary = contract.summarize(contract.check_adapter(cls))
        row["compatible"] = not summary["missing"]
        row["mismatches"] = summary["missing"]
        row["checked_symbols"] = summary["total"]
        rows.append(row)
    return rows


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
    d.add_argument("--same-place", action="store_true",
                   help="the router was replaced: accept the new one for this inventory")
    d.add_argument("--deep", action="store_true",
                   help="also listen to what devices announce and look for ways to talk to each one (about 20 s more)")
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

    lo = sub.add_parser("logout", help="remove an adapter's stored login")
    lo.add_argument("adapter")
    lo.set_defaults(func=cmd_logout)

    cl = sub.add_parser("cloud", help="adapters that use a vendor cloud, and the user's consent for them")
    clsub = cl.add_subparsers(dest="cloud_cmd", required=True)
    clsub.add_parser("list", help="cloud use and consent state of every adapter")
    for verb, text in (("show", "what agreeing would mean"), ("allow", "record the user's consent"),
                       ("revoke", "take the consent back")):
        cv = clsub.add_parser(verb, help=text)
        cv.add_argument("adapter")
    cl.set_defaults(func=cmd_cloud)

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

    dr = sub.add_parser("doctor", help="environment check")
    dr.add_argument("--deep", action="store_true",
                    help="also check every adapter's library against its API contract")
    dr.set_defaults(func=cmd_doctor)

    dg = sub.add_parser("diagnose", help="find the layer at which talking to a device fails")
    dg.add_argument("device")
    dg.add_argument("--adapter")
    dg.set_defaults(func=cmd_diagnose)

    rp = sub.add_parser("report", help="anonymised device report for an issue")
    rp.add_argument("device")
    rp.add_argument("--adapter")
    rp.add_argument("--note", help="what the user observed, in their words")
    rp.set_defaults(func=cmd_report)

    pb = sub.add_parser("probe", help="inspect a device over open protocols (ports, mdns, upnp, dial, http)")
    pb.add_argument("device")
    pb.add_argument("what", choices=["ports", "mdns", "upnp", "upnp-call", "dial", "http"])
    pb.add_argument("args", nargs=argparse.REMAINDER)
    pb.add_argument("--yes", action="store_true", help="confirm a state-changing upnp-call")
    pb.set_defaults(func=cmd_probe)

    sy = sub.add_parser("survey", help="look for ways to talk to a device (all devices without an argument)")
    sy.add_argument("device", nargs="?")
    sy.add_argument("--all-ports", action="store_true", help="probe every TCP port of one device (about a minute)")
    sy.add_argument("--all", action="store_true", help="include devices that are offline")
    sy.set_defaults(func=cmd_survey)

    ls = sub.add_parser("listen", help="passively collect what devices announce (broadcast, multicast)")
    ls.add_argument("--seconds", type=float, default=20.0)
    ls.set_defaults(func=cmd_listen)

    cp = sub.add_parser("capture", help="record what devices send, through the FRITZ!Box (needs its login)")
    cp.add_argument("devices", nargs="*")
    cp.add_argument("--seconds", type=float, default=30.0)
    cp.add_argument("--iface", help="FRITZ!Box capture interface (default: the LAN bridge)")
    cp.set_defaults(func=cmd_capture)

    tr = sub.add_parser("traffic", help="what was heard and captured for one device")
    tr.add_argument("device")
    tr.set_defaults(func=cmd_traffic)

    pn = sub.add_parser("panel", help="a device's readings; install a panel spec for a device")
    pn.add_argument("device")
    pn.add_argument("what", nargs="?", help="show (default), spec, set <file.json>, remove")
    pn.add_argument("file", nargs="?")
    pn.set_defaults(func=cmd_panel)

    bl = sub.add_parser("baseline", help="the exact picture of the network: every device settled; follow `need` until done")
    bl.add_argument("--fresh", action="store_true", help="start over (what the user declared is kept)")
    bl.add_argument("--accept-network", action="store_true", help="go on although the network check found an obstacle")
    bl.add_argument("--no-capture", action="store_true", help="the user declined the router login")
    bl.add_argument("--capture", action="store_true", help="record the unresolved devices now (blocks about two minutes)")
    bl.add_argument("--skip", metavar="STEP", help="a setup step the user does not want, e.g. cloud:alexa")
    bl.set_defaults(func=cmd_baseline)

    ck = sub.add_parser("check", help="the quick round: every device reachable? every control route answering? anything new?")
    ck.add_argument("--capture", action="store_true", help="record new unresolved devices now (blocks about two minutes)")
    ck.set_defaults(func=cmd_check)

    idn = sub.add_parser("identify", help="store what the user says a device is")
    idn.add_argument("device")
    idn.add_argument("--type")
    idn.add_argument("--maker")
    idn.add_argument("--name")
    idn.set_defaults(func=cmd_identify)

    ab = sub.add_parser("abilities", help="what a device can do, found out from the device itself")
    ab.add_argument("device")
    ab.set_defaults(func=cmd_abilities)

    au = sub.add_parser("autostart", help="phone remote at every logon: status | on | off")
    au.add_argument("what", nargs="?")
    au.set_defaults(func=cmd_autostart)

    pl = sub.add_parser("place", help="one data folder per network: list | use <name> | use home | remove <name>")
    pl.add_argument("what", nargs="?")
    pl.add_argument("name", nargs="?")
    pl.add_argument("--yes", action="store_true")
    pl.set_defaults(func=cmd_place)

    ob = sub.add_parser("onboard", help="first-time setup: scan, install what is needed, checklist")
    ob.add_argument("--cidr", help="network to scan instead of the auto-detected one")
    ob.add_argument("--budget", type=float, default=6.0)
    ob.add_argument("--no-install", action="store_true", help="only report which packages would be installed")
    ob.add_argument("--quick", action="store_true", help="skip listening and the survey of every device")
    ob.set_defaults(func=cmd_onboard)

    sc = sub.add_parser("scene", help="named sequences of actions across devices")
    sc.add_argument("verb", choices=["list", "save", "run", "delete", "show"])
    sc.add_argument("name", nargs="?")
    sc.add_argument("steps", nargs="*", help='for save: one quoted step per argument, e.g. "tv launch netflix"')
    sc.set_defaults(func=cmd_scene)

    ad = sub.add_parser("adapter", help="development: generate the files for a new adapter")
    ad.add_argument("verb", choices=["scaffold"])
    ad.add_argument("name")
    ad.add_argument("--label")
    ad.add_argument("--library", help="PyPI package the adapter wraps, if any")
    ad.add_argument("--port", type=int, default=80)
    ad.add_argument("--pairing", action="store_true")
    ad.add_argument("--login", action="store_true")
    ad.set_defaults(func=cmd_adapter)

    sv = sub.add_parser("serve", help="web remote for phones on the same network")
    sv.add_argument("--port", type=int, help=f"listen port (default {8765})")
    sv.add_argument("--host", help="bind address (default 0.0.0.0)")
    sv.add_argument("--background", action="store_true", help="start detached and return")
    sv.add_argument("--install", action="store_true", help="start at every logon (autostart)")
    sv.add_argument("--uninstall", action="store_true", help="remove the autostart entry")
    sv.add_argument("--url", action="store_true", help="print the phone URL and whether the server runs")
    sv.add_argument("--qr", action="store_true", help="print the phone URL as a QR code (and save it as SVG)")
    sv.add_argument("--stop", action="store_true", help="stop a running server")
    sv.set_defaults(func=cmd_serve)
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
