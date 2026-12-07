"""HTTP client factory for device traffic.

Creating an `httpx.AsyncClient` builds a TLS context and loads the CA bundle: about 200 ms on a
typical PC, forty times longer than the request to a device on the LAN. Remote-control keys must
not pay that every time, so contexts are built once per process and shared.

    client(plain=True, timeout=5)   for http:// endpoints of LAN devices: no CA bundle is loaded at all
    client(timeout=5)               verified TLS with the shared default context (first use loads the CA bundle)

`plain=True` must only be used for http:// URLs; a TLS connection made with it would not be verified.
`httpx.AsyncClient` is looked up at call time, so tests can still replace it with a fake.
"""
from __future__ import annotations

import ssl

_verified: ssl.SSLContext | None = None
_plain: ssl.SSLContext | None = None


def _verified_context() -> ssl.SSLContext:
    global _verified
    if _verified is None:
        import httpx
        _verified = httpx.create_ssl_context()
    return _verified


def _plain_context() -> ssl.SSLContext:
    """A context that is never used for a handshake (plain HTTP only); cheap to build."""
    global _plain
    if _plain is None:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        _plain = ctx
    return _plain


def client(plain: bool = False, **kwargs):
    import httpx
    if "verify" not in kwargs:
        kwargs["verify"] = _plain_context() if plain else _verified_context()
    return httpx.AsyncClient(**kwargs)
