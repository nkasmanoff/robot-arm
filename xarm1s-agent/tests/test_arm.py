"""Hardware-free tests. Run from the project root:  python -m unittest discover -s tests -t ."""
import asyncio
import contextlib
import copy
import io
import os
import tempfile
import unittest
from unittest import mock

import numpy as np
from mcp.server.mcpserver.exceptions import ToolError

from tests.fake_hid import FakeController, FakeHid
from xarm_agent import arm as armmod
from xarm_agent import camera, config
from xarm_agent.arm import (Arm, ArmError, ArmIOError, HidTransport, encode_battery, encode_move,
                            encode_off, encode_read, parse_frame, parse_positions, plan_move)


def make_arm(positions=None, **kw):
    ctrl = FakeController(positions, **kw)
    transport = HidTransport(hid_module=FakeHid(ctrl))
    transport.open()
    cfg = config.load()
    return Arm(transport, cfg, sleep=lambda s: None), ctrl


class PacketTests(unittest.TestCase):
    def test_move_matches_documented_bytes(self):
        # servo 3 -> 500 in 1000 ms: 55 55 08 03 01 e8 03 03 f4 01
        self.assertEqual(encode_move({3: 500}, 1000).hex(" "), "55 55 08 03 01 e8 03 03 f4 01")

    def test_multi_servo_move_length_byte(self):
        pkt = encode_move({1: 100, 6: 900}, 500)
        self.assertEqual(pkt[2], len(pkt) - 2)
        self.assertEqual(pkt[4], 2)

    def test_read_and_off_match_documented_bytes(self):
        self.assertEqual(encode_read().hex(" "), "55 55 09 15 06 01 02 03 04 05 06")
        self.assertEqual(encode_off().hex(" "), "55 55 09 14 06 01 02 03 04 05 06")
        self.assertEqual(encode_battery().hex(" "), "55 55 02 0f")

    def test_parse_reply_ignores_padding(self):
        frame = bytes.fromhex("55 55 15 15 06 01 f4 01 02 e8 03 03 00 00 04 64 00 05 c8 00 06 2c 01").ljust(64, b"\0")
        cmd, params = parse_frame(frame)
        self.assertEqual(cmd, 0x15)
        self.assertEqual(parse_positions(params), {1: 500, 2: 1000, 3: 0, 4: 100, 5: 200, 6: 300})

    def test_garbage_is_rejected(self):
        with self.assertRaises(ArmIOError):
            parse_frame(b"\x01\x02\x03\x04")
        with self.assertRaises(ArmIOError):
            parse_frame(bytes.fromhex("55 55 14 15 06 01"))


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()
        self.cur = {i: 500 for i in range(1, 7)}

    def test_clamps_to_limits(self):
        clean, _, notes = plan_move({"2": 900}, self.cur, self.cfg, 5000)
        self.assertEqual(clean, {2: 850})
        self.assertTrue(any("clamped" in n for n in notes))

    def test_speed_guard_lengthens_move(self):
        _, duration, notes = plan_move({4: 800}, self.cur, self.cfg, 300)   # 300 units at 400/s
        self.assertEqual(duration, 750)
        self.assertTrue(notes)

    def test_slow_request_is_left_alone(self):
        _, duration, notes = plan_move({4: 520}, self.cur, self.cfg, 2000)
        self.assertEqual((duration, notes), (2000, []))

    def test_rejects_degrees_and_bad_ids(self):
        with self.assertRaisesRegex(ArmError, "not degrees"):
            plan_move({3: 1500}, self.cur, self.cfg, 1000)
        with self.assertRaises(ArmError):
            plan_move({7: 500}, self.cur, self.cfg, 1000)
        with self.assertRaises(ArmError):
            plan_move({"x": 500}, self.cur, self.cfg, 1000)
        with self.assertRaises(ArmError):
            plan_move({}, self.cur, self.cfg, 1000)


