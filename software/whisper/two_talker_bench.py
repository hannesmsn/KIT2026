#!/usr/bin/env python3
"""Two people talking at once, end to end: does each get their own transcript?

Mixes two utterances from different directions out of a 3-mic room recording (as
separation_bench.py does: with the real room and array, the sum is what the deck would
have heard), the second starting 0.3-1.5 s after the first, at equal level. Then it runs
the live chain on the mix, in simulated time:

  doa_live Detector + SoundMapSender -> sound_overlay SoundOverlay (heatmap, ring)
  -> SoundOverlay.talkers() every 0.2 s, with a person box at each talker's bearing when
     it is in the picture (as YOLO would give)
  -> doa_live's two speech streams: SpatialFilter toward each talker, weighed against the
     other (stream 2 only while there is a second talker, starting 3 s back)
  -> two Transcribers on one Scheduler, results through PairJudge
     (against whisper-server, finals only)

and the same with the second talker switched off (two_talkers = 0: one stream, the system
before this change). Whisper on each talker's own recording (closest mic) is the
reference.

Scores, per talker (word counts, order ignored):
  heard     share of the talker's reference words that appear in any transcript
  own       share that appear in transcripts tagged with the talker's bearing (the stream
            steered at them), i.e. where the page would put them
  extra     words output per reference word (1.0 = no duplicates or garbage)

    ssh -N -L 8178:127.0.0.1:8178 jetson       (shares the GPU with the live transcriber)
    python software/whisper/two_talker_bench.py --room ROOM.wav --rows compare_ROOM.jsonl
"""
import argparse
import collections
import json
import os
import sys
import threading
import time
import types

import numpy as np

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
sys.path.insert(0, os.path.join(here, "..", "..", "tools"))
sys.path.insert(0, os.path.join(here, "..", "comms", "jetson"))
import compare_mics as M          # noqa: E402
import doa_live as D              # noqa: E402
import separation_bench as SB     # noqa: E402
import sound_overlay as SO        # noqa: E402
import transcriber as T           # noqa: E402

BLOCK = 480                       # 10 ms, as SpeechSender reads
TICK = 0.2                        # SpeechFilterLink's period
T0_NS = 10 ** 10


class Args:
    """doa_live's defaults for the parts the chain uses."""
    radius, mics, range, cal = D.MIC_RADIUS, list(D.MIC_DEG), 1.0, None
    nfft, window, beta, fmin, fmax, gate, rise = 1024, 40.0, 0.7, 300.0, 7000.0, 8.0, 6.0
    map_weighting = "bin"


def box_for(ov, deg, w=0.08):
    """A person box at bearing deg (deck frame), or None outside the picture."""
    if not ov._in_view(deg, 0.0):
        return None
    u = np.linspace(0, 1, 401)
    flipped = ov._flipped()
    az = np.array([ov._picture_az(x, flipped) for x in u])
    k = int(np.argmin(np.abs((az - deg + 180) % 360 - 180)))
    return [max(0.0, u[k] - w / 2), 0.15, min(1.0, u[k] + w / 2), 0.95]


def closest_mic(deg, mics):
    return int(np.argmin([abs((deg - a + 180) % 360 - 180) for a in mics]))


