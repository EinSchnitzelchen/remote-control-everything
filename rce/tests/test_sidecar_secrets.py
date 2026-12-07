"""Plumbing under the cloud adapters: helper processes in their own environment, large secrets."""
from __future__ import annotations

import sys
import time

import pytest

from rce import contract, secrets, sidecar


# ---- secrets: entries larger than the Windows Credential Manager limit ------------------------------
class Store:
    """keyring stand-in that refuses values above the Windows limit, like the real backend does."""
    LIMIT = 1280

    def __init__(self):
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service, key):
        return self.items.get((service, key))

    def set_password(self, service, key, value):
        if len(value) > self.LIMIT:
            raise OSError("(1783, 'CredWrite', 'The stub received bad data')")
        self.items[(service, key)] = value

    def delete_password(self, service, key):
        del self.items[(service, key)]

    def keys(self):
        return sorted(k for _, k in self.items)


BIG = {"login_data": {"device_private_key": "k" * 1700, "cookies": {"x-main": "c" * 900}, "umlaut": "Küche ✓"},
       "devices": [{"name": f"Echo {i}", "serial": "S" * 16} for i in range(20)]}


def test_small_secret_is_one_entry():
    kr = Store()
    secrets._write(kr, "fritz", {"user": "u", "token": "t"})
    assert kr.keys() == ["fritz"] and secrets._read(kr, "fritz") == {"user": "u", "token": "t"}


def test_large_secret_is_split_and_read_back():
    kr = Store()
    secrets._write(kr, "alexa", BIG)
    assert len(kr.keys()) > 3 and "alexa#1" in kr.keys()
    assert all(len(v) <= Store.LIMIT for v in kr.items.values())
    assert secrets._read(kr, "alexa") == BIG


def test_replacing_a_secret_leaves_no_stale_parts():
    kr = Store()
    secrets._write(kr, "alexa", BIG)
    secrets._write(kr, "alexa", {"login_data": {"t": "x" * 1500}})          # fewer parts
    assert secrets._read(kr, "alexa") == {"login_data": {"t": "x" * 1500}} and kr.keys() == ["alexa", "alexa#1", "alexa#2"]
    secrets._write(kr, "alexa", {"t": 1})                                    # back to one entry
    assert kr.keys() == ["alexa"] and secrets._read(kr, "alexa") == {"t": 1}


def test_deleting_removes_every_part():
    kr = Store()
    secrets._write(kr, "alexa", BIG)
    secrets._write(kr, "other", {"a": 1})
    assert secrets._remove(kr, "alexa") and kr.keys() == ["other"]
    assert not secrets._remove(kr, "alexa")


def test_a_missing_part_reads_as_absent_not_as_garbage():
    kr = Store()
    secrets._write(kr, "alexa", BIG)
    kr.delete_password(secrets.SERVICE, "alexa#2")
    assert secrets._read(kr, "alexa") is None


def test_a_secret_that_merely_contains_the_marker_is_not_taken_for_a_header():
    kr = Store()
    data = {"__rce_chunks__": 3, "other": 1}
    secrets._write(kr, "odd", data)
    assert secrets._read(kr, "odd") == data


# ---- sidecar client ----------------------------------------------------------------------------------
ECHO_HELPER = '''
import json, sys, time
for line in sys.stdin:
    req = json.loads(line)
    if req["op"] == "noise":
        print("a library printed this")
    if req["op"] == "slow":
        time.sleep(30)
    if req["op"] == "die":
        sys.exit(1)
    print(json.dumps({"id": req["id"], "ok": True, "echo": req.get("value")}), flush=True)
'''


@pytest.fixture
def car(tmp_path, monkeypatch):
    script = tmp_path / "echo_helper.py"
    script.write_text(ECHO_HELPER, encoding="utf-8")
    monkeypatch.setitem(sidecar.OVERRIDES, "echo", [sys.executable, str(script)])
    c = sidecar.Sidecar("echo")
    yield c
    c.stop()


def test_request_and_reuse_of_one_process(car):
    assert car.request("say", value="ä1")["echo"] == "ä1"
    pid = car._proc.pid
    assert car.request("say", value=2)["echo"] == 2 and car._proc.pid == pid
    assert car.request("noise", value=3)["echo"] == 3, "stray output from a library is skipped"


