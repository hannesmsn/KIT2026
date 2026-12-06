# Recordings

Small sample data that the tools read. Large or personal recordings stay out of git (see `.gitignore`):
`recordings/takes/` (video takes, people on camera) and `recordings/speech/`.

| File | What |
|---|---|
| `doa_claps_quiet_7cm.wav` | 3-channel (A0, A1, A2) clap recording from the first test rig (mics 7 cm from the centre). Replay with `tools/doa_compare.py`; see [tools/README.md](../tools/README.md#old-test-rig-recording) for the labels |
| `level_cal.json` | The deck's mic gain calibration from `tools/dist_map.py --calibrate`, used by `dist_map.py` and `point_map.py` |
| `soundmap_20261205_151859.json` | A saved sound map from `tools/sound_map.py --save` |

3-channel WAVs from `tools/record.py -c 3` and `tools/doa_live.py --record` work with all the direction-finding tools;
the `.json` next to each recording holds the exact sample rate and channel timing.
