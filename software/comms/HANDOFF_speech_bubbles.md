# Handoff: per-speaker speech bubbles on the camera page

Status 2026-12-05. For the next agent picking up the speech bubbles on the Jetson's camera page.

## What was asked

The camera page puts Whisper's text in a bubble next to the person who is talking. Before this change, there was only one bubble: when a second person spoke, the first person's bubble jumped over to them. The goal: **a bubble stays on whoever said it, and the next speaker gets their own bubble.**

## State

| | |
|---|---|
| Code | On GitHub `main`, commit `72cbe5c` ("Camera page: speech bubbles stay on whoever said them"). Later commits by the other session have not touched it. |
| On the Jetson | **Not confirmed.** The machine that wrote this has no route to the Jetson (no USB-C link, not on its hotspot, no `ssh jetson`). Whoever has the Jetson has to `git pull` and run `bash software/comms/deploy.sh jetson`. The deploy restarts `kit2026-camera-receiver`, which briefly drops the stream; the Pi reconnects on its own. |
| Tested | Only against a local mock of the receiver's HTTP endpoints, with two fake people talking in turns. **Not tested with the real camera, mics and voices.** |
| Docs | The "Sound heatmap" section of `software/comms/README.md` describes the behaviour. |

## Where the code is

Only the browser page changed: the JavaScript in the `PAGE = r"""…"""` string in `software/comms/jetson/camera_receiver.py`. The Python server, `/speech` relay, transcriber and detector are untouched.

- `PAGE` is a **raw** string, so JS backslashes are written once (`/\s+/`).
- The page's script is wrapped in a `{ … }` block. Its variables (`tracks`, `utts`, `votes`, `speech`) are **not** globals, so you can't read them from the browser console. Add a temporary `window.dbg = {tracks, utts}` if you need to look.
- The other session edits this page often (for example heatmap options, translation, transcript). Always `git pull` before editing, and find things by name, not by line number.

Search for these names:

| Name | What it does |
|---|---|
| `SPEAKER_MS, FINAL_MS, LOST_MS, DROP_MS, HEAT_LAG_MS` | Timing constants, at the top of the speech section |
| `updateTracks(r, now)` | Called from the `/detections` event handler on every detection result. Gives every person box a track id and adds one heat vote. |
| `attribute(r, now)` | Picks the track that owns a Whisper event |
| `drawBubbles(w, h, now)` | Called from `draw()`. Places and draws the bubbles, or shows the caption. |
| `new EventSource('/speech?all')` handler | Keeps `utts` up to date, sets `speech` (the newest utterance) for the transcript list, and starts the translation |

## How it works

1. **Person tracks** (`updateTracks`)
   - Person boxes are matched to existing tracks greedily: box overlap (IoU ≥ 0.3) first, then a short centre jump (< 0.5 box widths) for dropped frames.
   - An unmatched box starts a new track. A track is forgotten after 4 s unseen (`DROP_MS`).
2. **Heat votes** (`updateTracks`)
   - On every detection result, the person with the most heat inside their box (`heatAt`) gets a vote, weighted by that heat. The heat must be above `HOT*0.8`.
   - `HOT` is the page's live "hot" setting (default 0.5).
   - Above `HOT`, the track's `hotT` is also set. That is the fallback "last speaker".
   - Votes are kept for 30 s.
3. **Who said it** (`attribute`)
   - For each partial or final Whisper event, the time it was spoken is estimated as follows:
     - end = arrival time − `infer_ms` (− 500 ms of trailing silence for a final) + `HEAT_LAG_MS` (300 ms: the heatmap is smoothed, so it trails the voice);
     - start = end − `audio_s` − 300 ms.
   - The track with the most vote weight in that window owns the utterance.
   - With no votes in the window, the owner is the track with the most recent `hotT` in the past 6 s.
   - The owner is re-decided on every partial and fixed by the final.
4. **Drawing** (`drawBubbles`)
   - Each person in view shows their newest utterance: partials in grey italics, finals for 6 s with a fade at the end.
   - The newest bubble gets its spot first. Older ones that would overlap move above it, or below it if there is no room.
   - A bubble is hidden while its track has been unseen for more than 1 s (`LOST_MS`).
   - If the newest utterance has no one in view to sit on (sound from behind), its text shows in the caption under the readout (`#sub`). That is the same caption behaviour as before.
   - With translation on, bubbles and caption show `u.tr` once it arrives.
   - The "Speech bubbles" checkbox (`#showSpeech`) switches bubbles off.

## Known limits and ideas

- **Back-to-back talkers:** if two people talk with no pause, the transcriber makes one utterance of it. It goes to whoever had more heat. Splitting it would need the transcriber to cut on a direction change (or on the segment times plus the votes).
- **Track identity is by position only:** a person who leaves the picture and comes back gets a new track, and their old bubble won't follow. Two people crossing paths can swap tracks.
- **The timing window is an estimate** from arrival time. Partials and finals carry `utt_start_ns` / `t_start_ns` on the Jetson's monotonic clock. Mapping that to the browser clock (e.g. a server timestamp in `/sound` events) would make the attribution exact.
- **Tuning to check in a real room:** `HOT*0.8` vote threshold, `HEAT_LAG_MS`, the 300/500 ms margins, `LOST_MS`.
- **Speech filter:** the "Only the speaker's direction" filter (`doa_live --speech-filter`) steers Whisper to one direction. With it on, a second speaker may be filtered out before Whisper ever hears them. That is the filter, not the bubbles.

## How to test without the Jetson

A mock server serves the real `PAGE` with fake data:
- two person boxes;
- a heat band that moves A → B → A;
- scripted Whisper partials and finals, looping every 16 s.

Unknown endpoints get `{}`, so the translation code logs a harmless `values.language` error.

The mock was a throwaway in a scratch folder and is **not** in the repo. Rebuild it like this:
1. Pull `PAGE` out with `ast` (`ast.literal_eval` on the assignment).
2. Serve it with `http.server` on `/`.
3. Add SSE endpoints `/detections` (30 Hz), `/sound` (12 Hz: `connected`, `w`, `h`, base64 `map`/`ring`, `fov`, `yaw`, `hits`) and `/speech` (events with `source: "tcp:5701"`, `utt`, `text`, `type`, `audio_s`, `infer_ms`).
4. Open it in a browser and watch.

On the real system: open http://192.168.55.1:8080/ with the Jetson on USB-C. Have two people in view take turns speaking.
