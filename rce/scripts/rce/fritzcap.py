"""Record what devices send, with the packet capture the user's own FRITZ!Box offers.

A FRITZ!Box can write everything that crosses one of its interfaces as a pcap stream (the page
behind http://fritz.box/html/capture.html). The router carries every device's traffic anyway, so
this needs no trick in the network; it needs the box's login, which `rce login fritz` stored in the
OS credential store. The stream is read for a few seconds, summarised per device by rce/pcap.py
and thrown away: only names, addresses, ports and sizes are kept.

The capture runs on the LAN side, and the download of the capture is itself LAN traffic. A small
snap length keeps that loop from feeding itself (each recorded packet is far smaller than the
packet that carries it).
"""
from __future__ import annotations

import hashlib
import re
import time
from typing import Any
from xml.etree import ElementTree as ET

from . import pcap, secrets
from .inventory import Inventory, now_iso

SNAPLEN = 480
DEFAULT_IFACE = "1-lan"
NO_SID = "0000000000000000"


class CaptureError(RuntimeError):
    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.hint = hint


def challenge_response(challenge: str, password: str) -> str:
    """AVM's login answer: PBKDF2 for a `2$...` challenge, the MD5 scheme for older boxes."""
    if challenge.startswith("2$"):
        _, iter1, salt1, iter2, salt2 = challenge.split("$")
        hash1 = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt1), int(iter1))
        hash2 = hashlib.pbkdf2_hmac("sha256", hash1, bytes.fromhex(salt2), int(iter2))
        return f"{salt2}${hash2.hex()}"
    digest = hashlib.md5(f"{challenge}-{password}".encode("utf-16-le")).hexdigest()
    return f"{challenge}-{digest}"


def _field(xml_text: str, name: str) -> str:
    try:
        el = ET.fromstring(xml_text).find(name)
        return (el.text or "") if el is not None else ""
    except ET.ParseError:
        return ""


def login(client, base: str, creds: dict[str, Any]) -> str:
    """Session id for the FRITZ!Box web interface."""
    r = client.get(f"{base}/login_sid.lua", params={"version": "2"})
    sid = _field(r.text, "SID")
    if sid and sid != NO_SID:
        return sid
    challenge = _field(r.text, "Challenge")
    if not challenge:
        raise CaptureError("this does not look like a FRITZ!Box login page",
                           "check the address stored by `rce login fritz`")
    block = _field(r.text, "BlockTime")
    if block.isdigit() and int(block) > 0:
        raise CaptureError(f"the FRITZ!Box blocks logins for another {block} s after failed attempts",
                           "wait and try again; rce does not retry on its own")
    r = client.post(f"{base}/login_sid.lua", params={"version": "2"},
                    data={"username": creds.get("username") or "", "response":
                          challenge_response(challenge, creds.get("password") or "")})
    sid = _field(r.text, "SID")
    if not sid or sid == NO_SID:
        raise CaptureError("the FRITZ!Box rejected the stored login",
                           "log in again: the FRITZ!Box form in the phone remote, or `rce login fritz`")
    return sid


def interfaces(client, base: str, sid: str) -> list[dict[str, str]]:
    """Capture interfaces the box lists, as [{id, label}]. Empty when the page could not be read."""
    pages = []
    try:
        pages.append(client.get(f"{base}/capture.lua", params={"sid": sid}).text)
    except Exception:
        pass
    try:
        pages.append(client.post(f"{base}/data.lua", data={"xhr": "1", "sid": sid, "page": "cap", "lang": "en"}).text)
    except Exception:
        pass
    found: dict[str, str] = {}
    for page in pages:
        for m in re.finditer(r'(?:value|id)=\\?"(?:uiStart_)?(\d+-[\w.]+)\\?"', page):
            ident = m.group(1)
            before = re.sub(r"<[^>]+>|\\[nt]", " ", page[max(0, m.start() - 400):m.start()])
            label = re.sub(r"\s+", " ", before).strip()[-60:]
            found.setdefault(ident, label)
    return [{"id": k, "label": v} for k, v in found.items()]


