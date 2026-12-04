# Option 1: turntable rig (candidate, not chosen)

> This is one candidate design for the mic rig. The team has not decided to use it, so treat it as
> an option to compare against others, not the final build.

Parametric CadQuery model of the build described in `Software pipeline research.md`.
It has a horizontal platform on a 6" lazy-Susan bearing. The STS3215 servo turns the
platform step by step, and its encoder gives the angle. Three SEN0487 mics sit at 120°
on a 150 mm radius. The power bank (160 × 82 × 28 mm) lies flat on the hub between two rails and is locked by a pull-out pin. An upper deck on three
hub legs sits over it and carries the arms, the Raspberry Pi 4, the Feather RP2350 and the camera mast.

Interactive viewer: open `viewer/index.html` through any local web server
(`python -m http.server -d cad/option1-turntable/viewer`), or use the published artifact.

## Files

| Path | What |
|---|---|
| `rig.py` | The model. Every dimension is a named constant at the top. |
| `export_web.py` | Writes `viewer/rig_web.json` for the viewer |
| `render_preview.py` | Writes `out/preview_*.png` (matplotlib, no CAD GUI needed) |
| `out/stl/` | Printable parts |
| `out/rig_assembly.step` | Full coloured assembly (FreeCAD, Fusion, Onshape) |
| `out/rig_assembly.glb` | Same assembly as glTF |

```
python -m venv .venv
.venv/Scripts/python -m pip install cadquery matplotlib
.venv/Scripts/python cad/option1-turntable/rig.py            # STL + STEP + GLB
.venv/Scripts/python cad/option1-turntable/export_web.py     # viewer data
.venv/Scripts/python cad/option1-turntable/render_preview.py # PNG previews
```

## Printed parts

**First print = fit test without the base.** Base and deck are not in the print set for now: the point is
to check that the bank, Pi 4, Feather, camera, mics and arms all fit on the turntable. `make_base()` and
`make_deck()` are still in `rig.py` (camera-setups uses them), they are just not built or exported. To put
them back, add them to `build()` again.

| Part | File | Size (mm) | Qty | Orientation |
|---|---|---|---|---|
| Hub | `hub.stl` | 176 × 152 × 38 | 1 | Flat, legs and rails up |
| Upper deck | `upper_deck.stl` | Ø200 × 15 | 1 | Flat, standoffs up (needs a 200 mm bed) |
| Camera mast | `camera_mast.stl` | 30 × 50 × 93 | 1 | On its side, profile on the bed (the ribbon slot is an 18 mm bridge) |
| Bank pin | `bank_pin.stl` | 12 × 5 × 44 | 1 | On its side, T profile on the bed |
| Mic arm | `mic_arm_r150.stl` (or `_r100`, `_r125`) | 99 × 26 × 34 | 3 | Flat, column up |

None of the parts needs supports. No heat-set inserts: every threaded joint uses a plain M3 hex nut in a
printed pocket or slot (see Hardware). Print only the arm set for the radius you want (r150 is shown).

### Holes: less filament, more ways for cables

The hub and the upper deck are full of round holes (up to Ø18 mm, so a USB-C, micro-USB or micro-HDMI plug
passes). Each hole keeps at least 4 mm of plastic to its neighbours, the rim, and every screw, leg, rail,
standoff and the arm and mast feet, so those all sit on solid plate. Change the pattern with `HOLE_*` in
`rig.py`.

