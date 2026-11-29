"""Conformance case: generic DLNA/UPnP renderer. Description fetched over HTTP (UDP 1900 is left out: often taken by the OS SSDP service)."""
PORTS = [49152]


def prepare(adapter, monkeypatch, tmp_path, keyring):
    """No pairing, but a cached description URL makes the adapter skip the SSDP search and really fetch it."""
    adapter.creds["location"] = f"http://{adapter.device.ip}:49152/description.xml"
