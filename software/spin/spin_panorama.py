#!/usr/bin/env python3
"""Spinning deck: a sound map of the whole room over a 360 deg camera panorama.

This is the project's original plan (docs/research-rotating-mic-array.md, docs/pipeline.html):
the STS3215 turns the upper deck all the time. Each moment's sound map from the three mics
is turned by the deck's angle when that sound was heard and added up in the room's frame.
The camera's frames are placed by the deck's angle when they were taken, to build a 360 deg
panorama of the room. The page at http://<host>:8082/ draws the sound over the panorama.

    python3 spin_panorama.py --selftest      # offline: simulated room, sound and servo, checks
    python3 spin_panorama.py --sim           # the whole thing simulated, live at :8082 (laptop)
    python3 spin_panorama.py --dry-run       # Jetson: real mics and camera, simulated servo
    python3 spin_panorama.py --invert        # Jetson: spin the deck (this rig needs --invert)

Reused, not rewritten:
  - software/servo/sts3215.py: spins the servo and gives the angle at any instant
    (tracker.angle_at, about 0.1 ms). follow_speaker.py: SimServo for --sim and --dry-run,
    and angle_sender, which tells the camera page's sound overlay (udp :5902) how far the
    deck has turned, so its heatmap stays put while the deck spins.
  - tools/doa_live.py: Detector and SoundMapSender, i.e. the same per-frequency-bin weighting
    and pair correlations the camera overlay gets, run here on the raw stream from the
    kit2026-doa service's audio tap (tcp :5702). The running services need no change.
  - software/comms/jetson/sound_overlay.py: the SRP over a 3D ring (bearing x elevation,
    each bearing keeps its best elevation), peak picking (ring_peaks) and the camera's lens
    model (CameraModel), which maps panorama directions to picture pixels.

How the room map works (one update per ~40 ms map message):
  1. The deck-frame ring: SRP-PHAT from the pair correlations, as in the overlay.
  2. A spot at its peak, as strong as the peak stands above the ring's median, cubed,
     weighted by the message's share of direct sound (act). As in the overlay (spot 4 deg).
  3. The spot is placed at deck bearing + the deck's turn at the moment that audio was
     heard: the middle of the message's audio, from its sample index and the stream's
     clock (see TapAudio).
  4. Everything fades with a half-life of --memory s (8 s, about one turn at 45 deg/s).
  Sources that stay put in the room add up at one bearing. Things tied to the deck smear
  around the circle: the array's ghost directions (above ~660 Hz the 26 cm mic spacing
  aliases) and the servo, which sits on the axis.

The panorama: every frame writes the panorama columns within --strip deg of the picture's
centre, where the lens bends least. Each column is cast into the picture through the lens
model and sampled there, at the frame's deck angle. The panorama is cylindrical: x is the
bearing, y the elevation, with --ppd px per deg.

The deck spins one way for ever. The camera's latency is calibrated automatically: the deck
stands still for --still-start s first (and whenever Stop is pressed), and frames taken
standing still land right whatever the latency. Spinning, a frame stamped e s off lands
speed x e off, so the spinning panorama comes out shifted against the still pictures by
that much. The same check on the sound maps gives the audio's timing error (shown, not
applied). With --reverse, the two directions are compared as well (2 x speed x error).

Bearings on the page are "beta": degrees clockwise from where the camera looked when the
deck started spinning. The room's frame is the deck's frame at the start, so restarting
this program starts a new room frame. Internally bearings are counterclockwise from the
deck's +x axis, as everywhere in this repo: phi = 270 - beta.

Ports: page :8082; audio from doa_live's --tap (tcp :5702) or (--audio udp:PORT) its
--map-to messages; video from the camera receiver's MJPEG (http :8080/stream.mjpg); the
deck's turn to the overlay on udp :5902. Only one program may hold the servo: the page's
"Follow speaker" switch must be off (checked at start).
"""

import argparse
import io
import json
import logging
import math
import os
import signal
import socket
import sys
import threading
import time
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, "..", ".."))
for _d in (HERE, os.path.join(REPO, "software", "comms", "jetson"),
           os.path.join(REPO, "software", "servo"), os.path.join(REPO, "tools"),
           os.path.expanduser("~/kit2026"), os.path.expanduser("~/kit2026/servo"),
           os.path.expanduser("~/kit2026/doa")):
    if os.path.isdir(_d) and _d not in sys.path:
        sys.path.append(_d)

import doa_live as DL           # noqa: E402  Detector, SoundMapSender
import follow_speaker as FSP    # noqa: E402  SimServo, angle_sender
import sound_overlay as SO      # noqa: E402  CameraModel, SoundOverlay (SRP ring), ring_peaks

log = logging.getLogger("spin_panorama")

CAMERA_DECK_DEG = 270.0          # the camera looks along -y of the deck
RING_REF = 0.006                 # sound_overlay's level 1, per 40 ms period
MAX_SPEED = 600.0                # deg/s: sts3215's limit (rated no-load ~638 deg/s at 7.4 V)


def wrap180(d):
    return (d + 180.0) % 360.0 - 180.0


