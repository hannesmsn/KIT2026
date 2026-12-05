#!/usr/bin/env python3
"""Simulated 3-mic recordings of the upper deck in a room, with known sources.

There are no recordings of two people talking at once yet, so this makes them: a shoebox
room (image-source model, fractional delays), the deck's mics (radius 150.2 mm at 330, 210,
90 deg, sampled one after another by the ADC like the real firmware), sources at chosen
bearings, distances and heights, and pink noise at each mic. The live data need not be
speech, so besides speech-like sounds there are noise, music-like tones and clicks:

    voice      speech-like: glottal pulses (f0 100-160 Hz) through switching vowel
               formants, syllables of 80-280 ms, pauses, fricative bursts. Not a real voice.
    voice_hi   the same with f0 180-260 Hz
    babble     pink noise switched on and off in syllable-like bursts
    noise      steady pink noise (a fan)
    music      harmonic tones changing every 0.4 s
    clicks     short decaying noise bursts (claps, knocks), about 6 per second

    python tools/sim_room.py out.wav voice@265 voice_hi@295          two talkers 30 deg apart
    python tools/sim_room.py out.wav voice@270:1.2:1.5:-6 music@40   bearing:dist:height:dB
    python tools/doa_live.py --replay out.wav --map-to 192.168.55.1:5900   (see it on the page)

Writes out.wav (3 channels, 48 kHz, 16-bit, the format of tools/doa_live.py --record and
record_prompts.py) and out.json (rates, mic geometry and the sources, for --replay and the
benches). --images also writes each source's own 3-mic signal (out.src0.wav, ...), the
references for separation scores. tools/multi_source_bench.py uses scene() directly.

The model is simple: frequency-independent wall reflection (--beta, 0.75 gives a reverberation
time of about 0.4 s in the default 7 x 5.5 x 3 m room), point sources, ideal omni mics. Real
rooms, mouths and mics add more; treat results as a comparison between methods, not as
the numbers the deck will reach.
"""
import argparse
import json
import os
import sys
import wave

import numpy as np

FS = 48000
C = 343.0
RADIUS = 0.1502
MIC_DEG = (330.0, 210.0, 90.0)          # A0, A1, A2 (tools/doa_live.py MIC_DEG)
ADC_RATE = FS * 9                       # 432 kS/s: A1 1/ADC_RATE after A0, A2 2/ADC_RATE
ROOM = (7.0, 5.5, 3.0)                  # m
DECK = (3.2, 2.4)                       # deck centre in the room, m
MIC_Z = 0.9                             # mic plane above the floor, m
KINDS = ("voice", "voice_hi", "babble", "noise", "music", "clicks")


def mic_positions(deck=DECK):
    a = np.deg2rad(MIC_DEG)
    return np.stack([deck[0] + RADIUS * np.cos(a), deck[1] + RADIUS * np.sin(a),
                     np.full(3, MIC_Z)], 1)


def source_position(bearing, dist=1.5, height=1.45, deck=DECK):
    """Deck frame bearing (deg, CCW from +x), horizontal distance and height above the floor."""
    a = np.deg2rad(bearing)
    return np.array([deck[0] + dist * np.cos(a), deck[1] + dist * np.sin(a), height])


def rir(src, mic, room=ROOM, beta=0.75, order=10, n=12000):
    """Image-source room impulse response at FS, n samples, fractional delays."""
    L = np.asarray(room, float)
    rs = np.arange(-order, order + 1)
    nx, ny, nz = (g.ravel() for g in np.meshgrid(rs, rs, rs, indexing="ij"))
    keep = np.abs(nx) + np.abs(ny) + np.abs(nz) <= order
    nx, ny, nz = nx[keep], ny[keep], nz[keep]
    pos, refl = [], []
    for q in (0, 1):
        for r in (0, 1):
            for s in (0, 1):
                pos.append(np.stack([2 * nx * L[0] + (1 - 2 * q) * src[0],
                                     2 * ny * L[1] + (1 - 2 * r) * src[1],
                                     2 * nz * L[2] + (1 - 2 * s) * src[2]], 1))
                refl.append(np.abs(2 * nx - q) + np.abs(2 * ny - r) + np.abs(2 * nz - s))
    pos, refl = np.concatenate(pos), np.concatenate(refl)
    d = np.linalg.norm(pos - mic, axis=1)
    t = d / C * FS
    ok = t < n - 20
    t, amp = t[ok], (beta ** refl / (4 * np.pi * d))[ok]
    k = np.arange(-16, 17)
    i0 = np.floor(t).astype(int)
    taps = np.sinc(k[None] - (t - i0)[:, None]) * np.hanning(35)[1:-1][None]
    h = np.zeros(n + 40)
    np.add.at(h, (i0[:, None] + k[None] + 16).ravel(), (amp[:, None] * taps).ravel())
    return h[16:16 + n]


