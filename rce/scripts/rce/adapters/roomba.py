"""iRobot Roomba / Braava over the local MQTT API (roombapy).

Pairing: the user holds the Home button until the Wi-Fi LED blinks; the robot then hands out
its password on TCP 8883 for a few seconds. The BLID comes from the UDP discovery answer
(hostname `Roomba-<blid>`) or from the mDNS/hostname seen during the scan.
"""
from __future__ import annotations

import asyncio
import re
import time

from .base import Action, Arg, BaseAdapter, PairContext, Result

CONNECT_TIMEOUT = 25
_BLID_RE = re.compile(r"^(?:roomba|irobot)-([0-9a-zA-Z]+)", re.I)


class Adapter(BaseAdapter):
    name = "roomba"
    setup_hint = "Only Roombas with firmware 2.x speak the local protocol; newer 'Prime/V4' models are cloud-only."
    ports = [8883]
    udp_ports = [5678]
    label = "iRobot Roomba"
    extra = "roomba"
    import_check = "roombapy"
    needs_pairing = True
    api_contract = [
        "roombapy:RoombaDiscovery()",
        "await roombapy:RoombaDiscovery.get(_, timeout)",
        "await roombapy:RoombaDiscovery.aclose()",
        "roombapy:RoombaInfo.blid",
        "roombapy:RoombaInfo.robot_name",
        "roombapy:RoombaInfo.sku",
        "roombapy:RoombaInfo.firmware",
        "roombapy:RoombaPassword(_)",
        "await roombapy:RoombaPassword.get_password(timeout)",
        "roombapy:RoombaClient(_, _, _)",
        "await roombapy:RoombaClient.connect()",
        "await roombapy:RoombaClient.disconnect()",
        "roombapy:RoombaClient.reported",
        "roombapy:RoombaClient.current_state",
        "roombapy:RoombaClient.error_code",
        "roombapy:RoombaClient.error_message",
        "await roombapy:RoombaClient.set_preference(_, _)",
        "await roombapy:RoombaClient.send_command(_)",
    ]

    def capabilities(self) -> list[Action]:
        return [
            Action("status", "Mission phase, battery, bin, position"),
            Action("start", "Start cleaning"), Action("stop", "Stop the mission"),
            Action("pause", "Pause"), Action("resume", "Resume"),
            Action("dock", "Return to the dock"), Action("locate", "Make the robot play its locate sound"),
            Action("preference", "Set a cleaning preference (e.g. carpetBoost true, vacHigh false, twoPass true, binPause false)",
                   [Arg("name"), Arg("value", "true / false / number")]),
        ]

    # ---- pairing ----------------------------------------------------------------------
    def _blid_from_names(self) -> str | None:
        for text in [self.device.name, *self.device.hostnames, *(self.device.extra.get("mdns_names") or [])]:
            if not text:
                continue
            m = _BLID_RE.match(text.split(".")[0])
            if m:
                return m.group(1)
        return None

    async def _discover(self):
        from roombapy import RoombaDiscovery
        disc = RoombaDiscovery()
        try:
            return await asyncio.wait_for(disc.get(self.device.ip, timeout=4), 8)
        except Exception:
            return None
        finally:
            try:
                await disc.aclose()
            except Exception:
                pass

    async def pair(self, ctx: PairContext) -> Result:
        self.require()
        from roombapy import RoombaPassword
        info = await self._discover()
        blid = getattr(info, "blid", None) if info is not None else None
        blid = blid or self._blid_from_names() or self.creds.get("blid")
        if not blid:
            return Result(False, "could not determine the robot's BLID",
                          hint="the robot did not answer UDP discovery; is it awake and on this network?")
        ctx.report("waiting_confirm", "Hold the Home button on the Roomba until the Wi-Fi light blinks (~2 s), then wait")
        deadline = _now() + min(90.0, ctx.timeout)
        while _now() < deadline:
            try:
                password = await RoombaPassword(self.device.ip).get_password(timeout=3)
            except Exception:
                password = None
            if password:
                self.save_creds(blid=blid, password=password,
                                robot_name=getattr(info, "robot_name", None), sku=getattr(info, "sku", None),
                                firmware=getattr(info, "firmware", None))
                return Result(True, "paired with the Roomba", {"blid": blid, "name": getattr(info, "robot_name", None)})
            await asyncio.sleep(3)
        return Result(False, "the robot did not hand out its password in time",
                      hint="Hold Home until the ring/Wi-Fi light blinks, then immediately run the pairing again. "
                           "Firmware 1.x robots use a different button combination (Dock + Spot).")

    # ---- connection -------------------------------------------------------------------
    async def _connect(self):
        if not self.is_paired():
            raise PermissionError("not paired")
        self.require()
        from roombapy import RoombaClient
        client = RoombaClient(self.device.ip, self.creds["blid"], self.creds["password"])
        try:
            await asyncio.wait_for(client.connect(), CONNECT_TIMEOUT)
        except Exception:
            try:
                await client.disconnect()
            except Exception:
                pass
            raise
        for _ in range(30):                 # the robot publishes its shadow right after connecting
            if client.reported.get("cleanMissionStatus") or client.reported.get("batPct") is not None:
                break
            await asyncio.sleep(0.2)
        return client

    def _error(self, exc: Exception) -> Result:
        name = type(exc).__name__
        if isinstance(exc, PermissionError):
            return Result(False, "not paired", hint=f"rce pair {self.device.id}")
        if "Auth" in name:
            return Result(False, "the robot rejected our password", hint=f"pair again: rce pair {self.device.id} --force")
        if "Connection" in name or "Timeout" in name or "OSError" in name:
            return Result(False, f"cannot reach the robot ({name})",
                          hint="Roomba allows one local connection at a time - close the iRobot app or another integration.")
        return Result(False, f"{name}: {exc}" if str(exc) else name,
                      hint="close the iRobot app (the robot allows one local connection), check it is awake and on this network, "
                           f"then retry; if it keeps failing: rce pair {self.device.id} --force")

    @staticmethod
    async def _disconnect(client) -> None:
        try:
            await asyncio.wait_for(client.disconnect(), 5)
        except Exception:
            pass

    def _state(self, client) -> dict:
        rep = client.reported or {}
        mission = rep.get("cleanMissionStatus") or {}
        pose = rep.get("pose") or {}
        point = pose.get("point") or {}
        binfo = rep.get("bin") or {}
        return {
            "name": rep.get("name"), "state": client.current_state, "phase": mission.get("phase"), "cycle": mission.get("cycle"),
            "battery": rep.get("batPct"), "bin_present": binfo.get("present"), "bin_full": binfo.get("full"),
            "position": {"x": point.get("x"), "y": point.get("y"), "theta": pose.get("theta")} if pose else None,
            "error": str(client.error_message) if client.error_code else None,
            "mission_minutes": mission.get("mssnM"), "area_sqft": mission.get("sqft"),
            "dock_known": (rep.get("dock") or {}).get("known"), "software": rep.get("softwareVer"),
        }

    # ---- actions ----------------------------------------------------------------------
    async def status(self) -> Result:
        try:
            client = await self._connect()
        except Exception as exc:
            return self._error(exc)
        try:
            return Result(True, "ok", self._state(client))
        except Exception as exc:
            return self._error(exc)
        finally:
            await self._disconnect(client)

    async def do(self, action: str, args: list[str]) -> Result:
        if action == "status":
            return await self.status()
        if self.action(action) is None:
            return self.unknown_action(action)
        try:
            client = await self._connect()
        except Exception as exc:
            return self._error(exc)
        try:
            if action == "preference":
                if len(args) < 2:
                    return Result(False, "name and value required", hint="e.g. preference carpetBoost true")
                await asyncio.wait_for(client.set_preference(args[0], _parse_value(args[1])), 10)
            else:
                command = {"locate": "find"}.get(action, action)
                await asyncio.wait_for(client.send_command(command), 10)
            await asyncio.sleep(1.0)
            return Result(True, f"{action} sent", self._state(client))
        except Exception as exc:
            return self._error(exc)
        finally:
            await self._disconnect(client)


def _now() -> float:
    return time.monotonic()


def _parse_value(text: str):
    low = text.lower()
    if low in ("true", "on", "yes"):
        return True
    if low in ("false", "off", "no"):
        return False
    try:
        return int(text)
    except ValueError:
        return text
