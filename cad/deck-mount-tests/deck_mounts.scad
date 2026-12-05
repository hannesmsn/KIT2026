// Fit-test pieces for the mic and camera mounts. The geometry itself lives in ../upper-deck/mounts.scad,
// which the upper deck uses too, so a fit tested here is the fit the deck gets.
//
//   PART = "mic"     one short mic post: pocket, 2 screw holes, the pin side (a long side) fully open
//   PART = "camera"  thin open frame with press-fit pegs for the board's corner holes, printed flat
//
// Render:  openscad -o mic_test.stl    -D 'PART="mic"'    deck_mounts.scad
//          openscad -o camera_test.stl -D 'PART="camera"' deck_mounts.scad

include <../upper-deck/mounts.scad>

/* [What to build] */
PART = "all";                // [mic, camera, all]

/* [Test piece] */
MIC_TEST_H = 10.0;           // post height (deck post: see upper_deck.scad); pins hang about 6 mm under the board

module mic_test() mic_holder(MIC_TEST_H);
module camera_test() camera_frame(FRAME_T);

if (PART == "mic") mic_test();
if (PART == "camera") camera_test();
if (PART == "all") {
    translate([-18, 0, 0]) { mic_test(); %mic_board(MIC_TEST_H); }
    translate([18, 0, 0]) { camera_test(); %camera_board(FRAME_T + STANDOFF_L); }
}
