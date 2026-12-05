// Upper deck v2 for the option 1 turntable: as little plastic as the parts allow.
//
// A flat skeleton of ribs (the deck plane, DECK_T thick) carries:
//   - 3 mic arms to r = 150 mm at 90 / 210 / 330 deg, each ending in a light U-shaped post with the fit-tested
//     mic holder on top (pin side toward the axis; the leads drop down inside the U),
//   - the camera on the rotation axis on a small stand, looking along -y between the two front mics
//     (as the research notes ask), tilted up CAM_TILT degrees (no roll), held by the fit-tested press-fit pegs,
//   - a Raspberry Pi 4 behind the camera and the Feather RP2350 on the left, both outside the camera's view,
//     on standoffs with press-fit pegs (no screws),
//   - 4 leg pads for the lower level (power bank level), on the same pattern as option 1's hub.
//
// Coordinates (mm): z up, rotation axis = z axis, deck underside at z = 0, deck top at z = DECK_T.
// Heights of parts are given above the deck top. Prints flat, underside on the bed, no supports.
//
// Render:  openscad -o out/stl/upper_deck.stl upper_deck.scad
//          openscad -o check.stl -D 'PART="check"' upper_deck.scad   (must fail with an empty object)

include <mounts.scad>

/* [What to build] */
PART = "deck";               // [deck, assembly, check]

/* [Interface to the lower level] */
// Same pattern as option 1's hub (cad/option1-turntable/rig.py: LEG_A, PEG_D, PEG_CLEAR, UDECK_T), so the
// existing hub already carries this deck. The underside is flat: nothing hangs below z = 0.
LEG_A = 46.75;               // leg centres at (+/-LEG_A, +/-LEG_A): 82 mm bank + 2 x 0.75 mm gap + 10 mm legs
LEG_PEG_D = 5.0;             // the lower level's pegs (3.5 mm tall) go up into these holes
LEG_PEG_CLEAR = 0.3;
LEG_PAD_D = 12.0;
DECK_T = 4.0;

/* [Ribs] */
RIB_W = 6.0;                 // main ribs: X to the legs, mic arms, Pi ribs
TIE_W = 5.0;                 // ties and short ribs

/* [Mics] */
MIC_R = 150.0;               // MEMS element on this radius (mics 260 mm apart). Deck about 276 x 245 mm: Core One L
MIC_ANGLES = [90, 210, 330]; // the ties below assume these three
MIC_Z = 36.0;                // mic board top above the deck top: over the camera (30.75) and the Pi's ports (23.5)
MIC_PORT_FROM_PIN_EDGE = 9.7;// MEMS = the 4-pad part on DFRobot's drawing (measured off the drawing)
MIC_HEAD_H = 9.0;            // fit-tested holder at the top of each post
POST_WALL = 1.6;             // U post below the holder
FOOT_RIM = 1.5;              // deck-plane foot round the post walls

/* [Camera] */
CAM_LENS_Z = 22.0;           // lens centre above the deck top
CAM_TILT = 8.0;              // looks this far above the horizon; no roll, so the horizon stays level.
                             // Rig on a table: 5-10 deg; on the floor or a low stand: 15-20 deg
CAM_Y = -2.0;                // camera board's back face (the frame's front face) at the lens; looks along -y.
                             // 2 mm forward of the axis so the tilted frame top stays clear of the Pi.
                             // More tilt leans the top further back: up to 8 deg -2, 12 deg -3, 20 deg -4
                             // (PART="check" reports a clash if this is too far back)
CAM_FRAME_T = 2.4;           // upright frame, thicker than the flat test frame
TOWER_X = [13.0, 16.0];      // side towers, just outside the 25 mm board
TOWER_FOOT = 12.0;           // towers reach forward to y = -TOWER_FOOT at the deck

/* [Raspberry Pi 4] */
PI_L = 85.0;
PI_W = 56.0;
PI_POS = [10.0, 31.0];       // board centre. USB/Ethernet end toward +x, GPIO edge toward +y (back),
                             // USB-C, micro-HDMI and camera connector along the front edge
PI_HOLES_U = [-39.0, 19.0];  // mounting holes (PI_HOLE in mounts.scad), from the board centre along the long side
PI_HOLES_V = [-24.5, 24.5];
PI_STANDOFF_H = 6.0;
PI_STANDOFF_D = PI_PAD_D;    // the pegs on top: PI_PEG_D in mounts.scad

