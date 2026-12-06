# Multi-person tracking (test stage, simulated only)

`person_tracker.py` keeps each person around the deck in the **room's** frame: bearing = deck bearing + deck angle. It uses YOLO person boxes and the sound overlay's peaks. A person keeps their id while the deck turns away from them, and their voice keeps updating where they are.

**Not wired into the live pipeline yet.** It is only tested against `tools/sim_people.py`.

## Try it out: version "Hannes test", for the Claude session connected to the device

Two changes to test **directly on the real deck, in this order**. Don't run the simulations: they already ran on the laptop on 2026-12-05/06. That covers the tracker self-test, the `sim_people.py` bench below, `point_map_simtest.py` and `point_map.py --selftest`, and this whole test plan, simulated: `sim_people.py --two` and `distance_device_sim.py`. The simulated sound peaks follow what the real sound chain gives on simulated audio (`tools/sound_model_check.py`). Each step below says what the simulation expects. Write what you find under each part: what worked, what didn't, numbers.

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

This part runs the other way round: no taped spots, no tape measure. The tool says where each sound is, and Hannes checks by eye whether that is right.

1. **Run it:** `python3 tools/point_map.py --save --record`. Each clap or snap prints bearing, elevation, distance and height: in the terminal and in the table next to the 3D map. `--record` keeps the audio, so the same claps can be run again later with `--replay`.
2. **Clap around the deck** at different spots: near and far (roughly arm's length up to 2 m), ahead of the camera and to the side, at mic height and higher up. For each clap, Hannes says whether the shown distance, direction and height look right, or roughly how far off they are. Note both.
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
  - Two tracks the camera has each followed are merged only after 1 s on one box. Someone walking past behind another person is hidden for less than that.
- **Leaving:** someone who should be in the picture, isn't hidden behind a nearer box, and isn't seen for 1.5 s has left.
  - Outside the picture, a person is kept for 60 s (8 s if they were walking when last seen).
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

| File | What |
|---|---|
| `appearance.py` | A vector per good person box. `ColorEmbedder` (numpy only): colour histograms of head/hair, torso and legs (hue + saturation for coloured pixels, brightness for grey ones), after a grey-world white balance of the whole frame, so exposure and colour cast cancel as the camera turns from a window to a lamp. `quality()` uses only boxes that are big enough, not cut off at the edge, not overlapping another person, and taken while the deck turns slower than 60°/s. `TrtReidEmbedder` runs a person re-ID network (ONNX, e.g. OSNet 256×128) with TensorRT, like `detector.py`. **Untested; no model on the Jetson yet.** |
| `identity.py` | `IdentityBook`: binds the tracker's tracks to identities, all at once (Hungarian, so two tracks can't both be P2). Each pairing scores appearance (the track's recent vectors against the identity's gallery of up to 40, kept diverse) plus place (where the identity was last seen; the uncertainty widens with time unseen, faster for someone who was walking, and a 10 % "could be anywhere now" share means place can never outvote a clear appearance match). The current binding gets a bonus, so one bad crop changes nothing. Other rules: a new identity needs 3 consistent samples; a sample is learned only if it looks like the identity; a track whose last crops stop looking like its identity is cut over; two identities that were never seen together and look alike are merged. `attach(tracker)` lends appearance to the tracker's own box matching. |
| `conversation.py` | `Conversation`: keeps 40 s of where every track was and whether it was heard. Each sentence is judged at the moment it was spoken (`t_start_ns`…`t_end_ns`), which is 0.5–3 s before Whisper delivers it, when the deck may already have turned. With the stream's bearing (`deg` + the deck angle then), people score by closeness × talk evidence; without one, by talk evidence alone. A sentence from a track with no identity yet (a voice behind the deck) is resolved later: once the camera turns there and the track gets an identity, the earlier lines show it. Revised and retracted finals are applied. Finals go to a JSONL file. |
| `people_service.py` | Runs it inside the camera receiver: detector frames → embeddings → tracker → identities, sound peaks 12×/s, the transcriber's events. Own page on **:8083**: people from above, the named transcript, the decisions. Click a person to name them. Also `/people.json`, `/people` (SSE), `/conversation.json`, `POST /people/name {"pid": 2, "name": "…"}`. |

**Who spoke when** (`conversation.SpeakerTurns`): the tracker's speaker as turns with the person's id: start, end, length, bearing. A new speaker takes over after 0.3 s, a turn ends after 0.7 s of quiet, turns under 0.4 s are dropped. They go to the journal (`speaker P1 (pid 1, track #2) spoke 00:24:45 - 00:24:48 (2.7 s) at 300 deg`), to `conversations/speakers_<start>.jsonl` and to `/speakers.json`. A sentence or turn that was logged before its voice had a person (heard behind the deck, seen later) is logged again with `"resolved": true` once it has one. Names given on the page are logged as `{"event": "name", ...}`.

**On the camera page (:8080):** with `--people`, the receiver also serves `/people.json` and `POST /people/name`. The page shows each person's name on their box, a "Speakers" panel (people, click to name them; a 2-minute timeline of who spoke when; the last turns) and the speaker's name in the transcript and on captions. Bubbles go to the person the people service says said it, so the page and the log agree. View options: Names, Speakers.

