"""`rce report <device>`: an anonymised bundle a user can attach to an issue.

It contains what is needed to make an untested device work (what the device announced, which
adapter and library versions ran, where the diagnosis failed) and nothing that identifies the
user or lets anyone reach the device:

    IP addresses        -> 192.0.2.N (documentation range, same address = same N)
    MAC addresses       -> vendor prefix kept (it identifies the maker), rest xx:xx:xx
    serials, UUIDs, ids -> <id-N>
    device / host names -> removed (they often carry a person's name); model names stay
    credentials, tokens -> never included at all
    home directory      -> ~
"""
from __future__ import annotations

import json
import platform
import re
import sys
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path
from typing import Any

from . import __version__
from .inventory import RCE_HOME, Inventory, ensure_home
from .models import Device

# mDNS TXT keys whose values describe the product, not the owner
SAFE_TXT_KEYS = {"md", "model", "type", "apivers", "txtvers", "encrypt", "gen", "app", "ver", "version", "fw_id",
                 "fw", "arch", "features", "protovers", "srcvers", "vs", "ty", "manufacturer", "product", "bt",
                 "ca", "rs", "st", "nf", "ft", "sf", "ci", "pv", "osvers", "am", "integrator", "vendor"}

_IP = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_MAC = re.compile(r"\b([0-9a-fA-F]{2}[:-][0-9a-fA-F]{2}[:-][0-9a-fA-F]{2})(?:[:-][0-9a-fA-F]{2}){3}\b")
_UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_UUID_URN = re.compile(r"\buuid:[^\s\"',<>]+")      # whatever follows "uuid:" identifies one device
_LONGHEX = re.compile(r"\b[0-9a-fA-F]{10,}\b")
_SERIALISH = re.compile(r"\b(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{12,}\b")
_KEEP_IPS = {"0.0.0.0", "127.0.0.1", "255.255.255.255", "239.255.255.250", "224.0.0.251"}


