#!/usr/bin/env python3
"""KIT2026 servo module: the one place that reads and writes the STS3215.

Use this module for everything servo-related (spinning the platform, reading its angle,
timestamping that angle). It is tested on the real servo; details in README.md next to it.

    from sts3215 import STS3215
    with STS3215.open() as servo:          # Jetson header UART, or a USB adapter on a laptop
        servo.spin(60)                     # deg/s, continuous rotation
        tracker = servo.track()            # precise, timestamped angle (~0.1 ms)
        angle = tracker.angle_at(t_ns)     # angle at any time.monotonic_ns() instant
    # leaving the block stops the servo

    python3 sts3215.py                    # interactive console (`help`, `keys`, `track`, ...)
    python3 sts3215.py --loopback         # Jetson UART self-test: bridge header pins 8 and 10

Ports: on the Jetson `/dev/ttyTHS1` (header pins 8/10, adapter jumpers on A) with the
standard library only. On a Mac/Linux laptop the Waveshare adapter's USB port (jumpers on B)
needs `pip install pyserial`. Windows is not supported.

Protocol: Feetech SCS/STS (Dynamixel-1.0 style) packets
    FF FF <id> <len> <instr> <params...> <checksum>,  checksum = ~(id+len+instr+params) & 0xFF
replies FF FF <id> <len> <error> <data...> <checksum>. STS registers are little-endian and
signed values use bit 15 (speed, position) or bit 10 (load) as the sign.
"""

import argparse
import cmd
import os
import select
import shlex
import sys
import threading
import time
from collections import deque
from typing import List, NamedTuple, Optional

try:
    import termios
    import tty
except ImportError:  # Windows: the module still imports (e.g. for the constants), ports don't
    termios = tty = None

# --- protocol constants ----------------------------------------------------------------
PING, READ, WRITE, REG_WRITE, ACTION, SYNC_WRITE = 0x01, 0x02, 0x03, 0x04, 0x05, 0x83
BROADCAST = 0xFE
# status byte bits in every reply (Feetech): protection states, not transport errors
STATUS_BITS = {0x01: "voltage", 0x02: "angle sensor", 0x04: "overheat", 0x08: "overcurrent",
               0x20: "overload"}


def decode_status(flags: int) -> str:
    return ", ".join(n for b, n in STATUS_BITS.items() if flags & b) or "ok"

# STS (SMS_STS) memory table, from Feetech's SCServo SDK
REG_ID = 5
REG_BAUD = 6
REG_MIN_ANGLE = 9
REG_MAX_ANGLE = 11
REG_MODE = 33            # 0 position, 1 wheel (constant speed), 2 PWM, 3 step
REG_TORQUE = 40
REG_ACC = 41             # 1 unit = 100 steps/s^2
REG_GOAL_POS = 42
REG_GOAL_TIME = 44
REG_GOAL_SPEED = 46      # steps/s, bit 15 = direction
REG_TORQUE_LIMIT = 48
REG_LOCK = 55            # 0 = EEPROM writable, 1 = locked
REG_PRESENT_POS = 56     # 0..4095 per turn
REG_PRESENT_SPEED = 58   # steps/s, bit 15 = direction
REG_PRESENT_LOAD = 60    # 0..1000 (0.1 %), bit 10 = direction
REG_VOLTAGE = 62         # 0.1 V
REG_TEMP = 63            # deg C
REG_MOVING = 66
REG_CURRENT = 69         # 6.5 mA per unit

STEPS_PER_REV = 4096
DEG_PER_STEP = 360.0 / STEPS_PER_REV


class ServoError(Exception):
    pass


def _checksum(body: bytes) -> int:
    return (~sum(body)) & 0xFF


def make_packet(servo_id: int, instr: int, params: bytes = b"") -> bytes:
    body = bytes([servo_id, len(params) + 2, instr]) + params
    return b"\xff\xff" + body + bytes([_checksum(body)])


def to_sm(value: int, sign_bit: int = 15) -> int:
    """int -> sign-magnitude register value."""
    return (-value) | (1 << sign_bit) if value < 0 else value


def from_sm(value: int, sign_bit: int = 15) -> int:
    return -(value & ((1 << sign_bit) - 1)) if value & (1 << sign_bit) else value


def deg_s_to_steps(deg_s: float) -> int:
    return int(round(deg_s * STEPS_PER_REV / 360.0))


class Status(NamedTuple):
    position: int        # 0..4095
    angle_deg: float     # position in degrees, 0..360
    speed_deg_s: float
    load_pct: float
    voltage_v: float
    temp_c: int
    moving: bool
    current_ma: float
    t_request: float     # time.monotonic() when the request was sent (see README: the right anchor)
    rtt_ms: float


