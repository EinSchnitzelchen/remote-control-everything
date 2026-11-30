"""API contracts: every adapter declares which library symbols it relies on, and how it calls them.

Mocks prove an adapter agrees with itself. A contract is checked against the library that is
actually installed, by introspection, so a renamed method, a changed parameter or a function
that became async shows up as a failed check instead of a crash at the user's device.
`rce doctor --deep` runs the same checks on the user's machine.

Entry syntax (one string per symbol):

    pkg.module:Class.method                     the attribute exists
    pkg.module:Class.method()                   callable with no arguments
    pkg.module:Class.method(_, _, timeout)      callable with 2 positional args and keyword `timeout`
    await pkg.module:Class.method(_)            ... and it is a coroutine function (must be awaited)
    pkg.module:Class.attr  #instance            attribute set on instances (in __init__), not on the class

`_` stands for one positional argument. A callable written with parentheses but without `await`
must NOT be a coroutine function. Classes are checked against their constructor.
"""
from __future__ import annotations

import importlib
import inspect
import re
import types
from dataclasses import dataclass

_ENTRY = re.compile(
    r"^(?P<await>await\s+)?(?P<module>[A-Za-z_][\w.]*):(?P<path>[A-Za-z_][\w.]*)"
    r"(?:\((?P<params>[^)]*)\))?\s*(?P<instance>#instance)?\s*$")

_ABSENT = object()
OK, MISSING, UNVERIFIABLE, NOT_INSTALLED, BAD_ENTRY = "ok", "missing", "unverifiable", "not_installed", "bad_entry"


@dataclass
class Check:
    entry: str
    status: str
    detail: str = ""

    @property
    def failed(self) -> bool:
        return self.status in (MISSING, BAD_ENTRY)


def _instance_attribute(cls: type, name: str) -> bool:
    """Is `name` plausibly an attribute of instances of cls (annotation, slot, field, self.name = ...)?"""
    for klass in inspect.getmro(cls):
        if name in getattr(klass, "__annotations__", {}):
            return True
        slots = getattr(klass, "__slots__", ())
        if isinstance(slots, str):
            slots = (slots,)
        if name in slots:
            return True
        if name in getattr(klass, "__dataclass_fields__", {}) or name in getattr(klass, "model_fields", {}):
            return True
        try:
            src = inspect.getsource(klass)
        except (OSError, TypeError):
            continue
        # plain, annotated or tuple-unpacking assignment:
        #   self.a = ...   self.a: int = ...   self.a, self.b = ...
        target = (rf"(?:self\.\w+\s*,\s*)*self\.{re.escape(name)}\b\s*"
                  rf"(?:,\s*self\.\w+\s*)*(?::[^=\n]+)?=(?!=)")
        if re.search(target, src):
            return True
    return False


