#!/usr/bin/env python3
"""Multi-person tracker in the room's frame: YOLO person boxes + sound bearings -> people with ids.

The camera page (camera_receiver.py) follows person boxes from one detection result to the
next by box overlap, in the picture. That works while everyone stays in the picture, but
the deck turns to whoever speaks: then everyone else leaves the picture, and when the deck
turns back they come back with new ids. This tracker keeps each person in the *room's*
frame instead (bearing around the deck = deck bearing + deck angle, as follow_speaker.py
does for its speaker map), so a person keeps their id while the camera looks elsewhere,
and the voice keeps updating where they are.

Per person (Track): bearing and bearing rate in a Kalman filter (constant velocity; the
rate fades out while nobody sees them, since people stop), the box's angular width (a
stand-in for distance: nearer is wider), when the camera last saw them and when the mics
last heard them.

Inputs, any order in time, each with the deck's angle at that moment:
  camera(t, theta, people)   people: [{"deg": deck bearing of the box centre, "width": deg,
                             "box": [x1, y1, x2, y2]}], from boxes_to_people(); one call per
                             detection result, also when it has no people (that is how the
                             tracker learns someone has gone).
  sound(t, theta, peaks)     peaks: [(deck bearing, height relative to the strongest)], the
                             sound overlay's sources() / ring_peaks(); one call per ring.

Rules:
  - camera boxes are matched to tracks by bearing (Mahalanobis distance, so a person the
    camera hasn't seen for a while is matched over a wider gate) and box width, optimal
    assignment (Hungarian). A new box starts a tentative track, confirmed after
    confirm_hits matches. When a new track is confirmed close to a person who has been
    out of sight, it gets that person's id (they moved while nobody looked).
  - a track that should be in the picture (inside the field of view, not hidden behind a
    nearer box) but isn't seen for drop_view_s has left: it is dropped. One outside the
    picture is kept for memory_s (30 s since it was last seen or heard; 60 s before
    2026-12-06), since the camera simply isn't looking.
  - sound peaks are matched to tracks by bearing; voice_n peaks within voice_s s (one alone
    may be an echo) make a person talking for talk_hold s, and the median of those peaks
    updates the bearing of someone the camera doesn't see right now.
    Repeated sound from where nobody is starts a "heard" track (someone talking behind the
    deck); when the camera turns there and sees a person, it becomes theirs; if it sees
    nobody, it is marked as a sound that isn't a person (a radio, a door), kept
    sound_memory_s after it was last heard so its next burst doesn't pull the deck again.
  - while the deck turns faster than turn_rate deg/s the ring smears: sound then counts
    turn_noise times less precise and starts no new tracks.
  - while the deck turns faster than cam_turn_rate deg/s (default 10) camera results are
    ignored: a picture paired with the deck angle of even 50-100 ms later puts every box
    rate x lag off in the room (12 deg at 120 deg/s and 100 ms), and the tracker loses
    people. Pair each detection with the deck angle at the frame's capture time; once a
    timing check shows the lag is small, cam_turn_rate=1e9 tracks walking people better.

Angles in degrees, counterclockwise seen from above, as everywhere in this repo. Only numpy.
software/tracking/README.md has the simulation (tools/sim_people.py) and what it shows.
"""

import math

import numpy as np


def wrap180(d):
    """Angle difference folded to -180..180."""
    return (d + 180.0) % 360.0 - 180.0


