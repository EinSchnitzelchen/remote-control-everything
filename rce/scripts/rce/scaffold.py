"""`rce adapter scaffold <name>`: generate the files a new adapter needs, pre-filled so that the
conformance suite passes from the first minute and the author only fills in the protocol.

Creates (never overwrites):
    scripts/rce/adapters/<name>.py        adapter skeleton following adapters/base.py
    tests/conformance/<name>.py           conformance case (ports, safe actions, prepare)
    tests/test_<name>.py                  unit test skeleton
    scripts/requirements-<name>.txt       only with --library
and prints the two lines of wiring that remain (registry, identification).
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

SKILL_ROOT = Path(__file__).resolve().parents[2]

ADAPTER = '''"""{label}.

Protocol: TODO one paragraph: transport, port(s), how commands look, where it is documented (URL).
Pairing / login: TODO what the user has to do once, if anything.
"""
from __future__ import annotations

import asyncio

from .base import Action, Arg, BaseAdapter, {pair_import}Result

TIMEOUT = 8


class Adapter(BaseAdapter):
    name = "{name}"
    label = "{label}"
    ports = {ports!r}
    setup_hint = None            # what must be enabled in the device's own settings, if anything
    extra = {extra!r}
    import_check = {import_check!r}
    needs_pairing = {pairing}
    needs_login = {login}
    maturity = "mock"            # raise to "simulated" / "replay" / "verified" as evidence grows
    api_contract = [
        # every library symbol this adapter uses, as it is called; see rce/contract.py
    ]
{login_block}
    def capabilities(self) -> list[Action]:
        return [
            Action("status", "Current state"),
            Action("on", "Switch on"),
            Action("off", "Switch off"),
        ]

    async def _request(self, path: str) -> dict:
        """One request to the device. Raises on transport errors; callers turn that into a Result."""
        import httpx
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            r = await client.get(f"http://{{self.device.ip}}:{port}{{path}}")
        r.raise_for_status()
        return r.json()

    def _unreachable(self, exc: Exception) -> Result:
        return Result(False, f"cannot reach the device ({{type(exc).__name__}})",
                      hint="Is it powered and on the same network? `rce diagnose {{}}` shows where it fails."
                      .format(self.device.id))
{pair_block}
    async def status(self) -> Result:
        try:
            data = await asyncio.wait_for(self._request("/TODO-status"), TIMEOUT + 2)
        except Exception as exc:
            return self._unreachable(exc)
        return Result(True, "ok", data)

    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        try:
            data = await asyncio.wait_for(self._request(f"/TODO-{{action}}"), TIMEOUT + 2)
        except Exception as exc:
            return self._unreachable(exc)
        return Result(True, f"{{action}} done", data)
'''

LOGIN_BLOCK = '''    login_key = "{name}"
    login_fields = [
        {{"name": "username", "label": "account e-mail", "secret": False}},
        {{"name": "password", "label": "password (not stored)", "secret": True}},
    ]

    @classmethod
    def login_with(cls, values: dict[str, str]) -> tuple[bool, str]:
        # TODO verify against the device / cloud, then store only what later calls need (token, local key)
        cls.store_login({{"token": "TODO"}})
        return True, "logged in"
'''

PAIR_BLOCK = '''
    async def pair(self, ctx: PairContext) -> Result:
        # TODO start pairing on the device; for a code shown on the device:
        pin = await ctx.get_pin(f"Enter the code shown on the device: rce pair {{self.device.id}} --pin <code>")
        if not pin:
            return Result(False, "no code received before the timeout", hint="start pairing again")
        self.save_creds(token="TODO")
        return Result(True, "paired")
'''

CASE = '''"""Conformance case: {label}."""
PORTS = {ports!r}
SAFE_ACTIONS: list[str] = []      # actions that are harmless against 127.0.0.1 and send nothing elsewhere
{prepare}'''

CASE_PREPARE_PAIR = '''

def prepare(adapter, monkeypatch, tmp_path, keyring):
    """Make the adapter believe it is paired, with obviously fake values."""
    adapter.creds["token"] = "fake-token"
'''
CASE_PREPARE_LOGIN = '''

def prepare(adapter, monkeypatch, tmp_path, keyring):
    """Make the adapter believe it is logged in, with obviously fake values."""
    keyring[adapter.effective_login_key()] = {"token": "fake-token"}
'''

TEST = '''"""Unit tests for the {name} adapter (transport mocked). The conformance suite and the API contract
test cover it against the real library; add a simulator in tests/sims/ when the protocol is known."""
from __future__ import annotations

import asyncio

import pytest

from rce.adapters.{name} import Adapter


@pytest.fixture
def adapter(make_device, inventory, monkeypatch):
    dev = make_device(id="{name}-1", ip="192.0.2.10", adapter="{name}", adapters=["{name}"])
    inventory.merge(dev)
    inst = Adapter(dev, inventory)
    calls = []

    async def fake_request(path):
        calls.append(path)
        return {{"ok": True}}
    monkeypatch.setattr(inst, "_request", fake_request)
    inst.calls = calls
    return inst


def test_capabilities(adapter):
    assert {{"status", "on", "off"}} <= {{a.name for a in adapter.capabilities()}}


def test_on_sends_a_request(adapter):
    res = asyncio.run(adapter.do("on", []))
    assert res.ok and adapter.calls


def test_unknown_action(adapter):
    assert not asyncio.run(adapter.do("fly", [])).ok
'''


def scaffold(name: str, label: str | None = None, library: str | None = None, port: int = 80,
             pairing: bool = False, login: bool = False, root: Path | None = None) -> dict[str, Any]:
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,30}", name):
        return {"ok": False, "message": "name must be lower-case letters, digits and underscores"}
    root = Path(root) if root else SKILL_ROOT
    label = label or name.replace("_", " ").title()
    module = (library or "").replace("-", "_") or None
    files = {
        root / "scripts" / "rce" / "adapters" / f"{name}.py": ADAPTER.format(
            name=name, label=label, ports=[port], port=port, extra=name if library else None, import_check=module,
            pairing=pairing, login=login, pair_import="PairContext, " if pairing else "",
            login_block=LOGIN_BLOCK.format(name=name) if login else "",
            pair_block=PAIR_BLOCK if pairing else ""),
        root / "tests" / "conformance" / f"{name}.py": CASE.format(
            label=label, ports=[port],
            prepare=CASE_PREPARE_PAIR if pairing else CASE_PREPARE_LOGIN if login else ""),
        root / "tests" / f"test_{name}.py": TEST.format(name=name),
    }
    if library:
        files[root / "scripts" / f"requirements-{name}.txt"] = (
            "# Version range = what the adapter was written and contract-tested against.\n"
            f"{library}  # TODO add bounds, e.g. >=1.2,<2\n")
    existing = [str(p) for p in files if p.exists()]
    if existing:
        return {"ok": False, "message": "refusing to overwrite existing files", "existing": existing}
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return {
        "ok": True, "message": f"adapter '{name}' scaffolded", "created": [str(p) for p in files],
        "next_steps": [
            f'scripts/rce/adapters/__init__.py: add  "{name}": "rce.adapters.{name}",  to REGISTRY',
            f"scripts/rce/identify.py: add a ClassInfo that lists (\"{name}\",) and a discovery rule "
            "(see references/fingerprints.md)",
            "fill in the TODOs, then run: pytest tests/test_conformance.py tests/test_contracts.py -k " + name,
            "read references/adding-an-adapter.md for the rules",
        ],
    }
