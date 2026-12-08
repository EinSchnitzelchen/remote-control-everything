"""The fixed procedure (rce/procedure.py): the baseline and the quick check as state machines that do
every automatic step in order and stop where only the user can go on. Scanning, listening, surveys,
captures and installs are replaced by stand-ins; the order and the stops are what is tested."""
from __future__ import annotations

import re
import sys
import types
from pathlib import Path

import pytest

from rce import abilities, procedure, survey, traffic
from rce.adapters import REGISTRY
from rce.adapters.base import Action, BaseAdapter, Result
from rce.inventory import Inventory


class FakeLamp(BaseAdapter):
    name = "fakelamp"
    label = "Fake lamp"
    answers = True

    def capabilities(self):
        return [Action("status", "state"), Action("on", "on"), Action("off", "off")]

    async def status(self):
        return Result(True, "ok", {"on": True}) if FakeLamp.answers else Result(False, "no answer", hint="is it on?")

    async def do(self, action, args):
        return Result(True, "done")


@pytest.fixture
def world(monkeypatch, make_device, fake_keyring):
    """A home with a lamp (controllable), a printer-like box (resolved, no adapter) and a stranger
    nothing identifies. Every slow or network-touching step is a stand-in that records its call."""
    mod = types.ModuleType("rce.adapters.fakelamp")
    mod.Adapter = FakeLamp
    monkeypatch.setitem(sys.modules, "rce.adapters.fakelamp", mod)
    monkeypatch.setitem(REGISTRY, "fakelamp", "rce.adapters.fakelamp")
    FakeLamp.answers = True
    calls: list[str] = []
    state = {"warnings": [], "scan_meta": {}, "router": False, "capture_lookups": []}

    def devices():
        found = [
            make_device(id="lamp", ip="10.0.0.2", mac="aa:00:00:00:00:02", name="Lamp", vendor="Acme", device_class="shelly",
                        label="Relay", adapter="fakelamp", adapters=["fakelamp"]),
            make_device(id="box", ip="10.0.0.3", mac="aa:00:00:00:00:03", name="Box", vendor="Boxmaker", device_class="nas",
                        label="NAS", adapter=None, adapters=[], controllable="no"),
            make_device(id="stranger", ip="10.0.0.9", mac="2a:00:00:00:00:09", name="Unknown device 9", vendor=None,
                        device_class="unknown", label="Unknown device", adapter=None, adapters=[], controllable="no"),
        ]
        if state["router"]:
            found.append(make_device(id="router", ip="10.0.0.1", mac="aa:00:00:00:00:01", name="Router", vendor="AVM",
                                     device_class="router", label="AVM FRITZ!Box", adapter="fritz", adapters=["fritz"],
                                     controllable="login", extra={"is_gateway": True}))
        return found

    def fake_scan(**kwargs):
        calls.append("scan")
        inv = Inventory()
        if state["scan_meta"].get("other_network"):
            return [], dict(state["scan_meta"])
        for dev in devices() + state.get("extra_devices", []):
            inv.merge(dev)
        inv.meta.update(network="10.0.0.0/24", gateway_mac="aa:00:00:00:00:01")
        inv.mark_seen(list(inv.devices))
        inv.save()
        return list(inv.devices.values()), {"network": "10.0.0.0/24", "duration_s": 1.0, "warnings": [], **state["scan_meta"]}

    def verdict(dev, all_ports=False):
        dev.extra["survey"] = {"verdict": "No way in found." if not dev.adapters else "Controllable now.",
                               "best": "none" if not dev.adapters else "ready", "ways": [], "all_ports": all_ports}

    def fake_survey_all(inv, include_offline=False):
        calls.append("survey_all")
        for dev in inv.devices.values():
            verdict(dev)
        inv.save()
        return {"ok": True, "devices": [], "counts": {}, "message": "", "hint": ""}

    def fake_survey_many(devs, inv, all_ports=False):
        calls.append("all_ports:" + ",".join(d.id for d in devs))
        for dev in devs:
            verdict(dev, all_ports)
        inv.save()
        return []

    def fake_survey(dev, inv, all_ports=False):
        calls.append(f"survey:{dev.id}")
        verdict(dev, all_ports)
        inv.save()
        return {}

    def fake_listen(seconds=20.0, inv=None):
        calls.append(f"listen:{int(seconds)}")
        return {"ok": True, "devices": {}, "silent": [], "unknown_senders": {}}

    def fake_capture(devs, inv, seconds=30.0, iface=None):
        calls.append(f"capture:{int(seconds)}:" + ",".join(d.id for d in devs))
        for dev in devs:
            dev.extra.setdefault("traffic", {})["capture"] = {"lookups": list(state["capture_lookups"]), "remote": [], "reading": []}
        inv.save()
        return {"ok": True, "message": "recorded"}

    def fake_collect(dev, inv, runtime=None):
        calls.append(f"abilities:{dev.id}")
        dev.extra["abilities"] = {"summary": "x", "entries": []}
        return dev.extra["abilities"]

    import bootstrap
    from rce import fritzcap, preflight, scan
    monkeypatch.setattr(preflight, "check", lambda *a, **k: list(state["warnings"]))
    monkeypatch.setattr(scan, "scan", fake_scan)
    monkeypatch.setattr(survey, "survey_all", fake_survey_all)
    monkeypatch.setattr(survey, "survey_many", fake_survey_many)
    monkeypatch.setattr(survey, "survey", fake_survey)
    monkeypatch.setattr(traffic, "listen_and_store", fake_listen)
    monkeypatch.setattr(fritzcap, "capture_and_store", fake_capture)
    monkeypatch.setattr(abilities, "collect", fake_collect)
    monkeypatch.setattr(bootstrap, "install_extras", lambda names: (calls.append("install") or list(names), []))
    return types.SimpleNamespace(calls=calls, state=state, keyring=fake_keyring)


