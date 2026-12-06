#!/usr/bin/env python3
"""Does tools/sim_people.py's sound model match the real sound chain? Two talkers, simulated audio.

sim_people.py doesn't simulate audio. It models what the sound overlay's sources() reports:
each talker a peak (85 % of rings, 3 deg noise, 2 deg bias per person) from 0.2 s after
they start to 0.5 s after they stop; talkers within 20 deg merge; 3 % of rings get a
spurious peak. This script measures those numbers on the real chain.

Two seated talkers (speech-like voices, low and high) take turns, sometimes overlapping, in
tools/sim_room.py's room (walls reflecting 75 %), the deck still. The chain is
tools/doa_live.py's detector and SoundMapSender into sound_overlay.py's SoundOverlay, as in
tools/multi_source_bench.py, with SoundOverlay.snapshot()["sources"] read 12 times a
second, as the tracker would read sources().

    python tools/sound_model_check.py                 separations 20, 40, 90, 150, 180 deg, 2 seeds (needs scipy)
    python tools/sound_model_check.py --seps 30 60 --seeds 3 --seconds 30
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
import doa_live as D                 # noqa: E402
import multi_source_bench as MB      # noqa: E402
import sim_room as S                 # noqa: E402
import sound_overlay as SO           # noqa: E402

RING_DT = 1 / 12


def wrap(a):
    return (np.asarray(a, float) + 180) % 360 - 180


def turns(rng, T, overlap=0.15):
    """[(t0, t1, who)] alternating talkers 0/1, 1.5-4 s each, pauses 0.4-1.2 s or overlap."""
    segs, t, who = [], 0.5, 0
    while t < T - 1:
        d = rng.uniform(1.5, 4.0)
        segs.append((t, min(t + d, T), who))
        t += d + (-rng.uniform(0.4, 1.0) if rng.random() < overlap else rng.uniform(0.4, 1.2))
        who = 1 - who
    return segs


def chain_sources(x, fs, adc_rate):
    """[(t, [(deg, rel)], level)] every RING_DT, from the real chain."""
    clock = [0.0]
    SO.time = types.SimpleNamespace(monotonic=lambda: clock[0], monotonic_ns=lambda: int(clock[0] * 1e9))
    args = MB.Args()
    ov = SO.SoundOverlay()
    det = D.make_detector(args, fs, adc_rate, None)
    snd = D.SoundMapSender("127.0.0.1:9", args)

    class Loopback:
        def sendto(self, data, addr):
            msg = json.loads(data)
            clock[0] = msg["idx"] / fs
            ov.feed(msg)
    snd.sock = Loopback()
    det.tap = snd
    xs = x / max(float(np.abs(x).max()), 1e-12) * 1500 + 2048
    out, nxt = [], RING_DT
    for a in range(0, xs.shape[1], det.hop):
        det.feed(xs[:, a:a + det.hop])
        if a / fs >= nxt:
            nxt += RING_DT
            if ov.ring is None:
                continue
            s = ov.snapshot()
            out.append((a / fs, [(p["deg"], p["rel"]) for p in s.get("sources", [])], s.get("level", 0)))
    return out


def run_scene(sep, seed, T):
    rng = np.random.default_rng(seed)
    centre = rng.uniform(0, 360)
    bear = [(centre - sep / 2) % 360, (centre + sep / 2) % 360]
    dist = [rng.uniform(1.2, 1.7), rng.uniform(1.2, 1.7)]
    segs = turns(rng, T)
    n = int(T * S.FS)
    srcs = []
    for who, kind in ((0, "voice"), (1, "voice_hi")):
        s = S.signal(kind, n, rng)
        on = np.zeros(n)
        for t0, t1, w in segs:
            if w == who:
                on[int(t0 * S.FS):int(t1 * S.FS)] = 1.0
        srcs.append((s * on, bear[who], 0.0, dist[who], S.MIC_Z + 0.33))
    x, _ = S.scene(srcs, T, seed, 0.75, 25.0)
    return chain_sources(x, S.FS, S.ADC_RATE), segs, bear


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--seps", type=float, nargs="+", default=[20, 40, 90, 150, 180])
    ap.add_argument("--seeds", type=int, default=2)
    ap.add_argument("--seconds", type=float, default=20.0)
    opt = ap.parse_args()
    t0 = time.time()
    lag_on = {k: [0, 0] for k in (0.1, 0.2, 0.3, 0.5, 1.0)}     # s after start: [found, rings]
    lag_off = {k: [0, 0] for k in (0.1, 0.3, 0.5, 0.8, 1.2)}    # s after stop
    errs, bias = [], []
    det = [0, 0]                       # one talker, >= 0.5 s in: [found, rings]
    spur = [0, 0]                      # peaks > 15 deg from any active / lingering talker
    quiet = [0, 0]                     # rings with peaks while nobody talks (> 1.2 s after)
    both = {}                          # sep -> [two peaks found, rings] while both talk
    single_extra = [0, 0]
    for sep in opt.seps:
        for k in range(opt.seeds):
            rings, segs, bear = run_scene(sep, int(sep * 100 + k), opt.seconds)
            per = [[], []]
            for t, peaks, level in rings:
                act = [w for t0_, t1, w in segs if t0_ <= t < t1]
                for w in (0, 1):
                    mine = [(t0_, t1) for t0_, t1, ww in segs if ww == w]
                    since = [t - a for a, b in mine if a <= t < b]
                    after = [t - b for a, b in mine if b <= t < b + 1.5 and not any(a2 <= t < b2 for a2, b2 in mine)]
                    hit = any(abs(wrap(d - bear[w])) <= 10 for d, _ in peaks)
                    if since:
                        for kk in lag_on:
                            if since[0] < kk:
                                lag_on[kk][0] += hit
                                lag_on[kk][1] += 1
                                break
                    if after:
                        for kk in lag_off:
                            if after[0] < kk:
                                lag_off[kk][0] += hit
                                lag_off[kk][1] += 1
                                break
                    if since and since[0] >= 0.5 and len(act) == 1:
                        det[0] += hit
                        det[1] += 1
                        near = [wrap(d - bear[w]) for d, _ in peaks if abs(wrap(d - bear[w])) <= 10]
                        if near:
                            e = float(min(near, key=abs))
                            errs.append(e)
                            per[w].append(e)
                        other = [d for d, _ in peaks if abs(wrap(d - bear[w])) > 10]
                        single_extra[0] += len(other)
                        single_extra[1] += 1
                if len(act) == 2 and all(any(t - a >= 0.5 for a, b, ww in segs if ww == w and a <= t < b) for w in (0, 1)):
                    b2 = both.setdefault(sep, [0, 0])
                    b2[0] += all(any(abs(wrap(d - bear[w])) <= 10 for d, _ in peaks) for w in (0, 1))
                    b2[1] += 1
                live = [w for t0_, t1, w in segs if t0_ <= t < t1 + 1.2]
                spur[0] += sum(1 for d, _ in peaks if all(abs(wrap(d - bear[w])) > 15 for w in live))
                spur[1] += 1
                if not live:
                    quiet[0] += bool(peaks)
                    quiet[1] += 1
            bias += [float(np.median(p)) for p in per if len(p) > 5]
            print(f"  sep {sep:5.0f} seed {k}: {len(rings)} rings ({time.time() - t0:.0f} s)", flush=True)
    f = lambda a: a[0] / a[1] if a[1] else float("nan")
    e = np.array(errs)
    print("\nmeasured on the chain            sim_people.py assumes")
    print(f"talker found (one talking)  {f(det):5.0%}        85 %")
    print(f"bearing error: std          {np.std(e):5.1f} deg    3 deg noise + 2 deg bias per person")
    print(f"               |median| per talker {np.median(np.abs(bias)):.1f} deg, 90 % of |err| {np.percentile(np.abs(e), 90):.1f} deg")
    print("found, by time since the talker started   (sim: 0 before 0.2 s, then 85 %)")
    print("   " + "  ".join(f"<{k:g}s {f(v):4.0%}" for k, v in lag_on.items()))
    print("found, by time since they stopped         (sim: 85 % until 0.5 s, then 0)")
    print("   " + "  ".join(f"<{k:g}s {f(v):4.0%}" for k, v in lag_off.items()))
    print("both found while both talk, by separation (sim: merge under 20 deg, else both if each found)")
    print("   " + "  ".join(f"{s:g} deg {f(v):4.0%} (n={v[1]})" for s, v in sorted(both.items())))
    print(f"extra peaks with one talker   {f(single_extra):.2f} per ring")
    print(f"spurious peaks (>15 deg from anyone talking or just stopped) {f(spur):.3f} per ring   (sim: 0.03)")
    print(f"rings with a peak in silence  {f(quiet):5.0%}")
    print(f"\n{time.time() - t0:.0f} s")


if __name__ == "__main__":
    main()
