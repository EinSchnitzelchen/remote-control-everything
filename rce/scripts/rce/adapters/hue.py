"""Philips Hue bridge via aiohue (CLIP v2, falls back to the v1 API on old bridges).

Pairing: the user presses the round link button on the bridge, `pair` polls `create_app_key`
until the bridge hands out an app key. The key is stored in ~/.rce/devices.json.
"""
from __future__ import annotations

import asyncio
import re
import time

from .base import Action, Arg, BaseAdapter, PairContext, Result

# Common colour names -> RGB hex. Shared with the tasmota and kasa adapters.
COLOR_NAMES = {
    "red": "FF0000", "green": "00FF00", "blue": "0000FF", "yellow": "FFFF00", "orange": "FFA500",
    "purple": "800080", "violet": "8A2BE2", "magenta": "FF00FF", "pink": "FFC0CB", "cyan": "00FFFF",
    "turquoise": "40E0D0", "teal": "008080", "lime": "32CD32", "white": "FFFFFF", "gold": "FFD700",
    "amber": "FFBF00", "lavender": "E6E6FA", "peach": "FFDAB9", "salmon": "FA8072", "indigo": "4B0082",
}
# White shades -> colour temperature in Kelvin.
WHITE_NAMES = {"warm": 2700, "warmwhite": 2700, "candle": 2200, "soft": 3000, "neutral": 4000,
               "cool": 5000, "coolwhite": 5000, "daylight": 6500, "cold": 6500}
_HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")


def parse_color(text: str) -> tuple[int, int, int] | None:
    """'red' or '#ff8800' -> (r, g, b); None when not a colour."""
    key = text.lower().replace(" ", "").replace("_", "")
    hexval = COLOR_NAMES.get(key)
    if hexval is None:
        m = _HEX.match(text)
        if not m:
            return None
        hexval = m.group(1)
    return int(hexval[0:2], 16), int(hexval[2:4], 16), int(hexval[4:6], 16)


def parse_kelvin(text: str) -> int | None:
    key = text.lower().replace(" ", "").replace("_", "")
    if key in WHITE_NAMES:
        return WHITE_NAMES[key]
    try:
        k = int(float(text.rstrip("kK")))
    except ValueError:
        return None
    return k if 1000 <= k <= 10000 else None


def rgb_to_xy(r: int, g: int, b: int) -> tuple[float, float]:
    """sRGB -> CIE 1931 xy (Hue's colour space; gamut clipping is done by the bridge)."""
    def lin(c: float) -> float:
        c /= 255.0
        return ((c + 0.055) / 1.055) ** 2.4 if c > 0.04045 else c / 12.92
    rl, gl, bl = lin(r), lin(g), lin(b)
    x = rl * 0.664511 + gl * 0.154324 + bl * 0.162028
    y = rl * 0.283881 + gl * 0.668433 + bl * 0.047685
    z = rl * 0.000088 + gl * 0.072310 + bl * 0.986039
    total = x + y + z
    if total == 0:
        return 0.3127, 0.3290
    return round(x / total, 4), round(y / total, 4)


def kelvin_to_mirek(kelvin: int) -> int:
    return max(153, min(500, round(1_000_000 / kelvin)))