def run_system(mix, fs, meta, talkers_deg, two, url, language, pair_sharp=8.0, floor_db=-30.0,
               tol=0.6, snr_db=7.0, hang_ms=500, nfft=1024, pair_base="mask"):
    """The live chain on mix (3, n), load() scale. Returns (finals kept, control log)."""
    mics, radius, adc = meta["mics"], meta.get("radius", D.MIC_RADIUS), meta.get("adc_rate")
    clock = [0.0]
    SO.time = types.SimpleNamespace(monotonic=lambda: clock[0],
                                    monotonic_ns=lambda: int(clock[0] * 1e9))
    args = Args()
    args.mics, args.radius = list(mics), radius
    ov = SO.SoundOverlay()
    ov.two_talkers = 1.0 if two else 0.0
    det = D.make_detector(args, fs, adc, None)
    snd = D.SoundMapSender("127.0.0.1:9", args)

    class Loopback:
        def sendto(self, data, addr):
            msg = json.loads(data)
            clock[0] = msg["idx"] / fs
            ov.feed(msg)
    snd.sock = Loopback()
    det.tap = snd

    out, lock = [], threading.Lock()

    def publish(r):
        with lock:
            out.append(r)
    sched = T.Scheduler(idle_s=1e9)
    mk = lambda src: T.Transcriber(url, publish, language, source=src, scheduler=sched,
                                   segmenter=T.Segmenter(snr_db=snr_db, hang_ms=hang_ms, partial_s=0))
    tr1, tr2 = mk("s1"), mk("s2")
    if two:
        judge = T.PairJudge(tr1, tr2, publish)
        tr1.on_result = tr2.on_result = judge
        tr1.seg.floor_hint = lambda: tr2.seg.floor
        tr2.seg.floor_hint = lambda: tr1.seg.floor
    # as SpeechSender: -20 dB and pair_sharp 4 with one talker; floor_db and pair_sharp while
    # there is a second (both streams running)
    mk_f = lambda: D.SpatialFilter(fs, adc, radius, mics, floor_db=-20.0, base="mic", tol=tol,
                                   pair_sharp=4.0, nfft=nfft, pair_base=pair_base)
    f1, f2 = mk_f(), mk_f()

    def mode(two_on):
        for f in (f1, f2):
            f.floor = 10 ** ((min(-20.0, floor_db) if two_on else -20.0) / 20)
            f.pair_sharp = pair_sharp if two_on else 4.0
    counts = mix * 2048.0                                   # load() scale -> ADC counts, centred
    n = counts.shape[1]
    ch1, ch2 = 0, 0
    first = second = None
    other1 = None
    s2_pos = None                                           # stream 2: next sample to filter
    s2_base = None
    s2_out = 0
    s1_out = 0
    next_tick = TICK
    log = []
    # filter output is in ADC counts; SpeechSender sends it x16 as s16le: /2048 as float
    feed = lambda tr, y, start, deg: tr.feed(y / 2048.0, T0_NS + int(start / fs * 1e9), fs, deg)
    for a in range(0, n, BLOCK):
        x = counts[:, a:a + BLOCK]
        det.feed(x + 2048.0)
        t = (a + x.shape[1]) / fs
        if t >= next_tick and ov.ring is not None:
            next_tick += TICK
            dets = {"detections": [{"name": "person", "conf": 0.9, "box": b}
                                   for b in (box_for(ov, d) for d in talkers_deg) if b]}
            first, second = ov.talkers(dets, clock[0])
            other1 = second[0] if second else ov.other
            mode(second is not None)
            log.append((round(t, 1), first, second))
        # stream 1: always
        if first is not None:
            d = [abs((first[0] - m + 180) % 360 - 180) for m in mics]
            if d[ch1] - min(d) >= 20.0:
                ch1 = int(np.argmin(d))
        y = f1.process(x, first, ch1, other1)
        if len(y):
            feed(tr1, y, s1_out, first[0] if first else None)
            s1_out += len(y)
        # stream 2: only while there is a second talker, from 3 s back
        end = a + x.shape[1]
        if second is not None:
            if s2_pos is None:
                s2_pos = max(0, end - int(3.0 * fs))
                s2_base, s2_out = s2_pos, 0
                f2.reset()
                ch2 = closest_mic(second[0], mics)
            y = f2.process(counts[:, s2_pos:end], second, ch2, first[0] if first else None)
            s2_pos = end
            if len(y):
                feed(tr2, y, s2_base + s2_out, second[0])
                s2_out += len(y)
        elif s2_pos is not None:                            # gone: the sender stops
            s2_pos = None
            tr2.flush()
    tr1.close()
    tr2.close()
    kept = {}
    for r in out:
        if r.get("type") != "final":
            continue
        key = (r["source"], r["utt"])
        if r.get("text"):
            kept[key] = r
        else:
            kept.pop(key, None)
    return list(kept.values()), log


