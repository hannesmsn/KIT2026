// Servo holder: the fixed base under the lower level. Holds the Feetech STS3215-C046 upright, output horn up on the
// rotation axis, so the lower level can sit on the horn.
//
// A short bin round the lower half of the servo case. The case rests on 2 rails under its bottom pad and 2 ledges
// under its horn end; the bin's walls keep it from turning. The plug goes into the underside from below, and its
// wire leaves under the case through a window in either long wall. 4 short arms leave the bin's corners, each with
// a screw hole at its end (the same Ø3.4 as cad/servo-horn-adapter) for stabilising arms made from other material.
//
// All servo sizes are measured on Waveshare's ST3215 STEP model (ST3215.step, 2022-06-08, the same date as the
// drawing). See README.md.
//
// Coordinates (mm): the upper deck's frame, as cad/lower-level/lower_level.scad. z = 0 is the upper deck's underside,
// the rotation axis is the z axis, the servo shaft is on it. The output horn's top face is the lower level's
// underside (LEVEL_Z0). The servo body runs along +x from the shaft. Prints on the table face (z = ZT), no supports.
//
// Render:  openscad -o out/stl/servo_holder.stl servo_holder.scad
//          openscad -o check.stl -D 'PART="check"' servo_holder.scad   (must fail with an empty object)

/* [What to build] */
PART = "holder";             // [holder, assembly, check]

/* [Feetech STS3215 (ST3215), measured on Waveshare's STEP model] */
// plan: x from the horn end of the case, y across, at the parting line (the case tapers 0.13 per side to its faces)
SERVO_L = 45.22;             // case, along x
SERVO_W = 24.72;             // case, across
SHAFT_FROM_END = 10.11;      // shaft from the horn end of the case, centred across
HORN_CHAMFER = 2.7;          // the 2 corners at the horn end are cut at 45 deg (legs 2.7)
FAR_R = 2.05;                // the 2 corners at the far end are rounded
HORN_D = 19.2;
// heights, measured down from the output horn's top face (= LEVEL_Z0)
HORN_T = 4.5;                // output horn
CASE_TOP_D = 4.7;            // case top face (its raised pad reaches 2.1)
CASE_BOT_D = 33.7;           // case bottom face (29.0 between top and bottom faces)
PAD_D = 35.2;                // raised pad on the bottom: 1.5 under the bottom face
CAP_D = 37.1;                // motor end cap, sticks out of the pad
BOSS_D = 37.8;               // the bottom shaft boss (Ø6), lowest point of the case
// bottom features, x measured from the shaft (rig x)
PAD_X = [6.0, 34.5];         // pad, |y| < 12.0
PAD_Y = 12.0;
CAP_X = [18.3, 29.6];        // motor end cap, |y| < 9.1
CAP_Y = 9.1;
BOSS_DIA = 6.0;
CONN_X = [11.2, 16.5];       // slot for the plug, through the pad, |y| < 10. Its 2 sockets face down, mouth 5.1 deep
CONN_Y = 10.0;
CONN_DEPTH = 5.1;
CASE_M2 = [[8.3, 10.25], [32.75, 10.25]];   // 4 x M2 in the pad (and +/-y): not used here

/* [Height] */
LEVEL_Z0 = -24.0;            // the lower level's underside = output horn's top face
CABLE_ROOM = 6.0;            // from the pad down to the table: the wire (2-3 mm) bends out of the plug under the case

/* [Bin] */
FIT = 0.3;                   // per side, servo in the bin
WALL_T = 2.0;
TOP_Z = -43.0;               // bin top: half way up the case (its faces are at -28.7 and -57.7)
WIN_X = [10.4, 17.6];        // wire window in both long walls, under the plug slot
WIN_TOP = 0.5;               // window's top under the pad

/* [Rails and ledges under the case] */
RAIL_IN = 10.4;              // rails under the pad's long edges, from |y| = RAIL_IN to the wall (clear of the plug slot)
RAIL_X = [6.6, 33.9];        // along the pad, cut by the wire windows
LEDGE_X = 6.0;               // horn-end ledges, in from the horn-end wall, under the bottom face
LEDGE_IN = 9.0;              // from |y| = LEDGE_IN to the wall (clear of the boss and a bottom horn's screws)