def run_baseline(**kwargs):
    return procedure.baseline(start_remote=False, **kwargs)


def drive(world, answers: dict[str, object], limit: int = 20) -> tuple[list[str], dict]:
    """Follow `need` until the baseline is done, answering each need the way `answers` says."""
    seen: list[str] = []
    kwargs: dict[str, object] = {}
    for _ in range(limit):
        res, _code = run_baseline(**kwargs)
        kwargs = {}
        if res["done"]:
            return seen, res
        need = res["need"]
        seen.append(need["id"])
        reply = answers.get(need["id"])
        if callable(reply):
            reply = reply(need)
        kwargs = dict(reply or {})
    raise AssertionError(f"baseline did not finish: {seen}")


def answer_setup(need):
    return {"skip": need["step"]["key"]}


# ---- what "settled" means ---------------------------------------------------------------------------
def test_resolution_needs_type_maker_and_a_verdict(make_device):
    dev = make_device(device_class="unknown", vendor=None)
    assert procedure.resolution(dev) == {"state": "unresolved", "type": None, "maker": None, "way": None,
                                         "missing": ["type", "maker", "control route"]}
    dev = make_device(device_class="phone_ios", label="iPhone / iPad", vendor=None, extra={"survey": {"verdict": "No way in."}})
    assert procedure.resolution(dev)["state"] == "resolved" and procedure.resolution(dev)["maker"] == "Apple"
    dev = make_device(device_class="phone_android", label="Android phone", vendor=None, hostnames=["Galaxy-S23.lan"])
    assert procedure.maker_of(dev) == "Samsung"
    off = make_device(device_class="unknown", vendor=None)
    off.alive = False
    assert procedure.resolution(off)["state"] == "unreachable"


