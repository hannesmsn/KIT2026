#!/usr/bin/env python3
"""Direction-of-arrival test for the 3 mics streamed by the Feather RP2350.

Firmware: software/feather_mic_stream/feather_mic_stream.ino

  python doa_live.py --check              # are all 3 channels alive? sample rate?
  python doa_live.py                      # live polar plot + detections in terminal
  python doa_live.py --record clap.npz    # same, and save the raw samples
  python doa_live.py --replay clap.npz    # run the detector on a recording
  python doa_live.py --selftest           # simulated sources, no hardware

Geometry: mic angles are degrees counterclockwise seen from above, in stream
order (A0, A1, A2). Default: 0, 120, 240 on a 7 cm radius. 0 deg = towards A0.
If a clap at A1 shows up at A2, the order is mirrored: use --mics 0,240,120.

Method: SRP-PHAT. Per frame, the phase-whitened cross-spectrum of each mic pair
is compared with the phase each candidate direction (1 deg grid) would produce;
the direction with the best match over all 3 pairs wins. The fixed round-robin
offset of the single ADC (channel k converted k/144144 s after channel 0) is
part of that model.
"""
import argparse
import struct
import sys
import threading
import time

import numpy as np

C = 343.0                          # speed of sound, m/s (about 20 deg C)
ADC_RATE = 48e6 / 333              # conversions per second, all channels
FS = ADC_RATE / 3                  # per channel: 48048 Hz
MAGIC = b"\xA5\x5A\x0F\xF0"
HDR = 12
PAIRS = [(0, 1), (0, 2), (1, 2)]


class Doa:
    def __init__(self, radius, mic_deg, fs=FS, nfft=1024, fmin=300.0, fmax=7000.0,
                 ngrid=360, rr_correct=True, beta=0.7):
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
        rr = np.arange(3) / ADC_RATE if rr_correct else np.zeros(3)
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
        a = self.hop_s / 2.0     # floor time constants in seconds: 2 s / 60 s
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


class SerialStream(threading.Thread):
    def __init__(self, port, ring=1 << 18, record=False):
        super().__init__(daemon=True)
        self.port = port             # opened in run(): the Feather streams as soon
        self.ser = None              # as the port is open, so read right away
        self.ring = np.zeros((3, ring), np.float32)
        self.total = 0               # frames received
        self.contig_from = 0         # first frame after the last gap
        self.last_seq = None
        self.gaps = 0
        self.fw_drops = 0
        self.packets = 0
        self.recorded = [] if record else None
        self.lock = threading.Lock()
        self.stop = False

    def run(self):
        import serial
        self.ser = serial.Serial(self.port, 115200, timeout=0.1)
        self.ser.dtr = True
        buf = bytearray()
        while not self.stop:
            chunk = self.ser.read(max(1, self.ser.in_waiting))
            if not chunk:
                continue
            buf += chunk
            while True:
                i = buf.find(MAGIC)
                if i < 0:
                    del buf[:-3]
                    break
                if i:
                    del buf[:i]
                if len(buf) < HDR:
                    break
                seq, nfr, drops = struct.unpack_from("<IHH", buf, 4)
                if not 0 < nfr <= 4096:
                    del buf[:4]
                    continue
                n = HDR + nfr * 6
                if len(buf) < n:
                    break
                data = np.frombuffer(bytes(buf[HDR:n]), "<u2").reshape(nfr, 3)
                del buf[:n]
                self._push(seq, data, drops)

    def _push(self, seq, data, drops):
        with self.lock:
            if self.last_seq is not None and seq != (self.last_seq + 1) & 0xFFFFFFFF:
                self.gaps += 1
                self.contig_from = self.total
                if self.recorded is not None:
                    self.recorded.append(None)
            self.last_seq = seq
            self.fw_drops = drops
            self.packets += 1
            n, R = len(data), self.ring.shape[1]
            idx = (self.total + np.arange(n)) % R
            self.ring[:, idx] = data.T
            self.total += n
            if self.recorded is not None:
                self.recorded.append(data.copy())

    def latest(self, n, end=None):
        with self.lock:
            end = self.total if end is None else end
            if end - self.contig_from < n or self.total - end > self.ring.shape[1] - n:
                return None
            idx = (end - n + np.arange(n)) % self.ring.shape[1]
            return self.ring[:, idx].copy()

    def close(self):
        self.stop = True
        self.join(timeout=1)
        if self.ser is not None:
            self.ser.close()


def save_recording(path, stream, args):
    parts, gaps_at, n = [], [], 0
    for blk in stream.recorded:
        if blk is None:
            gaps_at.append(n)
        else:
            parts.append(blk)
            n += len(blk)
    data = np.concatenate(parts) if parts else np.zeros((0, 3), np.uint16)
    np.savez_compressed(path, data=data, gaps_at=np.array(gaps_at, int), fs=FS,
                        radius=args.radius, mics=np.array(args.mics))
    print(f"saved {len(data) / FS:.1f} s ({len(gaps_at)} gaps) to {path}")


