"""Shared pytest fixtures. Every test gets an isolated RCE_HOME so nothing touches ~/.rce."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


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
