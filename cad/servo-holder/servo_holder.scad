// Servo holder: the fixed base under the lower level. Holds the Feetech STS3215-C046 upright, output horn up on the
// rotation axis, so the lower level can sit on the horn.
//
// A bin with open walls (pointed arches, so it prints without supports) around the servo case. The case rests on
// 4 small corner ledges under its bottom face; the bin's corners keep it from turning. Only the top (output) horn is
// fitted. The servo's 2 connectors are on its underside, beside the axis: the plug points down, and there is
// PLUG_ROOM under the case for the plug and the cable bend. The cable leaves through any arch at table level (the +x end is the natural way).
// 4 flat feet spread out to (+/-FOOT_A, +/-FOOT_A) round the axis, tall at the bin and low at the tips.
//
// Coordinates (mm): the upper deck's frame, as cad/lower-level/lower_level.scad. z = 0 is the upper deck's underside,
// the rotation axis is the z axis, the servo shaft is on it. The output horn's top face is the lower level's
// underside (LEVEL_Z0). The servo body runs along +x from the shaft. Prints on the table face (z = ZT), no supports.
//
// Render:  openscad -o out/stl/servo_holder.stl servo_holder.scad
//          openscad -o check.stl -D 'PART="check"' servo_holder.scad   (must fail with an empty object)

/* [What to build] */
PART = "holder";             // [holder, assembly, check]

/* [Feetech STS3215 (ST3215), Waveshare's drawing (SCS215 sheet, 2022-06-08)] */
SERVO_L = 45.22;             // case, along x
SERVO_W = 24.72;             // case, along y
SERVO_H = 32.0;              // case between its top and bottom faces
SERVO_PAD_H = 35.0;          // with the raised pads on top and bottom (the "35" on the drawing)
HORN_SPAN = 37.25;           // with a horn on both sides (only the top one is fitted here)
HORN_D = 19.2;
HORN_T = 4.125;              // (37.25 - 29) / 2: the case is 29 between the horns
SHAFT_FROM_END = 10.11;      // shaft (both horns) from the horn end of the case
CASE_R = 2.0;                // ESTIMATE: corner radius of the case in plan
// Read off the drawing, not dimensioned (+/- 1 mm): x measured from the horn end of the case
TOP_PAD_X = [19.5, 43.6];
BOT_PAD_X = [27.5, 41.0];
CONN_X = [19.5, 27.5];       // the 2 stacked 3-pin sockets on the underside, beside the axis
CONN_W = 20.6;               // across y

/* [Height] */
LEVEL_Z0 = -24.0;            // the lower level's underside = output horn's top face
PLUG_ROOM = 17.0;            // under the case: the plug (about 10 mm) and the cable's bend

/* [Bin] */
FIT = 0.3;                   // per side, servo in the bin
WALL_T = 2.0;
TOP_Z = -30.0;               // bin top: 1.9 mm under the output horn (which turns), 3.4 under the case top
TOP_BAND = 3.0;              // wall left above each arch's apex
ARCH_L = 34.0;               // arch width in the long walls (inner length 45.8)
ARCH_S = 15.0;               // in the short walls (inner width 25.3)

/* [Ledges under the case] */
// 4 corner ledges at the case's bottom face, 45 deg underneath. They stay clear of the middle (where a bottom horn
// would mount), the connectors and the bottom pad (BOT_PAD_X)
LEDGE_Y = 4.5;               // in from each long wall
LEDGE_X_HORN = 5.0;          // in from the horn-end wall
LEDGE_X_FAR = 2.5;           // in from the far-end wall: stops 1.2 mm short of the bottom pad (as read off the drawing)
HUB_D = 12.0;                // ESTIMATE: keep-out round the axis on the underside (the bottom horn's mount)
TIE_W = 5.0;                 // X of ties between the bin's corners, on the table
TIE_H = 4.0;