class ArmTests(unittest.TestCase):
    def test_positions_and_battery(self):
        arm, _ = make_arm({1: 111, 2: 222, 3: 333, 4: 444, 5: 555, 6: 666})
        self.assertEqual(arm.positions()[4], 444)
        self.assertEqual(arm.battery_voltage(), 7.68)

    def test_battery_unsupported_returns_none_once(self):
        arm, ctrl = make_arm(supports_battery=False)
        self.assertIsNone(arm.battery_voltage())
        n = len(ctrl.writes)
        self.assertIsNone(arm.battery_voltage())
        self.assertEqual(len(ctrl.writes), n, "should not ask again after the first failure")

    def test_move_sends_clamped_packet_and_reports_after(self):
        arm, ctrl = make_arm()
        res = arm.move({"3": 600, "5": 1000}, duration_ms=2000)
        moved, duration = ctrl.moves[-1]
        self.assertEqual(moved, {3: 600, 5: 850})
        self.assertEqual(duration, 2000)
        self.assertEqual(res["positions_after"][3], 600)
        self.assertTrue(res["notes"])

    def test_invalid_move_sends_nothing(self):
        arm, ctrl = make_arm()
        with self.assertRaises(ArmError):
            arm.move({9: 100})
        self.assertEqual(ctrl.moves, [])

    def test_hold_commands_current_positions(self):
        arm, ctrl = make_arm({1: 400, 2: 410, 3: 420, 4: 430, 5: 440, 6: 450})
        arm.hold()
        self.assertEqual(ctrl.moves[-1][0], {1: 400, 2: 410, 3: 420, 4: 430, 5: 440, 6: 450})

    def test_nudge_outside_limits_never_goes_the_wrong_way(self):
        for start, delta, expected in [(900, 30, 900), (900, -30, 870), (100, -30, 100),
                                       (100, 30, 130), (840, 30, 850), (500, 30, 530)]:
            arm, ctrl = make_arm({i: 500 for i in range(1, 7)} | {4: start})
            res = arm.nudge(4, delta)
            self.assertEqual(ctrl.moves[-1][0], {4: expected}, (start, delta))
            self.assertEqual(res["started_at"], start)
            self.assertEqual(arm.cfg["limits"]["4"], [150, 850])

    def test_slightly_negative_position(self):
        arm, ctrl = make_arm({i: 500 for i in range(1, 7)} | {3: -5})
        self.assertEqual(arm.positions()[3], -5)
        self.assertEqual(arm.hold()[3], 0)
        self.assertEqual(ctrl.moves[-1][0][3], 0)

    def test_impossible_reading_blocks_moves_but_not_hold(self):
        arm, ctrl = make_arm({i: 500 for i in range(1, 7)} | {3: -9000})
        with self.assertRaisesRegex(ArmIOError, "impossible"):
            arm.move({4: 550})
        self.assertEqual(ctrl.moves, [])
        arm.hold()
        self.assertEqual(sorted(ctrl.moves[-1][0]), [1, 2, 4, 5, 6])

    def test_servo_missing_from_one_reply_is_retried(self):
        arm, ctrl = make_arm()
        real, short = ctrl.handle, [encode_read((1, 2, 3, 4, 6))]
        ctrl.handle = lambda p: real(short.pop() if short else p)
        self.assertEqual(arm.positions()[5], 500)
        ctrl.handle = lambda p: real(encode_read((1, 2, 3, 4, 6)))
        with self.assertRaisesRegex(ArmIOError, r"did not report servo\(s\) \[5\]"):
            arm.positions()

    def test_relax(self):
        arm, ctrl = make_arm()
        arm.relax()
        self.assertEqual(ctrl.off_count, 1)

    def test_stale_reports_are_drained(self):
        arm, ctrl = make_arm({i: 500 for i in range(1, 7)})
        ctrl.inbox.append(bytes.fromhex("55 55 04 15 00 00").ljust(64, b"\0"))  # stale junk, wrong shape
        self.assertEqual(arm.positions()[1], 500)

    def test_silent_controller_raises_io_error(self):
        arm, ctrl = make_arm()
        ctrl.handle = lambda packet: None
        armmod_time = armmod.time
        real_monotonic = armmod_time.monotonic
        t = [0.0]
        armmod_time.monotonic = lambda: (t.__setitem__(0, t[0] + 0.6) or t[0])  # fast-forward the clock
        try:
            with self.assertRaisesRegex(ArmIOError, "powered on"):
                arm.positions()
        finally:
            armmod_time.monotonic = real_monotonic


class TransportTests(unittest.TestCase):
    def test_missing_device_lists_what_was_seen(self):
        t = HidTransport(hid_module=FakeHid(present=False))
        with self.assertRaisesRegex(ArmIOError, "05ac:0250"):
            t.open()

    def test_serial_filter(self):
        t = HidTransport(serial="NOPE", hid_module=FakeHid())
        with self.assertRaises(ArmIOError):
            t.open()
        t = HidTransport(serial="ABC123", hid_module=FakeHid())
        t.open()
        self.assertEqual(t.info["serial_number"], "ABC123")


