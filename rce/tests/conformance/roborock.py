"""Conformance case: Roborock. Local V1 channel on TCP 58867; the cloud/MQTT fallback is switched off for the test."""
PORTS = [58867]
SAFE_ACTIONS = ["devices", "rooms"]


def prepare(adapter, monkeypatch, tmp_path, keyring):
    """Logged in = stored account data with one fake robot, so the local connection to the test IP is attempted.
    The adapter's fallback (_cloud_rpc -> create_device_manager) would talk to the real Roborock cloud with fake
    credentials: it is patched to fail like an offline cloud."""
    keyring[adapter.effective_login_key()] = {
        "username": "fake@example.invalid", "base_url": "https://invalid.example.invalid",
        "user_data": {}, "rooms": [{"id": 1, "name": "Kitchen"}],
        "home_data_devices": [{"duid": "fake-duid-0001", "name": "Fake Roborock", "local_key": "0123456789abcdef",
                               "model": "roborock.vacuum.fake", "pv": "1.0"}]}

    async def no_cloud(stored, robot):
        raise ConnectionError("cloud fallback disabled by the conformance test")
    monkeypatch.setattr(adapter, "_cloud_rpc", no_cloud)
