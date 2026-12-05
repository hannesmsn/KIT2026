// Lower level (power bank level) for the option 1 turntable, under the upper deck v2.
//
// A flat skeleton of ribs on the servo horn (the only fixing below; the bearing is not screwed to it) carries:
//   - the power bank (135 x 69 x 16 mm) lying flat, long side along x, its output port end toward -x
//     (the Feather side; the Pi's USB-C socket is at about (-21, 3) on the deck),
//   - 4 legs up to the upper deck, each with a press-fit peg into the deck's 5.3 mm holes (glue them in),
//   - two corner stops at the port end (the middle stays open for the plug) and two flexible side arms at the
//     other end whose teeth snap behind the bank: push the bank in from +x, pull it out the same way.
//
// Coordinates (mm): the upper deck's frame. z up, rotation axis = z axis, z = 0 is the upper deck's underside
// (= the leg tops), so this whole part is below z = 0 apart from the pegs. Front = -y (where the camera looks).
// Prints upside up: underside (z = Z0) on the bed, no supports.
//
// Render:  openscad -o out/stl/lower_level.stl lower_level.scad
//          openscad -o check.stl -D 'PART="check"' lower_level.scad   (must fail with an empty object)

/* [What to build] */
PART = "level";              // [level, assembly, check]

/* [Interface to the upper deck] */
// cad/upper-deck/upper_deck.scad: legs at (+/-LEG_A, +/-LEG_A), holes LEG_PEG_D + LEG_PEG_CLEAR = 5.3 mm in Ø12 pads,
// deck DECK_T = 4 mm thick. Press fit: the peg is 0.1 mm over the hole, as the fit-tested camera and board pegs.
LEG_A = 46.75;
LEG_D = 10.0;                // the deck's pads are Ø12: a full seat
DECK_HOLE = 5.3;
PEG_D = 5.4;                 // too tight: 5.35, too loose: 5.5. A drop of glue in each hole either way
PEG_H = 3.5;                 // stays inside the 4 mm deck
PEG_CHAMFER = 0.4;           // lead-in at the tip

/* [Power bank] */
BANK_L = 135.0;              // along x
BANK_W = 69.0;               // along y
BANK_T = 16.0;
BANK_R = 4.0;                // ESTIMATE: radius of its vertical edges (previews only)
BANK_FIT = 0.5;              // per side
BANK_TOP_GAP = 3.0;          // over the bank, to the deck's underside
BANK_Y = 0.0;                // bank centre on y. Negative moves it to the front (balances the Pi); the side arms
                             // must clear the legs, so -0.5 is the limit with LEG_D = 10
PLUG = [14, 9, 35];          // keep-out at the port: straight USB-C plug and its boot, w x h x length (check only)

/* [Floor] */
FLOOR_T = 5.0;               // the horn screw heads sink into it
SPOKE_W = 8.0;               // X from the horn disc out to the 4 legs
CENTRE_D = 32.0;             // disc round the horn and its 4 screw heads
RAIL_W = 6.0;                // 2 rails under the bank's long edges and a bar under its port end

/* [Bank stops and snap arms] */
WALL_T = 2.4;                // corner stops
STOP_H = 10.0;               // above the floor top (bank 16)
STOP_LEN = 10.0;             // each leg of the L
ARM_T = 2.0;                 // side arms (flex outward)
ARM_H = 10.0;                // above the floor top
ARM_X0 = 30.0;               // arm starts inside the spoke; it flexes from where it leaves the spoke (x ~ 44)
ARM_GAP = 0.6;               // between the arm and the rail beside it (they must not fuse)
TOOTH = 1.5;                 // tooth depth; 45 deg on both faces: snaps in, pulls out with a firm tug

/* [Servo horn: STS3215, fit-tested in cad/servo-horn-adapter] */
HORN_SQ = 10.0;              // 4 screws on a 10 mm square
HORN_HOLE = 3.4;
HORN_HEAD_D = 6.5;           // counterbore from the top so the heads sit under the bank
HORN_HEAD_DEPTH = 2.5;
HORN_CENTRE = 7.0;           // keeps the horn's centre screw reachable

