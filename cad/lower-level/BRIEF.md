# Lower level: design brief

This is a brief for whoever designs the lower level of the option 1 turntable: the level under the
[upper deck v2](../upper-deck/) that carries the power bank and sits on the servo and the lazy-Susan bearing. It
says what the upper deck already fixes, what it was designed to expect, and what is still open.

> **Answered by [lower_level.scad](lower_level.scad), see [README.md](README.md).** Two things changed since this
> brief was written: the team's bank is now 135 × 69 × 16 mm (not 160 × 82 × 28), and the deck is held by
> press-fit pegs and glue instead of clearance pegs and gravity.

![Upper deck assembly](../upper-deck/out/preview_iso.png)

## What the upper deck is

A rib skeleton, 4 mm thick, flat underneath, with everything that senses or computes on top of it:

- **Mics:** 3 mics on light posts at 90°, 210° and 330°, on a 150 mm radius, board tops 36 mm above the deck top.
- **Camera:** on the rotation axis, lens 22 mm up, tilted up 8°.
- **Raspberry Pi 4:** behind the camera, on 6 mm standoffs.
- **Feather RP2350:** on the left, on 7 mm standoffs.
- **Legs:** 4 holes for the lower level's legs.

The deck turns with the servo. It does not hold the power bank, the servo or the bearing. Those are the lower
level's job.

## Directions and coordinates

All numbers here use the upper deck's frame (mm):

| Direction | Axis | What is there |
|---|---|---|
| Front | −y | Where the camera looks. Between the two front mics |
| Back | +y | The A0 mic (90°), the Pi's GPIO edge |
| Left | −x | The Feather, the A1 mic (210°, front left) |
| Right | +x | The Pi's USB/Ethernet end, the A2 mic (330°, front right) |
| Up | +z | z = 0 is the deck's underside, the deck top is z = 4 |

The rotation axis is x = y = 0. Angles are counterclockwise from +x, seen from above. Front and back belong to the
deck and turn with it.

## The interface: must match

These come from [`upper_deck.scad`](../upper-deck/upper_deck.scad) (`LEG_A`, `LEG_PEG_D`, `LEG_PEG_CLEAR`,
`LEG_PAD_D`, `DECK_T`). If you need to change them, change them there, export again and run the clash check (see
the upper deck's README).

- **4 legs at (±46.75, ±46.75).** The deck has a Ø5.3 through hole at each, in a Ø12 pad.
- **A Ø5 peg on top of each leg, at most 3.5 mm tall.** The deck is 4 mm thick, so the peg stays inside it. The
  deck rests on the flat leg tops around the pegs; legs of Ø10 or more give it a full seat on the pads.
- **Nothing is screwed.** The deck is held by gravity and the 4 pegs (0.3 mm clearance). That was enough on
  option 1. If the deck lifts or rattles when the servo stops, a tighter peg (Ø5.1) or a drop of glue is the
  intended fix, not screws.
- **Flat underside.** Nothing on the deck reaches below z = 0, so the lower level may come right up to z = 0
  anywhere. Under the deck's footprint (x −141.5 to 141.5, y −88.8 to 156.8) it must not go above z = 0, except
  for the pegs.
- **Any of the 4 ways round fits** the pegs. Pick the one that suits the bank's USB port (see below), and mark
  the front on both levels.

This is the same pattern as option 1's hub (`LEG_A`, `PEG_D`, `PEG_H`, `PEG_CLEAR` in
[`rig.py`](../option1-turntable/rig.py)). The existing `hub.stl` already carries this deck unchanged; a new
lower level only has to keep the 4 leg positions and the peg.

## What the upper deck expects from the lower level

### The power bank

- **Size:** the team's bank measures 160 × 82 × 28 mm, by hand.
- **Option 1's arrangement:** the bank lies flat between the 4 legs. The legs are 0.75 mm clear of it on each
  side, so their inner faces guide it, and there is a 4 mm gap above it to the deck's underside. That makes the
  legs 32 mm tall above whatever the bank lies on. The bank is longer than the leg square (93.5 mm between leg
  centres), so it sticks out of the square along one axis and needs an end stop and a pin, as option 1 has.
- **The cable to the Pi:** the bank powers the Pi through one USB-C cable. The Pi's USB-C socket is on top of the
  deck at about (−21, 3), at the Pi's front edge, about 11–15 mm above the deck's underside. The deck is open
  almost everywhere, so the cable can come up through any gap. Put the bank's port end where a short cable
  reaches that socket; an angled USB-C plug helps.
