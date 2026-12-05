# Deck mount fit tests (mics, camera, Pi and Feather pegs)

Short OpenSCAD cut-outs of the mic posts and the camera mast on option 1's upper deck
([../option1-turntable/rig.py](../option1-turntable/rig.py): `make_mic_post()` and the mast in `make_upper_deck()`).
Each keeps only what the board touches (pocket, ledge and screw holes; pegs), so it prints in minutes
instead of the whole deck. The geometry lives in [../upper-deck/mounts.scad](../upper-deck/mounts.scad), which the
new upper deck ([../upper-deck/](../upper-deck/)) uses too: a fit changed there changes the test pieces and the deck.

| Part | File | Size (mm) | What it checks |
|---|---|---|---|
| Mic test | `out/stl/mic_test.stl` | 22 × 15 × 10 | One short mic post: board pocket (0.2 mm per side), 2 pilot holes of 2.2 mm for self-tapping screws (13 mm apart, matching the board's holes), ledge under the far long side and short ends. The pin side is fully open from the bed to the top |
| Camera test | `out/stl/camera_test.stl` | 26 × 18 × 3.2 | Press fit, no screws: thin open frame (1.6 mm) with a Ø2.1 peg at each corner for the board's 4 corner holes (21 × 13.5 mm). No standoffs: the board sits right on the frame |
| Peg test | `out/stl/peg_test.stl` | 53 × 53 × 11 | The press-fit pegs the upper deck uses for the Pi 4 and the Feather, 3 sizes each, labelled. Pi (short standoffs): Ø2.7 / 2.8 / 2.9 for its 2.7 mm holes. Feather (tall standoffs): Ø2.55 / 2.65 / 2.75 for its 2.54 mm holes. The deck uses the middle size of each |

```
openscad -o out/stl/mic_test.stl    -D 'PART="mic"'    cad/deck-mount-tests/deck_mounts.scad
openscad -o out/stl/camera_test.stl -D 'PART="camera"' cad/deck-mount-tests/deck_mounts.scad
openscad -o out/stl/peg_test.stl    -D 'PART="pegs"'   cad/deck-mount-tests/deck_mounts.scad
```

## Print

All print as they lie, no supports. The mic post stands on the bed, pocket up; the camera frame and the peg test
lie flat, pegs up. PETG if you have it: the small pegs are less likely to snap off than in PLA.

## SEN0487 board

From DFRobot's drawing ([SEN0487_mems-microphone-sensor_dimension_V1.0.pdf](https://dfimg.dfrobot.com/wiki/17383/SEN0487_mems-microphone-sensor_dimension_V1.0.pdf)):

| | Value |
|---|---|
| Board | 18.0 × 12.5 mm, 1.0 mm thick |
| Mounting holes | 2, 13.00 mm apart (2.5 mm in from each short end), 2.30 mm in from the pin edge. Diameter not dimensioned: drawn about 3.6 mm, taken as M3 |
| Pins | GND, VCC, A on one long edge, centred, 1.41 mm in, 2.54 mm pitch |

## Camera board

From the team's drawing (2026-12-05): 25 × 24 mm, 6 holes of Ø2. The 4 corner holes are 21 mm apart across and
13.5 mm apart vertically, the top pair 2 mm below the top edge. The 2 inner holes (18 mm apart, about 8.6 mm below
the top) are not used. Lens block 6.5 × 6.5 mm, centred, 5.5 to 12 mm below the top edge. Board thickness taken
as 1.0 mm.

> **Old `rig.py` upper deck does not match** (superseded by [../upper-deck/](../upper-deck/), which uses these mounts):
> - Mic: its post and placeholder have the header on a short side (pins at x = −7.7, lead window toward the rig
>   axis), a 1.6 mm board and no screws. Fix `make_mic_post()` and `make_mic()`.
> - Camera: the mast has screw standoffs with M2 pilots and the corner holes 12.5 mm apart vertically
>   (`CAM_HOLES_FROM_TOP = (2.0, 14.5)`). The board's holes are 13.5 mm apart (2.0 and 15.5), and the mount is now
>   a press fit.

## Pi 4 and Feather boards

| | Holes | PCB |
|---|---|---|
| Raspberry Pi 4 | 4 × Ø2.7 on 58 × 49 mm, each in a Ø6 pad kept free of parts (official mechanical drawing) | 1.4 mm (typical) |
| Feather RP2350 | 4 × 0.1" = Ø2.54, 45.72 × 17.78 mm apart (Adafruit's Feather spec) | 1.6 mm (assumed) |

## Fit test

**Mics (SEN0487):** first test done: pocket and open pin side are good, but the 2.5 mm screw holes were just
too loose for the team's screws, so they are now 2.2 mm (`MIC_SCREW_PILOT`). The screws should cut their own
thread and hold. Still too loose: 2.0; too hard to turn or the block splits: 2.3.

**Camera (Joy-IT RB-CAMERA-JT-V2-120):** press the board straight down onto the 4 pegs, components side away
from the frame. It should need a firm push, sit flat on the frame, and not fall off when shaken. Too tight or
a peg snaps: lower `PEG_D` to 2.05. Too loose: 2.15. If the pegs do not line up with the holes, measure the hole
spacing and change `CAM_HOLE_DX` / `CAM_HOLE_DY`.

**Pi 4 and Feather pegs:** not tested yet. Push one corner hole of the board onto each peg in turn, with the board
lying off to the side of the row, not along it (the pegs sit on a diagonal so the board clears the others). The
3 short pegs are for the Pi, the 3 tall ones for the Feather. Pick the size that needs a firm push and holds when
you lift the board by its edge, without cracking the peg. Set it as `PI_PEG_D` / `FEA_PEG_D` in
[../upper-deck/mounts.scad](../upper-deck/mounts.scad). If even the largest is loose, a drop of glue on each peg
is fine.
