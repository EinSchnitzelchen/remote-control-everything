"""Alexa adapter (cloud) and its helper process.

Two layers, neither touches Amazon:
  1. the adapter against tests/fakes/alexa_fake_helper.py: what it asks the helper for, what it stores,
     how it turns helper errors into Results
  2. the real helper script (rce/sidecars/alexa_helper.py) against a stand-in library in
     tests/fakes/lib: which library calls a request becomes, and that the password leaves no trace
That the real library still has those call shapes is checked by tests/test_contracts.py.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from rce import cloud
from rce.adapters.alexa import Adapter

FAKES = Path(__file__).parent / "fakes"
HELPER = Path(__file__).resolve().parents[1] / "scripts" / "rce" / "sidecars" / "alexa_helper.py"
KITCHEN = {"serial": "SERIAL-KITCHEN", "name": "Küche", "family": "ECHO", "type": "A1", "model": "Echo Dot",
           "online": True, "voice": True, "media": True}
SHOW = {"serial": "SERIAL-SHOW", "name": "Wohnzimmer Show", "family": "KNIGHT", "type": "A2",
        "model": "Echo Show 15", "online": True, "voice": True, "media": True}
PLUG = {"serial": "SERIAL-PLUG", "name": "Steckdose Flur", "family": "SMARTPLUG", "type": "A3", "model": None,
        "online": True, "voice": False, "media": False}


def stored(*devices):
    return {"email": "user@example.com", "login_data": {"access_token": "fake"}, "domain": "amazon.de",
            "devices": list(devices or (KITCHEN, SHOW, PLUG))}


@pytest.fixture
def echo(make_device, inventory):
    dev = make_device(id="echo", name="Amazon Echo 29", device_class="amazon_echo", label="Amazon Echo",
                      adapter="alexa", adapters=["alexa"], controllable="login")
    inventory.merge(dev)
    return Adapter(inventory.devices["echo"], inventory)


@pytest.fixture
def agreed():
    cloud.allow("alexa", via="test")


def run(coro):
    return asyncio.run(coro)


def calls(fake_sidecars):
    return [(r["method"], r["args"], r["serial"]) for r in fake_sidecars.requests() if r["op"] == "call"]


# ---- login ------------------------------------------------------------------------------------------
def test_login_stores_tokens_and_devices_but_never_the_password(agreed, fake_keyring, fake_sidecars):
    ok, message = Adapter.login_with({"email": " user@example.com ", "password": "S3cret!pw", "otp": "123 456"})
    assert ok and "amazon.de" in message and "Küche" in message and "Steckdose" not in message
    saved = fake_keyring["alexa"]
    assert saved["login_data"]["access_token"] == "fake-access" and len(saved["devices"]) == 3
    assert "S3cret!pw" not in json.dumps(saved), "the password must not be stored"
    sent = fake_sidecars.requests()[0]
    assert sent["op"] == "login" and sent["otp"] == "123456" and sent["email"] == "user@example.com"


@pytest.mark.parametrize("values, expect", [
    ({"email": "", "password": "x", "otp": "123456"}, "e-mail and password"),
    ({"email": "a@b.c", "password": "x", "otp": "12345"}, "authenticator app"),
    ({"email": "a@b.c", "password": "x", "otp": ""}, "authenticator app"),
])
def test_login_checks_input_before_contacting_anything(agreed, fake_sidecars, values, expect):
    ok, message = Adapter.login_with(values)
    assert not ok and expect in message and fake_sidecars.requests() == []


def test_login_rejected_by_amazon(agreed, fake_keyring, fake_sidecars):
    ok, message = Adapter.login_with({"email": "a@b.c", "password": "x", "otp": "000000"})
    assert not ok and "did not accept" in message and "fresh code" in message
    assert "alexa" not in fake_keyring


# ---- which Echo is this? ---------------------------------------------------------------------------
def test_single_echo_links_itself(agreed, echo, fake_keyring, fake_sidecars):
    fake_keyring["alexa"] = stored(KITCHEN, PLUG)            # one device that can speak, one Echo in the LAN
    res = run(echo.do("speak", ["Hallo", "Welt"]))
    assert res.ok and "Küche" in res.message
    assert echo.creds == {"serial": "SERIAL-KITCHEN", "name": "Küche"}
    assert calls(fake_sidecars) == [("speak", ["Hallo Welt"], "SERIAL-KITCHEN")]


def test_several_echos_need_a_link(agreed, echo, fake_keyring, fake_sidecars):
    fake_keyring["alexa"] = stored()
    res = run(echo.do("speak", ["hi"]))
    assert not res.ok and "link" in res.hint and "Küche" in res.hint and "Steckdose" not in res.hint
    assert calls(fake_sidecars) == []
    assert run(echo.do("link", ["wohnzimmer"])).ok
    assert echo.creds["serial"] == "SERIAL-SHOW"
    assert run(echo.do("speak", ["hi"])).ok and calls(fake_sidecars)[-1][2] == "SERIAL-SHOW"


def test_link_by_matching_name(agreed, make_device, inventory, fake_keyring):
    fake_keyring["alexa"] = stored()
    dev = make_device(id="show", name="Wohnzimmer Show", adapters=["alexa"], adapter="alexa")
    inventory.merge(dev)
    inst = Adapter(inventory.devices["show"], inventory)
    assert inst._target() == ("SERIAL-SHOW", "Wohnzimmer Show")


def test_link_rejects_unknown_and_ambiguous_names(agreed, echo, fake_keyring):
    fake_keyring["alexa"] = stored(KITCHEN, {**SHOW, "name": "Küche oben"})
    assert not run(echo.do("link", ["Keller"])).ok
    assert run(echo.do("link", ["küche"])).ok and echo.creds["serial"] == "SERIAL-KITCHEN"   # exact beats partial
    res = run(echo.do("link", ["ch"]))                                                       # matches both
    assert not res.ok and "Küche oben" in res.hint


def test_devices_lists_the_account_without_serials(agreed, echo, fake_keyring):
    fake_keyring["alexa"] = stored()
    echo.creds.update(serial="SERIAL-SHOW", name="Wohnzimmer Show")
    res = run(echo.do("devices", []))
    assert res.ok and [d["name"] for d in res.data["devices"] if d["this_device"]] == ["Wohnzimmer Show"]
    assert "SERIAL" not in json.dumps(res.data)


# ---- actions ---------------------------------------------------------------------------------------
@pytest.fixture
def linked(agreed, echo, fake_keyring):
    fake_keyring["alexa"] = stored()
    echo.creds.update(serial="SERIAL-KITCHEN", name="Küche")
    return echo


@pytest.mark.parametrize("action, args, expected", [
    ("announce", ["Essen", "ist", "fertig"], ("announce", ["Essen ist fertig"])),
    ("ask", ["schalte", "das", "Licht", "ein"], ("command", ["schalte das Licht ein"])),
    ("volume", ["35"], ("volume", [35])),
    ("volume", ["250"], ("volume", [100])),
    ("volume_up", [], ("volume", [40])),
    ("volume_down", [], ("volume", [20])),
    ("pause", [], ("media", ["pause"])),
    ("next", [], ("media", ["next"])),
    ("stop", [], ("media", ["stop"])),
    ("do_not_disturb", ["on"], ("dnd", [True])),
    ("do_not_disturb", ["OFF"], ("dnd", [False])),
    ("routine", ["Gute", "Nacht"], ("routine", ["Gute Nacht"])),
    ("music", ["Radio Bob"], ("music", ["Radio Bob", ""])),
    ("music", ["Jazz", "Spotify"], ("music", ["Jazz", "Spotify"])),
])
def test_actions_become_helper_calls(linked, fake_sidecars, action, args, expected):
    res = run(linked.do(action, args))
    assert res.ok, res
    assert calls(fake_sidecars)[-1] == (*expected, "SERIAL-KITCHEN")
    assert res.data["via"] == "Amazon cloud"


@pytest.mark.parametrize("action, args", [("speak", []), ("volume", ["laut"]), ("do_not_disturb", ["maybe"]),
                                          ("routine", []), ("link", [])])
def test_bad_arguments_fail_with_a_hint_and_send_nothing(linked, fake_sidecars, action, args):
    res = run(linked.do(action, args))
    assert not res.ok and res.hint and calls(fake_sidecars) == []


def test_status(linked, fake_sidecars):
    res = run(linked.status())
    assert res.ok and "volume 30" in res.message and "playing Test Song" in res.message
    assert res.data["via"] == "Amazon cloud" and "serial" not in res.data
    fake_sidecars.set(online=False)
    res = run(linked.status())
    assert not res.ok and "offline" in res.message and res.hint


def test_one_session_serves_many_calls(linked, fake_sidecars):
    for _ in range(3):
        assert run(linked.do("play", [])).ok
    ops = [r["op"] for r in fake_sidecars.requests()]
    assert ops == ["open", "call", "call", "call"], "the Amazon session is opened once, not per command"


def test_routines_are_listed(linked):
    res = run(linked.do("routines", []))
    assert res.ok and res.data["routines"] == ["Gute Nacht", "Guten Morgen"]


# ---- things that go wrong --------------------------------------------------------------------------
def test_not_logged_in(agreed, echo):
    res = run(echo.status())
    assert not res.ok and "not logged in" in res.message and "rce login alexa" in res.hint


def test_refreshed_tokens_are_kept(linked, fake_keyring, fake_sidecars):
    fake_sidecars.set(rotate=True)
    assert run(linked.do("play", [])).ok
    assert fake_keyring["alexa"]["login_data"]["access_token"] == "rotated-access"


def test_expired_login_says_log_in_again(linked, fake_sidecars):
    fake_sidecars.set(fail={"call": "CannotAuthenticate"})
    res = run(linked.do("play", []))
    assert not res.ok and "rce login alexa" in res.hint and res.data["error"] == "CannotAuthenticate"
    fake_sidecars.set()
    assert run(linked.do("play", [])).ok
    assert [r["op"] for r in fake_sidecars.requests()].count("open") == 2, "after an auth error the session is reopened"


def test_open_failure_is_a_result(linked, fake_sidecars):
    fake_sidecars.set(fail={"open": "CannotConnect"})
    res = run(linked.do("play", []))
    assert not res.ok and "could not be reached" in res.message and "internet" in res.hint


def test_helper_crash_is_a_result_and_recovers(linked, fake_sidecars):
    fake_sidecars.set(crash="call")
    res = run(linked.do("play", []))
    assert not res.ok and "exited" in res.message and res.hint
    fake_sidecars.set()
    assert run(linked.do("play", [])).ok


def test_missing_environment(linked, monkeypatch):
    from rce import sidecar
    monkeypatch.setattr(sidecar, "OVERRIDES", {})
    monkeypatch.setattr(sidecar, "ready", lambda name: False)
    assert Adapter.dependency_missing() == "aioamazondevices"
    res = run(linked.do("play", []))
    assert not res.ok and res.hint == "rce setup alexa"


# ---- the real helper script against a stand-in library --------------------------------------------
class Helper:
    def __init__(self, tmp_path, **env):
        self.calls_file = tmp_path / "library-calls.jsonl"
        full_env = {**os.environ, "PYTHONPATH": str(FAKES / "lib"), "FAKE_ALEXA_CALLS": str(self.calls_file), **env}
        self.proc = subprocess.Popen([sys.executable, str(HELPER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, encoding="utf-8", env=full_env)
        self.raw: list[str] = []
        self.n = 0

    def ask(self, op, **fields):
        self.n += 1
        self.proc.stdin.write(json.dumps({"id": self.n, "op": op, **fields}) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        self.raw.append(line)
        answer = json.loads(line)
        assert answer["id"] == self.n
        return answer

    def library_calls(self):
        if not self.calls_file.exists():
            return []
        return [json.loads(x) for x in self.calls_file.read_text(encoding="utf-8").splitlines()]

    def close(self):
        self.proc.stdin.close()
        assert self.proc.wait(timeout=10) == 0, self.proc.stderr.read()
        self.proc.stdout.close()
        self.proc.stderr.close()


@pytest.fixture
def helper(tmp_path):
    h = Helper(tmp_path)
    yield h
    if h.proc.poll() is None:
        h.close()


def test_helper_login_returns_tokens_and_no_password_anywhere(helper, tmp_path):
    answer = helper.ask("login", email="user@example.com", password="S3cret!pw", otp="123456", home=str(tmp_path))
    assert answer["ok"] and answer["login_data"]["access_token"] == "issued" and answer["domain"] == "de"
    assert [d["name"] for d in answer["devices"]] == ["Küche", "Büro", "Steckdose"]
    assert answer["devices"][2]["voice"] is False
    bad = helper.ask("login", email="user@example.com", password="S3cret!pw", otp="000000", home=str(tmp_path))
    assert not bad["ok"] and bad["error"] == "CannotAuthenticate"
    assert "S3cret!pw" not in "".join(helper.raw), "no answer may echo the password"
    assert ["login_interactive", "user@example.com", True, "123456"] in helper.library_calls()


def test_helper_open_reports_refreshed_tokens_once(helper, tmp_path):
    answer = helper.ask("open", email="user@example.com", login_data={"access_token": "old"}, home=str(tmp_path))
    assert answer["ok"] and answer["login_data"]["access_token"] == "refreshed"
    assert ["login_stored", "user@example.com", False] in helper.library_calls(), "no password is passed after login"
    assert "login_data" not in helper.ask("devices"), "unchanged tokens are not sent again"


def test_helper_needs_a_session(helper):
    answer = helper.ask("call", serial="S1", method="speak", args=["hi"])
    assert not answer["ok"] and "open" in answer["message"]
    assert not helper.ask("nonsense")["ok"]


def test_helper_calls_map_to_library_calls(helper, tmp_path):
    helper.ask("open", email="", login_data={"access_token": "old"}, home=str(tmp_path))
    for method, args in [("speak", ["Hallo"]), ("announce", ["Achtung"]), ("command", ["Licht an"]),
                         ("volume", [35]), ("dnd", [True]), ("media", ["pause"]), ("media", ["next"]),
                         ("music", ["Jazz", ""]), ("music", ["Jazz", "spotify"]), ("routine", ["gute nacht"])]:
        assert helper.ask("call", serial="S1", method=method, args=args)["ok"], (method, args)
    lib = [c for c in helper.library_calls() if not c[0].startswith("login")]
    assert lib == [["speak", "S1", "Hallo"], ["announce", "S1", "Achtung"], ["text_command", "S1", "Licht an"],
                   ["volume", "S1", 35], ["dnd", "S1", True], ["media", "S1", "PauseCommand"],
                   ["media", "S1", "NextCommand"], ["music", "S1", "Jazz", "AMAZON_MUSIC"],
                   ["music", "S1", "Jazz", "SPOTIFY"], ["set_default_device", "S1"], ["call_routine", "Gute Nacht"]]


def test_helper_rejects_unknown_targets_and_names(helper, tmp_path):
    helper.ask("open", email="", login_data={"access_token": "old"}, home=str(tmp_path))
    answer = helper.ask("call", serial="SECRET-SERIAL-9999", method="speak", args=["hi"])
    assert not answer["ok"] and answer["error"] == "LookupError" and "SECRET-SERIAL" not in answer["message"]
    assert not helper.ask("call", serial="S1", method="routine", args=["gibt es nicht"])["ok"]
    assert not helper.ask("call", serial="S1", method="music", args=["Jazz", "tidal"])["ok"]
    assert not helper.ask("call", serial="S1", method="explode", args=[])["ok"]


def test_helper_state(helper, tmp_path):
    helper.ask("open", email="", login_data={"access_token": "old"}, home=str(tmp_path))
    state = helper.ask("state", serial="S1")["state"]
    assert state["volume"] == 40 and state["muted"] is False and state["do_not_disturb"] is True
    assert state["player_state"] == "PLAYING" and state["title"] == "Song" and state["online"] is True
    other = helper.ask("state", serial="S2")["state"]
    assert other["online"] is False and "volume" not in other


def test_helper_reports_partial_state(tmp_path):
    h = Helper(tmp_path, FAKE_ALEXA_DND_FAILS="1")
    try:
        h.ask("open", email="", login_data={"access_token": "old"}, home=str(tmp_path))
        state = h.ask("state", serial="S1")["state"]
        assert state["volume"] == 40 and state["partial"] == ["dnd: RuntimeError"] and "do_not_disturb" not in state
    finally:
        h.close()


def test_helper_ends_when_its_input_closes(helper):
    assert helper.ask("close")["ok"]
    helper.close()
