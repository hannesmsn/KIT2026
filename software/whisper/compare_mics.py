#!/usr/bin/env python3
"""Which mic signal should Whisper get? Compared on unlabelled 3-mic recordings.

    python3 compare_mics.py ROOM.wav [MORE.wav ...]        (on the Jetson, next to
                                                           transcriber.py; ~/kit2026/doa
                                                           or ../../tools has doa_live.py)

Recordings: 3-channel WAV + .json from the audio tap (tools/doa_live.py --tap 5702),
e.g. record_prompts.py or a plain recording of the room.

1. Cuts the recording into utterances with the transcriber's own segmenter (on the
   plain mean of the 3 mics, so no variant is favoured).
2. Finds each utterance's direction from the audio (SRP-PHAT, as doa_live).
3. Makes these versions of each utterance:
     A0           mic A0 (what Whisper got until now)
     closest      the mic nearest the utterance's direction
     farthest     the mic farthest from it (a lower bound)
     loudest      the mic with the most 300-4000 Hz energy
     sum          the 3 mics added as they are (naive merging)
     das          delay-and-sum: the 3 mics aligned to the direction, then added
     filter_sum   das + the direction mask (doa_live SpatialFilter, base "sum")
     filter_mic   closest mic + the direction mask (SpatialFilter, base "mic")
     filter_narrow  filter_mic with a +-10 deg sector and -30 dB for the rest
     filter_strict  filter_mic, +-20 deg, -30 dB, and a stricter mask (tol 0.3)
   (--versions picks which; the first one is the reference for "win")
4. Transcribes every version with the running whisper-server (same model as live),
   level-matched as the transcriber does, language detected per version (--language
   auto): forcing English on German speech would score the language mismatch, not the
   audio.
5. Scores without labels:
     logprob      Whisper's mean token log-probability, duration-weighted (higher =
                  surer; on the same audio content, a cleaner signal scores higher)
     no_speech    Whisper's no-speech probability (lower = more clearly speech)
     snr          90th / 10th percentile of 20 ms frame power in the utterance, dB
                  (speech peaks over the gaps: a rough signal-to-noise ratio)
     disagree     mean word edit distance to the other versions' transcripts
                  (lower = closer to the consensus; noise-driven errors disagree)
     medoid       how often this version's text is the consensus (the one closest to
                  all the others)
     vs ref       mean logprob difference to the first version, 95% bootstrap interval
Writes one JSON line per utterance and version to --out for a closer look.
"""
import argparse
import json
import multiprocessing as mp
import os
import sys
import time
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
for p in (os.path.join(HERE, "..", "..", "tools"), os.path.expanduser("~/kit2026/doa")):
    if os.path.exists(os.path.join(p, "doa_live.py")):
        sys.path.insert(0, p)
        break
import doa_live as D                                        # noqa: E402
import transcriber as T                                     # noqa: E402

VARIANTS = ["A0", "closest", "farthest", "loudest", "sum", "das", "filter_sum", "filter_mic",
            "filter_narrow", "filter_strict"]
DEFAULT = VARIANTS[:8]


def load(path):
    with wave.open(path) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, w.getnchannels())
        rate = w.getframerate()
    meta = {}
    mp = os.path.splitext(path)[0] + ".json"
    if os.path.exists(mp):
        with open(mp) as f:
            meta = json.load(f)
    x = x.T.astype(np.float32) / 32768.0
    # The ADC's midpoint isn't exactly 2048, so the tap's samples carry a DC offset (about
    # -0.09 of full scale here). The live transcriber tracks and removes it; do the same
    # here (high-pass at 50 Hz), or the segmenter's noise floor is all DC.
    X = np.fft.rfft(x, axis=1)
    X[:, np.fft.rfftfreq(x.shape[1], 1 / rate) < 50.0] = 0
    return np.fft.irfft(X, x.shape[1], axis=1).astype(np.float32), float(meta.get("rate", rate)), meta


def to16k(x, rate):
    rs = T.Resampler(rate)
    y = rs.process(np.asarray(x, np.float32))
    return np.concatenate([y, rs.process(np.zeros(int(rate * 0.05), np.float32))])


def segments(x, rate):
    """(start s, end s) of each utterance, from the transcriber's segmenter."""
    mix = to16k(x.mean(0), rate)
    seg = T.Segmenter()
    out = []
    for kind, start, audio in list(seg.push(mix)) + list(seg.flush()):
        if kind == "final" and audio is not None:
            s0 = start * T.FRAME / T.RATE
            out.append((s0, s0 + len(audio) / T.RATE))
    return out


