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

| File | What |
|---|---|
| `appearance.py` | A vector per good person box. `ColorEmbedder` (numpy only): colour histograms of head/hair, torso and legs (hue + saturation for coloured pixels, brightness for grey ones), after a grey-world white balance of the whole frame, so exposure and colour cast cancel as the camera turns from a window to a lamp. `quality()` uses only boxes that are big enough, not cut off at the edge, not overlapping another person, and taken while the deck turns slower than 60°/s. `TrtReidEmbedder` runs a person re-ID network (ONNX, e.g. OSNet 256×128) with TensorRT, like `detector.py`. **Untested; no model on the Jetson yet.** |
| `identity.py` | `IdentityBook`: binds the tracker's tracks to identities, all at once (Hungarian, so two tracks can't both be P2). Each pairing scores appearance (the track's recent vectors against the identity's gallery of up to 40, kept diverse) plus place (where the identity was last seen; the uncertainty widens with time unseen, faster for someone who was walking, and a 10 % "could be anywhere now" share means place can never outvote a clear appearance match). The current binding gets a bonus, so one bad crop changes nothing. Other rules: a new identity needs 3 consistent samples; a sample is learned only if it looks like the identity; a track whose last crops stop looking like its identity is cut over; two identities that were never seen together and look alike are merged. `attach(tracker)` lends appearance to the tracker's own box matching. |
| `conversation.py` | `Conversation`: keeps 40 s of where every track was and whether it was heard. Each sentence is judged at the moment it was spoken (`t_start_ns`…`t_end_ns`), which is 0.5–3 s before Whisper delivers it, when the deck may already have turned. With the stream's bearing (`deg` + the deck angle then), people score by closeness × talk evidence; without one, by talk evidence alone. A sentence from a track with no identity yet (a voice behind the deck) is resolved later: once the camera turns there and the track gets an identity, the earlier lines show it. Revised and retracted finals are applied. Finals go to a JSONL file. |
| `people_service.py` | Runs it inside the camera receiver: detector frames → embeddings → tracker → identities, sound peaks 12×/s, the transcriber's events. Own page on **:8083**: people from above, the named transcript, the decisions. Click a person to name them. Also `/people.json`, `/people` (SSE), `/conversation.json`, `POST /people/name {"pid": 2, "name": "…"}`. |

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
