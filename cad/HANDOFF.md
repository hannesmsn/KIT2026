# Rig CAD: handoff

As of 2026-12-05. Online copy (with comments): [KIT2026 rig CAD: handoff](https://claude.ai/artifact/XX5TVMg6sjx7oQFVY9nZEC).

## Where things stand

The turntable rig is three printed parts stacked on one Feetech STS3215-C046 servo. All three are modelled,
clash-checked and sliced; none is printed yet. Each folder's README has the full detail, with every dimension a
named constant at the top of its `.scad` file.

| Part | Folder | What it does | Size, plastic | Print file (in `cad/gcode/`) |
|---|---|---|---|---|
| Upper deck v2 | [upper-deck/](upper-deck/) | Turns. 3 mics on r = 150 mm at 90°, 210°, 330°; camera on the axis, tilted up 8°; Pi 4 and Feather on press-fit pegs | 283 × 246 × 40 mm, 44 cm³ | `upper_deck_0.4n_0.15mm_PLA_COREONEL_3h13m.bgcode`: Core One L, 0.15 mm |
| Lower level | [lower-level/](lower-level/) | Turns. Holds the 135 × 69 × 16 mm power bank; 4 legs carry the deck; screwed to the servo horn | 143 × 104 × 27.5 mm, 32 cm³ | Shared plate below, or `lower_level_0.4n_0.2mm_PLA_COREONE_59m.bgcode` alone |
| Servo holder | [servo-holder/](servo-holder/) | Fixed base. A short bin round the lower half of the servo, 6 mm under it for the wire, 4 short arms with a Ø3.4 screw hole at each end for home-made stabilising arms | 88 × 68 × 22.2 mm, 11.6 cm³ | `lower_level_servo_holder_0.4n_0.2mm_PLA_COREONE_1h17m.bgcode`: both parts on one Core One plate, 1 h 18 min and 34 g estimated |

Fit-tested already: the servo horn screw pattern ([servo-horn-adapter/](servo-horn-adapter/)), the mic holder and
the camera pegs ([deck-mount-tests/](deck-mount-tests/)). Slicer estimates have run about 5 % short: the upper deck's
1 h 26 min Core One slice took about 1.5 h.

[assembly/](assembly/) builds the whole machine as one model (GLB and a web viewer) from the committed STLs. Unused
options and old slices are in [trash/](trash/).

## How the stack fits together

Everything above the servo horn turns; the servo and the holder stay put. All parts share one frame: the rotation
axis is the z axis, z = 0 is the upper deck's underside, and front is −y (where the camera looks).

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
   the Feather, at −x. Once glued, the deck stays on.
2. **Lower level on the servo horn:** 4 × M3×6 through Ø3.4 holes on a 10 mm square. The heads sink into counterbores
   under the bank, so screw this before the bank goes in. This is the only screwed joint in the rig.
3. **Servo in the holder:** plug the cable in, lead it out through a window at the bottom of either long wall, then
   drop the servo in from above, horn up. The bin's walls stop it turning and the rig's weight holds it down; it sits
   on 2 rails under its bottom pad and 2 ledges at its horn end. Only the top horn is fitted. The holder's 4 arms
   take home-made stabilising arms on one Ø3.4 screw each; clamp or weigh those down (see the holder's README).
4. **Power bank:** slides in from +x, port end first, until 2 snap arms click behind it; pull firmly toward +x to
   take it out. The port end (−x) stays open for the USB-C cable to the Pi's socket at about (−21, 3) on the deck,
   and for a charger.

No cable crosses the turning joint, because the servo can spin continuously: the bank powers the Pi, the Pi powers
the Feather, the Feather powers the mics, and data leaves over Wi-Fi. The servo cable stays in the fixed base.

## Files and tools

OpenSCAD 2021.01 builds the parts and PrusaSlicer 2.9.7 slices them; both install with
`winget install OpenSCAD.OpenSCAD` and `winget install Prusa3D.PrusaSlicer`. Each part folder holds the `.scad`
source, `out/stl/` with the printable STL, and `out/preview_*.png`.

Export in this order: each assembly preview imports the STLs of the parts above it, and the shared plate needs both
lower parts.

```
openscad -o cad/upper-deck/out/stl/upper_deck.stl cad/upper-deck/upper_deck.scad
openscad -o cad/lower-level/out/stl/lower_level.stl cad/lower-level/lower_level.scad
openscad -o cad/servo-holder/out/stl/servo_holder.stl cad/servo-holder/servo_holder.scad
python cad/servo-holder/make_plate.py           # lower level + holder side by side in out/plate.stl
.venv/Scripts/python cad/assembly/build_assembly.py
```

Slice by loading the settings from an existing print file. The shared plate (lower level and servo holder) uses the
Core One settings of `gcode/lower_level_0.4n_0.2mm_PLA_COREONE_59m.bgcode`, 0.2 mm layers. On the Mac the console
binary is `"/Applications/Original Prusa Drivers/PrusaSlicer.app/Contents/MacOS/PrusaSlicer"`:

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

## Rules that keep the parts fitting

The parts fit because of a few shared numbers and decisions. Change any of them in every file that uses it, then
re-run every clash check.

- **Leg interface:** legs at (±46.75, ±46.75), deck holes Ø5.3, pegs Ø5.4 and 3.5 mm tall. These live in
  `upper_deck.scad` (`LEG_A`, `LEG_PEG_D`, `LEG_PEG_CLEAR`) and `lower_level.scad` (`LEG_A`, `DECK_HOLE`, `PEG_D`).
- **Horn joint:** 4 holes of Ø3.4 on a 10 mm square, fit-tested. Do not change it without a new fit test.
- **Horn height:** the holder is built so the horn's top face is at z = −24, the lower level's underside
  (`LEVEL_Z0` in `servo_holder.scad` = `Z0` in `lower_level.scad`). A thicker lower level floor or a taller bank
  moves it.
- **Nothing fixed above z = −25.5:** the holder must stay under everything that turns. Its clash check tests exactly
  that.
- **Keep the bank's two ends free:** the deck is glued on, so the bank only comes out at +x and is only charged at
  −x. Nothing may block either end.
- **Camera and mics:** keep the lower parts out of the camera's view (its lower edge points 37° below the horizon
  from 26 mm above the deck's underside) and within about r = 120 mm, away from the mics.
- **Print style:** rib skeletons, flat on the bed, no supports, overhangs at 45° or steeper. For print time, keep
  tall parts thin and wide parts low; a sloped top surface costs top infill on every layer.

After any change: export the STL, run its clash check (and the checks of the parts above and below), re-render the
previews, re-slice, re-run `build_assembly.py`, and put the new size, volume and time in the folder's README.

## Open items

The first print is the real test: several numbers come from drawings or data sheets, not calipers. Each has a knob
in its `.scad` file.

- [ ] Print the peg test in [deck-mount-tests/](deck-mount-tests/) (`peg_test.stl`, a few minutes) and set
  `PI_PEG_D` and `FEA_PEG_D` in `mounts.scad` before printing the upper deck.
- [ ] Check the deck pegs: Ø5.4 into Ø5.3 is untested. Too tight: `PEG_D = 5.35`; too loose: 5.5.
- [ ] Check the servo seat: the holder is now measured on Waveshare's STEP model, so the fit should be right. If
  the servo will not go in, raise `FIT` to 0.4.
- [ ] Check the wire room: 6 mm under the servo's pad (`CABLE_ROOM`) assumes the plug ends about flush with the pad.
  If it sticks out further, raise `CABLE_ROOM`.
- [ ] Check the bank: 135 × 69 × 16 mm is from the data sheet. If the snap arms are too stiff (estimate about 20 N to
  pull out), use `ARM_T = 1.6` or `TOOTH = 1.2`.
- [ ] Decide on the lazy-Susan bearing. The whole turning part (about 0.5 kg) now rides on the servo's horn alone;
  nothing in the printed parts uses the bearing.
- [ ] Add the servo holder to [assembly/](assembly/). The model still has a placeholder servo with "orientation
  open" and no holder; the holder fixes it: case along +x from the shaft, x −10.1 to 35.1.
- [ ] Build the stabilising arms and screw them to the holder's 4 arm ends (one Ø3.4 hole each, positions in the
  holder's README). Clamp or weigh them down: resting on the table, the rig slides at about 0.15 N·m, less than a
  hard start needs. Or ramp the servo to speed over 0.3 s or more.

The balance is fine as designed: with the bank centred, the turning part's centre of mass sits about 5 mm behind
the axis.
