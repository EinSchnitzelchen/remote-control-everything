"""Turn evidence about a host into a device class, a label and the adapters that can drive it.

Rule order (strongest first): SSDP model/manufacturer/ST -> mDNS service types -> open ports
-> hostname patterns -> MAC vendor. Each rule yields candidates with a confidence; the best
candidate wins, but *all* matching adapters are kept (an Android TV speaks Cast too).

The mDNS/SSDP signature tables come from Home Assistant (Apache-2.0, see NOTICE) and are
stored as JSON in fingerprints/. CLASSES below maps their integration "domain" to our vocabulary.
"""
from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .models import Host, Identification

_FP = Path(__file__).parent / "fingerprints"


@dataclass(frozen=True)
class ClassInfo:
    device_class: str
    label: str
    adapters: tuple[str, ...] = ()
    needs_pairing: bool = False
    needs_login: bool = False
    note: str | None = None


# HA integration domain -> our class. Adapters are module names under rce/adapters/.
CLASSES: dict[str, ClassInfo] = {
    "cast": ClassInfo("cast", "Google Cast", ("cast",)),
    "androidtv_remote": ClassInfo("android_tv", "Android TV / Google TV", ("androidtv_remote", "cast"), needs_pairing=True),
    "androidtv": ClassInfo("android_tv_adb", "Android TV (ADB)", ("androidtv_adb",), needs_pairing=True),
    "samsungtv": ClassInfo("samsung_tv", "Samsung Smart TV (Tizen)", ("samsung_tizen", "wol"), needs_pairing=True),
    "webostv": ClassInfo("lg_tv", "LG webOS TV", ("lg_webos", "wol"), needs_pairing=True),
    "braviatv": ClassInfo("sony_tv", "Sony Bravia TV", ("sony_bravia", "androidtv_remote", "wol"), needs_pairing=True),
    "philips_js": ClassInfo("philips_tv", "Philips TV (JointSpace)", (), note="Speaks the Philips JointSpace API; rce has no adapter for it."),
    "roku": ClassInfo("roku", "Roku", (), note="Speaks Roku ECP on port 8060; rce has no adapter for it."),
    "apple_tv": ClassInfo("apple_tv", "Apple TV / HomePod", ("apple_tv",), needs_pairing=True),
    "hue": ClassInfo("hue_bridge", "Philips Hue Bridge", ("hue",), needs_pairing=True),
    "shelly": ClassInfo("shelly", "Shelly relay/dimmer", ("shelly",)),
    "esphome": ClassInfo("esphome", "ESPHome device", ("esphome",), needs_pairing=True),
    "tasmota": ClassInfo("tasmota", "Tasmota device", ("tasmota",)),
    "sonos": ClassInfo("sonos", "Sonos speaker", ("sonos",)),
    "denonavr": ClassInfo("denon", "Denon / Marantz receiver", ("denon", "wol")),
    "heos": ClassInfo("denon", "Denon / Marantz (HEOS)", ("denon", "wol")),
    "dlna_dmr": ClassInfo("dlna_renderer", "DLNA media renderer", ("dlna",)),
    "dlna_dms": ClassInfo("media_server", "DLNA media server", (), note="Serves media; nothing to control."),
    "roomba": ClassInfo("roomba", "iRobot Roomba", ("roomba",), needs_pairing=True),
    "roborock": ClassInfo("roborock", "Roborock vacuum", ("roborock",), needs_login=True),
    "xiaomi_miio": ClassInfo("miio", "Xiaomi / miIO device", ("miio",), needs_login=True),
    "yeelight": ClassInfo("miio", "Yeelight (miIO)", ("miio",), needs_login=True),
    "dreame": ClassInfo("miio", "Dreame vacuum (miIO)", ("miio",), needs_login=True),
    "tplink": ClassInfo("kasa", "TP-Link Kasa / Tapo", ("kasa",), needs_login=True),
    "ecovacs": ClassInfo("ecovacs", "Ecovacs Deebot", (), note="Cloud-only API; no local control possible."),
    "homekit_controller": ClassInfo("homekit_accessory", "HomeKit accessory", (), note="HomeKit pairing requires a HomeKit controller; rce has no adapter."),
    "matter": ClassInfo("matter", "Matter device", (), note="Needs a Matter controller (e.g. matterjs-server); rce has no adapter."),
    "ipp": ClassInfo("printer", "Network printer", (), note="Printers are listed, not controlled."),
    "brother": ClassInfo("printer", "Brother printer", (), note="Printers are listed, not controlled."),
    "synology_dsm": ClassInfo("nas", "Synology NAS", (), note="NAS detected; wake via WoL only.", ),
    "qnap": ClassInfo("nas", "QNAP NAS", (), note="NAS detected; wake via WoL only."),
    "fritz": ClassInfo("router", "AVM FRITZ!Box", ("fritz",), needs_login=True),
    "fritzbox_callmonitor": ClassInfo("router", "AVM FRITZ!Box", ("fritz",), needs_login=True),
    "plex": ClassInfo("media_server", "Plex Media Server", (), note="Media server; use Plex clients to control playback."),
    "octoprint": ClassInfo("printer3d", "OctoPrint 3D printer", (), note="Offers the OctoPrint REST API; rce has no adapter for it."),
    "spotify": ClassInfo("software", "Spotify Connect endpoint", ()),
    "playstation_network": ClassInfo("playstation", "PlayStation", ("playstation", "wol"), needs_login=True),
    "xbox": ClassInfo("xbox", "Xbox", ("xbox",), needs_login=True),
    "nvidia_shield": ClassInfo("android_tv", "NVIDIA Shield", ("androidtv_remote", "cast"), needs_pairing=True),
    "wled": ClassInfo("wled", "WLED LED controller", (), note="Offers the WLED JSON API over HTTP; its values can get a panel (rce survey), rce has no adapter."),
    "tuya": ClassInfo("tuya", "Tuya / Smart Life device", (), note="Speaks a local protocol, but every command needs a key that only the Tuya account hands out; rce has no adapter."),
    "homeassistant": ClassInfo("home_assistant", "Home Assistant", (), note="Already a controller; use its API directly."),
    "vestel": ClassInfo("vestel_tv", "Vestel-based Smart TV (Telefunken, Toshiba, JVC, Hitachi, Finlux ...)", ("vestel", "dlna", "wol")),
    "ewelink": ClassInfo("ewelink", "Sonoff / eWeLink switch", ("ewelink",), needs_login=True),
    "blink": ClassInfo("blink", "Blink camera / Sync Module", (),
                       note="Blink (an Amazon company) has no local API; cameras are reached through the Blink cloud only."),
    "ring": ClassInfo("ring", "Ring doorbell / camera", (),
                      note="Ring has no local API; devices are reached through the Ring cloud only."),
    "amazon_device": ClassInfo("amazon_echo", "Amazon Echo", ("alexa",), needs_login=True,
                               note="No local API: an Echo is controlled through the Amazon cloud, which needs the user's agreement first (rce cloud allow alexa)."),
    "fire_tv_mdns": ClassInfo("fire_tv", "Amazon Fire TV", ("androidtv_adb",), needs_pairing=True),
    "vizio": ClassInfo("vizio_tv", "Vizio SmartCast TV", (), note="Speaks the Vizio SmartCast API; rce has no adapter for it."),
    "nvidia_gamestream": ClassInfo("gamestream_pc", "PC with NVIDIA GameStream / Sunshine", ("windows_pc", "wol")),
    "ssh_host": ClassInfo("linux_host", "Linux / Unix host", ("ssh_host", "wol")),
    "smb_host": ClassInfo("windows_pc", "Windows PC (SMB)", ("windows_pc", "wol")),
}

