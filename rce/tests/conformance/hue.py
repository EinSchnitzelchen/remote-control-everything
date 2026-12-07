"""Conformance case: Philips Hue bridge. HTTP 80 / HTTPS 443; paired = an app key exists."""
PORTS = [80, 443]
SAFE_ACTIONS = ["lights", "rooms", "scenes"]


def prepare(adapter, monkeypatch, tmp_path, keyring):
    adapter.creds["app_key"] = "FAKE-APP-KEY-for-conformance"
    adapter.creds["api_version"] = 2
