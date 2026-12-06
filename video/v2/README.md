# Project video, version 2: `../Keksimperium final pitch.mp4`

The final cut is 1:38. It is committed as `video/Keksimperium final pitch.mp4`; `build_cut.py` writes it to `out/kit2026_v2.mp4`. It is built from the first cut, `video/kit2026_video.mp4` (2:17, see `../README.md`). For building, that file is copied to `src/kit2026_video.mp4`. Times written **V 12.3** are seconds into it.

## What is in this folder

| File | What it does |
|---|---|
| `tdoa_graphic.py` | Builds the graphic "how the deck hears where a sound comes from" (13.8 s). It writes `out/tdoa_graphic.mp4` (no sound) and, with `--vo`, `out/tdoa_graphic_vo.mp4`, which has Hannes' line from V 60.50–74.30 underneath for checking the timing. |
| `build_cut.py` | Builds the new cut. `--scenes` renders the scenes made from photos and clips into `out/scene_*.mp4`; `--assemble` puts it all together with crossfades and Hannes' voice. The timeline is in the code: `--timeline` prints it. |
| `src/` | Source footage, not in git: `kit2026_video.mp4` (the old cut), `heatmaps.mp4` and `talking.mp4` (your two heatmap screen recordings). |
| `heatmap_replay.py` | Draws the sound heatmap over a take's raw camera video. It feeds the take's recorded mic audio through the real `doa_live` and `sound_overlay` code. You are recording the heatmap yourselves, so this is only a fallback. |
| `assets/photo_*.jpg` | The team's photos of the deck (3 and 6: from above; 1, 2 and 4: from the side; 5 and 7: the Jetson, 7 is the one in the graphic). |
| `out/` | Renders. Not in git. |

Needs Python with `numpy scipy opencv-python-headless pillow`, plus ffmpeg. It also needs the takes in `recordings/takes/`, which are copied from the Jetson and not in git.

### The TDOA graphic: what is real

- **The background** is `photo_3.jpg`, the deck from above. The mic rings sit exactly on the three mic boards. Circles in the deck plane are mapped into the photo through those three boards, so the wavefront has the perspective of the photo.
- **The sound** is one real knock on the table, from take 3 at 370.8 s. The card shows the samples of the 3 channels (48 kHz). The first mic hears it first; the others hear it **+0.60 ms** and **+0.76 ms** later, measured by cross-correlation. The deck's own detector (`doa_live.py`) puts the knock at **223°**, and these delays fit 222.4° to within 0.02 ms.
- **Drawn:** only the wavefront. It is shown 2600× slower than sound, and the graphic says so.
- **Timing:** it follows Hannes' line V 60.50–73.30. The first 3.3 s show the Jetson ("…where the real magic happens, where the software is"). Then come the mics ("…take the time difference") and the wavefront hitting mic 1, 2 and 3 ("…to hit each microphone"). The direction arrow comes last ("…where the sound is coming from").
- **Not claimed:** the three mics lie in one plane. They give the **direction** around the deck, not the height or the distance. That is why the graphic says "direction" and not "3D position".

## The new cut (`out/kit2026_v2.mp4`, 1:38)

Only Hannes is heard. None of the clips (heatmap, take 9, the graphic) uses its own sound.

| New | Picture | Sound |
|---|---|---|
| 0:00–0:39 | the old cut V 0–39.0, unchanged (hook, "turn 360", the jackets) | the old cut's sound |
| 0:39–0:42 | **punch-in** (held still) on take 9's raw camera (same take, same camera; the page recording ends at V 39.0) | take 9's mic finishes the sentence the old cut broke off: "…otherwise we might be, **we might have some problems with our funding**" |
| 0:42–0:53 | `photo_1` (the slow push starts once the photo is fully in) with labels as he names the parts: mics, camera, Feather, Pi, servo | V 50.40– "First we start with the hardware … send the data to the Jetson" |
| 0:53–1:06 | `out/tdoa_graphic.mp4` (Jetson, then mics, then wavefront, then direction) | "…the real magic happens … where the sound is coming from" |
| 1:06–1:18 | `heatmaps.mp4` 0:15.0–0:18.7 (the clap; it lags after that), hard cut to `talking.mp4` 0:28–0:36 (Tom and Tim talking), with a side panel | "…we take the video feed … match our face to the person" (–V 84.80) |
| 1:18–1:27 | close-up of a mic board: "80 € and up" vs "2–3 € each" | V 104.80– "normally, if you want a directional microphone … two, three bucks" |
| 1:27–1:35 | diagram: mics + Feather → Pi → Jetson (direction · Whisper · YOLO) → transcript, crossed-out cloud | "all of this is run locally. It doesn't need the internet, it doesn't need anything else." (–V 121.03), then 1 s of quiet |
| 1:35–1:38 | the old "Transcript ready" card (from V 128.1), held 2 s after the command, fade to black. No title card. | "Cookie, meeting end." (V 123.33–124.32) |

How the sound was put together:
- **The old cut's hook is take 9's mic A0**, with three small edits. Measured by cross-correlation: V 0–6 is take 9 + 186.95 s, V 6–31 is + 188.05 s, and V 31–39 is + 190.96 s.
- **The extension comes from that same mic**, take 9 at 229.96–232.95 s. It is flipped in polarity and matched in level to the old cut (+2.5 dB, because the raw mic came out quieter).
- **The voice-over is Hannes' whiteboard take, in three unbroken stretches.** Short gaps separate them, and each stretch fades in and out.
- **The whole track is normalised to −1 dBFS.** The old cut's "Cookie, start meeting" was clipped, which sets the peak.

## Footage you should still shoot

The video so far shows the deck only from its own point of view. A viewer never sees what you built. Every shot below fixes that.

- **A. Opening shot from the outside (0:00, 2–3 s).** The deck on the table and Hannes across from it, filmed from the side at deck height. Ideally run the take with the phone and the page recording at the same time and show them side by side, synced with a clap.
- **B. "Cookie, turn 360" from the outside (≈0:17).** The deck spinning, filmed from the side, cut into the first-person spin or side by side with it. It is the most visible proof of the servo, and it costs 5 seconds.
- **C. Slow orbit around the deck (0:42–0:53, in place of the labelled photo).** Handheld, 10 s, with close-ups of a mic on its arm, the camera with its ribbon cable, the Feather and the servo underneath. The labels are added in the edit. If there is no time, `photo_1` with a slow push and labels will do.
- **D. Live heatmap (1:06): ✅ in the cut** (`heatmaps.mp4`). Optional: an outside view of the same moment, side by side, so the heat visibly sits on the person.
- **E. Mic macro (1:18, in place of the photo close-up).** One SEN0487 board between two fingers, or on its arm next to a coin, for the "two, three bucks" line.
- **F. Offline (1:28, beside or in place of the diagram).** Pull the network cable or switch Wi-Fi off on camera. Then show that a sentence still appears as a speech bubble. Also possible: `ping 1.1.1.1` failing in a terminal.
- **G. Transcript (1:35, before the card).** A screen recording of the status page `:8083`: the `meeting_….md` downloads and opens, large enough to read.
- **H. Team at the end (1:40).** The team at the table, and the deck turns to whoever is speaking. If possible, film **two people** talking in turns. So far all footage shows only Hannes, and two speakers would show what "knows who is talking" means.