/* [Arms] */
ARM_W = 10.0;
ARM_H = 5.0;                 // flat on the table; the screws clamp through it
ARM_HOLE = 3.4;              // = SCREW_HOLE_D in cad/servo-horn-adapter/horn_adapter.scad (M3; M2.5 also passes)
ARM_HOLES = [20.0];          // hole centre(s), along the arm's diagonal from the bin's bounding corner
ARM_END = 25.0;              // the arm's round end, same distance

$fn = 64;
eps = 0.01;

// ------------------------------------------------------------------------
// Derived
// ------------------------------------------------------------------------
CASE_TOP = LEVEL_Z0 - CASE_TOP_D;               // -28.7
CASE_BOT = LEVEL_Z0 - CASE_BOT_D;               // -57.7: the horn-end ledges
PAD_Z = LEVEL_Z0 - PAD_D;                        // -59.2: the rails
ZT = PAD_Z - CABLE_ROOM;                         // -65.2: table, the print bed
X0 = -SHAFT_FROM_END;                           // case's horn end
X1 = SERVO_L - SHAFT_FROM_END;                  // case's far end
PX0 = X0 - FIT;  PX1 = X1 + FIT;  PY = SERVO_W / 2 + FIT;      // pocket
OX0 = PX0 - WALL_T;  OX1 = PX1 + WALL_T;  OY = PY + WALL_T;    // outside of the bin

assert(ZT < LEVEL_Z0 - BOSS_D - 2, "the boss under the case would touch the table");
assert(RAIL_IN > CONN_Y + 0.3, "the rails reach into the plug slot");
assert(RAIL_X[0] > PAD_X[0] + 0.5 && RAIL_X[1] < PAD_X[1] - 0.5, "the rails reach past the pad");

module rib2d(a, b, w) hull() { translate(a) circle(d = w); translate(b) circle(d = w); }

// the case's plan, grown by g: horn-end corners chamfered, far-end corners rounded
module case2d(g = 0) {
    c = HORN_CHAMFER;  r = FAR_R;  y = SERVO_W / 2;
    offset(r = g) hull() {
        polygon([[X0, -y + c], [X0 + c, -y], [X0 + c, y], [X0, y - c]]);
        for (s = [-1, 1]) translate([X1 - r, s * (y - r)]) circle(r = r);
    }
}

// ------------------------------------------------------------------------
// Bin, rails, ledges
// ------------------------------------------------------------------------
module bin() difference() {
    translate([0, 0, ZT]) linear_extrude(TOP_Z - ZT) difference() { case2d(FIT + WALL_T); case2d(FIT); }
    // wire windows in both long walls
    translate([WIN_X[0], -OY - 1, ZT - 1]) cube([WIN_X[1] - WIN_X[0], 2 * OY + 2, PAD_Z - WIN_TOP - ZT + 1]);
}

// a ledge along a long wall: top face from |y| = yin to the wall at height z, 45 deg underneath down to the wall
module wall_ledge(x0, x1, yin, z) for (t = [-1, 1]) {
    w = PY - yin + 0.5;                          // 0.5 into the wall
    hull() {
        translate([x0, t > 0 ? yin : -PY - 0.5, z - eps]) cube([x1 - x0, w, eps]);
        translate([x0, t > 0 ? PY : -PY - 0.5, z - w]) cube([x1 - x0, 0.5, eps]);
    }
}

module rails() {
    wall_ledge(RAIL_X[0], WIN_X[0], RAIL_IN, PAD_Z);
    wall_ledge(WIN_X[1], RAIL_X[1], RAIL_IN, PAD_Z);
}

module ledges() intersection() {
    wall_ledge(PX0 - 0.5, PX0 + LEDGE_X, LEDGE_IN, CASE_BOT);
    translate([0, 0, ZT]) linear_extrude(50) case2d(FIT + 0.5);      // stay in the chamfered corners
}

// ------------------------------------------------------------------------
// Arms: one off each corner of the bin, along the diagonal, a screw hole at the end
// ------------------------------------------------------------------------
function arm_dir(s, t) = [s, t] / sqrt(2);
function arm_root(s, t) = [s > 0 ? OX1 : OX0, t * OY];          // the bin's bounding corner
function arm_point(s, t, d) = arm_root(s, t) + d * arm_dir(s, t);

