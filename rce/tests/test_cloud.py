"""The cloud rule: local first; a cloud route only after the user agreed to it at setup.

These tests pin the mechanics: without recorded consent a cloud-control adapter does nothing, no
packages are fetched for it, and every front end says what has to be agreed instead.
"""
from __future__ import annotations

import asyncio

import pytest

from rce import api, cloud, onboard
from rce.adapters import REGISTRY, load

LOGIN = {"email": "user@example.com", "login_data": {"access_token": "fake"}, "domain": "amazon.de",
         "devices": [{"serial": "SERIAL-KITCHEN", "name": "Küche", "family": "ECHO", "type": "A1",
                      "model": "Echo Dot", "online": True, "voice": True, "media": True}]}


@pytest.fixture
def echo(make_device, inventory):
    dev = make_device(id="echo", name="Echo", device_class="amazon_echo", label="Amazon Echo",
                      adapter="alexa", adapters=["alexa"], controllable="login")
    inventory.merge(dev)
    inventory.save()
    return inventory.devices["echo"]


# ---- declarations -----------------------------------------------------------------------------------
@pytest.mark.parametrize("name", sorted(REGISTRY))
def test_cloud_declarations_are_complete(name):
    info = load(name).cloud
    if info is None:
        return
    assert info["use"] in ("control", "fallback", "setup")
    assert info["provider"] and isinstance(info["official"], bool)
    assert len(info["summary"]) > 60, "the summary is what the user decides on; one line is not enough"


def test_alexa_is_a_cloud_control_adapter():
    cls = load("alexa")
    assert cloud.requires_consent(cls) and cloud.blocked(cls)
    assert cls.login_on_phone, "the user may only have their phone at hand: the login is a form there too"
    assert not cloud.requires_consent(load("ewelink")), "a one-time key download is not gated"


# ---- consent store ----------------------------------------------------------------------------------
def test_allow_revoke_roundtrip(isolated_home):
    assert not cloud.is_allowed("alexa")
    res = cloud.allow("alexa", via="test")
    assert res["ok"] and cloud.is_allowed("alexa") and res["cloud"]["consented"]
    assert (isolated_home / "consent.json").exists()
    assert not cloud.blocked(load("alexa"))
    cloud.revoke("alexa")
    assert not cloud.is_allowed("alexa") and cloud.blocked(load("alexa"))


def test_allow_rejects_unknown_and_local_adapters():
    assert not cloud.allow("no_such_adapter")["ok"]
    assert not cloud.allow("shelly")["ok"], "a local adapter has nothing to agree to"
    assert not cloud.is_allowed("shelly")


def test_listing_names_every_cloud_adapter():
    rows = {r["adapter"]: r for r in cloud.listing()}
    assert {"alexa", "roborock", "ewelink"} <= set(rows)
    assert rows["alexa"]["consent_required"] and rows["alexa"]["consented"] is False
    assert "rce cloud allow alexa" in rows["alexa"]["next_step"]
    assert rows["ewelink"]["consent_required"] is False


def test_corrupt_consent_file_means_no_consent(isolated_home):
    (isolated_home / "consent.json").write_text("{not json", encoding="utf-8")
    assert not cloud.is_allowed("alexa")
    assert cloud.allow("alexa")["ok"] and cloud.is_allowed("alexa")


# ---- the gate ---------------------------------------------------------------------------------------
def test_action_is_refused_without_consent(echo, inventory, fake_keyring, fake_sidecars):
    fake_keyring["alexa"] = dict(LOGIN)                  # even a stored login does not open the route
    payload, code = api.run_action(echo, inventory, "speak", ["hello"])
    assert code == cloud.EXIT_NEEDS_CONSENT == 7
    assert payload["needs_cloud_consent"] and not payload["ok"]
    assert "Amazon" in payload["cloud"]["summary"] and "rce cloud allow alexa" in payload["hint"]
    assert fake_sidecars.requests() == [], "nothing may be sent before the user agreed"


