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
RING_EL = np.arange(-30, 41, 10)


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

    def __init__(self, port=DEFAULT_PORT, range_m=1.5, grid_w=80, tau=0.6, gamma=2.0,
                 ref=0.04, hit_gain=0.3, camera=None, rotation_fn=None, aspect_fn=None):
        self.port, self.range_m, self.grid_w = port, range_m, grid_w
        self.tau, self.gamma, self.ref, self.hit_gain = tau, gamma, ref, hit_gain
        self.camera_cfg = camera
        self.rotation_fn = rotation_fn or (lambda: 0)
        self.aspect_fn = aspect_fn or (lambda: 4 / 3)
        self._lock = threading.Lock()
        self._key = None
        self.heat = self.ring = None
        self.hits = []
        self.last_rx = None
        self.last_lag = None
        self.last_act = 0.0
        self.source = None
        self.messages = 0
        self._last_map_t = None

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
        # ring: a source range_m from the axis every degree, at elevations from -30 to +40
        # deg; each degree keeps its best elevation. (Searching only level with the mics,
        # as doa_live does, can pick a sidelobe for sounds well above them.)
        az, el = np.meshgrid(np.deg2rad(np.arange(360)), np.deg2rad(RING_EL), indexing="xy")
        ring = np.stack([self.range_m * np.cos(el) * np.cos(az), self.range_m * np.cos(el) * np.sin(az),
                         MIC_Z_MM / 1000 + self.range_m * np.sin(el)], -1)            # (E, 360, 3)
        self.cell_az = np.degrees(np.arctan2(src[..., 1], src[..., 0])) % 360
        self.idx_map = self._lag_index(src, mics, fs, up, k)
        self.idx_ring = self._lag_index(ring, mics, fs, up, k)
        # the picture's left / right edge on the ring, at the height of the horizon
        hz = self._horizon_v()
        edge = self.cam.rays(np.array([0.0, 1.0]), np.array([hz, hz]))
        self.fov = [float(np.degrees(np.arctan2(e[1], e[0])) % 360) for e in edge]
        self.grid_shape = (gh, gw)
        self.heat = np.zeros((gh, gw), np.float32)
        self.ring = np.zeros(360, np.float32)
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
            gcc = None
            if "gcc" in msg:
                self._setup(msg["geom"], msg["fs"], msg["up"], msg["k"])
                gcc = np.frombuffer(base64.b64decode(msg["gcc"]), "<f2").astype(np.float32)
                gcc = gcc.reshape(len(PAIRS), -1)
            if msg["type"] == "map":
                self._map(gcc, float(msg.get("act", 0.0)), now)
            elif msg["type"] == "hit" and gcc is not None:
                self._hit(msg, gcc, now)

    def _map(self, gcc, act, now):
        self.last_act = act
        dt = 0.04 if self._last_map_t is None else min(max(now - self._last_map_t, 0.005), 0.5)
        self._last_map_t = now
        if self.heat is None:
            return
        a = math.exp(-dt / self.tau)
        self.heat *= a
        self.ring *= a
        if gcc is not None and act > 0:
            g = (1 - a) * act
            self.heat += g * np.clip(self._srp(gcc, self.idx_map), 0, None) ** self.gamma
            self.ring += g * np.clip(self._srp(gcc, self.idx_ring).max(0), 0, None) ** self.gamma

    def _hit(self, msg, gcc, now):
        """A sound onset: its bearing from its own correlations, 3D, like the heatmap."""
        ring = self._srp(gcc, self.idx_ring).max(0)
        pic = self._srp(gcc, self.idx_map)
        deg = int(np.argmax(ring))
        u = None
        if pic.max() >= 0.9 * ring.max():        # it came from inside the picture
            r, c = np.unravel_index(int(np.argmax(pic)), pic.shape)
            u, deg = (c + 0.5) / pic.shape[1], float(self.cell_az[r, c])
        if self.heat is not None:                # a short splash, so claps show up too
            self.heat += self.hit_gain * np.clip(pic, 0, None) ** self.gamma
            self.ring += self.hit_gain * np.clip(ring, 0, None) ** self.gamma
        self.hits.append({"t": now, "deg": round(float(deg), 1), "doa_deg": msg.get("angle"),
                          "conf": msg.get("conf"), "snr": msg.get("snr"),
                          "clipped": msg.get("clipped"), "u": u})
        self.hits = [h for h in self.hits if now - h["t"] < 5.0][-20:]

    # -- output -------------------------------------------------------------------------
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
            heat, ring = self.heat.copy(), self.ring.copy()
            hits = [dict(h, age=round(now - h["t"], 2)) for h in self.hits]
            fov = list(self.fov)
        ref = max(float(ring.max()), float(heat.max()), self.ref)
        roll = (float(self.cam.cfg["mount_roll_deg"]) + float(self.rotation_fn() or 0)) % 360
        flipped = abs(roll - 180) < 1
        if flipped:                     # the picture arrives upside down: so does the map
            heat = heat[::-1, ::-1]
        hv = self._horizon_v()
        for h in hits:
            h.pop("t", None)
            h["v"] = hv
            if flipped and h["u"] is not None:
                h["u"], h["v"] = 1 - h["u"], 1 - hv
        gh, gw = heat.shape
        b = lambda x: base64.b64encode(np.clip(x / ref * 255, 0, 255).astype(np.uint8).tobytes()).decode()
        peak = int(np.argmax(ring))
        out.update(w=gw, h=gh, map=b(heat), ring=b(ring), fov=fov, flipped=flipped,
                   yaw=float(self.cam.cfg["yaw_deg"]), hits=hits,
                   level=round(float(ring.max() / self.ref), 2),
                   peak_deg=peak if ring.max() > self.ref else None)
        return out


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
