# Spinning deck: 360° sound map over a camera panorama

**This is the project's original plan** ([`docs/research-rotating-mic-array.md`](../../docs/research-rotating-mic-array.md), [`docs/pipeline.html`](../../docs/pipeline.html)), as one program, `spin_panorama.py`:
- The STS3215 turns the upper deck all the time, one way, for as long as it runs (45 °/s). It stands still for 2 s first, for the timing check below.
- **The three mics track:** each moment's sound map is turned by the deck's angle when that sound was heard and added up in the **room's** frame. Sources that stay put add up at one bearing. Things tied to the deck smear around the circle: the array's ghost directions and the servo noise.
- **The camera takes the whole room:** each frame's central strip is placed into a **360° panorama** at the deck's angle when the frame was taken.
- **Page:** <http://192.168.55.1:8082/> shows the panorama, the sound over it, a heat strip, the sources with their bearings, the camera's current view and Spin / Stop.

**Status (2026-12-05): copied to the Jetson (`~/kit2026/spin`, no service).**
- **On the Jetson:** the self-test passes. A `--dry-run --speed 0` against the running services got the mics (784 maps in 30 s, a talker in front of the camera at −1.4°) and the camera (13 fps), and put the still view into the panorama.
- **Not run on the real servo yet.**

## Start here

```
python3 software/spin/spin_panorama.py --selftest   # offline checks (~45 s), no hardware
python3 software/spin/spin_panorama.py --sim        # laptop: everything simulated, http://127.0.0.1:8082/
```

On the Jetson, once copied (`bash software/spin/deploy.sh`, which installs no service):

```
ssh jetson
cd ~/kit2026/spin
python3 spin_panorama.py --dry-run      # real mics and camera, simulated servo: nothing moves
python3 spin_panorama.py --invert       # spins the deck; Ctrl-C stops the servo (ssh -t!)
python3 spin_panorama.py --invert --save   # also saves recordings/spin_<time>.jpg + .json on exit
```

