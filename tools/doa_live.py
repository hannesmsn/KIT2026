#!/usr/bin/env python3
"""Direction-of-arrival test for the 3 Feather mics (firmware/mic_test).

    python3 tools/doa_live.py --check                 channels alive? rates, channel timing, USB latency
    python3 tools/doa_live.py                         live polar plot + detections
    python3 tools/doa_live.py --record                same, saves recordings/doa_<time>.wav (+ .json)
    python3 tools/doa_live.py --replay FILE.wav       run the detector on a 3-channel WAV
    python3 tools/doa_live.py --selftest              simulated sources, no hardware
    python3 tools/doa_live.py --source tcp:5800 --no-plot --speech-to 127.0.0.1:5701         --map-to 127.0.0.1:5900                       on the Jetson: mics forwarded by the Pi
                                                      (software/mics), A0 also to Whisper, the
                                                      sound map to the camera overlay
    python3 tools/doa_live.py --map-to 192.168.55.1:5900
                                                      laptop: Feather on USB, heatmap over the
                                                      camera at http://192.168.55.1:8080/

The port is found automatically (Feather USB ID on Windows/Linux/Mac, else the
first /dev/cu.usbmodem*); pass --port to override. Recordings use the same WAV
format as tools/record.py (-c 3), so its recordings can be replayed here too.
Each recording gets a .json next to it with the exact sample and ADC rates.

Geometry: mic angles are degrees counterclockwise in the plane of the mics, in
channel order (A0, A1, A2). Default: the upper deck (cad/upper-deck/upper_deck.scad,
MIC_ANGLES = 90, 210, 330, all at the same height), radius 150.2 mm to the centre
of the MEMS element: on DFRobot's SEN0487 drawing it sits centred across the board,
9.73 mm from the pin edge; the holders put the pin edge toward the axis with their
centre on r = 146.55 mm, and the boards rest against the outer wall of the pocket
(0.2 mm clearance), which puts the MEMS on r = 150.23 mm. The printed deck
(cad/gcode/upper_deck_0.4n_0.15mm_PLA_COREONEL_3h13m.bgcode) has the holders
exactly there: scale 1, centres on r = 147.43 mm at 90/210/330 deg. Bearings are
in the deck's frame: 0 deg = +x, 90 deg = the mic at 90 deg, and the camera looks
along -y = 270 deg. Wiring (team, confirmed on the deck 2026-12-05): seen from above, A0, A1, A2 run
clockwise and the camera looks between A0 and A1, so A0 = 330, A1 = 210,
A2 = 90 deg. If a clap at the 210 deg mic shows up at 330 deg, the order is
mirrored: use --mics 210,330,90. Old test rig (recordings/doa_claps_quiet_7cm.wav
and other recordings before the upper deck): --radius 0.07 --mics 0,120,240.
tools/sound_map.py shows the same bearings relative to the camera.

Method: the direction comes from the arrival-time differences between the mic
pairs (TDOA), via SRP-PHAT: the cross-spectrum of each pair is compared with
the phase each candidate direction (1 deg grid, refined between grid points)
would produce; the best match over all 3 pairs wins.

Timing model, per channel:
  - The single ADC converts A0, A1, A2 one after another. The firmware runs it
    at up to 500 kS/s (432 kS/s for 3 x 48 kHz), so channel k is sampled
    k/adc_rate = 2.3 us after A0, and it averages 3 conversions per sample.
    adc_rate comes from the stream header or the recording's .json (older
    recordings without one: 3 x the sample rate, 6.9 us per channel).
  - Optional extra delay per channel (mic and amplifier differences), measured
    with tools/doa_compare.py --save-cal and loaded with --cal.
  - Near field: the model assumes a source --range m from the array centre
    (default 1 m; 0 = far field). With the 15 cm radius the far-field model is
    off by about 1-2 deg at 1 m and 2.5-4 deg at 0.5 m; the 1 m near-field model
    stays within ~2 deg from 0.5 to 3 m. Sources closer than ~0.5 m (only a hand's
    width outside the mics) give large errors (see --selftest).

Detection: a sound counts when its level jumps (rise_db within 50 ms) above a
tracked noise floor, so room echoes, which only decay, don't trigger it. The
onset is located to about a millisecond and the direction is taken from the
--window ms starting 1 ms before it: the direct sound, before most echoes.
Times printed are stream times (sample index / rate), not PC clock times.
See tools/doa_compare.py for other methods.
"""
import argparse
import base64
import collections
import glob
import json
import os
import socket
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
MAGIC_ERR = 0xA5EE                 # firmware: ADC FIFO overflow, stream stopped
PAIRS = [(0, 1), (0, 2), (1, 2)]
MIC_RADIUS = 0.1502                # upper deck, m to the MEMS (see the module doc)
MIC_DEG = (330.0, 210.0, 90.0)     # upper deck, deck frame (CCW from +x), order A0, A1, A2
CAMERA_DEG = 270.0                 # the camera looks along -y
FEATHER_VID = 0x239A               # Adafruit
ADC_MAX = 4095
RECORDINGS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "recordings")


def mic_positions(radius, mic_deg):
    a = np.deg2rad(np.asarray(mic_deg, float))
    return radius * np.stack([np.cos(a), np.sin(a)], 1)                 # (3, 2)


def arrival_times(pos, u, range_m=None):
    """Arrival time at each mic relative to the array centre, for sources in
    directions u (G, 2): a plane wave if range_m is 0/None, else a point source
    range_m from the centre (near field)."""
    if not range_m:
        return -(u @ pos.T) / C
    src = range_m * u
    return (np.linalg.norm(src[:, None, :] - pos[None], axis=2) - range_m) / C


