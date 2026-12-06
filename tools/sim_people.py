#!/usr/bin/env python3
"""Simulated people around the deck, to test multi-person tracking (software/tracking/person_tracker.py).

There is no room full of people to test with, so this makes one: people sitting or walking
around the deck, a conversation (one speaker after another, sometimes overlapping), the deck
turning to whoever speaks, and what the two sensors would report:

  camera   15 detection results a second. Each person is a box (shoulder width 0.44 m, head
           to table or floor) projected through software/comms/jetson/sound_overlay.py's
           CameraModel (the deck camera, about 97 deg wide). Boxes cut off by more than
           65 % at the picture's edge are not detected, boxes mostly hidden behind a nearer
           person are missed, others are missed 8 % of the time; edges jitter by 0.5 % of
           the picture; now and then a false box.
  sound    12 rings a second, as the sound overlay's sources(): each talker gives a peak at
           their bearing (2 deg fixed bias per person, 3 deg noise, 3x while the deck turns),
           85 % of the time, from 0.2 s after they start to 0.5 s after they stop (the ring is
           smoothed over 0.6 s). Talkers less than 20 deg apart merge into one peak; peaks
           below 0.35 of the loudest are lost. Now and then a spurious peak (an echo, a cough).

These are measurement models, not the audio chain: tools/sim_room.py and
tools/multi_source_bench.py test the sound map itself. The numbers here compare tracking
methods on the same inputs; they are not what the deck will reach in a real room.

Each run feeds the same inputs to
  room    person_tracker.PersonTracker: people in the room's frame (camera + sound)
  picture the camera page's current tracker (camera_receiver.py, updateTracks/attribute):
          boxes followed by overlap in the picture; the speaker is the box under the
          strongest sound peak
and, with --deck follow (the default where it makes sense), turns the deck to the room
tracker's speaker like follow_speaker.py (P controller, deadband 12 deg, up to 120 deg/s).

    python tools/sim_people.py                          bench: every scenario x 5 seeds
    python tools/sim_people.py --scenario table --seeds 10
    python tools/sim_people.py --scenario behind --log  what the tracker decided, when
    python tools/sim_people.py --scenario table --anim out.gif   top view + picture, animated
    python tools/sim_people.py --scenario walkers --show         same, in a window

Scenarios: table (4 seated around the deck, taking turns), crossing (two people walking
across each other in the picture, deck still), walkers (5 people wandering, talking),
behind (someone talks behind the deck, a radio plays now and then), party (6: sitting,
walking, one leaves).

Scores, per camera frame from 2 s on, against the people the system could know about (seen
in a detection or heard talking at least once):
  in view      share of people in the picture with a track within 15 deg
  out of view  the same for people outside the picture
  false        tracks per frame with no person within 15 deg
  ids/person   different track ids each person had (1.0 = never lost or swapped)
  err          median bearing error of matched tracks, deg
  speaker      frames with one person talking (for 1 s or more) where the system names them;
               "out" is the same for talkers outside the picture
"""
import argparse
import math
import os
import sys
from collections import deque

import numpy as np

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "..", "software", "comms", "jetson"))
sys.path.insert(0, os.path.join(here, "..", "software", "tracking"))
import sound_overlay as SO      # noqa: E402
import person_tracker as PT     # noqa: E402

wrap180 = PT.wrap180
CAM_DT, RING_DT, STEP = 1 / 15, 1 / 12, 1 / 60
CAM_YAW = 270.0
MATCH_DEG = 15.0


# ---------------------------------------------------------------------------------------
# people
# ---------------------------------------------------------------------------------------
class Person:
    """Positions in the room frame, metres from the deck's axis; z relative to the mics
    (the deck sits on a table: a seated head is about +0.45 m, a standing one +0.95 m)."""

    def __init__(self, pid, deg, dist, rng, mode="sit", standing=None, loud=1.0,
                 path=None, enter=0.0, leave=math.inf, area=(1.0, 3.5)):
        self.pid, self.rng, self.mode = pid, rng, mode
        a = math.radians(deg)
        self.home = np.array([dist * math.cos(a), dist * math.sin(a)])
        self.pos = self.home.copy()
        standing = mode != "sit" if standing is None else standing
        self.z_top, self.z_bot = (0.95, -0.75) if standing else (0.45, -0.30)
        self.half_w = 0.22
        self.loud = loud
        self.bias = rng.normal(0, 2.0)          # this person's fixed DOA bias (room, mouth)
        self.path, self.enter, self.leave, self.area = path, enter, leave, area
        self.goal, self.pause, self.speed = None, rng.uniform(0, 2), rng.uniform(0.5, 1.1)

    def present(self, t):
        return self.enter <= t < self.leave

    @property
    def deg(self):
        return math.degrees(math.atan2(self.pos[1], self.pos[0])) % 360.0

    @property
    def dist(self):
        return float(np.hypot(*self.pos))

    def step(self, t, dt):
        rng = self.rng
        if self.mode == "sit":                    # sway around the seat
            self.pos += (self.home - self.pos) * dt / 2.0 + rng.normal(0, 0.03, 2) * math.sqrt(dt)
        elif self.mode == "path":                 # waypoints (t, deg, dist), straight lines
            p = self.path
            if t <= p[0][0]:
                k = 0
                f = 0.0
            else:
                k = next((i for i in range(len(p) - 1) if p[i][0] <= t < p[i + 1][0]), len(p) - 2)
                f = min(1.0, (t - p[k][0]) / (p[k + 1][0] - p[k][0]))
            xy = lambda w: np.array([w[2] * math.cos(math.radians(w[1])), w[2] * math.sin(math.radians(w[1]))])
            self.pos = (1 - f) * xy(p[k]) + f * xy(p[k + 1])
        elif self.mode == "walk":                 # random waypoints in an annulus, pauses
            if self.pause > 0:
                self.pause -= dt
                return
            if self.goal is None:
                r, a = rng.uniform(*self.area), rng.uniform(0, 2 * math.pi)
                self.goal = np.array([r * math.cos(a), r * math.sin(a)])
            d = self.goal - self.pos
            n = float(np.hypot(*d))
            if n < 0.05:
                self.goal, self.pause = None, rng.uniform(0.5, 4.0)
                self.speed = rng.uniform(0.5, 1.1)
            else:
                self.pos += d / n * min(n, self.speed * dt)
                r = float(np.hypot(*self.pos))
                if r < 0.8:                       # don't walk through the table
                    self.pos *= 0.8 / r
        elif self.mode == "leave":                # walks out of the room at self.leave - 4 s
            if t > self.leave - 4.0:
                self.pos += self.pos / max(self.dist, 1e-3) * 1.0 * dt
            else:
                self.pos += (self.home - self.pos) * dt / 2.0 + rng.normal(0, 0.03, 2) * math.sqrt(dt)