def bearing(doa, x):
    """Direction of the loudest coherent sound in x (3, n): level-weighted SRP."""
    acc, n = np.zeros(len(doa.grid)), doa.nfft
    for i in range(0, x.shape[1] - n, n // 2):
        level, srp = doa.analyze(x[:, i:i + n])
        acc += np.clip(srp, 0, None) * 10 ** (level / 10)
    return doa.peak(acc)


def band_energy(x, rate, lo=300.0, hi=4000.0):
    X = np.fft.rfft(x, axis=-1)
    f = np.fft.rfftfreq(x.shape[-1], 1 / rate)
    return (np.abs(X[..., (f >= lo) & (f <= hi)]) ** 2).sum(-1)


def run_filter(x, rate, meta, mics, radius, target, base, floor_db, ch, tol=0.6, other=None, **kw):
    """kw: more D.SpatialFilter settings (nfft, pair_sharp, pair_base, ...)."""
    f = D.SpatialFilter(rate, meta.get("adc_rate"), radius, mics, floor_db=floor_db, base=base, ch=ch,
                        tol=tol, **kw)
    y = np.concatenate([f.process(x[:, k:k + 480], target, ch, other)
                        for k in range(0, x.shape[1], 480)])
    return np.r_[y, np.zeros(x.shape[1] - len(y), np.float32)]


def make_variants(x, rate, meta, mics, radius, deg, names):
    dist = [abs((deg - a + 180) % 360 - 180) for a in mics]
    close, far = int(np.argmin(dist)), int(np.argmax(dist))
    target = (deg, 20.0)
    make = {
        "A0": lambda: x[0], "closest": lambda: x[close], "farthest": lambda: x[far],
        "loudest": lambda: x[int(np.argmax(band_energy(x, rate)))], "sum": lambda: x.mean(0),
        "das": lambda: run_filter(x, rate, meta, mics, radius, target, "sum", 0.0, close),
        "filter_sum": lambda: run_filter(x, rate, meta, mics, radius, target, "sum", -20.0, close),
        "filter_mic": lambda: run_filter(x, rate, meta, mics, radius, target, "mic", -20.0, close),
        "filter_narrow": lambda: run_filter(x, rate, meta, mics, radius, (deg, 10.0), "mic", -30.0, close),
        "filter_strict": lambda: run_filter(x, rate, meta, mics, radius, target, "mic", -30.0, close, 0.3),
    }
    return {n: make[n]() for n in names}, close


def snr_db(y16):
    n = len(y16) // T.FRAME
    if n < 5:
        return 0.0
    p = (y16[:n * T.FRAME].reshape(n, T.FRAME) ** 2).mean(1) + 1e-12
    return float(10 * np.log10(np.percentile(p, 90) / np.percentile(p, 10)))


def words(text):
    return T.normalise_text(text).split()


def edit(a, b):
    d = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(b) + 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (a[i - 1] != b[j - 1]))
    return d[-1]


def wdist(a, b):
    return edit(a, b) / max((len(a) + len(b)) / 2, 1)


def summarise(text_by_seg, names):
    ref = names[0]
    agg = {n: {"logprob": [], "no_speech": [], "snr": [], "words": [], "disagree": [], "medoid": 0,
               "beats": []} for n in names}
    for seg, res in text_by_seg.items():
        if not any(res[n]["words"] for n in names):
            continue                        # nothing understood in any version
        for n in names:
            r = res[n]
            agg[n]["logprob"].append(r["logprob"])
            agg[n]["no_speech"].append(r["no_speech"])
            agg[n]["snr"].append(r["snr"])
            agg[n]["words"].append(len(r["words"]))
            agg[n]["disagree"].append(np.mean([wdist(r["words"], res[m]["words"]) for m in names if m != n]))
            agg[n]["beats"].append(r["logprob"] - res[ref]["logprob"])
        med = min(names, key=lambda n: sum(wdist(res[n]["words"], res[m]["words"]) for m in names))
        agg[med]["medoid"] += 1
    nseg = len(agg[ref]["logprob"])
    print(f"\n{nseg} utterances with speech\n")
    print(f"{'version':12s} {'logprob':>8s} {'no_speech':>9s} {'snr dB':>7s} {'words':>6s} "
          f"{'disagree':>9s} {'medoid':>7s} {'vs ' + ref:>22s}")
    rng = np.random.default_rng(0)
    for n in names:
        a = agg[n]
        print(f"{n:12s} {np.mean(a['logprob']):8.3f} {np.mean(a['no_speech']):9.3f} "
              f"{np.mean(a['snr']):7.1f} {np.mean(a['words']):6.1f} {np.mean(a['disagree']):9.3f} "
              f"{a['medoid']:7d} " + ("" if n == ref else
              "{:+.3f} [{:+.3f}, {:+.3f}]".format(np.mean(a["beats"]), *np.percentile(
                  [rng.choice(a["beats"], len(a["beats"])).mean() for _ in range(3000)], [2.5, 97.5]))))
    print("(last column: mean logprob difference to the reference, 95% bootstrap interval)")
    return agg


_JOB = {}


