"""Places: one data folder per network (rce/places.py), logins per place, and the scan's refusal to
write another network's devices into this inventory."""
from __future__ import annotations

from rce import places, scan


def test_home_is_the_default_and_env_pins_the_folder(tmp_path):
    base = tmp_path / ".rce"
    assert places.resolve({}, base) == (base, None)
    assert places.resolve({"RCE_HOME": str(tmp_path / "x")}, base) == (tmp_path / "x", None)
    res = places.use("office", base, {"RCE_HOME": str(tmp_path / "x")})
    assert res["ok"] is False and "pinned" in res["message"]


def test_use_switches_and_home_switches_back(tmp_path):
    base = tmp_path / ".rce"
    res = places.use("Toms-Flat", base, {})
    assert res["ok"] and res["new"] and res["current"] == "toms-flat"
    assert places.resolve({}, base) == (base / "places" / "toms-flat", "toms-flat")
    assert places.use("toms-flat", base, {})["new"] is False
    listing = places.listing(base, {})
    assert listing["current"] == "toms-flat" and listing["places"] == ["home", "toms-flat"]
    assert places.use("home", base, {})["ok"] and places.resolve({}, base) == (base, None)
    assert (base / "places" / "toms-flat").is_dir()                      # switching away keeps the place


def test_names_that_could_leave_the_folder_are_refused(tmp_path):
    base = tmp_path / ".rce"
    for bad in ("../evil", "a/b", "", "x" * 40, "..", "C:\\temp", "name with space"):
        assert places.use(bad, base, {})["ok"] is False, bad
    base.mkdir()
    (base / places.MARKER).write_text("../../etc\n", encoding="utf-8")   # a marker somebody edited
    assert places.resolve({}, base) == (base, None)


def test_remove_only_other_places(tmp_path):
    base = tmp_path / ".rce"
    places.use("office", base, {})
    (base / "places" / "office" / "devices.json").write_text("{}", encoding="utf-8")
    assert "in use" in places.remove("office", base, {})["message"]
    assert places.remove("home", base, {})["ok"] is False
    places.use("home", base, {})
    assert places.remove("nowhere", base, {})["ok"] is False
    assert places.remove("office", base, {})["ok"] and not (base / "places" / "office").exists()


def test_logins_are_kept_per_place(monkeypatch):
    from rce import inventory, secrets
    monkeypatch.setattr(inventory, "PLACE", None)
    assert secrets.service() == "rce"
    monkeypatch.setattr(inventory, "PLACE", "office")
    assert secrets.service() == "rce@office"

    class Ring:
        def __init__(self):
            self.store = {}

        def get_password(self, service, key):
            return self.store.get((service, key))

        def set_password(self, service, key, value):
            self.store[(service, key)] = value

        def delete_password(self, service, key):
            del self.store[(service, key)]
    ring = Ring()
    secrets._write(ring, "fritz", {"password": "at the office"})
    assert list(ring.store) == [("rce@office", "fritz")]
    monkeypatch.setattr(inventory, "PLACE", None)
    assert secrets._read(ring, "fritz") is None                          # home does not see the office login


def test_scan_notices_another_router(inventory, make_device):
    assert scan.other_network(inventory, "aa:aa:aa:aa:aa:01") is None    # empty inventory: nothing to protect
    inventory.merge(make_device(id="tv"))
    assert scan.other_network(inventory, "aa:aa:aa:aa:aa:01") is None    # first scan: no router known yet
    inventory.meta.update(gateway_mac="aa:aa:aa:aa:aa:01", network="192.168.178.0/24")
    assert scan.other_network(inventory, "aa:aa:aa:aa:aa:01") is None
    assert scan.other_network(inventory, None) is None                   # router not identified: do not guess
    other = scan.other_network(inventory, "bb:bb:bb:bb:bb:02")
    assert "Nothing was saved" in other["message"] and other["known_network"] == "192.168.178.0/24"
    assert "rce place use" in other["hint"] and "--same-place" in other["hint"]


def test_scan_in_another_network_leaves_the_inventory_alone(inventory, make_device, monkeypatch):
    import asyncio
    import ipaddress
    from rce import netinfo
    from rce.discovery import arp_table, fritz_tr064, mdns, ping_sweep, portprobe, ssdp
    from rce.models import Host
    inventory.merge(make_device(id="home-tv", ip="192.168.178.23", mac="aa:aa:aa:aa:aa:23"))
    inventory.meta["gateway_mac"] = "aa:aa:aa:aa:aa:01"
    inventory.save()

    ctx = netinfo.NetContext("192.168.178.60", ipaddress.ip_network("192.168.178.0/24"), "192.168.178.1", "Wi-Fi")
    monkeypatch.setattr(netinfo, "detect", lambda cidr=None: ctx)

    def fake_arp(hosts, network):
        for ip, mac in (("192.168.178.1", "bb:bb:bb:bb:bb:01"), ("192.168.178.40", "bb:bb:bb:bb:bb:40")):
            host = hosts.setdefault(ip, Host(ip=ip))
            host.mac, host.alive = mac, True
    monkeypatch.setattr(arp_table, "apply", fake_arp)

    async def nothing(*a, **k):
        return "ok"
    for mod in (ping_sweep, mdns, ssdp, fritz_tr064, portprobe):
        monkeypatch.setattr(mod, "run", nothing)
    monkeypatch.setattr(portprobe, "tls_subjects", nothing)
    monkeypatch.setattr(scan.oui, "vendor", lambda mac: None)

    devices, meta = asyncio.run(scan.scan_async())
    assert meta["other_network"] and {d.ip for d in devices} == {"192.168.178.1", "192.168.178.40"}
    from rce.inventory import Inventory
    assert list(Inventory().devices) == ["home-tv"] and Inventory().meta["gateway_mac"] == "aa:aa:aa:aa:aa:01"

    devices, meta = asyncio.run(scan.scan_async(same_place=True))        # "the router was replaced"
    assert "other_network" not in meta
    assert Inventory().meta["gateway_mac"] == "bb:bb:bb:bb:bb:01" and len(Inventory().devices) == 3
