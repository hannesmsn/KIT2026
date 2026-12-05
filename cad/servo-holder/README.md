# Servo holder (fixed base, option 1 turntable)

The fixed part under the [lower level](../lower-level/). It holds the Feetech STS3215-C046 (7.4 V, 1:147) upright,
with its output horn up on the rotation axis, so the lower level sits on the horn and turns with it. It is a bin with
open walls round the servo case, on 4 flat feet that spread out on the table, and leaves room under the servo for the
cable. It uses the same rib style as the lower level.

![Holder](out/preview_holder.png)

| File | What |
|---|---|
| `servo_holder.scad` | The part. Every dimension is a named constant at the top |
| `out/stl/servo_holder.stl` | Printable part |
| `make_plate.py` | Puts this part and `lower_level.stl` side by side in `out/plate.stl`, for one slice |
| `out/preview_*.png` | The part, the servo in it, and the whole rig |
| `../gcode/lower_level_servo_holder_0.4n_0.2mm_PLA_COREONEL_2h22m.bgcode` | Both parts on one Core One L plate |

```
openscad -o out/stl/servo_holder.stl cad/servo-holder/servo_holder.scad
openscad -o check.stl -D 'PART="check"' cad/servo-holder/servo_holder.scad    # clash check, see below
python cad/servo-holder/make_plate.py
```

## The servo: STS3215-C046

