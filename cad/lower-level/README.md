# Lower level (power bank level, option 1 turntable)

The level under the [upper deck v2](../upper-deck/). It is screwed to the servo horn only, holds the power bank flat, and carries the upper deck on 4 legs. It is a flat skeleton of ribs, with as little plastic as
the bank allows. It answers the design brief in [BRIEF.md](BRIEF.md).

![Assembly](out/preview_iso.png)

| File | What |
|---|---|
| `lower_level.scad` | The part. Every dimension is a named constant at the top |
| `out/stl/lower_level.stl` | Printable part |
| `out/preview_*.png` | Assembly (iso and top, with the upper deck, bank and bearing) and the bare part |
| `BRIEF.md` | The design brief: what the upper deck fixes and expects |
| `../gcode/lower_level_0.4n_0.2mm_PLA_COREONE_59m.bgcode` | Sliced for the Core One with the upper deck's settings |

```
openscad -o out/stl/lower_level.stl cad/lower-level/lower_level.scad
openscad -o check.stl -D 'PART="check"' cad/lower-level/lower_level.scad    # clash check, see below
openscad -o out/preview_iso.png -D 'PART="assembly"' --camera=330,-380,260,0,0,-5 --imgsize=1400,1000 --colorscheme=Tomorrow cad/lower-level/lower_level.scad
```

The assembly imports `../upper-deck/out/stl/upper_deck.stl`, so export the deck first if it changed.

## Layout

Same frame as the upper deck: rotation axis at x = y = 0, z = 0 is the deck's underside (the leg tops), front is
−y (where the camera looks). The whole part is below z = 0 apart from the pegs.

![Top view](out/preview_top.png)

| Part | Where | What |
|---|---|---|
| Floor | z −24 to −19 | An X of 8 mm spokes from a Ø32 disc on the horn out to the 4 legs, plus 2 rails (6 mm) under the bank's long edges and a bar under its port end. The bank lies on the rails, the spokes and the disc |
| Power bank | 135 × 69 × 16 mm, centred on the axis, long side along x, z −19 to −3 | 3 mm under the deck. **Output port toward −x** (the Feather side). The Pi's USB-C socket is at about (−21, 3), so the cable runs about 50 mm across and 25 mm up |
| Corner stops | The bank's 2 corners at −x | L-shaped, 10 mm tall. They stop the bank and guide it sideways, and leave the middle 49 mm of that end open for the plug and the charger |
| Snap arms | Both long sides, at +x | 2 mm walls that flex outward. A 1.5 mm tooth (45° on both faces) snaps behind the bank's +x end |
| Legs | (±46.75, ±46.75), on the spokes | Ø10, 24 mm tall, each with a Ø5.4 × 3.5 mm press-fit peg for the deck |

| | Option 1 hub | Lower level |
|---|---|---|
| Solid volume | 43 cm³ | 32 cm³ (23 g PLA as sliced) |
| Size | 182 × 148 × 41 mm | 143 × 104 × 27.5 mm (pegs included) |
| Bank | 160 × 82 × 28, end stop and a separate pin | 135 × 69 × 16, corner stops and snap arms, no loose parts |
| Deck joint | Ø5 pegs, 0.3 mm clearance | Ø5.4 pegs, press fit and glue |

## Interface to the upper deck: press fit and glue

- The deck has a Ø5.3 hole at each leg (`LEG_PEG_D + LEG_PEG_CLEAR` in `upper_deck.scad`). The pegs are 0.1 mm over
  that (`PEG_D = 5.4`), the same rule as the fit-tested camera and board pegs. They are 3.5 mm tall, so they stay
  inside the 4 mm deck, and have a 0.4 mm lead-in.
- Put a drop of glue (CA or epoxy) in each deck hole and press the deck down until it sits on all 4 legs. The legs are
  Ø10 under the deck's Ø12 pads: a full seat.
- **Only one way round fits the bank:** the corner stops (port end) go under the Feather (−x). The part is
  symmetric front to back, so the camera still looks along −y.
- Too tight: `PEG_D = 5.35`; too loose: 5.5. Both pegs and holes print standing up, so they come out round.
- Once glued, the deck stays on. That is fine: the bank goes in and out at +x, and the charger plugs in at −x,
  without touching the deck.

