# Servo: `sts3215.py`

**This is the team's code for the STS3215 that spins the platform.** It sends speed and position commands, reads the angle, and timestamps that angle precisely. Use it instead of writing new servo code or pulling in Feetech's SDK; extend it if something is missing.

It has been tested on the real hardware: an STS3215 (1:147) on a Waveshare Bus Servo Adapter (A), connected to the Jetson's header UART. The measurements are below.

## Start here

```python
import sys; sys.path.insert(0, "software/servo")   # path to this folder
from sts3215 import STS3215

with STS3215.open() as servo:          # finds the Jetson UART or a USB adapter, checks the servo
    servo.spin(60)                     # continuous rotation in deg/s (negative = reverse)
    tracker = servo.track()            # background thread: precisely timestamped angles
    ...
    angle = tracker.angle_at(t_ns)     # unwrapped angle (deg) at any time.monotonic_ns() instant
    servo.goto(90)                     # or: absolute position within one turn
# leaving the block stops the servo
```

**Interactive console**, for trying things by hand:

```
ssh jetson
cd ~/kit2026/servo && python3 sts3215.py
```

Then:
- `scan` and `info` show the servo's state.
- `keys` drives it live with the arrow keys.
- `track` shows the timestamped angle live.
- `help` lists everything else.

**Rules of thumb:**
- **Timestamps:** use `track()` and `angle_at()` for anything that needs to know *when* an angle was true. A plain read (`position()`, `status()`) can be up to ~1 ms old (see below).
- **Clock:** all times are `time.monotonic_ns()` on the machine running the code, the same clock the camera receiver in `software/comms` uses.
- **Speed:** the limit is **600 °/s** by default (`max_speed_deg_s`), just under the C046's rated no-load speed (0.094 s/60° ≈ 638 °/s, 106 rpm at 7.4 V). At the current 6.5 V supply the servo once tripped its overcurrent protection near 360 °/s, so go above that carefully.
- **One owner:** only one process can use the servo port at a time. Put the tracker and the commands in the same process: `track()` shares the bus with commands.

## API

| Call | What it does |
|---|---|
| `STS3215.open(port=None, servo_id=1, max_speed_deg_s=600)` | open and ping. `port=None` tries `/dev/ttyTHS1` (Jetson), then USB adapters |
| `servo.spin(deg_s, acc=50)` | wheel mode, continuous rotation; returns the speed actually set (after clamping) |
| `servo.stop()` | speed 0, torque stays on |
| `servo.goto(deg, speed_deg_s=90)` | position mode, absolute angle within one turn |
| `servo.torque(False)` | limp, can be turned by hand |
| `servo.status()` | position, speed, load, voltage, temperature, current, moving |
| `servo.position()` | one fast read: `(0..4095, time of the request)` |
| `servo.track()` | starts the `PositionTracker` (once) and returns it |
| `tracker.angle_at(t_ns)` | unwrapped angle at a time, interpolated between servo updates |
| `tracker.wait()` / `tracker.latest()` | newest `Sample(t_ns, steps, angle_deg, position, locked, uncertainty_us)` |
| `tracker.samples` | the last ~10 s of samples (deque) |
| `servo.bus.status_flags`, `decode_status()` | servo protection flags (overcurrent, overheat, …) |
| `servo.close()` | stops tracker and servo, closes the port (done by `with`) |

Angles from the tracker are **unwrapped**: they keep counting past 360°. Speeds and angles are at the output shaft. The servo counts 4096 steps per turn (0.088° per step), so 60 °/s = 683 steps/s whatever the gear ratio.

## Wiring

### Jetson (the real setup): header UART, adapter jumpers on **A**

The servo bus is **half-duplex**: one data wire carries traffic both ways. The Jetson's UART is full-duplex, with separate TX and RX. The adapter board merges them.

```
Jetson 40-pin header             Waveshare Bus Servo Adapter (A)          STS3215
 pin  8  UART1 TXD  ───────────►  TX   ┐ "UART" header                ┌──► D/V/G servo port
 pin 10  UART1 RXD  ◄───────────  RX   │ (labelled from the           │
 pin  6  GND        ────────────  GND  ┘  controller's side!)         │
                                  DC+/DC- screw terminal or DC jack ──┘ servo supply
```

