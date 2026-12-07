"""Device metadata (name/room/favourite/hidden), scenes, and the static files of the phone remote."""
from __future__ import annotations

import json
import types

import pytest

from rce import api, scenes, userdata
from test_api_serve import FakeTv, _req, fake_registry, server, tv  # noqa: F401  (fixtures)


@pytest.fixture
def lamp(inventory, make_device, fake_registry):
    dev = make_device(id="lamp", name="Lamp", mac="aa:aa:aa:aa:aa:12", ip="10.0.0.12", device_class="shelly",
                      label="Shelly", adapter="faketv", adapters=["faketv"], controllable="yes")
    inventory.merge(dev)
    inventory.mark_seen(["tv", "lamp"])
    inventory.save()
    return dev


# ---- userdata ---------------------------------------------------------------------------
def test_set_meta_stores_everything_and_persists(inventory, tv):
    res = userdata.set_meta(inventory, tv, {"name": "  Big TV ", "room": "Living room", "favorite": True, "hidden": False})
    assert res["ok"] and res["device"]["name"] == "Big TV" and res["device"]["room"] == "Living room"
    assert res["device"]["favorite"] is True and res["device"]["hidden"] is False
    from rce.inventory import Inventory
    again = Inventory().devices["tv"]
    assert again.name == "Big TV" and again.extra["user_name"] == "Big TV" and again.extra["favorite"] is True
    assert again.extra["room"] == "Living room"


def test_set_meta_empty_name_restores_automatic_name(inventory, tv):
    userdata.set_meta(inventory, tv, {"name": "Big TV"})
    res = userdata.set_meta(inventory, tv, {"name": ""})
    assert res["ok"] and res["device"]["name"] == "Living room TV"
    assert "user_name" not in tv.extra


def test_set_meta_room_cleared_with_null_or_empty(inventory, tv):
    userdata.set_meta(inventory, tv, {"room": "Kitchen"})
    assert userdata.set_meta(inventory, tv, {"room": None})["device"]["room"] is None
    userdata.set_meta(inventory, tv, {"room": "Kitchen"})
    assert userdata.set_meta(inventory, tv, {"room": ""})["device"]["room"] is None


@pytest.mark.parametrize("body", [
    {"name": "x" * 41}, {"room": "y" * 41}, {"name": 5}, {"room": ["a"]}, {"name": "bad\x07name"},
    {"room": "line\nbreak"}, {"favorite": "yes"}, {"hidden": 1}, {},
])
def test_set_meta_rejects_bad_input(inventory, tv, body):
    res = userdata.set_meta(inventory, tv, body)
    assert res["ok"] is False and res["message"]
    assert tv.name == "Living room TV"


def test_meta_survives_a_rescan_merge(inventory, tv, make_device):
    userdata.set_meta(inventory, tv, {"name": "Big TV", "favorite": True, "room": "Den"})
    fresh = make_device(id="tv", name="Living room TV", device_class="vestel_tv", label="Vestel TV",
                        adapter="faketv", adapters=["faketv"], controllable="yes")
    merged = inventory.merge(fresh)
    assert merged.name == "Big TV" and merged.extra["favorite"] is True and merged.extra["room"] == "Den"


# ---- scenes: storage and validation ----------------------------------------------------------
def test_save_and_list_scene(inventory, tv, lamp, isolated_home):
    res = scenes.save("Movie night", [{"device": "lamp", "action": "power"}, {"wait": 2},
                                      {"device": "tv", "action": "volume", "args": [15]}], inventory)
    assert res["ok"] and res["scene"]["id"] == "movie-night"
    assert res["scene"]["steps"] == [{"device": "lamp", "action": "power", "args": []}, {"wait": 2},
                                     {"device": "tv", "action": "volume", "args": ["15"]}]
    stored = json.loads((isolated_home / "scenes.json").read_text(encoding="utf-8"))
    assert stored["scenes"][0]["name"] == "Movie night"
    assert [s["id"] for s in scenes.list_scenes()] == ["movie-night"]
    assert scenes.get("movie-night")["name"] == "Movie night"


