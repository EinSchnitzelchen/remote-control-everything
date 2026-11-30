"""Preflight checks: every check with injected inputs, Windows PowerShell output samples (English and German
Windows), and check() must never raise however badly the system tools behave. Nothing here touches the network
except throw-away servers on 127.0.0.1 with ephemeral ports."""
from __future__ import annotations

import json
import socket
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from rce import netinfo, preflight as pf


_REAL_PROBE = pf.probe_remote_port


def codes(warnings):
    return [w["code"] for w in warnings]


def assert_well_formed(w):
    assert set(w) == {"code", "message", "hint"} and all(isinstance(v, str) and v for v in w.values())


# ---- vpn_route -------------------------------------------------------------------------------------
@pytest.mark.parametrize("interface,description", [
    ("tun0", None), ("wg0", None), ("tailscale0", None), ("utun3", None), ("ppp0", None), ("tap0", None),
    ("docker0", None), ("zt5u4hxk2m", "ZeroTier Virtual Port"), ("Ethernet 2", "TAP-Windows Adapter V9"),
    ("Ethernet 3", "NordLynx Tunnel"), ("vEthernet (Default Switch)", None), ("WLAN", "Hyper-V Virtual Ethernet Adapter"),
    ("Ethernet", "Cisco AnyConnect Secure Mobility Client Virtual Miniport Adapter"),
    ("OpenVPN Data Channel Offload", None), ("vEthernet (WSL (Hyper-V firewall))", None),
    ("Ethernet", "WireGuard Tunnel #1"),
])
def test_vpn_route_detected(interface, description):
    w = pf.check_vpn_route(interface, description)
    assert w and w["code"] == "vpn_route"
    assert_well_formed(w)
    assert "--cidr" in w["hint"]


@pytest.mark.parametrize("interface,description", [
    ("Ethernet", "Realtek PCIe GbE Family Controller"), ("WLAN", "Intel(R) Wi-Fi 6 AX201 160MHz"),
    ("en0", None), ("eth0", None), ("wlan0", None), ("Wi-Fi", "Killer(R) Wi-Fi 6E AX1675i 160MHz Wireless Network Adapter"),
    (None, None), ("", ""),
])
def test_vpn_route_not_flagged_for_real_adapters(interface, description):
    assert pf.check_vpn_route(interface, description) is None


# ---- public_profile (Windows PowerShell samples) ----------------------------------------------------
ENGLISH_PUBLIC = '{"InterfaceAlias":"Wi-Fi","Name":"HomeNet","category":0}'
GERMAN_PUBLIC_TWO = ('[{"InterfaceAlias":"WLAN","Name":"Netzwerk 2","category":0},'
                     '{"InterfaceAlias":"vEthernet (WSL)","Name":"Nicht identifiziertes Netzwerk","category":1}]')
GERMAN_PRIVATE = '{"InterfaceAlias":"WLAN","Name":"Heimnetz","category":1}'
STRING_CATEGORY = '[{"InterfaceAlias":"Ethernet","Name":"Network","NetworkCategory":"Public"}]'


def test_parse_connection_profiles_english_and_german():
    assert pf.parse_connection_profiles(ENGLISH_PUBLIC) == [{"alias": "Wi-Fi", "name": "HomeNet", "category": 0}]
    de = pf.parse_connection_profiles(GERMAN_PUBLIC_TWO)
    assert [p["alias"] for p in de] == ["WLAN", "vEthernet (WSL)"] and de[0]["name"] == "Netzwerk 2"
    assert pf.parse_connection_profiles(STRING_CATEGORY)[0]["category"] == "Public"
    assert pf.parse_connection_profiles("") == [] and pf.parse_connection_profiles("not json") == []
    assert pf.parse_connection_profiles(None) == [] and pf.parse_connection_profiles("42") == []


def test_public_profile_english():
    w = pf.check_public_profile(pf.parse_connection_profiles(ENGLISH_PUBLIC), "Wi-Fi")
    assert w and w["code"] == "public_profile" and "HomeNet" in w["message"]
    assert "Private" in w["hint"] and "Set-NetConnectionProfile -InterfaceAlias 'Wi-Fi'" in w["hint"]


