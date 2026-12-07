"""Starting helper programs without a window.

The phone remote runs without a console (pythonw at logon, or detached by `serve --background`).
On Windows a console program started from such a process gets a console window of its own, so
every ping, arp, icacls and PowerShell call flashed a window: dozens per refresh of the phone
page. Every subprocess rce starts therefore passes HIDDEN:

    subprocess.run(cmd, capture_output=True, **HIDDEN)
    await asyncio.create_subprocess_exec(*cmd, **HIDDEN)

tests/test_no_windows.py fails when a call site forgets it. Elsewhere HIDDEN is empty.

Not for a child that must share the caller's terminal (the venv re-exec in rce.py): CREATE_NO_WINDOW
would cut it off from that terminal. And it cannot be combined with DETACHED_PROCESS; a detached
child has no console anyway, its own children are the ones that need HIDDEN.
"""
from __future__ import annotations

import os
import subprocess
from typing import Any

NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
HIDDEN: dict[str, Any] = {"creationflags": NO_WINDOW} if NO_WINDOW else {}
