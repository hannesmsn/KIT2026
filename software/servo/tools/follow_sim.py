#!/usr/bin/env python3
"""Closed-loop simulation of follow_speaker.py on the real sound overlay, fast-forwarded.

Nothing moves and nothing is sent: the camera receiver's SoundOverlay (software/comms/jetson,
its own ring code: decay over tau, turning with the deck, aligned to the picture's time),
the /sound stream at its real rate (one snapshot every 1/12 s), the deck's angle sent at
50 Hz like --angle-to, and follow_speaker.Follower on a simulated servo (wheel mode, the
acceleration of --acc). Only the mic correlations are made up: each 40 ms map period puts
one spot at the talker's bearing as the deck heard it then (with jitter, reflections and
pauses), plus background chatter at random bearings.

    python software/servo/tools/follow_sim.py                    # every scenario, summary
    python software/servo/tools/follow_sim.py walk -v            # one, with a trace
    python software/servo/tools/follow_sim.py --follower old.py  # another follow_speaker.py
    python software/servo/tools/follow_sim.py --plot out.png     # traces (needs matplotlib)
    python software/servo/tools/follow_sim.py --kp=5             # options it does not know go to the follower (write --opt=value)

Per scenario: when the camera got within 5 deg of the talker after each move, the
overshoot, how often the motor started, the speed reversals, and the error while a talker
walks. The numbers compare versions; the real deck adds its own (mic geometry, room)."""

import argparse
import importlib.util
import math
import os
import sys
import types

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "software", "comms", "jetson"))

import sound_overlay as so  # noqa: E402

REF = 0.006                       # SoundOverlay.ref: level 1 on the page
GEOM = {"mics": [330.0, 210.0, 90.0], "radius": 0.1502}


def wrap180(d):
    return (d + 180.0) % 360.0 - 180.0


class Clock:
    def __init__(self):
        self.t = 10_000_000_000

    def ns(self):
        return self.t

    # stands in for the time module inside sound_overlay
    def monotonic(self):
        return self.t / 1e9

    def monotonic_ns(self):
        return self.t

    def sleep(self, s):
        pass


class SimOverlay(so.SoundOverlay):
    """The real overlay; only the steered response (_srp) is made up from the 'correlations',
    which here are [(deck bearing, strength)]: the ring of each period gets a broad lobe per
    sound (so the overlay's own code picks the strongest, as on the deck), the picture none."""

    def _srp(self, gcc, idx):
        shape = idx.shape[:-1]
        if idx is not self.idx_ring:
            return np.full(shape, 0.1, np.float32)
        r = np.full(360, 0.1, np.float32)
        for deg, strength in gcc:
            r += strength ** (1 / 3) * so._bump(np.arange(360), deg, 20.0)
        return np.broadcast_to(r, shape).astype(np.float32)


class Servo:
    """Wheel mode: speed commands take ~15 ms to start acting, then ramp at the servo's
    acceleration (register acc: 100 steps/s^2 per unit)."""

    def __init__(self, clock, acc_reg, delay_s=0.015):
        self.clock = clock
        self.accel = max(acc_reg, 1) * 100 * 360 / 4096          # deg/s^2
        self.delay = int(delay_s * 1e9)
        self.v = 0.0
        self.angle = 0.0
        self.cmds = []                                         # (t_ns effective, deg/s)
        self.goal = 0.0
        self.t = clock.ns()
        self.starts = 0
        self.log = []

    def advance(self, t_ns):
        while self.t < t_ns:
            while self.cmds and self.cmds[0][0] <= self.t:
                self.goal = self.cmds.pop(0)[1]
            dt = min(0.001, (t_ns - self.t) / 1e9)
            dv = self.goal - self.v
            self.v += max(-self.accel * dt, min(self.accel * dt, dv))
            self.angle += self.v * dt
            self.t += int(dt * 1e9)

    def spin(self, deg_s, acc=50):
        self.accel = max(acc, 1) * 100 * 360 / 4096
        if deg_s != 0.0 and (not self.cmds and self.goal == 0.0 or self.cmds and self.cmds[-1][1] == 0.0):
            self.starts += 1
        self.cmds.append((self.clock.ns() + self.delay, float(deg_s)))
        return deg_s

    def stop(self, acc=50):
        self.spin(0.0, acc)

    def track(self):
        return self

    def angle_at(self, t_ns):
        # the loop advances the servo before every call; the past comes from the log
        if not self.log or t_ns >= self.log[-1][0]:
            return self.angle
        ts, a = zip(*self.log)
        return float(np.interp(t_ns, ts, a))

    def close(self):
        self.stop()


