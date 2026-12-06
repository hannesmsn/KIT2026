# Project video: `kit2026_video.mp4`

About 2:18, 1920×1080, H.264 + AAC, about 68 MB.

**What it shows:** the deck's own web page, recorded live (camera with speech bubbles, speaker box, scope and transcript), with the sound from the deck's microphones. The story is a short meeting skit: start the meeting by voice, turn to the room, present the plan at the whiteboard, end the meeting and show the minutes the deck wrote.

| Time | Content | Source |
|---|---|---|
| 0:00 | "Cookie, start meeting", "my name is Hannes", the good news; **"Cookie, turn 360"** to the empty chairs; the deadline for the video | take 9, 186–230 s |
| 0:31 | The plan at the whiteboard: 1 drone shot, 2a hardware, 2b software, 3 other applications (hearing aid, security), 4 what makes it special (cheap mics, runs offline) | take 10, run 1, 242–373 s |
| 2:00 | "I'll send you all the transcript", "Cookie, meeting end" | take 10, 389–403 s |
| 2:04 | The minutes the deck wrote for that meeting (excerpt of `meeting_20261206_075752.md`) | take 10 |
| 2:09 | End card | |

**Cuts:** between Whisper's segments, moved into the actual pause in the sound (no half words); short dissolves between scenes. Parts that follow each other in a take play uncut.

**What is not live:** the title, the chapter tags, the minutes card (the text is the file the deck wrote, cut with "...") and the end card were added in the edit. Everything else is the page as the deck showed it.

**Known flaws:** the deck's microphones sound thin and noisy (they are 12-bit ADC mics); noise reduction helps only so much. In take 10 the page lost its Whisper connection at 404 s, so its own "Transcript ready" box never appeared; the minutes card shows the file instead. The second run of take 10 (with the zoom on the whiteboard) could not be used: the page's camera picture was black from about 6:40 of that take.

## Version 2: `Keksimperium final pitch.mp4` (1:38)

The final pitch video. The skit's opening stays (until "…we might have some problems with our funding"). The whiteboard picture is gone: Hannes' explanation plays as voice-over over technical footage.

- **The hardware:** a labelled photo of the deck.
- **The time differences:** an animated graphic of how the deck hears direction, on a real photo of the deck, with a real knock recorded by the deck.
- **The heatmap:** the team's live heatmap recordings, a clap and two people talking.
- **Cheap mics, offline, transcript:** a close-up of a mic, a diagram of where everything runs, then "Cookie, meeting end" over the transcript card.

How it was made, and how to make it again, is in [`v2/README.md`](v2/README.md) (`python video/v2/build_cut.py`).

## Make it again

The takes are in `recordings/takes/` (not in git: people on camera). On Windows, without ffmpeg:

```
python video/make_video.py
```

It cuts the frames with OpenCV and the sound with numpy (noise reduction, levelling), then `video_render.ps1` muxes both with Windows' own media engine (`Windows.Media.Editing`) at 4 Mbit/s (`VIDEO_KBPS` changes it). The cut list is `EDIT` at the top of `make_video.py`.
