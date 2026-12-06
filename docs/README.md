# Docs

Background and explainers. Open the HTML pages straight in a browser.

| File | What |
|---|---|
| [`sound-detection-physics.html`](sound-detection-physics.html) | How three microphones find a direction: one clap reaching the mics at different times, the delays as the deck turns, how the mic pairs vote on a direction, and the limits of this rig |
| [`pipeline.html`](pipeline.html) | The first pipeline design: what spins and what stands still, how audio and the servo angle meet on one clock, and what the Jetson does per frame |
| [`research-rotating-mic-array.md`](research-rotating-mic-array.md) | Literature and physics behind spinning a small mic array: TDOA, GCC-PHAT / SRP-PHAT, spatial aliasing, Doppler, and published rotating-array systems, with sources |
| [`images/`](images/) | Pictures used in the READMEs, taken from the project video |

The two HTML pages were drawn for the first rig, with the mics on a 70 mm radius; the built deck has them on 150 mm,
the radius the research notes assume. The physics is the same.

Results and findings for each part of the system are in the READMEs next to the code, e.g.
[`software/tracking/FINDINGS.md`](../software/tracking/FINDINGS.md) for people identification and
[`software/whisper/README.md`](../software/whisper/README.md) for speech recognition.
