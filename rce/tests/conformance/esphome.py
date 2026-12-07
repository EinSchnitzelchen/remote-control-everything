"""Conformance case: ESPHome native API on TCP 6053; 'paired' = an encryption key is stored for the device."""
PORTS = [6053]
SAFE_ACTIONS = ["entities", "sensors"]


def prepare(adapter, monkeypatch, tmp_path, keyring):
    keyring[adapter.secret_key] = {"noise_psk": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=", "name": "fake"}