# Domains that describe a protocol rather than a product; they must not outrank a vendor match.
GENERIC_DOMAIN_CONFIDENCE: dict[str, float] = {
    "dlna_dmr": 0.6, "dlna_dms": 0.5, "matter": 0.45, "homekit_controller": 0.6, "spotify": 0.3,
    "ipp": 0.7, "ssh_host": 0.5, "smb_host": 0.5, "amazon_device": 0.6, "cast": 0.85,
}

GENERIC = {
    "router": ClassInfo("router", "Router / gateway", ("wol",)),
    "windows_pc": ClassInfo("windows_pc", "Windows PC", ("windows_pc", "wol")),
    "linux_host": ClassInfo("linux_host", "Linux / Unix host", ("ssh_host", "wol")),
    "mac": ClassInfo("mac", "Apple Mac", ("ssh_host", "wol")),
    "phone_android": ClassInfo("phone_android", "Android phone / tablet", (), note="Phones are listed, not controlled."),
    "phone_ios": ClassInfo("phone_ios", "iPhone / iPad", (), note="Phones are listed, not controlled."),
    "amazon_echo": ClassInfo("amazon_echo", "Amazon Echo", ("alexa",), needs_login=True,
                             note="No local API: an Echo is controlled through the Amazon cloud, which needs the user's agreement first (rce cloud allow alexa)."),
    "fire_tv": ClassInfo("fire_tv", "Amazon Fire TV", ("androidtv_adb",), needs_pairing=True),
    "adb_device": ClassInfo("adb_device", "Android device with ADB enabled", ("androidtv_adb",), needs_pairing=True),
    "esp_device": ClassInfo("esp_device", "ESP8266/ESP32 device", ("tasmota",), note="Could be Tasmota, ESPHome or other firmware; try the Tasmota adapter."),
    "printer": ClassInfo("printer", "Network printer", (), note="Printers are listed, not controlled."),
    "nas": ClassInfo("nas", "NAS", ("wol",), note="NAS detected; wake via WoL only."),
    "modbus_device": ClassInfo("modbus_device", "Device with Modbus (heat pump, inverter, wallbox, meter)", (),
                               note="Modbus TCP is open: its registers can be read without a login. With the maker's "
                                    "register list its values get a panel (rce panel)."),
    "smart_tv": ClassInfo("smart_tv", "Smart TV", ("wol",),
                          note="The maker says TV, but the set did not announce a control protocol. Switch it on and scan "
                               "again; `rce survey` shows what it offers."),
    "media_player": ClassInfo("media_player", "Streaming box / receiver", (),
                              note="Listed. `rce survey` shows whether it offers DLNA or Cast."),
    "speaker": ClassInfo("speaker", "Network speaker / AV receiver", (),
                         note="Many accept DLNA: `rce survey`, then --adapter dlna if a MediaRenderer shows up."),
    "game_console": ClassInfo("game_console", "Game console", (), note="Listed; only PlayStation and Xbox have adapters."),
    "camera": ClassInfo("camera", "Camera / doorbell", (),
                        note="Cameras stream over RTSP or their maker's cloud, with their own login; listed, not controlled."),
    "appliance": ClassInfo("appliance", "Home appliance", (),
                           note="Appliances usually talk only to their maker's cloud; `rce survey` shows whether this one offers more."),
    "climate": ClassInfo("climate", "Heating / climate device", (),
                         note="If it offers readable values (Modbus, a status page), they get a panel: rce survey, then rce panel."),
    "energy": ClassInfo("energy", "Solar / energy device", (),
                        note="Inverters, meters and wallboxes often offer readable values (Modbus, a status page): rce survey, then rce panel."),
    "smart_home": ClassInfo("smart_home", "Smart home device / hub", (),
                            note="No adapter for this maker yet; `rce survey` shows what it offers."),
    "access_point": ClassInfo("access_point", "Access point / repeater / switch", (), note="Network gear: listed, not controlled."),
    "iot_unknown": ClassInfo("iot_unknown", "Smart device (unknown make)", ()),
    "unknown": ClassInfo("unknown", "Unknown device", ()),
}


