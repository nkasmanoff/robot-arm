"""Tests for the planning layer: camera views, plan checking/running, grasp, journal, and the
new MCP tools (run against the simulated arm). No hardware needed."""
import asyncio
import copy
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from xarm_agent import arm as armmod
from xarm_agent import camera, config, journal, plan, sim
from xarm_agent.arm import ArmError, ArmIOError


def sim_arm(object_at=None, **cfg_changes):
    cfg = config.load()
    cfg.update(cfg_changes)
    arm = sim.make_arm(cfg)
    arm.t._hid.controller.object_at = object_at       # the pretend object the gripper stalls on
    return arm, arm.t._hid.controller


class TempHome(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._env = {k: os.environ.get(k) for k in ("XARM_AGENT_HOME", "XARM_SIMULATE", "XARM_SIM_OBJECT")}
        os.environ["XARM_AGENT_HOME"] = self.tmp.name
        os.environ.pop("XARM_SIMULATE", None)
        os.environ.pop("XARM_SIM_OBJECT", None)
        plan.abort.clear()

    def tearDown(self):
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        plan.abort.clear()
        self.tmp.cleanup()


class CameraViewTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.full((1080, 1920, 3), 100, np.uint8)

    def decode(self, data):
        import cv2
        return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)

    def test_crop_validation(self):
        self.assertIsNone(camera.parse_crop(None))
        self.assertEqual(camera.parse_crop([0.1, 0.2, 0.6, 0.9]), (0.1, 0.2, 0.6, 0.9))
        for bad in ([0.5, 0.5, 0.4, 0.9], [0, 0, 1.2, 1], [0, 0, 0.02, 1], [0, 0, 1], "abc"):
            with self.assertRaises(camera.CameraError, msg=str(bad)):
                camera.parse_crop(bad)

    def test_crop_and_zoom_size(self):
        data, info = camera.render_view(self.frame, [0.5, 0.5, 1.0, 1.0], zoom=2, max_width=1024)
        self.assertEqual(self.decode(data).shape[:2], (576, 1024))      # 960x540 region, zoomed, capped
        self.assertEqual(info["crop"], [0.5, 0.5, 1.0, 1.0])
        self.assertEqual(info["frame"], [1920, 1080])

    def test_zoom_is_limited_and_never_exceeds_max_width(self):
        _, info = camera.render_view(self.frame, [0.0, 0.0, 0.25, 0.25], zoom=99, max_width=1500)
        self.assertEqual(info["zoom"], 4.0)
        self.assertLessEqual(info["size"][0], 1500)

    def test_no_grid_leaves_picture_flat(self):
        img = self.decode(camera.render_view(self.frame, max_width=640)[0])
        self.assertLess(int(img.std()), 3)

    def test_grid_lines_are_in_full_frame_coordinates(self):
        data, _ = camera.render_view(self.frame, grid=True, max_width=1000)
        img = self.decode(data)
        x = round(0.5 * (img.shape[1] - 1))
        b, g, r = (int(v) for v in img[300, x])
        self.assertGreater(g, 140)          # the 0.5 line is blended cyan (JPEG smears its colour a little)
        self.assertGreater(g - b, 20)
        self.assertLess(abs(int(img[300, x + 40][1]) - int(img[300, x + 40][0])), 5)   # background is grey
        # in a crop covering 0.5-1.0 the 0.6 line sits 20% of the way across the picture
        data, _ = camera.render_view(self.frame, [0.5, 0.0, 1.0, 1.0], grid=True, max_width=1000)
        img = self.decode(data)
        x = round(0.2 * (img.shape[1] - 1))
        self.assertGreater(int(img[300, x][1]), 140)

    def test_synthetic_frame_follows_joints(self):
        a = sim.synthetic_frame({1: 300, 2: 500, 3: 500, 4: 500, 5: 500, 6: 500})
        b = sim.synthetic_frame({1: 300, 2: 500, 3: 500, 4: 500, 5: 650, 6: 500})
        self.assertEqual(a.shape, (720, 1280, 3))
        self.assertGreater(int(np.abs(a.astype(int) - b.astype(int)).sum()), 1000)


