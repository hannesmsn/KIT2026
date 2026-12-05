# Pi ↔ Jetson communication

The Raspberry Pi streams its camera to the Jetson over the Jetson's Wi-Fi hotspot. The Jetson decodes the stream and runs YOLO object detection on its GPU. It sends the video and the detections to the laptop over USB-C.

```
camera ─► Pi: rpicam-vid (hardware H.264) ─► camera_sender.py ══Wi-Fi══► Jetson: camera_receiver.py
                                             10.42.0.71                 10.42.0.1:5600
                                                                          │ decode (GStreamer)
                                                                          ├─► YOLO26n on the GPU (TensorRT FP16)
                                                                          ├─► BGR numpy frames (Python API)
                                                       laptop ◄═USB-C═════├─► :8080 browser view + boxes, detections, sound heatmap
                                                    192.168.55.100        └─► :8554 raw H.264 relay
                       tools/doa_live.py --map-to ═udp :5900═► sound_overlay.py ─┘
```

| File | Runs on | What it does |
|---|---|---|
| `protocol.py` | both | Message framing, clock sync, rate meters. Standard library only. |
| `pi/camera_sender.py` | Pi (`~/kit2026`) | Starts `rpicam-vid`, cuts the stream into frames, sends them with timestamps, answers pings, applies control commands. |
| `jetson/camera_receiver.py` | Jetson (`~/kit2026`) | Accepts the Pi and decodes frames. Feeds the detector. Serves the browser view, the detections and the H.264 relay. |
| `jetson/detector.py` | Jetson (`~/kit2026`) | YOLO with TensorRT. Builds the GPU engine from the ONNX on first use and decodes the boxes. No PyTorch or OpenCV needed. |
| `jetson/sound_overlay.py` | Jetson (`~/kit2026`) | Turns the mics' direction data into a heatmap over the picture (see [Sound heatmap](#sound-heatmap-over-the-picture)). `python3 sound_overlay.py` prints the camera model's view angles. |
| `systemd/*.service` | both | `kit2026-camera-sender` / `kit2026-camera-receiver`, enabled at boot, restart on failure. |
| `deploy.sh` | laptop (Git Bash) | Copies the files over `ssh pi` / `ssh jetson` and restarts the services. |

## Watching the stream on the laptop

With the Jetson on USB-C:

- **Browser:** <http://192.168.55.1:8080/> shows the live view with YOLO boxes drawn over it, a status line in the header (camera, detector, mics, speech), one line saying where the loudest sound comes from ("Sound from the person (11° left)", "Sound from behind"), the transcript, the detections and, folded away, link stats. Checkboxes under the video turn the heatmap, the 360° strip, the boxes and the speech bubbles on and off, and **People only** keeps just the person detections (boxes, list and the sound source); the page remembers them, and `/?people` opens it in that mode. The view is 1280 px MJPEG, about 16 Mbit/s over USB. `/snapshot.jpg` gives a single frame, and `/stats.json` the numbers.
- **Full quality, no re-encode:**
  ```
  ffplay -fflags nobuffer -flags low_delay -framedrop -f h264 tcp://192.168.55.1:8554
  ```

## Sound heatmap over the picture

