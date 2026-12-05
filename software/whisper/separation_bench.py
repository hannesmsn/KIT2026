#!/usr/bin/env python3
"""Test bench for the next step: transcribing two people who talk at the same time.

It mixes two single-speaker recordings of the deck's 3 mics, made from different
directions. With the real room and the real array, the sum of two 3-channel recordings is
what the deck would have heard had both spoken at once (the background noise doubles). Then
it scores ways of getting each speaker back:

  SI-SDR      of each output against that speaker's own recording at the same mic, in dB,
              and its improvement over that mic in the mix (SI-SDRi). +10 dB means the
              other voice is down to about a tenth of its power.
  --asr URL   also asks whisper-server (language --language) for each output and for the
              speaker's own recording, and reports the word distance between them
              (0 = same words as without the other speaker, 1 = nothing in common).

Methods (each gets the bearing of both speakers, as the live system would from the map):
  closest       the mic nearest the target speaker, nothing else (what runs live now)
  filter_mic    the live direction filter (SpatialFilter, base mic, +-20 deg, -20 dB)
  filter_cap    filter_mic with the sector narrowed to half the way to the other speaker
                (at least +-5 deg), as the camera receiver now does when the map shows a
                second source inside the sector (sound_overlay.speaker_target)
  filter_pair   filter_cap that also weighs each bin between the two talkers (the live
                filter when the camera receiver reports a second source next to the speaker)
  filter_strict the same as filter_mic, tol 0.3 and -30 dB
  pair_mask     two-speaker mask: each time-frequency bin goes to whichever of the two
                bearings its phase differences fit better (soft, smoothed); base = the
                closest mic. The simple spatial baseline for two speakers.
  oracle_irm    ideal ratio mask on the closest mic, from the two recordings themselves:
                the ceiling for any mask on one mic. Not achievable live; it says how much
                a better mask (a neural one, say) could still gain.

Input:
  --room WAV --rows JSONL   a 3-mic recording (tap_record.py / record_prompts.py format)
                            and an utterance list with t0, t1 and deg (compare_mics.py
                            output); pairs utterances whose bearings differ by --min-sep.
  --sessions DIR ...        record_prompts.py session folders, one speaker each. Every take
                            is one utterance, its bearing found from the audio.
  --sim N                   N simulated single-source takes (tools/sim_room.py: the deck in a
                            reverberant room) at random bearings, of the kinds --sim-kinds
                            (default speech-like low and high voices; add music, babble,
                            clicks or noise for interferers that aren't speech). The bearings
                            are the true ones. Until there are recordings of two people this
                            is the only way to try close pairs (--min-sep 20); scores are
                            for comparing methods, not what the deck will reach.

Run on the laptop (numpy only):
    python software/whisper/separation_bench.py --sessions recordings/speech/A recordings/speech/B
    python software/whisper/separation_bench.py --sim 24 --min-sep 20
For the words, tunnel the Jetson's whisper-server first: ssh -N -L 8178:127.0.0.1:8178 jetson
and add --asr http://127.0.0.1:8178 (this shares the GPU with the live transcriber).
"""

import argparse
import glob
import itertools
import json
import os
import sys
import time

import numpy as np

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
sys.path.insert(0, os.path.join(here, "..", "..", "tools"))
import compare_mics as M          # noqa: E402  (load, bearing, run_filter, words, wdist)
import doa_live as D              # noqa: E402
import sim_room as SR             # noqa: E402
import transcriber as T           # noqa: E402

METHODS = ["closest", "filter_mic", "filter_cap", "filter_pair", "filter_strict", "pair_mask",
           "filter_pair_live", "filter_mvdr", "mask_mvdr", "oracle_irm", "oracle_mvdr"]


def wrap(a):
    return (a + 180) % 360 - 180


SCORE_HP = 0.0      # --score-hp: score only above this frequency (Hz)


