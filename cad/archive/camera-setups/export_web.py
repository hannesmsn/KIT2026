"""Export setups A-D as compact JSON meshes for the comparison viewer (cad/archive/camera-setups/viewer/index.html).

Run:  .venv/Scripts/python cad/archive/camera-setups/export_web.py
Writes cad/archive/camera-setups/viewer/setup_{A,B,C,D}.json: parts (z-up, mm, base64 Float32 positions and
Uint32 indices), the scan (rotation axis, pivot, sweep), mic positions, camera pose and label anchors.
"""
import base64
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import setups  # noqa: E402
from setups import rig  # noqa: E402

OUT = HERE / "viewer"


def b64(a):
    return base64.b64encode(np.ascontiguousarray(a).tobytes()).decode("ascii")


LENS_TURNTABLE = [0, -9.0, rig.MOUNT_TOP + rig.CAM_LENS_Z]
LENS_FACE_Y = setups.SPIDER_FRONT_Y - setups.CAM_BOARD_FRONT_Z - 7.0

TOP = (0.5, 0.5, 1.0)      # label anchor as fractions of the part's bounding box
RIGHT_TOP = (1.0, 0.5, 1.0)
FRONT_LEFT_TOP = (0.0, 0.0, 1.0)
HUB_FACE_Z = rig.MOUNT_TOP + setups.FACE_CENTRE_ABOVE_DECK


def spoke_point(zc):
    """A point on the lower-left spoke of the face spider, for its label."""
    x, z = setups.polar(58, 210)
    return [x, setups.SPIDER_FRONT_Y - 2, zc + z]


META = {
    "A": dict(axis=[0, 0, 1], pivot=[0, 0, 0], sweep=[0, 110, 10], explode=[0, 0, 1],
              lens=LENS_TURNTABLE, view=[0, -1, 0],
              labels=[["SEN0487 mics", "SEN0487 mic 1", TOP], ["Joy-IT camera", "Joy-IT IMX219-120 camera", TOP],
                      ["Raspberry Pi 4", "Raspberry Pi 4", TOP], ["Feather RP2350", "Feather RP2350", TOP],
                      ["Power bank", "power bank", TOP],
                      ["Lazy-Susan bearing", "lazy-Susan bearing (lower)", RIGHT_TOP],
                      ["Base", "base [printed]", FRONT_LEFT_TOP]]),
    "B": dict(axis=[0, 0, 1], pivot=[0, 0, 0], sweep=[0, 350, 10], explode=[0, 0, 1],
              lens=[0, LENS_FACE_Y, HUB_FACE_Z], view=[0, -1, 0],
              labels=[["SEN0487 mics", "SEN0487 mic 1", TOP], ["Joy-IT camera", "Joy-IT IMX219-120 camera", TOP],
                      ["Face spider", "face spider [printed]", spoke_point(HUB_FACE_Z)],
                      ["Face mast", "face mast [printed]", (0.5, 1.0, 1.0)],
                      ["Raspberry Pi 4", "Raspberry Pi 4", TOP], ["Power bank", "power bank", TOP],
                      ["Lazy-Susan bearing", "lazy-Susan bearing (lower)", RIGHT_TOP],
                      ["Base", "base [printed]", FRONT_LEFT_TOP]]),
    "C": dict(axis=[0, -1, 0], pivot=[0, 0, setups.SPIN_AXIS_Z], sweep=[0, 110, 10], explode=[0, -1, 0],
              lens=[0, LENS_FACE_Y, setups.SPIN_AXIS_Z], view=[0, -1, 0],
              labels=[["SEN0487 mics", "SEN0487 mic 1", TOP], ["Joy-IT camera", "Joy-IT IMX219-120 camera", TOP],
                      ["Face spider", "face spider [printed]", spoke_point(setups.SPIN_AXIS_Z)],
                      ["STS3215 servo", "STS3215 servo", RIGHT_TOP],
                      ["Spin stand", "spin stand [printed]", (1.0, 0.45, 1.0)],
                      ["Feather and Pi 4, on the back", "Feather RP2350", TOP],
                      ["Power bank", "power bank", TOP]]),
    "D": dict(axis=[0, 0, 1], pivot=[0, 0, 0], sweep=[0, 350, 10], explode=[0, 0, 1],
              lens=LENS_TURNTABLE, view=[0, -1, 0],
              labels=[["Raised mic, +80 mm", "SEN0487 mic 1", TOP], ["SEN0487 mics", "SEN0487 mic 3", TOP],
                      ["Joy-IT camera", "Joy-IT IMX219-120 camera", TOP], ["Power bank", "power bank", TOP],
                      ["Lazy-Susan bearing", "lazy-Susan bearing (lower)", RIGHT_TOP],
                      ["Base", "base [printed]", FRONT_LEFT_TOP]]),
}


def export_one(key, assy, mics):
    parts, boxes = [], {}
    for shape, name, loc, color in assy:
        path = name.split("/")
        sh = shape.moved(loc)
        verts, faces = sh.tessellate(0.2, 0.3)
        if not faces:
            continue
        pos = np.array([(p.x, p.y, p.z) for p in verts], dtype=np.float32)
        idx = np.array(faces, dtype=np.uint32).ravel()
        leaf = path[-1]
        bb = sh.BoundingBox()
        boxes[leaf] = (bb, path[1] if len(path) > 2 else "")
        parts.append({"name": leaf, "group": path[1] if len(path) > 2 else "",
                      "color": [round(c, 3) for c in color.toTuple()[:3]], "pos": b64(pos), "idx": b64(idx)})
    labels = []
    for text, part, where in META[key]["labels"]:
        bb, group = boxes[part]
        if isinstance(where, list):                     # absolute point (mm)
            at = where
        else:                                           # fractions of the bounding box, 4 mm above
            fx, fy, fz = where
            at = [bb.xmin + fx * bb.xlen, bb.ymin + fy * bb.ylen, bb.zmin + fz * bb.zlen + (4 if fz == 1 else 0)]
        labels.append({"text": text, "part": part, "group": group, "at": [round(c, 1) for c in at]})
    meta = {k: v for k, v in META[key].items() if k != "labels"}
    data = {"key": key, "units": "mm", "up": "z", **meta, "labels": labels,
            "mics": [[round(c, 1) for c in m] for m in mics], "parts": parts}
    f = OUT / f"setup_{key}.json"
    f.write_text(json.dumps(data, separators=(",", ":")))
    print(f"{key}: {len(parts)} parts, {f.stat().st_size / 1e6:.2f} MB")


def main():
    OUT.mkdir(exist_ok=True)
    mics = setups.mic_positions()
    _, a = rig.build()
    export_one("A", a, mics["A"])
    _, assys = setups.build()
    for k, assy in assys.items():
        export_one(k, assy, mics[k])


if __name__ == "__main__":
    main()
