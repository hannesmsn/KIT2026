#!/usr/bin/env python3
"""Turn the deck so the camera faces whoever is speaking; with several speakers, their centre.

Runs on the Jetson next to the camera receiver (software/comms) and the mic pipeline
(software/mics). It owns the servo port, so nothing else may use the servo meanwhile.

    cd ~/kit2026/servo
    python3 follow_speaker.py --check       # turns the camera 30 deg left: is the sign right?
    python3 follow_speaker.py               # follow the speakers (Ctrl-C stops the servo)
    python3 follow_speaker.py --dry-run     # same decisions, simulated servo, nothing moves
    python3 follow_speaker.py --selftest    # offline test of the logic, no servo or network
    python3 follow_speaker.py --web         # follow only while the camera page's switch is on

From the camera page (http://192.168.55.1:8080/, card "Camera turn"): the service
kit2026-follow-speaker runs this script with --web. The page's "Turn to the speaker" switch
reaches it inside every /sound event ("follow": {"enabled": ...}); while it is off, or /sound
stops arriving, the servo is stopped and its port closed, so sts3215.py and other tools can
use it. Twice a second the script POSTs its state (target and speakers in the deck's frame,
moving, errors) to /follow/status, which the page shows on the card, the 360 deg bar and the
compass.

Turn by a fixed angle (voice command "turn 30", software/voice/voice_commands.py): POST
/follow {"turn": deg} on the camera receiver reaches this script inside /sound as well
("follow": {"turn": {"id", "deg", "age"}}; + = to the right, clockwise seen from above).
The script takes the servo for it even while the switch is off, turns the deck by that
much the short way round (so at most 180 deg either way), and lets the servo go again once
there (or after 15 s). {"turn": null} cancels a turn on the way. While following, the
follower takes over again after the turn, so the voice commands switch following off first.

Where the speakers are
----------------------
The camera receiver serves the sound overlay's 360 deg ring as /sound (sound_overlay.py:
SRP-PHAT from doa_live's mic-pair correlations, one value per degree, smoothed over 0.6 s,
about 12 updates a second) and the deck mics' Whisper results as /speech. Both are in the
deck's frame, which turns with the camera. This script keeps the last seconds of rings in
the *room's* frame (deck bearing + deck angle from the servo tracker) and builds a speaker
map from them:

  --mode speech (default): only sound that Whisper turned into words counts. For every
      partial/final with text, the rings recorded between its t_start_ns and t_end_ns are
      added to the map. Claps, knocks and a fan don't move the camera. Reacts about 1-2 s
      after someone starts talking (Whisper's first partial comes after 1 s of speech).
  --mode sound: every ring louder than --gate counts at once. Faster, but any noise wins.
  --mode loudest: no map, no speakers: the centre of the loudest lobe of the overlay's
      follow ring (/sound "follow_ring": smoothed over 0.3 s, whatever the page's heatmap
      settings), median-filtered and smoothed over --aim-tau s. A new direction must be
      louder than --gate and --gate-rel times the background (--floor-pct); while someone is
      followed, another direction must also be --switch-rel as loud as them and stay the
      loudest for --jump-confirm s. Kept for --hold s. What the service runs for now.

The map fades with a half-life of --memory s, so people who take turns in a conversation
all stay on it. Its peaks (at least --min-sep deg apart, at least --rel of the strongest)
are the speakers:
  - one peak: aim at it. If the camera sees that person talking (/sound's speech_filter
    bearing: the people service's speaker with --people, else the YOLO box under the
    heat), aim at their bearing instead;
  - several peaks: aim at the centre of the smallest arc that holds them all. With
    --max-spread D, a group wider than D deg falls back to the strongest speaker.

The overlay turns its rings with the deck (angle_sender) and says in /sound ("deck") which
deck angle they are aligned to, so rings count while the deck turns too. With an older
overlay that doesn't say, new rings are ignored while the deck turns and for --settle s
after, since they would smear across the room.

Moving: wheel mode with a proportional speed controller on the tracker's unwrapped angle,
so the deck always takes the short way round and can be retargeted at any time. It starts
when the target is more than --deadband deg off and stops within --arrive deg, never
faster than the servo can brake within the error. In --mode loudest, while the aim moves
steadily (a talker walking), its speed is fed forward and the deck doesn't stop, so it
follows smoothly instead of stopping and starting.

tools/follow_sim.py runs this on the real overlay code with a simulated servo and talker.

Frames and sign: bearings are counterclockwise seen from above, camera at 270 deg on the
deck (as everywhere in this repo). The script assumes a growing servo angle turns the deck
counterclockwise seen from above. `--check` shows whether that is so; if the camera turned
right instead of left, add --invert.
"""

import argparse
import base64
import json
import logging
import math
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque

import numpy as np

log = logging.getLogger("follow_speaker")

CAMERA_DECK_DEG = 270.0       # the camera looks along -y of the deck (sound_overlay.CAMERA)


FULL_TURN_LEAD = 45.0   # deg: a full turn moves on to its next piece this far before the target


def wrap180(d):
    """Angle difference folded to -180..180."""
    return (d + 180.0) % 360.0 - 180.0


def smallest_arc(degs):
    """(start, width) of the smallest arc holding all bearings, counterclockwise from start."""
    a = sorted(d % 360.0 for d in degs)
    if len(a) == 1:
        return a[0], 0.0
    gaps = [(a[(i + 1) % len(a)] - a[i]) % 360.0 for i in range(len(a))]
    i = max(range(len(a)), key=lambda k: gaps[k])           # the largest empty gap
    return a[(i + 1) % len(a)], 360.0 - gaps[i]


def circ_smooth(x, sigma_deg=4.0):
    """Gaussian smoothing of a 360-bin ring, wrapping round."""
    r = int(3 * sigma_deg)
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma_deg) ** 2)
    k /= k.sum()
    return np.convolve(np.concatenate([x[-r:], x, x[:r]]), k, "valid")


def lobe_centre(ring, half=15.0):
    """Bearing (deg) of the centre of the ring's highest lobe: the mean of the bearings
    within +-half deg of the peak, weighted by how far each rises above 30 % of the peak.
    The ring is a sum of narrow spots, one per 40 ms; its highest point hops from one
    cluster of spots to the next as a talker walks, its centre moves along with them."""
    s = circ_smooth(np.asarray(ring, float), 3.0)
    i = int(np.argmax(s))
    h = int(half)
    idx = np.arange(i - h, i + h + 1)
    w = np.clip(s[idx % 360] - 0.3 * s[i], 0.0, None)
    if w.sum() <= 0:
        return float(i)
    return float(np.sum(idx * w) / w.sum()) % 360.0