def _load(name: str) -> dict:
    try:
        return json.loads((_FP / name).read_text(encoding="utf-8"))
    except Exception:
        return {}


HA_ZEROCONF: dict[str, list[dict]] = _load("ha_zeroconf.json")
for _stype, _rules in _load("rce_zeroconf.json").items():
    HA_ZEROCONF.setdefault(_stype, [])
    for _r in _rules:
        if _r not in HA_ZEROCONF[_stype]:
            HA_ZEROCONF[_stype].append(_r)
HA_SSDP: dict[str, list[dict]] = _load("ha_ssdp.json")

_SSDP_KEYS = {"st": "st", "manufacturer": "manufacturer", "deviceType": "deviceType",
              "modelName": "modelName", "modelDescription": "modelDescription", "nt": "st"}

PORT_RULES: list[tuple[set[int], str, float, str]] = [
    ({8001, 8002}, "samsungtv", 0.75, "Samsung TV REST/WebSocket port open"),
    ({3000, 3001}, "webostv", 0.6, "LG webOS port open"),
    ({6466}, "androidtv_remote", 0.8, "Android TV remote port open"),
    ({8009}, "cast", 0.7, "Google Cast port open"),
    ({1400}, "sonos", 0.7, "Sonos port 1400 open"),
    ({1255}, "heos", 0.7, "HEOS CLI port open"),
    ({58867}, "roborock", 0.7, "Roborock local port open"),
    ({6053}, "esphome", 0.8, "ESPHome native API port open"),
    ({8060}, "roku", 0.7, "Roku ECP port open"),
    ({1925, 1926}, "philips_js", 0.7, "Philips JointSpace port open"),
    ({56789, 56790}, "vestel", 0.85, "Vestel SmartCenter port open"),
    ({49000}, "fritz", 0.8, "TR-064 port open"),
    ({55443}, "@amazon_echo", 0.8, "Amazon Echo local port open"),
    ({5555}, "@adb_device", 0.6, "ADB over TCP open"),
    ({3389, 5985}, "@windows_pc", 0.7, "RDP / WinRM open"),
    ({631, 9100}, "@printer", 0.6, "IPP / JetDirect open"),
    ({5000}, "@nas", 0.4, "Port 5000 open (Synology DSM?)"),
    ({62078}, "@phone_ios", 0.8, "iOS lockdown port open"),
    ({502}, "@modbus_device", 0.45, "Modbus TCP port open"),
]

