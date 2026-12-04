"""Export the assembly as compact JSON meshes for the web viewer (cad/option1-turntable/viewer/index.html).

Run:  .venv/Scripts/python cad/option1-turntable/export_web.py
Writes cad/option1-turntable/viewer/rig_web.json: one entry per part, z-up, millimetres, with
base64 Float32 vertex positions and Uint32 triangle indices.
"""
import base64
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import rig  # noqa: E402

OUT = Path(__file__).parent / "viewer" / "rig_web.json"


def b64(a):
    return base64.b64encode(np.ascontiguousarray(a).tobytes()).decode("ascii")


def main():
    _, assy = rig.build()
    parts = []
    for shape, name, loc, color in assy:
        path = name.split("/")
        sh = shape.moved(loc)
        verts, faces = sh.tessellate(0.15, 0.25)
        if not faces:
            continue
        pos = np.array([(p.x, p.y, p.z) for p in verts], dtype=np.float32)
        idx = np.array(faces, dtype=np.uint32).ravel()
        parts.append({
            "name": path[-1],
            "group": path[1] if len(path) > 2 else "",
            "color": [round(c, 3) for c in color.toTuple()[:3]],
            "pos": b64(pos),
            "idx": b64(idx),
        })
    OUT.write_text(json.dumps({"units": "mm", "up": "z", "parts": parts}))
    print(f"{len(parts)} parts, {OUT.stat().st_size / 1e6:.2f} MB -> {OUT}")


if __name__ == "__main__":
    main()
