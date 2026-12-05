#!/usr/bin/env python3
"""Direction-of-arrival test for the 3 Feather mics (firmware/mic_test).

    python3 tools/doa_live.py --check                 all 3 channels alive? sample rate?
    python3 tools/doa_live.py                         live polar plot + detections
    python3 tools/doa_live.py --record                same, saves recordings/doa_<time>.wav
    python3 tools/doa_live.py --replay FILE.wav       run the detector on a 3-channel WAV
    python3 tools/doa_live.py --selftest              simulated sources, no hardware

The port is found automatically (Feather USB ID on Windows/Linux/Mac, else the
first /dev/cu.usbmodem*); pass --port to override. Recordings use the same WAV
format as tools/record.py (-c 3), so its recordings can be replayed here too.

Geometry: mic angles are degrees counterclockwise in the plane of the mics, in
channel order (A0, A1, A2). Default: 0, 120, 240 on a 7 cm radius; 0 deg =
towards A0. These are test-rig values: pass --radius / --mics for other rigs.
If a clap at A1 shows up at A2, the order is mirrored: use --mics 0,240,120.

Method: the direction comes from the arrival-time differences between the mic
pairs (TDOA), via SRP-PHAT: per frame, the cross-spectrum of each pair is
compared with the phase each candidate direction (1 deg grid) would produce;
the best match over all 3 pairs wins. The ADC samples A0, A1, A2 one after
another (round robin), so channel k lags channel 0 by k/(3*rate); the model
includes that offset. See tools/doa_compare.py for other methods.
"""
import argparse
import glob
import os
import struct
import sys
import threading
import time
import wave
from datetime import datetime

import numpy as np

C = 343.0                          # speed of sound, m/s (about 20 deg C)
RATE = 48000                       # per channel, Hz
NCH = 3
MAGIC = 0xA55A                     # chunk header of the mic_test audio stream
PAIRS = [(0, 1), (0, 2), (1, 2)]
FEATHER_VID = 0x239A               # Adafruit
RECORDINGS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "recordings")


class Doa:
    def __init__(self, radius, mic_deg, fs=RATE, nfft=1024, fmin=300.0, fmax=7000.0,
                 ngrid=360, rr_correct=True, beta=0.7, adc_rate=None):
        self.nfft, self.beta = nfft, beta
        self.win = np.hanning(nfft).astype(np.float32)
        f = np.fft.rfftfreq(nfft, 1 / fs)
        self.band = (f >= fmin) & (f <= fmax)
        w = 2 * np.pi * f[self.band]
        a = np.deg2rad(np.asarray(mic_deg, float))
        pos = radius * np.stack([np.cos(a), np.sin(a)], 1)               # (3, 2)
        self.grid = np.arange(ngrid) * 360.0 / ngrid
        g = np.deg2rad(self.grid)
        u = np.stack([np.cos(g), np.sin(g)], 1)                          # (G, 2)
        t_arr = -(u @ pos.T) / C            # arrival time vs array centre (G, 3)
        adc_rate = adc_rate or fs * NCH
        rr = np.arange(3) / adc_rate if rr_correct else np.zeros(3)
        tau = rr[None, :] - t_arr           # x_m[n] = s(n/fs + tau_m)
        self.steer = np.stack([np.exp(-1j * np.outer(tau[:, i] - tau[:, j], w))
                               for i, j in PAIRS]).astype(np.complex64)  # (P, G, B)

    def analyze(self, frame):
        """frame: (3, nfft) samples. Returns (level_dB, srp over grid)."""
        x = frame - frame.mean(axis=1, keepdims=True)
        X = np.fft.rfft(x * self.win, axis=1)[:, self.band]
        level = 10 * np.log10(np.mean(np.abs(X) ** 2) + 1e-12)
        W = np.empty((len(PAIRS), X.shape[1]), np.complex64)
        for p, (i, j) in enumerate(PAIRS):
            cs = X[i] * np.conj(X[j])
            cs = cs / (np.abs(cs) ** self.beta + 1e-12)       # PHAT-beta weighting
            W[p] = cs / (np.abs(cs).sum() + 1e-12)
        srp = np.einsum("pgb,pb->g", self.steer, W).real / len(PAIRS)
        return level, srp