HOSTNAME_RULES: list[tuple[str, str, float]] = [
    (r"^(android|galaxy|pixel|oneplus|xiaomi|redmi|huawei|oppo|poco)[-_]", "@phone_android", 0.55),
    (r"^(iphone|ipad)", "@phone_ios", 0.6),
    (r"^(echo|amazon-|alexa)", "@amazon_echo", 0.6),
    (r"^(firetv|fire-tv|amazon-fire|aftm|aftt)", "@fire_tv", 0.6),
    (r"^(macbook|imac|mac-mini|mac-studio|.*s-mac(book)?)", "@mac", 0.6),
    (r"^(desktop-|laptop-|win-|pc-)", "@windows_pc", 0.5),
    (r"^(raspberrypi|rpi|ubuntu|debian|linux)", "@linux_host", 0.5),
    (r"^(shelly)", "shelly", 0.7),
    (r"^(tasmota)", "tasmota", 0.7),
    (r"^(esp[-_]?\w*|wled)", "@esp_device", 0.5),
    (r"^(roborock)", "roborock", 0.7),
    (r"^(irobot|roomba)", "roomba", 0.7),
    (r"^(sonos)", "sonos", 0.6),
    (r"^(hue|philips-hue)", "hue", 0.6),
    (r"^(fritz\.box|fritz)", "fritz", 0.7),
    (r"^(ps4|ps5|playstation)", "playstation_network", 0.7),
    (r"^(xbox)", "xbox", 0.7),
    (r"^(brother|hp\w*|epson|canon)\w*", "@printer", 0.4),
    (r"^(synology|diskstation|qnap|nas)", "@nas", 0.6),
    (r"^(chromecast|google-home|google-nest|nest-)", "cast", 0.6),
    (r"^(appletv|apple-tv|homepod)", "apple_tv", 0.6),
    (r"^(lgwebos|lg-)", "webostv", 0.5),
    (r"^(samsung|tizen)", "samsungtv", 0.4),
    (r"^(bravia|sony)", "braviatv", 0.5),
]

