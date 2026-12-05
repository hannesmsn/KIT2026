# Full assembly (option 1 turntable)

The whole current machine in one 3D model: [upper deck v2](../upper-deck/) on the [lower level](../lower-level/),
with the Pi 4, Feather, camera, 3 mics, power bank, lazy-Susan bearing and servo.

| File | What |
|---|---|
| `build_assembly.py` | Builds the model. Needs only the repo's `.venv` (cadquery, numpy), no OpenSCAD |
| `out/full_assembly.glb` | The model: opens in Windows 3D Viewer, Blender or any glTF viewer. Parts are named and grouped (upper deck, lower level, drive) |
| `viewer/index.html` | Web viewer: orbit, exploded view, hide parts, click a part to name it. Loads `viewer/full_assembly.json` |

```
.venv/Scripts/python cad/assembly/build_assembly.py
python -m http.server -d cad/assembly/viewer      # then open http://localhost:8000 (the page can't load its JSON from disk)
```

## Where the parts come from

- **Printed parts:** the committed STLs, `../upper-deck/out/stl/upper_deck.stl` and `../lower-level/out/stl/lower_level.stl`.
  If you change a SCAD file, export its STL first, then run the script again.
- **Boards, mics, bank:** the preview blocks from `upper_deck.scad`, `mounts.scad` and `lower_level.scad`, rebuilt
  in Python at the same positions. Their sizes are read from the SCAD constants, so changes there carry over.
- **Bearing and servo:** the placeholders from `lower_level.scad`. The servo's orientation is still open, and
  the bearing is a plain square plate with its opening.
- **Not included:** the base under the bearing (still open), cables, screws, and the Jetson and bus adapter.

Same frame as the SCAD files: mm, z up, rotation axis = z axis, z = 0 is the upper deck's underside, the camera
looks along −y. The GLB converts this to glTF's y-up metres.
