#!/usr/bin/env python3
"""Cut the ~2 min project video from the recorded takes (tools/record_take.py).

    python pitch/video/make_video.py            -> pitch/video/kit2026_video.mp4

Picture: the device's own web page (website.mp4 of each take: the camera with the speech
bubbles, speaker box, scope and transcript, as the deck shows them live). Sound: the deck's
microphones (deck_mono.wav), noise-reduced and levelled. Each cut is placed between two of
Whisper's segments, so no sentence is cut in half. The story follows pitch/VIDEO_PLAN.md:
start the meeting, the 360° turn to the empty chairs, then the plan at the whiteboard.

The laptop has no ffmpeg: frames are written with OpenCV, the sound with numpy, and
video_render.ps1 (Windows.Media.Editing) muxes both into a compact H.264 + AAC MP4.
"""
import json
import os
import subprocess
import sys
import wave

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
TAKES = os.path.join(ROOT, "recordings", "takes")
WORK = os.environ.get("VIDEO_WORK", os.path.join(TAKES, "_edit"))
OUT = os.path.join(HERE, "kit2026_video.mp4")
FPS, W, H, RATE = 30, 1920, 1080, 48000
LATENCY = 0.20        # s the page's picture lags the microphones (camera -> Jetson -> browser)
XF = 3                # frames of cross-dissolve at each cut (and the same audio crossfade)

# (take, from, to, chapter tag) in seconds of that take's website.mp4
EDIT = [
    # take 9: the meeting starts, the name, the news, the 360° turn to the empty chairs
    ("take9", 186.50, 194.40, None),           # "Cookie, start meeting" / "My name is Hannes"
    ("take9", 194.60, 206.40, None),           # great news ... a small problem / "Cookie, turn 360"
    ("take9", 206.40, 219.00, None),           # (turn) as you can see ... hung up their jackets
    ("take9", 221.85, 229.75, None),           # we still need to present our marketing ideas by 12 PM
    # take 10: the plan at the whiteboard
    ("take10", 242.40, 250.95, "1  Drone shot"),
    ("take10", 250.85, 266.95, "2a  Hardware"),  # abilities: hardware, three mics, the Pi, the Jetson
    ("take10", 267.05, 288.40, "2b  Software"),  # time differences -> direction -> match a face
    ("take10", 302.85, 309.50, "3  Other applications"),  # hearing aid
    ("take10", 320.75, 325.00, "3  Other applications"),  # security system, in the dark
    ("take10", 334.75, 342.80, "3  Other applications"),  # if they break in: exactly where they are
    ("take10", 350.10, 355.70, "4  What makes it special"),  # a directional mic: 80 bucks
    ("take10", 358.25, 362.20, "4  What makes it special"),  # three mics for two or three bucks
    ("take10", 366.10, 372.85, "4  What makes it special"),  # runs locally, no internet
    ("take10", 389.00, 391.15, None),          # I will send you all the transcript
    ("take10", 398.10, 403.00, None),          # "Cookie, meeting end" (the page lost Whisper's
                                               # stream at 404 s, so its "Transcript ready" box
                                               # never came: the minutes card below shows the file)
]
TITLE_S = 4.0         # title over the first shot
MINUTES_S = 5.5       # the minutes the deck wrote for this meeting (excerpt)
MINUTES_FILE = "meeting_20261206_075752.md"   # take 10, first run
MINUTES_LINES = [     # line prefixes to show, in order (the file's own words, cut with ...)
    "**[07:58:03]", "**[07:58:25]", "**[07:59:10]", "**[07:59:17]", "**[07:59:43]", "**[08:00:49]"]
END_S = 4.5           # end card


def font(size, bold=False):
    for name in (("segoeuib.ttf", "arialbd.ttf") if bold else ("segoeui.ttf", "arial.ttf")):
        p = os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts", name)
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


