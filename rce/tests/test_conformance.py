"""Conformance suite: rules every adapter must obey, exercised with the REAL libraries.

Mock tests show an adapter does the right thing when the library behaves as the adapter expects.
These tests show what a user with a switched-off, misidentified or unknown device experiences:

  refused  - nothing listens (connection refused)
  garbage  - something else answers on the device's ports with a valid HTTP reply full of nonsense
  silent   - packets vanish (timeouts); marked slow, run with:  pytest -m slow

In every case the adapter must return a Result within its time budget, never raise, and when it
fails say what to do next (hint). Each adapter is run twice where it has a case file with a
`prepare()`: unpaired, and with fake credentials so its connection code really executes.

Case files live in tests/conformance/<adapter>.py and may define:
    PORTS = [8009]            TCP ports the adapter connects to (garbage server listens there)
    UDP_PORTS = [9999]        UDP ports it sends to (garbage responder)
    SAFE_ACTIONS = ["apps"]   extra actions to run besides status. They must be harmless against the test
                              address AND must not send anything elsewhere (no broadcast, no cloud).
    def prepare(adapter, monkeypatch, tmp_path, keyring): make the adapter believe it is paired / logged in
    def isolate(monkeypatch, tmp_path): always called; pins down side effects a library has by design
                              (LAN broadcasts, files in the user's home) so tests only touch the test address

The test address 127.0.0.1 is the developer's own machine: an adapter that can run commands
(SSH, WinRM) gets no SAFE_ACTIONS at all.
"""
from __future__ import annotations

import ast
import asyncio
import importlib.util
import re
import socket
import socketserver
import sys
import threading
import time
from pathlib import Path

import pytest

from rce.adapters import REGISTRY, load
from rce.adapters.base import Action, MissingDependency, Result
from rce.inventory import Inventory
from rce.models import Device

ADAPTERS = sorted(REGISTRY)
CASES_DIR = Path(__file__).parent / "conformance"
ADAPTER_DIR = Path(__file__).resolve().parents[1] / "scripts" / "rce" / "adapters"
STDLIB = set(sys.stdlib_module_names) | {"rce"}
DANGEROUS = re.compile(r"^(shutdown|reboot|restart|reset|factory_reset|run|shell|command|raw|reconnect|delete|format|update|flash)$")
BUDGET_REFUSED = 15.0
BUDGET_SILENT = 25.0
GARBAGE = (b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 12\r\n"
           b"Connection: close\r\n\r\nnot-a-device")


