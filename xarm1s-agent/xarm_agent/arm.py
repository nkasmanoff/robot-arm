"""Driver for the Hiwonder / LewanSoul xArm controller over USB HID or Bluetooth.

Wire format (community-documented for the LewanSoul/Hiwonder xArm family; the
read-only `xarm-agent doctor` command checks it against your 1S before any
movement):

    55 55 <len> <cmd> <params...>      len = len(params) + 2, little-endian ints
    0x03 move   : count, duration_ms(u16), then (id, position(u16)) per servo
    0x0F battery: no params          -> reply: millivolts (u16)
    0x14 off    : count, ids...      (servos go limp)
    0x15 read   : count, ids...      -> reply: count, then (id, position(u16))

Positions are 0-1000 servo units (= 0-240 degrees, 500 = centre).
"""
from __future__ import annotations

import math
import struct
import threading
import time
from typing import Callable

from . import config

VID = 0x0483
PID = 0x5750
HEADER = 0x55
CMD_MOVE = 0x03
CMD_BATTERY = 0x0F
CMD_OFF = 0x14
CMD_READ = 0x15
REPORT_SIZE = 64
SERVO_IDS = (1, 2, 3, 4, 5, 6)
POS_MIN, POS_MAX = 0, 1000
MAX_DURATION_MS = 20000
# A joint can sit slightly past either end of 0-1000 (the controller reports a signed
# value). Anything beyond this is a bad reading, not a position.
PLAUSIBLE_MIN, PLAUSIBLE_MAX = -200, 1200


class ArmError(RuntimeError):
    """A request was invalid (bad servo id, unknown pose, ...)."""


class ArmIOError(ArmError):
    """The controller did not answer, or the USB / Bluetooth connection failed."""


def degrees(position: int) -> float:
    return round(position * 240 / 1000, 1)


def to_range(position: int) -> int:
    """Nearest position that can be commanded."""
    return min(max(position, POS_MIN), POS_MAX)


# --------------------------------------------------------------------------
# Packet encoding / decoding (pure functions, unit-tested without hardware)
# --------------------------------------------------------------------------

def build_packet(cmd: int, params: bytes = b"") -> bytes:
    if len(params) > REPORT_SIZE - 4:
        raise ValueError("packet too long for one HID report")
    return bytes([HEADER, HEADER, len(params) + 2, cmd]) + bytes(params)


def encode_move(targets: dict[int, int], duration_ms: int) -> bytes:
    items = sorted(targets.items())
    params = bytes([len(items)]) + struct.pack("<H", duration_ms)
    for sid, pos in items:
        params += struct.pack("<BH", sid, pos)
    return build_packet(CMD_MOVE, params)


def encode_read(ids=SERVO_IDS) -> bytes:
    return build_packet(CMD_READ, bytes([len(ids), *ids]))


def encode_off(ids=SERVO_IDS) -> bytes:
    return build_packet(CMD_OFF, bytes([len(ids), *ids]))


def encode_battery() -> bytes:
    return build_packet(CMD_BATTERY)


def parse_frame(buf) -> tuple[int, bytes]:
    """Split a reply into (cmd, params). Trailing report padding is ignored."""
    buf = bytes(buf)
    if len(buf) < 4 or buf[0] != HEADER or buf[1] != HEADER:
        raise ArmIOError(f"Unexpected reply from controller: {buf[:8].hex(' ')}")
    length = buf[2]
    params = buf[4:2 + length]
    if length < 2 or len(params) != length - 2:
        raise ArmIOError(f"Truncated reply from controller: {buf[:12].hex(' ')}")
    return buf[3], params


def parse_positions(params: bytes) -> dict[int, int]:
    if not params:
        raise ArmIOError("Empty position reply")
    count = params[0]
    if len(params) < 1 + 3 * count:
        raise ArmIOError("Position reply is shorter than its servo count says")
    return {
        sid: pos
        for sid, pos in (struct.unpack_from("<Bh", params, 1 + 3 * i) for i in range(count))
    }


# --------------------------------------------------------------------------
# Move planning (limits + speed guard)
# --------------------------------------------------------------------------

