# KA-IGNITE Hackathon Karlsruhe: Edge AI Track

**Project:** TBD (see shortlist below)
**Event info:** [Notion page](https://global-whale-cad.notion.site/KA-IGNITE-427c7ca0df9680638169c942c9dd11fd)

## Challenge: "Pull it off the cloud"
Run AI where the data is created. Solve a real problem, with ML on a microcontroller, board or local server, and show it in a live demo with the internet off.

**Judging:** problem relevance, solution quality, live demo, hardware fit.

## Rules
- Use real hardware.
- Everything is designed, built and coded this weekend.
- Declare your own hardware at registration.
- List all reused code and models.
- Say clearly what is real and what is faked.
- The device needs an off switch, and nothing may be loose.

## Schedule (Karlsruhe time)
| When | What |
|---|---|
| Fri 19:00 | Challenge pick |
| Sun 12:00 | Build freeze |
| Sun 13:30–15:00 | Demos (5 min + Q&A) |
| Sun 16:00 | Awards |
| Sun 16:30 | Hardware return |

## Prizes
- Track winner: up to €250 at KIT nova + certificate
- Best overall: 3 months ElevenLabs Pro per team member
- ElevenLabs award: 3 months ElevenLabs Scale

## Hardware

**Event hardware:** Arduino UNO Q, ESP32, Modulino sensors, mini PCs, DGX Spark (limited), makerspace 3D printers.

**Team compute:** NVIDIA Jetson Orin Nano Super 8GB (×3)

**Sensors**
| Item | Qty |
|---|---|
| Luxonis OAK-D Lite (depth + AI camera) | 3 |
| Intel RealSense D435f (depth camera) | 3 |
| Slamtec RPLIDAR C1 | 9 |
| M5Stack MLX90640 thermal camera | 1 |
| Raythink EX100 Pro thermal camera | 1 |
| BNO055 IMU | 6 |
| WowRobo 2MP USB SO-101 wrist cam | 2 |
| Joy-it IMX219 120° camera | 19 |
| DFRobot SEN0487 MEMS microphone | 9 |

**Kits:** Joy-it SensorKit X40 (8), Arduino Starter Kit R4 (8), Seeed XIAO starter kit, no board (5), Seeed Grove Creator Kit (1)

**Accessories:** Waveshare 7" HDMI touch display (8), 0.96" OLED (9), 1.8" TFT (19), Hama E80 speakers (8), Cudy WR3000 router (3)

## Goal
A hardware-heavy project: camera or mic detection that triggers a physical action, fully showcasable live.

## Code map

| Where | What |
|---|---|
| `software/servo/` | **The servo code.** `sts3215.py` spins the STS3215 and reads its angle with precise timestamps; use it for everything servo-related. Also has a live console (`python3 sts3215.py`). See its README. |
| `software/comms/` | Pi → Jetson camera streaming and the Jetson's YOLO detector, plus the browser view at http://192.168.55.1:8080/. See its README. |
| `software/doa/` | Direction-of-arrival processing (`doa_live.py`, `compare_methods.py`) |
| `software/feather_mic_stream/`, `firmware/` | Feather RP2350 mic firmware |
| `tools/` | Quick checks and recording tools (mic check/monitor, recording, USB servo check) |
| `cad/` | Rig CAD, exports and print files |

**Device access** (Jetson over USB-C, Pi through the Jetson's hotspot): `ssh jetson` (user `tim`, 192.168.55.1) and `ssh pi` (user `tom`). The hotspot password is in `secrets/hotspot.env`, which git ignores.

## Idea shortlist (not decided yet)
1. **Sound source turret** (recommended): MEMS mic array localizes a sound, a pan/tilt camera turns to it and identifies the source.
2. **Depth-camera safety stop:** depth camera detects a hand near a machine and cuts power.
3. **Thermal + RGB hot-spot spotter:** fuses thermal and RGB, points a laser at the hot spot.
4. **Lidar room guardian:** RPLIDAR watches a room and announces intruders with an ElevenLabs voice.
5. **SO-101 teach-and-sort arm:** show the arm examples, then it sorts objects by itself.

## Reused code and models
_To fill in (required by the rules)._

## Real vs. faked
_To fill in before the demo._
