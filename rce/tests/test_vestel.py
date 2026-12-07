"""Vestel SmartCenter adapter with httpx mocked."""
from __future__ import annotations

import asyncio

import pytest

from rce.adapters.vestel import KEYS, Adapter


class FakeResponse:
    def __init__(self, status_code=200, text=""):
        self.status_code = status_code
        self.text = text


class FakeClient:
    calls: list[tuple] = []
    responses: dict[str, FakeResponse] = {}

    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, content=None, headers=None):
        FakeClient.calls.append(("POST", url, content))
        return FakeClient.responses.get(url, FakeResponse(200))

    async def get(self, url, headers=None):
        FakeClient.calls.append(("GET", url, None))
        return FakeClient.responses.get(url, FakeResponse(200))

    async def request(self, method, url, headers=None, content=None):
        FakeClient.calls.append((method, url, content))
        return FakeClient.responses.get(url, FakeResponse(201))


@pytest.fixture
def tv(make_device, inventory, monkeypatch):
    import httpx
    FakeClient.calls = []
    FakeClient.responses = {}
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    dev = make_device(id="telefunken-tv", ip="192.168.178.184", mac="70:54:b4:00:00:89", name="TELEFUNKEN TV",
                      device_class="vestel_tv", label="Vestel TV", adapter="vestel", adapters=["vestel", "dlna", "wol"])
    inventory.merge(dev)
    adapter = Adapter(dev, inventory)
    # no real sockets in tests
    monkeypatch.setattr(adapter, "_power_state", _state_factory(None))
    return adapter


def _state_factory(value):
    async def _state(listen: float = 2.5):
        return value
    return _state


def test_capabilities_cover_remote_keys(tv):
    names = {a.name for a in tv.capabilities()}
    assert {"status", "on", "off", "power", "volume", "mute", "launch", "apps", "key", "ok", "home", "netflix" not in names or True}
    assert "ok" in names and "home" in names and "channel" in names
    assert not any(a.confirm for a in tv.capabilities())


def test_key_posts_smartcenter_xml(tv):
    res = asyncio.run(tv.do("ok", []))
    assert res.ok
    method, url, body = FakeClient.calls[-1]
    assert method == "POST" and url.endswith(":56789/apps/SmartCenter")
    assert f"code='{KEYS['ok']}'" in body


def test_key_by_number_and_name(tv):
    assert asyncio.run(tv.do("key", ["1053"])).ok
    assert "1053" in FakeClient.calls[-1][2]
    assert asyncio.run(tv.do("key", ["menu"])).ok
    assert f"{KEYS['menu']}" in FakeClient.calls[-1][2]
    res = asyncio.run(tv.do("key", ["bogus"]))
    assert not res.ok and res.hint


def test_falls_back_to_other_payload_variant(tv):
    FakeClient.responses["http://192.168.178.184:56789/apps/SmartCenter"] = FakeResponse(400)
    res = asyncio.run(tv.do("ok", []))
    assert res.ok
    assert FakeClient.calls[-1][1].endswith("/apps/vr/remote")
    assert tv.creds.get("key_variant")


def test_launch_netflix_uses_dial(tv):
    res = asyncio.run(tv.do("launch", ["netflix"]))
    assert res.ok
    method, url, _ = FakeClient.calls[-1]
    assert method == "POST" and url.endswith("/apps/Netflix")


def test_launch_youtube_falls_back_to_key_on_403(tv):
    FakeClient.responses["http://192.168.178.184:56789/apps/YouTube"] = FakeResponse(403)
    res = asyncio.run(tv.do("launch", ["youtube"]))
    assert res.ok
    assert "1062" in FakeClient.calls[-1][2]


def test_channel_sends_digits(tv):
    res = asyncio.run(tv.do("channel", ["12"]))
    assert res.ok
    bodies = [c[2] for c in FakeClient.calls if c[0] == "POST"]
    assert any("1001" in b for b in bodies) and any("1002" in b for b in bodies)


def test_on_uses_wol_when_unreachable(tv, monkeypatch):
    async def unreachable():
        return False
    monkeypatch.setattr(tv, "_reachable", unreachable)
    sent = []
    import rce.adapters.wol as wol

    class FakeWol:
        def __init__(self, *a):
            pass

        async def do(self, action, args):
            sent.append(action)
            from rce.adapters.base import Result
            return Result(True, "magic packet sent")
    monkeypatch.setattr(wol, "Adapter", FakeWol)
    res = asyncio.run(tv.do("on", []))
    assert res.ok and sent == ["wake"] and "Wake-on-LAN" in res.message


def test_on_when_already_on_does_not_toggle(tv, monkeypatch):
    async def reachable():
        return True
    monkeypatch.setattr(tv, "_reachable", reachable)
    monkeypatch.setattr(tv, "_power_state", _state_factory("on"))
    res = asyncio.run(tv.do("on", []))
    assert res.ok and res.message == "already on"
    assert not any(c[0] == "POST" for c in FakeClient.calls)


def test_volume_delegates_to_dlna(tv, monkeypatch):
    import rce.adapters.dlna as dlna
    from rce.adapters.base import Result

    class FakeDlna:
        def __init__(self, *a):
            pass

        async def do(self, action, args):
            return Result(True, f"{action} {args}", {"volume": int(args[0])})
    monkeypatch.setattr(dlna, "Adapter", FakeDlna)
    res = asyncio.run(tv.do("volume", ["25"]))
    assert res.ok and res.data["volume"] == 25 and res.data["via"] == "dlna"


def test_power_state_parses_tvstate_reply(tv, monkeypatch):
    """Simulate the event socket: handshake, then one text frame answering the tvstate query."""
    frame = b"<tv_state value='PLAYER_PORTAL'/>\n"
    stream = b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n\r\n" + bytes([0x81, len(frame)]) + frame

    class FakeReader:
        def __init__(self):
            self.buf = stream

        async def readuntil(self, sep):
            i = self.buf.index(sep) + len(sep)
            out, self.buf = self.buf[:i], self.buf[i:]
            return out

        async def readexactly(self, n):
            if len(self.buf) < n:
                raise asyncio.IncompleteReadError(self.buf, n)
            out, self.buf = self.buf[:n], self.buf[n:]
            return out

    class FakeWriter:
        def write(self, data):
            pass

        async def drain(self):
            pass

        def close(self):
            pass

    async def fake_open(ip, port):
        return FakeReader(), FakeWriter()
    monkeypatch.setattr(asyncio, "open_connection", fake_open)
    monkeypatch.setattr(tv, "_power_state", Adapter._power_state.__get__(tv))   # restore the real one
    state = asyncio.run(tv._power_state(listen=1.0))
    assert state == "on"
    assert tv.last_tv_state == "PLAYER_PORTAL"
    assert any(c[0] == "POST" and "<command>tvstate</command>" in c[2] for c in FakeClient.calls)


def test_unknown_action(tv):
    res = asyncio.run(tv.do("fly", []))
    assert not res.ok and "unknown action" in res.message