The C046 is the 7.4 V, 1:147 version of the STS3215. It uses the same case as the rest of the family. The sizes come
from Waveshare's ST3215 drawing ([dimension image](https://docs.waveshare.com/ST3215_Servo),
[DXF/PDF](https://docs.waveshare.com/ST3215_Servo/Resources-And-Documents/), sheet "SCS215", 2022-06-08). Shops list
the C046 at the same 45.2 × 24.7 × 35 mm
([Seeed](https://files.seeedstudio.com/Bazaar/product_pdf/101090142.pdf),
[OpenELAB](https://openelab.io/de/products/feetech-sts3215-c046-servo)).

| | mm | Source |
|---|---|---|
| Case | 45.22 × 24.72, 32 between top and bottom faces | drawing |
| With the raised pads on top and bottom | 35 | drawing |
| Horns | Ø19.2, 4 holes on a 10 mm square (14 mm circle). 37.25 over both horns, 29 between them | drawing |
| Shaft | 10.11 from the horn end of the case, centred across | drawing |
| Mounting holes | 4 × M2 on top (18.41 and 39.11 from the horn end) and on the bottom (18.41 and 42.86), 20.5 apart across. Not used here | drawing |
| Connectors | 2 stacked 3-pin sockets on the underside, beside the axis, about 19.5 to 27.5 from the horn end. The plug goes in from below | read off the drawing |
| Raised pads | top about 19.5 to 43.6, bottom about 27.5 to 41 from the horn end, 1.5 high | read off the drawing |

Only the top (output) horn is fitted, so the bottom face has no horn.

## Layout

Same frame as the upper deck and the lower level: z = 0 is the upper deck's underside, the rotation axis is the z axis.
The servo's shaft is on the axis, and its case runs along +x from there (x −10.1 to 35.1).

![Servo in the holder](out/preview_servo.png)

| z (mm) | What |
|---|---|
| −24 | Output horn's top face = the lower level's underside |
| −26.6 | Case top |
| −30 | Bin top: 1.9 mm under the horn, which turns. Nothing of the holder reaches above −25.5 |
| −58.6 | Case bottom, on 4 corner ledges |
| −75.6 | Table (print bed). 17 mm under the case for the plug and the cable's bend |

| Part | What |
|---|---|
| Bin | 2 mm walls round the case, 0.3 mm clearance per side. Each wall has a pointed arch from the table up, so what is left are 4 corner posts and a band at the top; the 45° arch roofs print without supports |
| Ledges | 4 small ledges in the bin's corners carry the case's bottom face. They keep clear of the middle (where a bottom horn would mount), of the connectors and of the bottom pad |
| Cable | Plugs in from below, drops into the 17 mm under the case and leaves through any arch at table level. The +x end is the natural way out |
| Ties | An X of 5 × 4 mm ribs between the bin's corners, on the table. The cable lies over them |
| Feet | 4 flat bars, 10 mm wide and 4 mm tall (the same height as the ties), from the bin's corners to (±72, ±72) round the axis. 154 × 154 mm. They lie on the table along their whole length, so they need no height for stiffness, and a constant height prints much faster than a sloped top (every layer of a slope needs its own top infill) |

The bin holds the case at its 4 corners, which stops the case turning when the servo drives the lower level. Gravity
and the rig's weight on the horn hold it down; nothing is screwed. Drop the servo in from above, horn up, cable
plugged in first.

| | |
|---|---|
| Solid volume | 21 cm³ (30 with the first, tapered feet) |
| Size | 154 × 154 × 45.6 mm |
| Weight as sliced | 20 g |

## Print: both parts on one plate

Both parts do not fit the Core One together (154 × 154 plus 143 × 104), so the plate is for the **Core One L**.
`make_plate.py` lays them side by side and the slice uses the Core One L settings of `../trash/gcode/upper_deck_R15.bgcode`
with 0.2 mm layers:

| Slice | Time | Filament |
|---|---|---|
| Both parts, Core One L, 0.2 mm | **2 h 22 min** | 44 g |
| Both parts, Core One L, 0.15 mm (the upper deck's setting) | 2 h 54 min | 42 g |
| Holder alone, Core One L, 0.2 mm | 1 h 7 min (1 h 22 min with the tapered feet) | 20 g |
| Lower level alone, Core One, 0.2 mm | 59 min | 23 g |

The upper deck's 1 h 26 min estimate took about 1.5 h, so expect the plate to take about 2.5 h. Most of the holder's time is now the bin: about 45 mm of thin walls,
which print slowly per layer. `PLUG_ROOM` is the one knob for it: each mm less is about 5 layers fewer.

- Table face on the bed, no supports. The only overhangs are the 45° arch roofs and the ledges' 45° undersides.
- PLA is fine. 3 walls, 15 % infill: the 2 mm walls print solid.
- PrusaSlicer's command line crashes when it arranges the two parts itself, which is why `make_plate.py` places them.
  In the PrusaSlicer window you can also just load both STLs and press Arrange.

## Clash check

`PART="check"` intersects the holder with the spaces that must stay free:

- the servo case with its pads and output horn, and the column it drops in through from above;
- the plug under the connectors and the cable down to the table and out through the +x arch;
- everything that turns: from 1.5 mm under the lower level up (r = 120 mm), and the output horn's sweep.

OpenSCAD must answer "Current top level object is empty." It does for this version. A test with the bin top raised
into the turning parts (`-D TOP_Z=-25`) reports a clash, so the check works.

## Estimates to check on the real servo

- **Connectors and bottom pad:** their positions are read off the drawing (±1 mm), not dimensioned. The far-end ledges
  stop 1.2 mm short of the bottom pad. If the servo rocks on its pad instead of sitting on all 4 ledges, make
  `LEDGE_X_FAR` smaller.
- **Plug:** 17 mm under the case (`PLUG_ROOM`) is for a plug about 10 mm long and the cable's bend. With a longer
  plug, make it bigger. The holder gets taller by the same amount.
- **Case corners:** taken as r = 2 mm (`CASE_R`). If the servo will not go in, raise `FIT` to 0.4.
- **Bottom of the case:** a hub of up to Ø12 is assumed round the axis (where a bottom horn would mount). The ledges
  are in the corners, well clear of it.
- **Tipping:** the feet reach 72 mm out on both axes (77 to the bars' rounded ends). The rig's centre of mass is about 85 mm above the table, so it
  tips only past about 40°. If it is still too wobbly, raise `FOOT_A` (the plate has room up to about 78 on the
  Core One L). Longer flat feet cost almost no time.
