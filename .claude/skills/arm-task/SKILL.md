---
name: arm-task
description: Do a physical task with the xArm 1S (pick something up, move it, press, point) by running planning subagents first and checking the result with the camera after each chunk. Use for any multi-step arm goal; skip it for a single nudge or a plain look.
argument-hint: <goal, e.g. "put the white charger in the bowl">
---

Goal from the user: $ARGUMENTS

You are the orchestrator. You are the only agent allowed to move the arm. The subagents
(`scene-analyst`, `arm-planner`, `plan-critic`, `step-verifier`) can only look and plan. They do not
see this conversation, so put everything they need in the prompt you give each one: the goal, the scene
report, the joint notes, the constraints, and any snapshot paths.

If the goal is one small move, one picture, or "go to a saved pose", do it directly with the arm tools.
The pipeline costs a minute or two and is for goals that need several coordinated moves.

## 0. Before anything moves

1. Call `arm_status`. Stop and tell the user if it cannot read the arm, if `simulated` is true when
   they expect hardware, or if the voltage looks low.
2. Call `recent_actions` for what happened earlier, and write down **joint notes**: which direction each
   joint turned for a positive change, as far as it is known. Keep them in your own words and pass them
   to every subagent. If a direction is unknown, say so: the planners will add a learning nudge.
3. If the user asked for something that could hurt a person, damage the arm, or push something off the
   table, say so and ask before going on.

## 1. Look

Spawn `scene-analyst` with the goal. It returns objects, targets and obstacles with coordinates on the
full camera frame, and a snapshot path. If its `problems` list is not empty (nothing visible, arm out of
frame, too dark), fix that with the user before planning; do not plan on a guess.

## 2. Plan in parallel

In ONE message, spawn two `arm-planner` agents (three if the task is hard or unfamiliar), each with the
same goal, scene report and joint notes, and a different strategy:

- **safest**: smallest moves, learn each joint's direction first, picture checks often.
- **fastest**: the fewest steps, saved poses as waypoints, fewest checks.
- **observable**: each step ends where the camera can see the result; a check after every step that
  matters.

Wait for all of them. If one fails to return a plan, continue with the others.

## 3. Critique

Spawn `plan-critic` with all candidate plans (paste the full JSON of each), the scene report and the
joint notes. It returns a verdict.

- `APPROVE`: continue with its `steps` and `chunks`.
- `REVISE`: apply its `required_changes` yourself if they are small, or send the plan back to one
  planner with the changes; then run `dry_run_plan` on the result. One revision round at most.
- `REJECT`: tell the user why and ask how to proceed.

Before running, tell the user in two or three lines what the plan will do (the goal, how many steps,
the risks the critic listed). If the arm has not been calibrated (`arm_status` shows uncalibrated
limits) and the plan reaches far or low, say so first and offer `xarm-agent calibrate`.

## 4. Execute in chunks

For each chunk in order, call `run_plan(steps=<the whole approved plan>, start_at=<chunk start>,
max_steps=<chunk length>, snapshots=true)`. It returns measured positions, `next_index`, `done`, and
`stopped` if it stopped itself, plus paths to before and after pictures.

After a chunk that the critic marked for verification (always after a grasp or release), spawn
`step-verifier` with the `expect` of the steps just run, the numeric results, and the two snapshot
paths. Act on its verdict:

- `pass`: next chunk.
- `uncertain`: take one closer look yourself (`look` with `crop`, `zoom`, `grid`) or ask for a better
  picture; do not carry on blind into a grasp.
- `fail`: do not run the next chunk. Call `hold_position` if anything is moving or you are unsure of the
  arm's state. Then update the joint notes from what you learned (for example "servo 4: higher number
  lifts the gripper"), and go back to step 1 with those notes. Replan at most **twice**. After that, stop
  and tell the user what you tried, what you saw, and what you would try next.

Stop at once and call `hold_position` if: a step reports an arm error, a joint ends far from its target
(`stopped` mentions residual error), the voltage drops, the object or a person moves into the path, or
the user says stop.

## 5. Finish

Move to a safe saved pose if the plan did not end in one. Report in two or three sentences: what was done,
whether the final picture confirms it (cite the snapshot path), and anything learned about the arm
that is worth saving (a new pose with `save_pose`, or the corrected joint directions). Do not claim
success from joint numbers alone; the final picture decides.
