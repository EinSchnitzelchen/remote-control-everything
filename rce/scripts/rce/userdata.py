"""User-chosen device metadata (name, room, favourite, hidden), kept in Device.extra.

Used by the phone remote (POST /api/devices/<id>/meta). A rescan keeps these values because
Inventory.merge carries `extra` and `user_name` over.
"""
from __future__ import annotations

import unicodedata
from typing import Any

from . import api
from .inventory import Inventory
from .models import Device

MAX_LEN = 40


def _clean_text(value: Any, label: str) -> tuple[str | None, str | None]:
    """Return (text, error). Text is stripped; empty string stays empty."""
    if not isinstance(value, str):
        return None, f"{label} must be text"
    text = value.strip()
    if len(text) > MAX_LEN:
        return None, f"{label} is too long (max {MAX_LEN} characters)"
    if any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in text):
        return None, f"{label} contains control characters"
    return text, None


def set_meta(inv: Inventory, dev: Device, body: dict) -> dict[str, Any]:
    if not isinstance(body, dict):
        return {"ok": False, "message": "expected a JSON object"}
    changes: dict[str, Any] = {}
    if "name" in body:
        name, err = _clean_text(body["name"], "name")
        if err:
            return {"ok": False, "message": err}
        changes["name"] = name
    if "room" in body:
        if body["room"] is None:
            changes["room"] = ""
        else:
            room, err = _clean_text(body["room"], "room")
            if err:
                return {"ok": False, "message": err}
            changes["room"] = room
    for key in ("favorite", "hidden"):
        if key in body:
            if not isinstance(body[key], bool):
                return {"ok": False, "message": f"{key} must be true or false"}
            changes[key] = body[key]
    if not changes:
        return {"ok": False, "message": "nothing to change", "hint": "send name, room, favorite or hidden"}

    if "name" in changes:
        if changes["name"]:
            dev.extra.setdefault("auto_name", dev.name)
            dev.extra["user_name"] = changes["name"]
            dev.name = changes["name"]
        else:                                   # back to the automatic name
            dev.extra.pop("user_name", None)
            auto = dev.extra.pop("auto_name", None)
            dev.name = dev.extra.get("known_name") or auto or dev.name
    if "room" in changes:
        if changes["room"]:
            dev.extra["room"] = changes["room"]
        else:
            dev.extra.pop("room", None)
    for key in ("favorite", "hidden"):
        if key in changes:
            if changes[key]:
                dev.extra[key] = True
            else:
                dev.extra.pop(key, None)
    inv.devices[dev.id] = dev
    inv.save()
    return {"ok": True, "device": api.device_summary(dev)}
