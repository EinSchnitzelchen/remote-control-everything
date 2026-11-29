"""Conformance case: FRITZ!Box TR-064 on 49000 (HTTP). Fake credentials; the address is the test device (127.0.0.1)."""
PORTS = [49000]
SAFE_ACTIONS = ["hosts", "wifi_status", "calls"]    # read-only; reconnect/reboot are confirm-first and not run


def prepare(adapter, monkeypatch, tmp_path, keyring):
    """No 'address' in the credentials, so the adapter uses the device IP (127.0.0.1 or 192.0.2.1), never the real router."""
    keyring[adapter.login_key] = {"username": "rce-conformance-test", "password": "not-a-real-password"}
