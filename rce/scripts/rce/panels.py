"""Panels: a device's readings (temperatures, power, levels, rates) as a view of its own in the
phone remote. A heat pump shows its temperatures, a printer its ink, a router its throughput.

A panel is described by a small JSON document, the *spec*:

    {"title": "Heat pump", "layout": "heat_pump",
     "readings": [
       {"key": "outside", "label": "Outside", "kind": "temperature", "unit": "°C", "role": "outside",
        "source": {"type": "modbus", "table": "input", "address": 506, "dtype": "int16"}, "scale": 0.1},
       {"key": "power", "label": "Power", "kind": "power", "unit": "W",
        "source": {"type": "http_json", "path": "/api/status", "pointer": "/meters/0/power"}}]}

Specs come from two places: profiles shipped in panel_profiles/ (matched by class, vendor, model or
an open port) and `~/.rce/panels/<device-id>.json`, written for one concrete device (by Claude or
the user) and installed with `rce panel <device> set <file>`. The user's file wins.

Sources only READ, and only from the device the panel belongs to (the address always comes from
the inventory, a spec cannot name a host):

    http_json   GET, value picked with a JSON pointer
    http_text   GET, value picked with a regular expression (group 1)
    modbus      Modbus TCP, function 3 (holding) or 4 (input) registers
    upnp        a UPnP action whose name starts with Get/List/... (see probe.READ_ONLY_ACTION)
    status      a field of the device adapter's own status (dotted path)

A reading with "each" instead of "source" yields one reading per regex match on a page (the ink
tanks of a printer). Nothing here writes to a device or logs in anywhere.
"""
from __future__ import annotations

import asyncio
import json
import re
import struct
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from . import inventory as inventory_mod
from .inventory import Inventory, now_iso, slugify
from .models import Device

PROFILE_DIR = Path(__file__).parent / "panel_profiles"
KINDS = {"temperature", "power", "energy", "percent", "level", "rate", "state", "number", "duration",
         "pressure", "flow", "voltage", "current"}
LAYOUTS = {"heat_pump", "energy", "printer", "network", "tiles"}
SOURCE_TYPES = {"http_json", "http_text", "modbus", "upnp", "status"}
HEAT_ROLES = {"flow", "return", "hot_water", "outside", "buffer", "room", "compressor"}
DTYPES = {"int16": (1, ">h"), "uint16": (1, ">H"), "int32": (2, ">i"), "uint32": (2, ">I"), "float32": (2, ">f")}
HISTORY_POINTS = 90
TIMEOUT = 5.0

_history: dict[str, dict[str, deque]] = {}
_profiles: list[dict[str, Any]] | None = None


def user_dir() -> Path:
    return inventory_mod.RCE_HOME / "panels"


# ---- specs ------------------------------------------------------------------------------------------
def profiles() -> list[dict[str, Any]]:
    global _profiles
    if _profiles is None:
        found = []
        for path in sorted(PROFILE_DIR.glob("*.json")):
            try:
                spec = json.loads(path.read_text(encoding="utf-8"))
                spec["_name"] = path.stem
                found.append(spec)
            except Exception:
                continue
        _profiles = found
    return _profiles


def matches(match: dict[str, Any], dev: Device) -> bool:
    if not match:
        return False
    text = lambda v: (v or "").lower()                                   # noqa: E731
    if "class" in match and dev.device_class not in match["class"]:
        return False
    if "adapter" in match and match["adapter"] not in dev.adapters:
        return False
    if "vendor" in match and match["vendor"].lower() not in text(dev.vendor) + " " + text(dev.manufacturer):
        return False
    if "model" in match and match["model"].lower() not in text(dev.model) + " " + text(dev.name):
        return False
    if "port" in match and int(match["port"]) not in dev.open_ports:
        return False
    if "service" in match and not any(match["service"].lower() in s.lower() for s in dev.services):
        return False
    if "gateway" in match and bool(dev.extra.get("is_gateway")) != bool(match["gateway"]):
        return False
    return True