class CalibrationTests(unittest.TestCase):
    def test_only_complete_calibration_counts(self):
        from xarm_agent.__main__ import apply_calibration
        ids = range(1, 7)
        with contextlib.redirect_stdout(io.StringIO()):
            cfg = copy.deepcopy(config.DEFAULTS)
            self.assertEqual(apply_calibration(cfg, {i: 200 for i in ids}, {i: 800 for i in ids} | {2: 210}), [2])
            self.assertFalse(cfg["calibrated"])
            self.assertEqual(cfg["limits"]["2"], [150, 850])
            self.assertEqual(apply_calibration(cfg, {i: -5 for i in ids}, {i: 800 for i in ids}), [])
            self.assertTrue(cfg["calibrated"])
            self.assertEqual(cfg["limits"]["1"], [10, 790])


class ConfigAndCameraTests(unittest.TestCase):
    def test_config_roundtrip_merges_defaults(self):
        old = os.environ.get("XARM_AGENT_HOME")
        with tempfile.TemporaryDirectory() as d:
            os.environ["XARM_AGENT_HOME"] = d
            try:
                cfg = config.load()
                cfg["limits"]["2"] = [100, 900]
                cfg["poses"]["home"] = {"1": 500}
                config.save(cfg)
                again = config.load()
                self.assertEqual(again["limits"]["2"], [100, 900])
                self.assertEqual(again["limits"]["3"], [150, 850])      # default kept
                self.assertEqual(again["poses"]["home"], {"1": 500})
            finally:
                if old is None:
                    os.environ.pop("XARM_AGENT_HOME")
                else:
                    os.environ["XARM_AGENT_HOME"] = old

    def test_jpeg_encoding_downsizes(self):
        frame = np.full((1080, 1920, 3), 120, np.uint8)
        data = camera.encode_jpeg(frame, max_width=1024)
        self.assertTrue(data.startswith(b"\xff\xd8"))
        import cv2
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(img.shape[:2], (576, 1024))


class FakePicamera2:
    """Stands in for picamera2.Picamera2: one camera module, dark first frames."""
    cameras = [{"Model": "imx708", "Id": "/base/axi/pcie@120000/rp1/i2c@88000/imx708@1a", "Num": 0}]
    opened = []

    def __init__(self, camera_num=0):
        if camera_num >= len(self.cameras):
            raise IndexError("camera_num out of range")
        self.num, self.config, self.started, self.closed, self.reads = camera_num, None, False, False, 0
        FakePicamera2.opened.append(self)

    @classmethod
    def global_camera_info(cls):
        return cls.cameras

    def create_video_configuration(self, main):
        return {"main": main}

    def configure(self, cfg):
        self.config = cfg

    def start(self):
        self.started = True

    def capture_array(self, name):
        self.reads += 1
        w, h = self.config["main"]["size"]
        return np.full((h, w, 3), 0 if self.reads < 3 else 100, np.uint8)

    def stop(self):
        self.started = False

    def close(self):
        self.closed = True


class CameraBackendTests(unittest.TestCase):
    def setUp(self):
        self.real_cls, self.real_platform = camera._picamera2_class, camera.sys.platform
        FakePicamera2.opened = []

    def tearDown(self):
        camera._picamera2_class, camera.sys.platform = self.real_cls, self.real_platform

    def use(self, cls, platform="linux"):
        camera._picamera2_class = lambda: cls
        camera.sys.platform = platform

    def test_auto_picks_picamera2_for_a_pi_camera_module(self):
        self.use(FakePicamera2)
        self.assertEqual(camera.resolve_backend("auto"), "picamera2")

    def test_auto_uses_opencv_on_mac_without_picamera2_or_with_only_usb(self):
        self.use(FakePicamera2, "darwin")
        self.assertEqual(camera.resolve_backend("auto"), "opencv")
        self.use(None)
        self.assertEqual(camera.resolve_backend("auto"), "opencv")

        class UsbOnly(FakePicamera2):
            cameras = [{"Id": "/base/axi/pcie@120000/rp1/usb@200000-1:1.0-046d:0825", "Num": 0}]
        self.use(UsbOnly)
        self.assertEqual(camera.resolve_backend("auto"), "opencv")

    def test_explicit_and_unknown_backends(self):
        self.use(None)
        self.assertEqual(camera.resolve_backend("picamera2"), "picamera2")
        with self.assertRaisesRegex(camera.CameraError, "Unknown camera backend"):
            camera.resolve_backend("v4l")

    def test_picamera2_capture_waits_for_exposure_and_closes(self):
        self.use(FakePicamera2)
        frame = camera.grab_frame(0, warmup=4, backend="picamera2")
        self.assertEqual(frame.shape, (720, 1280, 3))
        self.assertGreater(frame.mean(), 3)
        cam = FakePicamera2.opened[-1]
        self.assertEqual(cam.config["main"]["format"], "RGB888")
        self.assertTrue(cam.closed)
        self.assertFalse(cam.started)
        self.assertTrue(camera.capture_jpeg(0, 640, backend="auto").startswith(b"\xff\xd8"))

    def test_picamera2_errors_are_camera_errors(self):
        self.use(None)
        with self.assertRaisesRegex(camera.CameraError, "apt install python3-picamera2"):
            camera.grab_frame(0, backend="picamera2")
        self.use(FakePicamera2)
        with self.assertRaisesRegex(camera.CameraError, "Could not open Pi camera 3"):
            camera.grab_frame(3, backend="picamera2")

    def test_probe_only_tries_cameras_libcamera_lists(self):
        self.use(FakePicamera2)
        found = camera.probe_cameras(4)
        self.assertEqual([(c["index"], c["backend"], c["ok"]) for c in found], [(0, "picamera2", True)])


