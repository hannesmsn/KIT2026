# Voice commands: `voice_commands.py`

> **Don't use the voice commands.** Don't run `deploy.sh` here, and don't install or start `kit2026-voice` on the Jetson.

Say the wake word, then a command: **"Keksimperium, start meeting"** or **"Cookie Empire, turn left 45"**. Runs on the Jetson next to the camera receiver (`software/comms`) and the transcriber (`software/whisper`), and switches what the camera page switches.

## Commands

English or German. The wake word may come before or after the command.

| Say | What happens |
|---|---|
| **start meeting** / Meeting starten | marking on, meeting transcript on (file in `~/kit2026/meetings`), the page shows its transcript |
| **stop meeting** / Meeting beenden | meeting transcript off; the file stays |
| **start tracking** / verfolgen | the deck turns to whoever speaks (the page's **Follow speaker** switch) + marking on |
| **stop tracking** | turning off + marking off |
| **start marking** / markieren | orange box and speech bubble on whoever speaks |
| **stop marking** | marking off |
| **no turns** / nicht drehen | turning off; a turn on the way is cancelled |
| **turn 30** / dreh dich 30 Grad | 30° to the right. **turn left 45**, **turn -45**, **45 Grad links**: to the left. **turn right** alone: 90°. Always the short way round (turn 250 = 110° left) |
| **turn around** / dreh dich um | 180° |
| **look at me** / schau mich an | turns the camera to whoever said it (the direction their voice came from) |
| **german** / **english** | the language Whisper listens for |
| **filter on** / **filter off** | the speech filter (only the speaker's direction) |
| **help** / Hilfe | the camera page lists the commands |
| **stop** / stopp / halt | everything off: turning, marking, meeting |

Turning and "look at me" switch following off first; otherwise the follower would turn straight back to the loudest speaker. Numbers can be digits or words ("ninety", "fünfundvierzig").

**Feedback:** the camera page shows the last command for 8 s next to the follow switch (red, with the words heard, when it wasn't understood). The status page <http://192.168.55.1:8083/> lists every command heard, the meetings to download, and has a box to type a command.

## Run

```
bash software/voice/deploy.sh      # laptop: installs the service kit2026-voice on the Jetson
ssh jetson journalctl -u kit2026-voice -f

# by hand on the Jetson (stop the service first)
cd ~/kit2026/voice
python3 voice_commands.py                 # listen and act
python3 voice_commands.py --dry-run       # listen, log what it would switch, change nothing
python3 voice_commands.py --say "turn left 45"    # one command, typed (wake word optional)
python3 voice_commands.py --selftest      # offline test of the parser and the actions
```
From the laptop: `python3 software/voice/voice_commands.py --receiver http://192.168.55.1:8080 --dry-run`.

**Needs**, deployed with this version: the camera receiver (`software/comms/deploy.sh jetson`: `/modes`, turn requests, the **Mark speaker** switch), the follower (`software/servo/deploy.sh`: turn requests) and the transcriber. Commands are heard on every transcriber input, also the laptop mic (`laptop_mic.py`), but "look at me" needs a deck mic (the laptop mic has no direction).

## How it works

- **Input:** every final Whisper result through the camera receiver's `/speech?all` (with `deg_now`, the direction in the deck's frame now). Partials are ignored, so a command acts once the sentence is over (about 1–2 s). A final that comes again (crosstalk revision) and the same command from a second stream within 3 s count once.
- **Wake word:** one to three neighbouring words that, joined, come within a difflib ratio of 0.82 (`--wake-ratio`) of "keksimperium", "cookieempire" or a few spellings Whisper uses ("Keks-Imperium", "Kecks Imperium", "Kuki Empire", "Kexemperium"). "Das Imperium" or "Imperium" alone don't count. On start, "Keksimperium, Cookie Empire" is added to Whisper's **Expected words** (camera page setting `prompt`), which makes Whisper spell them right; `--no-prompt` leaves the setting alone.
- **Switching:** HTTP to the camera receiver: `POST /follow {"enabled"}` and `{"turn": deg}`, `POST /modes {"marking", "meeting", "voice"}`, `POST /speech_filter`, `POST /settings {"language"}`. See `software/comms/README.md`.
- **Meeting transcript:** `meeting_<date>_<time>.md` for people and `.jsonl` for programs: time, speaker, direction, text. Commands are left out. Speakers are told apart by the direction of their voice: within 25° (`--speaker-sep`) of a known speaker it is them, otherwise "Person N". Directions are kept in the room's frame with the deck's turn from the sound overlay (`/sound.json` `deck`), so a turn of the deck doesn't relabel everyone, as far as the overlay knows the turn. The laptop mic is labelled "Laptop mic".

## Tested

**2026-12-06, laptop only, not yet on the Jetson or with real voices:**
- `--selftest` passes: 47 sentences (wake word spellings, every command in English and German, number words, sentences without the wake word) and the actions against a fake receiver (meeting with two speakers by direction, the same command from two streams once).
- The real camera receiver HTTP code (GStreamer stubbed out), `follow_speaker.py --dry-run --web --invert` and this script together: "start tracking" switched following on and marking on; "turn left 45" made the follower take the servo, turn 45° left and let go; "stop" switched everything off.

**Still to check on the deck:** how Whisper spells the wake word in the room (adjust `WAKE_FORMS` or `--wake-ratio` from the status page's "Heard" list), and the turn direction on the real servo.
