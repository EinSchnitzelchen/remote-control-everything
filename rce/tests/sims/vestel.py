"""Simulator of a Vestel-based Smart TV (Telefunken, Toshiba EU, JVC, Hitachi ...): SmartCenter remote
protocol, DIAL app launcher, device description and the event WebSocket.

Grade: REPLAY. The behaviour below is what a real Telefunken (Vestel MB211, firmware 3.33.21.0)
answered when rce talked to it on 2026-11-26..29, plus firmware variants documented by other
projects (mutlutekir/ha-vestel-toshiba-tv, T3m3z/pyvesteltv, regepower/vestel-smartcenter):

  POST :56789/apps/SmartCenter  <?xml version='1.0' ?><remote><key code='1053'/></remote>  -> 201 Created
  POST :56789/apps/SmartCenter  <command>tvstate</command>   -> 201, answer on the WebSocket:
                                                               <tv_state value='PLAYER_PORTAL'/>\\n
  POST :56789/apps/SmartCenter  <command>volume</command>    -> 201, WebSocket: <volume level='9'/>
  GET  :56789/apps/Netflix      -> 200 <service ...><state>running|stopped</state></service>
  POST :56789/apps/YouTube      -> 201 (launch); some firmwares answer 403 for YouTube
  GET  :56790/dd.xml            -> description with modelName Vestel_MB211 and software_version
  ws   :7681                    -> 101 Switching Protocols, then server-pushed text frames
  power key 1012                -> the MB211 leaves the network within seconds (deep standby);
                                   other firmwares stay reachable ("light standby") and report STANDBY

Variants (constructor):
  key_variant = "quoted"    accepts the quoted form on /apps/SmartCenter (MB211, MB180)
                "unquoted"  rejects quoted codes with 400, accepts <remote><key code=1012 /></remote>
                "legacy"    only /apps/vr/remote exists (MB90/MB100 firmware)
  standby     = "light" | "deep"
  youtube_dial = 201 | 403
"""
from __future__ import annotations

import base64
import hashlib
import re
import socket
import socketserver
import threading
import time

KEY_QUOTED = re.compile(r"<remote>\s*<key\s+code='(\d+)'\s*/>\s*</remote>")
KEY_UNQUOTED = re.compile(r"<remote>\s*<key\s+code=(\d+)\s*/>\s*</remote>")
COMMAND = re.compile(r"<command>(\w+)</command>")
POWER, VOL_UP, VOL_DOWN, MUTE = 1012, 1016, 1017, 1013
APP_KEYS = {1062: "YouTube", 1064: "Netflix"}


class PortBusy(RuntimeError):
    pass


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = False
    daemon_threads = True


def _bind(port: int, handler, sim) -> _Server:
    deadline = time.monotonic() + 5
    while True:
        try:
            srv = _Server(("127.0.0.1", port), handler)
            srv.sim = sim
            return srv
        except OSError as exc:
            if time.monotonic() > deadline:
                raise PortBusy(f"TCP port {port} is in use") from exc
            time.sleep(0.25)


def _read_http(sock: socket.socket) -> tuple[str, str, dict[str, str], str]:
    sock.settimeout(3)
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode(errors="replace").split("\r\n")
    method, path = (lines[0].split(" ") + ["", ""])[:2]
    headers = {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:])}
    length = int(headers.get("content-length") or 0)
    while len(body) < length:
        chunk = sock.recv(4096)
        if not chunk:
            break
        body += chunk
    return method, path, headers, body.decode(errors="replace")


def _reply(sock: socket.socket, status: str, body: str = "", headers: dict[str, str] | None = None,
           ctype: str = "text/plain") -> None:
    payload = body.encode()
    head = [f"HTTP/1.1 {status}", f"Content-Type: {ctype}", f"Content-Length: {len(payload)}", "Connection: close"]
    head += [f"{k}: {v}" for k, v in (headers or {}).items()]
    try:
        sock.sendall(("\r\n".join(head) + "\r\n\r\n").encode() + payload)
    except OSError:
        pass


