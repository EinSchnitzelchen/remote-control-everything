"""Simulator of a UPnP/DLNA MediaRenderer (AVTransport:1, RenderingControl:1) on 127.0.0.1.

Written from public documentation, NOT from the adapter under test:
 * UPnP Device Architecture 1.1 (https://openconnectivity.org/upnp-specs/UPnP-arch-DeviceArchitecture-v1.1.pdf):
   device description XML, SCPD XML, SOAP control (POST with SOAPACTION "urn:...:service:X:1#Action",
   500 + s:Fault/UPnPError on failure), GENA SUBSCRIBE/UNSUBSCRIBE (CALLBACK/NT -> SID/TIMEOUT, 412 on bad
   preconditions), SSDP M-SEARCH unicast reply (HTTP/1.1 200 OK with CACHE-CONTROL, EXT, LOCATION, SERVER, ST, USN).
 * AVTransport:1 (http://upnp.org/specs/av/UPnP-av-AVTransport-v1-Service.pdf): actions SetAVTransportURI,
   GetMediaInfo, GetTransportInfo, GetPositionInfo, GetCurrentTransportActions, Play, Pause, Stop, Seek, Next,
   Previous; states NO_MEDIA_PRESENT, STOPPED, PLAYING, PAUSED_PLAYBACK, TRANSITIONING; errors 701 transition not
   available, 710 seek mode not supported, 711 illegal seek target, 718 invalid InstanceID; 402 invalid args.
 * RenderingControl:1 (http://upnp.org/specs/av/UPnP-av-RenderingControl-v1-Service.pdf): GetVolume/SetVolume
   (ui2, 0..100), GetMute/SetMute (boolean), Channel allowed value "Master", 718 invalid InstanceID.
Only the DLNA-relevant subset is implemented.
"""
from __future__ import annotations

import re
import socket
import threading
import time
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

AVT = "urn:schemas-upnp-org:service:AVTransport:1"
RC = "urn:schemas-upnp-org:service:RenderingControl:1"
DEVTYPE = "urn:schemas-upnp-org:device:MediaRenderer:1"
SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"


class PortBusy(Exception):
    """UDP 1900 (SSDP) cannot be bound; tests turn this into pytest.skip."""


class SoapFault(Exception):
    def __init__(self, code, desc):
        self.code, self.desc = code, desc


def _fmt(sec: int) -> str:
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


_TIME_RE = re.compile(r"^[+-]?(\d+):(\d\d):(\d\d)(\.\d+)?$")


def _parse_time(s: str):
    """AVTransport time format H+:MM:SS[.F+] (two-digit minutes and seconds, per the spec) -> seconds, or None."""
    m = _TIME_RE.match(s)
    if not m or int(m.group(2)) > 59 or int(m.group(3)) > 59:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))


_AVT_ACTIONS = {
    "SetAVTransportURI": (["InstanceID", "CurrentURI", "CurrentURIMetaData"], []),
    "GetMediaInfo": (["InstanceID"], ["NrTracks", "MediaDuration", "CurrentURI", "CurrentURIMetaData", "NextURI",
                                      "NextURIMetaData", "PlayMedium", "RecordMedium", "WriteStatus"]),
    "GetTransportInfo": (["InstanceID"], ["CurrentTransportState", "CurrentTransportStatus", "CurrentSpeed"]),
    "GetPositionInfo": (["InstanceID"], ["Track", "TrackDuration", "TrackMetaData", "TrackURI", "RelTime",
                                         "AbsTime", "RelCount", "AbsCount"]),
    "GetCurrentTransportActions": (["InstanceID"], ["Actions"]),
    "Play": (["InstanceID", "Speed"], []),
    "Pause": (["InstanceID"], []),
    "Stop": (["InstanceID"], []),
    "Seek": (["InstanceID", "Unit", "Target"], []),
    "Next": (["InstanceID"], []),
    "Previous": (["InstanceID"], []),
}
_AVT_VARS = {"TransportState": "string", "TransportStatus": "string", "PlaybackStorageMedium": "string",
             "RecordStorageMedium": "string", "PossiblePlaybackStorageMedia": "string",
             "CurrentPlayMode": "string", "TransportPlaySpeed": "string", "RecordMediumWriteStatus": "string",
             "NumberOfTracks": "ui4", "CurrentTrack": "ui4", "CurrentTrackDuration": "string",
             "CurrentMediaDuration": "string", "CurrentTrackMetaData": "string", "CurrentTrackURI": "string",
             "AVTransportURI": "string", "AVTransportURIMetaData": "string", "NextAVTransportURI": "string",
             "NextAVTransportURIMetaData": "string", "RelativeTimePosition": "string",
             "AbsoluteTimePosition": "string", "RelativeCounterPosition": "i4", "AbsoluteCounterPosition": "ui4",
             "CurrentTransportActions": "string", "LastChange": "string",
             "A_ARG_TYPE_SeekMode": "string", "A_ARG_TYPE_SeekTarget": "string", "A_ARG_TYPE_InstanceID": "ui4"}
