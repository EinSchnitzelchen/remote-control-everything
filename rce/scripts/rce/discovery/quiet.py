"""Devices that are there but do not answer a ping.

Phones, doorbells, cameras and Windows PCs behind their firewall drop ICMP echo. The ping sweep
still makes the operating system ask each of them for its hardware address, and a device that
answers that (ARP) is on the network. Two ways to tell a fresh answer from a stale cache entry:

  1. the neighbour table says so itself (Windows and Linux report REACHABLE for an entry that was
     confirmed within the last half minute);
  2. the device answers a TCP connect on a common port, with an accept or with a refusal: a
     refusal is an answer too. Nothing is sent beyond the connect.

Hosts that pass neither stay "not alive": switched off, or silent enough that nothing here can tell.
Also asks for names (rce/discovery/names.py feeds on the same host list).
"""
from __future__ import annotations

import asyncio

from ..models import Host
from . import arp_table

KNOCK_PORTS = (80, 443, 445, 62078, 7000, 8009, 554, 22, 8080, 1883, 5000, 8443)
BEING_CHECKED = ("delay", "probe")


async def _knock(ip: str, port: int, timeout: float) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout)
    except ConnectionRefusedError:
        return True                      # the device said no: it is there
    except Exception:
        return False
    writer.close()
    return True


async def answers_tcp(ip: str, timeout: float = 2.3) -> bool:
    """True when any knock port accepts or refuses. The default wait covers Windows, which repeats a
    refused connect twice before it reports the refusal (about two seconds)."""
    tasks = [asyncio.ensure_future(_knock(ip, port, timeout)) for port in KNOCK_PORTS]
    try:
        for done in asyncio.as_completed(tasks):
            if await done:
                return True
        return False
    finally:
        for task in tasks:
            task.cancel()


async def run(hosts: dict[str, Host], network, skip: set[str] | None = None) -> int:
    """Mark hosts alive that answer ARP or TCP although they did not answer the ping. Returns how many."""
    arp_table.apply(hosts, network)
    quiet = [h for h in hosts.values() if h.mac and not h.alive and h.ip not in (skip or set())]
    if not quiet:
        return 0
    loop = asyncio.get_running_loop()
    states = await loop.run_in_executor(None, arp_table.states)
    found = 0
    rest: list[Host] = []
    for host in quiet:
        if states.get(host.ip) == arp_table.REACHABLE:
            host.alive = True
            host.add("arp", "alive", "answers ARP, not ping")
            found += 1
        elif states.get(host.ip) != arp_table.UNREACHABLE:
            rest.append(host)
    if rest:
        sem = asyncio.Semaphore(24)

        async def check(host: Host) -> bool:
            async with sem:
                return await answers_tcp(host.ip)
        results = await asyncio.gather(*(check(h) for h in rest), return_exceptions=True)
        pending: list[Host] = []
        for host, ok in zip(rest, results):
            if ok is True:
                host.alive = True
                host.add("tcp", "alive", "answers TCP, not ping")
                found += 1
            elif states.get(host.ip) in BEING_CHECKED:
                pending.append(host)
        if pending:
            # the OS is re-checking an older entry right now (the ping made it ask): look once more
            await asyncio.sleep(2.5)
            states = await loop.run_in_executor(None, arp_table.states)
            for host in pending:
                if states.get(host.ip) == arp_table.REACHABLE:
                    host.alive = True
                    host.add("arp", "alive", "answers ARP, not ping")
                    found += 1
    return found


async def still_there(ips: list[str]) -> set[str]:
    """For a quick liveness round (the phone page's refresh): which of these addresses, silent to a
    ping, are on the network all the same? TCP first; then the neighbour table, where every state
    but "unreachable" counts, because here the question is whether a known device has left."""
    if not ips:
        return set()
    sem = asyncio.Semaphore(32)

    async def check(ip: str) -> bool:
        async with sem:
            return await answers_tcp(ip, 0.7)
    results = await asyncio.gather(*(check(ip) for ip in ips), return_exceptions=True)
    there = {ip for ip, ok in zip(ips, results) if ok is True}
    rest = [ip for ip in ips if ip not in there]
    if rest:
        loop = asyncio.get_running_loop()
        states = await loop.run_in_executor(None, arp_table.states)
        there |= {ip for ip in rest if states.get(ip) in (arp_table.REACHABLE, "stale", *BEING_CHECKED)}
    return there