def bag(words):
    return collections.Counter(words)


def score(finals, refs, degs):
    """refs: [word list per talker]; degs: their bearings. Returns per talker
    (heard, own) and extra (words out per reference word)."""
    all_w = bag(w for r in finals for w in M.words(r["text"]))
    own = [collections.Counter() for _ in refs]
    for r in finals:
        if r.get("deg") is None:
            continue
        k = int(np.argmin([abs((r["deg"] - d + 180) % 360 - 180) for d in degs]))
        own[k].update(M.words(r["text"]))
    res = []
    for k, ref in enumerate(refs):
        rb = bag(ref)
        nref = max(sum(rb.values()), 1)
        res.append((sum((rb & all_w).values()) / nref, sum((rb & own[k]).values()) / nref))
    extra = sum(all_w.values()) / max(sum(len(r) for r in refs), 1)
    return res, extra


def room_scenes(args, client):
    """Pairs of utterances from a room recording; references: Whisper on each alone."""
    room, fs, meta = M.load(args.room)
    meta = dict(meta, mics=meta.get("mics", list(D.MIC_DEG)))
    utts, _, _ = SB.utterances_room(args.room, args.rows, 2.0, 30.0)
    pairs = [(p, "close") for p in SB.pairs_of(utts, 20.0, args.close, max_sep=40.0)] + \
            [(p, "far") for p in SB.pairs_of(utts, 45.0, args.far, max_sep=120.0, seed=2)]
    rng = np.random.default_rng(7)
    ref_cache = {}

    def ref_words(u):
        key = u["t0"]
        if key not in ref_cache:
            x = u["x"][:, :int(args.max_s * fs)]
            y = M.to16k(x[closest_mic(u["deg"], meta["mics"])], fs)
            y = y / max(float(np.abs(y).max()), 1e-4) * 0.5
            ref_cache[key] = M.words(client.transcribe(y.astype(np.float32), args.language).get("text", ""))
        return ref_cache[key]

    for (ia, ib), kind in pairs:
        ua, ub = utts[ia], utts[ib]
        lead, tail = int(1.0 * fs), int(1.5 * fs)
        a0 = int(ua["t0"] * fs)
        la = min(ua["x"].shape[1], int(args.max_s * fs))
        lb = min(ub["x"].shape[1], int(args.max_s * fs))
        off = lead + int(rng.uniform(0.3, 1.5) * fs)
        n = max(lead + la, off + lb) + tail
        sa = room[:, max(0, a0 - lead):max(0, a0 - lead) + n].astype(np.float64)
        sb = np.zeros_like(sa)
        sb[:, off:off + lb] = ub["x"][:, :lb]
        ea = float((sa[:, lead:lead + la] ** 2).mean())
        eb = float((sb[:, off:off + lb] ** 2).mean())
        mix = (sa + sb * np.sqrt(ea / max(eb, 1e-12))).astype(np.float32)
        yield (kind, mix, fs, meta, [ua["deg"], ub["deg"]], [ref_words(ua), ref_words(ub)],
               {"a": ua["who"], "b": ub["who"], "offset_s": round((off - lead) / fs, 2)})


