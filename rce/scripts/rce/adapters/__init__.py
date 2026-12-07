"""Adapter registry. One module per device class; each exposes a class named `Adapter`.

Adapters are imported lazily so a missing optional dependency only affects the adapter
that needs it. `REGISTRY` maps the adapter name used in identify.py to its module.
"""
from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .base import BaseAdapter

REGISTRY: dict[str, str] = {
    "wol": "rce.adapters.wol",
    "cast": "rce.adapters.cast",
    "androidtv_remote": "rce.adapters.androidtv_remote",
    "androidtv_adb": "rce.adapters.androidtv_adb",
    "samsung_tizen": "rce.adapters.samsung_tizen",
    "lg_webos": "rce.adapters.lg_webos",
    "sony_bravia": "rce.adapters.sony_bravia",
    "apple_tv": "rce.adapters.apple_tv",
    "hue": "rce.adapters.hue",
    "shelly": "rce.adapters.shelly",
    "tasmota": "rce.adapters.tasmota",
    "esphome": "rce.adapters.esphome",
    "kasa": "rce.adapters.kasa",
    "sonos": "rce.adapters.sonos",
    "denon": "rce.adapters.denon",
    "dlna": "rce.adapters.dlna",
    "vestel": "rce.adapters.vestel",
    "ewelink": "rce.adapters.ewelink",
    "roomba": "rce.adapters.roomba",
    "roborock": "rce.adapters.roborock",
    "miio": "rce.adapters.miio",
    "playstation": "rce.adapters.playstation",
    "xbox": "rce.adapters.xbox",
    "windows_pc": "rce.adapters.windows_pc",
    "ssh_host": "rce.adapters.ssh_host",
    "fritz": "rce.adapters.fritz",
    "alexa": "rce.adapters.alexa",
}


class AdapterNotFound(KeyError):
    pass


def load(name: str) -> type["BaseAdapter"]:
    """Import the adapter module and return its Adapter class (not an instance)."""
    module_name = REGISTRY.get(name)
    if not module_name:
        raise AdapterNotFound(name)
    module = importlib.import_module(module_name)
    return module.Adapter


def available() -> list[str]:
    return sorted(REGISTRY)
