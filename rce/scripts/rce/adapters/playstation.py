"""PlayStation 4 / 5 via the Device Discovery Protocol (DDP, UDP).

Discovery, status and wake need no library: a `SRCH` packet to UDP 987 (PS4) or 9302 (PS5)
is answered with `HTTP/1.1 200 Ok` (on) or `HTTP/1.1 620 Server Standby` (rest mode); a
`WAKEUP` packet carrying a `user-credential` (64 hex chars) wakes a console in rest mode.
The credential is tied to the user's PSN account and is obtained once through
`rce login playstation`, either by pasting it or by letting the PS4 Second Screen app hand it
over to a fake console (pyps4-2ndscreen's credential helper).

Standby (rest mode) needs the full Second Screen session protocol (TCP 997, AES). We use
pyps4-2ndscreen for that on the PS4 after a one-time `link <pin>` with the 8-digit code from
Settings > Mobile App Connection Settings > Add Device. PS5 standby is not available: Sony
replaced Second Screen with Remote Play, which needs a PSN OAuth login that cannot be scripted
sensibly from here.
"""
from __future__ import annotations

import asyncio
import re
import socket
import time
from typing import Any

from .base import Action, Arg, BaseAdapter, MissingDependency, Result

PORTS = {"ps4": 987, "ps5": 9302}
DDP_VERSION = {"ps4": "00020020", "ps5": "00030010"}
STATUS_OK, STATUS_STANDBY = 200, 620
_CRED = re.compile(r"^[0-9a-fA-F]{64}$")
_STATUS_LINE = re.compile(r"HTTP/1\.1 (?P<code>\d+) (?P<status>.*)")


def ddp_message(kind: str, model: str, data: dict[str, str] | None = None) -> bytes:
    msg = f"{kind} * HTTP/1.1\n"
    for key, value in (data or {}).items():
        msg += f"{key}:{value}\n"
    msg += f"device-discovery-protocol-version:{DDP_VERSION[model]}\n"
    return msg.encode()


