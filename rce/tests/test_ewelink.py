"""eWeLink LAN adapter: crypto round trip, request shape, multi-channel handling, login gating."""
from __future__ import annotations

import asyncio
import base64
import json

import pytest

from rce.adapters.ewelink import Adapter, decrypt_data, encrypt_data
from tests.helpers import needs

pytestmark = needs("cryptography")

KEY = "0123456789abcdef0123456789abcdef"


def test_encrypt_decrypt_roundtrip():
    data, iv = encrypt_data({"switch": "on"}, KEY)
    assert decrypt_data(data, iv, KEY) == {"switch": "on"}
    with pytest.raises(Exception):
        decrypt_data(data, iv, "wrong-key-wrong-key-wrong-key-wro")


class FakeClient:
    posts: list[tuple[str, dict]] = []
    error = 0

    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, json=None, headers=None):
        FakeClient.posts.append((url, json))

        class R:
            status_code = 200

            def json(self_inner):
                return {"seq": 1, "error": FakeClient.error, "data": {}}
        return R()


@pytest.fixture
def strip(make_device, inventory, monkeypatch):
    import httpx
    FakeClient.posts, FakeClient.error = [], 0
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    dev = make_device(id="ewelink-10014a7dde", ip="192.168.178.50", mac="b4:fb:e3:51:0e:0e", name="eWeLink_10014a7dde",
                      device_class="ewelink", label="Sonoff", adapter="ewelink", adapters=["ewelink"], controllable="login",
                      extra={"mdns": {"_ewelink._tcp.local.": {"id": "10014a7dde", "type": "strip", "encrypt": "true",
                                                              "_port": "8081"}}})
    inventory.merge(dev)
    adapter = Adapter(dev, inventory)
    state = {"switches": [{"switch": "off", "outlet": 0}, {"switch": "on", "outlet": 1}]}

    async def fake_state():
        return state
    monkeypatch.setattr(adapter, "_state", fake_state)
    return adapter


def test_not_logged_in_without_key(strip, monkeypatch):
    monkeypatch.setattr(Adapter, "load_login", classmethod(lambda cls: None))
    assert strip.is_logged_in() is False
    res = asyncio.run(strip.do("on", []))
    assert not res.ok and "rce login ewelink" in (res.hint or "")


def test_on_all_channels_is_encrypted_switches_post(strip, monkeypatch):
    monkeypatch.setattr(Adapter, "load_login", classmethod(lambda cls: {"devices": {"10014a7dde": {"devicekey": KEY, "name": "Flur"}}}))
    assert strip.is_logged_in()
    res = asyncio.run(strip.do("on", []))
    assert res.ok
    url, body = FakeClient.posts[-1]
    assert url == "http://192.168.178.50:8081/zeroconf/switches"
    assert body["deviceid"] == "10014a7dde" and body["encrypt"] is True
    plain = decrypt_data(body["data"], body["iv"], KEY)
    assert plain == {"switches": [{"switch": "on", "outlet": 0}, {"switch": "on", "outlet": 1}]}
    assert strip.device.name == "Flur"            # cloud name adopted


def test_toggle_single_channel(strip, monkeypatch):
    monkeypatch.setattr(Adapter, "load_login", classmethod(lambda cls: {"devices": {"10014a7dde": {"devicekey": KEY}}}))
    res = asyncio.run(strip.do("toggle", ["1"]))
    assert res.ok and "channel 1" in res.message
    plain = decrypt_data(FakeClient.posts[-1][1]["data"], FakeClient.posts[-1][1]["iv"], KEY)
    assert plain == {"switches": [{"switch": "off", "outlet": 1}]}


def test_device_error_401_gives_relogin_hint(strip, monkeypatch):
    monkeypatch.setattr(Adapter, "load_login", classmethod(lambda cls: {"devices": {"10014a7dde": {"devicekey": KEY}}}))
    FakeClient.error = 401
    res = asyncio.run(strip.do("off", ["0"]))
    assert not res.ok and "login ewelink" in res.hint


