"""Conformance case: Xbox SmartGlass over UDP 5050."""
UDP_PORTS = [5050]
SAFE_ACTIONS = ["on", "off"]      # safe only because isolate() below pins the library's broadcasts to loopback


def isolate(monkeypatch, tmp_path):
    """xbox.sg always sends discovery and power-on packets to 255.255.255.255 and 239.255.255.250 in
    addition to the console's address. In tests nothing may leave the machine."""
    import xbox.sg.console  # noqa: F401  (must be imported before xbox.sg.protocol: circular import)
    import xbox.sg.protocol as protocol
    monkeypatch.setattr(protocol, "BROADCAST", "127.0.0.1")
    monkeypatch.setattr(protocol, "MULTICAST", "127.0.0.1")


def prepare(adapter, monkeypatch, tmp_path, keyring):
    keyring[adapter._login_key()] = {"liveid": "FD00000000000000"}
