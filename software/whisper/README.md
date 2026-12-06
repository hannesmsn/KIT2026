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
| `/raw.json` | the last 300 raw events: every Whisper run with all its segments, kept or why not, and every utterance the VAD dropped |
| `/config` | the settings `POST /control` can change |
| `POST /control` | change settings while running, e.g. `{"language": "de"}`, `{"snr_db": 8}`, `{"hang_ms": 1200}`, `{"hallucinations": "always"}`. The camera page's Settings section uses this and saves the values. |
| `~/kit2026/whisper/transcripts.jsonl` | every final result, one per line |

Each result looks like this:

```json
{"type": "final", "utt": 12, "text": "Ask what you can do for your country.",
 "t_start_ns": 81234567890123, "t_end_ns": 81236587890123, "language": "en",
 "segments": [{"t_start_ns": ..., "t_end_ns": ..., "text": "...", "no_speech_prob": 0.01, "avg_logprob": -0.21}],
 "audio_s": 2.4, "infer_ms": 310, "wall_time": 1796471234.5,
 "source": "tcp:5701", "deg": 268.4}
```

- **Raw events** (`"type": "raw"`) also go out on `/events`. `kind` is `final`, `partial`, `vad_drop` (too little speech, never sent to Whisper) or `error`. Each segment has `kept` and, if it was dropped, `why`. The event also gives the audio's `peak_dbfs` before normalising (0 dBFS means the mic clipped), the detected `language` and `infer_ms`. The camera page lists them under the video.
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
| `--language` | `en` (the service: `auto`) | `de`, `en` or `auto`. The service uses `auto` because the room speaks mostly German: forced to English, Whisper translated German or put out "Thank you." / "Bye." with high confidence. `auto` can be wrong on very short phrases. |
| `--snr-db` | 10 | Raise in a loud hall if noise keeps starting utterances; lower if quiet speech is missed. |
| `--max-utterance` | 12 s | Longest utterance. From 7 s on, a 0.3 s pause already ends it (instead of 0.9 s), so it ends between sentences; speech that reaches 12 s without one is cut at the quietest 100 ms of its last 3 s (a breath or a gap between words), not mid-word. Whisper can take up to 30 s. |
| `--prompt` | none | Names and jargon Whisper should spell right ("KIT2026, Jetson, Orin"). |
| `--no-partials` | off | Saves GPU time: each partial is one more Whisper run. |
| `--partial-s` | 1 s (the service: 1) | Time between partials. |
| `fast_partials` (page setting) | 1 (on) | Partials run with Whisper's window cut to the audio plus 2.5 s (`audio_ctx`) and without the temperature retries. See "Latency" below. |
| `--hallucinations` | `unsure` | `always` drops a whole utterance that is only "Thank you." & co. even when Whisper was confident; `off` keeps them. |

All of these except the model can also be changed live from the camera page (Settings, under the video).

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

### Latency (large-v3-turbo q5_0, Jetson 25 W, 2026-12-06)

Whisper's encoder always works on a 30 s window, so every run takes about 0.9–1 s, even on 2 s of audio. With two speech streams and a partial every 2 s, the GPU was busy all the time and results queued.

| Measured | Before (full window, partials every 2 s) | Now (fast partials every 1 s) |
|---|---|---|
| Whisper run for a partial | 0.9–1.2 s | 0.4 s (median) |
| First text after the speech starts | 3.1–5.2 s (one 9 s) | 1.6–2.8 s for most, up to 7 s when queued |
| Partial: audio end → shown | 1.2 s (median) | 0.6 s |
| Final: audio end → shown | 1.4–6 s | 1.0–2.7 s, one 4.9 s |

Benchmark on chunks of `experiments/room_1549.wav`, with the live transcriber stopped:
- **Full window:** about 0.95 s for 2–8 s of audio.
- **`audio_ctx` = audio + 128 frames:** 0.2–0.4 s for 2–5 s and 0.5–0.8 s for 7–12 s.
- **Quality with the smaller window:** Whisper sometimes doubles a line ("So sieht das bei mir aus." twice) or guesses differently on 2 s clips. With the temperature retries on, it sometimes looped for 2–5 s. That's why only partials, which the final replaces anyway, use the smaller window, and without retries. Finals keep the full window.

## Direction filter