| Part | Before | Now |
|---|---|---|
| Hub (also shrunk from Ø200 to a 176 × 152 rectangle: still covers the bearing's corner screws) | 207 cm³ | 143 cm³ |
| Upper deck | 154 cm³ | 121 cm³ |
| Camera mast | 25 cm³ | 23 cm³ |
| Base + deck (left out for now) | 295 cm³ | 0 |

Total for one set (hub, upper deck, mast, pin, 3 × r150 arm) is about 340 cm³ of solid volume, down from
about 730 cm³ with the base. The slicer saves more: for this fit test, 2–3 walls and 10–15 % infill are enough.

Cable ways:
- Hub: holes on both sides of the bank, outside the rails, for cables from below (servo, power).
- Upper deck: holes all over, a 16 × 7 mm slot either side of each arm root for the mic leads, and the
  two power-cable slots over the bank ends.
- Camera mast: an 18 × 18 mm slot just under the camera board, so the ribbon goes straight through to the
  back of the mast, toward the Pi.

## Height stack (z = top of base floor)

| z (mm) | Feature |
|---|---|
| 0 → 2.5 | Servo bosses (the idler horn clears the floor) |
| 2.5 → 34.5 | Servo case |
| 26.2 → 30.2 | Deck |
| 30.2 → 38.1 | Lazy-Susan bearing |
| 38.1 | Horn top = bearing top = hub underside |
| 44.1 | Hub top, power bank 44.1 → 72.1 |
| 76.1 → 81.1 | Upper deck |
| 114.9 | Mic plane |
| 161.1 | Camera lens axis |

## Hardware

No heat-set inserts, no soldering iron. The printed parts hold standard M3 hex nuts (DIN 934 / ISO 4032,
5.5 mm across flats) in two ways, both printable without supports:

- **Side slot** (base corners, hub legs): a 5.7 × 2.8 mm slot runs in from an outer face. Push the nut in
  with a small screwdriver until it lines up with the hole, then screw in from above. The screw pulls the
  nut up against 4 mm of plastic.
- **Hex pocket** (underside of the upper deck): a 5.7 mm hex, 2.6 mm deep. Press the nut in (pliers or a
  screw pulled through from above). If one is loose, a dab of glue or tape holds it during assembly.

17 extra M3 nuts in all: base corners 4, hub legs 3, upper-deck arm mounts 6, camera mast 4
(13 for the fit test without the base).
Fit test: print one mic arm first and try a nut and screw in it; if the nuts are too tight or loose,
change `NUT_AF` in `rig.py` (0.2 mm per step) and re-export.

| Joint | Fasteners |
|---|---|
| Deck to base | 4 × M3×12 pan head + washer (oversize holes, for centring), nuts in the slots in the base's ±x walls |
| Bearing lower plate to deck | 4 × M3×8 button head + nut |
| Hub to bearing top plate | 4 × M3×10 countersunk + thin nut (sits in the 5.5 mm gap between the plates) |
| Hub to horn | 4 × M3×6 |
| Upper deck to hub legs | 3 × M3×10, heads in the deck's counterbores, nuts in the slots on each leg's outer face |
| Arms | 6 × M3×10, nuts in the upper deck's underside pockets |
| Camera mast | 4 × M3×10, nuts in the upper deck's underside pockets |
| Servo to base | 4 × M2×8 from below |
| Boards | Pi 4 4 × M2.5×12 self-tapping (10 mm standoffs); Feather 4 × M2×5; camera 4 × M2×5 |
| Other | 4 rubber feet Ø12, 15-pin Pi camera ribbon (≥ 15 cm) |

## Assembly order

For the fit test without the base, do steps 1, 8, 9 and 10 (the hub lies flat on the table; the servo
and bearing are not needed yet).

1. Press 10 M3 nuts into the hex pockets under the upper deck. Screw the arms and the camera mast
   onto the upper deck now: the pockets are covered once the deck sits on the legs.
2. Centre the servo (position 2048), fit the horn, and screw the servo into the cradle from below.
3. Bolt the bearing's lower plate to the deck. Turn the top plate 45° to reach the corners.
4. Push 4 nuts into the corner slots in the base's ±x walls. Set the deck on the base with its screws
   finger-tight.
5. Screw the hub to the horn.
6. Command the servo to 45°, so the top plate's corners hang outside the base walls.
   Then fix the hub to the top plate.
7. Run the servo through a few full turns, then tighten the deck screws.
   They stay reachable outside the hub.
8. Push a nut into the slot on each hub leg's outer face. Screw the upper deck (with arms and mast)
   onto the three legs.
9. Slide the power bank in from the −x side, between the rails, against the end stop. Push the pin
   down through the deck's square hole into the hub. To take the bank out, pull the pin and slide it
   out the same way. Run the power cable up through the slot over the bank's port end.
10. Fit the mics (glued, pins down), the camera, Pi 4 and Feather.

## Dimension sources and assumptions

Sourced:
- **STS3215**: [Waveshare ST3215 dimension drawing](https://docs.waveshare.com/ST3215_Servo). Body 45.22 × 24.72 × 32 mm,
  shaft 10.11 mm from the end, Φ19.2 horn with holes on a 14 mm circle, 37.25 mm across both horns,
  bottom 4 × M2 at 20.5 × 24.45 mm.
- **6" bearing**: [Rockler](https://rockler.com/low-profile-lazy-susans), [RF Parts](https://www.rfparts.com/lazy-susan.html).
  152.4 mm square, 7.9 mm thick, 117.5 mm opening, 139.7 mm ball circle.
- **SEN0487**: [DFRobot wiki](https://wiki.dfrobot.com/SEN0487/). 18 × 12.5 mm, no mounting holes.
- **Joy-IT RB-CAMERA-JT-V2-120**: [datasheet](https://static.rapidonline.com/pdf/00-0750_v1.pdf). 25 × 24 × 6 mm.
- **Feather RP2350**: [Adafruit](https://learn.adafruit.com/adafruit-feather-rp2350). 50.8 × 22.8 mm, Feather hole pattern.
- **Jetson Orin Nano Super dev kit**: [SparkFun](https://www.sparkfun.com/nvidia-jetson-orin-nano-developer-kit.html). 100 × 79 × 21 mm.

Assumed. Measure your part and change the constant in `rig.py`:
- `BEARING_HOLE = 66`: bearing hole offset. No pattern is published.
- Horn holes taken as M3 (the hub has 3.4 mm clearance holes).
- `HORN_TOP_ABOVE_CASE = 3.6`: the 37.25 mm horn-to-horn figure is split 3.6 mm on top and 1.65 mm below.
  If the hub rocks or lifts off the bearing, adjust `SERVO_BOSS_H`.
- Mic port position. The pocket centres the board on the radius. Check where the port sits and
  which way it faces; the research asks for mic positions within ±2 mm.
- Power bank 160 × 82 × 28 mm (`BANK_*`), measured by hand. The rails leave 0.75 mm per side
  (`RAIL_GAP`) and the deck sits 4 mm above it (`BANK_CLEAR`). The pin sits 1 mm past its −x end.
- Camera lens 9.5 mm below the board's top edge (Pi Camera v2 layout).