def hungarian(cost):
    """Optimal assignment for a cost matrix with rows <= cols: column index for each row."""
    n, m = cost.shape
    inf = float("inf")
    u, v = [0.0] * (n + 1), [0.0] * (m + 1)
    p, way = [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        p[0], j0 = i, 0
        minv, used = [inf] * (m + 1), [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], inf, 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = cost[i0 - 1, j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    ans = [-1] * n
    for j in range(1, m + 1):
        if p[j]:
            ans[p[j] - 1] = j - 1
    return ans


def assign(cost, gate):
    """Pairs (row, col) of the optimal assignment, leaving out pairs that cost more than gate
    (np.inf in cost forbids a pair)."""
    cost = np.asarray(cost, float)
    if cost.size == 0:
        return []
    big = 1e6
    c = np.where(np.isfinite(cost) & (cost <= gate), cost, big)
    flip = c.shape[0] > c.shape[1]
    cols = hungarian(c.T if flip else c)
    pairs = [(j, i) if flip else (i, j) for i, j in enumerate(cols) if j >= 0]
    return [(r, k) for r, k in pairs if c[r, k] < big]


def boxes_to_people(dets, cam, flipped=False):
    """YOLO results (camera_receiver's /detections "detections", boxes normalised to the
    picture) -> people for PersonTracker.camera(): deck bearing of the box centre and the
    box's angular width. cam: sound_overlay.CameraModel; flipped: the picture arrives upside
    down (SoundOverlay._flipped())."""
    out = []
    for d in dets:
        if d.get("name", "person") != "person":
            continue
        x1, y1, x2, y2 = d["box"]
        if flipped:
            x1, y1, x2, y2 = 1 - x2, 1 - y2, 1 - x1, 1 - y1
        v = 0.5 * (y1 + y2)
        r = cam.rays(np.array([x1, 0.5 * (x1 + x2), x2]), np.full(3, v))
        az = np.degrees(np.arctan2(r[:, 1], r[:, 0])) % 360.0
        out.append({"deg": float(az[1]), "width": float(abs(wrap180(az[0] - az[2]))),
                    "box": [x1, y1, x2, y2], "conf": d.get("conf"),
                    "cut": x1 < 0.02 or x2 > 0.98})     # cut off at the picture's edge
    return out


class Track:
    def __init__(self, tid, t, deg, var, origin):
        self.id = tid
        self.x = np.array([deg % 360.0, 0.0])        # room bearing, deg/s
        self.P = np.diag([var, 15.0 ** 2])
        self.t = t
        self.born = t
        self.origin = origin              # "camera" or "audio": what started it
        self.seen = t if origin == "camera" else None    # last camera match
        self.heard = t if origin == "audio" else None    # last sound match
        self.hits = 1                     # camera matches (audio matches for an audio track)
        self.confirmed = False
        self.unseen_view = 0.0            # s in view, not hidden, without a camera match
        self.width = None                 # angular width of the box, deg
        self.box = None
        self.talk = 0.0                   # sound evidence, fades with talk_hold
        self.not_person = False           # heard, looked at, no person there
        self.speed = 0.0                  # |rate| while seen, deg/s (smoothed): walking or not
        self.dup = 0.0                    # s spent unmatched right on another track's box
        self.voice = []                   # (t, room bearing, rel) of the sound peaks matched lately

    @property
    def deg(self):
        return float(self.x[0] % 360.0)

    @property
    def sigma(self):
        return float(math.sqrt(self.P[0, 0]))


class PersonTracker:
    def __init__(self, fov=(318.1, 221.9), cam_sigma=1.5, audio_sigma=5.0, accel=40.0,
                 gate=3.5, max_jump=25.0, audio_gate=18.0, confirm_hits=3, drop_tentative_s=0.4,
                 drop_view_s=1.5, memory_s=30.0, audio_confirm=4, audio_drop_s=1.5,
                 sound_memory_s=60.0, talk_hold=0.8, merge_deg=8.0, vel_tau=1.0, max_sigma=35.0,
                 reid_max_deg=60.0, turn_rate=45.0, turn_noise=3.0, spawn_rel=0.5, view_margin=4.0, remember_hits=12,
                 reacquire_s=0.5, width_log=0.2, walking=12.0,
                 memory_walking_s=8.0, dup_hold=1.0,
                 voice_n=2, voice_s=0.5, cam_turn_rate=10.0, voice_box=0.35, voice_box_max=20.0,
                 time_err=0.02, look_wait=0.0):
        """fov: deck bearings of the picture's left and right edge at the horizon
        (SoundOverlay.fov; the default is the deck camera's, about 97 deg wide around 270)."""
        self.set_fov(fov)
        for k, v in dict(cam_sigma=cam_sigma, audio_sigma=audio_sigma, accel=accel, gate=gate,
                         max_jump=max_jump, audio_gate=audio_gate, confirm_hits=confirm_hits,
                         drop_tentative_s=drop_tentative_s, drop_view_s=drop_view_s,
                         memory_s=memory_s, audio_confirm=audio_confirm, audio_drop_s=audio_drop_s,
                         sound_memory_s=sound_memory_s, talk_hold=talk_hold, merge_deg=merge_deg,
                         vel_tau=vel_tau, max_sigma=max_sigma, reid_max_deg=reid_max_deg,
                         turn_rate=turn_rate, turn_noise=turn_noise, spawn_rel=spawn_rel,
                         view_margin=view_margin, remember_hits=remember_hits,
                         reacquire_s=reacquire_s, width_log=width_log, walking=walking,
                         memory_walking_s=memory_walking_s, dup_hold=dup_hold,
                         voice_n=voice_n, voice_s=voice_s,
                         cam_turn_rate=cam_turn_rate, voice_box=voice_box,
                         voice_box_max=voice_box_max, time_err=time_err,
                         look_wait=look_wait).items():
            setattr(self, k, v)
        self.tracks = []
        self.next_id = 1
        self.last_cam_t = None
        self.theta = None                 # (t, deck angle) of the last input
        self.deck_rate = 0.0
        self.events = []                  # (t, text) for logs and the simulation
        # optional appearance (identity.IdentityBook.attach): look_cost(track, det) -> extra
        # matching cost for a box ("vec" in the det) on a track, <0 when it looks like them;
        # same_look(track_a, track_b) -> log-likelihood ratio that two tracks are one person,
        # or None. Unset, the tracker goes by bearing and box width only.
        self.look_cost = None
        self.same_look = None
        # time_err: s a frame's deck angle may be off in time (more measurement noise while
        # the deck turns); look_wait: s a new track may wait for a crop before _reidentify
        # takes it for someone out of sight (0: decide at once; waiting tested worse)
        self._pending = {}                # track -> until when it waits

    # -- geometry ---------------------------------------------------------------------------
    def set_fov(self, fov):
        a, b = float(fov[0]), float(fov[1])
        d = wrap180(b - a)
        self.fov = (a, b)
        self.fov_centre = (a + d / 2) % 360.0
        self.fov_half = abs(d) / 2

    def in_view(self, room_deg, theta, margin=0.0):
        return abs(wrap180(room_deg - theta - self.fov_centre)) < self.fov_half - margin

    def _deck(self, t, theta):
        if self.theta is not None and t > self.theta[0] + 1e-6:
            rate = wrap180(theta - self.theta[1]) / (t - self.theta[0])
            self.deck_rate = 0.5 * self.deck_rate + 0.5 * rate
        if self.theta is None or t >= self.theta[0]:
            self.theta = (t, theta)

    # -- Kalman filter --------------------------------------------------------------------------
    def _predict(self, tr, t):
        dt = t - tr.t
        if dt <= 0:
            return
        if tr.seen is None or t - tr.seen > 0.5:      # nobody sees them: they slow down
            tr.x[1] *= math.exp(-dt / self.vel_tau)
        F = np.array([[1.0, dt], [0.0, 1.0]])
        q = self.accel ** 2
        Q = q * np.array([[dt ** 3 / 3, dt ** 2 / 2], [dt ** 2 / 2, dt]])
        tr.x = F @ tr.x
        tr.x[0] %= 360.0
        tr.P = F @ tr.P @ F.T + Q
        cap = self.max_sigma ** 2
        if tr.P[0, 0] > cap:
            s = math.sqrt(cap / tr.P[0, 0])
            tr.P[0, :] *= s
            tr.P[:, 0] *= s
        tr.t = t

    @staticmethod
    def _update(tr, z, r, rate=True):
        """Kalman update with a bearing z (variance r); rate=False leaves the rate alone (a box
        cut off at the picture's edge moves its centre as the deck turns, not the person)."""
        y = wrap180(z - tr.x[0])
        S = tr.P[0, 0] + r
        K = tr.P[:, 0] / S
        if not rate:
            K = np.array([K[0], 0.0])
        tr.x = tr.x + K * y
        tr.x[0] %= 360.0
        A = np.eye(2) - np.outer(K, [1.0, 0.0])            # Joseph form: right for any gain
        tr.P = A @ tr.P @ A.T + r * np.outer(K, K)

    def _new(self, t, deg, var, origin):
        tr = Track(self.next_id, t, deg, var, origin)
        self.next_id += 1
        self.tracks.append(tr)
        return tr

    # -- camera ---------------------------------------------------------------------------------
    def camera(self, t, theta, people):
        """One detection result: people in the deck frame (boxes_to_people())."""
        self._deck(t, theta)
        dt = 0.0 if self.last_cam_t is None else max(0.0, t - self.last_cam_t)
        self.last_cam_t = t
        for tr in self.tracks:
            self._predict(tr, t)
        if abs(self.deck_rate) > self.cam_turn_rate:
            return                            # mid-turn, video lag misplaces every box (rate x lag)
        dets = [dict(p, room=(p["deg"] + theta) % 360.0) for p in people]
        rc = self.cam_sigma ** 2
        cost = np.full((len(self.tracks), len(dets)), np.inf)
        for i, tr in enumerate(self.tracks):
            if tr.seen is None or t - tr.seen > self.reacquire_s:
                continue                      # found again only through a confirmed new track
            for j, d in enumerate(dets):
                dd = wrap180(d["room"] - tr.x[0])
                if abs(dd) > self.max_jump:
                    continue
                c = dd ** 2 / (tr.P[0, 0] + rc)
                if tr.width and not d.get("cut"):
                    c += (math.log(max(d["width"], 1.0) / tr.width) / self.width_log) ** 2
                if tr.origin == "audio" or not tr.confirmed:
                    c += 1.0                          # confirmed camera tracks first
                if self.look_cost is not None:
                    c += self.look_cost(tr, d)
                cost[i, j] = c
        used_t, used_d, fresh = set(), set(), []
        # while the deck turns, the angle it reports is a little late or early for the frame:
        # every bearing in the frame is off by about rate x timing error
        r_turn = (self.time_err * self.deck_rate) ** 2
        for i, j in assign(cost, self.gate ** 2):
            tr, d = self.tracks[i], dets[j]
            r = rc + r_turn + ((d["width"] / 2) ** 2 if d.get("cut") else 0.0)   # a cut box's centre is off
            self._update(tr, d["room"], r, rate=not d.get("cut"))
            tr.seen, tr.unseen_view, tr.box = t, 0.0, d["box"]
            if not d.get("cut"):
                tr.width = d["width"] if tr.width is None else 0.7 * tr.width + 0.3 * d["width"]
            tr.hits += 1
            if not d.get("cut"):
                tr.speed = 0.9 * tr.speed + 0.1 * abs(tr.x[1])
            used_t.add(i)
            used_d.add(j)
            if not tr.confirmed and tr.hits >= self.confirm_hits:
                tr.confirmed = True
                fresh.append(tr)
        # tracks that should have been seen
        for i, tr in enumerate(self.tracks):
            if i in used_t or not self.in_view(tr.x[0], theta, max(self.view_margin, 0.2 * (tr.width or 0))):
                continue
            hidden = any(abs(wrap180(tr.x[0] - d["room"])) < d["width"] / 2
                         and (tr.width is None or d["width"] >= 1.15 * tr.width) for d in dets)
            if not hidden:
                tr.unseen_view += dt
        # two tracks on one person: the matched one and an unmatched one right on its box.
        # The older id stays. Two people the camera has followed each are only merged after
        # dup_hold s on one box: someone walking past behind another is hidden for less.
        drop = set()
        for i, tr in enumerate(self.tracks):
            if i in used_t or id(tr) in drop:
                tr.dup = 0.0
                continue
            on_box = False
            for k in used_t:
                m = self.tracks[k]
                if id(m) in drop or m.box is None:
                    continue
                dd = abs(wrap180(tr.x[0] - m.x[0]))
                if dd > max(4.0, (m.width or 0) / 3):
                    continue
                if tr.width and m.width and m.width >= 1.15 * tr.width:
                    continue                    # behind them, farther away
                on_box = True
                both = tr.confirmed and m.confirmed and tr.origin == "camera" and m.origin == "camera"
                if both and tr.dup + dt < self.dup_hold:
                    break
                if tr.confirmed and (tr.born < m.born or not m.confirmed):
                    tr.x, tr.P, tr.t, tr.seen, tr.box = m.x.copy(), m.P.copy(), m.t, m.seen, m.box
                    tr.width, tr.unseen_view, tr.hits = m.width or tr.width, 0.0, tr.hits + m.hits
                    tr.heard = max((x for x in (tr.heard, m.heard) if x is not None), default=None)
                    if tr.origin == "audio":
                        self.events.append((t, f"#{tr.id} heard, now seen"))
                    tr.origin, tr.not_person = "camera", False
                    drop.add(id(m))
                else:
                    drop.add(id(tr))
                break
            tr.dup = tr.dup + dt if on_box else 0.0
        if drop:
            self.tracks = [tr for tr in self.tracks if id(tr) not in drop]
        for j, d in enumerate(dets):
            if j not in used_d:
                tr = self._new(t, d["room"], 4 * rc, "camera")
                tr.box = d["box"]
                tr.width = None if d.get("cut") else d["width"]
        for tr in fresh:
            if tr in self.tracks:
                self._reidentify(tr, t)
        for tr, until in list(self._pending.items()):    # waited for a look: try again
            if tr not in self.tracks:
                del self._pending[tr]
            elif tr.seen == t or t > until:
                self._reidentify(tr, t, final=t > until)
        self._prune(t)

    def _reidentify(self, tr, t, final=False):
        """A track just confirmed near someone out of sight: it is them. With appearance
        (same_look) but no look of the new track yet (the deck was turning: no crop good
        enough), and the candidate not right there, it waits up to look_wait s for one."""
        self._pending.pop(tr, None)
        best, bc = None, None
        unsure = False
        for c in self.tracks:
            if c is tr or not c.confirmed or c.not_person:
                continue
            if c.seen is not None and t - c.seen < 0.3:
                continue                      # seen right now: someone else
            d = abs(wrap180(c.x[0] - tr.x[0]))
            lim = min(self.reid_max_deg, max(self.merge_deg, 3 * math.sqrt(c.P[0, 0] + self.cam_sigma ** 2)))
            if d > lim:
                continue
            if c.width and tr.width and not 0.5 < tr.width / c.width < 2.0:
                continue
            score = d / lim
            if self.same_look is not None:
                llr = self.same_look(c, tr)
                if llr is not None:
                    if llr < -2.0:
                        continue              # near where they were, but someone else
                    score -= 0.1 * llr
                elif d > self.merge_deg:
                    unsure = True
            if bc is None or score < bc:
                best, bc = c, score
        if best is None:
            return
        if unsure and not final:
            self._pending[tr] = t + self.look_wait
            return
        self.events.append((t, f"#{tr.id} is #{best.id} again"
                            + (" (heard before)" if best.origin == "audio" else "")))
        best.x, best.P, best.t = tr.x.copy(), tr.P.copy(), tr.t
        best.seen, best.box, best.unseen_view = tr.seen, tr.box, 0.0
        best.width = tr.width or best.width
        best.origin, best.not_person, best.hits = "camera", False, max(best.hits, tr.hits)
        self.tracks.remove(tr)

    def absorb(self, old_id, into_id, t=None, why="same person"):
        """Track old_id is the same person as into_id (identity.IdentityBook found a stale
        duplicate: a remembered or heard track left behind when someone was found again under
        a new track): fold its sound history into into_id and drop it. False if either is gone."""
        old = next((x for x in self.tracks if x.id == old_id), None)
        into = next((x for x in self.tracks if x.id == into_id), None)
        if old is None or into is None or old is into:
            return False
        if old.heard is not None and (into.heard is None or old.heard > into.heard):
            into.heard, into.talk = old.heard, max(into.talk, old.talk)
        into.hits += old.hits
        into.born = min(into.born, old.born)
        self.tracks.remove(old)
        self.events.append((t if t is not None else into.t, f"#{old_id} is #{into_id} ({why})"))
        return True

    # -- sound ----------------------------------------------------------------------------------
    def _slack(self, tr, t):
        """How far from a seen person's box centre their voice may come from without counting
        as off: the mouth is rarely at the box's middle (an arm or a laptop widens the box,
        someone leans). voice_box of the box's angular width, at most voice_box_max deg, for
        people the camera saw in the last 2 s; 0 for everyone else."""
        if tr.origin != "camera" or tr.width is None or tr.seen is None or t - tr.seen > 2.0:
            return 0.0
        return min(self.voice_box_max, self.voice_box * tr.width)

    def sound(self, t, theta, peaks):
        """One ring's sources: [(deck bearing, height relative to the strongest), ...]."""
        self._deck(t, theta)
        turning = abs(self.deck_rate) > self.turn_rate
        for tr in self.tracks:
            self._predict(tr, t)
        ps = [((deg + theta) % 360.0, rel) for deg, rel in peaks]
        ra = (self.audio_sigma * (self.turn_noise if turning else 1.0)) ** 2
        cost = np.full((len(self.tracks), len(ps)), np.inf)
        for i, tr in enumerate(self.tracks):
            if not tr.confirmed and tr.origin == "camera":
                continue
            sl = self._slack(tr, t)
            for j, (deg, _) in enumerate(ps):
                dd = max(0.0, abs(wrap180(deg - tr.x[0])) - sl)   # inside the box's slack: on them
                if dd <= self.audio_gate:
                    cost[i, j] = dd ** 2 / (tr.P[0, 0] + ra)
        used = set()
        for i, j in assign(cost, max(self.gate, 3.0) ** 2):
            tr, (deg, rel) = self.tracks[i], ps[j]
            used.add(j)
            tr.voice = [v for v in tr.voice if t - v[0] < self.voice_s] + [(t, deg, rel)]
            if tr.origin == "camera" and len(tr.voice) < self.voice_n:
                continue                      # a single peak may be an echo: wait for the next
            tr.heard = t
            tr.talk = min(1.0, tr.talk + 0.25 * rel)
            if tr.seen is None or t - tr.seen > 0.5:        # the camera doesn't see them now
                med = float(np.median([wrap180(v[1] - tr.x[0]) for v in tr.voice]))
                self._update(tr, tr.x[0] + med, ra, rate=False)   # a voice is too rough for a rate
            if tr.origin == "audio":
                tr.hits += 1
                if not tr.confirmed and tr.hits >= self.audio_confirm:
                    tr.confirmed = True
                    self.events.append((t, f"#{tr.id} heard at {tr.deg:.0f} deg, not in view"))
        for j, (deg, rel) in enumerate(ps):
            if j in used or rel < self.spawn_rel or turning:
                continue
            if any(abs(wrap180(deg - tr.x[0])) - self._slack(tr, t) < self.audio_gate for tr in self.tracks):
                continue
            self._new(t, deg, ra * 4, "audio")
        self._prune(t)

    # -- bookkeeping ---------------------------------------------------------------------------
    def _prune(self, t):
        keep = []
        for tr in self.tracks:
            gone = None
            last = max(x for x in (tr.seen, tr.heard, tr.born) if x is not None)
            if tr.origin == "camera" and not tr.confirmed and tr.unseen_view > self.drop_tentative_s:
                gone = ""
            elif tr.origin == "camera" and tr.unseen_view > self.drop_view_s:
                gone = "left the picture"
            elif (tr.origin == "camera" and tr.hits < self.remember_hits and tr.heard is None
                  and tr.seen is not None and t - tr.seen > 0.5 and self.theta is not None
                  and not self.in_view(tr.x[0], self.theta[1])):
                gone = ""                         # seen too briefly to remember out of view
            elif tr.origin == "audio" and not tr.confirmed and t - (tr.heard or tr.born) > self.audio_drop_s:
                gone = ""
            elif tr.origin == "audio" and tr.unseen_view > self.drop_view_s and not tr.not_person:
                tr.not_person = True
                self.events.append((t, f"#{tr.id} at {tr.deg:.0f} deg: sound, nobody there"))
            elif tr.not_person and t - (tr.heard or tr.born) > self.sound_memory_s:
                gone = ""
            elif t - last > (self.memory_s if tr.speed < self.walking else self.memory_walking_s):
                gone = "forgotten"
            if gone is None:
                keep.append(tr)
            elif gone and tr.confirmed:
                self.events.append((t, f"#{tr.id} {gone}"))
        # an unconfirmed heard track next to a person: it is that person's voice
        people = [tr for tr in keep if tr.confirmed and tr.origin == "camera"]
        out = []
        for tr in keep:
            if tr.origin == "audio" and not tr.not_person:
                near = [p for p in people
                        if abs(wrap180(p.x[0] - tr.x[0])) < self.merge_deg + self._slack(p, t)]
                if near:
                    p = near[0]
                    if tr.heard is not None and (p.heard is None or tr.heard > p.heard):
                        p.heard, p.talk = tr.heard, max(p.talk, tr.talk)
                    continue
            out.append(tr)
        self.tracks = out
        for tr in self.tracks:                       # talk evidence fades
            if tr.heard is None or t - tr.heard > self.talk_hold:
                tr.talk *= 0.9

    # -- output ----------------------------------------------------------------------------------
    def talking(self, tr, t):
        return tr.heard is not None and t - tr.heard < self.talk_hold

    def kind(self, tr, t):
        if tr.not_person:
            return "sound"
        if tr.origin == "audio":
            return "heard"
        return "seen" if tr.seen is not None and t - tr.seen < 0.5 else "remembered"

    def people(self, t, theta=None):
        """Confirmed tracks: [{id, deg (room), deck_deg, sigma, kind, talking, in_view,
        seen_age, heard_age, width}], by id. kind: seen (in the picture now), remembered
        (seen before, out of sight now), heard (only heard so far), sound (heard, but the
        camera saw nobody there)."""
        theta = self.theta[1] if theta is None and self.theta else (theta or 0.0)
        out = []
        for tr in sorted(self.tracks, key=lambda x: x.id):
            if not tr.confirmed:
                continue
            out.append({"id": tr.id, "deg": round(tr.deg, 1),
                        "deck_deg": round((tr.deg - theta) % 360.0, 1),
                        "sigma": round(tr.sigma, 1), "kind": self.kind(tr, t),
                        "talking": self.talking(tr, t),
                        "in_view": self.in_view(tr.x[0], theta),
                        "seen_age": None if tr.seen is None else round(t - tr.seen, 2),
                        "heard_age": None if tr.heard is None else round(t - tr.heard, 2),
                        "width": None if tr.width is None else round(tr.width, 1)})
        return out

    def speaker(self, t):
        """The person talking now, or None: of those talking, the one with the strongest
        peaks over the last voice_s s (the ring's smoothing makes a voice that just
        stopped fade, and one that just started grow)."""
        cand = [tr for tr in self.tracks if tr.confirmed and not tr.not_person and self.talking(tr, t)]
        loud = lambda tr: sum(v[2] for v in tr.voice if t - v[0] < self.voice_s)
        return max(cand, key=lambda tr: (loud(tr), tr.heard), default=None)


def selftest():
    ok = True

    def check(name, cond):
        nonlocal ok
        print(("ok    " if cond else "FAIL  ") + name)
        ok &= bool(cond)

    c = np.array([[4.0, 1.0, 3.0], [2.0, 0.0, 5.0], [3.0, 2.0, 2.0]])
    check("hungarian finds the optimum", sorted(assign(c, 10)) == [(0, 1), (1, 0), (2, 2)])
    check("assign leaves out gated pairs", assign(np.array([[1.0, 50.0]]), 10) == [(0, 0)])
    check("assign with more rows than columns", sorted(assign(np.array([[5.0], [1.0]]), 10)) == [(1, 0)])

    tk = PersonTracker()
    p = lambda deg, w=12.0: {"deg": deg, "width": w, "box": [0.4, 0.2, 0.6, 0.9]}
    t = 0.0
    for _ in range(20):                       # one person straight ahead, deck at 0
        tk.camera(t, 0.0, [p(270.0)])
        t += 1 / 15
    pe = tk.people(t)
    check("one person confirmed", len(pe) == 1 and abs(pe[0]["deg"] - 270) < 1)
    pid = pe[0]["id"]
    for _ in range(30):                       # deck turns 120 deg away: out of the picture
        tk.camera(t, 120.0, [])
        t += 1 / 15
    pe = tk.people(t)
    check("kept while out of the picture", len(pe) == 1 and pe[0]["kind"] == "remembered")
    for _ in range(20):                       # and back: same id
        tk.camera(t, 0.0, [p(272.0)])
        t += 1 / 15
    pe = tk.people(t)
    check("same id when back in the picture", len(pe) == 1 and pe[0]["id"] == pid)
    for _ in range(40):                       # looking at them, they're gone
        tk.camera(t, 0.0, [])
        t += 1 / 15
    check("dropped when in view and not seen", not tk.people(t))
    for _ in range(12):                       # a voice from behind
        tk.sound(t, 0.0, [(90.0, 1.0)])
        t += 1 / 12
    pe = tk.people(t)
    check("heard track from sound alone", len(pe) == 1 and pe[0]["kind"] == "heard" and pe[0]["talking"])
    hid = pe[0]["id"]
    for _ in range(20):                       # deck turns 180: the camera sees a person there
        tk.camera(t, 180.0, [p(270.0)])
        t += 1 / 15
    pe = tk.people(t)
    check("heard track becomes the person seen", len(pe) == 1 and pe[0]["id"] == hid
          and pe[0]["kind"] == "seen")
    print("all ok" if ok else "FAILED")
    return ok


if __name__ == "__main__":
    import sys
    sys.exit(0 if selftest() else 1)