def test_diy_mode_sends_plain_switch(make_device, inventory, monkeypatch):
    import httpx
    FakeClient.posts, FakeClient.error = [], 0
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    dev = make_device(id="sonoff-diy", ip="10.0.0.7", name="eWeLink_1000aaaaaa", device_class="ewelink", label="Sonoff",
                      adapter="ewelink", adapters=["ewelink"], extra={"mdns": {"_ewelink._tcp.local.": {"id": "1000aaaaaa", "encrypt": "false"}}})
    inventory.merge(dev)
    adapter = Adapter(dev, inventory)

    async def fake_state():
        return {"switch": "off"}
    monkeypatch.setattr(adapter, "_state", fake_state)
    assert adapter.is_logged_in()
    res = asyncio.run(adapter.do("on", []))
    assert res.ok
    url, body = FakeClient.posts[-1]
    assert url.endswith(":8081/zeroconf/switch") and body["data"] == {"switch": "on"} and "encrypt" not in body


def test_capabilities_and_unknown(strip):
    names = {a.name for a in strip.capabilities()}
    assert {"status", "on", "off", "toggle", "channels", "brightness"} <= names
    res = asyncio.run(strip.do("fly", []))
    assert not res.ok


# ---- direct mDNS question (found necessary on a real Sonoff) ------------------------------------
import asyncio as _asyncio  # noqa: E402
import socket as _socket  # noqa: E402
import threading as _threading  # noqa: E402


class _MdnsDevice:
    """Answers a TXT question on an ephemeral UDP port like a device would on 5353; can ignore the
    first N questions to imitate the once-per-second answer limit."""

    def __init__(self, name: str, txt: dict, ignore_first: int = 0):
        from zeroconf import DNSIncoming, DNSOutgoing, DNSText
        from zeroconf.const import _CLASS_IN, _FLAGS_AA, _FLAGS_QR_RESPONSE, _TYPE_TXT
        self.sock = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.questions, self.ignore, self.stop = 0, ignore_first, False
        raw = b"".join(bytes([len(f"{k}={v}")]) + f"{k}={v}".encode() for k, v in txt.items())

        def serve():
            while not self.stop:
                try:
                    data, addr = self.sock.recvfrom(9000)
                except OSError:
                    continue
                DNSIncoming(data)
                self.questions += 1
                if self.questions <= self.ignore:
                    continue
                out = DNSOutgoing(_FLAGS_QR_RESPONSE | _FLAGS_AA)
                out.add_answer_at_time(DNSText(name, _TYPE_TXT, _CLASS_IN, 4500, raw), 0)
                self.sock.sendto(out.packets()[0], addr)
        self.thread = _threading.Thread(target=serve, daemon=True)
        self.thread.start()

    def close(self):
        self.stop = True
        self.thread.join(timeout=1)
        self.sock.close()


def _direct_adapter(make_device, inventory):
    dev = make_device(id="sw", ip="127.0.0.1", name="eWeLink_10014a7dde", adapter="ewelink", adapters=["ewelink"],
                      extra={"mdns": {"_ewelink._tcp.local.": {"id": "10014a7dde", "encrypt": "false"}}})
    inventory.merge(dev)
    return Adapter(dev, inventory)


def test_direct_txt_question_reads_the_record(make_device, inventory):
    name = "eWeLink_10014a7dde._ewelink._tcp.local."
    device = _MdnsDevice(name, {"id": "10014a7dde", "type": "plug", "seq": "7", "data1": '{"switch":"on"}'})
    try:
        adapter = _direct_adapter(make_device, inventory)
        props = _asyncio.run(adapter._txt_direct(name, port=device.port))
        assert props["id"] == "10014a7dde" and props["data1"] == '{"switch":"on"}'
        assert adapter._decode_state(props) == {"switch": "on"}
        assert device.questions == 1
    finally:
        device.close()


def test_direct_txt_question_retries_once_for_the_rate_limit(make_device, inventory):
    """A real Sonoff answers at most about once per second: the first question may go unanswered."""
    name = "eWeLink_10014a7dde._ewelink._tcp.local."
    device = _MdnsDevice(name, {"id": "10014a7dde", "data1": '{"switch":"off"}'}, ignore_first=1)
    try:
        adapter = _direct_adapter(make_device, inventory)
        props = _asyncio.run(adapter._txt_direct(name, port=device.port))
        assert props and props["data1"] == '{"switch":"off"}' and device.questions == 2
    finally:
        device.close()


def test_direct_txt_question_gives_up_quietly(make_device, inventory):
    name = "eWeLink_10014a7dde._ewelink._tcp.local."
    device = _MdnsDevice(name, {"id": "x"}, ignore_first=99)
    try:
        adapter = _direct_adapter(make_device, inventory)
        assert _asyncio.run(adapter._txt_direct(name, port=device.port, deadline=0.6)) is None
    finally:
        device.close()
