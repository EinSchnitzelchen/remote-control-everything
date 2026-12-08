"""Persistent device inventory at ~/.rce/devices.json.

Holds what a scan found plus pairing state and tokens per device. The file is restricted to
the current user (icacls on Windows, 0600 elsewhere). Account passwords never go here; see
secrets.py for those.
"""
from __future__ import annotations

import json
import os
import platform
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import places
from .proc import HIDDEN
from .models import Device

# The data folder of the place in use (rce/places.py): ~/.rce at home, ~/.rce/places/<name> elsewhere.
RCE_HOME, PLACE = places.resolve()
DEVICES_FILE = RCE_HOME / "devices.json"
PENDING_DIR = RCE_HOME / "pending"


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def ensure_home() -> Path:
    RCE_HOME.mkdir(parents=True, exist_ok=True)
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    return RCE_HOME


def restrict_permissions(path: Path) -> None:
    try:
        if platform.system() == "Windows":
            user = os.environ.get("USERNAME")
            if user:
                subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
                               capture_output=True, timeout=10, **HIDDEN)
        else:
            os.chmod(path, 0o600)
    except Exception:
        pass


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:28].rstrip("-") or "device"


class Inventory:
    def __init__(self, path: Path | None = None):
        # Resolved at call time: a default bound at import would keep pointing at whatever
        # RCE_HOME was when the module was first imported.
        self.path = Path(path) if path is not None else DEVICES_FILE
        self.devices: dict[str, Device] = {}
        self.meta: dict[str, Any] = {}
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        self.meta = data.get("meta", {})
        for d in data.get("devices", []):
            try:
                dev = Device.from_dict(d)
                self.devices[dev.id] = dev
            except Exception:
                continue

    def save(self) -> None:
        ensure_home()
        payload = {"meta": {**self.meta, "updated": now_iso()},
                   "devices": [d.to_dict() for d in self.devices.values()]}
        existed = self.path.exists()
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)
        if not existed:            # ACLs survive the replace; icacls is slow, so only on creation
            restrict_permissions(self.path)

    def by_mac(self, mac: str | None) -> Device | None:
        if not mac:
            return None
        return next((d for d in self.devices.values() if d.mac == mac), None)

    def by_ip(self, ip: str) -> Device | None:
        return next((d for d in self.devices.values() if d.ip == ip), None)

    def resolve(self, ref: str) -> Device | None:
        """Accept an id, a 1-based index from the last listing, an IP or a MAC."""
        if ref in self.devices:
            return self.devices[ref]
        if ref.isdigit():
            order = self.meta.get("last_order", [])
            i = int(ref) - 1
            if 0 <= i < len(order):
                return self.devices.get(order[i])
        if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ref):
            return self.by_ip(ref)
        if ":" in ref or "-" in ref and len(ref) == 17:
            return self.by_mac(ref.lower().replace("-", ":"))
        low = ref.lower()
        matches = [d for d in self.devices.values() if low in d.name.lower() or low in d.id]
        return matches[0] if len(matches) == 1 else None

    def unique_id(self, base: str, mac: str | None) -> str:
        existing = self.by_mac(mac)
        if existing:
            return existing.id
        slug = slugify(base)
        if slug not in self.devices:
            return slug
        n = 2
        while f"{slug}-{n}" in self.devices:
            n += 1
        return f"{slug}-{n}"

    def merge(self, fresh: Device) -> Device:
        """Merge a freshly scanned device into the inventory, keeping pairing state and user names."""
        old = self.by_mac(fresh.mac) or (self.by_ip(fresh.ip) if not fresh.mac else None)
        if old is None:
            self.devices[fresh.id] = fresh
            return fresh
        # a name the user chose (rce rename) or one an adapter learned from the vendor account
        keep_name = old.extra.get("user_name") or old.extra.get("known_name")
        fresh.id = old.id
        fresh.paired = old.paired
        fresh.extra = {**old.extra, **fresh.extra}
        if keep_name:
            fresh.name = keep_name
        # what the user said a device is stays, unless a rescan identifies it with confidence
        declared = old.extra.get("declared")
        if declared and (fresh.device_class in ("unknown", "iot_unknown") or fresh.confidence < 0.5):
            fresh.device_class, fresh.label = old.device_class, old.label
            fresh.adapter, fresh.adapters, fresh.note = old.adapter, list(old.adapters), old.note
            fresh.manufacturer = fresh.manufacturer or old.manufacturer
        # mDNS/SSDP announcements are not seen on every scan: when a rescan only has weak evidence
        # (vendor/ports) keep what we knew. A confident new identification always replaces the old one.
        weak = fresh.device_class in ("unknown", "iot_unknown") or fresh.confidence < 0.5
        if weak and old.device_class not in ("unknown", "iot_unknown") and old.confidence > fresh.confidence:
            fresh.adapter, fresh.adapters = old.adapter, list(old.adapters)
            fresh.device_class, fresh.label, fresh.note = old.device_class, old.label, old.note
            fresh.confidence, fresh.controllable = old.confidence, old.controllable
            fresh.reasons = old.reasons
            fresh.services = sorted(set(old.services) | set(fresh.services))
            fresh.model = fresh.model or old.model
            fresh.manufacturer = fresh.manufacturer or old.manufacturer
            if old.name and fresh.name.endswith(fresh.ip.rsplit(".", 1)[-1]):
                fresh.name = old.name          # fallback name now, real name before
        self.devices[old.id] = fresh
        return fresh

    def mark_seen(self, order: list[str]) -> None:
        self.meta["last_order"] = order
        self.meta["last_scan"] = now_iso()