The browser view draws where sounds come from on top of the video:
- a **heatmap**: a band at each sound's bearing;
- a **360° strip** under the picture (behind, left, front, right, behind), covering all around the deck, with the picture's edges marked;
- a dashed line for each sound onset (clap, knock, a word's start);
- a **thick white box** around the YOLO detection under the hottest part of the heatmap, labelled "– sound" (also in the detections list);
- a **speech bubble** with Whisper's text on the person who is talking.
  - The text comes from the deck mics only (transcriber input `tcp:5701`), not the laptop mic. Partial text is grey italics; the final text stays 6 s.
  - The speaker is the person box that was last marked "sound source". The page keeps following that box from frame to frame while they talk, since the heat dips between words. It drops them 6 s after their box was last hot, or as soon as their box is out of view for 1 s.
  - The receiver relays the transcriber's events (`http://127.0.0.1:8081/events`) as `/speech` on its own port, because some browsers block a page from reading another port (`--speech-url`, `--speech-source`).

**Where the data comes from:**
- `tools/doa_live.py --map-to HOST:5900` sends each mic pair's correlation over UDP, 25 times a second, plus one message per sound onset.
- On the Jetson, the `kit2026-doa` service does this from the Pi's mic stream (`software/mics`).
- From a laptop with the Feather on USB: `python3 tools/doa_live.py --map-to 192.168.55.1:5900`.
- To try it without mics: `python3 tools/doa_live.py --replay FILE.wav --map-to 192.168.55.1:5900` plays a recording to the overlay in real time.

**Method** (`jetson/sound_overlay.py`, SRP-PHAT):
- For each cell of an 80 × 60 grid over the picture, it puts a source 1.5 m (`--sound-range`) along the cell's ray out of the camera.
- It computes when that sound would reach each mic and looks up the three pair correlations at those time differences.
- The mean is the cell's power. It is smoothed over 0.6 s, sharpened (squared) and scaled to the loudest point all around.
- Each frame is weighted by how far the sound is above the noise floor, so silence fades out within about 2 s.
- The geometry comes with every message, so `doa_live --mics` / `--radius` need no change here.

**Geometry** (from `cad/upper-deck/upper_deck.scad`):

| | |
|---|---|
| Mics | r = 150.2 mm at 90°, 210°, 330°, MEMS 40 mm above the deck's underside |
| Camera | Joy-IT RB-CAMERA-JT-V2-120: IMX219, 1.79 mm lens, 120° diagonal (datasheet) |
| Lens on the board | Centre of the 6.5 mm lens block: on the board's centre line, 8.75 mm below the top edge. That is also the centre of the 4 mounting holes, so the board mounted upside down puts the lens in the same place. |
| Lens on the deck | On the rotation axis, 26 mm above the underside, optical centre about 6.5 mm in front of the axis; pitched up 8° |
| View | About 97° across (bearings 318° to 222°) and 78° high (47° above to 31° below the horizon). Model: pinhole + one radial term (k1 = −0.07), from the datasheet; not calibrated yet |

**Limits:**
- **Height:** the mics lie in one horizontal plane, so the heatmap shows the bearing well (about 2°) but hardly the height. A sound above the mic plane and its mirror image below give the same time differences. Each sound is a vertical band, not a spot; the YOLO box says which object it is.
- **Calibration:** errors toward the picture edges can reach a few degrees until the lens is calibrated. Override the model with `--camera camera.json`: keys from `CAMERA` in `sound_overlay.py`, plus `fx`, `fy`, `cx`, `cy` as fractions of the picture's width and height.
- **Brightness tuning:** scaling (`ref`) and smoothing are tuned on simulated sounds and the 7 cm clap recording. Check them in a real room.

**Tested on simulated sources with the deck geometry:** the band lands within 0.01 of the picture width of the true position, at bearings 222° to 318° and heights −15° to +25°. A synthetic recording played through the real Jetson service and page: a talker moving 320° → 220° and claps at 250°. Cost: about 10 % of one core on the Jetson.

Raw data: `/speech` (the deck mics' transcripts, server-sent events), `/sound` (server-sent events, about 12 per second) and `/sound.json`:
- `map` (w × h) and `ring` (360, one per degree): base64 bytes, 0–255;
- `fov`: the picture's left / right edge in degrees;
- `peak_deg`: the loudest bearing;
- `hits`: recent onsets, each with `deg` and `u` (0–1 across the picture, null if outside it).

## YOLO detections

The service loads `~/kit2026/models/yolo26s.onnx` on the Jetson (set with `--model` in `systemd/kit2026-camera-receiver.service`); without `--model` the receiver falls back to `yolo26n.onnx`. `--conf` sets the confidence threshold.
- **Why `s`:** since 2026-12-05 the service runs YOLO26s instead of YOLO26n: more accurate, slower per frame. Both ONNX files and their engines stay in `~/kit2026/models/`, so switching back is just the `--model` path.
- **First start:** it builds a TensorRT FP16 engine, which takes several minutes. The engine is cached next to the ONNX file as `*.trt10.3.0.fp16.engine`.
- **While running:** the detector always works on the newest frame. It never queues, so detections never lag behind the video.

**Results go to the laptop as JSON**, one object per inference:

```
curl -N http://192.168.55.1:8080/detections        # server-sent events, live
curl http://192.168.55.1:8080/detections.json      # the latest result
```
```json
{"seq": 1234, "pi_ns": 1234567890, "capture_to_result_ms": 61.2, "infer_ms": 9.8,
 "frame": [1640, 1232],
 "detections": [{"cls": 0, "name": "person", "conf": 0.91, "box": [0.12, 0.30, 0.41, 0.98]}]}
```

`box` is x1, y1, x2, y2 as fractions of the camera frame. `capture_to_result_ms` runs from the Pi's capture to the result, on the Jetson's clock.

**Making the model** (on the laptop, which has internet):
```
uv run --python 3.12 --with ultralytics --with onnx --with onnxslim --with torch   --extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match   yolo export model=yolo26n.pt format=onnx imgsz=640 opset=17
scp yolo26n.onnx jetson:kit2026/models/
```
Any Ultralytics detection model works: end-to-end ones like YOLO26, or YOLO11/YOLOv8, which get NMS in `detector.py`. Larger models (`yolo26s` …) are more accurate but slower.

**Software on the Jetson:** TensorRT 10.3 and the CUDA runtime were installed from NVIDIA's JetPack apt repository: `nvidia-tensorrt`, `python3-libnvinfer`, `cuda-cudart-12-6`, `nvidia-l4t-dla-compiler`, `libcudla-12-6`. The Jetson has no internet of its own, so the laptop lent it its connection through SSH:
```
ssh -N -R 127.0.0.1:1080 jetson          # on the laptop, keep open
P=socks5h://127.0.0.1:1080; sudo apt-get -o Acquire::http::Proxy=$P -o Acquire::https::Proxy=$P install ...
```

## Protocol

One TCP connection, opened by the Pi to `10.42.0.1:5600`. Each message has a 24-byte header:

- magic `K6`, version, type, flags;
- a per-type sequence number;
- the sender's `CLOCK_MONOTONIC` timestamp in ns;
- the payload length.

The field layout is in `protocol.py`.

| Type | Direction | Payload |
|---|---|---|
| `HELLO` | both, first | JSON: role, resolution, fps, bitrate |
| `VIDEO_H264` | Pi → Jetson | one H.264 frame (Annex-B). The timestamp is when the encoder delivered it on the Pi. The `KEYFRAME` flag is set on IDR frames. |
| `PING` / `PONG` | Jetson → Pi → Jetson | every second. Gives the Wi-Fi RTT and the Pi→Jetson clock offset, without chrony. |
| `STATUS` | Pi → Jetson | JSON every 2 s: capture/send fps, drops, CPU temperature, settings |
| `CONTROL` | Jetson → Pi | JSON command, e.g. `{"cmd":"set","bitrate":3000000}`. Also takes `width`, `height`, `fps`, `intra`, and `{"cmd":"restart"}`. |
| `AUDIO` | Pi → Jetson | reserved for the Feather mic blocks |

**Live behaviour:**
- If the Wi-Fi can't keep up, the Pi flushes its queue and resumes at the next keyframe, so latency never builds up. Gaps in the sequence numbers show up as "lost in transit".
- Either side reconnects on its own.
- A newer Pi connection replaces the old one.

**Changing settings from the laptop:**
```
curl -X POST -d '{"cmd":"set","bitrate":3000000}' http://192.168.55.1:8080/control
```

## Using the frames on the Jetson

The service runs with `--no-bgr`, because nothing uses the BGR frames yet and they cost about one CPU core. The detector gets its own scaled copy, so it isn't affected. Drop the flag in `systemd/kit2026-camera-receiver.service` once processing code needs the frames.

The Pi connects to port 5600, so stop the service first (`sudo systemctl stop kit2026-camera-receiver`) and run your own script in its place:

```python
from camera_receiver import CameraReceiver
from gi.repository import Gst
Gst.init(None)
rx = CameraReceiver()            # listens on 5600 like the service
rx.start()
img, info = rx.wait_frame()      # BGR numpy array (1232×1640×3) and FrameInfo
info.pi_ns, info.jetson_ns       # capture time on the Pi clock, and mapped onto the Jetson clock
```

`rx.add_frame_callback(fn)` calls `fn(img, info)` for every decoded frame.

## Measured (2026-12-04)

At 1640×1232, 30 fps, 6 Mbit/s, Pi 10.42.0.71 → Jetson over 2.4 GHz Wi-Fi. The figures are from a test video; the live camera gives the same 30 fps, ~6 Mbit/s and 0 lost.

- **Pi → Jetson:** 30 fps received, 0 frames lost. Wi-Fi RTT 1–3 ms; capture → Jetson 2–13 ms.
- **Wi-Fi headroom:** 48 Mbit/s of extra TCP throughput while the video was running, with no drops. 6 Mbit/s is about an eighth of the link.
- **Jetson CPU:** about 2.2 of 6 cores (software decode, BGR conversion and the JPEG view).
- **YOLO26n on the GPU (TensorRT FP16), live camera:**
  - 30 detections/s, so every frame is processed;
  - 21–23 ms per inference, including copies and NMS;
  - GPU about 75% busy.
  - Jetson CPU: about 2.3 of 6 cores with the BGR copy off, 3.2 with it on.
  - From capture on the Pi to the result about 100 ms; most of that is decoding, scaling and one frame of parser delay.
- **Jetson → laptop over USB-C:**
  - browser view: 30 fps at 16 Mbit/s
  - H.264 relay: 30 fps at ~6 Mbit/s

## Testing without the camera

```
ssh pi 'sudo systemctl stop kit2026-camera-sender; cd ~/kit2026 && python3 camera_sender.py --source test/test-6mbps.h264'
```

This loops a recorded H.264 file. `~/kit2026/test/` on the Pi has a noisy 6 Mbit/s file and a light test-pattern one. To go back to the camera:

```
ssh pi 'sudo systemctl start kit2026-camera-sender'
```

## Logs

```
ssh pi 'journalctl -u kit2026-camera-sender -f'
ssh jetson 'journalctl -u kit2026-camera-receiver -f'
```

## Notes

- **Camera config:** the Pi's `/boot/firmware/config.txt` loads the Joy-IT IMX219 explicitly: `camera_auto_detect=0` plus `dtoverlay=imx219`, replacing the old LLTS `dtoverlay=ov9281`. The backup is `config.txt.pre-imx219`.
  - The firmware's auto-detect missed this camera.
  - `config.txt` doesn't allow a comment after a setting on the same line.
- **Sensor mode:** the sender asks for the full-field 2×2-binned mode (`--mode 1640:1232:10:P`).
- **Orientation:** on the upper deck the camera board is mounted upside down. The sender turns the picture 180° with `rpicam-vid --rotation 180` (`--rotation`, default 180). The sensor does it by flipping its readout, so it costs nothing.
  - The rotation is in the Pi's hello message, so the sound overlay follows it. With an older sender that doesn't rotate, the overlay turns upside down to match the picture.
  - `/control` takes `{"cmd": "set", "rotation": 0}` at runtime.
- **Timestamps** are taken when the encoder hands over the frame, not the sensor exposure time. With one frame of parser delay this is roughly constant. For the panorama's exact timing, switch the capture to Picamera2 (`SensorTimestamp`), which needs `python3-picamera2` (apt, so the Pi needs internet once).
- **Wall clocks:** the Jetson and the Pi have no clock battery and no internet, so they boot with a wrong date. Their clocks were set from the laptop once (`sudo date -u -s @<epoch>`). apt refuses to update while the date is wrong.
- **Decoding** is in software (`avdec_h264`). The JetPack GStreamer plugins for the hardware decoder (`nvv4l2decoder`) are not installed on this image.