def tts_scenes(args):
    """Two synthetic voices (DIR/NN_zira.wav and NN_hedda.wav, 48 kHz mono, the sentences of
    DIR/prompts.txt) placed in tools/sim_room.py's room at known bearings: each says two
    sentences, the second voice starting 0.3-1.5 s after the first, equal level. The first
    talker is in the picture (230-310 deg), the second 20-40 or 45-120 deg to either side
    (maybe outside it). References: the sentences themselves."""
    import glob
    import wave
    import sim_room as SR
    prompts = [l.strip().lstrip("\ufeff") for l in open(os.path.join(args.tts, "prompts.txt"),
                                                         encoding="utf-8-sig") if l.strip()]

    def voice(k, who):
        with wave.open(os.path.join(args.tts, f"{k:02d}_{who}.wav")) as w:
            x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float64)
        nz = np.flatnonzero(np.abs(x) > 300)
        return x[nz[0]:nz[-1] + 1] if len(nz) else x
    n_p = len(prompts)
    rng = np.random.default_rng(11)
    meta = {"rate": float(SR.FS), "adc_rate": SR.ADC_RATE, "mics": list(SR.MIC_DEG), "radius": SR.RADIUS}
    fs = float(SR.FS)
    jobs = [("close", 20.0, 40.0)] * args.close + [("far", 45.0, 120.0)] * args.far
    for i, (kind, lo, hi) in enumerate(jobs):
        ka = rng.choice(n_p, 2, replace=False)
        kb = rng.choice([k for k in range(n_p) if k not in ka], 2, replace=False)
        gap = np.zeros(int(0.4 * fs))
        da = np.concatenate([voice(ka[0], "zira"), gap, voice(ka[1], "zira")])
        db = np.concatenate([voice(kb[0], "hedda"), gap, voice(kb[1], "hedda")])
        if i % 2:                                           # who speaks first alternates
            da, db = db, da
            ka, kb = kb, ka
        lead = int(1.0 * fs)
        off = lead + int(rng.uniform(0.3, 1.5) * fs)
        n = max(lead + len(da), off + len(db)) + int(1.5 * fs)
        sa, sb = np.zeros(n), np.zeros(n)
        sa[lead:lead + len(da)] = da
        sb[off:off + len(db)] = db
        deg_a = float(rng.uniform(230, 310))
        deg_b = (deg_a + rng.choice([-1, 1]) * rng.uniform(lo, hi)) % 360
        mix, _ = SR.scene([(sa, deg_a, 0.0, float(rng.uniform(1.2, 2.0)), float(rng.uniform(1.2, 1.6))),
                           (sb, deg_b, 0.0, float(rng.uniform(1.2, 2.0)), float(rng.uniform(1.2, 1.6)))],
                          n / fs, seed=100 + i, snr_db=25.0)
        mix = (mix / np.abs(mix).max() * 0.3).astype(np.float32)
        refs = [M.words(prompts[ka[0]] + " " + prompts[ka[1]]), M.words(prompts[kb[0]] + " " + prompts[kb[1]])]
        yield (kind, mix, fs, meta, [deg_a, deg_b], refs,
               {"a": f"{ka.tolist()}", "b": f"{kb.tolist()}", "offset_s": round((off - lead) / fs, 2)})


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--room", help="3-mic room recording (with --rows)")
    ap.add_argument("--rows", help="its utterance list (compare_mics.py JSONL)")
    ap.add_argument("--tts", metavar="DIR", help="synthetic voices instead (see tts_scenes)")
    ap.add_argument("--asr", default="http://127.0.0.1:8178")
    ap.add_argument("--language", default=None, help="default: en with --tts, else de")
    ap.add_argument("--close", type=int, default=12, help="pairs 20-40 deg apart")
    ap.add_argument("--far", type=int, default=8, help="pairs 45-120 deg apart")
    ap.add_argument("--max-s", type=float, default=8.0, help="--room: cut each utterance to this")
    ap.add_argument("--out", help="per-pair results (JSONL)")
    ap.add_argument("--systems", default="base,two", help="base (one stream), two, or both")
    ap.add_argument("--pair-sharp", type=float, default=8.0,
                    help="SpatialFilter pair_sharp while there are two talkers (live: 8; else 4)")
    ap.add_argument("--floor-db", type=float, default=-30.0,
                    help="SpatialFilter floor while there are two talkers (live: -30; else -20)")
    ap.add_argument("--tol", type=float, default=0.6, help="SpatialFilter tol (live: 0.6)")
    ap.add_argument("--nfft", type=int, default=1024,
                    help="SpatialFilter frame length (doa_live --speech-filter-nfft; live: 1024)")
    ap.add_argument("--pair-base", choices=("mask", "mvdr"), default="mask",
                    help="SpatialFilter pair_base (doa_live --speech-pair-base; live: mask)")
    ap.add_argument("--snr-db", type=float, default=7.0, help="VAD threshold (the Jetson's setting: 7)")
    ap.add_argument("--hang-ms", type=int, default=500, help="VAD hang (the Jetson's setting: 500)")
    args = ap.parse_args()
    args.language = args.language or ("en" if args.tts else "de")
    client = T.WhisperClient(args.asr, timeout=120)
    if not client.ready():
        sys.exit(f"whisper-server not reachable at {args.asr} (ssh -N -L 8178:127.0.0.1:8178 jetson)")
    if args.tts:
        scenes = tts_scenes(args)
    elif args.room and args.rows:
        scenes = room_scenes(args, client)
    else:
        ap.error("give --tts DIR, or --room and --rows")

    acc = {k: {"base": [], "two": []} for k in ("close", "far")}
    fout = open(args.out, "w", encoding="utf-8") if args.out else None
    t_start = time.time()
    for i, (kind, mix, fs, meta, degs, refs, info) in enumerate(scenes):
        row = dict(info, kind=kind, deg=[round(d, 1) for d in degs],
                   sep=round(abs(SB.wrap(degs[0] - degs[1])), 1), ref=[" ".join(r) for r in refs])
        for name, two in (("base", False), ("two", True)):
            if name not in args.systems.split(","):
                continue
            finals, log = run_system(mix, fs, meta, degs, two, args.asr, args.language,
                                     args.pair_sharp, args.floor_db, args.tol, args.snr_db, args.hang_ms,
                                     args.nfft, args.pair_base)
            res, extra = score(finals, refs, degs)
            acc[kind][name].append((res, extra))
            row[name] = {"heard": [round(h, 2) for h, _ in res], "own": [round(o, 2) for _, o in res],
                         "extra": round(extra, 2),
                         "finals": [{"src": r["source"], "deg": r.get("deg"), "text": r["text"]}
                                    for r in sorted(finals, key=lambda r: r["t_start_ns"])],
                         "second_on_s": round(sum(TICK for _, _, s in log if s), 1),
                         "first_on_s": round(sum(TICK for _, f, _ in log if f), 1)}
        if fout:
            fout.write(json.dumps(row, ensure_ascii=False) + "\n")
            fout.flush()
        print(f"pair {i + 1} {kind} {row['sep']:5.1f} deg: "
              + ", ".join(f"{k} own {row[k]['own']} extra {row[k]['extra']}" for k in ("base", "two") if k in row)
              + f" ({time.time() - t_start:.0f} s)", flush=True)

    print()
    for kind, label in (("close", "20-40 deg apart"), ("far", "45-120 deg apart")):
        for name, title in (("base", "one stream (before)"), ("two", "two streams")):
            rs = acc[kind][name]
            if not rs:
                continue
            heard = np.mean([h for res, _ in rs for h, _ in res])
            own = np.mean([o for res, _ in rs for _, o in res])
            first = np.mean([res[0][1] for res, _ in rs])
            sec = np.mean([res[1][1] for res, _ in rs])
            extra = np.mean([e for _, e in rs])
            print(f"{label:17s} {title:20s} heard {heard:.2f}  own {own:.2f} "
                  f"(first {first:.2f}, second {sec:.2f})  extra {extra:.2f}   ({len(rs)} pairs)")


if __name__ == "__main__":
    main()
