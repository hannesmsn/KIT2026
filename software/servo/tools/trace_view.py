#!/usr/bin/env python3
"""Looks through a follow_speaker.py --trace CSV for stutter: the deck's actual speed (from
the tracker's ~1 kHz angles) next to the speed it was told, the control steps and the aim.

    python3 tools/trace_view.py /tmp/follow_trace.csv              # list of turns, stutter
    python3 tools/trace_view.py trace.csv --plot out.png --at 125  # 6 s around t = 125 s

Times are seconds since the trace began. For every turn (command away from 0 until the
stop) it lists how long and how far, how often the command changed, how often the actual
speed dropped while the command did not ask for it (servo-side stutter), and how often the
command itself went down and up again (controller-side stutter)."""
import argparse
import csv
import sys

import numpy as np


def load(path):
    a, c, s, m = [], [], [], []
    with open(path) as f:
        r = csv.reader(f)
        next(r)
        for row in r:
            try:
                k, t, ses = row[0], int(row[1]), int(row[2])
                x = [float(v) for v in row[3:] if v != ""]
            except (ValueError, IndexError):
                continue
            {"a": a, "c": c, "s": s, "m": m}.get(k, []).append((t, ses, *x))
    return a, c, s, m


def speed(a, win=0.03, step=0.005):
    """Actual speed (deg/s) from angle samples: a line through each win-s window."""
    if len(a) < 10:
        return np.array([]), np.array([])
    t = np.array([x[0] for x in a], float) / 1e9
    ses = np.array([x[1] for x in a])
    ang = np.array([x[2] for x in a], float)
    out_t, out_v = [], []
    for c in np.arange(t[0] + win / 2, t[-1] - win / 2, step):
        i0, i1 = np.searchsorted(t, c - win / 2), np.searchsorted(t, c + win / 2)
        if i1 - i0 >= 5 and ses[i0] == ses[i1 - 1]:
            out_t.append(c)
            out_v.append(np.polyfit(t[i0:i1] - c, ang[i0:i1], 1)[0])
    return np.array(out_t), np.array(out_v)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("trace")
    ap.add_argument("--plot", default=None)
    ap.add_argument("--at", type=float, default=None, help="plot 6 s around this time (s)")
    ap.add_argument("--span", type=float, default=6.0)
    args = ap.parse_args()
    a, c, s, m = load(args.trace)
    if not a:
        sys.exit("no servo samples in the trace")
    t0 = min(x[0] for x in a + c + s) / 1e9
    tv, v = speed(a)
    tc = np.array([x[0] for x in c], float) / 1e9
    vc = np.array([x[2] for x in c], float)

    def cmd_at(t):
        i = np.searchsorted(tc, t, "right") - 1
        return vc[i] if i >= 0 else 0.0

    print("trace: %.0f s, %d angle samples, %d commands, %d control steps, %d aim updates"
          % (a[-1][0] / 1e9 - t0, len(a), len(c), len(s), len(m)))
    # turns: from a command away from 0 to the next 0
    turns, start = [], None
    for t, val in zip(tc, vc):
        if val != 0 and start is None:
            start = t
        elif val == 0 and start is not None:
            turns.append((start, t))
            start = None
    print("%8s %6s %7s %6s %6s %8s %8s %8s" % ("t", "dur", "deg", "cmds", "vmax", "servo_dip",
                                               "cmd_dip", "reversal"))
    tot = {"servo": 0, "cmd": 0, "rev": 0}
    for t1, t2 in turns:
        sel = (tv >= t1) & (tv <= t2 + 0.3)
        if sel.sum() < 5:
            continue
        tt, vv = tv[sel], v[sel]
        cm = np.array([cmd_at(x) for x in tt])
        # servo dips: actual |speed| falls by > 20 % (and 5 deg/s) within 60 ms although the
        # command over that time stayed or rose
        sd, last = 0, -1
        for i in range(len(tt)):
            j = np.searchsorted(tt, tt[i] + 0.06)
            if j >= len(tt):
                break
            if abs(vv[i]) - abs(vv[j]) > max(5.0, 0.2 * abs(vv[i])) \
                    and abs(cm[j]) >= abs(cm[i]) - 1.0 and tt[i] - last > 0.15 and abs(cm[i]) > 3:
                sd += 1
                last = tt[i]
        # command dips: the command falls and rises again by > 5 deg/s within 0.4 s
        ci = (tc >= t1) & (tc <= t2)
        seq = vc[ci]
        cd = 0
        for i in range(1, len(seq) - 1):
            lo = abs(seq[i])
            if abs(seq[i - 1]) - lo > 5 and np.any(np.abs(seq[i + 1:i + 6]) - lo > 5):
                cd += 1
        rev = int(np.sum(np.sign(seq[1:]) * np.sign(seq[:-1]) < 0))
        ang = [x[2] for x in a if t1 * 1e9 <= x[0] <= t2 * 1e9]
        deg = ang[-1] - ang[0] if len(ang) > 1 else 0.0
        tot["servo"] += sd
        tot["cmd"] += cd
        tot["rev"] += rev
        flag = "  <--" if sd or cd or rev else ""
        print("%8.1f %6.2f %+7.1f %6d %6.0f %8d %8d %8d%s" % (t1 - t0, t2 - t1, deg, ci.sum(),
              np.max(np.abs(vv)), sd, cd, rev, flag))
    print("turns %d: servo dips %d, command dips %d, reversals %d"
          % (len(turns), tot["servo"], tot["cmd"], tot["rev"]))

    if args.plot:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        lo = (args.at - args.span / 2 if args.at is not None else 0) + t0
        hi = lo + (args.span if args.at is not None else 1e9)
        fig, ax = plt.subplots(3, 1, figsize=(11, 8), sharex=True)
        sel = (tv >= lo) & (tv <= hi)
        ax[0].plot(tv[sel] - t0, v[sel], lw=1, label="actual speed")
        cs = (tc >= lo) & (tc <= hi)
        ax[0].step(tc[cs] - t0, vc[cs], where="post", lw=1.2, label="command")
        ax[0].set_ylabel("deg/s (servo)")
        ax[0].legend()
        st = [x for x in s if lo * 1e9 <= x[0] <= hi * 1e9]
        if st:
            ts = np.array([x[0] for x in st]) / 1e9 - t0
            ax[1].plot(ts, [x[4] for x in st], lw=1, label="error (deg)")
            ax[1].plot(ts, [x[6] for x in st], lw=1, label="feed-forward (deg/s)")
            ax[1].legend()
        mm = [x for x in m if lo * 1e9 <= x[0] <= hi * 1e9]
        if mm:
            tm = np.array([x[0] for x in mm]) / 1e9 - t0
            ax[2].plot(tm, [x[2] % 360 for x in mm], ".", ms=3, label="loud direction")
            ax[2].plot(tm, [x[3] % 360 for x in mm], lw=1, label="aim")
            ax[2].set_ylabel("room deg")
            ax[2].legend()
        for x in ax:
            x.grid(alpha=.3)
        ax[2].set_xlabel("s since trace start")
        fig.tight_layout()
        fig.savefig(args.plot, dpi=110)
        print("plot:", args.plot)


if __name__ == "__main__":
    main()