# --- the speaker map (room frame) ----------------------------------------------------------
class SpeakerMap:
    """Evidence per room bearing (360 bins), fading with a half-life; speakers are its peaks."""

    def __init__(self, memory_s=8.0, rel=0.4, min_sep=25.0, min_evidence=0.15, max_spread=0.0):
        self.memory_s, self.rel, self.min_sep = memory_s, rel, min_sep
        self.min_evidence, self.max_spread = min_evidence, max_spread
        self.m = np.zeros(360)
        self.t_ns = None

    def _decay(self, t_ns):
        if self.t_ns is not None and t_ns > self.t_ns:
            self.m *= 0.5 ** ((t_ns - self.t_ns) / 1e9 / self.memory_s)
        if self.t_ns is None or t_ns > self.t_ns:
            self.t_ns = t_ns

    def add(self, ring_room, t_ns):
        self._decay(t_ns)
        self.m += ring_room

    def speakers(self, t_ns):
        """[(room bearing, evidence)], strongest first."""
        self._decay(t_ns)
        s = circ_smooth(self.m)
        top = float(s.max())
        if top < self.min_evidence:
            return []
        peak = (s >= np.roll(s, 1)) & (s > np.roll(s, -1)) & (s >= self.rel * top)
        out = []
        for i in sorted(np.flatnonzero(peak), key=lambda i: -s[i]):
            if all(abs(wrap180(i - j)) >= self.min_sep for j, _ in out):
                # sub-degree peak: parabola through the neighbours
                a, b, c = s[i - 1], s[i], s[(i + 1) % 360]
                den = a - 2 * b + c
                off = 0.5 * (a - c) / den if den < 0 else 0.0
                out.append(((i + off) % 360.0, float(b)))
        return out

    def target(self, t_ns):
        """(room bearing to aim at, speakers) or (None, [])."""
        sp = self.speakers(t_ns)
        if not sp:
            return None, sp
        if len(sp) == 1:
            return sp[0][0], sp
        start, width = smallest_arc([d for d, _ in sp])
        if self.max_spread and width > self.max_spread:
            return sp[0][0], sp
        return (start + width / 2) % 360.0, sp


# --- a stand-in servo for --dry-run and --selftest ----------------------------------------
class SimServo:
    """Wheel mode only: the angle follows the commanded speed (with a speed ramp)."""

    def __init__(self, clock=time.monotonic_ns, accel=600.0):
        self.clock, self.accel = clock, accel
        self.v = self.v_goal = 0.0
        self.angle = 0.0
        self.t = clock()
        self.hist = deque(maxlen=4000)
        self.hist.append((self.t, 0.0))
        self._lock = threading.Lock()

    def _advance(self):
        now = self.clock()
        dt = (now - self.t) / 1e9
        while dt > 0:
            step = min(dt, 0.005)
            dv = self.v_goal - self.v
            self.v += max(-self.accel * step, min(self.accel * step, dv))
            self.angle += self.v * step
            dt -= step
        self.t = now
        self.hist.append((now, self.angle))

    def spin(self, deg_s, acc=50):
        with self._lock:
            self._advance()
            self.v_goal = deg_s
        return deg_s

    def stop(self, acc=50):
        self.spin(0.0)

    def track(self):
        return self

    def angle_at(self, t_ns):
        with self._lock:
            self._advance()
            h = self.hist
            if t_ns >= h[-1][0]:
                return h[-1][1]
            for (t0, a0), (t1, a1) in zip(reversed(list(h)[:-1]), reversed(list(h)[1:])):
                if t0 <= t_ns:
                    return a0 + (a1 - a0) * (t_ns - t0) / max(t1 - t0, 1)
            return h[0][1]

    def close(self):
        self.stop()