/* [Feather RP2350] */
FEA_L = 50.8;
FEA_W = 22.86;
FEA_POS = [-49.0, 12.0];     // board centre. Long side along y, USB-C toward +y (back)
FEA_HOLES = [45.72, 17.78];  // mounting holes (FEA_HOLE in mounts.scad): along the long side, across
FEA_STANDOFF_H = 7.0;        // pins soldered pointing down clear the deck; the Pi's SD card slides out under it
FEA_STANDOFF_D = FEA_PAD_D;  // the pegs on top: FEA_PEG_D in mounts.scad

// ------------------------------------------------------------------------
// Derived
// ------------------------------------------------------------------------
LEGS = [for (sx = [-1, 1], sy = [-1, 1]) [sx * LEG_A, sy * LEG_A]];
MIC_HEAD_R = MIC_R - (MIC_PORT_FROM_PIN_EDGE - MIC_W / 2);   // holder centre, so the MEMS lands on MIC_R
M_PY = MIC_W / 2 + MIC_FIT;              // holder: pin side at local y = -M_PY (no wall there)
M_YB = M_PY + MIC_POST_BACK;             // back face at local y = +M_YB
M_XO = MIC_POST_L / 2;                   // end faces at local x = +/-M_XO
PI_HOLES = [for (u = PI_HOLES_U, v = PI_HOLES_V) PI_POS + [u, v]];
FEA_HOLES_XY = [for (a = [-1, 1], b = [-1, 1]) FEA_POS + [a * FEA_HOLES[1] / 2, b * FEA_HOLES[0] / 2]];
CAM_TOP = CAM_LENS_Z + CAM_LENS_FROM_TOP;                    // board's top edge above the deck top
CAM_ROWS_Z = CAM_TOP - CAM_HOLE_FROM_TOP - CAM_HOLE_DY / 2;  // centre of the 4 corner holes

function polar(r, a) = [r * cos(a), r * sin(a)];
function x_on_ray(a, y) = y / tan(a);    // where the ray from the axis at angle a crosses the line y

module rib2d(a, b, w) hull() { translate(a) circle(d = w); translate(b) circle(d = w); }

// camera tilt: pitch up about the lens centre (on the board's back face), z measured from the deck top
module cam_tilt() translate([0, CAM_Y, CAM_LENS_Z]) rotate([-CAM_TILT, 0, 0]) translate([0, -CAM_Y, -CAM_LENS_Z]) children();
module cam_tilt_abs() translate([0, 0, DECK_T]) cam_tilt() translate([0, 0, -DECK_T]) children();
// the same in the y-z plane (2D, x = world y, y = world z), for the tower outlines
module cam_tilt2d() translate([CAM_Y, CAM_LENS_Z]) rotate(-CAM_TILT) translate([-CAM_Y, -CAM_LENS_Z]) children();

// holder frame: local +y radially out, open pin side toward the axis
module mic_place(a) translate(polar(MIC_HEAD_R, a)) rotate(a - 90) children();

// ------------------------------------------------------------------------
// Deck plane
// ------------------------------------------------------------------------
module mic_foot2d() {
    wi = M_XO - POST_WALL - FOOT_RIM;
    difference() {
        translate([-M_XO - FOOT_RIM, -M_PY]) square([2 * (M_XO + FOOT_RIM), M_YB + FOOT_RIM + M_PY]);
        translate([-wi, -M_PY - 1]) square([2 * wi, M_PY + 1 + M_YB - POST_WALL - FOOT_RIM]);
    }
}

