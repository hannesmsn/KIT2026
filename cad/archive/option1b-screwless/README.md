# Option 1b: turntable rig with no screws (candidate, not chosen)

Option 1 ([../../option1-turntable/](../../option1-turntable/)) with every screw, nut, insert and the bought bearing
taken out. All joints are printed. The only metal left is the servo's own horn screw, which comes with the servo.

| | Option 1 | Option 1b |
|---|---|---|
| Bearing | 6" lazy Susan (bought) | Printed plain bearing: the hub slides on the round wall of the base |
| Hub to servo | 4 × M3 | Horn pocket centres the hub, 4 printed dowels drive it |
| Servo to base | 4 × M2 | Press fit in a pocket |
| Upper deck to hub | 3 × M3 | Keyhole bayonet on mushroom-headed legs, locked by the bank pin |
| Mic mounts | 3 arms, 6 × M3, mics glued | 3 posts in bayonet sockets with a key, mics snap into their pockets |
| Mic radius | 150 mm | **70 mm** (mics 121 mm apart) |
| Camera | 4 × M2 | Board slides down into a channel on the mast |
| Pi 4, Feather | self-tapping screws | Snap pins on the standoffs |
| Feather | at the deck edge | In the middle, right behind the camera mast |

Previews: `out/preview_iso.png`, `out/preview_top.png`, `out/preview_parts.png` (every part as it lies on the bed).

```
.venv/Scripts/python cad/archive/option1b-screwless/rig_screwless.py    # STL (print orientation) + STEP + GLB
.venv/Scripts/python cad/archive/option1b-screwless/check_fit.py        # interference checks
.venv/Scripts/python cad/archive/option1b-screwless/render_preview.py   # assembly previews
.venv/Scripts/python cad/archive/option1b-screwless/render_parts.py     # parts sheet
```

## Printed parts

The STLs are already in print orientation. None needs supports. Use PETG (snap pins and keys break in PLA
after a few cycles), 0.2 mm layers, 4 walls, 25 % infill. Bed at least 200 × 200 mm.

| Part | File | Size (mm) | Qty | Notes |
|---|---|---|---|---|
| **Fit test** | `fit_test.stl` | 72 × 48 × 20 | 1 | **Print first**, with one mic post and one mic key |
| Base | `base.stl` | 180 × 180 × 40 | 1 | The top of the round wall is the bearing face: no ironing needed, but no seam blobs there |
| Hub | `hub.stl` | Ø200 × 49 | 1 | Underside on the bed (smooth sliding face) |
| Upper deck | `upper_deck.stl` | Ø200 × 20 | 1 | Snap pins up |
| Mic post | `mic_post.stl` | 32 × 33 × 44 | 3 | Lugs down |
| Mic key | `mic_key.stl` | 8 × 16 × 9 | 3 | Head down |
| Camera mast | `camera_mast.stl` | 39 × 38 × 103 | 1 | Lugs down |
| Mast key | `mast_key.stl` | 16 × 12 × 9 | 1 | Head down |
| Bank pin | `bank_pin.stl` | 12 × 48 × 5 | 1 | Lying flat |
| Horn dowel | `horn_pin.stl` | 8 × 2.4 × 2 | 4 | Lying, flat side down. Print 2 spares |

### Fit test first

Print `fit_test.stl`, one `mic_post.stl` and one `mic_key.stl`, then try them:

1. Drop the post into the socket turned 60° counter-clockwise, then turn it 60° clockwise. It should turn
   without force and sit without wobble. Too tight or loose: change `FIT`.
2. Press the key into one of the three free notches. It should hold by friction. Change `KEY_FIT`.
3. Push a Pi 4 and the Feather onto their snap pins. Too stiff or loose: change `SNAP_BARB`.
4. Press a SEN0487 into the post's pocket. Change `LIP` if it will not go in or falls out.

Then re-run `rig_screwless.py` and print the rest.

## Assembly (no tools)

1. Press the servo into the pocket in the base, shaft centred (position 2048), cable toward +x and out
   through the window in the wall. The horn stays on with its own screw.
2. Put a little grease or Vaseline on the top of the round wall.
3. Push the 4 dowels down into the hub's small holes until they stick out about 3 mm under the hub.
   Lower the hub onto the servo: the horn goes into the pocket and the dowels into the horn holes.
   The hub rests on the wall, not on the horn.
4. Fit the mic posts and the camera mast to the upper deck: drop each in turned 60° counter-clockwise,
   turn it 60° clockwise, then press its key into a free notch (on the mic posts: the one under the wire window,
   facing the rig axis; another notch can clash with the bank pin). Snap the mics in (pins down), slide the camera down into its channel from the top, and push
   the Pi 4 and Feather onto their snap pins.
5. Set the upper deck on the three leg heads, turned 12° clockwise, so the heads pass through the big holes.
   Turn it 12° counter-clockwise until the heads sit in the ends of the slots.
6. Slide the power bank in from −x between the rails, against the end stop. Push the bank pin down through
   the deck's square hole into the hub. The pin holds the bank **and** stops the deck turning back off the legs.
7. To take the bank out: pull the pin, slide it out. To take the deck off: pull the pin, turn 12° clockwise, lift.

Run the power cable up through the slot over the bank's port end. Mic leads run over the deck to the Feather.

## Height stack (z = top of base floor)

| z (mm) | Feature |
|---|---|
| 2.5 → 34.5 | Servo case |
| 35.5 | Wall top = hub underside (sliding face), 1 mm over the servo case |
| 38.1 | Horn top (1 mm under the pocket ceiling) |
| 43.5 | Hub top, power bank 43.5 → 71.5 |
| 77.5 → 84.5 | Upper deck (bayonet lugs hang 3 mm under it, 3 mm over the bank) |
| 118.5 | Mic plane |
| 164.5 | Camera lens axis (looks along +y, between the 30° and 150° mics) |

## Things to check

- **Horn holes**: the dowels are 2.4 mm (`HORN_PIN_D`), taken from an M3 thread. Measure your horn.
- **Horn height** (`rig.HORN_TOP_ABOVE_CASE`, an estimate): the hub must rest on the wall, not on the horn.
  If the hub rocks on the horn, the pocket is too shallow: raise the 1 mm in `HORN_POCKET`.
- **Plain bearing**: more friction than the steel bearing (estimated 0.2 N·m with 1 kg on it, the STS3215 gives
  well over 1 N·m). Grease the wall top. The servo shaft takes any sideways knock on the hub, so do not lean on it.
- **Pi 4 pose** is free (`PI4_POSE`): now between the 270° and 30° mics, USB-C and HDMI on the outer edge,
  its corner at the deck rim. Its standoffs must miss the keyhole under it; `check_fit.py` shows any clash.
- **Mic port**: the pocket centres the board on the post axis (same assumption as option 1).
- Power bank 160 × 82 × 28 mm, measured by hand (same as option 1).