def conversation(rng, people, t_end, who=None, hold=(1.5, 5.0), gap=(0.3, 1.5), overlap=0.1,
                 start=1.0):
    """Speech segments [(t0, t1, pid)]: one talker after another, never the same twice in a
    row, only people in the room; with probability `overlap` the next one starts early."""
    who = [p.pid for p in people] if who is None else who
    segs, t, last = [], start, None
    while t < t_end:
        cand = [i for i in who if i != last and people[i].present(t) and people[i].present(t + 2)]
        if not cand:
            t += 0.5
            continue
        i = int(rng.choice(cand))
        dur = rng.uniform(*hold)
        segs.append((t, min(t + dur, t_end), i))
        last = i
        t += dur + (-rng.uniform(0.4, 1.2) if rng.random() < overlap else rng.uniform(*gap))
    return segs


def scenario(name, rng):
    """(people, speech segments, noise sources, deck mode, duration)."""
    noise = []
    if name == "table":                         # 4 seated round the deck
        degs = [270, 0, 110, 185]
        people = [Person(i, d + rng.uniform(-15, 15), rng.uniform(1.0, 1.6), rng)
                  for i, d in enumerate(degs)]
        T = 60.0
        segs = conversation(rng, people, T)
        return people, segs, noise, "follow", T
    if name == "crossing":                      # two walk across each other, the deck stays
        T = 40.0
        a = [(0, 235, 2.0)] + [(2 + 6 * k, 235 if k % 2 == 0 else 305, 2.0) for k in range(8)]
        b = [(0, 305, 2.7)] + [(2 + 6 * k, 305 if k % 2 == 0 else 235, 2.7) for k in range(8)]
        people = [Person(0, 235, 2.0, rng, mode="path", path=a),
                  Person(1, 305, 2.7, rng, mode="path", path=b),
                  Person(2, 285, 1.3, rng)]
        segs = conversation(rng, people, T, who=[0, 2])
        return people, segs, noise, "fixed", T
    if name == "walkers":
        T = 90.0
        people = [Person(i, rng.uniform(0, 360), rng.uniform(1.2, 3.0), rng, mode="walk")
                  for i in range(5)]
        segs = conversation(rng, people, T, overlap=0.15)
        return people, segs, noise, "follow", T
    if name == "behind":                        # a voice behind the deck; a radio
        T = 50.0
        people = [Person(0, 250, 1.3, rng), Person(1, 292, 1.4, rng), Person(2, 90, 1.5, rng)]
        segs = [(2, 5, 0), (6, 10, 2), (11, 14, 1), (15, 18, 0), (19.5, 23, 2), (24, 27, 1),
                (28, 31, 2), (32, 35, 0), (36, 40, 1), (41, 45, 2)]
        noise = [{"deg": 160.0, "dist": 2.5, "loud": 1.2, "on": [(13, 16), (33, 35.5)]}]
        return people, segs, noise, "follow", T
    if name == "party":
        T = 90.0
        people = [Person(0, 260, 1.2, rng), Person(1, 20, 1.3, rng), Person(2, 140, 1.1, rng),
                  Person(3, rng.uniform(0, 360), 2.0, rng, mode="walk"),
                  Person(4, rng.uniform(0, 360), 2.5, rng, mode="walk", enter=15.0),
                  Person(5, 200, 1.4, rng, mode="leave", leave=55.0)]
        segs = conversation(rng, people, T, overlap=0.2)
        return people, segs, noise, "follow", T
    # -- the device test plan's two-person tests (software/tracking/README.md, "Testing on the deck") --
    if name == "two_view":                      # a: both in the picture, taking turns
        T = 40.0
        people = [Person(0, 255, 1.4, rng), Person(1, 288, 1.5, rng)]
        return people, conversation(rng, people, T), noise, "fixed", T
    if name == "two_apart":                     # b: 90-150 deg apart, the deck turns between them
        T = 60.0
        apart = rng.uniform(90, 150) * rng.choice([-1, 1])
        people = [Person(0, 270, 1.3, rng), Person(1, 270 + apart, 1.4, rng)]
        return people, conversation(rng, people, T), noise, "follow", T
    if name == "two_behind":                    # c: one in the picture, one behind the deck
        T = 50.0
        people = [Person(0, 270, 1.3, rng), Person(1, 90 + rng.uniform(-20, 20), 1.5, rng)]
        return people, conversation(rng, people, T), noise, "follow", T
    if name == "two_phone":                     # d: a phone plays where nobody sits
        T = 55.0
        people = [Person(0, 255, 1.4, rng), Person(1, 290, 1.4, rng)]
        noise = [{"deg": 160.0 + rng.uniform(-20, 20), "dist": 1.5, "loud": 1.0,
                  "on": [(8, 14), (25, 30), (40, 46)]}]
        segs = [s for s in conversation(rng, people, T)
                if not any(a - 0.5 < s[1] and s[0] < b + 0.5 for a, b in noise[0]["on"])]
        return people, segs, noise, "follow", T
    if name in ("two_cross", "two_cross_same"):  # e: two walk past each other in the picture
        T = 40.0
        da, db = (2.0, 2.7) if name == "two_cross" else (2.2, 2.4)
        a = [(0, 235, da)] + [(2 + 6 * k, 235 if k % 2 == 0 else 305, da) for k in range(8)]
        b = [(0, 305, db)] + [(2 + 6 * k, 305 if k % 2 == 0 else 235, db) for k in range(8)]
        people = [Person(0, 235, da, rng, mode="path", path=a),
                  Person(1, 305, db, rng, mode="path", path=b)]
        return people, conversation(rng, people, T, hold=(1.0, 3.0), gap=(1.0, 3.0)), noise, "fixed", T
    raise SystemExit(f"unknown scenario {name}")


