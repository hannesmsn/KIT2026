#!/usr/bin/env python3
"""Test tools/point_map.py on tools/sim_room.py recordings, with pass/fail limits.

Clicks at known spots (4 bearings x 0.5, 1, 2 m out x 0, 0.3, 0.8 m above the mics), one
spot per scene, in free field and in sim_room's default room (7 x 5.5 x 3 m, walls
reflecting 75 %, floor 0.9 m below the mics). Each scene goes through point_map's
Locator as a --replay would, with the default level model (table 11.6 cm below the mics),
and the points are compared with the true spots. Runs in CI on every push and pull
request (.github/workflows/sim-tests.yml); needs only numpy.

    python3 tools/point_map_simtest.py              table per spot, exits 1 if a limit fails
    python3 tools/point_map_simtest.py --save FILE  also every point and the truth as JSON

The simulation is the best case: ideal mics, exact geometry, no gain errors, no table
under the rig. Passing means the tools agree with each other and nothing broke; it does
not say how well the map works on the real rig.
"""
import argparse
import json
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import point_map as pm     # noqa: E402
import sim_room as sr      # noqa: E402
from sound_map import cam_bearing   # noqa: E402

SECONDS = 2.0                                  # about 12 clicks per scene
BEARINGS = (30.0, 120.0, 200.0, 300.0)         # sim_room's deck frame, CCW from +x
DISTS = (0.5, 1.0, 2.0)                        # m out from the deck centre
DZ = (0.0, 0.3, 0.8)                           # m above the mics
ROOMS = (("free field", 0.0), ("room", 0.75))  # sim_room --beta

# Limits, per spot (median over its 4 bearings) unless said otherwise. Set with margin
# above what the code reached on 2026-12-05 over 4 seeds (free field: bearing exact,
# elevation within 2.5 deg, distance within 4 %; room: within 3 % up to 1 m, 25 % at 2 m).
LIM = {
    "free field": dict(bearing90=2.0, elev=3.0, dist_near=0.10, dist_far=0.10, covered=0.8, with_dist=0.95),
    "room":       dict(bearing90=5.0, elev=5.0, dist_near=0.10, dist_far=0.40, covered=0.0, with_dist=0.80),
}
MIN_SCENE, MIN_SPOT = 1, 12                    # sounds found per scene and per spot (of ~4 x 12 clicks;
                                               # clicks fall at random times, so some overlap)


def angle_err(a, b):
    return abs((a - b + 180.0) % 360.0 - 180.0)


def run_scene(args, beta, dist, dz, bearing, seed):
    x, _ = sr.scene([("clicks", bearing, 0.0, dist, sr.MIC_Z + dz)], SECONDS, seed, beta, 25.0)
    x = np.round(x / np.abs(x).max() * 20000).astype(np.float32)        # as sim_room's WAV holds it
    loc = pm.Locator(args, float(sr.FS), float(sr.ADC_RATE), (x.min(axis=1), x.max(axis=1)), None)
    events = []
    pm.run_offline(loc, x, events.extend)
    return events


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--save", metavar="FILE.json", help="also save every point and the truth")
    ap.add_argument("--seed", type=int, default=0, help="first scene's random seed (CI uses 0)")
    opt = ap.parse_args()
    args = pm.make_parser().parse_args(["--no-plot"])     # point_map's defaults
    args.sigma = 1.0                                      # as uncalibrated, gains 0 (ideal mics)

    fails, rows, t0 = [], [], time.time()
    seed = opt.seed
    for room, beta in ROOMS:
        lim = LIM[room]
        print(f"\n{room}" + (f" (beta {beta})" if beta else "") + ", level model: table "
              f"{args.table * 100:.1f} cm below the mics")
        print(f"{'out':>5s} {'up':>4s} {'true el':>7s} | {'sounds':>6s} {'bearing90':>9s} {'elev':>5s} "
              f"{'el err':>6s} | {'dist err':>8s} {'in lo-hi':>8s} {'height':>6s}")
        all_berr = []
        for dist in DISTS:
            for dz in DZ:
                evs, n_min = [], np.inf
                for b in BEARINGS:
                    seed += 1
                    e = run_scene(args, beta, dist, dz, b, seed)
                    n_min = min(n_min, len(e))
                    evs += [(ev, b) for ev in e]
                truth_el = float(np.degrees(np.arctan2(dz, dist)))
                truth_r = float(np.hypot(dist, dz))
                berr = [angle_err(ev["bearing"], float(cam_bearing(b))) for ev, b in evs]
                all_berr += berr
                wd = [ev for ev, _ in evs if ev["dist"] is not None]
                el = float(np.median([ev["elev"] for ev, _ in evs])) if evs else np.nan
                derr = float(np.median([ev["dist"] / truth_r - 1 for ev in wd])) if wd else np.nan
                cov = float(np.mean([ev["lo"] <= truth_r <= ev["hi"] for ev in wd])) if wd else 0.0
                hz = float(np.median([ev["z"] for ev in wd])) if wd else np.nan
                b90 = float(np.percentile(berr, 90)) if berr else np.nan
                print(f"{dist:5.1f} {dz:4.1f} {truth_el:7.0f} | {len(evs):6d} {b90:9.1f} {el:5.0f} "
                      f"{el - truth_el:+6.1f} | {derr:+8.0%} {cov:8.0%} {hz:+6.2f}")
                spot = f"{room}, {dist:g} m out, {dz:g} m up"
                dlim = lim["dist_far"] if dist > 1.0 else lim["dist_near"]
                checks = [(n_min >= MIN_SCENE, f"a scene found {n_min} sounds (min {MIN_SCENE})"),
                          (len(evs) >= MIN_SPOT, f"{len(evs)} sounds found (min {MIN_SPOT})"),
                          (len(wd) >= lim["with_dist"] * len(evs),
                           f"{len(wd)} of {len(evs)} sounds with a distance (min {lim['with_dist']:.0%})"),
                          (abs(el - truth_el) <= lim["elev"],
                           f"elevation {el:.1f} deg, true {truth_el:.1f} (max error {lim['elev']:g})"),
                          (abs(derr) <= dlim, f"distance {derr:+.0%} off (max {dlim:.0%})"),
                          (cov >= lim["covered"], f"true distance inside lo-hi for {cov:.0%} (min {lim['covered']:.0%})")]
                fails += [f"{spot}: {msg}" for ok, msg in checks if not ok]
                rows.append(dict(room=room, beta=beta, out=dist, up=dz, truth_elev=truth_el, truth_dist=truth_r,
                                 points=[dict(ev, true_bearing=float(cam_bearing(b))) for ev, b in evs]))
        b90 = float(np.percentile(all_berr, 90))
        print(f"bearing error: median {np.median(all_berr):.1f} deg, 90 % {b90:.1f} deg, max {max(all_berr):.1f} deg")
        if b90 > lim["bearing90"]:
            fails.append(f"{room}: 90 % of bearings within {b90:.1f} deg (max {lim['bearing90']:g})")

    if opt.save:
        with open(opt.save, "w") as f:
            json.dump(dict(limits=LIM, scenes=[{k: v for k, v in r.items()} for r in rows]), f, indent=1,
                      default=lambda o: o.tolist() if hasattr(o, "tolist") else str(o))
        print(f"\nsaved {opt.save}")
    print(f"\n{time.time() - t0:.0f} s")
    if fails:
        print(f"FAILED ({len(fails)}):\n  " + "\n  ".join(fails))
        sys.exit(1)
    print("all limits passed")


if __name__ == "__main__":
    main()
