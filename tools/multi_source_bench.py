#!/usr/bin/env python3
"""Does the sound heatmap show two sources as two? A bench on simulated rooms.

Runs the real chain, tools/doa_live.py's Detector and SoundMapSender into
software/comms/jetson/sound_overlay.py's SoundOverlay (no network, simulated clock), on
scenes from tools/sim_room.py, and scores the 360 deg ring the page draws, every 0.1 s
from 1 s on:

  both     share of snapshots where each of two sources has its own visible peak (at
           least 0.3 of the display scale, within 8 deg of the source) with a dip below
           0.75 of the lower peak between them
  any      share of snapshots with a visible peak at any source
  false    visible peaks more than 16 deg from every source, per snapshot

Pairs: two sources 20, 30 and 40 deg apart (equal level, 1.5 / 1.6 m, heads at 1.4 m),
in five combinations: speech-like + speech-like (low and high voice, and two low ones),
babble + babble, music + speech-like, clicks + speech-like. Singles: one source of each
kind, at three bearings, for false peaks. Every variant runs on the same scenes.

    python tools/multi_source_bench.py                     old vs new map
    python tools/multi_source_bench.py --variants new spot3 spot6 hits0 tau1
    python tools/multi_source_bench.py --wav two.wav --truth 265,295   a recording instead

Variants: old (frame weighting, whole lobes, onset boost 0.3: the map before 2026-12),
new (the defaults: per-bin weighting, 4 deg spots, onset boost 0.1), binlobe, framespot,
spot3, spot6, hits0, hits3, tau1 (see VARIANTS).
"""
import argparse
import base64
import json
import os
import sys
import time
import types

import numpy as np

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
sys.path.insert(0, os.path.join(here, "..", "software", "comms", "jetson"))
import doa_live as D          # noqa: E402
import sim_room as S          # noqa: E402
import sound_overlay as SO    # noqa: E402

# name: (SoundMapSender weighting, SoundOverlay keyword arguments)
VARIANTS = {
    "old": ("frame", {"spot": 0, "hit_gain": 0.3}),
    "new": ("bin", {}),
    "binlobe": ("bin", {"spot": 0, "hit_gain": 0.3}),
    "framespot": ("frame", {}),
    "spot3": ("bin", {"spot": 3.0}),
    "spot6": ("bin", {"spot": 6.0}),
    "hits0": ("bin", {"hit_gain": 0.0}),
    "hits3": ("bin", {"hit_gain": 0.3}),
    "tau1": ("bin", {"tau": 1.0}),
}

PAIRS = [("voice", "voice_hi"), ("voice", "voice"), ("babble", "babble"), ("music", "voice"),
         ("clicks", "voice")]
SINGLES = ["voice", "voice_hi", "babble", "music", "clicks", "noise"]


class Args:
    """doa_live's defaults (add_common_args) for the parts the chain uses."""
    radius, mics, range, cal = D.MIC_RADIUS, list(D.MIC_DEG), 1.0, None
    nfft, window, beta, fmin, fmax, gate, rise = 1024, 40.0, 0.7, 300.0, 7000.0, 8.0, 6.0
    map_weighting = "bin"


def run_chain(x, fs, adc_rate, weighting, overlay_kw, every=0.1):
    """x: (3, n) mic signals. Returns [(t s, ring 0..1 as displayed), ...]."""
    clock = [0.0]
    SO.time = types.SimpleNamespace(monotonic=lambda: clock[0],
                                    monotonic_ns=lambda: int(clock[0] * 1e9))
    args = Args()
    args.map_weighting = weighting
    ov = SO.SoundOverlay(**overlay_kw)
    det = D.make_detector(args, fs, adc_rate, None)
    snd = D.SoundMapSender("127.0.0.1:9", args)

    class Loopback:                                  # instead of UDP
        def sendto(self, data, addr):
            msg = json.loads(data)
            clock[0] = msg["idx"] / fs
            ov.feed(msg)
    snd.sock = Loopback()
    det.tap = snd
    xs = x / max(float(np.abs(x).max()), 1e-12) * 1500 + 2048     # like 12-bit ADC counts
    snaps, nxt = [], every
    for a in range(0, xs.shape[1], det.hop):
        det.feed(xs[:, a:a + det.hop])
        if a / fs >= nxt and ov.ring is not None:
            nxt += every
            s = ov.snapshot()
            snaps.append((a / fs, np.frombuffer(base64.b64decode(s["ring"]), np.uint8) / 255.0))
    return snaps


