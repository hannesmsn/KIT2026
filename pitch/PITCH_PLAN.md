# Pitch plan: KA:IGNITE, Track 2 (Edge AI)

Six advisor agents worked on this, each from one angle: judging criteria, problem and story, live-demo risk, ElevenLabs and best overall, skeptical-judge Q&A, competition and staging. A seventh agent, acting as head judge, then resolved their disagreements. This file is the result.

**Track 2 judging criteria:** relevance of the problem, how well it is solved, live demo, hardware fit.
**Format:** 5 min plus Q&A, Sun 13:30. Build freeze is Sun 12:00.

## Positioning line

> "Acoustic cameras cost 25–40 thousand euros. We built one from three 3-euro microphones on a spinning deck. It finds which thing in the room is making that noise, with the internet off."

## Decisions (where the advisors disagreed)

| Question | Decision | Why |
|---|---|---|
| Problem to lead with | **"Which thing is making that noise?"** (a chirping smoke alarm at 3 a.m., a rattling fan, a beeping machine). Steady source, audible band, direction only. Deaf and hard-of-hearing sound awareness gets **one sentence** as a second use. | It matches the physics: 3 mics, about 15°, one dominant source, one map turn every ~7 s. A "captions for Deaf people" pitch is emotionally strong, but it fails at the first question about two people talking at once. |
| Whisper speech bubbles | **Cut** | Fragile in a noisy hall, 3+ h of work, feels like surveillance |
| ElevenLabs prize | **Not a goal.** At most 1 h, one person, only after the live map works and only if the organisers confirm that build-time use counts. If it does: generate a declared SFX v3 library of test sounds (alarm, chirp, rattle). Pitch line: "generated in the cloud at build time, inferred at the edge." | All usable ElevenLabs products run in the cloud; on-device is waitlist-only and doesn't support Jetson. Track 3 voice companions will likely win that prize. A speaker on the device is itself a sound source. |
| ML priority | **(0)** Audio link and live rotated map. **(1)** YOLO–bearing fusion ("it's the laptop"). **(2)** YAMNet sound label, Sun 07:00–08:30, only if the map is stable. Class-gated map and stitched panorama are stretch goals. | Fusion is the cheapest visible answer to "where is the AI?" YOLO26s already runs. |
| Opening hook | **Hidden phone.** Keep the finger snap for walk-ups at the table. | Steady source, so the method actually works. The judge takes part. |
| Is the spin defensible? | **Keep spinning; never claim more resolution.** Headline the *ghost suppression*, measured. Backups: one 120° camera covers 360°; the deck doubles as a pan unit (it stops and turns the camera to the source); every bearing gets the same accuracy. | Hardware fit is where we beat the "YOLO on a mini PC" entries |

## The 5 minutes

| Time | What | Who |
|---|---|---|
| 0:00–0:20 | Deck is already spinning and the projector shows the live radar. Before anyone speaks, hand a judge the phone: "Hide this behind the laptop, the backpack or the cup, and press play." Then the positioning line. | Speaker, sound holder |
| 0:20–0:50 | **Problem:** the smoke alarm chirping somewhere. Ears can't tell you which object it is; acoustic cameras that can cost 25–40 k€. A microphone that is always on in a room must not stream to a cloud. | Speaker |
| 0:50–1:10 | **Proof it's offline:** WAN port empty, `ping 1.1.1.1` fails on screen, a big "INTERNET: OFF" badge | Demo driver |
| 1:10–2:45 | **Live demo:** ghost blobs circle while the real source stays put → the arrow locks → the deck stops and turns the camera → "it's the **laptop**" (YOLO box). Repeat once at a new spot. Talk through the ~7 s turns; don't leave silence. | All |
| 2:45–3:30 | **How it works**, one slide: one ADC means one clock for 3 mics; the servo encoder is the angle sensor; Wi-Fi from the deck, so no slip ring; on the Jetson, SRP-PHAT → rotate by angle → accumulate, fused with YOLO26s. Then the sine-wave animation from `docs/sound-detection-physics.html`: "spinning makes three mics honest." | Speaker |
| 3:30–4:10 | **Measured, not claimed:** median and p90 error in *this hall*, spinning vs static. Ghost ratio with a 3 kHz tone. Latency. Bill of materials in € vs 25–40 k€. Georgia Tech got 7.6° with a static 8-mic array, for reference. | Speaker |
| 4:10–4:30 | **Honesty line, spoken:** "Live: capture, direction finding, rotating map, camera, YOLO. Staged: our phone plays the test sound. Pretrained: YOLO26s (and YAMNet). Direction only, one dominant source, audible band." | Speaker |
| 4:30–4:50 | **Close:** "Physics is the ears, AI is the understanding, and none of it leaves the room." Next steps: a fixed hub mic, a second unit for range. | Speaker |