def test_what_was_heard_or_captured_can_settle_a_device(make_device):
    dev = make_device(device_class="iot_unknown", label="Smart device", vendor="Some Chip Co", adapters=[], adapter=None,
                      extra={"traffic": {"heard": [{"proto": "mdns", "summary": "announces _ewelink._tcp.local",
                                                    "fields": {"announces": ["_ewelink._tcp.local", "_services._dns-sd._udp.local"]}}]}})
    assert procedure.reclassify(dev) is True and dev.device_class == "ewelink" and "ewelink" in dev.adapters

    dev = make_device(device_class="unknown", vendor=None, adapters=[], adapter=None,
                      extra={"traffic": {"capture": {"lookups": ["a1.tuyaeu.com", "time.example.org"], "remote": []}}})
    assert procedure.reclassify(dev) is True and dev.device_class == "tuya"
    assert procedure.maker_of(dev) == "Tuya" and dev.reasons[0] == "calls a1.tuyaeu.com"

    dev = make_device(device_class="unknown", vendor=None, adapters=[], adapter=None)
    assert procedure.reclassify(dev) is False
    known = make_device(device_class="cast", label="Google Cast")
    assert procedure.reclassify(known) is False                          # what is known is not second-guessed


def test_what_the_user_declares_is_kept_for_good(inventory, make_device):
    dev = inventory.merge(make_device(id="thing", mac="aa:00:00:00:00:09", device_class="unknown", label="Unknown device",
                                      vendor=None, adapters=[], adapter=None, controllable="no",
                                      extra={"survey": {"verdict": "No way in."}}))
    assert procedure.declare(dev, inventory, None, None, None)["ok"] is False
    res = procedure.declare(dev, inventory, "camera", "Reolink", "Garden camera")
    assert res["ok"] and res["resolution"]["state"] == "resolved"
    assert (dev.device_class, dev.name, dev.manufacturer) == ("camera", "Garden camera", "Reolink")

    rescan = make_device(id="x", mac="aa:00:00:00:00:09", name="Unknown device 9", device_class="unknown", label="Unknown device",
                         vendor=None, adapters=[], adapter=None, controllable="no", confidence=0.0)
    merged = Inventory().merge(rescan)
    assert (merged.device_class, merged.name, merged.manufacturer) == ("camera", "Garden camera", "Reolink")

    free = inventory.merge(make_device(id="odd", mac="aa:00:00:00:00:08", device_class="unknown", vendor=None))
    procedure.declare(free, inventory, "aquarium pump", "no idea", None)
    assert free.device_class == "declared" and free.label == "aquarium pump"


# ---- Procedure A ------------------------------------------------------------------------------------
def test_baseline_runs_every_step_in_order_and_stops_only_for_the_user(world):
    seen, res = drive(world, {"identify": lambda need: procedure.declare(
        Inventory().devices["stranger"], Inventory(), "camera", "Reolink", None) and {}, "setup": answer_setup,
        "autostart": lambda need: _decide("off")})
    assert seen == ["identify", "autostart"]
    assert [p["state"] for p in res["progress"]] == ["done"] * len(procedure.BASELINE_STEPS)
    # the automatic steps, each once, in the fixed order
    assert world.calls[:5] == ["scan", "listen:30", "survey_all", "all_ports:stranger", "listen:60"]
    assert sorted(c for c in world.calls if c.startswith("abilities")) == ["abilities:box", "abilities:lamp", "abilities:stranger"]
    assert world.calls.index("listen:60") < world.calls.index("abilities:lamp")
    assert world.calls.count("scan") == 1 and world.calls.count("survey_all") == 1
    assert not any(c.startswith("capture") for c in world.calls)        # no router that records
    inv = Inventory()
    assert inv.meta["baseline"]["devices"] == 3 and "baseline_run" not in inv.meta
    assert {s["key"]: len(s["devices"]) for s in res["overview"]["sections"]} == {"controllable": 1, "not_controllable": 2}


def _decide(value: str) -> dict:
    inv = Inventory()
    inv.meta["autostart_decision"] = value                               # what `rce autostart on|off` records
    inv.save()
    return {}


def test_network_obstacle_stops_before_anything_is_scanned(world):
    world.state["warnings"] = [{"code": "vpn_route", "message": "A VPN is active.", "hint": "Disconnect it."},
                               {"code": "python_untested", "message": "x", "hint": "y"}]
    res, code = run_baseline()
    assert code == 0 and res["need"]["id"] == "network" and world.calls == []
    assert [f["code"] for f in res["need"]["findings"]] == ["vpn_route"]      # only what leaves gaps stops the run
    assert res["need"]["run_anyway"] == "rce baseline --accept-network"
    res, _ = run_baseline()
    assert res["need"]["id"] == "network"                                # asking again does not slip past it
    res, _ = run_baseline(accept_network=True)
    assert "scan" in world.calls and res["need"]["id"] != "network"


