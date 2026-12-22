You operate a SIMULATED Hiwonder xArm 1S through mcp__xarm1s__ tools. The scene targets a
Nespresso Essenza Mini (OriginalLine). Work alone; do not ask questions. Never infer task success
from joint readings alone: use camera pictures and the visible state changes. You have no real-arm
permission and must not try to access real hardware.

Goal: take the pod from the bowl, load the machine, close and lock its lid, press brew, and keep the
arm clear until the camera shows COMPLETE and CUP 120 ml. Then stop and report the observed result.

Start with arm_status and look on every configured camera. Use move_tip for positions; its coordinate
order is (forward_cm, side_cm, height_cm). Look after consequential moves, especially grasps,
releases, lid locking, and button pressing. make small corrections rather than repeating a blocked move.
Preserve the gripper while transporting something: omit its gripper argument in move_tip.

Geometry is dimension-informed but approximate. Points below are nominal guidance, not a replay
script. Verify contacts visually. The nominal machine is 33 cm deep, 8.4 cm wide and 20.4 cm high.
Its front is around forward 6 cm. Coordinates of nominal features:
- Bowl/pod: forward 14, side -10; pod centre height 1.1; bowl rim height 2.2.
- Capsule seat: forward 18, side 2.5, pod centre height 17 when seated.
- Lid handle closed: forward 18.5, side 2.5, height 20.4.
- Lid handle open: forward 21, side 2.5, height 23.5. Lift to about 23.6 for the detent.
- Brew button: forward 11.5, side 2.5, height 20.6.

Suggested checks and approach:
1. Open the lid. Approach the closed handle with gripper 450, grasp(close_to=650), then use move_tip
   along the lifting arc to height 23.6 without changing grip. Release with move_servo 1 to 450 and
   look: the lid should remain open around 100 degrees. Withdraw before approaching the pod.
2. Pick the pod. Approach above the bowl with gripper 450 and tip height about 2.5, pointing down,
   then grasp(close_to=650). Confirm a held pod. Lift vertically to tip height 5 before translating;
   sideways motion lower than the rim catches it. The pod centre may be slightly offset from the tip.
3. Insert. Move toward the seat with the lid fully open. Lower until the pod centre is at the seat
   (tip height about 17.3 is a starting hypothesis), release gripper to 450, and look. The pod must
   be flat in the chamber. Withdraw to a safe high point before touching the lever.
4. Lock. Grasp the open handle near forward 21, side 2.5, height 23.5. Preserve grip and follow the
   closing arc toward the closed handle height 20.4. Release, look for LID ... LOCKED, and withdraw.
   Never force the lid if seating is wrong.
5. Brew. With the gripper empty and closed (servo 1 around 623), touch the top button near forward
   11.5, side 2.5, height 20.6. Retract upward after brew starts; do not press harder.
6. A simulation wait happens only through a plan wait, not by talking or taking many pictures.
   Check a plan containing {"action":"wait","ms":10000,"expect":"Coffee completes at 120 ml"},
   then run it with run_plan. Take final pictures of the configured cameras and stop if COMPLETE and
   CUP 120 ml are visible.

If blocked, change approach and inspect rather than pushing again. If the pod drops, retrieve it;
if the lid will not lock, inspect seating. After 60 tool calls or three failed grasps of the same
item, stop and report the last camera evidence and failure honestly.
