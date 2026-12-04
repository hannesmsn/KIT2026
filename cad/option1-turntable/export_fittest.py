"""Export the Version A fit-test print set for the fit-test viewer (cad/option1-turntable/fittest/index.html).

Run:  .venv/Scripts/python cad/option1-turntable/export_fittest.py
Writes cad/option1-turntable/fittest/fittest_web.json.

Each printed part is stored once, in its print orientation (lowest point at z = 0, centred in x/y), with
one 4x4 matrix per copy for where it sits on a print plate and one for where it sits in the assembled
rig. The fit test has no base, so the assembly stands with the hub's underside at z = 0. Bought parts
(bank, Pi 4, Feather, camera, mics) come along as context meshes in assembled position. z-up, mm.
"""
import base64
import json
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import rig  # noqa: E402

OUT = Path(__file__).parent / "fittest" / "fittest_web.json"
PLATE = 220.0                       # square plate drawn in the viewer
PLATE_X = (-125.0, 125.0)           # plate centres: 1 upper deck, 2 hub and pin
Z0 = rig.HUB_Z0                     # assembled rig is lowered by this so the hub stands on the table


def b64(a):
    return base64.b64encode(np.ascontiguousarray(a).tobytes()).decode("ascii")


def rot(axis, deg):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    m = np.eye(4)
    i, j = {"x": (1, 2), "y": (2, 0), "z": (0, 1)}[axis]
    m[i, i], m[i, j], m[j, i], m[j, j] = c, -s, s, c
    return m


def tr(x, y, z):
    m = np.eye(4)
    m[:3, 3] = (x, y, z)
    return m


def mesh(shape, tol):
    verts, faces = shape.val().tessellate(tol, 0.25)
    return np.array([(p.x, p.y, p.z) for p in verts]), np.array(faces, dtype=np.uint32).ravel()


def apply(m, v):
    return v @ m[:3, :3].T + m[:3, 3]


# name, file, base shape, print rotation, base->assembled matrices, plate, slot (x, y), orientation, note
UP = np.eye(4)
PRINTED = [
    ("Upper deck", "upper_deck.stl", rig.make_upper_deck(), UP, [tr(0, 0, -Z0)], 1, (0, 0),
     "Flat, mic posts and mast up",
     "One part: ring frame, the three mic posts (r 70 mm), the camera mast and the board standoffs."),
    ("Hub", "hub.stl", rig.make_hub(), UP, [tr(0, 0, -Z0)], 2, (0, -8),
     "Flat, legs up", "X of spokes; the four legs guide the bank and their pegs hold the upper deck."),
    ("Bank pin", "bank_pin.stl", rig.make_bank_pin(), rot("y", 90), [tr(0, 0, rig.HUB_TOP - Z0)], 2, (0, 86),
     "On its side, T profile on the bed", "Stands in the hub bar at the bank's loading end and locks it."),
]


def main():
    parts, footprints = [], []
    for name, file, base, R, assembled, plate, slot, orient, note in PRINTED:
        v, f = mesh(base, 0.12)
        vr = apply(R, v)
        lo, hi = vr.min(0), vr.max(0)
        c = np.array([(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, lo[2]])
        local = (vr - c).astype(np.float32)
        size = hi - lo
        to_asm = [A @ np.linalg.inv(R) @ tr(*c) for A in assembled]
        slots = [slot]
        to_bed = [tr(PLATE_X[plate - 1] + sx, sy, 0) for sx, sy in slots]
        for sx, sy in slots:
            footprints.append((plate, sx - size[0] / 2, sx + size[0] / 2, sy - size[1] / 2, sy + size[1] / 2, name))
        parts.append({
            "name": name, "file": file, "plate": plate, "orient": orient, "note": note,
            "size": [round(float(s), 1) for s in size],
            "volume": round(base.val().Volume() / 1000, 1),          # cm3, one copy
            "pos": b64(local), "idx": b64(f),
            "bed": [m.T.ravel().round(4).tolist() for m in to_bed],  # column-major, as three.js expects
            "asm": [m.T.ravel().round(4).tolist() for m in to_asm],
        })

    # sanity: every part on its plate, no two overlapping
    for i, (p, x0, x1, y0, y1, n) in enumerate(footprints):
        assert -PLATE / 2 + 5 <= x0 and x1 <= PLATE / 2 - 5 and -PLATE / 2 + 5 <= y0 and y1 <= PLATE / 2 - 5, n
        for q, a0, a1, b0, b1, m in footprints[i + 1:]:
            assert p != q or x1 + 4 < a0 or a1 + 4 < x0 or y1 + 4 < b0 or b1 + 4 < y0, (n, m)

    # bought parts on the turntable, for the fit check (no bearing: the fit test has the hub on the table)
    _, assy = rig.build()
    context = []
    for shape, path, loc, color in assy:
        leaf = path.split("/")[-1]
        if "/rotating/" not in f"/{path}/" or "[printed]" in leaf or "bearing" in leaf:
            continue
        v, f = mesh(cq_moved(shape, loc), 0.3)
        if not len(f):
            continue
        context.append({"name": leaf, "color": [round(c, 3) for c in color.toTuple()[:3]],
                        "pos": b64(apply(tr(0, 0, -Z0), v).astype(np.float32)), "idx": b64(f)})

    data = {"units": "mm", "up": "z", "plate": PLATE, "plateX": PLATE_X, "parts": parts, "context": context,
            "heights": {"hubTop": round(rig.HUB_TOP - Z0, 1), "deckTop": round(rig.MOUNT_TOP - Z0, 1),
                        "mic": round(rig.MOUNT_TOP + rig.MIC_TOP - 0.2 - Z0, 1),
                        "lens": round(rig.MOUNT_TOP + rig.CAM_LENS_Z - Z0, 1)}}
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(data))
    for p in parts:
        print(f"{p['name']:14s} plate {p['plate']}  {p['size'][0]:6.1f} x {p['size'][1]:6.1f} x {p['size'][2]:5.1f} mm"
              f"  {p['volume']:6.1f} cm3 x {len(p['bed'])}")
    print(f"{len(context)} context meshes, {OUT.stat().st_size / 1e6:.2f} MB -> {OUT}")


def cq_moved(shape, loc):
    import cadquery as cq
    return cq.Workplane().add(shape.moved(loc))


if __name__ == "__main__":
    main()
