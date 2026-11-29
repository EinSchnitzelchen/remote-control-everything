"""Generic DLNA / UPnP MediaRenderer via async_upnp_client's DmrDevice profile. No pairing.

The adapter needs the device description URL. It takes `extra["ssdp_location"]` when the scanner
recorded one, otherwise it sends a unicast SSDP M-SEARCH to <ip>:1900 and reads LOCATION; the
answer is cached in creds so later calls skip the search.
"""
from __future__ import annotations

import asyncio
import re
import socket

from .base import Action, Arg, BaseAdapter, Result

MEDIA_RENDERER = "urn:schemas-upnp-org:device:MediaRenderer:1"
AVTRANSPORT = "urn:schemas-upnp-org:service:AVTransport:1"


class Adapter(BaseAdapter):
    name = "dlna"
    label = "DLNA media renderer"
    extra = "dlna"
    import_check = "async_upnp_client"
    maturity = "verified"          # status, volume, mute on a Telefunken (Vestel); play_url not yet tried on a device
    api_contract = [
        "async_upnp_client.aiohttp:AiohttpRequester(timeout)",
        "async_upnp_client.client_factory:UpnpFactory(_, non_strict)",
        "await async_upnp_client.client_factory:UpnpFactory.async_create_device(_)",
        "async_upnp_client.profiles.dlna:DmrDevice(_, _)",
        "await async_upnp_client.profiles.dlna:DmrDevice.async_update(do_ping)",
        "await async_upnp_client.profiles.dlna:DmrDevice.construct_play_media_metadata(_, _)",
        "await async_upnp_client.profiles.dlna:DmrDevice.async_set_transport_uri(_, _, _)",
        "await async_upnp_client.profiles.dlna:DmrDevice.async_wait_for_can_play()",
        "await async_upnp_client.profiles.dlna:DmrDevice.async_play()",
        "await async_upnp_client.profiles.dlna:DmrDevice.async_pause()",
        "await async_upnp_client.profiles.dlna:DmrDevice.async_stop()",
        "async_upnp_client.profiles.dlna:DmrDevice.device  #instance",
        "async_upnp_client.client:UpnpDevice.service(_)",
        "await async_upnp_client.client:UpnpService.async_call_action(_)",
        "await async_upnp_client.profiles.dlna:DmrDevice.async_set_volume_level(_)",
        "await async_upnp_client.profiles.dlna:DmrDevice.async_mute_volume(_)",
        "await async_upnp_client.profiles.dlna:DmrDevice.async_next()",
        "await async_upnp_client.profiles.dlna:DmrDevice.async_previous()",
        "async_upnp_client.profiles.dlna:DmrDevice.transport_state",
        "async_upnp_client.profiles.dlna:DmrDevice.volume_level",
        "async_upnp_client.profiles.dlna:DmrDevice.is_volume_muted",
        "async_upnp_client.profiles.dlna:DmrDevice.media_title",
        "async_upnp_client.profiles.dlna:DmrDevice.media_artist",
        "async_upnp_client.profiles.dlna:DmrDevice.media_album_name",
        "async_upnp_client.profiles.dlna:DmrDevice.current_track_uri",
        "async_upnp_client.profiles.dlna:DmrDevice.media_position",
        "async_upnp_client.profiles.dlna:DmrDevice.media_duration",
        "async_upnp_client.profiles.dlna:DmrDevice.name",
        "async_upnp_client.profiles.dlna:DmrDevice.model_name",
        "async_upnp_client.profiles.dlna:DmrDevice.manufacturer",
    ]

    def capabilities(self) -> list[Action]:
        return [
            Action("status", "Transport state, current media, volume"),
            Action("play_url", "Play a media URL", [Arg("url"), Arg("title", required=False)]),
            Action("play", "Play / resume"), Action("pause", "Pause"), Action("stop", "Stop"),
            Action("seek", "Seek to a position in seconds", [Arg("seconds")]),
            Action("volume", "Set volume 0-100", [Arg("level")]),
            Action("mute", "Mute"), Action("unmute", "Unmute"),
            Action("next", "Next track"), Action("previous", "Previous track"),
        ]

    # ---- discovery of the description URL ---------------------------------------------
    async def _location(self) -> str | None:
        loc = self.creds.get("location") or self.device.extra.get("ssdp_location")
        if loc:
            return loc
        loc = await ssdp_unicast_location(self.device.ip)
        if loc:
            self.creds["location"] = loc
            self.inventory.save()
        return loc

    # ---- connection -------------------------------------------------------------------
    async def _dmr(self):
        self.require()
        location = await self._location()
        if not location:
            raise LookupError("no UPnP description URL found")
        from async_upnp_client.aiohttp import AiohttpRequester
        from async_upnp_client.client_factory import UpnpFactory
        from async_upnp_client.profiles.dlna import DmrDevice
        factory = UpnpFactory(AiohttpRequester(timeout=8), non_strict=True)
        try:
            device = await asyncio.wait_for(factory.async_create_device(location), 12)
        except Exception:
            if self.creds.pop("location", None):          # stale cached URL: forget it, search again next time
                self.inventory.save()
            raise
        dmr = DmrDevice(device, None)
        await asyncio.wait_for(dmr.async_update(do_ping=False), 10)
        return dmr

    @staticmethod
    def _state(dmr) -> dict:
        ts = dmr.transport_state
        vol = dmr.volume_level
        return {
            "state": ts.value if ts is not None else None, "volume": round(vol * 100) if vol is not None else None,
            "muted": dmr.is_volume_muted, "title": dmr.media_title, "artist": dmr.media_artist,
            "album": dmr.media_album_name, "uri": dmr.current_track_uri, "position_s": dmr.media_position,
            "duration_s": dmr.media_duration, "name": dmr.name, "model": dmr.model_name, "manufacturer": dmr.manufacturer,
        }

    async def status(self) -> Result:
        try:
            dmr = await self._dmr()
        except LookupError:
            return self._no_location()
        except Exception as exc:
            return Result(False, f"cannot reach the renderer ({type(exc).__name__})", hint="is the device on?")
        return Result(True, "ok", self._state(dmr))

    # ---- actions ----------------------------------------------------------------------
    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        try:
            dmr = await self._dmr()
        except LookupError:
            return self._no_location()
        except Exception as exc:
            return Result(False, f"cannot reach the renderer ({type(exc).__name__})", hint="is the device on?")
        try:
            if action == "play_url":
                if not args:
                    return Result(False, "url required")
                title = args[1] if len(args) > 1 else args[0].rsplit("/", 1)[-1]
                meta = await dmr.construct_play_media_metadata(args[0], title)
                await dmr.async_set_transport_uri(args[0], title, meta)
                await dmr.async_wait_for_can_play()
                await dmr.async_play()
            elif action == "play":
                await dmr.async_play()
            elif action == "pause":
                await dmr.async_pause()
            elif action == "stop":
                await dmr.async_stop()
            elif action == "seek":
                if not args:
                    return Result(False, "seconds required")
                await self._seek(dmr, float(args[0]))
            elif action == "volume":
                if not args:
                    return Result(False, "level 0-100 required")
                await dmr.async_set_volume_level(max(0, min(100, int(float(args[0])))) / 100)
            elif action == "mute":
                await dmr.async_mute_volume(True)
            elif action == "unmute":
                await dmr.async_mute_volume(False)
            elif action == "next":
                await dmr.async_next()
            elif action == "previous":
                await dmr.async_previous()
            else:
                return self.unknown_action(action)
        except Exception as exc:
            return Result(False, f"the renderer refused '{action}' ({type(exc).__name__}: {exc})",
                          hint="Is it on and idle? Some renderers only accept a command in a certain state "
                               "(e.g. play_url needs a reachable http:// media URL).")
        await asyncio.sleep(0.5)
        try:
            await asyncio.wait_for(dmr.async_update(do_ping=False), 8)
        except Exception:
            pass
        return Result(True, f"{action} done", self._state(dmr))

    @staticmethod
    async def _seek(dmr, seconds: float) -> None:
        """Seek via ABS_TIME with the target in the AVTransport format H+:MM:SS. The library's own
        async_seek_abs_time sends "0:2:5" (unpadded minutes/seconds), which the spec does not allow and strict
        renderers refuse with 711; it also silently does nothing when the renderer does not list Seek."""
        total = max(0, int(seconds))
        target = f"{total // 3600}:{total % 3600 // 60:02d}:{total % 60:02d}"
        service = dmr.device.service(AVTRANSPORT)
        await service.async_call_action("Seek", InstanceID=0, Unit="ABS_TIME", Target=target)

    def _no_location(self) -> Result:
        return Result(False, "could not find the UPnP description of this device",
                      hint="The device did not answer an SSDP search on port 1900. Make sure it is on, then run "
                           "'rce discover' again, or add \"ssdp_location\" to its extra data in ~/.rce/devices.json.")


