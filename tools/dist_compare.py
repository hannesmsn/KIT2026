#!/usr/bin/env python3
"""Compare loudness-based distance cues on a recording of clicks at known distances.

    python3 tools/dist_compare.py recordings/dist_<...>.wav --distances 0.5,1,2,3

The recording is a 3-channel WAV (tools/doa_live.py --record) of the click
track from tools/make_click_track.py: groups of identical clicks, one group per
distance, separated by silent gaps. Groups are found by those gaps and matched
to --distances in order.

Cues per click (all from the 300-7000 Hz band, noise floor subtracted):
  direct    energy of the direct sound: first 5 ms after the onset, mean of the
            3 mics. Needs a source of known loudness. Free field: -6 dB per
            doubling of distance.
  peak      peak amplitude in the same window (simplest level measure)
  total     energy of the whole click incl. room echoes (0-150 ms). What a
            plain "loudness" meter sees; flattens out in the reverberant field.
  drr       direct-to-reverberant ratio: direct (0-5 ms) / late (8-150 ms).
            Does not depend on how loud the source is, but on the room.
  ild       level difference between the loudest and quietest mic (direct
            part). Grows only close to the array.

Per cue: mean and spread per distance, fitted slope in dB per doubling of
distance, and the distance error when the cue is calibrated on the other
groups and used to predict the left-out one (leave-one-group-out).
"""
import argparse
import sys

import numpy as np

import doa_live as d
from doa_compare import bandpass, find_onsets


def energy(seg):
    return (seg ** 2).sum(axis=-1)


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("recording", help="3-channel WAV")
    p.add_argument("--distances", required=True, help="m per group, in order, e.g. 0.5,1,2,3")
    p.add_argument("--gap", type=float, default=5.0, help="s of silence that separates groups")
    p.add_argument("--onset-k", type=float, default=8.0,
                   help="click threshold, multiples of the quiet envelope level")
    a = p.parse_args()
    dist = np.array([float(v) for v in a.distances.split(",")])

    x, fs = d.read_wav(a.recording)
    x = x.astype(float)
    y = bandpass(x, fs)
    lo, hi = x.min(axis=1, keepdims=True), x.max(axis=1, keepdims=True)
    ms = lambda v: int(v / 1000 * fs)

    ons = [o for o in find_onsets(y, fs, a.onset_k) if o > ms(80) and o + ms(160) < x.shape[1]]
    if not ons:
        sys.exit("no clicks found")
    groups, g = [], 0
    for i, o in enumerate(ons):
        if i and (o - ons[i - 1]) / fs > a.gap:
            g += 1
        groups.append(g)
    groups = np.array(groups)
    ng = groups.max() + 1
    print(f"{len(ons)} clicks in {ng} groups: " +
          ", ".join(f"{(groups == k).sum()} @ {ons[np.flatnonzero(groups == k)[0]] / fs:.0f} s"
                    for k in range(ng)))
    if ng != len(dist):
        sys.exit(f"found {ng} groups but {len(dist)} distances - check --gap / --onset-k")

    rows, clipped = [], 0
    for o in ons:
        pre = ms(0.5)
        noise = y[:, o - ms(70):o - ms(10)]
        npow = energy(noise) / noise.shape[1]                  # per sample, per mic
        dseg = y[:, o - pre:o + ms(5)]
        lseg = y[:, o + ms(8):o + ms(150)]
        tseg = y[:, o - pre:o + ms(150)]
        Ed = np.maximum(energy(dseg) - npow * dseg.shape[1], 1e-9)
        El = np.maximum(energy(lseg) - npow * lseg.shape[1], 1e-9)
        Et = np.maximum(energy(tseg) - npow * tseg.shape[1], 1e-9)
        w = x[:, o - pre:o + ms(5)]
        if (((w <= lo + 8) | (w >= hi - 8)).sum(axis=1) >= 3).any():
            clipped += 1
        Ld = 10 * np.log10(Ed)
        rows.append({
            "direct": 10 * np.log10(Ed.mean()),
            "peak": 20 * np.log10(np.abs(dseg).max()),
            "total": 10 * np.log10(Et.mean()),
            "drr": 10 * np.log10(Ed.mean() / El.mean()),
            "ild": Ld.max() - Ld.min(),
        })
    if clipped:
        print(f"WARNING: {clipped} clicks clipped - turn the speaker down; level cues are invalid for them")
    cues = list(rows[0])
    F = {c: np.array([r[c] for r in rows]) for c in cues}
    r = dist[groups]
    lr = np.log2(r)

    print("\nmean (spread) per distance, dB:")
    print("cue     " + "".join(f"{v:>13g} m" for v in dist) + "    slope dB/doubling")
    fits = {}
    for c in cues:
        b, a0 = np.polyfit(lr, F[c], 1)
        fits[c] = (a0, b)
        cells = "".join(f"  {F[c][groups == k].mean():7.1f} ({F[c][groups == k].std():4.1f})"
                        for k in range(ng))
        print(f"{c:7s} {cells}    {b:6.1f}")
    print("(theory for direct sound and drr: -6.0; total flattens in a reverberant room)")

    print("\ndistance from each cue, calibrated on the other groups (leave-one-group-out):")
    print("cue      " + "".join(f"{v:>10g} m" for v in dist) + "    median error")
    for c in cues:
        est = np.empty(len(r))
        for k in range(ng):
            m = groups == k
            b, a0 = np.polyfit(lr[~m], F[c][~m], 1)
            est[m] = 2 ** ((F[c][m] - a0) / b) if abs(b) > 1e-6 else np.nan
        rel = np.abs(est - r) / r
        cells = "".join(f"  {np.median(est[groups == k]):8.2f}" for k in range(ng))
        print(f"{c:7s} {cells}      {np.nanmedian(rel) * 100:5.0f} %")


if __name__ == "__main__":
    main()
