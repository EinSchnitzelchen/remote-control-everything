"""Data model shared by discovery, identification and adapters."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Evidence:
    """One observation about a host. Identification reasons over a list of these."""

    source: str          # arp | ping | mdns | ssdp | fritz | port | hostname | oui
    kind: str            # e.g. "service_type", "st", "manufacturer", "open_port", "vendor"
    value: str
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class Host:
    """Everything we learned about one IP during a scan."""

    ip: str
    mac: str | None = None
    hostnames: list[str] = field(default_factory=list)
    vendor: str | None = None
    mac_randomized: bool = False
    alive: bool = False
    is_gateway: bool = False
    evidence: list[Evidence] = field(default_factory=list)

    def add(self, source: str, kind: str, value: str, **detail: Any) -> None:
        value = str(value)
        for e in self.evidence:
            if e.source == source and e.kind == kind and e.value == value:
                e.detail.update(detail)
                return
        self.evidence.append(Evidence(source, kind, value, dict(detail)))

    def values(self, kind: str, source: str | None = None) -> list[str]:
        return [e.value for e in self.evidence if e.kind == kind and (source is None or e.source == source)]

    def first(self, kind: str, source: str | None = None) -> str | None:
        vals = self.values(kind, source)
        return vals[0] if vals else None

    def details(self, kind: str) -> list[dict[str, Any]]:
        return [e.detail for e in self.evidence if e.kind == kind]


@dataclass
class Identification:
    device_class: str = "unknown"
    label: str = "Unknown device"
    adapters: list[str] = field(default_factory=list)   # all adapters that apply; first is primary
    confidence: float = 0.0                             # 0..1
    reasons: list[str] = field(default_factory=list)
    needs_pairing: bool = False
    needs_login: bool = False                           # vendor account login required once (Tier 2)
    note: str | None = None                             # human hint for Tier 3 / limitations

    @property
    def adapter(self) -> str | None:
        return self.adapters[0] if self.adapters else None


@dataclass
class Device:
    """A host plus its identification; this is what the CLI prints and the inventory stores."""

    id: str
    ip: str
    mac: str | None
    name: str
    vendor: str | None
    device_class: str
    label: str
    adapter: str | None
    adapters: list[str]
    confidence: float
    controllable: str                   # yes | pairing | login | no
    alive: bool = True
    reasons: list[str] = field(default_factory=list)
    note: str | None = None
    hostnames: list[str] = field(default_factory=list)
    services: list[str] = field(default_factory=list)   # mDNS types / SSDP STs seen
    open_ports: list[int] = field(default_factory=list)
    model: str | None = None
    manufacturer: str | None = None
    last_seen: str | None = None
    paired: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Device":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in known})
