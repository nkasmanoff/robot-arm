"""Bluetooth transport tests against a fake `bleak` module (no radio needed)."""
import contextlib
import io
import os
import tempfile
import types
import unittest
from unittest import mock

from tests.fake_hid import FakeController, FakeHid
from xarm_agent import __main__ as cli
from xarm_agent import ble, config
from xarm_agent.arm import Arm, ArmError, ArmIOError, HidTransport

ADDRESS = "AAAA-1"


def fake_bleak(ctrl, present=True, has_service=True, chunk=10):
    state = types.SimpleNamespace(client=None, connects=0)

    class Scanner:
        @staticmethod
        async def find_device_by_address(address, timeout):
            return types.SimpleNamespace(name="xArm", address=address) if present else None

    class Client:
        def __init__(self, device, disconnected_callback, timeout):
            self.drop = lambda: disconnected_callback(self)
            char = types.SimpleNamespace()
            service = types.SimpleNamespace(get_characteristic=lambda uuid: char)
            self.services = types.SimpleNamespace(get_service=lambda uuid: service if has_service else None)
            self.disconnected = False
            state.client = self

        async def connect(self):
            state.connects += 1

        async def start_notify(self, char, callback):
            self.callback = callback

        async def write_gatt_char(self, char, data, response):
            ctrl.handle(bytes(data))
            while ctrl.inbox:
                raw = ctrl.inbox.pop(0)
                frame = raw[:raw[2] + 2]
                for i in range(0, len(frame), chunk):   # replies arrive in pieces
                    self.callback(char, bytearray(frame[i:i + chunk]))

        async def disconnect(self):
            self.disconnected = True

    return types.SimpleNamespace(BleakScanner=Scanner, BleakClient=Client, state=state)


class BleTests(unittest.TestCase):
    def make(self, **kw):
        ctrl = FakeController({1: 489, 2: 500, 3: 53, 4: 320, 5: 299, 6: 497})
        mod = fake_bleak(ctrl, **kw)
        t = ble.BleTransport(ADDRESS, bleak_module=mod)
        self.addCleanup(t.close)
        return t, ctrl, mod

    def test_read_move_and_close(self):
        t, ctrl, mod = self.make()
        t.open()
        arm = Arm(t, config.load(), sleep=lambda s: None)
        self.assertEqual(arm.positions()[3], 53)
        self.assertEqual(arm.battery_voltage(), 7.68)
        self.assertEqual(arm.nudge(6, 30)["positions_after"][6], 527)
        self.assertEqual(ctrl.moves[-1][0], {6: 527})
        arm.close()
        self.assertTrue(mod.state.client.disconnected)
        with self.assertRaisesRegex(ArmIOError, "not connected"):
            arm.positions()

    def test_lost_connection_is_an_io_error(self):
        t, _, mod = self.make()
        t.open()
        mod.state.client.drop()
        with self.assertRaisesRegex(ArmIOError, "lost"):
            t.write(b"x")

    def test_arm_not_found_or_wrong_device(self):
        t, _, _ = self.make(present=False)
        with self.assertRaisesRegex(ArmIOError, "not found"):
            t.open()
        t, _, mod = self.make(has_service=False)
        with self.assertRaisesRegex(ArmIOError, "data channel"):
            t.open()
        self.assertTrue(mod.state.client.disconnected)

    def test_frame_buffer_splits_joins_and_resyncs(self):
        a, b = bytes.fromhex("55 55 04 0f 2e 1f"), bytes.fromhex("55 55 02 0f")
        buf = ble.FrameBuffer()
        self.assertEqual(buf.feed(b"\x01\x02" + a + b[:1]), [a])
        self.assertEqual(buf.feed(b[1:]), [b])
        self.assertEqual(buf.feed(a + b), [a, b])


class ConnectTests(unittest.TestCase):
    def connect(self, usb, **cfg):
        opened = []
        fake = types.SimpleNamespace(open=lambda: opened.append("ble"))
        hid = HidTransport(hid_module=FakeHid(present=usb))
        with mock.patch("xarm_agent.arm.HidTransport", return_value=hid), \
             mock.patch("xarm_agent.ble.BleTransport", return_value=fake):
            arm = Arm.connect(cfg={**config.DEFAULTS, **cfg})
        return "ble" if opened else "usb", arm

    def test_auto_prefers_usb_then_saved_bluetooth(self):
        self.assertEqual(self.connect(True, ble_address=ADDRESS)[0], "usb")
        self.assertEqual(self.connect(False, ble_address=ADDRESS)[0], "ble")
        self.assertEqual(self.connect(True, ble_address=ADDRESS, connection="bluetooth")[0], "ble")

    def test_bluetooth_is_never_used_without_a_chosen_arm(self):
        with self.assertRaisesRegex(ArmIOError, "xarm-agent bluetooth"):
            self.connect(False)
        with self.assertRaises(ArmError):
            self.connect(False, connection="bluetooth")

    def test_usb_mode_does_not_fall_back(self):
        with self.assertRaises(ArmIOError):
            self.connect(False, ble_address=ADDRESS, connection="usb")


class CommandTests(unittest.TestCase):
    def run_cli(self, arms, *argv):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, XARM_AGENT_HOME=d), \
             mock.patch("xarm_agent.ble.scan", return_value=arms), contextlib.redirect_stdout(io.StringIO()):
            return cli.main(["bluetooth", *argv]), config.load()["ble_address"]

    def test_single_arm_is_saved(self):
        self.assertEqual(self.run_cli([{"name": "xArm", "address": "A", "rssi": -50}]), (0, "A"))

    def test_several_arms_need_a_choice(self):
        arms = [{"name": "xArm", "address": a, "rssi": -50} for a in "AB"]
        self.assertEqual(self.run_cli(arms), (1, None))
        self.assertEqual(self.run_cli(arms, "--address", "b"), (0, "B"))
        self.assertEqual(self.run_cli(arms, "--address", "C"), (1, None))


if __name__ == "__main__":
    unittest.main()
