"""Conformance case: Kasa/Tapo. UDP discovery on 9999 and 20002, then TCP 9999 (legacy) or HTTP 80 (KLAP/AES).
Logged in = TP-Link account credentials in the keyring (fake). python-kasa never contacts the TP-Link cloud."""
PORTS = [80, 9999]
UDP_PORTS = [9999, 20002]
SAFE_ACTIONS = ["children", "energy"]


def prepare(adapter, monkeypatch, tmp_path, keyring):
    keyring[adapter.effective_login_key()] = {"email": "fake@example.invalid", "password": "fake-password"}
