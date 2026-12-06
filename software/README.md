# Software: what runs on the deck

Three computers, one job each:

- **Feather RP2350** ([`firmware/`](../firmware/)) samples the three mics on one clock.
- **Raspberry Pi 4** (on the turning deck) forwards the mic stream and the camera's H.264 over Wi-Fi, so no cable
  crosses the turning joint.
- **Jetson Orin Nano Super** (on the table) does all the processing: direction finding, people, servo and the web
  pages, with three models side by side on its GPU: YOLO26s (people), OSNet-AIN x1.0 (who is who) and Whisper
  large-v3-turbo (speech). The laptop only opens a browser.

```
 deck (turns)                                         Jetson
 ────────────                                         ──────
 3 mics ─► Feather ─USB─► Pi: pi_forwarder ═Wi-Fi═► doa_live.py ──► sound map ──────────────┐
                                                        │                                    │
                                                        └─► speech ─► transcriber: one      │
                                                              stream per person ─► Whisper   │
                                                                       │                     ▼
 camera ─► Pi: camera_sender ══════════Wi-Fi═════════► camera_receiver: decode, YOLO, people, page :8080
                                                                       │                     │
                                       voice_commands ◄── sentences ───┤                     │
                                       transcript_log ◄────────────────┘                     │
                                                                                             ▼
 servo (fixed base) ◄─UART─ follow_speaker.py ◄────────── who is speaking, where ────────────┘
```

| Folder | Runs on | What it does | Service, page |
|---|---|---|---|
| [`mics/`](mics/) | Pi → Jetson | Forwards the Feather's 3-channel stream; the Jetson runs [`tools/doa_live.py`](../tools/doa_live.py) on it (SRP-PHAT direction finding), sends the sound map to the camera page and speech toward the speaker to Whisper | `kit2026-mic-forwarder` (Pi), `kit2026-doa` |
| [`comms/`](comms/) | Pi → Jetson | Camera stream, YOLO26s on the GPU (TensorRT FP16), and the **camera page**: live picture, sound heatmap, speech bubbles beside each person, transcript, settings | `kit2026-camera-sender` (Pi), `kit2026-camera-receiver`, **:8080** |
| [`whisper/`](whisper/) | Jetson | Speech to text with whisper.cpp (large-v3-turbo, CUDA): utterances with timestamps on the same clock as the servo and the camera, split into one stream per person by where the sound came from (`--route`) | `kit2026-whisper-server`, `kit2026-transcriber`, :8081 |
| [`tracking/`](tracking/) | Jetson | People around the deck: one identity each (OSNet-AIN re-ID + colour, plus position in the room's frame; no faces), and who said each sentence | inside the camera receiver (`--people`, `--people-reid`), :8083 |
| [`servo/`](servo/) | Jetson | STS3215 driver with precisely timestamped angles, and `follow_speaker.py`, which turns the camera to whoever talks | `kit2026-follow-speaker` |
| [`voice/`](voice/) | Jetson | Voice commands with the wake word "Cookie" / "Keksimperium": start/stop meeting, turn, zoom, follow me, … Writes the meeting minutes | `kit2026-voice`, :8084 |
| [`transcript/`](transcript/) | Jetson | Always-on log of every sentence with time and speaker | `kit2026-transcript`, :8085 |
| [`spin/`](spin/) | Jetson | The original plan as one program: spin the deck continuously and build a 360° panorama with the sound over it. Simulated and dry-run only | none, :8082 |

## Getting onto the devices

- `ssh jetson` reaches the Jetson over USB-C (192.168.55.1). Its pages are at `http://192.168.55.1:<port>/`.
- `ssh pi` reaches the Pi through the Jetson's Wi-Fi hotspot. The hotspot password lives in `secrets/hotspot.env`,
  which git ignores.
- Each folder has a `deploy.sh` that copies it to the device and installs its systemd service, e.g.
  `bash software/comms/deploy.sh jetson`.

## Without the hardware

- `python software/comms/page_preview.py --port 8090` serves the camera page on the laptop with simulated data
  (`--people` adds the people layer).
- Self-tests: `python software/servo/follow_speaker.py --selftest`, `python software/voice/voice_commands.py --selftest`,
  `python software/tracking/people_service.py --selftest`. CI runs the first two on every push.
