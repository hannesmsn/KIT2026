"""Render preview PNGs of the assembly with matplotlib (no CAD GUI needed).

Run:  .venv/Scripts/python cad/option1-turntable/render_preview.py
Writes cad/option1-turntable/out/preview_*.png
"""
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from mpl_toolkits.mplot3d.art3d import Poly3DCollection

sys.path.insert(0, str(Path(__file__).parent))
import rig  # noqa: E402

OUT = Path(__file__).parent / "out"
LIGHT = np.array([0.4, -0.5, 0.8]) / np.linalg.norm([0.4, -0.5, 0.8])


def collect(assy, skip=()):
    tris, cols = [], []
    for shape, name, loc, color in assy:
        leaf = name.split("/")[-1]
        if any(s in leaf for s in skip):
            continue
        sh = shape.moved(loc) if loc is not None else shape
        verts, faces = sh.tessellate(0.4, 0.3)
        v = np.array([(p.x, p.y, p.z) for p in verts])
        f = np.array(faces)
        if len(f) == 0:
            continue
        t = v[f]
        n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-12
        shade = 0.45 + 0.55 * np.clip(np.abs(n @ LIGHT), 0, 1)
        rgb = np.array(color.toTuple()[:3]) if color is not None else np.array([0.7, 0.7, 0.7])
        tris.append(t)
        cols.append(np.clip(rgb[None, :] * shade[:, None], 0, 1))
    return np.concatenate(tris), np.concatenate(cols)


def render(tris, cols, elev, azim, fname, lim=None, title=None):
    fig = plt.figure(figsize=(10, 8), dpi=110)
    ax = fig.add_subplot(111, projection="3d", computed_zorder=False)
    pc = Poly3DCollection(tris, facecolors=cols, edgecolors="none", linewidths=0)
    ax.add_collection3d(pc)
    pts = tris.reshape(-1, 3)
    lo, hi = pts.min(0), pts.max(0)
    if lim:
        lo, hi = np.array(lim[0]), np.array(lim[1])
    c, r = (lo + hi) / 2, (hi - lo).max() / 2
    ax.set_xlim(c[0] - r, c[0] + r); ax.set_ylim(c[1] - r, c[1] + r); ax.set_zlim(c[2] - r, c[2] + r)
    ax.set_box_aspect((1, 1, 1))
    ax.view_init(elev=elev, azim=azim)
    ax.set_axis_off()
    if title:
        ax.set_title(title)
    fig.tight_layout()
    fig.savefig(OUT / fname, facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    _, assy = rig.build()
    tris, cols = collect(assy)
    render(tris, cols, 28, -60, "preview_iso.png", title="Assembly")
    rig_only = collect(assy, skip=("Jetson", "adapter"))
    render(*rig_only, 90, -90, "preview_top.png", title="Top view (rig only)")
    render(*rig_only, 0, -90, "preview_front.png", title="Front view (rig only)")
    hub = collect(assy, skip=("Jetson", "adapter", "upper deck", "arm", "SEN0487", "mic ", "bank", "Pi 4",
                              "Raspberry", "Feather", "camera", "IMX219"))
    render(*hub, 40, -60, "preview_hub.png", title="Hub on servo and bearing (upper deck and bank removed)")
    print("ok")
