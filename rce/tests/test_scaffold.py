"""`rce adapter scaffold` must produce an adapter that already obeys the conformance rules."""
from __future__ import annotations

import ast
import asyncio
import importlib.util
import sys

import pytest

from rce import scaffold
from rce.adapters.base import Action, Result
from rce.inventory import Inventory
from rce.models import Device


def _load(path, modname):
    # the generated file uses relative imports of rce.adapters.base: load it as a submodule of rce.adapters
    spec = importlib.util.spec_from_file_location(f"rce.adapters.{modname}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)
    return module


@pytest.mark.parametrize("kwargs", [{}, {"pairing": True}, {"login": True, "library": "some-lib", "port": 8123}])
def test_scaffold_generates_a_conformant_adapter(tmp_path, kwargs):
    res = scaffold.scaffold("acme_plug", label="ACME plug", root=tmp_path, **kwargs)
    assert res["ok"] and len(res["next_steps"]) == 4
    adapter_file = tmp_path / "scripts/rce/adapters/acme_plug.py"
    for path in map(str, res["created"]):
        if path.endswith(".py"):
            ast.parse(open(path, encoding="utf-8").read())             # every generated file is valid Python
    assert (tmp_path / "tests/conformance/acme_plug.py").exists() and (tmp_path / "tests/test_acme_plug.py").exists()
    assert (tmp_path / "scripts/requirements-acme_plug.txt").exists() == bool(kwargs.get("library"))

    cls = _load(adapter_file, "acme_plug").Adapter
    assert cls.name == "acme_plug" and cls.maturity == "mock" and cls.ports == [kwargs.get("port", 80)]
    assert cls.needs_pairing == bool(kwargs.get("pairing")) and cls.needs_login == bool(kwargs.get("login"))
    if kwargs.get("login"):
        assert cls.login_fields and cls.import_check == "some_lib" and cls.extra == "acme_plug"
    dev = Device(id="d", ip="127.0.0.1", mac=None, name="d", vendor=None, device_class="x", label="x",
                 adapter="acme_plug", adapters=["acme_plug"], confidence=1.0, controllable="yes")
    inst = cls(dev, Inventory(tmp_path / "devices.json"))
    caps = inst.capabilities()
    assert caps and all(isinstance(a, Action) and a.description for a in caps)
    # the conformance rule out of the box: an unreachable device yields a Result with a hint, never an exception
    inst.device.ip = "127.0.0.1"
    cls.ports = [9]                                       # closed port
    src = adapter_file.read_text(encoding="utf-8")
    assert "hint=" in src and "unknown_action" in src
    res = asyncio.run(inst.do("no_such_action", []))
    assert isinstance(res, Result) and not res.ok


def test_scaffold_refuses_to_overwrite_and_bad_names(tmp_path):
    assert scaffold.scaffold("acme", root=tmp_path)["ok"]
    again = scaffold.scaffold("acme", root=tmp_path)
    assert not again["ok"] and again["existing"]
    assert not scaffold.scaffold("Bad-Name", root=tmp_path)["ok"]
