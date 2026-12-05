# Multi-person tracking (test stage, simulated only)

`person_tracker.py` keeps each person around the deck in the **room's** frame: bearing = deck bearing + deck angle. It uses YOLO person boxes and the sound overlay's peaks. A person keeps their id while the deck turns away from them, and their voice keeps updating where they are.

**Not wired into the live pipeline yet.** It is only tested against `tools/sim_people.py`.

## Try it out: version "Hannes test", for the Claude session connected to the device

Two changes to test on the real deck, **in this order**. Write what you find under each part: what worked, what didn't, numbers.

### Part 1: two-person tracking (this folder)

1. **Simulation first** (laptop or Jetson, numpy only):
   - `python software/tracking/person_tracker.py`: the self-test should print `all ok`.
   - `python tools/sim_people.py --scenario table --scenario behind`: compare with the table under "Simulation" below.
   - Optional, needs matplotlib: `python tools/sim_people.py --scenario behind --anim behind.gif` shows whether the ids stay on the right people.
2. **Wire it in** (it isn't yet). In `software/comms/jetson/camera_receiver.py`, next to the sound overlay:
   - each detection result: `tracker.camera(t, deck_angle, boxes_to_people(dets, overlay.cam, overlay._flipped()))`;
   - each ring: `tracker.sound(t, deck_angle, overlay.sources())`;
   - the deck angle is the second value of `overlay._deck_at(t_ns)`, from follow_speaker's feed; with the servo off, it is 0.

   Log `tracker.people(t)` and `tracker.events`, or serve them as `/people`. Deploy with `software/comms/deploy.sh`.
3. **Two people on the deck:**
   - **a.** Both in the picture, taking turns talking. Does each keep one id, and is the speaker right?
   - **b.** Switch "Turn to the speaker" on and seat them about 90–150° apart, so the deck turns between them. When the camera comes back to someone, do they still have their id?
   - **c.** One person sits behind the deck and talks. Do they show up as `heard`, and become `seen` with the same id once the deck turns to them?
   - **d.** A phone plays speech or music where nobody sits. Does it end up as `sound` and stop pulling the deck?
   - **e.** The two people walk past each other in the picture. Do their ids swap?

   For each test, note the id changes from `tracker.events`.

### Part 2: distance tracking (`tools/point_map.py`, `tools/dist_map.py`)

How these tools work is in the main README ("Distance map", "3D point map"). They read the Feather over USB, so plug it into the laptop, or stop the Pi's forwarder first: `ssh pi sudo systemctl stop kit2026-mic-forwarder`.

1. **Simulation:** `python3 tools/point_map_simtest.py` (about 45 s; it should pass) and `python3 tools/point_map.py --selftest`.
2. **Calibrate:** `python3 tools/point_map.py --calibrate`. Snap your fingers 12 times, 30–50 cm straight above the middle of the deck. This writes `recordings/level_cal.json`.
3. **Measured spots:** run `python3 tools/point_map.py --save` and snap or clap at taped spots:
   - 0.5, 1, 1.5 and 2 m from the deck's centre;
   - straight ahead of the camera and 90° to the side;
   - at mic height and about 30 cm above.

   Compare bearing, elevation and distance with the tape measure. The free-field distance (`dist_map.py`'s method) is printed alongside, for comparison.
4. Expectation from simulation: distance usable up to about 1–1.5 m, and worse with echoes at 2 m. Note how far it really works, and whether claps clip (clipped sounds get no distance).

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

In `camera_receiver.py`, next to the sound overlay:
1. Each detection result: `tracker.camera(t, deck_angle, boxes_to_people(dets, overlay.cam, overlay._flipped()))`.
2. Each ring: `tracker.sound(t, deck_angle, overlay.sources())`. The deck angle is the second value of `SoundOverlay._deck_at(t_ns)`, the follow_speaker feed.
3. Serve `people()` as an SSE stream.

The page's bubbles and `follow_speaker.py` could then use its ids and `speaker()`.
