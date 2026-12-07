"""AVM FRITZ!Box via TR-064 (fritzconnection).

TR-064 authenticates every SOAP call with the router user and password, so `rce login fritz`
stores both in the OS keyring under the key "fritz" ({"username", "password", "address"}).
The discovery source `rce.discovery.fritz_tr064` reads the same entry (username/password).
"""
from __future__ import annotations

import asyncio
import re
from typing import Any

from .base import Action, Arg, BaseAdapter, Result

TR064_TIMEOUT = 10
_MAC = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
CALL_TYPES = {1: "incoming", 2: "missed", 3: "outgoing", 9: "active_incoming", 10: "rejected", 11: "active_outgoing"}


def _normalize_mac(mac: str) -> str:
    return mac.strip().lower().replace("-", ":")


class Adapter(BaseAdapter):
    name = "fritz"
    setup_hint = 'FRITZ!Box: Home Network > Network > Network Settings: allow access for applications (TR-064).'
    ports = [49000]
    label = "AVM FRITZ!Box"
    extra = "fritz"
    import_check = "fritzconnection"
    needs_login = True
    login_key = "fritz"
    api_contract = [
        "fritzconnection:FritzConnection(address, user, password, timeout)",
        "fritzconnection:FritzConnection.call_action(_, _)",
        "fritzconnection:FritzConnection.call_action(_, _, NewMACAddress)",
        "fritzconnection:FritzConnection.services",
        "fritzconnection:FritzConnection.system_version",
        "fritzconnection:FritzConnection.reconnect()",
        "fritzconnection:FritzConnection.reboot()",
        "fritzconnection.core.processor:Service.actions",
        "fritzconnection.lib.fritzstatus:FritzStatus(_)",
        "fritzconnection.lib.fritzstatus:FritzStatus.device_uptime",
        "fritzconnection.lib.fritzstatus:FritzStatus.modelname",
        "fritzconnection.lib.fritzstatus:FritzStatus.is_connected",
        "fritzconnection.lib.fritzstatus:FritzStatus.is_linked",
        "fritzconnection.lib.fritzstatus:FritzStatus.connection_uptime",
        "fritzconnection.lib.fritzstatus:FritzStatus.external_ip",
        "fritzconnection.lib.fritzstatus:FritzStatus.external_ipv6",
        "fritzconnection.lib.fritzstatus:FritzStatus.update_available",
        "fritzconnection.lib.fritzhosts:FritzHosts(_)",
        "fritzconnection.lib.fritzhosts:FritzHosts.get_hosts_info()",
        "fritzconnection.lib.fritzwlan:FritzGuestWLAN(_)",
        "fritzconnection.lib.fritzwlan:FritzGuestWLAN.enable()",
        "fritzconnection.lib.fritzwlan:FritzGuestWLAN.disable()",
        "fritzconnection.lib.fritzwlan:FritzGuestWLAN.ssid",
        "fritzconnection.lib.fritzwlan:FritzGuestWLAN.is_enabled",
        "fritzconnection.lib.fritzwlan:FritzGuestWLAN.service",
        "fritzconnection.lib.fritzwlan:FritzWLAN(_, service)",
        "fritzconnection.lib.fritzwlan:FritzWLAN.get_info()",
        "fritzconnection.lib.fritzwlan:FritzWLAN.host_number",
        "fritzconnection.lib.fritzcall:FritzCall(_)",
        "fritzconnection.lib.fritzcall:FritzCall.get_calls(num)",
        "fritzconnection.lib.fritzcall:Call.type",
        "fritzconnection.lib.fritzcall:Call.Type  #instance",
        "fritzconnection.lib.fritzcall:Call.Date  #instance",
        "fritzconnection.lib.fritzcall:Call.Caller  #instance",
        "fritzconnection.lib.fritzcall:Call.Called  #instance",
        "fritzconnection.lib.fritzcall:Call.Name  #instance",
        "fritzconnection.lib.fritzcall:Call.Duration  #instance",
        "fritzconnection.lib.fritzcall:Call.Device  #instance",
    ]

    # ---- connection -------------------------------------------------------------------
    def _address(self, creds: dict[str, Any] | None) -> str:
        return (creds or {}).get("address") or self.device.ip

    def _connection(self, creds: dict[str, Any]):
        self.require()
        from fritzconnection import FritzConnection
        return FritzConnection(address=self._address(creds), user=creds.get("username"),
                               password=creds.get("password"), timeout=TR064_TIMEOUT)

    async def _call(self, fn, *args, timeout: float = TR064_TIMEOUT * 2):
        loop = asyncio.get_running_loop()
        return await asyncio.wait_for(loop.run_in_executor(None, lambda: fn(*args)), timeout)

    def _not_logged_in(self) -> Result:
        return Result(False, "no FRITZ!Box credentials stored",
                      hint="ask the user to log in: the form on this device's page in the phone remote, or in their own terminal: rce login fritz")

    @staticmethod
    def _error(exc: Exception) -> Result:
        name = type(exc).__name__
        if "Authorization" in name or "401" in str(exc):
            return Result(False, "the FRITZ!Box rejected the credentials", hint="rce login fritz (user needs 'FRITZ!Box settings' rights)")
        if "Service" in name or "Action" in name:
            return Result(False, f"this FRITZ!Box does not offer that TR-064 action ({name}: {exc})",
                          hint="enable 'Allow access for applications' under Home Network > Network > Network Settings")
        if "Timeout" in name or "Connection" in name:
            return Result(False, f"cannot reach the FRITZ!Box over TR-064 ({name})",
                          hint="is port 49000 open and 'Allow access for applications' enabled?")
        return Result(False, f"{name}: {exc}",
                      hint="this does not look like a FRITZ!Box answering TR-064 on port 49000; check the device with "
                           "'rce show' and the address stored by 'rce login fritz'")

    # ---- interactive login (user terminal only) ----------------------------------------
    login_intro = ("TR-064 needs the router user and password on every call; both are stored in the OS "
                   "credential store. Create a dedicated user under System > FRITZ!Box Users if you prefer.")
    login_fields = [
        {"name": "address", "label": "FRITZ!Box address (empty = your router)", "secret": False, "optional": True},
        {"name": "username", "label": "FRITZ!Box user", "secret": False, "optional": True},
        {"name": "password", "label": "FRITZ!Box password", "secret": True},
    ]

    @classmethod
    def login_with(cls, values: dict[str, str]) -> tuple[bool, str]:
        if cls.dependency_missing():
            return False, "fritzconnection is not installed; run: rce setup fritz"
        gateway = None
        try:
            from ..netinfo import detect
            gateway = detect().gateway
        except Exception:
            gateway = None
        address = values.get("address", "").strip() or gateway or "fritz.box"
        creds = {"username": values.get("username", "").strip(), "password": values.get("password", ""),
                 "address": address}
        try:
            from fritzconnection import FritzConnection
            fc = FritzConnection(address=address, user=creds["username"], password=creds["password"], timeout=TR064_TIMEOUT)
            info = fc.call_action("DeviceInfo1", "GetInfo")      # first authenticated call
        except Exception as exc:
            res = cls._error(exc)
            return False, f"failed: {res.message}" + (f"  ({res.hint})" if res.hint else "")
        cls.store_login(creds)
        return True, (f"ok: {info.get('NewModelName')} (FRITZ!OS {info.get('NewSoftwareVersion')}); "
                      f"credentials stored in the OS credential store")

    # ---- contract ---------------------------------------------------------------------
    def capabilities(self) -> list[Action]:
        return [
            Action("status", "Model, uptime, WAN state, external IP"),
            Action("hosts", "All hosts the router knows (name, ip, mac, active)"),
            Action("wol", "Wake a LAN host through the router", [Arg("target", "MAC address or rce device id")]),
            Action("guest_wifi", "Switch the guest Wi-Fi", [Arg("state", choices=["on", "off"])]),
            Action("wifi_status", "SSID, enabled state and client count per Wi-Fi network"),
            Action("calls", "Last 10 calls (needs a FRITZ!Box with telephony)"),
            Action("reconnect", "Drop and re-establish the internet connection (new IP)", confirm=True),
            Action("reboot", "Reboot the FRITZ!Box", confirm=True),
        ]

    async def status(self) -> Result:
        creds = self.load_login()
        if not creds:
            return self._not_logged_in()
        try:
            fc = self._connection(creds)
            from fritzconnection.lib.fritzstatus import FritzStatus

            def read():
                fs = FritzStatus(fc)
                up = int(fs.device_uptime)
                data = {"model": fs.modelname, "os_version": fc.system_version,
                        "uptime": f"{up // 86400}d {up % 86400 // 3600}h {up % 3600 // 60}m", "uptime_s": up,
                        "wan_connected": fs.is_connected, "wan_linked": fs.is_linked,
                        "wan_uptime_s": fs.connection_uptime, "external_ip": fs.external_ip}
                try:
                    data["external_ipv6"] = fs.external_ipv6
                except Exception:
                    data["external_ipv6"] = None
                try:
                    data["update_available"] = fs.update_available
                except Exception:
                    pass
                return data
            data = await self._call(read)
        except Exception as exc:
            return self._error(exc)
        return Result(True, f"{data['model']} up {data['uptime']}, WAN {'connected' if data['wan_connected'] else 'down'}", data)

    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        creds = self.load_login()
        if not creds:
            return self._not_logged_in()
        try:
            fc = self._connection(creds)
            if action == "hosts":
                from fritzconnection.lib.fritzhosts import FritzHosts
                entries = await self._call(FritzHosts(fc).get_hosts_info, timeout=40)
                hosts = [{"name": e.get("name"), "ip": e.get("ip"), "mac": _normalize_mac(e["mac"]) if e.get("mac") else None,
                          "active": bool(e.get("status")), "interface": e.get("interface_type")} for e in entries]
                active = sum(1 for h in hosts if h["active"])
                return Result(True, f"{len(hosts)} known hosts, {active} active", {"hosts": hosts})
            if action == "wol":
                return await self._wol(fc, args)
            if action == "guest_wifi":
                if not args or args[0].lower() not in ("on", "off"):
                    return Result(False, "state required: on|off")
                from fritzconnection.lib.fritzwlan import FritzGuestWLAN

                def switch():
                    guest = FritzGuestWLAN(fc)
                    if args[0].lower() == "on":
                        guest.enable()
                    else:
                        guest.disable()
                    return {"ssid": guest.ssid, "enabled": guest.is_enabled, "service_index": guest.service}
                data = await self._call(switch)
                return Result(True, f"guest Wi-Fi '{data['ssid']}' is now {'on' if data['enabled'] else 'off'}", data)
            if action == "wifi_status":
                data = await self._call(lambda: self._wifi_status(fc))
                return Result(True, f"{len(data['networks'])} Wi-Fi networks", data)
            if action == "calls":
                from fritzconnection.lib.fritzcall import FritzCall
                calls = await self._call(lambda: FritzCall(fc).get_calls(num=10), timeout=30)
                out = [{"type": CALL_TYPES.get(c.type, str(c.Type)), "date": c.Date, "caller": c.Caller,
                        "called": c.Called, "name": c.Name, "duration": c.Duration, "device": c.Device} for c in calls]
                return Result(True, f"{len(out)} calls", {"calls": out})
            if action == "reconnect":
                await self._call(fc.reconnect)
                return Result(True, "reconnect requested; the internet connection drops for a few seconds")
            if action == "reboot":
                await self._call(fc.reboot)
                return Result(True, "reboot requested; the router is unavailable for 1-2 minutes")
        except Exception as exc:
            return self._error(exc)
        return self.unknown_action(action)

    # ---- helpers ----------------------------------------------------------------------
    def _wifi_status(self, fc) -> dict[str, Any]:
        from fritzconnection.lib.fritzwlan import FritzGuestWLAN, FritzWLAN
        guest_index = None
        try:
            guest_index = FritzGuestWLAN(fc).service
        except Exception:
            pass
        networks = []
        n = 1
        while f"WLANConfiguration{n}" in fc.services:
            try:
                w = FritzWLAN(fc, service=n)
                info = w.get_info()
                networks.append({"index": n, "ssid": info.get("NewSSID"), "enabled": info.get("NewEnable"),
                                 "status": info.get("NewStatus"), "channel": info.get("NewChannel"),
                                 "standard": info.get("NewStandard"), "clients": w.host_number,
                                 "guest": n == guest_index})
            except Exception as exc:
                networks.append({"index": n, "error": f"{type(exc).__name__}"})
            n += 1
        return {"networks": networks, "guest_index": guest_index}

    async def _wol(self, fc, args: list[str]) -> Result:
        if not args:
            return Result(False, "target required: a MAC address or a device id")
        target = args[0]
        mac = _normalize_mac(target)
        dev = None
        if not _MAC.match(mac):
            dev = self.inventory.resolve(target)
            if dev is None or not dev.mac:
                return Result(False, f"'{target}' is neither a MAC address nor a device with a known MAC")
            mac = _normalize_mac(dev.mac)
        hosts_service = fc.services.get("Hosts1")
        actions = getattr(hosts_service, "actions", {}) if hosts_service else {}
        if "X_AVM-DE_WakeOnLANByMACAddress" in actions:
            await self._call(lambda: fc.call_action("Hosts1", "X_AVM-DE_WakeOnLANByMACAddress", NewMACAddress=mac.upper()))
            return Result(True, f"FRITZ!Box sent a Wake-on-LAN packet to {mac}", {"mac": mac, "via": "tr064"})
        from ..models import Device
        from .wol import Adapter as Wol
        if dev is None:
            dev = Device(id="wol-target", ip="", mac=mac, name=mac, vendor=None, device_class="unknown", label="",
                         adapter="wol", adapters=["wol"], confidence=0, controllable="yes")
        res = await Wol(dev, self.inventory).do("wake", [])
        res.message = "router has no WakeOnLAN action; sent the magic packet from this machine instead. " + res.message
        return res
