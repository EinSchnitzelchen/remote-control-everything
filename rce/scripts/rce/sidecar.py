"""Helper processes in their own Python environment ("sidecars").

Some libraries need a newer Python than rce runs on. Their requirements file starts with
`# python>=3.13`; bootstrap.py installs it into scripts/.venv-<name>, and the adapter talks to a
small helper script running there. The wire format is one JSON object per line in each direction:

    -> {"id": 1, "op": "...", ...}
    <- {"id": 1, "ok": true, ...}   or   {"id": 1, "ok": false, "error": "ClassName", "message": "..."}

Secrets travel over the pipe only, never on the command line or in the environment. One helper
process per sidecar name is shared by every adapter instance in this process (an account, not a
device, is what it holds) and requests are serialised. It ends when rce exits, when `stop()` is
called, or on its own when its stdin closes.
"""
from __future__ import annotations

import atexit
import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent.parent
HELPERS = Path(__file__).resolve().parent / "sidecars"

# name -> full command line. Tests point this at a fake helper so no test can start the real one.
OVERRIDES: dict[str, list[str]] = {}


class SidecarError(RuntimeError):
    """The helper could not be started, died, or did not answer in time."""


class SidecarMissing(SidecarError):
    """The sidecar environment is not installed yet (`rce setup <name>`)."""


def env_dir(name: str) -> Path:
    venv = Path(os.environ.get("RCE_VENV", SCRIPTS / ".venv"))
    return venv.parent / f"{venv.name}-{name}"


def python_path(name: str) -> Path:
    d = env_dir(name)
    return d / "Scripts" / "python.exe" if os.name == "nt" else d / "bin" / "python"


def ready(name: str) -> bool:
    if name in OVERRIDES:
        return True
    return python_path(name).exists() and (env_dir(name) / f".extra-{name}").exists()


def command(name: str) -> list[str]:
    if name in OVERRIDES:
        return list(OVERRIDES[name])
    if not ready(name):
        raise SidecarMissing(f"the environment for '{name}' is not installed (rce setup {name})")
    # -I: ignore PYTHON* variables and the user's site-packages, and do not put the script's directory on
    # sys.path. The helper imports only the standard library and the packages of its own environment.
    return [str(python_path(name)), "-I", str(HELPERS / f"{name}_helper.py")]


class Sidecar:
    def __init__(self, name: str):
        self.name = name
        self._proc: subprocess.Popen | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._lock = threading.Lock()
        self._next_id = 0
        self.last_used = 0.0
        self.state: dict[str, Any] = {}        # what the adapter told this process (e.g. "opened")

    # ---- process ------------------------------------------------------------------------------
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _start(self) -> None:
        cmd = command(self.name)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                          bufsize=1, creationflags=flags)
        except OSError as exc:
            raise SidecarError(f"could not start the '{self.name}' helper: {exc}") from exc
        self._lines = queue.Queue()
        self.state = {}
        threading.Thread(target=self._pump, args=(self._proc, self._lines), daemon=True).start()

    @staticmethod
    def _pump(proc: subprocess.Popen, lines: "queue.Queue[str | None]") -> None:
        try:
            for line in proc.stdout:               # type: ignore[union-attr]
                lines.put(line)
        except Exception:
            pass
        lines.put(None)                             # end of stream

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def _stop_locked(self) -> None:
        proc, self._proc = self._proc, None
        self.state = {}
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()                  # the helper exits when its input ends
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    # ---- requests -----------------------------------------------------------------------------
    def request(self, op: str, timeout: float = 60.0, **fields: Any) -> dict[str, Any]:
        """Send one request and wait for its answer. Raises SidecarError when the helper is gone or
        silent; an answer with ok=false is returned, not raised."""
        with self._lock:
            if not self.running():
                self._start()
            self._next_id += 1
            req_id = self._next_id
            line = json.dumps({"id": req_id, "op": op, **fields}, separators=(",", ":"))
            try:
                self._proc.stdin.write(line + "\n")      # type: ignore[union-attr]
                self._proc.stdin.flush()                 # type: ignore[union-attr]
            except (OSError, ValueError) as exc:
                self._stop_locked()
                raise SidecarError(f"the '{self.name}' helper stopped unexpectedly") from exc
            deadline = time.monotonic() + timeout
            while True:
                try:
                    raw = self._lines.get(timeout=max(0.05, deadline - time.monotonic()))
                except queue.Empty:
                    self._stop_locked()
                    raise SidecarError(f"the '{self.name}' helper did not answer within {timeout:.0f} s") from None
                if raw is None:
                    self._stop_locked()
                    raise SidecarError(f"the '{self.name}' helper exited before answering")
                try:
                    answer = json.loads(raw)
                except ValueError:
                    continue                        # a stray print from a library; not ours
                if isinstance(answer, dict) and answer.get("id") == req_id:
                    self.last_used = time.monotonic()
                    return answer
                if time.monotonic() > deadline:
                    self._stop_locked()
                    raise SidecarError(f"the '{self.name}' helper did not answer within {timeout:.0f} s")

    async def arequest(self, op: str, timeout: float = 60.0, **fields: Any) -> dict[str, Any]:
        import asyncio
        return await asyncio.to_thread(self.request, op, timeout, **fields)


_shared: dict[str, Sidecar] = {}
_shared_lock = threading.Lock()


def shared(name: str) -> Sidecar:
    with _shared_lock:
        if name not in _shared:
            _shared[name] = Sidecar(name)
        return _shared[name]


def stop_all() -> None:
    with _shared_lock:
        cars = list(_shared.values())
    for car in cars:
        try:
            car.stop()
        except Exception:
            pass


atexit.register(stop_all)


def check_contract(name: str, entries: list[str], timeout: float = 60.0) -> list[dict[str, str]]:
    """Run rce/contract.py inside the sidecar environment, where the library is installed.
    Returns [{"entry", "status", "detail"}, ...]."""
    if name in OVERRIDES or not ready(name):
        raise SidecarMissing(f"the environment for '{name}' is not installed (rce setup {name})")
    script = Path(__file__).resolve().parent / "contract.py"
    res = subprocess.run([str(python_path(name)), "-I", str(script)], input=json.dumps(entries),
                         capture_output=True, text=True, encoding="utf-8", timeout=timeout,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if res.returncode != 0:
        raise SidecarError(f"contract check in the '{name}' environment failed: {res.stderr.strip()[-300:]}")
    return json.loads(res.stdout)
