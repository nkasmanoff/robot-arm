"""The simulated highlighter scene: replays the grasps that failed and worked on the real arm."""
import os
import unittest
from unittest import mock

from xarm_agent import config, sim


def scene(**env):
    # Replays of joint positions recorded on the real arm, so the simulated arm matches kin.py exactly.
    with mock.patch.dict(os.environ, {"XARM_SIM_SCENE": "pen", "XARM_SIM_ERROR": "0", **env}):
        arm = sim.make_arm(dict(config.DEFAULTS))
    return arm, arm.sim_controller


# The two failed grasps had already rolled the real pen about 1.5 cm out when the third one worked.
ROLLED = {"XARM_SIM_PEN": "1.5,0,0"}


def pick_up(arm):
    arm.move({1: 450, 2: 525, 3: 847, 4: 282, 5: 449, 6: 442}, 2000)
    arm.move({5: 505, 4: 313, 3: 837}, 1000)
    arm.move({1: 496}, 800)
    arm.move({5: 511, 4: 275, 3: 814}, 1200)
    arm.move({1: 650}, 800)


class PenScene(unittest.TestCase):
    def test_deep_steep_grasp_holds(self):
        arm, c = scene(**ROLLED)
        pick_up(arm)
        self.assertTrue(c.truth()["held"], c.events)
        self.assertEqual(arm.positions()[1], 610)

    def test_shallow_grasp_rolls_the_pen(self):
        arm, c = scene()
        arm.move({1: 437, 2: 525, 3: 842, 4: 272, 5: 450, 6: 442}, 2000)
        arm.move({3: 795, 4: 233, 5: 460}, 1200)
        arm.move({1: 610}, 1000)
        self.assertFalse(c.truth()["held"])
        self.assertTrue(any("rolled" in e for e in c.events), c.events)

    def test_fingers_stop_at_the_table(self):
        arm, c = scene()
        pick_up_pose = {1: 450, 2: 525, 3: 814, 4: 275, 5: 511, 6: 560}
        arm.move(pick_up_pose, 2000)
        arm.move({5: 600}, 1000)
        self.assertIn("fingers hit the table", c.events)
        self.assertLess(arm.positions()[5], 560)

    def test_stand_up_and_draw(self):
        arm, c = scene(**ROLLED)
        pick_up(arm)
        arm.move({5: 400, 4: 290, 3: 810}, 2500)
        arm.move({5: 302, 4: 210, 3: 745}, 3000)
        arm.move({2: 190}, 3000)
        nib, butt = c.pen["nib"], c.pen["butt"]
        self.assertGreater(butt[1] - nib[1], 9.7)                 # nearly upright, nib down (cm)
        self.assertLess(c.truth()["ink_total_cm"], 0.5)
        arm.move({5: 425, 4: 253, 3: 670}, 2500)
        for step in range(40):                                    # lower until the nib touches
            if c._drawing:
                break
            arm.move({5: 425 + 3 * step}, 300)
        self.assertTrue(c._drawing, c.truth())
        before = c.truth()["ink_total_cm"]
        arm.move({6: 485}, 2500)
        self.assertGreater(c.truth()["ink_total_cm"] - before, 2)

    def test_lifting_a_pen_gripped_at_its_end_does_not_freeze_the_arm(self):
        # From a rehearsal: gripped 1.2 cm from the butt, the sagging nib ended up "inside" the table
        # and every later move was rejected.
        arm, c = scene()
        arm.move({1: 450, 2: 525, 3: 828, 4: 212, 5: 411, 6: 493}, 1500)
        arm.move({1: 496}, 600)
        arm.move({3: 776, 4: 160, 5: 432}, 1200)
        arm.move({1: 650}, 800)
        arm.move({1: 450, 6: 473}, 800)
        arm.move({6: 413}, 800)
        arm.move({3: 805, 4: 252, 5: 495}, 1200)
        arm.move({1: 650}, 900)
        self.assertTrue(c.truth()["held"], c.events)
        arm.move({3: 810, 4: 290, 5: 400}, 1200)
        arm.move({3: 745, 4: 210, 5: 302}, 1500)
        self.assertEqual({i: arm.positions()[i] for i in (3, 4, 5)}, {3: 745, 4: 210, 5: 302})

    def test_opening_drops_the_pen(self):
        arm, c = scene(**ROLLED)
        pick_up(arm)
        arm.move({5: 400}, 1500)
        self.assertTrue(c.truth()["held"])
        arm.move({1: 450}, 800)
        self.assertFalse(c.truth()["held"])
        self.assertAlmostEqual(c.pen["nib"][1], c.pen["butt"][1])

    def test_picture_changes_with_the_scene(self):
        _, a = scene()
        _, b = scene(XARM_SIM_PEN="2,0,10")
        self.assertEqual(a.frame().shape, (720, 1280, 3))
        self.assertGreater(int((a.frame() != b.frame()).sum()), 500)

    def test_every_camera_preset_sees_the_pen_and_the_arm(self):
        import numpy as np
        from xarm_agent import sim_pen
        _, c = scene(XARM_SIM_CAMERAS=",".join(sim_pen.CAMERAS))
        for i, name in enumerate(sim_pen.CAMERAS):
            img = c.frame(i).astype(int)
            pen = (img[:, :, 1] > 180) & (img[:, :, 0] < 110) & (img[:, :, 2] < 110)
            arm = (abs(img[:, :, 0] - 190) < 6) & (abs(img[:, :, 1] - 170) < 6) & (abs(img[:, :, 2] - 30) < 6)
            self.assertGreater(int(pen.sum()), 400, name)
            self.assertGreater(int(arm.sum()), 2000, name)

    def test_cameras_are_chosen_by_index_and_custom_ones_parse(self):
        _, c = scene(XARM_SIM_CAMERAS="side;30,40,-30>20,0,0@55")
        self.assertEqual(len(c.cameras), 2)
        self.assertGreater(int((c.frame(0) != c.frame(1)).sum()), 10000)
        with self.assertRaisesRegex(RuntimeError, "Simulated cameras: 0 = side"):
            c.frame(2)
        with self.assertRaisesRegex(RuntimeError, "not a preset"):
            scene(XARM_SIM_CAMERAS="ceiling")

    def test_default_simulated_arm_disagrees_with_the_model_by_about_a_centimetre(self):
        import math
        from xarm_agent import kin
        arm, c = scene(XARM_SIM_ERROR="1")
        p = {1: 496, 2: 525, 3: 786, 4: 200, 5: 462, 6: 474}
        gap = math.dist(kin.chain(p)["mid"], c.pose(p)["mid"])
        self.assertTrue(0.4 < gap < 2.0, gap)


