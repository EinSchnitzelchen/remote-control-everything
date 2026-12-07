"""Tasmota simulator, written from the vendor documentation (NOT from the adapter).

Doc sources (fetched while writing):
  https://tasmota.github.io/docs/Commands/
     - web request form: http://<ip>/cm?user=<username>&password=<password>&cmnd=Power%20On
     - Power / Power<x>: 0|off|false, 1|on|true, 2|toggle (3|blink, 4|blinkoff not simulated); no argument = query;
       Power0 addresses all outputs; reply {"POWER":"ON"} (single output) or {"POWER1":"ON"} (several outputs)
     - Dimmer 0..100 (+ / - step 10), Color #RRGGBB or r,g,b (0..255), CT 153..500 (+ / - step 34)
     - SetOption20: "Update of Dimmer/Color/CT without turning power on", default 0 -> by default these commands DO
       turn the light on
     - Restart 1 (restart), Restart 99 (force restart); Status [0..11]; Status 8 deprecated, Status 10 replaces it;
       Status 11 = StatusSTS
  https://tasmota.github.io/docs/JSON-Status-Responses/
     - Status 0 = Status + StatusPRM + StatusFWR + StatusLOG + StatusMEM + StatusNET + StatusMQT + StatusTIM +
       StatusSNS + StatusSTS; StatusSTS holds POWER / POWER<n>, Dimmer, Color, HSBColor, White, CT, Channel, Wifi
       {AP, SSId, RSSI, ...}; StatusSNS holds {"Time", "ENERGY": {Total, Yesterday, Today, Power, Factor, Voltage,
       Current}} (newer firmware adds TotalStartTime, Period, ApparentPower, ReactivePower)
  Behaviour stated in the task brief rather than on those pages: unknown command -> {"Command":"Unknown"} (HTTP 200);
  protected device without credentials -> {"WARNING":"Need user=<username>&password=<password>"} with HTTP 401 (newer
  firmware) or 200 (older firmware; constructor `auth_status`).

Documentation gaps filled by judgement (flagged):
  - the docs never say what `Power3` does on a 2-relay device: simulated as unknown command.
  - `Dimmer` on a device without a light: simulated as unknown command; `Dimmer 0` on a light switches it off.
  - Color: only the "#RRGGBB" spelling is documented; the simulator also accepts bare RRGGBB (as the real firmware does).
  - '+' in a query string is decoded to a space (ESP8266WebServer does that); the docs only show %20.
  - Backlog: executed in order, replies merged into one object.

Variants (constructor `variant`): "relay" (Sonoff Basic), "relay2" (Sonoff Dual R2), "bulb" (RGBCW light),
"plug_energy" (Sonoff Pow R2: relay + ENERGY sensor).
"""
from __future__ import annotations

import colorsys
import json
import time
from typing import Any

from ._server import BaseSim, SimPortBusy  # noqa: F401  (re-exported)

_MODULE = {"relay": (1, "Sonoff Basic"), "relay2": (39, "Sonoff Dual R2"), "bulb": (18, "Generic"),
           "plug_energy": (43, "Sonoff Pow R2")}
WARNING = "Need user=<username>&password=<password>"


