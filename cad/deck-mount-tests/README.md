# Deck mount fit tests (mics and camera)

Short OpenSCAD cut-outs of the mic posts and the camera mast on option 1's upper deck
([../option1-turntable/rig.py](../option1-turntable/rig.py): `make_mic_post()` and the mast in `make_upper_deck()`).
Each keeps only what the board touches (pocket and ledge, standoffs and pilot holes), so it prints in minutes
instead of the whole deck. The constants in `deck_mounts.scad` copy `rig.py`. If a fit changes, change the
same constant in `rig.py` before printing the deck.

| Part | File | Size (mm) | What it checks |
|---|---|---|---|
| Mic test | `out/stl/mic_test.stl` | 22 × 15 × 10 | One short mic post: board pocket (0.2 mm per side), 2 pilot holes for M3 self-tapping screws (13 mm apart, matching the board's holes), ledge under the far long side and short ends. The pin side is fully open from the bed to the top |
| Camera test | `out/stl/camera_test.stl` | 26 × 18 × 5.6 | Thin open frame (1.6 mm) with the mast's 4 standoffs (Ø5 × 4) and Ø1.7 M2 pilot holes, 21 × 12.5 mm pattern |

```
openscad -o out/stl/mic_test.stl    -D 'PART="mic"'    cad/deck-mount-tests/deck_mounts.scad
openscad -o out/stl/camera_test.stl -D 'PART="camera"' cad/deck-mount-tests/deck_mounts.scad
```

## Print

Both print as they lie, no supports. The mic post stands on the bed, pocket up. The camera frame prints flat with the standoffs up, so its pilot holes are
vertical; on the real mast they are horizontal and come out slightly smaller and less round. If the screws are
only just right here, expect them to be a bit tighter in the mast.

## SEN0487 board

From DFRobot's drawing ([SEN0487_mems-microphone-sensor_dimension_V1.0.pdf](https://dfimg.dfrobot.com/wiki/17383/SEN0487_mems-microphone-sensor_dimension_V1.0.pdf)):

| | Value |
|---|---|
| Board | 18.0 × 12.5 mm, 1.0 mm thick |
| Mounting holes | 2, 13.00 mm apart (2.5 mm in from each short end), 2.30 mm in from the pin edge. Diameter not dimensioned: drawn about 3.6 mm, taken as M3 |
| Pins | GND, VCC, A on one long edge, centred, 1.41 mm in, 2.54 mm pitch |

> **`rig.py` does not match yet.** Its mic post and mic placeholder have the header on a short side (pins at
> x = −7.7, lead window toward the rig axis), a 1.6 mm board and no screws. Fix `make_mic_post()` and `make_mic()`
> before printing the deck.

## Fit test

**Mics (SEN0487):** set the board in the pocket, pins down and on the open side, and screw it on with
2 × M3×6 self-tapping screws (M2 if the holes turn out smaller: set `MIC_SCREW_PILOT = 1.7`). Check that the
holes line up, the screws bite, and the header and its leads come out between the two screw blocks
(8 mm gap for the 7.6 mm header). If the pocket is too tight or loose, change `MIC_FIT`. Also check where the
mic port sits (the research wants mic positions within ±2 mm).

**Camera (Joy-IT RB-CAMERA-JT-V2-120):** screw the board on with 4 × M2×5. The holes should line up without
forcing, the screws should bite and not split the standoffs, and nothing on the back of the board (ribbon
connector) should reach down past the 4 mm standoffs. If the pattern is off, change `CAM_HOLE_DX` / `CAM_HOLES_FROM_TOP`. If the screws
are loose or too tight, change `PILOT_D` here and the `0.85` radius in `rig.py`.
