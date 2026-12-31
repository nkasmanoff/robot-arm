# Perception Service on Raspberry Pi 5

## Hardware
* Raspberry Pi 5, 8GB recommended
* Pi Camera Module 3 or USB webcam
* xArm 1S connected via USB or Bluetooth to Pi
* xarm-agent installed in venv on Pi

## Setup

```bash
sudo apt update
sudo apt install python3-pip python3-venv libcamera-apps
pip install picamera2 mediapipe numpy pillow
```

Create venv:
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r perception_service/requirements_pi.txt
```

## Notes for Pi
* Moondream2 is large for Pi CPU. Options:
  1. Use quantized INT4 model if you have 8GB RAM
  2. Offload Moondream2 to Mac and run Pi as camera+tracker only
  3. Replace with lighter promptable detector e.g. MobileSAM + CLIP for Pi
* Run perception at 640x480, 2s interval to keep CPU <70%
* Publish summaries to `/home/pi/xarm_scene_summary.json`
* Orchestrator on Mac polls this file via SSH or MQTT

## Running
```bash
cd /Users/noahkasmanoff/Desktop/robot-arm
source xarm1s-agent/.venv/bin/activate
python -m perception_service.service_pi
```

For systemd service, create `/etc/systemd/system/xarm-perception.service`:
```
[Unit]
Description=xArm Perception Service
After=network.target

[Service]
User=pi
WorkingDirectory=/home/pi/robot-arm
ExecStart=/home/pi/robot-arm/.venv/bin/python -m perception_service.service_pi
Restart=always

[Install]
WantedBy=multi-user.target
```

## Integration with xarm-agent
* Camera capture uses picamera2 directly, not `xarm-agent look`, to avoid MCP roundtrip.
* Safety signals are sent to xarm-agent via MCP `hold_position` call from orchestrator.
* Scene summaries are consumed by Claude orchestrator on Mac.