# --- scenes: the talker's room bearing over time, relative to where the camera starts -------
def scene(name):
    """(seconds, bearing(t) or None when quiet, list of [t0, t1] marks for 'moved here')."""
    if name.startswith("step"):
        d = float(name[4:])
        return 8.0, lambda t: 0.0 if t < 1.0 else d, [1.0]
    if name == "walk":                       # walks 40 deg at 8 deg/s and back, talking
        def b(t):
            if t < 1.0:
                return 0.0
            p = (t - 1.0) * 8.0
            return p if p <= 40 else max(0.0, 80 - p)
        return 13.0, b, []
    if name == "nudges":                     # moves 6 deg every 2.5 s, four times
        return 12.0, lambda t: 6.0 * min(4, int(t / 2.5)), [2.5, 5.0, 7.5, 10.0]
    if name == "long-talk":                  # talks 15 s on the spot, then steps 12 deg
        return 22.0, lambda t: 20.0 if t < 15.0 else 32.0, [0.0, 15.0]
    if name == "still4":                     # 4 deg off: below 5 deg the deck should not turn
        return 6.0, lambda t: 4.0, []
    raise SystemExit("unknown scene " + name)


SCENES = ["step7", "step15", "step-40", "step120", "nudges", "walk", "long-talk", "still4"]


def run(follower_mod, name, args, seed=0):
    rng = np.random.default_rng(seed)
    clk = Clock()
    so.time = types.SimpleNamespace(monotonic=clk.monotonic, monotonic_ns=clk.monotonic_ns,
                                    sleep=clk.sleep)
    so._gcc = lambda x: x
    ov = SimOverlay(angle_port=None, video_t_fn=lambda: clk.ns() - int(args.video_lag * 1e9))
    ov._setup(GEOM, 48000, 4, 64)
    if args.follow_tau:
        ov.follow_tau = args.follow_tau
    ov._setup = lambda *a: None

    fargs = follower_mod.build_parser().parse_args(["--dry-run", "--mode", "loudest", "--invert"]
                                                   + args.fargs)
    servo = Servo(clk, fargs.acc)
    f = follower_mod.Follower(servo, servo, fargs, clock=clk.ns)
    f.attach(servo, servo)
    sign = f.sign
    # follow_speaker.angle_sender's session name (older versions built it inline)
    tag = getattr(f, "session_tag", None) or (lambda: "%d-%d" % (os.getpid(), f.session))
    cam0 = f.camera_room(0.0)
    seconds, bearing, marks = scene(name)

    t0 = clk.ns()
    talk_on = True
    nxt = {"map": 0.0, "snap": 0.013, "angle": 0.0, "step": 0.005}
    period = {"map": 0.04, "snap": 1 / 12 + 0.004, "angle": 0.02, "step": 1 / fargs.rate}
    trace = []
    while True:
        t = min(nxt.values())
        if t > seconds:
            break
        clk.t = t0 + int(t * 1e9)
        servo.advance(clk.t)
        kind = min(nxt, key=nxt.get)
        nxt[kind] += period[kind]
        if kind == "angle":
            ov.feed_angle(tag(), clk.t, sign * servo.angle)
        elif kind == "map":
            # this period's audio was heard args.audio_lag s ago, at the deck's angle then
            lag = args.audio_lag
            th = np.interp(clk.t - lag * 1e9, *zip(*servo.log)) if servo.log else servo.angle
            spots = []
            # speech: talk spurts of ~1.5 s with short pauses; syllables fill 70 % of periods
            if rng.random() < (0.03 if talk_on else 0.2):
                talk_on = not talk_on
            b = bearing(t - lag)
            if b is not None and talk_on and rng.random() < 0.7:
                room = cam0 + b + (rng.normal(0, args.jitter) if rng.random() > args.outliers
                                   else rng.uniform(-70, 70))
                spots.append(((room - sign * th) % 360, args.amp * REF * rng.uniform(0.6, 1.4)))
            if rng.random() < 0.5:                         # background chatter, anywhere
                spots.append((rng.uniform(0, 360), args.bg * REF * rng.uniform(0.3, 1.0)))
            ov.feed({"type": "map", "lag": lag, "act": 1.0 if spots else 0.0, "gcc": spots,
                     "geom": GEOM, "fs": 48000, "up": 4, "k": 64})
        elif kind == "snap":
            snap = ov.snapshot()
            snap["follow"] = {"enabled": True}
            f.on_sound(snap, clk.t)
        else:
            f.step()
        servo.log.append((clk.t, servo.angle))
        if len(servo.log) > 4000:
            del servo.log[:2000]
        if kind == "step":
            b = bearing(t)
            trace.append((t, None if b is None else b, wrap180(f.camera_room(servo.angle) - cam0),
                          servo.v * sign))
    return trace, servo, marks, bearing