def test_silent_helper_times_out_and_is_replaced(car):
    car.state["opened"] = True
    t0 = time.monotonic()
    with pytest.raises(sidecar.SidecarError, match="did not answer"):
        car.request("slow", timeout=1.0)
    assert time.monotonic() - t0 < 6 and not car.running() and car.state == {}
    assert car.request("say", value="again")["echo"] == "again"


def test_dead_helper_is_reported_and_restarted(car):
    with pytest.raises(sidecar.SidecarError, match="exited"):
        car.request("die")
    assert car.request("say", value=1)["ok"]


def test_stop_ends_the_process(car):
    car.request("say", value=1)
    proc = car._proc
    car.stop()
    assert proc.poll() is not None and not car.running()


def test_missing_environment_is_named(monkeypatch, tmp_path):
    monkeypatch.setattr(sidecar, "OVERRIDES", {})
    monkeypatch.setenv("RCE_VENV", str(tmp_path / "venv"))
    assert not sidecar.ready("alexa")
    with pytest.raises(sidecar.SidecarMissing, match="rce setup alexa"):
        sidecar.command("alexa")
    with pytest.raises(sidecar.SidecarMissing):
        sidecar.Sidecar("alexa").request("hello")


def test_real_command_runs_the_helper_isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(sidecar, "OVERRIDES", {})
    monkeypatch.setattr(sidecar, "ready", lambda name: True)
    cmd = sidecar.command("alexa")
    assert cmd[1] == "-I" and cmd[2].endswith("alexa_helper.py") and ".venv-alexa" in cmd[0].replace("\\\\", "/")


# ---- bootstrap: sidecar environments -----------------------------------------------------------------
def test_bootstrap_and_sidecar_agree_on_the_environment(monkeypatch, tmp_path):
    import bootstrap
    assert bootstrap.sidecar_spec("alexa") == (3, 13)
    assert bootstrap.sidecar_spec("cast") is None and bootstrap.sidecar_spec("no_such_extra") is None
    assert bootstrap.sidecar_dir("alexa") == sidecar.env_dir("alexa")
    assert bootstrap.sidecar_python("alexa") == sidecar.python_path("alexa")
    assert bootstrap.sidecar_dir("alexa").name == ".venv-alexa"


def test_sidecar_extras_never_join_the_shared_install(monkeypatch):
    import bootstrap
    seen: dict[str, list] = {"pip": [], "sidecar": []}
    monkeypatch.setattr(bootstrap, "pip_install", lambda args: seen["pip"].append(args))
    monkeypatch.setattr(bootstrap, "install_sidecar", lambda name: seen["sidecar"].append(name) or True)
    monkeypatch.setattr(bootstrap, "VENV", bootstrap.VENV.parent / ".venv-does-not-exist")
    done, failed = bootstrap.install_extras(["alexa"])
    assert done == ["alexa"] and not failed and seen == {"pip": [], "sidecar": ["alexa"]}


def test_sidecar_without_a_new_enough_python_says_what_to_install(monkeypatch, tmp_path):
    import bootstrap
    monkeypatch.setattr(bootstrap, "VENV", tmp_path / ".venv")
    monkeypatch.setattr(bootstrap, "_find_python", lambda minimum: None)
    monkeypatch.setattr(bootstrap, "_uv", lambda: None)
    with pytest.raises(bootstrap.InstallError) as err:
        bootstrap.install_sidecar("alexa")
    assert "Python 3.13" in str(err.value) and "uv" in err.value.hint and "rce setup alexa" in err.value.hint


# ---- contracts of sidecar adapters --------------------------------------------------------------------
def test_contract_of_a_sidecar_adapter_is_never_silently_ok(monkeypatch):
    from rce.adapters import load
    cls = load("alexa")
    monkeypatch.setattr(sidecar, "OVERRIDES", {})
    monkeypatch.setattr(sidecar, "ready", lambda name: False)
    summary = contract.summarize(contract.check_adapter(cls))
    assert summary["not_installed"] and not summary["compatible"]

    def broken(name, entries, timeout=60.0):
        raise sidecar.SidecarError("python crashed")
    monkeypatch.setattr(sidecar, "check_contract", broken)
    summary = contract.summarize(contract.check_adapter(cls))
    assert not summary["compatible"] and "python crashed" in summary["missing"][0]["detail"]
