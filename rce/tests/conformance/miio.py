"""Conformance case: Xiaomi miIO. UDP 54321; logged in = a (fake) 32-hex token is stored for the device."""
UDP_PORTS = [54321]


def prepare(adapter, monkeypatch, tmp_path, keyring):
    keyring[adapter.secret_key] = {"token": "00112233445566778899aabbccddeeff", "model": "roborock.vacuum.fake"}
