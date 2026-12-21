"""Command line: xarm-agent doctor | bluetooth | cameras | set-camera | calibrate | serve"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from pathlib import Path

from . import camera, config
from .arm import SERVO_IDS, Arm, ArmError, degrees, to_range


def _connect() -> Arm:
    return Arm.connect(serial=os.environ.get("XARM_SERIAL") or None)


def _print_positions(arm: Arm, pos: dict[int, int]) -> None:
    for sid in SERVO_IDS:
        name = arm.cfg["servo_names"].get(str(sid), "")
        print(f"     servo {sid}  {pos[sid]:4d} units  {degrees(pos[sid]):6.1f} deg   {name}")


# ---------------------------------------------------------------------------
def cmd_doctor(args) -> int:
    problems = 0
    cfg = config.load()
    print("1. Arm (read-only unless you pass --nudge)")
    arm = None
    try:
        arm = _connect()
        info = arm.t.info
        print(f"   found: {info.get('manufacturer_string') or '?'} / {info.get('product_string') or '?'}"
              f"  (serial {info.get('serial_number') or '?'})")
        pos = arm.positions()
        print("   positions:")
        _print_positions(arm, pos)
        volts = arm.battery_voltage()
        print(f"   supply voltage: {volts} V" if volts else "   supply voltage: not reported (fine)")
        low = [s for s, p in pos.items() if not 0 <= p <= 1000]
        if low:
            print(f"   WARNING: odd positions for servos {low}")
    except ArmError as exc:
        problems += 1
        print(f"   FAIL: {exc}")

    if arm is not None and args.nudge:
        sid = args.nudge
        if sid not in SERVO_IDS:
            print(f"   --nudge needs a servo id 1-6, got {sid}")
        else:
            start = pos[sid]
            target = start + (40 if start < 500 else -40)
            answer = input(f"   Move servo {sid} from {start} to {target} and back? Keep the arm clear. [y/N] ")
            if answer.strip().lower() == "y":
                try:
                    arm.move({sid: target}, 1000)
                    after = arm.positions()[sid]
                    arm.move({sid: start}, 1000)
                    print(f"   servo {sid}: {start} -> {after} -> {arm.positions()[sid]}"
                          + ("   (did not move: wrong protocol or servos unpowered?)" if abs(after - start) < 10 else "   OK"))
                except ArmError as exc:
                    problems += 1
                    print(f"   FAIL: {exc}")
    if arm is not None:
        arm.close()

    print("\n2. Camera")
    try:
        backend = camera.resolve_backend(cfg["camera_backend"])
        frame = camera.grab_frame(cfg["camera_index"], backend=backend)
        out = config.home() / "doctor.jpg"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(camera.encode_jpeg(frame))
        h, w = frame.shape[:2]
        print(f"   camera {cfg['camera_index']} ({backend}): {w}x{h}, brightness {frame.mean():.0f}/255 -> saved {out}")
        if frame.mean() < 5:
            print("   WARNING: the picture is almost black. Camera covered, or access blocked?")
    except camera.CameraError as exc:
        problems += 1
        print(f"   FAIL: {exc}")

    print("\n3. Settings")
    print(f"   config file: {config.config_path()} ({'exists' if config.config_path().exists() else 'not created yet'})")
    if not cfg["calibrated"]:
        print("   limits are conservative defaults -> run: xarm-agent calibrate")
    print("\n" + ("Everything above passed." if not problems else f"{problems} check(s) failed, see FAIL lines."))
    return 1 if problems else 0


# ---------------------------------------------------------------------------
def cmd_bluetooth(args) -> int:
    from . import ble
    cfg = config.load()
    if args.forget:
        cfg["ble_address"] = None
        print(f"Forgot the Bluetooth arm. Saved to {config.save(cfg)}")
        return 0
    print("Scanning for Bluetooth devices named xArm (the OS may ask for permission)...")
    arms = ble.scan()
    for a in arms:
        print(f"  {a['name']}  {a['address']}  signal {a['rssi']} dBm")
    if not arms:
        print("None found. Is the arm on, and the Hiwonder phone app closed?")
        return 1
    if args.address:
        arms = [a for a in arms if a["address"].lower() == args.address.lower()]
        if not arms:
            print(f"{args.address} is not one of them; nothing was saved.")
            return 1
    if len(arms) > 1:
        print("More than one arm is nearby. Switch yours off and scan again to see which one")
        print("disappears, then run:  xarm-agent bluetooth --address ADDRESS")
        return 1
    cfg["ble_address"] = arms[0]["address"]
    print(f"Using {arms[0]['address']}. Saved to {config.save(cfg)}")
    print("If you are not sure this is your arm, switch it off and scan again: it should disappear.")
    return 0


# ---------------------------------------------------------------------------
def cmd_cameras(args) -> int:
    out_dir = config.home() / "cameras"
    out_dir.mkdir(parents=True, exist_ok=True)
    backend = camera.resolve_backend(args.backend or config.load()["camera_backend"])
    print(f"Probing camera indexes with {backend} (the OS may ask for camera permission)...")
    any_ok = False
    for cam in camera.probe_cameras(args.max_index, backend=backend):
        if cam["ok"]:
            any_ok = True
            path = out_dir / f"camera_{cam['index']}.jpg"
            path.write_bytes(cam["jpeg"])
            print(f"  index {cam['index']}: {cam['width']}x{cam['height']}  saved {path}")
        else:
            print(f"  index {cam['index']}: not available")
    if any_ok:
        print(f"\nOpen the pictures in {out_dir}, then pick the one that sees the arm:")
        print(f"  xarm-agent set-camera N --backend {backend}")
    return 0 if any_ok else 1


def cmd_set_camera(args) -> int:
    cfg = config.load()
    cfg["camera_index"] = args.index
    if args.backend:
        cfg["camera_backend"] = args.backend
    print(f"Saved camera_index={args.index}, camera_backend={cfg['camera_backend']} to {config.save(cfg)}")
    return 0


# ---------------------------------------------------------------------------
CALIBRATE_WARNING = """\
Calibration makes the arm go LIMP so you can move it by hand. A limp arm falls under
its own weight.

  - Rest the arm in a folded, low position and support it with one hand first.
  - Keep fingers clear of the joints and the gripper.