def test_save_same_name_overwrites_and_id_update_renames(inventory, tv):
    scenes.save("Evening", [{"device": "tv", "action": "power"}], inventory)
    scenes.save("Evening", [{"device": "tv", "action": "status"}], inventory)
    assert len(scenes.list_scenes()) == 1 and scenes.list_scenes()[0]["steps"][0]["action"] == "status"
    res = scenes.save("Late evening", [{"device": "tv", "action": "power"}], inventory, scene_id="evening")
    assert res["scene"]["id"] == "evening" and scenes.list_scenes()[0]["name"] == "Late evening"


def test_slug_handles_umlauts_and_symbols():
    assert scenes.slug("Gute Nacht!") == "gute-nacht"
    assert scenes.slug("Über Größe") == "ueber-groesse"
    assert scenes.slug("!!!") == "scene"


@pytest.mark.parametrize("name", ["", "   ", "n" * 41, None, 5])
def test_save_rejects_bad_names(inventory, tv, name):
    res = scenes.save(name, [{"device": "tv", "action": "power"}], inventory)
    assert res["ok"] is False and "name" in res["message"]


@pytest.mark.parametrize("steps,fragment", [
    ([], "1 to 20"), ("nope", "1 to 20"), ([{"device": "tv", "action": "power"}] * 21, "1 to 20"),
    ([{"wait": 0.1}], "wait"), ([{"wait": 61}], "wait"), ([{"wait": True}], "wait"), ([{"wait": "5"}], "wait"),
    ([{"device": "ghost", "action": "power"}], "unknown device"),
    ([{"device": "tv", "action": "fly"}], "no action"),
    ([{"device": "tv"}], "needs a device and an action"), (["tv power"], "expected an object"),
    ([{"device": "tv", "action": "power", "args": "x"}], "args"),
])
def test_save_rejects_bad_steps(inventory, tv, steps, fragment):
    res = scenes.save("Bad", steps, inventory)
    assert res["ok"] is False and fragment in res["message"]
    assert scenes.list_scenes() == []


def test_confirm_first_actions_are_refused(inventory, tv):
    res = scenes.save("Danger", [{"device": "tv", "action": "shutdown"}], inventory)
    assert res["ok"] is False and "cannot contain confirm-first actions" in res["message"] and res["hint"]
    assert scenes.list_scenes() == []


def test_wait_bounds_are_inclusive(inventory, tv):
    assert scenes.save("Edges", [{"wait": 0.5}, {"wait": 60}], inventory)["ok"]


def test_delete_scene(inventory, tv):
    scenes.save("Evening", [{"device": "tv", "action": "power"}], inventory)
    assert scenes.delete("evening") == {"ok": True, "deleted": "evening"}
    assert scenes.list_scenes() == []
    assert scenes.delete("evening")["ok"] is False


def test_corrupt_scene_file_is_treated_as_empty(isolated_home):
    (isolated_home / "scenes.json").write_text("{not json", encoding="utf-8")
    assert scenes.list_scenes() == []


def test_storage_path_follows_the_test_home(isolated_home, inventory, tv):
    scenes.save("Home check", [{"device": "tv", "action": "power"}], inventory)
    assert (isolated_home / "scenes.json").exists()


# ---- scenes: running -------------------------------------------------------------------------------
def test_run_in_order_honours_waits(inventory, tv, lamp, monkeypatch):
    slept, calls = [], []
    monkeypatch.setattr(scenes.time, "sleep", lambda s: slept.append(s))
    scenes.save("Go", [{"device": "lamp", "action": "power"}, {"wait": 20}, {"device": "tv", "action": "volume", "args": ["9"]}], inventory)

    def runner(dev, action, args):
        calls.append((dev.id, action, args))
        return {"ok": True, "message": "fine"}
    res = scenes.run("go", inventory, runner)
    assert res["ok"] and res["scene"] == "Go"
    assert calls == [("lamp", "power", []), ("tv", "volume", ["9"])]
    assert slept == [20.0]
    assert [r["step"] for r in res["results"]] == [1, 2, 3] and res["results"][1]["wait"] == 20