class PlanCheckTests(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()
        self.start = {i: 500 for i in range(1, 7)}

    def test_clean_plan_predicts_clamps_and_durations(self):
        steps = [{"action": "move", "targets": {"6": 560}, "duration_ms": 2000, "expect": "base turned"},
                 {"action": "nudge", "servo_id": 4, "delta": -60, "duration_ms": 1000, "expect": "elbow lower"},
                 {"action": "wait", "ms": 500, "expect": "settled"}]
        out = plan.check(steps, self.start, self.cfg)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["steps"][0]["targets"], {6: 560})
        self.assertEqual(out["steps"][1]["targets"], {4: 440})
        self.assertEqual(out["end_positions"][4], 440)
        self.assertEqual(out["total_seconds"], 3.5)

    def test_speed_guard_lengthens_a_step(self):
        out = plan.check([{"action": "move", "targets": {"5": 800}, "duration_ms": 300, "expect": "x"}],
                         self.start, self.cfg)
        self.assertEqual(out["steps"][0]["duration_ms"], 750)           # 300 units at 400 units/s
        self.assertTrue(out["steps"][0]["notes"])

    def test_errors_name_the_step(self):
        steps = [{"action": "move", "targets": {"9": 500}},
                 {"action": "pose", "name": "nowhere"},
                 {"action": "fly"},
                 "not a step",
                 {"action": "move", "targets": {"3": 5000}}]
        out = plan.check(steps, self.start, self.cfg)
        self.assertFalse(out["ok"])
        text = " | ".join(out["errors"])
        for needle in ("step 0", "servo id 9", "step 1", "nowhere", "step 2", "fly", "step 3", "step 4", "not degrees"):
            self.assertIn(needle, text)

    def test_warnings(self):
        steps = [{"action": "move", "targets": {"2": 900}}, {"action": "move", "targets": {"5": 100}}]
        out = plan.check(steps, self.start, self.cfg)
        text = " | ".join(out["warnings"])
        self.assertTrue(out["ok"])
        self.assertIn("clamped", text)                  # 900 and 100 are outside the default 150-850
        self.assertIn("uncalibrated", text)
        self.assertIn("no 'expect'", text)
        long = plan.check([{"action": "wait", "ms": 1, "expect": "x"}] * 31, self.start, self.cfg)
        self.assertIn("31 steps", " ".join(long["warnings"]))

    def test_big_jump_warning(self):
        cfg = {**self.cfg, "big_jump_units": 100}
        out = plan.check([{"action": "move", "targets": {"4": 700}, "expect": "x"}], self.start, cfg)
        self.assertIn("travels 200 units", " ".join(out["warnings"]))

    def test_pose_step_uses_saved_pose(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["poses"]["home"] = {"6": 520, "5": 480}
        out = plan.check([{"action": "pose", "name": "Home", "expect": "x"}], self.start, cfg)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["end_positions"][6], 520)

    def test_empty_plan_is_an_error(self):
        self.assertFalse(plan.check([], self.start, self.cfg)["ok"])
        self.assertFalse(plan.check("move", self.start, self.cfg)["ok"])


