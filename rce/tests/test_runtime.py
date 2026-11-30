"""The phone-remote runtime: per-device workers, a side lane for slow status queries, kept sessions."""
from __future__ import annotations

import asyncio
import sys
import threading
import time
import types

import pytest

from rce import api
from rce.adapters import REGISTRY
from rce.adapters.base import Action, BaseAdapter, Result
from rce.runtime import Runtime


class Slow(BaseAdapter):
    """HTTP-style adapter: no shared connection; status is slow, keys are fast."""
    name = "slowdev"
    label = "Slow device"
    log: list[tuple] = []
    instances = 0
    closed = 0
    status_delay = 0.6

    def __init__(self, device, inventory):
        super().__init__(device, inventory)
        Slow.instances += 1

    def capabilities(self):
        return [Action("status", "state"), Action("key", "a key"), Action("nap", "sleeps")]

    async def status(self):
        await asyncio.sleep(Slow.status_delay)
        Slow.log.append(("status", self.device.id, threading.current_thread().name))
        return Result(True, "ok", {"n": len(Slow.log)})

    async def do(self, action, args):
        if action == "status":
            return await self.status()
        if action == "nap":
            await asyncio.sleep(0.3)
        Slow.log.append((action, self.device.id, threading.current_thread().name, self.persistent))
        return Result(True, f"{action} done")

    async def close(self):
        Slow.closed += 1


class Bound(Slow):
    name = "bounddev"
    session_bound = True


@pytest.fixture
def rt(monkeypatch):
    for cls in (Slow, Bound):
        mod = types.ModuleType(f"rce.adapters.{cls.name}")
        mod.Adapter = cls
        monkeypatch.setitem(sys.modules, mod.__name__, mod)
        monkeypatch.setitem(REGISTRY, cls.name, mod.__name__)
    Slow.log, Slow.instances, Slow.closed, Slow.status_delay = [], 0, 0, 0.6
    runtime = Runtime(idle_ttl=60, status_ttl=2.5)
    yield runtime
    runtime.close()


def _dev(make_device, inventory, dev_id, adapter="slowdev"):
    dev = make_device(id=dev_id, name=dev_id, mac=f"aa:aa:aa:aa:aa:{len(inventory.devices):02x}",
                      ip=f"10.0.0.{len(inventory.devices) + 1}", adapter=adapter, adapters=[adapter])
    inventory.merge(dev)
    return dev


def test_calls_for_one_device_run_in_order_on_one_persistent_instance(rt, make_device, inventory):
    tv = _dev(make_device, inventory, "tv")
    results = []
    threads = [threading.Thread(target=lambda i=i: results.append(rt.do(Slow, tv, inventory, "key", [str(i)])))
               for i in range(5)]
    for t in threads:
        t.start()
        time.sleep(0.01)
    for t in threads:
        t.join()
    assert all(r.ok for r in results) and Slow.instances == 1
    keys = [e for e in Slow.log if e[0] == "key"]
    assert len(keys) == 5 and {e[2] for e in keys} == {"rce-tv"} and all(e[3] is True for e in keys)


