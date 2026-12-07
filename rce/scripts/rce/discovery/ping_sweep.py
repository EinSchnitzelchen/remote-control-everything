"""Ping every address in the subnet in parallel so the ARP cache fills up and we learn who is alive."""
from __future__ import annotations

import asyncio
import platform

from ..models import Host
from ..proc import HIDDEN

_SYSTEM = platform.system()


def _ping_cmd(ip: str, timeout_ms: int) -> list[str]:
    if _SYSTEM == "Windows":
        return ["ping", "-n", "1", "-w", str(timeout_ms), ip]
    if _SYSTEM == "Darwin":
        return ["ping", "-c", "1", "-W", str(timeout_ms), ip]
    return ["ping", "-c", "1", "-W", str(max(1, timeout_ms // 1000)), ip]


async def _ping(ip: str, sem: asyncio.Semaphore, timeout_ms: int) -> bool:
    async with sem:
        try:
            proc = await asyncio.create_subprocess_exec(
                *_ping_cmd(ip, timeout_ms),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, **HIDDEN)
            try:
                rc = await asyncio.wait_for(proc.wait(), timeout=timeout_ms / 1000 + 1.5)
            except asyncio.TimeoutError:
                proc.kill()
                return False
            return rc == 0
        except Exception:
            return False


async def run(ctx, hosts: dict[str, Host], budget: float = 6.0, concurrency: int = 96) -> None:
    targets = ctx.hosts
    if not targets:
        return
    sem = asyncio.Semaphore(concurrency)
    timeout_ms = 600
    try:
        results = await asyncio.wait_for(
            asyncio.gather(*(_ping(ip, sem, timeout_ms) for ip in targets), return_exceptions=True),
            timeout=budget + 8)
    except asyncio.TimeoutError:
        return
    for ip, ok in zip(targets, results):
        if ok is True:
            h = hosts.setdefault(ip, Host(ip=ip))
            h.alive = True
            h.add("ping", "alive", "true")