class GraspTests(unittest.TestCase):
    def test_reaching_a_target_short_of_the_empty_position_is_undecided(self):
        arm, ctrl = sim_arm()
        res = arm.grasp(600, empty_closed=623)
        self.assertFalse(res["stalled"])
        self.assertIsNone(res["holding"])
        self.assertIn("larger close_to", " ".join(res["notes"]))
        self.assertEqual(res["stopped_at"], 600)
        self.assertEqual(res["trace"][0], 300)

    def test_closing_freely_past_the_empty_position_is_not_holding(self):
        arm, _ = sim_arm(object_at=640)          # nothing in reach: the fingers meet at 623
        arm.t._hid.controller.object_at = None
        res = arm.grasp(625, empty_closed=623)
        self.assertFalse(res["holding"])

    def test_object_exactly_at_close_to_is_not_reported_as_air(self):
        # Seen twice on 2026-12-21: a pen stopped the gripper at the target and grasp said holding=false.
        arm, _ = sim_arm(object_at=610)
        self.assertIsNot(arm.grasp(610)["holding"], False)
        self.assertIsNot(arm.grasp(610, empty_closed=623)["holding"], False)

    def test_stopping_a_little_short_of_the_target_is_a_stall(self):
        # The real pen grasp: command reached 620, gripper stuck at 604, never 25 behind.
        arm, _ = sim_arm(object_at=604)
        res = arm.grasp(620, empty_closed=623)
        self.assertTrue(res["stalled"])
        self.assertTrue(res["holding"])

    def test_object_stalls_the_gripper_and_is_not_crushed(self):
        arm, ctrl = sim_arm(object_at=560)
        res = arm.grasp(640, empty_closed=623)
        self.assertTrue(res["stalled"])
        self.assertTrue(res["holding"])
        self.assertEqual(res["stopped_at"], 560)
        self.assertEqual(res["squeeze_command"], 568)                     # only 8 past the contact point
        self.assertLess(ctrl.moves[-1][0][1], 600)                        # never commanded the full 640

    def test_stall_without_reference_is_undecided(self):
        arm, _ = sim_arm(object_at=560)
        res = arm.grasp(640)
        self.assertTrue(res["stalled"])
        self.assertIsNone(res["holding"])
        self.assertIn("gripper_empty_closed", " ".join(res["notes"]))

    def test_closing_on_nothing_stalls_at_the_empty_position(self):
        arm, _ = sim_arm()
        res = arm.grasp(700, empty_closed=623)
        self.assertTrue(res["stalled"])
        self.assertEqual(res["stopped_at"], 623)
        self.assertFalse(res["holding"])

    def test_thin_object_near_the_empty_position_is_not_holding(self):
        arm, _ = sim_arm(object_at=620)
        self.assertFalse(arm.grasp(700, empty_closed=623)["holding"])    # 3 units short is within the margin

    def test_reference_comes_from_settings(self):
        arm, _ = sim_arm(object_at=560, gripper_empty_closed=623)
        self.assertTrue(arm.grasp(640)["holding"])

    def test_bad_arguments(self):
        arm, _ = sim_arm()
        for kwargs in ({"close_to": 1500}, {"close_to": 600, "servo_id": 9},
                       {"close_to": 600, "step_units": 2}, {"close_to": 600, "step_units": 60, "step_ms": 100}):
            with self.assertRaises(ArmError, msg=str(kwargs)):
                arm.grasp(**kwargs)

    def test_close_to_is_clamped_to_limits(self):
        arm, _ = sim_arm()
        res = arm.grasp(900)
        self.assertEqual(res["target"], 850)
        self.assertTrue(res["notes"])


