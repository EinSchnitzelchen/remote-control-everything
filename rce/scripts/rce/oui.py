"""Offline MAC vendor lookup via netaddr's bundled IEEE OUI registry."""
from __future__ import annotations

from functools import lru_cache


@lru_cache(maxsize=4096)
def vendor(mac: str | None) -> str | None:
    if not mac:
        return None
    try:
        from netaddr import EUI, NotRegisteredError
    except ImportError:
        return None
    try:
        eui = EUI(mac)
    except Exception:
        return None
    for getter in (lambda: eui.oui.registration().org, lambda: eui.iab.registration().org):
        try:
            org = getter()
            if org:
                return _clean(str(org))
        except Exception:
            continue
    return None


def _clean(org: str) -> str:
    org = org.replace("，", ",").strip()
    org = org.split(",")[0].strip() or org
    for suffix in (", Inc.", " Inc.", ", Inc", " Inc", " Co., Ltd.", " Co.,Ltd.", " Co., Ltd", " Ltd.",
                   " Ltd", " GmbH", " Corporation", " Corp.", " Corp", " LLC", " AG", " B.V.", " S.A.", " Limited"):
        if org.endswith(suffix):
            org = org[: -len(suffix)].rstrip(",. ")
    return org