SCENARIOS = ["table", "crossing", "walkers", "behind", "party"]
TWO = ["two_view", "two_apart", "two_behind", "two_phone", "two_cross", "two_cross_same"]


# ---------------------------------------------------------------------------------------
# sensors
# ---------------------------------------------------------------------------------------
def _rot(xy, deg):
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return np.array([c * xy[0] - s * xy[1], s * xy[0] + c * xy[1]])


def project_box(p, theta, cam):
    """Person -> (clipped box, full box) in picture coordinates, or None if not in front."""
    x, y = _rot(p.pos, -theta)                # room -> deck frame
    d = np.array([x, y]) - cam.centre[:2]
    n = np.array([-d[1], d[0]]) / max(float(np.hypot(*d)), 1e-6)
    pts = np.array([[x + sx * p.half_w * n[0], y + sx * p.half_w * n[1], z]
                    for sx in (-1, 1) for z in (p.z_top, p.z_bot)])
    # CameraModel.project, but with points far outside the picture held at 2.1 (65 deg off
    # the axis): the one-term distortion folds back beyond about 2.2 and would put them inside
    q = (pts - cam.centre) @ cam.R
    if not np.any(q[:, 2] > 0.05):
        return None
    z = np.maximum(q[:, 2], 1e-6)
    xu, yu = q[:, 0] / z, q[:, 1] / z
    xu = np.where(q[:, 2] > 0.05, xu, np.sign(q[:, 0]) * 9)
    xu, yu = np.clip(xu, -2.1, 2.1), np.clip(yu, -2.1, 2.1)
    k = 1 + cam.k1 * (xu ** 2 + yu ** 2)
    u, v = cam.cx + cam.fx * xu * k, cam.cy + cam.fy * yu * k
    # share of the person's width (as an angle) inside the picture: under 35 %, YOLO misses it
    a = np.arctan2(q[:, 0], q[:, 2])
    edge = math.atan(_edge_xu(cam))
    inside = max(0.0, min(a.max(), edge) - max(a.min(), -edge))
    if inside < 0.35 * (a.max() - a.min()):
        return None
    full = [float(u.min()), float(v.min()), float(u.max()), float(v.max())]
    box = [min(max(full[0], 0.0), 1.0), min(max(full[1], 0.0), 1.0),
           min(max(full[2], 0.0), 1.0), min(max(full[3], 0.0), 1.0)]
    if box[2] <= box[0] or box[3] <= box[1]:
        return None
    return box, full


_EDGE = {}


def _edge_xu(cam):
    """Undistorted x of the picture's side edge (tan of the half field of view)."""
    if id(cam) not in _EDGE:
        xd = (1.0 - cam.cx) / cam.fx
        xu = xd
        for _ in range(50):
            xu = xd / (1 + cam.k1 * xu ** 2)
        _EDGE[id(cam)] = xu
    return _EDGE[id(cam)]


def _overlap(a, b):
    w = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    h = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return w * h


CAMERA = dict(miss=0.08, lag=0.0)       # --miss, --video-lag


def camera_frame(people, t, theta, cam, rng, miss=None, jitter=0.005, fp_rate=0.02):
    """YOLO-like results: [{"name", "box", "conf", "pid"}] (pid: who made it; None if false)."""
    miss = CAMERA["miss"] if miss is None else miss
    vis = []
    for p in people:
        if not p.present(t):
            continue
        r = project_box(p, theta, cam)
        if r is not None:
            vis.append((p.dist, p.pid, r[0]))
    vis.sort()
    out = []
    for i, (_, pid, box) in enumerate(vis):
        area = (box[2] - box[0]) * (box[3] - box[1])
        cov = max((_overlap(box, o[2]) / area for o in vis[:i]), default=0.0)
        if rng.random() < miss + 0.9 * min(1.0, max(0.0, (cov - 0.3) / 0.4)):
            continue
        b = np.clip(np.array(box) + rng.normal(0, jitter, 4), 0, 1)
        if b[2] - b[0] < 0.01:
            continue
        out.append({"name": "person", "box": [float(x) for x in b], "conf": 0.8, "pid": pid})
    for _ in range(rng.poisson(fp_rate)):
        cx, w = rng.uniform(0.05, 0.95), rng.uniform(0.05, 0.15)
        out.append({"name": "person", "box": [cx - w / 2, 0.3, cx + w / 2, 0.9], "conf": 0.4, "pid": None})
    return out, {pid for _, pid, _ in vis}