def test_status_is_refused_without_consent(echo, inventory, fake_keyring, fake_sidecars):
    fake_keyring["alexa"] = dict(LOGIN)
    res = api.status(echo, inventory)
    assert res["needs_cloud_consent"] and fake_sidecars.requests() == []


def test_adapter_refuses_on_its_own_too(echo, inventory, fake_keyring, fake_sidecars):
    """Defence in depth: code that reaches the adapter without going through rce.api gets the same no."""
    fake_keyring["alexa"] = dict(LOGIN)
    inst = load("alexa")(echo, inventory)
    for coro in (inst.status(), inst.do("speak", ["hi"]), inst.do("routines", [])):
        res = asyncio.run(coro)
        assert not res.ok and "agreed" in res.message and res.hint
    assert fake_sidecars.requests() == []


def test_action_runs_after_consent(echo, inventory, fake_keyring, fake_sidecars):
    fake_keyring["alexa"] = dict(LOGIN)
    cloud.allow("alexa", via="test")
    payload, code = api.run_action(echo, inventory, "speak", ["hello", "there"])
    assert code == 0 and payload["ok"], payload
    calls = [r for r in fake_sidecars.requests() if r["op"] == "call"]
    assert calls == [{"id": calls[0]["id"], "op": "call", "serial": "SERIAL-KITCHEN", "method": "speak",
                      "args": ["hello there"]}]


def test_login_is_refused_without_consent(fake_sidecars):
    ok, message = load("alexa").login_with({"email": "a@b.c", "password": "x", "otp": "123456"})
    assert not ok and "rce cloud allow alexa" in message
    assert fake_sidecars.requests() == []


def test_phone_offers_the_alexa_login_form_only_after_consent(fake_keyring, fake_sidecars):
    values = {"email": "a@b.c", "password": "x", "otp": "123456"}
    res = api.login_submit("alexa", values)
    assert not res["ok"] and res["needs_cloud_consent"] and fake_sidecars.requests() == []
    cloud.allow("alexa", via="test")
    form = api.login_form("alexa")
    assert [f["name"] for f in form["fields"]] == ["email", "password", "otp"]
    assert form["fields"][1]["secret"] and form["fields"][2]["numeric"]
    res = api.login_submit("alexa", values)
    assert res["ok"], res
    assert "x" not in str(res), "the answer must not carry the password back"
    assert fake_keyring["alexa"]["email"] == "a@b.c" and "password" not in fake_keyring["alexa"]
    assert api.login_form("ewelink") is not None


def test_a_terminal_only_login_is_not_offered_on_the_phone(monkeypatch):
    cloud.allow("alexa", via="test")
    monkeypatch.setattr(load("alexa"), "login_on_phone", False)
    assert api.login_form("alexa") is None
    res = api.login_submit("alexa", {"email": "a@b.c", "password": "x", "otp": "123456"})
    assert not res["ok"] and "rce login alexa" in res["hint"]


# ---- what the user is told ---------------------------------------------------------------------------
def test_capabilities_explain_the_cloud_route_first(echo, inventory):
    entry = api.capabilities(echo, inventory)["adapters"][0]
    assert entry["cloud"]["provider"].startswith("Amazon") and entry["cloud"]["official"] is False
    assert entry["ready"] is False
    assert "rce cloud allow alexa" in entry["next_step"], "consent comes before install and login"
    cloud.allow("alexa", via="test")
    entry = api.capabilities(echo, inventory)["adapters"][0]
    assert entry["cloud"]["consented"] and "rce login alexa" in entry["next_step"]


