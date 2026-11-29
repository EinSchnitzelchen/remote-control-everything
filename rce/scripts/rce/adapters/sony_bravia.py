"""Sony Bravia via pybravia (Sony REST API + IRCC on port 80).

Authentication is a Pre-Shared Key the user sets on the TV
(Settings > Network > Home Network > IP Control > Authentication = "Normal and Pre-Shared Key").
`rce login sony_bravia` asks which TV and for the PSK, verifies it and stores it in the OS
credential store under "device:<id>:sony_bravia". Nothing is written to devices.json.
"""
from __future__ import annotations

import asyncio
import re

from .base import Action, Arg, BaseAdapter, Result

APPS = {
    "netflix": "netflix", "youtube": "youtube", "prime": "prime video", "primevideo": "prime video",
    "disney": "disney", "disneyplus": "disney", "spotify": "spotify", "plex": "plex", "twitch": "twitch",
}

# Shared vocabulary -> IRCC command names (pybravia.get_command_list keys).
NAV = {
    "home": "Home", "back": "Return", "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "ok": "Confirm", "menu": "ActionMenu", "options": "Options", "exit": "Exit", "info": "Display",
    "channel_up": "ChannelUp", "channel_down": "ChannelDown", "guide": "GGuide",
}

LOGIN_PREFIX = "device:"
LOGIN_SUFFIX = ":sony_bravia"


def _device_login_key(device_id: str) -> str:
    return f"{LOGIN_PREFIX}{device_id}{LOGIN_SUFFIX}"