# --- the follower --------------------------------------------------------------------------
class Follower:
    """Turns sound rings and speech events into a room-frame speaker map and drives the deck.

    sign: +1 if a growing servo angle turns the deck counterclockwise seen from above."""

    def __init__(self, servo, tracker, args, clock=time.monotonic_ns):
        # servo/tracker are None while the servo is released (--web, switch off)
        self.servo, self.tracker, self.a, self.clock = servo, tracker, args, clock
        self.sign = -1.0 if args.invert else 1.0
        self.map = SpeakerMap(args.memory, args.rel, args.min_sep, args.min_evidence,
                              args.max_spread)
        self.hist = deque()            # (t_ns, dt_s, ring_room): the last seconds of rings
        self.utt_done = {}             # utt -> t_ns up to which its rings are in the map
        self.speech_off = deque(maxlen=20)   # arrival - end of speech, per Whisper result
        self.visual = None             # (t_ns, room bearing): the person the camera sees talking
        self.lock = threading.Lock()
        self.last_ring_t = None
        self.moving = False
        self.cmd = 0.0
        self.override = None           # fixed room target (--check)
        self.turn_id = None            # the last turn request seen in /sound (voice "turn 30")
        self.turn_req = None           # requested turn not started yet: deg, + = right
        self.turn_target = None        # room bearing of the turn under way
        self.turn_until = 0            # give up the turn after this (clock ns)
        self.turn_queue = []           # the rest of a full turn ("turn 360"): pieces of <= 120 deg
        self.last_report = None
        self.sound_ok = self.speech_ok = False
        self.rings = self.utts = 0
        self.page_enabled, self.page_t = False, None   # the page's switch, from /sound
        self.session = 0               # counts attach(): the tracker's angle restarts at 0
        self.theta_last = 0.0
        self.error = None              # type: str | None
        self.turn_from = None          # servo angle where the current turn started
        self.turn_t = 0
        self.loud = None               # --mode loudest: (t_ns, room bearing, level)
        self.levels = deque()          # --mode loudest: (t_ns, level) of the last 10 s
        self.aim = None                # --mode loudest: smoothed room bearing (unwrapped)
        self.aim_t = None              # when it last took a measurement
        self.aim_v = 0.0               # how fast it moves, deg/s counterclockwise (room frame)
        self.aim_level = 0.0           # how loud whom it follows typically is (~2 s average)
        self.aim_hist = deque()        # (t_ns, unwrapped aim) of the last --vel-window s
        self.cand = None               # a far-off loud direction to confirm: (deg, first seen, last seen)
        self.recent = deque(maxlen=5)  # the last loud directions near the aim (median of 3)
        self.aligned = False           # the last ring came with the deck angle it is aligned to
        self.tag = "%d-" % os.getpid()
        self.trace = None              # --trace: a deque of CSV lines for trace_writer

    def session_tag(self):
        """Names this servo session for the sound overlay (angle_sender, /sound "deck")."""
        return self.tag + str(self.session)

    # the servo: held only while following
    def wanted(self, now=None):
        """Should the servo be held? Always without --web; with it, while the page's switch
        is on and /sound is still arriving (it carries the switch)."""
        if not self.a.web or self.turn_req is not None or self.turn_target is not None:
            return True
        now = self.clock() if now is None else now
        return self.page_enabled and self.page_t is not None and now - self.page_t < 3e9

    def attach(self, servo, tracker):
        # Start from a known state: a process killed mid-turn can leave the servo spinning
        # in wheel mode, and drive() only sends a stop when it thinks it is turning.
        servo.stop(acc=self.a.acc)
        with self.lock:
            self.session += 1
            self.servo, self.tracker = servo, tracker
            self.moving, self.cmd, self.error = False, 0.0, None
            self.last_report = None
            self.turn_target = None    # in the last session's frame: start it again

    def tracker_alive(self):
        th = getattr(self.tracker, "_thread", None)
        return th is None or th.is_alive()

    def detach(self):
        servo = self.servo
        with self.lock:
            self.servo = self.tracker = None
            self.moving, self.cmd = False, 0.0
        if servo is not None:
            servo.close()

    def status(self):
        """What the page shows (POST /follow/status): target and speakers in the deck's frame."""
        tracker = self.tracker
        st = {"web": self.a.web, "active": tracker is not None, "dry_run": self.a.dry_run,
              "mode": self.a.mode, "error": self.error, "moving": self.moving,
              "turning_by_request": self.turn_req is not None or self.turn_target is not None
              or bool(self.turn_queue),
              "target_deck": None, "speakers_deck": []}
        if tracker is not None:
            theta = self.theta()
            tgt, sp = self.target(self.clock())
            deck = lambda d: round((d - self.sign * theta) % 360.0, 1)
            st["target_deck"] = None if tgt is None else deck(tgt)
            st["speakers_deck"] = [deck(d) for d, _ in sp]
        return st

    # frames
    def theta(self, t_ns=None):
        tracker = self.tracker
        if tracker is None:
            return self.theta_last
        t = self.clock() if t_ns is None else t_ns
        # The tracker stores a sample only when the position changes, and angle_at()
        # extrapolates the last two samples without limit. Once the servo stops, that
        # would keep "turning" the deck in our books. Past the newest sample (the servo
        # updates every ~1 ms while it moves), take the newest angle as it is.
        latest = tracker.latest() if hasattr(tracker, "latest") else None
        if latest is not None and t > latest.t_ns + 5_000_000:
            a = latest.angle_deg
        else:
            a = tracker.angle_at(t)
        if a is None:
            return self.theta_last
        if t_ns is None:
            self.theta_last = a
        return a

    def deck_to_room(self, deck_deg, theta):
        return (deck_deg + self.sign * theta) % 360.0

    def camera_room(self, theta=None):
        return self.deck_to_room(self.a.camera_deg, self.theta() if theta is None else theta)

    def settled(self, t_ns):
        """True if the deck held still over the last --settle s before t_ns."""
        if self.tracker is None:
            return False                # no angle: can't put the ring in the room's frame
        back = t_ns - int(self.a.settle * 1e9)
        return abs(self.theta(t_ns) - self.theta(back)) < 2.0 and not self.moving

    # input: one /sound snapshot
    def on_sound(self, snap, t_rx_ns=None):
        t_rx_ns = self.clock() if t_rx_ns is None else t_rx_ns
        if self.trace is not None:
            self.trace.append("r,%d,%d,%s\n" % (t_rx_ns, self.session, snap.get("lag_ms")))
        fol = snap.get("follow")
        if fol is not None:
            self.page_enabled, self.page_t = bool(fol.get("enabled")), t_rx_ns
            self.on_turn_request(fol.get("turn"), t_rx_ns)
        if not snap.get("connected") or "ring" not in snap:
            return
        self.sound_ok = True
        lag = (snap.get("lag_ms") or 100) / 1000.0
        t = t_rx_ns - int(lag * 1e9)                       # when that audio was heard
        # the overlay's ring for following (its own smoothing and scale, whatever the page's
        # heatmap settings); an older overlay has only the heatmap's ring
        key = "follow_ring" if "follow_ring" in snap else "ring"
        level = float(snap.get("follow_level" if key == "follow_ring" else "level") or 0.0)
        ring = np.frombuffer(base64.b64decode(snap[key]), np.uint8).astype(float) / 255.0
        ring *= max(level, 1.0)                            # back to absolute (units of ref)
        with self.lock:
            dt = 0.0 if self.last_ring_t is None else min(max((t - self.last_ring_t) / 1e9, 0.0), 0.25)
            self.last_ring_t = t
            if self.tracker is None:
                return
            # The overlay turns its ring with the deck (our angle_sender) and says which of our
            # deck angles the ring is aligned to: the picture's, ~0.1-0.2 s old. With that the
            # ring is in the room's frame mid-turn too, so the deck can follow while it turns.
            # An overlay without it (or not yet on our session): only rings while the deck
            # has held still for --settle s count.
            deck = snap.get("deck") or {}
            self.aligned = deck.get("session") == self.session_tag() and deck.get("deg") is not None
            if self.aligned:
                turn = float(deck["deg"])              # deck turn, counterclockwise from above
            elif self.settled(t):
                turn = self.sign * self.theta(t)
            else:
                return
            to_room = lambda d: (d + turn) % 360.0
            room = np.roll(ring, int(round(turn)) % 360)
            self.rings += 1
            vis = (snap.get("speech_filter") or {}).get("deg")
            if vis is not None:
                self.visual = (t, to_room(float(vis)))
            if self.a.mode == "loudest":
                # straight from this ring: the overlay already smooths it over 0.6 s. It must
                # stand out from the background: --gate-rel times the level the quietest
                # --floor-pct % of the last 10 s stayed under (a hall's chatter is loud too;
                # not the median, which a talker who keeps talking raises to their own level),
                # and at least --gate.
                self.levels.append((t, level))
                while t - self.levels[0][0] > 10e9:
                    self.levels.popleft()
                floor = float(np.percentile([v for _, v in self.levels], self.a.floor_pct))
                if level >= self.a.gate:
                    peak = to_room(lobe_centre(ring, self.a.lobe))
                    # Whom the deck follows (within --jump deg of the aim) only needs to be
                    # --near-rel as loud as they were lately: a talker who keeps talking is
                    # the background level, so that one mustn't count. Another direction must stand
                    # out (--gate-rel) and, while someone is followed, be about as loud as
                    # them (--switch-rel): in their pauses the ring's peak wanders off to
                    # the room's chatter, which must not take the camera.
                    following = self.aim is not None and t - self.aim_t <= self.a.hold * 1e9
                    near = following and abs(wrap180(peak - self.aim)) <= self.a.jump
                    if near:
                        ok = level >= self.a.near_rel * self.aim_level
                    else:
                        ok = level >= self.a.gate_rel * floor and                             (not following or level >= self.a.switch_rel * self.aim_level)
                    if ok:
                        self.update_aim(t, peak, level)
                return
            if self.a.mode == "sound":
                if level >= self.a.gate:
                    self.map.add(room * dt, t)
                return
            self.hist.append((t, dt, room))
            while self.hist and t - self.hist[0][0] > 30e9:
                self.hist.popleft()

    def update_aim(self, t, deg, level):
        """--mode loudest: one loud direction (room frame) into the smoothed aim. Close to
        the aim (within --jump deg) the median of the last three is smoothed in over
        --aim-tau s, so the deck follows a talker who moves without twitching at every ring
        or reflection. Farther off, it must stay the loudest for --jump-confirm s (another
        talker, not a burst of echo, which lingers in the ring for a snapshot or two) and
        then is taken as it is."""
        if self.aim is None or t - self.aim_t > self.a.hold * 1e9:
            self.aim, self.cand, self.aim_level = deg, None, 0.0
            self.aim_hist.clear()
            self.recent.clear()
        else:
            d = wrap180(deg - self.aim)
            if abs(d) > self.a.jump:
                c = self.cand
                if c is not None and abs(wrap180(deg - c[0])) < self.a.jump:
                    self.cand = c = (deg, c[1], t)             # seen again
                elif c is None or t - c[2] > 0.25e9:
                    self.cand = (deg, t, t)                    # a new one (one odd ring is skipped)
                    return
                else:
                    return
                if t - c[1] < self.a.jump_confirm * 1e9:
                    return
                self.aim, self.cand, self.aim_level = deg, None, 0.0
                self.aim_hist.clear()          # another talker: the old one's motion is gone
                self.recent.clear()
            else:
                self.cand = None
                self.recent.append(self.aim + d)
                d = float(np.median(self.recent)) - self.aim
                dt = min(max((t - self.aim_t) / 1e9, 0.0), 0.25)
                self.aim += (1.0 - math.exp(-dt / max(self.a.aim_tau, 1e-3))) * d
        if self.aim_level <= 0 or self.aim_t is None:
            self.aim_level = level
        else:                                   # their typical level: averaged over ~2 s
            self.aim_level += (level - self.aim_level) * (1 - math.exp(-max(t - self.aim_t, 0) / 2e9))
        self.aim_t = t
        self.loud = (t, self.aim % 360.0, level)
        if self.trace is not None:
            self.trace.append("m,%d,%d,%.2f,%.2f,%.2f\n" % (t, self.session, deg, self.aim, level))
        # its speed: a straight line through the last --vel-window s (so the deck keeps up
        # with a talker who walks, instead of stopping and starting again)
        self.aim_hist.append((t, self.aim))
        while t - self.aim_hist[0][0] > self.a.vel_window * 1e9:
            self.aim_hist.popleft()
        # Only a steady motion counts (a line explains most of the aim's wobble over the
        # window), so a talker who stands still doesn't get one.
        v = 0.0
        h = self.aim_hist
        if len(h) >= 5 and t - h[0][0] >= 0.6 * self.a.vel_window * 1e9:
            ts = np.array([x[0] for x in h], float) / 1e9
            ts -= ts[-1]
            ys = np.array([x[1] for x in h], float)
            slope, icpt = np.polyfit(ts, ys, 1)
            tot = float(np.sum((ys - ys.mean()) ** 2))
            r2 = 1.0 - float(np.sum((ys - slope * ts - icpt) ** 2)) / tot if tot > 1e-9 else 0.0
            # and still on the move right now (the last ~0.35 s): once the aim stops, at the
            # end of a step or when the talker stops walking, so does the feed-forward
            last = ts >= -0.35
            recent = float(np.polyfit(ts[last], ys[last], 1)[0]) if last.sum() >= 3 else 0.0
            if abs(slope) >= self.a.vel_min and r2 >= self.a.vel_r2 and recent * slope > 0:
                v = math.copysign(min(abs(slope), abs(recent), 40.0), slope)
        self.aim_v = v

    # input: a turn request (voice command "turn 30"), inside /sound "follow"
    def on_turn_request(self, req, now):
        if not isinstance(req, dict) or req.get("id") is None or req.get("id") == self.turn_id:
            return
        self.turn_id = req["id"]
        if (req.get("age") or 0.0) > 5.0:
            return                     # from before this script started: not for us
        deg = req.get("deg")
        with self.lock:
            if deg is None:
                if self.turn_req is not None or self.turn_target is not None:
                    log.info("turn cancelled")
                self.turn_req = self.turn_target = None
                self.turn_queue = []
                return
            deg = float(deg)
            if abs(deg) >= 355:        # "turn 360": all the way round, in pieces the target
                n = math.ceil(abs(deg) / 120.0)   # bearing can tell apart (not 0 = 360)
                self.turn_queue = [deg / n] * n
                self.turn_req = self.turn_queue.pop(0)
                log.info("turn request: %+.0f deg (+ = right) in %d pieces", deg, n)
            else:
                self.turn_queue = []
                self.turn_req = wrap180(deg)
                log.info("turn request: %+.0f deg (+ = right)", self.turn_req)
            self.turn_until = now + int(15e9)

    # input: one Whisper result
    def on_speech(self, ev):
        if ev.get("type") not in ("partial", "final") or not (ev.get("text") or "").strip():
            return
        t0, t1, utt = ev.get("t_start_ns"), ev.get("t_end_ns"), ev.get("utt")
        if t0 is None or t1 is None:
            return
        self.speech_ok = True
        # Whisper stamps with the Jetson's monotonic clock. Run elsewhere (a laptop), that is
        # another clock: map it by the arrival time minus Whisper's run time.
        self.speech_off.append(self.clock() - t1 - int((ev.get("infer_ms") or 0) * 1e6))
        off = min(self.speech_off)
        if abs(off) > 5e9:
            t0, t1 = t0 + off, t1 + off
        with self.lock:
            done = self.utt_done.get(utt, t0)
            ev_sum = np.zeros(360)
            n = 0
            for t, dt, room in self.hist:
                if done < t <= t1:
                    ev_sum += room * dt
                    n += 1
            if n:
                self.map.add(ev_sum, t1)
                self.utts += 1
            self.utt_done[utt] = max(done, t1)
            if len(self.utt_done) > 200:
                for k in list(self.utt_done)[:100]:
                    del self.utt_done[k]
        log.debug("speech utt %s %.1f s: %d rings, %r", utt, (t1 - t0) / 1e9, n, ev.get("text"))

    # decide and drive
    def target(self, now):
        if self.override is not None:
            return self.override, []
        if self.turn_target is not None:
            return self.turn_target, []
        if self.a.mode == "loudest":
            loud = self.loud
            if loud is None or now - loud[0] > self.a.hold * 1e9:
                return None, []
            # where the talker is now: the ring lags (it smooths, and it is a few 1/12 s
            # snapshots old), so carry a moving aim on by its speed, --lead s ahead (at most
            # 1 s since the last ring, at most 10 deg)
            ahead = min((now - loud[0]) / 1e9 + self.a.lead, 1.0)
            tgt = (loud[1] + max(-10.0, min(10.0, self.aim_v * ahead))) % 360.0
            return tgt, [(tgt, loud[2])]
        with self.lock:
            tgt, sp = self.map.target(now)
            vis = self.visual
        if tgt is not None and len(sp) == 1 and vis is not None and not self.a.no_visual \
                and now - vis[0] < 0.6e9 and abs(wrap180(vis[1] - tgt)) < 20:
            tgt = vis[1]               # the speaking person's box: steadier than the audio peak
        return tgt, sp

    def step(self):
        if self.tracker is None:
            return
        now = self.clock()
        theta = self.theta(now)
        cam = self.camera_room(theta)
        with self.lock:
            if self.turn_req is not None:          # + = right = clockwise = -counterclockwise
                self.turn_target = (cam - self.turn_req) % 360.0
                self.turn_req = None
                self.moving = False                # decide afresh below, even mid-turn
            if self.turn_target is not None and now > self.turn_until:
                log.warning("turn request: not there after 15 s, giving up")
                self.turn_target = None
                self.turn_queue = []
        tgt, sp = self.target(now)
        self.report(tgt, sp, cam)
        if tgt is None:
            self.drive(0.0)
            self.moving = False
            return
        err = wrap180(tgt - cam)       # deck turn needed, counterclockwise from above
        if self.turn_target is not None and self.turn_queue and abs(err) < FULL_TURN_LEAD:
            # a full turn: the next piece's target before this one is reached, so the deck
            # never slows down in between (left: < 45 + 120 deg, still the right way round)
            with self.lock:
                piece = self.turn_queue.pop(0)
                self.turn_target = (self.turn_target - piece) % 360.0
                self.turn_until = now + int(15e9)
            tgt = self.turn_target
            err = wrap180(tgt - cam)
        ff = self.aim_v if self.a.mode == "loudest" else 0.0   # the talker's own motion
        if not self.moving and abs(err) > self.a.deadband:
            self.moving = True
        # stop once there, unless the talker is still on the move (then keep up smoothly)
        if self.moving and abs(err) < self.a.arrive and abs(ff) < self.a.vel_min:
            self.moving = False
        if not self.moving:
            self.drive(0.0)
            if self.turn_target is not None:
                with self.lock:
                    if self.turn_queue:        # a full turn: on to the next piece, from the
                        piece = self.turn_queue.pop(0)          # last target (no drift)
                        self.turn_target = (self.turn_target - piece) % 360.0
                        self.turn_until = now + int(15e9)
                        log.info("turn request: piece done, %d to go", len(self.turn_queue) + 1)
                    else:
                        log.info("turn request: done (%.1f deg off)", abs(err))
                        self.turn_target = None    # back to following, or the servo is let go
            return
        # proportional plus the talker's speed, and on the way in never faster than the
        # servo can brake within the error (it ramps at --acc), so it slows down into the
        # target instead of overshooting
        brake = 0.6 * max(self.a.acc, 1) * 100 * 360 / 4096           # deg/s^2
        v = self.a.kp * err + ff
        lim = max(math.sqrt(2 * brake * abs(err)), abs(ff))
        v = max(-lim, min(lim, v))
        if abs(err) > self.a.arrive and abs(v) < self.a.min_speed and v * err >= 0:
            v = math.copysign(self.a.min_speed, err)
        v = max(-self.a.max_speed, min(self.a.max_speed, v))
        self.drive(round(v, 1) * self.sign)
        if self.trace is not None:
            self.trace.append("s,%d,%d,%.3f,%.2f,%.2f,%.1f,%.1f\n"
                              % (now, self.session, theta, tgt, err, self.cmd, ff))
        self.check_stall(now, theta)

    def check_stall(self, now, theta):
        """A turn that hasn't moved the servo 2 deg in 0.8 s: stop, say why (protection flags)."""
        if self.turn_from is None or now - self.turn_t < 0.8e9 or abs(theta - self.turn_from) >= 2.0:
            return
        flags = getattr(getattr(self.servo, "bus", None), "status_flags", 0) or 0
        try:
            from sts3215 import decode_status
            why = decode_status(flags)
        except ImportError:
            why = "0x%02x" % flags
        self.error = ("servo doesn't turn (%+.0f deg/s for 0.8 s, moved %.1f deg; servo status: %s)"
                      % (self.cmd, theta - self.turn_from, why))
        log.warning(self.error)
        self.drive(0.0)
        self.moving = False
        self.loud = self.aim = None    # don't retry the same target straight away
        self.turn_req = self.turn_target = None
        self.turn_queue = []

    def drive(self, deg_s):
        servo = self.servo
        if servo is None:
            return
        if abs(deg_s - self.cmd) < 1.0 and not (deg_s == 0.0 and self.cmd != 0.0):
            return
        theta = self.theta()
        log.debug("servo speed %+.0f deg/s (angle %.1f deg)", deg_s, theta)
        if deg_s != 0.0 and (self.cmd == 0.0 or self.cmd * deg_s < 0):
            # a new turn (or a reversal: the servo first brakes, so measure from here)
            self.turn_from, self.turn_t = theta, self.clock()
            log.debug("turning: servo at %.1f deg, %+.0f deg/s", theta, deg_s)
        elif deg_s == 0.0 and self.turn_from is not None:
            log.debug("stopped: the servo turned %+.1f deg", theta - self.turn_from)
            if abs(theta - self.turn_from) >= 2.0:
                self.error = None          # it moves again
            self.turn_from = None
        self.cmd = deg_s
        if self.trace is not None:
            self.trace.append("c,%d,%d,%.1f\n" % (self.clock(), self.session, deg_s))
        t_w = time.monotonic_ns()
        if deg_s == 0.0:
            servo.stop(acc=self.a.acc)
        else:
            servo.spin(deg_s, acc=self.a.acc)
        if self.trace is not None:
            self.trace.append("w,%d,%d,%.2f\n" % (t_w, self.session, (time.monotonic_ns() - t_w) / 1e6))

    def rel_cw(self, room_deg, cam):
        """Bearing seen from the camera, clockwise from above (+ = right, like sound_map.py)."""
        return -wrap180(room_deg - cam)

    def report(self, tgt, sp, cam):
        key = (None if tgt is None else round(tgt / 5), len(sp))
        if key == self.last_report:
            return
        self.last_report = key
        if tgt is None:
            log.info("no speaker: holding")
            return
        who = ", ".join("%+.0f deg (%.2f)" % (self.rel_cw(d, cam), e) for d, e in sp)
        what = "turn request" if self.turn_target is not None else             "loudest sound" if self.a.mode == "loudest" else "speaker" if len(sp) == 1 else "centre of %d speakers" % len(sp) if sp else "target"
        log.info("%s at %+.0f deg from the camera%s", what, self.rel_cw(tgt, cam),
                 "  [speakers: %s]" % who if len(sp) > 1 else "")