class Detector:
    """Gate frames on loudness above a tracked noise floor and group loud frames
    into events. An event is reported once, from the best frame of its first
    `look` seconds (direct sound, before the room's echoes take over); a sound
    that goes on is reported again every `repeat` seconds."""

    def __init__(self, doa, hop_s, gate_db=8.0, look=0.06, repeat=0.3, quiet=0.1):
        self.doa, self.gate = doa, gate_db
        self.hop_s, self.look, self.repeat, self.quiet = hop_s, look, repeat, quiet
        self.floor = None
        self.heat = np.zeros_like(doa.grid)
        self.age = None          # seconds since the current window opened
        self.silent = 0.0
        self.best = None

    def step(self, frame):
        level, srp = self.doa.analyze(frame)
        if self.floor is None:
            self.floor = level
        loud = level > self.floor + self.gate
        a = self.hop_s / 2.0     # floor time constants: 2 s when quiet, 60 s when loud
        self.floor += (a / 30 if loud else a) * (level - self.floor)
        self.heat *= 0.5 ** (self.hop_s / 3.0)
        hit = None
        if loud:
            self.silent = 0.0
            if self.age is None:
                self.age, self.best = 0.0, None
            if self.age <= self.look:
                k = int(np.argmax(srp))
                cand = (self.doa.grid[k], float(srp[k]), level - self.floor, srp)
                if self.best is None or cand[1] > self.best[1]:
                    self.best = cand
            elif self.best is not None:
                hit, self.best = self.best, None
        elif self.age is not None:
            self.silent += self.hop_s
            if self.best is not None:
                hit, self.best = self.best, None
            if self.silent >= self.quiet:
                self.age = None
        if self.age is not None:
            self.age += self.hop_s
            if loud and self.age > self.repeat:
                self.age, self.best = 0.0, None
        if hit:
            self.heat += np.clip(hit[3], 0, None)
            hit = hit[:3]
        return srp, hit


def find_port(port=None):
    if port:
        return port
    from serial.tools import list_ports
    ports = [p.device for p in list_ports.comports() if p.vid == FEATHER_VID]
    ports = ports or sorted(glob.glob("/dev/cu.usbmodem*"))
    if not ports:
        sys.exit("No board found. Plug in the Feather (and allow the accessory if macOS asks).")
    return ports[0]


