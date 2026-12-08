"""Who is on the network right now, in a few seconds.

Starting one `ping` process per address costs about ten seconds on Windows for a /24. The quick
check of every call cannot afford that. Sending one empty UDP datagram to the discard port of each
address is enough to make the operating system ask for the address's hardware address (ARP), and a
device that answers that question is there, whether it answers pings or not. The answers are then
read from the neighbour table. No raw sockets, no rights, nothing the devices have to react to.
"""
from __future__ import annotations

import asyncio
import socket

from . import arp_table

DISCARD_PORT = 9
SETTLE_SECONDS = 1.5         # ARP answers arrive within milliseconds; this covers Wi-Fi devices that doze
PRESENT = (arp_table.REACHABLE, "stale", "delay", "probe")


async def run(ctx, settle: float = SETTLE_SECONDS) -> dict[str, str | None]:
    """{ip: mac} of the hosts that are on the network. Uses the neighbour state where the OS reports
    one (everything but "unreachable" counts as present), else the plain table."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    try:
        for ip in ctx.hosts:
            if ip == ctx.local_ip:
                continue
            try:
                sock.sendto(b"", (ip, DISCARD_PORT))
            except OSError:
                continue
        await asyncio.sleep(settle)
    finally:
        sock.close()
    loop = asyncio.get_running_loop()
    table = await loop.run_in_executor(None, arp_table.read)
    states = await loop.run_in_executor(None, arp_table.states)
    present: dict[str, str | None] = {}
    for ip, mac in table.items():
        if ip not in ctx.hosts and ip != ctx.gateway:
            continue
        if states and states.get(ip) not in PRESENT:
            continue
        present[ip] = mac
    return present
