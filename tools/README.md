# Tools: laptop scripts, benches and simulations

Scripts that run on a laptop (Mac or Windows) next to the deck: direction finding with the Feather on USB, distance
and 3D experiments, simulations and benches, and recorders for the demo video. The live system on the Jetson is in
[`../software/`](../software/); `doa_live.py` is the one script here that also runs there (see
[`software/mics`](../software/mics/)).

Each script starts with a docstring that lists its options; `--help` prints them.

| Group | Scripts |
|---|---|
| **Mics** | `mic_check.py` (one-command check: all 3 mics alive?), `mic_monitor.py` (live levels), `record.py` (WAV from the Feather), `flash.sh` (build and flash `firmware/mic_test`, Mac) |
| **Direction finding** | `doa_live.py` (live polar plot and a bearing per sound; on the Jetson the source of the sound map and of Whisper's audio), `doa_compare.py` (compares methods on a labelled recording), `sound_map.py` (map from above, camera = 0°) |
| **Distance and 3D** (test stage) | `dist_map.py` (distance from mic level differences), `point_map.py` (each sound as a 3D point), `point_map_web.py` + `.html` (the same as a web page, live from the deck), `point_map_simtest.py` (pass/fail test, runs in CI), `make_click_track.py` + `dist_compare.py` (distance cues from loudness) |
| **Simulation** | `sim_room.py` (3-mic recordings in a room with echoes), `sim_people.py` (people around the deck, for `software/tracking`), `sim_identity.py` (who said what), `multi_source_bench.py` (two sources in the heatmap), `sound_model_check.py`, `distance_device_sim.py` |
| **Replays** | `speech_rec.py` + `speech_replay.py` (camera page streams, for the speech bubbles), `replay_people.py` (a recorded people session) |
| **Video** | `record_take.py` (one take: camera page, raw camera, deck mics, transcript into `recordings/takes/`, which git ignores) |
| **Servo** | `servo_check.py` (quick USB check of an STS3215; the real servo code is in [`software/servo`](../software/servo/)) |
| **Models** | `export_reid.py` (exports the OSNet-AIN x1.0 person re-ID network to ONNX for `software/tracking`; the deck runs it next to colour histograms) |

Install once: `pip install numpy pyserial matplotlib` (the simulations need only numpy).

## Direction finding from the laptop

**1. Plug the Feather into the laptop.** On the deck it sits on the Pi, which streams it to the Jetson, and only one
computer can use it at a time. Unplug it from the Pi, or stop the Pi's forwarder first:
`ssh pi sudo systemctl stop kit2026-mic-forwarder` (`start` again afterwards).

**2. Run:**

```
python3 tools/doa_live.py --check      # all 3 mics alive? sample rate, channel timing, USB latency
python3 tools/doa_live.py              # live polar plot + a bearing per clap/snap
python3 tools/doa_live.py --record     # same, and saves recordings/doa_<time>.wav (+ .json)
python3 tools/doa_live.py --selftest   # simulation: far-field vs near-field model by distance
python3 tools/sound_map.py             # sound map: where sounds come from, camera = 0°
```

**3. Optional: heatmap over the camera.** Add `--map-to 192.168.55.1:5900` (Jetson on USB-C, Pi camera running) and
open http://192.168.55.1:8080/. The sounds then show as a heatmap over the live picture, with a 360° bar.

### Mic geometry

The defaults are the upper deck's (`cad/upper-deck/upper_deck.scad`); don't pass `--radius` / `--mics` unless you
replay an old test-rig recording.

- The three SEN0487 mics sit on **r = 150.2 mm**, measured to the centre of the MEMS element, at **90°, 210° and
  330°**, all at the same height.
- Angles are counterclockwise seen from above. **90° is the mic straight behind the camera**; the camera looks out at
  **270°**, between the 210° and 330° mics.
- **Wiring:** A0, A1, A2 run clockwise seen from above, and the camera looks between A0 and A1: **A0 = 330°,
  A1 = 210°, A2 = 90°** (the default). In `sound_map.py`, a clap at A0 lands at −60°, at A1 at +60°, at A2 at 180°.
  If the boards get rewired, clap about 1 m out in line with each mic in turn and pass the order that fits
  (mirrored: `--mics 210,330,90`).

Accuracy in simulation with this geometry: about **1–2° from 0.5 to 3 m**. Sources closer than about 0.5 m are only
a hand's width outside the mics, which gives large errors.

`doa_live.py` reports each sound once, from the 40 ms after its onset (`--window`), and assumes a source about 1 m
away (`--range`, 0 = far field). Recordings get a `.json` with the exact sample rate and channel timing, which the
DOA tools read. `doa_compare.py --save-cal cal.json` fits a fixed delay per mic from labelled claps, for
`doa_live.py --cal cal.json`; on the clap recording it helps cross-correlation (6.4° → 3.6° median) but not the SRP
method `doa_live` uses, so it is off by default.

### Sound map (`sound_map.py`)

The same direction finding, seen from above with the **camera's direction as 0°** and angles **clockwise**
(+ = to the camera's right, 180° = behind). Dots are single sounds (claps, knocks, words; newest on the rim, bigger =
louder above the noise floor); blue bars add up all sound by direction, so steady sources (speech, a fan) show too.
`--save` writes `recordings/soundmap_<time>.png` + `.json`, `--replay FILE.wav` maps a recording, `--gate 12` helps
in a loud room. The map is in the deck's frame, so it turns with the deck.

## Distance and 3D (test stage)

**Distance map (`dist_map.py`):** adds the distance, from the level differences between the 3 mics. Run
`python3 tools/dist_map.py --calibrate` first: snap your fingers 12 times, 30–50 cm straight above the middle of the
deck, which measures the mics' gain differences (saved to `recordings/level_cal.json`). The effect is small (nearest
vs farthest mic: 4.5 dB at 0.5 m, 2.1 dB at 1 m, 1.0 dB at 2 m), so expect it to work up to about 1–1.5 m.

