#!/usr/bin/env python3
"""Compare direction-finding methods on a recording with known clap directions.

  python3 tools/doa_compare.py recordings/doa_claps_quiet_7cm.wav \
      --labels "3-9:0,17-24:120,30-36:240,42-48:60,54-60:180,64-70:300"

The recording is a 3-channel WAV (tools/doa_live.py --record, or
tools/record.py -c 3).

--labels: time windows (s) and the true direction (deg, same frame as --mics)
of the claps in them. Claps are found automatically (impulsive onsets).

Methods (all in the plane of the three mics, all with the round-robin offset
of the ADC corrected; adc rate from the recording's .json, see doa_live.py):
  srp-phat      SRP with full phase transform (beta 1)
  srp-b0.7      SRP with partial phase transform (beta 0.7), as doa_live.py
  srp-b0.7-far  the same with the far-field model instead of a source at --range
  srp-xcorr     SRP without whitening (beta 0) = steered plain correlation
  gcc-ls        per pair: plain cross-correlation lag (sub-sample), then a
                least-squares fit of the direction vector to the 3 lags
  gccphat-ls    same with PHAT-weighted cross-correlation
  onset-ls      per mic: time the envelope first crosses 30 % of its peak,
                then the same least-squares fit
  level         loudness-weighted sum of mic directions (baseline)

Each method looks at a window starting 1 ms before the clap onset; window
lengths are swept to show how much room echo each method tolerates.
gcc-ls also yields |u|, the in-plane part of the direction vector: about 1 for
a source in the mic plane, smaller for one above or below it.

The SRP methods assume a source --range m away (near field, default 1 m); the
least-squares methods (gcc-ls, onset-ls) use the far-field model.

Calibration, both reported as leave-one-group-out (calibrate on the other
groups, test on one):
  geometry  the 3 lags are linear in the mic offsets once the direction is
            known, so mic positions can be fitted from labelled claps (4 numbers)
  delays    a fixed extra delay per channel (mic / amplifier differences),
            2 numbers. --save-cal CAL.json writes them (fitted on all claps) for
            doa_live.py --cal; --cal applies a saved one here.
"""
import argparse
import json
import sys

import numpy as np

import doa_live as d

ADC_RATE = None   # conversions/s of all channels together, set from the WAV


def bandpass(x, fs, lo=300.0, hi=7000.0):
    X = np.fft.rfft(x - x.mean(axis=1, keepdims=True), axis=1)
    f = np.fft.rfftfreq(x.shape[1], 1 / fs)
    X[:, (f < lo) | (f > hi)] = 0
    return np.fft.irfft(X, x.shape[1], axis=1)


def find_onsets(y, fs, k=30.0, dead=0.15, rearm=0.05):
    """Impulsive onsets: envelope rises above k x the quiet level (20th
    percentile). A new onset only counts after the envelope has stayed below a
    third of the threshold for `rearm` s, so a clap's echo tail is not taken
    for a new clap."""
    env = np.convolve(np.abs(y).max(0), np.ones(48) / 48, "same")
    thr = k * np.percentile(env, 20)
    quiet = np.convolve(env < thr / 3, np.ones(int(rearm * fs)), "same") >= int(rearm * fs) - 1
    ons, i, N = [], 0, y.shape[1]
    while i < N:
        j = int(np.argmax(env[i:] > thr))
        if env[i + j] <= thr:
            break
        ons.append(i + j)
        i += j + int(dead * fs)
        q = np.flatnonzero(quiet[i:])
        if not len(q):
            break
        i += int(q[0])
    return ons


def geometry(radius, mic_deg):
    a = np.deg2rad(mic_deg)
    return radius * np.stack([np.cos(a), np.sin(a)], 1)


