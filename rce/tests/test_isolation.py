"""Tests must never see the user's real ~/.rce: its inventory names real devices, and a test that
resolves 'tv' there would drive a real television. This happened once (a default path bound at
import time); these tests keep it from happening again."""
from __future__ import annotations

from pathlib import Path

import rce.inventory as inv_mod
from rce.inventory import Inventory

REAL_HOME = Path.home() / ".rce"


def _inside(path: Path, parent: Path) -> bool:
    try:
        Path(path).resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def test_default_inventory_is_inside_the_test_home(isolated_home):
    assert Inventory().path == isolated_home / "devices.json"
    assert not _inside(Inventory().path, REAL_HOME)


def test_module_paths_do_not_point_at_the_real_home(isolated_home):
    import rce.adapters.base as base
    import rce.pairing as pairing
    import rce.serve as serve
    for name, path in [("inventory.RCE_HOME", inv_mod.RCE_HOME), ("inventory.DEVICES_FILE", inv_mod.DEVICES_FILE),
                       ("inventory.PENDING_DIR", inv_mod.PENDING_DIR), ("base.CERTS_DIR", base.CERTS_DIR),
                       ("pairing.PENDING_DIR", pairing.PENDING_DIR), ("serve.CONFIG_FILE", serve.CONFIG_FILE),
                       ("serve.LOG_FILE", serve.LOG_FILE)]:
        assert not _inside(path, REAL_HOME), f"{name} = {path} is inside the real ~/.rce"


def test_server_handler_reads_the_test_inventory(isolated_home, make_device):
    """The server builds Inventory() with no argument; a class imported at collection time must still
    resolve to the per-test home."""
    from rce import api, serve  # noqa: F401
    inv = Inventory()
    inv.merge(make_device(id="only-in-test", name="Only in test"))
    inv.save()
    again = serve.Inventory()
    assert list(again.devices) == ["only-in-test"]
    assert not (REAL_HOME / "devices.json").exists() or "only-in-test" not in (REAL_HOME / "devices.json").read_text(encoding="utf-8")


def test_keyring_is_fake(fake_keyring):
    from rce import secrets
    secrets.set_secret("probe", {"x": 1})
    assert fake_keyring == {"probe": {"x": 1}}
    assert secrets.get_secret("fritz") is None      # the real store may hold one; tests must not see it


def test_sidecars_are_fakes(fake_sidecars):
    """A real helper would talk to a vendor cloud with whatever login the test put in the fake keyring."""
    from rce import sidecar
    from rce.adapters import REGISTRY, load
    for name in sorted(REGISTRY):
        env = load(name).sidecar
        if env:
            cmd = sidecar.command(env)
            assert "fakes" in Path(cmd[1]).parts, f"sidecar '{env}' of {name} is not replaced in tests: {cmd}"


def test_consent_file_is_inside_the_test_home(isolated_home):
    from rce import cloud
    assert cloud._file() == isolated_home / "consent.json"
    assert not cloud.is_allowed("alexa"), "tests must start without any cloud consent"
