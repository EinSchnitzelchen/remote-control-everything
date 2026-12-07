"""Conformance case: Android TV Remote v2. TLS on 6466 (remote) / 6467 (pairing)."""
import asyncio

PORTS = [6466, 6467]


def prepare(adapter, monkeypatch, tmp_path, keyring):
    """Paired = a client certificate exists and creds say so. Generate a real (throwaway) certificate.
    The library's client must be created inside a running event loop."""
    async def generate():
        await adapter._remote().async_generate_cert_if_missing()
    asyncio.run(generate())
    adapter.creds["paired"] = True