ML framing for Q&A: SRP-PHAT finds *where*, deliberately. With 3 mics, physics beats any neural direction finder we could train in 48 h. YOLO and YAMNet find *what*. Both models are pretrained; our work is deployment (TensorRT FP16) and fusion on the device.

## Claims we must NOT make

- Spinning increases resolution or aperture, or makes a "virtual array"
- Distance, elevation, 3D
- Several talkers, crowds, "who said what"
- Leak detection (leaks are ultrasonic; our mics stop at 8 kHz)
- "Uses Doppler"
- "AI does the localization"
- "0.088° accuracy" (that is the encoder step)
- "First rotating mic array". Say "no documented hobby or hackathon build".
- "Replaces a 40 k€ camera"
- **"3.6°"**: that was in-sample, offline, on the 7 cm rig
- "Real-time", until latency is measured

## Measurements (Sat night, Sun ≤ 09:00), each ≤ 20 min

1. **Accuracy, spinning vs static, in the hall:** 8 bearings at 45° spacing, 2 m away, 10 s of pink noise each. Report median, p90 and false-peak ratio.
2. **Ghosts:** a 3 kHz tone, static vs spinning, as a screenshot pair. This is the best slide.
3. **Latency:** film the clap and the screen in phone slow motion, 5 claps. Also YOLO ms and fps from `/stats.json`, and how long the power bank lasts.
4. **Two sources** (only for Q&A): the smallest separation that still gives two peaks.
5. **Bill of materials in €.**

## Build: critical path and cut list

Audio Pi → Jetson does not exist yet (`AUDIO` is only reserved in `protocol.py`), and the live spin map does not exist yet. Everything else waits for these two.

| When | Software | Hardware |
|---|---|---|
| Sat now–17 | Audio bridge: `socat TCP-LISTEN:5601,reuseaddr FILE:/dev/ttyACM0,raw,echo=0` on the Pi; `serial.serial_for_url` in `doa_live.py` (`--port socket://<pi>:5601`) | Print upper deck + lower level (the deck needs the Core One L: **book it**); simplest base (servo cradle + bearing on a board) |
| 17–20 | Live map: SRP per hop → rotate by `tracker.angle_at()` → accumulate with decay → web UI | Mics at r = 150 mm, tie down cables, **2 off switches** (servo rocker, deck USB-C). Tap test, static clap test. |
| ~20:00 | **Judges walk the floor: show a spinning deck with any live map** and ask each one the framing question | |
| 20–23 | First spin at 45–60°/s, servo noise template, YOLO–bearing fusion | Balance, 30 min soak test |
| 23–01 | Record the **golden fallback session** (WAV + screen video). Measurements 1–3 if possible. | Charge everything |
| 01–07 | **Sleep.** Presenters get ≥ 5 h. | |
| Sun 07–09:30 | Tune in the noisy hall (band 1.5–7 kHz, onset gating, background subtraction). Measurements. YAMNet only if stable by 08:30. | |
| **09:30** | **Feature freeze.** Only bug fixes from here. | |
| 09:30–12:00 | README credits + real vs. faked, slides, 3 timed rehearsals (one with a forced Wi-Fi failure), `git tag demo-v1` | |

**Cut:** Whisper, voice output, phone trigger page, depth/distance, elevation, CLAP/YOLO-World, LLM narration, stitched panorama, beamformer steps B/C, > 120°/s, lens calibration, ArUco, chrony (PING/PONG already syncs), setups B–D.

## Demo risks and fallbacks

- **Hall noise:** sources ≥ 1.5 m away (claps clipped at 1 m), a broadband burst track (0.4 s on / 0.6 s off), a band-pass in demo mode, a clipping warning per channel. The venue PA shows up as a real peak: point at it as proof.
- **Wi-Fi:** use the team's Cudy WR3000 on **5 GHz** with the WAN port empty. The Jetson connects over Ethernet with a static IP. This doubles as visible proof that it's offline. Drop video to ~2 Mbit/s for the demo. **Test tonight.**
- **Power:** fresh power bank at 13:15, `vcgencmd get_throttled` = 0x0, servo on its own PSU with a rocker switch (the **off switch**).
- **Mechanics:** nothing loose, carry it by the base, keep-out ring on the table, spares (hot glue, zip ties, mic posts).
- **Fallback ladder** (one rehearsed command each, < 20 s):
  1. Static deck, Feather USB straight into the Jetson
  2. Same DSP on the laptop. Say it isn't on the edge device.
  3. Replay the golden session with a "RECORDED Sat 23:xx" banner, said out loud

