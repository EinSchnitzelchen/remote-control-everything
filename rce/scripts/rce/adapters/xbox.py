"""Xbox One / Series via the SmartGlass protocol (xbox-smartglass-core, archived 2021).

Power-on works without any account: a power-on packet carrying the console's Live ID
(Settings > System > Console info) wakes a console that has Instant-on / "Sleep" power mode.
`rce login xbox` stores that Live ID per console in the OS keyring (`device:<id>:xbox`).
Everything else (power off, media keys) needs a SmartGlass connection; since 2019 nearly all
consoles reject anonymous connections and require an Xbox Live XSTS token, which this adapter
does not obtain. `off` therefore tries an anonymous connect and reports the limitation.

The library is unmaintained; every library call is wrapped so an import or runtime failure
degrades to a Result with a hint instead of crashing the registry.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any

from .base import Action, BaseAdapter, Result

_LIVEID = re.compile(r"^F[0-9A-Fa-f]{15}$")
DISCOVER_TIMEOUT = 5


def _load_console():
    """Import the library's Console class. Importing `xbox.sg.protocol` first trips a circular
    import, so always go through `xbox.sg.console`. Returns (Console, error_message)."""
    try:
        from xbox.sg.console import Console
        return Console, None
    except Exception as exc:                         # ImportError, SyntaxError, ... (archived library)
        return None, f"{type(exc).__name__}: {exc}"


async def _close_global_protocol(console_cls) -> None:
    """The library keeps one global UDP endpoint for discovery/power-on; close it so the event
    loop can shut down cleanly."""
    proto = getattr(console_cls, "__protocol__", None)
    if proto is not None:
        try:
            transport = getattr(proto, "transport", None) or getattr(proto, "_transport", None)
            if transport:
                transport.close()
        except Exception:
            pass
        try:
            console_cls.__protocol__ = None
        except Exception:
            pass
        await asyncio.sleep(0)


class Adapter(BaseAdapter):
    name = "xbox"
    setup_hint = "Console: Settings > General > Sleep mode & startup: 'Sleep' (Instant-on), and 'Remote features' enabled."
    udp_ports = [5050]
    label = "Xbox"
    extra = "xbox"
    import_check = "xbox.sg"
    needs_login = True
    login_key = "xbox"                  # index {"devices": [...]}; per console: device:<id>:xbox
    api_contract = [
        "xbox.sg.console:Console.__protocol__",
        "await xbox.sg.console:Console.discover(addr, timeout, tries)",
        "await xbox.sg.console:Console.power_on(_, addr, tries)",
        "await xbox.sg.console:Console.connect()",
        "await xbox.sg.console:Console.wait(_)",
        "await xbox.sg.console:Console.power_off()",
        "await xbox.sg.console:Console.disconnect()",
        "xbox.sg.console:Console.anonymous_connection_allowed",
        "xbox.sg.console:Console.connected",
        "xbox.sg.console:Console.name  #instance",
        "xbox.sg.console:Console.address  #instance",
        "xbox.sg.console:Console.liveid  #instance",
        "xbox.sg.console:Console.uuid  #instance",
        "xbox.sg.console:Console.device_status",
        "xbox.sg.console:Console.connection_state",
        "xbox.sg.console:Console.pairing_state",
    ]

    # ---- credentials ------------------------------------------------------------------
    def _login_key(self) -> str:
        return f"device:{self.device.id}:xbox"

    def _login(self) -> dict[str, Any] | None:
        try:
            from ..secrets import get_secret
            return get_secret(self._login_key())
        except Exception:
            return None

    def _not_logged_in(self) -> Result:
        return Result(False, "no Live ID stored for this console",
                      hint=f"ask the user to run in their own terminal: rce login xbox   (device {self.device.id}; "
                           "the Live ID is under Settings > System > Console info)")

    @staticmethod
    def _console_dict(c) -> dict[str, Any]:
        d = {"name": getattr(c, "name", None), "address": getattr(c, "address", None),
             "liveid": getattr(c, "liveid", None), "uuid": str(getattr(c, "uuid", "")) or None}
        for attr in ("device_status", "connection_state", "pairing_state"):
            v = getattr(c, attr, None)
            d[attr] = getattr(v, "name", None) if v is not None else None
        try:
            d["anonymous_connection_allowed"] = bool(c.anonymous_connection_allowed)
        except Exception:
            d["anonymous_connection_allowed"] = None
        return d

    async def _discover(self, console_cls, addr: str | None) -> list:
        try:
            return await asyncio.wait_for(console_cls.discover(addr=addr, timeout=DISCOVER_TIMEOUT, tries=2),
                                          DISCOVER_TIMEOUT + 5)
        finally:
            await _close_global_protocol(console_cls)

    # ---- interactive login (user terminal only) ----------------------------------------
    @classmethod
    def login(cls) -> bool:
        from ..inventory import Inventory
        from ..secrets import get_secret, set_secret
        inv = Inventory()
        consoles = [d for d in inv.devices.values() if "xbox" in d.adapters] or list(inv.devices.values())
        if not consoles:
            print("no devices in the inventory yet; run 'rce discover' first")
            return False
        print("Consoles:")
        for d in consoles:
            print(f"  {d.id:28} {d.ip:16} {d.name}")
        dev = inv.resolve(input("device id: ").strip())
        if dev is None:
            print("unknown device id")
            return False
        liveid = input("console Live ID (Settings > System > Console info, 16 characters starting with F): ").strip().upper()
        if not _LIVEID.match(liveid):
            print("that does not look like a Live ID (e.g. FD00112233445566)")
            return False
        creds = {"liveid": liveid}
        console_cls, err = _load_console()
        if console_cls is None:
            print(f"xbox-smartglass-core does not import ({err}); storing the Live ID anyway")
        else:
            try:
                found = asyncio.run(cls(dev, inv)._discover(console_cls, dev.ip))
            except Exception as exc:
                found, err = [], f"{type(exc).__name__}: {exc}"
            match = [c for c in found if getattr(c, "liveid", "").upper() == liveid]
            if match:
                print(f"ok: console '{match[0].name}' answered with this Live ID")
            elif found:
                print(f"warning: a console answered at {dev.ip} but with Live ID {found[0].liveid}; storing what you typed")
            else:
                print("the console did not answer discovery (off, or not in Instant-on mode); storing the Live ID anyway")
        set_secret(f"device:{dev.id}:xbox", creds)
        index = get_secret(cls.login_key) or {}
        set_secret(cls.login_key, {"devices": sorted(set(index.get("devices", [])) | {dev.id})})
        print(f"stored the Live ID for {dev.id}")
        return True

    # ---- contract ---------------------------------------------------------------------
    def capabilities(self) -> list[Action]:
        return [
            Action("status", "Discovery reply: on/available, name, Live ID"),
            Action("on", "Power on (needs the Live ID and Instant-on power mode)"),
            Action("off", "Power off (needs a SmartGlass connection; most consoles require an Xbox Live token)"),
            Action("discover", "Broadcast SmartGlass discovery on the LAN"),
        ]

    def _library(self) -> tuple[Any, Result | None]:
        self.require()
        console_cls, err = _load_console()
        if console_cls is None:
            return None, Result(False, f"xbox-smartglass-core is installed but does not import: {err}",
                                hint="the library is archived; try 'rce setup xbox' again or a newer Python-compatible fork")
        return console_cls, None

    async def status(self) -> Result:
        console_cls, err = self._library()
        if err:
            return err
        try:
            found = await self._discover(console_cls, self.device.ip)
        except Exception as exc:
            return Result(False, f"discovery failed: {type(exc).__name__}: {exc}")
        creds = self._login()
        if not found:
            return Result(True, "console does not answer (off, or energy-saving power mode)",
                          {"power": "off_or_unreachable", "logged_in": creds is not None},
                          hint="Instant-on power mode is required for network power-on" if creds else
                               f"rce login xbox for {self.device.id} to enable 'on'")
        info = self._console_dict(found[0])
        info["power"] = "on"
        info["logged_in"] = creds is not None
        if creds and info.get("liveid") and info["liveid"].upper() != creds["liveid"].upper():
            info["liveid_mismatch"] = True
        return Result(True, f"{info.get('name') or 'Xbox'} is on", info)

    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        console_cls, err = self._library()
        if err:
            return err
        if action == "discover":
            try:
                found = await self._discover(console_cls, None)
            except Exception as exc:
                return Result(False, f"discovery failed: {type(exc).__name__}: {exc}")
            return Result(True, f"{len(found)} console(s) answered", {"consoles": [self._console_dict(c) for c in found]})
        creds = self._login()
        if not creds:
            return self._not_logged_in()
        if action == "on":
            try:
                await asyncio.wait_for(console_cls.power_on(creds["liveid"], addr=self.device.ip, tries=3), 20)
            except Exception as exc:
                await _close_global_protocol(console_cls)
                return Result(False, f"power-on packet failed: {type(exc).__name__}: {exc}")
            await _close_global_protocol(console_cls)
            await asyncio.sleep(3)
            try:
                found = await self._discover(console_cls, self.device.ip)
            except Exception:
                found = []
            if found:
                return Result(True, "console is on", {**self._console_dict(found[0]), "power": "on"})
            return Result(True, "power-on packet sent; the console has not answered yet", {"power": "unknown", "liveid": creds["liveid"]},
                          hint="takes 10-20 s from Instant-on; in energy-saving mode the console cannot be woken over the network")
        if action == "off":
            try:
                found = await self._discover(console_cls, self.device.ip)
            except Exception as exc:
                return Result(False, f"discovery failed: {type(exc).__name__}: {exc}")
            if not found:
                return Result(True, "console already off / not answering", {"power": "off_or_unreachable"})
            console = found[0]
            try:
                if not console.anonymous_connection_allowed:
                    return Result(False, "the console does not allow anonymous SmartGlass connections",
                                  {**self._console_dict(console), "power": "on"},
                                  hint="power-off needs an Xbox Live XSTS token (xbox-webapi login), which rce does not "
                                       "implement; use the controller, the Xbox app or voice. 'on' and 'status' work.")
                await asyncio.wait_for(console.connect(), 15)
                await asyncio.wait_for(console.wait(1), 5)
                await asyncio.wait_for(console.power_off(), 10)
            except Exception as exc:
                return Result(False, f"could not power off: {type(exc).__name__}: {exc}",
                              hint="most consoles need an Xbox Live token for this; use the controller or the Xbox app")
            finally:
                try:
                    if console.connected:
                        await console.disconnect()
                except Exception:
                    pass
            return Result(True, "power-off sent", {"power": "off"})
        return self.unknown_action(action)