**3D point map (`point_map.py`):** each sound as a point in 3D (bearing, elevation, distance), drawn to scale around
the rig; keys 1–4 switch views. The arrival times give bearing and elevation, searched over 3D directions and
distances, and the levels give the distance. The table 11.6 cm under the mics (`--table`) is part of the model: its
reflection arrives 0.1–1 ms after the direct sound, and without it the distance comes out up to 2× off.

- **Limits:** 3 mics always lie in one plane, which can't tell above from below, so every sound is drawn above the
  mics. From the delays alone, elevations below about 15° look alike.
- **Room simulation test** (`python3 tools/point_map_simtest.py`, about 45 s, numpy only): clicks at 36 known spots
  (0.5–2 m out, 0–0.8 m above the mics) from `sim_room.py`, in free field and in a room with echoes. **CI runs it on
  every push** ([`.github/workflows/sim-tests.yml`](../.github/workflows/sim-tests.yml)). Bearing median 0°,
  elevation within 2.5°, distance within 4 % in free field and up to 1 m in the room; at 2 m in the room, up to 25 % off.
- **High sounds:** the 2D tools assume each sound comes from the plane of the mics. For sounds 30° or more above it
  they get the bearing wrong in simulation (median 27–70° off); the 3D search stays within 1–2°.
- **Live from the deck:** `ssh -N -L 5702:127.0.0.1:5702 jetson`, then `python tools/point_map_web.py` and open
  http://localhost:8086/. It listens in on the Jetson's raw mic stream, so the deck keeps running.
- **On the deck (2026-12-06): not convincing, so not used in the live system.** Most room sounds were only 8–15 dB
  above the noise, which gives a direction but no distance, and many points landed straight above the deck.

**Distance from loudness:** play the click track from a phone at fixed volume, moving it to the next distance in each
silent gap, then compare the cues:

```
python3 tools/make_click_track.py                    # click_track.wav: 4 groups of 10 identical clicks
python3 tools/doa_live.py --record recordings/dist_test.wav --seconds 130
python3 tools/dist_compare.py recordings/dist_test.wav --distances 0.5,1,2,3
```

## Old test-rig recording

`recordings/doa_claps_quiet_7cm.wav` is from the first test rig (mics about 7 cm from the centre, 120° apart), so it
needs the old geometry:

```
python3 tools/doa_compare.py recordings/doa_claps_quiet_7cm.wav --radius 0.07 --mics 0,120,240 \
    --labels "3-9:0,17-24:120,30-36:240,42-48:60,54-60:180,64-70:300"
```

It holds 6 groups of 3 claps at about 1 m, in a quiet room. The labels give the time windows in seconds and the clap
direction (0 = towards A0). Most claps clip.

## Flashing the Feather

Mac: `tools/flash.sh firmware/mic_test`. Windows:
`arduino-cli upload --fqbn rp2040:rp2040:adafruit_feather_rp2350_hstx:psram=8mb -p COM6 firmware/mic_test` (run
`arduino-cli compile` with the same FQBN first).
