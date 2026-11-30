"""Stand-in for rce/sidecars/alexa_helper.py: same line protocol, canned answers, no network.

    python alexa_fake_helper.py <request-log> <scenario-file>

Every request is appended to <request-log> as one JSON line. <scenario-file> (optional JSON, read
before each request) steers failures:
    {"fail": {"<op>": "<ErrorName>"}}     answer that op with ok=false
    {"rotate": true}                      attach refreshed login_data to answers
    {"hang": "<op>"} / {"crash": "<op>"}  never answer / exit without answering
    {"devices": [...]}                    another device list
    {"volume": 30, "online": false}       state values
"""
import json
import sys
import time

DEVICES = [
    {"serial": "SERIAL-KITCHEN", "name": "Küche", "family": "ECHO", "type": "A1", "model": "Echo Dot",
     "online": True, "voice": True, "media": True},
    {"serial": "SERIAL-SHOW", "name": "Wohnzimmer Show", "family": "KNIGHT", "type": "A2", "model": "Echo Show 15",
     "online": True, "voice": True, "media": True},
    {"serial": "SERIAL-PLUG", "name": "Steckdose Flur", "family": "SMARTPLUG", "type": "A3", "model": None,
     "online": True, "voice": False, "media": False},
]
LOGIN_DATA = {"access_token": "fake-access", "refresh_token": "fake-refresh", "site": "https://www.amazon.de",
              "device_private_key": "k" * 1700}


def scenario(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def answer(req, sc, opened):
    op = req.get("op")
    devices = sc.get("devices", DEVICES)
    if op in (sc.get("fail") or {}):
        return {"ok": False, "error": sc["fail"][op], "message": f"simulated {sc['fail'][op]}"}
    if op == "hello":
        return {"ok": True, "python": "fake", "library": "fake"}
    if op == "login":
        if req.get("otp") == "000000":
            return {"ok": False, "error": "CannotAuthenticate", "message": "simulated wrong code"}
        opened[0] = True
        return {"ok": True, "devices": devices, "domain": "amazon.de", "login_data": LOGIN_DATA}
    if op == "open":
        opened[0] = True
        return {"ok": True, "devices": devices, "domain": "amazon.de"}
    if op == "close":
        opened[0] = False
        return {"ok": True}
    if not opened[0]:
        return {"ok": False, "error": "RuntimeError", "message": "no session: send 'open' first"}
    if op == "devices":
        return {"ok": True, "devices": devices}
    if op == "routines":
        return {"ok": True, "routines": ["Gute Nacht", "Guten Morgen"]}
    if op == "state":
        dev = next((d for d in devices if d["serial"] == req.get("serial")), None)
        if dev is None:
            return {"ok": False, "error": "LookupError", "message": "no such device"}
        return {"ok": True, "state": {**dev, "online": sc.get("online", dev["online"]), "volume": sc.get("volume", 30),
                                      "muted": False, "do_not_disturb": False, "player_state": "PLAYING",
                                      "title": "Test Song", "artist": "Test Artist", "album": None}}
    if op == "call":
        if not any(d["serial"] == req.get("serial") for d in devices):
            return {"ok": False, "error": "LookupError", "message": "no such device"}
        return {"ok": True}
    return {"ok": False, "error": "UnknownOp", "message": f"unknown op '{op}'"}


def main():
    log_path = sys.argv[1] if len(sys.argv) > 1 else None
    scenario_path = sys.argv[2] if len(sys.argv) > 2 else ""
    opened = [False]
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        if log_path:
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(req) + "\n")
        sc = scenario(scenario_path)
        if sc.get("crash") == req.get("op"):
            sys.exit(3)
        if sc.get("hang") == req.get("op"):
            time.sleep(60)
        out = answer(req, sc, opened)
        if sc.get("rotate") and out.get("ok") and req.get("op") not in ("login", "close", "hello"):
            out["login_data"] = {**LOGIN_DATA, "access_token": "rotated-access"}
        out["id"] = req.get("id")
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
