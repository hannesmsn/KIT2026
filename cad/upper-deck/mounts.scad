// Fit-tested mounts for the SEN0487 mic and the Joy-IT camera, and the press-fit pegs for the Pi and Feather.
// Shared by
//   cad/deck-mount-tests/deck_mounts.scad   (the small test pieces)
//   cad/upper-deck/upper_deck.scad          (the deck)
// so a fit changed here changes both. Nothing is built at top level: `include` this file.
//
// Fit test results (2026-12-05): mic pocket, open pin side and camera peg pattern good; mic screw holes were
// 2.5 mm and just too loose, now 2.2 mm.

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
// Hole size is not dimensioned (drawn about 3.6 mm). Self-tapping screws into the plastic.
MIC_SCREW_PILOT = 2.2;       // fit test: 2.5 was just too loose for the team's screws
MIC_SCREW_DEPTH = 7.0;
// Holder
MIC_POST_L = 21.6;           // outside, along the board
MIC_POST_BACK = 1.75;        // wall behind the board's far long side
MIC_FIT = 0.2;               // pocket clearance per side
MIC_POCKET_DEPTH = MIC_PCB_T;   // board top flush with the holder top
LEDGE = 1.2;                 // ledge under the board's far long side and short ends
MIC_BOSS_D = 4.6;            // block under each screw hole; keeps clear of the 7.6 mm header

/* [Camera: Joy-IT RB-CAMERA-JT-V2-120] */
// Board, from the team's drawing (2026-12-05): 25 x 24 mm, 6 holes of 2 mm. The 4 corner holes are 21 mm apart
// across and 13.5 mm apart vertically, the top pair 2 mm below the top edge. The 2 inner holes (18 mm apart,
// about 8.6 mm below the top) are not used. Lens block 6.5 x 6.5 mm, centred, 5.5 to 12 mm below the top edge.
CAM_W = 25.0;
CAM_H = 24.0;
CAM_PCB_T = 1.0;             // ESTIMATE: Pi camera boards are 1.0 mm
CAM_HOLE = 2.0;
CAM_HOLE_DX = 21.0;
CAM_HOLE_DY = 13.5;
CAM_HOLE_FROM_TOP = 2.0;
CAM_LENS_FROM_TOP = 8.75;    // lens centre below the top edge (lens block 5.5 to 12)
// Press fit: a peg at each corner goes into a corner hole
PEG_D = 2.1;                 // 0.1 over the hole: press fit. Too tight: 2.05; too loose: 2.15
PEG_H = CAM_PCB_T + 0.6;     // pokes 0.6 mm out of the board
PEG_CHAMFER = 0.3;           // lead-in at the tip
STANDOFF_D = 4.5;            // round pad at each corner, gives the peg a solid base
STANDOFF_L = 0.0;            // no offset: the board sits right on the frame (was 4 mm)
FRAME_T = 1.6;               // flat test frame thickness
FRAME_W = 2.4;               // frame bar width

/* [Pi 4 and Feather: press-fit pegs] */
// Each standoff ends in a peg that goes up through the board's mounting hole, like the camera pegs.
// Raspberry Pi 4, official mechanical drawing: 4 holes of 2.7 mm on 58 x 49 mm, each in a 6 mm pad kept free of
// parts. PCB 1.4 mm (typical; not on the drawing).
PI_HOLE = 2.7;
PI_PCB_T = 1.4;
PI_PAD_D = 6.0;              // standoff diameter = the board's free pad
PI_PEG_D = 2.8;              // 0.1 over the hole, as the camera pegs. Pick from the peg test piece (2.7 / 2.8 / 2.9)
// Adafruit Feather: "0.1 inch holes at each corner" (Adafruit's Feather spec), so 2.54 mm. PCB 1.6 mm (assumed).
FEA_HOLE = 2.54;
FEA_PCB_T = 1.6;
FEA_PAD_D = 5.0;
FEA_PEG_D = 2.65;            // 0.1 over. Pick from the peg test piece (2.55 / 2.65 / 2.75)
BOARD_PEG_POKE = 0.8;        // peg tip above the board's top face
BOARD_PEG_CHAMFER = 0.4;     // lead-in at the tip

$fn = 64;
eps = 0.01;

