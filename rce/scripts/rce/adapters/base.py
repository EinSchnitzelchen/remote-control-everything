"""Common adapter contract.

An adapter wraps one control protocol for one device. The CLI drives it through four verbs:

    capabilities()  -> which actions exist, which need confirmation, what the device supports
    pair(ctx)       -> one-time consent flow (PIN on screen, button press); stores credentials
    do(action,args) -> execute one action, return a Result
    status()        -> cheap state read (power, volume, current app ...)

Everything returns plain data so the CLI can print it as JSON for Claude. Adapters must never
bypass a device's pairing or authentication: if the device says no, we report that.
"""
from __future__ import annotations

import asyncio
import importlib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..inventory import RCE_HOME, Inventory
from ..models import Device

CERTS_DIR = RCE_HOME / "certs"


@dataclass
class Arg:
    name: str
    description: str = ""
    required: bool = True
    choices: list[str] | None = None


@dataclass
class Action:
    name: str
    description: str
    args: list[Arg] = field(default_factory=list)
    confirm: bool = False          # Claude must ask the user before running (shutdown, run ...)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Result:
    ok: bool
    message: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    hint: str | None = None        # what to do next when ok is False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PairContext:
    """Handed to pair(). `get_pin()` waits until the user supplied a code or times out."""

    get_pin: Callable[[str], Awaitable[str | None]]       # prompt -> pin (None = timeout)
    report: Callable[[str, str], None]                    # (state, message) -> status file
    timeout: float = 120.0


class MissingDependency(RuntimeError):
    def __init__(self, extra: str, package: str):
        super().__init__(f"adapter needs package '{package}' (install group '{extra}')")
        self.extra = extra
        self.package = package


