"""Preview PNGs for option 1b. Run: .venv/Scripts/python cad/archive/option1b-screwless/render_preview.py"""
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / "option1-turntable"))
import render_preview as rp  # noqa: E402  (option 1's renderer)
import rig_screwless as r  # noqa: E402

rp.OUT = HERE / "out"

if __name__ == "__main__":
    parts, assy = r.build()
    rig_only = rp.collect(assy, skip=("Jetson", "adapter"))
    rp.render(*rig_only, 28, -60, "preview_iso.png", title="Option 1b: no screws")
    rp.render(*rig_only, 90, -90, "preview_top.png", title="Top view")
    rp.render(*rig_only, 0, -90, "preview_front.png", title="Front view")
    under = rp.collect(assy, skip=("Jetson", "adapter", "upper deck", "mic", "SEN0487", "bank", "Pi 4", "Raspberry",
                                   "Feather", "camera", "mast", "hub"))
    rp.render(*under, 35, -50, "preview_base.png", title="Base, servo and horn dowels (hub removed)")
    hub = rp.collect(assy, skip=("Jetson", "adapter", "upper deck", "mic", "SEN0487", "Pi 4", "Raspberry",
                                 "Feather", "camera", "mast"))
    rp.render(*hub, 30, -35, "preview_hub.png", title="Hub with bank and leg mushrooms (upper deck removed)")
    print("ok")
