# CAD options for the mic rig

Each folder is one candidate mechanical design. None has been chosen yet.

| Option | Folder | Idea | Status |
|---|---|---|---|
| 1 | [option1-turntable/](option1-turntable/) | Horizontal platform on a 6" lazy-Susan bearing, turned step by step by the STS3215 servo; 3 mics at 120° on a 70 mm radius; power bank on the hub, Pi 4, Feather and camera on an upper deck above it. Lean prototype: 3 printed parts, skeleton frames | **Current focus** (Version A): first fit-test print, base left out |
| 1b | [option1b-screwless/](option1b-screwless/) | Option 1 with no screws, nuts or bearing: every joint printed (plain bearing, bayonets, snap pins); mics on a 70 mm radius, Feather in the middle | Candidate, may not be used |
| Horn adapter | [servo-horn-adapter/](servo-horn-adapter/) | OpenSCAD fit-test disc (Ø 20 × 3 mm, horn-sized) that screws onto the STS3215 metal horn (4 screws, 10 mm square), plus a screw-size gauge | First print, screw size still a guess |
| Deck mount tests | [deck-mount-tests/](deck-mount-tests/) | OpenSCAD fit tests for option 1's upper deck: one short mic post (screw holes, pin side open) and the camera standoffs on a light frame to check the boards fit before printing the upper deck | First print |
| Setups B–D | [camera-setups/](camera-setups/) | Other ways to aim mics and camera: B panning face (mics + camera face forward on the turntable), C spinning face (acoustic camera, no lazy Susan), D option 1 with one raised mic. Includes a geometry study of what each can map | **Low priority.** Change only when someone asks for it. Not updated for option 1's changes (lean skeleton parts, mics on 70 mm with posts printed onto the upper deck, no base in the print set). `setups.py` imports option 1's `rig.py` and has not been re-run against it |
