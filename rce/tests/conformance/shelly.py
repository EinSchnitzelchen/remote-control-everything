"""Conformance case: Shelly. Plain HTTP on port 80; the device password is optional (not faked here)."""
PORTS = [80]
SAFE_ACTIONS = ["power", "on", "off", "toggle"]     # plain HTTP requests to the test address


def prepare(adapter, monkeypatch, tmp_path, keyring):
    """A stored (fake) device password, so the authenticated request path runs as well."""
    keyring[adapter.secret_key] = {"password": "fake-password-for-conformance"}
