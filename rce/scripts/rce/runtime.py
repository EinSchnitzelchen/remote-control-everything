"""Long-lived execution for the phone remote server.

The CLI runs one action per process: `asyncio.run(adapter.do(...))` and exit. A remote control
needs something else: keys in quick succession, a slow status query that must not delay them,
and connections that stay open (an Android TV wants one TLS session, not one per key).

`Runtime` gives every device its own worker: a thread with its own event loop that lives as long
as the device is in use and is closed after `idle_ttl` seconds.

  - Calls for one device run strictly one after another (a remote is a queue of key presses).
  - Devices do not wait for each other, and one misbehaving library cannot stall the others.
  - Adapter instances are cached per worker with `persistent = True`; adapters that support it keep
    their connection between calls and release it in `close()`.
  - Status queries of adapters that are not connection-bound run on a second "side" worker, so a
    2-second status never sits in front of a volume key. Results are cached briefly and dropped
    whenever an action runs.
"""
from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any, Awaitable, Callable

IDLE_TTL = 60.0
STATUS_TTL = 2.5
CALL_TIMEOUT = 45.0


class DeviceWorker:
    def __init__(self, key: str):
        self.key = key
        self.loop = asyncio.new_event_loop()
        self.adapters: dict[str, Any] = {}
        self.last_used = time.monotonic()
        self.busy = 0
        self._thread = threading.Thread(target=self._run, name=f"rce-{key}", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def call(self, make_coro: Callable[[], Awaitable[Any]], timeout: float = CALL_TIMEOUT) -> Any:
        """Run one coroutine on this worker's loop, after everything queued before it."""
        self.busy += 1
        self.last_used = time.monotonic()
        try:
            fut = asyncio.run_coroutine_threadsafe(self._serial(make_coro), self.loop)
            return fut.result(timeout)
        finally:
            self.busy -= 1
            self.last_used = time.monotonic()

    async def _serial(self, make_coro: Callable[[], Awaitable[Any]]) -> Any:
        if not hasattr(self, "_lock"):
            self._lock = asyncio.Lock()
        async with self._lock:
            return await make_coro()

    def close(self) -> None:
        async def shutdown() -> None:
            for inst in list(self.adapters.values()):
                try:
                    await asyncio.wait_for(inst.close(), 5)
                except Exception:
                    pass
            self.adapters.clear()
        try:
            asyncio.run_coroutine_threadsafe(shutdown(), self.loop).result(10)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(timeout=5)
        try:
            self.loop.close()
        except Exception:
            pass


class Runtime:
    def __init__(self, idle_ttl: float = IDLE_TTL, status_ttl: float = STATUS_TTL):
        self.idle_ttl, self.status_ttl = idle_ttl, status_ttl
        self._workers: dict[str, DeviceWorker] = {}
        self._status: dict[tuple[str, str], tuple[float, Any]] = {}
        self._guard = threading.Lock()
        self._stop = threading.Event()
        self._reaper = threading.Thread(target=self._reap, name="rce-reaper", daemon=True)
        self._reaper.start()

    # ---- workers ------------------------------------------------------------------------
    def _worker(self, key: str) -> DeviceWorker:
        with self._guard:
            worker = self._workers.get(key)
            if worker is None:
                worker = self._workers[key] = DeviceWorker(key)
            worker.last_used = time.monotonic()
            return worker

    def _instance(self, worker: DeviceWorker, cls, dev, inv):
        """The cached adapter of this worker, pointed at the freshly loaded device and inventory
        (pairing or renaming may have happened in another process since the last call)."""
        inst = worker.adapters.get(cls.name)
        if inst is None or type(inst) is not cls:
            inst = cls(dev, inv)
            inst.persistent = True
            worker.adapters[cls.name] = inst
        else:
            inst.device, inst.inventory = dev, inv
        return inst

    # ---- calls ----------------------------------------------------------------------------
    def do(self, cls, dev, inv, action: str, args: list[str]):
        worker = self._worker(dev.id)
        inst = self._instance(worker, cls, dev, inv)
        self.forget_status(dev.id)
        try:
            return worker.call(lambda: inst.do(action, list(args)))
        finally:
            self.forget_status(dev.id)

    def status(self, cls, dev, inv):
        key = (dev.id, cls.name)
        with self._guard:
            hit = self._status.get(key)
            if hit and time.monotonic() - hit[0] < self.status_ttl:
                return hit[1]
        # connection-bound adapters share their one session: same worker. Others: side worker.
        worker = self._worker(dev.id if getattr(cls, "session_bound", False) else dev.id + ":status")
        inst = self._instance(worker, cls, dev, inv)
        started = time.monotonic()
        res = worker.call(lambda: inst.status())
        with self._guard:
            if not self._forgotten_since(dev.id, started):
                self._status[key] = (time.monotonic(), res)
        return res

    def forget_status(self, dev_id: str) -> None:
        with self._guard:
            for key in [k for k in self._status if k[0] == dev_id]:
                self._status.pop(key, None)
            self._forgot = getattr(self, "_forgot", {})
            self._forgot[dev_id] = time.monotonic()

    def _forgotten_since(self, dev_id: str, moment: float) -> bool:
        return getattr(self, "_forgot", {}).get(dev_id, 0.0) > moment

    # ---- lifecycle ------------------------------------------------------------------------
    def _reap(self) -> None:
        while not self._stop.wait(5):
            now = time.monotonic()
            with self._guard:
                idle = [k for k, w in self._workers.items() if not w.busy and now - w.last_used > self.idle_ttl]
                workers = [self._workers.pop(k) for k in idle]
            for worker in workers:
                worker.close()

    def close(self) -> None:
        self._stop.set()
        with self._guard:
            workers, self._workers = list(self._workers.values()), {}
        for worker in workers:
            worker.close()

    def stats(self) -> dict[str, Any]:
        with self._guard:
            return {"workers": sorted(self._workers), "cached_status": len(self._status)}


def is_timeout(exc: BaseException) -> bool:
    return isinstance(exc, (FutureTimeout, asyncio.TimeoutError, TimeoutError))
