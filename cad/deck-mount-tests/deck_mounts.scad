// Fit-test pieces for the mic and camera mounts on option 1's upper deck
// (cad/option1-turntable/rig.py: make_mic_post() and the camera mast in make_upper_deck()).
//
// Each piece keeps only what the board touches (pocket and ledge, standoffs and pilot holes), so it prints
// in minutes. Values below copy rig.py: if a fit changes here, change the same constant in rig.py.
//
//   PART = "mic"     one short mic post: pocket, 2 screw holes, the pin side (a long side) fully open
//   PART = "camera"  thin open frame with the mast's 4 standoffs and M2 pilot holes, printed flat
//
// Render:  openscad -o mic_test.stl    -D 'PART="mic"'    deck_mounts.scad
//          openscad -o camera_test.stl -D 'PART="camera"' deck_mounts.scad

/* [What to build] */
PART = "all";                // [mic, camera, all]

/* [Mic: DFRobot SEN0487] */
// Board, from DFRobot's drawing SEN0487_mems-microphone-sensor_dimension_V1.0.pdf:
// 18 x 12.5 x 1.0 mm; 2 mounting holes 13.00 mm apart, 2.30 mm in from the pin edge (10.20 from the other);
// 3 pins (GND, VCC, A) centred on that long edge, 1.41 mm in, 2.54 mm pitch.
MIC_L = 18.0;                // board, along the pin edge
MIC_W = 12.5;                // board, across
MIC_PCB_T = 1.0;
MIC_HOLE_DX = 13.0;
MIC_HOLE_FROM_PIN_EDGE = 2.3;
MIC_PIN_FROM_EDGE = 1.41;
MIC_PIN_PITCH = 2.54;
MIC_PINS = 3;
// Hole size is not dimensioned (drawn about 3.6 mm, so taken as M3). Self-tapping M3 into the plastic.
MIC_SCREW_PILOT = 2.5;       // M3 self-tapping; use 1.7 for M2
MIC_SCREW_DEPTH = 7.0;
// Mount
MIC_POST_L = 21.6;           // outside, along the board (rig.py)
MIC_POST_BACK = 1.75;        // wall behind the board's far long side
MIC_FIT = 0.2;               // pocket clearance per side (rig.py: MIC_L + 0.4)
MIC_POCKET_DEPTH = MIC_PCB_T;   // board top flush with the post top
MIC_TEST_H = 10.0;           // post height (real post: 34); pins hang about 6 mm under the board
LEDGE = 1.2;                 // ledge under the board's far long side and short ends
MIC_BOSS_D = 4.6;            // block under each screw hole; keeps clear of the 7.6 mm header

/* [Camera: Joy-IT RB-CAMERA-JT-V2-120, from rig.py] */
CAM_W = 25.0;
CAM_H = 24.0;
CAM_HOLE_DX = 21.0;
CAM_HOLES_FROM_TOP = [2.0, 14.5];
STANDOFF_D = 5.0;            // same standoffs as on the mast: 5 mm across, 4 mm tall
STANDOFF_L = 4.0;
PILOT_D = 1.7;               // M2 self-tapping
FRAME_T = 1.6;               // frame under the standoffs (stands in for the 5 mm mast plate)
FRAME_W = 2.4;               // frame bar width

$fn = 64;
eps = 0.01;