# ---------------------------------------------------------------------------- signals

def _lfilter(b, a, x):
    from scipy.signal import lfilter
    return lfilter(b, a, x)


def pink(n, rng):
    X = np.fft.rfft(rng.standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / FS)
    X[1:] /= np.sqrt(f[1:] / 100)
    X[0] = 0
    return np.fft.irfft(X, n)


def _resonator(x, f, bw):
    r = np.exp(-np.pi * bw / FS)
    th = 2 * np.pi * f / FS
    return _lfilter([1 - r], [1, -2 * r * np.cos(th), r * r], x)


VOWELS = [(730, 1090, 2440), (270, 2290, 3010), (300, 870, 2240), (530, 1840, 2480),
          (660, 1720, 2410), (490, 1350, 1690), (570, 840, 2410), (440, 1020, 2240)]


def voice(n, rng, f0=(100, 160)):
    out = np.zeros(n)
    i = 0
    f0c = rng.uniform(*f0)
    while i < n:
        L = min(int(rng.uniform(0.08, 0.28) * FS), n - i)
        if L <= 0:
            break
        if rng.random() < 0.25:                          # fricative or silence
            if rng.random() < 0.6:
                fr = _resonator(rng.standard_normal(L), rng.uniform(3500, 6000), 1500) * 0.3
                out[i:i + L] = fr * np.hanning(L)
        else:
            f0s = f0c * np.exp(np.cumsum(rng.normal(0, 0.002, L)))
            pulses = np.diff(np.floor(np.cumsum(f0s / FS)), prepend=0) > 0
            src = _lfilter([1], [1, -0.97], pulses.astype(float)) + 0.02 * rng.standard_normal(L)
            F = VOWELS[rng.integers(len(VOWELS))]
            y = sum(_resonator(src, f, 80 + 0.06 * f) * g for f, g in zip(F, (1.0, 0.6, 0.3)))
            out[i:i + L] = y * np.hanning(L) ** 0.5
        i += L
        if rng.random() < 0.12:                          # a pause between words
            i += int(rng.uniform(0.1, 0.35) * FS)
    return out


def bursts(n, rng, pause=0.3):
    env = np.zeros(n)
    i = 0
    while i < n:
        L = int(rng.uniform(0.08, 0.3) * FS)
        if rng.random() > pause:
            w = np.hanning(L) ** 0.5 * rng.uniform(0.4, 1.0)
            env[i:i + L] = w[:max(0, min(L, n - i))]
        i += L
        if rng.random() < 0.15:
            i += int(rng.uniform(0.1, 0.4) * FS)
    return env


def music(n, rng):
    out = np.zeros(n)
    t = np.arange(n) / FS
    seg = int(0.4 * FS)
    for i in range(0, n, seg):
        f = 110 * 2 ** (rng.integers(0, 24) / 12)
        tt = t[i:i + seg]
        out[i:i + seg] = sum(np.sin(2 * np.pi * f * k * tt) / k for k in range(1, 8)) \
            * np.hanning(len(tt)) ** 0.3
    return out


def clicks(n, rng, rate=6.0):
    x = np.zeros(n)
    for i in rng.integers(0, max(1, n - 500), int(n / FS * rate)):
        x[i:i + 300] += rng.standard_normal(300) * np.exp(-np.arange(300) / 40)
    return x


def signal(kind, n, rng):
    """A dry source signal of n samples, unit RMS, nothing below 80 Hz (the glottal
    pulses' integrator would otherwise put most of the energy near DC, which no mouth or
    mic delivers)."""
    x = {"voice": lambda: voice(n, rng), "voice_hi": lambda: voice(n, rng, (180, 260)),
         "babble": lambda: pink(n, rng) * bursts(n, rng), "noise": lambda: pink(n, rng),
         "music": lambda: music(n, rng), "clicks": lambda: clicks(n, rng)}[kind]()
    X = np.fft.rfft(x)
    X[np.fft.rfftfreq(n, 1 / FS) < 80.0] = 0
    x = np.fft.irfft(X, n)
    return x / (x.std() + 1e-12)


# ---------------------------------------------------------------------------- scenes

