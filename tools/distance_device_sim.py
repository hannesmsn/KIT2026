#!/usr/bin/env python3
"""The device test plan's distance test (software/tracking/README.md, "Testing on the deck", part 2), simulated.

tools/point_map_simtest.py checks tools/point_map.py at ideal mics. On the deck the three
mics won't match, so the plan is: calibrate with snaps above the middle of the deck, then
clap at taped spots and compare with a tape measure. This does the same with
tools/sim_room.py and the real code path:

  1. mic gain errors: each mic off by a random amount (--gain-db, standard deviation)
  2. calibration: 12 snaps 30-50 cm straight above the deck centre (hand within 3 cm of the
     axis, --cal-offset), through tools/dist_map.py's Ranger in --calibrate mode and its
     finish_calibration(), as `point_map.py --calibrate` does
  3. claps at the plan's spots: 0.5, 1, 1.5, 2 m out, straight ahead of the camera and 90 deg
     to the side, at mic height and 30 cm above, through point_map's Locator with the
     calibration, and without it for comparison

in two rooms: sim_room's default (floor 0.9 m below the mics) and the same room with the
reflecting surface 11.6 cm below the mics, like the table the deck stands on (point_map's
level model assumes that table). Room walls reflect 75 %. Simulation only: ideal mic
timing, point sources; treat the numbers as what to expect, not as the deck's.

    python tools/distance_device_sim.py               3 random decks (gain sets) per room
    python tools/distance_device_sim.py --decks 1 --gain-db 2
"""
import argparse
import os
import sys
import tempfile
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dist_map as dm      # noqa: E402
import point_map as pm     # noqa: E402
import sim_room as sr      # noqa: E402
from sound_map import cam_bearing   # noqa: E402

CAM_DEG = 270.0                      # the camera's direction in sim_room's deck frame
SPOTS_OUT = (0.5, 1.0, 1.5, 2.0)
SPOTS_DIR = (("ahead", CAM_DEG), ("side", 0.0))
SPOTS_UP = (0.0, 0.3)
ROOMS = (("room, floor 0.9 m below", 0.9), ("room, table 11.6 cm below", 0.116))


def scene(bearing, dist, up, seed, gains_db, seconds=2.0):
    x, _ = sr.scene([("clicks", bearing, 0.0, dist, sr.MIC_Z + up)], seconds, seed, 0.75, 25.0)
    x = x * 10 ** (np.asarray(gains_db)[:, None] / 20)
    return np.round(x / np.abs(x).max() * 20000).astype(np.float32)     # as a WAV holds it


def events(loc_cls, args, x, gains):
    loc = loc_cls(args, float(sr.FS), float(sr.ADC_RATE), (x.min(axis=1), x.max(axis=1)), gains)
    out = []
    pm.run_offline(loc, x, out.extend)
    return out


def calibrate(true_gains, rng, seed, offset=0.03):
    args = pm.make_parser().parse_args(["--no-plot", "--calibrate"])
    args.sigma = 1.0
    evs = []
    for k in range(4):                                   # 4 hand positions, ~12 snaps each
        r, a = rng.uniform(0, offset), rng.uniform(0, 360)
        x = scene(a, r, rng.uniform(0.3, 0.5), seed + k, true_gains)
        evs += events(dm.Ranger, args, x, None)
    fd, path = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    try:
        dm.finish_calibration(evs[:12] if len(evs) >= 12 else evs, path)
        return dm.load_cal(path)
    finally:
        os.remove(path)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--decks", type=int, default=3, help="random gain sets per room")
    ap.add_argument("--gain-db", type=float, default=1.5, help="standard deviation of each mic's gain error")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--cal-offset", type=float, default=0.03,
                    help="m the calibration snaps may be off the deck's axis (default 0.03)")
    opt = ap.parse_args()
    rng = np.random.default_rng(opt.seed)
    t0 = time.time()
    mic_z = sr.MIC_Z
    seed = 1000 * opt.seed
    summary = []
    for room, below in ROOMS:
        sr.MIC_Z = below                       # the floor is the reflecting surface below the mics
        rows = {}
        for deck in range(opt.decks):
            true = rng.normal(0, opt.gain_db, 3)
            true -= true.mean()
            seed += 100
            print(f"\n{room}, deck {deck + 1}: true gains A0 A1 A2 {' '.join(f'{g:+.2f}' for g in true)} dB")
            gains, spread = calibrate(true, rng, seed, opt.cal_offset)
            print(f"  calibration error per mic: {' '.join(f'{g:+.2f}' for g in gains - true)} dB")
            for name, gset, sigma in (("calibrated", gains, max(0.5, spread)), ("uncalibrated", None, 1.0)):
                args = pm.make_parser().parse_args(["--no-plot"])
                args.sigma = sigma
                for out in SPOTS_OUT:
                    for dname, b in SPOTS_DIR:
                        for up in SPOTS_UP:
                            seed += 1
                            evs = events(pm.Locator, args, scene(b, out, up, seed, true), gset)
                            key = (name, out, dname, up)
                            r = rows.setdefault(key, dict(n=0, berr=[], eerr=[], derr=[], ferr=[], clip=0))
                            truth_r, truth_el = np.hypot(out, up), np.degrees(np.arctan2(up, out))
                            for ev in evs:
                                r["n"] += 1
                                r["clip"] += ev["clipped"]
                                r["berr"].append(abs((ev["bearing"] - float(cam_bearing(b)) + 180) % 360 - 180))
                                r["eerr"].append(ev["elev"] - truth_el)
                                if ev["dist"] is not None:
                                    r["derr"].append(ev["dist"] / truth_r - 1)
                                    r["ferr"].append(ev["dist_free"] / truth_r - 1)
        print(f"\n{room}: median over {opt.decks} decks; dist = point_map (table model), "
              f"free = dist_map's free-field fit")
        print(f"{'gains':12} {'out':>4} {'where':>5} {'up':>4} | {'sounds':>6} {'bearing':>7} {'el err':>6} "
              f"| {'dist err':>8} {'|err|<20%':>9} {'free err':>8}")
        for key in sorted(rows, key=lambda k: (k[0] != "calibrated", k[1], k[2], k[3])):
            r = rows[key]
            med = lambda v: float(np.median(v)) if v else float("nan")
            ok = float(np.mean(np.abs(r["derr"]) < 0.2)) if r["derr"] else float("nan")
            print(f"{key[0]:12} {key[1]:4.1f} {key[2]:>5} {key[3]:4.1f} | {r['n']:6d} {med(r['berr']):7.1f} "
                  f"{med(r['eerr']):+6.1f} | {med(r['derr']):+8.0%} {ok:9.0%} {med(r['ferr']):+8.0%}")
            summary.append((room, key, ok, med(r["derr"])))
    sr.MIC_Z = mic_z
    print("\nShare of claps with the distance within 20 %, by distance (all spots, calibrated / uncalibrated):")
    for room, _ in ROOMS:
        for out in SPOTS_OUT:
            c = [s[2] for s in summary if s[0] == room and s[1][1] == out and s[1][0] == "calibrated"]
            u = [s[2] for s in summary if s[0] == room and s[1][1] == out and s[1][0] == "uncalibrated"]
            print(f"  {room:26} {out:3.1f} m: {np.nanmean(c):4.0%} / {np.nanmean(u):4.0%}")
    print(f"\n{time.time() - t0:.0f} s")


if __name__ == "__main__":
    main()
