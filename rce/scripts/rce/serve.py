"""`rce serve`: a small LAN web server that turns any phone into a remote control.

Pure standard library (ThreadingHTTPServer). Serves the single-page UI from web/remote.html and
a JSON API over the same adapters Claude uses. Access needs a token that is generated on first
start and embedded in the URL the command prints; the page keeps it in localStorage.

    GET  /                                  UI (token via ?token=... on first open)
    GET  /api/devices                       inventory, controllable first
    GET  /api/devices/<id>/capabilities
    GET  /api/devices/<id>/status
    POST /api/devices/<id>/do               {"action": "...", "args": [...], "adapter": "...", "confirmed": true}
    POST /api/scan                          rescan the network (10-20 s)
    GET  /api/cloud                         adapters that use a vendor cloud, with the consent state
    POST /api/cloud/<adapter>               {"allow": true|false}: the user's consent, given on their phone
    GET  /api/health                        {"ok": true} - no token needed
"""
from __future__ import annotations

import json
import logging
import os
import platform
import secrets
import socket
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import api
from .proc import HIDDEN
from .inventory import RCE_HOME, Inventory, ensure_home, restrict_permissions

WEB_DIR = Path(__file__).parent / "web"
STATIC_FILES = {"manifest.webmanifest": "application/manifest+json", "icon.svg": "image/svg+xml",
                "icon-192.png": "image/png", "icon-512.png": "image/png", "apple-touch-icon.png": "image/png"}
CONFIG_FILE = RCE_HOME / "serve.json"
LOG_FILE = RCE_HOME / "serve.log"
DEFAULT_PORT = 8765

log = logging.getLogger("rce.serve")


# ---- configuration ----------------------------------------------------------------------
def load_config() -> dict[str, Any]:
    ensure_home()
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    cfg = {"token": secrets.token_urlsafe(18), "port": DEFAULT_PORT, "host": "0.0.0.0"}
    save_config(cfg)
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    ensure_home()
    existed = CONFIG_FILE.exists()
    CONFIG_FILE.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    if not existed:
        restrict_permissions(CONFIG_FILE)


def lan_addresses() -> list[str]:
    addrs: set[str] = set()
    try:
        from .netinfo import detect
        addrs.add(detect().local_ip)
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and not ip.startswith("169.254."):
                addrs.add(ip)
    except Exception:
        pass
    return sorted(addrs)


def remote_urls(cfg: dict[str, Any]) -> list[str]:
    return [f"http://{ip}:{cfg['port']}/?token={cfg['token']}" for ip in lan_addresses()]


# ---- request handling -------------------------------------------------------------------
_installing: set[str] = set()


def cloud_consent(adapter: str, allow: Any) -> dict[str, Any]:
    """Record (or take back) the user's consent to a cloud adapter, given by a tap on their own phone.
    After a yes the adapter's packages are installed in the background, as `rce onboard` would."""
    from . import cloud
    from .adapters import AdapterNotFound, load
    if not isinstance(allow, bool):
        return {"ok": False, "message": "send {\"allow\": true} or {\"allow\": false}"}
    if not allow:
        return cloud.revoke(adapter)
    res = cloud.allow(adapter, via="phone")
    if not res.get("ok"):
        return res
    try:
        cls = load(adapter)
    except AdapterNotFound:
        return res
    extra = cls.extra or adapter
    if cls.dependency_missing() and extra not in _installing:
        def install() -> None:
            try:
                sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
                import bootstrap
                bootstrap.install_extra(extra)
            except Exception as exc:                       # shown by capabilities as "not installed"
                logging.getLogger("rce.serve").warning("install of %s failed: %s", extra, exc)
            finally:
                _installing.discard(extra)
        _installing.add(extra)
        threading.Thread(target=install, daemon=True, name=f"install-{extra}").start()
        res["installing"] = extra
    return res