# --- event streams -------------------------------------------------------------------------
def sse_reader(url, handle, name, stop):
    """Reads a server-sent-events stream, calls handle(json) per event; reconnects."""
    warned = False
    while not stop.is_set():
        try:
            with urllib.request.urlopen(url, timeout=15) as r:
                log.info("%s: connected to %s", name, url)
                warned = False
                while not stop.is_set():
                    line = r.readline()
                    if not line:
                        break
                    if line.startswith(b"data: "):
                        try:
                            handle(json.loads(line[6:]))
                        except Exception:
                            log.exception("%s: bad event", name)
        except (urllib.error.URLError, OSError) as e:
            if not warned:
                log.warning("%s: %s not reachable (%s); retrying", name, url, e)
                warned = True
        stop.wait(2.0)


# --- self-test -----------------------------------------------------------------------------
def selftest():
    def ring(*peaks, width=8.0):
        x = np.arange(360)
        r = np.zeros(360)
        for deg, amp in peaks:
            r += amp * np.exp(-0.5 * (wrap180(x - deg) / width) ** 2)
        return r

    ok = True

    def check(name, got, want, tol=2.0):
        nonlocal ok
        good = got is not None and abs(wrap180(got - want)) <= tol
        ok &= good
        print("%-46s %s  (got %s, want %.1f)" % (name, "ok  " if good else "FAIL",
                                                  None if got is None else "%.1f" % got, want))

    t = 0
    m = SpeakerMap()
    m.add(ring((100, 1.0)), t)
    check("one speaker", m.target(t)[0], 100)
    m = SpeakerMap()
    m.add(ring((80, 1.0), (140, 0.7)), t)
    check("two speakers: centre", m.target(t)[0], 110)
    m = SpeakerMap()
    m.add(ring((350, 1.0), (30, 0.8)), t)
    check("two speakers across 0 deg: centre", m.target(t)[0], 10)
    m = SpeakerMap()
    m.add(ring((80, 1.0), (140, 0.2)), t)
    check("second one too quiet: main speaker", m.target(t)[0], 80)
    m = SpeakerMap()
    m.add(ring((0, 1.0), (100, 0.9), (200, 0.8)), t)
    check("three speakers: centre of the smallest arc", m.target(t)[0], 100)
    m = SpeakerMap(max_spread=90)
    m.add(ring((0, 1.0), (100, 0.9), (200, 0.8)), t)
    check("three speakers, --max-spread 90: main", m.target(t)[0], 0)
    m = SpeakerMap(memory_s=2)
    m.add(ring((80, 1.0)), 0)
    m.add(ring((200, 1.0)), int(6e9))
    check("old speaker fades out", m.target(int(6e9))[0], 200)
    m = SpeakerMap()
    m.add(ring((80, 0.05)), 0)
    good = m.target(0)[0] is None
    ok &= good
    print("%-46s %s" % ("too little evidence: no target", "ok  " if good else "FAIL"))

    # closed loop on a simulated deck and fake streams, fast-forwarded
    for mode, invert, want in (("speech", False, 80), ("speech", True, 80),
                               ("loudest", False, 40), ("loudest", True, 40)):
        clk = [0]
        clock = lambda: clk[0]
        servo = SimServo(clock)
        args = build_parser().parse_args(["--dry-run", "--mode", mode]
                                         + (["--invert"] if invert else []))
        f = Follower(servo, servo, args, clock)
        sign = -1.0 if invert else 1.0
        speakers = [(40.0, 1.0), (120.0, 0.8)]      # room bearings
        utt = 0
        for k in range(int(30 / 0.04)):
            clk[0] += int(0.04e9)
            th = servo.angle_at(clk[0])
            deck = [((d - sign * th) % 360, a) for d, a in speakers]
            snap = {"connected": True, "lag_ms": 0, "level": 3.0 if k % 10 == 0 else 1.0,
                    "ring": base64.b64encode((np.clip(ring(*deck), 0, 1) * 255).astype(np.uint8)).decode()}
            f.on_sound(snap, clk[0])
            if k % 25 == 24:                       # a Whisper partial every second
                f.on_speech({"type": "partial", "utt": utt, "text": "hallo",
                             "t_start_ns": clk[0] - int(1e9), "t_end_ns": clk[0]})
                utt += 1
            f.step()
        check("closed loop, %s%s: camera on the %s" % (mode, " --invert" if invert else "",
              "centre" if mode == "speech" else "loudest"), f.camera_room(), want, tol=args.deadband)
    # turn requests (voice "turn 30"): + = right = clockwise, the short way, then let go
    for invert in (False, True):
        clk = [0]
        clock = lambda: clk[0]
        servo = SimServo(clock)
        args = build_parser().parse_args(["--dry-run", "--web", "--mode", "loudest"]
                                         + (["--invert"] if invert else []))
        f = Follower(servo, servo, args, clock)
        quiet = {"connected": True, "lag_ms": 0, "level": 0.0,
                 "ring": base64.b64encode(bytes(360)).decode()}
        start = f.camera_room()
        steps = []
        for rid, deg in ((1, 90), (2, -30), (3, 250)):     # 250 right = 110 left
            for k in range(int(8 / 0.04)):
                clk[0] += int(0.04e9)
                f.on_sound(dict(quiet, follow={"enabled": False,
                                               "turn": {"id": rid, "deg": deg, "age": 0.1}}),
                           clk[0])
                f.step()
            steps.append(f.camera_room())
        tag = " --invert" if invert else ""
        check("turn 90 right%s" % tag, steps[0], start - 90, tol=args.deadband)
        check("then 30 left%s" % tag, steps[1], start - 60, tol=args.deadband)
        check("then 250 right = 110 left%s" % tag, steps[2], start + 50, tol=args.deadband)
        good = not f.wanted() and f.turn_target is None
        ok &= good
        print("%-46s %s" % ("servo let go after the turn%s" % tag, "ok  " if good else "FAIL"))
        # "turn 360": once all the way round (right = clockwise = the room bearing goes down)
        prev, moved, stalls, going = f.camera_room(), 0.0, 0, False
        for k in range(int(25 / 0.04)):
            clk[0] += int(0.04e9)
            f.on_sound(dict(quiet, follow={"enabled": False, "turn": {"id": 4, "deg": 360, "age": 0.1}}),
                       clk[0])
            f.step()
            cur = f.camera_room()
            moved += wrap180(cur - prev)
            prev = cur
            if abs(f.cmd) > 30:
                going = True
            elif going and abs(moved) < 300:       # slowed right down before the end
                stalls += 1
        check("turn 360: once round%s" % tag, moved, -360.0, tol=3 * args.deadband)
        good = stalls == 0
        ok &= good
        print("%-46s %s  (%d slow steps on the way)" % ("turn 360: one continuous motion%s" % tag,
                                                     "ok  " if good else "FAIL", stalls))
        good = not f.wanted() and f.turn_target is None and not f.turn_queue
        ok &= good
        print("%-46s %s" % ("servo let go after the full turn%s" % tag, "ok  " if good else "FAIL"))
    print("self-test", "passed" if ok else "FAILED")
    return ok


