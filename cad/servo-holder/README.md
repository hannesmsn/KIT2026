# Servo holder (fixed base, option 1 turntable)

The fixed part under the [lower level](../lower-level/). It holds the Feetech STS3215-C046 (7.4 V, 1:147) upright,
with its output horn up on the rotation axis, so the lower level sits on the horn and turns with it. It is a short bin
round the lower half of the servo case, with 4 short arms. Each arm ends in a screw hole, where stabilising arms
made from other material (strips, profiles, whatever is to hand) are screwed on.

![Holder](out/preview_holder.png)

| File | What |
|---|---|
| `servo_holder.scad` | The part. Every dimension is a named constant at the top |
| `out/stl/servo_holder.stl` | Printable part |
| `ref/sts3215_case_rig.stl` | The real servo case and output horn, from Waveshare's STEP model, moved into the rig's frame. For previews and checks |
| `make_plate.py` | Puts this part and `lower_level.stl` together in `out/plate.stl`, for one slice |
| `out/preview_*.png` | The part, the servo in it, and the whole rig |
| `../gcode/lower_level_servo_holder_0.4n_0.2mm_PLA_COREONE_1h17m.bgcode` | Both parts on one Core One plate |

```
openscad -o out/stl/servo_holder.stl cad/servo-holder/servo_holder.scad
openscad -o check.stl -D 'PART="check"' cad/servo-holder/servo_holder.scad    # clash check, see below
python cad/servo-holder/make_plate.py
```

## The servo: STS3215-C046, measured on the STEP model