def metrics(trace, servo, marks, name):
    tt = np.array([r[0] for r in trace])
    want = np.array([r[1] for r in trace], float)
    cam = np.array([r[2] for r in trace])
    vel = np.array([r[3] for r in trace])
    err = np.array([wrap180(w - c) for w, c in zip(want, cam)])
    out = {}
    # arrival after each move
    moves = marks or []
    arrivals, overs = [], []
    for i, m in enumerate(moves):
        end = moves[i + 1] if i + 1 < len(moves) else tt[-1]
        sel = (tt >= m) & (tt < end)
        if not sel.any():
            continue
        e = err[sel]
        start_err = e[0]
        if abs(start_err) <= 5.0:
            continue
        inside = np.flatnonzero(np.abs(e) <= 5.0)
        arrivals.append(tt[sel][inside[0]] - m if inside.size else float("nan"))
        # overshoot: the furthest past the target, against the direction of the move
        overs.append(max(0.0, float(np.max(-np.sign(start_err) * e))))
    out["arrive_s"] = arrivals
    out["overshoot"] = max(overs) if overs else 0.0
    out["final_err"] = float(err[-1])
    out["starts"] = servo.starts
    # speed reversals while moving (sign changes of the speed above 3 deg/s)
    s = np.sign(np.where(np.abs(vel) > 3, vel, 0))
    s = s[s != 0]
    out["reversals"] = int(np.sum(s[1:] != s[:-1]))
    if name == "walk":
        sel = (tt > 2.0)
        out["walk_rms"] = float(np.sqrt(np.mean(err[sel] ** 2)))
        out["walk_max"] = float(np.max(np.abs(err[sel])))
    out["travel"] = float(np.sum(np.abs(np.diff(cam))))
    return out


def load(path):
    spec = importlib.util.spec_from_file_location("follow_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("scenes", nargs="*", default=SCENES)
    ap.add_argument("--follower", default=os.path.join(HERE, "..", "follow_speaker.py"))
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--audio-lag", type=float, default=0.06, help="doa_live -> overlay, s")
    ap.add_argument("--video-lag", type=float, default=0.15,
                    help="the picture's age the snapshot is aligned to, s")
    ap.add_argument("--jitter", type=float, default=4.0, help="per-period bearing noise, deg")
    ap.add_argument("--outliers", type=float, default=0.12, help="share of reflections")
    ap.add_argument("--amp", type=float, default=6.0, help="talker level (page units)")
    ap.add_argument("--bg", type=float, default=1.5, help="chatter level (page units)")
    ap.add_argument("--follow-tau", type=float, default=None,
                    help="the overlay's follow ring smoothing, s (default: sound_overlay.FOLLOW_TAU)")
    ap.add_argument("--plot", default=None)
    ap.add_argument("-v", "--verbose", action="store_true")
    args, extra = ap.parse_known_args()      # the rest goes to follow_speaker.py
    args.fargs = [a for a in extra if a != "--"]
    import logging
    logging.basicConfig(level=logging.WARNING)
    mod = load(args.follower)
    print("%-10s %-22s %6s %6s %7s %5s %5s %s" % ("scene", "arrive within 5 deg (s)", "oversh",
                                               "final", "travel", "start", "rev", "walk rms/max"))
    traces = {}
    for name in args.scenes:
        rows = []
        for seed in range(args.seeds):
            trace, servo, marks, _ = run(mod, name, args, seed)
            rows.append(metrics(trace, servo, marks, name))
            traces.setdefault(name, trace)
            if args.verbose and seed == 0:
                for r in trace[::5]:
                    print("  t %5.2f  talker %6.1f  camera %6.1f  speed %6.1f" % r)
        arr = [a for r in rows for a in r["arrive_s"]]
        ok = [a for a in arr if a == a]
        miss = len(arr) - len(ok)
        arr_s = ("%.1f-%.1f" % (min(ok), max(ok)) if ok else "") + (" %d never" % miss if miss else "")
        arr_s = arr_s.strip() or "-"
        walk = ("%.1f/%.1f" % (np.mean([r["walk_rms"] for r in rows]), max(r["walk_max"] for r in rows))
                if "walk_rms" in rows[0] else "")
        print("%-10s %-22s %6.1f %6.1f %7.0f %5.1f %5.1f %s" % (
            name, arr_s[:22], max(r["overshoot"] for r in rows),
            np.mean([abs(r["final_err"]) for r in rows]), np.mean([r["travel"] for r in rows]),
            np.mean([r["starts"] for r in rows]), np.mean([r["reversals"] for r in rows]), walk))
    if args.plot:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, axs = plt.subplots(len(traces), 1, figsize=(9, 2.2 * len(traces)), sharex=False)
        for ax, (name, tr) in zip(np.atleast_1d(axs), traces.items()):
            t = [r[0] for r in tr]
            ax.plot(t, [r[1] for r in tr], "k--", lw=1, label="talker")
            ax.plot(t, [r[2] for r in tr], "C0", lw=1.5, label="camera")
            ax.set_ylabel(name + "\ndeg")
            ax.grid(alpha=.3)
        np.atleast_1d(axs)[0].legend(loc="upper left")
        fig.tight_layout()
        fig.savefig(args.plot, dpi=110)
        print("plot:", args.plot)


if __name__ == "__main__":
    main()