module deck2d() {
    // X to the legs
    for (l = LEGS) { rib2d([0, 0], l, RIB_W); translate(l) circle(d = LEG_PAD_D); }
    // mic arms and post feet
    for (a = MIC_ANGLES) {
        rib2d([0, 0], polar(MIC_HEAD_R + M_YB - 1, a), RIB_W);
        mic_place(a) mic_foot2d();
    }
    // ties: front mics to the front legs, back mic to the Pi's rear standoffs (triangles: the posts stay put)
    for (a = [210, 330]) rib2d([sign(cos(a)) * LEG_A, -LEG_A], polar(MIC_HEAD_R, a), TIE_W);
    for (h = PI_HOLES) if (h[1] > PI_POS[1]) rib2d(h, polar(MIC_HEAD_R, 90), TIE_W);
    // Pi: one rib under each pair of standoffs, crossing the X
    for (u = PI_HOLES_U) rib2d(PI_POS + [u, PI_HOLES_V[0]], PI_POS + [u, PI_HOLES_V[1]], RIB_W);
    // Feather: ribs under its two short ends only, so pins soldered pointing down hang free
    yf = FEA_POS[1] - FEA_HOLES[0] / 2;
    yb = FEA_POS[1] + FEA_HOLES[0] / 2;
    xo = FEA_POS[0] - FEA_HOLES[1] / 2;
    rib2d([xo, yf], [x_on_ray(210, yf), yf], TIE_W);       // to the 210 deg mic arm
    rib2d([xo, yb], [-yb, yb], TIE_W);                      // to the back-left leg rib (y = -x)
    // camera tower feet
    for (sx = [-1, 1]) {
        xt = sx * (TOWER_X[0] + TOWER_X[1]) / 2;
        rib2d([xt, -TOWER_FOOT - 1], [xt, CAM_Y + CAM_FRAME_T], TIE_W);
        rib2d([xt, CAM_Y + CAM_FRAME_T], [0, 0], TIE_W);
    }
}

// ------------------------------------------------------------------------
// On top of the deck (z = 0 here is the deck top)
// ------------------------------------------------------------------------
// U post, open toward the axis, with the fit-tested holder on top
module mic_post() {
    hb = MIC_Z - MIC_HEAD_H;                      // holder base
    wall_in = M_XO - POST_WALL;
    boss_x0 = MIC_HOLE_DX / 2 - MIC_BOSS_D / 2;
    block_y = -MIC_W / 2 + MIC_HOLE_FROM_PIN_EDGE + MIC_BOSS_D / 2 + M_PY;   // screw block depth
    difference() {
        translate([-M_XO, -M_PY, 0]) cube([2 * M_XO, M_YB + M_PY, hb + eps]);
        translate([-wall_in, -M_PY - 1, -eps]) cube([2 * wall_in, M_PY + 1 + M_YB - POST_WALL, hb + 3 * eps]);
    }
    // 45 deg wedges carry the holder's screw blocks down into the post walls (no overhang to print)
    for (m = [0, 1]) mirror([m, 0, 0]) hull() {
        translate([boss_x0, -M_PY, hb]) cube([wall_in - boss_x0, block_y, eps]);
        translate([wall_in - eps, -M_PY, hb - (wall_in - boss_x0)]) cube([eps, block_y, eps]);
    }
    translate([0, 0, hb]) mic_holder(MIC_HEAD_H);
}

// Camera frame with the press-fit pegs pointing forward (-y), tilted up CAM_TILT, tied at both hole rows to
// two upright side towers
// Cross-section (y, z) of a bar along a hole row: STANDOFF_D tall, CAM_FRAME_T thick, with a 45 deg chamfer under
// it (vertical back face, slope facing down and forward). A flat underside would be a 26 mm bridge; tilted back
// CAM_TILT, the slope prints at 45 + CAM_TILT deg from horizontal.
module cam_bar2d(z) {
    zb = z - STANDOFF_D / 2;
    polygon([[CAM_Y, z + STANDOFF_D / 2], [CAM_Y, zb], [CAM_Y + CAM_FRAME_T, zb - CAM_FRAME_T],
             [CAM_Y + CAM_FRAME_T, z + STANDOFF_D / 2]]);
}

module camera_stand() {
    zr = CAM_ROWS_Z;
    yb = CAM_Y + CAM_FRAME_T;                     // frame back face
    bars_z = [for (s = [-1, 1]) zr + s * CAM_HOLE_DY / 2];
    cam_tilt() {
        translate([0, yb, zr]) rotate([90, 0, 0]) camera_frame(CAM_FRAME_T);
        for (z = bars_z)
            translate([-TOWER_X[1], 0, 0]) rotate([90, 0, 90]) linear_extrude(2 * TOWER_X[1]) cam_bar2d(z);
    }
    // each tower: the hull of its foot and the (tilted) ends of the two bars
    for (sx = [-1, 1])
        translate([sx > 0 ? TOWER_X[0] : -TOWER_X[1], 0, 0])
            rotate([90, 0, 90]) linear_extrude(TOWER_X[1] - TOWER_X[0]) hull() {
                translate([-TOWER_FOOT, 0]) square([TOWER_FOOT + yb, eps]);
                for (z = bars_z) cam_tilt2d() cam_bar2d(z);
            }
}