class Take:
    def __init__(self, name):
        d = os.path.join(TAKES, name)
        meta = json.load(open(os.path.join(d, "take.json")))
        self.skip = meta["website_t0_laptop"] - meta["jetson_audio_t0_laptop"]
        self.cap = cv2.VideoCapture(os.path.join(d, "website.mp4"))
        with wave.open(os.path.join(d, "deck_mono.wav")) as w:
            self.rate = w.getframerate()
            self.audio = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768

    def frames(self, a, b):
        """The frames of [a, b), one at a time."""
        i0, i1 = int(round(a * FPS)), int(round(b * FPS))
        self.cap.set(cv2.CAP_PROP_POS_FRAMES, i0)
        last = None
        for _ in range(i1 - i0):
            ok, f = self.cap.read()
            if not ok:
                f = last if last is not None else np.zeros((H, W, 3), np.uint8)
            if f.shape[1] != W:
                f = cv2.resize(f, (W, H), interpolation=cv2.INTER_AREA)
            last = f
            yield f

    STEP = 0.02       # s per energy frame

    def energy(self, t0, t1):
        """dB per 40 ms window, every 20 ms, of the microphones over [t0, t1] (video time)."""
        fr = int(self.STEP * self.rate)
        s0 = int((t0 + self.skip - LATENCY) * self.rate)
        s1 = int((t1 + self.skip - LATENCY) * self.rate)
        x = self.audio[max(0, s0):max(0, s1)]
        e = (x[: len(x) // fr * fr].reshape(-1, fr) ** 2).mean(axis=1)
        e = np.convolve(e, np.ones(2) / 2, "same")
        return 10 * np.log10(e + 1e-12)

    def set_threshold(self, a, b):
        """Speech = 16 dB above the take's noise floor (10th percentile over [a, b])."""
        self.thr = float(np.percentile(self.energy(a, b), 10)) + 16.0

    def cut_start(self, a):
        """0.1 s before the first word at or after a - 0.3 s: Whisper's segment starts are
        early (its VAD pre-roll), and a word that started before is not cut into."""
        e = self.energy(a - 0.3, a + 1.0)
        speech = e > self.thr
        for i in range(len(e) - 3):
            if speech[i:i + 4].all():                        # 80 ms of speech: a word
                if i == 0:                                   # already talking: keep a
                    return a
                return a - 0.3 + max(0, i - 5) * self.STEP   # 100 ms before it
        return a

    def cut_end(self, b):
        """In the first real pause (>= 120 ms below the threshold) from b - 0.3 s on, so the
        last word stays whole and no fragment of the next one comes along."""
        e = self.energy(b - 0.3, b + 0.8)
        quiet = e <= self.thr
        for i in range(len(e) - 6):
            if quiet[i:i + 6].all():
                return b - 0.3 + (i + 6) * self.STEP         # 120 ms in: the crossfade stays in the pause
        return b

    def noise_profile(self, a, b, n=1024, hop=1024):
        """Per-bin noise magnitude (15th percentile) over [a, b] of this take."""
        s0 = max(0, int((a + self.skip - LATENCY) * self.rate))
        s1 = min(len(self.audio), int((b + self.skip - LATENCY) * self.rate))
        x = self.audio[s0:s1]
        win = np.hanning(n).astype(np.float32)
        mag = np.abs(np.stack([np.fft.rfft(x[i:i + n] * win) for i in range(0, len(x) - n, hop)]))
        return np.percentile(mag, 15, axis=0)

    def sound(self, a, n_frames):
        n = int(round(n_frames / FPS * RATE))
        s0 = int(round((a + self.skip - LATENCY) * self.rate))
        x = self.audio[max(0, s0): max(0, s0) + int(n * self.rate / RATE) + 2]
        if s0 < 0:
            x = np.concatenate([np.zeros(-s0, np.float32), x])
        # 48001 Hz (the mic clock) -> 48000
        t = np.linspace(0, len(x) - 1, n)
        return np.interp(t, np.arange(len(x)), x).astype(np.float32) if len(x) > 1 else np.zeros(n, np.float32)


def denoise(x, noise, n=1024, hop=256, reduce=0.85, floor=0.15):
    """Spectral gating against `noise` (per-bin magnitude, Take.noise_profile): bins near
    the noise level are turned down (to `floor`), speech well above it passes."""
    win = np.hanning(n).astype(np.float32)
    pad = np.concatenate([np.zeros(n, np.float32), x, np.zeros(n, np.float32)])
    idx = np.arange(0, len(pad) - n, hop)
    spec = np.stack([np.fft.rfft(pad[i:i + n] * win) for i in idx])
    mag = np.abs(spec)
    gain = np.clip(1 - reduce * (noise * 1.5) / np.maximum(mag, 1e-9), floor, 1.0)
    # smooth the gain over time and frequency against "musical noise"
    k = np.ones(5) / 5
    gain = np.apply_along_axis(lambda g: np.convolve(g, k, "same"), 0, gain)
    gain = np.apply_along_axis(lambda g: np.convolve(g, np.ones(3) / 3, "same"), 1, gain)
    out = np.zeros(len(pad), np.float32)
    norm = np.zeros(len(pad), np.float32)
    for j, i in enumerate(idx):
        out[i:i + n] += np.fft.irfft(spec[j] * gain[j], n).astype(np.float32) * win
        norm[i:i + n] += win ** 2
    out /= np.maximum(norm, 1e-6)
    return out[n:n + len(x)]


def level_gain(x, target_db=-19.0):
    """The gain that brings the speech (the loudest 30 % of 50 ms blocks) to target_db RMS."""
    b = 2400
    blocks = x[: len(x) // b * b].reshape(-1, b)
    rms = np.sqrt((blocks ** 2).mean(axis=1) + 1e-12)
    speech = rms[rms >= np.percentile(rms, 70)]
    cur = 20 * np.log10(np.sqrt((speech ** 2).mean()) + 1e-12)
    return 10 ** ((target_db - cur) / 20)


def overlay(frame, draw_fn):
    img = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)).convert("RGBA")
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw_fn(ImageDraw.Draw(layer))
    return cv2.cvtColor(np.array(Image.alpha_composite(img, layer).convert("RGB")), cv2.COLOR_RGB2BGR)


def chapter_fn(text, alpha):
    f = font(34, bold=True)

    def draw(d):
        x, y = 118, 980
        tw = d.textlength(text, font=f)
        d.rounded_rectangle([x - 18, y - 12, x + tw + 18, y + 50], 14, fill=(17, 18, 22, int(200 * alpha)),
                            outline=(255, 122, 26, int(255 * alpha)), width=3)
        d.text((x, y - 4), text, font=f, fill=(255, 255, 255, int(255 * alpha)))
    return draw


def title_fn(alpha):
    f1, f2 = font(54, bold=True), font(30)

    def draw(d):
        x, y = 118, 860
        l1 = "KIT2026  ·  the meeting microphone that knows who is talking"
        l2 = "Live from the device's own web page  ·  everything runs offline on the deck"
        w = max(d.textlength(l1, font=f1), d.textlength(l2, font=f2))
        d.rounded_rectangle([x - 26, y - 20, x + w + 26, y + 120], 18, fill=(17, 18, 22, int(215 * alpha)))
        d.rectangle([x - 26, y - 20, x - 18, y + 120], fill=(255, 122, 26, int(255 * alpha)))
        d.text((x, y - 6), l1, font=f1, fill=(255, 255, 255, int(255 * alpha)))
        d.text((x, y + 70), l2, font=f2, fill=(205, 208, 214, int(255 * alpha)))
    return draw


def minutes_card(bg):
    """The deck's own minutes of this meeting (take 10, first run), as written: an excerpt."""
    import re
    text = open(os.path.join(TAKES, "take10", MINUTES_FILE), encoding="utf-8").read()
    rows = []
    for pre in MINUTES_LINES:
        line = next(l for l in text.splitlines() if l.startswith(pre))
        m = re.match(r"\*\*\[(\d\d:\d\d:\d\d)\] ([^(]+?) \(\d+°\):\*\* (.*)", line)
        rows.append(m.groups())
    footer = next(l for l in text.splitlines() if l.startswith("Ended "))
    img = Image.fromarray(cv2.cvtColor(cv2.GaussianBlur(bg, (0, 0), 18), cv2.COLOR_BGR2RGB)).convert("RGBA")
    layer = Image.new("RGBA", img.size, (12, 13, 16, 200))
    d = ImageDraw.Draw(layer)
    f_h, f_m, f_t, f_s = font(46, bold=True), font(26), font(32), font(28, bold=True)
    x0, y0, x1, y1 = 200, 150, 1720, 930
    d.rounded_rectangle([x0, y0, x1, y1], 22, fill=(23, 24, 29, 245), outline=(255, 122, 26, 255), width=4)
    d.text((x0 + 50, y0 + 40), "Transcript ready", font=f_h, fill=(255, 122, 26, 255))
    d.text((x0 + 50, y0 + 105), "%s  ·  written by the deck during this meeting (excerpt)" % MINUTES_FILE,
           font=f_m, fill=(170, 174, 182, 255))
    y = y0 + 175
    for tm, who, said in rows:
        said = said if len(said) <= 74 else said[:72].rsplit(" ", 1)[0] + " ..."
        d.text((x0 + 50, y), tm, font=f_m, fill=(150, 154, 162, 255))
        d.text((x0 + 200, y - 3), who, font=f_s, fill=(233, 75, 120, 255))
        d.text((x0 + 340, y - 4), said, font=f_t, fill=(235, 237, 240, 255))
        y += 78
    d.text((x0 + 50, y1 - 75), footer, font=f_m, fill=(170, 174, 182, 255))
    return cv2.cvtColor(np.array(Image.alpha_composite(img, layer).convert("RGB")), cv2.COLOR_RGB2BGR)


def end_card(bg):
    img = Image.fromarray(cv2.cvtColor(cv2.GaussianBlur(bg, (0, 0), 18), cv2.COLOR_BGR2RGB)).convert("RGBA")
    layer = Image.new("RGBA", img.size, (12, 13, 16, 215))
    d = ImageDraw.Draw(layer)
    f1, f2, f3 = font(84, bold=True), font(40), font(32)
    d.text((160, 250), "KIT2026  acoustic camera", font=f1, fill=(255, 255, 255, 255))
    d.rectangle([160, 365, 400, 373], fill=(255, 122, 26, 255))
    lines = ["Hears who is talking, turns the camera to them,",
             "and writes down who said what.",
             "",
             "3 microphones on one clock  ·  Raspberry Pi  ·  Jetson Orin Nano",
             "Whisper + YOLO on the Jetson  ·  no internet, nothing leaves the room"]
    y = 420
    for l in lines:
        d.text((160, y), l, font=f2 if y < 520 else f3, fill=(225, 228, 233, 255))
        y += 58 if l else 30
    d.text((160, 900), "KA:IGNITE  ·  Track 2 (Edge AI)", font=f3, fill=(255, 122, 26, 255))
    return cv2.cvtColor(np.array(Image.alpha_composite(img, layer).convert("RGB")), cv2.COLOR_RGB2BGR)


def main():
    os.makedirs(WORK, exist_ok=True)
    takes = {}
    vid_path = os.path.join(WORK, "video_silent.mp4")
    wav_path = os.path.join(WORK, "audio.wav")
    writer = cv2.VideoWriter(vid_path, cv2.VideoWriter_fourcc(*"avc1"), FPS, (W, H))
    audio_parts = []
    prev_tail = None                    # last XF frames of the previous clip, for the dissolve
    total = 0
    tags = []                           # (first frame, last frame, tag) in the output
    span = {}
    for take, a, b, _ in EDIT:
        lo, hi = span.get(take, (a, b))
        span[take] = (min(lo, a), max(hi, b))
    noise = {}
    prev_take, prev_b, gain = None, None, 1.0
    for k, (take, a, b, tag) in enumerate(EDIT):
        t = takes.setdefault(take, Take(take))
        if not hasattr(t, "thr"):
            t.set_threshold(*span[take])
        a0, b0 = a, b
        a = t.cut_start(a) if k > 0 else a              # the opening keeps its lead-in
        b = t.cut_end(b) if k < len(EDIT) - 1 else b
        # the next part of the same take, straight on: no cut at all (no repeat, no dissolve)
        cont = take == prev_take and a - prev_b < 0.5
        if cont:
            a = prev_b
        print("        cut moved: start %+.2f s, end %+.2f s%s" % (a - a0, b - b0, "  (continues)" if cont else ""),
              flush=True)
        if take not in noise:
            noise[take] = t.noise_profile(*span[take])
        n = int(round(b * FPS)) - int(round(a * FPS))
        snd = denoise(t.sound(a, n), noise[take])
        if not cont:
            gain = level_gain(snd)
        snd = snd * gain
        is_last = k == len(EDIT) - 1
        tail, written = [], 0
        if cont:                                          # the held-back frames, unblended
            for f in prev_tail:
                writer.write(f)
                written += 1
            prev_tail = None
        for i, f in enumerate(t.frames(a, b)):
            if prev_tail is not None and i < XF:          # dissolve from the previous clip
                w = (i + 1) / (XF + 1)
                f = cv2.addWeighted(prev_tail[i], 1 - w, f, w, 0)
            if not is_last and i >= n - XF:               # held back: blended into the next clip
                tail.append(f)
                continue
            writer.write(f)
            written += 1
            last = f
        prev_tail = tail
        prev_take, prev_b = take, b
        tags.append((total, total + written, tag))
        total += written
        audio_parts.append((snd, cont))
        print("%-7s %7.2f-%7.2f  %5.2f s  %s" % (take, a, b, n / FPS, tag or ""), flush=True)
    writer.release()

    # second pass: title and chapter tags (re-read the silent cut, draw, write the final frames)
    cap = cv2.VideoCapture(vid_path)
    final_path = os.path.join(WORK, "video_final_silent.mp4")
    out = cv2.VideoWriter(final_path, cv2.VideoWriter_fourcc(*"avc1"), FPS, (W, H))
    fi = 0
    while True:
        ok, f = cap.read()
        if not ok:
            break
        t = fi / FPS
        if t < TITLE_S:
            a = min(1.0, t / 0.4, (TITLE_S - t) / 0.5)
            f = overlay(f, title_fn(max(0.0, a)))
        tag = next((g for s, e, g in tags if s <= fi < e), None)
        if tag:
            s = next(s for s, e, g in tags if g == tag)          # first frame with this tag
            e = max(e for s2, e, g in tags if g == tag)          # last frame with this tag
            a = min(1.0, (fi - s) / 8, (e - fi) / 8)
            f = overlay(f, chapter_fn(tag, max(0.0, a)))
        out.write(f)
        fi += 1
    mins = minutes_card(last)
    n_min = int(MINUTES_S * FPS)
    for i in range(n_min):
        a = min(1.0, i / 12)
        out.write(cv2.addWeighted(last, 1 - a, mins, a, 0))
    card = end_card(last)
    n_end = int(END_S * FPS)
    for i in range(n_end):
        a = min(1.0, i / 12)
        out.write(cv2.addWeighted(mins, 1 - a, card, a, 0))
    out.release()
    n_video = fi + n_min + n_end

    # sound: the clips with short crossfades, a fade at the end, silence under the end card
    xf = int(XF / FPS * RATE)
    snd = audio_parts[0][0]
    for p, cont in audio_parts[1:]:
        if cont:                                          # same take, straight on
            snd = np.concatenate([snd, p])
            continue
        ramp = np.linspace(0, 1, xf, dtype=np.float32)
        snd = np.concatenate([snd[:-xf], snd[-xf:] * (1 - ramp) + p[:xf] * ramp, p[xf:]])
    snd = np.concatenate([snd, np.zeros(int((MINUTES_S + END_S) * RATE) + RATE, np.float32)])
    snd = snd[: int(n_video / FPS * RATE)]
    fade = int(0.6 * RATE)
    end_speech = int(fi / FPS * RATE)
    snd[end_speech - fade:end_speech] *= np.linspace(1, 0, fade, dtype=np.float32)
    snd[end_speech:] = 0
    snd = np.tanh(snd * 1.2) / np.tanh(1.2)                       # soft limiter
    with wave.open(wav_path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
        w.writeframes((np.clip(snd, -1, 1) * 32767).astype("<i2").tobytes())
    print("cut: %.1f s video, %.1f s sound" % (n_video / FPS, len(snd) / RATE), flush=True)

    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                        os.path.join(HERE, "video_render.ps1"), "-Video", final_path, "-Audio", wav_path,
                        "-Out", OUT, "-VideoKbps", os.environ.get("VIDEO_KBPS", "4000")],
                       capture_output=True, text=True)
    print(r.stdout.strip(), r.stderr.strip()[-800:])
    if r.returncode or not os.path.exists(OUT):
        sys.exit("render failed")


if __name__ == "__main__":
    main()
