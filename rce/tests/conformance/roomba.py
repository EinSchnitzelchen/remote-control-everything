"""Conformance case: iRobot Roomba. Local MQTT over TLS on 8883 (password fetch also 8883); discovery on UDP 5678."""
PORTS = [8883]
UDP_PORTS = [5678]


def prepare(adapter, monkeypatch, tmp_path, keyring):
    adapter.creds.update(blid="0123456789ABCDEF", password=":1:fake:password")