def wrap(a):
    return (np.asarray(a) + 180) % 360 - 180


def visible_peaks(ring, thr=0.3, half=6):
    n = len(ring)
    out = []
    for i in range(n):
        if ring[i] >= thr and ring[i] >= ring[np.arange(i - half, i + half + 1) % n].max():
            if not out or abs(wrap(i - out[-1])) > half:
                out.append(i)
    return out


def score(snaps, truths, t_min=1.0, thr=0.3, tol=8.0, dip=0.75):
    both = anyp = false = n = 0
    for t, ring in snaps:
        if t < t_min or ring.max() < 0.5:
            continue
        n += 1
        pk = visible_peaks(ring, thr)
        found = []
        for tr in truths:
            near = [p for p in pk if abs(wrap(p - tr)) <= tol]
            found.append(max(near, key=lambda p: ring[p]) if near else None)
        ok = [f for f in found if f is not None]
        if len(truths) == 2 and len(ok) == 2 and ok[0] != ok[1]:
            d = int(wrap(ok[1] - ok[0]))
            path = (ok[0] + np.sign(d) * np.arange(abs(d) + 1)) % 360
            if ring[path.astype(int)].min() <= dip * min(ring[ok[0]], ring[ok[1]]):
                both += 1
        anyp += bool(ok)
        false += sum(1 for p in pk if all(abs(wrap(p - tr)) > 2 * tol for tr in truths))
    n = max(n, 1)
    return {"both": both / n, "any": anyp / n, "false": false / n}


def scenes(seconds):
    pairs, singles = [], []
    for kinds in PAIRS:
        for sep in (20, 30, 40):
            for k in (1, 2):
                b0 = 250 + 25 * k
                b1, b2 = b0 - sep / 2, b0 + sep / 2
                x, _ = S.scene([(kinds[0], b1, 0, 1.5, 1.45), (kinds[1], b2, 0, 1.6, 1.4)],
                               seconds, seed=sep * 10 + k)
                pairs.append((kinds, sep, x, [b1, b2]))
    for kind in SINGLES:
        for b in (300, 0, 150):
            x, _ = S.scene([(kind, b, 0, 1.5, 1.45)], seconds - 1, seed=b + 1)
            singles.append((kind, b, x))
    return pairs, singles


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--variants", nargs="+", default=["old", "new"], choices=list(VARIANTS))
    ap.add_argument("--seconds", type=float, default=5.0, help="per simulated scene")
    ap.add_argument("--wav", help="score a 3-mic recording instead of the simulated scenes")
    ap.add_argument("--truth", help="with --wav: the sources' bearings, e.g. 265,295")
    args = ap.parse_args()

    if args.wav:
        x, fs = D.read_wav(args.wav)
        meta = D.read_meta(args.wav, fs)
        truths = [float(v) for v in args.truth.split(",")] if args.truth else []
        for v in args.variants:
            w, kw = VARIANTS[v]
            print(f"{v:10s}", score(run_chain(x, fs, meta["adc_rate"], w, kw), truths))
        return

    t0 = time.time()
    pairs, singles = scenes(args.seconds)
    print(f"{len(pairs)} two-source scenes, {len(singles)} single-source scenes "
          f"({time.time() - t0:.0f} s to simulate)")
    for v in args.variants:
        w, kw = VARIANTS[v]
        res = {}
        for kinds, sep, x, tr in pairs:
            res.setdefault((kinds, sep), []).append(score(run_chain(x, S.FS, S.ADC_RATE, w, kw), tr)["both"])
        fp = [score(run_chain(x, S.FS, S.ADC_RATE, w, kw), [b]) for _, b, x in singles]
        by_sep = {s: np.mean([np.mean(r) for (k, sp), r in res.items() if sp == s]) for s in (20, 30, 40)}
        by_kind = {f"{k[0]}+{k[1]}": np.mean([np.mean(r) for (kk, _), r in res.items() if kk == k])
                   for k in PAIRS}
        print(f"\n{v}: both shown, by separation: "
              + "  ".join(f"{s} deg {b:.2f}" for s, b in by_sep.items())
              + f"   (mean {np.mean(list(by_sep.values())):.2f})")
        print("    by pair: " + "  ".join(f"{k} {b:.2f}" for k, b in by_kind.items()))
        print(f"    single sources: shown {np.mean([f['any'] for f in fp]):.2f}, "
              f"false peaks per snapshot {np.mean([f['false'] for f in fp]):.2f}", flush=True)


if __name__ == "__main__":
    main()
