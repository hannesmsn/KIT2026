▶ **Project demo: [youtu.be/TKgiBRd7tbU](https://youtu.be/TKgiBRd7tbU)**

# KIT2026 acoustic camera

**Hears who is talking, turns the camera to them, and writes down who said what. With the internet off.**

Built in one weekend at the KA:IGNITE hackathon in Karlsruhe, Track 2 (Edge AI): *"Pull it off the cloud. Run AI
where the data is created."*

![The deck's camera page: the person speaking gets a box with their name and a speech bubble; the radar on the right shows where the voices are](docs/images/camera-page.jpg)

*The deck's own web page during a meeting, recorded live. The deck heard Hannes, turned to him and put his name and
his words next to him. On the right: the radar of the voices around the deck, the follow switch and the speaker
timeline.*

▶ **Project video (2:18):** [`video/kit2026_video.mp4`](video/kit2026_video.mp4)

## The problem

AI note-takers send your meeting to the cloud, which rules them out for anything confidential. And a conference
microphone in the middle of the table hears everyone, but doesn't know who said what.

## What we built

A small turning deck that sits in the middle of the meeting table:

- **Three microphones** on one clock hear when a voice reaches each of them, which gives its direction.
- **A servo turns the camera** to whoever is talking (or to the middle of the group when several people take turns).
- **YOLO** finds the people in the picture, and each person **keeps one identity** all meeting, by appearance (a
  person re-ID network plus clothing colours) and position, even while the camera looks away.
- **Whisper** transcribes what is said, **one stream per person**: the audio is split by whose box the sound came
  from, so each sentence goes to the person who said it, as a speech bubble next to them and into the minutes.
- **Voice commands** run the meeting: *"Cookie, start meeting"*, *"Cookie, turn 360"*, *"Cookie, meeting end"*.
- At the end, the **minutes are ready**: a Markdown file with time, speaker and text for every line, stored on the device.

Everything runs on the deck and a Jetson next to it, with **three AI models in parallel on the Jetson's GPU**:
YOLO26s (people), OSNet-AIN (who is who) and Whisper large-v3-turbo (speech). No cloud, no internet; nothing leaves
the room.

<table>
<tr>
<td width="50%"><img src="docs/images/whiteboard-meeting.jpg" alt="The camera follows a speaker presenting at the whiteboard, with his words in a bubble"></td>
<td width="50%"><img src="docs/images/meeting-minutes.jpg" alt="The meeting minutes the deck wrote: time, speaker and text per line"></td>
</tr>
<tr>
<td><em>Presenting at the whiteboard: the camera follows, digitally zoomed; the timeline at the bottom right shows who spoke when.</em></td>
<td><em>The minutes the deck wrote for that meeting (excerpt of <code>meeting_20261206_075752.md</code>).</em></td>
</tr>
</table>

## The hardware

<table>
<tr>
<td width="55%"><img src="cad/lower-level/out/preview_iso.png" alt="CAD model of the deck: three mic posts on long arms, the camera stand in the middle, the power bank underneath"></td>
<td>

| Part | Job |
|---|---|
| 3 × DFRobot SEN0487 MEMS mic | Ears, on r = 150 mm at 120° spacing |
| Adafruit Feather RP2350 | Samples all 3 mics on one ADC: one clock, 2.3 µs apart |
| Joy-it IMX219 camera | On the rotation axis, tilted up 8° |
| Raspberry Pi 4 | On the deck: sends audio and video over Wi-Fi, so no cable crosses the turning joint |
| Feetech STS3215 servo | Turns the deck; its encoder is the angle sensor |
| Power bank | Under the deck, turns with it |
| NVIDIA Jetson Orin Nano Super | On the table: all the AI and the web pages |

</td>
</tr>
</table>

The deck is three 3D-printed parts (upper deck, power-bank level, servo holder), modelled in OpenSCAD and printed on
a Prusa Core One. See [`cad/`](cad/).

## How it works

```
 3 mics ─► Feather ─USB─► Pi ═Wi-Fi═► Jetson: direction finding (SRP-PHAT) ──► sound map, who is talking where
 camera ──────────────────► Pi ═Wi-Fi═► Jetson: H.264 decode ─► YOLO26s (TensorRT FP16) ─► person boxes
                                        Jetson: person crops ─► OSNet-AIN re-ID (TensorRT FP16) + colours ─► identities
                                        Jetson: audio split by whose box it came from ─► one Whisper large-v3-turbo
                                                stream per person (whisper.cpp, CUDA) ─► bubbles, transcript, minutes
 servo ◄── UART ── Jetson: follow_speaker turns the camera to the speaker
```

1. **Hearing the direction.** A voice reaches the three mics at slightly different times (up to about 0.75 ms
   apart). Because one ADC samples all three, those delays are exact. SRP-PHAT turns them into a direction map;
   the strongest peak is the speaker. In simulation the bearing is within 1–2° from 0.5 to 3 m. See
   [`docs/sound-detection-physics.html`](docs/sound-detection-physics.html).
2. **Turning.** The servo's angle is timestamped to well under a millisecond on the Jetson's clock, so every sound and
   every camera frame is placed in the room's frame even while the deck turns.
3. **Seeing and knowing who is who.** YOLO26s finds people at 10 detections/s. A person re-ID network
   (OSNet-AIN x1.0, 12 ms for one crop) and the colours of head, top and legs describe each person's look; together
   with where they are in the room, that gives each person one identity that survives the camera looking away.
   Faces are not used.
4. **Who said it.** About every 40 ms, the loudest spot of the sound map is matched to a person's box. Each
   utterance is split along those labels, so every person gets their own Whisper stream, and each sentence goes to
   where it was heard (the deck may already have turned since).
5. **Understanding.** Whisper runs each person's part once it holds 1 s of their speech; all streams share one
   Whisper worker on the GPU, next to YOLO and the re-ID network. A first guess shows about 2 s after someone starts
   talking; the final text 1–3 s after they stop.

## Repository layout

| Folder | What |
|---|---|
| [`software/`](software/) | Everything that runs on the Pi and the Jetson, one folder per service, with an overview of how they connect |
| [`firmware/`](firmware/) | The Feather sketch that samples the three mics |
| [`tools/`](tools/) | Laptop scripts: mic and direction-finding tests, simulations, benches, recorders |
| [`cad/`](cad/) | 3D models, STLs and print files of the deck |
| [`docs/`](docs/) | Physics explainer, pipeline diagram, background research, README pictures |
| [`video/`](video/) | The project video and the script that cut it from the recorded takes |
| [`recordings/`](recordings/) | Small sample recordings the tools read |

## Running it

**On the deck:** the Pi and the Jetson start everything from systemd at boot. Plug the Jetson into the laptop over
USB-C and open the camera page at http://192.168.55.1:8080/. Each `software/*/deploy.sh` installs or updates its
service; [`software/README.md`](software/README.md) lists them all.

**Without the hardware:**

```
pip install numpy pillow
python software/comms/page_preview.py --people            # camera page with simulated people: http://127.0.0.1:8090/
python software/servo/follow_speaker.py --selftest
python software/voice/voice_commands.py --selftest
python tools/point_map_simtest.py                           # direction finding on simulated rooms
```

CI runs the self-tests and the room simulation on every push ([`.github/workflows/sim-tests.yml`](.github/workflows/sim-tests.yml)).

**Direction finding from a laptop**, with the Feather on USB: `python3 tools/doa_live.py`. See [`tools/README.md`](tools/README.md).

## Status

| Part | State |
|---|---|
| Mics → direction → sound map on the camera page | Live on the deck |
| Camera stream, YOLO26s, camera page | Live on the deck |
| Turning to the speaker, voice commands, meeting minutes | Live on the deck (as in the video) |
| Whisper transcription, one stream per person | Live on the deck |
| Names and who said what, one Whisper stream per person | On the deck. Identities by appearance (colour + OSNet-AIN re-ID) are tuned in simulation (85–92 % of people named right, 88–90 % of sentences to the right person in seated groups); how much the re-ID network adds on real people is not measured yet |
| Two people talking at once | Partly: each moment of audio goes to the stream of the person it came from; separating overlapping voices (MVDR) is bench only |
| Distance and 3D position of sounds | Test stage, not used live ([`tools/`](tools/)) |
| Continuous spin with a 360° panorama | Simulated and dry-run only ([`software/spin/`](software/spin/)) |

Measurements and findings are in each folder's README.

## Reused code and models

- **YOLO26s** (Ultralytics, pretrained on COCO, AGPL-3.0), exported to ONNX and run with TensorRT FP16 on the Jetson.
  The decoding and CUDA glue in `detector.py` are ours.
- **Whisper large-v3-turbo** (OpenAI, MIT) run with **whisper.cpp** (MIT) on the Jetson's GPU, with the **Silero VAD**
  model that whisper.cpp ships.
- **OSNet-AIN x1.0** person re-identification (torchreid model zoo, trained on MSMT17, MIT), exported to ONNX by
  `tools/export_reid.py` and run with TensorRT FP16. The embedders and matching in `software/tracking/` are ours.
- **NVIDIA JetPack:** TensorRT, CUDA, GStreamer, PyGObject. **Pi:** Raspberry Pi OS with `rpicam-vid` (libcamera).
- **Feather:** the arduino-pico core and the Pico SDK (ADC, DMA, clocks).
- **Python:** numpy, pyserial, matplotlib, OpenCV, Pillow.
- **Font:** Comic Neue (SIL Open Font License) for the speech bubbles.
- **CAD:** OpenSCAD, CadQuery, PrusaSlicer.
- **Servo:** the STS3215 driver is ours; Feetech's SCServo SDK is used only in `tools/servo_check.py`.
- **Algorithms from the literature, implemented by us:** GCC-PHAT / SRP-PHAT (Knapp & Carter; DiBiase), MVDR
  beamforming, rotating-array averaging (Gala et al., arXiv 1804.05111). Sources in
  [`docs/research-rotating-mic-array.md`](docs/research-rotating-mic-array.md).
- **Claude Code** helped write code and docs (see the commit trailers).

## Real vs. faked

- **Live and offline:** mic capture, direction finding, the servo turning to the speaker, camera, YOLO, people
  identities, Whisper, speech bubbles, voice commands and the minutes. All of it runs on the Feather, the Pi and the
  Jetson; the laptop only shows the page.
- **Pretrained, not trained by us:** YOLO26s, OSNet-AIN x1.0, Whisper large-v3-turbo, Silero VAD. No face model is
  used.
- **Prepared beforehand:** model weights downloaded while online, TensorRT engines built in advance, the mics' gain
  calibration.
- **Added in the video edit:** the title, the chapter tags, the minutes card (its text is the file the deck wrote,
  shortened) and the end card. Everything else in the video is the page as the deck showed it.
- **Limits:** speakers are told apart by where they are and how they look, not by their voice or face; two people
  talking at the same time are only partly separated; the mics are 12-bit and sound thin.
