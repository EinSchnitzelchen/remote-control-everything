"""Create the private virtualenv for rce and install packages.

Called automatically by rce.py on first run; can also be run by hand:
    python scripts/bootstrap.py                 # core packages
    python scripts/bootstrap.py cast hue        # plus adapter extras (requirements-<name>.txt)
    python scripts/bootstrap.py --print-python  # path of the venv interpreter (for CI / scripts)

Environment:
    RCE_NO_VENV=1     run rce.py with the current interpreter instead of the venv
    RCE_VENV=<dir>    put the venv somewhere else
    RCE_PIN=tested    install exactly the versions of the reference environment (constraints-tested.txt)
    RCE_UNPINNED=1    ignore upper version bounds (used by CI to see whether new releases still work)

Sidecar environments: a requirements file whose first line is `# python>=3.13` is installed into
its own environment (scripts/.venv-<name>) with that Python version, because the library needs a
newer Python than rce itself. The adapter then talks to a helper process running there.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
# no console window per helper program when rce runs without a console (see rce/proc.py)
HIDDEN = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
VENV = Path(os.environ.get("RCE_VENV", SCRIPTS / ".venv"))
MIN_PY = (3, 11)
TESTED_PY = ((3, 11), (3, 13))      # inclusive range covered by the test matrix


class InstallError(RuntimeError):
    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.hint = hint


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
    stream = sys.stderr
    if stream is None:
        return
    stream.write(f"[rce bootstrap] {msg}\n")
    stream.flush()


def ensure_venv(quiet: bool = False) -> Path:
    if sys.version_info < MIN_PY:
        sys.exit(f"rce needs Python {MIN_PY[0]}.{MIN_PY[1]}+, found {sys.version.split()[0]}")
    py = venv_python()
    if not py.exists():
        if not quiet:
            _log(f"creating virtualenv at {VENV} (first run only)")
            if sys.version_info[:2] > TESTED_PY[1]:
                _log(f"note: Python {sys.version_info[0]}.{sys.version_info[1]} is newer than the tested "
                     f"{TESTED_PY[1][0]}.{TESTED_PY[1][1]}; some adapter libraries may not have packages for it yet")
        venv.EnvBuilder(with_pip=True, clear=False).create(VENV)
    marker = VENV / ".core-installed"
    req = SCRIPTS / "requirements-core.txt"
    if not marker.exists() or marker.stat().st_mtime < req.stat().st_mtime:
        if not quiet:
            _log("installing core packages (zeroconf, httpx, rich, netaddr, keyring, wakeonlan, segno)")
        pip_install(["-r", str(req)])
        marker.write_text("ok")
    return py


_UPPER = re.compile(r",?\s*<=?\s*[\w.*]+")


def _unpinned_copy(req: Path) -> Path:
    """Copy of a requirements file without upper bounds and exact pins (RCE_UNPINNED=1)."""
    lines = []
    for line in req.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            line = _UPPER.sub("", line).replace("==", ">=")
        lines.append(line)
    tmp = Path(tempfile.mkdtemp(prefix="rce-req-")) / req.name
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return tmp


def explain_pip_failure(output: str) -> str | None:
    """Turn the usual pip disasters into one sentence a user can act on."""
    low = output.lower()
    py = f"{sys.version_info[0]}.{sys.version_info[1]}"
    if "microsoft visual c++" in low or "command 'gcc' failed" in low or "command 'cc' failed" in low \
            or "failed building wheel" in low or "unable to find vcvarsall" in low:
        m = re.search(r"failed building wheel for ([\w.\-]+)", output, re.I)
        pkg = m.group(1) if m else "a dependency"
        base = f"'{pkg}' has no ready-made package for Python {py} on this system and would need a C compiler. "
        if TESTED_PY[0] <= sys.version_info[:2] <= TESTED_PY[1]:
            return base + ("Install build tools (Windows: 'Microsoft C++ Build Tools', macOS: 'xcode-select --install', "
                           "Linux: build-essential + python3-dev) and retry, or do without this adapter; the other "
                           "adapters are not affected.")
        return base + (f"Use Python {TESTED_PY[0][0]}.{TESTED_PY[0][1]}-{TESTED_PY[1][0]}.{TESTED_PY[1][1]} for the rce "
                       f"venv (delete scripts/.venv and re-run with that interpreter), or do without this adapter.")
    if "no module named 'imp'" in low or "no module named 'distutils'" in low:
        # a library that was last released before Python 3.12 removed these modules (xbox-smartglass-core
        # pins such a version of 'construct'): it cannot be built on a newer Python, on any system
        return (f"This adapter's library is no longer maintained and cannot be installed on Python {py}; it needs "
                f"Python 3.11. The other adapters are not affected. To use it, build the rce venv with Python 3.11 "
                f"(delete scripts/.venv and re-run with that interpreter).")
    if "no matching distribution found" in low or "could not find a version that satisfies" in low:
        m = re.search(r"no matching distribution found for ([^\s]+)", output, re.I)
        what = m.group(1) if m else "a required package"
        if TESTED_PY[0] <= sys.version_info[:2] <= TESTED_PY[1]:
            return (f"No installable version of {what} was found for Python {py} on this system. Check the internet "
                    f"connection / package index; if that is fine, this adapter is not available on this platform.")
        return (f"No version of {what} is available for Python {py}. Use Python "
                f"{TESTED_PY[0][0]}.{TESTED_PY[0][1]}-{TESTED_PY[1][0]}.{TESTED_PY[1][1]} for the rce venv.")
    if "resolutionimpossible" in low or "conflicting dependencies" in low:
        return "Two adapter libraries want incompatible versions of a shared dependency. Report this adapter combination."
    if any(k in low for k in ("temporary failure in name resolution", "connection timed out", "max retries exceeded",
                              "connectionerror", "getaddrinfo failed", "proxyerror", "ssl: certificate_verify_failed")):
        return "pip could not reach the package index. Check the internet connection, proxy or firewall, then retry."
    if "permission denied" in low or "access is denied" in low or "winerror 5" in low or "winerror 32" in low:
        return ("A file in the venv is locked or not writable. Stop a running 'rce serve' (rce serve --stop) "
                "and close programs using the venv, then retry.")
    if "no space left" in low:
        return "The disk is full."
    return None


def _uv() -> str | None:
    """Path of the `uv` installer when present. It resolves and installs several times faster than pip;
    pip stays the fallback and the reference. RCE_NO_UV=1 switches it off."""
    if os.environ.get("RCE_NO_UV") == "1":
        return None
    import shutil
    return shutil.which("uv")


_SIDECAR = re.compile(r"^#\s*python\s*>=\s*(\d+)\.(\d+)")


def sidecar_spec(name: str) -> tuple[int, int] | None:
    """(major, minor) when requirements-<name>.txt asks for its own environment, else None."""
    req = SCRIPTS / f"requirements-{name}.txt"
    try:
        m = _SIDECAR.match(req.read_text(encoding="utf-8").lstrip())
    except OSError:
        return None
    return (int(m[1]), int(m[2])) if m else None


def sidecar_dir(name: str) -> Path:
    return VENV.parent / f"{VENV.name}-{name}"


def sidecar_python(name: str) -> Path:
    d = sidecar_dir(name)
    return d / "Scripts" / "python.exe" if os.name == "nt" else d / "bin" / "python"


def sidecar_ready(name: str) -> bool:
    return sidecar_python(name).exists() and (sidecar_dir(name) / f".extra-{name}").exists()


def _find_python(minimum: tuple[int, int]) -> str | None:
    """An installed interpreter of at least `minimum`, or None."""
    import shutil
    if sys.version_info[:2] >= minimum:
        return getattr(sys, "_base_executable", None) or sys.executable
    for minor in range(minimum[1], minimum[1] + 4):
        found = shutil.which(f"python{minimum[0]}.{minor}")
        if found:
            return found
    launcher = shutil.which("py") if os.name == "nt" else None
    if launcher:
        for minor in range(minimum[1], minimum[1] + 4):
            res = subprocess.run([launcher, f"-{minimum[0]}.{minor}", "-c", "import sys; print(sys.executable)"],
                                 capture_output=True, text=True, **HIDDEN)
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
    return None


def install_sidecar(name: str) -> bool:
    """Create scripts/.venv-<name> with the Python version its requirements file asks for and
    install the file there. Uses an installed interpreter when one is new enough; otherwise uv
    downloads a standalone Python (about 25 MB, kept in uv's own cache, nothing system-wide)."""
    spec = sidecar_spec(name)
    if spec is None:
        return False
    req = SCRIPTS / f"requirements-{name}.txt"
    target, py = sidecar_dir(name), sidecar_python(name)
    marker = target / f".extra-{name}"
    if py.exists() and marker.exists() and marker.stat().st_mtime >= req.stat().st_mtime \
            and not os.environ.get("RCE_UNPINNED"):
        return True
    want = f"{spec[0]}.{spec[1]}"
    uv = _uv()
    if not py.exists():
        base = _find_python(spec)
        if base:
            _log(f"creating a Python {want}+ environment for '{name}' at {target}")
            res = subprocess.run([base, "-m", "venv", str(target)], capture_output=True, text=True, **HIDDEN)
        elif uv:
            _log(f"creating a Python {want} environment for '{name}' at {target} "
                 f"(uv downloads Python {want} if it is not installed; one time)")
            res = subprocess.run([uv, "venv", "--python", want, str(target)], capture_output=True, text=True, **HIDDEN)
        else:
            raise InstallError(
                f"adapter '{name}' needs Python {want} or newer; this is Python "
                f"{sys.version_info[0]}.{sys.version_info[1]} and no newer one was found",
                f"Install Python {want} (python.org) or uv (https://docs.astral.sh/uv/), then run "
                f"`rce setup {name}` again. Nothing else is affected.")
        if res.returncode != 0 or not py.exists():
            output = (res.stderr or "") + (res.stdout or "")
            raise InstallError(f"could not create the Python {want} environment for '{name}':\n"
                               + "\n".join(output.strip().splitlines()[-6:]), explain_pip_failure(output))
    _log(f"installing packages for adapter '{name}' into its own environment")
    source = _unpinned_copy(req) if os.environ.get("RCE_UNPINNED") == "1" else req
    attempts = []
    if uv:
        attempts.append([uv, "pip", "install", "--python", str(py), "-q", "-r", str(source)])
    attempts.append([str(py), "-m", "pip", "install", "--disable-pip-version-check", "-q", "--prefer-binary",
                     "-r", str(source)])
    output = ""
    for cmd in attempts:
        res = subprocess.run(cmd, capture_output=True, text=True, **HIDDEN)
        if res.returncode == 0:
            marker.write_text("ok")
            return True
        output = (res.stderr or "") + (res.stdout or "")
    raise InstallError(f"pip install failed for requirements-{name}.txt:\n"
                       + "\n".join(output.strip().splitlines()[-6:]), explain_pip_failure(output))


def pip_install(args: list[str]) -> None:
    constraints = ["-c", str(SCRIPTS / "constraints-tested.txt")] if os.environ.get("RCE_PIN") == "tested" else []
    uv = _uv()
    if uv:
        res = subprocess.run([uv, "pip", "install", "--python", str(venv_python()), "-q", *args, *constraints],
                             capture_output=True, text=True, **HIDDEN)
        if res.returncode == 0:
            return
        _log("uv could not install this; trying pip")
    cmd = [str(venv_python()), "-m", "pip", "install", "--disable-pip-version-check", "-q", "--prefer-binary",
           *args, *constraints]
    res = subprocess.run(cmd, capture_output=True, text=True, **HIDDEN)
    if res.returncode != 0:
        output = (res.stderr or "") + (res.stdout or "")
        tail = "\n".join(output.strip().splitlines()[-6:])
        raise InstallError(f"pip install failed for {' '.join(args)}:\n{tail}", explain_pip_failure(output))


def install_extra(name: str) -> bool:
    """Install requirements-<name>.txt into the venv. Returns False if no such file.
    A first line `# no-deps` installs the listed packages without their dependencies (used
    where a dependency has no Windows wheel and a drop-in replacement is listed instead)."""
    req = SCRIPTS / f"requirements-{name}.txt"
    if not req.exists():
        return False
    if sidecar_spec(name):
        return install_sidecar(name)
    marker = VENV / f".extra-{name}"
    if marker.exists() and marker.stat().st_mtime >= req.stat().st_mtime and not os.environ.get("RCE_UNPINNED"):
        return True
    _log(f"installing packages for adapter '{name}'")
    no_deps = req.read_text(encoding="utf-8").lstrip().startswith("# no-deps")
    source = _unpinned_copy(req) if os.environ.get("RCE_UNPINNED") == "1" else req
    args = ["-r", str(source)]
    if os.environ.get("RCE_UNPINNED") == "1":
        args = ["--upgrade", *args]
    if no_deps:
        args = ["--no-deps", *args]
    pip_install(args)
    marker.write_text("ok")
    return True


def install_extras(names: list[str]) -> tuple[list[str], list[dict]]:
    """Install several extras. Ordinary requirement files go into ONE resolver run (faster, and the
    libraries are resolved against each other); `# no-deps` files are installed one by one. If the
    combined run fails, each extra is tried alone so one bad package does not block the rest.
    Returns (installed, failed) with failed = [{"extra", "message", "detail", "hint"}]."""
    done: list[str] = []
    failed: list[dict] = []
    todo, combined = [], []
    for name in dict.fromkeys(names):
        req = SCRIPTS / f"requirements-{name}.txt"
        if not req.exists():
            failed.append({"extra": name, "message": f"no requirements-{name}.txt", "detail": "", "hint": None})
            continue
        if sidecar_spec(name):
            todo.append(name)              # own environment: installed on its own below
            continue
        marker = VENV / f".extra-{name}"
        if marker.exists() and marker.stat().st_mtime >= req.stat().st_mtime and not os.environ.get("RCE_UNPINNED"):
            done.append(name)
            continue
        todo.append(name)
        if not req.read_text(encoding="utf-8").lstrip().startswith("# no-deps") and not os.environ.get("RCE_UNPINNED"):
            combined.append(name)
    if len(combined) > 1:
        _log("installing packages for: " + ", ".join(combined))
        args: list[str] = []
        for name in combined:
            args += ["-r", str(SCRIPTS / f"requirements-{name}.txt")]
        try:
            pip_install(args)
            for name in combined:
                (VENV / f".extra-{name}").write_text("ok")
                done.append(name)
            todo = [n for n in todo if n not in combined]
        except InstallError:
            _log("combined install failed; installing one by one")
    for name in todo:
        try:
            install_extra(name)
            done.append(name)
        except InstallError as exc:
            failed.append({"extra": name, "message": str(exc).splitlines()[0],
                           "detail": "\n".join(str(exc).splitlines()[-3:]), "hint": exc.hint})
    return done, failed


def available_extras() -> list[str]:
    return sorted(p.stem.split("-", 1)[1] for p in SCRIPTS.glob("requirements-*.txt")
                  if p.stem.split("-", 1)[1] not in ("core",))


if __name__ == "__main__":
    argv = sys.argv[1:]
    if "--print-python" in argv:
        ensure_venv(quiet=True)
        print(venv_python())
        sys.exit(0)
    ensure_venv()
    if "--all" in argv:
        argv = [a for a in available_extras() if a != "dev"] + [a for a in argv if a != "--all"]
    failed = []
    for extra in argv:
        try:
            if not install_extra(extra):
                _log(f"no requirements-{extra}.txt found")
        except InstallError as exc:
            failed.append(extra)
            _log(str(exc))
            if exc.hint:
                _log(f"hint: {exc.hint}")
    _log("done" + (f"; failed: {', '.join(failed)}" if failed else ""))
    sys.exit(1 if failed else 0)
