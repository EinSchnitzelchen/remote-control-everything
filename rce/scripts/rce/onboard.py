"""`rce onboard`: from nothing to "these devices work, these need one step" in a single command.

    1. preflight   things that would make the scan or the phone remote fail (VPN, public network profile ...)
    2. scan        the local network
    3. install     only the packages the found devices need, in one resolver run
    4. checklist   per device: ready / needs a code / needs a login / unavailable, with the exact next step
    5. remote      whether the phone remote runs and how to open it

The result is one JSON document. Claude walks the user through `next_steps` in order; a person
reading the terminal gets the same as a short list.
"""
from __future__ import annotations

from typing import Any

from . import cloud
from .adapters import AdapterNotFound, load
from .inventory import Inventory
from .models import Device


def needed_extras(devices: list[Device]) -> dict[str, list[str]]:
    """extra name -> device ids that need it, for adapters whose package is not installed yet."""
    out: dict[str, list[str]] = {}
    for dev in devices:
        if dev.controllable == "no" or dev.extra.get("hidden"):
            continue
        for name in dev.adapters:
            try:
                cls = load(name)
            except Exception:
                continue
            if cloud.blocked(cls):
                continue                   # nothing is downloaded for a cloud route the user has not agreed to
            if cls.extra and cls.dependency_missing():
                out.setdefault(cls.extra, []).append(dev.id)
    return out


def device_state(dev: Device, inv: Inventory) -> dict[str, Any]:
    """Where one device stands, judged by its first usable adapter."""
    entry: dict[str, Any] = {"id": dev.id, "name": dev.name, "label": dev.label, "ip": dev.ip, "alive": dev.alive}
    if not dev.adapters:
        entry.update(state="unsupported", detail=dev.note or "rce has no adapter for this kind of device")
        return entry
    blocked: dict[str, Any] | None = None
    for name in dev.adapters:
        try:
            cls = load(name)
        except AdapterNotFound:
            continue
        except Exception as exc:
            blocked = blocked or {"state": "unavailable", "adapter": name,
                                  "detail": f"adapter failed to load ({type(exc).__name__})"}
            continue
        if name == "wol" and len(dev.adapters) > 1:
            continue                                   # Wake-on-LAN alone does not make a device "ready"
        if cloud.blocked(cls):
            info = cloud.describe(cls) or {}
            blocked = blocked or {"state": "needs_cloud", "adapter": name, "maturity": cls.maturity,
                                  "provider": info.get("provider"), "official": info.get("official"),
                                  "detail": info.get("summary") or "controlled through the vendor's cloud",
                                  "step": f"rce cloud allow {name}", "on_phone": True}
            continue
        missing = cls.dependency_missing()
        if missing:
            blocked = blocked or {"state": "unavailable", "adapter": name, "maturity": cls.maturity,
                                  "detail": f"package '{missing}' is not installed",
                                  "step": f"rce setup {cls.extra or name}"}
            continue
        inst = cls(dev, inv)
        try:
            paired, logged_in = inst.is_paired(), inst.is_logged_in()
        except Exception:
            paired = logged_in = False
        if cls.needs_pairing and not paired:
            blocked = blocked or {"state": "needs_pairing", "adapter": name, "maturity": cls.maturity,
                                  "detail": "one-time pairing: a code on the device's screen or a button press",
                                  "step": f"rce pair {dev.id}", "on_phone": True}
            continue
        if cls.needs_login and not logged_in:
            form = bool(getattr(cls, "login_fields", None)) and cls.login_on_phone
            blocked = blocked or {"state": "needs_login", "adapter": name, "maturity": cls.maturity,
                                  "detail": "one-time login (the password is typed by the user, never in chat)",
                                  "step": f"rce login {name}", "on_phone": form}
            continue
        entry.update(state="ready", adapter=name, maturity=cls.maturity,
                     actions=[a.name for a in inst.capabilities()][:12])
        if blocked and blocked.get("state") in ("needs_pairing", "needs_login"):
            # usable now through a simpler protocol; the device's main adapter offers more after one step
            entry["more_with"] = {k: blocked[k] for k in ("state", "adapter", "step", "detail", "on_phone") if k in blocked}
        return entry
    entry.update(blocked or {"state": "unsupported", "detail": "no usable adapter"})
    return entry


