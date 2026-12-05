# Upper deck v2 (option 1 turntable)

The level that turns with the servo and carries the 3 mics, the camera, the Raspberry Pi 4 and the Feather RP2350.
It replaces `upper_deck.stl` from [../option1-turntable/](../option1-turntable/). The goal is as little plastic as
the parts allow: a flat skeleton of ribs, light posts for the mics and a small stand for the camera. The mic and
camera mounts are the fit-tested ones from [../deck-mount-tests/](../deck-mount-tests/). Both folders use
[mounts.scad](mounts.scad), so they cannot drift apart.

![Assembly](out/preview_iso.png)

| File | What |
|---|---|
| `upper_deck.scad` | The deck. Every dimension is a named constant at the top |
| `mounts.scad` | Fit-tested mic holder and camera pegs, shared with the test pieces |
| `out/stl/upper_deck.stl` | Printable part |
| `out/preview_*.png` | Assembly (iso and top) and bare deck |

```
openscad -o out/stl/upper_deck.stl cad/upper-deck/upper_deck.scad
openscad -o check.stl -D 'PART="check"' cad/upper-deck/upper_deck.scad    # clash check, see below
```

## Layout

Rotation axis at x = y = 0. The camera looks along −y ("front"). Heights are above the deck top.

| Part | Where | Mount |
|---|---|---|
| 3 × SEN0487 mic | 90°, 210°, 330°. The MEMS sits on r = 70 mm (121 mm apart), board top 36 mm up. Pin side faces the axis | Fit-tested holder (pocket, 2 screws) on a U post open toward the axis. Leads drop down inside the U |
| Camera | On the axis, lens 22 mm up, looking between the 210° and 330° mics (as the research notes ask), tilted up 8° (see below). The mic posts are 55° off its axis, just outside the roughly ±50° view | Fit-tested press-fit pegs on a frame leaning back 8° between two side towers |
| Raspberry Pi 4 | Behind the camera, centre (10, 31). USB/Ethernet toward +x (free space for plugs), GPIO at the back, USB-C, HDMI and camera connector at the front | 4 standoffs, 6 mm |
| Feather RP2350 | Left, centre (−49, 12), long side along y, USB-C toward the back | 4 standoffs, 7 mm, on ribs under its two short ends only |
| Leg pads | (±46.75, ±46.75) | Ø5.3 holes for the lower level's pegs |

The deck plane is an X of ribs to the 4 legs, plus 3 mic arms from the centre. Each mic post is tied back into a
triangle: the front posts to the front legs, the back post to the Pi's rear standoffs. That keeps the mics within
the ±2 mm the research asks for. Short ribs carry the Pi, Feather and camera towers.

| | Old upper deck (rig.py) | v2 |
|---|---|---|
| Solid volume | 65 cm³ | 33 cm³ (deck plane 19, mic posts 11, camera stand 2, standoffs 1) |
| Size | 154 × 155 × 97 mm | 144 × 130 × 40 mm |
| Camera | Mast, lens 80 mm up, screws | Stand on the axis, lens 22 mm up, tilted up 8°, press fit |
| Mic mount | Pocket, no screws, pins on the wrong side | Fit-tested holder, 2 screws, pin side open |

## Camera tilt

The camera looks 8° above the horizon (`CAM_TILT`). It is a pure pitch, with no roll, so the horizon stays level
in the picture. The lens sees about ±45° vertically. Level, the lower half of the picture would show the table. Tilted, the
view runs from about 37° below to 53° above the horizon. People 3 to 5 m away then sit nearer the middle of the
picture, where the 120° lens distorts least.

- **Other setups:** for a rig on a table, use 5 to 10°. On the floor or a low stand, use 15 to 20°. Change `CAM_TILT`
  and export again.
- **More than 8°** leans the frame top further back, toward the Pi. Move the camera forward with `CAM_Y`: −3 for
  12°, −4 for 20°. The clash check reports it if you forget.
- **Off the axis:** the board's back face is 2 mm in front of the rotation axis (`CAM_Y = −2`), so the lens is
  5 to 7 mm in front. At 3 m that shifts the angle by about 0.1°, which is negligible.
- **Software:** the centre column of the picture still points exactly at the turntable angle. A pixel's elevation
  is its angle in the picture + 8°. For the azimuth of pixels away from the centre column, turn each pixel's ray
  up 8° about the camera's x axis first, then take the azimuth. Most of the error comes from the lens distortion,
  not from the tilt.

