# CAD: the turning deck

The device is three printed parts stacked on one Feetech STS3215-C046 bus servo. Everything above the servo horn
turns; the servo and its holder stay put. Each part folder has a README with the full detail, and every dimension is
a named constant at the top of its `.scad` file.

![Upper deck on the lower level, with the power bank](lower-level/out/preview_iso.png)

| Part | Folder | What it does | Size, plastic | Print file (in [`gcode/`](gcode/)) |
|---|---|---|---|---|
| Upper deck v2 | [upper-deck/](upper-deck/) | Turns. 3 mics on r = 150 mm at 90°, 210°, 330°; camera on the axis, tilted up 8°; Pi 4 and Feather on press-fit pegs | 283 × 246 × 40 mm, 44 cm³ | `upper_deck_0.4n_0.15mm_PLA_COREONEL_3h13m.bgcode` (Core One L, 0.15 mm) |
| Lower level | [lower-level/](lower-level/) | Turns. Holds the 135 × 69 × 16 mm power bank; 4 legs carry the deck; screwed to the servo horn | 143 × 104 × 27.5 mm, 32 cm³ | `lower_level_0.4n_0.2mm_PLA_COREONE_59m.bgcode`, or on one plate with the holder below |
| Servo holder | [servo-holder/](servo-holder/) | Fixed base. A short bin round the lower half of the servo, 6 mm under it for the wire, 4 short arms with a Ø3.4 screw hole each for stabilising arms | 88 × 68 × 22.2 mm, 11.6 cm³ | `lower_level_servo_holder_0.4n_0.2mm_PLA_COREONE_1h17m.bgcode` (both lower parts, 1 h 18 min, 34 g) |

Other folders:

| Folder | What |
|---|---|
| [assembly/](assembly/) | The whole machine as one model (GLB and a web viewer), built from the committed STLs |
| [servo-horn-adapter/](servo-horn-adapter/) | Fit test for the servo horn's screw pattern. **Works** |
| [deck-mount-tests/](deck-mount-tests/) | Fit tests for the mic holder, the camera frame and the board pegs |
| [option1-turntable/](option1-turntable/) | The first full turntable model (CadQuery); the parts above replace its deck and hub |
| [gcode/](gcode/) | Sliced print files for the Prusa Core One / Core One L, plus `keks.bgcode` |
| [archive/](archive/) | Options we did not build: the screwless variant, camera setups B–D, unused slices |

Slicer estimates have run about 5 % short: the upper deck's 1 h 26 min Core One slice took about 1.5 h.

## How the stack fits together

All parts share one frame: the rotation axis is the z axis, z = 0 is the upper deck's underside, and front is −y
(where the camera looks).

| z (mm) | What |
|---|---|
| +40 | Mic boards (r = 150 mm) |
| +26 | Camera lens |
| 0 to +4 | Upper deck |
| −3 to −19 | Power bank, 3 mm under the deck |
| −19 to −24 | Lower level's floor |
| −24 | Servo horn's top face: the joint between turning and fixed |
| −28.7 to −57.7 | Servo case (the bottom pad reaches −59.2) |
| −43 | Top of the holder's bin, half way up the case |
| −65.2 | Table, the holder's print bed |

The joints, top to bottom:

1. **Upper deck on the lower level:** 4 pegs (Ø5.4) press into the deck's Ø5.3 holes, with a drop of CA or epoxy in
   each hole. Only one way round holds the bank right: the lower level's corner stops (the bank's port end) go under
   the Feather, at −x.
2. **Lower level on the servo horn:** 4 × M3×6 through Ø3.4 holes on a 10 mm square. The heads sink into counterbores
   under the bank, so screw this before the bank goes in. This is the only screwed joint in the rig.
3. **Servo in the holder:** plug the cable in, lead it out through a window at the bottom of either long wall, then
   drop the servo in from above, horn up. The bin's walls stop it turning and the rig's weight holds it down.
4. **Power bank:** slides in from +x, port end first, until 2 snap arms click behind it; pull firmly toward +x to
   take it out. The port end (−x) stays open for the USB-C cable to the Pi and for a charger.