def scene(sources, seconds=6.0, seed=0, beta=0.75, snr_db=25.0, deck=DECK):
    """sources: [(kind, bearing deg, level dB, distance m, height m), ...] (level relative,
    distance horizontal from the deck centre, height above the floor; the mics are at
    MIC_Z). kind is one of KINDS or a dry signal at FS (array; cut or padded to the
    scene, scaled to unit RMS over its non-silent part), e.g. recorded or synthesised
    speech. Returns (mix (3, n), [each source's own (3, n) signal at the mics]). The noise
    is snr_db below the first source's level at the mics, independent per mic."""
    rng = np.random.default_rng(seed)
    n = int(seconds * FS)
    mics = mic_positions(deck)
    images = []
    for kind, bearing, level, dist, height in sources:
        if isinstance(kind, str):
            s = signal(kind, n, rng)
        else:
            s = np.zeros(n)
            k = np.asarray(kind, float)[:n]
            s[:len(k)] = k
            loud = np.abs(s) > 0.01 * np.abs(s).max() if s.any() else np.ones(n, bool)
            s /= np.sqrt(np.mean(s[loud] ** 2)) + 1e-12
        s = s * 10 ** (level / 20)
        p = source_position(bearing, dist, height, deck)
        ys = []
        for m in range(3):
            h = rir(p, mics[m], beta=beta)
            # channel m is sampled m / ADC_RATE later: advance the response by that much
            H = np.fft.rfft(h, 2 * len(h))
            f = np.fft.rfftfreq(2 * len(h), 1 / FS)
            h = np.fft.irfft(H * np.exp(2j * np.pi * f * m / ADC_RATE), 2 * len(h))[:len(h)]
            ys.append(_fftconvolve(s, h)[:n])
        images.append(np.array(ys))
    x = sum(images)
    ref = np.sqrt(np.mean(images[0] ** 2)) if images else 1.0
    noise = np.stack([pink(n, rng) for _ in range(3)])
    noise *= ref * 10 ** (-snr_db / 20) / noise.std()
    return x + noise, images


def _fftconvolve(a, b):
    try:
        from scipy.signal import fftconvolve
    except ImportError:                 # numpy only (the CI job installs nothing else)
        n = len(a) + len(b) - 1
        N = 1 << (n - 1).bit_length()
        return np.fft.irfft(np.fft.rfft(a, N) * np.fft.rfft(b, N), N)[:n]
    return fftconvolve(a, b)


def parse_source(spec):
    """kind@bearing[:dist[:height[:level dB]]]"""
    kind, _, rest = spec.partition("@")
    if kind not in KINDS or not rest:
        raise argparse.ArgumentTypeError(f"{spec!r}: need KIND@BEARING, KIND one of {KINDS}")
    v = [float(x) for x in rest.split(":")]
    bearing, dist, height, level = (v + [None] * 4)[:4]
    return (kind, bearing, level or 0.0, dist or 1.5, height or 1.45)


def write_wav(path, x, peak):
    pcm = np.clip(np.round(x / peak * 20000), -32768, 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(x.shape[0])
        w.setsampwidth(2)
        w.setframerate(FS)
        w.writeframes(np.ascontiguousarray(pcm.T).tobytes())


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", help="output WAV")
    ap.add_argument("sources", nargs="+", type=parse_source,
                    help="KIND@BEARING[:DIST[:HEIGHT[:DB]]], e.g. voice@265 voice_hi@295:1.6")
    ap.add_argument("--seconds", type=float, default=8.0)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--beta", type=float, default=0.75, help="wall reflection factor (0 = no room)")
    ap.add_argument("--snr", type=float, default=25.0, help="dB, mic noise below the first source")
    ap.add_argument("--images", action="store_true", help="also write each source alone")
    args = ap.parse_args()
    x, images = scene(args.sources, args.seconds, args.seed, args.beta, args.snr)
    peak = float(np.abs(x).max()) or 1.0
    write_wav(args.out, x, peak)
    base = os.path.splitext(args.out)[0]
    if args.images:
        for k, im in enumerate(images):
            write_wav(f"{base}.src{k}.wav", im, peak)       # same scale: they add up to the mix
    meta = {"rate": FS, "adc_rate": ADC_RATE, "oversample": 3, "mics": list(MIC_DEG),
            "radius": RADIUS, "simulated": True, "beta": args.beta, "snr_db": args.snr,
            "seed": args.seed, "sources": [{"kind": k, "deg": b, "level_db": lv, "dist": d,
                                            "height": h} for k, b, lv, d, h in args.sources]}
    with open(base + ".json", "w") as f:
        json.dump(meta, f, indent=1)
    print(f"{args.out}: {args.seconds:g} s, " + ", ".join(
        f"{k} at {b:g} deg" for k, b, *_ in args.sources), file=sys.stderr)


if __name__ == "__main__":
    main()