class RemoteHandler(BaseHTTPRequestHandler):
    server_version = "rce/0.1"
    cfg: dict[str, Any] = {}
    lock = threading.Lock()          # serialises scans, pairing and logins (rare, heavy)
    runtime = None                   # rce.runtime.Runtime: per-device workers for actions and status
    _list_cache: tuple[float, Any] | None = None

    # -- helpers --
    def _send(self, status: int, payload: Any, content_type: str = "application/json; charset=utf-8") -> None:
        body = payload if isinstance(payload, (bytes, bytearray)) else \
            json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self, query: dict[str, list[str]]) -> bool:
        token = self.headers.get("X-RCE-Token") or (query.get("token") or [None])[0]
        return bool(token) and secrets.compare_digest(token, self.cfg["token"])

    def _json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 65536:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception:
            return {}

    def log_message(self, fmt: str, *args: Any) -> None:   # quiet console, file log instead
        log.info("%s %s", self.address_string(), fmt % args)

    def _device(self, inv: Inventory, dev_id: str):
        dev = inv.resolve(dev_id)
        if dev is None:
            self._send(404, {"ok": False, "message": f"unknown device '{dev_id}'"})
        return dev

    def _run_action(self, dev, inv, action: str, args: list[str], adapter: str | None = None,
                    confirmed: bool = False) -> dict[str, Any]:
        """One action through the shared code path (used by /do and by scenes)."""
        payload, _ = api.run_action(dev, inv, action, args, adapter, confirmed=confirmed, runtime=self.runtime)
        return payload

    # -- routes --
    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)
        parts = [p for p in url.path.split("/") if p]
        if not parts:
            page = (WEB_DIR / "remote.html").read_bytes()
            self._send(200, page, "text/html; charset=utf-8")
            return
        if parts == ["api", "health"]:
            self._send(200, {"ok": True, "version": self.server_version})
            return
        if parts == ["qr"]:
            # The code carries the access token: show it only to a browser on this computer.
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                self._send(403, {"ok": False, "message": "open this page on the computer that runs rce"})
                return
            urls = remote_urls(self.cfg)
            try:
                from . import qr
                image = qr.svg(urls[0], scale=7) if urls else ""
            except Exception:
                image = ""
            page = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                    "<title>rce remote - link for your phone</title>"
                    "<body style='margin:0;min-height:100vh;display:grid;place-items:center;background:#15171c;"
                    "color:#e9e6dd;font-family:system-ui,sans-serif;text-align:center'><div>"
                    "<h1 style='font-size:22px'>Scan with your phone</h1>"
                    "<p style='color:#9a9b93'>Phone and this computer must be in the same Wi-Fi.</p>"
                    f"<div style='background:#fff;padding:16px;border-radius:16px;display:inline-block'>{image}</div>"
                    f"<p style='color:#9a9b93;font-size:13px;word-break:break-all;max-width:420px;margin:16px auto'>"
                    f"{urls[0] if urls else 'no network address found'}</p></div></body>")
            self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
            return
        if len(parts) == 1 and parts[0] in STATIC_FILES:          # manifest and icons, no token needed
            path = WEB_DIR / parts[0]
            if path.exists():
                self._send(200, path.read_bytes(), STATIC_FILES[parts[0]])
                return
        if parts[0] != "api":
            self._send(404, {"ok": False, "message": "not found"})
            return
        if not self._authorized(query):
            self._send(401, {"ok": False, "message": "missing or wrong token"})
            return
        inv = Inventory()
        if parts == ["api", "scenes"]:
            from . import scenes
            self._send(200, {"scenes": scenes.list_scenes()})
            return
        if parts == ["api", "devices"]:
            live = (query.get("live") or ["1"])[0] != "0"
            cached = RemoteHandler._list_cache
            if live and cached and time.monotonic() - cached[0] < 4:
                live = False                      # the ping round is at most a few seconds old
            devices = api.list_devices(inv, live=live)
            if live:
                RemoteHandler._list_cache = (time.monotonic(), None)
            self._send(200, {"devices": devices, "last_scan": inv.meta.get("last_scan"),
                             "network": inv.meta.get("network")})
            return
        if parts == ["api", "cloud"]:
            from . import cloud
            self._send(200, {"ok": True, "adapters": cloud.listing()})
            return
        if len(parts) == 3 and parts[1] == "login":
            form = api.login_form(parts[2])
            self._send(200 if form else 404, form or {"ok": False, "message": "no form for this adapter",
                                                       "hint": f"rce login {parts[2]} on the PC"})
            return
        if len(parts) == 4 and parts[1] == "devices":
            dev = self._device(inv, parts[2])
            if dev is None:
                return
            if parts[3] == "capabilities":
                report = api.capabilities(dev, inv)
                for a in report["adapters"]:
                    form = api.login_form(a["adapter"]) is not None
                    if a.get("needs_login") and a.get("logged_in") is False:
                        a["login_form"] = form
                    elif form and not a.get("needs_login"):
                        a["login_optional"] = True      # a device password that only some owners set
                self._send(200, report)
                return
            if parts[3] == "pair":
                from . import pairing
                self._send(200, pairing.read_status(dev.id) or {"state": "none", "message": "no pairing session"})
                return
            if parts[3] == "diagnose":
                from . import diagnose
                self._send(200, diagnose.diagnose(dev, inv, (query.get("adapter") or [None])[0],
                                                  runtime=self.runtime))
                return
            if parts[3] == "status":
                self._send(200, api.status(dev, inv, (query.get("adapter") or [None])[0], runtime=self.runtime))
                return
            if parts[3] == "panel":
                from . import panels
                self._send(200, panels.read(dev, inv, runtime=self.runtime, remember=True))
                return
            if parts[3] == "insight":
                self._send(200, api.insight(dev))
                return
        self._send(404, {"ok": False, "message": "not found"})

    def do_POST(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)
        parts = [p for p in url.path.split("/") if p]
        if not self._authorized(query):
            self._send(401, {"ok": False, "message": "missing or wrong token"})
            return
        body = self._json_body()
        if parts == ["api", "shutdown"]:
            self._send(200, {"ok": True, "message": "shutting down"})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        if parts == ["api", "scan"]:
            from .scan import scan
            with self.lock:
                _, meta = scan(use_fritz=True, probe_ports=True)
            self._send(200, {"devices": api.list_devices(Inventory()), "meta": meta,
                             "other_network": bool(meta.get("other_network"))})
            return
        if parts == ["api", "scenes"]:
            from . import scenes
            res = scenes.save(body.get("name"), body.get("steps") or [], Inventory(), scene_id=body.get("id"))
            self._send(200 if res.get("ok") else 400, res)
            return
        if len(parts) == 4 and parts[1] == "scenes" and parts[3] in ("run", "delete"):
            from . import scenes
            if parts[3] == "delete":
                res = scenes.delete(parts[2])
            else:
                inv = Inventory()
                res = scenes.run(parts[2], inv, lambda dev, action, args: self._run_action(dev, inv, action, args))
            self._send(200 if res.get("ok") else 400, res)
            return
        if parts == ["api", "listen"]:
            from . import traffic
            seconds = max(3.0, min(float(body.get("seconds") or 15), 60.0))
            self._send(200, traffic.listen_and_store(seconds=seconds, inv=Inventory()))
            return
        if len(parts) == 4 and parts[1] == "devices" and parts[3] in ("survey", "capture"):
            inv = Inventory()
            dev = self._device(inv, parts[2])
            if dev is None:
                return
            if parts[3] == "survey":
                from . import survey
                survey.survey(dev, inv)
            else:
                from . import fritzcap
                seconds = max(5.0, min(float(body.get("seconds") or 30), 120.0))
                res = fritzcap.capture_and_store([dev], inv, seconds=seconds)
                if not res.get("ok"):
                    self._send(400, res)
                    return
            self._send(200, api.insight(dev))
            return
        if len(parts) == 4 and parts[1] == "devices" and parts[3] == "meta":
            from . import userdata
            inv = Inventory()
            dev = self._device(inv, parts[2])
            if dev is None:
                return
            res = userdata.set_meta(inv, dev, body)
            self._send(200 if res.get("ok") else 400, res)
            return
        if len(parts) == 3 and parts[1] == "cloud":
            res = cloud_consent(parts[2], body.get("allow"))
            self._send(200 if res.get("ok") else 400, res)
            return
        if len(parts) == 3 and parts[1] == "login":
            values = body.get("values") or {}
            with self.lock:
                res = api.login_submit(parts[2], values, body.get("device"))
            self._send(200 if res.get("ok") or res.get("pending") else 400, res)
            return
        if len(parts) == 4 and parts[1] == "devices" and parts[3] == "pair":
            from . import pairing
            inv = Inventory()
            dev = self._device(inv, parts[2])
            if dev is None:
                return
            if body.get("cancel"):
                pairing.cancel(dev.id)
                self._send(200, {"ok": True, "state": "cancelled"})
                return
            if body.get("pin"):
                res = pairing.submit_pin(dev.id, str(body["pin"]))
                self._send(200 if res.get("ok") else 400, res)
                return
            with self.lock:
                res = api.pair_start(dev, inv, body.get("adapter"), force=bool(body.get("force")))
            self._send(200 if res.get("ok") else 400, res)
            return
        if len(parts) == 4 and parts[1] == "devices" and parts[3] == "do":
            inv = Inventory()
            dev = self._device(inv, parts[2])
            if dev is None:
                return
            action = str(body.get("action") or "").strip()
            if not action:
                self._send(400, {"ok": False, "message": "action required"})
                return
            args = [str(a) for a in (body.get("args") or [])]
            payload, code = api.run_action(dev, inv, action, args, body.get("adapter"),
                                           confirmed=bool(body.get("confirmed")), runtime=self.runtime)
            status = 200 if code == 0 else 409 if code == 6 else 400
            self._send(status, payload)
            return
        self._send(404, {"ok": False, "message": "not found"})