# Sound models. "chain" is measured with tools/sound_model_check.py (two talkers in
# sim_room's room through doa_live + SoundOverlay, 2026-12-05): peaks show up over the first
# 0.5 s, linger about 1 s after the talker stops, the quieter of two simultaneous talkers is
# often missing, and there are stray peaks. Its bearing error there was 0.7 deg; the 3 deg
# kept here is on purpose pessimistic (real mics, mouths and rooms are worse than sim_room).
# "simple" is the first model (until 2026-12-05).
SOUND_MODELS = {
    "chain": dict(on=[(0.1, 0.4), (0.2, 0.75), (0.5, 0.85), (math.inf, 0.95)],
                  off=[(0.5, 0.95), (0.8, 0.85), (1.2, 0.6)], second=0.5, spurious=0.06, silence=0.16,
                  smooth=0.6),
    "simple": dict(on=[(0.2, 0.0), (math.inf, 0.85)], off=[(0.5, 0.85)], second=1.0, spurious=0.03,
                   silence=0.0),
}
SOUND = dict(model="chain", sigma=3.0, bias=2.0)


def _p_found(table, dt):
    return next((p for lim, p in table if dt < lim), 0.0)


def ring_frame(people, segs, noise, t, theta, rng, turning, merge=20.0, rel_min=0.35):
    """Sound overlay sources(): [(deck bearing, rel)] and who is audible (SOUND picks the model)."""
    m = SOUND_MODELS[SOUND["model"]]
    src = []
    for pid in {q for _, _, q in segs}:
        p = people[pid]
        if not p.present(t):
            continue
        mine = [(a, b) for a, b, q in segs if q == pid]
        on = [t - a for a, b in mine if a <= t < b]
        off = [t - b for a, b in mine if b <= t]
        pf = _p_found(m["on"], on[0]) if on else (_p_found(m["off"], min(off)) if off else 0.0)
        if pf > 0 and rng.random() < pf:
            lv = p.loud / max(p.dist, 0.5)
            if m.get("smooth"):               # the ring is smoothed: peaks rise and fade
                lv *= (1 - math.exp(-on[0] / m["smooth"])) if on else math.exp(-min(off) / m["smooth"])
            src.append((p.deg + p.bias * SOUND["bias"] / 2.0, lv, pid))
    for k, n in enumerate(noise):
        if any(a <= t < b for a, b in n["on"]) and rng.random() < 0.95:
            src.append((n["deg"], n["loud"] / n["dist"], -1 - k))
    sig = SOUND["sigma"] * (3 if turning else 1)
    src = [(d + rng.normal(0, sig), lv, pid) for d, lv, pid in src]
    src.sort(key=lambda s: -s[1])
    acc = []                                  # [deg, level, [pids]]
    for d, lv, pid in src:
        for a in acc:
            if abs(wrap180(d - a[0])) < merge:          # one peak, pulled toward the louder
                a[0] = (a[0] + wrap180(d - a[0]) * lv / (lv + a[1])) % 360.0
                a[1] += lv * 0.3
                a[2].append(pid)
                break
        else:
            acc.append([d % 360.0, lv, [pid]])
    if acc:                                   # the quieter of simultaneous talkers is often lost
        acc = acc[:1] + [a for a in acc[1:] if rng.random() < m["second"]]
    if not acc:
        if rng.random() < m["silence"]:
            return [(rng.uniform(0, 360), 1.0)], set()
        return [], set()
    top = max(a[1] for a in acc)
    peaks = [((a[0] - theta) % 360.0, a[1] / top) for a in acc if a[1] / top >= rel_min]
    if rng.random() < m["spurious"]:
        peaks.append((rng.uniform(0, 360), rng.uniform(0.35, 0.6)))
    audible = {pid for a in acc if a[1] / top >= rel_min for pid in a[2] if pid >= 0}
    return sorted(peaks, key=lambda p: -p[1]), audible