// ------------------------------------------------------------------------
// Mic post: stands straight on the bed, board pocket on top. Pin side (-y, a long side) fully open from the
// bed to the top: no wall, no ledge, no rim. The board is held by 2 screws next to the pins and sits on a
// ledge along the other three sides.
// ------------------------------------------------------------------------
module mic_test() {
    top = MIC_TEST_H;
    px = MIC_L / 2 + MIC_FIT;                        // pocket half length (x)
    py = MIC_W / 2 + MIC_FIT;                        // pocket half width (y)
    y_pin = -MIC_W / 2;                              // board's pin edge
    hole_y = y_pin + MIC_HOLE_FROM_PIN_EDGE;
    y_back = py + MIC_POST_BACK;
    header_x = MIC_PINS * MIC_PIN_PITCH / 2;         // header half length
    boss_x0 = MIC_HOLE_DX / 2 - MIC_BOSS_D / 2;      // inner edge of the screw blocks
    difference() {
        union() {
            difference() {
                translate([-MIC_POST_L / 2, -py, 0]) cube([MIC_POST_L, y_back + py, top]);
                // board pocket
                translate([-px, -py - 1, top - MIC_POCKET_DEPTH]) cube([2 * px, 2 * py + 1, MIC_POCKET_DEPTH + 1]);
                // hollow under the board, open through the pin side
                translate([-px + LEDGE, -py - 1, -eps]) cube([2 * (px - LEDGE), 2 * py + 1 - LEDGE, top]);
            }
            // blocks under the screw holes, joined to the end walls
            for (sx = [-1, 1])
                translate([sx > 0 ? boss_x0 : -px + LEDGE - eps, -py, 0])
                    cube([px - LEDGE - boss_x0 + eps, hole_y + MIC_BOSS_D / 2 + py, top - MIC_POCKET_DEPTH]);
        }
        // M3 self-tapping pilots
        for (sx = [-1, 1])
            translate([sx * MIC_HOLE_DX / 2, hole_y, top - MIC_POCKET_DEPTH - MIC_SCREW_DEPTH])
                cylinder(d = MIC_SCREW_PILOT, h = MIC_SCREW_DEPTH + 1);
    }
    assert(boss_x0 > header_x + 0.2, "screw blocks hit the pin header");
}

// Board outline and pins, for the preview only (% = not exported)
module mic_ghost() {
    top = MIC_TEST_H;
    %translate([-MIC_L / 2, -MIC_W / 2, top - MIC_POCKET_DEPTH]) cube([MIC_L, MIC_W, MIC_PCB_T]);
    for (i = [0 : MIC_PINS - 1])
        %translate([(i - (MIC_PINS - 1) / 2) * MIC_PIN_PITCH - 0.32, -MIC_W / 2 + MIC_PIN_FROM_EDGE - 0.32, top - MIC_POCKET_DEPTH - 6])
            cube([0.64, 0.64, 6]);
}

// ------------------------------------------------------------------------
// Camera standoffs on a light frame (prints flat, standoffs up)
// ------------------------------------------------------------------------
CAM_HOLE_DY = CAM_HOLES_FROM_TOP[1] - CAM_HOLES_FROM_TOP[0];   // 12.5

module camera_test() {
    pts = [for (sx = [-1, 1], sy = [-1, 1]) [sx * CAM_HOLE_DX / 2, sy * CAM_HOLE_DY / 2]];
    difference() {
        union() {
            // open rectangle through the 4 hole centres
            difference() {
                translate([-CAM_HOLE_DX / 2 - FRAME_W / 2, -CAM_HOLE_DY / 2 - FRAME_W / 2, 0])
                    cube([CAM_HOLE_DX + FRAME_W, CAM_HOLE_DY + FRAME_W, FRAME_T]);
                translate([-CAM_HOLE_DX / 2 + FRAME_W / 2, -CAM_HOLE_DY / 2 + FRAME_W / 2, -eps])
                    cube([CAM_HOLE_DX - FRAME_W, CAM_HOLE_DY - FRAME_W, FRAME_T + 2 * eps]);
            }
            for (p = pts) translate([p[0], p[1], 0]) cylinder(d = STANDOFF_D, h = FRAME_T + STANDOFF_L);
        }
        for (p = pts) translate([p[0], p[1], -eps]) cylinder(d = PILOT_D, h = FRAME_T + STANDOFF_L + 2 * eps);
    }
}

// Board outline, for the preview only (% = not exported). Hole row nearer the top edge is at +y.
module camera_ghost() {
    translate([-CAM_W / 2, CAM_HOLE_DY / 2 + CAM_HOLES_FROM_TOP[0] - CAM_H, FRAME_T + STANDOFF_L])
        %cube([CAM_W, CAM_H, 1]);
}

if (PART == "mic") mic_test();
if (PART == "camera") camera_test();
if (PART == "all") {
    translate([-18, 0, 0]) { mic_test(); mic_ghost(); }
    translate([18, 0, 0]) { camera_test(); camera_ghost(); }
}