_AVT_ARG_VAR = {"InstanceID": "A_ARG_TYPE_InstanceID", "CurrentURI": "AVTransportURI",
                "CurrentURIMetaData": "AVTransportURIMetaData", "NrTracks": "NumberOfTracks",
                "MediaDuration": "CurrentMediaDuration", "NextURI": "NextAVTransportURI",
                "NextURIMetaData": "NextAVTransportURIMetaData", "PlayMedium": "PlaybackStorageMedium",
                "RecordMedium": "RecordStorageMedium", "WriteStatus": "RecordMediumWriteStatus",
                "CurrentTransportState": "TransportState", "CurrentTransportStatus": "TransportStatus",
                "CurrentSpeed": "TransportPlaySpeed", "Track": "CurrentTrack", "TrackDuration": "CurrentTrackDuration",
                "TrackMetaData": "CurrentTrackMetaData", "TrackURI": "CurrentTrackURI",
                "RelTime": "RelativeTimePosition", "AbsTime": "AbsoluteTimePosition",
                "RelCount": "RelativeCounterPosition", "AbsCount": "AbsoluteCounterPosition",
                "Actions": "CurrentTransportActions", "Speed": "TransportPlaySpeed", "Unit": "A_ARG_TYPE_SeekMode",
                "Target": "A_ARG_TYPE_SeekTarget"}

_RC_ACTIONS = {
    "GetVolume": (["InstanceID", "Channel"], ["CurrentVolume"]),
    "SetVolume": (["InstanceID", "Channel", "DesiredVolume"], []),
    "GetMute": (["InstanceID", "Channel"], ["CurrentMute"]),
    "SetMute": (["InstanceID", "Channel", "DesiredMute"], []),
}
_RC_VARS = {"LastChange": "string", "Mute": "boolean", "Volume": "ui2", "A_ARG_TYPE_Channel": "string",
            "A_ARG_TYPE_InstanceID": "ui4"}
_RC_ARG_VAR = {"InstanceID": "A_ARG_TYPE_InstanceID", "Channel": "A_ARG_TYPE_Channel", "CurrentVolume": "Volume",
               "DesiredVolume": "Volume", "CurrentMute": "Mute", "DesiredMute": "Mute"}