def xcorr_lag(a, b, fs, phat=False, maxlag=40, up=16, band=(300.0, 7000.0)):
    """Lag of a relative to b in samples (>0: a later), sub-sample by upsampling."""
    n = 1 << int(np.ceil(np.log2(len(a) * 2)))
    A, B = np.fft.rfft(a, n), np.fft.rfft(b, n)
    cs = A * np.conj(B)
    f = np.fft.rfftfreq(n, 1 / fs)
    cs[(f < band[0]) | (f > band[1])] = 0
    if phat:
        cs = cs / (np.abs(cs) + 1e-12)
    cc = np.fft.irfft(cs, n * up)
    L = maxlag * up
    cc = np.concatenate([cc[-L:], cc[:L + 1]])
    return (int(np.argmax(cc)) - L) / up


def fit_direction(tdoa, pos):
    """tdoa[p] = t_i - t_j (s) for PAIRS. Far field: t_m = -(p_m . u)/c."""
    A = np.array([-(pos[i] - pos[j]) / d.C for i, j in d.PAIRS])
    u, *_ = np.linalg.lstsq(A, np.asarray(tdoa), rcond=None)
    return np.degrees(np.arctan2(u[1], u[0])) % 360, float(np.hypot(*u))


DELAYS = np.zeros(3)  # per-channel extra delay (s), from --cal


def pair_tdoas(seg, fs, phat=False):
    rr = np.arange(3) / ADC_RATE + DELAYS
    return np.array([xcorr_lag(seg[i], seg[j], fs, phat) / fs - (rr[i] - rr[j])
                     for i, j in d.PAIRS])


def onset_times(seg, fs, frac=0.3):
    env = np.abs(seg)
    t = []
    for k in range(3):
        idx = int(np.argmax(env[k] > frac * env[k].max()))
        # linear interpolation between the two samples around the crossing
        if idx > 0:
            a, b = env[k, idx - 1], env[k, idx]
            th = frac * env[k].max()
            idx = idx - 1 + (th - a) / (b - a + 1e-12)
        t.append(idx / fs + k / ADC_RATE + DELAYS[k])
    t = np.array(t)
    return np.array([t[i] - t[j] for i, j in d.PAIRS])


def err(a, b):
    return abs((a - b + 180) % 360 - 180)


PAIR_DELAY = np.array([[-1, 0], [0, -1], [1, -1]], float)   # (o0-o1, o0-o2, o1-o2), o0 = 0


def far_tdoas(ang, pos):
    u = np.array([np.cos(np.deg2rad(ang)), np.sin(np.deg2rad(ang))])
    t = -(pos @ u) / d.C
    return np.array([t[i] - t[j] for i, j in d.PAIRS])


def calibrate_delays(tdoas, truths, pos):
    """Extra delay of A1 and A2 relative to A0 (s) that best explains the lags."""
    r = np.concatenate([t - far_tdoas(a, pos) for t, a in zip(tdoas, truths)])
    o, *_ = np.linalg.lstsq(np.tile(PAIR_DELAY, (len(tdoas), 1)), r, rcond=None)
    return o


