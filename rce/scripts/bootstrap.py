"""Create the private virtualenv for rce and install the core packages.

Called automatically by rce.py on first run; can also be run by hand:
    python scripts/bootstrap.py            # core packages
    python scripts/bootstrap.py cast hue   # plus adapter extras (requirements-<name>.txt)
Set RCE_NO_VENV=1 to run rce.py with the current interpreter instead.
"""
from __future__ import annotations

import os
import subprocess
import sys
import venv
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
VENV = Path(os.environ.get("RCE_VENV", SCRIPTS / ".venv"))
MIN_PY = (3, 11)


def venv_python() -> Path:
    if os.name == "nt":
        return VENV / "Scripts" / "python.exe"
    return VENV / "bin" / "python"


def in_venv() -> bool:
    try:
        return Path(sys.prefix).resolve() == VENV.resolve()
    except Exception:
        return False


def _log(msg: str) -> None:
    sys.stderr.write(f"[rce bootstrap] {msg}\n")
    sys.stderr.flush()


def ensure_venv(quiet: bool = False) -> Path:
    if sys.version_info < MIN_PY:
        sys.exit(f"rce needs Python {MIN_PY[0]}.{MIN_PY[1]}+, found {sys.version.split()[0]}")
    py = venv_python()
    if not py.exists():
        if not quiet:
            _log(f"creating virtualenv at {VENV} (first run only)")
        venv.EnvBuilder(with_pip=True, clear=False).create(VENV)
    marker = VENV / ".core-installed"
    req = SCRIPTS / "requirements-core.txt"
    if not marker.exists() or marker.stat().st_mtime < req.stat().st_mtime:
        if not quiet:
            _log("installing core packages (zeroconf, httpx, rich, netaddr, keyring, wakeonlan)")
        pip_install(["-r", str(req)])
        marker.write_text("ok")
    return py


class InstallError(RuntimeError):
    pass


def pip_install(args: list[str]) -> None:
    cmd = [str(venv_python()), "-m", "pip", "install", "--disable-pip-version-check", "-q", *args]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        tail = "\n".join((res.stderr or res.stdout).strip().splitlines()[-6:])
        raise InstallError(f"pip install failed for {' '.join(args)}:\n{tail}")


def install_extra(name: str) -> bool:
    """Install requirements-<name>.txt into the venv. Returns False if no such file.
    A first line `# no-deps` installs the listed packages without their dependencies (used
    where a dependency has no Windows wheel and a drop-in replacement is listed instead)."""
    req = SCRIPTS / f"requirements-{name}.txt"
    if not req.exists():
        return False
    marker = VENV / f".extra-{name}"
    if marker.exists() and marker.stat().st_mtime >= req.stat().st_mtime:
        return True
    _log(f"installing packages for adapter '{name}'")
    args = ["-r", str(req)]
    if req.read_text(encoding="utf-8").lstrip().startswith("# no-deps"):
        args = ["--no-deps", *args]
    pip_install(args)
    marker.write_text("ok")
    return True


if __name__ == "__main__":
    ensure_venv()
    failed = []
    for extra in sys.argv[1:]:
        try:
            if not install_extra(extra):
                _log(f"no requirements-{extra}.txt found")
        except InstallError as exc:
            failed.append(extra)
            _log(str(exc))
    _log("done" + (f"; failed: {', '.join(failed)}" if failed else ""))
    sys.exit(1 if failed else 0)
