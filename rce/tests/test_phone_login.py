"""Every login is a form: the user may only have their phone at hand.

An adapter's login is `login_fields` + `login_with(values)`. The phone remote renders it, the terminal
prompts for the same fields, and a login that belongs to one device is stored for the device page the
form was on.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from rce import api
from rce.adapters import REGISTRY, load
from rce.adapters.base import BaseAdapter

PAGE = (Path(api.__file__).parent / "web" / "remote.html").read_text(encoding="utf-8")


def _js(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _has_login(cls) -> bool:
    return cls.needs_login or cls.login.__func__ is not BaseAdapter.login.__func__ or bool(cls.login_fields)


@pytest.mark.parametrize("name", sorted(REGISTRY))
def test_every_login_is_a_form(name):
    cls = load(name)
    if not _has_login(cls):
        return
    assert cls.login_fields, f"{name}: a login nobody can do from the phone; declare login_fields"
    assert cls.login_with.__func__ is not BaseAdapter.login_with.__func__, f"{name}: login_with is missing"
    assert cls.login_on_phone, f"{name}: the form must be offered in the phone remote"
    names = [f["name"] for f in cls.login_fields]
    assert len(names) == len(set(names)) and "device" not in names, "the device comes from the page, not a field"
    for field in cls.login_fields:
        assert field["label"] and isinstance(field.get("secret"), bool)
        assert _js(field["label"]) in PAGE, f"{name}: no German text for the label {field['label']!r}"
    if cls.login_intro:
        assert _js(cls.login_intro) in PAGE, f"{name}: no German text for the login intro"
    form = api.login_form(name)
    assert form and form["per_device"] is cls.login_per_device and [f["name"] for f in form["fields"]] == names


def test_a_device_login_is_stored_for_the_page_it_was_sent_from(make_device, inventory, fake_keyring, monkeypatch):
    from rce.adapters.sony_bravia import Adapter
    for dev_id in ("tv", "other"):
        inventory.devices[dev_id] = make_device(id=dev_id, name=f"Sony {dev_id}", adapters=["sony_bravia"])
    inventory.save()
    seen = []

    async def verify(cls, ip, mac, psk):
        seen.append(psk)
        return {"model": "KD-55", "name": "Bravia"}
    monkeypatch.setattr(Adapter, "_verify", classmethod(verify))
    monkeypatch.setattr(Adapter, "dependency_missing", classmethod(lambda cls: None))    # the library is not the subject

    res = api.login_submit("sony_bravia", {"psk": "1234"})
    assert not res["ok"] and "device's page" in res["message"] and seen == []

    res = api.login_submit("sony_bravia", {"psk": "1234", "device": "other"}, "tv")
    assert res["ok"], res
    assert fake_keyring["device:tv:sony_bravia"] == {"psk": "1234"}, "the page decides the device, not a form value"
    assert "device:other:sony_bravia" not in fake_keyring and fake_keyring["sony_bravia"] == {"devices": ["tv"]}
    assert "1234" not in res["message"]

    res = api.login_submit("sony_bravia", {"psk": "1234"}, "nobody")
    assert not res["ok"] and "unknown device" in res["message"]


def test_a_login_can_take_two_steps(fake_keyring, monkeypatch):
    """Roborock e-mails a code: the first send asks for it, the second carries it."""
    from rce.adapters.roborock import Adapter
    monkeypatch.setattr(Adapter, "dependency_missing", classmethod(lambda cls: None))
    monkeypatch.setattr(Adapter, "_pending_clients", {})
    events = []

    class Client:
        async def request_code(self):
            events.append("code requested")

    client = Client()
    monkeypatch.setattr(Adapter, "_client", classmethod(lambda cls, email: client))

    async def cloud_login(cls, email, password=None, code=None):
        events.append(("login", email, password, code))
        return {"username": email, "home_data_devices": [{"name": "Rocky", "duid": "d1"}], "rooms": []}
    monkeypatch.setattr(Adapter, "_cloud_login", classmethod(cloud_login))

    res = api.login_submit("roborock", {"email": "a@b.c", "code": "", "password": ""})
    assert res == {"ok": False, "pending": True, "message": res["message"]} and "e-mailed" in res["message"]
    assert events == ["code requested"] and "roborock" not in fake_keyring

    res = api.login_submit("roborock", {"email": "a@b.c", "code": "12 34 56", "password": ""})
    assert res["ok"] and "Rocky" in res["message"]
    assert events[-1] == ("login", "a@b.c", None, "123456")
    assert fake_keyring["roborock"]["username"] == "a@b.c"


def test_the_terminal_asks_only_for_what_is_still_missing(monkeypatch, capsys):
    rounds, sent = [], []

    class TwoStep(BaseAdapter):
        name = "twostep"
        login_fields = [{"name": "email", "label": "e-mail", "secret": False},
                        {"name": "code", "label": "code", "secret": False, "optional": True},
                        {"name": "region", "label": "region", "secret": False, "default": "eu"}]

        @classmethod
        def login_with(cls, values):
            sent.append(dict(values))
            return (True, "stored") if values.get("code") else (None, "a code was e-mailed")

    answers = iter([{"e-mail": " a@b.c ", "code": "", "region (default eu)": ""}, {"code": "4711"}])

    def prompt(cls, fields, intro=""):
        rounds.append([label for label, _ in fields])
        return next(answers)
    monkeypatch.setattr(TwoStep, "prompt_credentials", classmethod(prompt))
    assert TwoStep.login() is True
    assert rounds == [["e-mail", "code", "region (default eu)"], ["code"]]
    assert sent[-1] == {"email": "a@b.c", "code": "4711", "region": "eu"}
    assert "a code was e-mailed" in capsys.readouterr().out


def test_the_terminal_asks_which_device(make_device, inventory, monkeypatch):
    from rce.adapters.shelly import Adapter
    inventory.devices["plug"] = make_device(id="plug", name="Plug", adapters=["shelly"])
    inventory.save()
    seen = {}

    def login_with(cls, values):
        seen.update(values)
        return True, "stored"
    monkeypatch.setattr(Adapter, "login_with", classmethod(login_with))
    monkeypatch.setattr("builtins.input", lambda prompt="": "1")
    monkeypatch.setattr(Adapter, "prompt_credentials", classmethod(lambda cls, fields, intro="": {"pw": "s3cret"}))
    assert Adapter.login() is True and seen == {"device": "plug", "password": "s3cret"}
    monkeypatch.setattr("builtins.input", lambda prompt="": "nope")
    assert Adapter.login() is False


def test_windows_login_from_the_phone_picks_the_route_by_the_password(make_device, inventory, fake_keyring, monkeypatch):
    from rce.adapters.windows_pc import Adapter
    inventory.devices["pc"] = make_device(id="pc", name="PC", adapters=["windows_pc"])
    inventory.save()
    monkeypatch.setattr(Adapter, "dependency_missing", classmethod(lambda cls: None))
    used = []

    async def winrm(self, creds, command):
        used.append(("winrm", creds["port"], creds["transport"]))
        return 0, "pc\\julia\r\n", ""

    async def ssh(self, creds, command, timeout=20):
        used.append(("ssh", creds["port"]))
        return 0, "julia\n", ""
    monkeypatch.setattr(Adapter, "_winrm", winrm)
    monkeypatch.setattr(Adapter, "_ssh", ssh)

    res = api.login_submit("windows_pc", {"username": "julia", "password": "pw", "transport": "", "port": ""}, "pc")
    assert res["ok"] and used == [("winrm", 5985, "ntlm")] and "pw" not in res["message"]
    assert fake_keyring["device:pc:windows"]["password"] == "pw"

    res = api.login_submit("windows_pc", {"username": "julia", "password": "", "transport": "ntlm", "port": ""}, "pc")
    assert res["ok"] and used[-1] == ("ssh", 22)
    assert fake_keyring["device:pc:windows"] == {"mode": "ssh", "user": "julia", "port": 22}

    res = api.login_submit("windows_pc", {"username": "", "password": "pw"}, "pc")
    assert not res["ok"] and "user name" in res["message"]


def test_page_sends_the_device_and_keeps_a_next_step_readable():
    for needle in ("device: state.device ? state.device.id : null", "res.pending", "login-note",
                   "a.login_optional", "fl(f.label)", "fl(data.intro)"):
        assert needle in PAGE, needle
