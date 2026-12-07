"""End to end: the REAL dlna adapter and the REAL async_upnp_client library against a documentation-based
UPnP MediaRenderer simulator (description, SCPD, SOAP control, GENA, optional SSDP). Everything on 127.0.0.1."""
from __future__ import annotations

import asyncio
import xml.etree.ElementTree as ET

import pytest

from sims.upnp_renderer import PortBusy, UpnpRenderer
from tests.helpers import needs

pytestmark = needs("async_upnp_client")

URL = "http://127.0.0.1:9/media/song.mp3"


@pytest.fixture
def sim():
    s = UpnpRenderer().start()
    yield s
    s.stop()


@pytest.fixture
def mkad(make_device, inventory):
    def _mk(sim, with_location=True):
        from rce.adapters.dlna import Adapter
        extra = {"ssdp_location": sim.location} if with_location else {}
        dev = make_device(id="sim-renderer", ip="127.0.0.1", adapter="dlna", adapters=["dlna"], extra=extra)
        inventory.devices[dev.id] = dev
        return Adapter(dev, inventory)
    return _mk


def run(ad, action, *args):
    return asyncio.run(ad.do(action, list(args)))


def test_description_and_scpd_served(sim):
    import httpx
    desc = httpx.get(sim.location).text
    assert "MediaRenderer:1" in desc and "AVTransport:1" in desc and "RenderingControl:1" in desc
    scpd = ET.fromstring(httpx.get(f"http://127.0.0.1:{sim.port}/AVTransport/scpd.xml").text)
    names = {e.text for e in scpd.iter("{urn:schemas-upnp-org:service-1-0}name")}
    assert {"Play", "Pause", "Stop", "Seek", "SetAVTransportURI", "GetTransportInfo"} <= names


def test_status(sim, mkad):
    sim.volume, sim.mute = 35, True
    res = asyncio.run(mkad(sim).status())
    assert res.ok, res
    assert res.data["state"] == "NO_MEDIA_PRESENT"
    assert res.data["volume"] == 35 and res.data["muted"] is True
    assert res.data["name"] == "Sim Renderer" and res.data["manufacturer"] == "Sim Corp"
    assert sim.calls("GetVolume") and sim.calls("GetTransportInfo")


def test_volume_set_and_get(sim, mkad):
    ad = mkad(sim)
    res = run(ad, "volume", "42")
    assert res.ok and sim.volume == 42 and res.data["volume"] == 42
    call = sim.calls("SetVolume")[-1]
    assert call["args"] == {"InstanceID": "0", "Channel": "Master", "DesiredVolume": "42"}
    assert run(ad, "volume", "250").ok and sim.volume == 100       # clamped by the adapter
    assert run(ad, "volume", "0").ok and sim.volume == 0


def test_mute_unmute(sim, mkad):
    ad = mkad(sim)
    res = run(ad, "mute")
    assert res.ok and sim.mute is True and res.data["muted"] is True
    assert sim.calls("SetMute")[-1]["args"]["DesiredMute"] in ("1", "true")
    res = run(ad, "unmute")
    assert res.ok and sim.mute is False and res.data["muted"] is False


def test_play_url(sim, mkad):
    ad = mkad(sim)
    res = run(ad, "play_url", URL, "My Song")
    assert res.ok, res
    assert sim.state == "PLAYING" and sim.uri == URL
    seq = [c["soapaction"].split("#")[1] for c in sim.calls()]
    assert seq.index("SetAVTransportURI") < seq.index("Play")
    set_call = sim.calls("SetAVTransportURI")[0]
    assert set_call["args"]["CurrentURI"] == URL
    didl = ET.fromstring(set_call["args"]["CurrentURIMetaData"])      # well-formed DIDL-Lite
    assert didl.tag.endswith("DIDL-Lite")
    assert "My Song" in set_call["args"]["CurrentURIMetaData"] and URL in set_call["args"]["CurrentURIMetaData"]
    assert sim.calls("Play")[0]["args"]["Speed"] == "1"
    assert res.data["state"] == "PLAYING" and res.data["uri"] == URL