# --- serial port --------------------------------------------------------------------------
JETSON_UART = "/dev/ttyTHS1"
USB_PATTERNS = ("/dev/cu.usbmodem*", "/dev/cu.wchusbserial*", "/dev/cu.usbserial*",
                "/dev/ttyACM*", "/dev/ttyUSB*")


def find_port() -> str:
    """The Jetson's header UART if present, else the first USB serial adapter."""
    import glob
    if os.path.exists(JETSON_UART):
        return JETSON_UART
    for pattern in USB_PATTERNS:
        found = sorted(glob.glob(pattern))
        if found:
            return found[0]
    raise ServoError("no servo port found (Jetson: %s; laptop: Waveshare adapter on USB with "
                     "jumpers on B)" % JETSON_UART)


class Port:
    """Raw serial port as a non-blocking file descriptor.

    Linux: configured directly with termios (standard library, measured on the Jetson).
    Elsewhere (macOS): pyserial sets the 1 Mbaud rate, then the same fd is used."""

    def __init__(self, path: str, baud: int = 1_000_000):
        self.path = path
        self._serial = None
        if termios is None:
            raise ServoError("serial ports need macOS or Linux (no termios on Windows)")
        if not hasattr(termios, "B%d" % baud):     # macOS has no B1000000 constant
            try:
                import fcntl
                import serial  # pyserial
            except ImportError:
                raise ServoError("on this OS, %d baud needs pyserial: pip install pyserial" % baud)
            self._serial = serial.Serial(path, baud, timeout=0, write_timeout=0.1)
            self.fd = self._serial.fileno()
            fcntl.fcntl(self.fd, fcntl.F_SETFL, fcntl.fcntl(self.fd, fcntl.F_GETFL) | os.O_NONBLOCK)
            termios.tcflush(self.fd, termios.TCIOFLUSH)
            return
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        attrs = termios.tcgetattr(self.fd)
        speed = getattr(termios, "B%d" % baud)
        attrs[0] = 0                                   # iflag: raw
        attrs[1] = 0                                   # oflag
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL  # 8N1, no flow control
        attrs[3] = 0                                   # lflag: no echo, non-canonical
        attrs[4] = attrs[5] = speed
        attrs[6][termios.VMIN] = 0
        attrs[6][termios.VTIME] = 0
        termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
        termios.tcflush(self.fd, termios.TCIOFLUSH)

    def write(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            select.select([], [self.fd], [], 0.1)
            n = os.write(self.fd, view)
            view = view[n:]

    def read(self, n: int, timeout: float) -> bytes:
        out = bytearray()
        deadline = time.monotonic() + timeout
        while len(out) < n:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            r, _, _ = select.select([self.fd], [], [], left)
            if r:
                try:
                    out += os.read(self.fd, n - len(out))
                except BlockingIOError:
                    pass        # ready but nothing to read yet (Tegra ttyTHS): wait again
        return bytes(out)

    def read_some(self, timeout: float) -> bytes:
        """Whatever arrives within `timeout` (returns as soon as anything is there)."""
        r, _, _ = select.select([self.fd], [], [], max(0.0, timeout))
        if not r:
            return b""
        try:
            return os.read(self.fd, 256)
        except BlockingIOError:
            # select() said readable but there is nothing yet: the Jetson's ttyTHS driver
            # does this now and then. The caller waits again until its deadline.
            return b""

    def flush_input(self) -> None:
        termios.tcflush(self.fd, termios.TCIFLUSH)

    def close(self) -> None:
        if self._serial is not None:
            self._serial.close()
        else:
            os.close(self.fd)


# --- servo bus ---------------------------------------------------------------------------
class Bus:
    """One half-duplex Feetech bus. Copes with adapters that echo our own packets back."""

    def __init__(self, port: Port, timeout: float = 0.02):
        self.port = port
        self.timeout = timeout
        self.echo: Optional[bool] = None   # learned on the first reply
        self.errors = 0
        self.lock = threading.RLock()      # one transaction at a time (tracker + commands)
        self.status_flags = 0              # protection flags from the newest reply
        # Commands waiting for the bus. The tracker polls ~1800 times a second at real-time
        # priority and takes the lock again ~200 us after releasing it; a Python lock isn't
        # fair, so a command thread that needs longer than that to be scheduled could wait
        # hundreds of ms (measured: up to 337 ms on the loaded Jetson; the deck then ran on
        # with its old speed). The tracker lets waiting commands go first.
        self.waiting = 0
        self._waiting_lock = threading.Lock()

    def _transact(self, servo_id: int, instr: int, params: bytes = b"",
                  reply: bool = True):
        with self._waiting_lock:
            self.waiting += 1
        try:
            with self.lock:
                return self._transact_locked(servo_id, instr, params, reply)
        finally:
            with self._waiting_lock:
                self.waiting -= 1

    def _transact_locked(self, servo_id: int, instr: int, params: bytes, reply: bool):
        pkt = make_packet(servo_id, instr, params)
        self.port.flush_input()
        t0 = time.monotonic()
        self.port.write(pkt)
        if not reply or servo_id == BROADCAST:
            return None, t0, t0
        # Read our echo (if any) plus the 6-byte reply header, then the rest.
        data = self._read_reply(pkt, servo_id)
        t1 = time.monotonic()
        return data, t0, t1

    def _read_reply(self, pkt: bytes, servo_id: int):
        buf = bytearray()
        echo_pending = self.echo is not False
        deadline = time.monotonic() + self.timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            chunk = self.port.read_some(left)
            if not chunk:
                continue
            buf += chunk
            if echo_pending:
                if len(buf) < len(pkt) and pkt.startswith(bytes(buf)):
                    continue                    # could be the start of our own echo
                if buf.startswith(pkt):         # adapter echoed our packet: drop it
                    del buf[:len(pkt)]
                    self.echo = True
                echo_pending = False
            parsed = self._parse(buf, servo_id)
            if parsed is not None:
                if self.echo is None:
                    self.echo = False
                return parsed
        self.errors += 1
        raise ServoError("no reply from servo %d%s" % (
            servo_id, " (got %s)" % bytes(buf).hex(" ") if buf else ""))

    def _parse(self, buf: bytearray, servo_id: int):
        i = buf.find(b"\xff\xff")
        while i >= 0:
            if len(buf) < i + 4:
                return None
            rid, length = buf[i + 2], buf[i + 3]
            if len(buf) < i + 4 + length:
                return None
            body = bytes(buf[i + 2:i + 4 + length - 1])
            if rid == servo_id and buf[i + 3 + length] == _checksum(body):
                self.status_flags = buf[i + 4]   # protection flags: reported, not fatal
                return bytes(buf[i + 5:i + 3 + length])
            i = buf.find(b"\xff\xff", i + 1)
        return None

    # basic operations
    def ping(self, servo_id: int) -> bool:
        try:
            self._transact(servo_id, PING)
            return True
        except ServoError:
            return False

    def read(self, servo_id: int, addr: int, length: int):
        data, t0, t1 = self._transact(servo_id, READ, bytes([addr, length]))
        if len(data) != length:
            raise ServoError("short read: %d of %d bytes" % (len(data), length))
        return data, t0, t1

    def write(self, servo_id: int, addr: int, data: bytes, reply: bool = True) -> None:
        self._transact(servo_id, WRITE, bytes([addr]) + data, reply=reply)

    def read_u8(self, servo_id: int, addr: int) -> int:
        return self.read(servo_id, addr, 1)[0][0]

    def read_u16(self, servo_id: int, addr: int) -> int:
        return int.from_bytes(self.read(servo_id, addr, 2)[0], "little")

    def write_u8(self, servo_id: int, addr: int, value: int) -> None:
        self.write(servo_id, addr, bytes([value & 0xFF]))

    def write_u16(self, servo_id: int, addr: int, value: int) -> None:
        self.write(servo_id, addr, (value & 0xFFFF).to_bytes(2, "little"))


# deg/s; just under the STS3215-C046's rated no-load speed of 0.094 s/60 deg
# (~638 deg/s = 106 rpm at 7.4 V). At 6.5 V it tripped overcurrent near 360 deg/s once.
DEFAULT_MAX_SPEED = 600.0


class STS3215:
    """High-level control of one servo. Create it with STS3215.open()."""

    def __init__(self, bus: Bus, servo_id: int = 1, max_speed_deg_s: float = DEFAULT_MAX_SPEED):
        self.bus = bus
        self.id = servo_id
        self.max_speed = max_speed_deg_s
        self.mode: Optional[int] = None
        self._acc: Optional[int] = None    # acceleration register as last written
        self._port: Optional[Port] = None
        self._tracker: Optional["PositionTracker"] = None

    @classmethod
    def open(cls, port: Optional[str] = None, servo_id: int = 1, baud: int = 1_000_000,
             max_speed_deg_s: float = DEFAULT_MAX_SPEED, check: bool = True) -> "STS3215":
        """Open the servo bus and check the servo answers. port=None picks the Jetson UART
        or the first USB adapter. Close with .close() or use `with STS3215.open() as s:`."""
        p = Port(port or find_port(), baud)
        servo = cls(Bus(p), servo_id, max_speed_deg_s)
        servo._port = p
        if check and not servo.bus.ping(servo_id):
            p.close()
            raise ServoError("servo %d does not answer on %s (power on? wiring? jumpers: A for "
                             "the Jetson UART, B for USB)" % (servo_id, p.path))
        return servo

    def track(self, **kwargs) -> "PositionTracker":
        """Start (once) and return the precise angle tracker for this servo."""
        if self._tracker is None:
            self._tracker = PositionTracker(self.bus, self.id, **kwargs).start()
        return self._tracker

    def close(self, stop: bool = True) -> None:
        """Stop the tracker, stop the servo (torque stays on), close the port."""
        if self._tracker is not None:
            self._tracker.stop()
            self._tracker = None
        if stop:
            try:
                self.stop()
            except ServoError:
                pass
        if self._port is not None:
            self._port.close()
            self._port = None

    def __enter__(self) -> "STS3215":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def status(self) -> Status:
        data, t0, t1 = self.bus.read(self.id, REG_PRESENT_POS, REG_CURRENT + 2 - REG_PRESENT_POS)
        g = lambda a, n=2: int.from_bytes(data[a - REG_PRESENT_POS:a - REG_PRESENT_POS + n], "little")
        pos = g(REG_PRESENT_POS) & 0x0FFF
        return Status(
            position=pos,
            angle_deg=pos * DEG_PER_STEP,
            speed_deg_s=from_sm(g(REG_PRESENT_SPEED)) * DEG_PER_STEP,
            load_pct=from_sm(g(REG_PRESENT_LOAD), 10) / 10.0,
            voltage_v=g(REG_VOLTAGE, 1) / 10.0,
            temp_c=g(REG_TEMP, 1),
            moving=bool(g(REG_MOVING, 1)),
            current_ma=from_sm(g(REG_CURRENT), 15) * 6.5,
            t_request=t0,
            rtt_ms=(t1 - t0) * 1000,
        )

    def position(self):
        """(position 0..4095, time.monotonic() of the request). One plain read: up to ~1 ms
        stale because the servo refreshes its register at ~1 kHz. For timestamped angles use
        track() instead."""
        data, t0, t1 = self.bus.read(self.id, REG_PRESENT_POS, 2)
        return int.from_bytes(data, "little") & 0x0FFF, t0

    def torque(self, on: bool) -> None:
        self.bus.write_u8(self.id, REG_TORQUE, 1 if on else 0)

    def set_mode(self, mode: int) -> None:
        if self.mode != mode:
            self.bus.write_u8(self.id, REG_MODE, mode)
            self.mode = mode

    def _clamp(self, deg_s: float) -> float:
        return max(-self.max_speed, min(self.max_speed, deg_s))

    def spin(self, deg_s: float, acc: int = 50) -> float:
        """Continuous rotation (wheel mode). Negative = other direction. Returns the
        speed actually commanded after clamping to max_speed."""
        deg_s = self._clamp(deg_s)
        self.set_mode(1)
        self._set_acc(acc)
        self.bus.write_u16(self.id, REG_GOAL_SPEED, to_sm(deg_s_to_steps(deg_s)))
        return deg_s

    def stop(self, acc: int = 50) -> None:
        self.set_mode(1)
        self._set_acc(acc)
        self.bus.write_u16(self.id, REG_GOAL_SPEED, 0)

    def _set_acc(self, acc: int) -> None:
        """Write the acceleration register only when it changes: a speed controller that
        re-commands 25 times a second then needs one bus write per command, not two."""
        acc = max(0, min(254, int(acc)))
        if acc != self._acc:
            self.bus.write(self.id, REG_ACC, bytes([acc]))
            self._acc = acc

    def goto(self, angle_deg: float, speed_deg_s: float = 90.0, acc: int = 50) -> int:
        """Position mode: move to an absolute angle 0..360 within one turn."""
        target = int(round((angle_deg % 360.0) / DEG_PER_STEP)) % STEPS_PER_REV
        speed = deg_s_to_steps(abs(self._clamp(speed_deg_s)))
        self.set_mode(0)
        params = bytes([max(0, min(254, acc))]) + target.to_bytes(2, "little") \
            + (0).to_bytes(2, "little") + speed.to_bytes(2, "little")
        self.bus.write(self.id, REG_ACC, params)
        self._acc = params[0]
        return target

    def set_id(self, new_id: int) -> None:
        self.bus.write_u8(self.id, REG_LOCK, 0)
        self.bus.write_u8(self.id, REG_ID, new_id)
        self.id = new_id
        self.bus.write_u8(self.id, REG_LOCK, 1)


# --- precise angle timestamps ------------------------------------------------------------
class Sample(NamedTuple):
    t_ns: int            # when the servo sampled this position (Jetson CLOCK_MONOTONIC, ns)
    steps: int           # unwrapped position in steps (continues across turns)
    angle_deg: float     # unwrapped angle in degrees
    position: int        # raw register value 0..4095
    locked: bool         # True: timestamp from the locked servo clock; False: change-window midpoint
    uncertainty_us: float  # rough 1-sigma timing uncertainty of t_ns


class PositionTracker:
    """Timestamps the servo's position updates as precisely as the bus allows.

    Measured on this setup (see README): the STS3215 refreshes its position register on its
    own ~1 kHz clock (period ~996 us, drifting ~0.1 %), so a plain read is 0..1 ms stale
    (~290 us sd). The tracker polls back-to-back (~3 kHz), notices when the value changes
    (the update happened between the previous request and this one), and fits a line
    through the last `window_s` of change times to lock onto the servo's clock. Each update
    is then stamped with its instant on that clock: ~40-90 us sd instead of ~290 us.

    Timestamps are request-side: the time a request is *written*, not when its reply
    arrives, because reply delays happen after the servo has sampled.

    The stamps are relative to our request instants, so they carry a constant offset of
    roughly +0.1 ms (request transmit time) plus the servo's unknown internal latency; a
    constant offset cancels when you reverse direction and is calibrated by the
    once-per-turn marker described in the research doc.
    """

    def __init__(self, bus: "Bus", servo_id: int = 1, window_s: float = 0.1,
                 nominal_period_us: float = 996.0, history_s: float = 10.0,
                 realtime: bool = True, read_timeout_s: float = 0.003, gap_us: float = 200.0):
        self.bus = bus
        self.id = servo_id
        self.window_ns = int(window_s * 1e9)
        self.nominal_T = nominal_period_us * 1000.0
        self.realtime = realtime
        self.read_timeout = read_timeout_s
        self.gap_ns = int(gap_us * 1000)
        self._dirty = True
        self.samples = deque(maxlen=int(history_s * 1100))
        self._pkt = make_packet(servo_id, READ, bytes([REG_PRESENT_POS, 2]))
        self._stop = threading.Event()
        self._thread = None
        self._cond = threading.Condition()
        # clock model: update instants are a + k*T
        self._edges = deque()
        self._a = None
        self._T = self.nominal_T
        self._steps = 0
        self._prev = None  # (t0, position)
        self.reads = 0
        self.timeouts = 0
        self.errors = 0                 # reads that raised (port errors), survived
        self.last_error = None
        self.priority = "normal"

    # -- public ----------------------------------------------------------------------
    def start(self) -> "PositionTracker":
        self._thread = threading.Thread(target=self._run, daemon=True, name="servo-tracker")
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1)

    def latest(self) -> Optional[Sample]:
        with self._cond:
            return self.samples[-1] if self.samples else None

    def wait(self, timeout: float = 1.0) -> Optional[Sample]:
        with self._cond:
            n = len(self.samples)
            self._cond.wait_for(lambda: len(self.samples) != n, timeout)
            return self.samples[-1] if self.samples else None

    def angle_at(self, t_ns: int) -> Optional[float]:
        """Unwrapped angle (deg) at time t_ns, interpolated between servo updates
        (extrapolated a little past the newest one). None if no data yet."""
        with self._cond:
            if not self.samples:
                return None
            s = self.samples
            if len(s) == 1 or t_ns <= s[0].t_ns:
                return s[0].angle_deg
            lo, hi = 0, len(s) - 1
            if t_ns >= s[hi].t_ns:
                lo = hi - 1
            else:
                while hi - lo > 1:
                    mid = (lo + hi) // 2
                    if s[mid].t_ns <= t_ns:
                        lo = mid
                    else:
                        hi = mid
            a, b = s[lo], s[lo + 1]
            if b.t_ns == a.t_ns:
                return b.angle_deg
            return a.angle_deg + (b.angle_deg - a.angle_deg) * (t_ns - a.t_ns) / (b.t_ns - a.t_ns)

    def stats(self) -> dict:
        return {"period_us": round(self._T / 1000, 2) if self._a is not None else None,
                "locked": self._a is not None, "edges_in_window": len(self._edges),
                "reads": self.reads, "timeouts": self.timeouts, "errors": self.errors,
                "priority": self.priority}

    # -- internals ---------------------------------------------------------------------
    def _read(self):
        """One position read. Returns (t0_ns, position) or None on timeout/garbage."""
        port = self.bus.port
        fd = port.fd
        expect = 8 + (len(self._pkt) if self.bus.echo else 0)
        if self.bus.waiting:                # a command wants the bus: let it go first
            until = time.monotonic() + 0.05
            while self.bus.waiting and time.monotonic() < until:
                time.sleep(0.0001)
        with self.bus.lock:
            if self._dirty:                 # only after a failed read: costs a syscall
                port.flush_input()
                self._dirty = False
            t0 = time.monotonic_ns()
            os.write(fd, self._pkt)
            buf = b""
            deadline = time.monotonic() + self.read_timeout
            while len(buf) < expect:
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([fd], [], [], left)[0]:
                    self._dirty = True
                    return None
                try:
                    buf += os.read(fd, expect - len(buf))
                except BlockingIOError:
                    continue            # spurious readiness (ttyTHS): wait again
        if self.bus.echo:
            buf = buf[len(self._pkt):]
        if buf[:3] != bytes([0xFF, 0xFF, self.id]) or buf[-1] != _checksum(buf[2:-1]):
            self._dirty = True
            return None
        return t0, int.from_bytes(buf[5:7], "little") & 0x0FFF

    def _fit(self) -> None:
        """Least-squares line through the edge times in the window: mid = a + k*T."""
        a, T = self._a if self._a is not None else self._edges[-1], self._T
        ks = [round((m - a) / T) for m in self._edges]
        n = len(ks)
        mk = sum(ks) / n
        mm = sum(self._edges) / n
        skk = sum((k - mk) ** 2 for k in ks)
        if skk == 0:
            return
        T_new = sum((k - mk) * (m - mm) for k, m in zip(ks, self._edges)) / skk
        if abs(T_new - self.nominal_T) > 0.05 * self.nominal_T:
            return  # implausible (e.g. misassigned updates): keep the old model
        a_new = mm - T_new * mk
        k_last = round((self._edges[-1] - a_new) / T_new)
        self._a, self._T = a_new + k_last * T_new, T_new   # re-anchor at the newest update

    def _on_edge(self, mid: float, width_ns: int, t0: int, position: int, d_steps: int) -> None:
        self._steps += d_steps
        if width_ns < 0.8 * self.nominal_T:          # a clean change window
            self._edges.append(mid)
            while self._edges and self._edges[0] < mid - self.window_ns:
                self._edges.popleft()
            if len(self._edges) >= 20:
                self._fit()
        else:                                        # gap (timeout): window too wide
            pass
        if self._a is not None and len(self._edges) >= 20:
            # the value read at t0 comes from the newest servo update at or before t0
            # (both in request-time terms), even if replies were missed in between
            k = (t0 - self._a) // self._T
            t, locked, unc = int(self._a + k * self._T), True, 60.0
        else:
            t, locked, unc = int(mid), False, width_ns / 1000 / 12 ** 0.5
        sample = Sample(t, self._steps, self._steps * DEG_PER_STEP, position, locked, unc)
        with self._cond:
            self.samples.append(sample)
            self._cond.notify_all()

    def _run(self) -> None:
        if self.realtime:
            try:
                os.sched_setscheduler(0, os.SCHED_FIFO, os.sched_param(70))
                self.priority = "SCHED_FIFO 70"
            except (PermissionError, OSError):
                self.priority = "normal (no real-time permission)"
        while not self._stop.is_set():
            if self.gap_ns:
                until = time.monotonic_ns() + self.gap_ns
                while time.monotonic_ns() < until:
                    pass
            try:
                r = self._read()
            except OSError as e:            # never let the thread die: angles would freeze
                self.errors += 1
                self.last_error = repr(e)
                self._dirty = True
                time.sleep(0.001)
                r = None
            self.reads += 1
            if r is None:
                self.timeouts += 1
                continue
            t0, pos = r
            if self._prev is None:
                self._prev = r
                with self._cond:
                    self.samples.append(Sample(t0, 0, 0.0, pos, False, 300.0))
                    self._cond.notify_all()
                continue
            pt0, ppos = self._prev
            self._prev = r
            if pos != ppos:
                d = (pos - ppos + 2048) % 4096 - 2048
                self._on_edge((pt0 + t0) / 2, t0 - pt0, t0, pos, d)
            elif self._edges and t0 - self._edges[-1] > self.window_ns:
                self._edges.clear()       # standing still: the lock goes stale
                self._a = None


