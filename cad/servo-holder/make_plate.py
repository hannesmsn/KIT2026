"""Print plate: the lower level and the servo holder side by side on the bed, as one STL for one slice on the
Core One L (300 x 300 mm). Each part keeps its own STL; this only places copies of both meshes (no boolean union,
so it cannot fail). PrusaSlicer's command line crashes when it arranges the two itself.

    python cad/servo-holder/make_plate.py          (export both parts first)
"""
from pathlib import Path

HERE = Path(__file__).parent
PARTS = [  # STL, offset (x, y): each part is also lifted so its lowest point sits on the bed
    (HERE / "out/stl/servo_holder.stl", (0.0, -65.0)),                # 160 x 160, y -145 .. 15
    (HERE / "../lower-level/out/stl/lower_level.stl", (0.0, 85.0)),   # 143 x 104, y 33 .. 137
]
OUT = HERE / "out/plate.stl"


def facets(path):
    """ASCII STL (as OpenSCAD writes it) -> list of (normal line, 3 vertices)."""
    out, verts, normal = [], [], None
    for line in path.read_text().splitlines():
        w = line.split()
        if w[:1] == ["facet"]:
            normal, verts = line.strip(), []
        elif w[:1] == ["vertex"]:
            verts.append(tuple(map(float, w[1:4])))
        elif w[:1] == ["endfacet"]:
            out.append((normal, verts))
    return out


lines = ["solid plate"]
for path, (dx, dy) in PARTS:
    f = facets(path)
    dz = -min(v[2] for _, vs in f for v in vs)
    for normal, vs in f:
        lines += [f"  {normal}", "    outer loop"]
        lines += [f"      vertex {x + dx:.6f} {y + dy:.6f} {z + dz:.6f}" for x, y, z in vs]
        lines += ["    endloop", "  endfacet"]
lines.append("endsolid plate")
OUT.write_text("\n".join(lines) + "\n")
print(f"wrote {OUT}")