/* [Feet] */
FOOT_A = 72.0;               // foot tips at (+/-FOOT_A, +/-FOOT_A) round the axis
FOOT_W = 7.0;
FOOT_H0 = 14.0;              // at the bin
FOOT_H1 = 4.0;               // at the tip
FOOT_PAD_D = 16.0;
FOOT_PAD_H = 2.0;

$fn = 64;
eps = 0.01;

// ------------------------------------------------------------------------
// Derived
// ------------------------------------------------------------------------
CASE_MID = LEVEL_Z0 - HORN_SPAN / 2;           // -42.625
CASE_TOP = CASE_MID + SERVO_H / 2;              // -26.625
CASE_BOT = CASE_MID - SERVO_H / 2;              // -58.625
ZT = CASE_BOT - PLUG_ROOM;                      // table, the print bed
X0 = -SHAFT_FROM_END;                           // case's horn end
X1 = SERVO_L - SHAFT_FROM_END;                  // case's far end
PX0 = X0 - FIT;  PX1 = X1 + FIT;  PY = SERVO_W / 2 + FIT;      // pocket
OX0 = PX0 - WALL_T;  OX1 = PX1 + WALL_T;  OY = PY + WALL_T;    // outside of the bin
PCX = (PX0 + PX1) / 2;
function sx(x) = x - SHAFT_FROM_END;            // drawing x (from the horn end) to rig x

assert(PX0 < -HORN_D / 2 - 0.5, "the output horn would rub on the bin's end wall");
assert(X1 - LEDGE_X_FAR > sx(BOT_PAD_X[1]) + 0.5, "the far-end ledges reach the bottom pad");

module rib2d(a, b, w) hull() { translate(a) circle(d = w); translate(b) circle(d = w); }
module rrect(x0, x1, y0, y1, r) hull() for (x = [x0 + r, x1 - r], y = [y0 + r, y1 - r]) translate([x, y]) circle(r = r);

// ------------------------------------------------------------------------
// Bin: a rectangular tube round the case, each wall cut by a pointed arch from the table up
// ------------------------------------------------------------------------
// arch in the wall's own plane: u along the wall, centred on uc, w wide, apex TOP_BAND under the top
module arch2d(uc, w) {
    apex = TOP_Z - TOP_BAND;
    spring = apex - w / 2;
    polygon([[uc - w / 2, ZT - 1], [uc + w / 2, ZT - 1], [uc + w / 2, spring], [uc, apex], [uc - w / 2, spring]]);
}

module bin() {
    h = TOP_Z - ZT;
    difference() {
        translate([0, 0, ZT]) linear_extrude(h) difference() {
            rrect(OX0, OX1, -OY, OY, CASE_R + FIT + WALL_T);
            rrect(PX0, PX1, -PY, PY, CASE_R + FIT);
        }
        // long walls (y = +/-): arch along x
        rotate([90, 0, 0]) linear_extrude(2 * OY + 2, center = true) arch2d(PCX, ARCH_L);
        // short walls (x ends): arch along y
        rotate([90, 0, 90]) translate([0, 0, OX0 - 1]) linear_extrude(OX1 - OX0 + 2) arch2d(0, ARCH_S);
    }
}

// corner ledges: top at the case's bottom face, a pyramid down to the bin's corner (45 deg or steeper underneath).
// They sit on the corner posts, outside the arches
module ledges() {
    for (t = [-1, 1], e = [[PX0, LEDGE_X_HORN + FIT], [PX1, -(LEDGE_X_FAR + FIT)]]) {
        xc = e[0];  lx = e[1];  yc = t * PY;
        d = sqrt(lx * lx + LEDGE_Y * LEDGE_Y);
        hull() {
            translate([min(xc, xc + lx), min(yc, yc - t * LEDGE_Y), CASE_BOT - eps]) cube([abs(lx), LEDGE_Y, eps]);
            translate([xc, yc, CASE_BOT - d]) cube(0.01, center = true);
        }
    }
}

// X of ties between opposite corners of the bin, on the table (the cable lies over them)
module ties() translate([0, 0, ZT]) linear_extrude(TIE_H) {
    rib2d([PX0, -PY], [PX1, PY], TIE_W);
    rib2d([PX0, PY], [PX1, -PY], TIE_W);
}