def test_devices_do_not_wait_for_each_other(rt, make_device, inventory):
    a, b = _dev(make_device, inventory, "a"), _dev(make_device, inventory, "b")
    t0 = time.perf_counter()
    threads = [threading.Thread(target=rt.do, args=(Slow, d, inventory, "nap", [])) for d in (a, b)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert time.perf_counter() - t0 < 0.55          # two 0.3 s naps side by side, not 0.6 s in a row


def test_a_slow_status_never_delays_a_key(rt, make_device, inventory):
    tv = _dev(make_device, inventory, "tv")
    Slow.status_delay = 1.0
    status_thread = threading.Thread(target=rt.status, args=(Slow, tv, inventory))
    status_thread.start()
    time.sleep(0.1)
    t0 = time.perf_counter()
    assert rt.do(Slow, tv, inventory, "key", []).ok
    assert time.perf_counter() - t0 < 0.3
    status_thread.join()
    assert [e[0] for e in Slow.log] == ["key", "status"]
    assert {e[2] for e in Slow.log} == {"rce-tv", "rce-tv:status"}


def test_session_bound_adapters_keep_status_on_the_device_lane(rt, make_device, inventory):
    tv = _dev(make_device, inventory, "tv", adapter="bounddev")
    rt.status(Bound, tv, inventory)
    assert Slow.log[-1][2] == "rce-tv"


def test_status_is_cached_briefly_and_dropped_by_an_action(rt, make_device, inventory):
    tv = _dev(make_device, inventory, "tv")
    Slow.status_delay = 0.05
    first = rt.status(Slow, tv, inventory)
    assert rt.status(Slow, tv, inventory) is first            # cache hit: no second query
    assert [e[0] for e in Slow.log] == ["status"]
    rt.do(Slow, tv, inventory, "key", [])
    assert rt.status(Slow, tv, inventory) is not first        # the key may have changed the device
    assert [e[0] for e in Slow.log] == ["status", "key", "status"]


def test_cached_instance_sees_the_freshly_loaded_device(rt, make_device, inventory):
    tv = _dev(make_device, inventory, "tv")
    rt.do(Slow, tv, inventory, "key", [])
    renamed = make_device(id="tv", name="Wohnzimmer", mac=tv.mac, ip="10.0.0.99", adapter="slowdev", adapters=["slowdev"])
    rt.do(Slow, renamed, inventory, "key", [])
    assert Slow.instances == 1
    worker = rt._workers["tv"]
    assert worker.adapters["slowdev"].device.ip == "10.0.0.99"


def test_idle_devices_are_closed(make_device, inventory, monkeypatch):
    mod = types.ModuleType("rce.adapters.slowdev")
    mod.Adapter = Slow
    monkeypatch.setitem(sys.modules, mod.__name__, mod)
    Slow.closed = 0
    runtime = Runtime(idle_ttl=0.2)
    try:
        tv = _dev(make_device, inventory, "tv")
        runtime.do(Slow, tv, inventory, "key", [])
        assert "tv" in runtime.stats()["workers"]
        runtime._stop.set()                                   # run one reaping pass by hand
        time.sleep(0.3)
        runtime._stop.clear()
        with runtime._guard:
            idle = [runtime._workers.pop(k) for k, w in list(runtime._workers.items())
                    if time.monotonic() - w.last_used > runtime.idle_ttl]
        for w in idle:
            w.close()
        assert Slow.closed == 1 and runtime.stats()["workers"] == []
    finally:
        runtime.close()


def test_api_uses_the_runtime_when_given(rt, make_device, inventory):
    tv = _dev(make_device, inventory, "tv")
    payload, code = api.run_action(tv, inventory, "key", ["1"], runtime=rt)
    assert code == 0 and payload["ok"] and Slow.log[-1][2] == "rce-tv"
    res = api.status(tv, inventory, runtime=rt)
    assert res["ok"] and Slow.log[-1][2] == "rce-tv:status"
    payload, code = api.run_action(tv, inventory, "nope", [], runtime=rt)
    assert code == 3


# ---- adapters that keep a session ---------------------------------------------------------------
class FakeRemote:
    made = 0
    connects = 0
    disconnects = 0
    fail_next_send = False

    def __init__(self, *a, **kw):
        FakeRemote.made += 1
        self.keys = []
        self.is_on, self.current_app, self.volume_info, self.device_info = True, "app", {"level": 5, "max": 100, "muted": False}, {}

    async def async_connect(self):
        FakeRemote.connects += 1

    def keep_reconnecting(self, *a, **kw):
        pass

    def disconnect(self):
        FakeRemote.disconnects += 1

    def send_key_command(self, key, *a):
        if FakeRemote.fail_next_send:
            FakeRemote.fail_next_send = False
            raise ConnectionError("session died")
        self.keys.append(key)


@pytest.fixture
def android(make_device, inventory, monkeypatch):
    fake = types.ModuleType("androidtvremote2")
    fake.AndroidTVRemote = FakeRemote
    monkeypatch.setitem(sys.modules, "androidtvremote2", fake)
    FakeRemote.made = FakeRemote.connects = FakeRemote.disconnects = 0
    FakeRemote.fail_next_send = False
    from rce.adapters.androidtv_remote import Adapter
    dev = make_device(id="atv", name="atv", adapter="androidtv_remote", adapters=["androidtv_remote"])
    inventory.merge(dev)
    inst = Adapter(dev, inventory)
    cert, key = inst.cert_paths()
    cert.write_text("x"), key.write_text("x")
    inst.creds["paired"] = True
    return inst


def test_android_tv_one_shot_connects_per_call(android):
    for key in ("ok", "home"):
        assert asyncio.run(android.do(key, [])).ok
    assert FakeRemote.connects == 2 and FakeRemote.disconnects == 2


def test_android_tv_keeps_its_session_in_the_remote_server(android):
    android.persistent = True

    async def three_keys():
        return [await android.do(k, []) for k in ("ok", "home", "volume_up")], await android.status()
    results, status = asyncio.run(three_keys())
    assert all(r.ok for r in results) and status.ok
    assert FakeRemote.connects == 1 and FakeRemote.disconnects == 0
    asyncio.run(android.close())
    assert FakeRemote.disconnects == 1


def test_android_tv_replaces_a_dead_session_once(android):
    android.persistent = True

    async def run():
        await android.do("ok", [])
        FakeRemote.fail_next_send = True
        return await android.do("home", [])
    res = asyncio.run(run())
    assert res.ok and FakeRemote.connects == 2 and FakeRemote.disconnects == 1