module arms() difference() {
    translate([0, 0, ZT]) linear_extrude(ARM_H) for (s = [-1, 1], t = [-1, 1])
        rib2d(arm_root(s, t) - 6 * arm_dir(s, t), arm_point(s, t, ARM_END - ARM_W / 2), ARM_W);
    translate([0, 0, ZT - 1]) linear_extrude(ARM_H + 2) case2d(FIT);  // keep the pocket free
    for (s = [-1, 1], t = [-1, 1], d = ARM_HOLES)
        translate(concat(arm_point(s, t, d), ZT - 1)) cylinder(d = ARM_HOLE, h = ARM_H + 2);
}

module holder() { bin(); rails(); ledges(); arms(); }

// ------------------------------------------------------------------------
// Servo (previews and checks), from the measured sizes
// ------------------------------------------------------------------------
module servo_case() {
    translate([0, 0, CASE_BOT]) linear_extrude(CASE_BOT_D - CASE_TOP_D) case2d();
    difference() {
        translate([PAD_X[0], -PAD_Y, PAD_Z]) cube([PAD_X[1] - PAD_X[0], 2 * PAD_Y, PAD_D - CASE_BOT_D + eps]);
        translate([CONN_X[0], -CONN_Y, PAD_Z - 1]) cube([CONN_X[1] - CONN_X[0], 2 * CONN_Y, 2 + PAD_D - CASE_BOT_D]);
    }
    translate([CAP_X[0], -CAP_Y, LEVEL_Z0 - CAP_D]) cube([CAP_X[1] - CAP_X[0], 2 * CAP_Y, CAP_D - PAD_D + eps]);
    translate([0, 0, LEVEL_Z0 - BOSS_D]) cylinder(d = BOSS_DIA, h = BOSS_D - CASE_BOT_D + eps);
}

module servo_horn() translate([0, 0, LEVEL_Z0 - HORN_T]) cylinder(d = HORN_D, h = HORN_T);

// the plug in the slot (assumed to end no lower than 1 mm under the pad), the wire dropping to the table and leaving
// through either window
module plug_and_cable() {
    translate([CONN_X[0] + 0.2, -CONN_Y + 0.2, PAD_Z - 1]) cube([CONN_X[1] - CONN_X[0] - 0.4, 2 * CONN_Y - 0.4, CONN_DEPTH + 1]);
    translate([12.5, -OY - 20, ZT + 0.3]) cube([3, 2 * OY + 40, 3]);
}

module assembly() {
    color("Goldenrod") render() holder();
    color("#30343a") import("ref/sts3215_case_rig.stl");
    color("Khaki") import("../lower-level/out/stl/lower_level.stl");
    color("SteelBlue") import("../upper-deck/out/stl/upper_deck.stl");
    color("#2b2f36") translate([0, 0, -19]) linear_extrude(16) offset(r = 4) offset(delta = -4) square([135, 69], center = true);
}

// ------------------------------------------------------------------------
// Clash check: everything below must be empty
// ------------------------------------------------------------------------
module check() {
    // 1. the servo (lifted 0.05: it rests on the rails and ledges), the way it drops in from above, the plug, the wire
    intersection() {
        holder();
        union() {
            translate([0, 0, 0.05]) { servo_case(); servo_horn(); }
            translate([0, 0, CASE_BOT + 0.05]) linear_extrude(100) case2d();
            translate([PAD_X[0], -PAD_Y, PAD_Z + 0.05]) cube([PAD_X[1] - PAD_X[0], 2 * PAD_Y, 100]);
            plug_and_cable();
        }
    }
    // 2. the turning parts: everything from 1.5 mm under the lower level up, and the output horn's sweep
    intersection() {
        holder();
        union() {
            translate([0, 0, LEVEL_Z0 - 1.5]) cylinder(r = 120, h = 100);
            translate([0, 0, LEVEL_Z0 - HORN_T - 0.5]) cylinder(d = HORN_D + 1, h = HORN_T + 1);
        }
    }
}

if (PART == "holder") holder();
if (PART == "assembly") assembly();
if (PART == "check") check();
