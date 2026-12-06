# Multi-person tracking (test stage, simulated only)

`person_tracker.py` keeps each person around the deck in the **room's** frame: bearing = deck bearing + deck angle. It uses YOLO person boxes and the sound overlay's peaks. A person keeps their id while the deck turns away from them, and their voice keeps updating where they are.

**Not wired into the live pipeline yet.** It is only tested against `tools/sim_people.py`.

## Testing on the deck

Two parts to test on the real deck, in this order. The simulations behind them have already run on the laptop (2026-12-05/06): the tracker self-test, the `sim_people.py` bench below, `point_map_simtest.py` and `point_map.py --selftest`, and both parts of this test, simulated, with `sim_people.py --two` and `distance_device_sim.py`. The simulated sound peaks follow what the real sound chain gives on simulated audio (`tools/sound_model_check.py`). Each step below says what the simulation expects; note what worked, what didn't, and the numbers.

### Part 1: two-person tracking (this folder)

1. **Wire it in** (it isn't yet). In `software/comms/jetson/camera_receiver.py`, next to the sound overlay:
   - each detection result: `tracker.camera(t, deck_angle, boxes_to_people(dets, overlay.cam, overlay._flipped()))`;
   - each ring: `tracker.sound(t, deck_angle, overlay.sources())`;
   - the deck angle is the second value of `overlay._deck_at(t_ns)`, from follow_speaker's feed; with the servo off, it is 0.
   - **Timing matters most.** For a detection result, use the deck angle at the frame's **capture** time, not at the time the result arrives: the frame's `FrameInfo` carries it on the Jetson's clock (`local`, the one `capture_to_jetson_ms` is measured from). Decoding and YOLO take 100–200 ms.
     In simulation, pairing a picture with the deck angle from just 50–100 ms later gives 5–7 ids per person instead of 1, because at 120°/s every box lands 6–12° off in the room. For safety, the tracker ignores camera results while the deck turns faster than 10°/s (`cam_turn_rate`). With that, 100–200 ms of lag still gives 1.1–1.2 ids per person.

   Log `tracker.people(t)` and `tracker.events`, or serve them as `/people`. Deploy with `software/comms/deploy.sh`.
2. **Timing check, before the two-person tests:** one person sits in the picture; turn the deck back and forth (`follow_speaker.py --check` turns it 30° left).
   - Their room bearing (`people()` "deg") should stay put. If it swings with the turn, the camera lags: lag ≈ swing ÷ turn speed.
   - Under about 20 ms of lag, `PersonTracker(cam_turn_rate=1e9)` keeps using the camera while the deck turns. That tracks walking people better: in the walkers scene, 94 % in view instead of 80 %.
3. **Two people on the deck:**
   - **a.** Both in the picture, taking turns talking. Does each keep one id, and is the speaker right?
     *Simulation:* 1.00 ids per person, speaker right 99 % of the time.
   - **b.** Switch "Turn to the speaker" on and seat them about 90–150° apart, so the deck turns between them. When the camera comes back to someone, do they still have their id?
     *Simulation:* 1.05 ids per person; speaker right 99 % overall and 93 % while they are outside the picture. The page's current tracker gives 9.9 ids per person.
   - **c.** One person sits behind the deck and talks. Do they show up as `heard`, and become `seen` with the same id once the deck turns to them?
     *Simulation:* 1.20 ids per person; speaker right 94 % while behind.
   - **d.** A phone plays speech or music where nobody sits. Does it end up as `sound` and stop pulling the deck?
     *Simulation:* marked `sound` in 10 of 10 runs, 3.4 s after it starts; the camera points at it 16 % of the time it plays.
     This needs one rule the simulated deck has and `follow_speaker.py` doesn't yet: when what the deck turned to is marked `sound`, turn back to the last person who spoke.
   - **e.** The two people walk past each other in the picture. Do their ids swap?
     *Simulation:* 1.00 ids per person at 2.0 and 2.7 m, 1.10 at 2.2 and 2.4 m.
   - **What the simulation says matters, besides timing:** noisier sound bearings cost speaker accuracy, but gradually. At 6° of noise instead of 3°: 1.25–1.55 ids per person, speaker 91–93 %. At 10°: 1.6–1.85 ids, speaker 77–80 %. YOLO missing even 35 % of boxes hardly matters.

   For each test, note the id changes from `tracker.events`.

### Part 2: distance tracking (`tools/point_map.py`, `tools/dist_map.py`)

How these tools work is in the main README ("Distance map", "3D point map"). They read the Feather over USB, so plug it into the laptop, or stop the Pi's forwarder first: `ssh pi sudo systemctl stop kit2026-mic-forwarder`.

This part runs the other way round: no taped spots, no tape measure. The tool says where each sound is, and the person clapping checks by eye whether that is right.

1. **Run it:** `python3 tools/point_map.py --save --record`. Each clap or snap prints bearing, elevation, distance and height: in the terminal and in the table next to the 3D map. `--record` keeps the audio, so the same claps can be run again later with `--replay`.
2. **Clap around the deck** at different spots: near and far (roughly arm's length up to 2 m), ahead of the camera and to the side, at mic height and higher up. For each clap, the person clapping says whether the shown distance, direction and height look right, or roughly how far off they are. Note both.
3. **Calibration is optional.** It needs no measuring: `python3 tools/point_map.py --calibrate`, then snap 12 times 30–50 cm straight above the middle of the deck, within about 5 cm of the centre. Without it the map shows "NOT CALIBRATED", and the simulation expects much worse distances (see below). If you skip it, say so with the results.
4. **What the simulation expects** (`tools/distance_device_sim.py`: 3 random decks with each mic's gain off by 1.5 dB standard deviation, in a room with echoes):
   - **Calibration** recovers each mic's gain to within 0.15 dB, also when the mics are off by 3 dB. Without it, only 0–42 % of claps get a distance within 20 %. Snaps 10 cm off-centre drop the 2 m results from 80 % to 67 %, 20 cm off to 59 %.
   - **Stand the deck on a table**, so a hard surface is 11.6 cm below the mics, which is what `point_map.py`'s level model assumes (`--table`). Then, calibrated, 80–98 % of claps are within 20 % at every distance up to 2 m. With only the floor 0.9 m below, it is 100 % at 0.5 m, 92 % at 1 m, 69 % at 1.5 m and 25 % at 2 m.
   - Bearing within 1° and elevation within about 5°.

   | distance | table 11.6 cm below, calibrated | table, not calibrated | floor 0.9 m below, calibrated |
   |---|---|---|---|
   | 0.5 m | 93 % | 42 % | 100 % |
   | 1 m | 97 % | 16 % | 92 % |
   | 1.5 m | 98 % | 9 % | 69 % |
   | 2 m | 80 % | 0 % | 25 % |

   Note up to what distance the shown values still look right, and whether claps clip (clipped sounds get no distance).

Afterwards start the forwarder again: `ssh pi sudo systemctl start kit2026-mic-forwarder`.

## Why

The camera page (`camera_receiver.py`, `updateTracks`, removed on 2026-12-06: the page now takes people only from the people service) followed boxes by how much they overlapped in the picture. When the deck turns to a speaker, everyone else leaves the picture. When it turns back, they come back with new ids, so a speech bubble or "who said what" loses them.

## How

- **Per person:** a Kalman filter on bearing and bearing rate. While nobody sees them, the rate fades out, since people stop. Each person also keeps:
  - the box's angular width (nearer = wider; it helps tell apart two people at one bearing);
  - when the camera last saw them;
  - when the mics last heard them.
- **Camera boxes:** matched by bearing and width, with optimal assignment (Hungarian, pure Python, no scipy).
  - A new box becomes a person after 3 matches.
  - Someone unseen for more than 0.5 s is picked up again only through a newly confirmed track near where they were last seen. That keeps a single false box from moving them.
  - A box cut off at the picture's edge moves the position but not the rate.
  - Two tracks the camera has each followed are merged only after 1 s on one box. Someone walking past behind another person is hidden for less than that.
- **Leaving:** someone who should be in the picture, isn't hidden behind a nearer box, and isn't seen for 1.5 s has left.
  - Outside the picture, a person is kept for 30 s since they were last seen or heard (8 s if they were walking when last seen). It was 60 s until 2026-12-06; the bench tables below were made with 60 s. With 30 s (`sim_people.py`, 4 seeds): table 1.25 ids per person instead of 1.12 (people sitting quietly outside the picture for over 30 s get a new track; speaker 98 % either way); party unchanged (4.71 vs 4.75 ids per person, speaker 81 vs 82 %). The pages also stop listing someone after 30 s without being seen or heard. Their identity stays, so a person who comes back gets their name back.
- **Small boxes don't count:** person boxes shorter than a quarter of the picture's height are dropped in `detector.DetectorWorker` (`drop_small_people`, receiver option `--min-person-height`, default 0.25). Nothing downstream sees them: the page, the sound overlay (which box is talking, the Whisper direction filter, follow_speaker's "visual" bearing), the tracker, the identities or the per-person Whisper streams.
  - Someone seen for less than about 0.8 s is not remembered once out of view.
- **Sound peaks:** matched by bearing (18° gate). Two peaks within 0.5 s make a person *talking* for 0.8 s; a single peak may be an echo. The median of their recent peaks updates the bearing of someone the camera doesn't see.
  - The speaker is whoever has the strongest peaks over the last 0.5 s. The ring is smoothed, so a voice that just stopped fades and a new one grows.
  - Repeated sound where nobody is starts a *heard* person: someone talking behind the deck. When the camera turns there and sees someone, the heard person becomes them.
  - If the camera sees nobody there, it becomes a *sound* (a radio). It is kept 60 s after it was last heard, so its next burst doesn't pull the deck again.
  - Sound moves a person's position but never their rate: a single stray peak would otherwise set them drifting.
  - While the deck turns faster than 45°/s, sound counts as 3× less precise and starts nothing new.
- **Camera while the deck turns:** ignored above 10°/s (`cam_turn_rate`), because any video lag misplaces every box (see "Timing matters most" above).
- **Output:** `people(t)` gives id, room and deck bearing, uncertainty, and a kind: `seen`, `remembered`, `heard` or `sound`. It also says whether they are talking and in view. `speaker(t)` gives who is talking now.

```
python software/tracking/person_tracker.py          # self-test
python tools/sim_people.py                          # bench: 5 scenarios x 5 seeds
python tools/sim_people.py --scenario behind --log  # what the tracker decided, when
python tools/sim_people.py --scenario table --anim out.gif   # top view + picture
python tools/sim_people.py --set memory_s=30        # try a parameter
python tools/sim_people.py --two --seeds 10         # the device test plan's two-person tests, simulated
python tools/distance_device_sim.py                 # the device test plan's distance test, simulated
```

## Simulation (`tools/sim_people.py`)

The scene has people sitting or walking around the deck and a conversation, with turns and some overlap.
- **Deck:** turns to the tracker's speaker like `follow_speaker.py`.
- **Camera boxes:** projected through the deck camera's `CameraModel` (about 97° wide). Edges and occlusion make boxes miss, with jitter and false boxes.
- **Sound peaks** (`--sound chain`, the default) follow what `tools/sound_model_check.py` measured on the real sound chain (sim_room audio through doa_live and SoundOverlay):
  - a peak shows up over the first 0.5 s of talking and fades over about 1 s after;
  - the quieter of two simultaneous talkers is often missing;
  - stray peaks: 0.06 per ring with someone talking, and a peak in 16 % of silent rings.

  Talkers within 20° merge into one peak. The bearing noise is kept at 3° plus a fixed 2° per person, on purpose worse than the chain's 0.7° on simulated audio.
- **Harsher sensors:** `--sound-sigma`, `--sound-bias`, `--miss` (YOLO) and `--video-lag` (picture older than the deck angle it is paired with).

These are **measurement models**, not the audio chain or real YOLO. The numbers compare tracking methods on the same inputs. They are not what the deck will reach in a real room.

8 seeds per scenario. *room* = this tracker; *picture* = the camera page's current tracker on the same inputs. Its speaker is the box under the strongest sound peak.

| scenario | tracker | in view | out of view | false / frame | ids / person | speaker | speaker out of view |
|---|---|---|---|---|---|---|---|
| table (4 seated, taking turns) | room | 100 % | 97 % | 0.09 | 1.0 | 98 % | 89 % |
| | picture | 100 % | 2 % | 1.08 | 9.7 | 82 % | 0 % |
| crossing (2 walk across each other, 1 seated, deck still) | room | 99 % | – | 0.19 | 1.5 | 76 % | – |
| | picture | 99 % | – | 0.39 | 5.9 | 80 % | – |
| walkers (5 wandering) | room | 80 % | 51 % | 3.63 | 13.2 | 74 % | 65 % |
| | picture | 97 % | 3 % | 2.01 | 27.2 | 63 % | 1 % |
| behind (voice behind the deck, a radio) | room | 100 % | 99 % | 0.90 | 1.0 | 99 % | 98 % |
| | picture | 100 % | 2 % | 0.84 | 9.4 | 81 % | 0 % |
| party (6: sitting, walking, one enters, one leaves) | room | 89 % | 71 % | 2.01 | 4.8 | 79 % | 65 % |
| | picture | 96 % | 4 % | 1.35 | 16.1 | 67 % | 1 % |

With the default `cam_turn_rate=10`. With the camera used while turning (`--set cam_turn_rate=1e9`, right only once the timing is right), walkers reach 94 % in view, 2.1 false per frame and 10.6 ids per person, and the party 96 % in view and 4.4 ids per person.

What the columns mean:
- **in view / out of view:** people with a track within 15°.
- **false:** tracks with nobody there.
- **ids/person:** 1.0 = never lost or swapped.
- **speaker:** one person talking for 1 s or more, and the system names them.

What it shows:
- Seated people keep their ids through the deck's turns: 1.0 ids per person instead of about 9.
- The speaker is named even while they are outside the picture.

Limits:
- Walkers out of view can only be followed while they talk. Their remembered bearing goes stale, which shows as false tracks and new ids.
- While the deck follows walkers it rarely stops, so with the safe default the camera is ignored a lot: 80 % in view against 97 % for the page's tracker.
- A walker talking as they pass within about 15° of someone seated: sound can't tell the two apart (crossing: speaker 76 %, page 80 %).
- Someone who leaves while the camera looks elsewhere stays as a remembered person until the camera looks back or memory runs out.
- Two people crossing can swap ids if one stays hidden behind the other for over a second (standing still behind them). Box width and motion are the only cues; there is no appearance model.

## To wire it in (not done)

*Now an option: `camera_receiver.py --people` does steps 1–3 with identities on top; see "Identities and who said what" below.*

In `camera_receiver.py`, next to the sound overlay:
1. Each detection result: `tracker.camera(t, deck_angle, boxes_to_people(dets, overlay.cam, overlay._flipped()))`.
2. Each ring: `tracker.sound(t, deck_angle, overlay.sources())`. The deck angle is the second value of `SoundOverlay._deck_at(t_ns)`, the follow_speaker feed.
3. Serve `people()` as an SSE stream.

The page's bubbles and `follow_speaker.py` could then use its ids and `speaker()`.

---

# Identities and who said what (test stage, simulated only, not run on the Jetson yet)

On top of the tracker: each person gets one **identity** for the whole session (P1, P2, … or a name typed on the page), and each Whisper sentence goes to the person who said it. The deck spins, so the camera sees each person only now and then. Between two looks, position alone gets confused: someone walked, two people swapped seats, the tracker forgot them. Clothes and hair stay the same while nobody looks, so appearance carries the identity across those gaps, and position fills in while someone is only heard.

**First run on the deck:** see [TEST_PLAN.md](TEST_PLAN.md); what we found so far is in [FINDINGS.md](FINDINGS.md). The receiver's service file starts it with `--people`.

| File | What |
|---|---|
| `appearance.py` | A vector per good person box. `ColorEmbedder` (numpy only, default): colour histograms of head/hair, torso and legs, after a grey-world white balance of the whole frame (exposure and colour cast cancel as the camera turns from a window to a lamp). The bands are measured in units of the box's **width** from its top (head 0.45 w, torso the next 1.05 w), so the same person gives the same bands standing (tall box) and seated behind a table (short box, no legs band). Pixels count more towards the middle of the body, and pixels near the box's sides whose colour is more common just beside the box (the wall, the table) count less. `quality()` uses only boxes that are big enough, not overlapping another person, and taken while the deck turns slower than 60°/s. A box cut off at the picture's left or right edge counts (at 0.6 of the score) if most of the person is still in it: head inside, cut on one side only, at least 112 px tall and 1.3–3.5× as tall as wide. People seated close to the deck are nearly always cut there: on 2026-12-06 both people at the table were, and none of their crops counted until then. Arms reaching in from the side (about as wide as tall) and slivers stay out. The colour bands of a cut box are laid out on the box the whole person would have (height / 1.6, a seated person's box as the deck sees them), continuing past the edge. A person re-ID network (ONNX, e.g. OSNet 256×128, `tools/export_reid.py`) runs with TensorRT (`TrtReidEmbedder`) or onnxruntime (`OrtReidEmbedder`), alone or side by side with colour (`ComboEmbedder`). **The deck runs colour + OSNet-AIN x1.0** (since 2026-12-06, see "Re-ID network" below). |
| `identity.py` | `IdentityBook`: binds the tracker's tracks to identities, all at once (Hungarian, so two tracks can't both be P2). See "How the identity layer decides" below. |
| `conversation.py` | `Conversation`: keeps 40 s of where every track was and whether it was heard. Each sentence is judged at the moment it was spoken (`t_start_ns`…`t_end_ns`), which is 0.5–3 s before Whisper delivers it, when the deck may already have turned. The bearing it came from is where the mics heard it (`SoundOverlay.heard`'s peaks over its audio time, passed in by the people service, `conversation.from_where`). The stream's steered bearing (`deg` + the deck angle then) only holds if one of those peaks (rel ≥ 0.35) is within 15° of it, else the strongest peak wins. Before 2026-12-06 only `deg` counted, and the first sentences after every change of speaker went to the one before: the filter stays on the last speaker for up to 6 s and turns a talker 20–40° off its beam down by only a few dB. People score by closeness to that bearing (σ 8° plus their track's uncertainty, a quarter of their width as slack) × talk evidence; without any bearing, by talk evidence alone. A sentence from a person's own stream (transcriber `--route`, see `software/whisper/README.md` "One stream per person") goes straight to its `track` (`"how": "stream"`); the people service sends the transcriber the labels for that split (`_route_labels`: which box, with 5° padding, the heatmap's loudest spot was on). Each line keeps `room_deg`, `steer_deg`, `stream` and `how` ("heard", "steered" or "stream"); recordings keep `heard` next to each speech event for `tools/replay_people.py`. A sentence from a track with no identity yet (a voice behind the deck) is resolved later: once the camera turns there and the track gets an identity, the earlier lines show it. Revised and retracted finals are applied. Finals go to a JSONL file. |
| `people_service.py` | Runs it inside the camera receiver: detector frames → vectors → tracker → identities; sound peaks 12×/s; the transcriber's events. Works without the mics running: it makes its own camera model when the overlay has none yet. **Recording:** a switch on the pages saves the session (every detection result, sound peaks, transcriber events, names, every 2nd frame as JPEG) to `~/kit2026/people_rec/<date_time>/`, for `tools/replay_people.py`. It stops by itself at 4 GB or with 2 GB left on the disk. |

**On the pages** (receiver port 8080, so nothing new to open):
- **Camera page:** takes everything about people from this service and tracks nobody itself (since 2026-12-06): `/people/live` gives each frame's boxes with track and person, the open speaker turn (the orange box) and whose the recent sentences are (`said`, partials too); bubbles sit on the person the service gives a sentence to. While the tracker skips frames (deck turning faster than `cam_turn_rate`), `live()` carries each box's track and person over from the previous frame by overlap (`_carry`, display only). Without `--people` the page has no names, speaker mark or bubbles on people, only captions.
- **Whisper's direction filter:** with `--people` the receiver sets `SoundOverlay.speaker_fn = PeopleService.filter_target`, so doa_live's `--speech-filter` (and `follow_speaker.py`'s "visual" bearing, which comes from it) steer at the open speaker turn's person, kept 6 s after the turn while the camera saw them in the last 1.5 s. Without `--people` the overlay still picks the box under the heat.
  - Each person box has a name chip and an outline in the person's colour.
  - People outside the picture get a chip at the side they are on (`‹ P3 70°`; `gone` for someone last seen inside the picture).
  - Speech bubbles and the transcript carry the speaker's name.
  - Bench > View has a **Names** switch and a **People** row: click a name to rename, and **record**.
  - The page matches the service's boxes to its own tracks by frame (`seq`) and box.
- **People page, `/people/`:** a top view, the transcript with names, the decisions, and **"Does appearance tell them apart?"**: the measured same-person and different-people similarities, with a verdict (good / fair / poor).
- **HTTP:**

  | Path | What |
  |---|---|
  | `/people/live` | SSE for the camera page |
  | `/people/events` | SSE for the people page |
  | `/people/state.json` | the same once |
  | `/people/conversation.json` | the transcript with names |
  | `POST /people/name {"pid": 2, "name": "…"}` | name a person |
  | `/people/speakers.json` | who spoke when |
  | `POST /people/name {"pid": 2, "name": "…"}` | name a person |
  | `POST /people/name_speaker`, `POST /people/reset` | voice commands "assign name …" (names the person the sentence's speech bubble is on, also from a partial; nobody when the bubble has no person yet), "reset speakers" |
  | `POST /people/record {"on": true}` | start or stop recording |

  `--people-port` (default 8083) serves the same on a port of its own, also without `/people/`; the voice service reads `/conversation.json` there. The receiver's `/people.json` is `page_state()` (speaker turns, who said which sentence).

## How the identity layer decides

- **Score:** each track–identity pair scores appearance plus place.
  - *Appearance:* the track's recent crops against the identity's gallery of up to 40 crops, kept diverse. Each crop is compared with the mean of its best matches, a fifth of the gallery, so a few stray crops can't make a stranger look like them. Crops add up, up to 5.
  - *Place:* where the identity was last seen. The uncertainty widens with time unseen, faster for someone who was walking. A 10 % "could be anywhere now" share means place can never outvote a clear appearance match.
  - The current binding gets a bonus, so one bad crop changes nothing. The bonus fades while its track goes unseen.
- **Self-calibration** (`Calib`): the thresholds aren't fixed numbers. Two kinds of comparisons come for free while it runs:
  - *same person:* a track's new crop against its own crops from before a break (no crop for 1 s or more: the deck turned away, someone stood in front), at least 2 s earlier;
  - *different people:* two tracks in the same frame.

  From these come the appearance score's midpoint and scale, the learning gate, the switch threshold and the merge threshold. Until enough comparisons are in, the embedder's prior fills in. The same code works for colour histograms and a re-ID network, whose similarities have another scale.

  Until 2026-12-06 *same person* was a crop against the same track's crops 0.4–1 s before: near-copies. On the deck that gave same 0.97 / different 0.43 (verdict "good", d′ 10), so the midpoint went to 0.71 and the merge threshold to 0.89. People seen again after the deck turned away scored 0.6–0.67 against their own name, got a new one, and the pieces never merged. Only one of the six names on the deck was held by look.
- **Learning:** an identity learns from a track only while that track's look confirms it (not when it is bound by place only), nobody else comes close, and each crop on its own looks like them.
- **Switches:** when a track's last 3 crops don't look like its identity, the tracker slid it onto someone else. The binding is cut at once and the pair is ruled out for 8 s. The crops the gallery learned from that track lately and that don't fit the rest are taken out. The identity's place goes back to where its look last confirmed it.
- **Leftovers:** a track the camera sees now that clearly looks like someone whose identity sits on a track it doesn't see (remembered, not heard) takes the identity. The old track is folded into it (`PersonTracker.absorb`).
- **Other rules:**
  - A new identity needs 3 consistent crops, or 2 s in the picture without them (`new_blind_s`). Someone whose box always touches the picture's edge or overlaps a nearer person never gives a crop good enough to learn from. Until 2026-12-06 they kept a box with no name for as long as they sat there (seen on the deck: a person at the right edge, 20 frames, never named). Now they start by place and learn their look from their first good crops; if they turn out to be someone known, the two identities merge once both look alike. A track whose crops don't agree with each other waits 6 s.
  - Two identities whose galleries look alike are merged, unless both are in the picture at the same time with their look confirmed.
  - Galleries drop crops that don't fit themselves.
  - `attach(tracker)` lends appearance to the tracker's own box matching.

**Cost:** no extra decode. The detector's 640×640 letterboxed RGB picture is the one the boxes came from, so crops line up with their boxes even while the deck turns (`DetectorWorker.listeners`). On the Mac, a frame with 2–3 people takes about 2–4 ms (vectors 1.7 ms). Expect a few times that on the Jetson; the people page shows `ms per frame`.

**Who spoke when** (`conversation.SpeakerTurns`): the tracker's speaker as turns with the person's id: start, end, length, bearing. A new speaker takes over after 0.3 s, a turn ends after 0.7 s of quiet, turns under 0.4 s are dropped. They go to the journal (`speaker P1 (pid 1, track #2) spoke 00:24:45 - 00:24:48 (2.7 s) at 300 deg`), to `conversations/speakers_<start>.jsonl` and to `/speakers.json`. A sentence or turn that was logged before its voice had a person (heard behind the deck, seen later) is logged again with `"resolved": true` once it has one. Names given on the page are logged as `{"event": "name", ...}`.

**Also on the camera page (Hannes):** with `--people`, the receiver also serves `/people.json` and `POST /people/name`. The page shows each person's name on their box, a "Speakers" panel (people, click to name them; a 2-minute timeline of who spoke when; the last turns) and the speaker's name in the transcript and on captions. Bubbles go to the person the people service says said it, so the page and the log agree; the page has no attribution of its own any more. View options: Names, Speakers.

**Voice inside a seen person's box:** the tracker matches a sound peak to someone the camera saw in the last 2 s with slack of 35 % of their box's width (at most 20°, `voice_box`, `voice_box_max`), because the mouth is rarely at the box's middle. On the deck, a person leaning over a laptop had a 54° box whose centre was 19° from their voice, so their voice became a separate "heard" voice. In simulation this changes little (the simulated mouth sits at the box centre): crossing speaker 77 → 90 %, walkers 72 → 78 %, party 86 → 82 %, the two-person tests the same.


**Changes outside this folder:**
- `detector.py`: `DetectorWorker.listeners`.
- `camera_receiver.py`:
  - options `--people`, `--people-port` (now 0), `--people-reid`, `--people-log`;
  - the `/people/` routes;
  - `CameraReceiver.jpeg_listeners` (for recording);
  - on the page: names, side chips, bubble tags, the People row.
- `kit2026-camera-receiver.service`: **now with `--people`**.
- `deploy.sh`: copies these files to `~/kit2026`.
- `page_preview.py --people`: the camera page on the laptop with the real people service on its drawn people, plus a third person who walks out of the picture and back.
- `person_tracker.py`:
  - Two optional hooks, `look_cost` and `same_look`. Unset, the tracker behaves as before.
  - `absorb(old, into)`.
  - `time_err` (0.02 s): while the deck turns, a frame's deck angle may be a little off in time, so camera bearings count as less precise. In `sim_people.py` (10 seeds, no deck error): table 1.43 ids per person instead of 1.52, 0.24 false tracks per frame instead of 0.41; walkers 12.1 instead of 12.6; crossing unchanged. But in party, a speaker outside the picture is named 72 % of the time instead of 81 %. With the deck angle 30 ms late (`sim_identity.py`), the tracker's own ids gain more.
  - `look_wait` (0 = off): a new track waits for a crop before being taken for someone out of sight. It tested worse, so it stays off.

**Replay a recorded session** on the laptop (`tools/replay_people.py`): the same tracker, identities and transcript attribution, with any embedder or parameters, in seconds. It prints the measured similarities on the room's real crops and the identities made. `--sheet` writes each identity's crops over time to an HTML page: one person per row means it worked.

```
python software/tracking/appearance.py        # self-test: descriptors on rendered people (+ the re-ID runner)
python software/tracking/identity.py          # self-test: swapped seats, voice behind, merge
python software/tracking/people_service.py --selftest   # the whole service on synthetic frames, + recording
python tools/sim_identity.py                  # bench: who said what, 6 scenes x 4 seeds
python tools/sim_identity.py --scenario meeting --log   # identity decisions, when
python tools/sim_identity.py --twins          # two people in the same shirt colour
python tools/replay_people.py REC --sheet sheet.html    # a recorded session from the deck
python software/comms/page_preview.py --people          # the camera page with names, on the laptop
```

## Simulation (`tools/sim_identity.py`)

Hannes' scenes from `sim_people.py`, plus **meeting**: 5 people seated round the deck. One shifts 35° along the table, one walks over to another place, one leaves for 15 s and comes back to a different seat. The deck follows the speaker.
- **Clothes per person:** each good box is rendered as a crop at its real size in the 640×640 picture. The body is drawn in proportion to the box (standing: tall box; seated: short box ending in the table). The wall behind depends on where the person is in the room, and the light on where they sit (a warm window on one side) and on each frame's auto exposure. The frame's grey world balances it, and the crop goes through the real `ColorEmbedder`.
- **Deck angle:** the tracker gets it 30 ms late, plus a slowly drifting offset of about 0.5° (`--deck-err`).
- **Speech:** every conversation turn becomes a Whisper final 0.8–2.5 s after it ends. 85 % of finals carry the stream's bearing: the speaker's bearing plus their DOA bias plus 4° noise.

**Scoring:**
- **shown:** people in the picture whose name on the page is theirs.
- **said:** sentences given to the right person.

Both are scored like diarisation: names and people are paired one-to-one by the frames they shared, so splitting a person into several names costs as much as giving their words to someone else. 4 seeds:

| scene | naming | shown | said | names / person | name stays on one person |
|---|---|---|---|---|---|
| **meeting** (5 seated, 2 change seats slowly, 1 leaves and comes back) | tracker ids | 61 % | 60 % | 5.45 | 84 % |
| | identities, place only | 57 % | 54 % | 3.60 | 75 % |
| | **identities, place + look** | **85 %** | **88 %** | 2.40 | 88 % |
| table (4 seated, deck follows the speaker) | tracker ids | 78 % | 73 % | 3.44 | 100 % |
| | **place + look** | **92 %** | **90 %** | **1.00** | 100 % |
| crossing (2 walk across each other) | tracker ids | 63 % | 48 % | 3.17 | 91 % |
| | **place + look** | **96 %** | **61 %** | 1.92 | 99 % |
| walkers (5 wandering) | tracker ids | 26 % | 22 % | 14.4 | 74 % |
| | **place + look** | **75 %** | **46 %** | 5.6 | 83 % |
| behind (a voice behind the deck, a radio) | tracker ids | 56 % | 62 % | 3.25 | 84 % |
| | **place + look** | **90 %** | **100 %** | 1.83 | 99 % |
| party (6: sitting, walking, entering, leaving) | tracker ids | 36 % | 39 % | 8.17 | 83 % |
| | **place + look** | **82 %** | **80 %** | 3.62 | 88 % |

- **Two people in the same shirt colour** (`--twins`): meeting 75 % shown / 78 % said, table 87 % / 84 %.
- **Calibration:** the measured same-person similarity is about 0.92 and different people 0.25–0.30 in every scene (d′ 9–14); the thresholds it sets agree with the old hand-tuned ones (0.58–0.61).
- **What made the difference since the first version** (the committed one, on this bench; said: meeting 74 % → 88 %, table 85 % → 90 %, party 56 % → 80 %, walkers 36 % → 46 %):
  - learning only from confirmed crops, with the stray ones taken back out;
  - stale tracks no longer holding on to names;
  - body-proportion bands;
  - camera bearings counting as less precise while the deck turns.
- **Tried, and no better:**
  - taking out the shift a whole frame shares (deck-angle error) before matching;
  - letting a new track wait for a crop before taking it for someone out of sight;
  - naming a person before any good crop.

- **Limits:**
  - **Rendered people, not YOLO crops:** flat colours, a simple silhouette, a modelled light and walls. Real crops vary more (pose, arms, partial views, motion blur). The calibration adapts the thresholds, but how well colour separates real people is unknown until the first recording.
  - **Clothes-alike people:** colour histograms can't tell apart two people in plain dark clothes. That is what the re-ID network is for (below); faces are not used.
  - **Walkers:** better than before, still the weakest scene.
  - **Voices only heard:** a voice that is heard but never seen stays "voice at X°".

## Re-ID network (on the deck since 2026-12-06)

The receiver runs `--people-reid color+/home/tim/kit2026/models/osnet_ain_x1_0_msmt17.onnx`: colour histograms and a person re-ID network side by side (`ComboEmbedder`, half each).

- **Model:** OSNet-AIN x1.0 from torchreid's model zoo, trained on all of MSMT17 (cosine softmax), exported with `tools/export_reid.py`. 2.2 M parameters, about 1 GFLOP per 256×128 crop, 512 numbers per crop. Of the zoo's models it carries over best to a room it never saw: MSMT17 → Market-1501 rank-1 70.1 % (x1.0 without AIN 66.6 %, x0.25 59.9 %). Bigger options were left out: NVIDIA's ReIdentificationNet (ResNet50) is trained only on Market-1501 and AI City data, and transformer re-ID (CLIP-ReID, TransReID) costs 10–20× more per crop.
- **Engine:** built by `TrtReidEmbedder` next to the ONNX on first use (`osnet_ain_x1_0_msmt17.trt10.3.0.fp16.b8.engine`, dynamic batch 1–8). The build took 6.4 min next to the live services. After that a start takes under a second. If loading fails, the receiver falls back to colour and logs why.
- **GPU headroom first** (live, Whisper transcribing a conversation): the GPU showed 99 % busy most of the time, because Whisper re-transcribes the open sentence about once a second. A fixed ~5 GFLOP TensorRT job at 10 Hz (the size of a batch of 4–5 crops) still ran in 13 ms. It moved YOLO from 32 to 33 ms and Whisper's finals from about 1.00 to 1.05 s (median).
- **Cost on the Jetson** (`embed()`, CPU crop + resize + GPU, standalone next to the live services): 1 crop 12 ms, 2 crops 19 ms, 4 crops 28 ms, 8 crops 47 ms. Two changes got it there: the numpy resize works on rows, then columns (6× faster, same output), and a dynamic engine runs only the crops there are, where it used to pad to 8. Inside the receiver, on a replayed take: 34 ms per frame with good crops (colour + re-ID), and the people service keeps up with all 10 detection frames per second.
- **`OPENBLAS_NUM_THREADS=1`** (in the service file): numpy's OpenBLAS threads spin while they wait. In the receiver they took 5 × 85 % of a core while Whisper and DOA were busy (58 % of all CPU time in the kernel). With one thread, on the replayed take: the receiver uses 2.1 cores instead of 3.2, and embedding takes 34 ms instead of 42.
- **Not measured yet:** whether the network tells real people apart better than colour. The first live minutes gave same person 0.92, different people 0.45 (combined vector, verdict "good"), but from few comparisons. A recording with people (`/people/record`) through `tools/replay_people.py --embedder color --embedder osnet.onnx --embedder color+osnet.onnx` answers it. The self-test's rendered people don't: they are flat colours, which the network has never seen (there it gives same 0.83 / different 0.55, colour 0.88 / 0.19).
