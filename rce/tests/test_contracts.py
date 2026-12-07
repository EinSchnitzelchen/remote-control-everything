"""API contracts: each adapter's declared library usage is checked against the INSTALLED library.

No mocks here. If a library renames a method, changes a parameter or turns a function into a
coroutine, the matching adapter fails this test. Adapters whose library is not installed are
skipped (CI installs all of them)."""
from __future__ import annotations

import pytest

from rce import contract
from rce.adapters import REGISTRY, load

# Adapters that talk a protocol directly (httpx / sockets / subprocess) and use no device library.
NO_LIBRARY = {"shelly", "tasmota", "vestel", "ssh_host"}


@pytest.mark.parametrize("name", sorted(REGISTRY))
def test_contract_matches_installed_library(name, monkeypatch):
    cls = load(name)
    if cls.sidecar:
        # the library lives in its own environment; check it there, not against the test stand-in
        from rce import sidecar
        monkeypatch.setattr(sidecar, "OVERRIDES", {})
        if not sidecar.ready(cls.sidecar):
            pytest.skip(f"environment for {name} not installed (rce setup {cls.extra})")
        checks = contract.check_adapter(cls)
        assert checks, f"{name} wraps a library but declares no api_contract"
        bad = [f"{c.entry}  ->  {c.status}: {c.detail}" for c in checks if c.status != contract.OK]
        assert not bad, f"{name}: contract does not match the library in its environment:\n  " + "\n  ".join(bad)
        return
    if cls.dependency_missing():
        pytest.skip(f"library for {name} not installed")
    checks = contract.check_adapter(cls)
    if name not in NO_LIBRARY and cls.import_check:
        assert checks, f"{name} wraps a library but declares no api_contract"
    failed = [f"{c.entry}  ->  {c.detail}" for c in checks if c.failed]
    assert not failed, f"{name}: contract does not match the installed library:\n  " + "\n  ".join(failed)


def test_contract_checker_catches_mismatches():
    c = contract.check_entry
    assert c("json:dumps(_)").status == contract.OK
    assert c("json:dumps(_, indent)").status == contract.OK
    assert c("json:dumps(_, no_such_kw)").status == contract.OK          # json.dumps takes **kw
    assert c("json:loads()").status == contract.MISSING                  # required argument missing
    assert c("json:no_such_function").status == contract.MISSING
    assert c("no_such_package_xyz:thing").status == contract.NOT_INSTALLED
    assert c("asyncio:sleep(_)").status == contract.MISSING              # coroutine called without await
    assert c("await asyncio:sleep(_)").status == contract.OK
    assert c("await json:dumps(_)").status == contract.MISSING           # not a coroutine
    assert c("pathlib:Path.read_text()").status == contract.OK           # method: self is implied
    assert c("pathlib:Path.read_text(_, _, _, _, _)").status == contract.MISSING
    assert c("pathlib:Path.name()").status == contract.MISSING           # property called like a method
    assert c("pathlib:Path.name").status == contract.OK
    assert c("threading:Thread.daemon_flag  #instance").status == contract.MISSING
    assert c("threading:Thread._target  #instance").status == contract.OK
    assert c("garbage entry").status == contract.BAD_ENTRY