You will then move each joint by hand through the range you consider safe (stay away
from anything it could hit: the table, the base, the cable). The script records the
min and max it sees and uses them as hard limits for the AI agent.
"""


def apply_calibration(cfg: dict, lo: dict[int, int], hi: dict[int, int]) -> list[int]:
    """Turn the observed ranges into limits. Returns the servos that barely moved; their limits
    are kept, and a first calibration only counts as done when there are none."""
    margin, skipped = 10, []
    for i in SERVO_IDS:
        low, high = to_range(lo[i]), to_range(hi[i])
        if high - low >= 60:
            cfg["limits"][str(i)] = [low + margin, high - margin]
            print(f"  servo {i} ({cfg['servo_names'][str(i)]}): saw {lo[i]}-{hi[i]} -> limits {low + margin}-{high - margin}")
        else:
            skipped.append(i)
            print(f"  servo {i}: barely moved (saw {lo[i]}-{hi[i]}); keeping limits {cfg['limits'][str(i)]}")
    cfg["calibrated"] = bool(cfg["calibrated"]) or not skipped
    return skipped


def cmd_calibrate(args) -> int:
    arm = _connect()
    cfg = config.load()
    print(CALIBRATE_WARNING)
    if input("Type 'relax' to go limp and start: ").strip().lower() != "relax":
        print("Cancelled; nothing was changed.")
        return 1
    arm.relax()

    lo = {i: 1000 for i in SERVO_IDS}
    hi = {i: 0 for i in SERVO_IDS}
    done = threading.Event()
    threading.Thread(target=lambda: (input(), done.set()), daemon=True).start()
    print("\nMove EVERY joint (including the gripper) through its full safe range, slowly.")
    print("Press Enter when finished.\n")
    while not done.is_set():
        try:
            pos = arm.positions()
        except ArmError:
            time.sleep(0.2)
            continue
        for i in SERVO_IDS:
            lo[i], hi[i] = min(lo[i], pos[i]), max(hi[i], pos[i])
        print("\r  " + "  ".join(f"{i}:{pos[i]:4d}" for i in SERVO_IDS), end="", flush=True)
        time.sleep(0.1)
    print("\n")

    skipped = apply_calibration(cfg, lo, hi)

    print("\nOptional: record named poses. Hold the arm in the pose by hand, then type a name.")
    print("  e.g.  home          (all six servos)")
    print("        gripper_open:1  (only servo 1; use ids like 1,2 for several)")
    print("Blank line when done.")
    while True:
        entry = input("pose name> ").strip().lower()
        if not entry:
            break
        name, _, ids_text = entry.partition(":")
        try:
            ids = [int(x) for x in ids_text.split(",")] if ids_text else list(SERVO_IDS)
            if any(i not in SERVO_IDS for i in ids):
                raise ValueError
            pos = arm.positions()
        except ValueError:
            print("  servo ids must be numbers 1-6")
            continue
        except ArmError as exc:
            print(f"  could not read positions: {exc}")
            continue
        cfg["poses"][name.strip()] = {str(i): to_range(pos[i]) for i in ids}
        print(f"  saved '{name.strip()}': " + ", ".join(f"{i}={pos[i]}" for i in ids))

    path = config.save(cfg)
    try:
        arm.hold()
        print("\nServos re-enabled and holding where you left the arm.")
    except ArmError:
        pass
    print(f"Saved to {path}")
    if not cfg["calibrated"]:
        print(f"NOT fully calibrated: servos {skipped} barely moved. Run calibrate again and move every joint.")
    arm.close()
    return 0


# ---------------------------------------------------------------------------
def cmd_serve(args) -> int:
    if args.simulate:
        # A pretend arm and camera, with their own settings folder so poses and limits recorded
        # while rehearsing never end up in the real configuration.
        os.environ["XARM_SIMULATE"] = "1"
        os.environ.setdefault("XARM_AGENT_HOME", str(Path.home() / ".xarm_agent_sim"))
        print("SIMULATION: no arm or camera is used. Settings in " + str(config.home()), file=sys.stderr)
    from . import server
    server.run(http=args.http, host=args.host, port=args.port)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="xarm-agent", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("doctor", help="check the connection, arm replies and camera (read-only by default)")
    d.add_argument("--nudge", type=int, metavar="ID", help="also wiggle one servo by 40 units and back")
    d.set_defaults(fn=cmd_doctor)

    b = sub.add_parser("bluetooth", help="find the arm over Bluetooth and remember it")
    b.add_argument("--address", help="which arm to use when several are nearby")
    b.add_argument("--forget", action="store_true", help="stop using Bluetooth")
    b.set_defaults(fn=cmd_bluetooth)

    c = sub.add_parser("cameras", help="list cameras and save a test picture from each")
    c.add_argument("--max-index", type=int, default=4)
    c.add_argument("--backend", choices=camera.BACKENDS, help="default: the configured backend")
    c.set_defaults(fn=cmd_cameras)

    s = sub.add_parser("set-camera", help="choose which camera the agent uses")
    s.add_argument("index", type=int)
    s.add_argument("--backend", choices=camera.BACKENDS, help="opencv (Mac / USB webcam), picamera2 (Pi camera module) or auto")
    s.set_defaults(fn=cmd_set_camera)

    k = sub.add_parser("calibrate", help="record safe joint limits by moving the arm by hand")
    k.set_defaults(fn=cmd_calibrate)

    v = sub.add_parser("serve", help="run the MCP server (stdio by default)")
    v.add_argument("--http", action="store_true", help="serve on http://HOST:PORT/mcp instead of stdio")
    v.add_argument("--host", default="127.0.0.1")
    v.add_argument("--port", type=int, default=8765)
    v.add_argument("--simulate", action="store_true",
                   help="use a pretend arm and camera, to rehearse an agent workflow safely")
    v.set_defaults(fn=cmd_serve)

    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except ArmError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
