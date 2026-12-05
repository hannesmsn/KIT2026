# Mics → Jetson: direction finding and speech at the same time

The Feather (firmware `firmware/mic_test`) is plugged into the **Pi** over USB. The Pi only forwards the raw 3-mic stream. The **Jetson** does all the processing:

```
Feather ─USB─► Pi: pi_forwarder.py ─Wi-Fi tcp :5800─► Jetson: tools/doa_live.py --source tcp:5800
               (no processing, ~6 % of one core)          ├─ all 3 mics → direction finding (SRP-PHAT)
                                                          ├─ sound map ─udp :5900─► camera receiver: heatmap over the video
                                                          ├─ speech, filtered toward the speaker ─tcp :5701─► transcriber.py → Whisper
                                                          └─ a second talker, while there is one ─tcp :5703─►  (one transcript each)
```

| Device | Service | What it does |
|---|---|---|
| Pi | `kit2026-mic-forwarder` | Sets up the board (rate, clock sync) and forwards its chunks unchanged, with one JSON header line. If the Jetson goes away it stops the board stream; it starts it again on reconnect. |
| Jetson | `kit2026-doa` | `doa_live.py --source tcp:5800 --no-plot --verbose --speech-to 127.0.0.1:5701 --speech2-to 127.0.0.1:5703 --speech-filter 5901 --map-to 127.0.0.1:5900 --tap 5702`. With `--speech-filter`, the audio for Whisper is steered at the speaking person whenever the camera receiver sees one. When a second person talks at the same time, `--speech2-to` sends a second stream steered at them (see `software/comms/README.md`, "Two people at once"). Both streams carry their own timestamps and bearing.

**Which mic Whisper hears** (`--speech-mic closest`, the default):
- It uses the mic nearest the speaker. The bearing comes from the speaking person the camera sees, otherwise from the last sound onset of the last 5 s.
- It changes mic only when another one is at least 20° closer, and the switch crossfades over 21 ms.
- `--speech-mic 0` fixes A0, as before.
- The journal logs each switch, e.g. "speech: mic A1 (speaker at 228 deg)". The tap on tcp :5702 serves the raw 3-mic stream to `software/whisper/record_prompts.py`. Prints a bearing per sound to the journal, sends mic A0 to Whisper and the sound map to the camera view (heatmap at **http://192.168.55.1:8080/**, see `software/comms/README.md`). |
| Jetson | `kit2026-transcriber` | Listens on `:5701` (and `:5703`, the second talker) at 48 kHz for the mics and on `:5700` for `laptop_mic.py`. The text appears at **http://192.168.55.1:8081/**, labelled "mics" or "laptop". |

**Watching it:**
- bearings: `ssh jetson journalctl -u kit2026-doa -f`
- speech: http://192.168.55.1:8081/

**Install or update** from the laptop: `bash software/mics/deploy.sh`. This needs Whisper installed first (`software/whisper/deploy.sh`). It also fetches pyserial for the Pi, which has no internet.

## Measured (2026-12-05)

| | |
|---|---|
| Stream Pi → Jetson | 48 000.75 Hz × 3 channels, about 300 kB/s on the hotspot |
| Sound → bearing printed on the Jetson | median 80 ms, p95 108 ms, max 122 ms. This includes the 40 ms analysis window; direct on the Pi it was about 64 ms. |
| CPU | Pi forwarder ~6 % of one core (direction finding on the Pi used ~90 %); Jetson `doa_live` ~50 % of one core |
| Whisper on mic A0 | transcribes conversation in the room; 12 s of speech in 0.7–1.3 s |

**Notes:**
- **Timestamps:** the Jetson has no direct clock sync with the board. It takes the fastest-arriving chunk of the last ~25 s as having had no delay, so bearing times are late by that minimum Wi-Fi delay (a few ms). The speech audio is stamped when it arrives at the transcriber, which is good to about ±50 ms.
- **Why one mic for speech:** on 30 utterances of German and English room conversation, no merge of the three mics (plain sum, delay-and-sum, direction filter) gave Whisper measurably higher confidence than the closest mic, and the closest mic agreed best with the other versions. See `software/whisper/compare_mics.py`.
- **Next step:** steer the three mics toward the bearing that `doa_live` found (delay-and-sum). This gives about 4.8 dB less noise.
- **Privacy:** speech from the room is transcribed continuously and written to `~/kit2026/whisper/transcripts.jsonl` on the Jetson. Stop it with `sudo systemctl stop kit2026-doa`, which stops the mic audio to Whisper as well.
- **Using the Feather on the laptop again:** stop the forwarder first (`ssh pi sudo systemctl stop kit2026-mic-forwarder`), or unplug the Feather from the Pi. Only one program can own the board.