class Adapter(BaseAdapter):
    name = "sony_bravia"
    setup_hint = "On the TV: Network > Home Network > IP Control: Authentication 'Normal and Pre-Shared Key', Simple IP control on, Remote start on."
    ports = [80]
    label = "Sony Bravia (PSK)"
    extra = "sony_bravia"
    import_check = "pybravia"
    needs_login = True
    # Class-level key is an index of logged-in TVs; the PSK itself lives under device:<id>:sony_bravia.
    login_key = "sony_bravia"
    api_contract = [
        "pybravia:BraviaClient(_, mac)",
        "await pybravia:BraviaClient.connect(psk)",
        "await pybravia:BraviaClient.disconnect()",
        "await pybravia:BraviaClient.get_system_info()",
        "await pybravia:BraviaClient.get_power_status()",
        "await pybravia:BraviaClient.get_volume_info()",
        "await pybravia:BraviaClient.get_playing_info()",
        "await pybravia:BraviaClient.turn_on()",
        "await pybravia:BraviaClient.turn_off()",
        "await pybravia:BraviaClient.volume_level(_)",
        "await pybravia:BraviaClient.volume_up()",
        "await pybravia:BraviaClient.volume_down()",
        "await pybravia:BraviaClient.volume_mute(_)",
        "await pybravia:BraviaClient.get_external_status()",
        "await pybravia:BraviaClient.set_play_content(_)",
        "await pybravia:BraviaClient.get_app_list()",
        "await pybravia:BraviaClient.set_active_app(_)",
        "await pybravia:BraviaClient.get_command_list()",
        "await pybravia:BraviaClient.send_command(_)",
        "await pybravia:BraviaClient.play()",
        "await pybravia:BraviaClient.pause()",
        "await pybravia:BraviaClient.stop()",
        "pybravia:BraviaAuthError",
        "pybravia:BraviaTurnedOff",
        "pybravia:BraviaNotSupported",
    ]

    def __init__(self, device, inventory):
        super().__init__(device, inventory)
        self.device_login_key = _device_login_key(device.id)

    def capabilities(self) -> list[Action]:
        nav = [Action(k, f"Press {v}") for k, v in NAV.items()]
        return [
            Action("status", "Power state, volume, current input / content"),
            Action("on", "Turn on (Wake-on-LAN + REST; needs 'Remote start' enabled)"),
            Action("off", "Turn off (standby)"),
            Action("power", "Toggle power"),
            Action("volume", "Set volume 0-100", [Arg("level")]),
            Action("volume_up", "Volume up a step"), Action("volume_down", "Volume down a step"),
            Action("mute", "Mute"), Action("unmute", "Unmute"),
            Action("input", "Switch input", [Arg("name", "hdmi1 .. hdmi4, or a uri/title from 'inputs'")]),
            Action("inputs", "List external inputs"),
            Action("launch", "Open an app", [Arg("app", "netflix, youtube, prime, disney, spotify ... or an app title/uri")]),
            Action("apps", "List installed apps"),
            Action("key", "Send an IRCC remote command", [Arg("name", "e.g. Home, Return, Confirm, Netflix, Hdmi1 (see 'keys')")]),
            Action("keys", "List IRCC command names the TV supports"),
            Action("play", "Play"), Action("pause", "Pause"), Action("stop", "Stop"),
            *nav,
        ]

    # ---- login ------------------------------------------------------------------------
    @classmethod
    def login(cls) -> bool:
        """Interactive: pick the TV, enter its PSK, verify, store in the OS keyring."""
        from ..inventory import Inventory
        inv = Inventory()
        devices = [d for d in inv.devices.values() if cls.name in (d.adapters or [])] or list(inv.devices.values())
        if not devices:
            print("No devices in the inventory yet. Run 'rce discover' first.")
            return False
        print("Which TV? (enter the id or number)")
        for i, d in enumerate(devices, 1):
            print(f"  {i:>2}  {d.id:<28} {d.ip:<15} {d.name}")
        ref = input("device: ").strip()
        dev = inv.resolve(ref) or (devices[int(ref) - 1] if ref.isdigit() and 0 < int(ref) <= len(devices) else None)
        if dev is None:
            print(f"unknown device '{ref}'")
            return False
        values = cls.prompt_credentials([("psk", True)],
                                        intro="Pre-Shared Key from the TV (Settings > Network > Home Network > "
                                              "IP Control > Pre-Shared Key):")
        psk = values["psk"].strip()
        if not psk:
            print("empty key")
            return False
        try:
            info = asyncio.run(cls._verify(dev.ip, dev.mac, psk))
        except Exception as exc:
            print(f"verification failed: {type(exc).__name__}: {exc}")
            print("Check that IP Control authentication is 'Normal and Pre-Shared Key' and the key matches.")
            return False
        from ..secrets import get_secret, set_secret
        set_secret(_device_login_key(dev.id), {"psk": psk})
        index = (get_secret(cls.login_key) or {}) if cls.login_key else {}
        known = set(index.get("devices", []))
        known.add(dev.id)
        cls.store_login({"devices": sorted(known)})
        print(f"stored key for {dev.name} ({info.get('model', '?')}, {info.get('name', '')})")
        return True

    @classmethod
    async def _verify(cls, ip: str, mac: str | None, psk: str) -> dict:
        from pybravia import BraviaClient
        client = BraviaClient(ip, mac=mac)
        try:
            await asyncio.wait_for(client.connect(psk=psk), 10)
            return await asyncio.wait_for(client.get_system_info(), 10)
        finally:
            await client.disconnect()

    def _psk(self) -> str | None:
        from ..secrets import get_secret
        try:
            data = get_secret(self.device_login_key)
        except Exception:
            return None
        return (data or {}).get("psk")

    def is_paired(self) -> bool:
        return self._psk() is not None

    # ---- connection -------------------------------------------------------------------
    async def _client(self):
        self.require()
        psk = self._psk()
        if psk is None:
            raise PermissionError("no PSK")
        from pybravia import BraviaClient
        client = BraviaClient(self.device.ip, mac=self.device.mac)
        try:
            await asyncio.wait_for(client.connect(psk=psk), 10)
        except BaseException:
            await _quiet_disconnect(client)          # do not leak the aiohttp session of a failed connect
            raise
        return client

    async def _state(self, client) -> dict:
        state: dict = {"on": False}
        try:
            power = await asyncio.wait_for(client.get_power_status(), 6)
            state["power_status"] = power
            state["on"] = power == "active"
        except Exception as exc:
            state["power_status"] = type(exc).__name__
            return state
        if not state["on"]:
            return state
        try:
            vol = await client.get_volume_info()
            state.update(volume=_int(vol.get("volume")), muted=vol.get("mute"), volume_max=_int(vol.get("maxVolume")))
        except Exception:
            pass
        try:
            playing = await client.get_playing_info()
            state.update(source=playing.get("source"), title=playing.get("title"), uri=playing.get("uri"),
                         program=playing.get("programTitle"))
        except Exception:
            pass
        return state

    async def status(self) -> Result:
        try:
            client = await self._client()
        except PermissionError:
            return Result(False, "no Pre-Shared Key stored for this TV", hint="rce login sony_bravia  (user runs this)")
        except Exception as exc:
            return self._error(exc)
        try:
            return Result(True, "ok", await self._state(client))
        finally:
            await client.disconnect()

    # ---- actions ----------------------------------------------------------------------
    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        try:
            client = await self._client()
        except PermissionError:
            return Result(False, "no Pre-Shared Key stored for this TV", hint="rce login sony_bravia  (user runs this)")
        except Exception as exc:
            if action == "on" and self.device.mac:
                from .wol import Adapter as Wol
                res = await Wol(self.device, self.inventory).do("wake", [])
                res.message = "TV not reachable; sent Wake-on-LAN instead. " + res.message
                return res
            return self._error(exc)
        try:
            return await self._run(client, action, args)
        except Exception as exc:
            return self._error(exc)
        finally:
            await client.disconnect()

    async def _run(self, client, action: str, args: list[str]) -> Result:
        if action == "on":
            await client.turn_on()
        elif action == "off":
            await client.turn_off()
        elif action == "power":
            state = await self._state(client)
            if state["on"]:
                await client.turn_off()
            else:
                await client.turn_on()
        elif action == "volume":
            if not args:
                return Result(False, "level 0-100 required")
            await client.volume_level(max(0, min(100, int(float(args[0])))))
        elif action == "volume_up":
            await client.volume_up()
        elif action == "volume_down":
            await client.volume_down()
        elif action == "mute":
            await client.volume_mute(True)
        elif action == "unmute":
            await client.volume_mute(False)
        elif action == "inputs":
            inputs = await client.get_external_status()
            items = [{"uri": i.get("uri"), "title": i.get("title"), "label": i.get("label"),
                      "connected": i.get("connection"), "icon": i.get("icon")} for i in inputs]
            return Result(True, f"{len(items)} inputs", {"inputs": items})
        elif action == "input":
            if not args:
                return Result(False, "input name required", hint="use 'inputs' to list them")
            uri = await self._input_uri(client, args[0])
            if not uri:
                return Result(False, f"unknown input '{args[0]}'", hint="use 'inputs' to list them")
            await client.set_play_content(uri)
        elif action == "apps":
            apps = await client.get_app_list()
            return Result(True, f"{len(apps)} apps", {"apps": [{"title": a.get("title"), "uri": a.get("uri")} for a in apps]})
        elif action == "launch":
            if not args:
                return Result(False, "app required", hint=f"known: {', '.join(sorted(APPS))}")
            uri = await self._app_uri(client, args[0])
            if not uri:
                return Result(False, f"unknown app '{args[0]}'", hint="use 'apps' to list what is installed")
            await client.set_active_app(uri)
        elif action == "keys":
            cmds = await client.get_command_list()
            return Result(True, f"{len(cmds)} commands", {"keys": sorted(cmds)})
        elif action == "key":
            if not args:
                return Result(False, "IRCC command name required", hint="use 'keys' to list them")
            if not await client.send_command(args[0]):
                return Result(False, f"the TV does not know the command '{args[0]}'", hint="use 'keys' to list them")
        elif action in ("play", "pause", "stop"):
            await getattr(client, action)()
        elif action in NAV:
            if not await client.send_command(NAV[action]):
                return Result(False, f"the TV does not support {NAV[action]}")
        else:
            return self.unknown_action(action)
        await asyncio.sleep(0.5)
        return Result(True, f"{action} done", await self._state(client))

    async def _input_uri(self, client, name: str) -> str | None:
        m = re.fullmatch(r"hdmi[ _-]?(\d)", name.lower())
        if m:
            return f"extInput:hdmi?port={m.group(1)}"
        if ":" in name:
            return name
        want = name.lower()
        for i in await client.get_external_status():
            if want in {str(i.get("title", "")).lower(), str(i.get("label", "")).lower()}:
                return i.get("uri")
        return None

    async def _app_uri(self, client, name: str) -> str | None:
        if ":" in name:
            return name
        want = APPS.get(name.lower(), name.lower())
        apps = await client.get_app_list()
        exact = next((a for a in apps if str(a.get("title", "")).lower() == want), None)
        if exact:
            return exact.get("uri")
        partial = next((a for a in apps if want in str(a.get("title", "")).lower()), None)
        return partial.get("uri") if partial else None

    def _error(self, exc: Exception) -> Result:
        name = type(exc).__name__
        if "Auth" in name:
            return Result(False, "the TV rejected the Pre-Shared Key", hint="rce login sony_bravia  (user runs this)")
        if "TurnedOff" in name:
            return Result(False, "the TV is in standby and does not accept this command", hint="try 'on' first")
        if "NotSupported" in name:
            return Result(False, "this TV does not support the Sony REST API", hint="try the androidtv_remote adapter")
        return Result(False, f"cannot reach the TV ({name})",
                      hint="TV off or IP control disabled? Try 'on' (Wake-on-LAN) first.")


async def _quiet_disconnect(client) -> None:
    try:
        await asyncio.wait_for(client.disconnect(), 5)
    except Exception:
        pass


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
