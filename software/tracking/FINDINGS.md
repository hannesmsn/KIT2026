# Who is who, and who said what: findings

Status (2026-12-06, night): second round done, ready for the first test on the deck ([TEST_PLAN.md](TEST_PLAN.md)). Still tested in simulation and in the laptop preview of the camera page only: nothing has run on the Jetson, and real camera crops are untested. Code is in `software/tracking/`: `appearance.py`, `identity.py`, `conversation.py` and `people_service.py`. The bench is `tools/sim_identity.py`, the replay of recorded sessions `tools/replay_people.py`. Usage and file details are in [README.md](README.md#identities-and-who-said-what-test-stage-simulated-only-not-run-on-the-jetson-yet).

## The question

Can the Jetson recognise the people around it, give each one a lasting ID, and use that ID to label each Whisper sentence with the person who said it?

The hard part: the deck spins. The camera sees each person only now and then, often for a fraction of a second. Following a person's movement from frame to frame (classic tracking) fails as soon as the camera looks away. Meanwhile people walk, swap seats, leave and come back.

## Answer in short

Yes, partly. What works:

- **Each person gets one identity.** It stays the same whether the camera is looking at them or not.
- **Two cues decide who is who.** Appearance (colours of hair, top and trousers) carries the identity across the gaps when the camera looks away. Position covers people who are only heard. Neither cue is enough alone.
- **Each sentence is judged at the moment it was spoken.** That is 0.5–3 s before Whisper delivers it, when the deck may already have turned.

In simulation, after the second round: for seated groups, including a meeting where people slowly change seats, 85–92 % of the people in the picture show the right name and 88–90 % of sentences go to the right person (100 % for a voice from behind the deck). Moving crowds are harder (46–80 % of sentences). In every scene it does better than using the tracker's IDs directly. Real camera crops are the big unknown; the people page measures how well appearance separates the people in the room as it runs.

## What we found

### 1. Position alone is not enough, and neither is appearance alone

| Cue | Good at | Fails when |
|---|---|---|
| Position (room bearing = deck bearing + deck angle) | People who sit still; voices heard but not seen | Someone walks while unseen, two people swap seats, or the tracker forgets a track |
| Appearance (clothes and hair colour) | Recognising someone after any gap, wherever they are now | Bad crops (small, cut off, overlapped, motion blur), similar clothes, a person never seen |

The bench confirms this. Adding position-based identities on top of the tracker barely helps (table: 85 % → 85 %), because Hannes' tracker already remembers seated people by position. The gain comes from appearance: 88 % at the table, 98 % with the voice from behind the deck, 66 % at the party instead of 45 %.

### 2. How much position can be trusted depends on time and movement

A fixed position tolerance either blocks re-identification (if too tight) or mixes people up (if too loose). What worked:

- **The position tolerance grows with time unseen.** It grows faster for someone who was walking the last time they were seen.
- **A 10 % "could be anywhere now" share.** This sets a floor on the position penalty, so position can never outvote a clear appearance match. An earlier version clipped the position score instead, and it stopped people from being re-identified after they moved.

### 3. Lighting is the main problem for appearance, and a cheap fix handles most of it

As the deck turns from a window to a lamp, the same shirt changes colour and brightness. The fix is a grey-world balance of the whole frame toward a fixed grey before taking the colour histograms. It cancels both exposure and colour cast. Before it, same-person and different-person similarities overlapped heavily. After it, on rendered people:

- Same person: median similarity 0.88 (10th percentile 0.66).
- Different people: median 0.23 (90th percentile 0.30).

Real YOLO crops will spread more because of pose, arms, partial views and blur.

### 4. Only good crops should count

Most crops from a spinning camera are bad. An identity built from bad crops goes wrong and stays wrong. Rules that mattered:

- **A box is used only if it is good.** It must be at least 56 px tall, have detector confidence of 0.45 or more, overlap other people by 15 % or less, and be taken while the deck turns slower than 60°/s. A box cut off at the left or right edge counts only if most of the person is in it (see 14).
- **A sample is learned only if it looks like the identity already.** Without this rule, identities were 72–76 % pure: their stored looks contained other people. With it, they are 82–100 % pure.
- **Switch detection.** If a track's last crops stop looking like its identity, the tracker probably slid the track onto another person, so the binding is cut.
- **A new identity needs 3 consistent fresh samples.** One odd crop does not create a phantom person. Since 2026-12-06, a track the camera has seen for 2 s without them gets one anyway, by place (`new_blind_s`): on the deck, people at the picture's edge or behind someone nearer never gave a good crop and stayed nameless boxes.

### 5. Assign everyone at once

Tracks are matched to identities jointly with the Hungarian algorithm, so two tracks can never both be P2. The current binding gets a bonus, so one bad crop changes nothing. Identities that were never seen at the same time and look alike are merged. That fixes the case where someone came back and briefly got a second identity.

### 6. Timing matters for who said what

Each sentence comes with `t_start_ns`/`t_end_ns` (Jetson monotonic time) and the stream's bearing in the deck frame. To attribute it:

- **Convert the bearing at the moment the words were spoken.** Room bearing = deck bearing + the deck angle then, looked up in the deck-angle history. The deck angle at the time Whisper delivers the sentence would be wrong.
- **Compare against 40 s of history.** For each tracked person it records where they were and whether the mics heard them talking.
- **Score each person by closeness to the bearing times talk evidence.**
- **A voice behind the deck gets its name later.** Its track has no identity until the camera turns there. The line keeps the track ID, and earlier lines show the name once the track gets an identity. This gives the "behind" scene 98 % instead of 85 %.

### 7. Count split identities as errors when measuring

The first metric rewarded giving each person many IDs: every fragment looked "pure". The bench now pairs names and people one to one, the way diarisation is scored. A person split into three names counts as wrong for two of them. All numbers here use that metric.

## Second round: ready for 4 people on the deck

The goal for the first test: at least 4 people each keep one name while the deck turns to whoever speaks and people shift around slowly. Nobody runs. A new bench scene, **meeting**, models it: 5 people seated, one shifts 35° along the table, one walks over to another place, one leaves for 15 s and comes back to a different seat. The bench now also scores **shown**: of the people in the picture, the share whose name on the page is theirs. The tracker gets the deck angle 30 ms late with a slowly drifting 0.5° offset, as a real servo feed would arrive.

### 8. The main failure was polluted galleries, not similar-looking people

Two people who looked nothing alike (similarity 0.22) still traded names. The trace showed why:
- the tracker slid a track onto the neighbour (mostly while the deck turned, when no crop is good enough to check);
- the identity learned a few of the neighbour's crops;
- it compared each crop with its 3 best gallery matches, so those few stray crops were enough to make the neighbour "look like" it;
- its remembered position followed the wrong track too, so place agreed as well.

What fixed it:
- **Learn only from confirmed crops:** an identity learns from a track only while that track's look confirms it, not while it is bound by place alone.
- **Undo a slide:** when a track's last 3 crops don't look like its identity, the binding is cut at once. The crops learned from that track lately that don't fit the rest are taken back out, and the identity's place goes back to where its look last confirmed it.
- **Robust comparison:** each crop is compared with the mean of its best matches over a fifth of the gallery, not its best 3.
- **Self-cleaning galleries:** a gallery drops crops that don't fit itself.

A wrong person's name on someone now shows in 2–3 % of the frames (it was 6–13 % in the hardest runs).

### 9. Stale tracks were holding on to names

When someone was heard before being seen, or found again after the deck turned away, the tracker sometimes kept their old "remembered" track next to a new one. That old track kept the name, because the current binding gets a bonus and its stored crops still matched, so the person in view got a second name. Fixes:
- The bonus fades while a track goes unseen.
- A track in view that clearly looks like someone whose name sits on a track out of sight takes the name, and the tracker folds the old track into it.
- "Seen at the same time" (which blocks merging two names for good) only counts when both looks are confirmed, so a slid track can't block the merge that later fixes the split.

### 10. Thresholds now come from the room, not from rendered people

The appearance thresholds were tuned on rendered people, and a re-ID network would have a different scale altogether. Two kinds of comparisons come for free while it runs:
- *same person:* a track's new crop against its own crops from before a break, at least 2 s earlier (until 2026-12-06: from a moment ago, see 14);
- *different people:* two people in the same frame.

From those it sets the score's midpoint and scale, the learning gate, the switch threshold and the merge threshold. In every simulated scene it lands on what was tuned by hand (threshold 0.58–0.61). On the deck, the people page shows the measured numbers and a verdict (good / fair / poor), so the first minutes of the test answer the biggest open question: does colour tell these people apart?

### 11. Bands in body proportions, not shares of the box

A seated person behind a table gives a short box; standing up, a tall one. Fixed shares of the box's height then put the shirt into the "legs" band for one and not the other. Measuring the bands in units of the box's width from the top (head 0.45 w, torso the next 1.05 w) fixes that.

On rendered people sitting and standing, in front of different walls and sometimes in another seat, d′ (how far apart same-person and different-people similarities are, in units of their spread) went from 3.7 to 10.7. Pixels near the box's sides that match the wall beside it count less; that made no difference in the simulation, and it is built so it can't remove a shirt that happens to be the wall's colour.

### 12. The deck angle's timing matters for the tracker

A 30 ms late deck angle while the deck turns at up to 120°/s is several degrees of error for everyone in the frame. On the meeting scene it cut the tracker's own ids from 76 % to 53 % right; the identity layer covered most of it, 90 % → 87 %. Counting camera bearings as less precise while the deck turns helps: the tracker assumes a frame's deck angle may be 20 ms off, so a turn at 120°/s adds 2.4° to the measurement noise.

Taking out the shift a whole frame shares before matching did not help, and was removed.

### 13. What did not work

- **Waiting for a crop:** letting a new track wait up to 2 s for a crop before the tracker takes it for someone out of sight. Fewer wrong merges, but more people without a name for longer: 80 % shown instead of 86 %.
- **Naming without a crop:** giving someone a name after 1.5 s in view without any good crop. More split names, so it was taken out.

### 14. First look at the live deck (2026-12-06): crops at the edge, and a calibration that measured near-copies

With two people seated at the table, only one of six names was held by look; the rest were held by place and kept swapping (P2 ↔ P7). Two causes:

- **No crops at all for people at the edge.** Both people sat so close that their boxes touched the picture's left and right edge, and `quality()` dropped every box cut there. Now a cut box counts, at 0.6 of the score, if most of the person is in it: head inside, cut on one side only, at least 112 px tall, 1.3–3.5× as tall as wide (the two seated people: 1.57; an arm reaching in from the side, from an earlier recording: about 1.1). Its colour bands are laid out on the box the whole person would have.
- **Thresholds from near-copies.** *Same person* compared a crop with the same track's crops 0.4–1 s before: 0.97 on the deck, so the midpoint went to 0.71 and the merge threshold to 0.89. A person seen again after the deck turned away scored 0.6–0.67 against their own name: a new name, and no merge. Now *same person* only counts a track's crops from before a break (no crop for 1 s or more), at least 2 s apart: what re-identification actually has to do.

On the simulation bench (4 seeds) the new calibration changes nothing but walkers (names per person 6.25 → 5.65, sentences 39 → 38 %): rendered people look the same after a break as before it, so the bench can't show the live problem, only that nothing got worse. Deployed 2026-12-06 11:24; in the first 110 frames after it, 203 crops counted (before: none of the two seated people's). Whether names now hold needs a recording with people.