def spec_for(dev: Device) -> tuple[dict[str, Any] | None, str | None]:
    """(spec, origin) for a device; origin is "user" or "profile:<name>"."""
    path = user_dir() / f"{dev.id}.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8")), "user"
        except Exception:
            pass
    for spec in profiles():
        if matches(spec.get("match") or {}, dev):
            return spec, f"profile:{spec['_name']}"
    return None, None


def has_panel(dev: Device) -> bool:
    return spec_for(dev)[0] is not None


def validate(spec: Any) -> list[str]:
    """Problems that keep a spec from being installed; an empty list means it is fine."""
    if not isinstance(spec, dict):
        return ["the spec must be a JSON object"]
    problems: list[str] = []
    if spec.get("layout") and spec["layout"] not in LAYOUTS:
        problems.append(f"layout '{spec['layout']}' is unknown (use one of {', '.join(sorted(LAYOUTS))})")
    readings = spec.get("readings")
    if not isinstance(readings, list) or not readings:
        return problems + ["'readings' must be a non-empty list"]
    if len(readings) > 40:
        problems.append("a panel holds at most 40 readings")
    seen: set[str] = set()
    for i, r in enumerate(readings):
        where = f"reading {i + 1}"
        if not isinstance(r, dict) or not r.get("key"):
            problems.append(f"{where}: needs a 'key'")
            continue
        where = f"reading '{r['key']}'"
        if r["key"] in seen:
            problems.append(f"{where}: key used twice")
        seen.add(r["key"])
        if r.get("kind") and r["kind"] not in KINDS:
            problems.append(f"{where}: kind '{r['kind']}' is unknown")
        src = r.get("each") or r.get("source")
        if not isinstance(src, dict):
            problems.append(f"{where}: needs a 'source' (or 'each')")
            continue
        kind = src.get("type")
        if kind not in SOURCE_TYPES:
            problems.append(f"{where}: source type '{kind}' is unknown (use one of {', '.join(sorted(SOURCE_TYPES))})")
            continue
        if any(k in src for k in ("host", "ip", "url", "address_host")):
            problems.append(f"{where}: a source cannot name a host; it always reads from the device itself")
        if kind in ("http_json", "http_text"):
            if not str(src.get("path", "")).startswith("/"):
                problems.append(f"{where}: 'path' must start with /")
            if kind == "http_json" and "pointer" not in src:
                problems.append(f"{where}: http_json needs a 'pointer' such as /temperature/0")
            if kind == "http_text":
                try:
                    pattern = re.compile(src.get("regex") or "")
                    if not src.get("regex") or pattern.groups < 1:
                        problems.append(f"{where}: http_text needs a 'regex' with a group")
                except re.error as exc:
                    problems.append(f"{where}: bad regex ({exc})")
            if r.get("each") and kind != "http_text":
                problems.append(f"{where}: 'each' works with http_text only")
        elif kind == "modbus":
            if src.get("table", "holding") not in ("holding", "input"):
                problems.append(f"{where}: modbus table must be 'holding' or 'input' (reading only)")
            if not isinstance(src.get("address"), int) or not 0 <= src["address"] <= 65535:
                problems.append(f"{where}: modbus needs an 'address' between 0 and 65535")
            if src.get("dtype", "int16") not in DTYPES:
                problems.append(f"{where}: dtype must be one of {', '.join(DTYPES)}")
        elif kind == "upnp":
            from .probe import READ_ONLY_ACTION
            if not READ_ONLY_ACTION.match(str(src.get("action", ""))):
                problems.append(f"{where}: only reading UPnP actions (Get..., List...) are allowed in a panel")
            if not src.get("service") or not src.get("out"):
                problems.append(f"{where}: upnp needs 'service', 'action' and 'out'")
        elif kind == "status" and not src.get("field"):
            problems.append(f"{where}: status needs a 'field'")
    return problems


