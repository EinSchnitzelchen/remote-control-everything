"""Code paths for operating systems we do not develop on, fed with real command output samples.

rce is built on Windows. These tests run the macOS and Linux branches of discovery, network
detection and autostart against captured `arp`, `ip`, `route` and `ifconfig` output so they are
not executed for the first time on a user's machine."""
from __future__ import annotations

import ipaddress
import subprocess
from types import SimpleNamespace

import pytest

from rce import netinfo, serve
from rce.discovery import arp_table, ping_sweep

ARP_WINDOWS_DE = """
Schnittstelle: 192.168.178.20 --- 0x12
  Internetadresse       Physische Adresse     Typ
  192.168.178.1         04-b4-fe-00-00-50     dynamisch
  192.168.178.23        a8-71-16-00-00-8a     dynamisch
  192.168.178.255       ff-ff-ff-ff-ff-ff     statisch
  224.0.0.22            01-00-5e-00-00-16     statisch
"""

ARP_WINDOWS_EN = """
Interface: 10.0.0.5 --- 0x7
  Internet Address      Physical Address      Type
  10.0.0.1              00-1c-b3-09-85-15     dynamic
  10.0.0.9              3c-22-fb-aa-bb-cc     dynamic
"""

# macOS drops leading zeros in MAC octets and marks unresolved entries "(incomplete)".
ARP_MACOS = """
? (192.168.1.1) at 0:1c:b3:9:85:15 on en0 ifscope [ethernet]
? (192.168.1.23) at a8:71:16:00:00:8a on en0 ifscope [ethernet]
? (192.168.1.40) at (incomplete) on en0 ifscope [ethernet]
? (192.168.1.255) at ff:ff:ff:ff:ff:ff on en0 ifscope [ethernet]
mdns.mcast.net (224.0.0.251) at 1:0:5e:0:0:fb on en0 ifscope permanent [ethernet]
"""

IP_NEIGH_LINUX = """
192.168.1.1 dev wlan0 lladdr 00:1c:b3:09:85:15 REACHABLE
192.168.1.23 dev wlan0 lladdr a8:71:16:00:00:8a STALE
192.168.1.40 dev wlan0  FAILED
192.168.1.41 dev wlan0  INCOMPLETE
fe80::21c:b3ff:fe09:8515 dev wlan0 lladdr 00:1c:b3:09:85:15 router REACHABLE
"""


def _fake_run(output):
    def run(cmd, **kwargs):
        return SimpleNamespace(stdout=output, stderr="", returncode=0)
    return run


@pytest.mark.parametrize("system,output,expected", [
    ("Windows", ARP_WINDOWS_DE, {"192.168.178.1": "04:b4:fe:00:00:50", "192.168.178.23": "a8:71:16:00:00:8a"}),
    ("Windows", ARP_WINDOWS_EN, {"10.0.0.1": "00:1c:b3:09:85:15", "10.0.0.9": "3c:22:fb:aa:bb:cc"}),
    ("Darwin", ARP_MACOS, {"192.168.1.1": "00:1c:b3:09:85:15", "192.168.1.23": "a8:71:16:00:00:8a"}),
    ("Linux", IP_NEIGH_LINUX, {"192.168.1.1": "00:1c:b3:09:85:15", "192.168.1.23": "a8:71:16:00:00:8a"}),
])
def test_arp_table_parsing(monkeypatch, system, output, expected):
    monkeypatch.setattr(arp_table.platform, "system", lambda: system)
    monkeypatch.setattr(arp_table.subprocess, "run", _fake_run(output))
    assert arp_table.read() == expected


def test_arp_command_per_platform(monkeypatch):
    seen = []

    def run(cmd, **kwargs):
        seen.append(cmd)
        return SimpleNamespace(stdout="", stderr="", returncode=0)
    monkeypatch.setattr(arp_table.subprocess, "run", run)
    for system in ("Windows", "Darwin", "Linux"):
        monkeypatch.setattr(arp_table.platform, "system", lambda s=system: s)
        arp_table.read()
    assert seen == [["arp", "-a"], ["arp", "-a"], ["ip", "neigh"]]


def test_normalize_and_randomized_mac():
    assert arp_table.normalize_mac("0:1C:B3:9:85:15") == "00:1c:b3:09:85:15"
    assert arp_table.normalize_mac("04-B4-FE-00-00-50") == "04:b4:fe:00:00:50"
    assert arp_table.is_randomized("32:0a:23:00:00:01") is True
    assert arp_table.is_randomized("a8:71:16:00:00:8a") is False


def test_ping_command_per_platform(monkeypatch):
    monkeypatch.setattr(ping_sweep, "_SYSTEM", "Windows")
    assert ping_sweep._ping_cmd("10.0.0.1", 600) == ["ping", "-n", "1", "-w", "600", "10.0.0.1"]
    monkeypatch.setattr(ping_sweep, "_SYSTEM", "Darwin")
    assert ping_sweep._ping_cmd("10.0.0.1", 600) == ["ping", "-c", "1", "-W", "600", "10.0.0.1"]   # ms on macOS
    monkeypatch.setattr(ping_sweep, "_SYSTEM", "Linux")
    assert ping_sweep._ping_cmd("10.0.0.1", 600) == ["ping", "-c", "1", "-W", "1", "10.0.0.1"]     # seconds on Linux