def build(devices: list[Device], inv: Inventory, installed: list[str] | None = None,
          failed: list[dict[str, Any]] | None = None, warnings: list[dict[str, Any]] | None = None,
          remote: dict[str, Any] | None = None, scan_meta: dict[str, Any] | None = None) -> dict[str, Any]:
    states = [device_state(d, inv) for d in devices if not d.extra.get("hidden")]
    groups: dict[str, list[dict[str, Any]]] = {k: [] for k in
                                               ("ready", "needs_pairing", "needs_login", "needs_cloud",
                                                "unavailable", "unsupported")}
    for s in states:
        groups[s["state"]].append(s)

    steps: list[dict[str, Any]] = []
    for w in warnings or []:
        steps.append({"kind": "fix", "text": w["message"], "how": w.get("hint")})
    for s in groups["needs_pairing"]:
        steps.append({"kind": "pair", "device": s["id"], "text": f"Pair {s['name']} ({s['label']})",
                      "how": f"{s['step']}  - then pass the code the device shows with --pin; "
                             f"or open the device in the phone remote"})
    seen_logins: set[str] = set()
    for s in groups["needs_login"]:
        if s["adapter"] in seen_logins:
            continue
        seen_logins.add(s["adapter"])
        names = ", ".join(x["name"] for x in groups["needs_login"] if x["adapter"] == s["adapter"])
        how = f"the user runs `{s['step']}` in their own terminal"
        if s.get("on_phone"):
            how += ", or fills in the login form on the device's page in the phone remote"
        steps.append({"kind": "login", "adapter": s["adapter"], "text": f"Log in for {names}", "how": how})
    seen_clouds: set[str] = set()
    for s in groups["needs_cloud"]:
        if s["adapter"] in seen_clouds:
            continue
        seen_clouds.add(s["adapter"])
        names = ", ".join(x["name"] for x in groups["needs_cloud"] if x["adapter"] == s["adapter"])
        steps.append({"kind": "cloud", "adapter": s["adapter"],
                      "text": f"Decide with the user: control {names} through {s.get('provider') or 'the vendor cloud'}? "
                              f"There is no local way for these.",
                      "explain": s["detail"],
                      "how": f"tell the user what 'explain' says. After their explicit yes: `{s['step']}`, "
                             f"`rce setup {s['adapter']}`, then the login. After a no: leave it, do not ask again."})
    for s in groups["ready"]:
        more = s.get("more_with")
        if more:
            steps.append({"kind": "optional", "device": s["id"],
                          "text": f"Optional: full control of {s['name']} (it works now via {s['adapter']}; "
                                  f"{more['adapter']} adds keys, apps and power)",
                          "how": more["step"] + ("  - or on the device's page in the phone remote"
                                                 if more.get("on_phone") else "")})
    for f in failed or []:
        steps.append({"kind": "install_failed", "text": f"Packages for '{f['extra']}' could not be installed",
                      "how": f.get("hint") or f.get("detail")})
    if remote is not None and not remote.get("running"):
        steps.append({"kind": "remote", "text": "Start the phone remote",
                      "how": "rce serve --install   (starts now and at every logon; prints the link for the phone)"})

    counts = {k: len(v) for k, v in groups.items()}
    summary = (f"{len(states)} devices: {counts['ready']} ready, "
               f"{counts['needs_pairing'] + counts['needs_login']} need a one-time step, "
               + (f"{counts['needs_cloud']} only through a vendor cloud (your decision), " if counts["needs_cloud"] else "")
               + f"{counts['unavailable']} unavailable, {counts['unsupported']} not controllable")
    return {
        "ok": True, "summary": summary, "counts": counts, "devices": groups,
        "installed": installed or [], "install_failed": failed or [], "warnings": warnings or [],
        "remote": remote, "next_steps": steps, "scan": scan_meta,
    }


def human(report: dict[str, Any]) -> str:
    lines = [report["summary"], ""]
    titles = [("ready", "Ready"), ("needs_pairing", "Needs pairing"), ("needs_login", "Needs a login"),
              ("needs_cloud", "Only through a vendor cloud (needs your OK)"),
              ("unavailable", "Unavailable"), ("unsupported", "Detected, not controllable")]
    for key, title in titles:
        items = report["devices"][key]
        if not items:
            continue
        lines.append(f"{title}:")
        for s in items:
            extra = ""
            if key == "ready":
                extra = f"  via {s['adapter']}" + ("" if s.get("maturity") == "verified" else f" ({s.get('maturity')})")
            elif s.get("step"):
                extra = f"  -> {s['step']}"
            elif key == "unsupported" and s.get("detail"):
                extra = f"  ({s['detail'][:60]})"
            lines.append(f"  {s['name']:<28} {s['label'][:34]:<34}{extra}")
        lines.append("")
    if report["installed"]:
        lines.append("installed: " + ", ".join(report["installed"]))
    if report["next_steps"]:
        lines.append("Next steps:")
        for i, step in enumerate(report["next_steps"], 1):
            lines.append(f"  {i}. {step['text']}" + (f"\n     {step['how']}" if step.get("how") else ""))
    remote = report.get("remote") or {}
    if remote.get("running") and remote.get("urls"):
        lines.append("Phone remote: " + remote["urls"][0])
    return "\n".join(lines).rstrip()
