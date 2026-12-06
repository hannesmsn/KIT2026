# Multi-person tracking (test stage, simulated only)

`person_tracker.py` keeps each person around the deck in the **room's** frame: bearing = deck bearing + deck angle. It uses YOLO person boxes and the sound overlay's peaks. A person keeps their id while the deck turns away from them, and their voice keeps updating where they are.

**Not wired into the live pipeline yet.** It is only tested against `tools/sim_people.py`.

## Try it out: version "Hannes test", for the Claude session connected to the device

Two changes to test **directly on the real deck, in this order**. Don't run the simulations: they already passed on the laptop on 2026-12-05 (tracker self-test, `sim_people.py` bench below, `point_map_simtest.py`, `point_map.py --selftest`). Write what you find under each part: what worked, what didn't, numbers.

### Part 1: two-person tracking (this folder)

1. **Wire it in** (it isn't yet). In `software/comms/jetson/camera_receiver.py`, next to the sound overlay:
   - each detection result: `tracker.camera(t, deck_angle, boxes_to_people(dets, overlay.cam, overlay._flipped()))`;
   - each ring: `tracker.sound(t, deck_angle, overlay.sources())`;
   - the deck angle is the second value of `overlay._deck_at(t_ns)`, from follow_speaker's feed; with the servo off, it is 0.

   Log `tracker.people(t)` and `tracker.events`, or serve them as `/people`. Deploy with `software/comms/deploy.sh`.
2. **Two people on the deck:**
   - **a.** Both in the picture, taking turns talking. Does each keep one id, and is the speaker right?
   - **b.** Switch "Turn to the speaker" on and seat them about 90–150° apart, so the deck turns between them. When the camera comes back to someone, do they still have their id?
   - **c.** One person sits behind the deck and talks. Do they show up as `heard`, and become `seen` with the same id once the deck turns to them?
   - **d.** A phone plays speech or music where nobody sits. Does it end up as `sound` and stop pulling the deck?
   - **e.** The two people walk past each other in the picture. Do their ids swap?

   For each test, note the id changes from `tracker.events`.

### Part 2: distance tracking (`tools/point_map.py`, `tools/dist_map.py`)

How these tools work is in the main README ("Distance map", "3D point map"). They read the Feather over USB, so plug it into the laptop, or stop the Pi's forwarder first: `ssh pi sudo systemctl stop kit2026-mic-forwarder`.

1. **Calibrate:** `python3 tools/point_map.py --calibrate`. Snap your fingers 12 times, 30–50 cm straight above the middle of the deck. This writes `recordings/level_cal.json`.
2. **Measured spots:** run `python3 tools/point_map.py --save` and snap or clap at taped spots:
   - 0.5, 1, 1.5 and 2 m from the deck's centre;
   - straight ahead of the camera and 90° to the side;
   - at mic height and about 30 cm above.

   Compare bearing, elevation and distance with the tape measure. The free-field distance (`dist_map.py`'s method) is printed alongside, for comparison.
3. Expectation from simulation: distance usable up to about 1–1.5 m, and worse with echoes at 2 m. Note how far it really works, and whether claps clip (clipped sounds get no distance).

Afterwards start the forwarder again: `ssh pi sudo systemctl start kit2026-mic-forwarder`.

## Why

The camera page (`camera_receiver.py`, `updateTracks`) follows boxes by how much they overlap in the picture. When the deck turns to a speaker, everyone else leaves the picture. When it turns back, they come back with new ids, so a speech bubble or "who said what" loses them.

## How

- **Per person:** a Kalman filter on bearing and bearing rate. While nobody sees them, the rate fades out, since people stop. Each person also keeps:
  - the box's angular width (nearer = wider; it helps tell apart two people at one bearing);
  - when the camera last saw them;
  - when the mics last heard them.
- **Camera boxes:** matched by bearing and width, with optimal assignment (Hungarian, pure Python, no scipy).
  - A new box becomes a person after 3 matches.
  - Someone unseen for more than 0.5 s is picked up again only through a newly confirmed track near where they were last seen. That keeps a single false box from moving them.
  - A box cut off at the picture's edge moves the position but not the rate.
- **Leaving:** someone who should be in the picture, isn't hidden behind a nearer box, and isn't seen for 1.5 s has left.
  - Outside the picture, a person is kept for 60 s (8 s if they were walking when last seen).
  - Someone seen for less than about 0.8 s is not remembered once out of view.
- **Sound peaks:** matched by bearing (18° gate). A matched person is *talking* for 0.8 s, and the voice updates the bearing of someone the camera doesn't see.
  - Repeated sound where nobody is starts a *heard* person: someone talking behind the deck. When the camera turns there and sees someone, the heard person becomes them.
  - If the camera sees nobody there, it becomes a *sound* (a radio) and is dropped 5 s after it goes quiet.
  - While the deck turns faster than 45°/s, sound counts as 3× less precise and starts nothing new.
- **Output:** `people(t)` gives id, room and deck bearing, uncertainty, and a kind: `seen`, `remembered`, `heard` or `sound`. It also says whether they are talking and in view. `speaker(t)` gives who is talking now.

```
python software/tracking/person_tracker.py          # self-test
python tools/sim_people.py                          # bench: 5 scenarios x 5 seeds
python tools/sim_people.py --scenario behind --log  # what the tracker decided, when
python tools/sim_people.py --scenario table --anim out.gif   # top view + picture
python tools/sim_people.py --set memory_s=30        # try a parameter
```

## Simulation (`tools/sim_people.py`)

The scene has people sitting or walking around the deck and a conversation, with turns and some overlap.
- **Deck:** turns to the tracker's speaker like `follow_speaker.py`.
- **Camera boxes:** projected through the deck camera's `CameraModel` (about 97° wide). Edges and occlusion make boxes miss, with jitter and false boxes.
- **Sound peaks:** 3° noise plus a fixed 2° bias per person. Talkers within 20° merge into one peak. Peaks lag the voice by 0.2–0.5 s.

These are **measurement models**, not the audio chain or real YOLO. The numbers compare tracking methods on the same inputs. They are not what the deck will reach in a real room.

8 seeds per scenario. *room* = this tracker; *picture* = the camera page's current tracker on the same inputs. Its speaker is the box under the strongest sound peak.

| scenario | tracker | in view | out of view | false / frame | ids / person | speaker | speaker out of view |
|---|---|---|---|---|---|---|---|
| table (4 seated, taking turns) | room | 100 % | 86 % | 0.42 | 1.6 | 97 % | 92 % |
| | picture | 100 % | 2 % | 1.09 | 9.4 | 80 % | 0 % |
| crossing (2 walk across each other, deck still) | room | 98 % | – | 0.10 | 2.9 | 84 % | – |
| | picture | 99 % | – | 0.37 | 5.7 | 80 % | – |
| walkers (5 wandering) | room | 93 % | 47 % | 1.98 | 12.4 | 83 % | 63 % |
| | picture | 96 % | 4 % | 2.13 | 27.2 | 58 % | 1 % |
| behind (voice behind the deck, a radio) | room | 100 % | 97 % | 0.68 | 1.5 | 98 % | 93 % |
| | picture | 100 % | 1 % | 0.87 | 9.1 | 79 % | 1 % |
| party (6: sitting, walking, one enters, one leaves) | room | 94 % | 66 % | 1.19 | 5.9 | 88 % | 82 % |
| | picture | 97 % | 3 % | 1.33 | 15.5 | 72 % | 0 % |

What the columns mean:
- **in view / out of view:** people with a track within 15°.
- **false:** tracks with nobody there.
- **ids/person:** 1.0 = never lost or swapped.
- **speaker:** one person talking for 1 s or more, and the system names them.

What it shows:
- Seated people keep their ids through the deck's turns: 1.5–1.6 ids per person instead of about 9.
- The speaker is named even while they are outside the picture.

Limits:
- Walkers out of view can only be followed while they talk. Their remembered bearing goes stale, which shows as false tracks and new ids.
- Someone who leaves while the camera looks elsewhere stays as a remembered person until the camera looks back or memory runs out.
- Two people crossing at a similar distance can swap ids. Box width is the only cue telling them apart; there is no appearance model.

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

**First run on the deck:** see [../PEOPLE_TEST_PLAN.md](../PEOPLE_TEST_PLAN.md). The receiver's service file starts it with `--people`.

| File | What |
|---|---|
| `appearance.py` | A vector per good person box. `ColorEmbedder` (numpy only, default): colour histograms of head/hair, torso and legs, after a grey-world white balance of the whole frame (exposure and colour cast cancel as the camera turns from a window to a lamp). The bands are measured in units of the box's **width** from its top (head 0.45 w, torso the next 1.05 w), so the same person gives the same bands standing (tall box) and seated behind a table (short box, no legs band). Pixels count more towards the middle of the body, and pixels near the box's sides whose colour is more common just beside the box (the wall, the table) count less. `quality()` uses only boxes that are big enough, not cut off at the edge, not overlapping another person, and taken while the deck turns slower than 60°/s. A person re-ID network (ONNX, e.g. OSNet 256×128, `tools/export_reid.py`) runs with TensorRT (`TrtReidEmbedder`) or onnxruntime (`OrtReidEmbedder`), alone or side by side with colour (`ComboEmbedder`). The preprocessing is tested with a stand-in network. **The TensorRT part is untested, and there is no model yet.** |
| `identity.py` | `IdentityBook`: binds the tracker's tracks to identities, all at once (Hungarian, so two tracks can't both be P2). See "How the identity layer decides" below. |
| `conversation.py` | `Conversation`: keeps 40 s of where every track was and whether it was heard. Each sentence is judged at the moment it was spoken (`t_start_ns`…`t_end_ns`), which is 0.5–3 s before Whisper delivers it, when the deck may already have turned. With the stream's bearing (`deg` + the deck angle then), people score by closeness × talk evidence; without one, by talk evidence alone. A sentence from a track with no identity yet (a voice behind the deck) is resolved later: once the camera turns there and the track gets an identity, the earlier lines show it. Revised and retracted finals are applied. Finals go to a JSONL file. |
| `people_service.py` | Runs it inside the camera receiver: detector frames → vectors → tracker → identities; sound peaks 12×/s; the transcriber's events. Works without the mics running: it makes its own camera model when the overlay has none yet. **Recording:** a switch on the pages saves the session (every detection result, sound peaks, transcriber events, names, every 2nd frame as JPEG) to `~/kit2026/people_rec/<date_time>/`, for `tools/replay_people.py`. It stops by itself at 4 GB or with 2 GB left on the disk. |

**On the pages** (receiver port 8080, so nothing new to open):
- **Camera page:**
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
  | `POST /people/record {"on": true}` | start or stop recording |

  `--people-port` (default 0, off) serves the same on a port of its own. Port 8083 is the voice commands' page.

## How the identity layer decides

- **Score:** each track–identity pair scores appearance plus place.
  - *Appearance:* the track's recent crops against the identity's gallery of up to 40 crops, kept diverse. Each crop is compared with the mean of its best matches, a fifth of the gallery, so a few stray crops can't make a stranger look like them. Crops add up, up to 5.
  - *Place:* where the identity was last seen. The uncertainty widens with time unseen, faster for someone who was walking. A 10 % "could be anywhere now" share means place can never outvote a clear appearance match.
  - The current binding gets a bonus, so one bad crop changes nothing. The bonus fades while its track goes unseen.
- **Self-calibration** (`Calib`): the thresholds aren't fixed numbers. Two kinds of comparisons come for free while it runs:
  - *same person:* a track's new crop against its own crops from at least 0.4 s earlier;
  - *different people:* two tracks in the same frame.

  From these come the appearance score's midpoint and scale, the learning gate, the switch threshold and the merge threshold. Until enough comparisons are in, the embedder's prior fills in. The same code works for colour histograms and a re-ID network, whose similarities have another scale.
- **Learning:** an identity learns from a track only while that track's look confirms it (not when it is bound by place only), nobody else comes close, and each crop on its own looks like them.
- **Switches:** when a track's last 3 crops don't look like its identity, the tracker slid it onto someone else. The binding is cut at once and the pair is ruled out for 8 s. The crops the gallery learned from that track lately and that don't fit the rest are taken out. The identity's place goes back to where its look last confirmed it.
- **Leftovers:** a track the camera sees now that clearly looks like someone whose identity sits on a track it doesn't see (remembered, not heard) takes the identity. The old track is folded into it (`PersonTracker.absorb`).
- **Other rules:**
  - A new identity needs 3 consistent crops.
  - Two identities whose galleries look alike are merged, unless both are in the picture at the same time with their look confirmed.
  - Galleries drop crops that don't fit themselves.
  - `attach(tracker)` lends appearance to the tracker's own box matching.

**Cost:** no extra decode. The detector's 640×640 letterboxed RGB picture is the one the boxes came from, so crops line up with their boxes even while the deck turns (`DetectorWorker.listeners`). On the Mac, a frame with 2–3 people takes about 2–4 ms (vectors 1.7 ms). Expect a few times that on the Jetson; the people page shows `ms per frame`.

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
  - **Clothes-alike people:** colour histograms can't tell apart two people in plain dark clothes. That needs the re-ID network (`tools/export_reid.py`, `--people-reid color+model.onnx`), and possibly faces, which this does not use.
  - **Walkers:** better than before, still the weakest scene.
  - **Voices only heard:** a voice that is heard but never seen stays "voice at X°".