def test_failed_step_does_not_stop_the_run(inventory, tv, lamp, monkeypatch):
    monkeypatch.setattr(scenes.time, "sleep", lambda s: None)
    scenes.save("Go", [{"device": "lamp", "action": "power"}, {"device": "tv", "action": "power"}], inventory)
    seen = []

    def runner(dev, action, args):
        seen.append(dev.id)
        return {"ok": dev.id != "lamp", "message": "offline" if dev.id == "lamp" else "ok", "hint": "wake it"}
    res = scenes.run("go", inventory, runner)
    assert seen == ["lamp", "tv"] and res["ok"] is False
    assert res["results"][0]["ok"] is False and "offline" in res["results"][0]["message"] and "wake it" in res["results"][0]["message"]
    assert res["results"][1]["ok"] is True


def test_runner_exception_becomes_failed_step(inventory, tv, monkeypatch):
    scenes.save("Go", [{"device": "tv", "action": "power"}], inventory)

    def runner(dev, action, args):
        raise RuntimeError("boom")
    res = scenes.run("go", inventory, runner)
    assert res["ok"] is False and "boom" in res["results"][0]["message"]


def test_device_removed_after_saving_is_a_failed_step(inventory, tv, lamp):
    scenes.save("Go", [{"device": "lamp", "action": "power"}, {"device": "tv", "action": "power"}], inventory)
    del inventory.devices["lamp"]
    ran = []
    res = scenes.run("go", inventory, lambda dev, a, args: ran.append(dev.id) or {"ok": True, "message": "ok"})
    assert ran == ["tv"]
    assert res["results"][0]["ok"] is False and "no longer exists" in res["results"][0]["message"]
    assert res["ok"] is False


def test_run_unknown_scene(inventory):
    res = scenes.run("ghost", inventory, lambda *a: {"ok": True})
    assert res["ok"] is False and "unknown scene" in res["message"]


# ---- scenes: CLI ------------------------------------------------------------------------------------------
class FakeOut:
    def __init__(self):
        self.calls = []

    def __call__(self, payload, human=None):
        self.calls.append((payload, human))


def _args(verb, name=None, steps=()):
    return types.SimpleNamespace(verb=verb, name=name, steps=list(steps))


def test_cli_save_list_show_run_delete(inventory, tv, lamp, monkeypatch):
    monkeypatch.setattr(scenes.time, "sleep", lambda s: None)
    out = FakeOut()
    assert scenes.cli(_args("list"), out) == 0 and out.calls[-1][0]["scenes"] == []
    assert "rce scene save" in out.calls[-1][1]
    assert scenes.cli(_args("save", "Movie night", ["lamp power", "wait 3", "tv volume 12"]), out) == 0
    assert out.calls[-1][0]["scene"]["steps"][1] == {"wait": 3.0}
    assert scenes.cli(_args("list"), out) == 0 and out.calls[-1][0]["scenes"][0]["id"] == "movie-night"
    assert scenes.cli(_args("show", "movie night"), out) == 0 and "tv volume 12" in out.calls[-1][1]
    assert scenes.cli(_args("run", "movie-night"), out) == 0
    assert out.calls[-1][0]["ok"] is True
    assert FakeTv.calls == [("power", []), ("volume", ["12"])]
    assert scenes.cli(_args("delete", "Movie night"), out) == 0
    assert scenes.list_scenes() == []


def test_cli_errors(inventory, tv):
    out = FakeOut()
    assert scenes.cli(_args("run", "ghost"), out) == 2 and out.calls[-1][0]["ok"] is False
    assert scenes.cli(_args("save"), out) == 2
    assert scenes.cli(_args("save", "Bad", ["tv shutdown"]), out) == 1
    assert "confirm-first" in out.calls[-1][0]["message"]
    assert scenes.cli(_args("save", "Bad2", ["ghost power"]), out) == 1
    assert scenes.cli(_args("save", "Bad3", ["wait abc"]), out) == 1
    assert scenes.cli(_args("save", "Bad4", ["tv"]), out) == 1