- **Run it with `ssh -t`:** `ssh -t jetson 'cd ~/kit2026/spin && python3 spin_panorama.py --invert'`. Without `-t`, Ctrl-C only ends ssh, and the program keeps the deck spinning on the Jetson. If the connection drops, the program stops the servo (SIGHUP).
- **The follower:** only one program may use the servo port.
  - If `follow_speaker.py` holds the servo (its service running and the camera page's **Follow speaker** switch on), the program refuses to start.
  - If the switch is on but no follower runs, the program turns the switch off itself.
  - If the switch goes on while the deck spins, the program stops the servo and exits.
- **`--invert`:** this rig's servo turns the deck the other way, as for `follow_speaker.py` (confirmed 2026-12-05).
- **Stopping:** Ctrl-C, SIGTERM or the page's Stop stop the servo.

## What it reuses

Nothing here re-implements what the repo already has:

| From | What |
|---|---|
| `software/servo/sts3215.py` | spinning (`spin`, `stop`) and the timestamped angle (`track().angle_at(t)`, ~0.1 ms) |
| `software/servo/follow_speaker.py` | `SimServo` (for `--sim`, `--dry-run`, the self-test); `angle_sender`, which sends the deck's turn to the camera overlay (udp :5902), so the camera page's heatmap stays put while the deck spins |
| `tools/doa_live.py` | `Detector` + `SoundMapSender`: the per-frequency-bin direct-sound weighting and pair correlations the camera overlay gets, run here on the raw stream from `kit2026-doa`'s audio tap (`--tap 5702`) |
| `software/comms/jetson/sound_overlay.py` | the SRP over a 3D ring (each bearing keeps its best elevation), `ring_peaks`, and `CameraModel`, the lens model that maps panorama directions to picture pixels |
| `tools/sim_room.py` | the simulated source signals (speech-like, babble, music, clicks) |

**The running services need no change:**
- **Audio:** the mics come from `kit2026-doa`'s tap (tcp :5702).
- **Video:** the camera comes from the receiver's MJPEG view (`:8080/stream.mjpg`).
- **Alternative audio input:** `--audio udp:5903` takes `doa_live --map-to` messages instead, and `--relay 127.0.0.1:5900` passes them on to the camera overlay. That needs a change to the doa service's `--map-to`, so it's not the default.

## How it works

**Frames:**
- The room's frame is the deck's frame when the program started.
- The page gives bearings **clockwise from where the camera looked at the start** ("0 (start view)").
- Internally bearings are counterclockwise from the deck's +x axis, as everywhere in this repo. The camera looks along 270°.

**Room sound map (every ~40 ms map message):**
1. The deck-frame ring: SRP-PHAT from the pair correlations, as in the overlay.
2. A 4° spot at its peak, as strong as the peak stands above the ring's median, cubed, times the message's share of direct sound. This is the overlay's rule.
3. The spot goes to **deck bearing + the deck's turn at the moment that audio was heard**. That moment is the middle of the message's audio (29 ms before its last sample; for an onset, 19 ms after it).
4. The map fades with a half-life of `--memory` s (8 s, about one turn).
5. Peaks at least 0.35 of the strongest are sources (`ring_peaks`, as on the camera page).

**Timing of the audio:**
- The tap sends samples without timestamps.
- Sample *n* is taken as heard at *off + n / rate*. *off* is the earliest arrival over the last 20 s, as `doa_live`'s `NetStream` does.
- What's left is the Pi → Jetson minimum delay of a few ms: 0.1–0.2° at 45 °/s.

**Panorama:**
- Every frame writes the columns within `--strip` (10°) of the picture's centre. Each panorama pixel's direction is cast through the lens model into the picture at the frame's deck angle and sampled there.
- The strip widens by itself if frames come too slowly for the speed.
- The panorama is cylindrical: 4 px per degree, 47° above to 31° below the horizon, which is the camera's view.
- Columns fade on the page with their age, like a radar sweep.

**Timing check, spinning against still:**
- A frame taken while the deck stands still lands in the right place whatever its latency.
- While spinning, a frame stamped *e* s off lands *speed × e* off: 5.4° for 120 ms at 45 °/s.
- So the deck stands still for `--still-start` s (2) before it spins, and again whenever Stop is pressed. It starts spinning only once that still picture is in, or after 10 s more without one.
- **Video latency:** once spinning, the program measures the shift of the spinning panorama against the still picture (cross-correlation of the columns' brightness edges, over the middle ±30° of the still picture, where the lens model is surest). It then corrects its video latency by itself (`--no-auto-latency` turns this off). The MJPEG frames carry no capture time, so this is how they get one.
- **Audio:** the same check on the sound maps (still vs. spinning) gives the audio's timing error. It needs a sound during the still seconds. The page shows it as "timing check"; it isn't applied. Add it with `--audio-offset` if it stays away from 0.
- **`--reverse D`:** reverses every D deg instead. The two directions are then also compared, which is twice as sensitive (2 × speed × *e*).

## Tested (locally, 2026-12-05)

**Self-test** (`--selftest`: simulated servo, room picture and three mics on one clock):

| Check | Result |
|---|---|
| Speech-like source at +40° and babble at −110° (−6 dB, 2 m); deck still 2 s, then 45 °/s one way, 28 s | both found **0.0° off**, no extra sources; 1168° turned, no reversal |
| Camera 120 ms late, program assuming 0: spinning vs. still | estimates **121.3 ms** |
| Auto-calibration from 0 ms | **121.3 ms** in its first step; the panorama then lines up with the true room picture to **0.02°** |
| Audio stamped right / 40 ms late: spinning vs. still | −3.8 ms / **34.0 ms** (coarser than the video's: 2 s of still sound) |
| `--reverse 360`: clockwise vs. counterclockwise | estimates 120.8 ms |
| 3 kHz tone bursts at +60° (above the ~660 Hz aliasing limit): strongest ghost vs. true peak | **0.35 still, 0.23 spinning**; true peak at +60° both ways |

**Live simulation** (`--sim`, in the browser):
- The deck stands still, then spins one way; the page fills the panorama turn by turn.
- The latency calibration found the simulated camera's 120 ms (started from 100 ms) within the first turn.
- A first version timed the still seconds from the program's start. Building the simulated room took longer than that, so the deck was spinning before the first frame and the latency never calibrated. It now waits for the still picture.
- The wall's painted bearing scale lines up with the page's scale.
- The two sources sit on their figures. Spin and Stop work.

**The real input paths, against stand-ins:**
- **Audio tap and MJPEG reader:** a stand-in tap server (tap format: JSON line + s16) and MJPEG server, deck still. Source found at −30.3° (true −30°), 14.8 fps decoded.
- **UDP input:** a real `doa_live --replay` of a reverberant `tools/sim_room.py` recording (voice at deck bearing 265° = +5°) into `--audio udp:5903`. All 337 messages arrived; source at **+3.8°**.

**Angles to the overlay:** `angle_sender` messages arrive with the session tag and the right sign; they work with both the committed and the newer `follow_speaker.py`.

**Reversals (`--reverse 360` only):** with a servo stand-in shaped like `sts3215`, 20 s at 45 °/s sends `spin +45`, `spin −45`, `spin +45`, `stop`.

**What simulation doesn't cover:**
- **No walls in the spinning-deck simulation**, so it shows the mechanics, not the accuracy in a room.
- Rolling shutter, motion blur and exposure changes.
- The real servo's noise.
- The real MJPEG latency (it's calibrated live).
- Whether the deck wobbles.

## Next steps on the real deck

1. `bash software/spin/deploy.sh`, then `--dry-run`: does the page show the camera's strip and the room's sounds?
2. First spin with `--invert` at 45 °/s:
   - **Panorama:** does it close up straight after a turn? The status line shows the video latency it settles on.
   - **Audio:** with a phone playing bursts at a known spot (on from before the start, so the still seconds hear it), the "timing check" should stay within a few ms. If not, set `--audio-offset`.
3. The pitch's ghost measurement: a 3 kHz tone, still (`--speed 0`) vs. spinning, `--save` both.
4. For exact frame times without calibration: the receiver knows each frame's capture time (`FrameInfo.jetson_ns`). Feeding frames straight from `CameraReceiver.add_frame_callback` would remove the latency guess. That needs a change in `camera_receiver.py`.

## Options

| Option | Default | What |
|---|---|---|
| `--speed` | 45 | deg/s (above 120 the frames blur and the servo gets loud) |
| `--reverse` | 0 | 0 = one way for ever; D = reverse every D deg |
| `--still-start` | 2 | s standing still before spinning: the timing check's reference |
| `--invert` | off | this rig: on |
| `--audio` | `tap:127.0.0.1:5702` | or `udp:PORT` (+ `--relay`) |
| `--video` | `http://127.0.0.1:8080/stream.mjpg` | or `none` |
| `--video-latency` | 0.10 | s, starting value (calibrated unless `--no-auto-latency`) |
| `--audio-offset` | 0 | s added to the audio's time stamps |
| `--memory` | 8 | room map half-life, s |
| `--spot` | 4 | spot width, deg (0 = whole lobes) |
| `--ppd`, `--strip` | 4, 10 | panorama px per deg; strip per frame, deg |
| `--flipped` | off | the picture arrives upside down |
| `--http-port` | 8082 | the page |
| `--angle-to` | `127.0.0.1:5902` | the deck's turn to the camera overlay (`''` = off) |
| `--save [PREFIX]` | | on exit: panorama `.jpg` + state and room map `.json` |

The page's data: `/state.json` (heat per degree, sources, camera bearing, ages, timing), `/panorama.jpg`, and `POST /spin {"enabled": bool, "speed": deg/s}`.
