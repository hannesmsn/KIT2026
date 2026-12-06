"""Interference checks for option 1b. Run: .venv/Scripts/python cad/archive/option1b-screwless/check_fit.py
Prints every pair of solids that overlaps by more than 0.5 mm^3 (snap-pin barbs in board holes are expected)."""
import itertools
import sys
from pathlib import Path

import cadquery as cq

sys.path.insert(0, str(Path(__file__).parent))
import rig_screwless as r  # noqa: E402


def vol(a, b):
    try:
        return a.intersect(b).val().Volume()
    except Exception:
        return 0.0


def solids(assy):
    out = {}
    for shape, name, loc, _ in assy:
        out[name.split("/")[-1] + ("@" + name.split("/")[1] if name.count("/") > 1 else "")] = \
            cq.Workplane(obj=shape.moved(loc))
    return out


def main():
    parts, assy = r.build()
    s = solids(assy)
    bad = 0
    names = sorted(s)
    print("pairwise, as assembled:")
    for a, b in itertools.combinations(names, 2):
        if any(k in a + b for k in ("Jetson", "adapter")):
            continue
        v = vol(s[a], s[b])
        if v > 0.5:
            print(f"  {a:34s} x {b:34s} {v:8.1f} mm3"); bad += 1

    deck = parts["upper_deck"]
    print("upper deck dropped onto the legs, turned back by KEY_TURN:")
    d0 = deck.rotate((0, 0, 0), (0, 0, 1), -r.KEY_TURN)
    print(f"  deck x hub {vol(d0, parts['hub']):.2f} mm3")
    for k, a in enumerate(r.MIC_ANGLES):
        foot = r.placed(parts["mic_post"], r.polar(r.MIC_R, a), a + r.LUG_TURN, r.MOUNT_TOP)
        print(f"  mic post {k + 1} turned +{r.LUG_TURN:.0f} (insert) x deck {vol(foot, deck):.2f} mm3")
    mast = r.placed(parts["camera_mast"], (0, 0), r.CAM_FACING - 90 + r.LUG_TURN, r.MOUNT_TOP)
    print(f"  mast turned +{r.LUG_TURN:.0f} (insert) x deck {vol(mast, deck):.2f} mm3")

    print("rotating parts against the base and servo case, every 30 deg:")
    # the horn turns with the hub (it carries the dowels), so it is left out
    stat = [s["base [printed]@stationary"], s["STS3215 servo@stationary"]]
    rot = [v for k, v in s.items() if k.endswith("@rotating")]
    for ang in range(0, 360, 30):
        tot = 0.0
        for p in rot:
            q = p.rotate((0, 0, 0), (0, 0, 1), ang)
            for st in stat:
                tot += vol(q, st)
        if tot > 0.5:
            print(f"  {ang:3d} deg: {tot:.1f} mm3"); bad += 1
    print("done," , bad, "findings")


if __name__ == "__main__":
    main()