class Adapter(BaseAdapter):
    name = "hue"
    ports = [80, 443]
    label = "Philips Hue bridge"
    extra = "hue"
    import_check = "aiohue"
    needs_pairing = True
    api_contract = [
        "await aiohue:create_app_key(_, _)",
        "aiohue:LinkButtonNotPressed",
        "aiohue:HueBridgeV2(_, _)",
        "await aiohue:HueBridgeV2.fetch_full_state()",
        "await aiohue:HueBridgeV2.close()",
        "aiohue:HueBridgeV2.lights",
        "aiohue:HueBridgeV2.groups",
        "aiohue:HueBridgeV2.scenes",
        "aiohue.v2.controllers.lights:LightsController.items",
        "await aiohue.v2.controllers.lights:LightsController.set_state(_, on, brightness, color_xy, color_temp)",
        "aiohue.v2.controllers.groups:GroupsController.room  #instance",
        "aiohue.v2.controllers.groups:GroupsController.zone  #instance",
        "aiohue.v2.controllers.groups:GroupsController.grouped_light  #instance",
        "aiohue.v2.controllers.groups:GroupsController.get(_)",
        "aiohue.v2.controllers.groups:RoomController.items",
        "aiohue.v2.controllers.groups:RoomController.get_lights(_)",
        "aiohue.v2.controllers.groups:ZoneController.items",
        "aiohue.v2.controllers.groups:ZoneController.get_lights(_)",
        "aiohue.v2.controllers.groups:GroupedLightController.items",
        "aiohue.v2.controllers.groups:GroupedLightController.get(_)",
        "await aiohue.v2.controllers.groups:GroupedLightController.set_state(_, on, brightness, color_xy, color_temp)",
        "await aiohue.v2.controllers.scenes:ScenesController.recall(_)",
        "aiohue.v2.controllers.scenes:ScenesController.items",
        "aiohue.v2.models.light:Light.id",
        "aiohue.v2.models.light:Light.metadata",
        "aiohue.v2.models.light:Light.on",
        "aiohue.v2.models.light:Light.dimming",
        "aiohue.v2.models.light:Light.color",
        "aiohue.v2.models.light:Light.color_temperature",
        "aiohue.v2.models.feature:OnFeature.on",
        "aiohue.v2.models.feature:DimmingFeatureBase.brightness",
        "aiohue.v2.models.room:Room.id",
        "aiohue.v2.models.room:Room.metadata",
        "aiohue.v2.models.room:Room.type",
        "aiohue.v2.models.room:Room.grouped_light",
        "aiohue.v2.models.grouped_light:GroupedLight.id",
        "aiohue.v2.models.grouped_light:GroupedLight.on",
        "aiohue.v2.models.grouped_light:GroupedLight.owner",
        "aiohue.v2.models.resource:ResourceIdentifier.rtype",
        "aiohue.v2.models.resource:ResourceIdentifier.rid",
        "aiohue.v2.models.scene:Scene.id",
        "aiohue.v2.models.scene:Scene.metadata",
        "aiohue.v2.models.scene:Scene.group",
        "aiohue:HueBridgeV1(_, _)",
        "await aiohue:HueBridgeV1.initialize()",
        "await aiohue:HueBridgeV1.close()",
        "aiohue:HueBridgeV1.lights",
        "aiohue:HueBridgeV1.groups",
        "aiohue:HueBridgeV1.scenes",
        "aiohue.v1.lights:Light.name",
        "aiohue.v1.lights:Light.state",
        "await aiohue.v1.lights:Light.set_state(on, bri, xy, ct)",
        "aiohue.v1.groups:Group.name",
        "aiohue.v1.groups:Group.type",
        "aiohue.v1.groups:Group.state",
        "aiohue.v1.groups:Group.lights",
        "await aiohue.v1.groups:Group.set_action(on, bri, xy, ct, scene)",
        "aiohue.v1.scenes:Scene.name",
    ]

    def capabilities(self) -> list[Action]:
        target = Arg("target", "light name/id, room name or 'all' (default all)", required=False)
        return [
            Action("status", "Light count and how many are on"),
            Action("lights", "List lights with id, name, on, brightness"),
            Action("rooms", "List rooms and zones"),
            Action("scenes", "List scenes"),
            Action("on", "Turn on a light, a room or everything", [target]),
            Action("off", "Turn off a light, a room or everything", [target]),
            Action("brightness", "Set brightness 0-100", [Arg("level"), target]),
            Action("color", "Set colour by name or #hex", [Arg("color", "red, blue, ... or #ff8800"), target]),
            Action("temperature", "Set white colour temperature", [Arg("kelvin", "2200-6500, warm, neutral, cool"), target]),
            Action("scene", "Activate a scene by name", [Arg("scene")]),
        ]

    # ---- pairing ----------------------------------------------------------------------
    async def pair(self, ctx: PairContext) -> Result:
        self.require()
        from aiohue import LinkButtonNotPressed, create_app_key
        ctx.report("waiting_confirm", "Press the round link button on the Hue bridge")
        deadline = time.monotonic() + min(90.0, ctx.timeout)
        last_error = ""
        while time.monotonic() < deadline:
            try:
                app_key = await asyncio.wait_for(create_app_key(self.device.ip, "rce#claude"), 10)
            except LinkButtonNotPressed:
                await asyncio.sleep(2)
                continue
            except asyncio.TimeoutError:
                last_error = "bridge did not answer"
                await asyncio.sleep(2)
                continue
            except Exception as exc:
                return Result(False, f"pairing failed: {type(exc).__name__}: {exc}",
                              hint="Is this really a Hue bridge and is it reachable over HTTP?")
            api_version = await self._probe_version()
            self.save_creds(app_key=app_key, api_version=api_version)
            return Result(True, "paired with the Hue bridge", {"api_version": api_version})
        return Result(False, "link button was not pressed in time" + (f" ({last_error})" if last_error else ""),
                      hint=f"press the button on the bridge, then run: rce pair {self.device.id}")

    async def _probe_version(self) -> int:
        """2 when the bridge speaks CLIP v2 (/clip/v2 answers 401/403 without a key), else 1."""
        try:
            import httpx
            async with httpx.AsyncClient(timeout=5, verify=False) as client:
                r = await client.get(f"https://{self.device.ip}/clip/v2/resource")
            return 2 if r.status_code in (200, 401, 403) else 1
        except Exception:
            return 2

    # ---- connection -------------------------------------------------------------------
    async def _bridge(self):
        if not self.is_paired():
            raise PermissionError("not paired")
        self.require()
        version = self.creds.get("api_version") or 2
        if version == 2:
            from aiohue import HueBridgeV2
            bridge = HueBridgeV2(self.device.ip, self.creds["app_key"])
            connect = bridge.fetch_full_state()                       # no event stream needed
        else:
            from aiohue import HueBridgeV1
            bridge = HueBridgeV1(self.device.ip, self.creds["app_key"])
            connect = bridge.initialize()
        try:
            await asyncio.wait_for(connect, 10)
        except BaseException:
            await self._close(bridge)                                 # do not leak the HTTP session
            raise
        return bridge

    @staticmethod
    async def _close(bridge) -> None:
        try:
            await asyncio.wait_for(bridge.close(), 5)
        except Exception:
            pass

    def _not_paired(self) -> Result:
        return Result(False, "not paired with the bridge", hint=f"rce pair {self.device.id}")

    def _auth_error(self, exc: Exception) -> Result:
        name = type(exc).__name__
        if "Unauthorized" in name:
            return Result(False, "the bridge no longer accepts our app key", hint=f"rce pair {self.device.id} --force")
        detail = f"{name}: {exc}" if str(exc) else name
        return Result(False, f"cannot reach the bridge ({detail})",
                      hint="check that the bridge is powered, on the same network and that its IP has not changed (rce scan)")

    # ---- actions ----------------------------------------------------------------------
    async def status(self) -> Result:
        try:
            bridge = await self._bridge()
        except PermissionError:
            return self._not_paired()
        except Exception as exc:
            return self._auth_error(exc)
        try:
            lights = self._lights(bridge)
            on = [l for l in lights if l["on"]]
            return Result(True, f"{len(on)} of {len(lights)} lights on",
                          {"lights": len(lights), "on": len(on), "on_names": [l["name"] for l in on],
                           "rooms": len(self._rooms(bridge)), "api_version": self.creds.get("api_version", 2)})
        finally:
            await self._close(bridge)

    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        try:
            bridge = await self._bridge()
        except PermissionError:
            return self._not_paired()
        except Exception as exc:
            return self._auth_error(exc)
        try:
            return await self._do(bridge, action, args)
        finally:
            await self._close(bridge)

    async def _do(self, bridge, action: str, args: list[str]) -> Result:
        if action == "lights":
            return Result(True, "ok", {"lights": self._lights(bridge)})
        if action == "rooms":
            return Result(True, "ok", {"rooms": self._rooms(bridge)})
        if action == "scenes":
            return Result(True, "ok", {"scenes": self._scenes(bridge)})
        if action == "scene":
            if not args:
                return Result(False, "scene name required", hint=f"known: {', '.join(s['name'] for s in self._scenes(bridge))}")
            wanted = " ".join(args).lower()
            scene = next((s for s in self._scenes(bridge) if s["name"].lower() == wanted or s["id"] == wanted), None) \
                or next((s for s in self._scenes(bridge) if wanted in s["name"].lower()), None)
            if scene is None:
                return Result(False, f"no scene named '{wanted}'", hint=f"known: {', '.join(s['name'] for s in self._scenes(bridge))}")
            await self._recall_scene(bridge, scene["id"])
            return Result(True, f"scene '{scene['name']}' activated", {"scene": scene})

        # the remaining actions take [value] [target]
        state: dict = {}
        target_args = args
        if action == "on":
            state["on"] = True
        elif action == "off":
            state["on"] = False
        elif action == "brightness":
            if not args:
                return Result(False, "level 0-100 required")
            try:
                level = max(0, min(100, float(args[0])))
            except ValueError:
                return Result(False, f"'{args[0]}' is not a brightness 0-100")
            state["brightness"] = level
            state["on"] = level > 0
            target_args = args[1:]
        elif action == "color":
            if not args:
                return Result(False, "colour required", hint=f"names: {', '.join(sorted(COLOR_NAMES))} or #rrggbb")
            kelvin = parse_kelvin(args[0]) if args[0].lower() in WHITE_NAMES else None
            rgb = parse_color(args[0])
            if kelvin:
                state["color_temp"] = kelvin_to_mirek(kelvin)
            elif rgb:
                state["color_xy"] = rgb_to_xy(*rgb)
            else:
                return Result(False, f"unknown colour '{args[0]}'", hint=f"names: {', '.join(sorted(COLOR_NAMES))} or #rrggbb")
            state["on"] = True
            target_args = args[1:]
        elif action == "temperature":
            if not args:
                return Result(False, "kelvin or warm/neutral/cool required")
            kelvin = parse_kelvin(args[0])
            if kelvin is None:
                return Result(False, f"'{args[0]}' is not a colour temperature", hint="use 2200-6500 or warm/neutral/cool")
            state["color_temp"] = kelvin_to_mirek(kelvin)
            state["on"] = True
            target_args = args[1:]
        else:
            return self.unknown_action(action)

        target = " ".join(target_args).strip() or "all"
        resolved = self._resolve_target(bridge, target)
        if resolved is None:
            names = [l["name"] for l in self._lights(bridge)] + [r["name"] for r in self._rooms(bridge)]
            return Result(False, f"no light or room called '{target}'", hint=f"known: {', '.join(names)}")
        kind, obj_id, label = resolved
        await asyncio.wait_for(self._set_state(bridge, kind, obj_id, state), 10)
        await asyncio.sleep(0.3)
        return Result(True, f"{action} -> {label}", {"target": label, "kind": kind, "set": state})

    # ---- version-neutral helpers ------------------------------------------------------
    def _is_v2(self, bridge) -> bool:
        return (self.creds.get("api_version") or 2) == 2

    def _lights(self, bridge) -> list[dict]:
        out = []
        if self._is_v2(bridge):
            for light in bridge.lights.items:
                bri = light.dimming.brightness if light.dimming else None
                out.append({"id": light.id, "name": light.metadata.name, "on": bool(light.on.on),
                            "brightness": round(bri) if bri is not None else None,
                            "supports_color": bool(light.color), "supports_temperature": bool(light.color_temperature)})
        else:
            for light_id in bridge.lights:                      # v1 APIItems iterates ids
                light = bridge.lights[light_id]
                st = light.state or {}
                bri = st.get("bri")
                out.append({"id": str(light_id), "name": light.name, "on": bool(st.get("on")),
                            "brightness": round(bri / 254 * 100) if bri is not None else None,
                            "supports_color": "xy" in st, "supports_temperature": "ct" in st})
        return out

    def _rooms(self, bridge) -> list[dict]:
        out = []
        if self._is_v2(bridge):
            for group in list(bridge.groups.room.items) + list(bridge.groups.zone.items):
                gl = bridge.groups.grouped_light.get(group.grouped_light) if group.grouped_light else None
                lights = [l.metadata.name for l in bridge.groups.room.get_lights(group.id)] \
                    if group.type.value == "room" else [l.metadata.name for l in bridge.groups.zone.get_lights(group.id)]
                out.append({"id": group.id, "name": group.metadata.name, "type": group.type.value,
                            "on": bool(gl.on.on) if gl and gl.on else None, "lights": lights})
        else:
            for gid in bridge.groups:
                group = bridge.groups[gid]
                if str(gid) == "0":
                    continue
                out.append({"id": str(gid), "name": group.name, "type": (group.type or "room").lower(),
                            "on": bool((group.state or {}).get("any_on")), "lights": list(group.lights or [])})
        return out

    def _scenes(self, bridge) -> list[dict]:
        out = []
        if self._is_v2(bridge):
            for scene in bridge.scenes.items:
                group = getattr(scene, "group", None)
                room = bridge.groups.get(group.rid) if group else None
                out.append({"id": scene.id, "name": scene.metadata.name,
                            "room": room.metadata.name if room is not None and hasattr(room, "metadata") else None})
        else:
            for sid in bridge.scenes:
                out.append({"id": str(sid), "name": bridge.scenes[sid].name, "room": None})
        return out

    async def _recall_scene(self, bridge, scene_id: str) -> None:
        if self._is_v2(bridge):
            await asyncio.wait_for(bridge.scenes.recall(scene_id), 10)
        else:
            await asyncio.wait_for(bridge.groups["0"].set_action(scene=scene_id), 10)

    def _resolve_target(self, bridge, target: str) -> tuple[str, str, str] | None:
        """-> ("all" | "group" | "light", id, label)"""
        low = target.lower()
        if low in ("all", "everything", "*"):
            if self._is_v2(bridge):
                home = next((gl for gl in bridge.groups.grouped_light.items
                             if gl.owner and gl.owner.rtype.value == "bridge_home"), None)
                return ("group", home.id, "all lights") if home else None
            return "group", "0", "all lights"
        rooms = self._rooms(bridge)
        lights = self._lights(bridge)
        for pool, kind in ((rooms, "group"), (lights, "light")):
            hit = next((x for x in pool if x["name"].lower() == low or x["id"].lower() == low), None)
            if hit:
                return kind, hit["id"], hit["name"]
        for pool, kind in ((rooms, "group"), (lights, "light")):
            hit = next((x for x in pool if low in x["name"].lower()), None)
            if hit:
                return kind, hit["id"], hit["name"]
        return None

    async def _set_state(self, bridge, kind: str, obj_id: str, state: dict) -> None:
        if self._is_v2(bridge):
            if kind == "light":
                await bridge.lights.set_state(obj_id, **state)
            else:
                group = bridge.groups.get(obj_id)
                gl_id = obj_id
                if group is not None and getattr(group, "grouped_light", None):
                    gl_id = group.grouped_light
                await bridge.groups.grouped_light.set_state(gl_id, **state)
            return
        payload: dict = {}
        if "on" in state:
            payload["on"] = state["on"]
        if "brightness" in state:
            payload["bri"] = max(1, round(state["brightness"] / 100 * 254))
        if "color_xy" in state:
            payload["xy"] = list(state["color_xy"])
        if "color_temp" in state:
            payload["ct"] = state["color_temp"]
        if kind == "light":
            await bridge.lights[obj_id].set_state(**payload)
        else:
            await bridge.groups[obj_id].set_action(**payload)