def load_case(name: str):
    path = CASES_DIR / f"{name}.py"
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location(f"conformance_case_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_adapter(name: str, ip: str, tmp_path, monkeypatch, keyring, prepared: bool):
    cls = load(name)
    if cls.dependency_missing():
        pytest.skip(f"library for {name} not installed")
    dev = Device(id=f"conf-{name}", ip=ip, mac=None, name=f"conformance {name}", vendor=None,
                 device_class="conformance", label="conformance", adapter=name, adapters=[name],
                 confidence=1.0, controllable="yes")
    inv = Inventory(tmp_path / "devices.json")
    inv.devices[dev.id] = dev
    inst = cls(dev, inv)
    case = load_case(name)
    if case is not None and hasattr(case, "isolate"):
        case.isolate(monkeypatch, tmp_path)
    if prepared:
        if case is None or not hasattr(case, "prepare"):
            pytest.skip("no prepare() in the case file")
        case.prepare(inst, monkeypatch, tmp_path, keyring)
    return inst, case


def run(coro, budget: float):
    t0 = time.perf_counter()
    try:
        res = asyncio.run(asyncio.wait_for(coro, timeout=budget + 10))
    except asyncio.TimeoutError:
        pytest.fail(f"hung for more than {budget + 10:.0f} s")
    except MissingDependency as exc:
        # an adapter whose basic actions are stdlib-only (import_check = None) but whose library is
        # needed for this action: nothing to conform to without it
        pytest.skip(f"library not installed: {exc}")
    except Exception as exc:  # the rule: adapters return Results, they do not raise
        pytest.fail(f"raised {type(exc).__name__}: {exc}")
    elapsed = time.perf_counter() - t0
    assert isinstance(res, Result), f"returned {type(res).__name__}, not a Result"
    assert elapsed <= budget, f"took {elapsed:.1f} s (budget {budget:.0f} s)"
    if not res.ok:
        assert res.message, "failure without a message"
        assert res.hint, f"failure without a hint: {res.message!r}"
    return res


def exercise(inst, case, budget: float):
    # do("status") goes through status(); call status() directly only when there is no such action
    run(inst.do("status", []) if inst.action("status") else inst.status(), budget)
    res = run(inst.do("no_such_action_xyz", []), budget)
    assert not res.ok, "an unknown action must fail"
    for action in getattr(case, "SAFE_ACTIONS", []) if case else []:
        assert inst.action(action) is not None, f"SAFE_ACTIONS names unknown action {action}"
        assert not inst.action(action).confirm, f"{action} is confirm-first; it is not a safe action"
        run(inst.do(action, []), budget)


# ---- static rules ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", ADAPTERS)
def test_no_third_party_imports_at_module_level(name):
    """Libraries are imported inside methods so capabilities() works before `rce setup`."""
    tree = ast.parse((ADAPTER_DIR / f"{name}.py").read_text(encoding="utf-8"))
    offenders = []
    for node in tree.body:
        mods = []
        if isinstance(node, ast.Import):
            mods = [a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            mods = [node.module.split(".")[0]]
        offenders += [m for m in mods if m not in STDLIB]
    assert not offenders, f"top-level third-party imports: {sorted(set(offenders))}"


@pytest.mark.parametrize("name", ADAPTERS)
def test_class_metadata_and_capabilities(name, tmp_path, monkeypatch, fake_keyring):
    cls = load(name)
    assert cls.name == name, "Adapter.name must equal its registry key"
    assert cls.label and cls.label != "Base adapter"
    assert cls.maturity in ("verified", "replay", "simulated", "mock")
    if cls.needs_login:
        assert cls.login_fields or "login" in cls.__dict__, "needs_login adapters must offer a login"
    dev = Device(id="d", ip="127.0.0.1", mac=None, name="d", vendor=None, device_class="x", label="x",
                 adapter=name, adapters=[name], confidence=1.0, controllable="yes")
    inv = Inventory(tmp_path / "devices.json")
    caps = cls(dev, inv).capabilities()
    assert caps, "no actions"
    names = [a.name for a in caps]
    assert len(names) == len(set(names)), f"duplicate actions: {sorted(n for n in names if names.count(n) > 1)}"
    for a in caps:
        assert isinstance(a, Action)
        assert re.fullmatch(r"[a-z0-9][a-z0-9_]*", a.name), f"action name {a.name!r} is not snake_case"
        assert a.description, f"{a.name} has no description"
        if DANGEROUS.match(a.name):
            assert a.confirm, f"{a.name} must be confirm-first"


@pytest.mark.parametrize("name", ADAPTERS)
def test_capabilities_work_without_the_library(name, tmp_path, monkeypatch, fake_keyring):
    """Before `rce setup <extra>` the adapter must still list its actions and report what is missing."""
    cls = load(name)
    if not cls.import_check:
        pytest.skip("no library dependency")
    root = cls.import_check.split(".")[0]
    for mod in [m for m in sys.modules if m == root or m.startswith(root + ".")]:
        monkeypatch.delitem(sys.modules, mod)

    class Blocker:                       # importlib.import_module bypasses builtins.__import__
        @staticmethod
        def find_spec(fullname, path=None, target=None):
            if fullname == root or fullname.startswith(root + "."):
                raise ImportError(f"No module named '{fullname}' (blocked by test)")
            return None
    monkeypatch.setattr(sys, "meta_path", [Blocker, *sys.meta_path])
    assert cls.dependency_missing() == cls.import_check
    dev = Device(id="d", ip="127.0.0.1", mac=None, name="d", vendor=None, device_class="x", label="x",
                 adapter=name, adapters=[name], confidence=1.0, controllable="yes")
    inst = cls(dev, Inventory(tmp_path / "devices.json"))
    assert inst.capabilities()
    inst.is_paired()
    inst.is_logged_in()


# ---- refused target -------------------------------------------------------------------------
@pytest.mark.parametrize("prepared", [False, True], ids=["unpaired", "prepared"])
@pytest.mark.parametrize("name", ADAPTERS)
def test_refused_target(name, prepared, tmp_path, monkeypatch, fake_keyring):
    inst, case = make_adapter(name, "127.0.0.1", tmp_path, monkeypatch, fake_keyring, prepared)
    exercise(inst, case, BUDGET_REFUSED)


# ---- garbage target -------------------------------------------------------------------------
class _GarbageTCP(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(1.0)
        try:
            self.request.recv(4096)
        except OSError:
            pass
        try:
            self.request.sendall(GARBAGE)
        except OSError:
            pass


class _GarbageUDP(socketserver.BaseRequestHandler):
    def handle(self):
        _, sock = self.request
        try:
            sock.sendto(b"not-a-device", self.client_address)
        except OSError:
            pass


class _TCP(socketserver.ThreadingTCPServer):
    allow_reuse_address = False
    daemon_threads = True


@pytest.fixture
def garbage_servers():
    servers = []

    def bind(factory, port, kind):
        """Another test (or a real service) may hold the port for a moment: retry briefly, then skip."""
        deadline = time.monotonic() + 5
        while True:
            try:
                return factory()
            except OSError:
                if time.monotonic() > deadline:
                    pytest.skip(f"{kind} port {port} is in use on this machine")
                time.sleep(0.25)

    def start(tcp_ports, udp_ports):
        jobs = [(lambda p=p: _TCP(("127.0.0.1", p), _GarbageTCP), p, "TCP") for p in tcp_ports] + \
               [(lambda p=p: socketserver.ThreadingUDPServer(("127.0.0.1", p), _GarbageUDP), p, "UDP") for p in udp_ports]
        for factory, port, kind in jobs:
            srv = bind(factory, port, kind)
            # serve immediately: shutdown() at teardown blocks forever on a server that never served
            threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
            servers.append(srv)
    yield start
    for srv in servers:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize("name", ADAPTERS)
def test_garbage_target(name, tmp_path, monkeypatch, fake_keyring, garbage_servers):
    case = load_case(name)
    tcp, udp = getattr(case, "PORTS", []), getattr(case, "UDP_PORTS", [])
    if not tcp and not udp:
        pytest.skip("adapter declares no ports")
    prepared = hasattr(case, "prepare")
    inst, case = make_adapter(name, "127.0.0.1", tmp_path, monkeypatch, fake_keyring, prepared)
    garbage_servers(tcp, udp)
    exercise(inst, case, BUDGET_REFUSED)


# ---- silent target (slow) --------------------------------------------------------------------
@pytest.mark.slow
@pytest.mark.parametrize("name", ADAPTERS)
def test_silent_target(name, tmp_path, monkeypatch, fake_keyring):
    """192.0.2.1 is TEST-NET-1: nothing ever answers. Finds missing timeouts."""
    case = load_case(name)
    prepared = case is not None and hasattr(case, "prepare")
    inst, case = make_adapter(name, "192.0.2.1", tmp_path, monkeypatch, fake_keyring, prepared)
    run(inst.status(), BUDGET_SILENT)


def test_every_adapter_has_a_case_file():
    missing = [n for n in ADAPTERS if not (CASES_DIR / f"{n}.py").exists()]
    assert not missing, f"add tests/conformance/<adapter>.py for: {missing}"
