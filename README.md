# KA-IGNITE Hackathon Karlsruhe: Edge AI Track

**Project:** TBD (see shortlist below)
**Event info:** [Notion page](https://global-whale-cad.notion.site/KA-IGNITE-427c7ca0df9680638169c942c9dd11fd)

---

# ▶ TESTING DIRECTION FINDING FROM YOUR LAPTOP: USE `tools/doa_live.py`

**This is the script to use for mic / direction-finding tests from a laptop (Mac or Windows).** It already has the **new mic positions** of the upper deck built in. Don't use older copies, and don't pass `--radius` / `--mics` unless you're replaying an old test-rig recording.

**Mic geometry (default since 2026-12-05):** from `cad/upper-deck/upper_deck.scad`.
- The three SEN0487 mics sit on **r = 150.2 mm**, measured to the centre of the MEMS element. The MEMS is centred across each board, 9.73 mm from the pin edge (DFRobot's drawing), and the boards rest against the outer wall of their seats.
- They're at **90°, 210° and 330°**, all at the same height. The printed deck (`cad/gcode/upper_deck_0.4n_0.15mm_PLA_COREONEL_3h13m.bgcode`) has the holders exactly there (scale 1, holder centres on r = 147.43 mm).
- Angles are counterclockwise seen from above:
  - **90° = the mic straight behind the camera**;
  - the camera looks out at **270°**, between the 210° and 330° mics.
- Bearings printed by the script use the same angles.
- **Wiring (team, 2026-12-05):** seen from above, A0, A1, A2 run clockwise and the camera looks between A0 and A1: **A0 = 330°, A1 = 210°, A2 = 90°** (the default).

**1. Plug the Feather into your laptop.** It's normally on the Pi, which streams it to the Jetson, and only one computer can use it at a time. Unplug it from the Pi, or stop the Pi's forwarder first: `ssh pi sudo systemctl stop kit2026-mic-forwarder`. Start it again afterwards with `start`.

**2. Install the libraries once:** `pip install numpy pyserial matplotlib`.

**3. Run:**

```
python3 tools/doa_live.py --check      # all 3 mics alive? sample rate, USB latency
python3 tools/doa_live.py              # live polar plot + a bearing per clap/snap
python3 tools/doa_live.py --record     # same, and saves recordings/doa_<time>.wav (+ .json)
python3 tools/sound_map.py             # sound map: where sounds come from, camera = 0°
```

**4. Wiring (confirmed on the deck, 2026-12-05):** **A0 = 330°, A1 = 210°, A2 = 90°**, the default.
- A0 and A1 are the two mics either side of the camera, A0 on the picture's left. A2 is the mic behind the camera. In `sound_map.py`, a clap at A0 lands at −60°, at A1 at +60°, at A2 at 180°.
- If the boards get rewired, clap about 1 m out, straight in line with each mic in turn, and pass the order that fits (mirrored: `--mics 210,330,90`).

**5. Optional: heatmap over the camera.** Add `--map-to 192.168.55.1:5900` (Jetson on USB-C, Pi camera running) and open http://192.168.55.1:8080/. The sounds then show as a heatmap over the live picture, with a 360° bar.

**Sound map (`tools/sound_map.py`):** the same direction finding, shown from above with the **camera's direction as 0°** and angles **clockwise** (+ = to the camera's right, −60° = ahead left, 180° = behind). Dots are single sounds (claps, knocks, words; newest on the rim, bigger = louder above the noise floor); blue bars add up all sound by direction, so steady sources (speech, a fan) show too. `--save` writes `recordings/soundmap_<time>.png` + `.json` at the end, `--replay FILE.wav` maps a recording. In a loud room add `--gate 12`. The map turns with the deck: it is in the deck's frame, not the room's.

**Distance map (`tools/dist_map.py`, test stage):** adds the distance, from the level differences between the 3 mics. Run `python3 tools/dist_map.py --calibrate` first: snap your fingers 12 times, 30–50 cm straight above the middle of the deck, which is the same distance from every mic, so it measures the mics' gain differences (saved to `recordings/level_cal.json`). Then `python3 tools/dist_map.py`. The effect is small (nearest vs farthest mic: 4.5 dB at 0.5 m, 2.1 dB at 1 m, 1.0 dB at 2 m), so expect it to work up to about 1–1.5 m. Each dot has a bar for the distances that still fit; clipped sounds get no distance. `--record` saves the audio for `--replay`.

Accuracy in simulation with this geometry: about **1–2° from 0.5 to 3 m**. Sound sources closer than about 0.5 m are only a hand's width outside the mics, which gives large errors.

**3D point map (`tools/point_map.py`, test stage):** each sound as a point in 3D (bearing, elevation above the mics, distance), drawn to scale around the rig. Drag to turn it; keys 1–4 switch between 3D, from above, from the side and the camera's view. It uses the distance map's calibration (`python3 tools/point_map.py --calibrate` runs the same one), then `python3 tools/point_map.py`.
- **How:** the arrival times give bearing and elevation, as in `doa_live.py` but searched over 3D directions and distances. The levels then give the distance. The table under the rig (11.6 cm below the mics, `--table`) is part of that model. Its reflection arrives 0.1–1 ms after the direct sound, too soon to cut off, and without it in the model the distance comes out up to 2× off. The free-field distance of `dist_map.py` is printed and saved too, for comparison.
- **Limits:** 3 mics always lie in one plane, which can't tell above from below, so every sound is drawn above the mics. From the delays alone, elevations below about 15° look alike.
- **Simulation** (`--selftest`, best case, no room): elevation within 1–3°. Distance mostly within 10 % up to 1 m and 25 % at 2 m, on a hard table as well as in free field.
- **Room simulation test** (`python3 tools/point_map_simtest.py`, about 45 s, numpy only): clicks at 36 known spots (0.5–2 m out, 0–0.8 m above the mics) from `tools/sim_room.py`, in free field and in a room with echoes, replayed through the map and checked against limits. **GitHub runs it on every push and pull request** (`.github/workflows/sim-tests.yml`; results under the repo's Actions tab). On 2026-12-05: bearing median 0°, elevation within 2.5°, distance within 4 % in free field and up to 1 m in the room. At 2 m in the room the echoes put the distance up to 25 % off either way. The room also gives a few extra points from echoes, all without a distance. Best case only: ideal mics, no table under the rig, no gain errors.
- **Bearings of high sounds:** the 2D tools (`doa_live.py`, `sound_map.py`, `dist_map.py`) assume each sound comes from the plane of the mics. In simulation they get the bearing wrong for sounds 30° or more above the mics (median 27–70° off, sometimes the opposite direction); the 3D search stays within 1–2° at every elevation.
- `--save` writes the points to `recordings/pointmap_<time>.json` + `.png`.
- **As a web page, live from the deck** (`tools/point_map_web.py`): `ssh -N -L 5702:127.0.0.1:5702 jetson`, then `python tools/point_map_web.py` and open http://localhost:8086/. It listens in on the Jetson's raw mic stream (`doa_live.py --tap 5702`), so the deck keeps running; the locator runs on the laptop. Same map and options as `point_map.py` (`--source usb` for a Feather on the laptop). `point_map.py --source tap:127.0.0.1:5702` takes the same stream.
- **Live on the deck, 2026-12-06: not convincing, so not used in the live system.** Calibrated from 12 snaps (gains A0 −0.80, A1 −0.26, A2 +1.24 dB, spread 0.43 dB). Most sounds were quiet room sounds 8–15 dB above the noise, which get a direction but no distance. Many points landed straight above the deck centre (elevation about 90°), which is what all three mics hearing a sound at the same moment gives. Not looked into further.

**Multi-person tracking (`software/tracking/`, test stage, simulation only):** people around the deck with ids that survive the deck's turns. It combines YOLO person boxes and sound bearings in the room's frame. A person behind the deck is first *heard*, then *seen* once the camera turns there. `python tools/sim_people.py` compares it with the camera page's tracker on simulated scenes. It is not wired into the live pipeline yet; see `software/tracking/README.md`. **Identities and who said what** (same folder, simulated only, first deck test: `software/PEOPLE_TEST_PLAN.md`): each person keeps one name all session, by appearance (colour histograms of the detector's own crops, thresholds measured in the room) plus place, and each Whisper sentence goes to the person who said it. Names show on the camera page's boxes, bubbles and transcript, people out of view at the picture's side; the people page is /people/ on the receiver's port. The receiver's service file starts it (`--people`). `python tools/sim_identity.py` is its bench, `tools/replay_people.py` replays a session recorded on the deck. **Claude connected to the device: please try out version "Hannes test", first the two-person tracking, then the distance tracking (point map). The steps are in `software/tracking/README.md`, section "Try it out".**

---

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

## Idea shortlist (not decided yet)
1. **Sound source turret** (recommended): MEMS mic array localizes a sound, a pan/tilt camera turns to it and identifies the source.
2. **Depth-camera safety stop:** depth camera detects a hand near a machine and cuts power.
3. **Thermal + RGB hot-spot spotter:** fuses thermal and RGB, points a laser at the hot spot.
4. **Lidar room guardian:** RPLIDAR watches a room and announces intruders with an ElevenLabs voice.
5. **SO-101 teach-and-sort arm:** show the arm examples, then it sorts objects by itself.

## Repo layout
| Folder | What |
|---|---|
| `software/servo/` | **The servo code: use it for everything servo-related.** `sts3215.py` spins the STS3215 and reads its angle with precise (~0.1 ms) timestamps, on the Jetson's UART or over USB. `python3 sts3215.py` opens a live console. `follow_speaker.py` turns the camera to whoever is talking (to the centre of several speakers). See `software/servo/README.md`. |
| `software/spin/` | **The original plan, as one program:** `spin_panorama.py` spins the deck, adds the mics' sound map up in the room's frame and builds a 360° camera panorama with the sound over it (page :8082). Tested in simulation only so far; `--selftest`, `--sim`. See `software/spin/README.md`. |
| `software/comms/` | Pi → Jetson camera streaming and YOLO on the Jetson, with a browser view at http://192.168.55.1:8080/ that also draws the sound heatmap (`jetson/sound_overlay.py`). See `software/comms/README.md`. |
| `software/mics/` | Feather mics (on the Pi's USB) → Jetson: the Pi forwards the stream, the Jetson runs `tools/doa_live.py` (direction finding on all 3 mics) and sends mic A0 to Whisper. See `software/mics/README.md`. |
| `software/voice/` | **Not in use: don't use the voice commands.** **Voice commands:** "Keksimperium" / "Cookie Empire" + start meeting, start tracking, start marking, no turns, turn 30, look at me, stop, … Switches the camera page's follow switch, marking and transcript, turns the deck, writes meeting transcripts. Status page http://192.168.55.1:8083/. See `software/voice/README.md`. |
| `software/whisper/` | Speech to text on the Jetson (whisper.cpp on the GPU): audio in, timestamped text out, live page at http://192.168.55.1:8081/. `laptop_mic.py` streams the laptop mic to it. See `software/whisper/README.md`. |
| `firmware/mic_test` | Feather RP2350 sketch for the 3 mics (A0–A2): level stats, raw blocks, gapless 3-channel audio stream. The stream runs the ADC at up to 500 kS/s (432 kS/s for 3 × 48 kHz), so the channels are sampled 2.3 µs apart, averages 3 conversions per sample, and sends ~0.8 ms chunks with sample-exact timestamps. The only firmware the tools below use. |
| `tools/` | Laptop scripts: `record.py`, `mic_monitor.py`, `mic_check.py`, `servo_check.py` (Mac, quick USB check; real servo code is in `software/servo/`), `doa_live.py`, `doa_compare.py`, `sound_map.py`, `dist_map.py` and `point_map.py` (direction finding; `sound_map.py` shows where sounds come from, camera = 0°; `dist_map.py` adds the distance from the mic level differences; `point_map.py` puts each sound in 3D: bearing, elevation, distance; `point_map_simtest.py` tests it on `sim_room.py` recordings, also in CI), `make_click_track.py` and `dist_compare.py` (distance from loudness); the last four run on Mac and Windows |
| `recordings/` | WAV recordings. 3-channel files (A0, A1, A2) work with `record.py` and with the DOA tools. |
| `cad/` | 3D models of the rig, see `cad/README.md` |

**Devices:** `ssh jetson` reaches the Jetson over USB-C (user `tim`, 192.168.55.1). `ssh pi` reaches the Pi through the Jetson's hotspot (user `tom`). The hotspot password is in `secrets/hotspot.env`, which git ignores.

**Flashing:** Mac: `tools/flash.sh firmware/mic_test`. Windows: `arduino-cli upload --fqbn rp2040:rp2040:adafruit_feather_rp2350_hstx:psram=8mb -p COM6 firmware/mic_test` (run `arduino-cli compile` with the same FQBN first).

**Direction finding (test stage; methods are still being compared). For laptop tests, start with the box at the top of this file:**
```
python3 tools/doa_live.py --check        # all 3 mics alive? rates, channel timing, USB latency
python3 tools/doa_live.py --record       # live polar plot, saves recordings/doa_<time>.wav (+ .json)
python3 tools/doa_live.py --selftest     # simulation: far-field vs near-field model by distance
python3 tools/doa_compare.py recordings/doa_claps_quiet_7cm.wav --radius 0.07 --mics 0,120,240 \
    --labels "3-9:0,17-24:120,30-36:240,42-48:60,54-60:180,64-70:300"
```
Both scripts default to the upper-deck geometry (see the box at the top). Recordings from the old 7 cm test rig need `--radius 0.07 --mics 0,120,240`, as above.
`doa_claps_quiet_7cm.wav` holds 6 groups of 3 claps at about 1 m, recorded in a quiet room on the test rig with the older firmware: mics about 7 cm from the centre, 120° apart, array plane horizontal. Not the final geometry. The labels give the time windows in seconds and the clap direction in degrees: 0 = towards A0, 120 = towards A1, 240 = towards A2. Most claps clip, so lower the gain or clap further away for the next recording.

`doa_live.py` reports each sound once, from the 40 ms after its onset (`--window`), and assumes a source about 1 m away (`--range`, 0 = far field). Recordings get a `.json` with the exact sample rate and channel timing, which the DOA tools read. `doa_compare.py --save-cal cal.json` fits a fixed delay per mic from labelled claps, for `doa_live.py --cal cal.json`. On the clap recording it helps the cross-correlation method (6.4° → 3.6° median) but not the SRP method `doa_live` uses, so it is off by default.

**Distance from loudness (test stage):** play the click track from a phone at fixed volume, moving it to the next distance in each silent gap, then compare the cues (direct level, peak, total level, direct-to-reverberant ratio, level difference between mics):
```
python3 tools/make_click_track.py                    # click_track.wav: 4 groups of 10 identical clicks
python3 tools/doa_live.py --record recordings/dist_test.wav --seconds 130
python3 tools/dist_compare.py recordings/dist_test.wav --distances 0.5,1,2,3
```

## Reused code and models
_To fill in (required by the rules)._

## Real vs. faked
_To fill in before the demo._