class PlanRunTests(TempHome):
    STEPS = [{"id": "a", "action": "move", "targets": {"6": 540}, "duration_ms": 500, "expect": "base turned"},
             {"id": "b", "action": "move", "targets": {"5": 520, "4": 480}, "duration_ms": 500, "expect": "reach"},
             {"id": "c", "action": "nudge", "servo_id": 3, "delta": 30, "duration_ms": 500, "expect": "wrist up"}]

    def test_runs_all_steps(self):
        arm, ctrl = sim_arm()
        out = plan.run(arm, self.STEPS)
        self.assertEqual((out["ran"], out["next_index"], out["done"], out["stopped"]), ([0, 1, 2], 3, True, None))
        self.assertEqual(ctrl.positions[6], 540)
        self.assertEqual(ctrl.positions[3], 530)
        self.assertEqual(out["results"][0]["expect"], "base turned")

    def test_chunks_and_resume(self):
        arm, ctrl = sim_arm(max_plan_chunk=2)
        first = plan.run(arm, self.STEPS)
        self.assertEqual((first["ran"], first["next_index"], first["done"]), ([0, 1], 2, False))
        self.assertEqual(ctrl.positions[3], 500)                        # step 2 has not run
        second = plan.run(arm, self.STEPS, start_at=first["next_index"])
        self.assertEqual((second["ran"], second["done"]), ([2], True))

    def test_max_steps_argument(self):
        arm, _ = sim_arm()
        self.assertEqual(plan.run(arm, self.STEPS, max_steps=1)["ran"], [0])

    def test_plan_with_errors_moves_nothing(self):
        arm, ctrl = sim_arm()
        before = dict(ctrl.positions)
        with self.assertRaisesRegex(ArmError, "Plan not run.*step 1"):
            plan.run(arm, [self.STEPS[0], {"action": "pose", "name": "nowhere"}])
        self.assertEqual(ctrl.positions, before)

    def test_bad_start_at(self):
        arm, _ = sim_arm()
        with self.assertRaisesRegex(ArmError, "start_at"):
            plan.run(arm, self.STEPS, start_at=7)

    def test_stops_when_a_joint_ends_far_from_its_target(self):
        arm, ctrl = sim_arm(object_at=560)               # blocks servo 1 below the target we ask for
        steps = [{"id": "close", "action": "move", "targets": {"1": 700}, "duration_ms": 1000, "expect": "closed"},
                 {"id": "never", "action": "move", "targets": {"6": 520}, "expect": "x"}]
        out = plan.run(arm, steps)
        self.assertEqual(out["ran"], [0])
        self.assertIn("close ended 140 units from its target", out["stopped"])
        self.assertFalse(out["done"])
        self.assertEqual(ctrl.positions[6], 500)

    def test_hold_position_flag_stops_after_current_step(self):
        arm, ctrl = sim_arm()
        real_sleep = arm._sleep
        arm._sleep = lambda s: (plan.abort.set(), real_sleep(s))[1]
        out = plan.run(arm, self.STEPS)
        self.assertEqual(out["ran"], [0])
        self.assertEqual(out["stopped"], "stopped by hold_position")

    def test_usb_failure_reports_progress(self):
        arm, _ = sim_arm()
        real_move, calls = arm.move, []

        def flaky(targets, duration_ms=1000, wait=True):
            calls.append(1)
            if len(calls) == 2:
                raise ArmIOError("link lost")
            return real_move(targets, duration_ms, wait)
        arm.move = flaky
        with self.assertRaisesRegex(ArmIOError, r"link lost.*stopped at b.*completed in this call: 0"):
            plan.run(arm, self.STEPS)

    def test_step_error_stops_with_message_and_retry_index(self):
        arm, _ = sim_arm()
        real_nudge = arm.nudge
        arm.nudge = lambda *a, **k: (_ for _ in ()).throw(ArmError("joint 3 refused"))
        out = plan.run(arm, self.STEPS)
        self.assertEqual((out["ran"], out["next_index"]), ([0, 1], 2))      # retry from the step that failed
        self.assertIn("c failed: joint 3 refused", out["stopped"])
        arm.nudge = real_nudge


class JournalTests(TempHome):
    def test_record_and_recent(self):
        for i in range(5):
            journal.record("move_servo", {"servo_id": i}, True, {"commanded": {1: i}})
        journal.record("look", {}, False, "no camera")
        rows = journal.recent(3)
        self.assertEqual([r["tool"] for r in rows], ["move_servo", "move_servo", "look"])
        self.assertFalse(rows[-1]["ok"])
        self.assertEqual([r["tool"] for r in journal.recent(10, {"look"})], ["look"])

    def test_long_values_are_truncated_and_bad_lines_skipped(self):
        journal.record("x", {"big": "y" * 5000}, True, "ok")
        path = next((config.home() / "sessions").glob("*.jsonl"))
        with path.open("a") as fh:
            fh.write("{not json\n")
        rows = journal.recent(5)
        self.assertEqual(len(rows), 1)
        self.assertIn("truncated", str(rows[0]["args"]))

    def test_unwritable_journal_never_raises(self):
        with mock.patch.object(journal, "_path", side_effect=OSError("read-only")):
            journal.record("x", {}, True, "ok")          # must not raise


