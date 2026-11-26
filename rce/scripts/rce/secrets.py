"""Credential storage in the OS credential store (Windows Credential Manager, macOS Keychain,
Secret Service on Linux) via `keyring`. We never write passwords to devices.json.

Each entry is a JSON dict stored under service "rce" with the adapter/device key as username.
"""
from __future__ import annotations

import json
from typing import Any

SERVICE = "rce"


class KeyringUnavailable(RuntimeError):
    pass


def _backend():
    try:
        import keyring
        from keyring.errors import NoKeyringError  # noqa: F401
    except ImportError as exc:
        raise KeyringUnavailable("The 'keyring' package is not installed.") from exc
    return keyring


def get_secret(key: str) -> dict[str, Any] | None:
    kr = _backend()
    try:
        raw = kr.get_password(SERVICE, key)
    except Exception as exc:
        raise KeyringUnavailable(f"No usable OS credential store: {exc}") from exc
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"value": raw}


def set_secret(key: str, data: dict[str, Any]) -> None:
    kr = _backend()
    try:
        kr.set_password(SERVICE, key, json.dumps(data))
    except Exception as exc:
        raise KeyringUnavailable(f"Could not write to the OS credential store: {exc}") from exc


def delete_secret(key: str) -> bool:
    kr = _backend()
    try:
        kr.delete_password(SERVICE, key)
        return True
    except Exception:
        return False