def _prepare(job):
    """In a worker process: one utterance's versions, as 16 kHz audio ready for Whisper."""
    k, s0, s1 = job
    x, rate, meta, mics, radius, names = (_JOB[n] for n in ("x", "rate", "meta", "mics", "radius", "names"))
    doa = D.Doa(radius, mics, fs=rate, nfft=1024, adc_rate=meta.get("adc_rate"), range_m=1.5)
    pad = 0.5
    a, b = int(max(0, s0 - pad) * rate), int(min(x.shape[1] / rate, s1 + pad) * rate)
    deg, conf = bearing(doa, x[:, int(s0 * rate):int(s1 * rate)])
    variants, close = make_variants(x[:, a:b], rate, meta, mics, radius, deg, names)
    out = {}
    for n in names:
        y = to16k(variants[n], rate)
        i0 = int((s0 - a / rate) * T.RATE)
        y = y[i0:i0 + int((s1 - s0) * T.RATE)]
        peak = float(np.abs(y).max()) if len(y) else 0.0
        if peak > 1e-4:                                  # as the transcriber: up to -6 dBFS
            y = y * min(0.5 / peak, 100.0)
        out[n] = y.astype(np.float32)
    return k, s0, s1, deg, conf, close, out


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("wavs", nargs="+")
    p.add_argument("--server", default=T.DEFAULT_SERVER)
    p.add_argument("--out", default="compare_mics.jsonl")
    p.add_argument("--max", type=int, default=0, help="stop after N utterances per file (0 = all)")
    p.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1),
                   help="processes building the versions while Whisper transcribes")
    p.add_argument("--language", default="auto",
                   help="Whisper language: auto (default; the room talks German and English) or en, de, ...")
    p.add_argument("--versions", default=",".join(DEFAULT),
                   help="comma-separated, from: " + ", ".join(VARIANTS) + " (first = reference)")
    args = p.parse_args()
    names = args.versions.split(",")
    assert all(n in VARIANTS for n in names), f"unknown version in {names}"
    client = T.WhisperClient(args.server, timeout=60)
    text_by_seg = {}
    t_start = time.perf_counter()
    with open(args.out, "w", encoding="utf-8") as out:
        for path in args.wavs:
            x, rate, meta = load(path)
            mics = meta.get("mics") or list(D.MIC_DEG)
            radius = meta.get("radius") or D.MIC_RADIUS
            segs = segments(x, rate)
            if args.max:
                segs = segs[:args.max]
            print(f"{path}: {x.shape[1] / rate:.0f} s, {len(segs)} utterances, mics {mics}, "
                  f"{args.workers} workers", flush=True)
            _JOB.update(x=x, rate=rate, meta=meta, mics=mics, radius=radius, names=names)
            jobs = [(k, s0, s1) for k, (s0, s1) in enumerate(segs)]
            ctx = mp.get_context("fork") if hasattr(os, "fork") else mp.get_context()
            with ctx.Pool(args.workers) as pool:
                for k, s0, s1, deg, conf, close, audio in pool.imap(_prepare, jobs):
                    res = {}
                    for n in names:
                        y = audio[n]
                        t = time.perf_counter()
                        r = client.transcribe(y, args.language)
                        segs_r = r.get("segments", [])
                        dur = [max(float(q.get("end", 0)) - float(q.get("start", 0)), 0.01) for q in segs_r]
                        lp = float(np.average([float(q.get("avg_logprob", -3)) for q in segs_r], weights=dur)) \
                            if segs_r else -3.0
                        ns = float(np.average([float(q.get("no_speech_prob", 1)) for q in segs_r], weights=dur)) \
                            if segs_r else 1.0
                        text = " ".join(q.get("text", "") for q in segs_r).strip()
                        res[n] = {"text": text, "words": words(text), "logprob": lp, "no_speech": ns,
                                  "language": r.get("language"), "snr": snr_db(y),
                                  "ms": round((time.perf_counter() - t) * 1000)}
                        out.write(json.dumps({"file": os.path.basename(path), "utt": k, "t0": round(s0, 2),
                                              "t1": round(s1, 2), "deg": round(deg, 1), "conf": round(conf, 3),
                                              "closest": f"A{close}", "version": n,
                                              **{kk: vv for kk, vv in res[n].items() if kk != "words"}},
                                             ensure_ascii=False) + "\n")
                    text_by_seg[(path, k)] = res
                    print(f"  {k:3d} {s0:6.1f}-{s1:5.1f} s  {deg:5.0f} deg (A{close})  "
                          f"{res[names[0]]['language']}  "
                          + "  ".join(f"{n} {res[n]['logprob']:+.2f}" for n in names[:4])
                          + f"  | {res[names[0]]['text'][:50]}", flush=True)
    print(f"took {time.perf_counter() - t_start:.0f} s")
    summarise(text_by_seg, names)


if __name__ == "__main__":
    main()
