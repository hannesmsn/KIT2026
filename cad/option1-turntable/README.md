# Option 1: turntable rig (first version)

> The first full model of the turntable. The build itself uses its successors: [upper deck v2](../upper-deck/),
> [lower level](../lower-level/) and [servo holder](../servo-holder/). The bought-part dimensions here are still the
> reference for them, and `rig.py` is imported by the models in [archive/](../archive/).

Parametric CadQuery model of the build described in [`docs/research-rotating-mic-array.md`](../../docs/research-rotating-mic-array.md).
It has a horizontal platform on a 6" lazy-Susan bearing. The STS3215 servo turns the
platform step by step, and its encoder gives the angle. Three SEN0487 mics sit at 120° on a **70 mm radius**
(121 mm apart). The power bank (160 × 82 × 28 mm) lies flat on the hub between four legs and is locked by a
pull-out pin. An upper deck on the legs sits over it and carries the mic posts, the camera mast, the
Raspberry Pi 4 and the Feather RP2350 (right behind the mast, near the axis).

Interactive viewer: open `viewer/index.html` through any local web server
(`python -m http.server -d cad/option1-turntable/viewer`).

## Files

| Path | What |
|---|---|
| `rig.py` | The model. Every dimension is a named constant at the top. |
| `export_web.py` | Writes `viewer/rig_web.json` for the viewer |
| `export_fittest.py` | Writes `fittest/fittest_web.json`: the printed parts on 220 mm plates and assembled, for `fittest/index.html` |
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

**This is a prototype, built to print fast.** Every part is a skeleton (spokes, ribs, a ring), not a plate,
and the mic posts and camera mast are printed onto the upper deck. Base and lower deck are not in the print
set for now: the point is to check that the bank, Pi 4, Feather, camera and mics all fit on the turntable.
`make_base()`, `make_deck()`, `make_arm()` and the old separate `make_camera_mast()` are still in `rig.py`
(camera-setups imports them), they are just not built or exported.

| Part | File | Size (mm) | Qty | Orientation |
|---|---|---|---|---|
| Upper deck (with 3 mic posts and camera mast) | `upper_deck.stl` | 154 × 155 × 97 | 1 | Flat, posts and mast up |
| Hub | `hub.stl` | 182 × 148 × 41 | 1 | Flat, legs up |
| Bank pin | `bank_pin.stl` | 23 × 12 × 5 | 1 | On its side, T profile on the bed |

None of the parts needs supports. Two plates: the upper deck alone, hub and pin together. 2 walls and
10–15 % infill are enough.

| | Before | Now |
|---|---|---|
| Printed parts | 7 (hub, deck, mast, pin, 3 arms) | 3 (hub, deck, pin) |
| Hub | 143 cm³ (perforated plate, rails, 3 square legs) | 43 cm³ (X of spokes, bar, 4 round legs) |
| Upper deck + mast + arms | 121 + 23 + 51 cm³ | 65 cm³, all one part |
| Total solid volume | 339 cm³ | 109 cm³ (−68 %) |
| Screws and nuts in the fit test | 13 × M3 + nut | none |

What changed:
- Hub: an X of 12 mm spokes from the servo horn to the bearing's 4 corner screws, plus a bar along x
  for the end stop and the pin. The bank lies across the spokes. The four legs stand on the spokes and
  their inner sides guide the bank (0.75 mm per side), so there are no rails.
- Upper deck: an 8 mm ring at r 68 mm through the legs and mic posts, an X of ribs to the legs, one rib to
  the 90° mic, and ribs between the board standoffs. It drops onto a Ø5 peg on each leg: no screws.
- Mic posts (hollow, 21.6 × 16.4 mm) on the ring at r 70 mm, mic 34 mm above the deck as before.
  The leads leave through a window facing the axis.
- Camera mast printed onto the deck, with a window to save plastic. The Pi 4 sits in front of it (the camera
  looks over it), so the ribbon runs straight down the front; no ribbon slot.
- Feather: right behind the mast, 34 mm from the axis (was 74 mm, at the deck edge).
- Bank pin: stands in the hub bar only (the deck no longer reaches it), head across the bar.

Change the layout with `MIC_RADIUS`, `DECK_RING_*`, `HUB_SPOKE_W`, `PI4_POSE` and `FEATHER_POSE` in `rig.py`.

## Height stack (z = top of base floor)

| z (mm) | Feature |
|---|---|
| 0 → 2.5 | Servo bosses (the idler horn clears the floor) |
| 2.5 → 34.5 | Servo case |
| 26.2 → 30.2 | Deck |
| 30.2 → 38.1 | Lazy-Susan bearing |
| 38.1 | Horn top = bearing top = hub underside |
| 43.1 | Hub top, power bank 43.1 → 71.1 |
| 75.1 → 79.1 | Upper deck |
| 112.9 | Mic plane |
| 159.1 | Camera lens axis |

## Hardware

The fit test needs no screws or nuts for the printed parts: the upper deck sits on four printed pegs
(`PEG_CLEAR = 0.3`; if it is loose, glue or tape it) and the bank pin is a push fit.

| Joint | Fasteners |
|---|---|
| Upper deck to hub legs | 4 printed pegs |
| Hub to bearing top plate | 4 × M3×10 countersunk + thin nut (only with the base; the nut sits in the gap between the plates) |
| Hub to horn | 4 × M3×6 (only with the base) |
| Boards | Pi 4 4 × M2.5×12 self-tapping (10 mm standoffs); Feather 4 × M2×5; camera 4 × M2×5 |
| Other | 15-pin Pi camera ribbon (≥ 10 cm) |

The base, lower deck and servo mounting (`make_base()`, `make_deck()`) are unchanged and still use M3 nuts
in side slots; see the git history for that hardware list when the base comes back.

## Assembly order (fit test)

1. Lay the hub flat on the table, legs up.
2. Slide the power bank in from the −x side, between the legs, against the end stop. Push the pin into the
   square hole in the hub bar behind it. To take the bank out, pull the pin and slide it out the same way.
3. Screw the camera onto the mast, the Pi 4 and the Feather onto their standoffs. Press the mics into the
   post pockets (pins down, a dab of glue if loose) and run the leads out of the post windows to the Feather.
4. Set the upper deck on the four leg pegs (any of the four ways round fits; the bank's port end decides
   which is best for the power cable).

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
- Power bank 160 × 82 × 28 mm (`BANK_*`), measured by hand. The legs leave 0.75 mm per side
  (`RAIL_GAP`) and the deck sits 4 mm above it (`BANK_CLEAR`). The pin sits 1 mm past its −x end.
- Camera lens 9.5 mm below the board's top edge (Pi Camera v2 layout).
