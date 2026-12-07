"""Background pairing sessions.

Some protocols need the pairing connection to stay open while the user reads a PIN off the
screen (Android TV Remote, Apple TV) or presses a button (Hue). Claude Code runs commands
without a stdin, so `rce pair <dev>` spawns a detached worker that keeps the session alive and
waits for the PIN to arrive via `rce pair <dev> --pin 123456`, which just writes a file.

State lives in ~/.rce/pending/<device>.json; the PIN in ~/.rce/pending/<device>.pin.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .inventory import PENDING_DIR, ensure_home, now_iso

PIN_TIMEOUT = 120.0


def _paths(device_id: str) -> tuple[Path, Path, Path]:
    ensure_home()
    base = PENDING_DIR / device_id
    return base.with_suffix(".json"), base.with_suffix(".pin"), base.with_suffix(".log")


def read_status(device_id: str) -> dict[str, Any] | None:
    status_file, _, _ = _paths(device_id)
    if not status_file.exists():
        return None
    try:
        return json.loads(status_file.read_text(encoding="utf-8"))
    except Exception:
        return None


def write_status(device_id: str, state: str, message: str, **extra: Any) -> None:
    status_file, _, _ = _paths(device_id)
    payload = {"device": device_id, "state": state, "message": message, "updated": now_iso(), **extra}
    status_file.write_text(json.dumps(payload, indent=1), encoding="utf-8")


def submit_pin(device_id: str, pin: str) -> dict[str, Any]:
    status = read_status(device_id)
    if not status or status.get("state") not in ("waiting_pin", "starting", "waiting_confirm"):
        return {"ok": False, "message": "no pairing session is waiting for a PIN",
                "hint": f"start one with: rce pair {device_id}"}
    _, pin_file, _ = _paths(device_id)
    pin_file.write_text(pin.strip(), encoding="utf-8")
    deadline = time.time() + 20
    while time.time() < deadline:
        time.sleep(0.5)
        status = read_status(device_id) or status
        if status.get("state") in ("done", "error"):
            break
    return {"ok": status.get("state") == "done", **status}


def cancel(device_id: str) -> None:
    status_file, pin_file, _ = _paths(device_id)
    write_status(device_id, "cancelled", "cancelled by user")
    pin_file.unlink(missing_ok=True)


def is_active(device_id: str) -> bool:
    status = read_status(device_id)
    if not status:
        return False
    if status.get("state") not in ("starting", "waiting_pin", "waiting_confirm"):
        return False
    # stale if older than the timeout plus a margin
    try:
        from datetime import datetime
        updated = datetime.fromisoformat(status["updated"])
        age = (datetime.now(updated.tzinfo) - updated).total_seconds()
        return age < PIN_TIMEOUT + 60
    except Exception:
        return True


def spawn_worker(device_id: str, adapter_name: str) -> dict[str, Any]:
    """Start the detached worker process and return its initial status."""
    status_file, pin_file, log_file = _paths(device_id)
    pin_file.unlink(missing_ok=True)
    write_status(device_id, "starting", "starting pairing session", adapter=adapter_name)
    script = Path(__file__).resolve().parent.parent / "rce.py"
    cmd = [sys.executable, str(script), "_pair-worker", device_id, adapter_name]
    kwargs: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": open(log_file, "w"),
                              "stderr": subprocess.STDOUT, "env": {**os.environ, "RCE_NO_VENV": "1"}}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, **kwargs)
    deadline = time.time() + 12
    status = read_status(device_id) or {}
    while time.time() < deadline and status.get("state") in (None, "starting"):
        time.sleep(0.4)
        status = read_status(device_id) or status
    status["pid"] = proc.pid
    return status


async def wait_for_pin(device_id: str, prompt: str, timeout: float = PIN_TIMEOUT) -> str | None:
    """Used inside the worker: publish the prompt, then poll for the PIN file."""
    _, pin_file, _ = _paths(device_id)
    write_status(device_id, "waiting_pin", prompt)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pin_file.exists():
            pin = pin_file.read_text(encoding="utf-8").strip()
            pin_file.unlink(missing_ok=True)
            if pin:
                write_status(device_id, "pin_received", "PIN received, finishing pairing")
                return pin
        status = read_status(device_id)
        if status and status.get("state") == "cancelled":
            return None
        await asyncio.sleep(0.5)
    write_status(device_id, "error", "timed out waiting for the PIN")
    return None