// ------------------------------------------------------------------------
// Mic holder: board pocket on top, pin side (-y, a long side) fully open, the board held by 2 screws next to
// the pins and resting on a ledge along the other three sides. z = 0 at its bottom, board top at z = top.
// The screw blocks run from block_z0 up to the board (block_z0 = 0: full height, as in the test piece).
// ------------------------------------------------------------------------
module mic_holder(top, block_z0 = 0) {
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
                translate([sx > 0 ? boss_x0 : -px + LEDGE - eps, -py, block_z0])
                    cube([px - LEDGE - boss_x0 + eps, hole_y + MIC_BOSS_D / 2 + py, top - MIC_POCKET_DEPTH - block_z0]);
        }
        // self-tapping pilots
        for (sx = [-1, 1])
            translate([sx * MIC_HOLE_DX / 2, hole_y, top - MIC_POCKET_DEPTH - MIC_SCREW_DEPTH])
                cylinder(d = MIC_SCREW_PILOT, h = MIC_SCREW_DEPTH + 1);
    }
    assert(boss_x0 > header_x + 0.2, "screw blocks hit the pin header");
}

// Mic board and pins (for previews), board top at z = top
module mic_board(top) {
    translate([-MIC_L / 2, -MIC_W / 2, top - MIC_POCKET_DEPTH]) cube([MIC_L, MIC_W, MIC_PCB_T]);
    for (i = [0 : MIC_PINS - 1])
        translate([(i - (MIC_PINS - 1) / 2) * MIC_PIN_PITCH - 0.32, -MIC_W / 2 + MIC_PIN_FROM_EDGE - 0.32, top - MIC_POCKET_DEPTH - 6])
            cube([0.64, 0.64, 6]);
}

// ------------------------------------------------------------------------
// Camera: light frame through the 4 corner holes, a press-fit peg at each corner. Lies flat with the frame
// on z = 0..t and the pegs pointing up (+z); the hole rectangle is centred on x = y = 0, top edge at +y.
// ------------------------------------------------------------------------
// Press-fit peg: d wide, h tall, chamfered tip; base at z = 0
module press_peg(d, h, chamfer) {
    cylinder(d = d, h = h - chamfer + eps);
    translate([0, 0, h - chamfer])
        cylinder(d1 = d, d2 = d - 2 * chamfer, h = chamfer);
}

module peg() press_peg(PEG_D, PEG_H, PEG_CHAMFER);

module camera_frame(t = FRAME_T) {
    pts = [for (sx = [-1, 1], sy = [-1, 1]) [sx * CAM_HOLE_DX / 2, sy * CAM_HOLE_DY / 2]];
    // open rectangle through the 4 hole centres
    difference() {
        translate([-CAM_HOLE_DX / 2 - FRAME_W / 2, -CAM_HOLE_DY / 2 - FRAME_W / 2, 0])
            cube([CAM_HOLE_DX + FRAME_W, CAM_HOLE_DY + FRAME_W, t]);
        translate([-CAM_HOLE_DX / 2 + FRAME_W / 2, -CAM_HOLE_DY / 2 + FRAME_W / 2, -eps])
            cube([CAM_HOLE_DX - FRAME_W, CAM_HOLE_DY - FRAME_W, t + 2 * eps]);
    }
    for (p = pts) translate([p[0], p[1], 0]) {
        cylinder(d = STANDOFF_D, h = t + STANDOFF_L);
        translate([0, 0, t + STANDOFF_L - eps]) peg();
    }
}

// Camera board with its holes, lens block and ribbon connector (for previews and clash checks), in the same
// frame as camera_frame(): board back face on z = z0, components toward +z. `hole` widens the holes for
// clash checks (the pegs are a press fit, so they overlap a true-size hole on purpose).
module camera_board(z0, hole = CAM_HOLE) {
    y_top = CAM_HOLE_DY / 2 + CAM_HOLE_FROM_TOP;
    translate([0, 0, z0]) difference() {
        translate([-CAM_W / 2, y_top - CAM_H, 0]) cube([CAM_W, CAM_H, CAM_PCB_T]);
        for (sx = [-1, 1], sy = [-1, 1])
            translate([sx * CAM_HOLE_DX / 2, sy * CAM_HOLE_DY / 2, -1]) cylinder(d = hole, h = 3);
    }
    translate([-3.25, y_top - 12.0, z0 + CAM_PCB_T]) cube([6.5, 6.5, 4]);                  // lens block
    translate([-10.95, y_top - 22.8, z0 + CAM_PCB_T]) cube([21.9, 5.5, 2.5]);              // ribbon connector
}

// ------------------------------------------------------------------------
// Board standoff: round post h tall (base at z = 0) with a press-fit peg on top for a board pcb_t thick
// ------------------------------------------------------------------------
module board_standoff(pad_d, h, peg_d, pcb_t) {
    cylinder(d = pad_d, h = h);
    translate([0, 0, h - eps]) press_peg(peg_d, pcb_t + BOARD_PEG_POKE + eps, BOARD_PEG_CHAMFER);
}