**Voice inside a seen person's box:** the tracker matches a sound peak to someone the camera saw in the last 2 s with slack of 35 % of their box's width (at most 20°, `voice_box`, `voice_box_max`), because the mouth is rarely at the box's middle. On the deck, a person leaning over a laptop had a 54° box whose centre was 19° from their voice, so their voice became a separate "heard" voice. In simulation this changes little (the simulated mouth sits at the box centre): crossing speaker 77 → 90 %, walkers 72 → 78 %, party 86 → 82 %, the two-person tests the same.

**Cost:** no extra decode. The detector's 640×640 letterboxed RGB picture is the one the boxes came from, so crops line up with their boxes even while the deck turns (`DetectorWorker.listeners`). Embedding takes about 0.6 ms per frame for 2 people on the Mac; expect a few ms on the Jetson. The identity update takes about 0.5 ms (Mac).

**Changes outside this folder:**
- `detector.py`: `DetectorWorker.listeners`.
- `camera_receiver.py`: `--people`, `--people-port`, `--people-reid`, `--people-log`. **Off by default**; the service file is unchanged.
- `deploy.sh`: copies these files to `~/kit2026`.
- `person_tracker.py`: two optional hooks, `look_cost` and `same_look`. When unset, the tracker behaves as before (`sim_people.py` gives identical numbers).

**To try it on the Jetson** (not done yet; another session was using the Jetson):
1. `./software/comms/deploy.sh jetson`
2. Add `--people` to `ExecStart` in `kit2026-camera-receiver.service`, or stop the service and run the receiver by hand with `--people`.
3. Open http://192.168.55.1:8083/

Checks for the first real run:
- Same person, different looks: how similar do their vectors come out? The page's decision log says "by look" or "by place" for every binding.
- The grey-world balance in the real room.
- That the deck angle from `follow_speaker.py` / `spin_panorama.py` arrives at the overlay. Without it, the room frame is the deck's frame.

```
python software/tracking/appearance.py        # self-test: descriptors on rendered people
python software/tracking/identity.py          # self-test: swapped seats, voice behind, merge
python software/tracking/people_service.py --selftest   # the whole service on synthetic frames
python tools/sim_identity.py                  # bench: who said what, 5 scenes x 4 seeds
python tools/sim_identity.py --deck spin --scenario table   # the deck spinning all the time
python tools/sim_identity.py --twins          # two people in the same shirt colour
python tools/sim_identity.py --scenario party --log         # identity decisions, when
```

## Simulation (`tools/sim_identity.py`)

Hannes' scenes from `sim_people.py`, plus:
- **Clothes per person:** each good box is rendered as a crop at its real size in the 640×640 picture. The light depends on where the person sits (a warm window on one side) and on each frame's auto exposure, then the frame's grey world balances it, and the crop goes through the real `ColorEmbedder`.
- **Speech:** every conversation turn becomes a Whisper final 0.8–2.5 s after it ends. 85 % of finals carry the stream's bearing: the speaker's bearing plus their DOA bias plus 4° noise.

**Scoring:** sentences are scored like diarisation. Names and people are paired one-to-one by the frames they shared, so splitting a person into several names costs as much as giving their words to someone else. 4 seeds, the tracker using appearance (`--tracker-look on`, the default):

| scene | naming | said | ids / person | name stays on one person |
|---|---|---|---|---|
| table (4 seated, deck follows the speaker) | tracker ids | 85 % | 1.31 | 100 % |
| | identities, place only | 85 % | 1.25 | 100 % |
| | **identities, place + look** | **88 %** | **1.12** | 100 % |
| crossing (2 walk across each other) | tracker ids | 53 % | 2.58 | 92 % |
| | **place + look** | **64 %** | 2.08 | 99 % |
| walkers (5 wandering) | tracker ids | 17 % | 13.3 | 64 % |
| | **place + look** | **27 %** | 7.7 | 66 % |
| behind (a voice behind the deck, a radio) | tracker ids | 85 % | 1.75 | 93 % |
| | **place + look** | **98 %** | 1.25 | 98 % |
| party (6: sitting, walking, entering, leaving) | tracker ids | 45 % | 5.50 | 79 % |
| | **place + look** | **66 %** | 3.46 | 86 % |
| table, deck spinning nonstop (`--deck spin`) | tracker ids | 80 % | 1.56 | 99 % |
| | **place + look** | **86 %** | 1.19 | 99 % |

- **Other conditions:**
  - Without appearance in the tracker's matching (`--tracker-look off`), party reaches 58 % instead of 66 %; the other scenes are within a point or two.
  - With two people in the same shirt colour (`--twins`), behind drops from 98 to 95 %; the other scenes stay about the same.
  - Place alone barely helps: the tracker already remembers seated people, and for walkers position is what goes stale.
- **Limits:**
  - **Rendered people, not YOLO crops:** flat colours, a simple silhouette, a modelled light. Real crops vary more (pose, arms, partial views, motion blur), so the same-person similarity will be lower than the simulated median of 0.88.
  - **Clothes-alike people:** colour histograms can't tell apart two people in plain dark clothes. That needs the re-ID network (`--people-reid model.onnx`), and possibly faces, which this does not use.
  - **Walkers:** still weak. When the tracker slides a track from one walker to another, the identity follows it until 3 good crops disagree. Good crops are rare while people cross or the deck turns.
  - **Voices only heard:** a voice that is heard but never seen stays "voice at X°".
