"""Conformance case: Sonoff/eWeLink LAN mode. Encrypted HTTP POST on 8081; state comes from mDNS."""
import asyncio

PORTS = [8081]
# on/off/toggle are plain HTTP POSTs to the test address; they exercise the encryption and request path.
SAFE_ACTIONS = ["channels", "on", "off", "toggle"]


def isolate(monkeypatch, tmp_path):
    """_state() asks the REAL network for the device's mDNS record (multicast). Replace zeroconf's classes
    with stand-ins that never open a socket and find nothing. The mDNS code itself is therefore not covered."""
    import zeroconf.asyncio as zc

    class FakeZeroconf:
        zeroconf = object()

        async def async_close(self):
            pass

    class FakeInfo:
        properties: dict = {}

        def __init__(self, *args, **kwargs):
            pass

        async def async_request(self, zeroconf, timeout, question_type=None):
            await asyncio.sleep(0.05)
            return False

    monkeypatch.setattr(zc, "AsyncZeroconf", FakeZeroconf)
    monkeypatch.setattr(zc, "AsyncServiceInfo", FakeInfo)


def prepare(adapter, monkeypatch, tmp_path, keyring):
    """Logged in = device id + device key known."""
    adapter.creds.update(deviceid="1000fake000", devicekey="fake-device-key-for-conformance", port=8081)
