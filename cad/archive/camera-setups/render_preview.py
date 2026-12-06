"""Render preview PNGs of setups B, C and D (matplotlib, no CAD GUI needed).

Run:  .venv/Scripts/python cad/archive/camera-setups/render_preview.py
Writes cad/archive/camera-setups/out/preview_<setup>_*.png
"""
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / "option1-turntable"))
import render_preview as rp  # noqa: E402  (option 1's renderer)
import setups  # noqa: E402

rp.OUT = HERE / "out"
STATION = ("Jetson", "adapter")

if __name__ == "__main__":
    _, assys = setups.build()
    titles = {"B": "B  Panning face: mics and camera face forward",
              "C": "C  Spinning face (acoustic camera)",
              "D": "D  Turntable, one mic raised 80 mm"}
    for k, a in assys.items():
        rig_only = rp.collect(a, skip=STATION)
        rp.render(*rig_only, 22, -62, f"preview_{k}_iso.png", title=titles[k])
        rp.render(*rig_only, 0, -90, f"preview_{k}_front.png", title=titles[k] + ", front")
        rp.render(*rig_only, 0, 0, f"preview_{k}_side.png", title=titles[k] + ", side")
    print("ok")