**Rotation: frames were paired with a deck angle 0.13 s too new.** Re-ID worked while the deck stood still. Recorded with turns up to 400 °/s (20261206_114754): seated people's room bearings line up best through turns when each frame takes the deck angle from 0.12–0.16 s before its capture time (mean miss 3.8° instead of 5.6°). So the first frames after a stop counted as still while the picture was still turning: boxes off by rate × 0.13 s, smeared crops learned. `PeopleService` now looks the angle up `cam_lag_s` = 0.13 s earlier, and `quality()` gets the fastest rate of the last `settle_s` = 0.2 s. After deploying, a second recording (20261206_115135) fits best at −0.04 s, which is within noise. Turns themselves still carry names by place only: the tracker ignores frames while the deck turns faster than 10 °/s.

### Second-round results (simulation, 4 seeds)

| Scene | Tracker ids alone: shown / said | First version: shown / said | **Now: shown / said** | Names per person (now) |
|---|---|---|---|---|
| **Meeting** (5 seated, 2 change seats slowly, 1 leaves and comes back) | 61 % / 60 % | 72 % / 74 % | **85 % / 88 %** | 2.40 |
| 4 people at a table, deck follows the speaker | 78 % / 73 % | 77 % / 85 % | **92 % / 90 %** | **1.00** |
| Party: 6 sitting, walking, entering, leaving | 36 % / 39 % | 59 % / 56 % | **82 % / 80 %** | 3.62 |
| 5 people wandering | 26 % / 22 % | 47 % / 36 % | **75 % / 46 %** | 5.6 |
| Two people crossing | 63 % / 48 % | 92 % / 61 % | **96 % / 61 %** | 1.92 |
| Voice behind the deck (radio) | 56 % / 62 % | 87 % / 92 % | **90 % / 100 %** | 1.83 |