module deck() {
    difference() {
        union() {
            linear_extrude(DECK_T) deck2d();
            translate([0, 0, DECK_T - eps]) {
                for (a = MIC_ANGLES) mic_place(a) mic_post();
                for (h = PI_HOLES) translate(h) board_standoff(PI_STANDOFF_D, PI_STANDOFF_H + eps, PI_PEG_D, PI_PCB_T);
                for (h = FEA_HOLES_XY) translate(h) board_standoff(FEA_STANDOFF_D, FEA_STANDOFF_H + eps, FEA_PEG_D, FEA_PCB_T);
                camera_stand();
            }
        }
        for (l = LEGS) translate([l[0], l[1], -1]) cylinder(d = LEG_PEG_D + LEG_PEG_CLEAR, h = DECK_T + 2);
    }
}

// ------------------------------------------------------------------------
// Boards (previews and clash checks)
// ------------------------------------------------------------------------
// Pi 4: positions from the official drawing (x from the SD-card end, y from the USB-C edge), heights typical;
// same list as rig.py's pi4_local()
PI_PARTS = [[29.0, 32.0, 15, 15, 2.4],     // SoC
            [32.5, 52.5, 51, 5, 8.5],      // GPIO header
            [77.0, 9.0, 17.5, 13.5, 16],   // USB 2.0 pair
            [77.0, 27.0, 17.5, 13.5, 16],  // USB 3.0 pair
            [76.5, 45.75, 21, 16, 13.5],   // Ethernet
            [11.2, 3.0, 9, 7.5, 3.2],      // USB-C power
            [26.0, 3.0, 7.5, 6.5, 3.0],    // micro-HDMI 0
            [39.5, 3.0, 7.5, 6.5, 3.0],    // micro-HDMI 1
            [45.0, 11.5, 4, 22, 5.5],      // camera (CSI) connector
            [54.0, 5.0, 7, 12, 6.0]];      // audio jack

module pi_board() {
    translate([PI_POS[0] - PI_L / 2, PI_POS[1] - PI_W / 2, DECK_T + PI_STANDOFF_H]) {
        color("ForestGreen") difference() {
            cube([PI_L, PI_W, PI_PCB_T]);
            for (u = PI_HOLES_U, v = PI_HOLES_V) translate([u + PI_L / 2, v + PI_W / 2, -1]) cylinder(d = PI_HOLE, h = 4);
        }
        color("Silver") for (c = PI_PARTS) translate([c[0] - c[2] / 2, c[1] - c[3] / 2, PI_PCB_T]) cube([c[2], c[3], c[4]]);
    }
}

module feather_board() {
    translate([FEA_POS[0], FEA_POS[1], DECK_T + FEA_STANDOFF_H]) {
        color("MidnightBlue") difference() {
            translate([-FEA_W / 2, -FEA_L / 2, 0]) cube([FEA_W, FEA_L, FEA_PCB_T]);
            for (a = [-1, 1], b = [-1, 1]) translate([a * FEA_HOLES[1] / 2, b * FEA_HOLES[0] / 2, -1]) cylinder(d = FEA_HOLE, h = 4);
        }
        color("Silver") translate([-4.5, FEA_L / 2 - 3 - 3.75, FEA_PCB_T]) cube([9, 7.5, 3.2]);   // USB-C
    }
}

module camera_on_stand(hole = CAM_HOLE, gap = 0) {
    cam_tilt_abs() translate([0, CAM_Y + CAM_FRAME_T, DECK_T + CAM_ROWS_Z]) rotate([90, 0, 0])
        camera_board(CAM_FRAME_T + STANDOFF_L + gap, hole);
}

