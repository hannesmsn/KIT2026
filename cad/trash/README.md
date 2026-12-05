# Trash: options we don't use

Kept for reference only. Nothing here is built, printed or kept up to date.

| Folder / file | What it was |
|---|---|
| [option1b-screwless/](option1b-screwless/) | Option 1 with no screws, nuts or bearing: every joint printed (plain bearing, bayonets, snap pins) |
| [camera-setups/](camera-setups/) | Setups B–D: B panning face, C spinning face (acoustic camera), D option 1 with one raised mic, plus a coverage study |
| [gcode/](gcode/) | Upper-deck slices we don't print: `upper_deck_0.4n_0.2mm_PLA_COREONE_1h26m.bgcode` and `upper_deck_R15.bgcode`. The one we print is `../gcode/upper_deck_0.4n_0.15mm_PLA_COREONEL_3h13m.bgcode` |

The scripts in `option1b-screwless/` and `camera-setups/` import option 1's `rig.py` through
`HERE.parent / "option1-turntable"`. From this folder that path no longer exists, so they will not run without
changing it to `HERE.parent.parent / "option1-turntable"`. Links to `../option1-turntable/` in their READMEs are
broken for the same reason.