- **Swapping and charging:** it should be possible to take the bank out, or at least plug a charger in, without
  lifting the deck off. In option 1 the bank slides out sideways between the legs after pulling a pin.

### Rotation and power: nothing crosses the joint

The servo can spin continuously (the team's `sts3215.py` has a `spin()` mode, up to 300°/s), so **no cable may
run from the turning part to the fixed part**. Everything that turns powers and talks for itself:

- the bank powers the Pi;
- the Pi powers the Feather over USB, and the Feather powers the mics;
- data leaves by Wi-Fi.

The servo, its Waveshare bus adapter and the computer that drives it (the Jetson) stay on the fixed side. Keep
the servo cable in the fixed base.

### Load and balance

| | Value (estimate) |
|---|---|
| Upper deck with boards, mics, camera and wires | about 120 g (deck about 50 g in PLA) |
| Its centre of mass | x ≈ −1, y ≈ +16 mm (toward the back, because of the Pi), about 10–15 mm above the deck's underside |
| Moment of inertia | mostly the 3 mic posts at r ≈ 145 mm |

The bank, at a few hundred grams, outweighs this by far. With the bank centred on the axis, the whole turning
part's centre of mass ends up about 5 mm behind the axis, which a lazy-Susan bearing does not mind. If you can
put the bank a few mm toward the front (−y), it is exactly centred. The posts on 150 mm arms make the deck slow
to start and stop, so the lower level should hold the deck firmly sideways (pegs snug, legs stiff).

### Keep out of the camera's view and away from the mics

- **The camera's view:** the lens is 26 mm above the deck's underside and looks forward. The bottom edge of its
  view points 37° below the horizon, so it passes under the deck front at about y = −41 at z = 0, and at about
  y = −84 at z = −32. Anything of the lower level in front of that line shows at the bottom of the picture.
  That is cosmetic, but keep tall or wide parts behind it. The legs and an 82 mm bank between them are clear.
- **The mics:** they are 40 mm above the deck's underside, on r = 150 mm. Keep the lower level below the deck and
  inside about r = 120 mm, so nothing big sits right under or next to the mics. Hard flat surfaces near them
  reflect sound.

## Below the lower level: servo and bearing (option 1, reusable)

Option 1 ([../option1-turntable/](../option1-turntable/)) already solves the drive:

- **The drive:** a Feetech STS3215 standing in the base turns a hub through its metal horn. A 6" square
  lazy-Susan bearing (152.4 mm, 7.9 mm thick) takes the weight. The hub rests on the horn and the bearing
  together and is screwed to both.
- **The horn joint:** the horn's 4 screws are on a 10 mm square, 3.4 mm holes, horn Ø20. This pattern is fit
  tested ([../servo-horn-adapter/](../servo-horn-adapter/), "works perfectly"). Use it for whatever part
  bolts onto the horn.
- **Option 1's height stack:** hub top at 43.1 mm above the base floor, bank 43.1 to 71.1, upper deck underside
  at 75.1. With this upper deck the mics would be at 115 mm and the lens at 101 mm above the base floor.

The simplest lower level is option 1's hub as it is. A new one could be lighter, hold the bank differently or
make it easier to swap, as long as the interface above stays.

## Printers

- **Core One:** 250 × 220 mm bed.
- **Core One L:** 300 × 300 mm bed. The upper deck (283 × 246 mm) needs this one.

Print flat with no supports where you can. The team uses PLA; PETG for small pegs that must not snap.

## Open questions for the lower-level design

1. **The bank:** exact size, weight, and where its USB ports are (this decides the deck's orientation).
2. **Bank holder:** keep option 1's hub with the end stop and pin, or a new holder?
3. **Deck retention:** are pegs and gravity enough at the servo's start and stop accelerations, or does it need
   a clip?
4. **Charging:** reach the bank's charging port without taking anything apart?
5. **Base and bearing:** option 1's base was left out of the last print set; is it still the plan?

## Files to read

- [../upper-deck/README.md](../upper-deck/README.md): the upper deck in full (layout, clash check, print,
  wiring).
- [../upper-deck/upper_deck.scad](../upper-deck/upper_deck.scad): the interface constants at the top.
- [../option1-turntable/README.md](../option1-turntable/README.md) and
  [rig.py](../option1-turntable/rig.py): the hub, bearing, servo and bank holder this level replaces or reuses.
