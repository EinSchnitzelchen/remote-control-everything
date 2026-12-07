"""Recording through the FRITZ!Box (rce/fritzcap.py) against a stand-in box on 127.0.0.1: the login
handshake, the capture stream, the stop request, and every refusal."""
from __future__ import annotations

import pytest

from rce import fritzcap
from tests.sims._server import BaseSim
from tests.test_pcap_traffic import DEV_IP, DEV_MAC, client_hello, dns_query, out, pcap_file, tcp, udp

SID = "abcdef0123456789"
CHALLENGE = "2$1000$aabbccdd$100$11223344"
PASSWORD = "correct horse"


class FritzSim(BaseSim):
    def __init__(self, capture: bytes, capture_status: int = 200):
        super().__init__(port=0)
        self.capture, self.capture_status = capture, capture_status
        self.blocked = 0

    def handle(self, handler, method, path, query, body):
        xml = {"Content-Type": "text/xml"}
        if path == "/login_sid.lua":
            sid = "0000000000000000"
            if method == "POST":
                form = dict(p.split("=", 1) for p in body.decode().split("&") if "=" in p)
                from urllib.parse import unquote_plus
                if unquote_plus(form.get("response", "")) == fritzcap.challenge_response(CHALLENGE, PASSWORD):
                    sid = SID
            return 200, xml, (f"<SessionInfo><SID>{sid}</SID><Challenge>{CHALLENGE}</Challenge>"
                              f"<BlockTime>{self.blocked}</BlockTime></SessionInfo>").encode()
        if path == "/capture.lua":
            return 200, {}, b'<tr><th>Internet</th><td><button name="start" value="2-1">Start</button></td></tr>' \
                            b'<tr><th>lan</th><td><button name="start" value="1-lan">Start</button></td></tr>'
        if path == "/data.lua":
            return 200, {}, b"{}"
        if path == "/cgi-bin/capture_notimeout":
            if (query.get("sid") or [""])[0] != SID:
                return 403, {}, b""
            if (query.get("capture") or [""])[0] == "Start":
                return self.capture_status, {"Content-Type": "application/octet-stream"}, self.capture
            return 200, {}, b""
        return 404, {}, b""


FRAMES = [
    out(17, "192.168.1.1", udp(40000, 53, dns_query("api.vendor.example"))),
    out(6, "52.29.1.7", tcp(40001, 443, client_hello("api.vendor.example"))),
]


@pytest.fixture
def box():
    sim = FritzSim(pcap_file(FRAMES)).start()
    yield sim
    sim.stop()


def creds(sim, password=PASSWORD):
    return {"address": f"127.0.0.1:{sim.port}", "username": "rce", "password": password}


def test_login_answers_from_avms_documentation():
    # the two worked examples of AVM's "Session-ID" technical note
    assert fritzcap.challenge_response("1234567z", "äbc") == "1234567z-9e224a41eeefa284df7bb0f26c2913e2"
    assert fritzcap.challenge_response("2$10000$5A1711$2000$5A1722", "1example!") == \
        "5A1722$1798a1672bca7c6463d6b245f82b53703b0f50813401b03e4045a5861e689adb"


def test_capture_summarises_the_device_and_stops_the_recording(box, make_device):
    dev = make_device(id="plug", ip=DEV_IP, mac=DEV_MAC)
    other = make_device(id="silent", ip="192.168.1.99", mac="11:22:33:44:55:66")
    res = fritzcap.capture([dev, other], seconds=5, creds=creds(box))
    assert res["interface"] == "1-lan" and res["frames"] == 2
    assert {i["id"] for i in res["interfaces"]} == {"2-1", "1-lan"}
    plug = res["devices"]["plug"]
    assert plug["lookups"] == ["api.vendor.example"] and plug["remote"][0]["name"] == "api.vendor.example"
    assert res["devices"]["silent"]["packets"] == 0
    calls = [r for r in box.requests if r["path"] == "/cgi-bin/capture_notimeout"]
    assert [c["query"]["capture"] for c in calls] == ["Start", "Stop"]
    assert calls[0]["query"]["snaplen"] == str(fritzcap.SNAPLEN) and calls[1]["query"]["sid"] == SID
    assert not any(PASSWORD in str(r) for r in box.requests)            # only the challenge answer travels


def test_capture_and_store_keeps_the_summary_on_the_device(box, inventory, make_device, fake_keyring):
    fake_keyring["fritz"] = creds(box)
    dev = inventory.merge(make_device(id="plug", ip=DEV_IP, mac=DEV_MAC))
    res = fritzcap.capture_and_store([dev], inventory, seconds=5)
    assert res["ok"] and "1 of 1 device(s) sent something" in res["message"]
    kept = inventory.devices["plug"].extra["traffic"]
    assert kept["capture"]["lookups"] == ["api.vendor.example"] and kept["captured_at"]


def test_no_stored_login_and_wrong_password(box, inventory, make_device, fake_keyring):
    dev = make_device(id="plug", ip=DEV_IP)
    res = fritzcap.capture_and_store([dev], inventory, seconds=5)
    assert res["ok"] is False and "no FRITZ!Box login" in res["message"] and "phone remote" in res["hint"]
    with pytest.raises(fritzcap.CaptureError, match="rejected the stored login"):
        fritzcap.capture([dev], seconds=5, creds=creds(box, "wrong"))
    assert not any(r["path"] == "/cgi-bin/capture_notimeout" for r in box.requests)


def test_login_block_time_is_respected(box, make_device):
    box.blocked = 32
    with pytest.raises(fritzcap.CaptureError, match="blocks logins for another 32 s"):
        fritzcap.capture([make_device()], seconds=5, creds=creds(box))
    assert [r["method"] for r in box.requests if r["path"] == "/login_sid.lua"] == ["GET"]    # no attempt was made


def test_refused_and_non_capture_answers(make_device):
    with FritzSim(b"", capture_status=403) as sim:
        with pytest.raises(fritzcap.CaptureError, match="refused the capture"):
            fritzcap.capture([make_device()], seconds=5, creds=creds(sim))
    with FritzSim(b"<html>not a capture</html>" + bytes(30)) as sim:
        with pytest.raises(fritzcap.CaptureError, match="did not answer with a capture") as err:
            fritzcap.capture([make_device()], seconds=5, creds=creds(sim))
        assert "1-lan" in err.value.hint


def test_unreachable_box(make_device):
    with pytest.raises(fritzcap.CaptureError, match="cannot reach the FRITZ!Box"):
        fritzcap.capture([make_device()], seconds=5, creds={"address": "127.0.0.1:1", "password": "x"})