def test_public_profile_german_uses_the_profile_of_the_active_interface():
    profiles = pf.parse_connection_profiles(GERMAN_PUBLIC_TWO)
    w = pf.check_public_profile(profiles, "WLAN")
    assert w and "Netzwerk 2" in w["message"] and "Privat" in w["hint"]
    assert pf.check_public_profile(profiles, "vEthernet (WSL)") is None          # that one is Private
    assert pf.check_public_profile(profiles, "Ethernet") is None                 # interface not listed: unknown


def test_public_profile_private_or_unknown_is_silent():
    assert pf.check_public_profile(pf.parse_connection_profiles(GERMAN_PRIVATE), "WLAN") is None
    assert pf.check_public_profile([], "WLAN") is None and pf.check_public_profile(None, None) is None


def test_public_profile_string_category_and_single_profile_without_interface():
    w = pf.check_public_profile(pf.parse_connection_profiles(STRING_CATEGORY), None)
    assert w and w["code"] == "public_profile"
    assert pf.check_public_profile([{"alias": "A", "category": "oeffentlich"}], "A")


def test_adapter_description_parsing():
    assert pf.parse_adapter_description("Intel(R) Wi-Fi 6 AX201 160MHz\r\n") == "Intel(R) Wi-Fi 6 AX201 160MHz"
    assert pf.parse_adapter_description("\r\n  \r\n") is None and pf.parse_adapter_description(None) is None


# ---- multicast_silent -------------------------------------------------------------------------------
def test_multicast_silent_when_ping_answers_but_no_multicast():
    w = pf.check_multicast_silent(found_ping=7, found_mdns=0, found_ssdp=0)
    assert w and w["code"] == "multicast_silent" and "7" in w["message"]
    assert "Firewall" in w["hint"] and "isolation" in w["hint"]


@pytest.mark.parametrize("ping,mdns,ssdp", [(7, 1, 0), (7, 0, 2), (2, 0, 0), (0, 0, 0), (None, 0, 0), (7, None, 0), (7, 0, None)])
def test_multicast_silent_not_raised(ping, mdns, ssdp):
    assert pf.check_multicast_silent(ping, mdns, ssdp) is None


# ---- large_subnet -----------------------------------------------------------------------------------
@pytest.mark.parametrize("network,expected_hint", [("10.0.0.0/16", "--cidr 10.0.5.0/24"), ("172.16.0.0/12", "--cidr 10.0.5.0/24"),
                                                   ("192.168.0.0/21", "--cidr 10.0.5.0/24")])
def test_large_subnet(network, expected_hint):
    w = pf.check_large_subnet(network, "10.0.5.17")
    assert w and w["code"] == "large_subnet" and expected_hint in w["hint"]


@pytest.mark.parametrize("network", ["192.168.1.0/24", "192.168.0.0/22", "10.1.2.3/32", None, "garbage"])
def test_large_subnet_silent(network):
    assert pf.check_large_subnet(network, "192.168.1.5") is None


def test_large_subnet_matches_netinfo_sweep_rule():
    import ipaddress
    for prefix in (16, 21, 22, 24):
        net = ipaddress.ip_network(f"10.0.0.0/{prefix}")
        ctx = netinfo.NetContext("10.0.0.5", net, "10.0.0.1", "eth0")
        assert bool(pf.check_large_subnet(net)) == (ctx.hosts == [])


# ---- no_gateway / no_network ------------------------------------------------------------------------
def test_no_network_for_self_assigned_address():
    w = pf.check_connectivity("169.254.12.7", None)
    assert w and w["code"] == "no_network" and "169.254.12.7" in w["message"]
    assert pf.check_connectivity("169.254.12.7", "169.254.1.1")["code"] == "no_network"


def test_no_network_when_detection_failed():
    assert pf.check_connectivity(None, None, detect_failed=True)["code"] == "no_network"


def test_no_gateway():
    w = pf.check_connectivity("192.168.1.20", None)
    assert w and w["code"] == "no_gateway"
    assert pf.check_connectivity("192.168.1.20", None, interface_known=False) is None   # guessed context: silent
    assert pf.check_connectivity("192.168.1.20", "192.168.1.1") is None
    assert pf.check_connectivity(None, None) is None