class _SsdpProtocol(asyncio.DatagramProtocol):
    def __init__(self):
        self.locations: list[str] = []

    def datagram_received(self, data: bytes, addr) -> None:
        text = data.decode("utf-8", "replace")
        m = re.search(r"^LOCATION:\s*(\S+)", text, re.IGNORECASE | re.MULTILINE)
        if m:
            self.locations.append(m.group(1))

    def error_received(self, exc) -> None:
        pass


async def ssdp_unicast_location(ip: str, timeout: float = 2.5) -> str | None:
    """Send M-SEARCH for a MediaRenderer directly to ip:1900 and return the first LOCATION header."""
    loop = asyncio.get_running_loop()
    for st in (MEDIA_RENDERER, "ssdp:all"):
        msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
               f"MX: 1\r\nST: {st}\r\n\r\n").encode()
        try:
            # Unconnected socket: some renderers answer from an ephemeral port, not from 1900.
            transport, proto = await loop.create_datagram_endpoint(
                _SsdpProtocol, family=socket.AF_INET, local_addr=("0.0.0.0", 0))
        except OSError:
            return None
        try:
            transport.sendto(msg, (ip, 1900))
            await asyncio.sleep(timeout)
        finally:
            transport.close()
        for loc in proto.locations:
            if st == MEDIA_RENDERER or "MediaRenderer" in loc or loc.lower().endswith(".xml"):
                return loc
        if proto.locations:
            return proto.locations[0]
    return None