def calibrate(tdoas, truths):
    """Fit q1 = p1 - p0, q2 = p2 - p0 from tdoas (N, 3) and true angles (N)."""
    rows, rhs = [], []
    for t, ang in zip(tdoas, truths):
        u = np.array([np.cos(np.deg2rad(ang)), np.sin(np.deg2rad(ang))])
        z = np.zeros(2)
        # t_i - t_j = -(p_i - p_j).u / c ; with p0 = 0: p1 = q1, p2 = q2
        rows += [np.r_[u, z], np.r_[z, u], np.r_[-u, u]]          # pairs 01, 02, 12
        rhs += [t[0] * d.C, t[1] * d.C, t[2] * d.C]
    q, *_ = np.linalg.lstsq(np.array(rows), np.array(rhs), rcond=None)
    pos = np.array([[0, 0], q[:2], q[2:]])
    return pos - pos.mean(0)


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("recording", help="3-channel WAV")
    p.add_argument("--labels", required=True)
    p.add_argument("--radius", type=float, default=d.MIC_RADIUS,
                   help=f"mic radius in m (default: upper deck, {d.MIC_RADIUS}; old test rig: 0.07)")
    p.add_argument("--mics", type=d.parse_mics, default=list(d.MIC_DEG),
                   help="mic angles in deg, CCW, order A0,A1,A2 (default: upper deck, "
                        "330,210,90; old test rig: 0,120,240)")
    p.add_argument("--range", type=float, default=1.0,
                   help="assumed source distance (m) for the SRP methods, 0 = far field")
    p.add_argument("--onset-k", type=float, default=30.0,
                   help="clap threshold, multiples of the quiet envelope level")
    p.add_argument("--cal", metavar="CAL.json", help="apply saved per-channel delays")
    p.add_argument("--save-cal", metavar="CAL.json", help="save per-channel delays fitted on all claps")
    args = p.parse_args()

    global ADC_RATE, DELAYS
    x, fs = d.read_wav(args.recording)
    x = x.astype(float)
    ADC_RATE = d.read_meta(args.recording, fs)["adc_rate"]
    cal = d.load_cal(args.cal)
    if cal is not None:
        DELAYS = cal
    y = bandpass(x, fs)
    lo, hi = x.min(axis=1, keepdims=True), x.max(axis=1, keepdims=True)
    labels = []
    for item in args.labels.split(","):
        span, ang = item.split(":")
        t0, t1 = (float(v) for v in span.split("-"))
        labels.append((t0, t1, float(ang)))

    claps = []
    for o in find_onsets(y, fs, args.onset_k):
        t = o / fs
        for g, (t0, t1, ang) in enumerate(labels):
            if t0 <= t <= t1 and o > 96 and o + 4096 < x.shape[1]:
                claps.append((o, ang, g))
    if not claps:
        sys.exit("no claps inside the labelled windows")
    pre = int(0.001 * fs)
    def is_clipped(o):   # flat tops: >= 3 samples at the channel's extreme value
        w = x[:, o - pre:o + 480]
        return bool((((w <= lo + 8) | (w >= hi - 8)).sum(axis=1) >= 3).any())
    clipped = sum(is_clipped(o) for o, _, _ in claps)
    print(f"{len(claps)} claps in {len(labels)} groups ({clipped} probably clipped)")

    pos = geometry(args.radius, args.mics)
    windows_ms = [5, 10, 20, 40]
    results = {}

    def record(name, est):
        e = np.array([err(a, ang) for a, (_, ang, _) in zip(est, claps)])
        results[name] = e

    for wms in windows_ms:
        n = int(wms / 1000 * fs)
        segs_y = [y[:, o - pre:o - pre + n] for o, _, _ in claps]
        segs_x = [x[:, o - pre:o - pre + n] for o, _, _ in claps]
        nfft = 1 << int(np.ceil(np.log2(n)))
        for beta, name, rng in ((1.0, "srp-phat", args.range), (0.7, "srp-b0.7", args.range),
                                (0.7, "srp-b0.7-far", 0), (0.0, "srp-xcorr", args.range)):
            # rectangular window: the clap sits at the start
            doa = d.Doa(args.radius, args.mics, fs=fs, nfft=nfft, beta=beta, adc_rate=ADC_RATE,
                        range_m=rng, delays=DELAYS, window="rect")
            est = []
            for s in segs_x:
                fr = np.zeros((3, nfft))
                fr[:, :s.shape[1]] = s - s.mean(1, keepdims=True)
                est.append(doa.peak(doa.analyze(fr)[1])[0])
            record(f"{name} {wms}ms", est)
        record(f"gcc-ls {wms}ms", [fit_direction(pair_tdoas(s, fs), pos)[0] for s in segs_y])
        record(f"gccphat-ls {wms}ms", [fit_direction(pair_tdoas(s, fs, True), pos)[0] for s in segs_y])
    seg5 = [y[:, o - pre:o - pre + int(0.005 * fs)] for o, _, _ in claps]
    record("onset-ls", [fit_direction(onset_times(s, fs), pos)[0] for s in seg5])
    ma = np.deg2rad(args.mics)
    lev = []
    for s in seg5:
        w = np.abs(s).max(1)
        lev.append(np.degrees(np.arctan2((w * np.sin(ma)).sum(), (w * np.cos(ma)).sum())) % 360)
    record("level", lev)

    print("\nmethod              median  mean  <=15deg  <=30deg   >60deg   (error vs labelled direction)")
    for name, e in sorted(results.items(), key=lambda kv: np.median(kv[1])):
        print(f"{name:18s} {np.median(e):6.1f} {e.mean():6.1f}  {(e <= 15).mean() * 100:5.0f}%   "
              f"{(e <= 30).mean() * 100:5.0f}%   {(e > 60).mean() * 100:5.0f}%")

    # per group detail for gcc-ls 10 ms
    n10 = int(0.010 * fs)
    td = np.array([pair_tdoas(y[:, o - pre:o - pre + n10], fs) for o, _, _ in claps])
    print("\ngcc-ls 10 ms per clap: true -> estimate (|u|), lags in samples 01/02/12")
    for (o, ang, g), t in zip(claps, td):
        est, mag = fit_direction(t, pos)
        lag = t * fs
        print(f"  {o / fs:7.2f} s  {ang:5.0f} -> {est:5.0f}  ({mag:4.2f})   "
              f"{lag[0]:6.1f} {lag[1]:6.1f} {lag[2]:6.1f}   closure {lag[0] - lag[1] + lag[2]:5.1f}")

    # geometry self-calibration
    truths = np.array([ang for _, ang, _ in claps])
    groups = np.array([g for _, _, g in claps])
    allpos = calibrate(td, truths)
    r = np.linalg.norm(allpos, axis=1)
    ang = np.degrees(np.arctan2(allpos[:, 1], allpos[:, 0])) % 360
    dists = [np.linalg.norm(allpos[i] - allpos[j]) for i, j in d.PAIRS]
    print("\nself-calibrated geometry (all claps): radius " +
          " / ".join(f"{v * 100:.1f}" for v in r) + " cm, angles " +
          " / ".join(f"{v:.0f}" for v in ang) + " deg, spacing 01/02/12 " +
          " / ".join(f"{v * 100:.1f}" for v in dists) + " cm")
    cv = []
    for g in np.unique(groups):
        m = groups == g
        pg = calibrate(td[~m], truths[~m])
        cv += [err(fit_direction(t, pg)[0], a) for t, a in zip(td[m], truths[m])]
    cv = np.array(cv)
    nominal = np.array([err(fit_direction(t, pos)[0], a) for t, a in zip(td, truths)])
    print(f"gcc-ls 10 ms, nominal geometry:        median {np.median(nominal):5.1f}  mean {nominal.mean():5.1f} deg")
    print(f"gcc-ls 10 ms, calibrated (leave-one-group-out): median {np.median(cv):5.1f}  mean {cv.mean():5.1f} deg")

    # per-channel delay calibration (on top of --cal, if given)
    o = calibrate_delays(td, truths, pos)
    print(f"\nper-channel delay vs A0 (all claps): A1 {o[0] * 1e6:+.1f} us, A2 {o[1] * 1e6:+.1f} us "
          f"({o[0] * fs:+.2f} / {o[1] * fs:+.2f} samples)")
    cv = []
    for g in np.unique(groups):
        m = groups == g
        og = calibrate_delays(td[~m], truths[~m], pos)
        cv += [err(fit_direction(t - PAIR_DELAY @ og, pos)[0], a) for t, a in zip(td[m], truths[m])]
    cv = np.array(cv)
    print(f"gcc-ls 10 ms, delay-calibrated (leave-one-group-out): median {np.median(cv):5.1f}  mean {cv.mean():5.1f} deg")
    if args.save_cal:
        total = DELAYS + np.r_[0.0, o]
        with open(args.save_cal, "w") as f:
            json.dump({"delays_us": [round(v * 1e6, 2) for v in total],
                       "from": args.recording, "claps": len(claps),
                       "note": "extra delay per channel A0, A1, A2 (us), for doa_live.py --cal"}, f, indent=1)
        print(f"saved {args.save_cal}")


if __name__ == "__main__":
    main()