class Doa:
    def __init__(self, radius, mic_deg, fs=RATE, nfft=1024, fmin=300.0, fmax=7000.0,
                 ngrid=360, rr_correct=True, beta=0.7, adc_rate=None, range_m=1.0,
                 delays=None, window="hann"):
        self.nfft, self.beta = nfft, beta
        self.win = (np.hanning(nfft) if window == "hann" else np.ones(nfft)).astype(np.float32)
        f = np.fft.rfftfreq(nfft, 1 / fs)
        self.band = (f >= fmin) & (f <= fmax)
        w = 2 * np.pi * f[self.band]
        pos = mic_positions(radius, mic_deg)
        self.grid = np.arange(ngrid) * 360.0 / ngrid
        g = np.deg2rad(self.grid)
        u = np.stack([np.cos(g), np.sin(g)], 1)                          # (G, 2)
        t_arr = arrival_times(pos, u, range_m)                           # (G, 3)
        adc_rate = adc_rate or fs * NCH
        rr = np.arange(3) / adc_rate if rr_correct else np.zeros(3)
        extra = np.zeros(3) if delays is None else np.asarray(delays, float)
        tau = rr[None, :] - t_arr - extra[None, :]   # x_m[n] = s(n/fs + tau_m)
        self.steer = np.stack([np.exp(-1j * np.outer(tau[:, i] - tau[:, j], w))
                               for i, j in PAIRS]).astype(np.complex64)  # (P, G, B)
        self.fs, self.w, self.bins = fs, w, np.flatnonzero(self.band)
        off = rr - extra                              # the part of tau that isn't geometry
        self.pair_off = np.array([off[i] - off[j] for i, j in PAIRS])

    def weights(self, frame, power=False):
        """frame: (3, nfft) samples. Returns (level_dB, W): the PHAT-weighted
        cross-spectrum of each pair over the band, (P, B), each summing to 1 in |.|.
        power=True: (level_dB, W, power per bin (B,), mean over the mics)."""
        x = frame - frame.mean(axis=1, keepdims=True)
        X = np.fft.rfft(x * self.win, axis=1)[:, self.band]
        P = np.mean(np.abs(X) ** 2, axis=0)
        level = 10 * np.log10(np.mean(P) + 1e-12)
        W = np.empty((len(PAIRS), X.shape[1]), np.complex64)
        for p, (i, j) in enumerate(PAIRS):
            cs = X[i] * np.conj(X[j])
            cs = cs / (np.abs(cs) ** self.beta + 1e-12)       # PHAT-beta weighting
            W[p] = cs / (np.abs(cs).sum() + 1e-12)
        return (level, W, P) if power else (level, W)

    def srp(self, W):
        return np.einsum("pgb,pb->g", self.steer, W).real / len(PAIRS)

    def analyze(self, frame):
        """frame: (3, nfft) samples. Returns (level_dB, srp over grid)."""
        level, W = self.weights(frame)
        return level, self.srp(W)

    def gcc(self, W, max_lag, up=4):
        """Each pair's correlation as a function of the geometric arrival-time
        difference d = t_j - t_i (pair (i, j), seconds), on the lags k / (fs * up)
        for |d| <= max_lag: (P, 2K+1). The ADC channel offsets and --cal delays are
        already taken out, so the SRP of any source position, in 2D or 3D, is the
        mean over the pairs of gcc[p] at that position's d (interpolated). This is
        what tools/doa_live.py --map-to sends to the camera overlay."""
        N = self.nfft * up
        K = int(np.ceil(max_lag * self.fs * up))
        Y = np.zeros((len(PAIRS), N // 2 + 1), np.complex128)
        Y[:, self.bins] = W * np.exp(-1j * np.outer(self.pair_off, self.w))
        y = np.fft.irfft(Y, N, axis=1) * (N / 2)
        return y[:, (-np.arange(-K, K + 1)) % N]

    def peak(self, srp):
        """Best direction, refined between grid points (parabola), and its SRP value."""
        n = len(srp)
        k = int(np.argmax(srp))
        a, b, c = srp[(k - 1) % n], srp[k], srp[(k + 1) % n]
        den = a - 2 * b + c
        off = 0.5 * (a - c) / den if den < 0 else 0.0
        return float((self.grid[k] + off * 360.0 / n) % 360), float(b)


def bandpass(x, fs, lo=300.0, hi=7000.0):
    X = np.fft.rfft(x - x.mean(axis=-1, keepdims=True), axis=-1)
    f = np.fft.rfftfreq(x.shape[-1], 1 / fs)
    X[..., (f < lo) | (f > hi)] = 0
    return np.fft.irfft(X, x.shape[-1], axis=-1)


Hit = collections.namedtuple("Hit", "index angle conf snr clipped")


class Detector:
    """Onset detector + direction from the direct sound (see the module doc).

    feed() takes consecutive blocks of samples; each block is analysed in hops.
    rails: per-channel (lo, hi) sample values that mean clipping (live: ADC
    0 and 4095; WAV replay: the file's extremes)."""

    def __init__(self, fs, radius, mics, nfft=1024, hop=256, gate_db=8.0, rise_db=6.0,
                 rise_s=0.05, dead=0.1, window=0.04, pre=0.001, rails=None, **doa_kw):
        self.fs, self.nfft, self.hop = fs, nfft, hop
        self.frame_doa = Doa(radius, mics, fs=fs, nfft=nfft, **doa_kw)
        self.win_n = max(64, int(round(window * fs)))
        self.win_doa = Doa(radius, mics, fs=fs, nfft=1 << int(np.ceil(np.log2(self.win_n))),
                           window="rect", **doa_kw)
        self.grid = self.frame_doa.grid
        self.pre = int(round(pre * fs))
        self.gate, self.rise = gate_db, rise_db
        self.rise_hops = max(1, int(round(rise_s * fs / hop)))
        self.dead = int(dead * fs)
        self.ctx = nfft + 1024                      # samples before a hop kept for locating
        self.keep = self.ctx + self.win_n + nfft + hop
        self.rails = rails
        self.heat = np.zeros_like(self.grid)
        self.tap = None                  # SoundMapSender: gets every hop and hit (--map-to)
        self.reset()

    def reset(self, start=0):
        """Start over (after a gap in the stream): start = index of the next sample."""
        self.buf = np.zeros((NCH, 0), np.float32)
        self.end = start                 # absolute index just after buf
        self.done = start + self.nfft - self.hop   # end of the last analysed hop
        self.floor = None
        self.levels = collections.deque(maxlen=self.rise_hops + 1)
        self.pending = []
        self.last_onset = -10 ** 12

    def feed(self, x):
        """x: (3, n) next samples. Returns (srp of the last hop or None, [Hit, ...])."""
        self.buf = np.concatenate([self.buf, np.asarray(x, np.float32)], axis=1)
        self.end += x.shape[1]
        srp, hits = None, []
        while self.end - self.done >= self.hop:
            self.done += self.hop
            level, W, P = self.frame_doa.weights(self._get(self.done - self.nfft, self.done), True)
            srp = self.frame_doa.srp(W)
            if self.floor is None:
                self.floor = level
            if self.tap:
                self.tap.hop(self.done, level - self.floor, W, self.frame_doa, float(srp.max()),
                             P, self.hop / self.fs)
            loud = level > self.floor + self.gate
            rose = len(self.levels) and level - min(self.levels) >= self.rise
            if loud and rose and self.done - self.last_onset >= self.dead:
                self.pending.append((self.done, level - self.floor))
                self.last_onset = self.done
            self.levels.append(level)
            a = self.hop / self.fs / 2.0  # floor time constants: 2 s when quiet, 60 s when loud
            self.floor += (a / 30 if loud else a) * (level - self.floor)
            self.heat *= 0.5 ** (self.hop / self.fs / 3.0)
            while self.pending and self.end >= self.pending[0][0] + self.win_n:
                hit = self._direction(*self.pending.pop(0))
                if hit:
                    hits.append(hit)
        cut = self.buf.shape[1] - self.keep
        if cut > 0:
            self.buf = self.buf[:, cut:]
        return srp, hits

    def _get(self, a, b):
        i0 = a - (self.end - self.buf.shape[1])
        return self.buf[:, max(i0, 0):b - (self.end - self.buf.shape[1])]

    def _direction(self, E, snr):
        """E: end of the hop where the onset was seen. Locate the onset, then
        estimate the direction from the direct sound."""
        a = max(E - self.ctx, self.end - self.buf.shape[1])
        seg = self._get(a, E + self.win_n)
        y = bandpass(seg, self.fs)
        env = np.convolve(np.abs(y).max(0), np.ones(48) / 48, "same")
        q = E - self.nfft - a                       # where the triggering frame starts
        if q < 48:
            return None
        noise = np.median(env[:q])
        thr = max(5 * noise, 0.05 * env[q:].max())
        rel = np.flatnonzero(env[q:E - a] > thr)
        on = a + q + (int(rel[0]) if len(rel) else self.nfft - self.hop)
        s = self._get(on - self.pre, on - self.pre + self.win_n)
        if s.shape[1] < self.win_n:
            return None
        fr = np.zeros((NCH, self.win_doa.nfft), np.float32)
        fr[:, :self.win_n] = s - s.mean(1, keepdims=True)
        _, W = self.win_doa.weights(fr)
        srp = self.win_doa.srp(W)
        ang, conf = self.win_doa.peak(srp)
        clipped = False
        if self.rails is not None:
            lo, hi = self.rails
            near = (s <= np.asarray(lo).reshape(-1, 1) + 8) | (s >= np.asarray(hi).reshape(-1, 1) - 8)
            clipped = bool((near.sum(axis=1) >= 3).any())
        self.heat += np.clip(srp, 0, None)
        hit = Hit(on, ang, conf, snr, clipped)
        if self.tap:
            self.tap.hit(hit, W, self.win_doa)
        return hit


def find_port(port=None):
    if port:
        return port
    from serial.tools import list_ports
    ports = [p.device for p in list_ports.comports() if p.vid == FEATHER_VID]
    ports = ports or sorted(glob.glob("/dev/cu.usbmodem*"))
    if not ports:
        sys.exit("No board found. Plug in the Feather (and allow the accessory if macOS asks).")
    return ports[0]


def parse_stream_header(line, rate):
    """'A nch rate adc_rate oversample t_first_us' (older firmware: 'A nch rate').
    Returns rate, adc_rate, oversample, t_first (device seconds or None)."""
    p = line.split()
    nch, r = int(p[1]), float(p[2])
    if len(p) >= 6:
        return r, float(p[3]), int(p[4]), float(p[5]) * 1e-6
    return r, r * nch, 1, None


def clock_sync(s, n=30):
    """Ping the board ('t') n times; from the fastest round trip, return
    (rtt s, device clock - host perf_counter s, host time of that ping), or None
    if the firmware doesn't answer (older firmware)."""
    best = None
    for _ in range(n):
        s.reset_input_buffer()
        t0 = time.perf_counter()
        s.write(b"t")
        line = s.readline()
        t1 = time.perf_counter()
        if not line.startswith(b"T "):
            return None
        dev = int(line.split()[1]) * 1e-6
        if best is None or t1 - t0 < best[0]:
            best = (t1 - t0, dev - (t0 + t1) / 2, (t0 + t1) / 2)
    return best


class SerialStream(threading.Thread):
    """Reads the gapless audio stream of firmware/mic_test ('a' command) into a
    ring buffer, in ADC counts (0..4095, averaged over the oversampling). Chunk:
    uint16 0xA55A, uint16 n, uint32 sample index, n samples interleaved A0,A1,A2.
    A jump in the index = samples the board dropped.

    Timestamps: frame k (all channels) was sampled at device time
    t_first + k / rate (+ channel / adc_rate); host_time() maps that onto this
    PC's time.perf_counter() using a clock sync done before streaming."""

    def __init__(self, port, rate=RATE, ring=1 << 19, record=False, oversample=0):
        super().__init__(daemon=True)
        self.port, self.nominal, self.rate = port, rate, float(rate)
        self.oversample_req = oversample
        self.ring = np.zeros((NCH, ring), np.float32)
        self.total = 0               # frames received
        self.contig_from = 0         # first frame after the last gap
        self.next_idx = None
        self.gaps = 0
        self.dropped = 0             # frames lost in gaps
        self.chunks = 0
        self.error = None
        self.recorded = [] if record else None
        self.arrivals = collections.deque(maxlen=50000)  # (host perf_counter, frame after chunk)
        self.adc_rate, self.oversample, self.t_first, self.sync = None, 1, None, None
        self.sync_after = None
        self.lock = threading.Lock()
        self.stop = False

    def _setup(self, s):
        s.write(b"q")
        time.sleep(0.3)
        s.reset_input_buffer()
        # low rate first so any channel count is accepted (same as tools/record.py)
        for cmd in (b"r8000\n", f"c{NCH}\n".encode(), f"d{self.oversample_req}\n".encode(),
                    f"r{self.nominal}\n".encode()):
            s.write(cmd)
            time.sleep(0.1)
        time.sleep(0.2)
        reply = s.read(s.in_waiting).decode(errors="replace")
        if f"# rate {self.nominal} Hz x {NCH} ch" not in reply:
            return ("board didn't accept the settings or runs other firmware: "
                    "flash firmware/mic_test")
        self.sync = clock_sync(s)
        s.reset_input_buffer()
        s.write(b"a")
        t0 = time.time()
        while time.time() - t0 < 3:
            line = s.readline().decode(errors="replace")
            if line.startswith("A "):
                self.rate, self.adc_rate, self.oversample, self.t_first = \
                    parse_stream_header(line, self.nominal)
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
                self._parse(buf, time.perf_counter())
        finally:
            try:                             # back to stats mode for the other tools
                s.write(b"q")
                time.sleep(0.2)
                s.reset_input_buffer()
                self.sync_after = clock_sync(s, 15) if self.sync else None
                s.write(b"s")
            except Exception:
                pass
            s.close()

    def _parse(self, buf, now):
        """Consume all complete chunks at the start of buf (a bytearray, edited in place)."""
        while len(buf) >= 8:
            magic, n, idx = struct.unpack_from("<HHI", buf)
            if magic == MAGIC_ERR:
                self.error = "ADC FIFO overflow on the board: channel order lost, stream stopped"
                break
            if magic != MAGIC or n == 0 or n % NCH:
                del buf[:1]          # lost sync: slide one byte
                continue
            if len(buf) < 8 + 2 * n:
                break
            data = np.frombuffer(bytes(buf[8:8 + 2 * n]), "<u2").reshape(-1, NCH)
            del buf[:8 + 2 * n]
            self._push(idx, n, data.astype(np.float32) / self.oversample)
            self.arrivals.append((now, (idx + n) // NCH))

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

    def read(self, start, end):
        """Frames [start, end) if they are still in the ring and contain no gap, else None."""
        with self.lock:
            if start < self.contig_from or end > self.total or self.total - start > self.ring.shape[1]:
                return None
            idx = np.arange(start, end) % self.ring.shape[1]
            return self.ring[:, idx].copy()

    def latest(self, n, end=None):
        end = self.total if end is None else end
        return self.read(end - n, end)

    def device_time(self, frame, ch=0):
        """Device clock (s) when frame `frame` of channel `ch` was sampled."""
        if self.t_first is None:
            return None
        return self.t_first + frame / self.rate + ch / self.adc_rate

    def host_time(self, frame, ch=0):
        """Host time.perf_counter() (s) when frame `frame` was sampled, +- half the sync round trip."""
        if self.t_first is None or not self.sync:
            return None
        return self.device_time(frame, ch) - self.sync[1]

    def meta(self):
        return {"rate": self.rate, "adc_rate": self.adc_rate, "oversample": self.oversample,
                "channels": NCH, "channel_spacing_us": 1e6 / self.adc_rate,
                "firmware": "firmware/mic_test"}

    def close(self):
        self.stop = True
        self.join(timeout=3)


class NetStream(SerialStream):
    """The same board stream, forwarded over the network by software/mics/pi_forwarder.py
    (the Feather is plugged into the Pi; this runs on the Jetson). The forwarder sends one
    JSON line (rate, adc_rate, oversample, t_first), then the board's raw chunks.

    Listens on tcp `listen_port`, one connection at a time; a new connection continues the
    same ring (the restart shows up as a gap). There is no direct clock sync with the
    board here: host_time() takes the fastest chunk of the last ~25 s as having arrived
    without delay, so its times are late by that minimum Wi-Fi delay (a few ms)."""

    def __init__(self, listen_port, rate=RATE, ring=1 << 19, record=False):
        super().__init__(None, rate, ring, record)
        self.listen_port = listen_port
        self.peer = None
        self.connections = 0
        self.frame_base = 0

    def run(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", self.listen_port))
        srv.listen(1)
        srv.settimeout(0.5)
        while not self.stop and not self.error:
            try:
                conn, addr = srv.accept()
            except socket.timeout:
                continue
            self.peer = addr[0]
            self.connections += 1
            print(f"mic stream from {self.peer}", flush=True)
            try:
                self._serve(conn)
            except (OSError, ValueError) as e:
                print(f"mic stream: {e}", flush=True)
            finally:
                conn.close()
                print(f"mic stream from {self.peer} ended", flush=True)
                self.peer = None
        srv.close()

    def _serve(self, conn):
        conn.settimeout(1.0)
        buf = bytearray()
        while b"\n" not in buf:
            try:
                d = conn.recv(4096)
            except socket.timeout:
                continue
            if not d:
                return
            buf += d
        line, _, rest = bytes(buf).partition(b"\n")
        meta = json.loads(line)
        self.rate = float(meta["rate"])
        self.adc_rate = float(meta["adc_rate"])
        self.oversample = int(meta["oversample"])
        self.t_first = meta.get("t_first")
        with self.lock:
            # The board's frame count starts again at 0 with every stream; the ring's
            # doesn't. device_time() maps ring frames through this base.
            self.frame_base = self.total
            self.arrivals.clear()
        buf = bytearray(rest)
        last = time.monotonic()
        while not self.stop and not self.error:
            try:
                d = conn.recv(65536)
            except socket.timeout:
                # The stream never pauses. If the Pi loses power its connection never
                # closes, and the Pi's reconnect would wait behind it: drop it.
                if time.monotonic() - last > 3.0:
                    raise OSError("no data for 3 s, dropping the connection")
                continue
            if not d:
                return
            last = time.monotonic()
            buf += d
            self._parse(buf, time.perf_counter())

    def wait_ready(self, timeout=None):
        print(f"waiting for the mic stream from the Pi on tcp :{self.listen_port} ...", flush=True)
        while not self.error and self.chunks == 0:
            time.sleep(0.1)
        if self.error:
            sys.exit(self.error)

    def device_time(self, frame, ch=0):
        if self.t_first is None:
            return None
        return self.t_first + (frame - self.frame_base) / self.rate + ch / self.adc_rate

    def host_time(self, frame, ch=0):
        if self.t_first is None or len(self.arrivals) < 20:
            return None
        now = time.perf_counter()
        cache = getattr(self, "_off_cache", None)
        if cache is None or cache[0] != self.frame_base or now - cache[1] > 0.5:
            # scanning ~25 s of arrivals is slow: --map-to asks 25 times a second
            with self.lock:
                arr = np.array(list(self.arrivals)[-30000:])   # (host time, board frame)
            off = np.max(self.t_first + (arr[:, 1] - 1) / self.rate - arr[:, 0])
            self._off_cache = cache = (self.frame_base, now, off)
        return self.device_time(frame, ch) - cache[2]


class TapStream(SerialStream):
    """The 3-mic stream from another doa_live's --tap (--source tap:HOST:PORT), e.g. the
    Jetson's :5702 through `ssh -N -L 5702:127.0.0.1:5702 jetson`, while the Jetson keeps
    running. The tap sends s16 = (ADC counts - 2048) x 16; they are turned back into ADC
    counts here. The tap skips gaps in its own stream without marking them, so those are
    not seen here; a reconnect shows up as a gap. No device clock: host_time() is None."""

    def __init__(self, host, port, rate=RATE, ring=1 << 19, record=False):
        super().__init__(None, rate, ring, record)
        self.host, self.tap_port = host, port
        self.tap_meta = None
        self.connections = 0
        self.idx = 0                 # samples (frames x NCH) received, as the board's index

    def run(self):
        while not self.stop and not self.error:
            try:
                s = socket.create_connection((self.host, self.tap_port), timeout=3)
            except OSError as e:
                print(f"tap {self.host}:{self.tap_port}: {e}, retrying", flush=True)
                time.sleep(2)
                continue
            self.connections += 1
            try:
                self._serve(s)
            except (OSError, ValueError) as e:
                print(f"tap {self.host}:{self.tap_port}: {e}", flush=True)
            finally:
                s.close()
            if not self.stop:
                time.sleep(1)

    def _serve(self, s):
        s.settimeout(3.0)            # the stream never pauses: 3 s quiet = gone, reconnect
        buf = bytearray()
        while b"\n" not in buf:
            d = s.recv(4096)
            if not d:
                return
            buf += d
        line, _, rest = bytes(buf).partition(b"\n")
        meta = json.loads(line)
        if int(meta["channels"]) != NCH or meta.get("format") != "s16le":
            raise ValueError(f"unexpected tap header {meta}")
        self.tap_meta = meta
        self.rate, self.adc_rate = float(meta["rate"]), float(meta["adc_rate"])
        if self.connections > 1:
            self.idx += NCH          # reconnect: a gap
        buf = bytearray(rest)
        fb = 2 * NCH
        while not self.stop and not self.error:
            n = len(buf) // fb
            if n:
                v = np.frombuffer(bytes(buf[:n * fb]), "<i2").reshape(-1, NCH)
                del buf[:n * fb]
                self._push(self.idx, n * NCH, v.astype(np.float32) / 16 + (ADC_MAX + 1) / 2)
                self.idx += n * NCH
                self.arrivals.append((time.perf_counter(), self.idx // NCH))
            d = s.recv(65536)
            if not d:
                return
            buf += d

    def wait_ready(self, timeout=20.0):
        print(f"waiting for the mic stream from tap {self.host}:{self.tap_port} ...", flush=True)
        super().wait_ready(timeout)

    def host_time(self, frame, ch=0):
        return None

    def meta(self):
        m = super().meta()
        m["firmware"] = f"firmware/mic_test via tap {self.host}:{self.tap_port}"
        return m


class AudioTap(threading.Thread):
    """--tap PORT: serves the raw 3-mic stream to any number of TCP clients, e.g.
    software/whisper/record_prompts.py on the laptop, while direction finding and
    Whisper keep running. Each client gets one JSON header line (rate, adc_rate,
    channels, format, mics, radius), then interleaved signed 16-bit samples
    (A0 A1 A2 A0 ...: 12-bit ADC counts, centred and scaled by 16) from the moment
    it connected. Gaps in the mic stream are skipped."""

    def __init__(self, st, port, args):
        super().__init__(daemon=True)
        self.st, self.port, self.args = st, port, args
        self.clients = 0

    def run(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", self.port))
        srv.listen(4)
        print(f"audio tap: raw 3-mic stream on tcp :{self.port}", flush=True)
        while True:
            conn, addr = srv.accept()
            threading.Thread(target=self._serve, args=(conn, addr[0]), daemon=True).start()

    def _serve(self, conn, peer):
        self.clients += 1
        print(f"audio tap: {peer} connected", flush=True)
        st = self.st
        head = {"rate": st.rate, "adc_rate": st.adc_rate, "channels": NCH, "format": "s16le",
                "mics": list(self.args.mics), "radius": self.args.radius}
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.sendall((json.dumps(head) + "\n").encode())
            pos = st.total
            while True:
                end = st.total
                if end - pos > st.ring.shape[1] // 2:           # client too slow: skip ahead
                    pos = end
                if end > pos:
                    x = st.read(pos, end)
                    pos = end
                    if x is not None:
                        v = np.clip((x - (ADC_MAX + 1) / 2) * 16, -32768, 32767)
                        conn.sendall(v.T.astype("<i2").tobytes())
                time.sleep(0.01)
        except OSError:
            pass
        finally:
            conn.close()
            self.clients -= 1
            print(f"audio tap: {peer} left", flush=True)


class PairMvdr:
    """Mask-driven MVDR for two talkers: cancels the other talker with all three mics instead
    of only turning bins down on one mic.

    Per frequency bin it keeps two running spatial covariances (3 x 3), one from the frames
    the mask gives clearly to the target (mask > hi) and one from those clearly the other
    talker's (mask < lo). The undecided bins (silence, aliasing) go into neither, as target
    speech in the other's covariance makes MVDR cancel the target. Weights (Souden's MVDR,
    no steering vector, so a wrong bearing, height or mic mismatch can't cancel the target):
        w = (Phi_o + load I)^-1 Phi_t u_ref / trace((Phi_o + load I)^-1 Phi_t),   y = w^H x
    load = `load` x the mean mic power of all frames (more, `load_low`, below `f_low`: there
    the two talkers look almost alike to the array and cancelling one would mostly amplify
    mic noise). Below `f_min`, and while a bin has seen fewer than `n_min` target frames,
    it passes the reference mic. Covariances average over about `tau_s` (exponential).
    With no other-talker frames yet the weights are a matched filter toward the target.
    The caller resets it when a talker or the deck moves: the covariances belong to
    where the two were."""

    def __init__(self, freqs, hop_s, tau_s=0.8, hi=0.8, lo=0.2, load=0.01, load_low=0.1,
                 f_low=500.0, f_min=200.0, n_min=5.0):
        self.freqs = np.asarray(freqs, float)
        self.a = float(np.exp(-hop_s / tau_s))
        self.hi, self.lo, self.n_min = hi, lo, n_min
        self.load = np.where(self.freqs < f_low, load_low, load).astype(np.float32)
        self.bypass = self.freqs < f_min
        self.eye = np.eye(3, dtype=np.complex64)
        self.reset()

    def reset(self):
        B = len(self.freqs)
        self.S = np.zeros((3, B, 3, 3), np.complex64)   # all frames, target, other
        self.N = np.zeros((3, B), np.float32)

    def process(self, X, m, ref):
        """X: (F, 3, B) STFT frames of the three mics, m: (F, B) target mask in 0..1 (before
        any floor), ref: the mic whose view of the target is kept. Returns (F, B)."""
        a, out = self.a, np.empty((X.shape[0], X.shape[2]), np.complex64)
        for k in range(X.shape[0]):
            x = X[k].T                                                  # (B, 3)
            xx = x[:, :, None] * x.conj()[:, None, :]                   # (B, 3, 3)
            wts = np.stack([np.ones_like(m[k]), m[k] > self.hi, m[k] < self.lo]).astype(np.float32)
            self.S *= a
            self.S += wts[:, :, None, None] * xx[None]
            self.N = a * self.N + wts
            inv_n = 1 / np.maximum(self.N, 1e-6)
            p_all = (self.S[0, :, 0, 0] + self.S[0, :, 1, 1] + self.S[0, :, 2, 2]).real * inv_n[0] / 3
            load = self.load * p_all + 1e-6 * p_all.mean() + 1e-20      # (B,) x mean mic power
            pt = self.S[1] * inv_n[1][:, None, None]
            A = self.S[2] * inv_n[2][:, None, None] + load[:, None, None] * self.eye
            # A^-1 in closed form (adjugate / determinant): batched np.linalg.solve on 3 x 3
            # matrices calls LAPACK once per bin, 4x the CPU of everything else on the Jetson
            c00 = A[:, 1, 1] * A[:, 2, 2] - A[:, 1, 2] * A[:, 2, 1]
            c01 = A[:, 0, 2] * A[:, 2, 1] - A[:, 0, 1] * A[:, 2, 2]
            c02 = A[:, 0, 1] * A[:, 1, 2] - A[:, 0, 2] * A[:, 1, 1]
            c10 = A[:, 1, 2] * A[:, 2, 0] - A[:, 1, 0] * A[:, 2, 2]
            c11 = A[:, 0, 0] * A[:, 2, 2] - A[:, 0, 2] * A[:, 2, 0]
            c12 = A[:, 0, 2] * A[:, 1, 0] - A[:, 0, 0] * A[:, 1, 2]
            c20 = A[:, 1, 0] * A[:, 2, 1] - A[:, 1, 1] * A[:, 2, 0]
            c21 = A[:, 0, 1] * A[:, 2, 0] - A[:, 0, 0] * A[:, 2, 1]
            c22 = A[:, 0, 0] * A[:, 1, 1] - A[:, 0, 1] * A[:, 1, 0]
            adj = np.stack([np.stack([c00, c01, c02], 1), np.stack([c10, c11, c12], 1),
                            np.stack([c20, c21, c22], 1)], 1)           # (B, 3, 3), A^-1 * det
            # w = A^-1 pt u_ref / trace(A^-1 pt): the determinant cancels
            num = (adj * pt[:, None, :, ref]).sum(2)                    # (B, 3)
            tr = (adj * pt.transpose(0, 2, 1)).sum((1, 2))
            w = num / (tr[:, None] + 1e-30)
            y = (w.conj() * x).sum(1)
            beta = np.clip(self.N[1] / self.n_min, 0, 1)
            beta[self.bypass] = 0
            out[k] = beta * y + (1 - beta) * x[:, ref]
        return out


class SpatialFilter:
    """Direction filter for the speech sent to Whisper: keeps what comes from a sector
    around the target bearing, turns everything else down.

    Short-time FFT (nfft samples, hop nfft/2, sqrt-Hann in and out), up to fmax:
      1. For every frequency bin, each mic pair's phase difference is compared with the
         one a direction would give (a source `range_m` from the centre):
         score(d) = sum over the 3 pairs of cos(phase error), so 3 = a perfect fit.
         Inside the sector the directions are on a fine grid (azimuth every 1.5 deg,
         elevation 0-40 deg every 10 deg), everywhere else on a coarse one (every 4 deg,
         elevations 0, 20, 40 deg).
      2. Mask: 1 where the sector fits as well as the best direction anywhere, falling
         to `floor_db` when it fits `tol` worse. Bins whose direction can't be told apart
         (low frequencies, spatial aliasing at the 26 cm spacing) fit the sector as well
         as anything and pass, and the finer sector grid leans the same way: the filter
         only removes what clearly comes from elsewhere. Smoothed over 3 bins and in time.
      3. Base signal, then masked: base="sum" delay-and-sums the three mics toward the
         sector direction that fits the whole spectrum best (smoothed over ~50 ms; this
         also finds the height); base="mic" takes mic `ch` alone.
    Two talkers (`other`: the bearing of a second source next to the target, from the
    camera receiver's sound map): each bin is then also weighed between the two: a soft
    step, 1/(1 + exp(-pair_sharp * (fit in the target's sector - fit in the other's
    sector))), with the other's sector as wide as the target's. "Fits the sector about as
    well as anything" passes nearly every bin when the other talker is 20-40 deg away, as
    their directions fit almost equally; asking "which of the two fits better" doesn't
    (simulated close pairs, software/whisper/separation_bench.py --sim: +0.3 dB SI-SDR for
    the sector alone, about +2 dB with both).
    pair_base="mvdr": while there is a second talker, the mask doesn't go on mic `ch` alone
    but drives PairMvdr (all three mics, the other talker cancelled), and goes on its output
    at `floor`. Reset whenever either bearing moves by more than `mvdr_move` deg (a talker
    or the deck turned). Simulated close pairs: no better than the mask in SI-SDR (see
    software/whisper/separation_bench.py); linear, so possibly kinder to Whisper.
    nfft: 1024 (21 ms) by default. Longer frames separate two voices better in simulation
    (4096: +4.5 instead of +2.6 dB above 300 Hz, 20-40 deg apart), at nfft samples' delay.
    With no target the output is mic `ch` alone through the same transform (same delay:
    output sample i is input sample i, ready nfft samples = 21 ms later at 1024), so
    switching on and off doesn't glitch."""

    def __init__(self, fs, adc_rate, radius, mic_deg, nfft=1024, fmax=8000.0, range_m=1.5,
                 floor_db=-20.0, tol=0.6, ch=0, base="sum", pair_sharp=4.0, pair_base="mask",
                 mvdr_kw=None, mvdr_move=8.0):
        self.N, self.H, self.ch, self.base = nfft, nfft // 2, ch, base
        self.win = np.sqrt(np.hanning(nfft + 1)[:-1]).astype(np.float32)   # periodic
        f = np.fft.rfftfreq(nfft, 1 / fs)
        self.kb = np.flatnonzero((f > 0) & (f <= fmax))
        self.w = (2 * np.pi * f[self.kb]).astype(np.float32)
        a = np.deg2rad(np.asarray(mic_deg, float))
        self.mics = np.stack([radius * np.cos(a), radius * np.sin(a), np.zeros(3)], 1)
        self.rr = np.arange(3) / (adc_rate or fs * NCH)
        self.range_m = range_m
        self.az_c, self.tau_c, self.steer_c = self._grid(np.arange(0, 360, 4.0), (0.0, 20.0, 40.0))
        self.az_f, self.tau_f, self.steer_f = self._grid(np.arange(0, 360, 1.5), np.arange(0, 41, 10.0))
        self.floor = 10 ** (floor_db / 20)
        self.tol = tol
        self.pair_sharp = pair_sharp
        self.fs, self.freqs = fs, f[self.kb]
        self.mvdr, self.mvdr_at = None, None
        self.set_pair_base(pair_base, mvdr_kw)
        self.mvdr_move = mvdr_move
        self.reset()
        self.last_mask = None

    def _grid(self, azs, els):
        az, el = np.meshgrid(np.asarray(azs, float), np.asarray(els, float))
        az, el = az.ravel(), np.deg2rad(el.ravel())
        u = np.stack([np.cos(el) * np.cos(np.deg2rad(az)), np.cos(el) * np.sin(np.deg2rad(az)),
                      np.sin(el)], 1)
        # arrival at each mic relative to the centre (only the differences matter; the
        # common travel time of a few ms would wrap around inside a frame)
        t = (np.linalg.norm(self.range_m * u[:, None, :] - self.mics[None], axis=2) - self.range_m) / C
        tau = self.rr - t                                                       # x_m = s(t + tau_m)
        steer = np.stack([np.exp(-1j * np.outer(tau[:, i] - tau[:, j], self.w))
                          for i, j in PAIRS])                                    # (P, D, B)
        return az, tau, np.ascontiguousarray(steer.transpose(2, 0, 1)).astype(np.complex64)

    def set_pair_base(self, pair_base, mvdr_kw=None):
        """"mask" or "mvdr" (see the class doc); can change between calls of process()."""
        self.pair_base = pair_base
        if pair_base == "mvdr" and self.mvdr is None:
            self.mvdr = PairMvdr(self.freqs, self.H / self.fs, **(mvdr_kw or {}))
        elif pair_base != "mvdr":
            self.mvdr = None
        self.mvdr_at = None

    def reset(self):
        self.inbuf = np.zeros((NCH, 0), np.float32)
        self.ola = np.zeros(self.N, np.float32)
        self.mprev = None
        self.beam_score = None
        self.sector = None
        self.osector = None
        self.mvdr_at = None          # (target, other) bearings the MVDR's covariances belong to
        if getattr(self, "mvdr", None) is not None:
            self.mvdr.reset()

    def _sector(self, deg, half):
        return np.flatnonzero(np.abs((self.az_f - deg + 180) % 360 - 180) <= half)

    def process(self, x, target=None, ch=None, other=None):
        """x: (3, n) samples, centred. target: None or (bearing deg, half width deg).
        ch: the mic to pass through (and, with base="mic", to mask), default self.ch;
        changing it switches between frames, so it crossfades over one frame.
        other: bearing (deg) of a second talker to weigh each bin against, or None.
        Returns the filtered mono samples that are ready (a multiple of nfft/2)."""
        if ch is not None:
            self.ch = ch
        self.inbuf = np.concatenate([self.inbuf, np.asarray(x, np.float32)], axis=1)
        nf = (self.inbuf.shape[1] - self.N) // self.H + 1
        if nf <= 0:
            return np.zeros(0, np.float32)
        idx = np.arange(nf)[:, None] * self.H + np.arange(self.N)[None]
        fr = self.inbuf[:, idx].transpose(1, 0, 2) * self.win                     # (F, 3, N)
        self.inbuf = self.inbuf[:, nf * self.H:]
        X = np.fft.rfft(fr, axis=-1)[..., self.kb].astype(np.complex64)            # (F, 3, B)
        if target is None:
            Y = X[:, self.ch]
            self.mprev = self.last_mask = self.beam_score = None
            if self.mvdr_at is not None:
                self.mvdr.reset()
                self.mvdr_at = None
        else:
            deg, half = target
            sel = self._sector(deg, half)
            if self.sector is None or len(self.sector) != len(sel) or (self.sector != sel).any():
                self.sector, self.steer_s, self.beam_score = sel, self.steer_f[:, :, sel], None
            osel = self._sector(other, half) if other is not None else None
            if osel is not None and len(osel) and (self.osector is None or len(self.osector) != len(osel)
                                                   or (self.osector != osel).any()):
                self.osector, self.steer_o = osel, self.steer_f[:, :, osel]
            W = np.stack([X[:, i] * np.conj(X[:, j]) for i, j in PAIRS], 2)       # (F, B, P)
            W /= np.abs(W) + 1e-12
            Wt = W.transpose(1, 0, 2)                                             # (B, F, P)
            best = np.matmul(Wt, self.steer_c).real.max(2).T                      # (F, B) anywhere
            ins = np.matmul(Wt, self.steer_s).real                                # (B, F, S) sector
            m = np.clip(1 - (best - ins.max(2).T) / self.tol, 0, 1)
            if osel is not None and len(osel):
                oth = np.matmul(Wt, self.steer_o).real.max(2).T                   # (F, B) other's sector
                m = m / (1 + np.exp(-self.pair_sharp * (ins.max(2).T - oth)))
            m = np.concatenate([m[:, :1], m, m[:, -1:]], 1)
            m = (m[:, :-2] + m[:, 1:-1] + m[:, 2:]) / 3                           # over frequency
            bs = ins.sum(0)                                                       # (F, S) whole spectrum
            d = np.empty(nf, int)
            for k in range(nf):                                                   # over time
                if self.mprev is not None:
                    m[k] = np.maximum(m[k], 0.3 * self.mprev)                     # quick on, slower off
                self.mprev = m[k]
                self.beam_score = bs[k] if self.beam_score is None else 0.6 * self.beam_score + 0.4 * bs[k]
                d[k] = sel[int(np.argmax(self.beam_score))]
            pair = osel is not None and len(osel) and self.mvdr is not None
            if pair:
                at = self.mvdr_at
                if at is None or max(abs((deg - at[0] + 180) % 360 - 180),
                                     abs((other - at[1] + 180) % 360 - 180)) > self.mvdr_move:
                    self.mvdr.reset()
                    self.mvdr_at = (deg, other)
                B = self.mvdr.process(X, m, self.ch)
            elif self.mvdr_at is not None:
                self.mvdr.reset()
                self.mvdr_at = None
            m = self.floor + (1 - self.floor) * m
            if pair:
                Y = B * m
            else:
                align = np.exp(-1j * self.w[None, None, :] * self.tau_f[d][:, :, None])  # (F, 3, B)
                Y = ((X * align).mean(1) if self.base == "sum" else X[:, self.ch]) * m
            self.last_mask, self.last_beam = m, d
        full = np.zeros((len(Y), self.N // 2 + 1), np.complex64)
        full[:, self.kb] = Y
        y = np.fft.irfft(full, self.N, axis=-1).astype(np.float32) * self.win      # Hann at hop N/2 sums to 1
        out = np.empty(nf * self.H, np.float32)
        for k in range(nf):
            self.ola += y[k]
            out[k * self.H:(k + 1) * self.H] = self.ola[:self.H]
            self.ola = np.concatenate([self.ola[self.H:], np.zeros(self.H, np.float32)])
        return out


class FilterControl(threading.Thread):
    """--speech-filter PORT: the camera receiver (software/comms/jetson/sound_overlay.py)
    sends the speaking person's bearing here as UDP JSON, about 5 times a second:
    {"enabled": true, "deg": 268.0, "half": 21.0, "other": 297.0,
     "second": {"deg": 297.0, "half": 12.0} or null} (deck frame). target() returns
    (deg, half) while the latest message is under 2 s old, enabled and has a bearing;
    other() the bearing of a second talker next to the target (or None), for
    SpatialFilter's two-talker mode. With slot=2 they give the second talker's stream
    (--speech2-to): "second" as the target, the first talker as the other.
    Optional fields set the speech path's values from the camera page's settings:
    "tol" and "floor_db" (SpatialFilter), "switch_deg" (closest-mic hysteresis),
    "pair_mvdr" (0/1: SpatialFilter pair_base) and "filter_nfft" (its frame length)."""

    def __init__(self, port):
        super().__init__(daemon=True)
        self.port, self.msg, self.t = port, None, 0.0

    def run(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", self.port))
        while True:
            data, _ = sock.recvfrom(4096)
            try:
                self.msg, self.t = json.loads(data), time.monotonic()
            except ValueError:
                pass

    def target(self, slot=1):
        m = self.msg
        if not m or time.monotonic() - self.t > 2.0 or not m.get("enabled") or m.get("deg") is None:
            return None
        if slot == 2:
            sec = m.get("second")
            if not isinstance(sec, dict) or not isinstance(sec.get("deg"), (int, float)):
                return None
            return float(sec["deg"]), float(sec.get("half", 15.0))
        return float(m["deg"]), float(m.get("half", 20.0))

    def other(self, slot=1):
        m = self.msg
        if self.target(slot) is None:
            return None
        if slot == 2:
            return float(m["deg"])
        if not isinstance(m.get("other"), (int, float)):
            return None
        return float(m["other"])

    def params(self):
        m = self.msg
        if not m or time.monotonic() - self.t > 2.0:
            return {}
        return {k: float(m[k]) for k in ("tol", "floor_db", "switch_deg", "pair_mvdr", "filter_nfft")
                if isinstance(m.get(k), (int, float))}


# software/whisper/transcriber.py's stamped stream (STAMPED_MAGIC, STAMPED_HEAD there)
_STAMP_MAGIC = b"KITPCM1\n"
_STAMP = struct.Struct("<qIf")


class SpeechSender(threading.Thread):
    """Sends the speech audio to software/whisper/transcriber.py at the stream rate (48 kHz;
    the transcriber listens with tcp:5701@48000), as its stamped stream (transcriber.py
    STAMPED_MAGIC): signed 16-bit blocks, each with the Jetson monotonic time of its first
    sample, taken from the mics' own clock (host_time), and the bearing it was steered at.
    stamped=False sends plain s16le instead (an older transcriber).

    slot 2 (--speech2-to) is the second talker's stream: it only runs while the camera
    receiver names a second talker (FilterControl "second"), filtered toward them and
    weighed against the first; it starts `lookback_s` back, so the words that made the
    map show them as a second source aren't lost, and stops when they're gone (the
    transcriber then closes the utterance after 0.6 s without audio).

    Mic: ch = "closest" (default) uses the mic nearest the speaker: the bearing of the
    speaking person the camera receiver names (FilterControl), else the last sound onset
    of the last 5 s (note_hit). It changes mic only when another one is at least 20 deg
    closer, and switching crossfades over one 21 ms frame. A number fixes the mic.
    With a FilterControl (--speech-filter) the audio is also filtered by direction while
    the camera receiver names a speaker and the filter is switched on (SpatialFilter).
    Reconnects when the transcriber restarts; gaps in the mic stream are skipped."""

    def __init__(self, st, dest, ch="closest", control=None, args=None, slot=1, stamped=True,
                 lookback_s=3.0):
        super().__init__(daemon=True)
        self.slot, self.stamped, self.lookback_s = slot, stamped, lookback_s
        self.name_ = "speech" if slot == 1 else f"speech {slot}"
        host, port = dest.rsplit(":", 1)
        self.st, self.host, self.port = st, host, int(port)
        # the times are this machine's monotonic clock: only worth sending to a transcriber
        # on the same machine (elsewhere it stamps the arrival, as for plain s16le)
        self.same_clock = host in ("127.0.0.1", "localhost", "::1")
        self.closest = ch == "closest"
        self.ch = 0 if self.closest else int(ch)
        self.mic_deg = list(args.mics)
        self.switch_deg = 20.0       # hysteresis of the closest-mic choice
        self.control = control
        self.hit = None              # (time, bearing) of the last sound onset
        self.filt_args = (st.rate, st.adc_rate, args.radius, args.mics)
        self.filt_kw = dict(floor_db=args.speech_filter_floor, base=args.speech_filter_base)
        self.filt = SpatialFilter(*self.filt_args, ch=self.ch, **self.filt_kw,
                                  nfft=getattr(args, "speech_filter_nfft", 1024),
                                  pair_base=getattr(args, "speech_pair_base", "mask"))
        self.floor_db = args.speech_filter_floor
        # While there is a second talker (both streams running) both filters work harder:
        # each band is weighed more sharply between the two talkers and the rest is turned
        # further down. On two synthetic voices in the simulated room
        # (software/whisper/two_talker_bench.py --tts) that put 0.71 instead of 0.55 of each
        # talker's words into their own transcript 20-40 deg apart. With one talker the
        # gentler filter stays: compare_mics.py found the strict one drops the speaker's words.
        self.pair_floor_db = getattr(args, "speech_pair_floor", -30.0)
        self.pair_sharp = getattr(args, "speech_pair_sharp", 8.0)
        self.connected = False
        self.active = False          # filtering right now
        self.behind_s = 0.0          # audio received but not yet sent to Whisper
        self.cpu_s = 0.0

    def note_hit(self, angle):
        self.hit = (time.monotonic(), float(angle))

    def _bearing(self, target):
        if target is not None:
            return target[0]
        if self.hit and time.monotonic() - self.hit[0] < 5.0:
            return self.hit[1]
        return None

    def _pick_mic(self, bearing):
        if not self.closest or bearing is None:
            return self.ch
        dist = [abs((bearing - a + 180) % 360 - 180) for a in self.mic_deg]
        best = int(np.argmin(dist))
        if best != self.ch and dist[self.ch] - dist[best] >= self.switch_deg:
            if self.slot == 1:
                print(f"speech: mic A{best} (speaker at {bearing:.0f} deg)", flush=True)
            return best
        return self.ch

    def _apply(self, p):
        """Values from the camera page's settings (FilterControl.params). Returns True when
        the filter was rebuilt (a new frame length): its output then starts at the block
        given next, so the caller restarts its output count there."""
        rebuilt = False
        nfft = int(p.get("filter_nfft", self.filt.N))
        if nfft != self.filt.N and nfft in (512, 1024, 2048, 4096, 8192):
            tol = self.filt.tol
            self.filt = SpatialFilter(*self.filt_args, ch=self.ch, **self.filt_kw, nfft=nfft,
                                      pair_base=self.filt.pair_base)
            self.filt.tol = tol
            rebuilt = True
            print(f"{self.name_}: direction filter frame length {nfft}", flush=True)
        if "pair_mvdr" in p:
            pb = "mvdr" if p["pair_mvdr"] >= 0.5 else "mask"
            if pb != self.filt.pair_base:
                self.filt.set_pair_base(pb)
                print(f"{self.name_}: two-talker filter {pb}", flush=True)
        if "tol" in p:
            self.filt.tol = min(max(p["tol"], 0.05), 5.0)
        if "floor_db" in p:
            self.floor_db = min(max(p["floor_db"], -60.0), 0.0)
        if "switch_deg" in p:
            self.switch_deg = min(max(p["switch_deg"], 0.0), 120.0)
        two = self.control is not None and self.control.target(2) is not None
        self.filt.floor = 10 ** ((min(self.floor_db, self.pair_floor_db) if two else self.floor_db) / 20)
        self.filt.pair_sharp = self.pair_sharp if two else 4.0
        return rebuilt

    def _stamp(self, frame):
        """Jetson monotonic_ns when ring frame `frame` was sampled, or 0 (unknown)."""
        if not self.same_clock:
            return 0
        try:
            ht = self.st.host_time(frame)
        except Exception:
            ht = None
        if ht is None:
            return 0
        return time.monotonic_ns() + int((ht - time.perf_counter()) * 1e9)

    def _send(self, s, v, t_ns, deg):
        pcm = np.clip(v, -32768, 32767).astype("<i2").tobytes()
        if self.stamped:
            pcm = _STAMP.pack(int(t_ns), len(v), np.nan if deg is None else float(deg)) + pcm
        s.sendall(pcm)

    def run(self):
        name = self.name_
        while True:
            try:
                s = socket.create_connection((self.host, self.port), timeout=3)
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                time.sleep(2)
                continue
            if self.stamped:
                what = "first talker" if self.slot == 1 else f"talker {self.slot}"
                s.sendall(_STAMP_MAGIC + (json.dumps({"rate": self.st.rate, "slot": self.slot,
                                                      "what": what}) + "\n").encode())
            print(f"{name}: sending {'the closest mic' if self.closest else f'A{self.ch}'} to "
                  f"{self.host}:{self.port}" + (" (direction filter available)" if self.control else "")
                  + (", only while there is a second talker" if self.slot == 2 else ""), flush=True)
            self.connected = True
            pos = self.st.total
            self.filt.reset()
            base = None                  # ring frame of the filter's output sample 0
            n_out = 0
            last_report = time.monotonic()
            try:
                while True:
                    end = self.st.total
                    target = self.control.target(self.slot) if self.control else None
                    if self.slot != 1 and target is None:
                        if self.active:                      # second talker gone: stop sending
                            self.active = False
                            print(f"{name}: off", flush=True)
                        pos, base = end, None
                        self.filt.reset()
                        time.sleep(0.02)
                        continue
                    if self.slot != 1 and not self.active:   # a second talker: start a moment back
                        pos = max(end - int(self.lookback_s * self.st.rate),
                                  end - self.st.ring.shape[1] // 2, 0)
                        base = None
                        self.filt.reset()
                        self.ch = int(np.argmin([abs((target[0] - a + 180) % 360 - 180)
                                                 for a in self.mic_deg]))
                        self.active = True
                        print(f"{name}: on, {target[0]:.0f} +- {target[1]:.0f} deg, from "
                              f"{(end - pos) / self.st.rate:.1f} s back", flush=True)
                    self.behind_s = (end - pos) / self.st.rate
                    if self.behind_s > max(2.0, self.lookback_s + 1.0):   # never let a backlog build up
                        print(f"{name}: {self.behind_s:.1f} s behind, skipping ahead", flush=True)
                        pos, base = end, None
                        self.filt.reset()
                    if time.monotonic() - last_report > 30:
                        last_report = time.monotonic()
                        print(f"{name}: {self.behind_s * 1000:.0f} ms of audio waiting"
                              + f", filter {self.cpu_s / 30 * 100:.0f} % of a core, mic A{self.ch}",
                              flush=True)
                        self.cpu_s = 0.0
                    if end > pos:
                        x = self.st.read(pos, end)
                        if x is None:
                            pos, base = end, None
                            self.filt.reset()
                        else:
                            if base is None:
                                base, n_out = pos, 0
                            start, pos = pos, end
                            x = x - (ADC_MAX + 1) / 2
                            if self.control and self._apply(self.control.params()):
                                base, n_out = start, 0     # new filter: its output starts at x
                            bearing = self._bearing(target)
                            self.ch = self._pick_mic(bearing)
                            if (target is not None) != self.active:
                                self.active = target is not None
                                print(f"{name}: direction filter "
                                      + (f"on, {target[0]:.0f} +- {target[1]:.0f} deg"
                                         if target else "off (plain mic)"), flush=True)
                            other = self.control.other(self.slot) if self.control else None
                            c0 = time.thread_time()
                            v = self.filt.process(x, target, self.ch, other) * 16   # 12 -> 16 bit
                            self.cpu_s += time.thread_time() - c0
                            if len(v):
                                self._send(s, v, self._stamp(base + n_out), bearing)
                                n_out += len(v)
                    time.sleep(0.01)
            except OSError as e:
                print(f"{name}: {e}; reconnecting", flush=True)
            finally:
                self.connected = False
                self.active = False
                s.close()


class SoundMapSender:
    """--map-to: sends the pair correlations (Doa.gcc) to the camera overlay
    (software/comms/jetson/sound_overlay.py), which turns them into a heatmap over the
    picture. One UDP datagram of JSON about every `period` s ("map"), plus one per
    detected sound onset ("hit"), carrying the correlations of its direct sound.

    Each hop of a "map" is weighted so that the direct sound counts and the room's
    reflections don't (measured on a 6-minute room recording: after a sound starts, its
    direction holds for ~10 ms, then reflections pull 20-35 % of the later frames more
    than 30 deg away). weighting="bin" (default) does this per frequency bin:
      - the bin's level above its own noise floor: 0 at +3 dB, 1 from +12 dB;
      - the bin's onset: its level must have risen within the last ~50 ms, 0 at 0 dB,
        1 from +6 dB (direct sound arrives first; decaying tails are mostly reflections).
    Two people talking at once mostly fill different bins at different moments, so each
    keeps their own onsets. weighting="frame" (the earlier rule) weights whole hops by
    the total level, its rise and the hop's coherence (SRP-PHAT peak 0.3..0.5): while one
    voice holds the level up, the other's onsets hardly count as a rise, and a mixed hop is
    less coherent, so the quieter talker was all but dropped (simulated two-talker rooms,
    tools/multi_source_bench.py: the second talker got a fifteenth of the weight).
    "act" is the share of the period's bins that counted (0..1). The mic geometry rides
    along in every message, so --radius / --mics need no change on the receiving side.
    "lag" is how long after the sound the message left, in s."""

    def __init__(self, dest, args, host_time=None, period=0.04, up=4, weighting=None):
        host, port = dest.rsplit(":", 1)
        self.addr = (host, int(port))
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.host_time, self.period, self.up = host_time, period, up
        self.max_lag = 2 * args.radius / C + 50e-6     # whole array + the channel offsets
        self.geom = {"radius": args.radius, "mics": list(args.mics), "range": args.range}
        self.weighting = weighting or getattr(args, "map_weighting", None) or "bin"
        self.sent = 0
        self.levels = collections.deque(maxlen=11)       # ~50 ms of hops (frame weighting)
        self.bin_floor = None                            # per-bin noise floor, dB (bin weighting)
        self.bin_levels = collections.deque(maxlen=11)
        self._reset(None)

    def _reset(self, start):
        self.start, self.acc, self.wsum, self.n, self.snr = start, None, 0.0, 0, -99.0

    def weight(self, snr, coh=None):
        """weighting="frame": how much a whole hop counts (see the class doc)."""
        self.levels.append(snr)
        w = min(max((snr - 3.0) / 9.0, 0.0), 1.0)
        w *= min(max((snr - min(self.levels)) / 6.0, 0.0), 1.0)
        if coh is not None:
            w *= min(max((coh - 0.3) / 0.2, 0.0), 1.0)
        return w

    def bin_weights(self, power, hop_s):
        """weighting="bin": how much each frequency bin of a hop counts (see the class doc).
        power: the hop's power per bin (Doa.weights(..., power=True))."""
        lv = 10 * np.log10(np.asarray(power, float) + 1e-20)
        if self.bin_floor is None or len(self.bin_floor) != len(lv):
            self.bin_floor = lv.copy()
            self.bin_levels.clear()
        self.bin_levels.append(lv)
        low = np.min(self.bin_levels, axis=0)
        w = np.clip((lv - self.bin_floor - 3.0) / 9.0, 0, 1) * np.clip((lv - low) / 6.0, 0, 1)
        # floor time constants as the Detector's: 2 s when quiet, 60 s when loud
        a = hop_s / 2.0
        loud = lv > self.bin_floor + 8.0
        self.bin_floor += np.where(loud, a / 30, a) * (lv - self.bin_floor)
        return w

    def _send(self, kind, index, fields, doa=None, W=None):
        msg = {"v": 1, "type": kind, "idx": int(index), "geom": self.geom, **fields}
        ht = self.host_time(index) if self.host_time else None
        msg["lag"] = round(time.perf_counter() - ht, 4) if ht is not None else None
        if W is not None:
            g = doa.gcc(W, self.max_lag, self.up).astype("<f2")
            msg.update(fs=float(doa.fs), up=self.up, k=(g.shape[1] - 1) // 2,
                       gcc=base64.b64encode(g.tobytes()).decode())
        try:
            self.sock.sendto(json.dumps(msg, separators=(",", ":")).encode(), self.addr)
            self.sent += 1
        except OSError:
            pass

    def hop(self, index, snr, W, doa, coh=None, power=None, hop_s=None):
        """One analysed hop: its level above the floor (dB), PHAT-weighted cross-spectra W
        (P, B), coherence (SRP-PHAT peak) and power per bin (for weighting="bin")."""
        if self.start is None or index < self.start:
            self._reset(index)
        if self.weighting == "bin" and power is not None:
            wb = self.bin_weights(power, hop_s or 256 / doa.fs)
            mag = np.abs(W).sum(0)
            w = float((wb * mag).sum() / max(float(mag.sum()), 1e-12))
            Ww = W * wb[None, :].astype(np.float32)
        else:
            w = self.weight(snr, coh)
            Ww = w * W
        self.acc = Ww if self.acc is None else self.acc + Ww
        self.wsum += w
        self.n += 1
        self.snr = max(self.snr, snr)
        if index - self.start >= self.period * doa.fs:
            fields = {"act": round(float(self.wsum) / self.n, 3), "snr": round(float(self.snr), 1),
                      "weighting": self.weighting}
            self._send("map", index, fields, doa, self.acc / self.wsum if self.wsum > 0 else None)
            self._reset(index)

    def hit(self, hit, W, doa):
        self._send("hit", hit.index, {"angle": round(float(hit.angle), 1), "conf": round(float(hit.conf), 3),
                                      "snr": round(float(hit.snr), 1), "clipped": bool(hit.clipped)},
                   doa, W)


def write_wav(path, data, rate):
    """data (N, 3) 12-bit counts -> 16-bit WAV, DC removed (as tools/record.py).
    Scaled x8, not x16: with the DC removed a sample can be up to 4095 counts
    from the mean (the mics rest near 1900, not mid-scale), and x8 keeps that
    inside 16 bits, so only the ADC itself can clip."""
    x = data.astype(np.float32)
    pcm = np.clip(np.round((x - x.mean(axis=0)) * 8), -32768, 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(pcm.shape[1])
        w.setsampwidth(2)
        w.setframerate(int(round(rate)))
        w.writeframes(np.ascontiguousarray(pcm).tobytes())


def meta_path(path):
    return os.path.splitext(path)[0] + ".json"


def write_meta(path, meta):
    with open(meta_path(path), "w") as f:
        json.dump(meta, f, indent=1)


def read_meta(path, fs):
    """The recording's .json if there is one, else what the older firmware
    did: one ADC conversion per sample, so channels 1/(3*fs) apart."""
    meta = {"rate": fs, "adc_rate": fs * NCH, "oversample": 1}
    try:
        with open(meta_path(path)) as f:
            meta.update(json.load(f))
    except FileNotFoundError:
        pass
    return meta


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
    write_wav(path, data, stream.nominal)
    write_meta(path, stream.meta())
    print(f"saved {len(data) / stream.rate:.1f} s to {os.path.relpath(path)} (+ .json)"
          + (f" ({stream.gaps} gaps filled with silence)" if stream.gaps else ""))


def load_cal(path):
    """Calibration JSON from tools/doa_compare.py --save-cal: per-channel delays."""
    if not path:
        return None
    with open(path) as f:
        cal = json.load(f)
    return np.asarray(cal["delays_us"], float) * 1e-6


def parse_mics(s):
    v = [float(x) for x in s.split(",")]
    if len(v) != 3:
        raise argparse.ArgumentTypeError("need 3 angles, e.g. 0,120,240")
    return v


def doa_kwargs(args, adc_rate):
    return dict(fmin=args.fmin, fmax=args.fmax, beta=args.beta, adc_rate=adc_rate,
                range_m=args.range, delays=load_cal(args.cal))


def make_detector(args, fs, adc_rate, rails):
    return Detector(fs, args.radius, args.mics, nfft=args.nfft, hop=args.nfft // 4,
                    gate_db=args.gate, rise_db=args.rise, window=args.window / 1000,
                    rails=rails, **doa_kwargs(args, adc_rate))


def fmt_hit(fs, hit, extra=""):
    return (f"{hit.index / fs:8.3f} s   {hit.angle:6.1f} deg   conf {hit.conf:4.2f}   "
            f"+{hit.snr:4.1f} dB" + ("   CLIPPED" if hit.clipped else "") + extra)


def open_stream(args, record=False):
    """The Feather over USB, (--source tcp:PORT) forwarded from the Pi, or
    (--source tap:HOST:PORT) from another doa_live's --tap."""
    if args.source:
        kind, _, rest = args.source.partition(":")
        host, _, port = rest.rpartition(":")
        if kind == "tcp" and rest.isdigit():
            return NetStream(int(rest), args.rate, record=record)
        if kind == "tap" and port.isdigit():
            return TapStream(host or "127.0.0.1", int(port), args.rate, record=record)
        sys.exit("--source must look like tcp:5800 or tap:127.0.0.1:5702")
    return SerialStream(find_port(args.port), args.rate, record=record,
                        oversample=args.oversample)


def cmd_check(args):
    st = open_stream(args)
    st.start()
    st.wait_ready()
    time.sleep(args.seconds or 5.0)
    x = st.latest(int(st.rate))
    st.close()
    print(f"firmware: {st.rate:.3f} Hz per channel, ADC {st.adc_rate / 1000:.1f} kS/s, "
          f"{st.oversample} conversions averaged per sample")
    print(f"channel timing: A1 {1e6 / st.adc_rate:.2f} us and A2 {2e6 / st.adc_rate:.2f} us "
          f"after A0 (fixed, corrected in the model)")
    print(f"chunks {st.chunks}, gaps {st.gaps} ({st.dropped} frames dropped)")
    arr = np.array(list(st.arrivals)[20:])     # skip the start-up burst
    if len(arr) > 50:
        k = np.polyfit(arr[:, 1], arr[:, 0], 1)
        print(f"sample rate vs PC clock: {1 / k[0]:.2f} Hz "
              f"({(1 / k[0] / st.rate - 1) * 1e6:+.0f} ppm vs the board's own figure)")
    if st.sync and st.t_first is not None and len(arr) > 50:
        rtt, off, th = st.sync
        drift = 0.0
        if st.sync_after:
            drift = (st.sync_after[1] - off) / (st.sync_after[2] - th)
        dev = st.t_first + (arr[:, 1] - 1) / st.rate         # last frame of each chunk
        lat = arr[:, 0] - (dev - off - drift * (arr[:, 0] - th))
        print(f"clock sync: round trip {rtt * 1000:.2f} ms (offset known to +-{rtt * 500:.2f} ms), "
              f"clock drift {drift * 1e6:+.0f} ppm")
        print("latency, newest sample of a chunk -> in this program: "
              f"min {lat.min() * 1000:.2f}  median {np.median(lat) * 1000:.2f}  "
              f"p99 {np.percentile(lat, 99) * 1000:.2f}  max {lat.max() * 1000:.2f} ms")
    else:
        print("no clock sync (older firmware): latency not measured; flash firmware/mic_test")
    if x is None:
        print("no 1 s of contiguous data")
        return
    for k in range(NCH):
        c = x[k]
        warn = ""
        if c.std() < 1 or c.mean() < 50 or c.mean() > ADC_MAX - 50:
            warn = "   <- stuck at a rail or silent: mic disconnected or miswired?"
        print(f"A{k}: mean {c.mean():7.1f} ({c.mean() / ADC_MAX * 3.3:.2f} V)  std {c.std():6.2f}  "
              f"p2p {c.max() - c.min():6.1f}  min {c.min():6.1f}  max {c.max():6.1f}{warn}")


def cmd_live(args):
    st = open_stream(args, record=args.record is not None)
    st.start()
    st.wait_ready()
    speech = None
    if args.speech_to:
        control = None
        if args.speech_filter:
            control = FilterControl(args.speech_filter)
            control.start()
        speech = SpeechSender(st, args.speech_to, args.speech_mic, control, args,
                              stamped=not args.speech_raw)
        speech.start()
        if args.speech2_to:
            if control is None:
                sys.exit("--speech2-to needs --speech-filter (the camera receiver names the talkers)")
            SpeechSender(st, args.speech2_to, args.speech_mic, control, args, slot=2,
                         stamped=not args.speech_raw).start()
    if args.tap:
        AudioTap(st, args.tap, args).start()
    rails = (np.zeros(NCH), np.full(NCH, float(ADC_MAX)))
    det = make_detector(args, st.rate, st.adc_rate, rails)
    if args.map_to:
        det.tap = SoundMapSender(args.map_to, args, st.host_time)
        print(f"sound map: sending to {args.map_to} (camera overlay)")
    hop = det.hop
    done = st.total
    det.reset(done)
    history = []
    print(f"{st.rate:.2f} Hz, ADC {st.adc_rate / 1000:.0f} kS/s (channels "
          f"{1e6 / st.adc_rate:.2f} us apart), x{st.oversample} averaged, "
          f"range {args.range or 'far field'} m")

    plot = None
    if not args.no_plot:
        import matplotlib.pyplot as plt
        fig = plt.figure("Mic direction test")
        ax = fig.add_subplot(projection="polar")
        ax.set_theta_zero_location("N")
        ax.set_theta_direction(1)            # counterclockwise
        ax.set_ylim(0, 1.15)
        ax.set_yticklabels([])
        g = np.deg2rad(np.append(det.grid, det.grid[0]))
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

    t_start = time.time()
    print("listening - clap, snap or talk around the mics (Ctrl+C to stop)")
    try:
        while not args.seconds or time.time() - t_start < args.seconds:
            if st.error:
                print(st.error)
                break
            srp = None
            if st.total - done > st.ring.shape[1] // 2:        # fell far behind: skip ahead
                done = st.total - hop
                det.reset(done)
            while st.total - done >= hop:
                x = st.read(done, done + hop)
                done += hop
                if x is None:                                   # gap in the stream
                    det.reset(done)
                    continue
                s, hits = det.feed(x)
                srp = s if s is not None else srp
                for hit in hits:
                    if speech and hit.conf >= 0.3 and not hit.clipped:
                        speech.note_hit(hit.angle)
                    ht = st.host_time(hit.index)
                    lag = f"   (reported {(time.perf_counter() - ht) * 1000:.0f} ms after the onset)" \
                        if ht is not None and args.verbose else ""
                    history.append((hit.index / st.rate, hit.angle))
                    print(fmt_hit(st.rate, hit, lag))
            if plot:
                plt, fig, ax, g, line_now, line_heat, dots = plot
                if not plt.fignum_exists(fig.number):
                    break
                if srp is not None:
                    s = np.clip(srp, 0, None)
                    line_now.set_ydata(np.append(s, s[0]) / max(s.max(), 1e-6) * 0.5)
                    h = det.heat
                    line_heat.set_ydata(np.append(h, h[0]) / max(h.max(), 1e-6))
                    now = done / st.rate
                    recent = [(t, a) for t, a in history if now - t < 5]
                    if recent:
                        dots.set_offsets([(np.deg2rad(a), 1.0) for _, a in recent])
                    else:
                        dots.set_offsets(np.empty((0, 2)))
                    ax.set_title(f"last: {history[-1][1]:.0f} deg" if history else "")
                plt.pause(0.03)
            else:
                time.sleep(0.005)
    except KeyboardInterrupt:
        pass
    finally:
        st.close()
        print(f"gaps {st.gaps} ({st.dropped} frames dropped)")
        if args.record is not None:
            path = args.record or os.path.join(
                RECORDINGS, datetime.now().strftime("doa_%Y%m%d_%H%M%S.wav"))
            save_recording(path, st)


def replay_hits(args, path):
    x, fs = read_wav(path)
    meta = read_meta(path, fs)
    rails = (x.min(axis=1), x.max(axis=1))
    det = make_detector(args, fs, meta["adc_rate"], rails)
    hits = []
    for a in range(0, x.shape[1], det.hop):
        hits += det.feed(x[:, a:a + det.hop])[1]
    return hits, fs, meta


def cmd_replay(args):
    if args.map_to:
        return replay_to_map(args)
    hits, fs, meta = replay_hits(args, args.replay)
    print(f"{args.replay}: {fs:.0f} Hz, channels {1e6 / meta['adc_rate']:.2f} us apart, "
          f"radius {args.radius} m, mics {args.mics}, range {args.range or 'far field'} m")
    for hit in hits:
        print(fmt_hit(fs, hit))


def replay_to_map(args):
    """--replay FILE --map-to HOST:PORT: play a recording to the camera overlay in real
    time (to try the heatmap without the mics), printing the hits as they come."""
    x, fs = read_wav(args.replay)
    meta = read_meta(args.replay, fs)
    det = make_detector(args, fs, meta["adc_rate"], (x.min(axis=1), x.max(axis=1)))
    det.tap = SoundMapSender(args.map_to, args)
    print(f"{args.replay}: playing to {args.map_to} in real time (Ctrl+C to stop)")
    t0 = time.perf_counter()
    try:
        for a in range(0, x.shape[1], det.hop):
            ahead = a / fs - (time.perf_counter() - t0)
            if ahead > 0:
                time.sleep(ahead)
            for hit in det.feed(x[:, a:a + det.hop])[1]:
                print(fmt_hit(fs, hit))
    except KeyboardInterrupt:
        pass
    print(f"{det.tap.sent} messages sent")


def cmd_selftest(args):
    rng = np.random.default_rng(1)
    fs, N = float(args.rate), 1 << 15
    f = np.fft.rfftfreq(N, 1 / fs)
    w = 2 * np.pi * f
    pos = mic_positions(args.radius, args.mics)
    adc_rate = fs * NCH * 3                      # the oversampling firmware
    rr = np.arange(3) / adc_rate

    def errors(doa, dist):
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
            x += 0.05 * rng.standard_normal(x.shape)            # mic + ADC noise
            _, srp = doa.analyze(x[:, 8192:8192 + args.nfft])
            est = doa.peak(srp)[0]
            errs.append(abs((est - true + 180) % 360 - 180))
        return np.array(errs)

    kw = dict(fs=fs, nfft=args.nfft, fmin=args.fmin, fmax=args.fmax, beta=args.beta,
              adc_rate=adc_rate)
    print(f"simulated broadband sources, radius {args.radius} m, 24 directions, low noise;"
          f" mean / max error in deg")
    models = [("far field", Doa(args.radius, args.mics, range_m=0, **kw)),
              (f"near field, {args.range or 1.0:g} m", Doa(args.radius, args.mics,
                                                           range_m=args.range or 1.0, **kw)),
              ("no channel-offset correction", Doa(args.radius, args.mics, range_m=args.range or 1.0,
                                                   rr_correct=False, **kw))]
    dists = (0.3, 0.5, 1.0, 2.0, 3.0)
    print(f"{'model / source at':30s}" + "".join(f"{f'{d:g} m':>13s}" for d in dists))
    for name, doa in models:
        cells = "".join(f"{f'{e.mean():.1f} / {e.max():.1f}':>13s}" for e in (errors(doa, d) for d in dists))
        print(f"{name:30s}{cells}")
    print("(range from the wavefront: at 1 m vs 1.5 m the delays differ by ~0.1 sample at this\n"
          " radius, below the timing noise of real claps, so the range is assumed, not measured)")


def add_common_args(p):
    """Stream and direction-finding options, shared with tools/sound_map.py."""
    p.add_argument("--port", help="serial port (default: auto)")
    p.add_argument("--source", metavar="tcp:PORT",
                   help="take the stream from the network instead: tcp:PORT listens for "
                        "software/mics/pi_forwarder.py, tap:HOST:PORT reads another doa_live's --tap "
                        "(the Jetson's: ssh -N -L 5702:127.0.0.1:5702 jetson, then tap:127.0.0.1:5702)")
    p.add_argument("--rate", type=int, default=RATE, help="per channel, Hz")
    p.add_argument("--oversample", type=int, default=0,
                   help="ADC conversions averaged per sample (0 = as many as 500 kS/s allows)")
    p.add_argument("--radius", type=float, default=MIC_RADIUS,
                   help=f"mic radius in m (default: upper deck, {MIC_RADIUS}; old test rig: 0.07)")
    p.add_argument("--mics", type=parse_mics, default=list(MIC_DEG),
                   help="mic angles in deg, CCW, order A0,A1,A2 (default: upper deck, "
                        "330,210,90; old test rig: 0,120,240)")
    p.add_argument("--range", type=float, default=1.0,
                   help="assumed source distance in m for the near-field model (0 = far field)")
    p.add_argument("--cal", metavar="CAL.json", help="per-channel delays (tools/doa_compare.py --save-cal)")
    p.add_argument("--nfft", type=int, default=1024, help="frame length for the level/plot (samples)")
    p.add_argument("--window", type=float, default=40.0,
                   help="ms of sound after the onset used for the direction")
    p.add_argument("--beta", type=float, default=0.7,
                   help="PHAT weighting: 1 = full phase transform, 0 = plain correlation")
    p.add_argument("--fmin", type=float, default=300.0)
    p.add_argument("--fmax", type=float, default=7000.0)
    p.add_argument("--gate", type=float, default=8.0, help="dB above noise floor")
    p.add_argument("--rise", type=float, default=6.0, help="dB rise within 50 ms that counts as an onset")


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    add_common_args(p)
    p.add_argument("--speech-to", metavar="HOST:PORT",
                   help="also send one mic to the Whisper transcriber (e.g. 127.0.0.1:5701)")
    p.add_argument("--speech-mic", default="closest",
                   help="mic for --speech-to: 'closest' to the speaker (default) or 0, 1, 2")
    p.add_argument("--speech2-to", metavar="HOST:PORT",
                   help="the second talker's stream (e.g. 127.0.0.1:5703): sent only while the "
                        "camera receiver names a second talker, filtered toward them; needs "
                        "--speech-filter. The transcriber decodes both (--pair)")
    p.add_argument("--speech-pair-floor", type=float, default=-30.0,
                   help="dB for other directions while there is a second talker (default -30)")
    p.add_argument("--speech-pair-sharp", type=float, default=8.0,
                   help="how sharply each band is weighed between two talkers while both "
                        "streams run (SpatialFilter pair_sharp; default 8, else 4)")
    p.add_argument("--speech-pair-base", choices=("mask", "mvdr"), default="mask",
                   help="while there is a second talker: mask the closest mic (default) or let "
                        "the mask drive an MVDR beamformer that cancels the other talker with all "
                        "three mics (SpatialFilter pair_base, PairMvdr)")
    p.add_argument("--speech-filter-nfft", type=int, default=1024,
                   help="direction filter frame length in samples (default 1024 = 21 ms; 4096 "
                        "separated two talkers better in simulation, at 85 ms delay)")
    p.add_argument("--speech-raw", action="store_true",
                   help="send plain s16le without timestamps and bearings (an older transcriber)")
    p.add_argument("--speech-filter", type=int, metavar="PORT",
                   help="filter the --speech-to audio by direction, steered at the bearing the "
                        "camera receiver sends to this UDP port (e.g. 5901); its page turns it on/off")
    p.add_argument("--speech-filter-base", choices=("sum", "mic"), default="mic",
                   help="what the direction filter masks: the closest mic (default; best in "
                        "software/whisper/compare_mics.py) or all mics steered at the speaker (sum)")
    p.add_argument("--speech-filter-floor", type=float, default=-20.0,
                   help="dB for sound from other directions (default -20)")
    p.add_argument("--tap", type=int, metavar="PORT",
                   help="serve the raw 3-mic stream on this TCP port, e.g. 5702 "
                        "(software/whisper/record_prompts.py records from it)")
    p.add_argument("--map-to", metavar="HOST:PORT",
                   help="send the sound map to the camera overlay (software/comms/jetson/"
                        "sound_overlay.py), e.g. 127.0.0.1:5900; with --replay, plays the file to it")
    p.add_argument("--map-weighting", choices=("bin", "frame"), default="bin",
                   help="--map-to: weight the direct sound per frequency bin (default; keeps a "
                        "second talker) or per whole hop (the earlier rule); see SoundMapSender")
    p.add_argument("--no-plot", action="store_true")
    p.add_argument("--verbose", action="store_true", help="print how long after the onset each hit came")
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