## Interface to the lower level

The lower level (power bank level) is not designed yet. The upper deck fixes only this:

- **4 legs** at (±46.75, ±46.75) mm, each with a **Ø5 peg up to 3.5 mm tall** into the deck's Ø5.3 holes.
  The deck rests on the leg tops (Ø12 pads).
- **Flat underside:** nothing hangs below the deck (z = 0). The deck is 4 mm thick.
- **Cables:** the deck is open almost everywhere, so the bank's USB cable can come up anywhere. The Pi's USB-C
  socket is at the front edge, at about (−21, 3).

This is the same pattern as option 1's hub (`LEG_A`, `PEG_D`, `PEG_CLEAR` in `rig.py`). The legs sit 0.75 mm
outside an 82 mm wide bank, so the existing `hub.stl` already carries this deck. A new lower level only has to
keep the 4 leg positions.

## Print

Underside on the bed, no supports, about 144 × 130 × 40 mm. It fits the Core One easily.

- PLA is fine; PETG is better for the camera pegs.
- 0.2 mm layers, 3 walls. Most ribs then print solid; 15 % infill for the rest.
- The camera pegs print lying sideways here, not standing up as in the flat test piece, so they come out slightly
  oval. If the camera is too tight or loose, change `PEG_D` in `mounts.scad` (2.05 / 2.15).
- Overhangs: the mic screw blocks sit on 45° wedges, and the camera stand's bars bridge 26 mm between the towers.
  The camera frame leans back only 8°, so its back face prints without support.

## Hardware

| What | Screws |
|---|---|
| 3 mics | 2 each, the same self-tapping screws as in the mic fit test (2.2 mm holes) |
| Raspberry Pi 4 | 4 × M2.5 × 10–12 self-tapping (2.2 mm holes, 10 mm of plastic under the board) |
| Feather RP2350 | 4 × M2 × 6–8 self-tapping (1.7 mm holes) |
| Camera | None: press it onto the 4 pegs. Hold the frame from behind while pressing |
| Ribbon | 15-pin Pi camera ribbon, 10 cm or longer |

## Assembly and wiring

1. Mics: board in the pocket, pins toward the axis, 2 screws. Run the leads down inside the post, then along the
   arm to the Feather (A0–A2).
2. Camera: plug the ribbon into the camera first. Press the board onto the pegs, lens forward. The ribbon runs down
   the front, back under the stand between the towers, then up into the Pi's camera connector. That connector
   sits about 11 mm behind the Pi's front edge, between the second micro-HDMI and the audio jack. The ribbon
   needs one 45° fold to turn.
3. Pi and Feather onto their standoffs. Feather USB-C to a Pi USB-A port (+x end).
4. Set the deck on the lower level's 4 pegs.

The Pi's USB-C power plug points forward next to the camera, close to the edge of its view. An angled USB-C plug
(down or sideways) keeps it out of the picture.

## Clash check

`PART="check"` intersects the deck with the spaces that must stay free:

- the Pi and everything on it, and under it apart from the standoffs;
- the Feather, and its header pins if soldered pointing down;
- the camera board, its lens and connector, and the ribbon path;
- the camera's view: ±50° across, ±45° up and down;
- each mic's header.

OpenSCAD must answer "Current top level object is empty." It does for this version, and for tilts from 0 to 8°.
Tilts of 12° and 20° pass after moving `CAM_Y` as described under Camera tilt. A test with the camera set too low
(`-D CAM_LENS_Z=12`) does report a clash, so the check works.

## Estimates to check on the real parts

- **Mic MEMS position:** 9.7 mm from the pin edge, measured off DFRobot's drawing (`MIC_PORT_FROM_PIN_EDGE`). It
  sets where the mic lands on r = 70 mm.
- **Camera lens:** 8.75 mm below the board's top edge (`CAM_LENS_FROM_TOP`), from the team's drawing.
- **Board heights:** Pi component heights come from rig.py's typical values (USB stack 16 mm). The Feather is
  taken as bare or with pins pointing down.
- **Balance:** the Pi sits off-centre (+x, +y). The bank on the lower level outweighs it by far, but put the bank
  so it evens this out.
