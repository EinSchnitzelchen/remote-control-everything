"""Conformance case: LG webOS TV. Secure WebSocket on 3001; needs a client key."""
PORTS = [3001]
SAFE_ACTIONS = ["inputs", "apps"]


def prepare(adapter, monkeypatch, tmp_path, keyring):
    """Paired = a (fake) client key is stored in the device creds."""
    adapter.creds["client_key"] = "0123456789abcdef0123456789abcdef"