class ServerTests(unittest.TestCase):
    def setUp(self):
        from xarm_agent import server
        self.server = server
        self.tmp = tempfile.TemporaryDirectory()
        self.old_home = os.environ.get("XARM_AGENT_HOME")
        os.environ["XARM_AGENT_HOME"] = self.tmp.name
        self.arm, self.ctrl = make_arm()
        server._state["arm"] = self.arm

    def tearDown(self):
        self.server._state["arm"] = None
        if self.old_home is None:
            os.environ.pop("XARM_AGENT_HOME", None)
        else:
            os.environ["XARM_AGENT_HOME"] = self.old_home
        self.tmp.cleanup()

    def test_tools_are_registered(self):
        names = {t.name for t in asyncio.run(self.server.mcp.list_tools())}
        self.assertEqual(names, {"arm_status", "move_servos", "move_servo", "nudge_servo", "hold_position",
                                 "save_pose", "list_poses", "go_to_pose", "look", "recent_actions",
                                 "dry_run_plan", "run_plan", "grasp", "measure_empty_grip", "move_tip"})

    def test_status_tool(self):
        out = asyncio.run(self.server.arm_status())
        self.assertEqual(len(out["servos"]), 6)
        self.assertEqual(out["servos"][0]["name"], "gripper")
        self.assertIn("warning", out)       # not calibrated yet

    def test_move_through_mcp_protocol(self):
        result = asyncio.run(self.server.mcp.call_tool("move_servos", {"targets": {"3": 560}, "duration_ms": 1500}))
        self.assertEqual(self.ctrl.moves[-1], ({3: 560}, 1500))
        self.assertIn("560", str(result))

    def test_nudge_and_pose_flow(self):
        asyncio.run(self.server.nudge_servo(4, -50, 1000))
        self.assertEqual(self.ctrl.positions[4], 450)
        asyncio.run(self.server.save_pose("Home"))
        asyncio.run(self.server.save_pose("gripper_open", [1]))
        asyncio.run(self.server.move_servo(4, 600, 1000))
        res = asyncio.run(self.server.go_to_pose("home", 1000))
        self.assertEqual(self.ctrl.positions[4], 450)
        self.assertEqual(res["pose"], "home")
        self.assertEqual(config.load()["poses"]["gripper_open"], {"1": 500})
        with self.assertRaisesRegex(ToolError, "No pose called 'nope'"):
            asyncio.run(self.server.go_to_pose("nope"))

    def test_hold_position(self):
        out = asyncio.run(self.server.hold_position())
        self.assertEqual(self.ctrl.moves[-1][0], out["holding_at"])

    def test_look_returns_image(self):
        calls = []

        def fake_grab(index, backend="auto"):
            calls.append((index, backend))
            return np.full((480, 640, 3), 90, np.uint8)

        with mock.patch.object(self.server.camera, "grab_frame", fake_grab):
            img, text = asyncio.run(self.server.look())
        self.assertEqual(calls, [(0, "auto")])
        self.assertTrue(img.data.startswith(b"\xff\xd8"))
        self.assertIn("crop=[0.0, 0.0, 1.0, 1.0]", text)

    def test_usb_failure_drops_connection_for_reconnect(self):
        self.ctrl.handle = lambda p: None
        self.server._state["arm"] = self.arm
        real = armmod.time.monotonic
        t = [0.0]
        armmod.time.monotonic = lambda: (t.__setitem__(0, t[0] + 0.6) or t[0])
        try:
            with self.assertRaisesRegex(ToolError, "powered on"):
                asyncio.run(self.server.arm_status())
        finally:
            armmod.time.monotonic = real
        self.assertIsNone(self.server._state["arm"])

    def test_errors_reach_the_agent_with_their_message(self):
        """Through the real MCP call path, not just the Python function."""
        async def go():
            return await self.server.mcp.call_tool("move_servo", {"servo_id": 3, "position": 1500})
        with self.assertRaisesRegex(ToolError, "not degrees"):
            asyncio.run(go())


if __name__ == "__main__":
    unittest.main()