def circ_shift(a, b, max_shift):
    """Circular shift d (bins, refined) with b(x) ~ a(x - d), |d| <= max_shift, along the
    last axis (rows of 2-D inputs are summed), and the normalised correlation there."""
    A, B = np.fft.rfft(a, axis=-1), np.fft.rfft(b, axis=-1)
    xc = np.fft.irfft(np.conj(A) * B, a.shape[-1], axis=-1)
    if xc.ndim == 2:
        xc = xc.sum(0)
    n = len(xc)
    lags = np.arange(n)
    lags = np.where(lags > n // 2, lags - n, lags)
    k = int(np.argmax(np.where(np.abs(lags) <= max_shift, xc, -np.inf)))
    y0, y1, y2 = xc[(k - 1) % n], xc[k], xc[(k + 1) % n]
    den = y0 - 2 * y1 + y2
    frac = 0.5 * (y0 - y2) / den if den < 0 else 0.0
    q = float(y1 / math.sqrt(float((a * a).sum() * (b * b).sum()) + 1e-20))
    return float(lags[k] + frac), q


def turned(ring, d):
    """A 360-bin ring (index = bearing) turned d deg counterclockwise: out[x] = ring[x - d]."""
    src = (np.arange(360) - d) % 360
    return np.interp(src, np.arange(361), np.append(ring, ring[0])).astype(np.float32)


# ------------------------------------------------------------------------------- servo
class Spinner:
    """Owns the servo: spins the deck at `speed` deg/s, one way for ever (the deck has no
    cables to wind up), or reversing every `reverse` deg if that is set. The room's frame
    is the deck's frame when this was made.

    Duck-types what follow_speaker.angle_sender needs (tracker, clock, session, sign, theta),
    so the camera page's sound overlay hears how far the deck has turned."""

    def __init__(self, servo, tracker, speed=45.0, reverse=0.0, sign=1.0, acc=50,
                 clock=time.monotonic_ns, enabled=True):
        self.servo, self.tracker, self.clock = servo, tracker, clock
        self.speed, self.reverse, self.sign, self.acc = float(speed), float(reverse), sign, acc
        self.enabled = enabled
        self.session = 1
        self.dir = 1
        self.cmd = 0.0
        self.turn_from = None
        self.turns = 0                 # reversals so far (with --reverse)
        self._last = 0.0
        self.theta0 = self.theta()
        self.lock = threading.Lock()

    def session_tag(self):
        """Names this servo session for the overlay (newer follow_speaker.angle_sender asks)."""
        return "spin-%d-%d" % (os.getpid(), self.session)

    def theta(self, t_ns=None):
        """The servo's unwrapped angle (deg) at t_ns. Past the tracker's newest sample it
        holds that angle (the tracker only stores changes, and extrapolating would keep a
        stopped deck turning; follow_speaker.Follower.theta does the same)."""
        t = self.clock() if t_ns is None else t_ns
        tr = self.tracker
        latest = tr.latest() if hasattr(tr, "latest") else None
        if latest is not None and t > latest.t_ns + 5_000_000:
            a = latest.angle_deg
        else:
            a = tr.angle_at(t)
        if a is None:
            return self._last
        if t_ns is None:
            self._last = a
        return a

    def deck_turn(self, t_ns=None):
        """How far the deck had turned at t_ns, counterclockwise from above, since the start."""
        return self.sign * (self.theta(t_ns) - self.theta0)

    def rate(self, t_ns, dt=0.05):
        return (self.deck_turn(t_ns) - self.deck_turn(t_ns - int(dt * 1e9))) / dt

    def bucket(self, t_ns, still_s=0.4):
        """What the deck was doing at t_ns, for the timing checks: (key, rate deg/s).
        key 0: standing still from still_s before to still_s after t_ns (as far as known
        yet: past now the angle is held, so a deck that has started moving since counts
        as moving); +1 / -1: turning counterclockwise / clockwise at a steady speed;
        None: speeding up or slowing down."""
        dt = int(still_s * 1e9)
        if abs(self.deck_turn(t_ns + dt) - self.deck_turn(t_ns - dt)) < 0.2:
            return 0, 0.0
        r = self.rate(t_ns)
        r0 = self.rate(t_ns - int(0.3e9))
        # turning steadily, whatever speed it was told (a loaded servo may not reach it)
        if abs(r) > 10.0 and abs(r - r0) < 0.1 * abs(r) + 3.0:
            return (1 if r > 0 else -1), r
        return None, r

    def step(self):
        """Call ~20 times a second: keeps the speed and reverses every `reverse` deg."""
        with self.lock:
            want = self.dir * self.speed if self.enabled else 0.0
            if want and self.reverse > 0:
                th = self.theta()
                if self.turn_from is None:
                    self.turn_from = th
                elif abs(th - self.turn_from) >= self.reverse:
                    self.dir, self.turn_from = -self.dir, th
                    self.turns += 1
                    want = -want
            if not want:
                self.turn_from = None
            if want != self.cmd:
                if want:
                    self.servo.spin(want, acc=self.acc)
                else:
                    self.servo.stop(acc=self.acc)
                self.cmd = want

    def set(self, enabled=None, speed=None):
        with self.lock:
            if enabled is not None:
                self.enabled = bool(enabled)
            if speed is not None:
                self.speed = float(min(max(speed, 0.0), MAX_SPEED))


# ----------------------------------------------------------------------------- the room map
class RoomMap:
    """Sound in the room's frame, from doa_live's map messages (see the module doc)."""

    def __init__(self, half_life=8.0, spot=4.0, gamma=3.0, range_m=1.5, hit_gain=1.5,
                 msgs_per_s=25.0):
        # the overlay's own geometry and SRP code; it neither listens nor draws here
        self.ov = SO.SoundOverlay(port=None, angle_port=None, range_m=range_m, spot=spot, gamma=gamma)
        self.half_life, self.spot, self.gamma, self.hit_gain = half_life, spot, gamma, hit_gain
        self.ring = np.zeros(360, np.float32)            # index = room bearing phi (ccw)
        # for the timing check: the map while still (0) and while turning each way (+1 / -1);
        # each fades only while it is added to, so the still one lasts through the spinning
        self.buckets = {k: np.zeros(360, np.float32) for k in (0, 1, -1)}
        self.b_rate = {0: 0.0, 1: None, -1: None}
        self.b_t = {}
        self.t = None
        self.msgs = 0
        # level 1 on the page: the overlay's, summed over the half-life
        self.ref = RING_REF * msgs_per_s * half_life / math.log(2)
        self.lock = threading.Lock()

    def add(self, msg, t_ns, turn, bucket=None, rate=0.0):
        """One map or hit message. t_ns: when its audio was heard; turn: the deck's turn then."""
        if "gcc" not in msg:
            return
        gain = float(msg.get("act") or 0.0) if msg.get("type") == "map" else self.hit_gain
        with self.lock:
            self.msgs += 1
            if self.t is None:
                self.t = t_ns
            dt = (t_ns - self.t) / 1e9
            if dt > 0:                       # a hit can be a little older than the last map
                a = 0.5 ** (dt / self.half_life)
                self.ring *= a
                self.t = t_ns
            if gain <= 0:
                return
            self.ov._setup(msg["geom"], msg["fs"], msg["up"], msg["k"])
            ring = self.ov._srp(SO._gcc(msg["gcc"]), self.ov.idx_ring).max(0)   # deck frame
            floor = float(np.median(ring))
            if self.spot > 0:
                s = gain * max(float(ring.max()) - floor, 0.0) ** self.gamma
                add = s * SO._bump(np.arange(360), (SO._ring_peak(ring) + turn) % 360.0, self.spot)
            else:
                add = turned(gain * np.clip(ring - floor, 0, None) ** self.gamma, turn)
            self.ring += add
            if bucket is not None:
                last = self.b_t.get(bucket, t_ns)
                if t_ns > last:
                    self.buckets[bucket] *= 0.5 ** ((t_ns - last) / 1e9 / self.half_life)
                self.b_t[bucket] = max(last, t_ns)
                self.buckets[bucket] += add
                if bucket:
                    old = self.b_rate[bucket]
                    self.b_rate[bucket] = rate if old is None else 0.98 * old + 0.02 * rate

    def peaks(self, rel=0.35):
        """[(room bearing phi, share of the strongest)] of the sources, strongest first."""
        with self.lock:
            ring = self.ring.copy()
        if ring.max() < self.ref:
            return []
        return SO.ring_peaks(ring, rel=rel)

    def timing_error(self):
        """(s, quality): how late the audio is stamped, or None. A sound heard e s later than
        stamped lands rate * e further round, so the map while spinning is shifted against
        the map while still (or, after a reversal, against the other direction's)."""
        with self.lock:
            for p, q in ((1, -1), (1, 0), (-1, 0)):
                a, b = self.buckets[p], self.buckets[q]
                wp, wq = self.b_rate[p], self.b_rate[q]
                if wp is not None and wq is not None and min(a.max(), b.max()) >= 0.3 * self.ref:
                    a, b = a.copy(), b.copy()
                    break
            else:
                return None
        d, qual = circ_shift(a - a.mean(), b - b.mean(), 40)
        # placed at phi + w e: pos_q - pos_p = (w_q - w_p) e
        return d / (wq - wp), qual


# ---------------------------------------------------------------------------- the panorama
class Panorama:
    """A cylindrical 360 deg panorama built from the deck camera's frames (see the module doc).
    x: beta + 180 at ppd px per deg (clockwise from the start view); y: elevation, top = el[1]."""

    def __init__(self, ppd=4, el=(-30.0, 45.0), strip=10.0, camera=None, flipped=False, gray_step=3,
                 ref_half=30.0):
        self.ppd, self.el, self.strip, self.flipped = ppd, el, strip, flipped
        self.ref_half = ref_half         # still frames: this much each side counts for the check
        self.camera_cfg = camera
        self.W, self.H = int(360 * ppd), int(round((el[1] - el[0]) * ppd))
        y, x = np.mgrid[0:self.H, 0:self.W]
        self.img = np.where(((x + y) // 6) % 2 == 0, 34, 44).astype(np.uint8)[..., None].repeat(3, 2)
        self.seen = np.zeros(self.W)                     # time (s) each column was last written
        self.el_rows = el[1] - (np.arange(self.H) + 0.5) / ppd
        self.gs = gray_step
        self.frames = 0
        self._cams = {}
        self.last_t = None
        self.lock = threading.Lock()
        self.reset_calibration()

    def reset_calibration(self, keep_still=False):
        """Forget the timing check's pictures: 0 = deck still (exact whatever the latency),
        +1 / -1 = turning counterclockwise / clockwise. After a latency change only the
        turning ones are wrong."""
        rows = len(self.el_rows[::self.gs])
        old = (self.gray[0], self.cov[0]) if keep_still else None
        self.gray = {d: np.zeros((rows, self.W), np.float32) for d in (0, 1, -1)}
        self.cov = {d: np.zeros(self.W, bool) for d in (0, 1, -1)}
        self.cov_rate = {0: 0.0, 1: None, -1: None}
        if old:
            self.gray[0], self.cov[0] = old

    def cam(self, w, h):
        key = round(w / h, 4)
        if key not in self._cams:
            self._cams[key] = SO.CameraModel(self.camera_cfg, w / h)
        return self._cams[key]

    def add(self, rgb, t_ns, turn, bucket=None, rate=0.0, now_s=None):
        """One frame (H, W, 3 RGB, upright unless flipped) taken at t_ns, when the deck had
        turned `turn` deg counterclockwise. bucket: Spinner.bucket's key (0 = still)."""
        h, w = rgb.shape[:2]
        cam = self.cam(w, h)
        beta_c = wrap180(-turn)              # where the picture's centre looks
        half = self.strip / 2
        if bucket == 0:
            half = 50.0                      # standing still: the whole picture is right
        elif self.last_t is not None and rate:  # never leave gaps between frames
            gap = abs(rate) * max(0.0, (t_ns - self.last_t) / 1e9)
            half = min(max(half, 0.6 * gap), 40.0)
        self.last_t = t_ns
        xs = np.arange(math.ceil((beta_c - half + 180) * self.ppd - 0.5),
                       math.floor((beta_c + half + 180) * self.ppd - 0.5) + 1)
        a = (xs + 0.5) / self.ppd - 180.0 - beta_c          # clockwise from the picture's centre
        b = np.radians(CAMERA_DECK_DEG - a)[None, :]
        e = np.radians(self.el_rows)[:, None]
        d = np.stack(np.broadcast_arrays(np.cos(e) * np.cos(b), np.cos(e) * np.sin(b), np.sin(e)), -1)
        u, v, front = cam.project(cam.centre + 20.0 * d)
        if self.flipped:
            u, v = 1 - u, 1 - v
        ok = front & (u >= 0) & (u < 1) & (v >= 0) & (v < 1)
        ix = np.clip((u * w).astype(int), 0, w - 1)
        iy = np.clip((v * h).astype(int), 0, h - 1)
        cols = xs % self.W
        colok = ok.any(0)
        now_s = time.monotonic() if now_s is None else now_s
        with self.lock:
            block = self.img[:, cols]
            block[ok] = rgb[iy[ok], ix[ok]]
            self.img[:, cols] = block
            self.seen[cols[colok]] = now_s
            self.frames += 1
            if bucket is not None:
                # still: only the middle of the picture, where the lens model is surest
                okc = ok & (np.abs(a) <= self.ref_half)[None, :] if bucket == 0 else ok
                g = self.gray[bucket]
                gb = g[:, cols]
                okg = okc[::self.gs]
                gb[okg] = rgb[iy[::self.gs][okg], ix[::self.gs][okg]].mean(-1)
                g[:, cols] = gb
                self.cov[bucket][cols[okc.any(0)]] = True
                if bucket:
                    old = self.cov_rate[bucket]
                    self.cov_rate[bucket] = rate if old is None else 0.95 * old + 0.05 * rate

    def latency_error(self, min_overlap=40.0):
        """(s, quality): how much later than stamped the frames were really taken, or None.
        A frame e s late lands rate * e off: the spinning panorama is shifted against the
        pictures taken while the deck stood still (or, after a reversal, against the other
        direction's). Needs min_overlap deg seen both ways."""
        with self.lock:
            for p, q in ((1, -1), (1, 0), (-1, 0)):
                both = self.cov[p] & self.cov[q]
                if both.sum() >= min_overlap * self.ppd and None not in (self.cov_rate[p], self.cov_rate[q]):
                    break
            else:
                return None
            A, B = self.gray[p].copy(), self.gray[q].copy()
            wp, wm = self.cov_rate[p], self.cov_rate[q]
        m = both & np.roll(both, 1)
        gA = np.where(m, A - np.roll(A, 1, axis=1), 0.0)
        gB = np.where(m, B - np.roll(B, 1, axis=1), 0.0)
        d, qual = circ_shift(gA, gB, int(40 * self.ppd))
        # content lands at beta - w e: pos_q - pos_p = (w_p - w_q) e
        return d / self.ppd / (wp - wm), qual

    def still_ready(self, min_deg=40.0):
        """Has a still frame given the timing check its reference yet?"""
        with self.lock:
            return int(self.cov[0].sum()) >= min_deg * self.ppd

    def jpeg(self, quality=82):
        from PIL import Image
        with self.lock:
            img = self.img.copy()
        buf = io.BytesIO()
        Image.fromarray(img).save(buf, "JPEG", quality=quality)
        return buf.getvalue()

    def age_per_deg(self, now_s=None):
        now_s = time.monotonic() if now_s is None else now_s
        with self.lock:
            seen = self.seen.reshape(360, self.ppd).max(1)
        return np.where(seen > 0, np.minimum(now_s - seen, 999.0), -1.0)

    def fov(self):
        """The picture's left / right edge at the horizon, deg clockwise from its centre."""
        cam = self.cam(4, 3)
        u, v, _ = cam.project(cam.centre + np.array([0.0, -10.0, 0.0]))
        r = cam.rays(np.array([0.0, 1.0]), np.array([float(v), float(v)]))
        b = np.degrees(np.arctan2(r[:, 1], r[:, 0]))
        return [round(float(wrap180(CAMERA_DECK_DEG - x)), 1) for x in b]


# ------------------------------------------------------------------------------ audio in
def doa_args(radius=None, mics=None):
    """doa_live's own defaults, as its command line would give them."""
    p = argparse.ArgumentParser(add_help=False)
    DL.add_common_args(p)
    p.add_argument("--map-weighting", default="bin")
    a = p.parse_args([])
    if radius is not None:
        a.radius = float(radius)
    if mics is not None:
        a.mics = [float(m) for m in mics]
    return a


class MapTap(DL.SoundMapSender):
    """doa_live's SoundMapSender, its messages handed over in this process instead of UDP."""

    def __init__(self, dargs, on_msg):
        super().__init__("127.0.0.1:9", dargs)
        self.sock.close()
        self.sock = self
        self.on_msg = on_msg

    def sendto(self, data, addr):
        self.on_msg(json.loads(data))


class AudioPipe:
    """Raw 3-mic samples -> doa_live's Detector -> map and hit messages -> on_msg(msg, t_ns),
    t_ns being when the middle of the message's audio was heard. time_of(i) gives the time
    of sample i of this stream (Jetson monotonic ns)."""

    def __init__(self, fs, adc_rate, rails, on_msg, time_of, dargs=None):
        self.dargs = dargs or doa_args()
        self.det = DL.make_detector(self.dargs, fs, adc_rate, rails)
        self.det.tap = MapTap(self.dargs, self._msg)
        self.fs, self.on_msg, self.time_of = fs, on_msg, time_of
        hop, nfft = self.det.hop, self.det.nfft
        span = math.ceil(self.det.tap.period * fs / hop) * hop      # one map message's hops
        self.map_back = (span + nfft - hop) / 2                     # samples before idx
        self.hit_fwd = self.det.win_n / 2 - self.det.pre            # samples after the onset
        self.messages = 0

    def feed(self, x):
        self.det.feed(x)

    def _msg(self, m):
        self.messages += 1
        i = m["idx"] - self.map_back if m["type"] == "map" else m["idx"] + self.hit_fwd
        self.on_msg(m, self.time_of(i))


class TapAudio(threading.Thread):
    """The raw stream from doa_live --tap (kit2026-doa serves it on tcp :5702): a JSON line,
    then interleaved s16 A0 A1 A2. The tap carries no timestamps, so the stream's clock is
    fitted from arrivals: sample n was heard at off + n / rate, off being the earliest
    arrival of the last 20 s (as doa_live's NetStream does with the Pi's chunks). That
    leaves the Pi -> Jetson minimum delay, a few ms, which --audio-offset can take out."""

    def __init__(self, host, port, on_msg, stop, clock=time.monotonic_ns):
        super().__init__(daemon=True)
        self.addr, self.on_msg, self.stop, self.clock = (host, port), on_msg, stop, clock
        self.pipe = None
        self.connected = False
        self.off = None

    def run(self):
        while not self.stop.is_set():
            try:
                self._serve()
            except (OSError, ValueError) as e:
                log.warning("audio tap %s:%d: %s", *self.addr, e)
            self.connected = False
            self.stop.wait(2.0)

    def _serve(self):
        s = socket.create_connection(self.addr, timeout=5)
        s.settimeout(2.0)
        buf = b""
        while b"\n" not in buf:
            d = s.recv(4096)
            if not d:
                raise OSError("closed")
            buf += d
        line, _, buf = buf.partition(b"\n")
        head = json.loads(line)
        rate, adc_rate = float(head["rate"]), float(head["adc_rate"])
        dargs = doa_args(head.get("radius"), head.get("mics"))
        rails = (np.full(3, -32768.0), np.full(3, 32752.0))
        arrivals = deque()
        state = {"off": None, "t": 0}

        def time_of(i):
            return int(state["off"] + i / rate * 1e9)

        self.pipe = AudioPipe(rate, adc_rate, rails, self.on_msg, time_of, dargs)
        log.info("audio tap %s:%d: %.0f Hz, mics %s at r = %.1f mm", *self.addr, rate,
                 dargs.mics, dargs.radius * 1000)
        self.connected = True
        n = 0
        while not self.stop.is_set():
            d = s.recv(65536)
            if not d:
                raise OSError("closed")
            t = self.clock()
            buf += d
            k = len(buf) // 6
            if not k:
                continue
            x = np.frombuffer(buf[:k * 6], "<i2").reshape(-1, 3).T.astype(np.float32)
            buf = buf[k * 6:]
            n += k
            arrivals.append((t, n))
            while arrivals and t - arrivals[0][0] > 20e9:
                arrivals.popleft()
            if state["off"] is None or t - state["t"] > 0.5e9:
                arr = np.array(arrivals, float)
                state["off"] = float(np.min(arr[:, 0] - arr[:, 1] / rate * 1e9))
                state["t"] = t
                self.off = state["off"]
            try:
                self.pipe.feed(x)
            except Exception:        # noqa: BLE001  keep listening; the log says what broke
                log.exception("audio processing")


class UdpAudio(threading.Thread):
    """Alternative input: doa_live --map-to 127.0.0.1:PORT sends its map messages here;
    with relay set, each is passed on unchanged (to the camera overlay, :5900)."""

    def __init__(self, port, on_msg, stop, relay=None, clock=time.monotonic_ns):
        super().__init__(daemon=True)
        self.port, self.on_msg, self.stop, self.clock = port, on_msg, stop, clock
        self.relay = None
        if relay:
            h, p = relay.rsplit(":", 1)
            self.relay = (h, int(p))
        self.messages = 0
        self.connected = False

    def run(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("0.0.0.0", self.port))
        s.settimeout(1.0)
        out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)   # relay: its errors stay off s
        log.info("waiting for doa_live --map-to on udp :%d", self.port)
        while not self.stop.is_set():
            try:
                data, _ = s.recvfrom(65536)
            except socket.timeout:
                self.connected = False
                continue
            except OSError:          # Windows reports a relay target's ICMP here; just go on
                continue
            t = self.clock()
            if self.relay:
                try:
                    out.sendto(data, self.relay)
                except OSError:
                    pass
            try:
                m = json.loads(data)
                self.messages += 1
                self.connected = True
                # lag: how long after its last sample the message left (stream's clock)
                back = 0.029 if m.get("type") == "map" else -0.019
                self.on_msg(m, t - int(((m.get("lag") or 0.0) + back) * 1e9))
            except Exception:        # noqa: BLE001  one bad message must not stop the input
                log.exception("bad map message")


# ------------------------------------------------------------------------------ video in
class MjpegVideo(threading.Thread):
    """Frames from the camera receiver's MJPEG view (/stream.mjpg), stamped on arrival; the
    app subtracts the (calibrated) latency. Only the newest frame is decoded."""

    def __init__(self, url, on_frame, stop, max_w=800, clock=time.monotonic_ns):
        super().__init__(daemon=True)
        self.url, self.on_frame, self.stop, self.max_w, self.clock = url, on_frame, stop, max_w, clock
        self.latest = None
        self.cond = threading.Condition()
        self.connected = False
        self.received = 0

    def run(self):
        threading.Thread(target=self._decode, daemon=True).start()
        while not self.stop.is_set():
            try:
                self._read()
            except Exception as e:                    # noqa: BLE001  (network, parsing)
                log.warning("video %s: %s", self.url, e)
            self.connected = False
            self.stop.wait(2.0)

    def _read(self):
        r = urllib.request.urlopen(self.url, timeout=5)
        self.connected = True
        while not self.stop.is_set():
            line = r.readline()
            if not line:
                raise OSError("stream ended")
            if not line.lower().startswith(b"content-length:"):
                continue
            n = int(line.split(b":", 1)[1])
            while r.readline().strip():               # rest of the part's headers
                pass
            data = r.read(n)
            t = self.clock()
            self.received += 1
            with self.cond:
                self.latest = (data, t)
                self.cond.notify()

    def _decode(self):
        from PIL import Image
        while not self.stop.is_set():
            with self.cond:
                self.cond.wait_for(lambda: self.latest is not None or self.stop.is_set(), 1.0)
                item, self.latest = self.latest, None
            if item is None:
                continue
            data, t = item
            try:
                im = Image.open(io.BytesIO(data))
                if im.width > self.max_w:
                    im.draft("RGB", (im.width // 2, im.height // 2))   # JPEG DCT scaling: fast
                rgb = np.asarray(im.convert("RGB"))
            except Exception:                         # noqa: BLE001
                log.exception("bad frame")
                continue
            self.on_frame(rgb, t)


# ------------------------------------------------------------------------------- the app
class App:
    """Glue: stamps audio and video with the deck's turn and feeds the maps."""

    def __init__(self, args, spinner, room, pano, clock=time.monotonic_ns):
        self.a, self.sp, self.room, self.pano, self.clock = args, spinner, room, pano, clock
        self.video_latency = args.video_latency
        self.lat_hist = []
        self.audio_err = None
        self.video_err = None
        self.inputs = {}
        self.fps = deque(maxlen=60)
        self.lock = threading.Lock()

    def on_audio(self, msg, t_ns):
        t = t_ns + int(self.a.audio_offset * 1e9)
        b, r = self.sp.bucket(t)
        self.room.add(msg, t, self.sp.deck_turn(t), b, r)

    def on_frame(self, rgb, t_arrival_ns):
        t = t_arrival_ns - int(self.video_latency * 1e9)
        b, r = self.sp.bucket(t)
        self.pano.add(rgb, t, self.sp.deck_turn(t), b, r, now_s=self.clock() / 1e9)
        self.fps.append(self.clock() / 1e9)

    def calibrate(self):
        """Every few s: the timing errors, spinning against still (see latency_error). The
        video's is taken out (--auto-latency); the audio's is shown only."""
        e = self.pano.latency_error()
        if e is not None:
            err, q = e
            self.video_err = (round(err * 1000, 1), round(q, 2))
            if self.a.auto_latency and q > 0.25 and abs(err) > 0.002:
                new = min(max(self.video_latency + err, 0.0), 1.0)
                log.info("video latency %.0f -> %.0f ms (spinning vs still: %.1f ms off, q %.2f)",
                         self.video_latency * 1000, new * 1000, err * 1000, q)
                self.video_latency = new
                self.pano.reset_calibration(keep_still=True)
        e = self.room.timing_error()
        if e is not None:
            self.audio_err = (round(e[0] * 1000, 1), round(e[1], 2))

    def state(self):
        now = self.clock()
        turn = self.sp.deck_turn(now)
        with self.room.lock:
            ring = self.room.ring.copy()
        ref = max(float(ring.max()), self.room.ref)
        beta = np.arange(360) - 180                     # page column i: beta = i - 180
        phi = (CAMERA_DECK_DEG - beta) % 360
        heat = np.clip(ring[phi.astype(int)] / ref * 255, 0, 255).astype(int)
        f = list(self.fps)
        return {
            "sim": bool(self.a.sim), "dry_run": bool(self.a.dry_run),
            "spinning": self.sp.enabled and self.sp.speed > 0, "speed": self.sp.speed,
            "rate": round(self.sp.rate(now), 1), "reverse": self.sp.reverse, "turns": self.sp.turns,
            "turn": round(turn, 1), "cam_beta": round(wrap180(-turn), 1),
            "heat": heat.tolist(), "level": round(float(ring.max()) / self.room.ref, 2),
            "sources": [{"beta": round(float(wrap180(CAMERA_DECK_DEG - p)), 1), "rel": round(float(r), 2)}
                        for p, r in self.room.peaks()],
            "age": [int(a) for a in self.pano.age_per_deg(now / 1e9)],
            "fov": self.pano.fov(), "ppd": self.pano.ppd, "el": list(self.pano.el),
            "video": {"fps": round((len(f) - 1) / (f[-1] - f[0]), 1) if len(f) > 2 and f[-1] > f[0] else 0,
                      "latency_ms": round(self.video_latency * 1000), "error_ms": self.video_err,
                      "auto": bool(self.a.auto_latency), **self.inputs.get("video", {})},
            "audio": {"messages": self.room.msgs, "error_ms": self.audio_err,
                      "offset_ms": round(self.a.audio_offset * 1000, 1), **self.inputs.get("audio", {})},
        }


PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>KIT2026 spinning deck</title>
<style>
body{margin:0;background:#111;color:#ddd;font:14px system-ui,sans-serif}
header{display:flex;gap:16px;align-items:center;padding:8px 14px;background:#1b1b1b}
header b{font-size:16px;color:#fff} #st{flex:1;color:#aaa}
button{background:#333;color:#eee;border:1px solid #555;border-radius:4px;padding:4px 10px;cursor:pointer}
input{width:56px;background:#222;color:#eee;border:1px solid #555}
#wrap{padding:10px 14px} canvas{width:100%;display:block}
#src{padding:4px 14px;color:#fc6} .sim{color:#f80;font-weight:bold}
</style></head><body>
<header><b>Spinning deck: 360&deg; sound map</b><span id="st">connecting...</span>
<label>speed <input id="spdr" type="range" min="0" max="600" step="15" style="width:160px;vertical-align:middle">
<input id="spd" type="number" min="0" max="600" step="5"> &deg;/s</label>
<button id="go">Spin</button><button id="halt">Stop</button></header>
<div id="wrap"><canvas id="cv"></canvas></div><div id="src"></div>
<script>
const $=id=>document.getElementById(id), cv=$('cv'), ctx=cv.getContext('2d');
let S=null, img=new Image(), imgOk=false, busy=false;
img.onload=()=>{imgOk=true;busy=false}; img.onerror=()=>{busy=false};
function pull(){ if(!busy){busy=true; img.src='/panorama.jpg?t='+Date.now();} }
setInterval(pull,700); pull();
async function poll(){ try{ S=await (await fetch('/state.json')).json(); }catch(e){ S=null; } draw(); }
setInterval(poll,120);
async function post(o){ await fetch('/spin',{method:'POST',body:JSON.stringify(o)}); }
let edited=0;                                   // the box and slider aren't overwritten while in use
function setSpeed(v){ v=Math.max(0,Math.min(600,parseFloat(v)||0)); $('spd').value=v; $('spdr').value=v; edited=Date.now(); post({speed:v}); }
$('spd').onchange=()=>setSpeed($('spd').value); $('spd').oninput=()=>{edited=Date.now();};
$('spdr').oninput=()=>{$('spd').value=$('spdr').value; edited=Date.now();}; $('spdr').onchange=()=>setSpeed($('spdr').value);
$('go').onclick=()=>post({enabled:true,speed:parseFloat($('spd').value)||undefined});
$('halt').onclick=()=>post({enabled:false});
const heatCol=v=>{v=Math.max(0,Math.min(1,v)); const r=Math.min(255,v*3*255), g=Math.max(0,Math.min(255,(v*3-1)*255)),
  b=Math.max(0,(v*3-2)*255); return `rgb(${r|0},${g|0},${b|0})`;};
function draw(){
  const W=cv.clientWidth, top=22, ph=Math.round(W*(S?(S.el[1]-S.el[0])/360:75/360)), strip=26, H=top+ph+strip+20;
  if(cv.width!==W||cv.height!==H){cv.width=W;cv.height=H;}
  ctx.fillStyle='#111'; ctx.fillRect(0,0,W,H);
  const X=b=>((b+180)%360+360)%360/360*W, dx=W/360;
  if(imgOk) ctx.drawImage(img,0,top,W,ph);
  if(!S){ $('st').textContent='no data'; return; }
  if(Date.now()-edited>3000 && document.activeElement!==$('spd')){ $('spd').value=S.speed; $('spdr').value=S.speed; }
  for(let i=0;i<360;i++){ const a=S.age[i];                          // fade what is old
    const t=a<0?0.0:Math.min(0.55,a/Math.max(20,720/Math.max(S.speed,1))*0.55);
    if(t>0){ctx.fillStyle=`rgba(0,0,0,${t})`; ctx.fillRect(i*dx,top,dx+1,ph);} }
  for(let i=0;i<360;i++){ const v=S.heat[i]/255;                      // sound over the picture
    if(v>0.12){ctx.fillStyle=`rgba(255,90,0,${0.55*Math.pow(v,1.5)})`; ctx.fillRect(i*dx,top,dx+1,ph);}
    ctx.fillStyle=heatCol(v); ctx.fillRect(i*dx,top+ph+4,dx+1,strip); }
  ctx.fillStyle='#888'; ctx.font='12px system-ui'; ctx.textAlign='center';   // scale
  for(let b=-180;b<180;b+=30){ const x=X(b); ctx.fillRect(x,top-6,1,6);
    ctx.fillText(b===0?'0 (start view)':(b>0?'+':'')+b+'°',Math.max(30,x),top-9); }
  const cx=X(S.cam_beta);                                              // the camera now
  ctx.setLineDash([6,5]); ctx.strokeStyle='rgba(255,255,255,.7)'; ctx.lineWidth=1.5;
  for(const k of [-W,0,W]){ ctx.strokeRect(X(S.cam_beta+S.fov[0])+k,top+1,(S.fov[1]-S.fov[0])*dx,ph-2); }
  ctx.setLineDash([]); ctx.strokeStyle='#fff'; ctx.lineWidth=2;
  ctx.beginPath(); ctx.moveTo(cx,top); ctx.lineTo(cx,top+ph+strip+4); ctx.stroke();
  const names=[];
  S.sources.forEach((s,k)=>{ const x=X(s.beta); ctx.fillStyle=k?'#fc6':'#ff4';
    ctx.beginPath(); ctx.moveTo(x,top+ph+strip+6); ctx.lineTo(x-7,top+ph+strip+18); ctx.lineTo(x+7,top+ph+strip+18); ctx.fill();
    ctx.strokeStyle=k?'rgba(255,200,100,.8)':'rgba(255,255,80,.95)'; ctx.lineWidth=2;
    ctx.beginPath(); ctx.moveTo(x,top); ctx.lineTo(x,top+ph); ctx.stroke();
    names.push(`${k?'also':'loudest'}: ${s.beta>0?'+':''}${s.beta.toFixed(0)}° (${Math.round(s.rel*100)}%)`); });
  $('src').textContent=names.length?'Sound sources (clockwise from the start view): '+names.join(' · '):'No sound source yet (level '+S.level+')';
  const v=S.video, a=S.audio;
  $('st').innerHTML=(S.sim?'<span class="sim">SIMULATED</span> · ':S.dry_run?'<span class="sim">DRY RUN (servo simulated)</span> · ':'')+
    (S.spinning?`spinning ${S.speed}°/s (now ${S.rate}°/s)`+(S.reverse>0?`, reversals ${S.turns}`:`, ${(Math.abs(S.turn)/360).toFixed(1)} turns`):'stopped')+
    ` · camera ${S.cam_beta>0?'+':''}${S.cam_beta.toFixed(0)}° · video ${v.fps} fps, latency ${v.latency_ms} ms`+
    (v.error_ms?` (check ${v.error_ms[0]} ms)`:'')+` · audio ${a.messages} maps`+
    (a.error_ms?`, timing check ${a.error_ms[0]} ms`:'');
}
window.onresize=draw;
</script></body></html>"""


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, ctype, body):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/":
                self._send(200, "text/html; charset=utf-8", PAGE.encode())
            elif path == "/state.json":
                self._send(200, "application/json", json.dumps(app.state()).encode())
            elif path == "/panorama.jpg":
                self._send(200, "image/jpeg", app.pano.jpeg())
            else:
                self._send(404, "text/plain", b"not found\n")

        def do_POST(self):
            if self.path != "/spin":
                return self._send(404, "text/plain", b"not found\n")
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._send(400, "text/plain", b"bad json\n")
            app.sp.set(body.get("enabled"), body.get("speed"))
            self._send(200, "application/json", json.dumps({"enabled": app.sp.enabled,
                                                            "speed": app.sp.speed}).encode())
    return Handler


# ------------------------------------------------------------------------------ simulation
SIM_SOURCES = [{"kind": "voice", "beta": 40.0, "dist": 1.5, "height": 0.35, "db": 0.0},
               {"kind": "babble", "beta": -110.0, "dist": 2.0, "height": 0.1, "db": -6.0}]


def sim_threads(app, args, stop):
    """--sim: the camera films spin_sim.World and the mics hear SIM_SOURCES, both turning with
    the simulated servo, in real time. The camera's true latency is --sim-latency; the app
    starts from --video-latency and calibrates itself."""
    import spin_sim as sim
    marks = [(s["beta"], s["kind"]) for s in SIM_SOURCES]
    world = sim.World(ppd=8, marks=marks)
    cam = sim.SimCamera(world, SO.CameraModel(None, 4 / 3), 640, 480, flipped=args.flipped)
    t0 = app.clock()
    synth = sim.SpinAudio(SIM_SOURCES, app.sp.deck_turn, t0_ns=t0)
    pipe = AudioPipe(sim.FS, sim.ADC_RATE, None, app.on_audio, lambda i: int(t0 + i / sim.FS * 1e9))
    app.inputs["audio"] = {"source": "simulated"}
    app.inputs["video"] = {"source": "simulated, true latency %d ms" % (args.sim_latency * 1000)}

    def audio():
        n0, n = 0, 480
        while not stop.is_set():
            due = (app.clock() - t0) / 1e9 * sim.FS
            while n0 + n <= due:
                pipe.feed(synth.chunk(n0, n))
                n0 += n
            stop.wait(0.005)

    def video():
        pending = deque()
        nxt = time.monotonic()
        while not stop.is_set():
            t = app.clock()
            pending.append((t + int(args.sim_latency * 1e9), cam.frame(app.sp.deck_turn(t))))
            while pending and pending[0][0] <= app.clock():
                ta, fr = pending.popleft()
                app.on_frame(fr, ta)
            nxt += 1 / 15
            stop.wait(max(0.0, nxt - time.monotonic()))

    for fn in (audio, video):
        threading.Thread(target=fn, daemon=True).start()


def simulate(seconds, speed=45.0, reverse=0.0, sources=None, true_latency=0.12, latency=0.0,
             audio_err=0.0, fps=15, spot=4.0, seed=0, auto=False, frame_wh=(480, 360), still_start=2.0):
    """Offline, as fast as the CPU allows: a simulated servo, room picture and sound on one
    fake clock. Returns (app, world)."""
    import spin_sim as sim
    sources = SIM_SOURCES if sources is None else sources
    clk = [0]
    clock = lambda: clk[0]                                          # noqa: E731
    servo = FSP.SimServo(clock)
    sp = Spinner(servo, servo, speed, reverse, clock=clock, enabled=still_start <= 0)
    args = argparse.Namespace(video_latency=latency, audio_offset=audio_err, auto_latency=auto,
                              sim=True, dry_run=False)
    app = App(args, sp, RoomMap(spot=spot), Panorama(), clock)
    world = sim.World(ppd=8, marks=[(s["beta"], s["kind"]) for s in sources], seed=seed + 1)
    cam = sim.SimCamera(world, SO.CameraModel(None, frame_wh[0] / frame_wh[1]), *frame_wh)
    synth = sim.SpinAudio(sources, sp.deck_turn, seed=seed)
    pipe = AudioPipe(sim.FS, sim.ADC_RATE, None, app.on_audio, lambda i: int(i / sim.FS * 1e9))
    pending = deque()
    step, n = 0.01, 480
    t_frame = 0.0
    for k in range(int(seconds / step)):
        clk[0] = int((k + 1) * step * 1e9)          # the chunk below ends now
        if not sp.enabled and (k + 1) * step >= still_start:
            sp.set(enabled=True)
        sp.step()
        pipe.feed(synth.chunk(k * n, n))
        while t_frame <= (k + 1) * step:
            tf = int(t_frame * 1e9)
            pending.append((tf + int(true_latency * 1e9), cam.frame(sp.deck_turn(tf))))
            t_frame += 1 / fps
        while pending and pending[0][0] <= clk[0]:
            ta, fr = pending.popleft()
            app.on_frame(fr, ta)
        if auto and k % 300 == 299:
            app.calibrate()
    return app, world


def pano_vs_world(pano, world):
    """Bearing error (deg, + = panorama content too far clockwise) of the panorama against
    the true room picture, from the columns' horizontal gradients near the horizon."""
    rows_p = (pano.el_rows > -10) & (pano.el_rows < 30)
    P = pano.img[rows_p].mean(-1).mean(0)
    el_w = world.el[1] - (np.arange(world.H) + 0.5) / world.ppd
    Wd = world.img[(el_w > -10) & (el_w < 30)].mean(-1).mean(0)
    Wd = Wd.reshape(-1, world.ppd // pano.ppd).mean(1)            # to the panorama's ppd
    seen = pano.seen > 0
    m = seen & np.roll(seen, 1)
    gP = np.where(m, P - np.roll(P, 1), 0)
    gW = np.where(m, Wd - np.roll(Wd, 1), 0)
    d, q = circ_shift(gW, gP, 20 * pano.ppd)
    return d / pano.ppd, q


def selftest():
    ok = True

    def check(name, good, detail):
        nonlocal ok
        ok &= bool(good)
        print("%-58s %-4s %s" % (name, "ok" if good else "FAIL", detail))

    # circular shift helper
    a = np.exp(-0.5 * ((np.arange(360) - 100) / 5.0) ** 2)
    d, _ = circ_shift(a, np.roll(a, 7), 30)
    check("circ_shift finds a 7-bin shift", abs(d - 7) < 0.2, "%.2f" % d)
    d, _ = circ_shift(a, np.roll(a, -12), 30)
    check("circ_shift finds a -12-bin shift", abs(d + 12) < 0.2, "%.2f" % d)

    t = time.time()
    app, world = simulate(28.0, true_latency=0.12, latency=0.0)
    pk = app.room.peaks()
    betas = [wrap180(CAMERA_DECK_DEG - p) for p, _ in pk]
    print("  (28 s simulated in %.1f s; sources at %s)" % (time.time() - t, ", ".join("%+.1f" % b for b in betas)))
    for s in SIM_SOURCES:
        err = min((abs(wrap180(b - s["beta"])) for b in betas), default=999)
        check("spinning: %s at %+.0f deg on the room map" % (s["kind"], s["beta"]), err < 4,
              "off by %.1f deg" % err)
    check("spinning: no extra sources", len(pk) <= len(SIM_SOURCES), "%d peaks" % len(pk))
    turn = app.sp.deck_turn()
    check("one way, no reversal: still 2 s, then 45 deg/s", app.sp.turns == 0 and abs(turn - 26 * 45) < 30,
          "turned %.0f deg, %d reversals" % (turn, app.sp.turns))
    e = app.pano.latency_error()
    check("video latency 120 ms, assumed 0: spinning vs still sees it",
          e is not None and abs(e[0] - 0.12) < 0.015,
          "estimate %s" % (None if e is None else "%.1f ms (q %.2f)" % (e[0] * 1000, e[1])))
    e = app.room.timing_error()
    check("audio stamped right: spinning vs still near 0", e is not None and abs(e[0]) < 0.02,
          "estimate %s" % (None if e is None else "%.1f ms (q %.2f)" % (e[0] * 1000, e[1])))

    app, world = simulate(30.0, true_latency=0.12, latency=0.0, auto=True)
    d, q = pano_vs_world(app.pano, world)
    check("auto latency: converges to 120 ms", abs(app.video_latency - 0.12) < 0.01,
          "%.1f ms" % (app.video_latency * 1000))
    check("auto latency: panorama lines up with the room", abs(d) < 0.5, "%.2f deg (q %.2f)" % (d, q))

    app, world = simulate(28.0, true_latency=0.0, latency=0.0, audio_err=0.04)
    e = app.room.timing_error()
    check("audio stamped 40 ms late: spinning vs still sees it", e is not None and abs(e[0] - 0.04) < 0.015,
          "estimate %s" % (None if e is None else "%.1f ms (q %.2f)" % (e[0] * 1000, e[1])))

    app, world = simulate(24.0, reverse=360.0, true_latency=0.12, latency=0.0)
    e = app.pano.latency_error()
    check("--reverse 360 still works: cw vs ccw sees 120 ms", e is not None and abs(e[0] - 0.12) < 0.015,
          "estimate %s, %d reversals" % (None if e is None else "%.1f ms" % (e[0] * 1000), app.sp.turns))

    # ghosts: a 3 kHz tone is far above the array's aliasing limit
    tone = [{"kind": "tone3k", "beta": 60.0, "dist": 1.5, "height": 0.2, "db": 0.0}]
    res = {}
    for name, speed in (("still deck", 0.0), ("spinning", 45.0)):
        app, _ = simulate(24.0, speed=speed, sources=tone, true_latency=0.0)
        ring = app.room.ring
        main = wrap180(CAMERA_DECK_DEG - float(np.argmax(ring)))
        near = np.abs(wrap180(np.arange(360) - (CAMERA_DECK_DEG - 60.0))) <= 15
        ghost = float(ring[~near].max() / max(ring[near].max(), 1e-12))
        res[name] = (main, ghost)
        print("  3 kHz tone at +60, %-10s: strongest %+.0f deg, strongest elsewhere %.2f of the true one"
              % (name, main, ghost))
    m, g = res["spinning"]
    check("3 kHz tone, spinning: found at +60", abs(wrap180(m - 60)) < 4, "%+.1f" % m)
    check("3 kHz tone: ghosts weaker spinning than still", g < res["still deck"][1],
          "%.2f vs %.2f" % (g, res["still deck"][1]))

    print("selftest:", "all ok" if ok else "FAILED")
    return ok


# ------------------------------------------------------------------------------ main
def build_parser():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--selftest", action="store_true", help="offline checks with a simulated deck")
    p.add_argument("--sim", action="store_true", help="servo, camera and mics all simulated (laptop)")
    p.add_argument("--dry-run", action="store_true", help="real mics and camera, simulated servo")
    p.add_argument("--speed", type=float, default=45.0, help="deg/s (default 45)")
    p.add_argument("--reverse", type=float, default=0.0,
                   help="reverse every this many deg (default 0: one way, for ever)")
    p.add_argument("--still-start", type=float, default=2.0,
                   help="s to stand still before spinning (default 2): the timing check's "
                        "reference picture")
    p.add_argument("--invert", action="store_true",
                   help="a growing servo angle turns the deck clockwise (this rig: yes)")
    p.add_argument("--acc", type=int, default=50, help="servo acceleration register (as sts3215)")
    p.add_argument("--servo-port", help="servo port (default: sts3215 finds it)")
    p.add_argument("--audio", default="tap:127.0.0.1:5702",
                   help="tap:HOST:PORT (doa_live --tap, default) or udp:PORT (doa_live --map-to)")
    p.add_argument("--relay", help="with udp:PORT, pass each message on, e.g. 127.0.0.1:5900")
    p.add_argument("--audio-offset", type=float, default=0.0,
                   help="s to add to the audio's time stamps (see the page's timing check)")
    p.add_argument("--video", default="http://127.0.0.1:8080/stream.mjpg",
                   help="MJPEG URL of the camera receiver, or 'none'")
    p.add_argument("--video-latency", type=float, default=0.10,
                   help="s from capture to arrival here, to start with (default 0.10)")
    p.add_argument("--no-auto-latency", dest="auto_latency", action="store_false",
                   help="keep --video-latency instead of calibrating it (spinning vs still)")
    p.add_argument("--sim-latency", type=float, default=0.12, help="--sim: the camera's true latency")
    p.add_argument("--flipped", action="store_true", help="the picture arrives upside down")
    p.add_argument("--memory", type=float, default=8.0, help="room map half-life, s (default 8)")
    p.add_argument("--spot", type=float, default=4.0, help="spot width, deg (0 = whole lobes)")
    p.add_argument("--ppd", type=int, default=4, help="panorama px per deg (default 4)")
    p.add_argument("--strip", type=float, default=10.0, help="panorama strip per frame, deg")
    p.add_argument("--http-port", type=int, default=8082)
    p.add_argument("--angle-to", default="127.0.0.1:5902",
                   help="send the deck's turn to the camera overlay ('' = off; off with --sim)")
    p.add_argument("--follow-url", default="http://127.0.0.1:8080/follow.json",
                   help="checked at start: the follower must not hold the servo ('' = skip)")
    p.add_argument("--save", nargs="?", const="", metavar="PREFIX",
                   help="on exit save the panorama (.jpg) and room map (.json); default "
                        "recordings/spin_<time>")
    return p


def open_servo(args, clock):
    if args.sim or args.dry_run:
        s = FSP.SimServo(clock)
        return s, s
    from sts3215 import STS3215
    servo = STS3215.open(args.servo_port)
    tracker = servo.track()
    if tracker.wait(2.0) is None:
        servo.close()
        sys.exit("servo: no angle from the tracker")
    return servo, tracker


def follower_busy(url):
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            st = json.loads(r.read())
    except Exception:                                  # noqa: BLE001  (receiver not running)
        return None
    if st.get("running") and st.get("active"):
        return ("follow_speaker.py holds the servo (the camera page's 'Follow speaker' switch "
                "is on): switch it off first")
    if st.get("enabled"):
        # The switch is on, but no follower holds the servo (its service is stopped). Turn
        # the switch off, so a follower that starts later doesn't take the servo from us.
        try:
            req = urllib.request.Request(url.rsplit("/", 1)[0] + "/follow",
                                         json.dumps({"enabled": False}).encode(),
                                         {"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=2).close()
            log.info("turned the camera page's 'Follow speaker' switch off (no follower was running)")
        except Exception as e:                         # noqa: BLE001
            return "the 'Follow speaker' switch is on and couldn't be turned off (%s)" % e
    return None


def save(app, prefix):
    from datetime import datetime
    if not prefix:
        prefix = os.path.join(REPO, "recordings", datetime.now().strftime("spin_%Y%m%d_%H%M%S"))
    os.makedirs(os.path.dirname(os.path.abspath(prefix)), exist_ok=True)
    with open(prefix + ".jpg", "wb") as f:
        f.write(app.pano.jpeg(92))
    st = app.state()
    st["ring_room_phi"] = [round(float(x), 6) for x in app.room.ring]
    with open(prefix + ".json", "w") as f:
        json.dump(st, f, indent=1)
    print("saved %s.jpg and .json" % os.path.relpath(prefix))


def main():
    args = build_parser().parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
    if args.selftest:
        sys.exit(0 if selftest() else 1)
    if args.speed > MAX_SPEED:
        sys.exit("--speed: at most %.0f deg/s (the servo's limit)" % MAX_SPEED)
    if args.speed > 120:
        log.warning("%.0f deg/s: above 120 the frames blur, the sound map smears and the servo gets "
                    "loud; above ~360 at 6.5 V the servo has tripped its overcurrent protection", args.speed)
    clock = time.monotonic_ns
    if not (args.sim or args.dry_run) and args.follow_url:
        busy = follower_busy(args.follow_url)
        if busy:
            sys.exit(busy)
    servo, tracker = open_servo(args, clock)
    stop = threading.Event()
    sp = Spinner(servo, tracker, args.speed, args.reverse, -1.0 if args.invert else 1.0, args.acc, clock,
                 enabled=args.still_start <= 0)
    t_spin = time.monotonic() + args.still_start      # stand still first: the reference picture
    room = RoomMap(half_life=args.memory, spot=args.spot)
    pano = Panorama(ppd=args.ppd, strip=args.strip, flipped=args.flipped)
    app = App(args, sp, room, pano, clock)

    def on_term(signum, frame):
        raise KeyboardInterrupt
    for name in ("SIGTERM", "SIGHUP"):       # systemctl stop / kill; the ssh session dropped
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), on_term)

    if args.sim:
        sim_threads(app, args, stop)
    else:
        kind, _, rest = args.audio.partition(":")
        if kind == "tap":
            host, port = rest.rsplit(":", 1)
            src = TapAudio(host, int(port), app.on_audio, stop)
        elif kind == "udp":
            src = UdpAudio(int(rest), app.on_audio, stop, args.relay)
        else:
            sys.exit("--audio: tap:HOST:PORT or udp:PORT")
        src.start()
        app.inputs["audio"] = {"source": args.audio}
        if args.video != "none":
            MjpegVideo(args.video, app.on_frame, stop).start()
            app.inputs["video"] = {"source": args.video}
        if args.angle_to and not args.dry_run:     # a simulated turn would turn the real heatmap
            threading.Thread(target=FSP.angle_sender, args=(sp, args.angle_to, stop), daemon=True).start()

    srv = ThreadingHTTPServer(("0.0.0.0", args.http_port), make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("page: http://127.0.0.1:%d/  (%s)", args.http_port,
             "simulated" if args.sim else "dry run, servo simulated" if args.dry_run else "spinning the deck")
    last_cal = time.monotonic()
    try:
        while True:
            # spin once the still reference picture is in (the camera stream can take a
            # few s to come up), or 10 s later without one
            if t_spin is not None and time.monotonic() >= t_spin and (
                    pano.still_ready() or args.video == "none" or time.monotonic() >= t_spin + 10):
                if not pano.still_ready():
                    log.warning("no picture while standing still: the video latency won't calibrate")
                t_spin = None
                if not sp.enabled:
                    sp.set(enabled=True)
                    log.info("spinning at %.0f deg/s, %s", sp.speed,
                             "reversing every %.0f deg" % sp.reverse if sp.reverse > 0 else "one way")
            sp.step()
            if time.monotonic() - last_cal > 3.0:
                last_cal = time.monotonic()
                app.calibrate()
                if not (args.sim or args.dry_run) and args.follow_url:
                    busy = follower_busy(args.follow_url)
                    if busy:               # the follower is about to take the servo port
                        log.error("%s; stopping the servo and leaving it to the follower", busy)
                        break
            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        try:
            servo.stop()
        finally:
            servo.close()
        srv.shutdown()
        log.info("stopped; the servo is stopped")
        if args.save is not None:
            save(app, args.save)


if __name__ == "__main__":
    main()