## Staging

- **Live screen is the star.** Projector or HDMI driven from the Jetson. Laptop only as a browser.
- **Layout:** big radar sweep with a moving arrow (readable from the back row), camera strip, labels, a stats panel (deck angle, °/s, models, latency) and the INTERNET: OFF badge. The 7" display on the base is the backup and serves walk-ups.
- **Max 5 slides:** problem, how it works, the spin animation, measured numbers, real vs. faked plus credits.
- **On the table:** mics colour-tagged to match the screen, masking-tape labels with one reason per part ("Feather RP2350: one clock for 3 mics"), a big off switch, a table tent saying "Make a sound. It finds you." Optional: an LED or Modulino pointer on the base aimed at the source. That gives a physical output and uses event hardware.
- **Roles for 3 people:**
  - Speaker + timekeeper
  - Demo driver + fallback ladder
  - DSP Q&A + sound holder
- **15 s booth pitch:** "Acoustic cameras cost 40,000 euros. We built one from three cheap mics on a spinning deck. The spin cancels the ghost echoes, and a Jetson maps and names the sound with the internet off. Snap your fingers: watch it find you."

## Top Q&A answers (keep them short)

- **Why spin?** One camera covers 360°. Ghosts and reflections are tied to the deck, so they smear out while real sources stay put. Every mic pair gets its sharp broadside angle. Then show measurement 2.
- **Where's the AI?** DSP for *where*, on purpose; YOLO26s/YAMNet on the Jetson for *what*, fused. Edge because room audio and video must not leave the room, and 3 × 48 kHz plus video is a lot of bandwidth.
- **Why Jetson + Pi + Feather?** One job each:
  - Feather: microsecond-exact sampling on one clock. Separate recorders drift 2.4 samples/s.
  - Pi: a wireless bridge instead of a slip ring. Measured: 30 fps, 0 frames lost, 1–3 ms round trip.
  - Jetson: the GPU.

  A product would merge them into one board.
- **Doppler?** ±0.4 Hz on 1 kHz at 50°/s, against FFT bins tens of Hz wide. Negligible. The real motion error is the 1.1° the deck turns per frame, handled by tagging each frame with its midpoint angle.
- **Distance?** Bearing only. A second unit or a hub mic is the next step.
- **Built this weekend?** Show `git log` and the prints. Own hardware is declared.

## Do today

- [ ] Ask the organisers:
  - Submission platform and deadline
  - Own hardware declared?
  - Stage or table, HDMI, power, setup time, slot order
  - How "internet off" is checked
  - ElevenLabs: does build-time use count, and is there an opt-in?
- [ ] Book the Core One L for the upper deck
- [ ] Fix the repo inconsistencies before any judge reads it:
  - docs say r = 70 mm, the deck is 150 mm
  - skew is 6.9 µs vs 2.3 µs
  - `pipeline.html` says "midpoint" angle stamping, the servo README says never
- [ ] Fill in the README: project name, "Reused code and models", "Real vs. faked". Drafts below.
- [ ] Ask each judge-mentor on the floor one question: "Noise-hunting or accessibility: which convinces you?" Log the answers.

### README draft: Reused code and models
- **YOLO26s** (Ultralytics, pretrained on COCO, AGPL-3.0), exported to ONNX and run with TensorRT FP16 on the Jetson. The decoding and CUDA glue in `detector.py` are ours.
- **NVIDIA JetPack:** TensorRT, CUDA, GStreamer (avdec_h264), PyGObject.
- **Pi:** Raspberry Pi OS with `rpicam-vid` (libcamera).
- **Feather:** arduino-pico core and Pico SDK (adc, dma, clocks).
- **Python:** numpy, pyserial, matplotlib.
- **CAD:** CadQuery, OpenSCAD.
- **Servo:** Feetech SCServo SDK, only in `tools/servo_check.py`. The STS3215 driver is ours.
- **Algorithms from the literature, implemented by us:** GCC-PHAT / SRP-PHAT (Knapp & Carter; DiBiase) and rotating-array averaging (Gala et al., arXiv 1804.05111).
- **Claude Code** co-wrote code and docs (see the commit trailers).
- *Add socat, YAMNet and ElevenLabs SFX if used.*

### README draft: Real vs. faked
- **Live and offline:** mic capture, direction finding, servo angle, rotating map, camera, YOLO. All of it runs on the Feather, Pi and Jetson.
- **Staged:** the test sound is our phone playing bursts. Finding it is real.
- **Prepared beforehand:** model weights downloaded while online, TensorRT engine built in advance, calibration constants, accuracy measured Sunday morning.
- **Not built:** *list what was cut.*
- **Any recorded replay** is labelled on screen and said out loud.