# ---------------------------------------------------------------------------------------
# the camera page's tracker (camera_receiver.py: updateTracks, attribute), as a baseline
# ---------------------------------------------------------------------------------------
class PictureTracker:
    LOST, DROP, SPEAKER = 1.0, 4.0, 0.8

    def __init__(self):
        self.tracks, self.next_id, self.hot = [], 1, None   # hot: (t, id)

    def camera(self, t, persons):
        pairs = []
        for tr in self.tracks:
            for d in persons:
                v = SO._iou(d["box"], tr["box"])
                bw = max(0.02, tr["box"][2] - tr["box"][0])
                dist = math.hypot((d["box"][0] + d["box"][2] - tr["box"][0] - tr["box"][2]) / 2,
                                  (d["box"][1] + d["box"][3] - tr["box"][1] - tr["box"][3]) / 2) / bw
                s = v if v >= 0.3 else (0.29 * (1 - dist) if dist < 0.5 else 0)
                if s > 0:
                    pairs.append((s, id(tr), tr, d))
        pairs.sort(key=lambda x: -x[0])
        ut, ud = set(), set()
        for _, _, tr, d in pairs:
            if id(tr) in ut or id(d) in ud:
                continue
            ut.add(id(tr))
            ud.add(id(d))
            tr["box"], tr["seen"], tr["deg"] = d["box"], t, d["deg"]
        for d in persons:
            if id(d) not in ud:
                self.tracks.append({"id": self.next_id, "box": d["box"], "seen": t, "deg": d["deg"]})
                self.next_id += 1
        self.tracks = [tr for tr in self.tracks if t - tr["seen"] < self.DROP]

    def sound(self, t, peaks):
        """The box under the strongest peak (the page's heat vote) is the speaker."""
        if not peaks:
            return
        deg = peaks[0][0]
        for tr in self.tracks:
            if t - tr["seen"] < self.LOST and tr.get("half") is not None \
                    and abs(wrap180(deg - tr["deg"])) < tr["half"] + 3:
                self.hot = (t, tr["id"])
                return

    def visible(self, t, theta):
        """[(id, room deg)] of the boxes the page would show now."""
        return [(tr["id"], (tr["deg"] + theta) % 360.0) for tr in self.tracks if t - tr["seen"] < self.LOST]

    def speaker(self, t):
        return self.hot[1] if self.hot and t - self.hot[0] < self.SPEAKER else None


# ---------------------------------------------------------------------------------------
# the deck
# ---------------------------------------------------------------------------------------
class Deck:
    def __init__(self, mode="follow", theta=0.0, spin=20.0, kp=3.0, max_speed=120.0,
                 min_speed=8.0, deadband=12.0, arrive=3.0, accel=600.0):
        self.mode, self.theta, self.omega = mode, theta, 0.0
        self.spin, self.kp, self.max_speed, self.min_speed = spin, kp, max_speed, min_speed
        self.deadband, self.arrive, self.accel = deadband, arrive, accel
        self.moving, self.target = False, None

    def step(self, dt, target):
        want = 0.0
        if self.mode == "spin":
            want = self.spin
        elif self.mode == "follow":
            if target is not None:
                self.target = target
            if self.target is not None:
                err = wrap180(self.target - (self.theta + CAM_YAW))
                if not self.moving and abs(err) > self.deadband:
                    self.moving = True
                if self.moving and abs(err) < self.arrive:
                    self.moving = False
                if self.moving:
                    want = math.copysign(min(self.max_speed, max(self.min_speed, self.kp * abs(err))), err)
        dv = max(-self.accel * dt, min(self.accel * dt, want - self.omega))
        self.omega += dv
        self.theta = (self.theta + self.omega * dt) % 360.0


# ---------------------------------------------------------------------------------------
# one run
# ---------------------------------------------------------------------------------------
class Score:
    def __init__(self):
        self.n_in = self.hit_in = self.n_out = self.hit_out = 0
        self.false = self.frames = 0
        self.ids = {}                         # pid -> set of ids
        self.switch = 0
        self.last = {}
        self.err = []
        self.sp_n = self.sp_ok = self.sp_out_n = self.sp_out_ok = 0

    def frame(self, gt, tracks, in_view):
        """gt: [(pid, room deg)], tracks: [(id, room deg)], in_view: set of pids in the picture."""
        self.frames += 1
        cost = np.array([[abs(wrap180(g - d)) for _, d in tracks] for _, g in gt]) \
            if gt and tracks else np.zeros((len(gt), len(tracks)))
        # last frame's pairs stay while they are still within MATCH_DEG (as in CLEAR MOT): two
        # people at one bearing would otherwise swap tracks in the score, not in the tracker
        m, ti = [], {tid: j for j, (tid, _) in enumerate(tracks)}
        for i, (pid, _) in enumerate(gt):
            j = ti.get(self.last.get(pid))
            if j is not None and cost[i, j] <= MATCH_DEG and all(j != b for _, b in m):
                m.append((i, j))
        ri = [i for i in range(len(gt)) if all(i != a for a, _ in m)]
        rj = [j for j in range(len(tracks)) if all(j != b for _, b in m)]
        if ri and rj:
            m += [(ri[a], rj[b]) for a, b in PT.assign(cost[np.ix_(ri, rj)], MATCH_DEG)]
        got = {gt[i][0]: tracks[j][0] for i, j in m}
        for i, j in m:
            self.err.append(cost[i, j])
        self.false += len(tracks) - len(m)
        for pid, _ in gt:
            if pid in in_view:
                self.n_in += 1
                self.hit_in += pid in got
            else:
                self.n_out += 1
                self.hit_out += pid in got
            if pid in got:
                self.ids.setdefault(pid, set()).add(got[pid])
                if pid in self.last and self.last[pid] != got[pid]:
                    self.switch += 1
                self.last[pid] = got[pid]
        return got

    def speaker(self, true_pid, named_id, got, out):
        self.sp_n += 1
        ok = named_id is not None and got.get(true_pid) == named_id
        self.sp_ok += ok
        if out:
            self.sp_out_n += 1
            self.sp_out_ok += ok

    def summary(self):
        f = lambda a, b: a / b if b else float("nan")
        return {"in": f(self.hit_in, self.n_in), "out": f(self.hit_out, self.n_out),
                "false": f(self.false, self.frames),
                "ids": f(sum(len(v) for v in self.ids.values()), len(self.ids)),
                "switch": self.switch,
                "err": float(np.median(self.err)) if self.err else float("nan"),
                "sp": f(self.sp_ok, self.sp_n), "sp_out": f(self.sp_out_ok, self.sp_out_n)}


