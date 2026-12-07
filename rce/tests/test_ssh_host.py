"""ssh_host adapter: the system ssh binary is never executed; _run is replaced."""
from __future__ import annotations

import asyncio

import pytest

from rce.adapters import ssh_host
from rce.adapters.ssh_host import Adapter


@pytest.fixture
def secrets(monkeypatch):
    store: dict[str, dict] = {}
    import rce.secrets as sec
    monkeypatch.setattr(sec, "get_secret", lambda key: store.get(key))
    monkeypatch.setattr(sec, "set_secret", lambda key, data: store.__setitem__(key, data))
    return store


@pytest.fixture
def runs(monkeypatch):
    """Record every local command; reply per first-matching substring of the remote command."""
    calls: list[list[str]] = []
    replies: dict[str, tuple[int, str, str]] = {"": (0, "", "")}

    async def fake_run(cmd, timeout=30):
        calls.append(list(cmd))
        remote = cmd[-1]
        for key, rep in replies.items():
            if key and key in remote:
                return rep
        return replies[""]
    monkeypatch.setattr(ssh_host, "_run", fake_run)
    return calls, replies


def test_capabilities(make_device, inventory):
    caps = {a.name: a for a in Adapter(make_device(), inventory).capabilities()}
    assert {"status", "wake", "run", "shutdown", "reboot", "uptime", "processes"} <= set(caps)
    assert caps["run"].confirm and caps["shutdown"].confirm and caps["reboot"].confirm
    assert not caps["status"].confirm and not caps["uptime"].confirm
    assert Adapter.dependency_missing() is None


def test_run_uses_batchmode_and_stored_user_port(make_device, inventory, secrets, runs):
    calls, replies = runs
    secrets["device:dev:ssh"] = {"user": "pi", "port": 2222}
    replies["echo"] = (0, "hi\n", "")
    res = asyncio.run(Adapter(make_device(), inventory).do("run", ["echo", "hi"]))
    assert res.ok and res.data["stdout"] == "hi\n" and res.data["exit_code"] == 0
    cmd = calls[0]
    assert cmd[0] == "ssh"
    assert "BatchMode=yes" in cmd and "ConnectTimeout=5" in cmd
    assert cmd[cmd.index("-p") + 1] == "2222"
    assert "pi@192.168.1.50" in cmd
    assert cmd[-2:] == ["--", "echo hi"]


def test_run_without_settings_targets_ip_only(make_device, inventory, secrets, runs):
    calls, _ = runs
    asyncio.run(Adapter(make_device(), inventory).do("run", ["uptime"]))
    assert "192.168.1.50" in calls[0] and "-p" not in calls[0]


def test_run_requires_command(make_device, inventory, secrets, runs):
    res = asyncio.run(Adapter(make_device(), inventory).do("run", []))
    assert not res.ok and "command" in res.message


def test_shutdown_command_and_dropped_connection_is_success(make_device, inventory, secrets, runs):
    calls, replies = runs
    replies["shutdown"] = (255, "", "Connection to 192.168.1.50 closed by remote host.")
    res = asyncio.run(Adapter(make_device(), inventory).do("shutdown", []))
    assert res.ok
    assert calls[0][-1] == "sudo -n shutdown -h now"
    replies["reboot"] = (0, "", "")
    res = asyncio.run(Adapter(make_device(), inventory).do("reboot", []))
    assert res.ok and calls[1][-1] == "sudo -n reboot"


def test_shutdown_needs_passwordless_sudo(make_device, inventory, secrets, runs):
    _, replies = runs
    replies["shutdown"] = (1, "", "sudo: a password is required")
    res = asyncio.run(Adapter(make_device(), inventory).do("shutdown", []))
    assert not res.ok and "sudo" in res.message and res.hint


def test_key_refused_gives_login_hint(make_device, inventory, secrets, runs):
    _, replies = runs
    replies["uptime"] = (255, "", "pi@192.168.1.50: Permission denied (publickey).")
    res = asyncio.run(Adapter(make_device(), inventory).do("uptime", []))
    assert not res.ok and "rce login ssh_host" in res.hint


def test_status_offline_and_online(make_device, inventory, secrets, runs, monkeypatch):
    _, replies = runs

    async def ping(ip):
        return ping.value

    async def port_open(ip, port, timeout=1.5):
        return port_open.value
    ping.value = port_open.value = False
    monkeypatch.setattr(ssh_host, "ping", ping)
    monkeypatch.setattr(ssh_host, "port_open", port_open)
    res = asyncio.run(Adapter(make_device(), inventory).status())
    assert res.ok and res.data["ping"] is False and "offline" in res.message
    ping.value = port_open.value = True
    replies["uname"] = (0, "Linux pi 6.1.0 aarch64\n 10:00:00 up 3 days, load average: 0.1\n", "")
    res = asyncio.run(Adapter(make_device(), inventory).status())
    assert res.data["ssh_open"] and res.data["uname"].startswith("Linux") and res.data["ssh_login"] == "ok"


def test_wake_delegates_to_wol(make_device, inventory, secrets, monkeypatch):
    from rce.adapters import wol
    from rce.adapters.base import Result
    seen = []

    async def fake_do(self, action, args):
        seen.append(action)
        return Result(True, "magic packet sent")
    monkeypatch.setattr(wol.Adapter, "do", fake_do)
    res = asyncio.run(Adapter(make_device(), inventory).do("wake", []))
    assert res.ok and seen == ["wake"]


def test_unknown_action(make_device, inventory):
    res = asyncio.run(Adapter(make_device(), inventory).do("dance", []))
    assert not res.ok and "unknown action" in res.message and "run" in res.hint


def test_login_verifies_and_stores_user_and_port(make_device, inventory, secrets, runs, monkeypatch):
    calls, _ = runs
    dev = make_device(adapters=["ssh_host", "wol"])
    inventory.devices[dev.id] = dev
    inventory.save()                       # Inventory() inside login() reads the isolated RCE_HOME
    monkeypatch.setattr("builtins.input", lambda prompt="": "dev")
    monkeypatch.setattr(Adapter, "prompt_credentials", classmethod(
        lambda cls, fields, intro="": {"ssh user": "pi", "port (default 22)": ""}))
    assert Adapter.login() is True
    assert calls[0][-1] == "true" and "pi@192.168.1.50" in calls[0]
    assert secrets["device:dev:ssh"] == {"user": "pi", "port": 22}
    assert secrets["ssh_host"] == {"devices": ["dev"]}
