"""Linux / macOS / any host with an SSH server, driven through the system `ssh` binary.

Authentication is keys/agent only: every call runs with `-o BatchMode=yes`, so ssh never asks
for a password and rce never stores one. Optional per-host settings (user, port) live in the
OS keyring under `device:<id>:ssh` and are written by `rce login ssh_host`.
"""
from __future__ import annotations

import asyncio
import platform
from typing import Any

from .base import Action, Arg, BaseAdapter, Result

SSH_BASE_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "StrictHostKeyChecking=accept-new"]
CMD_TIMEOUT = 30


async def _run(cmd: list[str], timeout: float = CMD_TIMEOUT) -> tuple[int, str, str]:
    """Run a local command; returns (exit code, stdout, stderr). Never raises for a non-zero exit."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except FileNotFoundError:
        return 127, "", f"{cmd[0]}: not found on this machine"
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return 124, "", f"timed out after {timeout:.0f}s"
    return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


async def ping(ip: str) -> bool:
    if platform.system() == "Windows":
        cmd = ["ping", "-n", "1", "-w", "1500", ip]
    else:
        cmd = ["ping", "-c", "1", "-W", "2", ip]
    code, _, _ = await _run(cmd, timeout=6)
    return code == 0


async def port_open(ip: str, port: int, timeout: float = 1.5) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout)
    except Exception:
        return False
    writer.close()
    try:
        await writer.wait_closed()
    except Exception:
        pass
    return True


class Adapter(BaseAdapter):
    name = "ssh_host"
    ports = [22]
    label = "SSH host"
    extra = None
    import_check = None
    needs_login = False                 # optional: `rce login ssh_host` stores user/port per host
    login_key = "ssh_host"              # index of hosts with stored settings; per host: device:<id>:ssh

    # ---- settings ---------------------------------------------------------------------
    def _settings_key(self) -> str:
        return f"device:{self.device.id}:ssh"

    def _settings(self) -> dict[str, Any]:
        try:
            from ..secrets import get_secret
            return get_secret(self._settings_key()) or {}
        except Exception:
            return {}

    def _ssh_cmd(self, remote: str, settings: dict[str, Any] | None = None) -> list[str]:
        s = settings if settings is not None else self._settings()
        cmd = ["ssh", *SSH_BASE_OPTS]
        port = s.get("port")
        if port and str(port) != "22":
            cmd += ["-p", str(port)]
        target = f"{s['user']}@{self.device.ip}" if s.get("user") else self.device.ip
        return cmd + [target, "--", remote]

    async def _ssh(self, remote: str, timeout: float = CMD_TIMEOUT) -> tuple[int, str, str]:
        return await _run(self._ssh_cmd(remote), timeout)

    @staticmethod
    def _ssh_failure(code: int, err: str, device_id: str) -> Result:
        low = err.lower()
        if code == 127:
            return Result(False, err.strip(), hint="install OpenSSH client (Windows: Settings > Optional features)")
        if "permission denied" in low or "publickey" in low:
            return Result(False, "ssh refused our key (BatchMode: no password prompts)",
                          hint=f"copy your public key to the host (ssh-copy-id) and set the user with: rce login ssh_host  (device {device_id})")
        if "host key" in low:
            return Result(False, "ssh host key problem", hint="fix ~/.ssh/known_hosts for this host, then retry")
        if "timed out" in low or "connection refused" in low or "no route" in low or "could not resolve" in low:
            return Result(False, f"cannot reach the host over ssh: {err.strip()[:200]}",
                          hint="host off? try 'wake' first")
        return Result(False, f"ssh exited with {code}: {err.strip()[:300]}")

    # ---- interactive login (user terminal only) ----------------------------------------
    @classmethod
    def login(cls) -> bool:
        from ..inventory import Inventory
        from ..secrets import get_secret, set_secret
        inv = Inventory()
        hosts = [d for d in inv.devices.values() if "ssh_host" in d.adapters] or list(inv.devices.values())
        if not hosts:
            print("no devices in the inventory yet; run 'rce discover' first")
            return False
        print("Hosts:")
        for d in hosts:
            print(f"  {d.id:28} {d.ip:16} {d.name}")
        values = cls.prompt_credentials([("device id", False), ("ssh user", False), ("port (default 22)", False)],
                                        intro="SSH uses your existing keys/agent; no password is stored.")
        dev = inv.resolve(values["device id"].strip())
        if dev is None:
            print("unknown device id")
            return False
        port = values["port (default 22)"].strip() or "22"
        if not port.isdigit():
            print("port must be a number")
            return False
        settings = {"user": values["ssh user"].strip(), "port": int(port)}
        probe = cls(dev, inv)
        print("verifying with 'ssh ... true' ...")
        code, _, err = asyncio.run(_run(probe._ssh_cmd("true", settings), timeout=20))
        if code != 0:
            res = cls._ssh_failure(code, err, dev.id)
            print(f"failed: {res.message}" + (f"  ({res.hint})" if res.hint else ""))
            return False
        set_secret(probe._settings_key(), settings)
        index = get_secret(cls.login_key) or {}
        ids = sorted(set(index.get("devices", [])) | {dev.id})
        set_secret(cls.login_key, {"devices": ids})
        print(f"stored ssh settings for {dev.id} ({settings['user']}@{dev.ip}:{port})")
        return True

    # ---- contract ---------------------------------------------------------------------
    def capabilities(self) -> list[Action]:
        return [
            Action("status", "Ping, SSH port and uname of the host"),
            Action("wake", "Wake-on-LAN magic packet"),
            Action("run", "Run a shell command over ssh (keys/agent only)", [Arg("command")], confirm=True),
            Action("shutdown", "Power off (sudo shutdown -h now)", confirm=True),
            Action("reboot", "Reboot (sudo reboot)", confirm=True),
            Action("uptime", "Uptime and load"),
            Action("processes", "Top processes by CPU"),
        ]

    async def status(self) -> Result:
        alive, ssh = await asyncio.gather(ping(self.device.ip), port_open(self.device.ip, int(self._settings().get("port") or 22)))
        data: dict[str, Any] = {"ip": self.device.ip, "ping": alive, "ssh_open": ssh, "user": self._settings().get("user")}
        if not alive and not ssh:
            return Result(True, "host is offline or not answering", data, hint="use 'wake' if the host supports Wake-on-LAN")
        if ssh:
            code, out, err = await self._ssh("uname -a; uptime", timeout=15)
            if code == 0:
                lines = [ln for ln in out.strip().splitlines() if ln.strip()]
                data["uname"] = lines[0] if lines else None
                data["uptime"] = lines[1].strip() if len(lines) > 1 else None
                data["ssh_login"] = "ok"
            else:
                data["ssh_login"] = self._ssh_failure(code, err, self.device.id).message
        return Result(True, "host is up" + (" (ssh reachable)" if ssh else ""), data)

    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        if action == "wake":
            from .wol import Adapter as Wol
            return await Wol(self.device, self.inventory).do("wake", [])
        if action == "run":
            if not args:
                return Result(False, "command required", hint="rce do <host> run <command ...> --yes")
            remote = " ".join(args)
            code, out, err = await self._ssh(remote, timeout=120)
            if code in (255, 127, 124) and not out:
                return self._ssh_failure(code, err, self.device.id)
            return Result(code == 0, f"exit code {code}", {"command": remote, "stdout": out, "stderr": err, "exit_code": code})
        if action in ("shutdown", "reboot"):
            remote = "sudo -n shutdown -h now" if action == "shutdown" else "sudo -n reboot"
            code, out, err = await self._ssh(remote, timeout=20)
            # ssh often exits 255 when the host drops the connection mid-shutdown: that is success.
            if code == 0 or (code == 255 and "closed by remote host" in err.lower()):
                return Result(True, f"{action} command sent", {"command": remote})
            if "sudo" in err.lower() and ("password" in err.lower() or "a terminal is required" in err.lower()):
                return Result(False, f"{action} needs passwordless sudo on the host",
                              hint="add '<user> ALL=(ALL) NOPASSWD: /sbin/shutdown' to sudoers, or run it yourself")
            return self._ssh_failure(code, err, self.device.id)
        if action == "uptime":
            code, out, err = await self._ssh("uptime", timeout=15)
            if code != 0:
                return self._ssh_failure(code, err, self.device.id)
            return Result(True, out.strip(), {"uptime": out.strip()})
        if action == "processes":
            code, out, err = await self._ssh("ps aux --sort=-%cpu 2>/dev/null | head -n 16 || ps aux | head -n 16", timeout=20)
            if code != 0:
                return self._ssh_failure(code, err, self.device.id)
            return Result(True, "top processes by CPU", {"processes": out.rstrip().splitlines()})
        return self.unknown_action(action)