module assembly() {
    color("Gainsboro") deck();
    pi_board();
    feather_board();
    color("DarkSlateGray") camera_on_stand();
    for (a = MIC_ANGLES) color("DimGray") mic_place(a) translate([0, 0, DECK_T]) mic_board(MIC_Z);
}

// ------------------------------------------------------------------------
// Clash check: spaces that must stay free. intersection(deck, these) must be empty.
// ------------------------------------------------------------------------
module keepouts() {
    zp = DECK_T + PI_STANDOFF_H;
    zf = DECK_T + FEA_STANDOFF_H;
    // Pi board and everything on it, overhanging ports and SD card included; the pegs go up through its holes
    difference() {
        translate([PI_POS[0] - PI_L / 2 - 2.5, PI_POS[1] - PI_W / 2 - 1, zp + eps]) cube([PI_L + 5, PI_W + 1, 24]);
        for (h = PI_HOLES) translate([h[0], h[1], zp]) cylinder(d = PI_PEG_D + 0.4, h = PI_PCB_T + BOARD_PEG_POKE + 0.3);
    }
    // under the Pi (solder joints, SD card): only the standoffs
    difference() {
        translate([PI_POS[0] - PI_L / 2 - 2.5, PI_POS[1] - PI_W / 2, zp - 2]) cube([PI_L + 2.5, PI_W, 2]);
        for (h = PI_HOLES) translate([h[0], h[1], zp - 3]) cylinder(d = PI_STANDOFF_D + 0.4, h = 4);
    }
    // Feather and its header pins, if soldered pointing down
    difference() {
        translate([FEA_POS[0] - FEA_W / 2 - 0.5, FEA_POS[1] - FEA_L / 2 - 1.5, zf + eps]) cube([FEA_W + 1, FEA_L + 3, 15]);
        for (h = FEA_HOLES_XY) translate([h[0], h[1], zf]) cylinder(d = FEA_PEG_D + 0.4, h = FEA_PCB_T + BOARD_PEG_POKE + 0.3);
    }
    for (s = [-1, 1]) translate([FEA_POS[0] + s * 10.16 - 1.3, FEA_POS[1] - 20.3, zf - 6.5]) cube([2.6, 40.6, 6.5]);
    // camera board (it rests on the frame face, so moved 0.01 off it), holes wide enough for the pegs
    camera_on_stand(hole = PEG_D + 0.4, gap = eps);
    // in front of the board: lens and ribbon connector (peg tips excluded)
    cam_tilt_abs() difference() {
        translate([-11.5, CAM_Y - CAM_PCB_T - 7, DECK_T + CAM_TOP - CAM_H]) cube([23, 7 - eps, CAM_H]);
        for (sx = [-1, 1], sz = [-1, 1])
            translate([sx * CAM_HOLE_DX / 2, CAM_Y + 1, DECK_T + CAM_ROWS_Z + sz * CAM_HOLE_DY / 2])
                rotate([90, 0, 0]) cylinder(d = 3.5, h = 5);
    }
    // ribbon: down the front of the board, then back under the stand between the towers
    translate([-9, CAM_Y - 6, DECK_T + eps]) cube([18, 6 + CAM_FRAME_T + 4, 6.5]);
    // camera view: +/-50 deg across, -45..+45 deg up and down around the (tilted) axis, from the front of the
    // lens, above the deck
    view_d = MIC_R + 30;          // reaches past the mic posts
    intersection() {
        cam_tilt_abs() hull() {
            translate([0, CAM_Y - CAM_PCB_T - 4, DECK_T + CAM_LENS_Z]) cube(0.1, center = true);
            translate([0, CAM_Y - CAM_PCB_T - 4 - view_d, DECK_T + CAM_LENS_Z])
                cube([2 * view_d * tan(50), 0.1, 2 * view_d * tan(45)], center = true);
        }
        translate([-200, -200, DECK_T + eps]) cube([400, 400, 200]);
    }
    // mic header and leads under each board
    for (a = MIC_ANGLES) mic_place(a)
        translate([-4.0, -M_PY, DECK_T + MIC_Z - MIC_PCB_T - 9]) cube([8.0, 3.2, 9 - eps]);
}

if (PART == "deck") deck();
if (PART == "assembly") assembly();
if (PART == "check") intersection() { deck(); keepouts(); }
if (PART == "keepouts") keepouts();
