"""windows_pc adapter with a fake `winrm` module and a recorded ssh runner."""
from __future__ import annotations

import asyncio
import sys
import types

import pytest

from rce.adapters import ssh_host, windows_pc
from rce.adapters.windows_pc import Adapter


class FakeResponse:
    def __init__(self, code=0, out=b"", err=b""):
        self.status_code, self.std_out, self.std_err = code, out, err


class FakeSession:
    instances: list["FakeSession"] = []
    replies: dict[str, FakeResponse] = {}
    raise_on_init: Exception | None = None

    def __init__(self, target, auth, **kwargs):
        if FakeSession.raise_on_init:
            raise FakeSession.raise_on_init
        self.target, self.auth, self.kwargs = target, auth, kwargs
        self.calls: list[tuple[str, str]] = []
        FakeSession.instances.append(self)

    def _reply(self, text):
        for key, rep in FakeSession.replies.items():
            if key in text:
                return rep
        return FakeResponse(0, b"", b"")

    def run_cmd(self, command, args=()):
        self.calls.append(("cmd", command))
        return self._reply(command)

    def run_ps(self, script):
        self.calls.append(("ps", script))
        return self._reply(script)


@pytest.fixture
def fake_winrm(monkeypatch):
    mod = types.ModuleType("winrm")
    mod.Session = FakeSession
    monkeypatch.setitem(sys.modules, "winrm", mod)
    FakeSession.instances = []
    FakeSession.replies = {}
    FakeSession.raise_on_init = None
    return FakeSession


@pytest.fixture
def secrets(monkeypatch):
    store: dict[str, dict] = {}
    import rce.secrets as sec
    monkeypatch.setattr(sec, "get_secret", lambda key: store.get(key))
    monkeypatch.setattr(sec, "set_secret", lambda key, data: store.__setitem__(key, data))
    return store


@pytest.fixture
def logged_in(secrets):
    secrets["device:dev:windows"] = {"username": "HOME\\julia", "password": "pw", "transport": "ntlm", "port": 5985}
    return secrets


@pytest.fixture
def runs(monkeypatch):
    calls: list[list[str]] = []

    async def fake_run(cmd, timeout=30):
        calls.append(list(cmd))
        return (0, "ok\n", "")
    monkeypatch.setattr(ssh_host, "_run", fake_run)
    monkeypatch.setattr(windows_pc, "_run", fake_run)
    return calls


def test_capabilities_and_confirm_flags(make_device, inventory):
    caps = {a.name: a for a in Adapter(make_device(), inventory).capabilities()}
    assert {"status", "wake", "shutdown", "reboot", "sleep", "lock", "run", "processes", "uptime"} <= set(caps)
    assert caps["shutdown"].confirm and caps["reboot"].confirm and caps["run"].confirm
    assert not caps["sleep"].confirm and not caps["lock"].confirm and not caps["status"].confirm
    assert Adapter.needs_login and Adapter.import_check == "winrm" and Adapter.extra == "windows_pc"


def test_not_logged_in(make_device, inventory, secrets, fake_winrm):
    res = asyncio.run(Adapter(make_device(), inventory).do("shutdown", []))
    assert not res.ok and "rce login windows_pc" in res.hint
    assert fake_winrm.instances == []


def test_shutdown_runs_exact_command_over_winrm(make_device, inventory, logged_in, fake_winrm):
    res = asyncio.run(Adapter(make_device(), inventory).do("shutdown", []))
    assert res.ok
    s = fake_winrm.instances[0]
    assert s.target == "http://192.168.1.50:5985/wsman"
    assert s.auth == ("HOME\\julia", "pw") and s.kwargs["transport"] == "ntlm"
    assert s.calls == [("cmd", "shutdown /s /t 5")]
    assert res.data["command"] == "shutdown /s /t 5"


def test_reboot_sleep_lock_commands(make_device, inventory, logged_in, fake_winrm):
    for action, expected in (("reboot", "shutdown /r /t 5"), ("sleep", "rundll32.exe powrprof.dll,SetSuspendState 0,1,0"),
                             ("lock", "rundll32.exe user32.dll,LockWorkStation")):
        res = asyncio.run(Adapter(make_device(), inventory).do(action, []))
        assert res.ok and fake_winrm.instances[-1].calls == [("cmd", expected)]
    assert "session 0" in res.hint        # lock limitation is documented in the result


def test_run_cmd_and_powershell_prefix(make_device, inventory, logged_in, fake_winrm):
    fake_winrm.replies["hostname"] = FakeResponse(0, b"PC01\r\n", b"")
    res = asyncio.run(Adapter(make_device(), inventory).do("run", ["hostname"]))
    assert res.ok and res.data["stdout"] == "PC01\r\n" and res.data["exit_code"] == 0
    assert fake_winrm.instances[-1].calls == [("cmd", "hostname")]
    fake_winrm.replies["Get-Date"] = FakeResponse(1, b"", b"boom")
    res = asyncio.run(Adapter(make_device(), inventory).do("run", ["ps:", "Get-Date"]))
    assert not res.ok and res.data["powershell"] and res.data["stderr"] == "boom"
    assert fake_winrm.instances[-1].calls == [("ps", "Get-Date")]
    res = asyncio.run(Adapter(make_device(), inventory).do("run", []))
    assert not res.ok and "command required" in res.message


