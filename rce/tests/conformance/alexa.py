"""Conformance case: Amazon Echo through the Amazon cloud (helper process in its own environment).

The adapter never talks to the test address: it talks to its helper, which talks to Amazon. In
tests the helper is tests/fakes/alexa_fake_helper.py (see the `fake_sidecars` fixture in
conftest.py), so nothing here can reach Amazon. "refused / garbage / silent" therefore all look
the same to this adapter; what the suite still proves is: Results, never exceptions, hints on
failure, inside the time budget, with and without consent and login.
"""
PORTS: list[int] = []
# Answered by the fake helper; no request leaves this machine.
SAFE_ACTIONS = ["devices", "routines", "play", "volume_up"]


def prepare(adapter, monkeypatch, tmp_path, keyring):
    """The user agreed to cloud control, is logged in, and this LAN device is linked to an account device."""
    from rce import cloud
    cloud.allow("alexa", via="test")
    keyring["alexa"] = {
        "email": "user@example.com", "login_data": {"access_token": "fake"}, "domain": "amazon.de",
        "devices": [{"serial": "SERIAL-KITCHEN", "name": "Küche", "family": "ECHO", "type": "A1",
                     "model": "Echo Dot", "online": True, "voice": True, "media": True}],
    }
    adapter.creds.update(serial="SERIAL-KITCHEN", name="Küche")