# --- console -----------------------------------------------------------------------------
def fmt_status(s: Status) -> str:
    return ("pos %4d (%6.1f°)  speed %+7.1f°/s  load %+5.1f%%  %4.1f V  %2d °C  %s  "
            "%5.0f mA  rtt %.1f ms" % (s.position, s.angle_deg, s.speed_deg_s, s.load_pct,
                                       s.voltage_v, s.temp_c, "moving" if s.moving else "still ",
                                       s.current_ma, s.rtt_ms))


class Console(cmd.Cmd):
    intro = ("STS3215 console. 'help' lists commands; 'keys' drives the servo live with the "
             "arrow keys; Ctrl-D quits (and stops the servo).")

    def __init__(self, servo: STS3215):
        super().__init__()
        self.servo = servo
        self._prompt()

    def _prompt(self):
        self.prompt = "servo[%d]> " % self.servo.id

    def onecmd(self, line):
        try:
            return super().onecmd(line)
        except ServoError as e:
            print("error:", e)
        except (ValueError, IndexError) as e:
            print("bad arguments:", e)

    def emptyline(self):
        pass

    def do_scan(self, arg):
        """scan [max_id]: find servos on the bus (default ids 0-20)."""
        top = int(arg) if arg else 20
        found = [i for i in range(0, top + 1) if self.servo.bus.ping(i)]
        print("found:", found or "nothing (check wiring, power, baud rate, adapter mode)")
        if found and self.servo.id not in found:
            self.servo.id = found[0]
            self._prompt()
            print("now talking to id", found[0])

    def do_id(self, arg):
        """id <n>: talk to servo n."""
        self.servo.id = int(arg)
        self.servo.mode = None
        self._prompt()

    def do_ping(self, arg):
        """ping: check that the current servo answers."""
        print("ok" if self.servo.bus.ping(self.servo.id) else "no answer")

    def do_info(self, arg):
        """info: position, speed, load, voltage, temperature, current."""
        print(fmt_status(self.servo.status()))
        mode = self.servo.bus.read_u8(self.servo.id, REG_MODE)
        lo = self.servo.bus.read_u16(self.servo.id, REG_MIN_ANGLE)
        hi = self.servo.bus.read_u16(self.servo.id, REG_MAX_ANGLE)
        print("mode %d (%s), angle limits %d..%d, adapter echo: %s, status: %s" % (
            mode, {0: "position", 1: "wheel", 2: "pwm", 3: "step"}.get(mode, "?"), lo, hi,
            self.servo.bus.echo, decode_status(self.servo.bus.status_flags)))
        self.servo.mode = mode

    def do_spin(self, arg):
        """spin <deg/s> [acc]: rotate continuously; negative = reverse. e.g. spin 60"""
        a = shlex.split(arg)
        actual = self.servo.spin(float(a[0]), int(a[1]) if len(a) > 1 else 50)
        print("spinning at %+.1f°/s%s" % (actual, "" if actual == float(a[0])
                                           else " (clamped by --max-speed)"))

    def do_stop(self, arg):
        """stop: speed 0 (torque stays on)."""
        self.servo.stop()

    def do_goto(self, arg):
        """goto <deg> [deg/s]: move to an absolute angle (position mode)."""
        a = shlex.split(arg)
        self.servo.goto(float(a[0]), float(a[1]) if len(a) > 1 else 90.0)

    def do_torque(self, arg):
        """torque on|off: off lets you turn the servo by hand."""
        self.servo.torque(arg.strip().lower() in ("on", "1", "yes"))

    def do_watch(self, arg):
        """watch [hz]: live status until Enter (default 10 Hz)."""
        period = 1.0 / float(arg or 10)
        print("(press Enter to stop)")
        while not select.select([sys.stdin], [], [], 0)[0]:
            try:
                sys.stdout.write("\r" + fmt_status(self.servo.status()) + "   ")
            except ServoError as e:
                sys.stdout.write("\r%-100s" % e)
            sys.stdout.flush()
            time.sleep(period)
        sys.stdin.readline()
        print()

    def do_rate(self, arg):
        """rate [seconds]: how fast can we poll the position? (default 3 s)"""
        dur = float(arg or 3)
        n, fails, t_end = 0, 0, time.monotonic() + dur
        rtts = []
        while time.monotonic() < t_end:
            t0 = time.monotonic()
            try:
                self.servo.position()
                rtts.append((time.monotonic() - t0) * 1000)
                n += 1
            except ServoError:
                fails += 1
        rtts.sort()
        print("%.0f reads/s, %d failed, rtt median %.2f ms, worst %.2f ms" % (
            n / dur, fails, rtts[len(rtts) // 2] if rtts else 0, rtts[-1] if rtts else 0))

    def do_keys(self, arg):
        """keys [step]: live driving. Left/right (or a/d) change speed by step °/s (default 15),
        space = stop, r = reverse, up/down = step x2 / /2, q = quit (servo keeps its speed)."""
        step = float(arg or 15)
        speed = 0.0
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        print("left/right: speed -/+   space: stop   r: reverse   up/down: step   q: quit")
        try:
            tty.setcbreak(fd)
            last_draw = 0.0
            while True:
                if select.select([sys.stdin], [], [], 0.02)[0]:
                    ch = os.read(fd, 8).decode(errors="ignore")
                    new = speed
                    if ch in ("\x1b[C", "d"):
                        new = speed + step
                    elif ch in ("\x1b[D", "a"):
                        new = speed - step
                    elif ch == " ":
                        new = 0.0
                    elif ch == "r":
                        new = -speed
                    elif ch == "\x1b[A":
                        step *= 2
                    elif ch == "\x1b[B":
                        step = max(1.0, step / 2)
                    elif ch in ("q", "\x1b", "\x04"):
                        break
                    if new != speed:
                        try:
                            speed = self.servo.spin(new)
                        except ServoError as e:
                            sys.stdout.write("\r%-110s" % e)
                if time.monotonic() - last_draw > 0.05:
                    last_draw = time.monotonic()
                    try:
                        s = self.servo.status()
                        line = "cmd %+6.1f°/s (step %g) | %s" % (speed, step, fmt_status(s))
                    except ServoError as e:
                        line = "cmd %+6.1f°/s | %s" % (speed, e)
                    sys.stdout.write("\r%-130s" % line[:130])
                    sys.stdout.flush()
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
            print()

    def do_track(self, arg):
        """track [seconds]: precise clock-locked angle tracking, live (Enter stops).
        Shows the servo's update clock, updates/s and the angle with its timestamp."""
        tr = PositionTracker(self.servo.bus, self.servo.id).start()
        dur = float(arg) if arg else None
        t_end = time.monotonic() + dur if dur else None
        print("(press Enter to stop)")
        last_n, last_t = 0, time.monotonic()
        try:
            while not select.select([sys.stdin], [], [], 0.2)[0]:
                if t_end and time.monotonic() > t_end:
                    break
                s = tr.latest()
                st = tr.stats()
                now = time.monotonic()
                n = len(tr.samples)
                rate = (n - last_n) / (now - last_t)
                last_n, last_t = n, now
                if s:
                    sys.stdout.write("\r%s angle %9.2f° @ t=%d ns ±%3.0f µs | %4.0f updates/s | "
                                     "clock %s µs | %d reads, %d timeouts | %s   " % (
                                         "LOCKED " if s.locked else "acquire", s.angle_deg, s.t_ns,
                                         s.uncertainty_us, rate, st["period_us"], st["reads"],
                                         st["timeouts"], st["priority"]))
                    sys.stdout.flush()
            if not t_end:
                sys.stdin.readline()
        finally:
            tr.stop()
            print()

    def do_setid(self, arg):
        """setid <new_id>: permanently change the current servo's id (EEPROM)."""
        self.servo.set_id(int(arg))
        self._prompt()
        print("id is now", self.servo.id)

    def do_maxspeed(self, arg):
        """maxspeed [deg/s]: show or change the safety limit for spin/goto."""
        if arg:
            self.servo.max_speed = float(arg)
        print("max speed %.0f°/s" % self.servo.max_speed)

    def do_raw(self, arg):
        """raw read <addr> <len> | raw write <addr> <byte> [byte...]: register access."""
        a = shlex.split(arg)
        if a[0] == "read":
            data, _, _ = self.servo.bus.read(self.servo.id, int(a[1], 0), int(a[2], 0))
            print(data.hex(" "))
        elif a[0] == "write":
            self.servo.bus.write(self.servo.id, int(a[1], 0), bytes(int(x, 0) for x in a[2:]))
            self.servo._acc = self.servo.mode = None   # may have changed behind their back

    def do_quit(self, arg):
        """quit: stop the servo and exit."""
        return True

    def do_EOF(self, arg):
        print()
        return True


def loopback_test(path: str, baud: int) -> int:
    """Pins 8 (TX) and 10 (RX) jumpered: everything sent must come straight back."""
    port = Port(path, baud)
    payload = bytes(range(256)) * 8
    t0 = time.monotonic()
    port.write(payload)
    back = port.read(len(payload), 1.0)
    dt = time.monotonic() - t0
    port.close()
    if back == payload:
        print("loopback OK: %d bytes at %d baud in %.1f ms" % (len(payload), baud, dt * 1000))
        return 0
    print("loopback FAILED: sent %d bytes, got %d back%s" % (
        len(payload), len(back), " (data differs)" if back and back != payload[:len(back)] else ""))
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", default=None,
                    help="default: Jetson header UART %s, else the first USB adapter" % JETSON_UART)
    ap.add_argument("--baud", type=int, default=1_000_000)
    ap.add_argument("--id", type=int, default=1, help="servo id (factory default 1)")
    ap.add_argument("--max-speed", type=float, default=DEFAULT_MAX_SPEED,
                    help="safety limit in deg/s for spin/goto (the 1:147 servo is fast)")
    ap.add_argument("--loopback", action="store_true", help="UART self-test with pins 8+10 bridged")
    args = ap.parse_args()
    args.port = args.port or find_port()
    if args.loopback:
        return loopback_test(args.port, args.baud)
    print("port %s at %d baud" % (args.port, args.baud))
    port = Port(args.port, args.baud)
    servo = STS3215(Bus(port), args.id, args.max_speed)
    try:
        Console(servo).cmdloop()
    except KeyboardInterrupt:
        print()
    finally:
        try:
            servo.stop()
        except ServoError:
            pass
        port.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