# ---- server -----------------------------------------------------------------------------
def make_server(cfg: dict[str, Any]) -> ThreadingHTTPServer:
    from .runtime import Runtime
    RemoteHandler.cfg = cfg
    if RemoteHandler.runtime is not None:
        RemoteHandler.runtime.close()
    RemoteHandler.runtime = Runtime()
    httpd = ThreadingHTTPServer((cfg.get("host", "0.0.0.0"), int(cfg.get("port", DEFAULT_PORT))), RemoteHandler)
    httpd.daemon_threads = True
    return httpd


def run(port: int | None = None, host: str | None = None) -> int:
    ensure_home()
    logging.basicConfig(filename=str(LOG_FILE), level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config()
    changed = False
    if port and port != cfg.get("port"):
        cfg["port"], changed = port, True
    if host and host != cfg.get("host"):
        cfg["host"], changed = host, True
    if changed:
        save_config(cfg)
    try:
        httpd = make_server(cfg)
    except OSError as exc:
        sys.stderr.write(f"cannot listen on port {cfg['port']}: {exc}\n")
        return 1
    urls = remote_urls(cfg)
    sys.stderr.write("rce remote is running. Open on your phone (same Wi-Fi):\n")
    for u in urls:
        sys.stderr.write(f"  {u}\n")
    sys.stderr.write(f"log: {LOG_FILE}\nPress Ctrl+C to stop.\n")
    sys.stderr.flush()
    log.info("serving on %s:%s", cfg["host"], cfg["port"])
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


# ---- autostart --------------------------------------------------------------------------
def _rce_script() -> Path:
    return Path(__file__).resolve().parent.parent / "rce.py"


def _venv_pythonw() -> Path:
    exe = Path(sys.executable)
    if os.name == "nt":
        pyw = exe.with_name("pythonw.exe")
        return pyw if pyw.exists() else exe
    return exe


def autostart_path() -> Path:
    system = platform.system()
    if system == "Windows":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming")) / \
            "Microsoft/Windows/Start Menu/Programs/Startup/rce-remote.vbs"
    if system == "Darwin":
        return Path.home() / "Library/LaunchAgents/dev.rce.remote.plist"
    return Path.home() / ".config/systemd/user/rce-remote.service"


def install_autostart() -> dict[str, Any]:
    system = platform.system()
    target = autostart_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    py, script = _venv_pythonw(), _rce_script()
    if system == "Windows":
        target.write_text(
            'Set sh = CreateObject("WScript.Shell")\n'
            f'sh.Run """{py}"" ""{script}"" serve", 0, False\n', encoding="utf-8")
        started = is_running(load_config()) or _spawn_detached([str(py), str(script), "serve"])
        return {"ok": True, "installed": str(target), "started_now": started,
                "note": "Starts hidden at every Windows logon. Windows Firewall may ask once to allow Python; choose private networks."}
    if system == "Darwin":
        target.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>dev.rce.remote</string>
  <key>ProgramArguments</key><array><string>{py}</string><string>{script}</string><string>serve</string></array>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
</dict></plist>
""", encoding="utf-8")
        subprocess.run(["launchctl", "load", "-w", str(target)], capture_output=True, **HIDDEN)
        return {"ok": True, "installed": str(target), "started_now": True}
    target.write_text(f"""[Unit]
Description=rce remote (Remote Control Everything web remote)
After=network-online.target

[Service]
ExecStart={py} {script} serve
Restart=on-failure

[Install]
WantedBy=default.target
""", encoding="utf-8")
    res = subprocess.run(["systemctl", "--user", "enable", "--now", "rce-remote.service"], capture_output=True, text=True, **HIDDEN)
    return {"ok": res.returncode == 0, "installed": str(target), "started_now": res.returncode == 0,
            "note": (res.stderr or "").strip() or None}


def uninstall_autostart() -> dict[str, Any]:
    system = platform.system()
    target = autostart_path()
    if system == "Darwin":
        subprocess.run(["launchctl", "unload", "-w", str(target)], capture_output=True, **HIDDEN)
    elif system == "Linux":
        subprocess.run(["systemctl", "--user", "disable", "--now", "rce-remote.service"], capture_output=True, **HIDDEN)
    existed = target.exists()
    target.unlink(missing_ok=True)
    return {"ok": True, "removed": str(target) if existed else None,
            "note": None if system != "Windows" else "A server started in this logon keeps running until logoff or 'rce serve --stop'."}


def _spawn_detached(cmd: list[str]) -> bool:
    try:
        kwargs: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen(cmd, **kwargs)
        return True
    except Exception:
        return False


def is_running(cfg: dict[str, Any]) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(cfg.get("port", DEFAULT_PORT))), timeout=1):
            return True
    except OSError:
        return False


def stop_running(cfg: dict[str, Any]) -> bool:
    """Ask a running server to exit (token-protected endpoint)."""
    import http.client
    try:
        conn = http.client.HTTPConnection("127.0.0.1", int(cfg.get("port", DEFAULT_PORT)), timeout=3)
        conn.request("POST", "/api/shutdown", body="{}", headers={"X-RCE-Token": cfg["token"], "Content-Type": "application/json"})
        conn.getresponse().read()
    except Exception:
        return False
    # The server shuts down asynchronously. Return only once the port is free, otherwise an
    # immediate `serve --background` sees "already running" and the old code keeps serving.
    import time
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if not is_running(cfg):
            return True
        time.sleep(0.2)
    return False