def _scpd(actions, variables, argvar) -> str:
    out = ['<?xml version="1.0"?>\n<scpd xmlns="urn:schemas-upnp-org:service-1-0"><specVersion><major>1</major>'
           '<minor>0</minor></specVersion><actionList>']
    for name, (ins, outs) in actions.items():
        out.append(f"<action><name>{name}</name><argumentList>")
        for a in ins:
            out.append(f"<argument><name>{a}</name><direction>in</direction>"
                       f"<relatedStateVariable>{argvar[a]}</relatedStateVariable></argument>")
        for a in outs:
            out.append(f"<argument><name>{a}</name><direction>out</direction>"
                       f"<relatedStateVariable>{argvar[a]}</relatedStateVariable></argument>")
        out.append("</argumentList></action>")
    out.append("</actionList><serviceStateTable>")
    for v, t in variables.items():
        ev = "yes" if v == "LastChange" else "no"
        out.append(f'<stateVariable sendEvents="{ev}"><name>{v}</name><dataType>{t}</dataType>')
        if v == "Volume":
            out.append("<allowedValueRange><minimum>0</minimum><maximum>100</maximum><step>1</step>"
                       "</allowedValueRange>")
        if v == "A_ARG_TYPE_Channel":
            out.append("<allowedValueList><allowedValue>Master</allowedValue></allowedValueList>")
        if v == "A_ARG_TYPE_SeekMode":
            out.append("<allowedValueList><allowedValue>REL_TIME</allowedValue><allowedValue>ABS_TIME"
                       "</allowedValue><allowedValue>TRACK_NR</allowedValue></allowedValueList>")
        if v == "TransportState":
            out.append("<allowedValueList>" + "".join(f"<allowedValue>{s}</allowedValue>" for s in (
                "STOPPED", "PLAYING", "PAUSED_PLAYBACK", "TRANSITIONING", "NO_MEDIA_PRESENT")) + "</allowedValueList>")
        out.append("</stateVariable>")
    out.append("</serviceStateTable></scpd>")
    return "".join(out)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, status, body=b"", ctype="text/xml; charset=\"utf-8\"", extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Server", "Sim/1.0 UPnP/1.0 MediaRenderer/1.0")
        self.send_header("Date", formatdate(usegmt=True))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    @property
    def sim(self) -> "UpnpRenderer":
        return self.server.sim  # type: ignore[attr-defined]

    def do_GET(self):
        sim = self.sim
        sim.requests.append({"method": "GET", "path": self.path})
        routes = {"/desc.xml": sim.description_xml(), "/AVTransport/scpd.xml": _scpd(_AVT_ACTIONS, _AVT_VARS, _AVT_ARG_VAR),
                  "/RenderingControl/scpd.xml": _scpd(_RC_ACTIONS, _RC_VARS, _RC_ARG_VAR)}
        if self.path in routes:
            self._send(200, routes[self.path].encode())
        else:
            self._send(404)

    def do_POST(self):
        sim = self.sim
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        action_hdr = (self.headers.get("SOAPACTION") or "").strip().strip('"')
        rec = {"method": "POST", "path": self.path, "soapaction": action_hdr, "body": body.decode("utf-8", "replace"),
               "args": None, "fault": None}
        sim.requests.append(rec)
        svc = {"/AVTransport/control": AVT, "/RenderingControl/control": RC}.get(self.path)
        if svc is None:
            return self._send(404)
        try:
            stype, _, action = action_hdr.partition("#")
            if stype != svc or not action:
                raise SoapFault(401, "Invalid Action")  # UDA: 401 Invalid Action
            try:
                root = ET.fromstring(body)
            except ET.ParseError:
                return self._send(400)
            elem = root.find(f"{{{SOAP_NS}}}Body/{{{svc}}}{action}")
            if elem is None:
                raise SoapFault(401, "Invalid Action")
            args = {c.tag.split("}")[-1]: (c.text or "") for c in elem}
            rec["args"] = args
            with sim.lock:
                out = sim.invoke(svc, action, args)
            payload = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in out.items())
            resp = (f'<?xml version="1.0"?><s:Envelope xmlns:s="{SOAP_NS}" s:encodingStyle='
                    f'"http://schemas.xmlsoap.org/soap/encoding/"><s:Body><u:{action}Response xmlns:u="{svc}">'
                    f"{payload}</u:{action}Response></s:Body></s:Envelope>")
            self._send(200, resp.encode(), extra={"EXT": ""})
        except SoapFault as f:
            rec["fault"] = f.code
            fault = (f'<?xml version="1.0"?><s:Envelope xmlns:s="{SOAP_NS}" s:encodingStyle='
                     f'"http://schemas.xmlsoap.org/soap/encoding/"><s:Body><s:Fault><faultcode>s:Client</faultcode>'
                     f"<faultstring>UPnPError</faultstring><detail><UPnPError xmlns=\"urn:schemas-upnp-org:control-1-0\">"
                     f"<errorCode>{f.code}</errorCode><errorDescription>{escape(f.desc)}</errorDescription>"
                     f"</UPnPError></detail></s:Fault></s:Body></s:Envelope>")
            self._send(500, fault.encode(), extra={"EXT": ""})

    def do_SUBSCRIBE(self):
        sim = self.sim
        sim.requests.append({"method": "SUBSCRIBE", "path": self.path, "headers": dict(self.headers)})
        if self.path not in ("/AVTransport/event", "/RenderingControl/event"):
            return self._send(404)
        sid, cb, nt = self.headers.get("SID"), self.headers.get("CALLBACK"), self.headers.get("NT")
        if sid:  # renewal: must not carry CALLBACK/NT
            if cb or nt:
                return self._send(400)
            if sid not in sim.subscriptions:
                return self._send(412)
        else:
            if not cb or nt != "upnp:event" or not cb.strip().startswith("<"):
                return self._send(412)  # UDA: missing/invalid CALLBACK or NT -> 412 Precondition Failed
            sid = "uuid:" + str(uuid.uuid4())
            sim.subscriptions[sid] = (self.path, cb.strip().strip("<>").split("><")[0])
        self._send(200, b"", extra={"SID": sid, "TIMEOUT": "Second-1800"})
        if not self.headers.get("SID"):
            sim.send_initial_event(sid)

    def do_UNSUBSCRIBE(self):
        sim = self.sim
        sim.requests.append({"method": "UNSUBSCRIBE", "path": self.path, "headers": dict(self.headers)})
        sid = self.headers.get("SID")
        if sid in sim.subscriptions:
            del sim.subscriptions[sid]
            return self._send(200)
        self._send(412)