class BaseAdapter:
    name: str = "base"
    label: str = "Base adapter"
    extra: str | None = None          # requirements-<extra>.txt to install on demand
    import_check: str | None = None   # module that must import for the adapter to work
    needs_pairing: bool = False
    needs_login: bool = False
    login_key: str | None = None      # secrets key for `rce login <adapter>`
    # Library symbols this adapter relies on, in the syntax of rce/contract.py. Checked against
    # the installed library by tests/test_contracts.py and by `rce doctor --deep`.
    api_contract: list[str] = []
    # verified  = worked on a real device (say which in a comment)
    # replay    = end-to-end against a simulator fed with traffic recorded from a real device
    # simulated = end-to-end against a simulator written from the vendor's protocol documentation
    # mock      = unit tests with a mocked library only
    maturity: str = "mock"
    # TCP / UDP ports this protocol uses on the device (diagnosis and conformance tests read them)
    ports: list[int] = []
    udp_ports: list[int] = []
    # What must be switched on in the device's own settings for this protocol to answer, if anything
    setup_hint: str | None = None
    # Cloud use, declared as described in rce/cloud.py. None = everything stays in the local network.
    cloud: dict[str, Any] | None = None
    # The user may only have their phone at hand, so every login is offered as a form in the phone
    # remote as well. False is the escape hatch for a flow that cannot be a form.
    login_on_phone: bool = True
    # Name of the separate Python environment the adapter's library lives in (rce/sidecar.py), if any.
    sidecar: str | None = None

    def __init__(self, device: Device, inventory: Inventory):
        self.device = device
        self.inventory = inventory

    # Set by rce.runtime for adapters that live in the phone-remote server: the instance is reused
    # for many calls, may keep its connection open between them, and must release it in close().
    persistent: bool = False
    # True when the adapter talks over ONE connection that status and actions must share.
    session_bound: bool = False

    async def close(self) -> None:
        """Release whatever a persistent instance kept open. Called when the device has been idle."""

    def device_ports(self) -> list[int]:
        """TCP ports to expect open on THIS device. Defaults to the protocol's ports; adapters whose
        port is announced per device (mDNS) override it."""
        return list(self.ports)

    # ---- credentials ------------------------------------------------------------------
    @property
    def creds(self) -> dict[str, Any]:
        return self.device.extra.setdefault("creds", {}).setdefault(self.name, {})

    def save_creds(self, **values: Any) -> None:
        self.creds.update(values)
        self.device.paired = True
        self.inventory.devices[self.device.id] = self.device
        self.inventory.save()

    def is_paired(self) -> bool:
        return bool(self.creds) if self.needs_pairing else True

    def cert_paths(self) -> tuple[Path, Path]:
        CERTS_DIR.mkdir(parents=True, exist_ok=True)
        base = CERTS_DIR / f"{self.device.id}-{self.name}"
        return base.with_suffix(".cert.pem"), base.with_suffix(".key.pem")

    # ---- dependencies -----------------------------------------------------------------
    @classmethod
    def dependency_missing(cls) -> str | None:
        if not cls.import_check:
            return None
        try:
            importlib.import_module(cls.import_check)
            return None
        except ImportError:
            return cls.import_check

    def require(self) -> None:
        missing = self.dependency_missing()
        if missing:
            raise MissingDependency(self.extra or self.name, missing)

    # ---- interactive login (runs in the USER's terminal only) --------------------------
    @classmethod
    def prompt_credentials(cls, fields: list[tuple[str, bool]], intro: str = "") -> dict[str, str]:
        """Ask for credentials on the terminal. `fields` = [(name, is_secret), ...].
        Secret fields use getpass so they never echo. Only call from a TTY (rce login checks)."""
        import getpass
        if intro:
            print(intro)
        values: dict[str, str] = {}
        for name, secret in fields:
            prompt = f"{name}: "
            values[name] = getpass.getpass(prompt) if secret else input(prompt)
        return values

    @classmethod
    def store_login(cls, data: dict[str, Any]) -> None:
        from ..secrets import set_secret
        if not cls.login_key:
            raise RuntimeError(f"{cls.name} has no login_key")
        set_secret(cls.login_key, data)

    @classmethod
    def load_login(cls) -> dict[str, Any] | None:
        from ..secrets import get_secret
        return get_secret(cls.login_key) if cls.login_key else None

    def effective_login_key(self) -> str | None:
        """Per-device adapters (WinRM, SSH, PSK TVs ...) override `_login_key()` to return
        e.g. f"device:{self.device.id}:windows"; account-wide adapters keep the class key."""
        custom = getattr(self, "_login_key", None)
        if callable(custom):
            try:
                return custom()
            except Exception:
                return self.login_key
        for attr in ("secret_key", "device_login_key"):   # per-device adapters set one of these
            value = getattr(self, attr, None)
            if isinstance(value, str) and value:
                return value
        return self.login_key

    def is_logged_in(self) -> bool:
        """True when no login is needed or the credentials for THIS device/account exist."""
        if not self.needs_login:
            return True
        key = self.effective_login_key()
        if not key:
            return False
        try:
            from ..secrets import get_secret
            return get_secret(key) is not None
        except Exception:
            return False

    # Adapters that need an account or device password declare `login_fields` and implement
    # `login_with(values)`; the default `login()` prompts for those fields on a terminal, and the
    # phone remote renders them as a form. Store tokens / local keys, never passwords that are
    # not needed again. Adapters may still override login() for fully custom flows.
    login_fields: list[dict[str, Any]] = []     # [{"name", "label", "secret": bool, "default": str}]

    @classmethod
    def login_with(cls, values: dict[str, str]) -> tuple[bool, str]:
        raise NotImplementedError(f"{cls.name} has no non-interactive login")

    @classmethod
    def login(cls) -> bool:
        if not cls.login_fields:
            print(f"adapter '{cls.name}' has no login step")
            return False
        values = cls.prompt_credentials(
            [(f["label"] + (f" (default {f['default']})" if f.get("default") else ""), bool(f.get("secret")))
             for f in cls.login_fields])
        by_name = {}
        for f, (label, raw) in zip(cls.login_fields, values.items()):
            by_name[f["name"]] = raw.strip() or f.get("default", "")
        ok, message = cls.login_with(by_name)
        print(message)
        return ok

    # ---- contract ---------------------------------------------------------------------
    def capabilities(self) -> list[Action]:
        raise NotImplementedError

    async def status(self) -> Result:
        return Result(True, "no status available", {})

    async def pair(self, ctx: PairContext) -> Result:
        return Result(True, "no pairing needed")

    async def do(self, action: str, args: list[str]) -> Result:
        raise NotImplementedError

    # ---- helpers ----------------------------------------------------------------------
    def action(self, name: str) -> Action | None:
        return next((a for a in self.capabilities() if a.name == name), None)

    def unknown_action(self, action: str) -> Result:
        names = ", ".join(a.name for a in self.capabilities())
        return Result(False, f"unknown action '{action}'", hint=f"available: {names}")

    @staticmethod
    def run(coro):
        return asyncio.run(coro)
