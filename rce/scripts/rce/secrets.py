"""Credential storage in the OS credential store (Windows Credential Manager, macOS Keychain,
Secret Service on Linux) via `keyring`. We never write passwords to devices.json.

Each entry is a JSON dict stored under service "rce" with the adapter/device key as username.
Logins belong to a network: away from home (rce/places.py) the service is "rce@<place>", so the
router login stored at home is never offered to somebody else's router.

Large entries: Windows Credential Manager refuses values above 2560 bytes (1280 characters as
UTF-16), and an account login with tokens, cookies and a private key is several times that. Such
an entry is split: the main key holds {"__rce_chunks__": n} and the text lives in "<key>#1" ..
"<key>#n". Reading, replacing and deleting treat the parts as one entry.
"""
from __future__ import annotations

import json
from typing import Any

SERVICE = "rce"
CHUNK_CHARS = 1000            # safely below the Windows limit, also for non-ASCII text
_CHUNK_MARK = "__rce_chunks__"
_MAX_CHUNKS = 200


class KeyringUnavailable(RuntimeError):
    pass


def service() -> str:
    from . import inventory
    return f"{SERVICE}@{inventory.PLACE}" if inventory.PLACE else SERVICE


def _backend():
    try:
        import keyring
        from keyring.errors import NoKeyringError  # noqa: F401
    except ImportError as exc:
        raise KeyringUnavailable("The 'keyring' package is not installed.") from exc
    return keyring


def _chunk_count(raw: str | None) -> int:
    """n when `raw` is a chunk header, else 0."""
    if not raw or _CHUNK_MARK not in raw:
        return 0
    try:
        head = json.loads(raw)
    except ValueError:
        return 0
    n = head.get(_CHUNK_MARK) if isinstance(head, dict) and len(head) == 1 else None
    return n if isinstance(n, int) and 0 < n <= _MAX_CHUNKS else 0


def _read(kr, key: str) -> dict[str, Any] | None:
    raw = kr.get_password(service(), key)
    if not raw:
        return None
    n = _chunk_count(raw)
    if n:
        parts = [kr.get_password(service(), f"{key}#{i}") for i in range(1, n + 1)]
        if any(p is None for p in parts):
            return None                      # a part is gone: the entry is unusable, treat as absent
        raw = "".join(parts)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"value": raw}


def _drop_parts(kr, key: str, first: int, last: int) -> None:
    for i in range(first, last + 1):
        try:
            kr.delete_password(service(), f"{key}#{i}")
        except Exception:
            pass


def _write(kr, key: str, data: dict[str, Any]) -> None:
    old = _chunk_count(kr.get_password(service(), key))
    text = json.dumps(data, separators=(",", ":"))
    if len(text) <= CHUNK_CHARS:
        kr.set_password(service(), key, text)
        _drop_parts(kr, key, 1, old)
        return
    parts = [text[i:i + CHUNK_CHARS] for i in range(0, len(text), CHUNK_CHARS)]
    if len(parts) > _MAX_CHUNKS:
        raise ValueError(f"secret '{key}' is too large to store ({len(text)} characters)")
    for i, part in enumerate(parts, 1):
        kr.set_password(service(), f"{key}#{i}", part)
    kr.set_password(service(), key, json.dumps({_CHUNK_MARK: len(parts)}))
    _drop_parts(kr, key, len(parts) + 1, old)


def _remove(kr, key: str) -> bool:
    try:
        old = _chunk_count(kr.get_password(service(), key))
    except Exception:
        old = 0
    _drop_parts(kr, key, 1, old)
    try:
        kr.delete_password(service(), key)
        return True
    except Exception:
        return False


def get_secret(key: str) -> dict[str, Any] | None:
    kr = _backend()
    try:
        return _read(kr, key)
    except Exception as exc:
        raise KeyringUnavailable(f"No usable OS credential store: {exc}") from exc


def set_secret(key: str, data: dict[str, Any]) -> None:
    kr = _backend()
    try:
        _write(kr, key, data)
    except Exception as exc:
        raise KeyringUnavailable(f"Could not write to the OS credential store: {exc}") from exc


def delete_secret(key: str) -> bool:
    return _remove(_backend(), key)
