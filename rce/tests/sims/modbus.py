"""A Modbus TCP device for tests: two register tables, reading only. It records every function code
it was asked for, so a test can show that a panel never writes.

Run it by hand to look at the heat pump panel without a heat pump:

    python tests/sims/modbus.py 5020

serves the registers of HEAT_PUMP below (values drift a little, like a running machine).
"""
from __future__ import annotations

import math
import socketserver
import struct
import threading
import time

# register -> value, the way a typical controller lays temperatures out: tenths of a degree, signed
HEAT_PUMP = {
    "input": {0: 35, 1: 425, 2: 361, 3: 482, 4: 215, 5: 1, 6: 1840, 7: 388},
    "holding": {100: 480, 101: 210},
}
HEAT_PUMP_SPEC = {
    "title": "Heat pump",
    "readings": [
        {"key": "outside", "label": "Outside", "kind": "temperature", "unit": "°C", "role": "outside", "scale": 0.1,
         "source": {"type": "modbus", "table": "input", "address": 0, "dtype": "int16"}},
        {"key": "flow", "label": "Flow", "kind": "temperature", "unit": "°C", "role": "flow", "scale": 0.1,
         "source": {"type": "modbus", "table": "input", "address": 1, "dtype": "int16"}},
        {"key": "return", "label": "Return", "kind": "temperature", "unit": "°C", "role": "return", "scale": 0.1,
         "source": {"type": "modbus", "table": "input", "address": 2, "dtype": "int16"}},
        {"key": "hot_water", "label": "Hot water", "kind": "temperature", "unit": "°C", "role": "hot_water", "scale": 0.1,
         "source": {"type": "modbus", "table": "input", "address": 3, "dtype": "int16"}},
        {"key": "room", "label": "Room", "kind": "temperature", "unit": "°C", "role": "room", "scale": 0.1,
         "source": {"type": "modbus", "table": "input", "address": 4, "dtype": "int16"}},
        {"key": "compressor", "label": "Compressor", "kind": "state", "role": "compressor", "map": {"0": "off", "1": "on"},
         "source": {"type": "modbus", "table": "input", "address": 5, "dtype": "uint16"}},
        {"key": "power", "label": "Power", "kind": "power", "unit": "W", "role": "power", "round": 0,
         "source": {"type": "modbus", "table": "input", "address": 6, "dtype": "uint16"}},
        {"key": "buffer", "label": "Buffer", "kind": "temperature", "unit": "°C", "role": "buffer", "scale": 0.1,
         "source": {"type": "modbus", "table": "input", "address": 7, "dtype": "int16"}},
        {"key": "hot_water_target", "label": "Hot water target", "kind": "temperature", "unit": "°C", "scale": 0.1,
         "source": {"type": "modbus", "table": "holding", "address": 100, "dtype": "int16"}},
    ],
}


class ModbusSim:
    HOST = "127.0.0.1"

    def __init__(self, tables: dict[str, dict[int, int]] | None = None, port: int = 0, drift: bool = False):
        self.tables = {k: dict(v) for k, v in (tables or HEAT_PUMP).items()}
        self.port, self.drift = port, drift
        self.functions: list[int] = []
        self._server: socketserver.ThreadingTCPServer | None = None

    def _value(self, table: str, address: int) -> int | None:
        value = self.tables.get(table, {}).get(address)
        if value is None:
            return None
        if self.drift and table == "input" and address in (1, 2, 6):
            value += int(math.sin(time.time() / 7 + address) * (120 if address == 6 else 9))
        return value & 0xFFFF

    def start(self) -> "ModbusSim":
        sim = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                while True:
                    head = self._read(7)
                    if head is None:
                        return
                    tid, _proto, length, unit = struct.unpack(">HHHB", head)
                    body = self._read(length - 1)
                    if body is None:
                        return
                    function = body[0]
                    sim.functions.append(function)
                    if function not in (3, 4) or len(body) < 5:
                        reply = bytes([function | 0x80, 1])            # illegal function
                    else:
                        address, count = struct.unpack(">HH", body[1:5])
                        table = "input" if function == 4 else "holding"
                        values = [sim._value(table, address + i) for i in range(count)]
                        if any(v is None for v in values):
                            reply = bytes([function | 0x80, 2])        # illegal data address
                        else:
                            reply = bytes([function, count * 2]) + struct.pack(f">{count}H", *values)
                    self.request.sendall(struct.pack(">HHHB", tid, 0, len(reply) + 1, unit) + reply)

            def _read(self, n: int) -> bytes | None:
                buf = b""
                while len(buf) < n:
                    try:
                        chunk = self.request.recv(n - len(buf))
                    except OSError:
                        return None
                    if not chunk:
                        return None
                    buf += chunk
                return buf

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = False

        self._server = Server((self.HOST, self.port), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()


if __name__ == "__main__":
    import sys
    sim = ModbusSim(port=int(sys.argv[1]) if len(sys.argv) > 1 else 5020, drift=True).start()
    print(f"Modbus heat pump simulator on {sim.HOST}:{sim.port}", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        sim.stop()
