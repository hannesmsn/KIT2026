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
| `jetson/fonts/` | Jetson (`~/kit2026/fonts`) | Comic Neue Bold, the speech bubbles' font (SIL Open Font License, `OFL.txt`). The receiver serves it at `/fonts/`, so the page needs no internet. |
| `systemd/*.service` | both | `kit2026-camera-sender` / `kit2026-camera-receiver`, enabled at boot, restart on failure. |
| `deploy.sh` | laptop (Git Bash) | Copies the files over `ssh pi` / `ssh jetson` and restarts the services. |

## Watching the stream on the laptop

With the Jetson on USB-C:

- **Browser:** <http://192.168.55.1:8080/> has two views. The **demo view** (default) shows the live picture with the sound's bearing as an orange band and the speaking object in an orange box (other boxes thin white), and beside it a **scope**: the rig from above, camera up, with the sound all around as a curve (its radius is the level, not a distance), the camera's view as a wedge and a triangle where the servo is turning. Under it one readout ("Person · 27° right"), the switch **Follow speaker** and DE / EN. Five lamps in the header show camera (fps), detector, mics, Whisper and servo. **Bench** (button top right, key D, `/debug` or `?bench`) adds the debug and tuning parts on the right: view switches (boxes, people only, speech bubbles, a transcript in the main view), how the sound is drawn in the picture (band, heatmap or off; opacity and level to hide below, kept per style, the heatmap starting as Tim drew it; for the heatmap the colour scale, contrast, height on or off; afterglow, blend mode, smooth or blocky, only inside the detection boxes; the peak line; onset pulses; a Defaults button), translation, onsets in degrees, servo state, the speech filter, Whisper raw output with the VAD meter, settings and link stats. What you set there stays when Bench is closed, and the browser remembers it. `/?people` turns on people only.
  - **Recording the view:** the **Rec** button in the header (key R) records the picture with everything drawn on it, as it is on screen: the sound (band, heatmap or glow, with the current Bench settings), boxes, names, speech bubbles and the digital zoom. Click again to stop; the browser then downloads `kit2026_view_<date>_<time>.mp4` (WebM in browsers that can't record MP4) to its downloads folder on this computer. 1280x960 or more at 30 fps, about 6 Mbit/s, no sound. The video stays in the browser's memory until you stop (about 45 MB a minute), and keep the tab in front: a hidden tab draws no frames. For the whole page with the deck's sound, use `tools/record_take.py`.
  - **Translation:** speech bubbles and the transcript can show Whisper's text in another language. The browser does it with its built-in on-device translator (Chrome 138 or newer; the first use of a language pair downloads it), so nothing changes on the Jetson. Browsers without it say so next to "Translation". The view is 1280 px MJPEG, about 16 Mbit/s over USB. `/snapshot.jpg` gives a single frame, and `/stats.json` the numbers.
  - **Camera turn:** the switch **Follow speaker** lets `software/servo/follow_speaker.py` (service `kit2026-follow-speaker`) turn the deck to whoever is talking, or to the middle of several speakers. See `software/servo/README.md`.
    - **Off after every restart** of the receiver, so the deck never turns by itself.
    - **The switch:** the receiver keeps its state and puts it in every `/sound` event as `follow`. `POST /follow {"enabled": true}` sets it from a script.
    - **Status:** the follower POSTs its state to `/follow/status` twice a second. `GET /follow.json` shows it.
    - **Turn by an angle:** `POST /follow {"turn": 30}` turns the deck 30° to the right (+ = clockwise seen from above, negative = left; the short way round); `{"turn": null}` cancels a turn on the way. The request goes out in `/sound` `follow.turn` (`{"id", "deg", "age"}`) for 10 s; the follower takes the servo for it even with the switch off and lets go once there. A body with only `turn` leaves the switch as it is.
  - **Voice commands** (`software/voice/`, "Keksimperium, start meeting"): `POST /modes {"marking": bool, "meeting": bool, "sound": "band" | "heat" | "glow" | "off", "transcript": {"name", "lines", "speakers"}, "watch": {"pid", "label"} | null, "zoom": "in" | "out" | 1-3, "pan": "up" | "down" | "left" | "right" | "center" | [x, y], "voice": {"heard", "command", "ok"}}`, `GET /modes.json`, and `modes` in every `/sound` event ("sound" switches the page's sound display: "heatmap out"). `GET /meetings/<name>.html | .md | .jsonl` (`?download=1`): the voice meeting transcripts from `~/kit2026/meetings`. With `--people`: `POST /people/reset` forgets the speakers (identities, names, who said what; the tracks stay) ("reset speakers").
    - **Marking** sets the View switches **Mark speaker** (the orange box on whoever speaks; off = all boxes thin white) and **Speech bubbles**; **meeting** sets **Transcript**. The page applies them only when the voice changes them (`version`), so the checkboxes still work by hand.
    - **The last command** shows for 8 s next to the follow switch (🎤 start meeting; red with the words heard when it wasn't understood).
  - **Bench view:**
    - **Whisper raw output** lists every Whisper run in order, from both inputs: the text, struck through when it was rejected (and why), with confidence and no-speech probability per segment, the language, and the peak level. It also lists the utterances the VAD dropped as too short. A meter shows the VAD's level against its threshold, so you can see whether speech triggered at all.
    - **DE / EN** (demo view) sets the language Whisper listens for. There is no detection: it costs about 1 s per run with large-v3-turbo, and speech in the other language comes out translated or garbled.
    - **Settings** are the key values of the speech and sound path: Whisper's VAD and filters, the direction filter, the speaking-person rule and the heatmap. They apply at once and are saved in `~/kit2026/settings.json` (`--settings`). Whisper values you changed are pushed to the transcriber again after it restarts. `jetson/live_settings.py` has the list with explanations; `GET`/`POST /settings` (`{"key": value}` or `{"reset": true}`) does the same from a script.
- **Full quality, no re-encode:**
  ```
  ffplay -fflags nobuffer -flags low_delay -framedrop -f h264 tcp://192.168.55.1:8554
  ```

## Sound heatmap over the picture

The browser view draws where sounds come from on top of the video:
- a **heatmap**: a spot where each sound comes from, bearing and height, from the audio alone. The mics lie in one plane, so a sound's height shows only as a slightly shorter delay between them (by cos(elevation)). This is too subtle for the plain SRP map, which drew a full-height band. So `sound_overlay.py` sharpens the two apart: the bearing as before, and each bearing's profile from bottom to top stretched to 0..1 and raised to the power "Height sharpening" (setting `el_sharp`, default 6; 0 = the old band). The array can't tell above from below, so everything is taken to be above the mics, which is where people's heads are.
  - **Simulated** speech 0.8–1.2 m away lands within 3° of its true height for sources 25–35° above the deck. Low sources read high (5° shows as about 12°), and the spot is about ±12° tall.
  - **Room speech:** the heat sits on the speaker's head and upper body instead of the whole column.
- the **scope** beside the picture, covering all around the deck, with the picture's edges marked; in the demo view the picture shows only the bearing as an orange band (the full heatmap is a bench switch);
- a short white pulse for each sound onset (clap, knock, a word's start); the bench lists them in degrees;
- **People come from the people service only** (`software/tracking/people_service.py`, receiver `--people`, on in the service file; since 2026-12-06). The page tracks nobody itself: it used to follow boxes by overlap in the picture and pick the speaker and each sentence's person from the heat, which lost everyone's ids whenever the deck turned away (see `software/tracking/README.md`). Now `/people/live` (one message per processed frame) gives each person box its track and person, the open speaker turn and whose the recent sentences are; `/people.json` adds the speakers panel and the radar. Without `--people` the page shows no names, no speaker mark and no bubbles on people: every sentence is a caption.
- an **orange box** around the speaker: the box of the people service's open speaker turn (the same speaker as the speakers panel and the turn log), with a dot on their name chip; the readout names them ("P1 · 15° right");
- **speech bubbles** with Whisper's text, each on the person who said it; when the newest sentence's speaker is not in view (sound from behind), its text appears under the readout instead.
  - The text comes from the deck mics only, not the laptop mic: transcriber input `tcp:5701` (the speaking person) and `tcp:5703` (a second person talking at the same time, see "Two people at once" below; off for now). Partial text is grey italics; the final text stays 6 s.
  - **Whose sentence it is:** the people service decides, for partials and finals (`Conversation`, see `software/tracking/README.md`): it judges each sentence at the moment it was spoken, against where everyone was then, so it also works for a speaker the deck has turned away from. The bubble sits on that person's box, or, for a voice that has no person yet, on its track's box. A new sentence waits up to 0.8 s for that decision before it shows as a caption.
    - Each event says where its stream was listening: `deg`, the bearing its stream was steered at; the receiver adds `deg_now` (turned with the deck since, `SoundOverlay.bearing_now`) and `doa`, the heat map's peaks over the sentence's audio time (`SoundOverlay.heard`). When the sentence's time has fewer than 3 map periods with sound (the heat was gone, or doa_live's activity gate was shut, while Whisper still had speech), `heard()` falls back to the last significant heatmap: the newest one before the sentence ended, at most 10 s before it began (`sig_hold_s`), saved every map period while the ring is above `ref`. The map is relative, so its significant part is every peak at ≥ 0.95 of its max (`sig_rel`); `"saved_s"` says how long before the sentence it was. The people service makes the same choice for whose sentence it is (`conversation.from_where`, from the overlay's `heard()` directly). The page (`sayDeg`) uses them only for the caption's direction and for "watch": it keeps the steered bearing if one of these peaks (rel ≥ 0.35) is within 15° of it, else the strongest peak.
    - Two sentences from the two streams that overlap in time for at least half the shorter one and that the people service gives to the same person (or to nobody) are one sentence heard twice. The page shows one of them (`markCopies`): the one whose stream was steered where the sound came from, else the first stream's.
  - **Corrections:** a final that comes again with `"revised"` (the transcriber cut out a sentence of the other talker) replaces its bubble and transcript line in place. One with `"retracted"` removes them.
  - When a second person talks, the first bubble stays on the first person and a new one opens on the second. Each person shows their newest sentence. A bubble sits beside its speaker at chin height, on the side of their box with more room (it only switches sides when the other has clearly more), so it doesn't cover their face; its tail leaves the bubble's side and stays on their shoulder, stretching when the body has to move aside. It steers clear of other people's heads; with no room beside the speaker it goes above their head (in a close-up: on their chest). A bubble always stays fully inside what is on screen, also when digitally zoomed in (it then keeps the same size on screen), and a speaker outside the zoomed view gets no bubble. Bubbles that would overlap are moved aside just far enough, and every body slides smoothly to its spot and stops (an exponential ease, no springs, so nothing bounces or wobbles).
  - A bubble is hidden while its person is out of the picture for more than 1 s, and comes back when the people service sees them again. While the deck turns faster than the tracker trusts boxes (10°/s), the service carries each box's person over from the previous frame by overlap, so names and bubbles stay on the moving boxes.
  - **Direction filter for Whisper** (switch: "Only the speaker's direction" in the bench; default off since 2026-12-06, `--speech-filter on|off`).
    - **Who the speaking person is:** with `--people` (the service file's setting), the people service's open speaker turn (`PeopleService.filter_target`, handed to the overlay as `SoundOverlay.speaker_fn`): the same speaker as the page's orange box, the speakers panel and the turn log. Their track's bearing and box width set the sector (same rules as below). The speaker is kept 6 s after their turn ends, while the camera has seen them in the last 1.5 s; a voice the camera hasn't seen (behind the deck) gets no filter. Since 2026-12-06.
    - **Without `--people`** (`SoundOverlay.speaker_target` decides alone): among the person boxes with heat above `hot` near their middle (the box rows' heat columns, weighted around the box centre), the one with the most heat times a size prior (far-away, small people count less: 1 from 0.4 of the picture's height up, down to 0.15). The old rule took the highest heat anywhere in the box, and the first box won a tie. So a wide box the band only crosses at its edge, or a small person behind the speaker, could take the speaker.
    - While a speaking person is in view, the receiver sends their bearing 5 times a second to `doa_live --speech-filter 5901`. The sector is their box width plus 10° on each side, at least ±15°, at any height up to 40°.
    - **A second source next to them** (another peak in the scope): if it lies inside the sector, the sector shrinks to half the way to it, at least ±5° (setting `min_cap`). If it is within 90°, its bearing goes along too, and each frequency band is then also weighed between the two: the speaker's sector has to fit it better than the other's. Simulated close pairs (20–40° apart, `software/whisper/separation_bench.py --sim`): the sector alone gains +0.3 dB SI-SDR, the narrower sector +0.5 dB, and weighing against the other talker +1.6 dB; pairs 45–120° apart go from +3.6 to +4.9 dB.
    - `doa_live` then steers the three mics at them and turns down every frequency band whose timing clearly comes from elsewhere, by 20 dB (`SpatialFilter` in `tools/doa_live.py`). Bands whose direction can't be told apart pass, so nothing of the speaker is cut.
    - Without a speaker in view, or switched off, Whisper gets the mic closest to the sound, unfiltered.
    - In the bench, the scope shades the sector being listened to.
    - **Simulated:** the talker's direct sound keeps 0 to −1 dB, and a second source elsewhere drops about 7–8 dB. Three mics 26 cm apart can't separate directions much better above about 660 Hz. Echoes of the other source that arrive from the speaker's direction pass.
    - **Cost:** about 20 % of one Jetson core while on.
  - **Two people at once** (**off since 2026-12-06**: `SoundOverlay.two_talkers` = 0 and `pair_deg` = 0, the setting is gone from the page, and the services don't run the second stream; see `software/whisper/README.md`). The one stream still keeps its talker (below): it stays on the person who is speaking while their sound is still at their bearing, so each sentence's `deg`, and its bubble, stays on them. It moves on 1.5 s after they go quiet (`first_hold_one`; 4 s with two streams). The receiver also names a second talker, and `doa_live --speech2-to 127.0.0.1:5703` sends a second stream filtered toward them and weighed against the first, so Whisper decodes both. Each result carries `source` (`tcp:5701` first talker, `tcp:5703` second) and `deg`, the bearing its stream was steered at, and the page puts each text on the person at that bearing (see "Whose sentence it is" above).
    - **Who is the second talker** (`SoundOverlay.talkers`): another source on the 360° strip, at least 15° from the first talker, seen in 3 of the last 5 updates (about 0.6 s). If it is inside the picture, it must also be on a person box: the camera can only say "nobody there" in view. Its sector is its box plus the margin (otherwise ±15°), at most half the way to the first talker.
    - **Each stream keeps its talker**, so a sentence isn't handed to the other stream halfway through. The first stream follows the hottest person while that is its own talker (within 12°). When the other person is hottest, the first stream stays on its bearing, and the other person is the second talker. The second stream is dropped 2.5 s after its source was last on the strip, which is a pause between sentences. Only then, and if nothing was at the first stream's bearing for 4 s, does the first stream move to whoever is talking.
    - **The second stream starts 3 s back** (the deck keeps about 10 s of audio), so the words that made the map show a second source aren't lost. It stops when the second talker is gone; the transcriber closes its utterance after 0.6 s without audio.
    - **Harder filters while both talk:** each band is weighed more sharply between the two (`doa_live --speech-pair-sharp 8`, else 4), and the rest is turned down 30 dB (`--speech-pair-floor`, else the −20 dB setting). On synthetic voices 20–40° apart this put 0.71 instead of 0.55 of each talker's words into their own transcript (`software/whisper/two_talker_bench.py`).
    - **Copies:** 20–40° apart, each stream still hears the other talker only a few dB down, so Whisper often writes the louder talker's sentence in both. The transcriber compares the two streams per Whisper segment. A segment that also appears in the other stream at the same time is kept only by the stream that was louder over it, since each stream is loudest for its own talker. A copy that has already been published is replaced (`"revised": "crosstalk"`, same `utt`) or taken back (empty final, `"retracted": "crosstalk"`).
    - **Cost:** a second filter (another ~20 % of a core) and a second Whisper decode, only while there are two talkers. The transcriber runs every decode on one queue: finals first, then partials shared evenly between the streams, so each stream gets about half as many partials while both talk.
  - The receiver relays the transcriber's events (`http://127.0.0.1:8081/events`) as `/speech` on its own port, because some browsers block a page from reading another port (`--speech-url`, `--speech-source`).

**Turning with the deck:** while `software/servo/follow_speaker.py` turns the deck, the heat gathered so far turns with it, so sounds stay where they are in the room instead of being dragged along by the camera.
- **The angle:** the follower sends how far the deck has turned, 50 times a second, to udp :5902 (`--deck-angle-port`; `follow_speaker.py --angle-to`).
- **The shift:** before each new frame, `sound_overlay.py` moves what it already has by the turn since the last frame:
  - the 360° ring exactly;
  - the picture row by row, by each cell's bearing;
  - the onset marks too.
- **Leaving and entering the picture:** heat that turns out of the picture is dropped. Sounds that turn into view start empty and fill within about 0.6 s.
- **New session:** each time the follower takes the servo, its angle starts again at 0, so the overlay starts a new reference and never shifts on that reset.
- **Turning by hand:** a turn the follower didn't make (the `sts3215.py` console, by hand) isn't seen.

**Where the data comes from:**
- `tools/doa_live.py --map-to HOST:5900` sends each mic pair's correlation over UDP, 25 times a second, plus one message per sound onset.
- On the Jetson, the `kit2026-doa` service does this from the Pi's mic stream (`software/mics`).
- From a laptop with the Feather on USB: `python3 tools/doa_live.py --map-to 192.168.55.1:5900`.
- To try it without mics: `python3 tools/doa_live.py --replay FILE.wav --map-to 192.168.55.1:5900` plays a recording to the overlay in real time.

**Method** (`jetson/sound_overlay.py`, SRP-PHAT):
- For each cell of an 80 × 60 grid over the picture, it puts a source 1.5 m (`--sound-range`) along the cell's ray out of the camera.
- It computes when that sound would reach each mic and looks up the three pair correlations at those time differences.
- The mean is the cell's power. Each update's median over all directions is subtracted (it isn't a source).
- **Spots, not lobes.** Each 40 ms update adds one spot at its strongest bearing, 4° wide (setting `spot`; 0 = the whole lobe, as before), as strong as the cubed peak was. The spot gets the height profile described above. Spots are smoothed over 0.6 s and scaled to the loudest point all around. One frequency's fit spans tens of degrees at 1 kHz with 26 cm between the mics. So the whole lobes of two people 20–40° apart added up to one blob between them or on the louder one. Two people talking take turns syllable by syllable, and each 40 ms mostly points at whoever dominates it, so the spots pile up at both.
- **Weighting against reflections.** In a 6-minute room recording, a sound's direction holds for about 10 ms after its onset. After that, the room's reflections pull 20–35% of the later frames more than 30° away, and the array's own blur is far smaller than that. So each frequency band of each 5 ms frame counts by:
  - how far the band is above its own noise floor (silence adds nothing);
  - whether the band's level rose in the last 50 ms (the direct sound comes first; decaying tails are mostly reflections).

  This used to be judged on the whole frame's level and coherence. On 430 clean onsets that raised the heat within ±20° of the direct sound from 55% to 70%. But while one voice keeps the level up, the other's onsets hardly count as a rise, and a frame with both is less coherent. So the quieter talker got about a fifteenth of the weight. Two voices mostly fill different bands at different moments, so per band each keeps its own onsets. `doa_live --map-weighting frame` brings back the old rule.
- **Onsets** (the dashed lines) add a spot too, at 0.1 of a full update (setting `hit_gain`, was 0.3). Onsets are found from the total level, so a loud talker's onsets drown out a quieter one's.
- **Two sources:** `/sound` lists the separate peaks of the 360° ring as `sources` (at least 0.35 of the strongest, 8° apart, with a dip between them). The page names each direction.
  - **Simulated** (`tools/multi_source_bench.py`): rooms with 0.4 s reverberation and two sources at equal level 20–40° apart. The sources were speech-like, babble, music and clicks; no real voices. Each 0.1 s, the bench checks whether the ring shows a separate peak at each source. Old map: 16 / 29 / 45% of the time at 20° / 30° / 40°. New: 48 / 68 / 80%. With one source, there were 0.18 false peaks per snapshot before and none now.
  - Per-band weighting alone gives 29% on average and spots alone 21% (an earlier run of the simulator): it takes both. A 3° spot or 1 s smoothing (`tau`) gains a few points more in simulation (1 s: 53 / 72 / 88%). The defaults allow for real bearings scattering more.
  - **Not yet checked with two real people.**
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
- `hits`: recent onsets, each with `deg` and `u` (0–1 across the picture, null if outside it);
- `follow_ring` (360 bytes like `ring`) and `follow_level`: the ring `software/servo/follow_speaker.py` turns the deck by. It has its own smoothing (0.3 s, `sound_overlay.FOLLOW_TAU`) and scale (level 1 = 0.006, the heatmap's default `ref`), so the page's heatmap settings change how the map looks but not how the deck follows. It turns with the deck like the heatmap;
- `deck`: `{"session", "deg"}`, the follower's deck turn that `ring` and `follow_ring` are aligned to (the picture's moment, ~0.1–0.2 s back). The follower uses it to put the ring in the room's frame while the deck turns; null without a follower.

## YOLO detections

The service loads `~/kit2026/models/yolo26s.onnx` on the Jetson (set with `--model` in `systemd/kit2026-camera-receiver.service`); without `--model` the receiver falls back to `yolo26n.onnx`. `--conf` sets the confidence threshold. `--detect-fps N` runs YOLO at most N times a second (default and service: 10; 0 = every frame, 30 fps). At 10 fps, a Whisper large-v3-turbo run takes 1.07 s instead of 1.34 s; YOLO off would only gain another 0.08 s.

**Small people are dropped:** since 2026-12-06, person boxes shorter than a quarter of the picture's height (`--min-person-height 0.25`, 0 = keep all) are removed in `detector.DetectorWorker` before anything sees them. That covers `/detections`, the page's boxes, the sound overlay (which box is talking, the speech filter's target) and the people service. People across the room, on a screen or on a poster no longer take part. Other classes are kept.

**`OPENBLAS_NUM_THREADS=1`** (in the service file): numpy's OpenBLAS threads spin while they wait. In the receiver they took about 1 core on their own, and about 4 while Whisper and DOA were busy (see `software/tracking/README.md`, "Re-ID network").

**Video freezing:** an `<img>` showing `/stream.mjpg` never reconnects by itself. When its connection drops (receiver restarted, USB network blip) or the browser stops updating it, the last frame stays up until a reload. The page now compares a small copy of the picture every 0.5 s (sensor noise makes every real frame differ). After 3 s without a change while the Pi is sending, or when the tab comes back into view, it reopens the stream (console: `video: reopening the stream`). The server drops a viewer that hasn't read for 10 s, so a stuck connection doesn't hold a thread.
**Video lagging:** the H.264 decoder runs on the CPU. When the Jetson is short of CPU, it falls behind, and frames used to pile up in front of it without limit (once the picture lagged a whole second). Now, with more than 4 frames waiting (`--decode-backlog`), the receiver skips new frames until the next keyframe (every 0.5 s). The decoder only ever sees a valid stream, and the lag stays bounded. The log says `decoder N frames behind (CPU busy?)`, and `/stats.json` counts the skipped frames (`frames_skipped_decoder_behind`).
- **Tested (2026-12-05):** with five extra busy processes on the Jetson for 12 s, the receiver skipped 111 frames. Capture to detection stayed at 150–430 ms and was back to normal right after.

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