1. **Straight through, not crossed.** This board labels its UART pins from the controller's point of view: Jetson TX (pin 8) goes to **TX**, and Jetson RX (pin 10) to **RX**. With them crossed, the Jetson gets no reply at all.
2. **Jumpers on A ("UART – SERVO"),** both yellow caps toward the **A** mark.
3. **Pin positions:** pins 6, 8 and 10 are in the even row of the big 2×20 header, next to the two 5 V pins (2 and 4). ⚠ Don't touch the 5 V pins. The header's logic is 3.3 V; this board works with it directly.
4. **Servo power:** from its own supply into the board's DC input, never from the Jetson.
   - The board passes the input voltage straight to the servo. Match the **servo's** label, not the "9–12.6 V" printed next to the jack. Ours runs at 6.5 V.
5. **Short wires:** keep the UART wires short (≲ 30 cm) at 1 Mbaud.

**UART self-test,** with nothing connected: bridge pins 8 and 10 with a jumper wire, then run `python3 sts3215.py --loopback`.

**Access:** `tim` is in the `dialout` group (port access) and may use real-time priority (`/etc/security/limits.d/99-kit2026-rtprio.conf`, `rtprio 90`). Both apply to new logins.

### Laptop (Mac/Linux): adapter USB-C, jumpers on **B**

Plug the adapter's USB-C into the laptop, put the jumpers on **B ("USB – SERVO")**, and `pip install pyserial`. `STS3215.open()` and the console find `/dev/cu.usbmodem*`, `/dev/ttyACM*` and similar ports by themselves. The tracker works there too, but its timing numbers were only measured on the Jetson. Windows isn't supported. `tools/servo_check.py` in the repo is a separate quick USB check that uses Feetech's SDK.

### Updating the copy on the Jetson

```
scp software/servo/sts3215.py software/servo/follow_speaker.py software/servo/README.md jetson:kit2026/servo/
scp software/servo/tools/*.py jetson:kit2026/servo/tools/
```

## Following the speaker: `follow_speaker.py`

Turns the deck so the camera faces whoever is talking. With several people taking turns, it aims at the **centre** of the group (the middle of the smallest arc that holds them all).

**From the camera page:** the card **Camera turn** at <http://192.168.55.1:8080/> has a **Turn to the speaker** switch.
- **Behind it:** the service `kit2026-follow-speaker` runs `follow_speaker.py --web --mode loudest` on the Jetson. It takes the servo only while the switch is on. Switched off, it stops the servo and frees the port for `sts3215.py` and the other tools.
- **Safe after a restart:** the switch is off whenever the camera receiver restarts, so the deck never starts turning by itself.
- **On the page:** the **Follow speaker** switch and the bench's servo state say what it does ("Facing the middle of 2 speakers", "Turning to the speaker (+25°)", servo errors), and the **servo** lamp in the header turns green while it follows. In the scope, a triangle shows where the camera is heading.
- **Install or update:** `bash software/servo/deploy.sh`. It copies this folder to `~/kit2026/servo` and installs the service. The switch itself comes with the camera receiver: `bash software/comms/deploy.sh jetson`.
- **Direction:** on this rig the motor turns the other way, so the service runs with `--invert` (confirmed 2026-12-05).
- **Log:** `ssh jetson journalctl -u kit2026-follow-speaker -f`.

**Turn by an angle** (voice command "Keksimperium, turn 30", `software/voice/`): `POST /follow {"turn": 30}` on the camera receiver. The follower takes the servo even while the switch is off, turns the deck by that much (+ = right, clockwise seen from above; the short way round, so at most 180°), and lets the servo go once there, or after 15 s. `{"turn": null}` cancels. While the switch is on, following takes over again after the turn, so the voice commands switch it off first. Status shows `turning_by_request`. Covered by the self-test (both servo directions).

**By hand** (stop the service first, `sudo systemctl stop kit2026-follow-speaker`, or leave its switch off):

```
ssh jetson
cd ~/kit2026/servo
python3 follow_speaker.py --check       # first time: turns the camera 30° LEFT and back
python3 follow_speaker.py               # follow the speakers; Ctrl-C stops the servo
python3 follow_speaker.py --dry-run     # same decisions with a simulated servo: nothing moves
python3 follow_speaker.py --selftest    # offline test of the logic
python3 follow_speaker.py --web         # what the service runs: follows while the page's switch is on
```
Run by hand without `--web`, it follows whatever the switch says and still shows its state on the page.

