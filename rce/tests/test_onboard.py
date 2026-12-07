"""Onboarding: which packages are needed, where each device stands, and the ordered next steps."""
from __future__ import annotations

import sys
import types

import pytest

import bootstrap
from rce import onboard
from rce.adapters import REGISTRY
from rce.adapters.base import Action, BaseAdapter


def _adapter(name, **attrs):
    def capabilities(self):
        return [Action("status", "s"), Action("on", "on")]
    cls = type("Adapter", (BaseAdapter,), {"name": name, "label": name.title(), "capabilities": capabilities, **attrs})
    return cls


@pytest.fixture
def registry(monkeypatch):
    missing: set[str] = set()

    def add(name, **attrs):
        cls = _adapter(name, **attrs)
        cls.dependency_missing = classmethod(lambda c, n=name: f"lib_{n}" if n in missing else None)
        mod = types.ModuleType(f"rce.adapters.{name}")
        mod.Adapter = cls
        monkeypatch.setitem(sys.modules, mod.__name__, mod)
        monkeypatch.setitem(REGISTRY, name, mod.__name__)
        return cls
    add.missing = missing
    return add


def test_states_and_ordered_steps(registry, inventory, make_device, fake_keyring):
    registry("plainplug")
    registry("codetv", needs_pairing=True, extra="codetv")
    registry("cloudvac", needs_login=True, login_key="cloudvac", login_fields=[{"name": "u", "label": "u"}])
    registry("termrouter", needs_login=True, login_key="termrouter")
    registry("heavy", extra="heavy")
    registry.missing.add("heavy")
    devs = [
        make_device(id="plug", name="Plug", mac="aa:aa:aa:aa:aa:01", ip="10.0.0.1", adapter="plainplug", adapters=["plainplug"]),
        make_device(id="tv", name="TV", mac="aa:aa:aa:aa:aa:02", ip="10.0.0.2", adapter="codetv", adapters=["codetv", "wol"],
                    controllable="pairing"),
        make_device(id="vac", name="Vac", mac="aa:aa:aa:aa:aa:03", ip="10.0.0.3", adapter="cloudvac", adapters=["cloudvac"],
                    controllable="login"),
        make_device(id="router", name="Router", mac="aa:aa:aa:aa:aa:04", ip="10.0.0.4", adapter="termrouter",
                    adapters=["termrouter"], controllable="login"),
        make_device(id="amp", name="Amp", mac="aa:aa:aa:aa:aa:05", ip="10.0.0.5", adapter="heavy", adapters=["heavy"]),
        make_device(id="echo", name="Echo", mac="aa:aa:aa:aa:aa:06", ip="10.0.0.6", adapter=None, adapters=[],
                    controllable="no", note="No local API."),
        make_device(id="hidden", name="Hidden", mac="aa:aa:aa:aa:aa:07", ip="10.0.0.7", adapter="plainplug",
                    adapters=["plainplug"], extra={"hidden": True}),
    ]
    assert onboard.needed_extras(devs) == {"heavy": ["amp"]}
    rep = onboard.build(devs, inventory, warnings=[{"code": "vpn_route", "message": "VPN is active", "hint": "disconnect"}],
                        remote={"running": False, "urls": ["http://x"]})
    assert rep["counts"] == {"ready": 1, "needs_pairing": 1, "needs_login": 2, "needs_cloud": 0, "unavailable": 1,
                             "unsupported": 1}
    assert rep["summary"].startswith("6 devices: 1 ready, 3 need a one-time step")
    kinds = [s["kind"] for s in rep["next_steps"]]
    assert kinds == ["fix", "pair", "login", "login", "remote"]          # fix the network first, the remote last
    by_id = {s["id"]: s for group in rep["devices"].values() for s in group}
    assert by_id["tv"]["step"] == "rce pair tv" and by_id["amp"]["step"] == "rce setup heavy"
    assert by_id["vac"]["on_phone"] is True and by_id["router"]["on_phone"] is False
    assert "phone remote" in next(s for s in rep["next_steps"] if s.get("adapter") == "cloudvac")["how"]
    assert "phone remote" not in next(s for s in rep["next_steps"] if s.get("adapter") == "termrouter")["how"]
    assert "hidden" not in by_id
    text = onboard.human(rep)
    assert "Next steps:" in text and "rce pair tv" in text and "No local API." in text

    fake_keyring["cloudvac"] = {"token": "x"}                              # logged in now
    rep = onboard.build(devs, inventory, remote={"running": True, "urls": ["http://x"]})
    assert rep["counts"]["ready"] == 2 and "remote" not in [s["kind"] for s in rep["next_steps"]]
    assert "Phone remote: http://x" in onboard.human(rep)


def test_second_adapter_makes_a_device_ready_when_the_first_needs_pairing(registry, inventory, make_device):
    registry("codetv", needs_pairing=True)
    registry("castlike")
    tv = make_device(id="tv", name="TV", adapter="codetv", adapters=["codetv", "castlike"], controllable="pairing")
    state = onboard.device_state(tv, inventory)
    assert state["state"] == "ready" and state["adapter"] == "castlike"
    assert state["more_with"]["adapter"] == "codetv" and state["more_with"]["step"] == "rce pair tv"
    rep = onboard.build([tv], inventory, remote={"running": True, "urls": []})
    assert [s["kind"] for s in rep["next_steps"]] == ["optional"] and "rce pair tv" in rep["next_steps"][0]["how"]


def test_install_extras_combines_and_isolates_failures(monkeypatch, tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name, body in {"a": "liba>=1,<2\n", "b": "libb>=1,<2\n", "nd": "# no-deps\nlibn==1\n", "bad": "libbad>=1,<2\n"}.items():
        (scripts / f"requirements-{name}.txt").write_text(body, encoding="utf-8")
    venv = tmp_path / "venv"
    venv.mkdir()
    monkeypatch.setattr(bootstrap, "SCRIPTS", scripts)
    monkeypatch.setattr(bootstrap, "VENV", venv)
    calls = []

    def fake_pip(args):
        calls.append(list(args))
        if any("requirements-bad.txt" in a for a in args):
            raise bootstrap.InstallError("pip install failed for bad:\nno wheel", "use another Python")
    monkeypatch.setattr(bootstrap, "pip_install", fake_pip)

    done, failed = bootstrap.install_extras(["a", "b", "nd", "nope"])
    assert sorted(done) == ["a", "b", "nd"] and [f["extra"] for f in failed] == ["nope"]
    assert len(calls) == 2 and len([a for a in calls[0] if a == "-r"]) == 2          # a+b in one run
    assert calls[1][0] == "--no-deps"

    calls.clear()
    (venv / ".extra-a").unlink()
    done, failed = bootstrap.install_extras(["a", "bad"])                              # combined fails -> one by one
    assert done == ["a"] and failed[0]["extra"] == "bad" and failed[0]["hint"] == "use another Python"
    calls.clear()
    assert bootstrap.install_extras(["a"]) == (["a"], []) and calls == []              # marker: nothing to do
