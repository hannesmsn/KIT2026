# Servo horn adapter (fit test)

**Tested 2026-12-05: fits.** The 3.4 mm holes and the 20 mm disc are right for the horn and its screws.

OpenSCAD test piece for the STS3215's metal horn: a 3 mm disc the same size as the horn, screwed on with the
horn's 4 screws. It only checks the hole pattern and the screw size; the joint to the rotating base comes later.
Change the constants at the top of `horn_adapter.scad` (or use OpenSCAD's Customizer), then re-export.

| | Value | Source |
|---|---|---|
| Horn screws | 4, square, 10 mm centre to centre (14.1 mm circle) | measured |
| Disc | Ø 20 × 3 mm, same size as the horn | horn Ø 20 is a photo estimate |
| Screw holes | Ø 3.4 (M3 clearance, M2.5 also passes) | **guess**: pan heads look like M3 |
| Centre hole | Ø 7, horn centre screw stays reachable | |

```
openscad -o out/stl/horn_adapter.stl -D 'PART="adapter"' cad/servo-horn-adapter/horn_adapter.scad
openscad -o out/stl/screw_gauge.stl  -D 'PART="gauge"'   cad/servo-horn-adapter/horn_adapter.scad
```

## Print

Both parts are flat, no supports. PLA or PETG, 0.2 mm layers, 3 walls. The wall between each screw hole and the
rim is only about 1.2 mm, so do not overtighten.

## Fit test

1. Push one horn screw through the gauge strip: the smallest hole it slides through without force is the size for
   `SCREW_HOLE_D`. The disc's 3.4 is right if that is 3.2 or 3.4.
2. Put the disc on the horn: all 4 screws should go through without bending, and the rim should line up with the
   horn's edge.
3. Screw it on. With 3 mm of disc, a 6 mm screw has about 3 mm left in the horn.