def install(dev: Device, spec: dict[str, Any]) -> dict[str, Any]:
    problems = validate(spec)
    if problems:
        return {"ok": False, "message": "the panel spec has problems", "problems": problems}
    user_dir().mkdir(parents=True, exist_ok=True)
    path = user_dir() / f"{dev.id}.json"
    path.write_text(json.dumps({k: v for k, v in spec.items() if k != "match"}, indent=1, ensure_ascii=False),
                    encoding="utf-8")
    return {"ok": True, "message": f"panel installed for {dev.id}", "path": str(path)}


def remove(dev: Device) -> dict[str, Any]:
    path = user_dir() / f"{dev.id}.json"
    if not path.exists():
        return {"ok": False, "message": f"{dev.id} has no panel of its own"}
    path.unlink()
    _history.pop(dev.id, None)
    return {"ok": True, "message": f"panel of {dev.id} removed"}


# ---- Modbus TCP (reading only) ------------------------------------------------------------------------
class ModbusError(RuntimeError):
    pass


async def modbus_read(ip: str, port: int, unit: int, table: str, address: int, count: int,
                      timeout: float = TIMEOUT) -> list[int]:
    """Read `count` 16-bit registers. Function 3 (holding) or 4 (input); nothing else is ever sent."""
    function = 4 if table == "input" else 3
    request = struct.pack(">HHHBBHH", 1, 0, 6, unit, function, address, count)
    reader, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout)
    try:
        writer.write(request)
        await writer.drain()
        head = await asyncio.wait_for(reader.readexactly(9), timeout)
        _tid, _proto, _length, _unit, fn, size = struct.unpack(">HHHBBB", head)
        if fn & 0x80:
            raise ModbusError(f"the device answered Modbus exception {size} for register {address}")
        body = await asyncio.wait_for(reader.readexactly(size), timeout)
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
    return list(struct.unpack(f">{size // 2}H", body[:size - size % 2]))


def modbus_value(words: list[int], dtype: str, word_order: str = "big") -> float:
    n, fmt = DTYPES[dtype]
    chunk = words[:n] if word_order != "little" else list(reversed(words[:n]))
    return struct.unpack(fmt, struct.pack(f">{n}H", *chunk))[0]