def check_entry(entry: str) -> Check:
    m = _ENTRY.match(entry.strip())
    if not m:
        return Check(entry, BAD_ENTRY, "does not match 'module:path(params)'")
    try:
        obj = importlib.import_module(m["module"])
    except ImportError as exc:
        root = m["module"].split(".")[0]
        try:
            importlib.import_module(root)
        except ImportError:
            return Check(entry, NOT_INSTALLED, f"package '{root}' is not installed")
        return Check(entry, MISSING, f"module {m['module']} cannot be imported: {exc}")
    except Exception as exc:  # library raises on import (broken install, incompatible deps)
        return Check(entry, MISSING, f"import of {m['module']} failed: {type(exc).__name__}: {exc}")

    parent = None
    parts = m["path"].split(".")
    for i, part in enumerate(parts):
        parent = obj
        if hasattr(obj, part):
            obj = getattr(obj, part)
            continue
        static = inspect.getattr_static(obj, part, _ABSENT)
        if static is not _ABSENT:            # e.g. a descriptor whose __get__ only works on instances
            obj = static
            continue
        last = i == len(parts) - 1
        if last and inspect.isclass(parent) and _instance_attribute(parent, part):
            return Check(entry, OK, "instance attribute")
        where = f"{m['module']}:{'.'.join(parts[:i])}" if i else m["module"]
        return Check(entry, MISSING, f"'{part}' not found on {where}")

    if m["instance"] and m["params"] is None:
        return Check(entry, OK)
    if m["params"] is None:
        if m["await"]:
            return Check(entry, BAD_ENTRY, "'await' needs a call: add parentheses")
        return Check(entry, OK)

    # --- call shape -------------------------------------------------------------------
    raw = [p.strip() for p in m["params"].split(",") if p.strip()]
    positional = sum(1 for p in raw if p == "_")
    keywords = [p for p in raw if p != "_"]
    if any(not re.fullmatch(r"[A-Za-z_]\w*", k) for k in keywords):
        return Check(entry, BAD_ENTRY, "parameters must be '_' or keyword names")

    target = obj
    needs_self = False
    if not inspect.isclass(obj) and inspect.isclass(parent):
        static = inspect.getattr_static(parent, parts[-1], None)
        if isinstance(static, (staticmethod, classmethod)):
            needs_self = False
        elif isinstance(static, property):
            return Check(entry, MISSING, "is a property, not a method: remove the parentheses")
        else:
            needs_self = callable(static)
    if not callable(target):
        return Check(entry, MISSING, f"is not callable ({type(target).__name__})")
    try:
        sig = inspect.signature(target)
    except (ValueError, TypeError):
        return Check(entry, UNVERIFIABLE, "exists, but its signature cannot be introspected (C extension)")
    try:
        sig.bind(*([None] * (positional + (1 if needs_self else 0))), **{k: None for k in keywords})
    except TypeError as exc:
        return Check(entry, MISSING, f"call does not fit the signature {sig}: {exc}")

    # --- sync / async -------------------------------------------------------------------
    if not inspect.isclass(target):
        func = inspect.unwrap(target) if isinstance(target, (types.FunctionType, types.MethodType)) else target
        if isinstance(func, (types.FunctionType, types.MethodType)):
            is_coro = inspect.iscoroutinefunction(func) or inspect.isasyncgenfunction(func)
            if m["await"] and not is_coro:
                # a sync function may still return an awaitable; only flag plain 'def' with a non-awaitable hint
                ret = sig.return_annotation
                text = str(ret)
                if not any(k in text for k in ("Awaitable", "Coroutine", "Future", "Task")):
                    return Check(entry, MISSING, "declared with 'await' but it is not a coroutine function")
            if not m["await"] and is_coro:
                return Check(entry, MISSING, "is a coroutine function: it must be awaited (declare with 'await')")
    return Check(entry, OK)


def check_adapter(cls) -> list[Check]:
    entries = list(getattr(cls, "api_contract", []))
    env = getattr(cls, "sidecar", None)
    if not env or not entries:
        return [check_entry(e) for e in entries]
    # The library lives in its own Python environment: run this very file there (see __main__ below).
    from . import sidecar
    try:
        rows = sidecar.check_contract(env, entries)
    except sidecar.SidecarMissing:
        return [Check(e, NOT_INSTALLED, f"environment '{env}' is not installed") for e in entries]
    except Exception as exc:
        return [Check(f"environment '{env}'", MISSING, f"the contract check could not run there: {exc}")]
    return [Check(r["entry"], r["status"], r.get("detail", "")) for r in rows]


def summarize(checks: list[Check]) -> dict:
    out = {"total": len(checks), "ok": 0, "missing": [], "unverifiable": 0, "not_installed": False}
    for c in checks:
        if c.status == OK:
            out["ok"] += 1
        elif c.status == UNVERIFIABLE:
            out["unverifiable"] += 1
        elif c.status == NOT_INSTALLED:
            out["not_installed"] = True
        else:
            out["missing"].append({"entry": c.entry, "detail": c.detail})
    out["compatible"] = not out["missing"] and not out["not_installed"]
    return out


if __name__ == "__main__":
    # Used by rce/sidecar.py: entries as a JSON list on stdin, results as JSON on stdout. This file
    # imports only the standard library at module level, so it runs in any environment as a script.
    import json
    import sys
    results = [check_entry(entry) for entry in json.load(sys.stdin)]
    json.dump([{"entry": c.entry, "status": c.status, "detail": c.detail} for c in results], sys.stdout)