class _Deadline:
    """File-like view of a streamed response that reports end-of-file once time is up."""

    def __init__(self, chunks, seconds: float):
        self.chunks, self.until, self.buf = chunks, time.monotonic() + seconds, b""
        self.total = 0

    def read(self, n: int) -> bytes:
        while len(self.buf) < n:
            if time.monotonic() >= self.until:
                return b""
            try:
                chunk = next(self.chunks)
            except StopIteration:
                return b""
            except Exception:                              # read timeout: the interface was silent
                return b""
            self.buf += chunk
            self.total += len(chunk)
        out, self.buf = self.buf[:n], self.buf[n:]
        return out


def capture(devices: list, seconds: float = 30.0, iface: str | None = None,
            creds: dict[str, Any] | None = None, client=None) -> dict[str, Any]:
    """Record for `seconds` and return {device_id: summary}. `devices` are inventory devices."""
    creds = creds or secrets.get_secret("fritz")
    if not creds:
        raise CaptureError("no FRITZ!Box login stored",
                           "the user logs in once: the FRITZ!Box form in the phone remote, or `rce login fritz`")
    import httpx
    base = f"http://{creds.get('address') or 'fritz.box'}"
    own = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(10, read=max(8.0, seconds / 2)))
    summaries = {d.id: pcap.Summary(d.ip, d.mac) for d in devices}
    try:
        try:
            sid = login(client, base, creds)
        except httpx.HTTPError as exc:
            raise CaptureError(f"cannot reach the FRITZ!Box at {base} ({type(exc).__name__})",
                               "is this computer in the home network?") from exc
        listed = interfaces(client, base, sid)
        chosen = iface or next((i["id"] for i in listed if i["id"].endswith("-lan")), DEFAULT_IFACE)
        frames = 0
        try:
            with client.stream("GET", f"{base}/cgi-bin/capture_notimeout",
                               params={"ifaceorminor": chosen, "snaplen": str(SNAPLEN), "capture": "Start",
                                       "sid": sid}) as resp:
                if resp.status_code != 200:
                    raise CaptureError(f"the FRITZ!Box refused the capture (HTTP {resp.status_code})",
                                       "the FRITZ!Box user needs the right 'FRITZ!Box Settings'; interfaces: "
                                       + (", ".join(i["id"] for i in listed) or "unknown"))
                stream = _Deadline(resp.iter_raw(), seconds)
                try:
                    for ts, linktype, frame in pcap.read_pcap(stream):
                        frames += 1
                        pkt = pcap.parse_frame(linktype, frame)
                        if pkt:
                            for summary in summaries.values():
                                summary.add(ts, pkt)
                except pcap.NotPcap as exc:
                    raise CaptureError(f"the FRITZ!Box did not answer with a capture ({exc})",
                                       f"interface '{chosen}' may not exist on this model; known: "
                                       + (", ".join(i["id"] for i in listed) or "none listed")) from exc
        finally:
            try:
                client.get(f"{base}/cgi-bin/capture_notimeout",
                           params={"iface": chosen, "minor": "1", "type": "2", "capture": "Stop", "sid": sid}, timeout=5)
            except Exception:
                pass
    finally:
        if own:
            client.close()
    return {"interface": chosen, "interfaces": listed, "frames": frames, "seconds": seconds,
            "devices": {dev_id: s.result() for dev_id, s in summaries.items()}}


def capture_and_store(devices: list, inv: Inventory, seconds: float = 30.0, iface: str | None = None) -> dict[str, Any]:
    try:
        res = capture(devices, seconds, iface)
    except CaptureError as exc:
        return {"ok": False, "message": str(exc), "hint": exc.hint}
    for dev in devices:
        summary = res["devices"].get(dev.id)
        if summary is None:
            continue
        traffic = dev.extra.setdefault("traffic", {})
        traffic["capture"] = summary
        traffic["captured_at"] = now_iso()
    inv.save()
    talked = sum(1 for s in res["devices"].values() if s["packets"])
    return {"ok": True, **res,
            "message": f"{res['frames']} packets in {int(seconds)} s on {res['interface']}; "
                       f"{talked} of {len(devices)} device(s) sent something"}