def run(name, seed, deck_mode=None, log=False, record=False, tracker_kw=None):
    rng = np.random.default_rng(seed)
    people, segs, noise, mode, T = scenario(name, rng)
    cam = SO.CameraModel(None, 4 / 3)
    hz = float(cam.project(cam.centre + np.array([0.0, -10.0, 0.0]))[1])
    edge = cam.rays(np.array([0.0, 1.0]), np.array([hz, hz]))
    fov = [float(np.degrees(np.arctan2(e[1], e[0])) % 360) for e in edge]
    tk = PT.PersonTracker(fov=fov, **(tracker_kw or {}))
    base = PictureTracker()
    deck = Deck(deck_mode or mode)
    sc_room, sc_pic = Score(), Score()
    aim = {"on": 0, "at": 0, "marked": None}
    follow = {"id": None, "person": None}
    hist = deque(maxlen=120)                 # (t, deck angle), the last 2 s
    known = set()
    frames = []
    t, next_cam, next_ring, ev_done = 0.0, 0.0, 0.0, 0
    last_peaks, last_dets = [], []
    while t < T:
        for p in people:
            p.step(t, STEP)
        # follow: the speaker; if what the deck turned to turns out to be no person (a phone),
        # back to the last person who spoke
        sp = tk.speaker(t)
        if sp is not None:
            follow["id"] = sp.id
            if sp.origin == "camera":
                follow["person"] = sp.id
        cur = next((tr for tr in tk.tracks if tr.id == follow["id"]), None)
        if cur is None or cur.not_person:
            follow["id"] = follow["person"]
            cur = next((tr for tr in tk.tracks if tr.id == follow["id"]), None)
        deck.step(STEP, None if cur is None or cur.not_person else cur.deg)
        hist.append((t, deck.theta))
        turning = abs(deck.omega) > 20
        if t >= next_ring:
            next_ring += RING_DT
            peaks, audible = ring_frame(people, segs, noise, t, deck.theta, rng, turning)
            known |= audible
            tk.sound(t, deck.theta, peaks)
            base.sound(t, peaks)
            last_peaks = peaks
        if t >= next_cam:
            next_cam += CAM_DT
            # the picture is CAMERA["lag"] s old: taken with the deck where it was then
            th_pic = next((th for tt, th in reversed(hist) if tt <= t - CAMERA["lag"]), hist[0][1])
            dets, visible = camera_frame(people, t, th_pic, cam, rng)
            known |= {d["pid"] for d in dets if d["pid"] is not None}
            persons = PT.boxes_to_people(dets, cam)
            for d, p in zip(dets, persons):
                p["pid"] = d["pid"]
            tk.camera(t, deck.theta, persons)
            base.camera(t, persons)
            for tr in base.tracks:
                for p in persons:
                    if p["box"] is tr["box"]:
                        tr["half"] = p["width"] / 2
            last_dets = persons
            if t >= 2.0 and noise:              # where the camera looks while a noise plays
                on = [n for n in noise if any(a0 <= t < b0 for a0, b0 in n["on"])]
                cam_room = deck.theta + CAM_YAW
                aim["on"] += bool(on)
                aim["at"] += any(abs(wrap180(cam_room - n["deg"])) < 25 for n in on)
                if aim["marked"] is None and any("nobody there" in e[1] for e in tk.events):
                    aim["marked"] = next(e[0] for e in tk.events if "nobody there" in e[1])
            if t >= 2.0:
                gt = [(p.pid, p.deg) for p in people if p.present(t) and p.pid in known]
                ppl = [x for x in tk.people(t, deck.theta) if x["kind"] != "sound"]
                got_r = sc_room.frame(gt, [(x["id"], x["deg"]) for x in ppl], visible)
                got_p = sc_pic.frame(gt, base.visible(t, deck.theta), visible)
                talk = [pid for t0, t1, pid in segs if t0 + 1.0 <= t < t1 and people[pid].present(t)]
                if len(talk) == 1 and talk[0] in known:
                    out = talk[0] not in visible
                    s = tk.speaker(t)
                    sc_room.speaker(talk[0], None if s is None else s.id, got_r, out)
                    sc_pic.speaker(talk[0], base.speaker(t), got_p, out)
            if record:
                frames.append({"t": t, "theta": deck.theta, "people": [
                    (p.pid, p.pos.copy(), p.present(t), any(t0 <= t < t1 and q == p.pid for t0, t1, q in segs))
                    for p in people],
                    "tracks": tk.people(t, deck.theta),
                    "unconf": [(tr.deg, tr.origin) for tr in tk.tracks if not tr.confirmed],
                    "dets": [dict(d) for d in last_dets], "peaks": list(last_peaks),
                    "base": [dict(id=tr["id"], box=tr["box"]) for tr in base.tracks if t - tr["seen"] < base.LOST],
                    "full": {p.pid: project_box(p, deck.theta, cam) for p in people if p.present(t)},
                    "speaker": None if tk.speaker(t) is None else tk.speaker(t).id,
                    "events": [e for e in tk.events if e[0] > t - 3.0]})
        if log:
            for e in tk.events[ev_done:]:
                print(f"  {e[0]:6.2f} s  {e[1]}")
            ev_done = len(tk.events)
        t += STEP
    r = sc_room.summary()
    r["events"] = list(tk.events)
    if noise:
        r["aim"] = aim["at"] / aim["on"] if aim["on"] else float("nan")
        r["marked"] = None if aim["marked"] is None else aim["marked"] - noise[0]["on"][0][0]
    return r, sc_pic.summary(), frames, (people, segs, noise, fov)