/* [Lazy-Susan bearing, 6 inch square (as in rig.py): previews only, nothing screws into it] */
BEARING_SQ = 152.4;
BEARING_T = 7.9;
BEARING_OPENING = 117.5;

$fn = 64;
eps = 0.01;

// ------------------------------------------------------------------------
// Derived
// ------------------------------------------------------------------------
ZF = -(BANK_TOP_GAP + BANK_T);     // floor top = bank underside (-19)
Z0 = ZF - FLOOR_T;                 // floor underside = horn top = bearing top (-24)
HX = BANK_L / 2 + BANK_FIT;        // bank pocket half length (68)
HY = BANK_W / 2 + BANK_FIT;        // bank pocket half width (35)
ARM_X1 = HX + 2 * TOOTH + 0.5 + 1; // arm tip
LEGS = [for (sx = [-1, 1], sy = [-1, 1]) [sx * LEG_A, sy * LEG_A]];

// the arms and the flex room beside them (TOOTH + 0.3) must clear the legs
assert(LEG_A - LEG_D / 2 > HY + abs(BANK_Y) + ARM_T + TOOTH + 0.3, "side arms hit the legs: smaller BANK_Y or LEG_D");

module rib2d(a, b, w) hull() { translate(a) circle(d = w); translate(b) circle(d = w); }
// build for the +y side, mirror about the bank's centre line for the -y side
module both_sides() for (m = [0, 1]) translate([0, BANK_Y, 0]) mirror([0, m, 0]) translate([0, -BANK_Y, 0]) children();

// ------------------------------------------------------------------------
// Floor: centre disc, X of spokes to the legs, rails under the bank's long edges, a bar under its port end
// ------------------------------------------------------------------------
module floor2d() {
    circle(d = CENTRE_D);
    for (l = LEGS) rib2d([0, 0], l, SPOKE_W);
    yi = HY - ARM_GAP;                                      // rail outer face, beside the arm
    both_sides() translate([-HX - WALL_T, BANK_Y + yi - RAIL_W]) square([2 * HX + WALL_T, RAIL_W]);
    translate([-HX - WALL_T, BANK_Y - yi]) square([RAIL_W + WALL_T, 2 * yi]);   // port end: ties the corner stops
}

// ------------------------------------------------------------------------
// Bank stops: L-shaped corner stops at the port end (-x), snap arms at the loading end (+x)
// ------------------------------------------------------------------------
module corner_stop() {
    h = FLOOR_T + STOP_H;
    translate([-HX - WALL_T, BANK_Y + HY - STOP_LEN, Z0]) cube([WALL_T, STOP_LEN + WALL_T, h]);   // end stop
    translate([-HX - WALL_T, BANK_Y + HY, Z0]) cube([WALL_T + STOP_LEN, WALL_T, h]);              // side guide
}

// tooth on the arm's inner face, plan view: x along the bank, y = depth into the pocket
module tooth2d() polygon([[HX, 0], [HX + TOOTH, TOOTH], [HX + TOOTH + 0.5, TOOTH], [HX + 2 * TOOTH + 0.5, 0]]);

module snap_arm(teeth = true) {
    translate([ARM_X0, BANK_Y + HY, Z0]) cube([ARM_X1 - ARM_X0, ARM_T, FLOOR_T + ARM_H]);
    if (teeth) translate([0, BANK_Y + HY + eps, ZF + 1]) mirror([0, 1, 0]) linear_extrude(ARM_H - 1) tooth2d();
}