ROUTE_MACOS = """
   route to: default
destination: default
       mask: default
    gateway: 192.168.1.1
  interface: en0
      flags: <UP,GATEWAY,DONE,STATIC,PRCLONING,GLOBAL>
"""
IFCONFIG_MACOS = """
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
	ether a4:83:e7:11:22:33
	inet6 fe80::1c3a:8f2:aaaa:bbbb%en0 prefixlen 64 secured scopeid 0xb
	inet 192.168.1.57 netmask 0xfffffe00 broadcast 192.168.1.255
	status: active
"""


def test_macos_network_detection(monkeypatch):
    def run(cmd, **kwargs):
        return SimpleNamespace(stdout=ROUTE_MACOS if cmd[0] == "route" else IFCONFIG_MACOS, stderr="", returncode=0)
    monkeypatch.setattr(netinfo.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(netinfo.subprocess, "run", run)
    ctx = netinfo.detect()
    assert (ctx.local_ip, ctx.gateway, ctx.interface) == ("192.168.1.57", "192.168.1.1", "en0")
    assert ctx.network == ipaddress.ip_network("192.168.0.0/23")
    assert len(ctx.hosts) == 510


IP_ROUTE_LINUX = '[{"dst":"default","gateway":"10.0.0.1","dev":"wlan0","protocol":"dhcp","metric":600,"flags":[]}]'
IP_ADDR_LINUX = ('[{"ifindex":1,"ifname":"lo","addr_info":[{"family":"inet","local":"127.0.0.1","prefixlen":8}]},'
                 '{"ifindex":3,"ifname":"wlan0","addr_info":[{"family":"inet","local":"10.0.0.42","prefixlen":24}]}]')


def test_linux_network_detection(monkeypatch):
    def run(cmd, **kwargs):
        return SimpleNamespace(stdout=IP_ROUTE_LINUX if "route" in cmd else IP_ADDR_LINUX, stderr="", returncode=0)
    monkeypatch.setattr(netinfo.platform, "system", lambda: "Linux")
    monkeypatch.setattr(netinfo.subprocess, "run", run)
    ctx = netinfo.detect()
    assert (ctx.local_ip, ctx.gateway, ctx.interface) == ("10.0.0.42", "10.0.0.1", "wlan0")
    assert ctx.network == ipaddress.ip_network("10.0.0.0/24")


def test_detection_falls_back_when_tools_are_missing(monkeypatch):
    def run(cmd, **kwargs):
        raise FileNotFoundError(cmd[0])
    monkeypatch.setattr(netinfo.subprocess, "run", run)
    monkeypatch.setattr(netinfo, "_default_local_ip", lambda: "172.16.5.9")
    for system in ("Linux", "Darwin", "Windows", "FreeBSD"):
        monkeypatch.setattr(netinfo.platform, "system", lambda s=system: s)
        ctx = netinfo.detect()
        assert ctx.local_ip == "172.16.5.9" and ctx.network == ipaddress.ip_network("172.16.5.0/24")


def test_huge_networks_sweep_only_the_own_segment_and_the_routers():
    ctx = netinfo.NetContext("10.0.7.5", ipaddress.ip_network("10.0.0.0/16"), "10.0.0.1", "eth0")
    hosts = ctx.hosts
    assert len(hosts) == 508 and "10.0.7.20" in hosts and "10.0.0.20" in hosts and "10.0.3.20" not in hosts
    same = netinfo.NetContext("10.0.0.5", ipaddress.ip_network("10.0.0.0/16"), "10.0.0.1", "eth0")
    assert len(same.hosts) == 254                                   # computer and router share a segment
    outside = netinfo.NetContext("10.0.0.5", ipaddress.ip_network("10.0.0.0/16"), "192.168.1.1", "eth0")
    assert len(outside.hosts) == 254                                # a gateway outside the network adds nothing


@pytest.mark.parametrize("system,suffix,needle", [
    ("Darwin", "Library/LaunchAgents/dev.rce.remote.plist", "<key>RunAtLoad</key>"),
    ("Linux", ".config/systemd/user/rce-remote.service", "WantedBy=default.target"),
])
def test_autostart_files_on_unix(monkeypatch, tmp_path, system, suffix, needle):
    calls = []
    monkeypatch.setattr(serve.platform, "system", lambda: system)
    monkeypatch.setattr(serve.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(serve.subprocess, "run",
                        lambda cmd, **kw: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""))
    res = serve.install_autostart()
    target = tmp_path / suffix
    assert res["ok"] and target.exists()
    text = target.read_text(encoding="utf-8")
    assert needle in text and "serve" in text and "rce.py" in text
    assert calls and calls[0][0] in ("launchctl", "systemctl")
    serve.uninstall_autostart()
    assert not target.exists()
