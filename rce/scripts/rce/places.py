"""Places: one data folder per network.

Everything rce knows belongs to the network it was found in: devices, pairings, logins, scenes,
panels, cloud consent, the phone remote's token. Taking the computer to another network (a
friend's home, the office) must not mix that with home, and a login stored for the router at home
must never be offered to somebody else's router. A place is a named data folder:

    ~/.rce/                    the default place ("home")
    ~/.rce/places/<name>/      every other place
    ~/.rce/place               one line: the name of the place in use (absent = home)

`rce place use <name>` switches; each rce process resolves its folder once at start
(rce/inventory.py), so a running phone remote is restarted by the switch. Logins in the OS
credential store are kept per place as well (rce/secrets.py). Setting RCE_HOME pins the folder
and turns places off.
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Any

NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
MARKER = "place"
HOME = "home"


def default_base() -> Path:
    return Path.home() / ".rce"


def resolve(env: dict[str, str] | None = None, base: Path | None = None) -> tuple[Path, str | None]:
    """(data folder, place name or None for home) for this process."""
    env = os.environ if env is None else env
    if env.get("RCE_HOME"):
        return Path(env["RCE_HOME"]), None
    base = base or default_base()
    try:
        name = (base / MARKER).read_text(encoding="utf-8").strip()
    except OSError:
        name = ""
    if name and NAME.fullmatch(name):
        return base / "places" / name, name
    return base, None


def listing(base: Path | None = None, env: dict[str, str] | None = None) -> dict[str, Any]:
    base = base or default_base()
    env = os.environ if env is None else env
    home, name = resolve(env, base)
    folder = base / "places"
    names = sorted(p.name for p in folder.iterdir() if p.is_dir() and NAME.fullmatch(p.name)) if folder.is_dir() else []
    return {"ok": True, "current": name or HOME, "folder": str(home), "places": [HOME, *names],
            "pinned": bool(env.get("RCE_HOME")),
            "message": f"place in use: {name or HOME}" + (" (pinned by RCE_HOME)" if env.get("RCE_HOME") else "")}


def use(name: str, base: Path | None = None, env: dict[str, str] | None = None) -> dict[str, Any]:
    """Make `name` the place in use. Only writes the marker; the caller restarts what is running."""
    base = base or default_base()
    env = os.environ if env is None else env
    if env.get("RCE_HOME"):
        return {"ok": False, "message": "RCE_HOME is set: the data folder is pinned and places are off",
                "hint": "unset RCE_HOME to use places"}
    name = (name or "").strip().lower()
    marker = base / MARKER
    if name == HOME:
        marker.unlink(missing_ok=True)
        return {"ok": True, "current": HOME, "folder": str(base), "new": False, "message": "back at home"}
    if not NAME.fullmatch(name):
        return {"ok": False, "message": f"'{name}' is not a usable place name",
                "hint": "lower-case letters, digits, - and _, at most 32 characters, e.g. office or toms-flat"}
    folder = base / "places" / name
    new = not folder.exists()
    folder.mkdir(parents=True, exist_ok=True)
    base.mkdir(parents=True, exist_ok=True)
    marker.write_text(name + "\n", encoding="utf-8")
    return {"ok": True, "current": name, "folder": str(folder), "new": new,
            "message": f"now at '{name}'" + (" (new, empty)" if new else "")}


def remove(name: str, base: Path | None = None, env: dict[str, str] | None = None) -> dict[str, Any]:
    """Delete a place's folder. Not the one in use, never home."""
    base = base or default_base()
    name = (name or "").strip().lower()
    _, current = resolve(env, base)
    if name == HOME or not NAME.fullmatch(name):
        return {"ok": False, "message": "home cannot be removed" if name == HOME else f"'{name}' is not a place name"}
    if name == current:
        return {"ok": False, "message": f"'{name}' is in use", "hint": "switch first: rce place use home"}
    folder = base / "places" / name
    if not folder.is_dir():
        return {"ok": False, "message": f"no place named '{name}'"}
    shutil.rmtree(folder)
    return {"ok": True, "message": f"place '{name}' removed", "removed": str(folder)}