def parse_mics(s):
    v = [float(x) for x in s.split(",")]
    if len(v) != 3:
        raise argparse.ArgumentTypeError("need 3 angles, e.g. 0,120,240")
    return v


def fmt_hit(t, hit):
    ang, conf, snr = hit
    return f"{t:7.2f} s   {ang:5.0f} deg   conf {conf:4.2f}   +{snr:4.1f} dB"


def cmd_check(args):
    st = SerialStream(args.port)
    st.start()
    time.sleep(0.5)
    t0, n0 = time.time(), st.total
    time.sleep(2.0)
    rate = (st.total - n0) / (time.time() - t0)
    x = st.latest(int(FS))
    st.close()
    print(f"packets {st.packets}, gaps {st.gaps}, firmware drops since power-up {st.fw_drops}")
    print(f"sample rate {rate:.0f} Hz per channel (expected {FS:.0f})")
    if x is None:
        print("no contiguous data - is the stream firmware flashed?")
        return
    for k in range(3):
        c = x[k]
        print(f"ch{k} (A{k}): mean {c.mean():7.1f}  std {c.std():6.2f}  "
              f"p2p {c.max() - c.min():5.0f}  min {c.min():5.0f}  max {c.max():5.0f}")


def cmd_live(args):
    doa = Doa(args.radius, args.mics, nfft=args.nfft, fmin=args.fmin, fmax=args.fmax,
              beta=args.beta)
    hop = args.nfft // 4
    det = Detector(doa, hop / FS, args.gate)
    st = SerialStream(args.port, record=bool(args.record))
    done = 0
    t_start = time.time()
    history = []

    plot = None
    if not args.no_plot:
        import matplotlib.pyplot as plt
        fig = plt.figure("Mic direction test")
        ax = fig.add_subplot(projection="polar")
        ax.set_theta_zero_location("N")
        ax.set_theta_direction(1)            # counterclockwise, seen from above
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

    st.start()                               # after the plot window is up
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
                        dots.set_alpha(None)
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
        print(f"gaps {st.gaps}, firmware drops since power-up {st.fw_drops}")
        if args.record:
            save_recording(args.record, st, args)


def cmd_replay(args):
    z = np.load(args.replay)
    data = z["data"].astype(np.float32).T
    fs = float(z["fs"])
    radius = args.radius if args.radius_set else float(z["radius"])
    mics = args.mics if args.mics_set else [float(m) for m in z["mics"]]
    doa = Doa(radius, mics, fs=fs, nfft=args.nfft, fmin=args.fmin, fmax=args.fmax,
              beta=args.beta)
    hop = args.nfft // 4
    det = Detector(doa, hop / fs, args.gate)
    gaps = set(int(g) for g in z["gaps_at"])
    print(f"{data.shape[1] / fs:.1f} s, radius {radius} m, mics {mics}")
    for end in range(args.nfft, data.shape[1] + 1, hop):
        if any(end - args.nfft < g < end for g in gaps):
            continue
        _, hit = det.step(data[:, end - args.nfft:end])
        if hit:
            print(fmt_hit(end / fs, hit))


def cmd_selftest(args):
    rng = np.random.default_rng(1)
    N = 1 << 15
    f = np.fft.rfftfreq(N, 1 / FS)
    w = 2 * np.pi * f
    a = np.deg2rad(args.mics)
    pos = args.radius * np.stack([np.cos(a), np.sin(a)], 1)
    rr = np.arange(3) / ADC_RATE
    dist = 1.5
    for rr_correct in (True, False):
        doa = Doa(args.radius, args.mics, nfft=args.nfft, fmin=args.fmin,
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
    p.add_argument("--port", default="COM6")
    p.add_argument("--radius", type=float, default=0.07, help="mic radius in m")
    p.add_argument("--mics", type=parse_mics, default=[0.0, 120.0, 240.0],
                   help="mic angles in deg, CCW from above, order A0,A1,A2")
    p.add_argument("--nfft", type=int, default=1024, help="frame length (samples)")
    p.add_argument("--beta", type=float, default=0.7,
                   help="PHAT weighting: 1 = full phase transform, 0 = plain correlation")
    p.add_argument("--fmin", type=float, default=300.0)
    p.add_argument("--fmax", type=float, default=7000.0)
    p.add_argument("--gate", type=float, default=8.0, help="dB above noise floor")
    p.add_argument("--no-plot", action="store_true")
    p.add_argument("--seconds", type=float, default=0, help="stop after N s (0 = Ctrl+C)")
    p.add_argument("--record", metavar="FILE.npz")
    p.add_argument("--check", action="store_true")
    p.add_argument("--replay", metavar="FILE.npz")
    p.add_argument("--selftest", action="store_true")
    args = p.parse_args()
    args.radius_set = "--radius" in sys.argv
    args.mics_set = "--mics" in sys.argv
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