class Redactor:
    def __init__(self) -> None:
        self.ips: dict[str, str] = {}
        self.ids: dict[str, str] = {}
        self.words: list[str] = []          # exact strings to blank (device names, hostnames, user name)

    def forget(self, *words: str | None) -> None:
        for w in words:
            if w and len(w) >= 3 and w not in self.words:
                self.words.append(w)

    def _ip(self, m: re.Match) -> str:
        ip = m.group(0)
        if ip in _KEEP_IPS:
            return ip
        if ip not in self.ips:
            self.ips[ip] = f"192.0.2.{len(self.ips) + 1}"
        return self.ips[ip]

    def _id(self, m: re.Match) -> str:
        raw = m.group(0)
        if raw not in self.ids:
            self.ids[raw] = f"<id-{len(self.ids) + 1}>"
        return self.ids[raw]

    def text(self, s: str) -> str:
        for w in sorted(self.words, key=len, reverse=True):
            s = re.sub(re.escape(w), "<name>", s, flags=re.IGNORECASE)
        s = s.replace(str(Path.home()), "~").replace(str(Path.home()).replace("\\", "/"), "~")
        s = s.replace(str(Path.home()).replace("\\", "\\\\"), "~")
        s = _MAC.sub(lambda m: m.group(1).lower().replace("-", ":") + ":xx:xx:xx", s)
        s = _UUID_URN.sub(lambda m: "uuid:" + self._id(m), s)
        s = _UUID.sub(self._id, s)
        s = _IP.sub(self._ip, s)
        s = _LONGHEX.sub(self._id, s)
        s = _SERIALISH.sub(self._id, s)
        return s

    def walk(self, obj: Any) -> Any:
        if isinstance(obj, str):
            return self.text(obj)
        if isinstance(obj, dict):
            return {self.text(str(k)): self.walk(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [self.walk(v) for v in obj]
        return obj


def _versions(cls) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    if cls is None or not cls.import_check:
        return out
    root = cls.import_check.split(".")[0]
    try:
        for dist in metadata.packages_distributions().get(root, []):
            out[dist] = metadata.version(dist)
    except Exception:
        out[root] = None
    return out


def build(dev: Device, inv: Inventory, diagnosis: dict[str, Any], note: str | None = None) -> dict[str, Any]:
    """Raw (not yet redacted) report content. Credentials are left out here, not merely masked."""
    from .adapters import load
    cls = None
    try:
        cls = load(diagnosis.get("adapter")) if diagnosis.get("adapter") else None
    except Exception:
        cls = None
    mdns = {}
    for stype, props in (dev.extra.get("mdns") or {}).items():
        mdns[stype] = {k: (v if k.lower() in SAFE_TXT_KEYS else "<redacted>") for k, v in props.items()
                       if not k.startswith("_") or k == "_port"}
    return {
        "rce": __version__,
        "generated": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "system": {"os": platform.system(), "os_version": platform.release(), "python": sys.version.split()[0],
                   "machine": platform.machine()},
        "device": {
            "class": dev.device_class, "label": dev.label, "confidence": dev.confidence,
            "manufacturer": dev.manufacturer, "model": dev.model, "vendor_from_mac": dev.vendor,
            "mac": dev.mac, "mac_randomized": bool(dev.extra.get("mac_randomized")),
            "adapters": dev.adapters, "controllable": dev.controllable, "paired": dev.paired,
            "identification_reasons": dev.reasons, "services": dev.services, "open_ports": dev.open_ports,
            "mdns_txt": mdns, "ssdp_location": dev.extra.get("ssdp_location"),
        },
        "adapter": {"name": diagnosis.get("adapter"), "maturity": diagnosis.get("maturity"),
                    "library_versions": _versions(cls)},
        "diagnosis": {k: diagnosis.get(k) for k in ("ok", "failed_stage", "summary", "next_step", "stages")},
        "user_note": note,
    }


def redact(raw: dict[str, Any], dev: Device) -> dict[str, Any]:
    r = Redactor()
    import getpass
    try:
        r.forget(getpass.getuser())
    except Exception:
        pass
    model_words = {w.lower() for w in (dev.model or "", dev.manufacturer or "", dev.label or "") if w}
    for candidate in [dev.name, dev.extra.get("user_name"), dev.id, *dev.hostnames]:
        if candidate and candidate.lower() not in model_words:
            r.forget(candidate, candidate.split(".")[0])
    return r.walk(raw)


def render_markdown(report: dict[str, Any]) -> str:
    d, diag = report["device"], report["diagnosis"]
    model = d.get("model") if (d.get("model") or "").strip("- ") else None
    title = f"{d.get('manufacturer') or d.get('vendor_from_mac') or 'Unknown maker'}, {model or d.get('label')}"
    lines = [
        f"# rce device report: {title}", "",
        f"- adapter: `{report['adapter']['name']}` (maturity: {report['adapter']['maturity']})",
        f"- result: {'works' if diag['ok'] else 'fails at **' + str(diag['failed_stage']) + '**'}",
        f"- summary: {diag['summary']}",
    ]
    if report.get("user_note"):
        lines += [f"- note from the user: {report['user_note']}"]
    lines += ["", "| stage | result | detail |", "|---|---|---|"]
    for s in diag["stages"]:
        mark = "ok" if s["ok"] is True else "FAIL" if s["ok"] is False else "-"
        lines.append(f"| {s['stage']} | {mark} | {str(s['detail']).replace('|', '/')} |")
    lines += ["", "<details><summary>Full data (anonymised)</summary>", "", "```json",
              json.dumps(report, indent=1, ensure_ascii=False, default=str), "```", "", "</details>", ""]
    return "\n".join(lines)


def write(dev: Device, inv: Inventory, diagnosis: dict[str, Any], note: str | None = None) -> dict[str, Any]:
    report = redact(build(dev, inv, diagnosis, note), dev)
    ensure_home()
    folder = RCE_HOME / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = folder / f"{stamp}-{re.sub(r'[^a-z0-9]+', '-', (dev.device_class or 'device').lower())}.md"
    markdown = render_markdown(report)
    path.write_text(markdown, encoding="utf-8")
    return {"ok": True, "path": str(path), "markdown": markdown, "report": report}