class _Remote(socketserver.BaseRequestHandler):
    """Port 56789: SmartCenter keys/commands and the DIAL REST service."""

    def handle(self):
        # A real TV answers first and acts a moment later; the simulator does the same. `busy` lets a
        # test wait until that moment has passed (VestelTv.wait_idle) instead of racing it.
        sim: VestelTv = self.server.sim
        with sim.lock:
            sim.busy += 1
        try:
            self._handle(sim)
        finally:
            with sim.lock:
                sim.busy -= 1

    def _handle(self, sim: "VestelTv"):
        try:
            method, path, headers, body = _read_http(self.request)
        except OSError:
            return
        sim.requests.append((method, path, headers.get("content-type", ""), body))
        if path in ("/apps/SmartCenter", "/apps/vr/remote"):
            legacy = path == "/apps/vr/remote"
            if (sim.key_variant == "legacy") != legacy:
                return _reply(self.request, "404 Not Found", "Error 404: Not Found\nNot Found")
            if method == "GET":
                return _reply(self.request, "200 OK", sim.app_xml("SmartCenter", "running"), ctype="text/xml")
            if method == "POST":
                cmd = COMMAND.search(body)
                if cmd:
                    sim.answer_command(cmd.group(1))
                    return _reply(self.request, "201 Created", headers={"Location": f"http://127.0.0.1:56789{path}/run"})
                quoted, unquoted = KEY_QUOTED.search(body), KEY_UNQUOTED.search(body)
                if sim.key_variant == "unquoted" and quoted:
                    return _reply(self.request, "400 Bad Request", "Bad Request")
                m = quoted or unquoted
                if not m:
                    return _reply(self.request, "400 Bad Request", "Bad Request")
                _reply(self.request, "201 Created", headers={"Location": f"http://127.0.0.1:56789{path}/run"})
                sim.press(int(m.group(1)))
                return
        m = re.fullmatch(r"/apps/([\w.]+)", path)
        if m:
            app = m.group(1)
            if app not in sim.apps:
                return _reply(self.request, "404 Not Found", "Error 404: Not Found\nNot Found")
            if method == "GET":
                return _reply(self.request, "200 OK", sim.app_xml(app, sim.apps[app]), ctype="text/xml")
            if method == "POST":
                if app == "YouTube" and sim.youtube_dial == 403:
                    return _reply(self.request, "403 Forbidden", "Forbidden")
                sim.launch(app)
                return _reply(self.request, "201 Created", headers={"Location": f"http://127.0.0.1:56789/apps/{app}/run"})
        _reply(self.request, "404 Not Found", "Error 404: Not Found\nNot Found")


class _Description(socketserver.BaseRequestHandler):
    """Port 56790: only /dd.xml exists; everything else is 404 (as on the real TV)."""

    def handle(self):
        sim: VestelTv = self.server.sim
        try:
            method, path, _, _ = _read_http(self.request)
        except OSError:
            return
        if method == "GET" and path == "/dd.xml":
            return _reply(self.request, "200 OK", sim.dd_xml(), {"Application-URL": "http://127.0.0.1:56789/apps/"},
                          ctype="text/xml")
        _reply(self.request, "404 Not Found", "Error 404: Not Found\nNot Found")


