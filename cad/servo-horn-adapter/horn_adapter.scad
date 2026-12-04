// Servo horn adapter: fit-test piece for the STS3215 metal horn.
//
// A 3 mm disc the size of the horn, screwed on with the 4 screws already in the horn (square pattern,
// 10 mm apart). It only checks the hole pattern and screw size; the rotating base comes later.
// Flat both sides, no supports.
//
// Screw size is a guess: the photo looks like M3 pan heads (head about 5.5 mm, horn about 20 mm).
// The 3.4 mm holes take M3 and also M2.5. Print the gauge strip (PART = "gauge" or "all") to check.
//
// Render:  openscad -o horn_adapter.stl -D 'PART="adapter"' horn_adapter.scad

/* [What to build] */
PART = "all";             // [adapter, gauge, all]

/* [Horn, as measured / guessed] */
HOLE_SPACING   = 10.0;    // horn screws: square, 10 mm centre to centre (given)
HORN_D         = 20.0;    // horn disc diameter (photo estimate; option 1 CAD uses 19.2)
SCREW_HOLE_D   = 3.4;     // clearance for the horn screws (M3; M2.5 also passes)
CENTER_HOLE_D  = 7.0;     // keeps the horn's centre screw reachable (M3 pan head is about 5.5-6 mm)

/* [Disc] */
PLATE_D        = HORN_D;  // same size as the horn
PLATE_T        = 3.0;     // thickness at the screws (given)
EDGE_CHAMFER   = 0.4;     // bed edge, against elephant's foot

/* [Gauge strip] */
GAUGE_HOLES    = [2.2, 2.4, 2.7, 2.9, 3.2, 3.4, 3.6];
GAUGE_T        = 2.5;
GAUGE_PITCH    = 8.0;

$fn = 96;
eps = 0.01;

// Disc with a chamfer on the bed edge.
module disc(d, h, c) {
    rotate_extrude()
        polygon([[0, 0], [d / 2 - c, 0], [d / 2, c], [d / 2, h], [0, h]]);
}

module horn_adapter() {
    difference() {
        disc(PLATE_D, PLATE_T, EDGE_CHAMFER);

        // 4 horn screws, square pattern
        for (sx = [-1, 1], sy = [-1, 1])
            translate([sx * HOLE_SPACING / 2, sy * HOLE_SPACING / 2, -eps])
                cylinder(d = SCREW_HOLE_D, h = PLATE_T + 2 * eps);

        // centre screw access
        translate([0, 0, -eps])
            cylinder(d = CENTER_HOLE_D, h = PLATE_T + 2 * eps);
    }
}

// Strip with labelled holes: find which one the horn screw just slides through.
module gauge() {
    n = len(GAUGE_HOLES);
    w = n * GAUGE_PITCH + 4;
    difference() {
        translate([0, -7, 0]) cube([w, 14, GAUGE_T]);
        for (i = [0 : n - 1]) {
            x = 2 + GAUGE_PITCH * (i + 0.5);
            translate([x, 2.5, -eps]) cylinder(d = GAUGE_HOLES[i], h = GAUGE_T + 2 * eps);
            translate([x, -4, GAUGE_T - 0.6])
                linear_extrude(0.6 + eps)
                    text(str(GAUGE_HOLES[i]), size = 2.6, halign = "center", valign = "center",
                         font = "Liberation Sans:style=Bold");
        }
    }
}

if (PART == "adapter" || PART == "all") horn_adapter();
if (PART == "gauge") gauge();
if (PART == "all") translate([-(len(GAUGE_HOLES) * GAUGE_PITCH + 4) / 2, -PLATE_D / 2 - 12, 0]) gauge();