class ServerPlanningTests(TempHome):
    def setUp(self):
        super().setUp()
        os.environ["XARM_SIMULATE"] = "1"
        from xarm_agent import server
        self.server = server
        server._state["arm"] = None                         # forces the simulated arm to be created

    def tearDown(self):
        self.server._state["arm"] = None
        super().tearDown()

    def call(self, name, **args):
        return asyncio.run(self.server.mcp.call_tool(name, args))

    def test_status_says_simulated(self):
        self.assertTrue(asyncio.run(self.server.arm_status())["simulated"])

    def test_look_crop_grid_and_save(self):
        img, text = asyncio.run(self.server.look(crop=[0.1, 0.3, 0.7, 0.9], zoom=2, grid=True,
                                                 save_as="Before Step/3!!"))
        self.assertTrue(img.data.startswith(b"\xff\xd8"))
        self.assertIn("grid=every 0.1", text)
        path = Path(text.split("saved: ")[1].strip())
        self.assertTrue(path.exists())
        self.assertIn("before-step-3", path.name)
        self.assertEqual(path.read_bytes(), img.data)

    def test_look_rejects_bad_crop_before_touching_the_camera(self):
        from mcp.server.mcpserver.exceptions import ToolError
        with mock.patch.object(self.server.camera, "grab_frame", side_effect=AssertionError("camera used")):
            with self.assertRaisesRegex(ToolError, "crop must"):
                asyncio.run(self.server.look(crop=[0.9, 0.9, 0.1, 0.1]))

    def test_snapshots_are_pruned(self):
        folder = config.home() / "snapshots"
        folder.mkdir(parents=True)
        for i in range(305):
            (folder / f"2020{i:04d}.jpg").write_bytes(b"x")
        self.server._save_snapshot(b"new", "latest")
        self.assertEqual(len(list(folder.glob("*.jpg"))), 300)

    def test_dry_run_through_mcp_moves_nothing(self):
        steps = [{"action": "move", "targets": {"6": 560}, "duration_ms": 1500, "expect": "turned"}]
        before = dict(self.server._get_arm().positions())
        res = self.call("dry_run_plan", steps=steps)
        self.assertIn("560", str(res))
        self.assertEqual(self.server._get_arm().positions(), before)
        self.assertEqual(journal.recent(5), [])                               # reads are not journalled

    def test_dry_run_from_given_positions_needs_no_arm(self):
        out = asyncio.run(self.server.dry_run_plan(
            [{"action": "nudge", "servo_id": 2, "delta": 50, "expect": "x"}],
            from_positions={str(i): 400 for i in range(1, 7)}))
        self.assertEqual(out["end_positions"][2], 450)
        self.assertIsNone(self.server._state["arm"])

    def test_run_plan_through_mcp_then_recent_actions(self):
        steps = [{"id": "s1", "action": "move", "targets": {"6": 560}, "duration_ms": 500, "expect": "turned"},
                 {"id": "s2", "action": "nudge", "servo_id": 4, "delta": 40, "duration_ms": 500, "expect": "up"}]
        self.call("run_plan", steps=steps)
        self.assertEqual(self.server._get_arm().positions()[6], 560)
        asyncio.run(self.server.look(save_as="after"))
        actions = asyncio.run(self.server.recent_actions(10))["actions"]
        self.assertEqual([a["tool"] for a in actions], ["run_plan", "look"])
        self.assertEqual(actions[0]["summary"]["ran"], [0, 1])
        self.assertNotIn("jpeg", str(actions).lower())

    def test_run_plan_can_save_before_and_after_pictures(self):
        steps = [{"action": "move", "targets": {"6": 560}, "duration_ms": 500, "expect": "turned"}]
        out = asyncio.run(self.server.run_plan(steps, snapshots=True))
        before, after = Path(out["snapshots"]["before"]), Path(out["snapshots"]["after"])
        self.assertTrue(before.exists() and after.exists())
        self.assertTrue(before.read_bytes() != after.read_bytes(), "the drawn arm should have moved")
        self.assertIn("chunk0-before", before.name)
        self.assertIn("snapshots", journal.recent(1)[0]["summary"])

    def test_no_snapshot_keys_unless_asked(self):
        out = asyncio.run(self.server.run_plan([{"action": "wait", "ms": 1}]))
        self.assertNotIn("snapshots", out)

    def test_camera_failure_does_not_abort_the_chunk(self):
        steps = [{"action": "move", "targets": {"6": 560}, "duration_ms": 500, "expect": "turned"}]
        with mock.patch.object(self.server, "_grab_frame", side_effect=camera.CameraError("camera busy")):
            out = asyncio.run(self.server.run_plan(steps, snapshots=True))
        self.assertTrue(out["done"])
        self.assertEqual(out["snapshots"], {"before_error": "camera busy", "after_error": "camera busy"})
        self.assertEqual(self.server._get_arm().positions()[6], 560)

    def test_run_plan_refuses_a_plan_that_is_already_running(self):
        from mcp.server.mcpserver.exceptions import ToolError
        self.server._plan_lock.acquire()
        try:
            with self.assertRaisesRegex(ToolError, "already running"):
                asyncio.run(self.server.run_plan([{"action": "wait", "ms": 1}]))
        finally:
            self.server._plan_lock.release()
        self.assertFalse(self.server._plan_lock.locked())

    def test_failed_tool_is_journalled_with_its_message(self):
        from mcp.server.mcpserver.exceptions import ToolError
        with self.assertRaises(ToolError):
            asyncio.run(self.server.move_servo(3, 1500))
        row = journal.recent(1)[0]
        self.assertFalse(row["ok"])
        self.assertIn("not degrees", row["summary"])

    def test_hold_position_raises_the_abort_flag(self):
        plan.abort.clear()
        asyncio.run(self.server.hold_position())
        self.assertTrue(plan.abort.is_set())

    def test_grasp_and_measure_empty_grip(self):
        arm = self.server._get_arm()
        arm.t._hid.controller.object_at = None
        from mcp.server.mcpserver.exceptions import ToolError
        with self.assertRaisesRegex(ToolError, "confirm the gripper is empty"):
            asyncio.run(self.server.measure_empty_grip(700))
        self.assertIsNone(config.load()["gripper_empty_closed"])
        self.assertEqual(self.server._get_arm().positions()[1], 300)        # and nothing moved
        res = asyncio.run(self.server.measure_empty_grip(700, confirmed_empty=True))
        self.assertEqual(res["saved_gripper_empty_closed"], 623)
        self.assertEqual(config.load()["gripper_empty_closed"], 623)
        asyncio.run(self.server.move_servo(1, 300, 1000))                    # open again
        arm.t._hid.controller.object_at = 575                                 # now put something in the way
        held = asyncio.run(self.server.grasp(700))
        self.assertTrue(held["holding"])
        self.assertEqual(journal.recent(1)[0]["summary"]["holding"], True)

    def test_measure_empty_grip_saves_nothing_if_it_never_stalls(self):
        res = asyncio.run(self.server.measure_empty_grip(500, confirmed_empty=True))   # stops short of the physical stop
        self.assertNotIn("saved_gripper_empty_closed", res)
        self.assertIsNone(config.load()["gripper_empty_closed"])
        self.assertIn("nothing was saved", " ".join(res["notes"]))


if __name__ == "__main__":
    unittest.main()