def parse_response(raw: bytes) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for line in raw.decode(errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        m = _STATUS_LINE.match(line)
        if m:
            data["status_code"] = int(m.group("code"))
            data["status"] = m.group("status")
        elif ":" in line:
            key, value = line.split(":", 1)
            data[key.strip()] = value.strip()
    return data


def ddp_exchange(host: str, model: str, payload: bytes, wait: float = 3.0, port: int | None = None) -> dict[str, Any] | None:
    """Send one DDP packet and return the parsed reply (None when nothing answers). Blocking."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(wait)
        if host.endswith(".255") or host == "255.255.255.255":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.sendto(payload, (host, port or PORTS[model]))
        if wait <= 0:
            return None
        raw, addr = sock.recvfrom(1024)
        data = parse_response(raw)
        data["host-ip"] = addr[0]
        data["model"] = model
        return data
    except (socket.timeout, OSError):
        return None
    finally:
        sock.close()


def ddp_search_all(bcast: str, wait: float = 3.0) -> list[dict[str, Any]]:
    """Broadcast SRCH for both generations and collect every reply. Blocking."""
    found: list[dict[str, Any]] = []
    for model in ("ps4", "ps5"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.settimeout(0.5)
            sock.sendto(ddp_message("SRCH", model), (bcast, PORTS[model]))
            end = time.monotonic() + wait
            while time.monotonic() < end:
                try:
                    raw, addr = sock.recvfrom(1024)
                except socket.timeout:
                    continue
                data = parse_response(raw)
                if "status_code" not in data:
                    continue
                data["host-ip"], data["model"] = addr[0], model
                if not any(f["host-ip"] == addr[0] and f["model"] == model for f in found):
                    found.append(data)
        except OSError:
            pass
        finally:
            sock.close()
    return found


class Adapter(BaseAdapter):
    name = "playstation"
    setup_hint = "Console: Settings > System > Power Saving > Features Available in Rest Mode: 'Stay Connected to the Internet' and 'Enable Turning On PS from Network'."
    ports = [997]
    udp_ports = [987, 9302]
    label = "PlayStation 4/5"
    extra = "playstation"
    import_check = None               # status/wake/discover are pure stdlib; pyps4-2ndscreen only for standby/link
    needs_login = True
    login_key = "playstation"         # index {"devices": [...]}; per console: device:<id>:playstation
    api_contract = [
        "pyps4_2ndscreen.ps4:Ps4Legacy(_, _, device_name)",
        "pyps4_2ndscreen.ps4:Ps4Legacy.login(_)",
        "pyps4_2ndscreen.ps4:Ps4Legacy.standby()",
        "pyps4_2ndscreen.ps4:Ps4Legacy.close()",
        "pyps4_2ndscreen.credential:Credentials(device_name)",
        "pyps4_2ndscreen.credential:Credentials.sock  #instance",
        "pyps4_2ndscreen.credential:Credentials.listen(timeout)",
    ]

    # ---- credentials ------------------------------------------------------------------
    def _login_key(self) -> str:
        return f"device:{self.device.id}:playstation"

    def _login(self) -> dict[str, Any] | None:
        try:
            from ..secrets import get_secret
            return get_secret(self._login_key())
        except Exception:
            return None

    def _not_logged_in(self) -> Result:
        return Result(False, "no PSN credential stored for this console",
                      hint=f"ask the user to log in: the form on this device's page in the phone remote, or in their own terminal: rce login playstation   (device {self.device.id})")

    def _models(self, creds: dict[str, Any] | None = None) -> list[str]:
        """Which generation(s) to talk to: stored at login, guessed from the name, else both."""
        stored = (creds or {}).get("model") or self.creds.get("model")
        if stored in PORTS:
            return [stored]
        text = " ".join(filter(None, (self.device.model, self.device.name, self.device.label))).lower()
        if "ps5" in text or "playstation 5" in text or "playstation5" in text:
            return ["ps5"]
        if "ps4" in text or "playstation 4" in text or "playstation4" in text:
            return ["ps4"]
        return ["ps4", "ps5"]

    async def _probe(self, models: list[str], wait: float = 2.5) -> dict[str, Any] | None:
        loop = asyncio.get_running_loop()
        for model in models:
            reply = await loop.run_in_executor(None, lambda m=model: ddp_exchange(self.device.ip, m, ddp_message("SRCH", m), wait))
            if reply and "status_code" in reply:
                if self.creds.get("model") != model:
                    self.creds["model"] = model
                    self.inventory.save()
                return reply
        return None

    @staticmethod
    def _state(reply: dict[str, Any] | None) -> dict[str, Any]:
        if not reply:
            return {"power": "off_or_unreachable", "status_code": None}
        code = reply.get("status_code")
        power = "on" if code == STATUS_OK else "standby" if code == STATUS_STANDBY else f"unknown({code})"
        return {"power": power, "status_code": code, "status": reply.get("status"), "model": reply.get("model"),
                "host_name": reply.get("host-name"), "host_id": reply.get("host-id"), "host_type": reply.get("host-type"),
                "system_version": reply.get("system-version"), "running_app": reply.get("running-app-name"),
                "running_app_id": reply.get("running-app-titleid")}

    # ---- interactive login (user terminal only) ----------------------------------------
    login_per_device = True
    login_intro = ("The 64-character PSN credential from the PS4 Second Screen app (or from Home Assistant). "
                   "Capturing it from the app needs `rce login playstation` on the PC.")
    login_fields = [
        {"name": "credential", "label": "PSN credential (64 hex characters)", "secret": True},
        {"name": "model", "label": "model ps4|ps5 (empty = detect)", "secret": False, "optional": True},
    ]

    @classmethod
    def login_with(cls, values: dict[str, str]) -> tuple[bool, str]:
        from ..secrets import get_secret, set_secret
        found = cls.login_device(values)
        if found is None:
            return False, "unknown device id"
        inv, dev = found
        model = values.get("model", "").strip().lower()
        if model and model not in PORTS:
            return False, "model must be ps4 or ps5"
        credential = values.get("credential", "").strip()
        if not _CRED.match(credential):
            return False, "that does not look like a credential (64 hex characters)"
        creds: dict[str, Any] = {"credential": credential}
        if model:
            creds["model"] = model
        probe = cls(dev, inv)
        reply = asyncio.run(probe._probe(probe._models(creds)))
        state = cls._state(reply)
        note = f"console answers: {state['power']}" + (
            f" ({state.get('host_name')}, {state.get('model')})" if reply else
            " - stored anyway; wake needs the console in rest mode, not fully off")
        if reply and reply.get("model"):
            creds["model"] = reply["model"]
        set_secret(probe._login_key(), creds)
        index = get_secret(cls.login_key) or {}
        set_secret(cls.login_key, {"devices": sorted(set(index.get("devices", [])) | {dev.id})})
        return True, f"{note}. Credential for {dev.id} stored in the OS credential store"

    @classmethod
    def login(cls) -> bool:
        """Terminal: can also capture the credential from the PS4 Second Screen app."""
        device = cls.ask_device()
        if device is None:
            return False
        model = input("model ps4|ps5 (empty = detect): ").strip().lower()
        if model and model not in PORTS:
            print("model must be ps4 or ps5")
            return False
        print("The 64-character PSN credential comes from the PS4 Second Screen app.\n"
              "  [p] paste a credential you already have (e.g. from Home Assistant or 'ps4-2ndscreen credentials')\n"
              "  [c] capture it now: this PC pretends to be a PS4 on UDP 987; open the PS4 Second Screen app\n"
              "      on your phone (same Wi-Fi) and pick the device named 'rce' (needs pyps4-2ndscreen)")
        choice = input("[p/c]: ").strip().lower()
        if choice.startswith("c"):
            try:
                from pyps4_2ndscreen.credential import Credentials
            except ImportError:
                print("pyps4-2ndscreen is not installed; run: rce setup playstation")
                return False
            helper = Credentials(device_name="rce")
            if helper.sock is None:
                print("could not bind UDP 987 (another app or a PS4 helper is using it); use the paste option")
                return False
            print("waiting up to 120 s for the app ...")
            try:
                credential = helper.listen(timeout=120)
            except Exception as exc:
                print(f"capture failed: {type(exc).__name__}")
                return False
            if not credential:
                print("no credential received")
                return False
        else:
            credential = cls.prompt_credentials([("credential", True)])["credential"].strip()
        ok, message = cls.login_with({"device": device, "credential": credential or "", "model": model})
        print(message)
        return bool(ok)

    # ---- contract ---------------------------------------------------------------------
    def capabilities(self) -> list[Action]:
        return [
            Action("status", "Power state (on / rest mode / off), running title"),
            Action("wake", "Wake from rest mode (DDP WAKEUP with the PSN credential)"),
            Action("standby", "Put a PS4 into rest mode (needs 'link' once; not available for PS5)"),
            Action("link", "One-time PS4 pairing with the 8-digit PIN from Settings > Mobile App Connection Settings > Add Device",
                   [Arg("pin")]),
            Action("discover", "Broadcast DDP search for PS4/PS5 consoles on the LAN"),
        ]

    async def status(self) -> Result:
        reply = await self._probe(self._models(self._login()))
        state = self._state(reply)
        if not reply:
            return Result(True, "console is off or unreachable (fully powered-off consoles do not answer)", state,
                          hint="a console in rest mode answers 620; one that is fully off cannot be woken over the network")
        return Result(True, f"{state.get('host_name') or 'console'} is {state['power']}"
                      + (f", running {state['running_app']}" if state.get("running_app") else ""), state)

    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        if action == "discover":
            return await self._discover()
        creds = self._login()
        if not creds:
            return self._not_logged_in()
        if action == "wake":
            return await self._wake(creds)
        if action in ("standby", "link"):
            return await self._session_action(action, args, creds)
        return self.unknown_action(action)

    async def _discover(self) -> Result:
        import ipaddress
        net = self.inventory.meta.get("network")
        bcast = str(ipaddress.ip_network(net).broadcast_address) if net else "255.255.255.255"
        loop = asyncio.get_running_loop()
        found = await asyncio.wait_for(loop.run_in_executor(None, ddp_search_all, bcast), 15)
        consoles = [{"ip": f["host-ip"], **{k: v for k, v in self._state(f).items() if v is not None}} for f in found]
        return Result(True, f"{len(consoles)} console(s) answered", {"consoles": consoles, "broadcast": bcast})

    async def _wake(self, creds: dict[str, Any]) -> Result:
        models = self._models(creds)
        before = await self._probe(models, wait=1.5)
        if before and before.get("status_code") == STATUS_OK:
            return Result(True, "already on", self._state(before))
        model = before["model"] if before else models[0]
        targets = [model] if before else models
        loop = asyncio.get_running_loop()
        for m in targets:
            payload = ddp_message("WAKEUP", m, {"user-credential": creds["credential"], "client-type": "a", "auth-type": "C"})
            await loop.run_in_executor(None, lambda mm=m, p=payload: ddp_exchange(self.device.ip, mm, p, 0))
        await asyncio.sleep(2)
        after = await self._probe(targets, wait=2)
        state = self._state(after)
        if after and after.get("status_code") == STATUS_OK:
            return Result(True, "console is waking up", state)
        if before is None:
            return Result(False, "wake packet sent, but the console did not answer before or after", state,
                          hint="only rest mode can be woken; if it is fully off, press the console button. "
                               "Make sure 'Stay connected to the internet' is enabled in rest mode settings.")
        return Result(True, "wake packet sent; the console is still booting", state,
                      hint="check 'status' again in a few seconds; a wrong credential is silently ignored by the console")

    async def _session_action(self, action: str, args: list[str], creds: dict[str, Any]) -> Result:
        models = self._models(creds)
        if models == ["ps5"]:
            return Result(False, f"'{action}' is not available for the PS5",
                          hint="PS5 rest mode needs the Remote Play protocol with a PSN OAuth login; use the controller "
                               "or the PS App. 'wake' and 'status' work.")
        try:
            from pyps4_2ndscreen.ps4 import Ps4Legacy
        except ImportError:
            raise MissingDependency("playstation", "pyps4_2ndscreen")
        loop = asyncio.get_running_loop()
        ps4 = Ps4Legacy(self.device.ip, creds["credential"], device_name="rce")
        if action == "link":
            if not args or not re.fullmatch(r"\d{8}", args[0]):
                return Result(False, "8-digit PIN required", hint="PS4: Settings > Mobile App Connection Settings > Add Device")
            try:
                ok = await asyncio.wait_for(loop.run_in_executor(None, lambda: ps4.login(args[0])), 20)
            except Exception as exc:
                return self._session_error(exc)
            finally:
                await loop.run_in_executor(None, ps4.close)
            if ok:
                self.save_creds(linked=True)
            return Result(bool(ok), "linked; 'standby' is available now" if ok else "the PS4 refused the PIN")
        try:
            ok = await asyncio.wait_for(loop.run_in_executor(None, ps4.standby), 25)
        except Exception as exc:
            return self._session_error(exc)
        if not ok:
            return Result(False, "the PS4 did not accept the standby request", hint=f"run 'link <pin>' first (rce do {self.device.id} link 12345678)")
        await asyncio.sleep(2)
        return Result(True, "rest mode requested", self._state(await self._probe(["ps4"], wait=2)))

    def _session_error(self, exc: Exception) -> Result:
        name = type(exc).__name__
        if name == "NotReady":
            return Result(False, "the PS4 is not on", hint="only a running console can be put into rest mode or linked")
        if name == "LoginFailed":
            return Result(False, "the PS4 refused the session login",
                          hint=f"the credential may belong to another account, or the device is not linked yet: rce do {self.device.id} link <pin>")
        return Result(False, f"{name}: {exc}",
                      hint="the console closed the session or is not a PS4; check 'status', then retry (a PS4 needs to be on)")