VENDOR_RULES: list[tuple[str, str, float]] = [
    ("amazon", "@amazon_echo", 0.35), ("ring", "ring", 0.5), ("roborock", "roborock", 0.6), ("sonos", "sonos", 0.6),
    ("signify", "hue", 0.5), ("philips lighting", "hue", 0.5), ("avm", "fritz", 0.5),
    ("raspberry", "@linux_host", 0.5), ("espressif", "@esp_device", 0.5), ("allterco", "shelly", 0.6),
    ("shelly", "shelly", 0.6), ("tuya", "tuya", 0.5), ("xiaomi", "xiaomi_miio", 0.35),
    ("dreame", "dreame", 0.5), ("ecovacs", "ecovacs", 0.6), ("irobot", "roomba", 0.6),
    ("google", "cast", 0.4), ("nintendo", "@iot_unknown", 0.3), ("sony interactive", "playstation_network", 0.6),
    ("apple", "@phone_ios", 0.3), ("tp-link", "tplink", 0.4), ("synology", "@nas", 0.6),
    ("qnap", "qnap", 0.6), ("denon", "denonavr", 0.6), ("d&m holdings", "denonavr", 0.6),
    ("lg electronics", "webostv", 0.4), ("lg innotek", "webostv", 0.35), ("samsung", "samsungtv", 0.3),
    ("skyworth", "androidtv_remote", 0.3), ("hisense", "androidtv_remote", 0.3), ("tcl", "androidtv_remote", 0.3),
    ("brother", "@printer", 0.5), ("hewlett packard", "@printer", 0.4), ("hp inc", "@printer", 0.4),
    ("seiko epson", "@printer", 0.5), ("canon", "@printer", 0.4), ("microsoft", "@windows_pc", 0.3),
    ("intel", "@windows_pc", 0.25), ("realtek", "@windows_pc", 0.2), ("asustek", "@windows_pc", 0.25),
    ("gigabyte", "@windows_pc", 0.3), ("micro-star", "@windows_pc", 0.3), ("dell", "@windows_pc", 0.3),
    ("lenovo", "@windows_pc", 0.3), ("bilian", "@iot_unknown", 0.3), ("altobeam", "@iot_unknown", 0.3),
    ("earda", "androidtv_remote", 0.25), ("chongqing fugui", "braviatv", 0.25), ("vestel", "vestel", 0.6),
]


BRAND_OVERRIDES: dict[str, tuple[str, ...]] = {
    "androidtv_remote": ("braviatv", "philips_js", "nvidia_shield", "fire_tv_mdns"),
    "cast": ("braviatv", "webostv", "samsungtv", "androidtv_remote"),
    "dlna_dmr": ("braviatv", "webostv", "samsungtv", "denonavr", "sonos", "philips_js", "vestel"),
}


def _info(key: str) -> ClassInfo:
    if key.startswith("@"):
        return GENERIC.get(key[1:], GENERIC["unknown"])
    return CLASSES.get(key) or ClassInfo(key, f"{key} (known to Home Assistant)", (),
                                         note=f"Home Assistant integration '{key}' handles this; no rce adapter yet.")


def _glob(pattern: str, value: str) -> bool:
    return fnmatch.fnmatch(value.lower(), pattern.lower())