class _Events(socketserver.BaseRequestHandler):
    """Port 7681: WebSocket; the TV only ever sends."""

    def handle(self):
        sim: VestelTv = self.server.sim
        try:
            _, _, headers, _ = _read_http(self.request)
        except OSError:
            return
        key = headers.get("sec-websocket-key", "")
        accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        self.request.sendall((f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                              f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
        with sim.lock:
            sim.ws_clients.append(self.request)
        try:
            self.request.settimeout(0.2)
            while not sim.stopping:
                try:
                    if self.request.recv(1024) == b"":
                        break
                except socket.timeout:
                    continue
                except OSError:
                    break
        finally:
            with sim.lock:
                if self.request in sim.ws_clients:
                    sim.ws_clients.remove(self.request)


class VestelTv:
    def __init__(self, key_variant: str = "quoted", standby: str = "light", youtube_dial: int = 201,
                 model: str = "Vestel_MB211", software: str = "3.33.21.0", volume: int = 9):
        self.key_variant, self.standby_mode, self.youtube_dial = key_variant, standby, youtube_dial
        self.model, self.software, self.volume, self.muted = model, software, volume, False
        self.power = "on"
        self.tv_state = "PLAYER_PORTAL"
        self.apps = {"Netflix": "stopped", "YouTube": "stopped", "AmazonInstantVideo": "stopped", "SmartCenter": "running"}
        self.keys: list[int] = []
        self.requests: list[tuple[str, str, str, str]] = []
        self.ws_clients: list[socket.socket] = []
        self.lock = threading.Lock()
        self.busy = 0                     # requests on the key port that are still being worked on
        self.stopping = False
        self._servers: list[_Server] = []

    # ---- lifecycle ----
    def start(self) -> "VestelTv":
        self.stopping = False
        try:
            for port, handler in ((56789, _Remote), (56790, _Description), (7681, _Events)):
                srv = _bind(port, handler, self)
                threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
                self._servers.append(srv)
        except PortBusy:
            self.stop()
            raise
        return self

    def stop(self) -> None:
        self.stopping = True
        for srv in self._servers:
            srv.shutdown()
            srv.server_close()
        self._servers = []
        with self.lock:
            for sock in self.ws_clients:
                try:
                    sock.close()
                except OSError:
                    pass
            self.ws_clients = []

    def __enter__(self) -> "VestelTv":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    # ---- behaviour ----
    def push(self, text: str) -> None:
        data = text.encode()
        frame = bytes([0x81, len(data)]) + data if len(data) < 126 else \
            bytes([0x81, 126]) + len(data).to_bytes(2, "big") + data
        with self.lock:
            for sock in list(self.ws_clients):
                try:
                    sock.sendall(frame)
                except OSError:
                    pass

    def wait_idle(self, timeout: float = 5.0) -> None:
        """Return once every request received so far has been fully handled."""
        deadline = time.monotonic() + timeout
        while self.busy and time.monotonic() < deadline:
            time.sleep(0.01)

    def answer_command(self, command: str) -> None:
        if command == "tvstate":
            self.push(f"<tv_state value='{'STANDBY' if self.power == 'standby' else self.tv_state}'/>\n")
        elif command == "volume":
            self.push(f"<volume level='{self.volume}'/>")

    def press(self, code: int) -> None:
        self.keys.append(code)
        if code == POWER:
            if self.power == "on":
                self.power = "standby"
                self.push("tv_status:0")
                if self.standby_mode == "deep":
                    threading.Thread(target=self.stop, daemon=True).start()   # leaves the network
            else:
                self.power = "on"
                self.push("tv_status:1")
        elif code == VOL_UP:
            self.volume = min(100, self.volume + 1)
        elif code == VOL_DOWN:
            self.volume = max(0, self.volume - 1)
        elif code == MUTE:
            self.muted = not self.muted
        elif code in APP_KEYS:
            self.launch(APP_KEYS[code])

    def launch(self, app: str) -> None:
        for name in self.apps:
            if name != "SmartCenter":
                self.apps[name] = "stopped"
        self.apps[app] = "running"
        self.tv_state = app.upper()

    @staticmethod
    def app_xml(name: str, state: str) -> str:
        return ('<?xml version="1.0" encoding="UTF-8"?><service xmlns="urn:dial-multiscreen-org:schemas:dial" '
                f'dialVer="2.1"><name>{name}</name><options allowStop="true"/><state>{state}</state></service>')

    def dd_xml(self) -> str:
        return ('<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0"><specVersion><major>1</major>'
                '<minor>0</minor></specVersion><device><deviceType>urn:dial-multiscreen-org:device:dial:1</deviceType>'
                f'<friendlyName>TELEFUNKEN TV</friendlyName><manufacturer>VESTEL</manufacturer><modelName>{self.model}'
                '</modelName><UDN>uuid:00000000-0000-0000-0000-000000000000</UDN><locale><tv_version>v1</tv_version>'
                f'<software_version>{self.software}</software_version><mac>00:00:00:00:00:00</mac>'
                '<dial_version>2.1</dial_version></locale></device></root>')