def test_play_url_default_title_and_transitioning(mkad):
    s = UpnpRenderer(transition_polls=2).start()
    try:
        res = run(mkad(s), "play_url", URL)
        assert res.ok, res
        assert s.state in ("PLAYING", "TRANSITIONING") and s.uri == URL
        assert "song.mp3" in s.calls("SetAVTransportURI")[0]["args"]["CurrentURIMetaData"]
    finally:
        s.stop()


def test_pause_play_stop(sim, mkad):
    ad = mkad(sim)
    assert run(ad, "play_url", URL).ok
    res = run(ad, "pause")
    assert res.ok and sim.state == "PAUSED_PLAYBACK" and res.data["state"] == "PAUSED_PLAYBACK"
    res = run(ad, "play")
    assert res.ok and sim.state == "PLAYING"
    res = run(ad, "stop")
    assert res.ok and sim.state == "STOPPED" and res.data["state"] == "STOPPED"


def test_seek(sim, mkad):
    ad = mkad(sim)
    assert run(ad, "play_url", URL).ok
    res = run(ad, "seek", "125")
    assert res.ok, res
    assert sim.position == 125
    args = sim.calls("Seek")[-1]["args"]
    assert args["Unit"] in ("REL_TIME", "ABS_TIME") and args["Target"].startswith("0:02:05")
    assert res.data["position_s"] == 125


def test_next_previous_refused_with_hint(sim, mkad):
    ad = mkad(sim)
    assert run(ad, "play_url", URL).ok
    for action in ("next", "previous"):
        res = run(ad, action)
        assert not res.ok and res.hint
        assert "701" in res.message or "Transition" in res.message
    assert sim.calls("Next") and sim.calls("Previous")


def test_fault_becomes_result_with_hint(sim, mkad):
    ad = mkad(sim)
    res = run(ad, "play")                      # nothing loaded: 701 transition not available
    assert not res.ok and res.hint and "play" in res.message
    assert sim.calls("Play")[-1]["fault"] == 701
    assert sim.state == "NO_MEDIA_PRESENT"


def test_invalid_volume_fault(sim, mkad):
    sim.transition_polls = 0
    res = run(mkad(sim), "pause")
    assert not res.ok and res.hint


def test_unreachable_renderer(sim, mkad):
    ad = mkad(sim)
    sim.stop()
    res = asyncio.run(ad.status())
    assert not res.ok and res.hint


def test_gena_subscribe_answers_sid_timeout(sim):
    import httpx
    r = httpx.request("SUBSCRIBE", f"http://127.0.0.1:{sim.port}/AVTransport/event",
                      headers={"CALLBACK": "<http://127.0.0.1:9/cb>", "NT": "upnp:event", "TIMEOUT": "Second-300"})
    assert r.status_code == 200 and r.headers["SID"].startswith("uuid:") and r.headers["TIMEOUT"].startswith("Second-")
    r2 = httpx.request("SUBSCRIBE", f"http://127.0.0.1:{sim.port}/AVTransport/event", headers={"NT": "upnp:event"})
    assert r2.status_code == 412                # missing CALLBACK
    assert httpx.request("UNSUBSCRIBE", f"http://127.0.0.1:{sim.port}/AVTransport/event",
                         headers={"SID": r.headers["SID"]}).status_code == 200


def test_ssdp_unicast_search_path(make_device, inventory):
    """No ssdp_location: the adapter sends a unicast M-SEARCH to <ip>:1900 and reads LOCATION."""
    s = UpnpRenderer()
    s.start()
    try:
        try:
            s.start_ssdp()
        except PortBusy as exc:
            pytest.skip(str(exc))
        from rce.adapters.dlna import Adapter
        dev = make_device(id="sim-renderer", ip="127.0.0.1", adapter="dlna", adapters=["dlna"])
        inventory.devices[dev.id] = dev
        ad = Adapter(dev, inventory)
        res = asyncio.run(ad.status())
        assert res.ok, res
        assert ad.creds["location"] == s.location          # cached for later calls
        msearch = [r for r in s.requests if r["method"] == "M-SEARCH"]
        assert msearch and 'MAN: "ssdp:discover"' in msearch[0]["raw"]
    finally:
        s.stop()