# --- main ----------------------------------------------------------------------------------
def build_parser():
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sound-url", default="http://127.0.0.1:8080/sound",
                    help="the camera receiver's sound ring (server-sent events)")
    ap.add_argument("--speech-url", default="http://127.0.0.1:8080/speech",
                    help="the deck mics' Whisper results (server-sent events)")
    ap.add_argument("--mode", choices=["speech", "sound", "loudest"], default="speech",
                    help="speech: only sound Whisper turned into words counts (default); "
                         "sound: any sound above --gate; loudest: the loudest direction right now")
    ap.add_argument("--gate", type=float, default=0.5,
                    help="--mode sound/loudest: minimum ring level (the page's level, 1 = full scale)")
    ap.add_argument("--gate-rel", type=float, default=1.5,
                    help="--mode loudest: and this many times the background level (--floor-pct)")
    ap.add_argument("--floor-pct", type=float, default=20.0,
                    help="--mode loudest: background level = this percentile of the last 10 s")
    ap.add_argument("--hold", type=float, default=2.0,
                    help="--mode loudest: keep the last loud direction this long, s")
    ap.add_argument("--aim-tau", type=float, default=0.25,
                    help="--mode loudest: smoothing of the loud direction, s")
    ap.add_argument("--switch-rel", type=float, default=0.6,
                    help="--mode loudest: while following someone, another direction must be "
                         "this loud relative to them (their level of the last ~2 s)")
    ap.add_argument("--near-rel", type=float, default=0.25,
                    help="--mode loudest: and whom it follows must still be this loud "
                         "relative to their level of the last ~2 s to move the aim")
    ap.add_argument("--lobe", type=float, default=15.0,
                    help="--mode loudest: the loud direction is the centre of the ring's "
                         "highest lobe within +- this (deg) of its peak")
    ap.add_argument("--lead", type=float, default=0.0,
                    help="--mode loudest: aim this far (s) ahead of a talker who moves")
    ap.add_argument("--vel-window", type=float, default=0.8,
                    help="--mode loudest: the talker's speed from this much of the aim, s")
    ap.add_argument("--vel-min", type=float, default=3.0,
                    help="--mode loudest: slower than this (deg/s) counts as standing still")
    ap.add_argument("--vel-r2", type=float, default=0.6,
                    help="--mode loudest: how well a line must fit the aim's path to count as motion")
    ap.add_argument("--jump", type=float, default=25.0,
                    help="--mode loudest: a loud direction this far (deg) from the aim must "
                         "stay the loudest for --jump-confirm s before the deck turns to it")
    ap.add_argument("--jump-confirm", type=float, default=0.3, help="--mode loudest: s")
    ap.add_argument("--memory", type=float, default=8.0,
                    help="half-life of the speaker map, s (how long a quiet speaker still counts)")
    ap.add_argument("--rel", type=float, default=0.4,
                    help="a speaker needs this fraction of the strongest one's evidence")
    ap.add_argument("--min-sep", type=float, default=25.0,
                    help="speakers closer than this (deg) count as one")
    ap.add_argument("--min-evidence", type=float, default=0.15,
                    help="below this the map is empty and the deck holds still")
    ap.add_argument("--max-spread", type=float, default=0.0,
                    help="a group wider than this (deg) falls back to the main speaker; 0 = always the centre")
    ap.add_argument("--no-visual", action="store_true",
                    help="don't refine a single speaker's bearing with the camera's speaking-person box")
    ap.add_argument("--deadband", type=float, default=5.0, help="start turning when this far off, deg")
    ap.add_argument("--arrive", type=float, default=1.5, help="stop when this close, deg")
    ap.add_argument("--kp", type=float, default=3.0, help="speed per degree off, deg/s per deg")
    ap.add_argument("--max-speed", type=float, default=120.0, help="deg/s")
    ap.add_argument("--min-speed", type=float, default=5.0, help="deg/s")
    ap.add_argument("--acc", type=int, default=30, help="servo acceleration register (0-254)")
    ap.add_argument("--settle", type=float, default=0.8,
                    help="with an overlay that doesn't say which deck angle its ring is "
                         "aligned to: ignore sound until the deck has held still this long, s")
    ap.add_argument("--invert", action="store_true",
                    help="a growing servo angle turns the deck clockwise seen from above")
    ap.add_argument("--camera-deg", type=float, default=CAMERA_DECK_DEG,
                    help="camera bearing on the deck (deg, counterclockwise from above)")
    ap.add_argument("--port", default=None, help="servo port (default: Jetson UART or a USB adapter)")
    ap.add_argument("--web", action="store_true",
                    help="follow only while the camera page's \"Turn to the speaker\" switch is on; "
                         "the servo is released (port free) while it is off (the service uses this)")
    ap.add_argument("--angle-to", default="127.0.0.1:5902",
                    help="send the deck's turn to the sound overlay here (udp), so the heatmap "
                         "turns with the deck; 'off' = don't (never sent with --dry-run)")
    ap.add_argument("--status-url", default=None,
                    help="where to POST the follower's state for the page (default: next to "
                         "--sound-url, /follow/status; 'off' = don't)")
    ap.add_argument("--rate", type=float, default=25.0, help="control loop rate, Hz")
    ap.add_argument("--dry-run", action="store_true", help="simulated servo: nothing moves")
    ap.add_argument("--trace", default=None,
                    help="write servo angles, speed commands and control steps to this CSV")
    ap.add_argument("--trace-minutes", type=float, default=20.0, help="--trace: for this long")
    ap.add_argument("--check", action="store_true",
                    help="turn the camera 30 deg to the left and back, to check the direction")
    ap.add_argument("--selftest", action="store_true", help="offline test, no servo or network")
    ap.add_argument("-v", "--verbose", action="store_true")
    return ap


