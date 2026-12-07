"""Sonos speakers via SoCo (sync library, run in an executor). No pairing.

Transport commands go to the group coordinator when this speaker is grouped, so `pause` on a
satellite pauses the group it is in rather than failing.
"""
from __future__ import annotations

import asyncio
import re

from .base import Action, Arg, BaseAdapter, Result

VOLUME_STEP = 5


class Adapter(BaseAdapter):
    name = "sonos"
    ports = [1400]
    label = "Sonos"
    extra = "sonos"
    import_check = "soco"
    api_contract = [
        "soco:SoCo(_)",
        "soco.core:SoCo.group",
        "soco.core:SoCo.volume",
        "soco.core:SoCo.mute",
        "soco.core:SoCo.player_name",
        "soco.core:SoCo.all_zones",
        "soco.core:SoCo.music_library  #instance",
        "soco.core:SoCo.play()",
        "soco.core:SoCo.pause()",
        "soco.core:SoCo.stop()",
        "soco.core:SoCo.next()",
        "soco.core:SoCo.previous()",
        "soco.core:SoCo.play_uri(_, title)",
        "soco.core:SoCo.play_uri(_, meta, title)",
        "soco.core:SoCo.join(_)",
        "soco.core:SoCo.unjoin()",
        "soco.core:SoCo.partymode()",
        "soco.core:SoCo.set_sleep_timer(_)",
        "soco.core:SoCo.get_sleep_timer()",
        "soco.core:SoCo.get_queue(_, _)",
        "soco.core:SoCo.get_current_transport_info()",
        "soco.core:SoCo.get_current_track_info()",
        "soco.groups:ZoneGroup.coordinator  #instance",
        "soco.groups:ZoneGroup.members  #instance",
        "soco.music_library:MusicLibrary.get_sonos_favorites()",
        "soco.data_structures:DidlFavorite.title  #instance",
        "soco.data_structures:DidlFavorite.reference",
        # DidlFavorite.resource_meta_data exists (it is created from DidlFavorite._translation["resource_meta_data"]),
        # but the contract checker cannot see attributes that are set dynamically, so it has no entry.
        "soco.data_structures:DidlFavorite._translation",
        "soco.data_structures:DidlFavorite.get_uri()",
        "soco.data_structures:DidlObject.resources  #instance",
        "soco.data_structures:DidlResource.uri  #instance",
    ]

    def capabilities(self) -> list[Action]:
        return [
            Action("status", "Playback state, track, volume, group"),
            Action("play", "Play / resume"), Action("pause", "Pause"), Action("stop", "Stop"),
            Action("next", "Next track"), Action("previous", "Previous track"),
            Action("volume", "Set volume 0-100", [Arg("level")]),
            Action("volume_up", f"Volume up {VOLUME_STEP}"), Action("volume_down", f"Volume down {VOLUME_STEP}"),
            Action("mute", "Mute"), Action("unmute", "Unmute"),
            Action("play_url", "Play a stream or file URL", [Arg("url"), Arg("title", required=False)]),
            Action("favorites", "List Sonos favourites"),
            Action("favorite", "Play a Sonos favourite by name", [Arg("name")]),
            Action("group", "Join this speaker to another speaker's group", [Arg("speaker", "device id, IP or room name")]),
            Action("ungroup", "Leave the current group"),
            Action("party", "Party mode: pull every speaker into this one's group"),
            Action("sleep_timer", "Set a sleep timer in minutes (0 cancels)", [Arg("minutes")]),
            Action("queue", "Show the first 20 queue entries"),
        ]

    # ---- helpers ----------------------------------------------------------------------
    def _zone(self):
        self.require()
        import soco
        return soco.SoCo(self.device.ip)

    async def _run(self, fn, *args):
        loop = asyncio.get_running_loop()
        return await asyncio.wait_for(loop.run_in_executor(None, fn, *args), 20)

    @staticmethod
    def _state(zone) -> dict:
        coord = zone.group.coordinator if zone.group else zone
        transport = coord.get_current_transport_info()
        track = coord.get_current_track_info()
        members = [z.player_name for z in zone.group.members] if zone.group else [zone.player_name]
        return {
            "state": transport.get("current_transport_state"), "title": track.get("title"), "artist": track.get("artist"),
            "album": track.get("album"), "position": track.get("position"), "duration": track.get("duration"),
            "uri": track.get("uri"), "volume": zone.volume, "muted": zone.mute, "room": zone.player_name,
            "coordinator": coord.player_name, "group": members,
        }

    def _find_zone(self, zone, ref: str):
        """Resolve another speaker by inventory id/name, IP or Sonos room name."""
        import soco
        dev = self.inventory.resolve(ref)
        if dev is not None and dev.id != self.device.id:
            return soco.SoCo(dev.ip)
        if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ref):
            return soco.SoCo(ref)
        low = ref.lower()
        return next((z for z in zone.all_zones if z.player_name.lower() == low and z is not zone), None)

    async def status(self) -> Result:
        try:
            zone = self._zone()
            return Result(True, "ok", await self._run(self._state, zone))
        except Exception as exc:
            return Result(False, f"cannot reach the speaker ({type(exc).__name__})", hint="is it powered and on the network?")

    # ---- actions ----------------------------------------------------------------------
    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        try:
            zone = self._zone()
            return await self._run(self._do_sync, zone, action, args)
        except Exception as exc:
            return Result(False, f"{type(exc).__name__}: {exc}", hint="is the speaker powered and on the network?")

    def _do_sync(self, zone, action: str, args: list[str]) -> Result:
        coord = zone.group.coordinator if zone.group else zone
        if action in ("play", "pause", "stop", "next", "previous"):
            getattr(coord, action)()
        elif action == "volume":
            if not args:
                return Result(False, "level 0-100 required")
            zone.volume = max(0, min(100, int(float(args[0]))))
        elif action == "volume_up":
            zone.volume = min(100, zone.volume + VOLUME_STEP)
        elif action == "volume_down":
            zone.volume = max(0, zone.volume - VOLUME_STEP)
        elif action == "mute":
            zone.mute = True
        elif action == "unmute":
            zone.mute = False
        elif action == "play_url":
            if not args:
                return Result(False, "url required")
            coord.play_uri(args[0], title=args[1] if len(args) > 1 else "")
        elif action == "favorites":
            favs = zone.music_library.get_sonos_favorites()
            return Result(True, f"{len(favs)} favourites", {"favorites": [f.title for f in favs]})
        elif action == "favorite":
            if not args:
                return Result(False, "favourite name required", hint="use 'favorites' to list them")
            want = " ".join(args).lower()
            favs = list(zone.music_library.get_sonos_favorites())
            fav = next((f for f in favs if f.title.lower() == want), None) or \
                next((f for f in favs if want in f.title.lower()), None)
            if fav is None:
                return Result(False, f"no favourite matches '{' '.join(args)}'",
                              hint="known: " + ", ".join(f.title for f in favs))
            ref = fav.reference
            uri = ref.resources[0].uri if ref.resources else fav.get_uri()
            coord.play_uri(uri, meta=fav.resource_meta_data or "", title=fav.title)
            return Result(True, f"playing favourite '{fav.title}'", self._state(zone))
        elif action == "group":
            if not args:
                return Result(False, "target speaker required", hint="device id, IP or Sonos room name")
            other = self._find_zone(zone, args[0])
            if other is None:
                return Result(False, f"no speaker matches '{args[0]}'",
                              hint="known rooms: " + ", ".join(z.player_name for z in zone.all_zones))
            zone.join(other.group.coordinator if other.group else other)
            return Result(True, f"{zone.player_name} joined {other.player_name}", self._state(zone))
        elif action == "ungroup":
            zone.unjoin()
        elif action == "party":
            zone.partymode()
        elif action == "sleep_timer":
            if not args:
                return Result(False, "minutes required (0 cancels)")
            minutes = int(float(args[0]))
            coord.set_sleep_timer(minutes * 60 if minutes > 0 else None)
            return Result(True, f"sleep timer {'cancelled' if minutes <= 0 else f'set to {minutes} min'}",
                          {"sleep_timer_s": coord.get_sleep_timer()})
        elif action == "queue":
            items = coord.get_queue(0, 20)
            return Result(True, f"{len(items)} of {getattr(items, 'total_matches', len(items))} queue items",
                          {"queue": [{"title": getattr(i, "title", None), "artist": getattr(i, "creator", None),
                                      "album": getattr(i, "album", None)} for i in items]})
        else:
            return self.unknown_action(action)
        return Result(True, f"{action} done", self._state(zone))