class Kinematics(unittest.TestCase):
    LIMITS = {i: (150, 850) for i in range(1, 7)}

    def test_solve_then_chain_lands_on_the_point(self):
        import math
        from xarm_agent import kin
        for f, s, h, pitch in ((18, 0, 1, -72), (20, -3, 6, None), (24, 4, 9, -40), (20, -3, 17, -22)):
            sol = kin.solve(f, s, h, 496, self.LIMITS, pitch=pitch)
            p = {1: 496, 2: 525, **sol["joints"]}
            got = kin.chain(p)["mid"]
            self.assertLess(math.dist(got, (f, h, s)), 0.25, (f, s, h, pitch, got))
            if pitch is not None:
                self.assertLessEqual(abs(sol["pitch_deg"] - pitch), 2)

    def test_recorded_real_grasp_is_at_the_table(self):
        from xarm_agent import kin
        t = kin.tip({1: 597, 2: 525, 3: 814, 4: 275, 5: 511, 6: 442})
        self.assertLess(abs(t["lowest_fingertip_cm"]), 1.0, t)

    def test_unreachable_points_say_what_is_reachable(self):
        from xarm_agent import kin
        from xarm_agent.arm import ArmError
        with self.assertRaisesRegex(ArmError, "out of reach"):
            kin.solve(60, 0, 2, 496, self.LIMITS)
        with self.assertRaisesRegex(ArmError, "pitches that reach it"):
            kin.solve(26, 0, 1, 496, self.LIMITS, pitch=-90)


class MoveTipTool(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"XARM_SIMULATE": "1", "XARM_SIM_SCENE": "pen",
                                                "XARM_SIM_ERROR": "0", "XARM_AGENT_HOME": self.tmp.name,
                                                "XARM_SIM_CAMERAS": "side,top"})
        self.env.start()
        from xarm_agent import server
        self.server = server
        server._state["arm"] = None

    def tearDown(self):
        self.server._state["arm"] = None
        self.env.stop()
        self.tmp.cleanup()

    def test_move_tip_reaches_the_point_and_status_reports_it(self):
        import asyncio
        out = asyncio.run(self.server.move_tip(20, -2, 5, pitch_deg=-60, gripper=450))
        now = out["tip_now"]
        self.assertAlmostEqual(now["forward_cm"], 20, delta=0.4)
        self.assertAlmostEqual(now["side_cm"], -2, delta=0.4)
        self.assertAlmostEqual(now["height_cm"], 5, delta=0.4)
        self.assertEqual(out["positions_after"][1], 450)
        self.assertEqual(asyncio.run(self.server.arm_status())["tip"]["forward_cm"], now["forward_cm"])

    def test_check_only_does_not_move(self):
        import asyncio
        before = self.server._get_arm().positions()
        out = asyncio.run(self.server.move_tip(20, 0, 5, check_only=True))
        self.assertIn("joints", out)
        self.assertEqual(self.server._get_arm().positions(), before)

    def test_unreachable_is_a_tool_error(self):
        import asyncio
        from mcp.server.mcpserver.exceptions import ToolError
        with self.assertRaisesRegex(ToolError, "out of reach"):
            asyncio.run(self.server.move_tip(70, 0, 0))

    def test_look_uses_the_chosen_simulated_camera(self):
        import asyncio
        a = asyncio.run(self.server.look(camera_index=0))
        b = asyncio.run(self.server.look(camera_index=1))
        self.assertNotEqual(a[0].data, b[0].data)


if __name__ == "__main__":
    unittest.main()
