"""Conformance case: PlayStation. DDP over UDP 987 (PS4) / 9302 (PS5); Second Screen session on TCP 997."""
PORTS = [997]
UDP_PORTS = [987, 9302]
SAFE_ACTIONS = ["wake", "standby"]     # both go to the device IP only; 'discover' is a LAN broadcast and is not run


def prepare(adapter, monkeypatch, tmp_path, keyring):
    keyring[adapter._login_key()] = {"credential": "00" * 32}
