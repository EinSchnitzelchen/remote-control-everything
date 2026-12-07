"""Cloud use: what an adapter sends through a vendor's cloud, and whether the user agreed to it.

The rule (SKILL.md, ground rule 3): local first. A cloud route is acceptable when a device has no
local control or the local way is limited, and only after it was agreed with the user at setup.

An adapter declares its cloud use in a class attribute:

    cloud = {
        "use": "control",        # every command goes through the cloud -> refused without consent
                                 # "fallback": local first; the cloud route is used only when local
                                 #             fails, and only with consent
                                 # "setup": one-time key download at login, everything after is local
        "provider": "Amazon (Alexa)",
        "official": False,       # a published vendor API, or the interface of the vendor's own app
        "why": "Echo devices have no local control interface.",
        "summary": "plain-language text to relay to the user before they decide",
    }

"control" adapters are refused by rce.api until `rce cloud allow <adapter>` recorded the consent in
~/.rce/consent.json. "fallback" adapters work locally without it and skip their cloud route until
it is given. "setup" adapters are not gated: their login is typed by the user themselves and is
the agreement; the declaration is there so capabilities can say what happens.
"""
from __future__ import annotations

import json
from typing import Any

EXIT_NEEDS_CONSENT = 7


def _file():
    from . import inventory
    return inventory.RCE_HOME / "consent.json"


def _load() -> dict[str, Any]:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict[str, Any]) -> None:
    from . import inventory
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(path)
    inventory.restrict_permissions(path)


def requires_consent(cls) -> bool:
    """The adapter cannot work at all without the user's agreement."""
    return (getattr(cls, "cloud", None) or {}).get("use") == "control"


def wants_consent(cls) -> bool:
    """There is something to agree to: all control, or a fallback, runs through a cloud."""
    return (getattr(cls, "cloud", None) or {}).get("use") in ("control", "fallback")


def is_allowed(name: str) -> bool:
    return bool((_load().get(name) or {}).get("allowed"))


def blocked(cls) -> bool:
    """True when this adapter may not be used yet: it controls through a cloud nobody agreed to."""
    return requires_consent(cls) and not is_allowed(cls.name)


def allow(name: str, via: str = "cli") -> dict[str, Any]:
    from .adapters import AdapterNotFound, load
    from .inventory import now_iso
    try:
        cls = load(name)
    except AdapterNotFound:
        return {"ok": False, "message": f"unknown adapter '{name}'"}
    if not getattr(cls, "cloud", None):
        return {"ok": False, "message": f"adapter '{name}' does not use a cloud; nothing to agree to"}
    if not wants_consent(cls):
        return {"ok": True, "adapter": name, "message": f"'{name}' uses its cloud only for the one-time login; "
                                                        "no consent needed", "cloud": describe(cls)}
    data = _load()
    data[name] = {"allowed": True, "at": now_iso(), "via": via, "provider": cls.cloud.get("provider")}
    _save(data)
    return {"ok": True, "adapter": name, "message": f"cloud control through {cls.cloud.get('provider')} is now "
                                                    f"allowed for '{name}'", "cloud": describe(cls)}


def revoke(name: str) -> dict[str, Any]:
    data = _load()
    had = bool((data.get(name) or {}).get("allowed"))
    data.pop(name, None)
    _save(data)
    return {"ok": True, "adapter": name, "message": f"cloud control for '{name}' is "
                                                    + ("no longer allowed" if had else "not allowed (it was not before either)"),
            "hint": f"the stored login is still there; `rce logout {name}` removes it" if had else None}


def describe(cls) -> dict[str, Any] | None:
    """The adapter's cloud declaration plus the current consent state; None for local adapters."""
    info = getattr(cls, "cloud", None)
    if not info:
        return None
    out: dict[str, Any] = {"adapter": cls.name, **info, "consent_required": wants_consent(cls)}
    if out["consent_required"]:
        entry = _load().get(cls.name) or {}
        out["consented"] = bool(entry.get("allowed"))
        if out["consented"]:
            out["consented_at"] = entry.get("at")
        elif requires_consent(cls):
            out["next_step"] = (f"tell the user what is in 'summary'; after their explicit yes run "
                                f"`rce cloud allow {cls.name}`")
        else:
            out["next_step"] = (f"works locally without it; the cloud route stays off until the user agreed "
                                f"(`rce cloud allow {cls.name}`)")
    return out


def listing() -> list[dict[str, Any]]:
    from .adapters import REGISTRY, load
    rows = []
    for name in sorted(REGISTRY):
        try:
            info = describe(load(name))
        except Exception:
            continue
        if info:
            rows.append(info)
    return rows


def refusal(cls, device_id: str | None = None, action: str | None = None) -> dict[str, Any]:
    """Payload for a call that was stopped because the user has not agreed to the cloud route."""
    info = describe(cls) or {}
    return {"ok": False, "needs_cloud_consent": True, "adapter": cls.name, "device": device_id, "action": action,
            "message": f"'{cls.name}' controls through {info.get('provider', 'a vendor cloud')}, "
                       f"and that has not been agreed with the user yet",
            "cloud": info,
            "hint": f"explain cloud.summary to the user; after their explicit yes: rce cloud allow {cls.name}"}