def test_another_network_saves_nothing_and_says_so(world):
    world.state["scan_meta"] = {"other_network": {"message": "different network", "hint": "rce place use <name>"}}
    res, code = run_baseline()
    assert code == 8 and res["need"]["id"] == "other_network" and "place use" in res["need"]["ask"]
    assert Inventory().devices == {}


def test_router_login_capture_and_question_come_in_that_order(world):
    world.state["router"] = True
    world.state["capture_lookups"] = ["time.example.org"]               # the capture does not settle it either

    def logged_in(need):
        world.keyring["fritz"] = {"address": "10.0.0.1", "password": "x"}
        return {}

    def named(need):
        assert need["devices"][0]["calls"] == ["time.example.org"]      # the user sees what the capture showed
        procedure.declare(Inventory().devices["stranger"], Inventory(), "camera", "Reolink", None)
        return {}
    seen, res = drive(world, {"router_login": logged_in, "capture": {"capture": True}, "identify": named,
                              "setup": answer_setup, "autostart": lambda need: _decide("on")})
    assert [s for s in seen if s != "setup"] == ["router_login", "capture", "identify", "autostart"]
    assert world.calls.count("scan") == 2                               # once more after the login, for the router's names
    order = [c.split(":")[0] for c in world.calls]
    assert order.index("all_ports") < order.index("listen", order.index("all_ports")) < order.index("capture")
    assert f"capture:{procedure.CAPTURE_SECONDS}:stranger" in world.calls
    assert res["done"] and Inventory().meta["baseline"]["router"] == "logged in"


def test_capture_settles_a_device_without_asking(world):
    world.state["router"] = True
    world.keyring["fritz"] = {"address": "10.0.0.1", "password": "x"}
    world.state["capture_lookups"] = ["a1.tuyaeu.com"]
    seen, res = drive(world, {"capture": {"capture": True}, "setup": answer_setup, "autostart": lambda need: _decide("off")})
    assert "identify" not in seen and "capture" in seen
    assert Inventory().devices["stranger"].device_class == "tuya"


def test_declined_router_login_goes_straight_to_the_question(world, monkeypatch):
    world.state["router"] = True
    offered: list[str] = []
    real_steps = procedure.onboard.build

    def with_router_login(devices, inv, **kwargs):
        # as on a computer where the router's adapter is installed: its login is an open setup step
        report = real_steps(devices, inv, **kwargs)
        report["next_steps"].append({"kind": "login", "adapter": "fritz", "text": "Log in for Router", "how": "form"})
        report["next_steps"].append({"kind": "login", "adapter": "other", "text": "Log in for Other", "how": "form"})
        return report
    monkeypatch.setattr(procedure.onboard, "build", with_router_login)

    def skip(need):
        offered.append(need["step"]["key"])
        return answer_setup(need)
    seen, _ = drive(world, {"router_login": {"no_capture": True},
                            "identify": lambda need: procedure.declare(Inventory().devices["stranger"], Inventory(), "x", "y", None) and {},
                            "setup": skip, "autostart": lambda need: _decide("off")})
    assert offered == ["login:other"]                                    # the declined router login is not asked twice
    assert [s for s in seen if s != "setup"] == ["router_login", "identify", "autostart"]
    assert not any(c.startswith("capture") for c in world.calls)


def test_a_fresh_baseline_keeps_decisions_and_declarations(world):
    drive(world, {"identify": lambda need: procedure.declare(Inventory().devices["stranger"], Inventory(), "camera", "Reolink", None) and {},
                  "setup": answer_setup, "autostart": lambda need: _decide("off")})
    world.calls.clear()
    res, _ = run_baseline(fresh=True)
    assert res["done"] and world.calls[0] == "scan"                     # everything again, nothing asked twice
    assert Inventory().meta["autostart_decision"] == "off"


