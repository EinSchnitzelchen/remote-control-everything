"""Scenes: named sequences of device actions ("movie night" = lights off, TV on, launch Netflix).

Stored in one JSON file, <RCE_HOME>/scenes.json:
    {"scenes": [{"id": "movie-night", "name": "Movie night",
                 "steps": [{"device": "lamp", "action": "off", "args": []}, {"wait": 20},
                           {"device": "tv", "action": "launch", "args": ["netflix"]}]}]}
Actions flagged confirm-first can never be part of a scene: nobody is there to confirm them.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable

MAX_STEPS = 20
MAX_NAME = 40
WAIT_MIN, WAIT_MAX = 0.5, 60.0


def _file() -> Path:
    from . import inventory as inv_mod      # resolved at call time (test isolation)
    return Path(inv_mod.RCE_HOME) / "scenes.json"


def _load() -> list[dict[str, Any]]:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
        scenes = data.get("scenes", [])
        return [s for s in scenes if isinstance(s, dict) and s.get("id")]
    except Exception:
        return []


def _store(scenes: list[dict[str, Any]]) -> None:
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"scenes": scenes}, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def slug(name: str) -> str:
    s = name.lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        s = s.replace(a, b)
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:40].strip("-") or "scene"


def list_scenes() -> list[dict[str, Any]]:
    return _load()


def get(scene_id: str) -> dict[str, Any] | None:
    return next((s for s in _load() if s["id"] == scene_id), None)


def _find(ref: str) -> dict[str, Any] | None:
    """By id, or by name (case-insensitive) for the CLI."""
    ref = (ref or "").strip()
    scenes = _load()
    for s in scenes:
        if s["id"] == ref:
            return s
    low = ref.lower()
    return next((s for s in scenes if s["name"].lower() == low or s["id"] == slug(ref)), None)


def _fail(message: str, hint: str | None = None) -> dict[str, Any]:
    res: dict[str, Any] = {"ok": False, "message": message}
    if hint:
        res["hint"] = hint
    return res


def _actions_of(dev, inv) -> dict[str, bool]:
    """action name -> confirm flag (True if any adapter flags it), across the device's adapters."""
    from .adapters import load
    found: dict[str, bool] = {}
    for name in dev.adapters:
        try:
            inst = load(name)(dev, inv)
            for act in inst.capabilities():
                found[act.name] = found.get(act.name, False) or bool(act.confirm)
        except Exception:
            continue
    return found


def _validate_steps(steps: Any, inv) -> tuple[list[dict[str, Any]] | None, dict[str, Any] | None]:
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        return None, _fail(f"a scene needs 1 to {MAX_STEPS} steps")
    clean: list[dict[str, Any]] = []
    for i, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            return None, _fail(f"step {i}: expected an object")
        if "wait" in step:
            w = step["wait"]
            if isinstance(w, bool) or not isinstance(w, (int, float)) or not WAIT_MIN <= w <= WAIT_MAX:
                return None, _fail(f"step {i}: wait must be between {WAIT_MIN} and {WAIT_MAX:g} seconds")
            clean.append({"wait": w})
            continue
        ref, action = step.get("device"), step.get("action")
        if not isinstance(ref, str) or not ref.strip() or not isinstance(action, str) or not action.strip():
            return None, _fail(f"step {i}: needs a device and an action")
        dev = inv.resolve(ref.strip())
        if dev is None:
            return None, _fail(f"step {i}: unknown device '{ref}'", "rce list")
        args = step.get("args") or []
        if not isinstance(args, list):
            return None, _fail(f"step {i}: args must be a list")
        available = _actions_of(dev, inv)
        action = action.strip()
        if action not in available:
            return None, _fail(f"step {i}: {dev.id} has no action '{action}'", f"rce capabilities {dev.id}")
        if available[action]:
            return None, _fail(f"step {i}: scenes cannot contain confirm-first actions ('{action}' on {dev.id})",
                               "run it from the remote and confirm it there")
        clean.append({"device": dev.id, "action": action, "args": [str(a) for a in args]})
    return clean, None


def save(name: Any, steps: Any, inv, scene_id: str | None = None) -> dict[str, Any]:
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= MAX_NAME:
        return _fail(f"the name needs 1 to {MAX_NAME} characters")
    name = name.strip()
    clean, err = _validate_steps(steps, inv)
    if err:
        return err
    scenes = _load()
    sid = scene_id if isinstance(scene_id, str) and any(s["id"] == scene_id for s in scenes) else slug(name)
    scene = {"id": sid, "name": name, "steps": clean}
    for i, s in enumerate(scenes):
        if s["id"] == sid:
            scenes[i] = scene
            break
    else:
        scenes.append(scene)
    _store(scenes)
    return {"ok": True, "scene": scene}