# ---- sources ------------------------------------------------------------------------------------------
class _Reader:
    """Fetches for ONE panel read; identical requests are made once."""

    def __init__(self, dev: Device, inv: Inventory, runtime=None):
        self.dev, self.inv, self.runtime = dev, inv, runtime
        self._cache: dict[tuple, asyncio.Future] = {}

    async def _once(self, key: tuple, make):
        fut = self._cache.get(key)
        if fut is None:
            fut = self._cache[key] = asyncio.ensure_future(make())
        return await fut

    def _url(self, src: dict[str, Any]) -> str:
        port = int(src.get("port") or (443 if src.get("tls") else 80))
        return f"{'https' if src.get('tls') else 'http'}://{self.dev.ip}:{port}{src['path']}"

    async def http(self, src: dict[str, Any]) -> str:
        url = self._url(src)

        async def fetch() -> str:
            import httpx
            async with httpx.AsyncClient(timeout=TIMEOUT, verify=False, follow_redirects=False) as client:
                r = await client.get(url, headers={"User-Agent": "rce-panel/0.1"})
            if r.status_code in (401, 403):
                raise PermissionError(f"the device wants a login for {src['path']}")
            if r.status_code >= 400:
                raise RuntimeError(f"HTTP {r.status_code} for {src['path']}")
            return r.text
        return await self._once(("http", url), fetch)

    async def modbus(self, src: dict[str, Any]) -> float:
        n, _ = DTYPES[src.get("dtype", "int16")]
        port, unit, table = int(src.get("port", 502)), int(src.get("unit", 1)), src.get("table", "holding")
        words = await self._once(("modbus", port, unit, table, src["address"], n),
                                 lambda: modbus_read(self.dev.ip, port, unit, table, src["address"], n))
        return modbus_value(words, src.get("dtype", "int16"), src.get("word_order", "big"))

    async def upnp(self, src: dict[str, Any]) -> str | None:
        from . import probe

        async def call() -> dict[str, str]:
            import httpx
            from xml.etree import ElementTree as ET
            port = int(src.get("port", 49000))
            location = f"http://{self.dev.ip}:{port}{src['description']}" if src.get("description") \
                else self.dev.extra.get("ssdp_location")
            if not location:
                raise RuntimeError("no UPnP description known for this device")
            async with httpx.AsyncClient(timeout=TIMEOUT) as client:
                desc = await self._once(("desc", location), lambda: client.get(location))
                root = ET.fromstring(desc.text)
                service = next((el for el in root.iter() if probe._strip(el.tag) == "service"
                                and src["service"].lower() in (probe._child_text(el, "serviceType") or "").lower()), None)
                if service is None:
                    raise RuntimeError(f"the device has no UPnP service '{src['service']}'")
                stype = probe._child_text(service, "serviceType")
                control = urljoin(location, probe._child_text(service, "controlURL") or "")
                body = ('<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/'
                        'envelope/" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
                        f'<u:{src["action"]} xmlns:u="{stype}"/></s:Body></s:Envelope>')
                r = await client.post(control, content=body.encode(), headers={
                    "Content-Type": 'text/xml; charset="utf-8"', "SOAPACTION": f'"{stype}#{src["action"]}"'})
            if r.status_code in (401, 403):
                raise PermissionError("the device wants a login for this UPnP action")
            if r.status_code >= 400:
                raise RuntimeError(f"UPnP {src['action']} answered HTTP {r.status_code}")
            return {probe._strip(el.tag): (el.text or "").strip() for el in ET.fromstring(r.text).iter()}
        values = await self._once(("upnp", src.get("port"), src.get("description"), src["service"], src["action"]), call)
        return values.get(src["out"])

    async def status(self, src: dict[str, Any]) -> Any:
        async def read() -> dict[str, Any]:
            from . import api
            loop = asyncio.get_running_loop()
            res = await loop.run_in_executor(None, lambda: api.status(self.dev, self.inv, runtime=self.runtime))
            if not res.get("ok"):
                raise RuntimeError(res.get("message") or "status failed")
            return res.get("data") or {}
        value: Any = await self._once(("status",), read)
        for part in str(src["field"]).split("."):
            if isinstance(value, list) and part.isdigit() and int(part) < len(value):
                value = value[int(part)]
            elif isinstance(value, dict) and part in value:
                value = value[part]
            else:
                return None
        return value


def pointer(doc: Any, path: str) -> Any:
    """RFC 6901 JSON pointer; None when the path does not exist."""
    for part in [p for p in path.split("/")[1:]] if path not in ("", "/") else []:
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(doc, list) and part.isdigit() and int(part) < len(doc):
            doc = doc[int(part)]
        elif isinstance(doc, dict) and part in doc:
            doc = doc[part]
        else:
            return None
    return doc


def _shape(spec: dict[str, Any], raw: Any) -> dict[str, Any]:
    """Apply scale / offset / round / map to a raw value and build the reading."""
    out = {k: spec[k] for k in ("key", "label", "kind", "unit", "role", "min", "max", "color") if spec.get(k) is not None}
    out.setdefault("label", spec["key"])
    out.setdefault("kind", "number")
    value: Any = raw
    if isinstance(value, str):
        text = value.strip()
        try:
            value = float(text.replace(",", ".")) if re.fullmatch(r"-?\d+([.,]\d+)?", text) else text
        except ValueError:
            value = text
    if isinstance(value, bool):
        value = "on" if value else "off"
    if isinstance(value, (int, float)):
        value = value * spec.get("scale", 1) + spec.get("offset", 0)
        digits = spec.get("round", 1 if out["kind"] in ("temperature", "rate", "pressure") else 2)
        value = round(value, digits)
        if float(value).is_integer() and (digits == 0 or abs(value) >= 1000 or out["kind"] in ("percent", "level")):
            value = int(value)
    if spec.get("map") and value is not None:
        key = str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)
        value = spec["map"].get(key, value)
    out["value"] = value
    return out


