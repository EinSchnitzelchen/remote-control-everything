"""No console window per helper program (rce/proc.py).

Found in the first field test: the phone remote runs without a console, and on Windows every ping,
arp, icacls and PowerShell call then opened a window of its own, dozens per refresh. Every
subprocess call in scripts/ has to pass HIDDEN (or creationflags of its own); this test reads the
sources and fails for a call site that does not.
"""
from __future__ import annotations

import ast
import os
import subprocess
from pathlib import Path

from rce import proc

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
STARTERS = {"subprocess": {"run", "Popen", "call", "check_output", "check_call"},
            "asyncio": {"create_subprocess_exec", "create_subprocess_shell"}}
# (file, function called): calls that must stay attached to the caller's terminal
ATTACHED = {("rce.py", "call")}


def _calls(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        owner = node.func.value
        owner_name = owner.id if isinstance(owner, ast.Name) else owner.attr if isinstance(owner, ast.Attribute) else ""
        if node.func.attr in STARTERS.get(owner_name, ()):
            yield node


def test_every_subprocess_call_is_hidden():
    bare = []
    seen = 0
    for path in sorted(SCRIPTS.rglob("*.py")):
        if any(part.startswith(".venv") for part in path.parts):
            continue
        for node in _calls(path):
            seen += 1
            if (path.name, node.func.attr) in ATTACHED:
                continue
            hidden = any(kw.arg == "creationflags" or kw.arg is None for kw in node.keywords)   # None = **kwargs
            if not hidden:
                bare.append(f"{path.relative_to(SCRIPTS)}:{node.lineno} {node.func.attr}()")
    assert seen >= 20, "the scan found suspiciously few subprocess calls; did the layout change?"
    assert bare == [], "subprocess calls that would open a console window on Windows (pass **HIDDEN): " + ", ".join(bare)


def test_hidden_means_no_window_on_windows_and_nothing_elsewhere():
    if os.name == "nt":
        assert proc.HIDDEN == {"creationflags": subprocess.CREATE_NO_WINDOW}
        res = subprocess.run(["cmd", "/c", "echo", "ok"], capture_output=True, text=True, **proc.HIDDEN)
        assert res.stdout.strip() == "ok"                 # output still arrives without a window
    else:
        assert proc.HIDDEN == {}


def test_detached_children_do_not_ask_for_both_flags():
    # CREATE_NO_WINDOW is ignored together with DETACHED_PROCESS; the two spawners use the latter on purpose
    for name in ("serve.py", "pairing.py"):
        text = (SCRIPTS / "rce" / name).read_text(encoding="utf-8")
        assert "DETACHED_PROCESS" in text and "DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW" not in text
