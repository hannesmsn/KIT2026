#!/usr/bin/env python3
"""Does re-commanding the speed in wheel mode make the STS3215 stutter?

follow_speaker.py sends a new speed up to 25 times a second while it speeds up and slows
down. This runs a few command patterns and records the tracker's angle (~1 kHz), so the
speed the servo actually turned at can be compared with the command:

  once      one spin() to the target speed; the servo ramps by itself (register acc)
  ramp      the speed raised in steps at 25 Hz, as the follower's controller does
  resend    the same target speed sent again at 25 Hz
  ramp-spd  as ramp, but only the goal speed register is written (no acc write each time)

Each pattern turns one way and then back the other way, so the deck ends near where it
started (at most about --deg each way). Run it on the Jetson with the servo free
(follow_speaker.py switched off):

    python3 tools/accel_test.py                 # all patterns, summary
    python3 tools/accel_test.py --csv out.csv   # also the raw samples
"""
import argparse
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from sts3215 import STS3215, REG_GOAL_SPEED, deg_s_to_steps, to_sm  # noqa: E402


def speed_profile(samples, t0, t1, win=0.02):
    """(t s, deg/s) from tracker samples between t0 and t1 (monotonic ns): the slope of a
    line through each win-s window, every 5 ms."""
    s = [(x.t_ns, x.angle_deg) for x in samples if t0 <= x.t_ns <= t1]
    if len(s) < 10:
        return np.array([]), np.array([])
    t = np.array([a for a, _ in s], float) / 1e9
    a = np.array([b for _, b in s], float)
    out_t, out_v = [], []
    for c in np.arange(t[0] + win / 2, t[-1] - win / 2, 0.005):
        m = (t >= c - win / 2) & (t <= c + win / 2)
        if m.sum() >= 4:
            out_t.append(c - t[0])
            out_v.append(np.polyfit(t[m], a[m], 1)[0])
    return np.array(out_t), np.array(out_v)


def dips(t, v, cmd_fn, rel=0.15, floor=4.0):
    """Moments the servo slowed down by more than rel of its speed (and floor deg/s) within
    50 ms while the command never asked for less: the stutter."""
    n, last = 0, -1.0
    for i in range(len(t)):
        j = np.searchsorted(t, t[i] + 0.05)
        if j >= len(t):
            break
        drop = abs(v[i]) - abs(v[j])
        if drop > max(floor, rel * abs(v[i])) and abs(cmd_fn(t[j])) >= abs(cmd_fn(t[i])) - 0.5 \
                and t[i] - last > 0.1:
            n += 1
            last = t[i]
    return n


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--speed", type=float, default=60.0, help="target speed, deg/s")
    ap.add_argument("--acc", type=int, default=30, help="acceleration register (follower: 30)")
    ap.add_argument("--rate", type=float, default=25.0, help="re-command rate, Hz (follower: 25)")
    ap.add_argument("--deg", type=float, default=70.0, help="about this far each way")
    ap.add_argument("--patterns", default="once,ramp,resend,ramp-spd")
    ap.add_argument("--csv", default=None)
    args = ap.parse_args()

    rows = []
    with STS3215.open() as servo:
        tr = servo.track()
        if tr.wait(2.0) is None:
            sys.exit("tracker got no angle")
        servo.stop(acc=args.acc)
        time.sleep(0.5)
        ramp_s = args.speed / (args.acc * 100 * 360 / 4096)      # the servo's own ramp time
        print("target %.0f deg/s, acc %d (ramp %.2f s), re-command at %.0f Hz"
              % (args.speed, args.acc, ramp_s, args.rate))
        print("%-9s %5s %8s %8s %8s %6s" % ("pattern", "dir", "reach_s", "mean", "sd", "dips"))
        for pat in args.patterns.split(","):
            for sgn in (1, -1):
                period = 1.0 / args.rate
                dur = max(args.deg / args.speed, ramp_s + 0.5)
                cmds = []                                  # (t s from start, deg/s)
                t_start = time.monotonic_ns()
                if pat == "once":
                    servo.spin(sgn * args.speed, acc=args.acc)
                    cmds.append((0.0, sgn * args.speed))
                    time.sleep(dur)
                else:
                    k = 0
                    while (time.monotonic_ns() - t_start) / 1e9 < dur:
                        el = (time.monotonic_ns() - t_start) / 1e9
                        if pat == "resend":
                            v = args.speed
                        else:          # what the follower asks for while speeding up
                            v = min(args.speed, 8.0 + args.speed * el / (0.8 * ramp_s + 1e-3))
                        v = round(sgn * v, 1)
                        if pat == "ramp-spd":
                            if k == 0:
                                servo.spin(v, acc=args.acc)
                            else:
                                servo.bus.write_u16(servo.id, REG_GOAL_SPEED,
                                                    to_sm(deg_s_to_steps(servo._clamp(v))))
                        else:
                            servo.spin(v, acc=args.acc)
                        cmds.append((el, v))
                        k += 1
                        nxt = t_start + int(k * period * 1e9)
                        time.sleep(max(0.0, (nxt - time.monotonic_ns()) / 1e9))
                t_end = time.monotonic_ns()
                servo.stop(acc=args.acc)
                time.sleep(ramp_s + 0.4)
                ct = np.array([c[0] for c in cmds])
                cv = np.array([c[1] for c in cmds])
                cmd_fn = lambda x: cv[max(0, np.searchsorted(ct, x, "right") - 1)]
                t, v = speed_profile(list(tr.samples), t_start, t_end)
                if not len(t):
                    print("%-9s %5d  no samples" % (pat, sgn))
                    continue
                reach = t[np.argmax(np.abs(v) >= 0.9 * args.speed)] if np.any(np.abs(v) >= 0.9 * args.speed) else float("nan")
                steady = np.abs(v[t > ramp_s + 0.2])
                print("%-9s %5d %8.2f %8.1f %8.1f %6d" % (
                    pat, sgn, reach, steady.mean() if len(steady) else float("nan"),
                    steady.std() if len(steady) else float("nan"), dips(t, v, cmd_fn)))
                rows += [(pat, sgn, a, b, cmd_fn(a)) for a, b in zip(t, v)]
    if args.csv:
        with open(args.csv, "w") as f:
            f.write("pattern,dir,t_s,speed_deg_s,cmd_deg_s\n")
            for r in rows:
                f.write("%s,%d,%.4f,%.2f,%.1f\n" % r)
        print("samples:", args.csv)


if __name__ == "__main__":
    main()