# ---- endpoints ----------------------------------------------------------------------------------------------------
def test_meta_endpoint(server):
    status, res = _req(server, "POST", "/api/devices/tv/meta", {"name": "Big TV", "room": "Den", "favorite": True})
    assert status == 200 and res["ok"] and res["device"]["name"] == "Big TV" and res["device"]["favorite"] is True
    status, data = _req(server, "GET", "/api/devices?live=0")
    assert data["devices"][0]["name"] == "Big TV" and data["devices"][0]["room"] == "Den"
    status, res = _req(server, "POST", "/api/devices/tv/meta", {"name": "x" * 99})
    assert status == 400 and res["ok"] is False
    status, res = _req(server, "POST", "/api/devices/ghost/meta", {"name": "a"})
    assert status == 404
    status, res = _req(server, "POST", "/api/devices/tv/meta", {"name": "a"}, token=None)
    assert status == 401


def test_scene_endpoints(server):
    status, data = _req(server, "GET", "/api/scenes")
    assert status == 200 and data["scenes"] == []
    status, res = _req(server, "POST", "/api/scenes", {"name": "Louder", "steps": [{"device": "tv", "action": "volume", "args": ["25"]}]})
    assert status == 200 and res["scene"]["id"] == "louder"
    status, res = _req(server, "POST", "/api/scenes", {"name": "Danger", "steps": [{"device": "tv", "action": "shutdown"}]})
    assert status == 400 and "confirm-first" in res["message"]
    status, data = _req(server, "GET", "/api/scenes")
    assert [s["id"] for s in data["scenes"]] == ["louder"]
    status, res = _req(server, "POST", "/api/scenes/louder/run", {})
    assert status == 200 and res["ok"] and res["results"][0]["ok"] is True
    assert FakeTv.calls[-1] == ("volume", ["25"])
    status, res = _req(server, "POST", "/api/scenes/ghost/run", {})
    assert status == 400 and res["ok"] is False
    status, res = _req(server, "POST", "/api/scenes/louder/delete", {})
    assert status == 200 and res["ok"]
    status, data = _req(server, "GET", "/api/scenes")
    assert data["scenes"] == []
    status, res = _req(server, "GET", "/api/scenes", token=None)
    assert status == 401


def test_static_files_are_served_without_token(server):
    from rce.serve import STATIC_FILES
    import http.client
    for name, ctype in STATIC_FILES.items():
        conn = http.client.HTTPConnection("127.0.0.1", server, timeout=5)
        conn.request("GET", "/" + name)
        r = conn.getresponse()
        body = r.read()
        assert r.status == 200, name
        assert r.getheader("Content-Type") == ctype, name
        assert body
        if name.endswith(".png"):
            assert body.startswith(b"\x89PNG\r\n\x1a\n"), name
    manifest = _req(server, "GET", "/manifest.webmanifest", token=None)[1]
    assert manifest["short_name"] == "Remote" and manifest["display"] == "standalone" and manifest["start_url"] == "/"
    assert {i["src"] for i in manifest["icons"]} >= {"icon-192.png", "icon-512.png"}


def test_png_dimensions():
    import struct
    from pathlib import Path
    web = Path(api.__file__).parent / "web"
    for name, size in (("icon-192.png", 192), ("icon-512.png", 512), ("apple-touch-icon.png", 180)):
        data = (web / name).read_bytes()
        assert struct.unpack(">II", data[16:24]) == (size, size), name


def test_page_links_manifest_and_icons(server):
    status, raw = _req(server, "GET", "/", token=None)
    for needle in (b'rel="manifest"', b"apple-touch-icon", b'name="theme-color"'):
        assert needle in raw