**Needs:** the camera receiver (`/sound`, the 360° sound ring) and `kit2026-doa` + the transcriber (`/speech`) running on the Jetson. Like every servo program, it must be the only one using the servo.

**Direction:** it assumes a growing servo angle turns the deck counterclockwise seen from above. Run `--check` once. If the camera turns **right** first, add `--invert` to every run. **On this rig it does: use `--invert`** (confirmed 2026-12-05).

**How it decides:**
- **Room frame:** the overlay's ring is in the deck's frame. The script turns each ring into the room's frame with the servo tracker's angle, so the speakers stay put while the deck turns.
- **For now the service turns to the loudest direction** (`--mode loudest`): the loudest direction on the camera receiver's follow ring (`follow_ring` in `/sound`: like the scope's curve, but smoothed over 0.3 s instead of the heatmap's 0.6 s, and unaffected by the page's heatmap settings).
  - **Why:** in the hall, the speaker map of `--mode speech` put the speakers in places that made no sense.
  - **Which direction:** the centre of the ring's highest lobe (±15°, `--lobe`), not its single highest point. The ring is a sum of 4° spots, one per 40 ms, and its highest point hops from one cluster to the next as someone walks; the lobe's centre moves along with them.
  - **Smoothing:** the median of the last 5 directions, smoothed over 0.25 s (`--aim-tau`). A burst of echo or a stray ring doesn't move the aim.
  - **Who counts:** a new direction must be at least `--gate` (0.5) loud and 1.5× the background (`--gate-rel`; the background is the 20th percentile of the last 10 s, `--floor-pct`). While someone is being followed, another direction must also be 0.6× as loud as them (`--switch-rel`), and more than 25° away (`--jump`) it must stay the loudest for 0.3 s (`--jump-confirm`). Otherwise, while they pause, the room's chatter would take the camera. Whoever is being followed only needs to stay 0.25× as loud as they were lately (`--near-rel`): someone who keeps talking *is* the background level.
  - **Holding:** the direction is kept for 2 s after the last loud ring (`--hold`).
  - **Frames:** the overlay says which deck angle its ring is aligned to (`deck` in `/sound`), so rings count while the deck turns too.
