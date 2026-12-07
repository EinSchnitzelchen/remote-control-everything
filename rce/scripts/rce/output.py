"""Human (rich table) and machine (JSON) output."""
from __future__ import annotations

import json
import sys
from typing import Any

from .models import Device

_CONTROL_LABEL = {"yes": "[green]yes[/]", "pairing": "[yellow]after pairing[/]",
                  "login": "[yellow]after login[/]", "no": "[dim]no[/]"}


def emit_json(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, indent=1, ensure_ascii=False, default=str) + "\n")


def device_table(devices: list[Device], meta: dict[str, Any] | None = None, title: str = "Devices") -> None:
    try:
        from rich.console import Console
        from rich.table import Table
    except ImportError:
        for i, d in enumerate(devices, 1):
            print(f"{i:>2}. {d.id:<20} {d.ip:<15} {d.label:<28} {d.controllable}")
        return
    console = Console(width=None if sys.stdout.isatty() else 150, legacy_windows=False)
    table = Table(title=title, show_lines=False, header_style="bold")
    table.add_column("#", justify="right", style="dim")
    table.add_column("id", style="cyan")
    table.add_column("name")
    table.add_column("ip")
    table.add_column("type")
    table.add_column("make / model")
    table.add_column("control")
    table.add_column("conf", justify="right")
    for i, d in enumerate(devices, 1):
        make = " ".join(x for x in (d.manufacturer or d.vendor, d.model) if x) or (
            "[dim]random MAC[/]" if d.extra.get("mac_randomized") else "")
        name = d.name if d.alive else f"[dim]{d.name} (offline)[/]"
        ctrl = _CONTROL_LABEL.get(d.controllable, d.controllable)
        if d.paired:
            ctrl = "[green]paired[/]"
        table.add_row(str(i), d.id, name, d.ip, d.label, make, ctrl, f"{int(d.confidence * 100)}%")
    console.print(table)
    if meta:
        bits = [f"network {meta.get('network')}", f"{meta.get('duration_s')}s"]
        if meta.get("fritz"):
            bits.append(f"FRITZ!Box: {meta['fritz']}")
        console.print("[dim]" + " · ".join(bits) + "[/]")
    for w in (meta or {}).get("warnings") or []:
        console.print(f"[yellow]! {w.get('message')}[/]" + (f"\n  [dim]{w.get('hint')}[/]" if w.get("hint") else ""))
    notes = [(d.id, d.note) for d in devices if d.note and d.controllable == "no"]
    if notes:
        console.print()
        for did, note in notes[:8]:
            console.print(f"[dim]{did}: {note}[/]")


def device_detail(d: Device) -> None:
    try:
        from rich import print as rprint
    except ImportError:
        print(json.dumps(d.to_dict(), indent=1))
        return
    rprint(f"[bold]{d.name}[/]  [cyan]{d.id}[/]  {d.ip}  {d.mac or ''}")
    rprint(f"  type: {d.label} ({d.device_class}, {int(d.confidence * 100)}%)")
    if d.manufacturer or d.model or d.vendor:
        rprint(f"  make: {d.manufacturer or d.vendor or ''} {d.model or ''}")
    rprint(f"  control: {d.controllable}  adapters: {', '.join(d.adapters) or '-'}  paired: {d.paired}")
    if d.hostnames:
        rprint(f"  hostnames: {', '.join(d.hostnames)}")
    if d.services:
        rprint(f"  services: {', '.join(d.services)}")
    if d.open_ports:
        rprint(f"  open ports: {', '.join(map(str, d.open_ports))}")
    if d.reasons:
        rprint("  why: " + "; ".join(d.reasons))
    if d.note:
        rprint(f"  note: {d.note}")