# ---- python_untested --------------------------------------------------------------------------------
def test_python_untested():
    tested = ((3, 11), (3, 13))
    w = pf.check_python((3, 14, 0), tested)
    assert w and w["code"] == "python_untested" and "3.14" in w["message"] and "3.11-3.13" in w["hint"]
    assert pf.check_python((3, 13, 5), tested) is None and pf.check_python((3, 11, 0), tested) is None
    assert pf.check_python((4, 0), tested)


def test_python_untested_uses_bootstrap_bounds():
    import bootstrap
    assert pf._tested_python() == tuple(bootstrap.TESTED_PY)


# ---- remote_port_busy -------------------------------------------------------------------------------
def test_remote_port_busy_states():
    w = pf.check_remote_port("other")
    assert w and w["code"] == "remote_port_busy" and "8765" in w["message"]
    for state in ("free", "rce", None):
        assert pf.check_remote_port(state) is None


class _Health(BaseHTTPRequestHandler):
    body = b'{"ok": true}'
    status = 200

    def do_GET(self):
        self.send_response(self.status)
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *a):
        pass


def _serve(body: bytes, status: int = 200):
    handler = type("H", (_Health,), {"body": body, "status": status})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    return srv


@pytest.mark.parametrize("body,status,expected", [(b'{"ok": true}', 200, "rce"), (b"<html>router</html>", 200, "other"),
                                                  (b'{"ok": false}', 200, "other"), (b"nope", 404, "other")])
def test_probe_remote_port(body, status, expected):
    srv = _serve(body, status)
    try:
        assert pf.probe_remote_port(srv.server_address[1]) == expected
    finally:
        srv.shutdown()
        srv.server_close()


def test_probe_remote_port_free():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert pf.probe_remote_port(port) == "free"


# ---- check(): gathering, never raises ---------------------------------------------------------------
def _ctx(network="192.168.1.0/24", ip="192.168.1.20", gw="192.168.1.1", iface="WLAN"):
    import ipaddress
    return netinfo.NetContext(ip, ipaddress.ip_network(network), gw, iface)


@pytest.fixture
def quiet_system(monkeypatch):
    """A healthy Windows machine: no subprocess, nothing on port 8765."""
    monkeypatch.setattr(pf.platform, "system", lambda: "Windows")
    monkeypatch.setattr(netinfo, "detect", lambda cidr=None: _ctx())
    monkeypatch.setattr(pf, "_powershell", lambda script: None)
    monkeypatch.setattr(pf, "probe_remote_port", lambda port=pf.REMOTE_PORT: "free")
    monkeypatch.setattr(pf, "_tested_python", lambda: ((3, 11), (3, 13)))
    monkeypatch.setattr(pf.sys, "version_info", (3, 12, 1, "final", 0))
    return monkeypatch


def test_check_healthy_machine_has_no_warnings(quiet_system):
    assert pf.check({"found_ping": 9, "found_mdns": 4, "found_ssdp": 3}, []) == []
    assert pf.check() == []


def test_check_collects_everything_that_applies(quiet_system):
    def powershell(script):
        if "Get-NetAdapter" in script:
            return "WireGuard Tunnel"
        if "Get-NetConnectionProfile" in script:
            return GERMAN_PUBLIC_TWO
        return None
    quiet_system.setattr(pf, "_powershell", powershell)
    quiet_system.setattr(netinfo, "detect", lambda cidr=None: _ctx("10.0.0.0/16", "10.0.7.9", None, "WLAN"))
    quiet_system.setattr(pf, "probe_remote_port", lambda port=pf.REMOTE_PORT: "other")
    quiet_system.setattr(pf.sys, "version_info", (3, 14, 0, "final", 0))
    result = pf.check({"found_ping": 5, "found_mdns": 0, "found_ssdp": 0}, [object()] * 5)
    assert codes(result) == ["no_gateway", "vpn_route", "public_profile", "large_subnet", "multicast_silent",
                             "python_untested", "remote_port_busy"]
    for w in result:
        assert_well_formed(w)


