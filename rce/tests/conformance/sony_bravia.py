"""Conformance case: Sony Bravia (pybravia). Plain HTTP REST + IRCC on port 80; needs a Pre-Shared Key."""
PORTS = [80]
SAFE_ACTIONS = ["inputs", "apps", "keys"]


def prepare(adapter, monkeypatch, tmp_path, keyring):
    """Logged in = a (fake) PSK sits in the credential store under the per-device key."""
    keyring[adapter.device_login_key] = {"psk": "0000"}
