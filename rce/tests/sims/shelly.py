"""Shelly simulator, written from the vendor documentation (NOT from the adapter).

Doc sources (fetched while writing):
  Gen1 : https://shelly-api-docs.shelly.cloud/gen1/
         /shelly (type, mac, auth, fw, longid, discoverable; no "gen"; reachable without credentials),
         /status, /settings, /relay/<n>?turn=on|off|toggle (relay object: ison, has_timer, timer_*, overpower,
         source), /light/<n>?turn=&brightness= (ison, source, has_timer, timer_*, brightness, mode ...),
         /roller/<n>?go=open|close|stop|to_pos (state, power, is_valid, safety_switch, overtemperature,
         stop_reason, last_direction, current_pos, calibrating, positioning), meters (power, overpower,
         is_valid, timestamp, counters, total), /reboot -> {}, HTTP basic auth on everything except /shelly,
         errors are 4xx with a text/plain body.
  Gen2+: https://shelly-api-docs.shelly.cloud/gen2/General/Authentication  (digest, SHA-256, user admin,
         realm = device id, WWW-Authenticate: Digest qop="auth", realm=..., nonce=..., algorithm=SHA-256,
         response = SHA256(ha1:nonce:nc:cnonce:auth:ha2), ha1 = SHA256(user:realm:pass), ha2 = SHA256(method:uri),
         nc must strictly increase for a nonce)
         https://shelly-api-docs.shelly.cloud/gen2/General/RPCChannels  (GET /rpc/<Method>?params returns the bare
         result; POST /rpc/<Method> takes params only and returns the bare result; POST /rpc takes a full
         {"id","method","params"} frame and answers {"id","src","result"|"error"})
         https://shelly-api-docs.shelly.cloud/gen2/ComponentsAndServices/Shelly (GET /shelly == Shelly.GetDeviceInfo:
         id, mac, model, gen, fw_id, ver, app, auth_en, auth_domain; Shelly.GetStatus keyed "switch:0", "sys" ...;
         Shelly.Reboot -> null)
         .../ComponentsAndServices/Switch (Set/Toggle -> {"was_on": bool}; GetStatus id, source, output, apower,
         voltage, current, aenergy{total, by_minute, minute_ts}, temperature{tC, tF})
         .../ComponentsAndServices/Cover (Open/Close/Stop/GoToPosition -> null; GetStatus state in
         open|closed|opening|closing|stopped|calibrating, current_pos 0 closed .. 100 open, only if calibrated)
         .../ComponentsAndServices/Light (Set/Toggle -> null; GetStatus id, source, output, brightness)
         https://shelly-api-docs.shelly.cloud/gen2/General/CommonErrors (error object {"code","message"};
         -103 invalid argument "Missing required 'id'", -105 not found "Bad id=7").

Documentation gaps filled by judgement (flagged): HTTP status for Gen2 errors is not documented. Chosen: 400 for
-103/-105, 404 + code 404 for an unknown method, 401 for failed digest. Gen1 401 body text is not documented.

Variants (constructor `variant`):
  Gen1: "shelly1" (SHSW-1), "shelly25" (SHSW-25 relay mode, 2 relays + 2 meters), "dimmer" (SHDM-1),
        "roller" (SHSW-25 roller mode)
  Gen2: "plus1" (SNSW-001X16EU), "plus2pm" (SNSW-102P16EU, 2 switches with metering),
        "plus2pm_cover" (same hardware, cover profile), "plus_dimmer" (one light component)
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from typing import Any

from ._server import BaseSim, SimPortBusy  # noqa: F401  (re-exported)

GEN1 = {"shelly1", "shelly25", "dimmer", "roller"}
GEN2 = {"plus1", "plus2pm", "plus2pm_cover", "plus_dimmer"}

_MODEL = {
    "shelly1": ("SHSW-1", "shelly1-AABBCC"),
    "shelly25": ("SHSW-25", "shellyswitch25-AABBCC"),
    "roller": ("SHSW-25", "shellyswitch25-AABBCC"),
    "dimmer": ("SHDM-1", "shellydimmer-AABBCC"),
    "plus1": ("SNSW-001X16EU", "shellyplus1-a8032ab67a84"),
    "plus2pm": ("SNSW-102P16EU", "shellyplus2pm-a8032ab67a84"),
    "plus2pm_cover": ("SNSW-102P16EU", "shellyplus2pm-a8032ab67a84"),
    "plus_dimmer": ("SNDM-0013US", "shellyplusdimmer-a8032ab67a84"),
}
_APP = {"plus1": "Plus1", "plus2pm": "Plus2PM", "plus2pm_cover": "Plus2PM", "plus_dimmer": "PlusWallDimmer"}


def _sha256(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _split_header(s: str) -> list[str]:
    out, cur, q = [], "", False
    for ch in s:
        if ch == '"':
            q = not q
        if ch == "," and not q:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur)
    return out


class ShellySim(BaseSim):
    def __init__(self, variant: str = "plus1", *, password: str | None = None, port: int = 80,
                 null_result_key: str = "result", calibrated: bool = True, load_watts: float = 60.0):
        super().__init__(port)
        if variant not in GEN1 | GEN2:
            raise ValueError(variant)
        self.variant = variant
        self.gen = 2 if variant in GEN2 else 1
        self.password = password
        self.null_result_key = null_result_key        # docs show "params": null for null results; "result" is JSON-RPC
        self.model, self.device_id = _MODEL[variant]
        self.mac = self.device_id.split("-")[-1].upper()
        self.calibrated = calibrated
        self.load_watts = load_watts                    # what a switched-on load draws (metering variants)
        self.reboots = 0
        self._nonces: dict[str, int] = {}              # gen2 digest: nonce -> last nc
        n = {"shelly1": 1, "shelly25": 2, "dimmer": 0, "roller": 0, "plus1": 1, "plus2pm": 2,
             "plus2pm_cover": 0, "plus_dimmer": 0}[variant]
        self.relays = [{"ison": False, "source": "init", "has_timer": False, "timer_started": 0,
                        "timer_duration": 0, "timer_remaining": 0, "overpower": False} for _ in range(n)]
        self.lights = [{"ison": False, "source": "init", "has_timer": False, "timer_started": 0,
                        "timer_duration": 0, "timer_remaining": 0, "mode": "white", "brightness": 100}] \
            if variant in ("dimmer", "plus_dimmer") else []
        self.covers = [{"state": "stop" if self.gen == 1 else "open", "pos": 100 if self.gen == 2 else 50,
                        "dir": "stop", "moving": None, "target": None}] \
            if variant in ("roller", "plus2pm_cover") else []
        self.energy_wh = [11.679 + i for i in range(max(n, 1))]

    # ---------- state helpers ----------
    @property
    def on(self) -> list[bool]:
        return [r["ison"] for r in self.relays]

    @property
    def brightness(self) -> int:
        return self.lights[0]["brightness"]

    @property
    def position(self) -> int:
        return self.covers[0]["pos"]

    @property
    def cover_state(self) -> str:
        return self.covers[0]["state"]

    def settle(self, idx: int = 0) -> None:
        """Let a moving roller/cover finish its travel."""
        c = self.covers[idx]
        if c["moving"] == "open":
            c["pos"] = 100
        elif c["moving"] == "close":
            c["pos"] = 0
        elif c["moving"] == "to_pos":
            c["pos"] = c["target"]
        if c["moving"]:
            c["moving"] = None
            c["target"] = None
            if self.gen == 1:
                c["state"] = "stop"
            else:
                c["state"] = "open" if c["pos"] == 100 else "closed" if c["pos"] == 0 else "stopped"

    def _watts(self, i: int) -> float:
        if self.variant in ("plus1", "shelly1"):
            return 0.0
        if self.covers:
            return 105.2 if self.covers[0]["moving"] else 0.0
        if self.lights:
            return self.load_watts if self.lights[0]["ison"] else 0.0
        return self.load_watts + i if self.relays[i]["ison"] else 0.0

    # ---------- HTTP plumbing ----------
    @staticmethod
    def _json(obj: Any, status: int = 200, extra: dict[str, str] | None = None):
        h = {"Content-Type": "application/json"}
        h.update(extra or {})
        return status, h, json.dumps(obj).encode()

    @staticmethod
    def _text(text: str, status: int, extra: dict[str, str] | None = None):
        h = {"Content-Type": "text/plain"}
        h.update(extra or {})
        return status, h, text.encode()

    def handle(self, handler, method, path, query, body):
        if self.gen == 1:
            return self._gen1(handler, method, path, query)
        return self._gen2(handler, method, path, query, body)

    # ================= Gen1 =================
    def _gen1_auth_ok(self, handler) -> bool:
        if not self.password:
            return True
        h = handler.headers.get("Authorization", "")
        if not h.startswith("Basic "):
            return False
        try:
            user, _, pw = base64.b64decode(h[6:]).decode().partition(":")
        except Exception:
            return False
        return user == "admin" and pw == self.password

    def _roller_obj(self, i):
        c = self.covers[i]
        return {"state": c["state"], "power": 105.2 if c["moving"] else 0, "is_valid": True,
                "safety_switch": False, "overtemperature": False, "stop_reason": "normal",
                "last_direction": c["dir"], "current_pos": c["pos"], "calibrating": False,
                "positioning": self.calibrated}

    def _meter_obj(self, i):
        w = self._watts(i)
        return {"power": w, "overpower": 0.0, "is_valid": True, "timestamp": int(time.time()),
                "counters": [w / 60, w / 60, w / 60],
                "total": int(self.energy_wh[min(i, len(self.energy_wh) - 1)] * 60)}

    def _n_meters(self):
        return 2 if self.covers or self.variant == "shelly25" else 1

    def _gen1(self, handler, method, path, q):
        n_out = len(self.relays) + len(self.lights) + len(self.covers)
        if path == "/shelly":                                    # unauthenticated per docs
            return self._json({"type": self.model, "mac": self.mac, "auth": bool(self.password),
                               "fw": "20230913-114008/v1.14.0-gcb84623", "discoverable": False, "longid": 1,
                               "num_outputs": n_out})
        if not self._gen1_auth_ok(handler):
            return self._text("Unauthorized", 401, {"WWW-Authenticate": f'Basic realm="{self.device_id}"'})
        first = lambda k: q.get(k, [None])[0]                     # noqa: E731
        if path == "/status":
            st: dict[str, Any] = {"wifi_sta": {"connected": True, "ssid": "Castle", "ip": "127.0.0.1", "rssi": -54},
                                  "cloud": {"enabled": False, "connected": False}, "mqtt": {"connected": False},
                                  "time": "17:42", "unixtime": int(time.time()), "serial": 1, "has_update": False,
                                  "mac": self.mac, "ram_total": 50648, "ram_free": 38376, "uptime": 39 + self.reboots}
            if self.relays:
                st["relays"] = [dict(r) for r in self.relays]
            if self.lights:
                st["lights"] = [dict(l) for l in self.lights]
            if self.covers:
                st["rollers"] = [self._roller_obj(i) for i in range(len(self.covers))]
            st["meters"] = [self._meter_obj(i) for i in range(self._n_meters())]
            if self.variant in ("shelly25", "roller", "dimmer"):         # Gen1 docs: "tmp" on Shelly 2.5 / Dimmer
                st["tmp"] = {"tC": 43.8, "tF": 110.8, "is_valid": True}
            return self._json(st)
        if path == "/settings":
            s: dict[str, Any] = {"device": {"type": self.model, "mac": self.mac, "hostname": self.device_id,
                                            "num_outputs": n_out},
                                 "login": {"enabled": bool(self.password), "unprotected": False, "username": "admin"},
                                 "fw": "20230913-114008/v1.14.0-gcb84623", "name": "Test"}
            if self.covers:
                s["mode"] = "roller"
            elif self.lights:
                s["mode"] = "white"
            elif self.variant == "shelly25":
                s["mode"] = "relay"
            return self._json(s)
        if path == "/reboot":
            self.reboots += 1
            return self._json({})
        parts = path.strip("/").split("/")
        if len(parts) == 2 and parts[0] in ("relay", "light", "roller", "meter") and parts[1].isdigit():
            kind, i = parts[0], int(parts[1])
            coll = {"relay": self.relays, "light": self.lights, "roller": self.covers,
                    "meter": [None] * self._n_meters()}[kind]
            if i >= len(coll):
                return self._text("Resource not found!", 404)
            if kind == "meter":
                return self._json(self._meter_obj(i))
            if kind in ("relay", "light"):
                obj = coll[i]
                turn = first("turn")
                if turn in ("on", "off", "toggle"):
                    obj["ison"] = (not obj["ison"]) if turn == "toggle" else turn == "on"
                    obj["source"] = "http"
                b = first("brightness")
                if kind == "light" and b is not None:
                    obj["brightness"] = max(1, min(100, int(b)))
                    obj["source"] = "http"
                return self._json(dict(obj))
            c = self.covers[i]
            go = first("go")
            if go in ("open", "close"):
                c["moving"], c["state"], c["dir"] = go, go, go
            elif go == "stop":
                c["moving"], c["state"], c["target"] = None, "stop", None
            elif go == "to_pos":
                pos = int(first("roller_pos") or 0)
                c["moving"], c["target"] = "to_pos", max(0, min(100, pos))
                c["state"] = "open" if c["target"] > c["pos"] else "close"
                c["dir"] = c["state"]
            return self._json(self._roller_obj(i))
        return self._text("Resource not found!", 404)

    # ================= Gen2 =================
    def _challenge(self):
        nonce = base64.b64encode(secrets.token_bytes(12)).decode()
        self._nonces[nonce] = 0
        return self._json({"code": 401, "message": "Unauthorized"}, 401, {
            "WWW-Authenticate": f'Digest qop="auth", realm="{self.device_id}", nonce="{nonce}", algorithm=SHA-256'})

    def _gen2_auth_ok(self, handler, method: str):
        """True if authorised, else a challenge response tuple."""
        if not self.password:
            return True
        h = handler.headers.get("Authorization", "")
        if not h.lower().startswith("digest "):
            return self._challenge()
        fields = {}
        for part in _split_header(h[7:]):
            k, _, v = part.partition("=")
            fields[k.strip().lower()] = v.strip().strip('"')
        try:
            ok = (fields.get("username") == "admin" and fields.get("realm") == self.device_id
                  and fields.get("algorithm", "SHA-256").upper() == "SHA-256" and fields.get("qop") == "auth"
                  and fields["nonce"] in self._nonces)
            if ok:
                nc = int(fields["nc"], 16)
                ha1 = _sha256(f"admin:{self.device_id}:{self.password}")
                ha2 = _sha256(f"{method}:{fields['uri']}")
                expect = _sha256(f"{ha1}:{fields['nonce']}:{fields['nc']}:{fields['cnonce']}:auth:{ha2}")
                ok = fields.get("response") == expect and nc > self._nonces[fields["nonce"]]
                if ok:
                    self._nonces[fields["nonce"]] = nc
        except (KeyError, ValueError):
            ok = False
        return True if ok else self._challenge()

    def _dev_info(self):
        return {"name": None, "id": self.device_id, "mac": self.mac, "slot": 1, "model": self.model, "gen": 2,
                "fw_id": "20231107-164738/1.0.8-g8bb1e3b", "ver": "1.0.8", "app": _APP[self.variant],
                "auth_en": bool(self.password), "auth_domain": self.device_id if self.password else None}

    def _switch_status(self, i):
        r = self.relays[i]
        st = {"id": i, "source": r["source"], "output": r["ison"]}
        if self.variant != "plus1":
            st.update({"apower": self._watts(i), "voltage": 230.1, "current": round(self._watts(i) / 230.1, 3),
                       "freq": 50, "aenergy": {"total": self.energy_wh[i], "by_minute": [0, 0, 0],
                                               "minute_ts": int(time.time())}})
        st["temperature"] = {"tC": 53.3, "tF": 127.9}
        return st

    def _cover_status(self, i):
        c = self.covers[i]
        st = {"id": i, "source": "HTTP", "state": c["state"], "apower": self._watts(i), "voltage": 233,
              "current": 0, "pf": 0, "freq": 50,
              "aenergy": {"total": 48.996, "by_minute": [0, 0, 0], "minute_ts": int(time.time())},
              "temperature": {"tC": 55.4, "tF": 131.7}, "pos_control": self.calibrated,
              "last_direction": None if c["dir"] == "stop" else c["dir"]}
        if self.calibrated:
            st["current_pos"] = c["pos"]
            if c["moving"] == "to_pos":
                st["target_pos"] = c["target"]
        if c["moving"]:
            st["move_timeout"] = 60
            st["move_started_at"] = time.time()
        return st

    def _light_status(self, i):
        l = self.lights[i]
        return {"id": i, "source": l["source"], "output": l["ison"], "brightness": l["brightness"]}

    def _all_status(self):
        st: dict[str, Any] = {"ble": {}, "cloud": {"connected": False}, "mqtt": {"connected": False},
                              "sys": {"mac": self.mac, "restart_required": False, "time": "16:06",
                                      "unixtime": int(time.time()), "uptime": 11081, "ram_size": 254744,
                                      "ram_free": 151560, "fs_size": 458752, "fs_free": 180224, "cfg_rev": 26},
                              "wifi": {"sta_ip": "127.0.0.1", "status": "got ip", "ssid": "Castle", "rssi": -50},
                              "ws": {"connected": False}}
        for i in range(len(self.relays)):
            st[f"input:{i}"] = {"id": i, "state": False}
            st[f"switch:{i}"] = self._switch_status(i)
        for i in range(len(self.lights)):
            st[f"light:{i}"] = self._light_status(i)
        for i in range(len(self.covers)):
            st[f"cover:{i}"] = self._cover_status(i)
        return st

    @staticmethod
    def _err(code, msg, http=400):
        return ("error", {"code": code, "message": msg}, http)

    @staticmethod
    def _component(coll, params):
        if "id" not in params:
            return None, ShellySim._err(-103, "Missing required 'id'")
        i = params["id"]
        if not isinstance(i, int) or isinstance(i, bool):
            return None, ShellySim._err(-103, "Invalid argument 'id': expected number")
        if not 0 <= i < len(coll):
            return None, ShellySim._err(-105, f"Bad id={i}")
        return i, None

    def _rpc(self, method: str, params: dict[str, Any]):
        """Returns ("result", obj, 200) or ("error", {...}, http)."""
        ok = lambda v=None: ("result", v, 200)    # noqa: E731
        if method == "Shelly.GetDeviceInfo":
            return ok(self._dev_info())
        if method == "Shelly.GetStatus":
            return ok(self._all_status())
        if method == "Shelly.Reboot":
            self.reboots += 1
            return ok(None)
        if method in ("Switch.Set", "Switch.Toggle", "Switch.GetStatus"):
            i, err = self._component(self.relays, params)
            if err:
                return err
            r = self.relays[i]
            if method == "Switch.GetStatus":
                return ok(self._switch_status(i))
            was = r["ison"]
            if method == "Switch.Set":
                if not isinstance(params.get("on"), bool):
                    return self._err(-103, "Missing required 'on'")
                r["ison"] = params["on"]
            else:
                r["ison"] = not was
            r["source"] = "HTTP"
            return ok({"was_on": was})
        if method in ("Light.Set", "Light.Toggle", "Light.GetStatus"):
            i, err = self._component(self.lights, params)
            if err:
                return err
            l = self.lights[i]
            if method == "Light.GetStatus":
                return ok(self._light_status(i))
            if method == "Light.Toggle":
                l["ison"] = not l["ison"]
            else:
                if not any(k in params for k in ("on", "brightness", "offset")):
                    return self._err(-103, "At least one of 'on', 'brightness' or 'offset' is required")
                if "on" in params:
                    if not isinstance(params["on"], bool):
                        return self._err(-103, "Invalid argument 'on'")
                    l["ison"] = params["on"]
                if "brightness" in params:
                    b = params["brightness"]
                    if not isinstance(b, (int, float)) or isinstance(b, bool) or not 0 <= b <= 100:
                        return self._err(-103, "Invalid argument 'brightness': expected number in [0, 100]")
                    l["brightness"] = b
            l["source"] = "HTTP"
            return ok(None)
        if method in ("Cover.Open", "Cover.Close", "Cover.Stop", "Cover.GoToPosition", "Cover.GetStatus"):
            i, err = self._component(self.covers, params)
            if err:
                return err
            c = self.covers[i]
            if method == "Cover.GetStatus":
                return ok(self._cover_status(i))
            if method == "Cover.Open":
                c["moving"], c["state"], c["dir"] = "open", "opening", "open"
            elif method == "Cover.Close":
                c["moving"], c["state"], c["dir"] = "close", "closing", "close"
            elif method == "Cover.Stop":
                c["moving"], c["state"], c["target"] = None, "stopped", None
            else:
                pos = params.get("pos")
                if not isinstance(pos, (int, float)) or isinstance(pos, bool) or not 0 <= pos <= 100:
                    return self._err(-103, "Missing or invalid 'pos'")
                if not self.calibrated:
                    return self._err(-109, "Cover is not calibrated", 400)
                c["moving"], c["target"] = "to_pos", int(pos)
                c["state"] = "opening" if pos > c["pos"] else "closing"
                c["dir"] = "open" if pos > c["pos"] else "close"
            return ok(None)
        return self._err(404, f"No handler for {method}", 404)

    @staticmethod
    def _coerce(v: str):
        try:
            return json.loads(v)          # true, false, 12, 1.5, "str"
        except ValueError:
            return v

    def _gen2(self, handler, method, path, q, body):
        if path == "/shelly":                                           # unauthenticated per docs
            return self._json(self._dev_info())
        auth = self._gen2_auth_ok(handler, method)
        if auth is not True:
            return auth
        if path.startswith("/rpc/"):
            name = path[5:]
            if method == "GET":
                params = {k: self._coerce(v[-1]) for k, v in q.items()}
            else:
                try:
                    params = json.loads(body or b"{}")
                except ValueError:
                    return self._json({"code": -32700, "message": "Parse error"}, 400)
            kind, val, http = self._rpc(name, params)
            return self._json(val, http)           # bare result / bare error object
        if path == "/rpc" and method == "POST":
            try:
                frame = json.loads(body or b"{}")
                m, params, fid = frame["method"], frame.get("params") or {}, frame.get("id")
            except (ValueError, KeyError, AttributeError):
                return self._json({"code": -32700, "message": "Parse error"}, 400)
            kind, val, http = self._rpc(m, params)
            out: dict[str, Any] = {"id": fid, "src": self.device_id}
            if kind == "error":
                out["error"] = val
            elif val is None:
                out[self.null_result_key] = None
            else:
                out["result"] = val
            return self._json(out)
        return self._text("Not found", 404)