The C046 uses the same case as the rest of the STS3215 family. All sizes below were measured on Waveshare's
`ST3215.step` ([downloads](https://docs.waveshare.com/ST3215_Servo/Resources-And-Documents/), dated 2022-06-08 like
the drawing): sections and bounding boxes of the case shells, read with OpenCascade. They match every dimension on
the drawing (45.22, 24.72, 10.11, Ø19.2, 37.25 over both horns, the M2 holes).

Rig frame: x from the shaft along the case, y across, z measured down from the output horn's top face.

| | mm |
|---|---|
| Case in plan | 45.22 × 24.72 at the parting line, 0.13 less per side at the top and bottom faces (draft). Shaft 10.11 from the horn end, centred |
| Corners | Horn end: cut at 45°, legs 2.7. Far end: r = 2.05 |
| Output horn | Ø19.2 × 4.5, top face at 0 |
| Case top face | 4.7 down (its raised pad reaches 2.1 down) |
| Case bottom face | 33.7 down. The faces are 29.0 apart |
| Bottom pad | 35.2 down (1.5 proud), x 6.0 to 34.5, full width less 0.36 per side |
| Plug slot | Through the pad at x 11.2 to 16.5, \|y\| < 10. The 2 sockets face down, their mouth 5.1 inside the pad. The plug goes in from below |
| Motor end cap | 37.1 down, x 18.3 to 29.6, \|y\| < 9.1 |
| Bottom shaft boss | Ø6, 37.8 down: the lowest point of the case (no bottom horn fitted) |
| M2 holes (Ø1.6) | Bottom pad: x 8.3 and 32.75, y ±10.25. Top: x 8.3 and 29.0. Not used here |

`ref/sts3215_case_rig.stl` is that model (case shells and output horn, no internals) already placed in the rig.

## Layout

Same frame as the upper deck and the lower level: z = 0 is the upper deck's underside, the rotation axis is the z axis.
The servo's shaft is on the axis, and its case runs along +x from there (x −10.1 to 35.1).

![Servo in the holder](out/preview_servo.png)

| z (mm) | What |
|---|---|
| −24 | Output horn's top face = the lower level's underside |
| −28.7 | Case top face |
| −43 | Bin top: half way up the case |
| −57.7 | Case bottom face, on 2 ledges at the horn end |
| −59.2 | Bottom pad, on 2 rails |
| −61.8 | Bottom shaft boss, the case's lowest point |
| −65.2 | Table (print bed). 6 mm under the pad for the wire |

| Part | What |
|---|---|
| Bin | 2 mm walls round the case, 0.3 mm clearance per side, from the table to half way up the case. The pocket follows the case's chamfered and rounded corners, so the case can't turn in it. The case can't drop out sideways either: the lower level holds it down on the horn |
| Rails | Under the pad's long edges (\|y\| 10.4 to the wall), clear of the plug slot. Cut at the wire windows. 45° underneath |
| Ledges | At the horn end, under the case's bottom face (\|y\| 9 to the wall, 6 mm long). They carry the rig's weight, which presses down on the horn at x = 0, outside the pad. 45° underneath |
| Wire | The plug goes into the underside from below. The wire (2–3 mm) bends out of it in the 6 mm under the pad and leaves through a 7.2 mm window at the bottom of either long wall (x 10.4 to 17.6) |
| Arms | 4 flat bars, 10 wide and 5 tall, one from each corner of the bin along the diagonal. Each ends in a hole of Ø3.4, 20 mm out along the diagonal from the bin's corner: the same hole as [servo-horn-adapter](../servo-horn-adapter/) (M3; M2.5 also passes). One screw per arm lets the joint pivot, so tighten it well or clamp your arm next to it |

Screw-hole centres in the rig frame (the axis is at 0, 0):

| Arm | Hole |
|---|---|---|
| +x, ±y | (51.6, ±28.8) |
| −x, ±y | (−26.6, ±28.8) |

Drop the servo in from above, horn up, with the cable plugged in first and led out through one of the windows.

| | |
|---|---|
| Solid volume | 11.6 cm³ (was 21) |
| Size | 88 × 68 × 22.2 mm (was 154 × 154 × 45.6) |
| Weight as sliced | 11.3 g |

## Loads

The servo turns about 0.4 kg at up to 0.094 s/60° (106 rpm, no load at 7.4 V). Spinning at a steady speed needs
almost no torque; starting and stopping do. Sellers list the C046 at 14.4 kg·cm stall (1.4 N·m). The bin's walls take
that through the case's corners. That is a few tens of newtons on 2 mm PLA walls, well within what they can take.

The base itself is the weak point: resting on the table, the whole rig (about 0.5 kg) resists only about 0.15 N·m
before it slides. The stabilising arms must therefore be clamped, screwed or weighted down. The other fix is a gentle
acceleration in `sts3215.py`: a ramp of about 0.3 s or longer to full speed stays under that limit.

## Print: both parts on one plate

Both parts now fit the **Core One** together (88 × 68 plus 143 × 104). `make_plate.py` places them one behind the
other, and the slice uses the settings of `../gcode/lower_level_0.4n_0.2mm_PLA_COREONE_59m.bgcode` (0.2 mm layers):

| Slice | Time | Filament |
|---|---|---|
| Both parts, Core One, 0.2 mm | **1 h 18 min** | 34 g |
| Holder alone, Core One, 0.2 mm | 26 min (was 1 h 7 min) | 11.3 g |
| Lower level alone, Core One, 0.2 mm | 59 min | 23 g |

Slicer estimates have run about 5 % short, so expect about 1 h 22 min.

```
"/Applications/Original Prusa Drivers/PrusaSlicer.app/Contents/MacOS/PrusaSlicer" --export-gcode --load cad/gcode/lower_level_0.4n_0.2mm_PLA_COREONE_59m.bgcode --dont-arrange --center 125,110 --output cad/gcode/<name>.bgcode cad/servo-holder/out/plate.stl
```

- Table face on the bed, no supports. The only overhangs are the 45° undersides of the rails and ledges, and the
  7.2 mm bridge over each wire window.
- PLA is fine. 3 walls, 15 % infill: the 2 mm walls print solid.

## Clash check

`PART="check"` intersects the holder with the spaces that must stay free:

- the servo case (from the measured sizes above) with its pad, cap, boss and output horn, and the column it drops in
  through from above;
- the plug in its slot and the wire out through both windows;
- everything that turns: from 1.5 mm under the lower level up (r = 120 mm), and the output horn's sweep.

OpenSCAD must answer "Current top level object is empty." It does for this version. Tests with the bin raised into
the turning parts (`-D TOP_Z=-25`) or a window too narrow for the wire (`-D 'WIN_X=[13,14]'`) report a clash, so
the check works.

The STL was also checked against the real STEP mesh: lowered onto the holder, the case touches only the rails (at
−59.2) and the ledges (at −57.7), both at once, and nothing else.

## Still to check on the real parts

- **The plug:** the 6 mm under the pad (`CABLE_ROOM`) assumes the plug ends about flush with the pad and the wire
  bends out right under it. If the plug sticks out further, raise `CABLE_ROOM`. Each mm costs about 5 layers. The
  case's own lowest point (the boss) is 3.4 mm above the table.
- **The fit:** if the servo won't go in, raise `FIT` to 0.4. The pocket is sized for the case's widest point, at the
  parting line.
- **The arm screws:** Ø3.4 is the fit-tested horn hole. Through 5 mm of arm plus your own strip, an M3 needs a nut
  or a thread in the strip.