def test_onboard_asks_before_installing_anything(echo, inventory, monkeypatch):
    monkeypatch.setattr(load("alexa"), "dependency_missing", classmethod(lambda cls: "aioamazondevices"))
    assert onboard.needed_extras([echo]) == {}, "no download for a route nobody agreed to"
    state = onboard.device_state(echo, inventory)
    assert state["state"] == "needs_cloud" and state["step"] == "rce cloud allow alexa"
    report = onboard.build([echo], inventory)
    step = next(s for s in report["next_steps"] if s["kind"] == "cloud")
    assert "Amazon" in step["text"] and "explicit yes" in step["how"] and "Amazon" in step["explain"]
    assert report["counts"]["needs_cloud"] == 1 and "vendor cloud" in report["summary"]
    assert "needs your OK" in onboard.human(report)
    cloud.allow("alexa", via="test")
    assert onboard.needed_extras([echo]) == {"alexa": ["echo"]}
    assert onboard.device_state(echo, inventory)["state"] == "unavailable"


def test_onboard_after_consent_asks_for_the_login(echo, inventory):
    cloud.allow("alexa", via="test")
    state = onboard.device_state(echo, inventory)
    assert state["state"] == "needs_login" and state["on_phone"] is True
    report = onboard.build([echo], inventory)
    step = next(s for s in report["next_steps"] if s["kind"] == "login")
    assert "phone" in step["how"]


def test_list_devices_reports_needs_cloud(echo, inventory):
    row = api.list_devices(inventory)[0]
    assert row["state"] == "needs_cloud" and row["kind"] == "audio"


def test_diagnose_stops_at_access_without_consent(echo, inventory, monkeypatch, fake_sidecars):
    from rce import diagnose

    async def no_ping(ip, *a, **k):
        return False
    monkeypatch.setattr(diagnose, "_ping", no_ping)
    res = diagnose.diagnose(echo, inventory)
    access = next(s for s in res["stages"] if s["stage"] == "access")
    assert access["ok"] is False and "Amazon" in access["detail"] and "rce cloud allow alexa" in access["hint"]
    assert next(s for s in res["stages"] if s["stage"] == "protocol")["ok"] is None
    assert fake_sidecars.requests() == []


# ---- phone remote ------------------------------------------------------------------------------------
def test_phone_consent_endpoint(echo, inventory):
    from rce import serve
    assert not serve.cloud_consent("alexa", "yes")["ok"], "only a real boolean counts as a decision"
    assert not cloud.is_allowed("alexa")
    res = serve.cloud_consent("alexa", True)
    assert res["ok"] and cloud.is_allowed("alexa") and "installing" not in res
    assert serve.cloud_consent("alexa", False)["ok"] and not cloud.is_allowed("alexa")
    assert not serve.cloud_consent("shelly", True)["ok"]


def test_phone_page_has_the_consent_block():
    from pathlib import Path
    import rce.serve as serve
    html = (Path(serve.__file__).parent / "web" / "remote.html").read_text(encoding="utf-8")
    for needle in ("data-cloud=", "cloudAgree", "/api/cloud/", "needs_cloud", "Einverstanden, einrichten",
                   "cloudBlocked(a)) continue", "res.needs_cloud_consent ? ''", "loginPlain", "one-time-code"):
        assert needle in html, needle


# ---- fallback adapters: local first ------------------------------------------------------------------
def test_roborock_cloud_fallback_needs_consent(make_device, inventory, monkeypatch):
    cls = load("roborock")
    assert cls.cloud["use"] == "fallback" and not cloud.requires_consent(cls) and cloud.wants_consent(cls)
    inst = cls(make_device(adapters=["roborock"]), inventory)
    used = []

    async def local_fails(robot):
        raise OSError("no route")

    async def cloud_rpc(stored, robot):
        used.append("mqtt")
        return object(), (lambda: None)
    monkeypatch.setattr(inst, "_local_rpc", local_fails)
    monkeypatch.setattr(inst, "_cloud_rpc", cloud_rpc)
    with pytest.raises(ConnectionError, match="rce cloud allow roborock"):
        asyncio.run(inst._rpc({}, {}))
    assert used == []
    cloud.allow("roborock", via="test")
    assert asyncio.run(inst._rpc({}, {}))[2] == "mqtt" and used == ["mqtt"]