The deck mics' audio can be filtered by direction before Whisper hears it: steered at the speaking person the camera sees, with other directions turned down. It's switched on the camera page (http://192.168.55.1:8080/). Details are in `software/comms/README.md`. The test recordings below keep all three raw mics, so the filter can be compared on and off on the same takes.

## Test recordings (to tune Whisper)

`record_prompts.py` records read-out sentences from all three deck mics, so Whisper settings can be compared on the same audio and scored against the known text:

```
python software/whisper/record_prompts.py          # Jetson on USB-C
```

- **How it works:** it shows one sentence at a time. Press Enter, read it out, press Enter again. A level meter per mic runs while recording. Other keys: `s` skip, `r` redo, `f` free speech (type what you said afterwards), `q` quit.
- **Session details:** each session first asks who is speaking, where they stand (distance, direction) and how loud the room is. Do several sessions from different places: distance and noise change the results most.
- **Source:** the audio comes from `tools/doa_live.py --tap 5702` on the Jetson, part of the `kit2026-doa` service. Direction finding and live Whisper keep running meanwhile.
- **Files:** `recordings/speech/<session>/NN.wav` (3 channels, 48 kHz; `tools/doa_live.py --replay` reads them) plus `manifest.jsonl` with the text, place and levels. `recordings/speech/` is git-ignored because these are voice recordings.

## Which mic signal? (`compare_mics.py`)

`compare_mics.py ROOM.wav` compares mic choices for Whisper on unlabelled 3-mic recordings, on the Jetson against the running server.
- **Versions:** A0, the closest mic, the farthest, the loudest, a plain sum, delay-and-sum, and the direction filter in four settings.
- **Scores:** Whisper's own confidence (mean token log-probability, "no speech" probability), a rough signal-to-noise ratio, and agreement with the other versions' transcripts.
- **Speed:** stop the live services first (`sudo systemctl stop kit2026-camera-receiver kit2026-doa kit2026-transcriber`; start them again afterwards). The versions are built in worker processes while Whisper runs. 6 min of audio with 10 versions takes about 6 min.
- **Language:** detected per version (`--language auto`). Forcing English on the room's German speech scored the language mismatch instead of the audio.

**Result** (2026-12-05, 6 min of room conversation, 30 utterances):
- No version measurably beats the closest mic: every 95% interval of the confidence difference includes zero. The closest mic agrees best with the other versions.
- The direction filters raise the signal-to-noise ratio by 2–4 dB and halve Whisper's "no speech" probability (0.16 → 0.09). The strict ones also drop some words (24 → 21 per utterance), probably other people's.
- So the default is the closest mic, and the filter is an option (camera page).

## Two people at once (next step, `separation_bench.py`)

Goal: two people talk at the same time and each gets their own transcript (and speech bubble).

**Test bench.** `separation_bench.py` mixes two single-speaker 3-mic recordings from different directions. With the real room and the real array, their sum is what the deck would hear if both spoke at once. It then scores each method by:
- **SI-SDR:** each output against that speaker's own recording at the same mic, in dB;
- **word distance (`--asr`):** Whisper on the output against Whisper on the speaker alone (0 = the same words, 1 = nothing in common).

First run, on 30 pairs of utterances from the 6-minute room recording, at least 45° apart and at equal level (10 pairs with Whisper turbo, German):

| Method | SI-SDR improvement | Word distance |
|---|---|---|
| Mix at the closest mic (what runs live) | 0 dB | 0.95 |
| Direction filter (`filter_mic`) | 0 dB | 0.92 |
| Strict direction filter | −0.3 dB | 0.83 |
| Two-speaker spatial mask (`pair_mask`: each bin to the bearing it fits better) | +0.3 to +1.2 dB | 0.88 |
| **Ideal mask** (from the separate recordings; not achievable, the ceiling for masking) | **+9.2 dB** | **0.42** |

- **Spatial cues alone don't separate two voices** with three mics 26 cm apart in this room. The phase differences only tell directions apart below about 660 Hz, and reflections blur them above that.
- **A good mask could get most of the way:** the ideal mask more than halves the word distance.
- **Caveat:** the room recording isn't clean single-speaker audio (others talk in the background), so the references are noisy and the word distances are high even for the ceiling.

**Simulated pairs** (`--sim N`, no recordings needed): `tools/sim_room.py` puts the deck in a room with 0.4 s reverberation. Each take is one source at a random bearing: speech-like by default; `--sim-kinds` adds music, babble, clicks or noise, since the live sound need not be speech. Scores compare methods; they don't predict the deck. Close pairs, 20–40° apart (`--sim 30 --min-sep 20 --max-sep 40`, 20 pairs, SI-SDR improvement):

| Method | 20–40° apart | 45–120° apart |
|---|---|---|
| Direction filter (`filter_mic`) | +0.3 dB | +3.6 dB |
| Sector narrowed to half the way to the other talker (`filter_cap`) | +0.5 dB | (same) |
| Weighing each band between the two talkers too (`filter_pair`, now live) | +1.6 dB | +4.9 dB |
| Two-speaker mask (`pair_mask`) | +2.1 dB | +4.6 dB |
| Ideal mask | +11.3 dB | |

The live filter now does `filter_pair` whenever the sound map shows a second source within 90° of the speaker (see `software/comms/README.md`, direction filter). Simulation is easier than the room: its ideal mask gains more, and no one else talks in the background.

**Done (2026-12-05):** the sound map shows two sources 20–40° apart as two spots much more often: 48–80% of the time against 16–45% in simulation, and never a false second spot with one source (`tools/multi_source_bench.py`, see `software/comms/README.md`). `/sound` lists the separate sources. That is the trigger for the second stream below.

### Live: one transcript per talker (2026-12-05, now off)

> **Off since 2026-12-06:** there is no second-talker detection or second stream; Whisper gets one stream, the speaking person, and the filter no longer weighs it against another nearby source. The settings for it ("Second talker's own transcript", "Two talkers: MVDR", "Filter frame length") are gone from the camera page. To bring it back: `two_talkers` and `pair_deg` in `SoundOverlay`, `--speech2-to 127.0.0.1:5703` in `kit2026-doa.service`, `--input tcp:5703@48000 --pair tcp:5701,tcp:5703` in `kit2026-transcriber.service`.

When the sound map shows a second person talking next to the speaking one, a second stream goes to Whisper, and each person gets their own transcript.

```
camera receiver ──"deg", "second"──► doa_live ──tcp:5701 (first talker)──► transcriber ──► results with
(who talks where)       5 Hz          two filters ──tcp:5703 (second talker)──►  PairJudge       "source", "deg"
```

1. **Who:** the camera receiver names a second talker (`SoundOverlay.talkers`). That is another source on the 360° strip, at least 15° from the speaking person, held for about 0.6 s, and on a person box if it is inside the picture. Each stream keeps its talker until a pause, so sentences don't swap streams. Details are in `software/comms/README.md`, "Two people at once".
2. **Streams:** `doa_live --speech2-to 127.0.0.1:5703` filters the mics toward the second talker, weighed against the first, and the first stream against the second.
   - The second stream starts 3 s back, so the words that made the map show two sources go in too. It stops when the second talker is gone.
   - While both streams run, both filters work harder: each band is weighed more sharply between the two talkers (`--speech-pair-sharp 8`, else 4), and the rest is turned down 30 dB (`--speech-pair-floor`, else the setting, −20 dB).
   - Both streams are stamped (`STAMPED_MAGIC` in `transcriber.py`): each block carries the time its first sample was heard and the bearing it was steered at. So the two transcripts share one clock, and every result has `deg`.
3. **Whisper:** the transcriber decodes both streams on one queue: finals first, by when their voice ended (earliest first), then partials shared evenly. The second stream's input starts from the first one's noise floor.
4. **Copies** (`--pair tcp:5701,tcp:5703`, `PairJudge`): close together, Whisper often hears the louder talker in both streams.
   - Per Whisper segment, words that appear in both streams at the same time stay only in the stream that was louder over them.
   - A copy already published comes again with the same `utt`, either revised (`"revised": "crosstalk"`) or empty (`"retracted": "crosstalk"`).
   - `/stats.json` counts them under `crosstalk`; the raw events list each cut (`"kind": "crosstalk"`).
5. **Page:** results carry `source` (`tcp:5701` or `tcp:5703`) and `deg`. The camera receiver adds `deg_now` (turned with the deck since), and the page puts each text on the person box at that bearing. A revised final replaces its bubble and transcript line, and a retracted one removes them (`software/comms/README.md`, speech bubbles).

It was switched with the camera page setting "Second talker's own transcript" (`two_talkers`), now removed; see the note above.

**Bench** (`two_talker_bench.py`): runs this whole chain in simulated time on two-talker mixes: the map, `talkers()`, both filters, two transcribers and `PairJudge`, against whisper-server. It compares the result with one stream (the system before). Score: the share of each talker's words that end up in a transcript tagged with their bearing, i.e. on their person.
- `--tts DIR`: two synthetic voices (Windows' Zira and Hedda reading `record_prompts.py`'s sentences) placed in `tools/sim_room.py`'s room at known bearings. The first talker is in the picture; the second starts 0.3–1.5 s later, at equal level. Exact references.
- `--room WAV --rows JSONL`: utterance pairs from a room recording; references are Whisper on each alone.

Results (2026-12-05, whisper large-v3-turbo; the Jetson's VAD settings, 7 dB, 500 ms). The "own" share is the talker's words on their own person; "heard" counts them in any transcript; "first" and "second" are the talker who starts first and the one who joins:

| Scenes | Pairs | One stream (before): own / heard | Two streams: own / heard | First / second talker, two streams |
|---|---|---|---|---|
| Synthetic voices, 20–40° apart | 12 | 0.32 / 0.50 | **0.66** / 0.73 | 0.73 / 0.59 (before: 0.40 / 0.25) |
| Synthetic voices, 45–120° apart | 8 | 0.41 / 0.49 | **0.82** / 0.83 | 0.86 / 0.78 (before: 0.83 / 0.00) |
| Room recording, 20–40° apart | 8 | 0.23 / 0.46 | **0.37** / 0.48 | 0.35 / 0.38 |
| Room recording, 45–120° apart | 6 | 0.17 / 0.23 | **0.25** / 0.32 | 0.26 / 0.24 |

- **What one stream did:** it put the joining talker on nobody, or mixed them into the first talker's text.
- **Two streams:** each talker gets most of their own words back. "extra" (words out per reference word) goes from about 0.55 to 0.9–1.0, which is the second transcript, not duplicates. The copy judge cut, for example, a second talker's sentence that Whisper had also written into the first stream.
- **Filter while both talk** (synthetic voices, 20–40°, the same 8 pairs each):

  | Weighting / rest | Own share |
  |---|---|
  | 4 / −20 dB (as for one talker) | 0.55 |
  | 8 / −20 dB | 0.58 |
  | 4 / −30 dB | 0.59 |
  | **8 / −30 dB (live)** | **0.71** |
  | 12 / −30 dB | 0.63 |
  | 8 / −40 dB | 0.67 |

- **Room recording caveat:** the utterances carry other people in the background and their bearings are estimates, so absolute scores are low there; the gain is the point.
- **Where it still fails:**
  - 20–25° apart, the louder voice often dominates both streams.
  - The map shows the second talker as a separate source only after 1–3 s at that spacing; the 3 s look-back covers most, but not all, of that.
  - When Whisper writes both talkers into one segment, that segment goes to one of them.

### MVDR and frame length (2026-12-06)

**Question:** the filter only turns bins down on one mic. Would cancelling the other talker with all three mics do better? The test is a mask-driven MVDR (`doa_live.PairMvdr`):
- **Covariances:** the filter's two-talker mask picks the bins that clearly belong to each talker (mask > 0.8, < 0.2). From those, it keeps a running 3×3 spatial covariance per frequency for each talker (about 0.8 s).
- **Weights:** Souden's MVDR. It needs no steering vector, so a wrong height or mic mismatch can't cancel the target. Diagonal loading is stronger below 500 Hz.
- **Afterwards:** the mask goes on the MVDR's output too, at the pair floor.

**Bench additions** (`separation_bench.py`):
- **New methods:**
  - `oracle_mvdr`: the best fixed linear 3-mic filter, from the separate recordings; the ceiling for any beamformer.
  - `mask_mvdr`: `PairMvdr` driven by `pair_mask`'s mask.
  - `filter_pair_live`, `filter_mvdr`: the live `SpatialFilter` with the two-talker settings (sharp 8, −30 dB), with the mask or with MVDR.
- **New inputs and options:**
  - `--tts DIR`: Windows' Zira/Hedda reading the prompts, placed in the simulated room.
  - `--score-hp 300`: scores SI-SDR above 300 Hz only. TTS voices put 40–50% of their energy at 100–300 Hz, where wavelengths are over 1 m and no 26 cm array separates anything, so full-band SI-SDR measures almost only that band. Whisper's mel features lean on 300–4000 Hz.
  - `--live k=v,...` / `--mvdr k=v,...`: settings for those methods.

**Results** (TTS voices in the simulated room, 10 pairs = 20 cases each, median SI-SDR improvement above 300 Hz):

| Method | 20–40° apart | 45–120° apart |
|---|---|---|
| Live filter, two-talker settings, nfft 1024 (now) | +2.6 dB | +3.7 dB |
| Same with MVDR (`--speech-pair-base mvdr`) | +2.0 dB | +2.9 dB |
| Live filter, nfft 4096 (`--speech-filter-nfft 4096`) | **+3.6 dB** | **+5.1 dB** |
| Same with MVDR | +3.5 dB | +5.0 dB |
| `pair_mask`, nfft 1024 | +2.6 dB | +3.5 dB |
| `pair_mask`, nfft 4096, sharp 12 | +4.5 dB | +6.5 dB |
| `mask_mvdr`, nfft 4096, sharp 12 | +4.3 dB | +6.4 dB |
| `oracle_mvdr` (ceiling for any 3-mic linear filter) | +5.1 dB | +5.7 dB |
| `oracle_irm` (ceiling for masks) | +10.8 dB | +10.5 dB |

- **MVDR doesn't beat the mask.** At the same settings they are within 0.2 dB. Even the oracle MVDR gets only about +5 dB: in a reverberant room, three mics can't null one talker much deeper.
- **The mask is the bottleneck.** With the ideal mask driving it, the same MVDR estimator gives +3 dB on its own and +7.8 dB with the mask afterwards (steady synthetic voices). With the phase mask it gives +0.5 dB on its own.
- **Without a mask it fails.** MPDR steered from the bearing cancels the target (−0.9 to −2.7 dB). A null steered at the other bearing (LCMV) gains about 0 dB, because the room's reflections arrive from everywhere else.
- **Longer frames help most.** 4096 samples (85 ms) instead of 1024 (21 ms) add 1–3 dB. With finer frequency resolution, more bins hold only one voice, and the narrowband model fits the room's reflections better. The cost is 64 ms more delay, which Whisper doesn't notice. On the Jetson the filter takes 16–20% of a core per stream with the mask and 19–26% with MVDR, at either frame length. MVDR first took 67%, until its batched `np.linalg.solve` on 3×3 matrices was replaced by a closed-form inverse.
- **Not yet known: what Whisper makes of it.** MVDR's output is linear and has no masking artifacts, so it may still transcribe better at equal SI-SDR.
- **Switches:** `doa_live --speech-pair-base mvdr` and `--speech-filter-nfft 4096` (default mask, 1024). The camera page settings for them were removed on 2026-12-06 with two-talker mode; `doa_live` still takes `pair_mvdr` and `filter_nfft` over the filter link if they are sent.
- **Next:** compare the switches with Whisper end to end:
  ```
  python software/whisper/two_talker_bench.py --tts DIR                          # as live
  python software/whisper/two_talker_bench.py --tts DIR --nfft 4096
  python software/whisper/two_talker_bench.py --tts DIR --nfft 4096 --pair-base mvdr
  ```
  The live filter at 4096 is still about 1 dB below `pair_mask` at 4096. A looser sector (`tol`) doesn't close the gap; its smoothing over frequency and time is the next suspect.

**Still open:**
- **Neural separation** on the GPU would go further than three mics 26 cm apart can: a 2-speaker model on the closest mic, its outputs assigned to the two bearings by direction. Candidates: SepFormer, Conv-TasNet, MossFormer2. The ideal mask above shows the room for it; real time next to Whisper and YOLO is the question.
- **Real data:** two people recording with `record_prompts.py`, each alone from their seats; `separation_bench.py --sessions A B` then gives mixes with clean references.
- **Nobody in view:** two-talker mode needs a speaking person in the picture, like the filter. A second talker outside the picture is accepted.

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

## Speaker change without a pause

An utterance used to end only after 900 ms of quiet (or at 12 s), so when someone took over without a pause both talkers ended up in one result, with one bearing and one person. On a stamped stream (doa_live, `tcp:5701`/`5703`) each block says which bearing it was steered at. When that stays more than `--change-deg` (35°) away from the bearing the utterance started at for `--change-ms` (300 ms), the segmenter cuts the utterance at the quietest frame of the 0.8 s before the change (the breath between the two) and the rest starts a new one, with its own bearing. Not in the first 1.5 s of an utterance: that is the steering catching up with the new talker, so the utterance just takes the new bearing. Flickering bearings (reflections) and one talker drifting 20° don't cut.

Live: `POST /control {"change_deg": 0}` switches it off, `/stats.json` counts the cuts (`speaker_splits`). `python3 transcriber.py --selftest` checks it on synthetic audio (no whisper-server needed). It only helps as far as the steering follows the talker (the camera receiver names the speaker for doa_live).

## One stream per person (`--route`, 2026-12-06)

Two-person mode stays off (one direction-filtered stream, `tcp:5701`), but that stream's speech is split by who said it. Each person box in the picture gets an audio stream of its own:

- **Labels** (camera receiver, `PeopleService._route_labels`): every heatmap period (~40 ms) while the heatmap is above its floor, the loudest spot (the ring's peaks at ≥ 0.95 of its max, `SoundOverlay._sig`; the strongest of them) goes to a box. A box counts with 5° of padding beyond its edges (`ROUTE_PAD`). Where two padded boxes overlap, the one whose head is nearest wins; YOLO gives boxes, not keypoints, so the head is the top of the box's middle column, which is the box centre's bearing. A spot on no box is `"-"` (nobody in view there). Sent as UDP JSON to `127.0.0.1:5704`.
- **Split** (`PersonRouter`): the input's own Segmenter still finds where speech is. Each utterance (partials and the final) is cut by the labels: every 20 ms frame belongs to the box the spot was on, frames without a label stay with the box before them. Each box has its own Transcriber that gets the whole utterance with the other boxes' frames muted (5 ms ramps), so the times stay right.
- **Whisper** runs a box's part only once it has 1 s of frames with the spot on it (`--route-min-s`). All boxes share the one Whisper worker (`Scheduler`), so only one Whisper run happens at a time. A box whose part ends under 1 s gets nothing; its partials are taken back (an empty final with `"retracted": "route"`), and `/raw.json` has a `vad_drop` saying how much each box had.
- **Which run comes next** (since 2026-12-06 11:00):
  - **Why it changed:** from 08:00 to 11:00 a person's sentence appeared a median 2.8 s after they stopped talking (slowest 10 %: 6.7 s; on nobody's box 3.1 s / 8.3 s), although a Whisper run takes about 1.0 s. The rest was queueing. When a long utterance ends, every box in it gets its final at once, and these ran in queue order. Meanwhile each box got a new partial every second, also after its person had stopped talking.
  - **Partials only with something new:** a box gets a partial only when it has frames it didn't have at its last one.
  - **Finals from a partial:** a final whose last partial already reached past the person's last own frame takes that partial's result, with no Whisper run (`infer_ms` 0, `"reused_partial"` in `/raw.json`, `reused` in `/stats.json`). This only works when partials run at full quality (`fast_partials` 0, as now).
  - **Order of finals:** those needing no run first, then by when each person stopped talking (`voice_end` in the job), earliest first.
  - **Partials on nobody's box (`"-"`):** they run only when no person's stream wants one.
- **Results** carry `"stream"` (`"t12"`, `"-"`) and `"track"` (the people service's track id, `null` for `"-"`). Their `"deg"` is where that box's spot was, not where the filter was steered. The people service gives a sentence with a track straight to that track (`Conversation.by_track`, `"how": "stream"`).
- **Lag:** the heatmap is smoothed (tau ~0.6 s), so its loudest spot reaches a new talker a few hundred ms after they start. A frame takes the label of `--route-lead-ms` (250) later. Set it to 0 to follow the heatmap as it is.
- **Fallback:** without labels for 3 s (the receiver is down or runs without `--people`), the input transcribes its utterances itself, as before. `/stats.json` shows `route` (finals routed, too short, without any spot, fallbacks, open streams).

The audio is still the stream filtered toward the speaker turn's person, so a second person 20–40° away comes through a few dB quieter in their own stream.