def main():
    args = build_parser().parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    if args.selftest:
        sys.exit(0 if selftest() else 1)

    sim = SimServo() if args.dry_run else None
    if sim:
        log.info("dry run: simulated servo, nothing moves")

    def open_servo():
        if sim:
            return sim, sim
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from sts3215 import STS3215
        servo = STS3215.open(args.port, max_speed_deg_s=max(args.max_speed, args.min_speed))
        try:
            tracker = servo.track()
            if tracker.wait(2.0) is None:
                raise RuntimeError("servo tracker got no angle")
        except BaseException:
            servo.close(stop=False)
            raise
        return servo, tracker

    def take_servo():
        """Open the servo and hand it to the follower. If anything fails on the way, close it
        again: a port left open (with its tracker still polling) would fight the next try
        for the bus, and both would lose replies."""
        servo, tracker = open_servo()
        try:
            f.attach(servo, tracker)
        except BaseException:
            try:
                servo.close(stop=False)
            except Exception:
                pass
            raise

    f = Follower(None, None, args)

    def on_term(signum, frame):        # systemd stops with SIGTERM: stop the servo too
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, on_term)
    stop = threading.Event()
    try:
        if args.check:
            take_servo()
            run_check(f, args)
            return
        threading.Thread(target=sse_reader, args=(args.sound_url, f.on_sound, "sound", stop),
                         daemon=True).start()
        if args.mode == "speech":
            threading.Thread(target=sse_reader, args=(args.speech_url, f.on_speech, "speech", stop),
                             daemon=True).start()
        if args.trace:
            threading.Thread(target=trace_writer, args=(f, args.trace, args.trace_minutes, stop),
                             daemon=True).start()
        if args.angle_to != "off" and not args.dry_run:
            threading.Thread(target=angle_sender, args=(f, args.angle_to, stop), daemon=True).start()
        status_url = args.status_url or args.sound_url.rsplit("/", 1)[0] + "/follow/status"
        if status_url != "off":
            threading.Thread(target=status_poster, args=(f, status_url, stop), daemon=True).start()
        log.info("%s %s (mode %s, memory %.0f s); Ctrl-C stops",
                 "waiting for the page's \"Turn to the speaker\" switch to follow" if args.web
                 else "following", {"speech": "speakers", "sound": "sounds"}.get(args.mode, "the loudest sound"),
                 args.mode, args.memory)
        period, nxt, last_status = 1.0 / args.rate, time.monotonic(), time.monotonic()
        retry_at = 0.0
        while True:
            now = time.monotonic()
            want = f.wanted()
            if want and f.tracker is None and now >= retry_at:
                try:
                    take_servo()
                    log.info("servo taken: following")
                except Exception as e:          # port busy, servo off, ...
                    if str(e) != f.error:
                        log.warning("servo: %s (retrying every 3 s)", e)
                    f.error = str(e)
                    retry_at = now + 3.0
            elif f.tracker is not None and not f.tracker_alive():
                log.warning("servo tracker stopped (%s): taking the servo again",
                            getattr(f.tracker, "last_error", None))
                f.detach()
                retry_at = now + 1.0
            elif not want and (f.tracker is not None or f.error):
                if f.tracker is not None:
                    f.detach()
                    log.info("switched off: servo stopped and released")
                f.error = None
            t_a = time.monotonic_ns()
            f.step()
            if f.trace is not None:
                f.trace.append("L,%d,%d,%.2f\n" % (t_a, f.session, (time.monotonic_ns() - t_a) / 1e6))
            if now - last_status > 30:
                last_status = now
                log.info("status: %d rings, %d utterances used; servo %s",
                         f.rings, f.utts, "held" if f.tracker is not None else "free")
                if not f.sound_ok:
                    log.warning("no sound ring yet: camera receiver and kit2026-doa running?")
                elif args.mode == "speech" and not f.speech_ok:
                    log.info("no speech with text yet (transcriber running? anyone talking?)")
            nxt += period
            time.sleep(max(0.0, nxt - time.monotonic()))
            if time.monotonic() - nxt > 1.0:
                nxt = time.monotonic()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        f.detach()
        log.info("stopped")