// ------------------------------------------------------------------------
// Holes: horn screws and centre access
// ------------------------------------------------------------------------
module holes() {
    translate([0, 0, Z0 - 1]) cylinder(d = HORN_CENTRE, h = FLOOR_T + 2);
    for (sx = [-1, 1], sy = [-1, 1]) translate([sx * HORN_SQ / 2, sy * HORN_SQ / 2, 0]) {
        translate([0, 0, Z0 - 1]) cylinder(d = HORN_HOLE, h = FLOOR_T + 2);
        translate([0, 0, ZF - HORN_HEAD_DEPTH]) cylinder(d = HORN_HEAD_D, h = HORN_HEAD_DEPTH + 1);
    }
}

module leg() {
    translate([0, 0, Z0]) cylinder(d = LEG_D, h = -Z0);
    // press-fit peg with a chamfered tip
    translate([0, 0, -eps]) cylinder(d = PEG_D, h = PEG_H - PEG_CHAMFER + eps);
    translate([0, 0, PEG_H - PEG_CHAMFER - eps]) cylinder(d1 = PEG_D, d2 = PEG_D - 2 * PEG_CHAMFER, h = PEG_CHAMFER + eps);
}

module level(teeth = true, arms = true) {
    difference() {
        union() {
            translate([0, 0, Z0]) linear_extrude(FLOOR_T) floor2d();
            both_sides() corner_stop();
            if (arms) both_sides() snap_arm(teeth);
            for (l = LEGS) translate(l) leg();
        }
        holes();
    }
}

// ------------------------------------------------------------------------
// Other parts (previews and checks)
// ------------------------------------------------------------------------
module bank() {
    translate([0, BANK_Y, ZF]) linear_extrude(BANK_T) offset(r = BANK_R) offset(delta = -BANK_R)
        square([BANK_L, BANK_W], center = true);
}

module plug() translate([-HX - PLUG[2], BANK_Y - PLUG[0] / 2, ZF + BANK_T / 2 - PLUG[1] / 2]) cube([PLUG[2] + eps, PLUG[0], PLUG[1]]);

module bearing() {
    h = BEARING_SQ / 2;
    color("Silver") difference() {
        translate([-h, -h, Z0 - BEARING_T]) cube([2 * h, 2 * h, BEARING_T]);
        translate([0, 0, Z0 - BEARING_T - 1]) cylinder(d = BEARING_OPENING, h = BEARING_T + 2, $fn = 96);
    }
    color("DimGray") translate([0, 0, Z0 - 3.6]) cylinder(d = 20, h = 3.6);              // servo horn
    color("DimGray") translate([-12.4, -10.1, Z0 - 3.6 - 32]) cube([24.7, 45.2, 32]);    // servo (orientation open)
}

module assembly() {
    color("Goldenrod") level();
    color("SteelBlue") import("../upper-deck/out/stl/upper_deck.stl");
    color("#2b2f36") bank();
    bearing();
}

// ------------------------------------------------------------------------
// Clash check: everything below must be empty
// ------------------------------------------------------------------------
module check() {
    // 1. the bank, seated and on its way out along +x (the teeth flex out of the way, so they are left out),
    //    and the plug at the port end. Lifted 0.05 mm: it rests on the floor, and touching faces are not a clash
    intersection() {
        level(teeth = false);
        union() {
            translate([0, 0, 0.05]) hull() { bank(); translate([300, 0, 0]) bank(); }
            plug();
        }
    }
    // 2. nothing above the deck's underside except the pegs
    intersection() {
        level();
        difference() {
            translate([-200, -200, eps]) cube([400, 400, 50]);
            for (l = LEGS) translate([l[0], l[1], 0]) cylinder(d = PEG_D + 0.2, h = PEG_H + 1);
        }
    }
    // 3. room for the arms to flex outward, from where they leave the spoke to the tip
    intersection() {
        level(arms = false);
        both_sides() translate([48, BANK_Y + HY + ARM_T + eps, Z0]) cube([ARM_X1 - 48, TOOTH + 0.3, FLOOR_T + ARM_H]);
    }
}

if (PART == "level") level();
if (PART == "assembly") assembly();
if (PART == "check") check();
