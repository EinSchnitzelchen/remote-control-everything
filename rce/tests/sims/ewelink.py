"""Simulator of a Sonoff / eWeLink device's LAN-control HTTP API (port 8081) and its mDNS TXT record.

Written from public documentation, NOT from the adapter under test:
 * ITEAD DIY protocol v1.4: https://github.com/itead/Sonoff_Devices_DIY_Tools/blob/master/SONOFF%20DIY%20MODE%20Protocol%20Doc%20v1.4.md
   (POST /zeroconf/<endpoint>, {"deviceid","data"} -> {"seq","error","data"}; errors 400/401/404/422;
   endpoints switch, startup, pulse (pulseWidth multiple of 500, 500..36000000), signal_strength, info;
   TXT fields txtvers,id,type,apivers,seq,data1..data4, 249-byte chunks)
 * CoolKit LAN control: https://cdn.jsdelivr.net/npm/ewelink-api-next@1.0.4/docs/en/LAN-Control.md
   (AES-128-CBC/PKCS7, TXT fields encrypt/iv, switch/switches/startups/pulses, outlet 0-based)
 * AlexxIT/SonoffLAN core/ewelink/local.py (raw.githubusercontent.com/AlexxIT/SonoffLAN/master/custom_components/sonoff/core/ewelink/local.py):
   key = MD5(devicekey), random 16-byte iv sent base64 in "iv", base64 ciphertext in "data", "encrypt": true,
   request body {"sequence","deviceid","selfApikey","data"}; a real device serves one request at a time.
Variants: kind = "plug" (1 ch), "strip2", "strip4", "dimmer" (D1 style: key "brightness" + "mode"),
"dimmer36" (key "bright"), "diy" (plain DIY plug).
Dimmer keys: AlexxIT/SonoffLAN light.py (raw.githubusercontent.com/AlexxIT/SonoffLAN/master/custom_components/sonoff/light.py):
UIID 44 sends brightness(0-100)+mode+switch via LAN command "dimmable", UIID 36 sends bright (10-100).
startups use the payload key "configure" (LAN-Control.md: data: {configure: [{startup, outlet}]}).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


class PortBusy(Exception):
    """Raised when the simulator cannot bind its port; tests turn this into pytest.skip."""


# --- independent AES code (CoolKit LAN-Control.md: AES-128-CBC, PKCS7, key = MD5(devicekey)) ---
def _key(devicekey: str) -> bytes:
    return hashlib.md5(devicekey.encode()).digest()


def aes_encrypt(plain: str, devicekey: str, iv: bytes) -> str:
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plain.encode()) + padder.finalize()
    enc = Cipher(algorithms.AES(_key(devicekey)), modes.CBC(iv)).encryptor()
    return base64.b64encode(enc.update(padded) + enc.finalize()).decode()


def aes_decrypt(b64: str, devicekey: str, iv: bytes) -> str:
    raw = base64.b64decode(b64, validate=True)
    dec = Cipher(algorithms.AES(_key(devicekey)), modes.CBC(iv)).decryptor()
    padded = dec.update(raw) + dec.finalize()
    unp = padding.PKCS7(128).unpadder()
    return (unp.update(padded) + unp.finalize()).decode()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # one request per connection, like the device

    def log_message(self, *a):  # silence
        pass

    def do_POST(self):
        sim: EweLinkSim = self.server.sim  # type: ignore[attr-defined]
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        status, reply = sim.handle(self.path, body, dict(self.headers))
        out = json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json;charset=UTF-8")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()


class EweLinkSim:
    CHANNELS = {"plug": 1, "diy": 1, "strip2": 2, "strip4": 4, "dimmer": 1, "dimmer36": 1}
    TYPES = {"plug": "plug", "diy": "diy_plug", "strip2": "strip", "strip4": "strip", "dimmer": "light",
             "dimmer36": "light"}

    def __init__(self, kind: str = "plug", deviceid: str = "1000abcdef", devicekey: str = "sim-device-key-0001",
                 host: str = "127.0.0.1", port: int = 8081, bind_retry_s: float = 5.0):
        self.kind = kind
        self.deviceid = deviceid
        self.devicekey = devicekey
        self.host, self.port = host, port
        self.bind_retry_s = bind_retry_s
        self.encrypt = kind != "diy"  # DIY mode is plain; LAN mode is encrypted
        self.channels = self.CHANNELS[kind]
        self.switches = ["off"] * self.channels
        self.bright = 50
        self.startups = ["off"] * self.channels
        self.pulses = [("off", 1000)] * self.channels
        self.rssi = -55
        self.seq = 1
        self.requests: list[dict] = []
        self._httpd: HTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # -- lifecycle --
    def start(self):
        deadline = time.time() + self.bind_retry_s
        while True:
            try:
                HTTPServer.allow_reuse_address = False
                self._httpd = HTTPServer((self.host, self.port), _Handler)
                break
            except OSError as exc:
                if time.time() >= deadline:
                    raise PortBusy(f"cannot bind {self.host}:{self.port}: {exc}") from exc
                time.sleep(0.25)
        self._httpd.sim = self  # type: ignore[attr-defined]
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    # -- state as the device publishes it --
    def state_json(self) -> dict:
        base = {"sledOnline": "on", "fwVersion": "3.5.0", "rssi": self.rssi}
        if self.kind in ("strip2", "strip4"):
            base["switches"] = [{"switch": s, "outlet": i} for i, s in enumerate(self.switches)]
            base["configure"] = [{"startup": s, "outlet": i} for i, s in enumerate(self.startups)]
            base["pulses"] = [{"pulse": p, "width": w, "outlet": i} for i, (p, w) in enumerate(self.pulses)]
        elif self.kind == "dimmer":
            base.update(switch=self.switches[0], brightness=self.bright, mode=0, startup=self.startups[0])
        elif self.kind == "dimmer36":
            base.update(switch=self.switches[0], bright=self.bright, startup=self.startups[0])
        else:
            base.update(switch=self.switches[0], startup=self.startups[0], pulse=self.pulses[0][0],
                        pulseWidth=self.pulses[0][1])
        return base

    def txt_record(self) -> dict[str, str]:
        """TXT fields of `_ewelink._tcp` (v1.4 doc: data split in 249-byte chunks; LAN: encrypt + iv)."""
        txt = {"txtvers": "1", "id": self.deviceid, "type": self.TYPES[self.kind], "apivers": "1",
               "seq": str(self.seq)}
        raw = json.dumps(self.state_json(), separators=(",", ":"))
        if self.encrypt:
            iv = os.urandom(16)
            raw = aes_encrypt(raw, self.devicekey, iv)
            txt["encrypt"] = "true"
            txt["iv"] = base64.b64encode(iv).decode()
        chunks = [raw[i:i + 249] for i in range(0, len(raw), 249)]
        assert len(chunks) <= 4, "state too large for data1..data4"
        for i, c in enumerate(chunks, 1):
            txt[f"data{i}"] = c
        return txt

    def properties(self) -> dict[bytes, bytes]:
        """Same record shaped like zeroconf's ServiceInfo.properties."""
        return {k.encode(): v.encode() for k, v in self.txt_record().items()}

    # -- request handling --
    def handle(self, path: str, body: bytes, headers: dict):
        rec = {"path": path, "raw": body, "headers": headers, "time": time.time(), "encrypted": None,
               "data": None, "command": path.rsplit("/", 1)[-1], "error": None}
        with self._lock:
            self.requests.append(rec)
            err, data = self._process(path, body, rec)
            rec["error"] = err
            if err == 0 and rec["command"] not in ("info", "signal_strength", "getState"):
                self.seq += 1
            reply = {"seq": self.seq, "error": err, "data": data or {}}
            return 200, reply

    def _process(self, path, body, rec):
        if not path.startswith("/zeroconf/"):
            return 404, None
        cmd = path[len("/zeroconf/"):]
        try:
            req = json.loads(body)
            if not isinstance(req, dict):
                raise ValueError
        except ValueError:
            return 400, None
        rec["encrypted"] = bool(req.get("encrypt"))
        if req.get("deviceid") != self.deviceid:
            return 404, None
        data = req.get("data")
        if self.encrypt:
            if req.get("encrypt") is not True or "iv" not in req or not isinstance(data, str):
                return 401, None  # doc: encryption enabled but request not encrypted
            try:
                plain = aes_decrypt(data, self.devicekey, base64.b64decode(req["iv"], validate=True))
                data = json.loads(plain)
            except Exception:  # noqa: BLE001  wrong key -> garbage padding/JSON
                return 401, None
        else:
            if req.get("encrypt") or not isinstance(data, dict):
                return 400, None
        rec["data"] = data
        if not isinstance(data, dict):
            return 400, None
        return self._command(cmd, data)

    def _outlets(self, items, key):
        if not isinstance(items, list) or not items:
            return None
        for it in items:
            if not isinstance(it, dict) or not isinstance(it.get("outlet"), int) or key not in it \
                    or not 0 <= it["outlet"] < self.channels:
                return None
        return items

    def _command(self, cmd, d):
        multi = self.kind in ("strip2", "strip4")
        if cmd == "switch":
            if multi or d.get("switch") not in ("on", "off"):
                return 422, None
            self.switches[0] = d["switch"]
            return 0, None
        if cmd == "switches":
            items = self._outlets(d.get("switches"), "switch") if multi else None
            if items is None or any(i["switch"] not in ("on", "off") for i in items):
                return 422, None
            for i in items:  # partial updates allowed
                self.switches[i["outlet"]] = i["switch"]
            return 0, None
        if cmd == "dimmable":
            key, lo = {"dimmer": ("brightness", 0), "dimmer36": ("bright", 10)}.get(self.kind, (None, 0))
            if key is None or ("switch" not in d and key not in d):
                return 422, None
            if "switch" in d and d["switch"] not in ("on", "off"):
                return 422, None
            if key in d and not (isinstance(d[key], int) and lo <= d[key] <= 100):
                return 422, None
            if "switch" in d:
                self.switches[0] = d["switch"]
            if key in d:
                self.bright = d[key]
            return 0, None
        if cmd == "startup":
            if multi or d.get("startup") not in ("on", "off", "stay"):
                return 422, None
            self.startups[0] = d["startup"]
            return 0, None
        if cmd == "startups":
            items = self._outlets(d.get("configure"), "startup") if multi else None
            if items is None or any(i["startup"] not in ("on", "off", "stay") for i in items):
                return 422, None
            for i in items:
                self.startups[i["outlet"]] = i["startup"]
            return 0, None
        if cmd == "pulse":
            if multi or d.get("pulse") not in ("on", "off"):
                return 422, None
            if d["pulse"] == "on" and "pulseWidth" not in d:
                return 422, None
            w = d.get("pulseWidth", self.pulses[0][1])
            if not (isinstance(w, int) and w % 500 == 0 and 500 <= w <= 36000000):
                return 422, None
            self.pulses[0] = (d["pulse"], w)
            return 0, None
        if cmd == "pulses":
            items = self._outlets(d.get("pulses"), "pulse") if multi else None
            if items is None:
                return 422, None
            for i in items:
                w = i.get("width", self.pulses[i["outlet"]][1])
                if i["pulse"] not in ("on", "off") or not (isinstance(w, int) and w % 500 == 0
                                                           and 500 <= w <= 36000000):
                    return 422, None
            for i in items:
                self.pulses[i["outlet"]] = (i["pulse"], i.get("width", self.pulses[i["outlet"]][1]))
            return 0, None
        if cmd == "signal_strength":
            return 0, {"signalStrength": self.rssi}
        if cmd in ("info", "getState"):
            return 0, self.state_json()
        return 404, None