def angle_sender(f, addr, stop, period=0.02):
    """Tells the sound overlay (camera receiver, udp :5902) how far the deck has turned, 50
    times a second, so it turns the heat it has already gathered with the deck:
    {"session": str, "t_ns": Jetson monotonic ns, "deck_deg": deck turn counterclockwise
    from above, unwrapped}. Only differences within one session mean anything: the
    tracker's angle starts again at 0 each time the servo is taken."""
    import socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    host, port = addr.rsplit(":", 1)
    while not stop.wait(period):
        if f.tracker is None:
            continue
        t = f.clock()
        msg = {"session": f.session_tag(), "t_ns": t, "deck_deg": round(f.sign * f.theta(t), 3)}
        try:
            sock.sendto(json.dumps(msg).encode(), (host, int(port)))
        except OSError:
            pass


def trace_writer(f, path, minutes, stop):
    """--trace: what the deck did and what it was told, as CSV, for --trace-minutes.
    Rows: kind, t_ns (Jetson monotonic), session, then per kind
      a  servo angle sample (tracker, ~1 kHz): angle deg (unwrapped, servo frame)
      c  speed command sent: deg/s (servo frame)
      s  control step (--rate): angle, target (room), error, command, feed-forward
      m  loud direction taken into the aim (--mode loudest): direction, aim, level
      L  one control loop iteration: how long step() took, ms
      w  one servo command: how long the bus write took, ms
      r  a /sound event arrived: its lag_ms"""
    f.trace = deque()
    t_end = time.monotonic() + minutes * 60
    log.info("trace: writing %s for %.0f min", path, minutes)
    with open(path, "w") as out:
        out.write("kind,t_ns,session,x1,x2,x3,x4,x5\n")
        trk, last = None, 0
        while not stop.wait(0.25) and time.monotonic() < t_end:
            tr = f.tracker
            if tr is not None and hasattr(tr, "samples"):
                if tr is not trk:
                    trk, last = tr, 0
                for smp in list(tr.samples):
                    if smp.t_ns > last:
                        out.write("a,%d,%d,%.3f\n" % (smp.t_ns, f.session, smp.angle_deg))
                        last = smp.t_ns
            q = f.trace
            while q:
                out.write(q.popleft())
            out.flush()
    f.trace = None
    log.info("trace: done (%s)", path)


def status_poster(f, url, stop):
    """Tells the camera page what the follower does, twice a second."""
    warned = False
    while not stop.wait(0.5):
        try:
            body = json.dumps(f.status()).encode()
            req = urllib.request.Request(url, body, {"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=1).close()
            warned = False
        except (urllib.error.URLError, OSError) as e:
            if not warned:
                log.warning("status: %s not reachable (%s)", url, e)
                warned = True
        except Exception:
            log.exception("status")


def run_check(f, args):
    """Turn 30 deg counterclockwise (camera to the left), hold, and turn back."""
    start = f.camera_room()
    for name, tgt in (("30 deg to the LEFT (counterclockwise seen from above)", start + 30),
                      ("back", start)):
        log.info("turning the camera %s ...", name)
        f.override = tgt % 360.0
        f.moving = True
        t_end = time.monotonic() + 6.0
        while time.monotonic() < t_end:
            f.step()
            if not f.moving:
                break
            time.sleep(1.0 / args.rate)
        f.drive(0.0)
        log.info("  servo angle now %.1f deg", f.theta())
        time.sleep(2.0)
    log.info("If the camera went RIGHT first, run with --invert.")


if __name__ == "__main__":
    main()