def delete(scene_id: str) -> dict[str, Any]:
    scenes = _load()
    kept = [s for s in scenes if s["id"] != scene_id]
    if len(kept) == len(scenes):
        return _fail(f"unknown scene '{scene_id}'", "rce scene list")
    _store(kept)
    return {"ok": True, "deleted": scene_id}


def run(scene_id: str, inv, runner: Callable[[Any, str, list[str]], dict[str, Any]]) -> dict[str, Any]:
    scene = get(scene_id)
    if scene is None:
        return _fail(f"unknown scene '{scene_id}'", "rce scene list")
    results: list[dict[str, Any]] = []
    for i, step in enumerate(scene["steps"], 1):
        if "wait" in step:
            time.sleep(float(step["wait"]))
            results.append({"step": i, "wait": step["wait"], "ok": True, "message": f"waited {step['wait']:g} s"})
            continue
        row: dict[str, Any] = {"step": i, "device": step["device"], "action": step["action"]}
        dev = inv.resolve(step["device"])
        if dev is None:
            results.append({**row, "ok": False, "message": f"device '{step['device']}' no longer exists"})
            continue
        try:
            payload = runner(dev, step["action"], list(step.get("args") or []))
            ok = bool(payload.get("ok"))
            msg = payload.get("message") or ""
            if not ok and payload.get("hint"):
                msg = f"{msg} ({payload['hint']})" if msg else str(payload["hint"])
        except Exception as exc:
            ok, msg = False, f"{type(exc).__name__}: {exc}"
        results.append({**row, "ok": ok, "message": msg})
    return {"ok": all(r["ok"] for r in results), "scene": scene["name"], "results": results}


# ---- CLI: rce scene list|save|run|show|delete --------------------------------------------
def _parse_cli_step(text: str) -> dict[str, Any]:
    parts = text.split()
    if parts and parts[0].lower() == "wait":
        try:
            return {"wait": float(parts[1])}
        except (IndexError, ValueError):
            return {"wait": -1}
    if len(parts) < 2:
        return {"device": text, "action": ""}
    return {"device": parts[0], "action": parts[1], "args": parts[2:]}


def _describe(step: dict[str, Any]) -> str:
    if "wait" in step:
        return f"wait {step['wait']:g}"
    return " ".join([step["device"], step["action"], *step.get("args", [])])


def cli(args, out) -> int:
    from . import api
    from .inventory import Inventory
    verb, name = args.verb, getattr(args, "name", None)
    if verb == "list":
        scenes = list_scenes()
        text = "\n".join(f"{s['id']}: {s['name']} ({len(s['steps'])} steps)" for s in scenes) or \
            'No scenes yet. Create one with: rce scene save "Movie night" "lamp off" "wait 5" "tv launch netflix"'
        out({"ok": True, "scenes": scenes}, text)
        return 0
    if not name:
        out(_fail("a scene name is required", f"rce scene {verb} <name>"), f"rce scene {verb} needs a name")
        return 2
    if verb == "save":
        inv = Inventory()
        res = save(name, [_parse_cli_step(s) for s in (getattr(args, "steps", None) or [])], inv)
        out(res, f"Saved scene '{res['scene']['name']}' ({len(res['scene']['steps'])} steps)" if res["ok"]
            else res["message"] + (f" ({res['hint']})" if res.get("hint") else ""))
        return 0 if res["ok"] else 1
    scene = _find(name)
    if scene is None:
        out(_fail(f"unknown scene '{name}'", "rce scene list"), f"No scene named '{name}'.")
        return 2
    if verb == "show":
        out({"ok": True, "scene": scene}, f"{scene['name']}:\n" + "\n".join(f"  {_describe(s)}" for s in scene["steps"]))
        return 0
    if verb == "delete":
        res = delete(scene["id"])
        out(res, f"Deleted scene '{scene['name']}'" if res["ok"] else res["message"])
        return 0 if res["ok"] else 1
    inv = Inventory()

    def runner(dev, action, a):
        payload, _ = api.run_action(dev, inv, action, a)
        return payload
    res = run(scene["id"], inv, runner)
    lines = [f"{'ok' if r['ok'] else 'FAIL'}: {r.get('device', 'wait')} {r.get('action', '')} {r['message']}".replace("  ", " ")
             for r in res.get("results", [])]
    out(res, "\n".join(lines) or res.get("message", ""))
    return 0 if res["ok"] else 1