class SerialStream(threading.Thread):
    """Reads the gapless audio stream of firmware/mic_test ('a' command) into a
    ring buffer. Chunk: uint16 0xA55A, uint16 n, uint32 sample index, n samples
    interleaved A0,A1,A2. A jump in the index = samples the board dropped."""

    def __init__(self, port, rate=RATE, ring=1 << 18, record=False):
        super().__init__(daemon=True)
        self.port, self.rate = port, rate
        self.ring = np.zeros((NCH, ring), np.float32)
        self.total = 0               # frames received
        self.contig_from = 0         # first frame after the last gap
        self.next_idx = None
        self.gaps = 0
        self.dropped = 0             # frames lost in gaps
        self.chunks = 0
        self.error = None
        self.recorded = [] if record else None
        self.lock = threading.Lock()
        self.stop = False

    def _setup(self, s):
        s.write(b"q")
        time.sleep(0.3)
        s.reset_input_buffer()
        # low rate first so any channel count is accepted (same as tools/record.py)
        for cmd in (b"r8000\n", f"c{NCH}\n".encode(), f"r{self.rate}\n".encode()):
            s.write(cmd)
            time.sleep(0.1)
        time.sleep(0.2)
        reply = s.read(s.in_waiting).decode(errors="replace")
        if f"# rate {self.rate} Hz x {NCH} ch" not in reply:
            return ("board didn't accept the settings or runs other firmware: "
                    "flash firmware/mic_test")
        s.reset_input_buffer()
        s.write(b"a")
        t0 = time.time()
        while time.time() - t0 < 3:
            if s.readline().decode(errors="replace").startswith("A "):
                return None
        return "no stream header from the board: flash firmware/mic_test"

    def run(self):
        import serial
        s = serial.Serial(self.port, 115200, timeout=0.1)
        try:
            self.error = self._setup(s)
            buf = bytearray()
            while not self.error and not self.stop:
                buf += s.read(max(1, s.in_waiting))
                while len(buf) >= 8:
                    magic, n, idx = struct.unpack_from("<HHI", buf)
                    if magic != MAGIC or n == 0 or n % NCH:
                        del buf[:1]          # lost sync: slide one byte
                        continue
                    if len(buf) < 8 + 2 * n:
                        break
                    data = np.frombuffer(bytes(buf[8:8 + 2 * n]), "<u2").reshape(-1, NCH)
                    del buf[:8 + 2 * n]
                    self._push(idx, n, data & 0x0FFF)
        finally:
            try:                             # back to stats mode for the other tools
                s.write(b"q")
                time.sleep(0.2)
                s.write(b"s")
            except Exception:
                pass
            s.close()

    def _push(self, idx, n, data):
        with self.lock:
            if self.next_idx is not None and idx != self.next_idx:
                lost = max(0, (idx - self.next_idx) // NCH)
                self.gaps += 1
                self.dropped += lost
                self.contig_from = self.total + len(data)
                if self.recorded is not None:
                    self.recorded.append(lost)
            self.next_idx = (idx + n) & 0xFFFFFFFF
            self.chunks += 1
            R = self.ring.shape[1]
            pos = (self.total + np.arange(len(data))) % R
            self.ring[:, pos] = data.T
            self.total += len(data)
            if self.recorded is not None:
                self.recorded.append(data.copy())

    def wait_ready(self, timeout=5.0):
        t0 = time.time()
        while time.time() - t0 < timeout and not self.error and self.chunks == 0:
            time.sleep(0.05)
        if self.error:
            sys.exit(self.error)
        if self.chunks == 0:
            sys.exit("no audio from the board")

    def latest(self, n, end=None):
        with self.lock:
            end = self.total if end is None else end
            if end - self.contig_from < n or self.total - end > self.ring.shape[1] - n:
                return None
            idx = (end - n + np.arange(n)) % self.ring.shape[1]
            return self.ring[:, idx].copy()

    def close(self):
        self.stop = True
        self.join(timeout=2)


def write_wav(path, data, rate):
    """data (N, 3) raw 12-bit counts -> 16-bit WAV, DC removed (as tools/record.py)."""
    x = data.astype(np.float32)
    pcm = np.clip((x - x.mean(axis=0)) * 16, -32768, 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(pcm.shape[1])
        w.setsampwidth(2)
        w.setframerate(int(round(rate)))
        w.writeframes(np.ascontiguousarray(pcm).tobytes())


def read_wav(path):
    """Returns (x (nch, N) float, fs)."""
    with wave.open(path, "rb") as w:
        if w.getsampwidth() != 2:
            sys.exit(f"{path}: need a 16-bit WAV")
        nch, fs = w.getnchannels(), w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, nch)
    if nch < 3:
        sys.exit(f"{path}: need 3 channels (record with tools/record.py -c 3), got {nch}")
    return x[:, :3].T.astype(np.float32), float(fs)


def save_recording(path, stream):
    parts = []
    for blk in stream.recorded:      # gaps become silence, as in tools/record.py
        parts.append(np.full((blk, NCH), np.nan) if isinstance(blk, int) else blk)
    data = np.concatenate(parts) if parts else np.zeros((0, NCH))
    data = np.where(np.isnan(data), np.nanmean(data, axis=0), data)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    write_wav(path, data, stream.rate)
    print(f"saved {len(data) / stream.rate:.1f} s to {os.path.relpath(path)}"
          + (f" ({stream.gaps} gaps filled with silence)" if stream.gaps else ""))


def parse_mics(s):
    v = [float(x) for x in s.split(",")]
    if len(v) != 3:
        raise argparse.ArgumentTypeError("need 3 angles, e.g. 0,120,240")
    return v


def fmt_hit(t, hit):
    ang, conf, snr = hit
    return f"{t:7.2f} s   {ang:5.0f} deg   conf {conf:4.2f}   +{snr:4.1f} dB"


def cmd_check(args):
    st = SerialStream(find_port(args.port), args.rate)
    st.start()
    st.wait_ready()
    time.sleep(0.3)
    t0, n0 = time.time(), st.total
    time.sleep(2.0)
    rate = (st.total - n0) / (time.time() - t0)
    x = st.latest(args.rate)
    st.close()
    print(f"chunks {st.chunks}, gaps {st.gaps} ({st.dropped} frames dropped)")
    print(f"sample rate {rate:.0f} Hz per channel (set {args.rate})")
    if x is None:
        print("no 1 s of contiguous data")
        return
    for k in range(NCH):
        c = x[k]
        print(f"A{k}: mean {c.mean():7.1f} ({c.mean() / 4095 * 3.3:.2f} V)  std {c.std():6.2f}  "
              f"p2p {c.max() - c.min():5.0f}  min {c.min():5.0f}  max {c.max():5.0f}")


def cmd_live(args):
    doa = Doa(args.radius, args.mics, fs=args.rate, nfft=args.nfft, fmin=args.fmin,
              fmax=args.fmax, beta=args.beta)
    hop = args.nfft // 4
    det = Detector(doa, hop / args.rate, args.gate)
    st = SerialStream(find_port(args.port), args.rate, record=args.record is not None)
    done = 0
    history = []

    plot = None
    if not args.no_plot:
        import matplotlib.pyplot as plt
        fig = plt.figure("Mic direction test")
        ax = fig.add_subplot(projection="polar")
        ax.set_theta_zero_location("N")
        ax.set_theta_direction(1)            # counterclockwise
        ax.set_ylim(0, 1.15)
        ax.set_yticklabels([])
        g = np.deg2rad(np.append(doa.grid, doa.grid[0]))
        line_now, = ax.plot(g, np.zeros_like(g), lw=1, color="0.6", label="this frame")
        line_heat, = ax.plot(g, np.zeros_like(g), lw=2, color="C0", label="recent sounds")
        dots = ax.scatter([], [], s=40, color="C3", zorder=3, label="detections")
        for k, a in enumerate(args.mics):
            ax.plot(np.deg2rad(a), 1.1, "ks", ms=8)
            ax.annotate(f"A{k}", (np.deg2rad(a), 1.1), xytext=(8, 8),
                        textcoords="offset points")
        ax.legend(loc="lower left", bbox_to_anchor=(-0.15, -0.12), fontsize=8)
        plt.show(block=False)
        plot = (plt, fig, ax, g, line_now, line_heat, dots)

    st.start()
    st.wait_ready()
    t_start = time.time()
    print("listening - clap, snap or talk around the mics (Ctrl+C to stop)")
    try:
        while not args.seconds or time.time() - t_start < args.seconds:
            srp = None
            while st.total - done >= hop:
                end = done + hop if st.total - done < 4 * hop else st.total
                done = end
                frame = st.latest(args.nfft, end)
                if frame is None:
                    continue
                srp, hit = det.step(frame)
                if hit:
                    t = time.time() - t_start
                    history.append((t, hit[0]))
                    print(fmt_hit(t, hit))
            if plot:
                plt, fig, ax, g, line_now, line_heat, dots = plot
                if not plt.fignum_exists(fig.number):
                    break
                if srp is not None:
                    s = np.clip(srp, 0, None)
                    line_now.set_ydata(np.append(s, s[0]) / max(s.max(), 1e-6) * 0.5)
                    h = det.heat
                    line_heat.set_ydata(np.append(h, h[0]) / max(h.max(), 1e-6))
                    now = time.time() - t_start
                    recent = [(t, a) for t, a in history if now - t < 5]
                    if recent:
                        dots.set_offsets([(np.deg2rad(a), 1.0) for _, a in recent])
                    else:
                        dots.set_offsets(np.empty((0, 2)))
                    ax.set_title(f"last: {history[-1][1]:.0f} deg" if history else "")
                plt.pause(0.03)
            else:
                time.sleep(0.01)
    except KeyboardInterrupt:
        pass
    finally:
        st.close()
        print(f"gaps {st.gaps} ({st.dropped} frames dropped)")
        if args.record is not None:
            path = args.record or os.path.join(
                RECORDINGS, datetime.now().strftime("doa_%Y%m%d_%H%M%S.wav"))
            save_recording(path, st)


def cmd_replay(args):
    x, fs = read_wav(args.replay)
    doa = Doa(args.radius, args.mics, fs=fs, nfft=args.nfft, fmin=args.fmin, fmax=args.fmax,
              beta=args.beta)
    hop = args.nfft // 4
    det = Detector(doa, hop / fs, args.gate)
    print(f"{x.shape[1] / fs:.1f} s at {fs:.0f} Hz, radius {args.radius} m, mics {args.mics}")
    for end in range(args.nfft, x.shape[1] + 1, hop):
        _, hit = det.step(x[:, end - args.nfft:end])
        if hit:
            print(fmt_hit(end / fs, hit))


def cmd_selftest(args):
    rng = np.random.default_rng(1)
    fs, N = float(args.rate), 1 << 15
    f = np.fft.rfftfreq(N, 1 / fs)
    w = 2 * np.pi * f
    a = np.deg2rad(args.mics)
    pos = args.radius * np.stack([np.cos(a), np.sin(a)], 1)
    rr = np.arange(3) / (fs * NCH)
    dist = 1.5
    for rr_correct in (True, False):
        doa = Doa(args.radius, args.mics, fs=fs, nfft=args.nfft, fmin=args.fmin,
                  fmax=args.fmax, rr_correct=rr_correct, beta=args.beta)
        errs = []
        for true in range(0, 360, 15):
            src = dist * np.array([np.cos(np.deg2rad(true)), np.sin(np.deg2rad(true))])
            S = np.fft.rfft(rng.standard_normal(N))
            S[(f < 200) | (f > 8000)] = 0
            x = np.empty((3, N))
            for m in range(3):
                t_m = (np.linalg.norm(src - pos[m]) - dist) / C   # true path, near field
                x[m] = np.fft.irfft(S * np.exp(1j * w * (rr[m] - t_m)), N)
            x /= x.std()
            x += 0.3 * rng.standard_normal(x.shape)             # mic + ADC noise
            _, srp = doa.analyze(x[:, 8192:8192 + args.nfft])
            est = doa.grid[np.argmax(srp)]
            errs.append((est - true + 180) % 360 - 180)
        errs = np.abs(errs)
        label = "with" if rr_correct else "without"
        print(f"{label:>7} round-robin correction: mean error {errs.mean():4.1f} deg, "
              f"max {errs.max():4.1f} deg (source at {dist} m, 24 directions)")


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--port", help="serial port (default: auto)")
    p.add_argument("--rate", type=int, default=RATE, help="per channel, Hz")
    p.add_argument("--radius", type=float, default=0.07, help="mic radius in m")
    p.add_argument("--mics", type=parse_mics, default=[0.0, 120.0, 240.0],
                   help="mic angles in deg, CCW, order A0,A1,A2")
    p.add_argument("--nfft", type=int, default=1024, help="frame length (samples)")
    p.add_argument("--beta", type=float, default=0.7,
                   help="PHAT weighting: 1 = full phase transform, 0 = plain correlation")
    p.add_argument("--fmin", type=float, default=300.0)
    p.add_argument("--fmax", type=float, default=7000.0)
    p.add_argument("--gate", type=float, default=8.0, help="dB above noise floor")
    p.add_argument("--no-plot", action="store_true")
    p.add_argument("--seconds", type=float, default=0, help="stop after N s (0 = Ctrl+C)")
    p.add_argument("--record", nargs="?", const="", metavar="FILE.wav",
                   help="save the raw audio (default recordings/doa_<time>.wav)")
    p.add_argument("--check", action="store_true")
    p.add_argument("--replay", metavar="FILE.wav")
    p.add_argument("--selftest", action="store_true")
    args = p.parse_args()
    if args.selftest:
        cmd_selftest(args)
    elif args.check:
        cmd_check(args)
    elif args.replay:
        cmd_replay(args)
    else:
        cmd_live(args)


if __name__ == "__main__":
    main()