# ---- Procedure B ------------------------------------------------------------------------------------
@pytest.fixture
def settled(world, monkeypatch):
    drive(world, {"identify": lambda need: procedure.declare(Inventory().devices["stranger"], Inventory(), "camera", "Reolink", None) and {},
                  "setup": answer_setup, "autostart": lambda need: _decide("off")})
    world.calls.clear()
    seen = {"alive": {"10.0.0.2": "aa:00:00:00:00:02", "10.0.0.3": "aa:00:00:00:00:03", "10.0.0.9": "2a:00:00:00:00:09"},
            "gateway": "10.0.0.1", "gateway_mac": "aa:00:00:00:00:01", "network": "10.0.0.0/24"}
    from rce import diagnose, scan
    monkeypatch.setattr(scan, "sweep", lambda: {**seen, "alive": dict(seen["alive"])})
    diagnosed: list[str] = []

    def fake_diagnose(dev, inv, adapter_name=None, runtime=None):
        diagnosed.append(dev.id)
        return {"failed_stage": "reachable", "summary": "does not answer", "next_step": f"rce do {dev.id} wake"}
    monkeypatch.setattr(diagnose, "diagnose", fake_diagnose)
    world.seen, world.diagnosed = seen, diagnosed
    return world


def test_check_without_a_baseline_says_so(world):
    res, code = procedure.check(start_remote=False)
    assert code == 9 and res["needs_baseline"] and res["need"]["run"] == "rce baseline"


def test_check_is_quiet_when_nothing_changed(settled):
    res, code = procedure.check(start_remote=False)
    assert code == 0 and res["done"] and res["tested"] == 1 and res["answered"] == 1 and res["problems"] == []
    assert res["overview"]["changes"] == {} and settled.calls == []      # no scan, no survey, nothing but the tests
    assert [s["key"] for s in res["overview"]["sections"]] == ["controllable", "not_controllable"]


def test_check_reports_what_left_and_what_came_back(settled):
    del settled.seen["alive"]["10.0.0.3"]
    res, _ = procedure.check(start_remote=False)
    assert res["overview"]["changes"] == {"no longer reachable": ["Box"]}
    assert res["overview"]["sections"][-1]["key"] == "unreachable"
    settled.seen["alive"]["10.0.0.3"] = "aa:00:00:00:00:03"
    assert procedure.check(start_remote=False)[0]["overview"]["changes"] == {"back": ["Box"]}


def test_a_control_route_that_stops_answering_is_diagnosed_once(settled):
    FakeLamp.answers = False
    res, _ = procedure.check(start_remote=False)
    assert res["answered"] == 0 and res["problems"][0]["next_step"] == "rce do lamp wake"
    assert res["overview"]["changes"] == {"control stopped answering": ["Lamp"]}
    needs = next(s for s in res["overview"]["sections"] if s["key"] == "needs_step")
    assert "does not answer" in needs["devices"][0]["detail"]            # not shown as controllable any more
    res, _ = procedure.check(start_remote=False)
    assert settled.diagnosed == ["lamp"] and res["problems"][0]["known_since_last_time"] is True
    assert res["overview"]["changes"] == {}
    FakeLamp.answers = True
    res, _ = procedure.check(start_remote=False)
    assert res["problems"] == [] and res["overview"]["sections"][0]["key"] == "controllable"


def test_a_new_device_gets_the_thorough_look_at_once(settled, make_device):
    settled.seen["alive"]["10.0.0.20"] = "aa:00:00:00:00:20"
    settled.state["extra_devices"] = [make_device(id="speaker", ip="10.0.0.20", mac="aa:00:00:00:00:20", name="Speaker",
                                                  vendor="Bose", device_class="speaker", label="Network speaker",
                                                  adapter=None, adapters=[], controllable="no")]
    res, _ = procedure.check(start_remote=False)
    assert res["done"] and res["overview"]["changes"] == {"new": ["Speaker"]}
    assert settled.calls == ["scan", "survey:speaker", "abilities:speaker"]      # only the new one, nothing else again


