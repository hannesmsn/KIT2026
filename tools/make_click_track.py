#!/usr/bin/env python3
"""Write a click track for distance tests: identical clicks in groups, with
silent gaps to move the speaker (phone) to the next distance.

    python3 tools/make_click_track.py                      -> click_track.wav
    python3 tools/make_click_track.py --groups 5 --clicks 8

Default: 5 s lead-in, then 4 groups of 10 clicks 1.5 s apart, 12 s of silence
between groups. Every click is the same 3 ms burst of band-limited noise
(500-6000 Hz, what a phone speaker can play), so the source level is constant.
tools/dist_compare.py finds the groups again by their gaps.
"""
import argparse
import wave

import numpy as np


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("out", nargs="?", default="click_track.wav")
    p.add_argument("--groups", type=int, default=4)
    p.add_argument("--clicks", type=int, default=10, help="clicks per group")
    p.add_argument("--spacing", type=float, default=1.5, help="s between clicks")
    p.add_argument("--gap", type=float, default=12.0, help="s of silence between groups")
    p.add_argument("--lead", type=float, default=5.0, help="s of silence at the start")
    a = p.parse_args()

    fs = 48000
    n = int(0.003 * fs)
    rng = np.random.default_rng(7)
    noise = rng.standard_normal(4096)
    S = np.fft.rfft(noise)
    f = np.fft.rfftfreq(len(noise), 1 / fs)
    S[(f < 500) | (f > 6000)] = 0
    click = np.fft.irfft(S, len(noise))[:n] * np.hanning(n)
    click *= 0.7 / np.abs(click).max()            # -3 dBFS peak

    total = a.lead + a.groups * a.clicks * a.spacing + (a.groups - 1) * a.gap + 2
    out = np.zeros(int(total * fs))
    t = a.lead
    for g in range(a.groups):
        for _ in range(a.clicks):
            i = int(t * fs)
            out[i:i + n] += click
            t += a.spacing
        t += a.gap
    pcm = (out * 32767).astype("<i2")
    with wave.open(a.out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(fs)
        w.writeframes(pcm.tobytes())
    print(f"wrote {a.out}: {total:.0f} s, {a.groups} groups x {a.clicks} clicks")


if __name__ == "__main__":
    main()
