# Who is who, and who said what: findings

Status (2026-12-06): written and tested in simulation only. Nothing has run on the Jetson yet, and real camera crops are untested. Code is in `software/tracking/`: `appearance.py`, `identity.py`, `conversation.py` and `people_service.py`. The bench is `tools/sim_identity.py`. Usage and file details are in [tracking/README.md](tracking/README.md#identities-and-who-said-what-test-stage-simulated-only-not-run-on-the-jetson-yet).

## The question

Can the Jetson recognise the people around it, give each one a lasting ID, and use that ID to label each Whisper sentence with the person who said it?

The hard part: the deck spins. The camera sees each person only now and then, often for a fraction of a second. Following a person's movement from frame to frame (classic tracking) fails as soon as the camera looks away. Meanwhile people walk, swap seats, leave and come back.

## Answer in short

Yes, partly. What works:

- **Each person gets one identity.** It stays the same whether the camera is looking at them or not.
- **Two cues decide who is who.** Appearance (colours of hair, top and trousers) carries the identity across the gaps when the camera looks away. Position covers people who are only heard. Neither cue is enough alone.
- **Each sentence is judged at the moment it was spoken.** That is 0.5–3 s before Whisper delivers it, when the deck may already have turned.

In simulation this labels 86–98 % of sentences correctly for seated groups, including a voice from behind the deck. Moving crowds are much harder (27–66 %). In every scene it does better than using the tracker's IDs directly.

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

- **A box is used only if it is good.** It must be at least 56 px tall, have detector confidence of 0.45 or more, overlap other people by 15 % or less, not be cut off at the frame edge, and be taken while the deck turns slower than 60°/s.
- **A sample is learned only if it looks like the identity already.** Without this rule, identities were 72–76 % pure: their stored looks contained other people. With it, they are 82–100 % pure.
- **Switch detection.** If a track's last crops stop looking like its identity, the tracker probably slid the track onto another person, so the binding is cut.
- **A new identity needs 3 consistent fresh samples.** One odd crop does not create a phantom person.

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

## Results (simulation, 4 seeds, `tools/sim_identity.py`)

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
- **Similar clothes.** Colour histograms can't tell apart two people in plain dark clothes. That needs a person re-ID network. The TensorRT runner (`TrtReidEmbedder`, `--people-reid model.onnx`) is written but untested, and there is no model yet. Faces are not used.
- **Walkers.** When the tracker slides a track from one walker to another, the identity follows it until 3 good crops disagree. Good crops are rare while people cross or the deck turns.
- **Never-seen voices.** A voice that is heard but never seen stays "voice at X°".
- **Deck angle.** Everything assumes the overlay receives the deck angle from `follow_speaker.py` / `spin_panorama.py`. Without it, the "room" frame is just the deck's frame and positions are meaningless while it spins.

## Next steps

1. **First run on the Jetson.**
   - Run `deploy.sh jetson` and start the receiver with `--people`.
   - Open http://192.168.55.1:8083/.
   - Check the same-person similarity on real crops.
   - Check that the grey-world balance holds in the real room.
   - Check the "by look" / "by place" decisions in the page's log.
2. **Tune on real data.** The appearance score midpoint (0.55), the learn gate (0.5) and the switch threshold (0.4) were set on rendered people.
3. **Person re-ID model.** Export a small model, e.g. OSNet at 256×128, to ONNX, build it with TensorRT, and compare it with the colour descriptor on real crops.
4. **Record a labelled session.** A few minutes of real conversation, with who spoke when written down by hand, would replace the simulation as the benchmark.
