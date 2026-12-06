# Always-on transcript: `transcript_log.py`

Writes down everything Whisper hears on the deck, **without any voice command**: each sentence with its time and speaker, as it is said. Runs on the Jetson as `kit2026-transcript` from boot.

- **Files:** `~/kit2026/transcripts/transcript_<date>.md` (one line per sentence: `- **05:07:41** Hannes (270°): Good morning guys`) and `.jsonl` (time as Unix seconds, speaker, direction, text, language). One pair per day; lines are appended live.
- **In the browser:** <http://192.168.55.1:8085/> lists the files (or `localhost:8085` through the ssh tunnel).
- **Time:** when the sentence started (Whisper's `t_start_ns`), Jetson clock.
- **Speaker:** the people service's decision (P1, P2 or the name from "assign name"), read from its `~/kit2026/conversations/conversation_*.jsonl`. A line waits up to 3 s for it, then gets `?` (nobody, or the receiver runs without `--people`).
- **Commands included:** unlike the meeting transcript (`software/voice`, only between "start meeting" and "stop meeting", commands left out), this keeps every sentence, also commands and Whisper's hallucinations ("Thank you." in silence).

```
bash software/transcript/deploy.sh                 # laptop: install / update the service
ssh jetson journalctl -u kit2026-transcript -f
ssh jetson tail -f kit2026/transcripts/transcript_$(date +%Y%m%d).md
```

**Needs:** the camera receiver (`/speech?all`, `software/comms`) and the transcriber; for speakers, the receiver with `--people`.
