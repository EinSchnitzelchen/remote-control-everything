"""Shared pytest fixtures. Every test gets an isolated RCE_HOME so nothing touches ~/.rce."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

# Test modules import rce at collection time, before any fixture runs. Point RCE_HOME at a throwaway
# directory right here, so nothing in a test session can ever resolve to the user's real ~/.rce
# (a leaked default once made server tests drive a real TV from the real inventory).
_SESSION_HOME = Path(tempfile.mkdtemp(prefix="rce-test-home-"))
os.environ["RCE_HOME"] = str(_SESSION_HOME)
REAL_HOME = Path.home() / ".rce"

import rce.inventory as _inv  # noqa: E402

assert _inv.RCE_HOME == _SESSION_HOME, "rce.inventory was imported before the test home was set"


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "rce-home"
    home.mkdir()
    monkeypatch.setenv("RCE_HOME", str(home))
    import importlib
    import rce.inventory as inv_mod
    importlib.reload(inv_mod)
    monkeypatch.setattr(inv_mod, "RCE_HOME", home)
    monkeypatch.setattr(inv_mod, "DEVICES_FILE", home / "devices.json")
    monkeypatch.setattr(inv_mod, "PENDING_DIR", home / "pending")
    import rce.adapters.base as base_mod
    monkeypatch.setattr(base_mod, "CERTS_DIR", home / "certs")
    yield home


@pytest.fixture(autouse=True)
def fake_keyring(monkeypatch):
    """No test may read or write the real OS credential store. Returns the in-memory store."""
    store: dict[str, dict] = {}
    import rce.secrets as secrets_mod
    monkeypatch.setattr(secrets_mod, "get_secret", lambda key: store.get(key))
    monkeypatch.setattr(secrets_mod, "set_secret", lambda key, data: store.__setitem__(key, data))
    monkeypatch.setattr(secrets_mod, "delete_secret", lambda key: store.pop(key, None) is not None)
    return store


FAKES = Path(__file__).parent / "fakes"


@pytest.fixture(autouse=True)
def fake_sidecars(tmp_path, monkeypatch):
    """No test may start a real helper process: the alexa one would sign in to Amazon. Every sidecar
    is replaced by its stand-in from tests/fakes. Returns paths and a reader for what was requested."""
    import json
    import types
    import rce.sidecar as sc
    log, scenario = tmp_path / "alexa-requests.jsonl", tmp_path / "alexa-scenario.json"
    monkeypatch.setattr(sc, "OVERRIDES", {
        "alexa": [sys.executable, str(FAKES / "alexa_fake_helper.py"), str(log), str(scenario)]})

    def requests() -> list[dict]:
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def set_scenario(**values) -> None:
        scenario.write_text(json.dumps(values), encoding="utf-8")

    yield types.SimpleNamespace(log=log, scenario=scenario, requests=requests, set=set_scenario)
    sc.stop_all()


@pytest.fixture
def make_device():
    from rce.models import Device

    def _make(**overrides):
        base = dict(id="dev", ip="192.168.1.50", mac="aa:bb:cc:dd:ee:ff", name="Test device", vendor="Acme",
                    device_class="unknown", label="Unknown", adapter=None, adapters=[], confidence=0.9,
                    controllable="yes")
        base.update(overrides)
        return Device(**base)
    return _make


@pytest.fixture
def inventory(isolated_home):
    from rce.inventory import Inventory
    return Inventory(isolated_home / "devices.json")


# ---- pytest-xdist grouping ------------------------------------------------------------------------
# Tests that bind or expect-closed FIXED ports on 127.0.0.1 (conformance refused/garbage tests, device
# simulators) must never overlap. Every such test gets a port set; tests whose sets are connected
# (directly or through a third test) share one xdist group, which `--dist loadgroup` runs serially on a
# single worker. Everything else spreads across workers. Without xdist the marks are inert.
#   pytest -n auto --dist loadgroup
# TCP and UDP are separate namespaces, so a port is "t80" or "u9999".
_SIM_MODULES = {                       # simulator test module -> fixed ports its simulator binds
    "test_sim_shelly": {"t80"},
    "test_sim_tasmota": {"t80"},
    "test_sim_ewelink": {"t8081"},
    "test_sim_vestel": {"t56789", "t56790", "t7681"},
}
_SIM_TESTS = {                         # single tests (nodeid tail) -> ports
    "test_sim_dlna.py::test_ssdp_unicast_search_path": {"u1900"},
}
_ADAPTER_EXTRA_PORTS = {               # ports an adapter really talks to but does not declare as attributes
    "dlna": {"u1900"},                 # unicast SSDP M-SEARCH to <ip>:1900 when no location is known
}
_PORT_TESTS = ("test_refused_target", "test_garbage_target")


def _case_ports(name: str) -> set[str]:
    import ast
    path = Path(__file__).parent / "conformance" / f"{name}.py"
    found: set[str] = set()
    if not path.exists():
        return found
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and getattr(node.targets[0], "id", "") in ("PORTS", "UDP_PORTS"):
            prefix = "t" if node.targets[0].id == "PORTS" else "u"
            found |= {f"{prefix}{p}" for p in ast.literal_eval(node.value)}
    return found


def _adapter_port_sets() -> dict[str, set[str]]:
    from rce.adapters import REGISTRY, load
    sets: dict[str, set[str]] = {}
    for name in sorted(REGISTRY):
        cls = load(name)
        ports = {f"t{p}" for p in cls.ports} | {f"u{p}" for p in cls.udp_ports}
        sets[name] = ports | _case_ports(name) | _ADAPTER_EXTRA_PORTS.get(name, set())
    return sets


def port_groups() -> dict[str, str]:
    """Group id per item key: 'adapter:<name>', 'module:<test_sim_x>' or the node tail of a single test.
    Items whose port sets intersect, even transitively, get the same id ('ports-<lowest member port>')."""
    items: dict[str, set[str]] = {f"adapter:{n}": p for n, p in _adapter_port_sets().items() if p}
    items.update({f"module:{m}": p for m, p in _SIM_MODULES.items()})
    items.update({f"test:{t}": p for t, p in _SIM_TESTS.items()})
    parent = {k: k for k in items}

    def find(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k
    owner: dict[str, str] = {}
    for key, ports in items.items():
        for port in ports:
            if port in owner:
                parent[find(key)] = find(owner[port])
            else:
                owner[port] = key
    comps: dict[str, list[str]] = {}
    for key in items:
        comps.setdefault(find(key), []).append(key)
    result = {}
    for members in comps.values():
        ports = sorted(set().union(*(items[m] for m in members)), key=lambda s: (s[0], int(s[1:])))
        gid = "ports-" + "-".join(ports[:3])
        for m in members:
            result[m] = gid
    return result


@pytest.hookimpl(wrapper=True)
def pytest_collection_modifyitems(config, items):
    groups = port_groups()
    for item in items:
        gid = None
        fname = Path(str(item.fspath)).stem
        if fname == "test_conformance":
            callspec = getattr(item, "callspec", None)
            if getattr(item, "originalname", item.name) in _PORT_TESTS and callspec is not None:
                gid = groups.get(f"adapter:{callspec.params.get('name')}")
        elif fname in _SIM_MODULES:
            gid = groups.get(f"module:{fname}")
        else:
            gid = groups.get(f"test:{fname}.py::{getattr(item, 'originalname', item.name)}")
        if gid:
            item.add_marker(pytest.mark.xdist_group(gid))
    result = yield                       # xdist's own hook runs here (it appends "@group" to the node id)
    if config.getoption("loadgroup", default=False):
        # pytest 9 keeps the node id in Node._id; xdist 3.8 still writes Node._nodeid, so the suffix it
        # adds is ignored and loadgroup would not group anything. Apply it here when it did not take.
        from _pytest.nodeid import coerce_node_id
        for item in items:
            mark = item.get_closest_marker("xdist_group")
            if mark and not item.nodeid.endswith("@" + str(mark.args[0])):
                item._id = coerce_node_id(f"{item.nodeid}@{mark.args[0]}")
    return result
