"""Nespresso task rehearsal and the standard agent-facing simulation-data contract."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from examples.nespresso_demo import BUTTON, Rehearsal, execute_rehearsal, export_rehearsal
from xarm_agent.sim_nespresso import BOWL, PRODUCT_NAME, SEAT
from xarm_agent.sim import SimController
from xarm_agent.sim_task import export_task_bundle, validate_task_bundle


class NespressoScene(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"XARM_SIM_SCENE": "nespresso", "XARM_SIM_ERROR": "0",
                                                "XARM_SIM_CAMERAS": "corner,top"})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_complete_rehearsal_brews_and_records_checkpoints(self):
        r = execute_rehearsal()
        truth = r.c.truth()
        self.assertTrue(truth["complete"])
        self.assertEqual(truth["product_name"], "Nespresso Essenza Mini")
        self.assertEqual(truth["pod_location"], "chamber")
        self.assertTrue(truth["pod_seated"] and truth["lid_locked"])
        self.assertEqual(truth["brew_state"], "complete")
        self.assertEqual(truth["cup_fill_ml"], 120.0)
        self.assertIsNone(truth["held"])
        self.assertEqual(r.checkpoints["lid_open"]["lid_angle_deg"], 100.0)
        self.assertEqual(r.checkpoints["pod_held"]["pod_location"], "held")
        self.assertTrue(r.checkpoints["pod_seated"]["pod_seated"])
        self.assertTrue(r.checkpoints["lid_locked"]["lid_locked"])
        self.assertEqual(r.checkpoints["brew_started"]["brew_state"], "brewing")
        self.assertFalse(any("hit the table" in event for event in r.c.events), r.c.events)
        self.assertEqual(r.c.trace[-1]["action"], "wait")
        self.assertGreater(len(r.c.trace), 15)
        for i, entry in enumerate(r.c.trace):
            self.assertEqual(entry["index"], i)
            self.assertIn("positions_after", entry)
            self.assertIn("state_after", entry)

    def test_reference_images_and_final_picture_change(self):
        r = execute_rehearsal()
        self.assertEqual(set(r.images), {"lid_open", "pod_held", "pod_seated", "lid_locked",
                                          "brew_started", "brew_complete"})
        for image in r.images.values():
            self.assertEqual(image.shape, (720, 1280, 3))
        self.assertNotEqual(r.images["lid_open"].tobytes(), r.images["brew_complete"].tobytes())
        self.assertEqual(r.c.frame(1).shape, (720, 1280, 3))
        with self.assertRaisesRegex(RuntimeError, "Simulated cameras"):
            r.c.frame(2)

    def test_bowl_rim_blocks_sideways_move_before_a_vertical_lift(self):
        r = Rehearsal()
        r.open_lid()
        r.tip(BOWL[0], BOWL[1], 2.5, gripper=450)
        r.arm.grasp(650)
        with self.assertRaisesRegex(RuntimeError, "blocked"):
            r.tip(BOWL[0] + 4.0, BOWL[1], 2.5)
        self.assertEqual(r.c.held, "pod")
        self.assertTrue(any("bowl rim" in event for event in r.c.events), r.c.events)

    def test_crooked_pod_prevents_lid_lock_and_brewing(self):
        r = Rehearsal()
        r.open_lid()
        r.pick_pod()
        off = r.c._pod_offset
        r.tip(SEAT[0] - off[0], SEAT[2] - off[2] + 1.4, SEAT[1] - off[1])
        r.release()
        self.assertEqual(r.c.pod_location, "chamber")
        self.assertFalse(r.c.pod_seated)
        r.tip(21.0, 2.5, 23.5, gripper=450)
        r.arm.grasp(650)
        with self.assertRaisesRegex(RuntimeError, "blocked"):
            r.tip(18.5, 2.5, 20.4)
        r.arm.move({1: 450}, 500)
        self.assertFalse(r.c.lid_locked)
        self.assertEqual(r.c.brew_state, "idle")

    def test_button_does_not_bypass_pod_and_lid_checks(self):
        r = Rehearsal()
        r.tip(BUTTON[0], BUTTON[2], BUTTON[1], gripper=450)
        r.arm.move({1: 623}, 800)
        self.assertTrue(r.c.button_pressed)
        self.assertEqual(r.c.brew_state, "idle")
        self.assertEqual(r.c.cup_fill_ml, 0)
        r.tip(BUTTON[0], BUTTON[2], 24.0)
        self.assertFalse(r.c.button_pressed)       # a later, valid press is allowed after retraction

    def test_task_bundle_is_agent_facing_and_exports_with_trace_and_frames(self):
        r = execute_rehearsal()
        bundle = r.c.task_bundle()
        validate_task_bundle(bundle)
        self.assertEqual(bundle["scene"], "nespresso")
        self.assertEqual(bundle["geometry_estimate"]["product_name"], PRODUCT_NAME)
        self.assertEqual([s["id"] for s in bundle["task_contract"]["steps"]],
                         ["open_lid", "pick_pod", "seat_pod", "close_lid", "press_button", "verify_brew"])
        self.assertTrue(bundle["transfer_limitations"])
        with tempfile.TemporaryDirectory() as tmp:
            paths = export_rehearsal(r, Path(tmp))
            saved = json.loads(Path(paths["task_bundle"]).read_text())
            self.assertEqual(len(saved["reference_frames"]), 6)
            self.assertTrue(Path(paths["trace"]).read_text().strip())
            report = json.loads(Path(paths["validation"]).read_text())
            self.assertTrue(report["simulation_complete"])
            self.assertFalse(report["hardware_tested"])
            self.assertFalse(report["real_world_approved"])


class SimulationDataDefaults(unittest.TestCase):
    def test_every_scene_has_the_same_complete_task_data_structure(self):
        from xarm_agent.sim_nespresso import NespressoController
        from xarm_agent.sim_pen import PenController
        with tempfile.TemporaryDirectory() as tmp:
            for controller in (SimController(), PenController(), NespressoController()):
                bundle = controller.task_bundle()
                validate_task_bundle(bundle)
                self.assertEqual(controller.truth()["task_bundle"], bundle)
                paths = export_task_bundle(controller, Path(tmp) / bundle["scene"], trace=[])
                self.assertTrue(Path(paths["task_bundle"]).is_file())
                self.assertTrue(Path(paths["trace"]).is_file())

    def test_incomplete_future_task_data_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "missing"):
            validate_task_bundle({"scene": "future"})


if __name__ == "__main__":
    unittest.main()