def test_a_new_device_nobody_can_identify_is_asked_about(settled, make_device):
    settled.seen["alive"]["10.0.0.21"] = "2a:00:00:00:00:21"
    settled.state["extra_devices"] = [make_device(id="ghost", ip="10.0.0.21", mac="2a:00:00:00:00:21", name="Unknown device 21",
                                                  vendor=None, device_class="unknown", label="Unknown device",
                                                  adapter=None, adapters=[], controllable="no")]
    res, _ = procedure.check(start_remote=False)
    assert res["done"] is False and res["need"]["id"] == "identify" and res["need"]["run"] == "rce check"
    assert [d["id"] for d in res["need"]["devices"]] == ["ghost"]
    assert "all_ports:ghost" in settled.calls and "listen:60" in settled.calls
    procedure.declare(Inventory().devices["ghost"], Inventory(), "e-reader", "Kobo", None)
    settled.calls.clear()
    res, _ = procedure.check(start_remote=False)
    assert res["done"] and res["overview"]["changes"] == {"new": ["Unknown device 21"]}
    assert "scan" not in settled.calls                                   # the run goes on where it stopped


def test_check_in_another_network_touches_nothing(settled):
    settled.seen["gateway_mac"] = "bb:00:00:00:00:01"
    res, code = procedure.check(start_remote=False)
    assert code == 8 and res["other_network"] and "place use" in res["need"]["ask"]
    assert all(d.alive for d in Inventory().devices.values())            # the home picture is as it was


# ---- the overview -----------------------------------------------------------------------------------
def test_overview_has_fixed_sections_in_fixed_order(inventory, make_device):
    off = make_device(id="off", mac="aa:00:00:00:00:31", name="Off thing", device_class="nas", label="NAS", vendor="X",
                      adapters=[], adapter=None, extra={"survey": {"verdict": "v"}})
    off.alive = False
    for dev in (
        off,
        make_device(id="open", mac="aa:00:00:00:00:32", name="Open thing", device_class="unknown", vendor=None, adapters=[], adapter=None),
        make_device(id="printer", mac="aa:00:00:00:00:33", name="Printer", device_class="printer", label="Network printer",
                    vendor="Seiko Epson", adapters=[], adapter=None, extra={"survey": {"verdict": "readable", "best": "readable"}}),
        make_device(id="bell", mac="aa:00:00:00:00:34", name="Bell", device_class="ring", label="Ring doorbell", vendor="Ring",
                    adapters=[], adapter=None, note="Ring has no local API.", extra={"survey": {"verdict": "No way in found.", "best": "none"}}),
        make_device(id="plug", mac="aa:00:00:00:00:35", name="Plug", device_class="tuya", label="Tuya device", vendor="Tuya",
                    adapters=[], adapter=None, note="note", extra={"survey": {"verdict": "Needs a key.", "best": "needs_key"}}),
    ):
        inventory.merge(dev)
    inventory.meta["network"] = "10.0.0.0/24"
    view = procedure.overview(inventory, {"new": ["Bell"], "back": []}, {"urls": ["http://10.0.0.5:8765/?token=t"]})
    assert [s["key"] for s in view["sections"]] == ["readings", "not_controllable", "unresolved", "unreachable"]
    reasons = {d["name"]: d["detail"] for d in view["sections"][1]["devices"]}
    assert reasons == {"Bell": "Ring has no local API.", "Plug": "Needs a key."}   # the class's reason, or the survey's verdict
    assert view["changes"] == {"new": ["Bell"]} and view["devices"] == 5
    lines = view["text"].splitlines()
    assert lines[0].startswith("Network 10.0.0.0/24") and lines[-1] == "Phone remote: http://10.0.0.5:8765/?token=t"
    titles = [ln for ln in lines if re.match(r"^[A-Z].* \(\d+\)$", ln)]
    assert titles == ["Readable values (1)", "Not controllable (2)", "Not identified (1)", "Not reachable (1)"]
    assert procedure.overview(inventory)["text"].splitlines()[-1] == "Phone remote: not running"