def test_check_prefers_scan_meta_over_detection(quiet_system):
    quiet_system.setattr(netinfo, "detect", lambda cidr=None: pytest.fail("detect() must not run"))
    result = pf.check({"network": "172.16.0.0/16", "local_ip": "172.16.1.5", "gateway": "172.16.0.1",
                       "interface": "tun0"})
    assert codes(result) == ["vpn_route", "large_subnet"]


def test_check_no_network_when_detect_raises_oserror(quiet_system):
    def boom(cidr=None):
        raise OSError("Network is unreachable")
    quiet_system.setattr(netinfo, "detect", boom)
    assert codes(pf.check()) == ["no_network"]


def test_check_unknown_detection_is_silent(quiet_system):
    def boom(cidr=None):
        raise ValueError("whatever")
    quiet_system.setattr(netinfo, "detect", boom)
    assert pf.check() == []


@pytest.mark.parametrize("failure", [
    subprocess.TimeoutExpired("powershell", 8), FileNotFoundError("powershell"), PermissionError("denied"),
    OSError("boom"), RuntimeError("weird"),
], ids=lambda e: type(e).__name__)
def test_check_never_raises_when_every_subprocess_fails(monkeypatch, failure):
    def run(*a, **k):
        raise failure
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(pf.subprocess, "run", run)
    monkeypatch.setattr(pf.platform, "system", lambda: "Windows")
    monkeypatch.setattr(pf, "probe_remote_port", lambda port=pf.REMOTE_PORT: None)
    # netinfo.detect() really shells out here (PowerShell, then falls back to a UDP connect that sends nothing)
    result = pf.check({"found_ping": 4, "found_mdns": 0, "found_ssdp": 0}, [])
    assert isinstance(result, list)
    for w in result:
        assert_well_formed(w)
    assert "multicast_silent" in codes(result)


@pytest.mark.parametrize("output", ["", "garbage {{{", "null", "[1,2,3]", '{"InterfaceAlias": null}', "\x00\x01"])
def test_check_survives_garbage_powershell_output(quiet_system, output):
    quiet_system.setattr(pf, "_powershell", lambda script: output)
    assert isinstance(pf.check(), list)


def test_check_survives_bad_arguments(quiet_system):
    for meta in (None, {}, {"found_ping": "many"}, {"network": 5}, {"found_ping": object()}, "text", 7):
        assert isinstance(pf.check(meta, None), list)
    assert isinstance(pf.check({}, "not a list"), list)


def test_check_survives_socket_failure_in_the_real_probe(quiet_system):
    quiet_system.setattr(pf, "probe_remote_port", _REAL_PROBE)
    for exc in (socket.timeout(), OSError("unreachable"), PermissionError("blocked")):
        def broken(*a, _exc=exc, **k):
            raise _exc
        quiet_system.setattr(pf.socket, "socket", broken)
        assert isinstance(pf.check(), list)
        assert _REAL_PROBE(8765) is None                # not "in use": undecidable, so no warning


def test_probe_port_held_by_a_silent_listener_is_other():
    held = socket.socket()
    held.bind(("127.0.0.1", 0))
    held.listen(1)                                      # accepts the TCP handshake but never answers HTTP
    try:
        assert pf.probe_remote_port(held.getsockname()[1]) == "other"
    finally:
        held.close()


def test_run_helper_returns_none_on_failure(monkeypatch):
    monkeypatch.setattr(pf.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("x", 1)))
    assert pf._run(["x"]) is None
    monkeypatch.setattr(pf.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="", stderr="e", returncode=1))
    assert pf._run(["x"]) is None
    monkeypatch.setattr(pf.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=" hi \n", stderr="", returncode=0))
    assert pf._run(["x"]) == "hi"


def test_non_windows_skips_powershell(monkeypatch):
    monkeypatch.setattr(pf.platform, "system", lambda: "Linux")
    monkeypatch.setattr(pf, "_powershell", lambda script: pytest.fail("PowerShell must not run off Windows"))
    monkeypatch.setattr(netinfo, "detect", lambda cidr=None: _ctx(iface="tun0"))
    monkeypatch.setattr(pf, "probe_remote_port", lambda port=pf.REMOTE_PORT: "free")
    assert "vpn_route" in codes(pf.check())
