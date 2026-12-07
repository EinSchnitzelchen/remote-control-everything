"""playstation adapter: DDP over UDP is replaced by a recorded fake; pyps4-2ndscreen is faked."""
from __future__ import annotations

import asyncio
import sys
import types

import pytest

from rce.adapters import playstation
from rce.adapters.playstation import Adapter, ddp_message, parse_response

CRED = "ab" * 32


@pytest.fixture
def secrets(monkeypatch):
    store: dict[str, dict] = {}
    import rce.secrets as sec
    monkeypatch.setattr(sec, "get_secret", lambda key: store.get(key))
    monkeypatch.setattr(sec, "set_secret", lambda key, data: store.__setitem__(key, data))
    return store


@pytest.fixture
def ddp(monkeypatch):
    """Record (host, model, payload) and answer per model with a status code (None = silence)."""
    sent: list[tuple[str, str, bytes]] = []
    answers: dict[str, int | None] = {"ps4": None, "ps5": None}

    def fake_exchange(host, model, payload, wait=3.0, port=None):
        sent.append((host, model, payload))
        code = answers.get(model)
        if code is None or wait <= 0:
            return None
        return {"status_code": code, "status": "Ok" if code == 200 else "Server Standby", "host-ip": host, "model": model,
                "host-name": "PS", "host-type": model.upper(), "running-app-name": "Game" if code == 200 else None}
    monkeypatch.setattr(playstation, "ddp_exchange", fake_exchange)
    monkeypatch.setattr(playstation.asyncio, "sleep", _nosleep)
    return sent, answers


async def _nosleep(_s):
    return None


def test_message_format_and_parser():
    msg = ddp_message("SRCH", "ps5").decode()
    assert msg.startswith("SRCH * HTTP/1.1\n") and "device-discovery-protocol-version:00030010" in msg
    wake = ddp_message("WAKEUP", "ps4", {"user-credential": CRED}).decode()
    assert f"user-credential:{CRED}\n" in wake and "00020020" in wake
    data = parse_response(b"HTTP/1.1 620 Server Standby\nhost-id:ABC\nhost-name:Wohnzimmer\nsystem-version:11000000\n")
    assert data["status_code"] == 620 and data["status"] == "Server Standby" and data["host-name"] == "Wohnzimmer"


def test_capabilities(make_device, inventory):
    caps = {a.name: a for a in Adapter(make_device(), inventory).capabilities()}
    assert {"status", "wake", "standby", "link", "discover"} == set(caps)
    assert not any(a.confirm for a in caps.values())
    assert Adapter.needs_login and Adapter.extra == "playstation" and Adapter.dependency_missing() is None


def test_status_probes_both_generations_and_remembers_model(make_device, inventory, secrets, ddp):
    sent, answers = ddp
    answers["ps5"] = 620
    dev = make_device()
    res = asyncio.run(Adapter(dev, inventory).status())
    assert res.ok and res.data["power"] == "standby" and res.data["model"] == "ps5"
    assert [m for _, m, _ in sent] == ["ps4", "ps5"] and all(h == "192.168.1.50" for h, _, _ in sent)
    assert dev.extra["creds"]["playstation"]["model"] == "ps5"
    sent.clear()
    asyncio.run(Adapter(dev, inventory).status())
    assert [m for _, m, _ in sent] == ["ps5"]              # model is cached now


def test_status_off(make_device, inventory, secrets, ddp):
    res = asyncio.run(Adapter(make_device(name="PS4-123"), inventory).status())
    assert res.ok and res.data["power"] == "off_or_unreachable" and res.hint


def test_wake_not_logged_in(make_device, inventory, secrets, ddp):
    res = asyncio.run(Adapter(make_device(), inventory).do("wake", []))
    assert not res.ok and "rce login playstation" in res.hint
    assert ddp[0] == []


def test_wake_sends_credential_to_ps5_port(make_device, inventory, secrets, ddp, monkeypatch):
    sent, answers = ddp
    secrets["device:dev:playstation"] = {"credential": CRED, "model": "ps5"}
    answers["ps5"] = 620

    def flip(host, model, payload, wait=3.0, port=None):
        sent.append((host, model, payload))
        if payload.startswith(b"WAKEUP"):
            answers["ps5"] = 200
            return None
        code = answers[model]
        return {"status_code": code, "status": "Ok", "host-ip": host, "model": model, "host-name": "PS5"} if code else None
    monkeypatch.setattr(playstation, "ddp_exchange", flip)
    res = asyncio.run(Adapter(make_device(), inventory).do("wake", []))
    assert res.ok and res.data["power"] == "on"
    wakeups = [(m, p) for _, m, p in sent if p.startswith(b"WAKEUP")]
    assert len(wakeups) == 1 and wakeups[0][0] == "ps5"
    body = wakeups[0][1].decode()
    assert f"user-credential:{CRED}" in body and "auth-type:C" in body and "00030010" in body
    assert all(m == "ps5" for _, m, _ in sent)