**shown** is the share of people in the picture whose name on the page is theirs; **said** is the share of sentences given to the right person. The first version is the committed one from before this round, run on the same bench (with the deck-angle error and the walls), so the columns compare directly. These numbers are lower than the first round's table further down because the bench is harder now.

- **Twins:** with two people in the same shirt colour (`--twins`), meeting is 75 % shown / 78 % said and table 87 % / 84 %. Colour alone can't fix that; a re-ID network should.
- **Without deck-angle error:** meeting 86 % / 88 %, table 93 % / 92 %.
- **Cost on the Mac:** about 2–4 ms per frame for everything (vectors 1.7 ms). The people page shows the Jetson's own number.

### What is new around it

- **Names on the camera page:**
  - each box gets the person's name and colour;
  - people out of view get a chip at the side they are on, with how far away;
  - speech bubbles and the transcript carry the name;
  - Bench > View > People renames people and records.
- **Recording and replay:** a session recorded on the deck (every detection result, the deck angle, the sound peaks, the transcriber's events, and every 2nd frame as JPEG) replays on the laptop with any embedder or parameters. A contact sheet shows each name's crops over time, to check by eye.
- **Re-ID network, on the deck since 2026-12-06:** colour + OSNet-AIN x1.0 (MSMT17), exported with `tools/export_reid.py` and run with TensorRT: 12 ms for 1 crop, 28 ms for 4. Model choice, GPU headroom and costs are in [README.md](README.md#re-id-network-on-the-deck-since-2026-12-06).
- **Without mics:** the people service works without the mics running; it makes its own camera model.
- **Starts with the receiver:** the receiver's service file now includes `--people`.

## Results of the first round (simulation, 4 seeds, no deck-angle error)

Share of sentences given to the right person:

| Scene | Tracker IDs alone | Identities (position + appearance) | IDs per real person (tracker → identities) |
|---|---|---|---|
| 4 people at a table, deck follows the speaker | 85 % | **88 %** | 1.31 → 1.12 |
| Same table, deck spinning nonstop | 80 % | **86 %** | 1.56 → 1.19 |
| Voice behind the deck (radio) | 85 % | **98 %** | 1.75 → 1.25 |
| Party: 6 people sitting, walking, entering, leaving | 45 % | **66 %** | 5.50 → 3.46 |
| Two people crossing | 53 % | **64 %** | 2.58 → 2.08 |
| 5 people wandering | 17 % | **27 %** | 13.3 → 7.7 |

- **Two people in the same shirt colour** (`--twins`): about the same; "behind" drops from 98 to 95 %.
- **Tracker matching without appearance** (`--tracker-look off`): party reaches 58 % instead of 66 %.
- **Cost on the Mac:** about 0.6 ms per frame to describe 2 people and 0.5 ms per identity update. There is no extra video decoding: the crops come from the detector's own 640×640 picture.

## Limits

- **Rendered people, not real crops.** The simulation uses flat colours, a simple silhouette and modelled light. Real results will be worse; how much is the first thing to measure.
- **Similar clothes.** Colour histograms can't tell apart two people in plain dark clothes. The deck now also runs a person re-ID network (OSNet-AIN x1.0), but whether it separates real people better than colour has not been measured yet. Faces are not used.
- **Walkers.** When the tracker slides a track from one walker to another, the identity follows it until 3 good crops disagree. Good crops are rare while people cross or the deck turns.
- **Never-seen voices.** A voice that is heard but never seen stays "voice at X°".
- **Deck angle.** Everything assumes the overlay receives the deck angle from `follow_speaker.py` / `spin_panorama.py`. Without it, the "room" frame is just the deck's frame and positions are meaningless while it spins.

## Next steps

1. **First run on the deck:** [TEST_PLAN.md](TEST_PLAN.md). Deploy, 4 people, about 15 minutes, recorded. The appearance verdict on the people page answers within minutes whether colour is enough in that room.
2. **Tune on the recording:** `tools/replay_people.py` replays the session in seconds with other parameters or descriptors, and its contact sheet shows whether each name is one person.
3. **Person re-ID model:** running on the deck (colour + OSNet-AIN). Compare `color`, the network alone and both on a recording with people (`tools/replay_people.py --embedder ...`), and keep whichever separates them best.
4. **Label the recording:** write down who sat where and who spoke when; that turns the recording into the benchmark instead of the simulation.