def _mdns_candidates(host: Host) -> list[tuple[str, float, str]]:
    out = []
    for det, stype in zip(host.details("service_type"), host.values("service_type")):
        instance = (det.get("instance") or "").lower()
        props = {k.lower(): v for k, v in (det.get("props") or {}).items()}
        for rule in HA_ZEROCONF.get(stype, []):
            domain = rule.get("domain")
            if not domain:
                continue
            if "name" in rule and not _glob(rule["name"], instance):
                continue
            ok = True
            for pk, pv in (rule.get("properties") or {}).items():
                if not _glob(str(pv), str(props.get(pk.lower(), ""))):
                    ok = False
                    break
            if ok:
                conf = GENERIC_DOMAIN_CONFIDENCE.get(domain, 0.9)
                out.append((domain, conf, f"mDNS {stype}" + (f" ({instance})" if instance else "")))
    return out


def _ssdp_candidates(host: Host) -> list[tuple[str, float, str]]:
    fields = {
        "st": host.values("st") + host.values("service"),
        "manufacturer": host.values("manufacturer"),
        "deviceType": host.values("deviceType"),
        "modelName": host.values("modelName"),
        "modelDescription": host.values("modelDescription"),
    }
    if not any(fields.values()):
        return []
    out = []
    for domain, rules in HA_SSDP.items():
        for rule in rules:
            ok = True
            for k, pattern in rule.items():
                fk = _SSDP_KEYS.get(k)
                if not fk:
                    continue
                if not any(_glob(str(pattern), v) for v in fields.get(fk, [])):
                    ok = False
                    break
            if ok and rule:
                conf = GENERIC_DOMAIN_CONFIDENCE.get(domain, 0.95)
                out.append((domain, conf, f"SSDP {', '.join(f'{k}={v}' for k, v in rule.items())}"))
    # Manufacturer hints HA does not need because it has dedicated integrations
    for manu in fields["manufacturer"]:
        m = manu.lower()
        if m.startswith("sony"):
            out.append(("braviatv", 0.85, f"SSDP manufacturer={manu}"))
        elif "samsung" in m:
            out.append(("samsungtv", 0.8, f"SSDP manufacturer={manu}"))
        elif m.startswith("lg "):
            out.append(("webostv", 0.8, f"SSDP manufacturer={manu}"))
        elif "denon" in m or "marantz" in m:
            out.append(("denonavr", 0.85, f"SSDP manufacturer={manu}"))
        elif "sonos" in m:
            out.append(("sonos", 0.85, f"SSDP manufacturer={manu}"))
        elif m.startswith("access co"):     # ACCESS NetFront DLNA stack = Vestel-based TVs
            out.append(("vestel", 0.7, f"SSDP manufacturer={manu} (Vestel DLNA stack)"))
    # Generic DLNA renderer when nothing vendor-specific matched
    for st in fields["st"] + fields["deviceType"]:
        if "MediaRenderer" in st:
            out.append(("dlna_dmr", 0.5, f"UPnP {st}"))
    return out


def _port_candidates(host: Host) -> list[tuple[str, float, str]]:
    ports = {int(p) for p in host.values("open_port")}
    out = []
    for needed, key, conf, why in PORT_RULES:
        if ports & needed:
            out.append((key, conf, why))
    if ports & {22} and not ports & {3389, 5985, 445}:
        out.append(("@linux_host", 0.35, "SSH open"))
    if ports & {445} and not ports & {22}:
        out.append(("@windows_pc", 0.4, "SMB open"))
    return out


# Substring in a TLS certificate name (CN / O / OU) -> class key. Strong evidence: the device says it itself.
TLS_RULES: list[tuple[str, str]] = [
    ("immedia-semi", "blink"), ("o=blink", "blink"), ("ring.com", "ring"), ("o=ring", "ring"),
    ("synology", "@nas"), ("qnap", "qnap"), ("fritz.box", "fritz"), ("philips hue", "hue"),
    ("ubnt", "@router"), ("ubiquiti", "@router"), ("hp inc", "@printer"), ("brother", "@printer"),
]


