"""A fake `hid` module that behaves like the xArm controller, for tests."""
from __future__ import annotations

import struct

VID, PID = 0x0483, 0x5750


class FakeController:
    def __init__(self, positions=None, battery_mv=7677, supports_battery=True):
        self.positions = dict(positions or {i: 500 for i in range(1, 7)})
        self.battery_mv = battery_mv
        self.supports_battery = supports_battery
        self.writes: list[bytes] = []   # raw packets (report id and padding stripped)
        self.moves: list[tuple[dict, int]] = []
        self.off_count = 0
        self.inbox: list[bytes] = []

    def _reply(self, cmd: int, params: bytes) -> None:
        frame = bytes([0x55, 0x55, len(params) + 2, cmd]) + params
        self.inbox.append(frame.ljust(64, b"\x00"))

    def handle(self, packet: bytes) -> None:
        assert packet[0] == 0x55 and packet[1] == 0x55, "bad header"
        length, cmd = packet[2], packet[3]
        params = packet[4:2 + length]
        assert len(params) == length - 2
        self.writes.append(packet[:2 + length])
        if cmd == 0x03:
            count = params[0]
            duration = struct.unpack_from("<H", params, 1)[0]
            assert len(params) == 3 + 3 * count
            moved = {}
            for i in range(count):
                sid, pos = struct.unpack_from("<BH", params, 3 + 3 * i)
                moved[sid] = pos
                self.positions[sid] = pos
            self.moves.append((moved, duration))
        elif cmd == 0x15:
            count = params[0]
            ids = list(params[1:1 + count])
            body = bytes([count]) + b"".join(struct.pack("<Bh", i, self.positions[i]) for i in ids)
            self._reply(0x15, body)
        elif cmd == 0x0F and self.supports_battery:
            self._reply(0x0F, struct.pack("<H", self.battery_mv))
        elif cmd == 0x14:
            self.off_count += 1


class FakeDevice:
    def __init__(self, controller: FakeController):
        self.c = controller
        self.opened = False

    def open_path(self, path):
        self.opened = True

    def write(self, data):
        data = bytes(data)
        assert len(data) == 65 and data[0] == 0, "must be report-id 0 + 64 bytes"
        self.c.handle(data[1:])
        return len(data)

    def read(self, size, timeout_ms=0):
        assert timeout_ms > 0, "timeout_ms=0 blocks forever in real hidapi"
        return list(self.c.inbox.pop(0)[:size]) if self.c.inbox else []

    def error(self):
        return ""

    def close(self):
        self.opened = False


class FakeHid:
    """Stands in for the `hid` module."""

    def __init__(self, controller: FakeController | None = None, present=True):
        self.controller = controller or FakeController()
        self.present = present

    def enumerate(self, vid=0, pid=0):
        if not self.present:
            return [] if (vid, pid) == (VID, PID) else [
                {"vendor_id": 0x05AC, "product_id": 0x0250, "product_string": "Keyboard", "path": b"x"}]
        return [{"vendor_id": VID, "product_id": PID, "path": b"fake", "serial_number": "ABC123",
                 "manufacturer_string": "MyUSB", "product_string": "HID"}]

    def device(self):
        return FakeDevice(self.controller)
