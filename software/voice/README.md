# Voice commands: `voice_commands.py`

> **Active again since 2026-12-06** (`kit2026-voice` runs on the Jetson). Status page on **:8084** (8083 is the people page of `camera_receiver.py --people`).

Say the wake word, then a command: **"Keksimperium, start meeting"** or **"Cookie Empire, turn left 45"**. Runs on the Jetson next to the camera receiver (`software/comms`) and the transcriber (`software/whisper`), and switches what the camera page switches.

**Short wake word "Cookie"** (also "Cookies", "Kuki", and "Cook me", as Whisper often hears it): **"Cookie, zoom in"**, **"follow me, Cookie"**. One word, spelled one of these ways (`SHORT_WAKE`). Without a command next to it the sentence counts as ordinary talk ("I like cookies" goes into the meeting transcript, no red "?"). Careful: "cookie" next to a command word ("stop", "off", "turn") in ordinary talk does run it.

## Commands

English or German. The wake word may come before or after the command.

| Say | What happens |
|---|---|
| **start meeting** / Meeting starten | marking on, meeting transcript on (file in `~/kit2026/meetings`), the page shows its transcript, and the deck turns to whoever speaks (**Follow speaker** on) |
| **stop meeting** / Meeting beenden | meeting transcript off (the file stays), turning off |
| **start transcript** / Transkript starten (Mitschrift, Protokoll) | only the transcript: file in `~/kit2026/meetings`, the page shows it. No turning, marking stays as it is |
| **stop transcript** / Transkript beenden | transcript off (the file stays) |
| **show transcript** / Transkript ausgeben | the camera page shows the last transcript's links again: **Open** (in the browser), **Download .md**, **.jsonl**. Also "export the transcript", "zeig / gib das Protokoll aus" |
| **start tracking** / **follow speaker** / verfolgen, folge dem Sprecher | the deck turns to whoever speaks (the page's **Follow speaker** switch) + marking on |
| **stop tracking** | turning off + marking off |
| **start marking** / markieren | orange box and speech bubble on whoever speaks |
| **stop marking** | marking off |
| **no turns** / nicht drehen | turning off; a turn on the way is cancelled |
| **turn 30** / dreh dich 30 Grad | 30° to the right. **turn left 45**, **turn -45**, **45 Grad links**: to the left. **turn right** alone: 90°. Always the short way round (turn 250 = 110° left), except **turn 360** / **turn all around** / full turn / spin around / dreh dich einmal im Kreis: once all the way round (one continuous motion, the follower drives it as 3 × 120° without stopping in between; turn 720: twice) |
| **turn around** / dreh dich um | 180° |
| **look at me** / schau mich an | turns the camera to whoever said it (the direction their voice came from) |
| **watch Anna** / beobachte Anna | keeps Anna in the picture: the deck turns after her whenever she is more than 10° (`--watch-deadband`) off centre, at most every 1.5 s (`--watch-gap`) and not while a turn is on the way. Also **watch person 3** (the page's "P3"), "focus on", "keep an eye on". **follow me** / folge mir / **watch me** / **watch person** alone: whoever said it, and the deck stays on that person while others speak ("start tracking" turns to whoever speaks). Also **follow Anna**. While it follows someone, **their speech bubble only gets what came from their direction** (within 20° of their box); sentences from elsewhere stay out of it, even when the people service gave them to that person. Needs the receiver with `--people`; fails (red) when nobody of that name is tracked |
| **stop watching** / stop following / nicht mehr beobachten | watching off, and turning to the speaker off too. Also ended by stop, turn, look at me, tracking, meeting, no turns |
| **german** / **english** | the language Whisper listens for |
| **filter on** / **filter off** | the speech filter (only the speaker's direction) |
| **assign name Anna** / ich heiße Anna | whoever said it is called Anna from now on: on the camera page, in the speaker log and the transcript. Also "my name is", "call me", "mein Name ist", "Name zuweisen", and the looser "I'm Anna", "I am", "this is", "here's", "ich bin", "hier ist" (these only with a capitalized name that isn't a common word, and only when the sentence holds no other command: "Cookie, I'm sorry" does nothing). Needs the receiver with `--people`. Who said it: the person the people service gave that sentence to; else the person nearest the voice's direction (25°). Fails (red on the page) when the camera hasn't seen the speaker yet |
| **reset speakers** / Sprecher zurücksetzen | forgets **only the speakers**: names, P1/P2… and who said what (`POST /people/reset`; the people logs go on in new files). The people in view get new ids (P1, P2…) at once. Nothing else changes: the people tracking keeps where everyone is, "follow me" stays on the same person, a running meeting goes on and its lines so far keep the names they had. Also "Sprecher zurücksetzen", "forget everyone", "vergiss alle"; "reset" alone does nothing. Needs the receiver with `--people` |
| **zoom in** / reinzoomen, vergrößern | the camera page's digital zoom one step: 1× → 1.5× → 2× → 3×, about the middle of the picture (where "follow me" keeps the person); boxes, bubbles and heatmap zoom along. The page shows "×2 ⟲"; a click there goes back to 1× |
| **zoom out** / rauszoomen, verkleinern | one step back. **zoom reset** / kein Zoom: 1× |
| **up / down / left / right** (hoch, runter, links, rechts, "move left", "nach oben") | zoomed in: moves the view a third of what is in view, up to the edge of the picture. At 1×: left / right turn the deck 90° (as before), up / down fail ("not zoomed in"). "turn left" and angles ("20 Grad rechts") always turn the deck |
| **heatmap out** / Heatmap aus | the camera page's sound display off (the Band / Heatmap / Glow / Off picker). Also "heatmap off", "hide the heatmap" |
| **heatmap on** / zeig die Heatmap | the sound display on, as heatmap |
| **help** / Hilfe | the camera page lists the commands |
| **stop** / stopp / halt | turning, following and the meeting off. **Mark speaker and speech bubbles stay on** ("stop marking" switches them off) |

"Protokoll" and "Mitschrift" mean **start transcript** now (before: start meeting). "Follow me" / "folge mir" stays on the person who said it now (before: start tracking).

**Near misses count too**, the words Whisper writes when it mishears a command word: "start trekking" / "tracing" / "trucking" = start tracking, "marketing" / "parking" = marking, "meating" / "meetin'" = meeting, "trans script" / "transcribing" / "protocol" = transcript, "tern 30" / "torn left" / "30 decrees" = turn, "luke at me" / "look add me" = look at me, "zoo in" = zoom in, "head map" = heatmap, "stob" = stop, "Dutch" = Deutsch, "inglish" = English, "philter" = filter, "speekers" = speakers, "hilf" = help, "wash" / "fokus" = watch, "fallow me" = follow me. The lists are `SOUND_ALIKE` and the `*_WORDS` tuples in `voice_commands.py`; words that only contain one ("estimating", "submitting") don't count.

Turning, "look at me" and "watch" switch following off first; otherwise the follower would turn straight back to the loudest speaker. Numbers can be digits or words ("ninety", "fünfundvierzig").

**At the end of a meeting** (stop meeting, stop transcript, stop) the camera page shows a box **Transcript ready** with the number of lines and speakers and the links **Open**, **Download .md** and **.jsonl** (served by the camera receiver itself on :8080, `/meetings/<name>.html | .md | .jsonl`, so they work through a tunnel that only forwards 8080; `?download=1` downloads). **Open** is a page to read and print. Speakers are the names (or P1, P2…) the people tracking gave each line, also names given later in the meeting; "Person N" (by voice direction) only where it had nobody. × hides it. The page also **downloads the .md by itself** once per meeting (one open page does it, not every tab; the browser may ask once to allow automatic downloads). While a new meeting runs the box is hidden.

The same command twice within 3 s from **another** mic counts once (both deck streams heard it); from the same mic it runs again ("up", "up").

**Feedback:** the camera page shows the last command for 8 s next to the follow switch (red, with the words heard, when it wasn't understood). The status page <http://192.168.55.1:8084/> lists every command heard, the meetings to download, and has a box to type a command.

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

- **Input:** every Whisper result, partials and finals, through the camera receiver's `/speech?all` (with `deg_now`, the direction in the deck's frame now); see "Commands run from Whisper's partial results" below. A final that comes again (crosstalk revision) and the same command from a second stream within 3 s count once.
- **Wake word:** one to three neighbouring words that, joined, come within a difflib ratio of 0.82 (`--wake-ratio`) of "keksimperium", "cookieempire" or a few spellings Whisper uses ("Keks-Imperium", "Kecks Imperium", "Kuki Empire", "Kexemperium"). "Das Imperium" or "Imperium" alone don't count. On start, "Keksimperium, Cookie Empire" is added to Whisper's **Expected words** (camera page setting `prompt`), which makes Whisper spell them right; `--no-prompt` leaves the setting alone.
- **Switching:** HTTP to the camera receiver: `POST /follow {"enabled"}` and `{"turn": deg}`, `POST /modes {"marking", "meeting", "voice"}`, `POST /speech_filter`, `POST /settings {"language"}`. See `software/comms/README.md`.
- **Watch:** a thread looks at `/people.json` every 0.4 s, finds the watched person by their id (the name is looked up once, when the command comes; Whisper spellings within a difflib ratio of 0.75 count) and sends `POST /follow {"enabled": false, "turn": deg}` when they are off centre and `/follow.json` says no turn is on the way (`turning_by_request`). A person who isn't tracked at the moment is waited for. The status page shows who is watched.
- **Commands run from Whisper's partial results**, about once a second while someone is still talking, not only from the final after their pause (on 2026-12-06 commands often sat in 7-12 s utterances and only ran at their end). A command runs at once when at least two more words follow it, or when it ends the partial but more words can't change it: "start meeting", "Meeting beenden", "stop tracking", "look at me", "follow me", "zoom out", "heatmap off", "no turns", "help", "Deutsch" (a mode needs its start or stop word: "Cookie, Meeting" waits, it could still be "Meeting beenden"). Otherwise only when the partial before ended with the same command, so a half-said one ("Cookie, stop" of "stop meeting", "turn left 3" of "30", "watch person" of "watch person 3", a name) doesn't run. Each command runs at most once per utterance, and every command in it runs ("Cookie zoom in, Cookie up": both). `--no-partial-commands`: finals only, as before.
- **Commands over two utterances.** When an utterance ends, its last words and the first words of the next one from the same mic are read together, if the next one starts at most 3 s after it (`CROSS_GAP_S`, from Whisper's speech times). This catches the wake word ending one utterance and the command starting the next ("…Cookie." + "Start meeting."). It also catches a command cut in two ("Cookie Empire, start." + "Tracking.", "Cookie, turn." + "left 45"), the wake word cut in two ("Okay, Cookie" + "Empire, heatmap off"), and the command before the wake word ("Start the meeting." + "Cookie."). It already works from the next utterance's partials, under the same rules as above: at once when two more words follow or settled(), else at its final. Only the next utterance's first 4 words up to its first sentence end count, so "Cookie Empire, hello." + "Nice weather today, we should stop soon." is nothing. A wake word whose own utterance already gave a command adds nothing: "Cookie, turn left." + "45" stays 90° left. A command before the wake word only counts when the wake word is one of the next utterance's first two words with at most one word after it. A short next utterance that was only the rest of a command ("Tracking.") stays out of the meeting transcript. Before, only "wake word + a word or two" + a final of at most 4 words was joined.
- **Meeting transcript:** `meeting_<date>_<time>.md` for people and `.jsonl` for programs: time, speaker, direction, text. Commands are left out, and so is every line that speaks to the deck without a command coming of it (a wake word, or "Cookie" as one of the first two words), e.g. a misheard command. **Who said each line comes from one place, the camera receiver's people service** (`--people`, read from `--people-url`, default `http://127.0.0.1:8083/conversation.json`): P1, P2, ... or the name given with "assign name". A voice it has heard but not seen yet is "Voice 1", "Voice 2", ...; a line it gave to nobody is "?". A line waits until the people service has judged it (at most 3 s), so lines appear about 0.5 s later than before. At "stop meeting" both files are written again with the names known then: a name given later, or a voice seen later, counts for earlier lines too. Only while the people service can't be reached are speakers told apart here, by the direction of their voice: within 25° (`--speaker-sep`) of a known speaker it is them, otherwise "Person N". The camera page's bubbles and transcript already use the same people service's decisions (`/people.json` `said`). Directions are kept in the room's frame with the deck's turn from the sound overlay (`/sound.json` `deck`), so a turn of the deck doesn't relabel everyone, as far as the overlay knows the turn. The laptop mic is labelled "Laptop mic".

## Tested

**2026-12-06, laptop only, not yet on the Jetson or with real voices:**
- `--selftest` passes: 47 sentences (wake word spellings, every command in English and German, number words, sentences without the wake word) and the actions against a fake receiver (meeting with two speakers by direction, the same command from two streams once).
- The real camera receiver HTTP code (GStreamer stubbed out), `follow_speaker.py --dry-run --web --invert` and this script together: "start tracking" switched following on and marking on; "turn left 45" made the follower take the servo, turn 45° left and let go; "stop" switched everything off.

**2026-12-06, laptop only:** `--selftest` with **start transcript** / **stop transcript** and **watch** (parser: 21 more sentences; actions against a fake receiver: watch by name, by number and "watch me", the turn after the person, waiting while a turn is on the way, an unknown name fails, a turn ends watching). Then on the Jetson.

**2026-12-06, laptop only:** **reset speakers** (`people_service.py --selftest`: reset forgets identities, names, turns and the transcript; voice `--selftest`: `POST /people/reset`, a meeting counts the same voice as a new person afterwards) and **heatmap on / out** (8 sentences, `POST /modes {"sound"}`; the page clicks its own style button). The page side is not tried in a browser yet.

**Still to check on the deck:** whether watching turns smoothly or overshoots (then raise `--watch-gap` or `--watch-deadband`); how Whisper spells the wake word in the room (adjust `WAKE_FORMS` or `--wake-ratio` from the status page's "Heard" list), and the turn direction on the real servo.