def _tls_candidates(host: Host) -> list[tuple[str, float, str]]:
    out = []
    for name in host.values("tls_subject"):
        low = name.lower()
        for needle, key in TLS_RULES:
            if needle in low:
                out.append((key, 0.9, f"TLS certificate {name}"))
                break
    return out


def _hostname_candidates(host: Host) -> list[tuple[str, float, str]]:
    out = []
    for name in host.hostnames:
        short = name.split(".")[0].lower()
        for pattern, key, conf in HOSTNAME_RULES:
            if re.match(pattern, short):
                out.append((key, conf, f"hostname '{short}'"))
                break
    return out


# makers beyond the handful above, as data: fingerprints/vendors.json
VENDOR_TABLE: list[tuple[str, str, float]] = [(str(n), str(k), float(c)) for n, k, c in _load("vendors.json").get("rules", [])]


# Whole words only: as a bare substring "ring" also matched every "... Manufacturing Co." and turned
# those devices into Ring doorbells.
_VENDOR_MATCHERS: list[tuple[re.Pattern, str, float]] = [
    (re.compile(r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])"), key, conf)
    for needle, key, conf in VENDOR_RULES + VENDOR_TABLE]


def _vendor_candidates(host: Host) -> list[tuple[str, float, str]]:
    if not host.vendor:
        return []
    v = host.vendor.lower()
    return [(key, conf, f"MAC vendor {host.vendor}") for pattern, key, conf in _VENDOR_MATCHERS if pattern.search(v)]


def identify(host: Host) -> Identification:
    cands: list[tuple[str, float, str]] = []
    cands += _ssdp_candidates(host)
    cands += _mdns_candidates(host)
    cands += _tls_candidates(host)
    cands += _port_candidates(host)
    cands += _hostname_candidates(host)
    cands += _vendor_candidates(host)
    if host.is_gateway:
        cands.append(("@router", 0.7, "default gateway"))

    if not cands:
        ident = Identification()
        if host.alive:
            ident.note = "Responded to ping but announced no services."
        return ident

    # Aggregate per class key: max confidence plus a small bonus for corroboration.
    scores: dict[str, float] = {}
    reasons: dict[str, list[str]] = {}
    for key, conf, why in cands:
        bonus = 0.05 if key in scores and why not in reasons.get(key, []) else 0.0
        scores[key] = min(max(scores.get(key, 0.0), conf) + bonus, 1.0)
        reasons.setdefault(key, [])
        if why not in reasons[key]:
            reasons[key].append(why)
    best_key = max(scores, key=lambda k: (scores[k], len(reasons[k])))
    # A brand match outranks the generic platform it runs on (a Sony Bravia is an Android TV too).
    for generic, brands in BRAND_OVERRIDES.items():
        if best_key == generic:
            for brand in brands:
                if scores.get(brand, 0) >= 0.8:
                    best_key = brand
                    break
    best = _info(best_key)

    adapters: list[str] = list(best.adapters)
    for key, score in sorted(scores.items(), key=lambda kv: -kv[1]):
        if key == best_key or score < 0.8:
            continue
        for a in _info(key).adapters:
            if a not in adapters and a != "wol":
                adapters.append(a)
    if host.mac and "wol" not in adapters and best.device_class in (
            "samsung_tv", "lg_tv", "sony_tv", "vestel_tv", "denon", "windows_pc", "linux_host", "mac", "nas",
            "playstation", "android_tv"):
        adapters.append("wol")

    all_reasons = reasons[best_key] + [r for k, rs in reasons.items() if k != best_key for r in rs if scores[k] >= 0.5]
    return Identification(
        device_class=best.device_class, label=best.label, adapters=adapters,
        confidence=round(min(scores[best_key], 1.0), 2), reasons=all_reasons[:6],
        needs_pairing=best.needs_pairing, needs_login=best.needs_login, note=best.note)