class TasmotaSim(BaseSim):
    def __init__(self, variant: str = "relay", *, password: str | None = None, port: int = 80,
                 auth_status: int = 401, load_watts: float = 42.0, setoption20: bool = False):
        super().__init__(port)
        if variant not in _MODULE:
            raise ValueError(variant)
        self.variant = variant
        self.password = password
        self.auth_status = auth_status
        self.load_watts = load_watts
        self.setoption20 = setoption20
        self.module_id, self.module_name = _MODULE[variant]
        self.n_relays = 2 if variant == "relay2" else 1
        self.power = [False] * self.n_relays
        self.is_light = variant == "bulb"
        self.dimmer = 100
        self.rgb = (255, 255, 255)
        self.white = 0
        self.ct = 327
        self.restarts = 0
        self.commands: list[str] = []          # every cmnd received (after authorisation), as sent
        self.today_kwh, self.total_kwh = 0.127, 3.185

    # ---------- derived state ----------
    @property
    def on(self) -> list[bool]:
        return self.power

    def _hsb(self) -> str:
        h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in self.rgb))
        return f"{round(h * 360)},{round(s * 100)},{round(v * 100)}"

    def _color_hex(self) -> str:
        r, g, b = self.rgb
        cw = round(self.white * 2.55) if self.white else 0
        return "%02X%02X%02X%02X%02X" % (r, g, b, 0, cw)

    def _channels(self) -> list[int]:
        r, g, b = self.rgb
        return [round(r / 2.55 * self.dimmer / 100), round(g / 2.55 * self.dimmer / 100),
                round(b / 2.55 * self.dimmer / 100), 0, self.white]

    def _light_fields(self) -> dict[str, Any]:
        return {"Dimmer": self.dimmer, "Color": self._color_hex(), "HSBColor": self._hsb(), "White": self.white,
                "CT": self.ct, "Channel": self._channels()}

    def _watts(self) -> float:
        return self.load_watts if self.variant == "plug_energy" and self.power[0] else 0.0

    def _energy(self) -> dict[str, Any]:
        w = self._watts()
        return {"TotalStartTime": "2023-01-01T00:00:00", "Total": self.total_kwh, "Yesterday": 3.058,
                "Today": self.today_kwh, "Period": 0, "Power": w, "ApparentPower": w, "ReactivePower": 0,
                "Factor": 1.0 if w else 0.0, "Voltage": 231, "Current": round(w / 231, 3)}

    def _power_key(self, i: int) -> str:
        return "POWER" if self.n_relays == 1 else f"POWER{i + 1}"

    def _sts(self) -> dict[str, Any]:
        s: dict[str, Any] = {"Time": time.strftime("%Y-%m-%dT%H:%M:%S"), "Uptime": "0T02:33:26", "UptimeSec": 9206,
                             "Heap": 25, "SleepMode": "Dynamic", "Sleep": 50, "LoadAvg": 19, "MqttCount": 0}
        for i, p in enumerate(self.power):
            s[self._power_key(i)] = "ON" if p else "OFF"
        if self.is_light:
            s.update(self._light_fields())
            s.update({"Scheme": 0, "Fade": "OFF", "Speed": 1, "LedTable": "ON"})
        s["Wifi"] = {"AP": 1, "SSId": "Castle", "BSSId": "34:31:C4:00:00:00", "Channel": 6, "Mode": "11n",
                     "RSSI": 100, "Signal": -47, "LinkCount": 1, "Downtime": "0T00:00:03"}
        return s

    def _sns(self) -> dict[str, Any]:
        s: dict[str, Any] = {"Time": time.strftime("%Y-%m-%dT%H:%M:%S")}
        if self.variant == "plug_energy":
            s["ENERGY"] = self._energy()
        return s

    def _status_blocks(self) -> dict[str, dict[str, Any]]:
        n = self.n_relays
        power_field: Any = int(self.power[0]) if n == 1 else "".join("1" if p else "0" for p in self.power)
        return {
            "Status": {"Module": self.module_id, "DeviceName": "Tasmota",
                       "FriendlyName": [f"Tasmota{i + 1 if n > 1 else ''}" for i in range(n)],
                       "Topic": "tasmota_ABC123", "ButtonTopic": "0", "Power": power_field, "PowerLock": "0" * n if n > 1 else "0",
                       "PowerOnState": 3, "LedState": 1, "LedMask": "FFFF", "SaveData": 1, "SaveState": 1,
                       "SwitchTopic": "0", "SwitchMode": [0] * 8, "ButtonRetain": 0, "SwitchRetain": 0,
                       "SensorRetain": 0, "PowerRetain": 0, "InfoRetain": 0, "StateRetain": 0},
            "StatusPRM": {"Baudrate": 115200, "SerialConfig": "8N1", "GroupTopic": "tasmotas", "OtaUrl": "",
                          "RestartReason": "Software/System restart", "Uptime": "0T02:33:26", "StartupUTC": "",
                          "Sleep": 50, "CfgHolder": 4617, "BootCount": 31, "SaveCount": 100},
            "StatusFWR": {"Version": "13.4.0(tasmota)", "BuildDateTime": "2024-01-18T12:00:00", "Boot": 31,
                          "Core": "2_7_6_1", "SDK": "2.2.2-dev(38a443e)", "CpuFrequency": 80,
                          "Hardware": "ESP8266EX", "CR": "367/699"},
            "StatusLOG": {"SerialLog": 2, "WebLog": 2, "MqttLog": 0, "SysLog": 0},
            "StatusMEM": {"ProgramSize": 654, "Free": 344, "Heap": 25, "ProgramFlashSize": 1024, "FlashSize": 1024},
            "StatusNET": {"Hostname": "tasmota-ABC123-1234", "IPAddress": "127.0.0.1", "Gateway": "127.0.0.1",
                          "Subnetmask": "255.255.255.0", "DNSServer1": "127.0.0.1", "Mac": "DC:4F:22:AB:C1:23",
                          "Webserver": 2, "HTTP_API": 1, "WifiConfig": 4, "WifiPower": 17.0},
            "StatusMQT": {"MqttHost": "", "MqttPort": 1883, "MqttClientMask": "DVES_%06X", "MqttClient": "DVES_ABC123"},
            "StatusTIM": {"UTC": time.strftime("%Y-%m-%dT%H:%M:%S"), "Local": time.strftime("%Y-%m-%dT%H:%M:%S")},
            "StatusSNS": self._sns(),
            "StatusSTS": self._sts(),
        }

    # ---------- command execution ----------
    @staticmethod
    def _onoff(arg: str) -> bool | None | str:
        a = arg.lower()
        if a in ("1", "on", "true"):
            return True
        if a in ("0", "off", "false"):
            return False
        if a in ("2", "toggle"):
            return "toggle"
        return None

    def _set_power(self, i: int, val) -> None:
        self.power[i] = (not self.power[i]) if val == "toggle" else bool(val)

    def _power_reply(self, idxs: list[int]) -> dict[str, str]:
        return {self._power_key(i): "ON" if self.power[i] else "OFF" for i in idxs}

    def _execute(self, cmnd: str) -> dict[str, Any]:
        cmnd = cmnd.strip()
        name, _, arg = cmnd.partition(" ")
        arg = arg.strip()
        low = name.lower()
        if low == "backlog":
            out: dict[str, Any] = {}
            for part in arg.split(";"):
                if part.strip():
                    out.update(self._execute(part))
            return out
        if low.startswith("power"):
            suffix = low[5:]
            if suffix == "":
                idx = 1
            elif suffix.isdigit():
                idx = int(suffix)
            else:
                return {"Command": "Unknown"}
            if idx == 0:
                targets = list(range(self.n_relays))
            elif 1 <= idx <= self.n_relays:
                targets = [idx - 1]
            else:
                return {"Command": "Unknown"}
            if arg:
                v = self._onoff(arg)
                if v is None:
                    return self._power_reply(targets)
                for i in targets:
                    self._set_power(i, v)
            return self._power_reply(targets)
        if low == "status":
            blocks = self._status_blocks()
            if arg == "":
                return {"Status": blocks["Status"]}
            if arg == "0":
                return blocks
            keys = {"1": "StatusPRM", "2": "StatusFWR", "3": "StatusLOG", "4": "StatusMEM", "5": "StatusNET",
                    "6": "StatusMQT", "7": "StatusTIM", "8": "StatusSNS", "10": "StatusSNS", "11": "StatusSTS"}
            if arg in keys:
                return {keys[arg]: blocks[keys[arg]]}
            return {"Command": "Error"}
        if low == "restart":
            if arg == "1":
                self.restarts += 1
                return {"Restart": "Restarting"}
            if arg == "99":
                self.restarts += 1
                return {"Restart": "Halted"}
            return {"Restart": "1 to restart, 99 to force restart"}
        if low in ("dimmer", "color", "ct", "white", "hsbcolor") and self.is_light:
            return self._light_cmd(low, arg)
        if low == "setoption20":
            if arg in ("0", "1"):
                self.setoption20 = arg == "1"
            return {"SetOption20": "ON" if self.setoption20 else "OFF"}
        return {"Command": "Unknown"}

    def _auto_on(self) -> dict[str, str]:
        """Dimmer/Color/CT switch the light on unless SetOption20 is set; returns the POWER key if it changed."""
        if self.setoption20 or self.power[0]:
            return {}
        self.power[0] = True
        return {"POWER": "ON"}

    def _light_cmd(self, low: str, arg: str) -> dict[str, Any]:
        if low == "dimmer":
            if arg == "":
                return {"Dimmer": self.dimmer}
            if arg == "+":
                v = min(100, self.dimmer + 10)
            elif arg == "-":
                v = max(0, self.dimmer - 10)
            elif arg.isdigit() and 0 <= int(arg) <= 100:
                v = int(arg)
            else:
                return {"Dimmer": self.dimmer}
            out: dict[str, Any] = {}
            if v == 0:
                if self.power[0]:
                    out["POWER"] = "OFF"
                self.power[0] = False
                return {**out, "Dimmer": self.dimmer}      # stored dimmer stays, light is off
            self.dimmer = v
            out.update(self._auto_on())
            out["Dimmer"] = v
            return out
        if low == "ct":
            if arg == "":
                return {"CT": self.ct}
            if arg in ("+", "-"):
                v = max(153, min(500, self.ct + (34 if arg == "+" else -34)))
            elif arg.isdigit() and 153 <= int(arg) <= 500:
                v = int(arg)
            else:
                return {"CT": self.ct}
            self.ct, self.rgb, self.white = v, (0, 0, 0), 100
            out = self._auto_on()
            out.update({"CT": v, "Channel": self._channels()})
            return out
        if low == "color":
            if arg == "":
                return {"Color": self._color_hex()}
            rgb = None
            h = arg.lstrip("#")
            if "," in arg:
                try:
                    vals = [int(x) for x in arg.split(",")]
                    if len(vals) == 3 and all(0 <= x <= 255 for x in vals):
                        rgb = tuple(vals)
                except ValueError:
                    pass
            elif len(h) in (6, 10) and all(c in "0123456789abcdefABCDEF" for c in h):
                rgb = (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
            if rgb is None:
                return {"Color": self._color_hex()}
            self.rgb, self.white = rgb, 0
            out = self._auto_on()
            out.update({"Color": self._color_hex(), "HSBColor": self._hsb(), "White": 0, "Channel": self._channels()})
            return out
        return {"Command": "Unknown"}

    # ---------- HTTP ----------
    def handle(self, handler, method, path, query, body):
        def reply(obj, status=200):
            return status, {"Content-Type": "application/json"}, json.dumps(obj).encode()

        if path != "/cm":
            return 404, {"Content-Type": "text/plain"}, b"Not found"
        first = lambda k: (query.get(k) or [None])[0]       # noqa: E731
        if self.password is not None and not (first("user") == "admin" and first("password") == self.password):
            return reply({"WARNING": WARNING}, self.auth_status)
        cmnd = first("cmnd")
        if cmnd is None:
            return reply({"Command": "Unknown"})
        self.commands.append(cmnd)
        return reply(self._execute(cmnd))