// flat feet from the bin's outer corners to (+/-FOOT_A, +/-FOOT_A): tall at the bin, low at the tip
module feet() {
    for (s = [-1, 1], t = [-1, 1]) {
        c = [s > 0 ? OX1 - 3 : OX0 + 3, t * (OY - 3)];
        tip = [s * FOOT_A, t * FOOT_A];
        translate([0, 0, ZT]) {
            hull() {
                translate(c) cylinder(d = FOOT_W, h = FOOT_H0);
                translate(tip) cylinder(d = FOOT_W, h = FOOT_H1);
            }
            translate(tip) cylinder(d = FOOT_PAD_D, h = FOOT_PAD_H);
        }
    }
}

module holder() { bin(); ledges(); ties(); feet(); }

// ------------------------------------------------------------------------
// Servo (previews and checks)
// ------------------------------------------------------------------------
module servo_case(grow = 0) {
    g = grow;
    translate([0, 0, CASE_BOT]) linear_extrude(SERVO_H) rrect(X0 - g, X1 + g, -SERVO_W / 2 - g, SERVO_W / 2 + g, CASE_R + g);
    // raised pads (35 overall), assumed nearly full width
    translate([sx(TOP_PAD_X[0]), -SERVO_W / 2 + 1, CASE_TOP - eps]) cube([TOP_PAD_X[1] - TOP_PAD_X[0], SERVO_W - 2, (SERVO_PAD_H - SERVO_H) / 2]);
    translate([sx(BOT_PAD_X[0]), -SERVO_W / 2 + 1, CASE_BOT - (SERVO_PAD_H - SERVO_H) / 2]) cube([BOT_PAD_X[1] - BOT_PAD_X[0], SERVO_W - 2, (SERVO_PAD_H - SERVO_H) / 2 + eps]);
}

module servo_horns() {
    translate([0, 0, LEVEL_Z0 - HORN_T]) cylinder(d = HORN_D, h = HORN_T);     // output horn (turns)
}

// underside keep-out round the axis, where a bottom horn would mount (no horn fitted)
module servo_hub() translate([0, 0, CASE_BOT - 3]) cylinder(d = HUB_D, h = 3 + eps);

// plug in the underside sockets, the cable dropping to the table and leaving through the +x arch
module plug_and_cable() {
    translate([sx(CONN_X[0]) + 0.5, -CONN_W / 2, CASE_BOT - 12]) cube([CONN_X[1] - CONN_X[0] - 1, CONN_W, 12 + eps]);
    translate([sx(CONN_X[0]) + 1, -5, ZT + TIE_H + 0.5]) cube([8, 10, CASE_BOT - 12 - ZT - TIE_H]);
    translate([sx(CONN_X[0]) + 1, -5, ZT + TIE_H + 0.5]) cube([OX1 + 30 - sx(CONN_X[0]), 10, 6]);
}

module assembly() {
    color("Goldenrod") render() holder();   // render(): the preview drops the arched walls otherwise
    color("#30343a") { servo_case(); }
    color("Silver") servo_horns();
    color("#30343a") servo_hub();
    color("Khaki") import("../lower-level/out/stl/lower_level.stl");
    color("SteelBlue") import("../upper-deck/out/stl/upper_deck.stl");
    color("#2b2f36") translate([0, 0, -19]) linear_extrude(16) offset(r = 4) offset(delta = -4) square([135, 69], center = true);
}

// ------------------------------------------------------------------------
// Clash check: everything below must be empty
// ------------------------------------------------------------------------
module check() {
    // 1. the servo (lifted 0.05: it rests on the ledges), the way it drops in from above, the plug and the cable
    intersection() {
        holder();
        union() {
            translate([0, 0, 0.05]) { servo_case(); servo_horns(); servo_hub(); }
            translate([0, 0, CASE_BOT + 0.05]) linear_extrude(100) projection() servo_case();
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