- **Speech only** (`--mode speech`, the script's default): the rings count only while Whisper turns the sound into words, from each partial or final's `t_start_ns` to its `t_end_ns`. Claps, knocks and fans don't move the camera.
  - It reacts about 1–2 s after someone starts talking, since Whisper's first partial comes after 1 s of speech.
  - `--mode sound` reacts to any sound louder than `--gate` straight away.
- **Memory:** the evidence fades with a half-life of 8 s (`--memory`), so people taking turns all stay on the map.
- **Who counts:** a speaker needs at least 40 % of the strongest one's evidence (`--rel`). Speakers closer than 25° (`--min-sep`) count as one.
- **Aiming:**
  - **One speaker:** the camera aims at them. If the camera sees that person talking (the page's speaking-person box), it aims at the box's centre instead (`--no-visual` turns this off).
  - **Several speakers:** it aims at their centre. With `--max-spread 90`, a group wider than 90° falls back to the strongest speaker, so that at least one person stays in the picture (the view is about 97° wide).
- **Moving:** wheel mode with a speed controller, always the short way round.
  - **When:** it starts when the target is more than 5° off (`--deadband`). It stops within 1.5° (`--arrive`), unless the talker is still moving.
  - **How fast:** 3 °/s per degree off (`--kp`), up to 120 °/s (`--max-speed`). Near the target, it is never faster than the servo can brake at `--acc`.
  - **Moving talkers:** in `--mode loudest`, while the aim moves steadily (a line fits its last 0.8 s, `--vel-window`, and it still moves in the last 0.35 s), that speed is added, so the deck keeps up smoothly instead of stopping and starting.
  - **Sound during a turn:** the overlay turns its rings with the deck and says by how much, so the follower keeps listening while it turns. With an older camera receiver that doesn't say, new sound is ignored while the deck turns and for 0.8 s after (`--settle`), as before.
- **Heatmap:** while it holds the servo, it sends the deck's turn to the camera page's sound overlay (udp :5902, `--angle-to`, never with `--dry-run`), which turns the heatmap with the deck (see `software/comms/README.md`).
- **Stopping:** it stops the servo on Ctrl-C and on SIGTERM (`systemctl stop`, a deploy), and every time it takes the servo. A follower killed mid-turn once left the deck spinning.

**Tested (2026-12-05):** the self-test passes, including a simulated closed loop in both servo directions. A `--dry-run` from the laptop on the live Jetson streams, in the busy hackathon hall, found speakers from the room's conversation and switched between one speaker and the centre of 2–3. It also picked up people behind the deck there; in a crowd, raise `--rel` or set `--max-spread`. It now runs on the real servo from the page, in `--mode loudest`. In the hall the loudest direction changes every 2–5 s.
- **Direction:** reversed on this rig, so the service runs with `--invert` (confirmed 2026-12-05).

**Simulated (2026-12-05, `tools/follow_sim.py`, not yet on the deck):** the real overlay ring code and its 12-per-second `/sound` snapshots, the follower and a simulated servo; the talker pauses and has reflections and room chatter. Six runs per case:

| Case | Before | Now |
|---|---|---|
| Talker steps 7° | 4 of 6 runs never turn (10° deadband) | within 5° after 0.5–1.5 s |
| Talker moves 6° four times | 19 of 24 moves never followed | all followed, 0.3–2.4 s |
| 40° step | 1.2–2.6 s, once never | 1.3–2.4 s |
| 120° step | 2.0–4.2 s | 2.0–3.2 s |
| Talker walks 40° and back at 8 °/s | 17.7° off on average, at most 40° | 7.2° on average, at most 15° |
| Steady talker 15 s, then 12° step | up to 4.2 s, once never (they had become the "background") | 0.7–2.0 s |
| Talker 4° off | stays | stays |
| Error left when it stops, average | 1.5–14° | 0.6–2.0° |

Times are from the talker's move until the camera is within 5°; they include the talker's own pauses. Overshoot is at most about 4°. With twice the reflections and louder chatter, one run in six jumped once to a reflection for a moment.

## Console commands

| Command | What it does |
|---|---|
| `scan` | ping ids 0–20 and switch to the first one found |
| `info` | position, speed, load, voltage, temperature, current, mode, protection status |
| `spin 60` | continuous rotation at 60 °/s; `spin -60` the other way; `spin 60 20` with acceleration 20 |
| `stop` | speed 0 (torque stays on) |
| `goto 90 120` | position mode: go to 90° at 120 °/s |
| `keys` | **live driving**: ←/→ change the speed by a step (default 15 °/s), ↑/↓ double or halve the step, space stops, `r` reverses, `q` leaves |
| `track` | live clock-locked angle with its timestamp, updates per second and the servo's clock |
| `watch 20` | live status at 20 Hz until Enter |
| `rate` | how many position reads per second the bus manages |
| `torque off` | release the servo so it can be turned by hand |
| `maxspeed 360` | change the safety limit |
| `setid 2` | permanently change the servo's id |
| `raw read 56 2` / `raw write 40 1` | direct register access |

Quitting (`quit` or Ctrl-D) stops the servo.

## Timestamping the angle: what was measured

For the acoustic map, what matters isn't how fast we read the angle but **how exactly we know *when* each reading was true**. Measured on the Jetson + Waveshare board + STS3215 at 1 Mbaud, 6.5 V (2026-12-05):

| What | Result |
|---|---|
| Round trip of one position read | 260 µs minimum, 280 µs median. About 160 µs of that is wire time; the servo adds no reply delay (register 7 = 0). |
| Slow reads | About 1% take 0.7–3.5 ms because Linux delivers the reply late. Real-time priority cuts the worst case from 3.5 to 1.6 ms. Pinning a CPU core or disabling idle states made no difference. |
| **Where the delay sits** | **On the reply side.** On slow reads, the request-time stamp stayed correct (~0–120 µs) while midpoint and reply-time stamps were 200–600 µs off. **Timestamp at the request, never at the midpoint.** |
| **The real limit** | **The servo refreshes its position register only every ~996 µs,** on its own ~1 kHz clock that drifts by ~0.1%. A plain read is 0–1 ms stale: **~290 µs timing jitter** however fast we poll. |
| Missed replies | At 360 °/s the servo sometimes ignores a request sent right after its last reply. A 200 µs pause between requests brings that from ~1% to ~0.1%. |

**How the tracker does better:**
- It polls with a 200 µs pause between requests, about 1,800 reads per second, so it catches each of the ~1000 updates per second.
- It notices when the value changes: the update happened between the previous request and this one.
- It locks onto the servo's update clock with a straight-line fit over the last 100 ms of changes.
- It stamps every update with its instant on that clock, and assigns each reading to the newest update at or before its request.

| Timing error, 1 sd, constant-speed spin | 180 °/s | +360 °/s | −360 °/s |
|---|---|---|---|
| Plain read, stamped with request time | ~300 µs | ~290 µs | ~190 µs |
| Change-window midpoint | 117 µs | 96 µs | 75 µs |
| **Clock-locked tracker** (live, real-time) | **~90–125 µs** | **~80–110 µs** | ~120–150 µs\* |

- **The figures are upper bounds:** they also contain the servo's real speed ripple and the 0.088° step size. Offline, the same lock scored 37–86 µs. At 45–90 °/s the error is below what the step size lets us measure.
- **Effect on the angle:** at 60 °/s, 100 µs is 0.006°, far below one step (0.088°).
- \***−360 °/s at 6.5 V:** the servo only reached about −320 °/s, missed 2–4% of requests, and once tripped overcurrent protection (status 0x08). That needed a power cycle of the servo supply. The default limit was 300 °/s for a while because of this; it is now 600 °/s, just under the rated speed.

**Notes:**
- **Constant offset:** timestamps carry a roughly constant offset of +0.1 ms (request transmit time) plus the servo's unknown internal latency. Reversing direction every turn cancels it, and the once-per-turn marker calibrates it (see the research doc).
- **Python's GIL:** keep the tracker in a process that isn't doing heavy Python work, so the lock that blocks other Python threads doesn't delay its requests.
- **systemd:** a service running the tracker needs `LimitRTPRIO=90` for real-time priority.

## Testing and measuring (`tools/`)

| Tool | Use |
|---|---|
| `tools/sim_servo.py` | simulated servo on a pseudo-terminal: run `python3 tools/sim_servo.py` (add `--echo` for an echoing adapter), then `python3 sts3215.py --port /dev/pts/N` |
| `tools/timing_bench.py` | round-trip timing with the servo still |
| `tools/spin_timing_test.py` | compares timestamp choices while spinning |
| `tools/clock_lock_test.py` | finds the servo's update clock and tests the lock |
| `tools/follow_sim.py` | closed-loop simulation of `follow_speaker.py` on the real sound overlay (no servo, no network): `python software/servo/tools/follow_sim.py`, follower options as `--kp=3`, another version with `--follower old.py` |

Run the timing tools with `sudo` for real-time priority; the spin tests turn the servo continuously.

## Protocol notes

- **Packets** are Feetech SCS/STS, Dynamixel-1.0 style:
  - request `FF FF id len instr params… checksum`;
  - reply `FF FF id len status data… checksum`;
  - checksum = `~(id+len+instr+params) & 0xFF`.
- **Registers** are little-endian. Signed values use bit 15 (speed, position) or bit 10 (load) as the sign.
- **Status byte:** in every reply it carries protection flags (voltage, angle sensor, overheat, overcurrent, overload). They are recorded in `bus.status_flags`, not raised.
- **Factory defaults:** id 1, 1 Mbaud, position mode. `spin` switches to wheel mode and `goto` back; the mode isn't saved over a power cycle.
- **Adapter echo:** detected on the first reply and skipped; this board doesn't echo.

**Full turns** (voice "turn 360", "turn all around"): a turn request of 355° or more is driven in pieces of at most 120° (each from the last piece's target, so nothing adds up), because a target bearing can't tell 0° from 360°. It is one continuous motion: 45° before a piece's target (`FULL_TURN_LEAD`) the next piece's target takes over, so the deck runs through at `--max-speed` and only slows down at the very end. `turning_by_request` stays on until the last piece is done; `{"turn": null}` cancels the rest.