def highpass(x, hz, fs=48000.0):
    X = np.fft.rfft(x)
    X[np.fft.rfftfreq(len(x), 1 / fs) < hz] = 0
    return np.fft.irfft(X, len(x))


def si_sdr(y, s):
    if SCORE_HP > 0:
        y, s = highpass(y, SCORE_HP), highpass(s, SCORE_HP)
    y, s = y - y.mean(), s - s.mean()
    a = np.dot(y, s) / max(np.dot(s, s), 1e-12)
    e = y - a * s
    return float(10 * np.log10(max(np.dot(a * s, a * s), 1e-12) / max(np.dot(e, e), 1e-12)))


# ---- STFT helpers (sqrt-Hann, hop N/2: perfect reconstruction)
def stft(x, N=1024):
    w = np.sqrt(np.hanning(N + 1)[:-1])
    pad = np.pad(x, [(0, 0)] * (x.ndim - 1) + [(N, N)])
    idx = np.arange(0, pad.shape[-1] - N + 1, N // 2)
    frames = np.stack([pad[..., i:i + N] * w for i in idx], -2)
    return np.fft.rfft(frames, axis=-1)


def istft(X, n, N=1024):
    w = np.sqrt(np.hanning(N + 1)[:-1])
    fr = np.fft.irfft(X, N, axis=-1) * w
    out = np.zeros(fr.shape[-2] * (N // 2) + N)
    for k in range(fr.shape[-2]):
        out[k * N // 2:k * N // 2 + N] += fr[k]
    return out[N:N + n]


def pair_soft(x, fs, adc, mics, radius, deg_t, deg_o, sharp=4.0, N=1024):
    """The STFT (3, T, F) and the soft two-talker mask (T, F) in 0..1: per bin, how much
    better bearing deg_t fits its three phase differences than deg_o (best of elevations
    0-40 deg each)."""
    X = stft(x, N)                                                    # (3, T, F)
    f = np.fft.rfftfreq(N, 1 / fs)
    pos = np.c_[D.mic_positions(radius, mics), np.zeros(3)]
    rr = np.arange(3) / (adc or fs * 3)

    def fit(deg):
        best = None
        for el in (0.0, 15.0, 30.0, 45.0):
            e, a = np.deg2rad(el), np.deg2rad(deg)
            u = np.array([np.cos(e) * np.cos(a), np.cos(e) * np.sin(a), np.sin(e)])
            t = (np.linalg.norm(1.2 * u - pos, axis=1) - 1.2) / D.C
            tau = rr - t
            sc = 0
            for i, j in D.PAIRS:
                ph = np.angle(X[i] * np.conj(X[j])) - 2 * np.pi * f * (tau[i] - tau[j])
                sc = sc + np.cos(ph)
            best = sc if best is None else np.maximum(best, sc)
        return best                                                    # (T, F), max 3
    d = fit(deg_t) - fit(deg_o)
    k = np.ones(5) / 5                                                 # smooth over frequency
    d = np.apply_along_axis(lambda r: np.convolve(r, k, "same"), 1, d)
    return X, 1 / (1 + np.exp(-sharp * d))


def pair_mask(x, fs, adc, mics, radius, deg_t, deg_o, ch, sharp=4.0, floor_db=-25.0, N=1024):
    """Soft two-talker mask (pair_soft) on mic ch."""
    X, m = pair_soft(x, fs, adc, mics, radius, deg_t, deg_o, sharp, N)
    fl = 10 ** (floor_db / 20)
    return istft(X[ch] * (fl + (1 - fl) * m), x.shape[1], N)


# filter_pair_live / filter_mvdr: the live filter with SpeechSender's two-talker settings
# (--live k=v,...; nfft is --speech-filter-nfft)
LIVE = {"floor_db": -30.0, "pair_sharp": 8.0, "nfft": 1024, "tol": 0.6}
MVDR = {"sharp": 4.0, "post_db": -12.0, "N": 1024}   # mask_mvdr's settings (--mvdr k=v,...)
MVDR_CORE = {}                                        # D.PairMvdr's (tau_s, hi, lo, load, ...)


def mask_mvdr(x, fs, adc, mics, radius, deg_t, deg_o, ch):
    """D.PairMvdr (the live filter's MVDR) driven by pair_soft's mask, then that mask
    again, mildly (post_db), on its output."""
    N = int(MVDR["N"])
    X, m = pair_soft(x, fs, adc, mics, radius, deg_t, deg_o, MVDR["sharp"], N)
    f = np.fft.rfftfreq(N, 1 / fs)
    bf = D.PairMvdr(f, (N // 2) / fs, **MVDR_CORE)
    Y = bf.process(X.transpose(1, 0, 2), m, ch)                       # (T, F)
    fl = 10 ** (MVDR["post_db"] / 20)
    return istft(Y * (fl + (1 - fl) * m), x.shape[1], N)


def oracle_mvdr(s_t, s_o, ch, load=1e-3, N=2048):
    """The best fixed linear 3-mic filter for this pair: Souden MVDR from each talker's own
    recording, covariances over the whole take, no mask. Not achievable live; the ceiling
    for mask_mvdr as oracle_irm is for masks."""
    A, B = stft(s_t, N), stft(s_o, N)                                 # (3, T, F)
    pt = np.einsum("itf,jtf->fij", A, A.conj()) / A.shape[1]
    po = np.einsum("itf,jtf->fij", B, B.conj()) / B.shape[1]
    lo = load * np.trace(pt + po, axis1=1, axis2=2).real / 3 + 1e-20
    num = np.linalg.solve(po + lo[:, None, None] * np.eye(3), pt)
    w = num[:, :, ch] / (np.trace(num, axis1=1, axis2=2)[:, None] + 1e-20)   # (F, 3)
    Y = np.einsum("fm,mtf->tf", w.conj(), A + B)
    return istft(Y, s_t.shape[1], N)


def oracle_irm(s_t, s_o, ch, N=1024):
    A, B = stft(s_t[ch], N), stft(s_o[ch], N)
    m = np.abs(A) / (np.abs(A) + np.abs(B) + 1e-9)
    return istft((A + B) * m, s_t.shape[1], N)


def separate(method, mix, s_t, s_o, fs, meta, mics, radius, deg_t, deg_o):
    dist = [abs(wrap(deg_t - a)) for a in mics]
    ch = int(np.argmin(dist))
    if method == "closest":
        return mix[ch], ch
    if method == "filter_mic":
        return M.run_filter(mix, fs, meta, mics, radius, (deg_t, 20.0), "mic", -20.0, ch), ch
    if method == "filter_cap":
        half = min(20.0, max(5.0, abs(wrap(deg_t - deg_o)) / 2))
        return M.run_filter(mix, fs, meta, mics, radius, (deg_t, half), "mic", -20.0, ch), ch
    if method == "filter_pair":
        half = min(20.0, max(5.0, abs(wrap(deg_t - deg_o)) / 2))
        return M.run_filter(mix, fs, meta, mics, radius, (deg_t, half), "mic", -20.0, ch,
                            other=deg_o), ch
    if method == "filter_strict":
        return M.run_filter(mix, fs, meta, mics, radius, (deg_t, 20.0), "mic", -30.0, ch, 0.3), ch
    if method == "pair_mask":
        return pair_mask(mix, fs, meta.get("adc_rate"), mics, radius, deg_t, deg_o, ch), ch
    if method == "mask_mvdr":
        return mask_mvdr(mix, fs, meta.get("adc_rate"), mics, radius, deg_t, deg_o, ch), ch
    if method in ("filter_pair_live", "filter_mvdr"):
        half = min(20.0, max(5.0, abs(wrap(deg_t - deg_o)) / 2))
        return M.run_filter(mix, fs, meta, mics, radius, (deg_t, half), "mic", LIVE["floor_db"], ch,
                            LIVE["tol"], other=deg_o, pair_sharp=LIVE["pair_sharp"], nfft=int(LIVE["nfft"]),
                            pair_base="mvdr" if method == "filter_mvdr" else "mask"), ch
    if method == "oracle_irm":
        return oracle_irm(s_t, s_o, ch), ch
    if method == "oracle_mvdr":
        return oracle_mvdr(s_t, s_o, ch), ch
    raise ValueError(method)


# ---- inputs
def utterances_room(wav, rows_path, min_s, max_s):
    x, fs, meta = M.load(wav)
    rows = [json.loads(line) for line in open(rows_path, encoding="utf-8")]
    seen, out = set(), []
    for r in rows:
        key = (round(r["t0"], 2), round(r["t1"], 2))
        if key in seen or "deg" not in r:
            continue
        seen.add(key)
        if min_s <= r["t1"] - r["t0"] <= max_s:
            out.append({"x": x[:, int(r["t0"] * fs):int(r["t1"] * fs)], "deg": float(r["deg"]),
                        "who": f"{os.path.basename(wav)}@{r['t0']:.0f}s", "t0": r["t0"]})
    return out, fs, meta


def utterances_sessions(folders, min_s, max_s):
    out, fs, meta = [], None, None
    for folder in folders:
        for wav in sorted(glob.glob(os.path.join(folder, "*.wav"))):
            x, fs, meta = M.load(wav)
            if not (min_s <= x.shape[1] / fs <= max_s):
                continue
            doa = D.Doa(meta.get("radius", D.MIC_RADIUS), meta["mics"], fs=fs, nfft=1024,
                        adc_rate=meta.get("adc_rate"))
            deg = M.bearing(doa, x)[0]
            out.append({"x": x, "deg": deg, "who": os.path.basename(folder.rstrip("/\\")),
                        "t0": None})
    return out, fs, meta


def utterances_sim(n, kinds, seconds, seed=0):
    """n simulated takes, one source each, at random bearings 180..360 deg (the camera's
    side), 1.2-2.0 m away, heads at 1.2-1.6 m; each with its own mic noise."""
    rng = np.random.default_rng(seed)
    out = []
    for k in range(n):
        kind = kinds[k % len(kinds)]
        deg = float(rng.uniform(180, 360))
        x, _ = SR.scene([(kind, deg, 0.0, float(rng.uniform(1.2, 2.0)), float(rng.uniform(1.2, 1.6)))],
                        seconds, seed=seed * 1000 + k)
        out.append({"x": (x / np.abs(x).max() * 0.3).astype(np.float32), "deg": deg,
                    "who": f"sim{k}:{kind}", "t0": None})
    meta = {"rate": SR.FS, "adc_rate": SR.ADC_RATE, "mics": list(SR.MIC_DEG), "radius": SR.RADIUS}
    return out, float(SR.FS), meta


def utterances_tts(folder, n, seconds, seed=0):
    """n takes of real (synthetic) speech: DIR/NN_zira.wav or NN_hedda.wav (48 kHz mono,
    two_talker_bench.py's --tts files), voices alternating, placed in sim_room.py's room
    like utterances_sim. Unlike --sim's steady pitches these move like a voice does."""
    import wave
    rng = np.random.default_rng(seed)
    files = {who: sorted(glob.glob(os.path.join(folder, f"*_{who}.wav"))) for who in ("zira", "hedda")}
    out = []
    for k in range(n):
        who = ("zira", "hedda")[k % 2]
        parts = []
        for path in rng.choice(files[who], 2, replace=False):
            with wave.open(path) as w:
                v = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float64)
            v -= np.median(v)                     # SAPI's files carry a DC offset of ~500
            nz = np.flatnonzero(np.abs(v) > 300)
            parts += [v[nz[0]:nz[-1] + 1], np.zeros(int(0.3 * SR.FS))]
        s = np.concatenate(parts)[:int(seconds * SR.FS)]
        deg = float(rng.uniform(180, 360))
        x, _ = SR.scene([(s, deg, 0.0, float(rng.uniform(1.2, 2.0)), float(rng.uniform(1.2, 1.6)))],
                        len(s) / SR.FS, seed=seed * 1000 + k)
        out.append({"x": (x / np.abs(x).max() * 0.3).astype(np.float32), "deg": deg,
                    "who": f"tts{k}:{who}", "t0": None})
    meta = {"rate": SR.FS, "adc_rate": SR.ADC_RATE, "mics": list(SR.MIC_DEG), "radius": SR.RADIUS}
    return out, float(SR.FS), meta


def pairs_of(utts, min_sep, n_max, seed=1, max_sep=180.0):
    rng = np.random.default_rng(seed)
    cand = [(a, b) for a, b in itertools.combinations(range(len(utts)), 2)
            if min_sep <= abs(wrap(utts[a]["deg"] - utts[b]["deg"])) <= max_sep
            and (utts[a]["t0"] is None or abs(utts[a]["t0"] - utts[b]["t0"]) > 1.0)]
    rng.shuffle(cand)
    return cand[:n_max]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--room", help="3-mic WAV with many utterances")
    ap.add_argument("--rows", help="utterance list for --room (compare_mics.py JSONL)")
    ap.add_argument("--sessions", nargs="+", help="record_prompts.py session folders")
    ap.add_argument("--sim", type=int, metavar="N", help="N simulated takes instead (sim_room.py)")
    ap.add_argument("--tts", metavar="DIR", help="takes of TTS speech instead (utterances_tts), "
                    "with --sim N giving their number")
    ap.add_argument("--sim-kinds", default="voice,voice_hi",
                    help=f"kinds for --sim, from {','.join(SR.KINDS)}")
    ap.add_argument("--pairs", type=int, default=30)
    ap.add_argument("--min-sep", type=float, default=45.0, help="bearing difference, deg")
    ap.add_argument("--max-sep", type=float, default=180.0, help="at most this far apart, deg")
    ap.add_argument("--sir", type=float, default=0.0,
                    help="target-to-other level in the mix, dB (at the array)")
    ap.add_argument("--seconds", type=float, default=8.0, help="mix length cap")
    ap.add_argument("--methods", default=",".join(METHODS))
    ap.add_argument("--asr", help="whisper-server URL for word distances")
    ap.add_argument("--language", default="de")
    ap.add_argument("--out", help="write per-mix results here (JSONL)")
    ap.add_argument("--mvdr", default="",
                    help="mask_mvdr settings, k=v,...: sharp, post_db, N, and doa_live.PairMvdr's "
                         "tau_s, hi, lo, load, load_low, f_low, f_min, n_min")
    ap.add_argument("--live", default="", help="filter_pair_live / filter_mvdr settings, k=v,...: "
                    "floor_db, pair_sharp, nfft, tol")
    ap.add_argument("--score-hp", type=float, default=0.0, metavar="HZ",
                    help="score SI-SDR only above HZ (e.g. 300: the band Whisper leans on; voices "
                         "put much of their energy at 100-300 Hz, where no 26 cm array separates)")
    args = ap.parse_args()
    global SCORE_HP
    SCORE_HP = args.score_hp
    for kv in filter(None, args.live.split(",")):
        k, v = kv.split("=")
        LIVE[k] = float(v)
    for kv in filter(None, args.mvdr.split(",")):
        k, v = kv.split("=")
        (MVDR if k in MVDR else MVDR_CORE)[k] = float(v)

    if args.tts:
        utts, fs, meta = utterances_tts(args.tts, args.sim or 20, args.seconds)
    elif args.sim:
        utts, fs, meta = utterances_sim(args.sim, args.sim_kinds.split(","), args.seconds)
    elif args.sessions:
        utts, fs, meta = utterances_sessions(args.sessions, 2.0, 30.0)
    elif args.room and args.rows:
        utts, fs, meta = utterances_room(args.room, args.rows, 2.0, 30.0)
    else:
        ap.error("give --sim, --sessions or --room and --rows")
    mics, radius = meta["mics"], meta.get("radius", D.MIC_RADIUS)
    methods = args.methods.split(",")
    pairs = pairs_of(utts, args.min_sep, args.pairs, max_sep=args.max_sep)
    print(f"{len(utts)} utterances, {len(pairs)} pairs {args.min_sep:.0f}-{args.max_sep:.0f} deg apart, "
          f"SIR {args.sir:+.0f} dB, methods {methods}", flush=True)
    client = T.WhisperClient(args.asr, timeout=120) if args.asr else None

    def words(y):
        y16 = M.to16k(y, fs)
        y16 = y16 / max(np.abs(y16).max(), 1e-4) * 0.5
        return M.words(client.transcribe(y16.astype(np.float32), args.language).get("text", ""))

    res = {m: {"sdr": [], "sdri": [], "wd": []} for m in methods}
    res["mix"] = {"sdr": [], "wd": []}
    fout = open(args.out, "w") if args.out else None
    t_start = time.time()
    for a, b in pairs:
        n = int(min(utts[a]["x"].shape[1], utts[b]["x"].shape[1], args.seconds * fs))
        sa, sb = utts[a]["x"][:, :n].astype(np.float64), utts[b]["x"][:, :n].astype(np.float64)
        sb = sb * np.sqrt((sa ** 2).sum() / max((sb ** 2).sum(), 1e-12)) * 10 ** (-args.sir / 20)
        mix = sa + sb
        for (s_t, s_o, u_t, u_o) in ((sa, sb, utts[a], utts[b]), (sb, sa, utts[b], utts[a])):
            row = {"target": u_t["who"], "other": u_o["who"], "deg": u_t["deg"],
                   "other_deg": u_o["deg"], "sep": abs(wrap(u_t["deg"] - u_o["deg"]))}
            ref_words = None
            for m in methods:
                y, ch = separate(m, mix, s_t, s_o, fs, meta, mics, radius, u_t["deg"], u_o["deg"])
                ref = s_t[ch]
                sdr, base = si_sdr(y, ref), si_sdr(mix[ch], ref)
                res[m]["sdr"].append(sdr)
                res[m]["sdri"].append(sdr - base)
                row[m] = {"si_sdr": round(sdr, 2), "si_sdri": round(sdr - base, 2)}
                if client:
                    if ref_words is None:
                        ref_words = words(ref)
                        res["mix"]["wd"].append(M.wdist(words(mix[ch]), ref_words))
                    wd = M.wdist(words(y), ref_words)
                    res[m]["wd"].append(wd)
                    row[m]["word_dist"] = round(wd, 3)
            res["mix"]["sdr"].append(base)
            row["mix_si_sdr"] = round(base, 2)
            if fout:
                fout.write(json.dumps(row) + "\n")
        print(f"  pair {len(res['mix']['sdr']) // 2}/{len(pairs)} ({time.time() - t_start:.0f} s)",
              end="\r", flush=True)
    print()
    print(f"{'method':14s} {'SI-SDR dB':>10s} {'SI-SDRi dB':>11s}" + ("  word distance" if client else ""))
    print(f"{'mix (closest)':14s} {np.median(res['mix']['sdr']):10.1f} {'':>11s}"
          + (f"  {np.mean(res['mix']['wd']):.2f}" if client else ""))
    for m in methods:
        r = res[m]
        print(f"{m:14s} {np.median(r['sdr']):10.1f} {np.median(r['sdri']):+11.1f}"
              + (f"  {np.mean(r['wd']):.2f}" if client else ""))
    print("(medians over both speakers of every pair; word distance: mean, 0 = same words "
          "as the speaker alone)")


if __name__ == "__main__":
    main()
