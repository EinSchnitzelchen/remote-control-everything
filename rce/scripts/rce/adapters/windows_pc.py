"""Windows PC over WinRM (pywinrm) or, as a fallback, the system `ssh` client.

Credentials are stored per host in the OS keyring under `device:<id>:windows` by
`rce login windows_pc`. WinRM authenticates every request with the password, so this is one of
the documented exceptions where the password itself (not a token) is kept in the keyring.
SSH mode never stores a password: it relies on the user's keys/agent (`BatchMode=yes`).

Prerequisites on the target (done by its administrator, not by rce):
    Enable-PSRemoting -Force                      # WinRM over HTTP 5985 (default)
    winrm set winrm/config/service/auth '@{Basic="true"}'  # only when using transport=basic
or an OpenSSH server (Settings > Optional features) for SSH mode.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from .base import Action, Arg, BaseAdapter, Result
from .ssh_host import _run, ping, port_open

PORTS = {"rdp": 3389, "winrm": 5985, "winrm_https": 5986, "ssh": 22}
WINRM_TIMEOUT = 25

PS_PROCESSES = ("Get-Process | Sort-Object CPU -Descending | Select-Object -First 15 Name,Id,"
                "@{n='cpu_s';e={[math]::Round($_.CPU,1)}},@{n='mem_mb';e={[math]::Round($_.WorkingSet64/1MB)}} "
                "| ConvertTo-Json -Compress")
PS_UPTIME = ("$os = Get-CimInstance Win32_OperatingSystem; "
             "[math]::Round(((Get-Date) - $os.LastBootUpTime).TotalSeconds)")
PS_USER = "(Get-CimInstance Win32_ComputerSystem).UserName"


class Adapter(BaseAdapter):
    name = "windows_pc"
    setup_hint = 'On the PC (as administrator): `Enable-PSRemoting -Force` for WinRM, or install the OpenSSH server; the firewall must allow it on private networks.'
    ports = [5985, 22, 3389]
    label = "Windows PC"
    extra = "windows_pc"
    import_check = "winrm"
    needs_login = True
    login_key = "windows_pc"            # index {"devices": [...]}; per host: device:<id>:windows
    api_contract = [
        "winrm:Session(_, auth, transport, read_timeout_sec, operation_timeout_sec)",
        "winrm:Session(_, auth, transport, read_timeout_sec, operation_timeout_sec, server_cert_validation)",
        "winrm:Session.run_cmd(_)",
        "winrm:Session.run_ps(_)",
        "winrm:Response.status_code  #instance",
        "winrm:Response.std_out  #instance",
        "winrm:Response.std_err  #instance",
    ]

    # ---- credentials ------------------------------------------------------------------
    def _login_key(self) -> str:
        return f"device:{self.device.id}:windows"

    def _login(self) -> dict[str, Any] | None:
        try:
            from ..secrets import get_secret
            return get_secret(self._login_key())
        except Exception:
            return None

    def _not_logged_in(self) -> Result:
        return Result(False, "no Windows credentials stored for this host",
                      hint=f"ask the user to log in: the form on this device's page in the phone remote, or in their own terminal: rce login windows_pc   (device {self.device.id})")

    # ---- WinRM ------------------------------------------------------------------------
    def _session(self, creds: dict[str, Any]):
        self.require()
        import winrm
        port = int(creds.get("port") or PORTS["winrm"])
        scheme = "https" if port == PORTS["winrm_https"] else "http"
        kwargs: dict[str, Any] = {"transport": creds.get("transport") or "ntlm",
                                  "read_timeout_sec": WINRM_TIMEOUT + 5, "operation_timeout_sec": WINRM_TIMEOUT}
        if scheme == "https":
            kwargs["server_cert_validation"] = "ignore"
        return winrm.Session(f"{scheme}://{self.device.ip}:{port}/wsman",
                             auth=(creds["username"], creds["password"]), **kwargs)

    async def _winrm(self, creds: dict[str, Any], command: str, ps: bool = False,
                     timeout: float = WINRM_TIMEOUT + 10) -> tuple[int, str, str]:
        """Run `command` (cmd.exe) or a PowerShell script via WinRM. Returns (code, stdout, stderr)."""
        session = self._session(creds)
        loop = asyncio.get_running_loop()

        def go():
            rs = session.run_ps(command) if ps else session.run_cmd(command)
            return rs.status_code, rs.std_out.decode(errors="replace"), rs.std_err.decode(errors="replace")
        return await asyncio.wait_for(loop.run_in_executor(None, go), timeout)

    @staticmethod
    def _winrm_error(exc: Exception, device_id: str) -> Result:
        name = type(exc).__name__
        text = str(exc)
        if "InvalidCredentials" in name or "Authentication" in name or "401" in text:
            return Result(False, "WinRM rejected the credentials",
                          hint=f"rce login windows_pc again for {device_id}; for local accounts use 'PCNAME\\user' or '.\\user'")
        if "BasicAuthDisabled" in name:
            return Result(False, "WinRM basic auth is disabled on the target", hint="log in again with transport ntlm")
        if "Timeout" in name or "ConnectionError" in name or "ConnectTimeout" in name or "Max retries" in text:
            return Result(False, f"WinRM not reachable ({name})",
                          hint="PC off or WinRM disabled? Try 'wake', or run 'Enable-PSRemoting -Force' on the PC.")
        return Result(False, f"WinRM error {name}: {text[:300]}")

    # ---- SSH mode -----------------------------------------------------------------------
    def _ssh_cmd(self, creds: dict[str, Any], remote: str) -> list[str]:
        from .ssh_host import SSH_BASE_OPTS
        cmd = ["ssh", *SSH_BASE_OPTS]
        if creds.get("port") and str(creds["port"]) != "22":
            cmd += ["-p", str(creds["port"])]
        target = f"{creds['user']}@{self.device.ip}" if creds.get("user") else self.device.ip
        return cmd + [target, "--", remote]

    async def _ssh(self, creds: dict[str, Any], remote: str, timeout: float = 60) -> tuple[int, str, str]:
        return await _run(self._ssh_cmd(creds, remote), timeout)

    async def _exec(self, creds: dict[str, Any], command: str, ps: bool = False, timeout: float = 60) -> tuple[int, str, str]:
        """Dispatch to WinRM or SSH depending on the stored mode. Raises for transport errors."""
        if creds.get("mode") == "ssh":
            remote = f'powershell -NoProfile -NonInteractive -Command "{command}"' if ps else command
            code, out, err = await self._ssh(creds, remote, timeout)
            if code in (255, 127, 124) and not out:
                raise ConnectionError(err.strip() or f"ssh exit {code}")
            return code, out, err
        return await self._winrm(creds, command, ps=ps, timeout=timeout)

    def _transport_error(self, exc: Exception, creds: dict[str, Any]) -> Result:
        if creds.get("mode") == "ssh":
            from .ssh_host import Adapter as Ssh
            return Ssh._ssh_failure(255, str(exc), self.device.id)
        return self._winrm_error(exc, self.device.id)

    # ---- interactive login (user terminal only) ----------------------------------------
    login_per_device = True
    login_intro = ("Windows account for remote commands over WinRM. Windows asks for the password on every call, "
                   "so it is stored in the OS credential store. Leave the password empty to use SSH with keys instead.")
    login_fields = [
        {"name": "username", "label": "Windows user (DOMAIN\\user, PCNAME\\user or user)", "secret": False},
        {"name": "password", "label": "Windows password (empty = SSH with keys)", "secret": True, "optional": True},
        {"name": "transport", "label": "WinRM transport ntlm|basic", "secret": False, "default": "ntlm"},
        {"name": "port", "label": "port (empty = 5985 for WinRM, 22 for SSH)", "secret": False, "optional": True},
    ]

    @classmethod
    def login_with(cls, values: dict[str, str]) -> tuple[bool, str]:
        """Verify with `whoami` and store. `mode` is winrm or ssh; without it a password means WinRM."""
        from ..secrets import get_secret, set_secret
        found = cls.login_device(values)
        if found is None:
            return False, "unknown device id"
        inv, dev = found
        probe = cls(dev, inv)
        mode = values.get("mode") or ("winrm" if values.get("password") else "ssh")
        user = values.get("username", "").strip()
        port = values.get("port", "").strip()
        if not user:
            return False, "the user name is missing"
        if port and not port.isdigit():
            return False, "port must be a number"
        if mode == "ssh":
            creds: dict[str, Any] = {"mode": "ssh", "user": user, "port": int(port or PORTS["ssh"])}
            code, out, err = asyncio.run(probe._ssh(creds, "whoami", timeout=20))
            if code != 0:
                from .ssh_host import Adapter as Ssh
                res = Ssh._ssh_failure(code, err, dev.id)
                return False, f"failed: {res.message}" + (f"  ({res.hint})" if res.hint else "")
        else:
            if cls.dependency_missing():
                return False, "pywinrm is not installed; run: rce setup windows_pc"
            transport = values.get("transport", "").strip().lower() or "ntlm"
            if transport not in ("ntlm", "basic"):
                return False, "transport must be ntlm or basic"
            creds = {"username": user, "password": values.get("password", ""), "transport": transport,
                     "port": int(port or PORTS["winrm"])}
            try:
                code, out, err = asyncio.run(probe._winrm(creds, "whoami"))
            except Exception as exc:
                res = cls._winrm_error(exc, dev.id)
                return False, f"failed: {res.message}" + (f"  ({res.hint})" if res.hint else "")
            if code != 0:
                return False, f"whoami failed with exit code {code}: {err.strip()[:200]}"
        set_secret(probe._login_key(), creds)
        index = get_secret(cls.login_key) or {}
        ids = sorted(set(index.get("devices", [])) | {dev.id})
        set_secret(cls.login_key, {"devices": ids})
        return True, f"ok: {out.strip()}; stored {mode} credentials for {dev.id} in the OS credential store"

    @classmethod
    def login(cls) -> bool:
        """Terminal: looks at the PC's open ports first and offers SSH when WinRM is closed."""
        device = cls.ask_device()
        if device is None:
            return False
        _, dev = cls.login_device({"device": device})
        winrm_open = asyncio.run(port_open(dev.ip, PORTS["winrm"]))
        ssh_open = asyncio.run(port_open(dev.ip, PORTS["ssh"]))
        mode = "winrm"
        if not winrm_open:
            print(f"WinRM (port 5985) is not reachable on {dev.ip}." + (" An SSH server is." if ssh_open else ""))
            choice = input("use [s]sh mode (keys/agent, no password stored) or try [w]inrm anyway? [s/w]: ").strip().lower()
            mode = "ssh" if choice.startswith("s") else "winrm"
        if mode == "ssh":
            values = cls.prompt_credentials([("ssh user", False), ("ssh port (default 22)", False)],
                                            intro="SSH mode: make sure your public key is in the user's authorized_keys on the PC.")
            data = {"device": dev.id, "mode": "ssh", "username": values["ssh user"],
                    "port": values["ssh port (default 22)"]}
            print("verifying with 'ssh ... whoami' ...")
        else:
            if cls.dependency_missing():
                print("pywinrm is not installed; run: rce setup windows_pc")
                return False
            values = cls.prompt_credentials(
                [("username (DOMAIN\\user, PCNAME\\user or user)", False), ("password", True),
                 ("transport ntlm|basic (default ntlm)", False), ("port (default 5985)", False)],
                intro="WinRM needs the password on every call, so it is stored in the OS credential store.")
            data = {"device": dev.id, "mode": "winrm",
                    "username": values["username (DOMAIN\\user, PCNAME\\user or user)"],
                    "password": values["password"], "transport": values["transport ntlm|basic (default ntlm)"],
                    "port": values["port (default 5985)"]}
            print("verifying with WinRM 'whoami' ...")
        ok, message = cls.login_with(data)
        print(message)
        return bool(ok)

    # ---- contract ---------------------------------------------------------------------
    def capabilities(self) -> list[Action]:
        return [
            Action("status", "Ping, open ports (RDP/WinRM/SSH) and logged-in user"),
            Action("wake", "Wake-on-LAN magic packet"),
            Action("shutdown", "Shut down (shutdown /s /t 5)", confirm=True),
            Action("reboot", "Reboot (shutdown /r /t 5)", confirm=True),
            Action("sleep", "Suspend (rundll32 powrprof.dll,SetSuspendState 0,1,0)"),
            Action("lock", "Lock the workstation (via WinRM this reaches session 0 only; use SSH mode or RDP for the console session)"),
            Action("run", "Run a command (cmd.exe; prefix with 'ps:' for PowerShell)", [Arg("command")], confirm=True),
            Action("processes", "Top 15 processes by CPU"),
            Action("uptime", "Seconds since boot"),
        ]

    async def status(self) -> Result:
        alive, rdp, winrm_p, ssh = await asyncio.gather(
            ping(self.device.ip), port_open(self.device.ip, PORTS["rdp"]), port_open(self.device.ip, PORTS["winrm"]),
            port_open(self.device.ip, PORTS["ssh"]))
        open_ports = [p for p, ok in ((PORTS["rdp"], rdp), (PORTS["winrm"], winrm_p), (PORTS["ssh"], ssh)) if ok]
        data: dict[str, Any] = {"ip": self.device.ip, "ping": alive, "open_ports": open_ports,
                                "rdp": rdp, "winrm": winrm_p, "ssh": ssh}
        creds = self._login()
        data["logged_in"] = creds is not None
        if not alive and not open_ports:
            return Result(True, "PC is off or not answering", data, hint="use 'wake' if the PC supports Wake-on-LAN")
        if creds and ((creds.get("mode") == "ssh" and ssh) or (creds.get("mode") != "ssh" and winrm_p)):
            try:
                code, out, _ = await self._exec(creds, PS_USER, ps=True, timeout=WINRM_TIMEOUT + 10)
                data["user"] = (out.strip() or None) if code == 0 else None
                code, out, _ = await self._exec(creds, PS_UPTIME, ps=True, timeout=WINRM_TIMEOUT + 10)
                data["uptime_s"] = int(out.strip()) if code == 0 and out.strip().isdigit() else None
                data["remote"] = "ok"
            except Exception as exc:
                data["remote"] = self._transport_error(exc, creds).message
        return Result(True, "PC is up", data)

    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        if action == "wake":
            from .wol import Adapter as Wol
            return await Wol(self.device, self.inventory).do("wake", [])
        creds = self._login()
        if not creds:
            return self._not_logged_in()
        if creds.get("mode") != "ssh" and self.dependency_missing():
            self.require()
        try:
            if action == "shutdown":
                return await self._fire(creds, "shutdown /s /t 5", "shutdown scheduled in 5 s")
            if action == "reboot":
                return await self._fire(creds, "shutdown /r /t 5", "reboot scheduled in 5 s")
            if action == "sleep":
                return await self._fire(creds, "rundll32.exe powrprof.dll,SetSuspendState 0,1,0", "sleep requested",
                                        hint="If hibernation is enabled on the PC this hibernates instead of sleeping.")
            if action == "lock":
                return await self._fire(creds, "rundll32.exe user32.dll,LockWorkStation", "lock requested",
                                        hint="Over WinRM this only affects the remote session (session 0), not the "
                                             "console session; use SSH mode or 'tsdiscon' via run for the console user.")
            if action == "run":
                if not args:
                    return Result(False, "command required", hint="rce do <pc> run <command ...> --yes   (prefix ps: for PowerShell)")
                command = " ".join(args)
                ps = command.startswith("ps:")
                if ps:
                    command = command[3:].strip()
                code, out, err = await self._exec(creds, command, ps=ps, timeout=130)
                return Result(code == 0, f"exit code {code}", {"command": command, "powershell": ps,
                                                               "stdout": out, "stderr": err, "exit_code": code})
            if action == "processes":
                code, out, err = await self._exec(creds, PS_PROCESSES, ps=True)
                if code != 0:
                    return Result(False, f"Get-Process failed: {err.strip()[:300]}")
                try:
                    procs = json.loads(out) if out.strip() else []
                except json.JSONDecodeError:
                    return Result(True, "top processes by CPU", {"raw": out})
                if isinstance(procs, dict):
                    procs = [procs]
                return Result(True, "top processes by CPU", {"processes": procs})
            if action == "uptime":
                code, out, err = await self._exec(creds, PS_UPTIME, ps=True)
                if code != 0 or not out.strip().isdigit():
                    return Result(False, f"could not read uptime: {err.strip()[:300]}")
                secs = int(out.strip())
                return Result(True, f"up for {secs // 86400}d {secs % 86400 // 3600}h {secs % 3600 // 60}m", {"uptime_s": secs})
        except Exception as exc:
            return self._transport_error(exc, creds)
        return self.unknown_action(action)

    async def _fire(self, creds: dict[str, Any], command: str, message: str, hint: str | None = None) -> Result:
        code, out, err = await self._exec(creds, command, timeout=WINRM_TIMEOUT + 10)
        if code != 0:
            return Result(False, f"'{command}' failed with exit code {code}: {(err or out).strip()[:300]}",
                          hint="the account may lack the right (shutdown needs SeShutdownPrivilege / admin)")
        return Result(True, message, {"command": command, "mode": creds.get("mode", "winrm")}, hint=hint)