# ---- autostart --------------------------------------------------------------------------------------
def test_autostart_records_the_decision_and_names_the_way_back(tmp_path, monkeypatch):
    from rce import serve
    target = tmp_path / "rce-remote.vbs"
    monkeypatch.setattr(serve, "autostart_path", lambda: target)
    monkeypatch.setattr(serve, "install_autostart", lambda: (target.write_text("x"), {"ok": True, "installed": str(target)})[1])
    monkeypatch.setattr(serve, "uninstall_autostart",
                        lambda: {"ok": True, "removed": str(target) if target.exists() and not target.unlink() else None})
    monkeypatch.setattr(serve, "is_running", lambda cfg: False)
    assert procedure.autostart("status")["autostart"] is False
    on = procedure.autostart("on")
    assert on["autostart"] and on["remove_with"] == "rce autostart off" and str(target) in on["message"]
    assert Inventory().meta["autostart_decision"] == "on" and procedure.autostart("status")["autostart"] is True
    off = procedure.autostart("off")
    assert off["autostart"] is False and "removed" in off["message"].lower() and not target.exists()
    assert Inventory().meta["autostart_decision"] == "off"
    assert procedure.autostart("off")["message"].startswith("The phone remote does not start by itself")
    assert procedure.autostart("sideways")["ok"] is False


# ---- the quick sweep --------------------------------------------------------------------------------
def test_arp_sweep_counts_everything_the_os_has_not_given_up_on(monkeypatch):
    import asyncio
    import ipaddress
    from rce import netinfo
    from rce.discovery import arp_sweep, arp_table
    ctx = netinfo.NetContext("127.0.0.5", ipaddress.ip_network("127.0.0.0/29"), "127.0.0.1", "lo")
    monkeypatch.setattr(arp_table, "read", lambda: {"127.0.0.1": "aa:00:00:00:00:01", "127.0.0.2": "aa:00:00:00:00:02",
                                                    "127.0.0.3": "aa:00:00:00:00:03", "10.9.9.9": "aa:00:00:00:00:99"})
    monkeypatch.setattr(arp_table, "states", lambda: {"127.0.0.1": "reachable", "127.0.0.2": "stale", "127.0.0.3": "unreachable"})
    assert asyncio.run(arp_sweep.run(ctx, settle=0.01)) == {"127.0.0.1": "aa:00:00:00:00:01", "127.0.0.2": "aa:00:00:00:00:02"}
    monkeypatch.setattr(arp_table, "states", lambda: {})                 # an OS that reports no state: the table decides
    assert set(asyncio.run(arp_sweep.run(ctx, settle=0.01))) == {"127.0.0.1", "127.0.0.2", "127.0.0.3"}


# ---- the skill says what the code does --------------------------------------------------------------
def test_skill_names_every_stop_the_procedure_can_make():
    skill_dir = Path(procedure.__file__).resolve().parents[2]
    text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    source = Path(procedure.__file__).read_text(encoding="utf-8")
    stops = set(re.findall(r'"id": "(\w+)"', source)) - {"baseline"}
    assert stops == {"network", "other_network", "router_login", "capture", "identify", "setup", "autostart"}
    for stop in stops:
        assert f"`{stop}`" in text, f"SKILL.md does not say what to do when the procedure stops at '{stop}'"
    assert "python scripts/rce.py check" in text.split("### Procedure A")[0]      # the one way every call starts
    for _key, title in procedure.SECTIONS:
        assert title.split(",")[0] in text, f"SKILL.md does not list the overview section '{title}'"


def test_the_full_scan_skill_is_a_valid_skill_next_to_rce():
    repo = Path(procedure.__file__).resolve().parents[3]
    text = (repo / "rce-full" / "SKILL.md").read_text(encoding="utf-8")
    block = text.split("---")[1]
    assert re.search(r"^name: rce-full$", block, re.M)
    desc = " ".join(line.strip() for line in re.search(r"^description: >\n((?:  .*\n)+)", block, re.M).group(1).splitlines())
    assert len(desc) <= 1024 and "Use when" in desc and "/rce-full" in desc
    assert "python scripts/rce.py baseline --fresh" in text and "../rce/SKILL.md" in text
    for script in ("install.ps1", "install.sh"):
        assert "rce-full" in (repo / script).read_text(encoding="utf-8"), f"{script} does not install the second skill"