def test_wake_already_on(make_device, inventory, secrets, ddp):
    sent, answers = ddp
    secrets["device:dev:playstation"] = {"credential": CRED, "model": "ps4"}
    answers["ps4"] = 200
    res = asyncio.run(Adapter(make_device(), inventory).do("wake", []))
    assert res.ok and res.message == "already on" and not any(p.startswith(b"WAKEUP") for _, _, p in sent)


def test_wake_silent_console(make_device, inventory, secrets, ddp):
    secrets["device:dev:playstation"] = {"credential": CRED}
    res = asyncio.run(Adapter(make_device(), inventory).do("wake", []))
    assert not res.ok and "rest mode" in res.hint
    assert sorted(m for _, m, p in ddp[0] if p.startswith(b"WAKEUP")) == ["ps4", "ps5"]


def test_standby_not_available_on_ps5(make_device, inventory, secrets, ddp):
    secrets["device:dev:playstation"] = {"credential": CRED, "model": "ps5"}
    res = asyncio.run(Adapter(make_device(), inventory).do("standby", []))
    assert not res.ok and "PS5" in res.message and "Remote Play" in res.hint


def test_standby_and_link_use_pyps4_session(make_device, inventory, secrets, ddp, monkeypatch):
    sent, answers = ddp
    answers["ps4"] = 200
    secrets["device:dev:playstation"] = {"credential": CRED, "model": "ps4"}
    created = []

    class FakePs4:
        def __init__(self, host, credential, device_name="x", **kw):
            created.append((host, credential, device_name))
            self.pins = []

        def standby(self):
            answers["ps4"] = 620
            return True

        def login(self, pin=""):
            self.pins.append(pin)
            return True

        def close(self):
            pass
    mod = types.ModuleType("pyps4_2ndscreen.ps4")
    mod.Ps4Legacy = FakePs4
    pkg = types.ModuleType("pyps4_2ndscreen")
    monkeypatch.setitem(sys.modules, "pyps4_2ndscreen", pkg)
    monkeypatch.setitem(sys.modules, "pyps4_2ndscreen.ps4", mod)
    dev = make_device()
    res = asyncio.run(Adapter(dev, inventory).do("link", ["1234"]))
    assert not res.ok and "8-digit" in res.message
    res = asyncio.run(Adapter(dev, inventory).do("link", ["12345678"]))
    assert res.ok and created[-1] == ("192.168.1.50", CRED, "rce") and dev.extra["creds"]["playstation"]["linked"] is True
    res = asyncio.run(Adapter(dev, inventory).do("standby", []))
    assert res.ok and res.data["power"] == "standby"


def test_standby_without_library_reports_missing_dependency(make_device, inventory, secrets, ddp, monkeypatch):
    from rce.adapters.base import MissingDependency
    secrets["device:dev:playstation"] = {"credential": CRED, "model": "ps4"}
    monkeypatch.setitem(sys.modules, "pyps4_2ndscreen", None)
    monkeypatch.setitem(sys.modules, "pyps4_2ndscreen.ps4", None)
    with pytest.raises(MissingDependency) as exc:
        asyncio.run(Adapter(make_device(), inventory).do("standby", []))
    assert exc.value.extra == "playstation"


def test_discover(make_device, inventory, secrets, monkeypatch):
    inventory.meta["network"] = "192.168.1.0/24"
    seen = []

    def fake_search(bcast, wait=3.0):
        seen.append(bcast)
        return [{"status_code": 200, "status": "Ok", "host-ip": "192.168.1.77", "model": "ps5", "host-name": "PS5"}]
    monkeypatch.setattr(playstation, "ddp_search_all", fake_search)
    res = asyncio.run(Adapter(make_device(), inventory).do("discover", []))
    assert res.ok and seen == ["192.168.1.255"] and res.data["consoles"][0]["ip"] == "192.168.1.77"
    assert res.data["consoles"][0]["power"] == "on"


def test_unknown_action(make_device, inventory):
    res = asyncio.run(Adapter(make_device(), inventory).do("launch", ["netflix"]))
    assert not res.ok and "unknown action" in res.message


def test_login_paste_credential(make_device, inventory, secrets, ddp, monkeypatch):
    sent, answers = ddp
    answers["ps5"] = 620
    dev = make_device(adapters=["playstation", "wol"])
    inventory.devices[dev.id] = dev
    inventory.save()
    answers_in = iter(["dev", "", "p"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers_in))
    monkeypatch.setattr(Adapter, "prompt_credentials", classmethod(lambda cls, fields, intro="": {"credential": CRED}))
    assert Adapter.login() is True
    assert secrets["device:dev:playstation"] == {"credential": CRED, "model": "ps5"}
    assert secrets["playstation"] == {"devices": ["dev"]}


def test_login_rejects_malformed_credential(make_device, inventory, secrets, ddp, monkeypatch):
    dev = make_device(adapters=["playstation"])
    inventory.devices[dev.id] = dev
    inventory.save()
    answers_in = iter(["dev", "ps4", "p"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers_in))
    monkeypatch.setattr(Adapter, "prompt_credentials", classmethod(lambda cls, fields, intro="": {"credential": "nope"}))
    assert Adapter.login() is False and not secrets