**No cable crosses the turning joint**, so the deck can spin without limit: the bank powers the Pi, the Pi powers the
Feather, the Feather powers the mics, and data leaves over Wi-Fi. The servo cable stays in the fixed base. With the
bank centred, the turning part's centre of mass sits about 5 mm behind the axis.

## Building the files

OpenSCAD 2021.01 builds the parts and PrusaSlicer 2.9.7 slices them (`winget install OpenSCAD.OpenSCAD`,
`winget install Prusa3D.PrusaSlicer`). Each part folder holds the `.scad` source, `out/stl/` with the printable STL,
and `out/preview_*.png`.

Export in this order: each assembly preview imports the STLs of the parts above it, and the shared plate needs both
lower parts.

```
openscad -o cad/upper-deck/out/stl/upper_deck.stl cad/upper-deck/upper_deck.scad
openscad -o cad/lower-level/out/stl/lower_level.stl cad/lower-level/lower_level.scad
openscad -o cad/servo-holder/out/stl/servo_holder.stl cad/servo-holder/servo_holder.scad
python cad/servo-holder/make_plate.py           # lower level + holder side by side in out/plate.stl
.venv/Scripts/python cad/assembly/build_assembly.py
```

Slice by loading the settings from an existing print file, for example the shared plate:

```
prusa-slicer-console --export-gcode --load cad/gcode/lower_level_0.4n_0.2mm_PLA_COREONE_59m.bgcode --dont-arrange --center 125,110 --output cad/gcode/<name>.bgcode cad/servo-holder/out/plate.stl
```

Every `.scad` file has a clash check: `openscad -o check.stl -D 'PART="check"' <file>.scad` must answer
"Current top level object is empty." Anything else is a collision. `-D 'PART="assembly"'` shows the part with its
neighbours.

Two tool quirks:

- PrusaSlicer's command line crashes when it arranges two parts itself (`--merge`). That is why `make_plate.py`
  places them. In the PrusaSlicer window, loading both STLs and pressing Arrange works.
- OpenSCAD's quick preview (F5) drops the holder's thin arched walls. The geometry is fine: use F6 or `--render`.

## Design rules

The parts fit because of a few shared numbers. Change any of them in every file that uses it, then re-run every
clash check.

- **Leg interface:** legs at (±46.75, ±46.75), deck holes Ø5.3, pegs Ø5.4 and 3.5 mm tall (`LEG_A`, `LEG_PEG_D`,
  `LEG_PEG_CLEAR` in `upper_deck.scad`; `LEG_A`, `DECK_HOLE`, `PEG_D` in `lower_level.scad`).
- **Horn joint:** 4 holes of Ø3.4 on a 10 mm square, fit-tested.
- **Horn height:** the horn's top face is at z = −24, the lower level's underside (`LEVEL_Z0` in `servo_holder.scad`
  = `Z0` in `lower_level.scad`).
- **Nothing fixed above z = −25.5:** the holder stays under everything that turns. Its clash check tests exactly that.
- **Keep the bank's two ends free:** the bank only comes out at +x and is only charged at −x.
- **Camera and mics:** the lower parts stay out of the camera's view (its lower edge points 37° below the horizon
  from 26 mm above the deck's underside) and within about r = 120 mm, away from the mics.
- **Print style:** rib skeletons, flat on the bed, no supports, overhangs at 45° or steeper.

## Knobs for a reprint

Several numbers come from drawings or data sheets rather than calipers. Each has a knob in its `.scad` file:

- Board pegs: `PI_PEG_D` and `FEA_PEG_D` in `mounts.scad` (the peg test in [deck-mount-tests/](deck-mount-tests/) checks them).
- Deck pegs: Ø5.4 into Ø5.3. Too tight: `PEG_D = 5.35`; too loose: 5.5.
- Servo seat: if the servo will not go in, raise `FIT` to 0.4.
- Wire room under the servo: `CABLE_ROOM` (6 mm).
- Bank snap arms: if too stiff, `ARM_T = 1.6` or `TOOTH = 1.2`.
- Stability: resting on the table, the rig slides at about 0.15 N·m, less than a hard start needs. Clamp or weigh the
  holder's arms down, or ramp the servo to speed over 0.3 s or more.
