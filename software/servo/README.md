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
- **Speed:** the limit is **300 °/s** by default (`max_speed_deg_s`). Faster at the current 6.5 V supply tripped the servo's overcurrent protection.
- **One owner:** only one process can use the servo port at a time. Put the tracker and the commands in the same process: `track()` shares the bus with commands.

## API

| Call | What it does |
|---|---|
| `STS3215.open(port=None, servo_id=1, max_speed_deg_s=300)` | open and ping. `port=None` tries `/dev/ttyTHS1` (Jetson), then USB adapters |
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
scp software/servo/sts3215.py software/servo/README.md jetson:kit2026/servo/
scp software/servo/tools/*.py jetson:kit2026/servo/tools/
```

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
- \***−360 °/s at 6.5 V:** the servo only reached about −320 °/s, missed 2–4% of requests, and once tripped overcurrent protection (status 0x08). That needed a power cycle of the servo supply, which is why the default limit is now 300 °/s.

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
