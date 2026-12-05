# Speech to text: `transcriber.py` + whisper.cpp

Whisper runs on the Jetson's GPU and turns speech into text with timestamps. The timestamps use the same clock as the servo tracker and the camera receiver (`time.monotonic_ns()` on the Jetson), so a sentence can be matched to a bearing.

```
audio ──► transcriber.py ──────────────► whisper-server ──► text + timestamps
          cuts utterances (energy VAD),   whisper.cpp, CUDA,     web page :8081, SSE,
          resamples to 16 kHz,            model kept loaded      transcripts.jsonl,
          stamps them                     on the GPU             Python callback
```

Two systemd services on the Jetson, both enabled at boot:

| Service | What it does |
|---|---|
| `kit2026-whisper-server` | whisper.cpp's `whisper-server` on `127.0.0.1:8178`. Holds `ggml-small.bin` (multilingual, English and German) on the GPU. |
| `kit2026-transcriber` | Takes audio on tcp `:5700`, sends each utterance to the server and serves the results at **http://192.168.55.1:8081/**. |

## Try it

1. Open http://192.168.55.1:8081/ on the laptop.
2. Run `python software/whisper/laptop_mic.py` (needs ffmpeg) to stream the laptop microphone to the Jetson.
3. Speak. A grey line appears while you talk (a partial guess, updated every second). It's replaced by the final text about half a second after you stop. The bar at the top shows the input level, and the yellow mark is the speech threshold.

`python laptop_mic.py --list` shows the microphones and `--device "…"` picks one.

## Results

| Where | What |
|---|---|
| `http://192.168.55.1:8081/events` | Server-Sent Events, one JSON object per partial and final result |
| `/transcripts.json` | the last 200 final results |
| `/stats.json` | input level, noise floor, threshold, inference time, errors |
| `POST /control` | `{"language": "de"}`, `{"snr_db": 14}`, `{"prompt": "KIT, Jetson"}` |
| `~/kit2026/whisper/transcripts.jsonl` | every final result, one per line |

Each result looks like this:

```json
{"type": "final", "utt": 12, "text": "Ask what you can do for your country.",
 "t_start_ns": 81234567890123, "t_end_ns": 81236587890123, "language": "en",
 "segments": [{"t_start_ns": ..., "t_end_ns": ..., "text": "...", "no_speech_prob": 0.01, "avg_logprob": -0.21}],
 "audio_s": 2.4, "infer_ms": 310, "wall_time": 1796471234.5}
```

- **`type`:** `partial` means the utterance is still going on. The `final` with the same `utt` replaces it. A final with empty `text` means "nothing usable was said"; drop the partials for it.
- **Times:**
  - `t_start_ns` and `t_end_ns` are Jetson `monotonic_ns`, taken from Whisper's segment times within the utterance. These are accurate to about ±0.1–0.2 s; Whisper's word timing is the limit.
  - The utterance cut itself is stamped to 0.1 ms. This was checked against known onsets at 16, 44.1 and 48 kHz input.
  - With tcp input, the stamp is the time the audio arrived, so it includes network and buffer delay. ffmpeg on the laptop adds roughly 50–100 ms.

## The Feather mics

The direction-finding service on the Jetson (`kit2026-doa`, see `software/mics/README.md`) sends mic A0 to `tcp:5701` at 48 kHz. Its results show up on the same page, labelled "mics". The transcriber service listens on both ports: `--input tcp:5700 --input tcp:5701@48000`.

## Feeding it from other code

```python
import sys; sys.path.insert(0, "/home/tim/kit2026/whisper")
from transcriber import Transcriber

tr = Transcriber(on_result=print, language="en")   # uses the running whisper-server
tr.feed(samples, t_ns=t_first_sample_ns, rate=48000)  # call per block, any rate
tr.close()
```

- **Samples:** `int16`, `int32`, float in −1..1, or `uint16` 12-bit ADC counts centred on 2048. DC offset is removed, and quiet input is scaled up before Whisper sees it.
- **Timing:** `t_ns` is the time of the block's first sample. With good stamps, the result times are as good as the input stamps. A jump of more than 0.25 s is treated as a gap: the open utterance is closed and timing restarts.
- **Mic:** use one mic channel (mic 1). Whisper needs mono.
- **Service:** if the transcriber service is running too, either stop it or give your process its own copy. Both can share the one whisper-server; it handles one request at a time.

Other inputs, for testing on the Jetson:

```
python3 transcriber.py --input wav:clip.wav           # a recording, in real time (--fast: at once)
python3 transcriber.py --input alsa:plughw:1,0        # a USB microphone on the Jetson
python3 transcriber.py --http-port 8082 ...           # alongside the running service
```

## Tuning

| Knob | Default | When to change |
|---|---|---|
| model | `ggml-small.bin` (multilingual) | Change the service's `-m` to `models/ggml-base.en.bin` (English only, about 3× faster) if the GPU is busy with YOLO. |
| `--language` | `en` | `de`, or `auto` (slower and sometimes wrong on short phrases). It can also be switched on the web page. |
| `--snr-db` | 10 | Raise in a loud hall if noise keeps starting utterances; lower if quiet speech is missed. |
| `--max-utterance` | 12 s | Longer speech is cut here. Whisper can take up to 30 s. |
| `--prompt` | none | Names and jargon Whisper should spell right ("KIT2026, Jetson, Orin"). |
| `--no-partials` | off | Saves GPU time: each partial is one more Whisper run. |

**Hallucinations:** Whisper tends to "hear" phrases like *"Thank you."* or *"Untertitel im Auftrag des ZDF"* in noise. Two filters handle this:
- low-confidence segments are dropped (`avg_logprob < −1`, or a high `no_speech_prob`);
- a list of known filler phrases is dropped when the decoder wasn't sure.

whisper.cpp's own Silero VAD is loaded but **off** by default (`--server-vad` turns it on). On the JFK test clip in v1.9.6 it:
- dropped "ask not";
- lost case and punctuation;
- shifted the segment times;
- took 1.7× longer.

| Measured on the Jetson (small, GPU) | |
|---|---|
| 11 s sentence | 0.8–1.2 s to transcribe |
| 6 s utterance | 0.94 s (about 6× faster than real time) |
| model in GPU memory | 487 MB |

## Install / update

From the laptop, with `ssh jetson` working:

```
bash software/whisper/deploy.sh          # everything (first time: ~15 min build)
bash software/whisper/deploy.sh code     # only transcriber.py + restart
```

The Jetson has no internet, so `deploy.sh` does the following:
1. Downloads the whisper.cpp source (pinned **v1.9.6**) and the models into `software/whisper/downloads/` on the laptop. This folder is git-ignored, about 640 MB.
2. Copies them to `~/kit2026/whisper/`.
3. Sets the Jetson's clock.
4. Opens a reverse SOCKS tunnel (`ssh -R 1080`) so apt on the Jetson can install `cmake`, `nvcc` and the cuBLAS headers through the laptop.
5. Runs `install_jetson.sh`. This builds whisper.cpp with `-DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=87` and installs the two services.

Logs: `journalctl -u kit2026-whisper-server -u kit2026-transcriber -f`.

**Memory:** the 8 GB is shared by CPU and GPU. Whisper small takes about 1 GB on top of the camera receiver and YOLO.