def plan_move(targets: dict, current: dict[int, int], cfg: dict, duration_ms) -> tuple[dict[int, int], int, list[str]]:
    """Validate targets, clamp them to the joint limits, and slow the move
    down if any servo would exceed the speed guard. Returns
    (clamped_targets, duration_ms, notes)."""
    notes: list[str] = []
    clean: dict[int, int] = {}
    for key, value in targets.items():
        try:
            sid = int(key)
        except (TypeError, ValueError):
            raise ArmError(f"Invalid servo id {key!r}; use 1-6.") from None
        if sid not in SERVO_IDS:
            raise ArmError(f"Invalid servo id {sid}; use 1-6.")
        try:
            pos = int(round(float(value)))
        except (TypeError, ValueError):
            raise ArmError(f"Servo {sid}: position {value!r} is not a number.") from None
        if not POS_MIN <= pos <= POS_MAX:
            raise ArmError(
                f"Servo {sid}: position {value} is outside 0-1000. Positions are servo "
                "units (1000 units = 240 degrees, 500 = centre), not degrees."
            )
        lo, hi = config.limits_for(cfg, sid)
        if not lo <= pos <= hi:
            new = min(max(pos, lo), hi)
            notes.append(f"servo {sid}: {pos} clamped to {new} (limits {lo}-{hi})")
            pos = new
        clean[sid] = pos
    if not clean:
        raise ArmError("No servo targets given.")

    try:
        requested = int(duration_ms)
    except (TypeError, ValueError):
        raise ArmError(f"duration_ms {duration_ms!r} is not a number.") from None
    duration = max(requested, int(cfg["min_duration_ms"]))
    speed = float(cfg["max_speed_units_per_s"])
    if speed > 0:
        biggest = max(abs(pos - current[sid]) for sid, pos in clean.items())
        duration = max(duration, math.ceil(biggest / speed * 1000))
    duration = min(duration, MAX_DURATION_MS)
    if duration != requested:
        notes.append(f"duration adjusted from {requested} to {duration} ms (minimum / speed guard)")
    return clean, duration, notes


# --------------------------------------------------------------------------
# USB HID transport
# --------------------------------------------------------------------------

class HidTransport:
    def __init__(self, serial: str | None = None, hid_module=None):
        self._serial = serial
        self._hid = hid_module
        self._dev = None
        self.info: dict = {}

    def _module(self):
        if self._hid is None:
            try:
                import hid  # provided by the `hidapi` package
            except ImportError as exc:
                raise ArmIOError("Python package 'hidapi' is missing. Run: pip install hidapi") from exc
            self._hid = hid
        return self._hid

    def open(self) -> None:
        hid = self._module()
        infos = hid.enumerate(VID, PID)
        if self._serial:
            infos = [i for i in infos if i.get("serial_number") == self._serial]
        if not infos:
            seen = "; ".join(
                f"{d['vendor_id']:04x}:{d['product_id']:04x} {d.get('product_string') or ''}".strip()
                for d in hid.enumerate()
            )
            raise ArmIOError(
                f"No xArm controller found (looked for USB HID {VID:04x}:{PID:04x}). "
                "Check that the arm's power adapter is plugged in and switched on, and that the "
                f"micro-USB cable carries data. HID devices macOS can see: {seen or 'none'}."
            )
        dev = hid.device()
        try:
            dev.open_path(infos[0]["path"])
        except OSError as exc:
            raise ArmIOError(
                "Found the controller but could not open it. Close the Hiwonder PC software or any "
                "other script using the arm; if it persists, allow your terminal app under System "
                "Settings > Privacy & Security > Input Monitoring."
            ) from exc
        self._dev = dev
        self.info = infos[0]

    def write(self, packet: bytes) -> None:
        if self._dev is None:
            raise ArmIOError("Arm is not connected.")
        # hidapi wants a leading report-id byte (0 = unnumbered reports).
        n = self._dev.write(b"\x00" + packet.ljust(REPORT_SIZE, b"\x00"))
        if n is None or n < 0:
            raise ArmIOError(f"USB write failed: {self._dev.error()}")

    def read(self, timeout_ms: int) -> bytes:
        if self._dev is None:
            raise ArmIOError("Arm is not connected.")
        # timeout_ms == 0 would block forever in hidapi, so never pass 0.
        return bytes(self._dev.read(REPORT_SIZE, max(1, int(timeout_ms))))

    def drain(self) -> None:
        for _ in range(32):
            if not self.read(1):
                break

    def close(self) -> None:
        if self._dev is not None:
            try:
                self._dev.close()
            finally:
                self._dev = None


# --------------------------------------------------------------------------
# The arm
# --------------------------------------------------------------------------