def test_processes_and_uptime_parse_powershell_output(make_device, inventory, logged_in, fake_winrm):
    fake_winrm.replies["Get-Process"] = FakeResponse(0, b'[{"Name":"chrome","Id":1,"cpu_s":12.5,"mem_mb":300}]', b"")
    fake_winrm.replies["LastBootUpTime"] = FakeResponse(0, b"90061\r\n", b"")
    res = asyncio.run(Adapter(make_device(), inventory).do("processes", []))
    assert res.ok and res.data["processes"][0]["Name"] == "chrome"
    res = asyncio.run(Adapter(make_device(), inventory).do("uptime", []))
    assert res.ok and res.data["uptime_s"] == 90061 and res.message == "up for 1d 1h 1m"


def test_winrm_auth_failure_is_reported_not_raised(make_device, inventory, logged_in, fake_winrm):
    class InvalidCredentialsError(Exception):
        pass
    fake_winrm.raise_on_init = InvalidCredentialsError("401")
    res = asyncio.run(Adapter(make_device(), inventory).do("uptime", []))
    assert not res.ok and "rejected" in res.message and "rce login windows_pc" in res.hint


def test_ssh_mode_uses_ssh_cli_without_password(make_device, inventory, secrets, fake_winrm, runs):
    secrets["device:dev:windows"] = {"mode": "ssh", "user": "julia", "port": 22}
    res = asyncio.run(Adapter(make_device(), inventory).do("shutdown", []))
    assert res.ok and res.data["mode"] == "ssh"
    cmd = runs[0]
    assert cmd[0] == "ssh" and "BatchMode=yes" in cmd and "julia@192.168.1.50" in cmd
    assert cmd[-1] == "shutdown /s /t 5"
    assert fake_winrm.instances == []
    asyncio.run(Adapter(make_device(), inventory).do("run", ["ps:", "Get-Date"]))
    assert runs[1][-1].startswith("powershell -NoProfile") and "Get-Date" in runs[1][-1]


def test_status_without_creds(make_device, inventory, secrets, fake_winrm, monkeypatch):
    async def ping(ip):
        return True

    async def port_open(ip, port, timeout=1.5):
        return port in (3389, 5985)
    monkeypatch.setattr(windows_pc, "ping", ping)
    monkeypatch.setattr(windows_pc, "port_open", port_open)
    res = asyncio.run(Adapter(make_device(), inventory).status())
    assert res.ok and res.data["open_ports"] == [3389, 5985] and res.data["logged_in"] is False
    assert "user" not in res.data and fake_winrm.instances == []


def test_status_with_creds_reads_user(make_device, inventory, logged_in, fake_winrm, monkeypatch):
    async def ping(ip):
        return True

    async def port_open(ip, port, timeout=1.5):
        return port == 5985
    monkeypatch.setattr(windows_pc, "ping", ping)
    monkeypatch.setattr(windows_pc, "port_open", port_open)
    fake_winrm.replies["Win32_ComputerSystem"] = FakeResponse(0, b"HOME\\julia\r\n", b"")
    fake_winrm.replies["LastBootUpTime"] = FakeResponse(0, b"42", b"")
    res = asyncio.run(Adapter(make_device(), inventory).status())
    assert res.data["user"] == "HOME\\julia" and res.data["uptime_s"] == 42 and res.data["remote"] == "ok"


def test_wake_delegates_to_wol(make_device, inventory, secrets, monkeypatch):
    from rce.adapters import wol
    from rce.adapters.base import Result

    async def fake_do(self, action, args):
        return Result(True, "magic packet sent")
    monkeypatch.setattr(wol.Adapter, "do", fake_do)
    res = asyncio.run(Adapter(make_device(), inventory).do("wake", []))
    assert res.ok and "magic packet" in res.message


def test_unknown_action(make_device, inventory):
    res = asyncio.run(Adapter(make_device(), inventory).do("fly", []))
    assert not res.ok and "unknown action" in res.message


def test_login_winrm_verifies_whoami_and_stores(make_device, inventory, secrets, fake_winrm, monkeypatch):
    dev = make_device(adapters=["windows_pc", "wol"])
    inventory.devices[dev.id] = dev
    inventory.save()

    async def port_open(ip, port, timeout=1.5):
        return port == 5985
    monkeypatch.setattr(windows_pc, "port_open", port_open)
    monkeypatch.setattr("builtins.input", lambda prompt="": "dev")
    monkeypatch.setattr(Adapter, "prompt_credentials", classmethod(lambda cls, fields, intro="": {
        "username (DOMAIN\\user, PCNAME\\user or user)": "PC01\\julia", "password": "s3cret",
        "transport ntlm|basic (default ntlm)": "", "port (default 5985)": ""}))
    fake_winrm.replies["whoami"] = FakeResponse(0, b"pc01\\julia\r\n", b"")
    assert Adapter.login() is True
    assert fake_winrm.instances[0].calls == [("cmd", "whoami")]
    assert secrets["device:dev:windows"] == {"username": "PC01\\julia", "password": "s3cret", "transport": "ntlm", "port": 5985}
    assert secrets["windows_pc"] == {"devices": ["dev"]}


def test_login_offers_ssh_mode_when_winrm_closed(make_device, inventory, secrets, fake_winrm, runs, monkeypatch):
    dev = make_device(adapters=["windows_pc"])
    inventory.devices[dev.id] = dev
    inventory.save()

    async def port_open(ip, port, timeout=1.5):
        return port == 22
    monkeypatch.setattr(windows_pc, "port_open", port_open)
    answers = iter(["dev", "s"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr(Adapter, "prompt_credentials", classmethod(
        lambda cls, fields, intro="": {"ssh user": "julia", "ssh port (default 22)": ""}))
    assert Adapter.login() is True
    assert runs[0][-1] == "whoami" and "julia@192.168.1.50" in runs[0]
    assert secrets["device:dev:windows"] == {"mode": "ssh", "user": "julia", "port": 22}
    assert "password" not in secrets["device:dev:windows"]
