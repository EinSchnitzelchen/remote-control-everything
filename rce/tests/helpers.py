"""Small helpers shared by test modules."""
from __future__ import annotations

import importlib.util

import pytest


def needs(*modules: str):
    """Mark for tests that drive an adapter's real library: skipped where that library is not installed
    (a core-only environment), instead of failing there. Use as `pytestmark = needs("roborock")`."""
    missing = [m for m in modules if importlib.util.find_spec(m) is None]
    return pytest.mark.skipif(bool(missing), reason=f"needs {', '.join(missing)} (an adapter extra that is not installed)")
