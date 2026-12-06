# Camera and mic setups (candidates, none chosen)

Four ways to aim the three SEN0487 mics and the camera, compared by geometry and modelled in CAD.
Setup A is option 1 ([../../option1-turntable/](../../option1-turntable/)). B, C and D reuse its parts and constants
(`setups.py` imports option 1's `rig.py`).

| | Setup | Maps | Height | Mirror left after the scan | Scan | New prints | Lazy Susan |
|---|---|---|---|---|---|---|---|
| A | Turntable, mics face up, camera faces out (option 1) | 360° around | No | Up/down | 12 windows, 0–110° | none | needed |
| B | **Panning face**: mics and camera all face the same way in a vertical triangle (r 100 mm) on a mast; the turntable pans it | whole sphere | yes, even | none | 36 windows, full turn | `face_spider`, `camera_post`, `face_mast` + 3 × `mic_arm_r100` | needed |
| C | **Spinning face**: the same face on the servo horn, turning about the camera axis (acoustic camera) | front, about ±60° | yes, in front | front/back | 12 windows, 0–110° | `spin_stand`, `face_spider`, `camera_post` + 3 × `mic_arm_r100` | **not needed** |
| D | **Raised mic**: option 1 with one arm 80 mm taller, so the mic plane tilts | whole sphere | yes, weakest at the horizon | none | 36 windows, full turn | `mic_arm_r150_tall` | needed |

Why: three mics always lie in one plane, and a plane cannot tell a sound from its mirror image on the other
side. Turning about an axis square to the plane (A, C) leaves the mirror in place. Turning about an axis that
lies in the plane (B) or crosses it at a slant (D) sweeps the plane through space, so after a full turn every
direction has its own delays. The cost is the 120° shortcut: B and D need the whole turn.

## Geometry study (`coverage.py`, our calculation)

Far-field delay geometry only: a Cramér-Rao-style bound for the same delay noise in every listen window,
relative to setup A's azimuth bound (= 1), median over ±30° elevation. It ranks geometries; room error is
the research's 5–15° estimate.

| | Azimuth bound | Elevation bound | Elevation at the horizon (±6°) | Directions with a mirror twin |
|---|---:|---:|---:|---:|
| A | 1.00 | 3.6 | 21 | 88 % |
| B | 1.22 | 0.88 | 0.87 | 0 % |
| C (front view) | 1.69 | 1.60 | 1.50 | 75 % |
| D | 0.58 | 1.32 | 1.62 | 0 % |

B and D listen 36 times per scan against 12. At equal scan time multiply their bounds by √3
(B 2.1 / 1.5, D 1.0 / 2.3). Full maps: `out/coverage.png`.

## Files

| Path | What |
|---|---|
| `setups.py` | CAD for B, C, D. Every new dimension is a named constant at the top. |
| `coverage.py` | Geometry study; mic positions come from `setups.mic_positions()` |
| `export_web.py` | Writes `viewer/setup_{A,B,C,D}.json` |
| `render_preview.py` | Writes `out/preview_{B,C,D}_{iso,front,side}.png` |
| `viewer/index.html` | Comparison viewer: switch setups, run each scan, mic triangle and camera view drawn on the model |
| `out/stl/` | New printable parts |
| `out/setup_{B,C,D}.step` / `.glb` | Full assemblies |

```
.venv/Scripts/python cad/archive/camera-setups/setups.py
.venv/Scripts/python cad/archive/camera-setups/coverage.py
.venv/Scripts/python cad/archive/camera-setups/export_web.py
.venv/Scripts/python cad/archive/camera-setups/render_preview.py
```

Viewer: `python -m http.server -d cad/archive/camera-setups/viewer`.

## New printed parts

| Part | File | Size (mm) | Qty | Orientation | Used in |
|---|---|---|---|---|---|
| Face spider | `face_spider.stl` | 188 × 166 × 15 | 1 | Front face down, boss up | B, C |
| Camera post | `camera_post.stl` | 56 × 25 × 33 | 1 | Standing on its base | B, C |
| Face mast | `face_mast.stl` | 30 × 110 × 117 | 1 | On its side | B |
| Spin stand | `spin_stand.stl` | 160 × 198 × 160 | 1 | Plate down; teardrop horn hole, no supports | C |
| Tall mic arm | `mic_arm_r150_tall.stl` | 99 × 26 × 114 | 1 | Flat, column up, brim | D |
| Mic arm r100 | option 1's `mic_arm_r100.stl` | 49 × 26 × 34 | 3 | Flat, column up | B, C |

## Hardware and assembly

No heat-set inserts (as in option 1): M3 hex nuts sit in printed pockets and slots.

**B, panning face.** Option 1 minus the camera mast, plus: 12 M3 nuts in the spider (arms 6 and camera post 2
pressed into the pockets on its back, mast 4 pushed into the side slots of the boss); mast to the upper
deck's camera-mast holes 4 × M3×10, nuts in the deck's underside pockets; mast to spider 4 × M3×16 from
behind; arms 6 × M3×12; camera post 2 × M3×12; camera 4 × M2×5. Build option 1 to the hub, screw the mast on, fit arms and
mics (facing forward) to the spider, bolt the spider to the mast, then the camera post and camera. The ribbon
runs through the slot under the boss to the Pi Zero W.

**C, spinning face.** 8 M3 nuts in the pockets on the spider's back; servo to tower 4 × M2×8 from behind; spider to horn
4 × M3×16 from the front (fit these before the camera post, which covers them); arms, camera post and camera
as in B; 4 rubber feet; 20 mm strap. Centre the servo at 2048 and scan 2048 ± 625 steps (±55°) so the mic
leads and ribbon twist least. Only the face moves, so the Pi Zero W and power bank are optional: the Feather
can plug into the Jetson by USB and the camera into a Jetson camera port (the research's cable fallback).

**D, raised mic.** Swap the arm at 90° (the +y arm, behind the camera) for the tall arm. Scan the full turn
and steer SRP-PHAT over azimuth × elevation with the true 3D mic positions.

## Check before trusting

- C hangs the face on the servo horn, about 50 mm in front of the case. Check for wobble.
- B puts weight 260 mm up on the hub. Use a low servo acceleration; check the hub does not rock at stops.
- In C the camera image turns with the face: de-rotate each still by the encoder angle.
- Mic port position and horn screw size: same assumptions as option 1 (see its README).