## Power bank

- **In:** slide it in from +x, port end first, flat side down, until the teeth click behind it. The arms flex out
  by 1.5 mm.
- **Out:** unplug the cable, then pull it out toward +x. It takes a firm tug (estimate about 20 N with PLA). To make
  it easier, push the two arm tips apart a little with your thumbs. They stick out 5.5 mm past the bank's end.
- **Charging:** the port end is open between the corner stops, so a charger plugs in where the Pi's cable goes.
- **Balance:** `BANK_Y = 0`. The Pi pulls the upper deck's centre of mass about 16 mm to the back, so the turning
  part ends up about 4 to 5 mm behind the axis, which a lazy-Susan bearing does not mind. The side arms have to clear
  the legs, so the bank can move at most 0.5 mm to the front here (an `assert` checks this).

## Below: the servo horn

The floor's underside (z = −24) sits on the servo horn, and that is the only fixing. The centre is the fit-tested
horn pattern from [../servo-horn-adapter/](../servo-horn-adapter/): 4 × Ø3.4 holes on a 10 mm square and a Ø7 centre
hole for the horn screw. The holes are counterbored Ø6.5 × 2.5 from the top, so the screw heads sit under the bank.
Use 4 × M3×6 (2.5 mm of plastic, 3.5 mm into the horn). The disc round them is Ø32 instead of the adapter's Ø20, to
carry the spokes.

Nothing is screwed to the lazy-Susan bearing. Where the bearing sits under the legs, the level only rests on it.
The fixed base under it is the [servo holder](../servo-holder/): a short bin round the servo with 4 arms for
stabilisers. Both parts print together on one Core One plate (`../gcode/lower_level_servo_holder_0.4n_0.2mm_PLA_COREONE_1h17m.bgcode`).

Height stack on option 1's base: horn top 38.1 above the base floor, so the deck's underside is at 62.1, the lens at
about 88 and the mics at about 102 mm (option 1: 75.1, 101, 115).

## Print

Underside on the bed, legs up, no supports, 143 × 104 mm: fits the Core One. **About 1 h:** the slicer says 59 min
and 23 g with the upper deck's Core One settings (0.2 mm, 15 % infill), and that deck's 1 h 26 min slice took about
1.5 h. With the Core One L 0.15 mm settings: 1 h 42 min.

- PLA works. PETG is better for the snap arms and the pegs: they flex or get pressed, and PETG does not snap.
- 0.2 mm layers, 3 walls, 15 % infill. Most ribs then print solid.
- The arms stand free beside the rails, with a 0.6 mm gap. If the first layer fuses them to the rails, cut them free
  with a knife: they must flex.
- The only overhang is the underside of each tooth (1.5 mm).

## Clash check

`PART="check"` intersects the part with the spaces that must stay free:

- the bank, seated and on its whole way out along +x (teeth left out: they flex), and the USB-C plug at the port end
  (14 × 9 mm, 35 mm long);
- everything above the deck's underside except the pegs;
- the room each arm needs to flex outward.

OpenSCAD must answer "Current top level object is empty." It does for this version. A test with the corner stops
made too long (`-D STOP_LEN=31`, into the plug) does report a clash, so the check works.

## Estimates to check on the real parts

- **Bank:** 135 × 69 × 16 mm, 271 g, from the data sheet. Its vertical edges are taken as rounded with r = 4 mm
  (previews only). If it is bigger, change `BANK_L`, `BANK_W`, `BANK_T`; `BANK_FIT` is 0.5 mm per side.
- **Port:** centred on the 69 mm end. With a straight plug, the cable sticks out about 35 mm toward −x and then has to
  come up through the deck; an angled plug is neater.
- **Snap arms:** about 30 mm free length (from where they leave the spoke), 2 mm thick, 15 mm tall. With 1.5 mm
  deflection that is about 0.5 % strain, fine for PLA and PETG. Too stiff: `ARM_T = 1.6` or `TOOTH = 1.2`. Too loose:
  `TOOTH = 2`.
- **Camera view:** the bottom edge of the camera's view crosses z = −19 at about y = −66. The level ends at y = −52,
  so it stays out of the picture; the bearing under it may show at the bottom corners. That is only cosmetic.
