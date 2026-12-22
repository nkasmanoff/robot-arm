# Simulation task data

Every task scene produces the same **agent-facing task knowledge**, validated by
`xarm_agent.sim_task`. The purpose is to transfer task structure and verification habits, not to
replay simulated robot movements on hardware.

## Standard output

A rehearsal exports a directory containing:

```text
<scene>/
├── task_bundle.json          # task contract, recovery playbook, geometry, transfer limits
├── successful_trace.jsonl    # ordered movement/wait actions, measured joints, state, events
├── validation_report.json    # simulator result, checkpoints, explicit hardware-test flags
└── reference_frames/         # optional checkpoint pictures when a scene supplies them
```

`task_bundle.json` is the portable part an orchestrator can give planners and verifiers before a
run. Every task-contract step includes:

- `preconditions`, `action_strategy`, `success_evidence`, and `failure_evidence`;
- `recovery` and `abort_if` conditions;
- the distinction between observable task goals and simulator-specific coordinates.

The bundle's `transfer_limitations` are mandatory. A validation report must never turn simulated
success into `hardware_tested` or `real_world_approved`.

## Using this before a real task

Give the task contract and recovery playbook to the planning agents, and the expected visual
evidence to the verifier. Treat waypoints and joint positions as unverified hypotheses. Calibrate
the arm, learn joint directions, inspect the real scene, and replan from measured geometry.

For appliances, rehearse positioning with the machine cold, unplugged, and without water. Keep the
physical power switch within reach. Do not enable heating or dispensing merely because a
simulation completed.

## Required for every new simulation

1. Implement `controller.task_bundle()` with `make_task_bundle(...)`.
2. Include that bundle in `controller.truth()["task_bundle"]`.
3. Record actions with `record_trace(...)`, including measured positions and grounded state.
4. Export rehearsals with `export_task_bundle(...)`; add reference frames when available.
5. Exercise success, failure recovery, and incomplete-data rejection in tests.
6. Add the scene to `tests/test_sim_nespresso.py::SimulationDataDefaults` (or its future generic
   equivalent) so missing task data fails CI.

`xarm1s-agent/xarm_agent/sim_task.py` validates the common schema. The default controller, pen
scene, and Nespresso scene all expose it.

## Run the Nespresso rehearsal

From `xarm1s-agent/`, with the project virtual environment:

```bash
# Runs entirely in simulation and exports this directory's data and checkpoint images.
.venv/bin/python examples/nespresso_demo.py

# Or run the interactive MCP server for an agent (also simulation only).
XARM_SIM_SCENE=nespresso XARM_SIM_CAMERAS=corner,top \
  .venv/bin/xarm-agent serve --simulate
```

The saved Nespresso trajectory is a checked successful simulator path, **not a real-arm program**.
The scene targets the **Nespresso Essenza Mini** with nominal 33 × 8.4 × 20.4 cm body proportions
and stylised top-lever, capsule-seat and control geometry—not manufacturer CAD.

## Compare scripted replay with an AI agent

`pi-arm/kimi_benchmark.py` creates fresh simulators and lets Kimi select every action through the
official Python MCP client. It does not use the scripted successful trajectory. Install its one
additional dependency into the project environment, then run:

```bash
cd xarm1s-agent
.venv/bin/python -m pip install -r ../pi-arm/requirements.txt
cd ../pi-arm
../xarm1s-agent/.venv/bin/python kimi_benchmark.py --runs 3 --minutes 5
```

It uses `privatemind/kimi-k3-1-pro` by default, high reasoning, nominal geometry, and two cameras.
Results and per-run transcripts go under `pi-arm/runs/` (ignored by Git); the aggregate report is
`simulation-tasks/nespresso/kimi_benchmark.json`. Report agent wall time separately from the
sub-two-second deterministic replay. Never count a run that only initialized the simulator as an
agent trial.

The baseline recorded in that report is **0/3 successful model-driven brews**. All three reached
the chamber but dropped the pod crooked and failed to lock the lid; mean wall time was 128.4 s.
This is a small nominal-scene repeatability sample, not evidence about hardware reliability.