class Arm:
    def __init__(self, transport, cfg: dict | None = None, sleep: Callable[[float], None] = time.sleep):
        self.t = transport
        self.cfg = cfg if cfg is not None else config.load()
        self._sleep = sleep
        self._io = threading.RLock()  # guards device I/O only, never held while waiting for a move
        self._battery_ok = True

    @classmethod
    def connect(cls, serial: str | None = None, cfg: dict | None = None) -> "Arm":
        """Connect as cfg["connection"] says: "usb", "bluetooth", or "auto" (USB if the arm is
        plugged in, otherwise the saved Bluetooth arm)."""
        cfg = cfg if cfg is not None else config.load()
        mode, address = cfg["connection"], cfg["ble_address"]
        if mode not in ("auto", "usb", "bluetooth"):
            raise ArmError(f"connection is {mode!r} in the settings; use auto, usb or bluetooth.")
        if mode == "bluetooth" and not address:
            raise ArmError("No Bluetooth arm chosen yet. Run: xarm-agent bluetooth")
        if mode != "bluetooth":
            transport = HidTransport(serial=serial)
            try:
                transport.open()
                return cls(transport, cfg)
            except ArmIOError as exc:
                if mode == "usb":
                    raise
                if not address:
                    raise ArmIOError(f"{exc} To use Bluetooth instead, run: xarm-agent bluetooth") from exc
        from .ble import BleTransport
        transport = BleTransport(address)
        transport.open()
        return cls(transport, cfg)

    def close(self) -> None:
        self.t.close()

    # -- low level ---------------------------------------------------------

    def _write(self, packet: bytes) -> None:
        with self._io:
            self.t.write(packet)

    def _request(self, packet: bytes, expect_cmd: int, timeout: float = 1.0, attempts: int = 3) -> bytes:
        with self._io:
            last: Exception | None = None
            for _ in range(attempts):
                self.t.drain()
                self.t.write(packet)
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    raw = self.t.read(100)
                    if not raw:
                        continue
                    try:
                        cmd, params = parse_frame(raw)
                    except ArmIOError as exc:
                        last = exc
                        continue
                    if cmd == expect_cmd:
                        return params
            raise ArmIOError(
                f"No valid reply to command 0x{expect_cmd:02x} from the controller"
                + (f" (last problem: {last})" if last else "")
                + ". Is the arm powered on?"
            )

    # -- queries -----------------------------------------------------------

    def _read_positions(self, ids) -> dict[int, int]:
        # A busy servo is occasionally left out of one reply, so ask again before giving up.
        for _ in range(3):
            found = parse_positions(self._request(encode_read(ids), CMD_READ))
            missing = [i for i in ids if i not in found]
            if not missing:
                break
        if missing:
            raise ArmIOError(f"Controller did not report servo(s) {missing}.")
        return {i: found[i] for i in ids}

    def positions(self, ids=SERVO_IDS) -> dict[int, int]:
        found = self._read_positions(ids)
        bad = {i: p for i, p in found.items() if not PLAUSIBLE_MIN <= p <= PLAUSIBLE_MAX}
        if bad:
            raise ArmIOError(f"Controller reported impossible servo positions: {bad}.")
        return found

    def battery_voltage(self) -> float | None:
        """Supply voltage in volts, or None if the controller doesn't answer."""
        if not self._battery_ok:
            return None
        try:
            params = self._request(encode_battery(), CMD_BATTERY, timeout=0.5, attempts=1)
            millivolts = struct.unpack_from("<H", params)[0]
        except (ArmIOError, struct.error):
            self._battery_ok = False
            return None
        return round(millivolts / 1000, 2) if 0 < millivolts < 20000 else None

    # -- motion ------------------------------------------------------------

    def move(self, targets: dict, duration_ms: int = 1000, wait: bool = True) -> dict:
        """Move servos (limits and speed guard applied). Returns what was
        actually commanded, and the measured positions afterwards if wait."""
        current = self.positions()
        return self._execute(targets, current, self.cfg, duration_ms, wait)

    def nudge(self, servo_id: int, delta: int, duration_ms: int = 800) -> dict:
        """Move one servo relative to where it is. A joint that is already outside its limits
        can be nudged back towards them but never further out, and never snaps to the limit."""
        if servo_id not in SERVO_IDS:
            raise ArmError(f"Invalid servo id {servo_id}; use 1-6.")
        if abs(delta) > POS_MAX:
            raise ArmError(f"delta {delta} is too large; positions only span 0-1000.")
        current = self.positions()
        start = current[servo_id]
        lo, hi = config.limits_for(self.cfg, servo_id)
        edge = to_range(start)
        cfg = {**self.cfg, "limits": {**self.cfg["limits"], str(servo_id): [min(lo, edge), max(hi, edge)]}}
        result = self._execute({servo_id: to_range(start + delta)}, current, cfg, duration_ms, True)
        if not lo <= start <= hi:
            result["notes"].append(f"servo {servo_id} started at {start}, outside its limits {lo}-{hi}; "
                                   "it can only be nudged back towards them")
        result["started_at"] = start
        return result

    def _execute(self, targets: dict, current: dict[int, int], cfg: dict, duration_ms, wait: bool) -> dict:
        clean, duration, notes = plan_move(targets, current, cfg, duration_ms)
        self._write(encode_move(clean, duration))
        result: dict = {"commanded": clean, "duration_ms": duration, "notes": notes}
        if wait:
            self._sleep(duration / 1000 + 0.2)
            result["positions_after"] = self.positions()
        return result

    def hold(self) -> dict[int, int]:
        """Stop where the arm is: command every servo to its current position. A servo with an
        impossible reading is left out, so one bad sensor cannot block stopping the others."""
        current = {i: to_range(p) for i, p in self._read_positions(SERVO_IDS).items()
                   if PLAUSIBLE_MIN <= p <= PLAUSIBLE_MAX}
        if not current:
            raise ArmIOError("No servo reported a usable position, so the arm could not be held.")
        self._write(encode_move(current, 100))
        return current

    def grasp(self, close_to: int, servo_id: int = 1, step_units: int = 20, step_ms: int = 200,
              gap_units: int = 25, squeeze_units: int = 8, empty_closed: int | None = None,
              margin: int = 8, short_units: int = 8) -> dict:
        """Close one servo (the gripper) in small steps and report whether something stopped it.

        The command advances `step_units` at a time. A free servo follows within a few units;
        one blocked by an object falls behind. When the command is more than `gap_units` ahead
        of the measured position, or it ends more than `short_units` short of the target, the gripper
        has stalled. It is then commanded only
        `squeeze_units` past where it stopped, so it does not keep crushing the object.

        `empty_closed` is where the gripper stops when it closes on nothing (defaults to the
        gripper_empty_closed setting). A stall clearly short of it, by more than `margin`,
        means something is between the fingers. Without it, `holding` is None for a stall. Reaching
        `close_to` only counts as "not holding" when close_to is at or past empty_closed; otherwise
        an object that stops the fingers exactly at close_to would look like air, so it is None.
        """
        if servo_id not in SERVO_IDS:
            raise ArmError(f"Invalid servo id {servo_id}; use 1-6.")
        if not POS_MIN <= close_to <= POS_MAX:
            raise ArmError(f"close_to {close_to} is outside 0-1000 (servo units, not degrees).")
        if not (5 <= step_units <= 60 and 100 <= step_ms <= 1000):
            raise ArmError("step_units must be 5-60 and step_ms 100-1000.")
        if step_units * 1000 / step_ms > float(self.cfg["max_speed_units_per_s"]) > 0:
            raise ArmError("step_units / step_ms exceeds the speed guard; use smaller steps or a longer step_ms.")
        start = self.positions((servo_id,))[servo_id]
        lo, hi = config.limits_for(self.cfg, servo_id)
        target = min(max(close_to, lo), hi)
        notes: list[str] = []
        if target != close_to:
            notes.append(f"close_to {close_to} clamped to {target} (limits {lo}-{hi})")
        if empty_closed is None:
            empty_closed = self.cfg.get("gripper_empty_closed")
        direction = 1 if target >= start else -1
        cmd, pos, stalled, trace = start, start, False, [start]
        for _ in range(abs(target - start) // step_units + 3):
            if (target - cmd) * direction <= 0:
                break
            cmd += direction * step_units
            if (cmd - target) * direction > 0:
                cmd = target
            self._write(encode_move({servo_id: to_range(cmd)}, step_ms))
            self._sleep(step_ms / 1000 + 0.05)
            pos = self.positions((servo_id,))[servo_id]
            trace.append(pos)
            if (cmd - pos) * direction > gap_units:
                stalled = True
                break
        if not stalled and (target - pos) * direction > short_units:
            stalled = True          # stopped short of the last command by less than gap_units
        squeeze = None
        if stalled:
            squeeze = to_range(pos + direction * squeeze_units)
            self._write(encode_move({servo_id: squeeze}, 150))
            self._sleep(0.35)
            pos = self.positions((servo_id,))[servo_id]
            if empty_closed is None:
                holding = None
                notes.append("stalled, but gripper_empty_closed is not measured, so holding can't be "
                             "judged; look at the gripper, or run measure_empty_grip with nothing between the fingers")
            else:
                holding = (empty_closed - pos) * direction > margin
        elif empty_closed is not None and (empty_closed - target) * direction <= margin:
            holding = False        # it closed to where empty fingers meet without being stopped
        else:
            # It reached close_to, but close_to is short of where empty fingers meet (or that point is
            # unknown), so an object stopping the fingers exactly there looks the same as nothing.
            holding = None
            notes.append("reached close_to without stalling; that can't tell an object from air because "
                         "close_to is not past the point where empty fingers meet"
                         + (f" ({empty_closed})" if empty_closed is not None else " (unknown; about 620-625)")
                         + ". Use a larger close_to so a held object makes the gripper stall, and look")
        return {"servo": servo_id, "started_at": start, "target": target, "stopped_at": pos,
                "stalled": stalled, "holding": holding, "empty_closed": empty_closed,
                "squeeze_command": squeeze, "trace": trace, "notes": notes}

    def relax(self) -> None:
        """Power the servos down. The arm goes limp and will drop under gravity."""
        self._write(encode_off(SERVO_IDS))
