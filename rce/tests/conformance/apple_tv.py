"""Conformance case: Apple TV (pyatv). Discovery by unicast mDNS (UDP 5353), then AirPlay / Companion."""
UDP_PORTS = [5353]
SAFE_ACTIONS = ["apps"]


def prepare(adapter, monkeypatch, tmp_path, keyring):
    """Paired = fake Companion and AirPlay credential strings are stored in the device creds."""
    adapter.creds["companion"] = "0" * 64
    adapter.creds["airplay"] = "0" * 64
