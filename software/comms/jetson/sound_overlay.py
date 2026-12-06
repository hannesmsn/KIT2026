#!/usr/bin/env python3
"""Sound heatmap over the camera picture ("acoustic camera").

tools/doa_live.py --map-to HOST:5900 sends, about 25 times a second, each mic pair's
correlation as a function of the arrival-time difference (see Doa.gcc there). For
every cell of a grid over the picture this module takes the cell's ray out of the
camera, puts a source on it --range m away, computes when that sound would reach
each mic, and looks the three pair correlations up at those differences. Their mean
is the SRP-PHAT power for that cell: high where the sound can have come from.
The same is done for a 360 deg ring around the deck (the bar under the picture), so
sounds outside the camera's view show up too.

Geometry (deck frame, mm, from cad/upper-deck/upper_deck.scad; z = 0 is the deck's
underside, the rotation axis is the z axis, the camera looks along -y = 270 deg):
  - Mics: on r = radius at the angles doa_live sends (default r = 150.2 mm at 90, 210,
    330 deg), MEMS at z = 40 (MIC_Z 36 above the 4 mm deck).
  - Camera: Joy-IT RB-CAMERA-JT-V2-120 (IMX219, 1.79 mm lens, 120 deg diagonal).
    The lens sits at the centre of the 6.5 mm lens block, on the board's centre line
    and 8.75 mm below its top edge, which is also the centre of the 4 mounting holes:
    so mounting the board upside down doesn't move the lens. The holes put the lens
    on the axis, 22 mm above the deck top (z = 26); the board's back face is 2 mm in
    front of the axis and the optical centre about 4.5 mm in front of that. The camera
    is pitched up 8 deg (CAM_TILT) about the back face.
  - The camera is mounted upside down; the Pi turns the picture 180 deg
    (camera_sender.py --rotation 180). If the stream's rotation doesn't undo the
    mount, the overlay turns with the picture so it still lines up.

What the heatmap can and can't show: the three mics lie in one horizontal plane, so
the time differences tell the direction around the deck well (about 2 deg) but hardly
the height: a sound 20 deg above the mic plane and one 20 deg below it give the same
differences, and either differs from a sound in the plane by about a sample. So a
sound appears as a vertical band at its bearing, slightly curved by the camera tilt
and the lens, not as a spot. Combine it with the YOLO boxes (the page highlights the
box under the hottest part of the band) to say which object made it.

Lens model: pinhole with one radial distortion term (OpenCV k1). The focal length is
the datasheet's; k1 = -0.07 is chosen so the corners come out between the
datasheet's two claims (120 deg diagonal, under 13.6 % distortion). It gives about
97 x 77 deg for the full-field 4:3 picture. Errors at the picture edges can be a few
degrees; a checkerboard calibration (fx, fy, cx, cy, k1 in a JSON file, --camera)
removes them.
"""

import base64
import collections
import json
import logging
import math
import socket
import threading
import time

import numpy as np

log = logging.getLogger("sound_overlay")

C = 343.0
PAIRS = [(0, 1), (0, 2), (1, 2)]
DEFAULT_PORT = 5900
DEFAULT_ANGLE_PORT = 5902             # the deck's turn, from software/servo/follow_speaker.py
# The ring follow_speaker.py turns the deck by ("follow_ring" in snapshot()): its own
# smoothing and scale, so the page's heatmap settings (tau, ref, gamma, spot) change how the
# map looks but not how the deck follows. Shorter than the heatmap's 0.6 s: the deck reacts
# sooner; the follower smooths the direction it takes from it once more.
FOLLOW_TAU = 0.3                      # s
FOLLOW_REF = 0.006                    # follow_level 1 (the heatmap's default ref)
FOLLOW_GAMMA, FOLLOW_SPOT = 3.0, 4.0

# Camera on the upper deck (mm, deck frame); see the module doc.
CAMERA = {
    "f_mm": 1.79,                # datasheet focal length
    "sensor_px": [3280, 2464],   # IMX219 full field
    "pixel_mm": 0.00112,
    "k1": -0.07,                 # radial distortion, normalised coordinates (OpenCV)
    "pivot_mm": [0.0, -2.0, 26.0],   # lens centre on the board's back face (CAM_Y, DECK_T + CAM_LENS_Z)
    "pupil_mm": 4.5,             # optical centre this far in front of the back face
    "tilt_deg": 8.0,             # CAM_TILT: looks up this much
    "yaw_deg": 270.0,            # looks along -y
    "mount_roll_deg": 180.0,     # board mounted upside down
}
MIC_Z_MM = 40.0
# Everything is taken to be above the mics: the array lies in one plane, so it can't tell a
# sound 20 deg above it from one 20 deg below, and people's heads are above the deck.
RING_EL = np.arange(0, 51, 10)


def _unit(v):
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


class CameraModel:
    """Pixel (u, v in 0..1 of the upright picture) <-> ray in the deck frame."""

    def __init__(self, cfg=None, aspect=4 / 3):
        c = dict(CAMERA, **(cfg or {}))
        self.cfg = c
        sw, sh = c["sensor_px"]
        f_px = c["f_mm"] / c["pixel_mm"]
        # full field, cropped to the stream's aspect (the full-field modes keep the width)
        if aspect >= sw / sh:
            w, h = sw, sw / aspect
        else:
            w, h = sh * aspect, sh
        self.fx = c.get("fx", f_px / w)          # in units of the picture's width / height
        self.fy = c.get("fy", f_px / h)
        self.cx, self.cy = c.get("cx", 0.5), c.get("cy", 0.5)
        self.k1 = c["k1"]
        t, yaw = math.radians(c["tilt_deg"]), math.radians(c["yaw_deg"])
        fwd = np.array([math.cos(yaw) * math.cos(t), math.sin(yaw) * math.cos(t), math.sin(t)])
        right = np.array([math.sin(yaw), -math.cos(yaw), 0.0])     # yaw 270 -> -x
        down = np.cross(fwd, right)
        self.R = np.stack([right, down, fwd], 1)                     # camera -> deck
        self.centre = np.asarray(c["pivot_mm"], float) / 1000 + c["pupil_mm"] / 1000 * fwd

    def rays(self, u, v):
        """Unit rays in the deck frame for picture coordinates u, v (arrays)."""
        xd, yd = (np.asarray(u) - self.cx) / self.fx, (np.asarray(v) - self.cy) / self.fy
        rd = np.hypot(xd, yd)
        ru = rd.copy()
        for _ in range(30):                       # invert r_d = r_u (1 + k1 r_u^2)
            ru = rd / (1 + self.k1 * ru ** 2)
        s = np.where(rd > 0, ru / np.maximum(rd, 1e-12), 1.0)
        cam = np.stack([xd * s, yd * s, np.ones_like(xd)], -1)
        return _unit(cam @ self.R.T)

    def project(self, p):
        """Deck-frame points (..., 3) in m -> (u, v), and whether each is in front."""
        q = (np.asarray(p, float) - self.centre) @ self.R
        z = q[..., 2]
        xu, yu = q[..., 0] / np.where(z > 0, z, 1), q[..., 1] / np.where(z > 0, z, 1)
        k = 1 + self.k1 * (xu ** 2 + yu ** 2)
        return self.cx + self.fx * xu * k, self.cy + self.fy * yu * k, z > 0