class UpnpRenderer:
    def __init__(self, name: str = "Sim Renderer", transition_polls: int = 0, host: str = "127.0.0.1",
                 ssdp_port: int = 1900):
        self.name = name
        self.udn = "uuid:" + str(uuid.uuid4())
        self.host = host
        self.ssdp_port = ssdp_port
        self.transition_polls = transition_polls  # GetTransportInfo calls answered TRANSITIONING after Play
        self.requests: list[dict] = []
        self.lock = threading.RLock()
        self.subscriptions: dict[str, tuple[str, str]] = {}
        # state
        self.state = "NO_MEDIA_PRESENT"
        self.uri = ""
        self.metadata = ""
        self.volume = 20
        self.mute = False
        self.position = 0
        self.duration = 3600
        self.track = 0
        self.nr_tracks = 0
        self.tracks_total = 3  # playlist length once media is set (lets Next/Previous work)
        self._pending = 0
        self._httpd: ThreadingHTTPServer | None = None
        self._ssdp_sock: socket.socket | None = None
        self._ssdp_thread: threading.Thread | None = None
        self._event_seq = 0

    # -- lifecycle --
    def start(self, ssdp: bool = False):
        self._httpd = ThreadingHTTPServer((self.host, 0), _Handler)
        self._httpd.daemon_threads = True
        self._httpd.sim = self  # type: ignore[attr-defined]
        self.port = self._httpd.server_address[1]
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        if ssdp:
            self.start_ssdp()
        return self

    def start_ssdp(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind((self.host, self.ssdp_port))
        except OSError as exc:
            sock.close()
            raise PortBusy(f"UDP {self.host}:{self.ssdp_port} busy: {exc}") from exc
        sock.settimeout(0.2)
        self._ssdp_sock = sock
        self._ssdp_thread = threading.Thread(target=self._ssdp_loop, daemon=True)
        self._ssdp_thread.start()

    def stop(self):
        if self._ssdp_sock:
            sock, self._ssdp_sock = self._ssdp_sock, None
            if self._ssdp_thread:
                self._ssdp_thread.join(1)
            sock.close()
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    @property
    def location(self) -> str:
        return f"http://{self.host}:{self.port}/desc.xml"

    def calls(self, action: str | None = None):
        """Recorded SOAP calls (optionally filtered by action name)."""
        out = [r for r in self.requests if r["method"] == "POST"]
        if action:
            out = [r for r in out if r["soapaction"].endswith("#" + action)]
        return out

    # -- SSDP (UDA 1.1 section 1.3.3: unicast M-SEARCH response) --
    def _search_targets(self):
        return ["upnp:rootdevice", self.udn, DEVTYPE, AVT, RC]

    def _ssdp_loop(self):
        while self._ssdp_sock:
            try:
                data, addr = self._ssdp_sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                return
            self.requests.append({"method": "M-SEARCH", "raw": data.decode("utf-8", "replace"), "addr": addr})
            lines = data.decode("utf-8", "replace").split("\r\n")
            if not lines or not lines[0].upper().startswith("M-SEARCH"):
                continue
            h = {}
            for ln in lines[1:]:
                if ":" in ln:
                    k, _, v = ln.partition(":")
                    h[k.strip().upper()] = v.strip()
            if h.get("MAN", "").strip('"') != "ssdp:discover":
                continue
            st = h.get("ST", "")
            sts = self._search_targets() if st == "ssdp:all" else [t for t in self._search_targets() if t == st]
            for t in sts:
                usn = self.udn if t == self.udn else f"{self.udn}::{t}"
                msg = ("HTTP/1.1 200 OK\r\nCACHE-CONTROL: max-age=1800\r\n" f"DATE: {formatdate(usegmt=True)}\r\n"
                       f"EXT:\r\nLOCATION: {self.location}\r\nSERVER: Sim/1.0 UPnP/1.0 MediaRenderer/1.0\r\n"
                       f"ST: {t}\r\nUSN: {usn}\r\n\r\n")
                try:
                    self._ssdp_sock.sendto(msg.encode(), addr)  # type: ignore[union-attr]
                except OSError:
                    pass

    # -- description --
    def description_xml(self) -> str:
        def svc(t, short):
            return (f"<service><serviceType>{t}</serviceType><serviceId>urn:upnp-org:serviceId:{short}</serviceId>"
                    f"<SCPDURL>/{short}/scpd.xml</SCPDURL><controlURL>/{short}/control</controlURL>"
                    f"<eventSubURL>/{short}/event</eventSubURL></service>")
        return ('<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0"><specVersion><major>1</major>'
                f"<minor>0</minor></specVersion><device><deviceType>{DEVTYPE}</deviceType>"
                f"<friendlyName>{escape(self.name)}</friendlyName><manufacturer>Sim Corp</manufacturer>"
                f"<modelName>SimRender 1</modelName><UDN>{self.udn}</UDN><serviceList>"
                f"{svc(AVT, 'AVTransport')}{svc(RC, 'RenderingControl')}</serviceList></device></root>")

    # -- semantics --
    def _check_instance(self, a, svc):
        if "InstanceID" not in a:
            raise SoapFault(402, "Invalid Args")
        try:
            iid = int(a["InstanceID"])
        except ValueError:
            raise SoapFault(402, "Invalid Args")
        if iid != 0:
            raise SoapFault(718, "Invalid InstanceID")

    def _require(self, a, names):
        for n in names:
            if n not in a:
                raise SoapFault(402, "Invalid Args")

    def invoke(self, svc, action, a):
        table = _AVT_ACTIONS if svc == AVT else _RC_ACTIONS
        if action not in table:
            raise SoapFault(401, "Invalid Action")
        self._require(a, table[action][0])
        self._check_instance(a, svc)
        out = (self._avt if svc == AVT else self._rc)(action, a)
        self._emit(svc)
        return out

    def _rc(self, action, a):
        if a["Channel"] != "Master":
            raise SoapFault(402, "Invalid Args")
        if action == "GetVolume":
            return {"CurrentVolume": self.volume}
        if action == "GetMute":
            return {"CurrentMute": int(self.mute)}
        if action == "SetVolume":
            try:
                v = int(a["DesiredVolume"])
            except ValueError:
                raise SoapFault(402, "Invalid Args")
            if not 0 <= v <= 100:
                raise SoapFault(601, "Argument Value Out Of Range")
            self.volume = v
            return {}
        if action == "SetMute":
            val = a["DesiredMute"].strip().lower()  # UDA boolean: 0/false/no, 1/true/yes
            if val not in ("0", "1", "true", "false", "yes", "no"):
                raise SoapFault(402, "Invalid Args")
            self.mute = val in ("1", "true", "yes")
            return {}
        raise SoapFault(401, "Invalid Action")

    def _actions(self):
        return {"NO_MEDIA_PRESENT": [], "STOPPED": ["Play", "Seek", "Next", "Previous"],
                "PLAYING": ["Pause", "Stop", "Seek", "Next", "Previous"],
                "PAUSED_PLAYBACK": ["Play", "Stop", "Seek", "Next", "Previous"],
                "TRANSITIONING": ["Stop"]}[self.state]

    def _avt(self, action, a):
        if action == "SetAVTransportURI":
            md = a["CurrentURIMetaData"]
            if md:
                try:
                    ET.fromstring(md)  # metadata, when present, must be well-formed DIDL-Lite
                except ET.ParseError:
                    raise SoapFault(402, "Invalid Args")
            self.uri, self.metadata = a["CurrentURI"], md
            self.position, self.track = 0, (1 if self.uri else 0)
            self.nr_tracks = 1 if self.uri else 0
            self.state = "STOPPED" if self.uri else "NO_MEDIA_PRESENT"
            return {}
        if action == "GetTransportInfo":
            if self.state == "TRANSITIONING":
                if self._pending > 0:
                    self._pending -= 1
                    shown = "TRANSITIONING"
                    if self._pending == 0:
                        self.state = "PLAYING"
                    return {"CurrentTransportState": shown, "CurrentTransportStatus": "OK", "CurrentSpeed": "1"}
                self.state = "PLAYING"
            return {"CurrentTransportState": self.state, "CurrentTransportStatus": "OK", "CurrentSpeed": "1"}
        if action == "GetMediaInfo":
            return {"NrTracks": self.nr_tracks, "MediaDuration": _fmt(self.duration) if self.uri else "0:00:00",
                    "CurrentURI": self.uri, "CurrentURIMetaData": self.metadata, "NextURI": "",
                    "NextURIMetaData": "", "PlayMedium": "NETWORK" if self.uri else "NONE",
                    "RecordMedium": "NOT_IMPLEMENTED", "WriteStatus": "NOT_IMPLEMENTED"}
        if action == "GetPositionInfo":
            return {"Track": self.track, "TrackDuration": _fmt(self.duration) if self.uri else "0:00:00",
                    "TrackMetaData": self.metadata, "TrackURI": self.uri, "RelTime": _fmt(self.position),
                    "AbsTime": _fmt(self.position), "RelCount": 2147483647, "AbsCount": 2147483647}
        if action == "GetCurrentTransportActions":
            return {"Actions": ",".join(self._actions())}
        if action == "Play":
            if a["Speed"] != "1":
                raise SoapFault(717, "Play speed not supported")
            if self.state not in ("STOPPED", "PAUSED_PLAYBACK", "PLAYING"):
                raise SoapFault(701, "Transition not available")
            if self.transition_polls and self.state == "STOPPED":
                self.state, self._pending = "TRANSITIONING", self.transition_polls
            else:
                self.state = "PLAYING"
            return {}
        if action == "Pause":
            if self.state != "PLAYING":
                raise SoapFault(701, "Transition not available")
            self.state = "PAUSED_PLAYBACK"
            return {}
        if action == "Stop":
            if self.state == "NO_MEDIA_PRESENT":
                raise SoapFault(701, "Transition not available")
            self.state, self.position = "STOPPED", 0
            return {}
        if action == "Seek":
            if self.state not in ("STOPPED", "PLAYING", "PAUSED_PLAYBACK"):
                raise SoapFault(701, "Transition not available")
            unit, target = a["Unit"], a["Target"]
            if unit in ("REL_TIME", "ABS_TIME"):
                t = _parse_time(target)
                if t is None or t > self.duration:
                    raise SoapFault(711, "Illegal seek target")
                self.position = t
            elif unit == "TRACK_NR":
                if not target.isdigit() or int(target) != 1:
                    raise SoapFault(711, "Illegal seek target")
                self.position = 0
            else:
                raise SoapFault(710, "Seek mode not supported")
            return {}
        if action in ("Next", "Previous"):
            if self.state not in ("STOPPED", "PLAYING", "PAUSED_PLAYBACK"):
                raise SoapFault(701, "Transition not available")
            raise SoapFault(701, "Transition not available")  # a single-track queue has no next/previous
        raise SoapFault(401, "Invalid Action")

    # -- GENA eventing (UDA 1.1 section 4): initial NOTIFY with SEQ 0, then on change --
    def _lastchange(self, svc):
        if svc == AVT:
            body = (f'<Event xmlns="urn:schemas-upnp-org:metadata-1-0/AVT/"><InstanceID val="0">'
                    f'<TransportState val="{self.state}"/></InstanceID></Event>')
        else:
            body = (f'<Event xmlns="urn:schemas-upnp-org:metadata-1-0/RCS/"><InstanceID val="0">'
                    f'<Volume channel="Master" val="{self.volume}"/><Mute channel="Master" val="{int(self.mute)}"/>'
                    f"</InstanceID></Event>")
        return body

    def _notify(self, sid, path, cb, seq):
        svc = AVT if "AVTransport" in path else RC
        xml = ('<?xml version="1.0"?><e:propertyset xmlns:e="urn:schemas-upnp-org:event-1-0"><e:property>'
               f"<LastChange>{escape(self._lastchange(svc))}</LastChange></e:property></e:propertyset>")
        req = urllib.request.Request(cb, data=xml.encode(), method="NOTIFY", headers={
            "NT": "upnp:event", "NTS": "upnp:propchange", "SID": sid, "SEQ": str(seq),
            "Content-Type": 'text/xml; charset="utf-8"'})
        try:
            urllib.request.urlopen(req, timeout=1).read()
        except Exception:  # noqa: BLE001  unreachable callback is the subscriber's problem
            pass

    def send_initial_event(self, sid):
        path, cb = self.subscriptions[sid]
        threading.Thread(target=self._notify, args=(sid, path, cb, 0), daemon=True).start()

    def _emit(self, svc):
        path = "/AVTransport/event" if svc == AVT else "/RenderingControl/event"
        self._event_seq += 1
        for sid, (p, cb) in list(self.subscriptions.items()):
            if p == path:
                threading.Thread(target=self._notify, args=(sid, p, cb, self._event_seq), daemon=True).start()
