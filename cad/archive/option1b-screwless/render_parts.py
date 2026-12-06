"""Sheet of all printed parts in print orientation. Run: .venv/Scripts/python cad/archive/option1b-screwless/render_parts.py"""
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from mpl_toolkits.mplot3d.art3d import Poly3DCollection

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import rig_screwless as r  # noqa: E402

LIGHT = np.array([0.4, -0.5, 0.8]) / np.linalg.norm([0.4, -0.5, 0.8])

if __name__ == "__main__":
    parts, _ = r.build()
    names = list(parts)
    fig = plt.figure(figsize=(18, 11), dpi=100)
    for i, n in enumerate(names):
        p = r.PRINT_POSE.get(n, lambda s: s)(parts[n])
        bb = p.val().BoundingBox()
        p = p.translate((-(bb.xmin + bb.xmax) / 2, -(bb.ymin + bb.ymax) / 2, -bb.zmin))
        v, f = p.val().tessellate(0.1, 0.2)
        v = np.array([(q.x, q.y, q.z) for q in v]); t = v[np.array(f)]
        nn = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]); nn /= np.linalg.norm(nn, axis=1, keepdims=True) + 1e-12
        shade = 0.4 + 0.6 * np.clip(np.abs(nn @ LIGHT), 0, 1)
        ax = fig.add_subplot(3, 4, i + 1, projection="3d", computed_zorder=False)
        ax.add_collection3d(Poly3DCollection(t, facecolors=np.clip(np.array([0.93, 0.47, 0.17]) * shade[:, None], 0, 1),
                                             edgecolors="none"))
        lo, hi = v.min(0), v.max(0); c, rr = (lo + hi) / 2, (hi - lo).max() / 2
        ax.set_xlim(c[0] - rr, c[0] + rr); ax.set_ylim(c[1] - rr, c[1] + rr); ax.set_zlim(c[2] - rr, c[2] + rr)
        ax.set_box_aspect((1, 1, 1)); ax.view_init(30, -60); ax.set_axis_off()
        ax.set_title(f"{n}.stl  x{r.QTY[n]}  ({bb.xlen:.0f} x {bb.ylen:.0f} x {bb.zlen:.0f} mm)", fontsize=10)
    fig.suptitle("Option 1b printed parts, as they lie on the bed (bed = bottom)")
    fig.tight_layout()
    fig.savefig(HERE / "out" / "preview_parts.png", facecolor="white")
    print("ok")
