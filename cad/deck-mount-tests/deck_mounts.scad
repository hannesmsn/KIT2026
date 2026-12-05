// Fit-test pieces for the mic and camera mounts and the Pi / Feather pegs. The geometry itself lives in ../upper-deck/mounts.scad,
// which the upper deck uses too, so a fit tested here is the fit the deck gets.
//
//   PART = "mic"     one short mic post: pocket, 2 screw holes, the pin side (a long side) fully open
//   PART = "camera"  thin open frame with press-fit pegs for the board's corner holes, printed flat
//   PART = "pegs"    6 standoffs with press-fit pegs of 3 sizes each for the Pi 4 (short) and the Feather (tall)
//
// Render:  openscad -o mic_test.stl    -D 'PART="mic"'    deck_mounts.scad
//          openscad -o camera_test.stl -D 'PART="camera"' deck_mounts.scad
//          openscad -o peg_test.stl    -D 'PART="pegs"'   deck_mounts.scad

include <../upper-deck/mounts.scad>

/* [What to build] */
PART = "all";                // [mic, camera, pegs, all]

/* [Test piece] */
MIC_TEST_H = 10.0;           // post height (deck post: see upper_deck.scad); pins hang about 6 mm under the board

/* [Peg test: Pi 4 and Feather] */
// The deck uses the middle size of each (PI_PEG_D, FEA_PEG_D in mounts.scad)
PEG_TEST_PI = [PI_PEG_D - 0.1, PI_PEG_D, PI_PEG_D + 0.1];      // 2.7 / 2.8 / 2.9 for the 2.7 mm holes
PEG_TEST_FEA = [FEA_PEG_D - 0.1, FEA_PEG_D, FEA_PEG_D + 0.1];  // 2.55 / 2.65 / 2.75 for the 2.54 mm holes
PEG_TEST_PI_H = 4.0;         // standoff heights; the Feather's are as tall as on the deck, so pins soldered
PEG_TEST_FEA_H = 7.0;        // pointing down clear the base
PEG_TEST_STEP = 8.0;         // pegs on a diagonal: a board pushed onto one by a corner hole clears the others
PEG_TEST_T = 1.6;

module mic_test() mic_holder(MIC_TEST_H);
module camera_test() camera_frame(FRAME_T);

module peg_test() {
    ds = concat(PEG_TEST_PI, PEG_TEST_FEA);
    n = len(ds);
    pos = [for (i = [0 : n - 1]) [i * PEG_TEST_STEP, -i * PEG_TEST_STEP]];
    lab = [-5.5, -5.5];                          // label beside each peg, away from the board
    difference() {
        linear_extrude(PEG_TEST_T) hull() for (p = pos) { translate(p) circle(d = 7); translate(p + lab) circle(d = 7); }
        for (i = [0 : n - 1]) translate([pos[i][0] + lab[0], pos[i][1] + lab[1], PEG_TEST_T - 0.6])
            linear_extrude(0.6 + eps) text(str(ds[i]), size = 2.4, halign = "center", valign = "center",
                                           font = "Liberation Sans:style=Bold");
    }
    for (i = [0 : n - 1]) translate([pos[i][0], pos[i][1], PEG_TEST_T - eps])
        if (i < len(PEG_TEST_PI)) board_standoff(PI_PAD_D, PEG_TEST_PI_H, ds[i], PI_PCB_T);
        else board_standoff(FEA_PAD_D, PEG_TEST_FEA_H, ds[i], FEA_PCB_T);
}

if (PART == "mic") mic_test();
if (PART == "camera") camera_test();
if (PART == "pegs") peg_test();
if (PART == "all") {
    translate([-18, 0, 0]) { mic_test(); %mic_board(MIC_TEST_H); }
    translate([18, 0, 0]) { camera_test(); %camera_board(FRAME_T + STANDOFF_L); }
    translate([40, 22, 0]) peg_test();
}
