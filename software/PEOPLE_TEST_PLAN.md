# People identification: test plan for the first run on the deck

Goal: at least 4 people around the deck each keep one name (P1…P4, or names typed in), while the deck turns to whoever speaks and people shift around slowly. Everything below has only run in simulation and in the laptop preview so far. This is the first time on the Jetson with real camera crops.

Background: [PEOPLE_IDENTITY_FINDINGS.md](PEOPLE_IDENTITY_FINDINGS.md). Details: [tracking/README.md](tracking/README.md#identities-and-who-said-what-test-stage-simulated-only-not-run-on-the-jetson-yet).

## 0. Before (on the laptop, 2 minutes)

```bash
python3 software/tracking/appearance.py && python3 software/tracking/identity.py && python3 software/tracking/people_service.py --selftest
```

All three end in `all ok`. To see the page without the deck, run `python3 software/comms/page_preview.py --people` and open http://127.0.0.1:8090/.

## 1. Deploy

```bash
./software/comms/deploy.sh jetson
```

The receiver's service file now starts with `--people`, so names are on as soon as it restarts.

Check the log:

```bash
ssh jetson journalctl -u kit2026-camera-receiver -n 50 | grep -i people
```

You should see these lines:
- `people: on (color)`
- `people: getting detector frames` (once YOLO is loaded)
- `people: picture spans 318.1..221.9 deg`

If something goes wrong, the receiver keeps running without names (`people disabled` in the log). To turn it off, remove `--people` from `/etc/systemd/system/kit2026-camera-receiver.service` and restart the service.

## 2. What to look at

- **Camera page**, http://192.168.55.1:8080/
  - Each person box gets a name chip and a coloured outline.
  - People outside the picture get a chip at the side they are on, with how far away: `‹ P3 70°`. Someone who was in the picture and left shows `gone`.
  - Speech bubbles carry the speaker's name.
  - Under Bench > View there are a **Names** switch and a **People** row: click a name to rename the person, and use **record** to save the session.
- **People page**, http://192.168.55.1:8080/people/
  - A top view of who is where, and the transcript with names.
  - **Does appearance tell them apart?**: `good`, `fair` or `poor`, with the measured similarities. This number decides whether colour is enough in this room.
  - A log of each decision (`track #12 is P2 by look`, `P5 is P2: merged`, …).

## 3. The test (about 15 minutes, record all of it)

Press **record** on the camera page before step 1. Write down the clock time of each step; it helps when going through the recording.

| # | What to do | What should happen |
|---|---|---|
| 1 | 4 people sit around the deck in clearly different tops. Follow speaker on. Each person says a few sentences in turn. | Within a few seconds of first being seen, each person has a name. The names stay while the deck turns away and back. |
| 2 | Name everyone on the People row (click P1 → "Kai", …). | The names show on boxes, side chips, bubbles and the transcript. |
| 3 | Talk for 3 minutes, normal conversation. | Each bubble and transcript line has the right name. Count the wrong ones. |
| 4 | One person slowly leans and shifts their chair about half a metre while in view. | Their name stays on their box the whole time. |
| 5 | One person gets up, walks slowly to an empty place (about 2 m) and sits down. Once in view, once while the deck looks away. | Same name after sitting down, by look (`by look` in the decisions). |
| 6 | Two neighbours swap seats while the deck looks elsewhere. | When the deck turns back, the names follow the people, not the seats. |
| 7 | One person leaves the room for 30 s and comes back to another place. | `gone`, then the same name again. |
| 8 | A 5th person joins. | A new name, P5. Nobody else's name changes. |
| 9 | Optional: two people in similar dark clothes. | This is the known weak spot of colour-only appearance. Note what happens. |

Press **stop recording**. The session is in `~/kit2026/people_rec/<date_time>/`: about 1 GB for 15 minutes (it stops by itself at 4 GB or with 2 GB left on the disk).

## 4. Bring the recording back and replay it

```bash
mkdir -p recordings && scp -r jetson:kit2026/people_rec/<date_time> recordings/
python3 tools/replay_people.py recordings/<date_time> --sheet sheet.html
python3 tools/replay_people.py recordings/<date_time> --embedder color --embedder color-fraction   # compare
```

- The **sheet** shows each name with a sample of its crops over time. One person per row means the identification worked.
- The replay prints the same and different similarities measured on real crops, and the transcript with names.
- Parameters can be changed (`--set stick=4`, `--tracker time_err=0`) and the whole session replayed in seconds, so tuning happens on the laptop.

## 5. What to note during the test

- Wrong names: when, who, and what was happening (deck turning, two people close, someone standing).
- The appearance verdict on the people page after a few minutes (`good` / `fair` / `poor`, d′).
- `ms per frame` at the bottom of the people page (the Jetson's cost; expect under 20 ms).
- Anything odd in the receiver log (`journalctl -u kit2026-camera-receiver -f`).

## Known limits going in

- **Real crops:** colour descriptors were tuned on rendered people. The thresholds now set themselves from the room (same person vs. two people seen at once), but how well colour separates real people is the main unknown. The verdict on the people page answers it within minutes.
- **Similar clothes:** two people in plain dark clothes will be confused by colour. The fix is a person re-ID network (`tools/export_reid.py`, then `--people-reid color+osnet.onnx`). It is prepared but not exported yet, because that needs downloads.
- **Without the deck angle:** if `follow_speaker.py` (or `spin_panorama.py`) isn't running while the deck turns, positions are wrong. Names then rest on appearance alone.
- **Never-seen voices:** a voice the camera never sees stays `voice at X°` in the transcript until the deck looks there.
