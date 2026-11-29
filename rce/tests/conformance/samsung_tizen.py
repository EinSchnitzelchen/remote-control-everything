"""Conformance case: Samsung Tizen TV. REST on 8001, secure WebSocket on 8002; needs a pairing token."""
PORTS = [8001, 8002]
SAFE_ACTIONS = ["apps"]


def prepare(adapter, monkeypatch, tmp_path, keyring):
    """Paired = a (fake) token is stored in the device creds."""
    adapter.creds["token"] = "00000000"
