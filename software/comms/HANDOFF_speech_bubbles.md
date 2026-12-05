# Handoff: speech bubbles on the camera page (who said it)

Status 2026-12-06. For the next agent working on the speech bubbles and on who is taken as the speaker.

## Goal

The camera page puts Whisper's text in a bubble next to the person who said it. Each person keeps their own bubble, and a second speaker gets a second one. In practice the hard part is **picking the right person**: bubbles were hopping between people and landing on small people in the background.

## State

| | |
|---|---|
| Code | `software/comms/jetson/camera_receiver.py` (the page's speech section) and `software/comms/jetson/sound_overlay.py` (`SoundOverlay.speaker_target`), on GitHub `main`. |
| On the Jetson | Deployed 2026-12-05 and running. The Jetson's `camera_receiver.py` is **git minus commit 1afb6e0** (heatmap display options, not deployed by its author). The speech changes were patched into the Jetson's own copy instead of copying the repo file. Backups: `~/kit2026/*.bak-232149`. |
| Access | `ssh jetson` (user `tim`, 192.168.55.1 over USB-C). The user allows deploys and receiver restarts without asking. |
| Tested | Replays of a real 7-minute recorded conversation (`tools/speech_replay.py`), old page vs new side by side. No ground truth yet for who really spoke. |
| Docs | "Sound heatmap" section of `software/comms/README.md`: "Size prior", "Whose sentence it is", "Who the speaking person is". |

## How a bubble finds its person

1. **The server picks the speaker** (`speaker_target` in `sound_overlay.py`)
   - It looks at the person boxes with heat above `hot` near their middle: the box rows' heat columns, weighted by a Gaussian around the box centre (σ = ¼ box width, at least 0.035).
   - Of those, it takes the one with the most heat × size prior.
   - Size prior: `min(1, max(0.15, (box height / 0.4) ** 0.75))`.
   - It follows that box by IoU while they talk.
   - This person's bearing is where the speech filter steers the mics (stream `tcp:5701`) and where the deck turns (follow mode).
   - `talkers()` names a second talker for stream `tcp:5703`.
2. **Whisper events carry the bearing:** `deg` is where their stream was steered while the audio was recorded. The receiver adds `deg_now`, `deg` turned with the deck since then (`bearing_now`).
3. **The page matches bearing to box** (`byBearing`)
   - `/sound`'s `cols_deg` gives each picture column's bearing.
   - Each tracked box within half width + 8° of the bearing scores `sizeW × exp(−½ (d / (0.7·half + 6°))²)`, where `d` is the distance from the box centre.
   - The person a sentence already sits on gets 20° of slack and keeps it unless another box scores clearly better (< 0.6 of the best).
   - With nobody near the bearing, the text becomes the caption under the readout.
4. **Without a bearing** (laptop input): heat votes per detection result. Each vote goes to the person with the most heat near their middle (`heatNear` on `colProfile()`) × `sizeW`. The votes are summed over the sentence's estimated time window.
5. **Tracks** (`updateTracks`)
   - Matched in two passes:
     - IoU against the position predicted from the track's sideways speed;
     - then the rest, shifted by the median move of the matched ones (the camera pan): IoU ≥ 0.2, or a short centre jump.
   - Boxes must be of about the same height (ratio 0.5–2 for the first pass, 0.6–1.67 for the second).
   - Unseen tracks move with the pan. A track is forgotten after 4 s.

## 2026-12-06: guided test and two changes

- **Guided test** (A left, B right, scripted turns, logged in the page):
  - The first stream was mostly right.
  - About half of the second stream's sentences were copies of the other person's speech, shown on the wrong person. Whisper wrote them with different words, so `PairJudge` didn't catch them.
- **Fix:** each sentence now carries `doa`, where the sound came from while it was said (`SoundOverlay.heard`). The page uses it when nobody talked where the stream was steered (`sayDeg`), and hides cross-stream copies (`markCopies`). Details are in the comms README under "Where it really came from". The user tested it: "It works well".
- **Latency:**
  - Partials run with a smaller Whisper window (`fast_partials`, `audio_ctx`) every 1 s; finals still use the full window.
  - First text now shows about 1.6–2.8 s after speech starts (before: 3–5 s).
  - Numbers are in software/whisper/README.md, "Latency".
- **Still possible:** the second stream doubles the GPU work for little gain (most of its sentences were copies). Turning off `two_talkers`, or running its finals only, would cut the queueing tail further.

## Findings from the recording (old page → new)

- **Track takeover during deck turns:** the near person's track moved to a 0.04–0.07 high background box. Fixed with the size check and pan prediction.
- **Background people:** "nearest box centre to the bearing" gave sentences to small people that happened to be near the bearing while the speaker's box lagged the deck. Fixed with the size prior and centre-relative scoring.
- **Hopping within a sentence:** 5 of 8 sentences changed person. Now 2 changed once (one of them caption → person). Fixed with stickiness.
- **Server rule:** "highest heat anywhere in the box" vs the new rule differs in about 1 % of hot frames (4 of 471). Those were wide edge boxes that the band only crossed.

## Known limits and ideas

- **No ground truth yet.** Next step: record a scripted session (A talks, then B, then both, a person walks behind), with `tools/speech_rec.py --snapshots 1`, and note who spoke when.
- **Deck turns:** boxes come from a video frame 100–250 ms old, while `deg_now` is "now", so during fast turns they disagree by several degrees. Using the detection's `pi_ns` and the deck angle at that time would line them up exactly.
- **Server tracking** in `speaker_target` is still plain IoU ≥ 0.3. It loses the speaker during fast turns and re-picks the hottest box. The page's pan-aware tracker could be ported.
- **Back-to-back talkers** without a pause end up as one utterance.
- **Re-identification:** someone who leaves the picture and comes back gets a new track.

## Tools

- `tools/speech_rec.py`: records `/detections`, `/sound` and `/speech?all` from the live receiver over HTTP, plus optional JPEG snapshots, to `recordings/speech_*.jsonl`. Nothing changes on the Jetson.
- `tools/speech_replay.py REC.jsonl`: serves the page from your working copy of `camera_receiver.py` on http://127.0.0.1:8765/ and plays the recording with its real timing, snapshots as the video.
  - `--receiver FILE` serves another version, e.g. `git show HEAD:…` into a file, for A/B on a second port.
  - `--settings` serves a saved `/settings`.
  - The page gets `window.__dbg` (tracks, utterances, votes) for logging from the console.
- The browser pane can't open 192.168.55.1 directly. Use `ssh -N -L 8090:127.0.0.1:8080 jetson` and open http://127.0.0.1:8090/.