# ---------------------------------------------------------------------------------------
# drawing
# ---------------------------------------------------------------------------------------
COLORS = ["#2a78d6", "#e8743b", "#19a979", "#d6455f", "#8a6ad6", "#c9a227", "#3fb8c9", "#7f7f7f"]


def animate(frames, info, out=None, every=2, title=""):
    import matplotlib
    if out:
        matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.animation import FuncAnimation, PillowWriter
    people, segs, noise, fov = info
    fc = (fov[0] + wrap180(fov[1] - fov[0]) / 2) % 360
    fh = abs(wrap180(fov[1] - fov[0])) / 2
    fig = plt.figure(figsize=(11, 5.4))
    ax = fig.add_axes([0.02, 0.06, 0.44, 0.86])
    axp = fig.add_axes([0.5, 0.25, 0.48, 0.6])
    axl = fig.add_axes([0.5, 0.03, 0.48, 0.18])
    sel = frames[::every]
    R = 4.0

    def col(i):
        return COLORS[(i - 1) % len(COLORS)]

    def draw(k):
        f = sel[k]
        ax.clear()
        axp.clear()
        axl.clear()
        th = f["theta"]
        ax.set_xlim(-R, R)
        ax.set_ylim(-R, R)
        ax.set_aspect("equal")
        ax.set_xticks([])
        ax.set_yticks([])
        for r in (1, 2, 3):
            ax.add_patch(plt.Circle((0, 0), r, fill=False, lw=0.5, color="#ddd"))
        a0, a1 = math.radians(th + fc - fh), math.radians(th + fc + fh)
        ang = np.linspace(a0, a1, 30)
        ax.fill(np.r_[0, R * np.cos(ang), 0], np.r_[0, R * np.sin(ang), 0], color="#ffe9a8", alpha=0.5, lw=0)
        ax.add_patch(plt.Circle((0, 0), 0.15, color="#555"))
        ax.plot([0, 0.45 * math.cos(math.radians(th + CAM_YAW))], [0, 0.45 * math.sin(math.radians(th + CAM_YAW))],
                color="#555", lw=3)
        for deg, rel in f["peaks"]:              # sound peaks: rays
            a = math.radians(deg + th)
            ax.plot([0.3 * math.cos(a), R * math.cos(a)], [0.3 * math.sin(a), R * math.sin(a)],
                    color="#c33", lw=0.6 + 2 * rel, alpha=0.35)
        for n in noise:
            if any(a <= f["t"] < b for a, b in n["on"]):
                a = math.radians(n["deg"])
                ax.text(n["dist"] * math.cos(a), n["dist"] * math.sin(a), "♪ radio", color="#c33",
                        ha="center", va="center", fontsize=9)
        for pid, pos, present, talking in f["people"]:
            if not present:
                continue
            ax.add_patch(plt.Circle(pos, 0.13, color="#222" if talking else "#999", zorder=3))
            ax.text(pos[0], pos[1] - 0.32, f"P{pid}" + (" talks" if talking else ""), ha="center",
                    fontsize=7, color="#444")
        for tr in f["tracks"]:                   # tracks: bearing + uncertainty arc on r = 3.6
            a = math.radians(tr["deg"])
            r = 3.55
            c = "#bbb" if tr["kind"] == "sound" else col(tr["id"])
            s = min(tr["sigma"] * 2, 40)
            arc = np.radians(np.linspace(tr["deg"] - s, tr["deg"] + s, 20))
            ax.plot(r * np.cos(arc), r * np.sin(arc), color=c, lw=4, alpha=0.35, solid_capstyle="butt")
            ax.plot([0.35 * math.cos(a), r * math.cos(a)], [0.35 * math.sin(a), r * math.sin(a)],
                    color=c, lw=1.2, ls="-" if tr["kind"] == "seen" else ":")
            lbl = f"#{tr['id']}" + {"seen": "", "remembered": " (mem)", "heard": " (heard)",
                                     "sound": " sound"}[tr["kind"]]
            ax.text(3.85 * math.cos(a), 3.85 * math.sin(a), lbl, color=c, ha="center", va="center",
                    fontsize=8, fontweight="bold" if tr["talking"] else "normal")
        ax.set_title(f"{title}  t = {f['t']:5.1f} s   room, from above (yellow: camera's view)", fontsize=9)
        # picture
        axp.set_xlim(0, 1)
        axp.set_ylim(1, 0)
        axp.set_xticks([])
        axp.set_yticks([])
        axp.set_facecolor("#f4f4f4")
        for pid, r in f["full"].items():
            if r is not None:
                b = r[0]
                axp.add_patch(plt.Rectangle((b[0], b[1]), b[2] - b[0], b[3] - b[1], fill=False, ls=":",
                                            color="#aaa"))
                axp.text(b[0], b[3] + 0.03, f"P{pid}", fontsize=7, color="#999")
        for tr in f["tracks"]:
            if tr["kind"] != "seen":
                continue
            d = min(f["dets"], key=lambda d: abs(wrap180(d["deg"] + th - tr["deg"])), default=None)
            if d is None or abs(wrap180(d["deg"] + th - tr["deg"])) > 6:
                continue
            b = d["box"]
            axp.add_patch(plt.Rectangle((b[0], b[1]), b[2] - b[0], b[3] - b[1], fill=False, lw=2,
                                        color=col(tr["id"])))
            axp.text(b[0] + 0.005, b[1] + 0.05, f"#{tr['id']}" + (" talking" if tr["talking"] else ""),
                     color=col(tr["id"]), fontsize=9, fontweight="bold")
        for tb in f["base"]:                     # the page's boxes, as it would draw them now
            b = tb["box"]
            axp.add_patch(plt.Rectangle((b[0], b[1]), b[2] - b[0], b[3] - b[1], fill=False, lw=0.8,
                                        color="#777"))
            axp.text(b[2] - 0.005, b[3] - 0.02, f"page id {tb['id']}", ha="right", fontsize=7, color="#666")
        axp.set_title("picture: room tracker ids (colour); camera page's tracker (grey boxes, its ids); "
                      "true people dotted", fontsize=8)
        axl.axis("off")
        lines = [f"{e[0]:5.1f} s  {e[1]}" for e in f["events"][-4:]]
        axl.text(0, 1, "\n".join(lines) or " ", va="top", fontsize=8, family="monospace")
        return []

    anim = FuncAnimation(fig, draw, frames=len(sel), interval=1000 * CAM_DT * every, blit=False)
    if out:
        anim.save(out, writer=PillowWriter(fps=round(1 / (CAM_DT * every))), dpi=72)
        print("wrote", out)
    else:
        plt.show()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--scenario", choices=SCENARIOS + TWO, action="append",
                    help="one or more (default: all of " + ", ".join(SCENARIOS) + ")")
    ap.add_argument("--two", action="store_true",
                    help="the device test plan's two-person tests: " + ", ".join(TWO))
    ap.add_argument("--seeds", type=int, default=5)
    ap.add_argument("--seed", type=int, default=0, help="first seed")
    ap.add_argument("--deck", choices=["follow", "fixed", "spin"], help="override the scenario's deck mode")
    ap.add_argument("--set", action="append", default=[], metavar="NAME=VALUE",
                    help="a PersonTracker parameter, e.g. --set memory_s=30 --set audio_gate=12")
    ap.add_argument("--sound", choices=list(SOUND_MODELS), default="chain",
                    help="sound model: chain (measured on the real chain, default) or simple (the first one)")
    ap.add_argument("--sound-sigma", type=float, default=3.0, help="bearing noise of the sound peaks, deg")
    ap.add_argument("--sound-bias", type=float, default=2.0, help="fixed bearing bias per person, deg (std)")
    ap.add_argument("--miss", type=float, default=0.08, help="share of visible people YOLO misses")
    ap.add_argument("--video-lag", type=float, default=0.0,
                    help="s the picture is older than the deck angle the tracker is given with it")
    ap.add_argument("--log", action="store_true", help="print the tracker's decisions (first seed)")
    ap.add_argument("--anim", metavar="GIF", help="animate the first seed of the first scenario")
    ap.add_argument("--show", action="store_true", help="the same, in a window")
    a = ap.parse_args()
    names = a.scenario or (TWO if a.two else SCENARIOS)
    kw = {k: float(v) for k, v in (x.split("=", 1) for x in a.set)}
    SOUND.update(model=a.sound, sigma=a.sound_sigma, bias=a.sound_bias)
    CAMERA.update(miss=a.miss, lag=a.video_lag)
    if a.anim or a.show:
        r, p, frames, info = run(names[0], a.seed, a.deck, log=a.log, record=True, tracker_kw=kw)
        animate(frames, info, a.anim, title=names[0])
        return
    cols = ["in", "out", "false", "ids", "err", "sp", "sp_out"]
    w = max(10, max(len(n) for n in names))
    head = (f"{'scenario':{w}} {'tracker':8} {'in view':>8} {'out':>6} {'false':>6} {'ids/person':>10} "
            f"{'err':>5} {'speaker':>8} {'out':>6}")
    print(head)
    print("-" * len(head))
    for name in names:
        res = {"room": [], "picture": []}
        for s in range(a.seed, a.seed + a.seeds):
            if a.log and s == a.seed:
                print(f"{name}, seed {s}:")
            r, p, _, _ = run(name, s, a.deck, log=a.log and s == a.seed, tracker_kw=kw)
            res["room"].append(r)
            res["picture"].append(p)
        for k, rows in res.items():
            m = {c: np.nanmean([x[c] for x in rows]) if any(not math.isnan(x[c]) for x in rows)
                 else float("nan") for c in cols}
            pct = lambda v: "   -" if math.isnan(v) else f"{100 * v:4.0f}%"
            print(f"{name:{w}} {k:8} {pct(m['in']):>8} {pct(m['out']):>6} {m['false']:6.2f} "
                  f"{m['ids']:10.2f} {m['err']:5.1f} {pct(m['sp']):>8} {pct(m['sp_out']):>6}")
        rows = res["room"]
        if "aim" in rows[0]:
            mk = [x["marked"] for x in rows if x["marked"] is not None]
            print(f"{'':{w}} noise: camera on it {100 * np.nanmean([x['aim'] for x in rows]):.0f}% of the time it "
                  f"plays; marked 'sound, nobody there' in {len(mk)}/{len(rows)} runs, "
                  f"median {np.median(mk) if mk else float('nan'):.1f} s after it starts")
    print("\nin view / out: people with a track within 15 deg; false: tracks with nobody, per frame;\n"
          "ids/person: 1.00 = each person kept one id; speaker: one person talking, system names them\n"
          "(out: while they are outside the picture). Simulated sensors: compare methods, not absolute numbers.")


if __name__ == "__main__":
    main()