async def _read_one(reader: _Reader, spec: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        if spec.get("each"):
            src = spec["each"]
            text = await reader.http(src)
            fields = spec.get("fields") or {"value": 1}
            out = []
            for m in re.finditer(src["regex"], text, re.S):
                label = m.group(fields["label"]).strip() if fields.get("label") else spec.get("label", spec["key"])
                item = {**spec, "key": f"{spec['key']}_{slugify(label) or len(out)}", "label": label}
                if fields.get("color"):
                    item["color"] = m.group(fields["color"])
                out.append(_shape(item, m.group(fields.get("value", 1))))
                if len(out) >= 12:
                    break
            return out
        src = spec["source"]
        kind = src["type"]
        if kind == "http_json":
            raw = pointer(json.loads(await reader.http(src)), src["pointer"])
        elif kind == "http_text":
            m = re.search(src["regex"], await reader.http(src), re.S)
            raw = m.group(1) if m else None
        elif kind == "modbus":
            raw = await reader.modbus(src)
        elif kind == "upnp":
            raw = await reader.upnp(src)
        else:
            raw = await reader.status(src)
    except Exception as exc:
        if spec.get("optional"):
            return []
        reading = _shape(spec, None)
        reading["error"] = str(exc) or type(exc).__name__
        return [reading]
    if raw is None and spec.get("optional"):
        return []
    return [_shape(spec, raw)]


def _layout(spec: dict[str, Any], readings: list[dict[str, Any]]) -> str:
    if spec.get("layout") in LAYOUTS:
        return spec["layout"]
    roles = {r.get("role") for r in readings}
    kinds = {r.get("kind") for r in readings}
    if roles & HEAT_ROLES:
        return "heat_pump"
    if "level" in kinds:
        return "printer"
    if "rate" in kinds:
        return "network"
    if "power" in kinds:
        return "energy"
    return "tiles"


async def read_async(dev: Device, inv: Inventory, runtime=None, remember: bool = False,
                     spec: dict[str, Any] | None = None) -> dict[str, Any]:
    origin = "given"
    if spec is None:
        spec, origin = spec_for(dev)
    if spec is None:
        return {"ok": False, "has_panel": False, "device": dev.id, "message": "no panel for this device",
                "hint": "If the device offers readable values (rce survey shows where), describe them in a "
                        "panel spec and install it with: rce panel <device> set <file.json>"}
    reader = _Reader(dev, inv, runtime)
    groups = await asyncio.gather(*(_read_one(reader, r) for r in spec.get("readings", [])))
    readings = [r for group in groups for r in group]
    good = [r for r in readings if r.get("value") is not None]
    if remember:
        hist = _history.setdefault(dev.id, {})
        for r in good:
            if isinstance(r["value"], (int, float)):
                hist.setdefault(r["key"], deque(maxlen=HISTORY_POINTS)).append(r["value"])
        for r in readings:
            points = hist.get(r["key"])
            if points and len(points) > 1:
                r["history"] = list(points)
    errors = sorted({r["error"] for r in readings if r.get("error")})
    return {"ok": bool(good), "has_panel": True, "device": dev.id, "title": spec.get("title") or dev.name,
            "layout": _layout(spec, readings), "origin": origin, "readings": readings, "at": now_iso(),
            "message": f"{len(good)} of {len(readings)} reading(s)" if good else
                       ("could not read the device: " + "; ".join(errors[:2]) if errors else "the device returned no values"),
            **({"note": spec["note"]} if spec.get("note") else {})}


def read(dev: Device, inv: Inventory, runtime=None, remember: bool = False,
         spec: dict[str, Any] | None = None) -> dict[str, Any]:
    return asyncio.run(read_async(dev, inv, runtime, remember, spec))