class SoundOverlay:
    """Listens for doa_live's sound maps (UDP) and keeps a smoothed heatmap on a grid
    over the picture plus a 360 deg ring. snapshot() gives what the page draws.

    rotation_fn() returns the stream's rotation in degrees (from the Pi's hello), so the
    map follows the picture; aspect_fn() its width / height."""

    def __init__(self, port=DEFAULT_PORT, range_m=1.5, grid_w=80, tau=0.6, gamma=3.0,
                 ref=0.006, hit_gain=0.1, el_sharp=6.0, spot=4.0, camera=None, rotation_fn=None,
                 aspect_fn=None, angle_port=DEFAULT_ANGLE_PORT, video_t_fn=None, video_extra=0.03):
        self.port, self.range_m, self.grid_w = port, range_m, grid_w
        self.tau, self.gamma, self.ref, self.hit_gain = tau, gamma, ref, hit_gain
        self.el_sharp = el_sharp          # height: power on each column's profile (0 = band)
        self.spot = spot                  # bearing: spot width (sigma, deg) at each period's peak; 0 = lobe
        # the speaking person (speaker_target): heat needed, sector margin and minimum
        self.hot, self.margin, self.min_half = 0.5, 10.0, 15.0
        self.min_cap = 5.0                # narrowest sector when another source is close
        self.pair_deg = 0.0               # another source this close is the filter's "other"; 0 = off
        self.other = None                 # its bearing (speaker_target), or None
        # who the speaking person is, from outside: fn() -> (deck bearing now, half box width
        # deg or None) or None. camera_receiver.py --people sets it to the people service's
        # PeopleService.filter_target; unset, the heat under the person boxes decides.
        self.speaker_fn = None
        # a second talker, for its own speech stream and transcript (talkers())
        self.two_talkers = 0.0            # 0 = off (no second-talker detection or stream)
        self.second_hold = 2.5            # s the second talker is kept without being on the ring
        self.first_hold = 4.0             # s the first keeps its bearing while the second is the loudest
        self.first_hold_one = 1.5         # same with two_talkers off (one stream: hand it on sooner)
        self.second_sep = 15.0            # deg: closer to the first than this is the first's own sound
        self._slot1 = self._slot2 = None  # {"deg", "half", "t"}
        self._cands = collections.deque(maxlen=5)   # recent second-talker candidates (deg or None)
        self.camera_cfg = camera
        self.rotation_fn = rotation_fn or (lambda: 0)
        self.aspect_fn = aspect_fn or (lambda: 4 / 3)
        self._lock = threading.Lock()
        self._key = None
        self.heat = self.ring = None
        self.ring_f = None                # for follow_speaker.py (FOLLOW_TAU)
        self.follow_tau = FOLLOW_TAU
        self.hits = []
        self.last_rx = None
        self.last_lag = None
        self.last_act = 0.0
        self.source = None
        self.messages = 0
        self._last_map_t = None
        self.speaker = None
        self.filter_state = {"enabled": False, "deg": None, "half": None, "other": None,
                             "second": None}
        # the deck's turn (follow_speaker.py --angle-to, see _follow_turn)
        self.angle_port = angle_port
        self._angles = []                 # [(t_ns, deck_deg)] of the newest session
        self._angle_session = None
        self._applied = None              # (session, deck_deg) the heat is aligned to
        self.turned = 0.0                 # total turn applied, deg (for the log)
        # the picture is older than the heat: video_t_fn() gives the newest frame's capture
        # time (Jetson monotonic ns), video_extra s more for getting it to the browser
        self.video_t_fn, self.video_extra = video_t_fn, video_extra
        # where each map period's sound came from, for heard() (whose sentence a Whisper
        # result is): (audio t_ns, peak deg in the deck's frame then, strength, deck then)
        self._spots = collections.deque(maxlen=1500)   # ~60 s at 25 periods/s
        # the last significant heatmaps, for heard() when its sentence's time has no spots
        # (the heat was gone while Whisper still had speech): (audio t_ns, [(deg, rel)] in
        # the deck's frame then, deck then), one per map period while the ring is above ref.
        # The map is relative, so its significant part is what reaches sig_rel of its max.
        self._sig = collections.deque(maxlen=1500)
        self.sig_rel, self.sig_hold_s = 0.95, 10.0
        self._t_audio = None

    # -- geometry ---------------------------------------------------------------------
    def _setup(self, geom, fs, up, k):
        aspect = float(self.aspect_fn() or 4 / 3)
        key = (json.dumps(geom, sort_keys=True), fs, up, k, round(aspect, 4))
        if key == self._key:
            return
        self.cam = CameraModel(self.camera_cfg, aspect)
        gw, gh = self.grid_w, max(2, int(round(self.grid_w / aspect)))
        u, v = np.meshgrid((np.arange(gw) + 0.5) / gw, (np.arange(gh) + 0.5) / gh)
        a = np.deg2rad(np.asarray(geom["mics"], float))
        mics = np.stack([geom["radius"] * np.cos(a), geom["radius"] * np.sin(a),
                         np.full(3, MIC_Z_MM / 1000)], 1)
        # picture: a source range_m along each cell's ray from the camera
        src = self.cam.centre + self.range_m * self.cam.rays(u, v)               # (gh, gw, 3)
        # ring: a source range_m from the axis every degree, at elevations from 0 to +50
        # deg; each degree keeps its best elevation. (Searching only level with the mics,
        # as doa_live does, can pick a sidelobe for sounds well above them.)
        az, el = np.meshgrid(np.deg2rad(np.arange(360)), np.deg2rad(RING_EL), indexing="xy")
        ring = np.stack([self.range_m * np.cos(el) * np.cos(az), self.range_m * np.cos(el) * np.sin(az),
                         MIC_Z_MM / 1000 + self.range_m * np.sin(el)], -1)            # (E, 360, 3)
        self.cell_az = np.degrees(np.arctan2(src[..., 1], src[..., 0])) % 360
        d = src - np.array([0.0, 0.0, MIC_Z_MM / 1000])
        self.cell_el = np.degrees(np.arcsin(d[..., 2] / np.linalg.norm(d, axis=-1)))
        self.above = np.clip((self.cell_el + 3) / 3, 0, 1).astype(np.float32)   # 1 from 0 deg up
        self.idx_map = self._lag_index(src, mics, fs, up, k)
        self.idx_ring = self._lag_index(ring, mics, fs, up, k)
        # the picture's left / right edge on the ring, at the height of the horizon
        hz = self._horizon_v()
        edge = self.cam.rays(np.array([0.0, 1.0]), np.array([hz, hz]))
        self.fov = [float(np.degrees(np.arctan2(e[1], e[0])) % 360) for e in edge]
        self.grid_shape = (gh, gw)
        self.heat = np.zeros((gh, gw), np.float32)
        self.ring = np.zeros(360, np.float32)
        self.ring_f = np.zeros(360, np.float32)
        self._key = key
        log.info("sound overlay: %dx%d grid, mics r=%.1f mm at %s, picture spans %.0f..%.0f deg",
                 gw, gh, geom["radius"] * 1000, geom["mics"], self.fov[0], self.fov[1])

    def _horizon_v(self):
        u, v, _ = self.cam.project(self.cam.centre + np.array([0.0, -10.0, 0.0]))
        return float(v)

    @staticmethod
    def _lag_index(src, mics, fs, up, k):
        t = np.linalg.norm(src[..., None, :] - mics, axis=-1) / C               # (..., 3)
        return np.stack([(t[..., j] - t[..., i]) * fs * up + k for i, j in PAIRS], -1)

    @staticmethod
    def _srp(gcc, idx):
        n = gcc.shape[1]
        out = np.zeros(idx.shape[:-1], np.float32)
        for p in range(len(PAIRS)):
            x = np.clip(idx[..., p], 0, n - 1.001)
            i0 = x.astype(int)
            fr = x - i0
            out += gcc[p, i0] * (1 - fr) + gcc[p, i0 + 1] * fr
        return out / len(PAIRS)

    # -- input --------------------------------------------------------------------------
    def start(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", self.port))
        threading.Thread(target=self._rx, args=(sock,), daemon=True).start()
        log.info("sound overlay: waiting for tools/doa_live.py --map-to on udp :%d", self.port)
        if self.angle_port:
            asock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            asock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            asock.bind(("127.0.0.1", self.angle_port))
            threading.Thread(target=self._rx_angle, args=(asock,), daemon=True).start()
            log.info("sound overlay: the deck's turn from follow_speaker.py on udp :%d",
                     self.angle_port)

    def _rx_angle(self, sock):
        while True:
            data, _ = sock.recvfrom(4096)
            try:
                m = json.loads(data)
                self.feed_angle(str(m["session"]), int(m["t_ns"]), float(m["deck_deg"]))
            except Exception:
                log.exception("bad deck angle message")

    def feed_angle(self, session, t_ns, deck_deg):
        """One deck angle: deg the deck has turned counterclockwise seen from above, since
        `session` began (follow_speaker.py starts a new one each time it takes the servo)."""
        with self._lock:
            if session != self._angle_session:
                self._angle_session, self._angles = session, []
            self._angles.append((t_ns, deck_deg))
            if len(self._angles) > 1500:  # ~30 s at 50 Hz (bearing_now looks back that far)
                del self._angles[:500]

    def _deck_at(self, t_ns):
        """(session, deck angle at t_ns): interpolated, held at the ends. None if unknown."""
        a = self._angles
        if not a:
            return None
        if t_ns <= a[0][0]:
            return self._angle_session, a[0][1]
        if t_ns >= a[-1][0]:
            return self._angle_session, a[-1][1]
        lo, hi = 0, len(a) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if a[mid][0] <= t_ns:
                lo = mid
            else:
                hi = mid
        (t0, d0), (t1, d1) = a[lo], a[hi]
        return self._angle_session, d0 + (d1 - d0) * (t_ns - t0) / max(t1 - t0, 1)

    def _follow_turn(self, t_ns):
        """Turn what has been gathered so far with the deck. The heatmap, the ring and the
        onset marks are in the deck's frame and fade over tau (0.6 s): without this, while
        the deck turns, old heat stays where the sound was relative to the camera, and the
        camera seems to drag the room's sounds along. Called before each new frame, with
        the time that frame's audio was heard."""
        cur = self._deck_at(t_ns)
        if cur is None:
            return
        if self._applied is None or self._applied[0] != cur[0]:
            self._applied = cur           # a new session: its angle starts from scratch
            return
        d = cur[1] - self._applied[1]
        if abs(d) < 0.05:
            return
        self._applied = cur
        self.turned += d
        self._turn(d)

    def _turn(self, d):
        """The deck turned d deg counterclockwise: a sound fixed in the room now sits d deg
        further clockwise in the deck's frame, so each bearing b takes what b + d had."""
        self.heat, self.ring = self._shifted(self.heat, self.ring, self.hits, d)
        self.ring_f = self._shifted(None, self.ring_f, [], d)[1]

    def _video_turn(self):
        """How far (deg, counterclockwise) the deck turned between the picture on the page
        and the heat. The heat follows the deck's angle when its sound was heard (tens of
        ms); the picture is 100-200 ms old by the time it is on screen. Without this, while
        the deck turns, the heat runs ahead of the picture. Call with the lock held."""
        if self.video_t_fn is None or self._applied is None:
            return 0.0
        try:
            t = self.video_t_fn()
        except Exception:
            t = None
        if not t:
            return 0.0
        cur = self._deck_at(int(t - self.video_extra * 1e9))
        if cur is None or cur[0] != self._applied[0]:
            return 0.0
        return self._applied[1] - cur[1]

    def _shifted(self, heat, ring, hits, d):
        """heat and ring turned by d deg (see _turn), as new arrays; hits are changed in place."""
        if abs(d) < 0.05:
            return heat, ring
        if ring is not None:
            src = (np.arange(360) + d) % 360
            ring = np.interp(src, np.arange(361), np.append(ring, ring[0])).astype(np.float32)
        if heat is not None:
            # each row by its cells' bearings (the lens and the tilt bend the columns a
            # little); heat whose new place is outside the picture is dropped
            rel = (self.cell_az - 270.0 + 180.0) % 360.0 - 180.0      # -48..48 across the picture
            out = np.zeros_like(heat)
            for r in range(rel.shape[0]):
                order = np.argsort(rel[r])
                want = (rel[r] + d + 180.0) % 360.0 - 180.0
                out[r] = np.interp(want, rel[r][order], heat[r][order], left=0.0, right=0.0)
            heat = out
        for h in hits:
            h["deg"] = round((h["deg"] - d) % 360.0, 1)
            if h.get("u") is not None and heat is not None:
                gh, gw = heat.shape
                r = min(gh - 1, max(0, int((h["v"] if h.get("v") is not None else 0.5) * gh)))
                rel_r = (self.cell_az[r] - 270.0 + 180.0) % 360.0 - 180.0
                order = np.argsort(rel_r)
                want = (h["deg"] - 270.0 + 180.0) % 360.0 - 180.0
                if rel_r.min() <= want <= rel_r.max():
                    c = float(np.interp(want, rel_r[order], np.arange(gw, dtype=float)[order]))
                    h["u"] = (c + 0.5) / gw
                else:
                    h["u"] = None
        return heat, ring

    def _rx(self, sock):
        while True:
            data, addr = sock.recvfrom(65536)
            try:
                self.feed(json.loads(data), addr[0])
            except Exception:
                log.exception("bad sound map message from %s", addr[0])

    def feed(self, msg, source=None):
        now = time.monotonic()
        with self._lock:
            self.source, self.last_rx, self.messages = source, now, self.messages + 1
            self.last_lag = msg.get("lag")
            self._t_audio = time.monotonic_ns() - int((msg.get("lag") or 0.0) * 1e9)
            self._follow_turn(self._t_audio)
            gcc = None
            if "gcc" in msg:
                self._setup(msg["geom"], msg["fs"], msg["up"], msg["k"])
                gcc = _gcc(msg["gcc"])
            if msg["type"] == "map":
                self._map(gcc, float(msg.get("act", 0.0)), now)
            elif msg["type"] == "hit" and gcc is not None:
                self._hit(msg, gcc, now)

    def _map(self, gcc, act, now):
        """One map period (~40 ms): decay what is there, add this period's sound.

        With spot > 0 (default) the period adds one spot at its SRP peak, `spot` deg wide
        (Gaussian sigma), as strong as the whole lobe would have been at its peak. The lobe
        itself is broad: one bin's fit spans tens of degrees at 1 kHz with 26 cm between the
        mics, so two talkers 20-40 deg apart summed into one blob between them or at the
        louder one, however hard it was sharpened. Two people talking take turns at the
        scale of syllables, and each 40 ms period mostly points at whoever dominates it, so
        spots pile up at both. spot = 0 draws the whole lobe (the earlier map)."""
        self.last_act = act
        dt = 0.04 if self._last_map_t is None else min(max(now - self._last_map_t, 0.005), 0.5)
        self._last_map_t = now
        if self.heat is None:
            return
        a = math.exp(-dt / self.tau)
        af = math.exp(-dt / self.follow_tau)
        self.heat *= a
        self.ring *= a
        self.ring_f *= af
        if gcc is not None and act > 0:
            ring, _ = self._add(gcc, (1 - a) * act)
            # the follower's ring: one spot per period at the peak, like the heatmap's default
            floor = float(np.median(ring))
            e = act * max(float(ring.max()) - floor, 0.0)
            if e > 0 and self._t_audio is not None:
                self._spots.append((self._t_audio, _ring_peak(ring), e, self._deck_at(self._t_audio)))
            s = (1 - af) * act * max(float(ring.max()) - floor, 0.0) ** FOLLOW_GAMMA
            self.ring_f += s * _bump(np.arange(360), _ring_peak(ring), FOLLOW_SPOT)
        if self._t_audio is not None and float(self.ring.max()) > self.ref:   # not gone: keep it
            self._sig.append((self._t_audio, ring_peaks(self.ring, self.sig_rel),
                              self._deck_at(self._t_audio)))

    def _add(self, gcc, gain):
        """Add one frame of correlations (a map period or an onset), scaled by gain.
        Returns (ring SRP, picture SRP) for the caller to look at."""
        ring = self._srp(gcc, self.idx_ring).max(0)
        floor = float(np.median(ring))                # what every direction gets: not a source
        heat, pic = self._pic(gcc, floor)
        if self.spot > 0:
            c = _ring_peak(ring)
            s = gain * max(float(ring.max()) - floor, 0.0) ** self.gamma
            self.ring += s * _bump(np.arange(360), c, self.spot)
            self.heat += s * _bump(self.cell_az, c, self.spot) * self._shape(pic, floor) * self.above
        else:
            self.heat += gain * heat
            self.ring += gain * np.clip(ring - floor, 0, None) ** self.gamma
        return ring, pic

    def _shape(self, p, floor):
        """Each picture column's height profile, stretched to 0..1 and raised to el_sharp."""
        if self.el_sharp <= 0:
            return np.ones_like(p)
        m = self.above > 0
        hi = np.where(m, p, -np.inf).max(0)
        lo = np.where(m, p, np.inf).min(0)
        ok = np.isfinite(hi)
        hi, lo = np.where(ok, hi, floor), np.where(ok, lo, floor)
        return np.clip((p - lo) / np.maximum(hi - lo, 1e-6), 0, 1) ** self.el_sharp

    def _pic(self, gcc, floor):
        """One frame's heat over the picture as a lobe (spot = 0), and its raw SRP.

        Bearing and height are sharpened apart. The bearing is clear: each column gets its
        best cell above the mics, minus the floor, to the power gamma (as the ring). The
        height is subtle: a planar array sees it only as a slightly shorter delay
        (cos(elevation); on room speech one 21 ms frame still shows a clear peak, about 60 %
        above the column's lowest point). So each column's profile is stretched to 0..1 and
        raised to el_sharp (_shape), which puts the heat at the source's height instead of
        in a vertical band. Cells below the mics get nothing (see RING_EL)."""
        p = self._srp(gcc, self.idx_map)
        hi = np.where(self.above > 0, p, -np.inf).max(0)
        hi = np.where(np.isfinite(hi), hi, floor)
        strength = np.clip(hi - floor, 0, None) ** self.gamma
        return strength[None, :] * self._shape(p, floor) * self.above, p

    def _hit(self, msg, gcc, now):
        """A sound onset: its bearing from its own correlations, 3D, like the heatmap, and
        a short splash of heat (hit_gain) so single claps show up too."""
        if self.heat is not None:
            ring, pic = self._add(gcc, self.hit_gain)
        else:
            ring = self._srp(gcc, self.idx_ring).max(0)
            pic = self._srp(gcc, self.idx_map)
        pic = np.where(self.above > 0, pic, -np.inf)
        deg = int(np.argmax(ring))
        u = v = None
        if pic.max() >= 0.9 * ring.max():        # it came from inside the picture
            r, c = np.unravel_index(int(np.argmax(pic)), pic.shape)
            u, v, deg = (c + 0.5) / pic.shape[1], (r + 0.5) / pic.shape[0], float(self.cell_az[r, c])
        self.hits.append({"t": now, "deg": round(float(deg), 1), "doa_deg": msg.get("angle"),
                          "conf": msg.get("conf"), "snr": msg.get("snr"),
                          "clipped": msg.get("clipped"), "u": u, "v": v})
        self.hits = [h for h in self.hits if now - h["t"] < 5.0][-20:]

    # -- output -------------------------------------------------------------------------
    def _flipped(self):
        roll = (float(self.cam.cfg["mount_roll_deg"]) + float(self.rotation_fn() or 0)) % 360
        return abs(roll - 180) < 1

    def _picture_az(self, u, flipped):
        """Bearing (deck frame, deg) of picture column u (0..1) at the horizon."""
        um = 1 - u if flipped else u
        r = self.cam.rays(np.array([um]), np.array([self._horizon_v()]))[0]
        return float(np.degrees(np.arctan2(r[1], r[0])) % 360)

    def speaker_target(self, dets, now=None, hot=None, hold=6.0, margin=None, min_half=None):
        """The speaking person, for the speech direction filter (doa_live --speech-filter):
        (bearing deg, half width deg) or None. The person box with the most heat near its
        middle (above `hot` of the display scale) times a size prior (small, far-away people
        count less),
        followed by box overlap while they talk, dropped `hold` s after it was last hot or
        when its box is gone for 1 s. The sector is the box's width plus `margin` deg on
        each side, at least +-`min_half` deg; with another source on the ring inside it,
        it is narrowed to half the way to that one (but not below +-min_cap deg). The
        nearest other source within pair_deg is left in self.other.

        With speaker_fn set (camera_receiver.py --people) the people service names the
        speaker instead, and the heat and the boxes here are not used; the sector rules are
        the same."""
        now = time.monotonic() if now is None else now
        hot = self.hot if hot is None else hot
        margin = self.margin if margin is None else margin
        min_half = self.min_half if min_half is None else min_half
        if self.speaker_fn is not None:
            try:
                got = self.speaker_fn()
            except Exception:
                log.exception("speaker_fn failed")
                got = None
            self.speaker = None
            if got is None:
                return None
            centre, bhalf = float(got[0]) % 360.0, got[1]
            return self._sector(centre, max(min_half, (bhalf + margin) if bhalf is not None else 0.0))
        with self._lock:
            if self.heat is None:
                return None
            heat, rmax = self.heat.copy(), float(self.ring.max())
            vd = self._video_turn()
        # the boxes come from video frames as old as the picture: match them against the heat
        # as it was then, and give the bearing as it is now (the filter works on new audio)
        heat, _ = self._shifted(heat, None, [], -vd)
        flipped = self._flipped()
        vis = heat / max(rmax, float(heat.max()), self.ref)
        if flipped:
            vis = vis[::-1, ::-1]
        gh, gw = vis.shape
        persons = [d for d in (dets or {}).get("detections", []) if d.get("name") == "person"]

        cols = (np.arange(gw) + 0.5) / gw

        def box_heat(b):
            """Heat of the band nearest the box's middle: the box rows' column maxima,
            weighted around the box centre. A wide box the band only crosses at its edge
            scores less than the box the band runs through."""
            x1, y1, x2, y2 = b
            r0, r1 = max(0, int(y1 * gh)), min(gh, int(np.ceil(y2 * gh)))
            if r1 <= r0 or x2 <= x1:
                return 0.0
            sg = max(0.25 * (x2 - x1), 0.035)
            g = np.exp(-0.5 * ((cols - (x1 + x2) / 2) / sg) ** 2)
            return float((vis[r0:r1].max(axis=0) * g).max())

        def size_w(b):
            """Far-away (small) people are rarely the one the deck hears: weight by box height
            (1 from 0.4 of the picture up, 0.15 at the least)."""
            return min(1.0, max(0.15, ((b[3] - b[1]) / 0.4) ** 0.75))

        best, bs = None, 0.0
        for d in persons:
            v = box_heat(d["box"])
            if v > hot and v * size_w(d["box"]) > bs:
                best, bs = d, v * size_w(d["box"])
        sp = self.speaker
        if best is not None:
            sp = {"box": best["box"], "hot": now, "seen": now}
        elif sp is not None:
            match, mv = None, 0.3
            for d in persons:
                v = _iou(d["box"], sp["box"])
                if v > mv:
                    match, mv = d, v
            if match is not None:
                sp["box"], sp["seen"] = match["box"], now
            if now - sp["hot"] > hold:
                sp = None
        self.speaker = sp
        if sp is None or now - sp["seen"] > 1.0:
            return None
        x1, _, x2, _ = sp["box"]
        a1, a2 = self._picture_az(x1, flipped), self._picture_az(x2, flipped)
        centre = (self._picture_az((x1 + x2) / 2, flipped) - vd) % 360.0   # now, not then
        half = max(min_half, abs((a1 - a2 + 180) % 360 - 180) / 2 + margin)
        return self._sector(centre, half)

    def _sector(self, centre, half):
        """The filter's sector (bearing, half width) around the speaker, narrowed for
        another source inside it; sets self.other."""
        # Other sound sources on the ring (the speaker's own is the nearest one inside the
        # sector). One inside the sector (a second talker 20-40 deg away is, with the default
        # +-15 deg minimum and 10 deg margin) narrows it to half the way there, so the
        # filter turns that talker down instead of passing both. The nearest one within
        # pair_deg is self.other, for the filter's two-talker mode.
        srcs = sorted((abs((deg - centre + 180) % 360 - 180), deg) for deg, _ in self.sources())
        if srcs and srcs[0][0] <= half:
            srcs = srcs[1:]
        self.other = (next((round(deg, 1) for d, deg in srcs if d <= self.pair_deg), None)
                      if self.pair_deg > 0 else None)
        for d, _ in srcs:
            if d < half + 5.0:
                half = min(half, max(self.min_cap, d / 2))
        return round(centre, 1), round(half, 1)

    def sources(self, rel=0.35):
        """Separate sound sources on the ring right now: [(bearing deg, height relative to
        the strongest), ...], strongest first; [] when it is quiet (ring below ref)."""
        with self._lock:
            if self.ring is None or float(self.ring.max()) <= self.ref:
                return []
            ring = self.ring.copy()
        return ring_peaks(ring, rel)

    def _persons(self, dets):
        """Person boxes as bearings now: [(centre deg, half width deg, box)]."""
        with self._lock:
            if self.heat is None:
                return []
            vd = self._video_turn()
        flipped = self._flipped()
        out = []
        for d in (dets or {}).get("detections", []):
            if d.get("name") != "person":
                continue
            x1, _, x2, _ = d["box"]
            a1, a2 = self._picture_az(x1, flipped), self._picture_az(x2, flipped)
            c = (self._picture_az((x1 + x2) / 2, flipped) - vd) % 360.0
            out.append((c, abs((a1 - a2 + 180) % 360 - 180) / 2, d["box"]))
        return out

    def _in_view(self, deg, inset=3.0):
        f0, f1 = getattr(self, "fov", [318.0, 222.0])
        mid = (f1 + ((f0 - f1) % 360) / 2) % 360
        return abs((deg - mid + 180) % 360 - 180) <= ((f0 - f1) % 360) / 2 - inset

    def talkers(self, dets, now=None):
        """The two talkers for the two speech streams (doa_live --speech-to, --speech2-to):
        (first, second), each (bearing deg, half width deg) or None.

        First: the speaking person (speaker_target). Second: another source on the 360 ring
        at least second_sep deg from the first, seen in 3 of the last 5 updates (about
        0.6 s), and, if it is inside the picture, on a person box; the camera only says
        "nobody there" in view. Its sector is its box plus margin (else min_half), at most
        half the way to the first talker (at least min_cap).

        Each stream keeps its talker, so a sentence isn't handed to the other stream midway.
        The first stream follows the hottest person while that is its own talker (within
        12 deg of its bearing). When someone else is hottest, it keeps its bearing,
        following the ring source nearest it; the other person becomes the second talker.
        Only when nothing was near its bearing for first_hold s and there is no second
        talker does it move to the hottest person. The second follows the ring source
        nearest its bearing and is dropped second_hold s after it was last there (a pause
        between sentences: the hottest person then moves to the first stream, if free).

        With two_talkers off there is no second talker, but the first stream still keeps
        its talker: its sentences carry that talker's bearing ("deg"), which puts their
        bubble on them, instead of a mean of whoever was hottest while they spoke. It moves
        to the hottest person after first_hold_one s with nothing near its bearing (shorter
        than first_hold: nobody else has a stream meanwhile)."""
        now = time.monotonic() if now is None else now
        first = self.speaker_target(dets, now)
        if first is None:
            self._slot1 = self._slot2 = None
            self._cands.clear()
            return first, None
        two = bool(self.two_talkers)
        hold1 = self.first_hold if two else self.first_hold_one
        dist = lambda a, b: abs((a - b + 180) % 360 - 180)
        srcs = [deg for deg, _ in self.sources()]
        near = lambda deg, tol: min(((dist(s, deg), s) for s in srcs if dist(s, deg) <= tol),
                                    default=(None, None))[1]
        s1, s2 = self._slot1, (self._slot2 if two else None)
        if not two:
            self._cands.clear()
        if s1 is None or dist(first[0], s1["deg"]) <= 12.0:
            s1 = {"deg": first[0], "half": first[1], "t": now}
        else:                                                 # someone else is the hottest
            m = near(s1["deg"], 15.0)
            if m is not None:
                s1["deg"] = (s1["deg"] + 0.5 * ((m - s1["deg"] + 180) % 360 - 180)) % 360
                s1["t"] = now
            if s2 is None and now - s1["t"] > hold1:          # first talker gone
                s1 = {"deg": first[0], "half": first[1], "t": now}
                self._cands.clear()
        # second talker
        if s2 is not None:
            m = near(s2["deg"], 15.0)
            if m is not None and dist(m, s1["deg"]) >= self.second_sep:
                s2["deg"] = (s2["deg"] + 0.5 * ((m - s2["deg"] + 180) % 360 - 180)) % 360
                s2["t"] = now
            elif now - s2["t"] > self.second_hold or dist(s2["deg"], s1["deg"]) < self.second_sep:
                s2 = None
                self._cands.clear()
        persons = self._persons(dets)

        def box_at(deg):
            """The person box at bearing deg that isn't the first talker's, or None."""
            best = None
            for c, h, box in persons:
                if dist(c, deg) <= h + 5.0 and dist(c, deg) < dist(c, s1["deg"]):
                    if best is None or dist(c, deg) < dist(best[0], deg):
                        best = (c, h, box)
            return best

        if s2 is None and two:
            cand = next((d for d in srcs if dist(d, s1["deg"]) >= self.second_sep), None)
            if cand is not None and self._in_view(cand) and box_at(cand) is None:
                cand = None                                   # in view, but nobody there
            self._cands.append(cand)
            if cand is not None and sum(1 for c in self._cands
                                        if c is not None and dist(c, cand) <= 10.0) >= 3:
                s2 = {"deg": cand, "t": now}
                self._cands.clear()
        if s2 is not None:
            sep = dist(s2["deg"], s1["deg"])
            b = box_at(s2["deg"])
            half = max(self.min_half, b[1] + self.margin) if b else self.min_half
            s2["half"] = round(min(half, max(self.min_cap, sep / 2)), 1)
            s1["half"] = min(s1["half"], max(self.min_cap, sep / 2)) if sep < s1["half"] + 5 else s1["half"]
            self.other = round(s2["deg"], 1)
        elif dist(s1["deg"], first[0]) > 0.05:               # held: "other" as seen from it
            o = sorted((dist(d, s1["deg"]), d) for d in srcs if dist(d, s1["deg"]) >= self.second_sep)
            self.other = round(o[0][1], 1) if o and o[0][0] <= self.pair_deg else None
        self._slot1, self._slot2 = s1, s2
        one = (round(s1["deg"], 1), round(s1["half"], 1))
        return one, (round(s2["deg"], 1), s2["half"]) if s2 else None

    def snapshot(self):
        """What the page draws: heatmap and ring as base64 bytes (0..255), hits, status."""
        now = time.monotonic()
        with self._lock:
            age = None if self.last_rx is None else round(now - self.last_rx, 2)
            out = {"connected": age is not None and age < 2.0, "age_s": age, "source": self.source,
                   "lag_ms": None if self.last_lag is None else round(self.last_lag * 1000),
                   "act": self.last_act, "messages": self.messages}
            if self.heat is None:
                return out
            heat, ring, ring_f = self.heat.copy(), self.ring.copy(), self.ring_f.copy()
            hits = [dict(h, age=round(now - h["t"], 2)) for h in self.hits]
            fov = list(self.fov)
            vd = self._video_turn()
            # the deck's turn (follow_speaker.py's session) the ring below is aligned to:
            # follow_speaker.py puts the ring in the room's frame with it, also mid-turn
            deck = None if self._applied is None else \
                {"session": self._applied[0], "deg": round(self._applied[1] - vd, 3)}
        heat, ring = self._shifted(heat, ring, hits, -vd)     # as the picture on the page shows it
        ring_f = self._shifted(None, ring_f, [], -vd)[1]
        fmax = float(ring_f.max())
        ref = max(float(ring.max()), float(heat.max()), self.ref)
        flipped = self._flipped()
        if flipped:                     # the picture arrives upside down: so does the map
            heat = heat[::-1, ::-1]
        hv = self._horizon_v()
        for h in hits:
            h.pop("t", None)
            if h.get("v") is None:
                h["v"] = hv
            if flipped and h["u"] is not None:
                h["u"], h["v"] = 1 - h["u"], 1 - h["v"]
        gh, gw = heat.shape
        b = lambda x: base64.b64encode(np.clip(x / ref * 255, 0, 255).astype(np.uint8).tobytes()).decode()
        peak = int(np.argmax(ring))
        srcs = ring_peaks(ring) if ring.max() > self.ref else []
        out.update(w=gw, h=gh, map=b(heat), ring=b(ring), fov=fov, flipped=flipped,
                   yaw=float(self.cam.cfg["yaw_deg"]), hits=hits,
                   level=round(float(ring.max() / self.ref), 2),
                   peak_deg=peak if ring.max() > self.ref else None,
                   sources=[{"deg": d, "rel": r} for d, r in srcs],
                   cols_deg=[round((a - vd) % 360.0, 2) for a in self._columns(flipped)],
                   speech_filter=self.filter_state, deck=deck,
                   follow_ring=base64.b64encode(np.clip(ring_f / max(fmax, 1e-12) * 255, 0, 255)
                                                .astype(np.uint8).tobytes()).decode(),
                   follow_level=round(fmax / FOLLOW_REF, 2))
        return out

    def _columns(self, flipped, n=21):
        """Bearing (deck frame, deg) of picture columns u = 0, 1/(n-1), ..., 1 at the
        horizon, as the page shows the picture (cached per camera set-up)."""
        key = (self._key, flipped, n)
        if getattr(self, "_cols_key", None) != key:
            self._cols = [self._picture_az(u, flipped) for u in np.linspace(0.0, 1.0, n)]
            self._cols_key = key
        return self._cols

    def heard(self, t0_ns, t1_ns, pad_s=0.1, rel=0.25):
        """Where the sound came from between Jetson monotonic times t0_ns and t1_ns (a
        Whisper result's audio), in the deck's frame now: {"peaks": [[deg, rel], ...]
        strongest first, "n": map periods}, or None (too few periods, e.g. quiet).

        The speech streams are filtered toward a bearing, but with two talkers 20-40 deg
        apart the filter turns the other one down by only a few dB: a stream steered at A
        transcribes B too when B talks (and the other stream gets it as well). Each map
        period's peak points at whoever dominated those 40 ms, so their sum over the
        sentence says who really talked, and the page puts the sentence there when nobody
        talked where its stream was steered.

        When those times have too few periods (the heat was gone, or doa_live's activity
        gate was shut, while Whisper still had speech), the last significant heatmap stands
        in: the newest one before the sentence ended, at most sig_hold_s before it began,
        its parts at sig_rel of its max ("saved_s": how long before the sentence it was)."""
        pad = int(pad_s * 1e9)
        with self._lock:
            cur = self._deck_at(time.monotonic_ns())
            sp = [s for s in self._spots if t0_ns - pad <= s[0] <= t1_ns + pad]
            sig = None
            if len(sp) < 3:
                sig = next((s for s in reversed(self._sig) if s[0] <= t1_ns + pad), None)
        if len(sp) < 3:
            if sig is None or sig[0] < t0_ns - int(self.sig_hold_s * 1e9) or not sig[1]:
                return None
            t, peaks, then = sig
            turn = cur[1] - then[1] if then is not None and cur is not None and then[0] == cur[0] else 0.0
            return {"peaks": [[round((d - turn) % 360.0, 1), r] for d, r in peaks], "n": 0,
                    "saved_s": round(max(0.0, (t0_ns - t) / 1e9), 2)}
        acc, az = np.zeros(360), np.arange(360)
        for _, deg, e, then in sp:
            if then is not None and cur is not None and then[0] == cur[0]:
                deg -= cur[1] - then[1]
            acc += e * _bump(az, deg % 360.0, max(self.spot, 4.0))
        return {"peaks": [[d, r] for d, r in ring_peaks(acc, rel)[:4]], "n": len(sp)}

    def bearing_now(self, deg, t_ns):
        """A bearing heard at Jetson monotonic time t_ns (deck frame then), in the deck's
        frame now: the deck may have turned since (follow_speaker.py). Unchanged when the
        turn isn't known (no angles, or a new session since)."""
        if deg is None:
            return None
        with self._lock:
            then, cur = self._deck_at(int(t_ns)), self._deck_at(time.monotonic_ns())
        if then is None or cur is None or then[0] != cur[0]:
            return round(float(deg) % 360.0, 1)
        return round((float(deg) - (cur[1] - then[1])) % 360.0, 1)


def _ring_peak(ring, k=None):
    """Bearing (deg) of a 360-value ring's highest point (or of the peak at index k),
    refined with a parabola through it and its neighbours."""
    n = len(ring)
    k = int(np.argmax(ring)) if k is None else k
    a, b, c = float(ring[(k - 1) % n]), float(ring[k]), float(ring[(k + 1) % n])
    den = a - 2 * b + c
    return (k + (0.5 * (a - c) / den if den < 0 else 0.0)) % n


def _bump(az, centre, sigma):
    """Gaussian in bearing around centre (deg), wrapping at 360."""
    d = (np.asarray(az, float) - centre + 180) % 360 - 180
    return np.exp(-0.5 * (d / sigma) ** 2).astype(np.float32)


def ring_peaks(ring, rel=0.35, min_sep=8.0, dip=0.8):
    """Separate sources on a 360 ring: local maxima at least `rel` of the highest, each
    at least min_sep deg from a higher one with the ring dipping below `dip` x the lower
    peak between them. Highest first, as (bearing deg, height relative to the highest)."""
    ring = np.asarray(ring, float)
    top = float(ring.max())
    if top <= 0:
        return []
    n = len(ring)
    cand = [i for i in range(n) if ring[i] >= rel * top
            and ring[i] >= ring[(i - 1) % n] and ring[i] > ring[(i + 1) % n]]
    out = []
    for i in sorted(cand, key=lambda i: -ring[i]):
        ok = True
        for j, _ in out:
            d = int(round((i - j + 180) % 360 - 180))
            if abs(d) < min_sep:
                ok = False
                break
            path = (j + np.sign(d) * np.arange(abs(d) + 1)) % n
            if ring[path.astype(int)].min() > dip * ring[i]:
                ok = False
                break
        if ok:
            out.append((i, float(ring[i]) / top))
    return [(round(_ring_peak(ring, i), 1), round(h, 3)) for i, h in out]


def _gcc(b64):
    """A message's pair correlations: base64 float16 -> (pairs, lags) float32."""
    return np.frombuffer(base64.b64decode(b64), "<f2").astype(np.float32).reshape(len(PAIRS), -1)


def _iou(a, b):
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    i = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - i
    return i / u if u > 0 else 0.0


class SpeechFilterLink(threading.Thread):
    """Tells tools/doa_live.py --speech-filter PORT where the speaking person is, 5 times a
    second: {"enabled": bool, "deg": bearing or null, "half": deg, "other": bearing of a
    second sound source next to them or null, "second": {"deg", "half"} of a second
    talker (SoundOverlay.talkers) or null, **params}. doa_live
    filters the audio it sends to Whisper while enabled and a bearing is given; otherwise
    Whisper gets the closest mic as it is. `enabled` is switched from the camera page
    (/speech_filter); `params` (live_settings.SCHEMA's "filter" values: tol, floor_db,
    switch_deg) come from its settings."""

    def __init__(self, overlay, dets_fn, port=5901, enabled=True):
        super().__init__(daemon=True)
        self.overlay, self.dets_fn, self.port, self.enabled = overlay, dets_fn, port, enabled
        self.params = {}
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def run(self):
        while True:
            try:
                target, second = self.overlay.talkers(self.dets_fn())
            except Exception:
                log.exception("speech filter: speaker lookup failed")
                target = second = None
            if not self.enabled:
                second = None
            state = {"enabled": self.enabled, "deg": target[0] if target else None,
                     "half": target[1] if target else None,
                     "other": self.overlay.other if target else None,
                     "second": {"deg": second[0], "half": second[1]} if second else None}
            self.overlay.filter_state = state
            try:
                self.sock.sendto(json.dumps(dict(state, **self.params)).encode(),
                                 ("127.0.0.1", self.port))
            except OSError:
                pass
            time.sleep(0.2)


def main():
    """Offline check: python3 sound_overlay.py prints the camera model's numbers."""
    cam = CameraModel()
    ray = lambda u, v: cam.rays(np.array([u]), np.array([v]))[0]
    az = lambda r: math.degrees(math.atan2(r[1], r[0])) % 360
    el = lambda r: math.degrees(math.asin(r[2]))
    print(f"optical centre (mm, deck frame): {np.round(cam.centre * 1000, 1)}")
    print(f"centre ray: az {az(ray(.5, .5)):.1f} deg, el {el(ray(.5, .5)):.1f} deg")
    print(f"left / right edge at mid height: az {az(ray(0, .5)):.1f} / {az(ray(1, .5)):.1f} deg")
    print(f"top / bottom edge at mid width: el {el(ray(.5, 0)):.1f} / {el(ray(.5, 1)):.1f} deg")
    d = math.degrees(2 * math.atan(math.hypot(.5 / cam.fx, .5 / cam.fy)))
    c1, c2 = ray(0, 0), ray(1, 1)
    print(f"diagonal: {math.degrees(math.acos(np.dot(c1, c2))):.1f} deg (undistorted pinhole {d:.1f})")


if __name__ == "__main__":
    main()
