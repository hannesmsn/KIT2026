#!/usr/bin/env python3
""""How the deck hears where a sound comes from": a graphic over a real photo of the deck,
driven by a real recording.

    python video/v2/tdoa_graphic.py                       -> video/v2/out/tdoa_graphic.mp4 (silent)
    python video/v2/tdoa_graphic.py --vo                  also tdoa_graphic_vo.mp4 with Hannes' line
    python video/v2/tdoa_graphic.py --still 9.5 f.png     one frame (checking the layout)

What is real and what is drawn:
  - The background is photo_3.jpg (the deck from above) and photo_7_jetson.jpg (the Jetson).
  - The mic markers sit on the three mic boards in the photo. The deck plane is mapped into the
    photo with the affine transform through those three boards (mic geometry from
    tools/doa_live.py: r = 150.2 mm at 330 / 210 / 90 deg), so circles in the deck plane become
    the ellipses the camera sees (perspective is ignored: a few % at the far mic).
  - The sound is one knock on the table from take 3 (recordings/takes/take3/deck_3ch.wav,
    t = 370.825 s). doa_live.py's detector puts it at 223 deg; the cross-correlation of the
    three channels gives +0.60 ms and +0.76 ms after the first mic, which a 222.4 deg source fits
    to 0.02 ms. The waveforms in the card are those samples (500 Hz - 10 kHz band-pass), and
    the wavefront is a circle around a source 1 m away at 223 deg, slowed SLOW times.
Timing follows Hannes' line in the current cut (out/v1_original.mp4, 60.50 - 73.30 s):
"And the Jetson is the place where the real magic happens ... and then tell where the sound
is coming from."
"""
import argparse
import math
import os
import subprocess
import sys
import wave

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import doa_live as D  # noqa: E402

W, H, FPS = 1920, 1080, 30
DUR = 13.8
OUT = os.path.join(HERE, "out")
ASSETS = os.path.join(HERE, "assets")

# ---- the recording ----------------------------------------------------------------------
TAKE_WAV = os.path.join(ROOT, "recordings", "takes", "take3", "deck_3ch.wav")
EVENT_T = 370.825                 # s into take 3 (doa_live hit: 223.0 deg, conf 0.63)
ANGLE = 223.0                     # deg, deck frame
DELAYS_MS = {"A1": 0.0, "A0": 0.595, "A2": 0.760}   # measured, after the first mic
DELAY_TXT = {"A1": "0.00 ms", "A0": "+0.60 ms", "A2": "+0.76 ms"}
RADIUS_MM = 150.2
MIC_DEG = {"A0": 330.0, "A1": 210.0, "A2": 90.0}
SRC_RANGE_MM = 1000.0
C_MM_PER_MS = 343.0

# ---- the photo --------------------------------------------------------------------------
DECK = os.path.join(ASSETS, "photo_3.jpg")
JETSON = os.path.join(ASSETS, "photo_7_jetson.jpg")
MIC_PX = {"A2": (612, 177), "A0": (1741, 532), "A1": (329, 1212)}   # MEMS boards in photo_3
CAM_PX = (941, 628)
# numbered in the order the knock reached them
ORDER = ["A1", "A0", "A2"]
NAME = {"A1": "MIC 1", "A0": "MIC 2", "A2": "MIC 3"}
COL = {"A1": (255, 122, 26), "A0": (255, 216, 77), "A2": (255, 79, 163)}   # orange, yellow, pink
WHITE = (255, 255, 255)
ORANGE = (255, 122, 26)

# ---- layout: the photo full height on the left, a panel on the right ----------------------
PHOTO_X = (150, 1950)             # the part of photo_3 shown (full height 0..1500)
PANEL_X = 1296                    # = 1800 px * 0.72
PANEL_BG = (13, 15, 19)

# ---- timeline (s into the scene; VO words from out/v1_original.mp4 minus 60.50) ----------
T_XFADE = (3.25, 3.95)            # Jetson -> deck
T_MICS = 4.1                      # "...take the time difference"
T_CARD = 5.4
SLOW_S_PER_MS = 2.6               # 1 ms of sound = 2.6 s on screen (2600x slower)
T_HIT1 = 7.45                     # front reaches mic 1 ("...sound waves to hit each microphone")
T_WAVE0 = 6.2
T_WAVE_OUT = (10.6, 11.6)
T_ARROW = 9.95
ARROW_MM = 175.0                    # "...and then tell where the sound is coming from"
SLOW = int(round(SLOW_S_PER_MS * 1000))


def font(size, weight="Regular", mono=False):
    f = ImageFont.truetype("/System/Library/Fonts/" + ("SFNSMono.ttf" if mono else "SFNS.ttf"), size)
    try:
        f.set_variation_by_name(weight)
    except Exception:
        pass
    return f


F_CAP = font(34, "Semibold")
F_CAP_N = font(30, "Bold", mono=True)
F_LABEL = font(26, "Semibold", mono=True)
F_SMALL = font(21, "Medium", mono=True)
F_NOTE = font(20, "Regular")
F_BIG = font(30, "Bold", mono=True)
F_TITLE = font(46, "Bold")


def ease(x):
    x = min(max(x, 0.0), 1.0)
    return x * x * (3 - 2 * x)


def ramp(t, a, b):
    return ease((t - a) / (b - a)) if b > a else float(t >= a)


# ---- drawing: premultiplied float layers ------------------------------------------------
class Layer:
    """Premultiplied RGBA float canvas. Shapes are drawn opaque (with antialiasing) and
    the whole layer is composited with an opacity, so overlapping strokes don't double up."""

    def __init__(self):
        self.a = np.zeros((H, W, 4), np.float32)

    def poly(self, pts, color, width, closed=False):
        p = np.round(np.asarray(pts, np.float64) * 16).astype(np.int32).reshape(-1, 1, 2)
        cv2.polylines(self.a, [p], closed, (*[c / 255 for c in color], 1.0), width, cv2.LINE_AA, 4)

    def line(self, p0, p1, color, width):
        self.poly([p0, p1], color, width)

    def circle(self, c, r, color, width=-1):
        cv2.circle(self.a, (int(round(c[0] * 16)), int(round(c[1] * 16))), int(round(r * 16)),
                   (*[x / 255 for x in color], 1.0), width, cv2.LINE_AA, 4)

    def rrect(self, x0, y0, x1, y1, r, color):
        m = np.zeros((H, W), np.uint8)
        x0, y0, x1, y1, r = map(int, (x0, y0, x1, y1, r))
        cv2.rectangle(m, (x0 + r, y0), (x1 - r, y1), 255, -1)
        cv2.rectangle(m, (x0, y0 + r), (x1, y1 - r), 255, -1)
        for cx, cy in ((x0 + r, y0 + r), (x1 - r, y0 + r), (x0 + r, y1 - r), (x1 - r, y1 - r)):
            cv2.circle(m, (cx, cy), r, 255, -1, cv2.LINE_AA)
        self._cover(m.astype(np.float32) / 255, color, 1.0)

    def text(self, xy, s, f, color, anchor="la", alpha=1.0):
        m = Image.new("L", (W, H))
        ImageDraw.Draw(m).text(xy, s, font=f, fill=255, anchor=anchor)
        self._cover(np.asarray(m, np.float32) / 255, color, alpha)

    def _cover(self, cov, color, alpha):
        cov = cov[..., None] * alpha
        col = np.array([*[c / 255 for c in color], 1.0], np.float32)
        self.a = self.a * (1 - cov) + col * cov

    def glow(self, sigma):
        g = Layer()
        g.a = cv2.GaussianBlur(self.a, (0, 0), sigma)
        return g


def over(base, layer, opacity=1.0):
    """base: float RGB 0..1; layer: Layer (premultiplied)."""
    if opacity <= 0:
        return base
    a = layer.a
    return base * (1 - a[..., 3:] * opacity) + a[..., :3] * opacity


def text_width(s, f):
    return f.getlength(s)


# ---- geometry -----------------------------------------------------------------------------
def deck_mm(name):
    a = math.radians(MIC_DEG[name])
    return np.array([RADIUS_MM * math.cos(a), RADIUS_MM * math.sin(a)])


def affine_deck_to_photo():
    src = np.float32([deck_mm(n) for n in ("A0", "A1", "A2")])
    dst = np.float32([MIC_PX[n] for n in ("A0", "A1", "A2")])
    return cv2.getAffineTransform(src, dst)


A_DP = affine_deck_to_photo()
SRC_MM = SRC_RANGE_MM * np.array([math.cos(math.radians(ANGLE)), math.sin(math.radians(ANGLE))])
DIST = {n: float(np.linalg.norm(SRC_MM - deck_mm(n))) for n in MIC_DEG}
# when the front reaches each mic on screen (model: the 223 deg source; the labels show the
# measured delays, which differ by under 0.02 ms)
T_HIT = {n: T_HIT1 + (DIST[n] - DIST["A1"]) / C_MM_PER_MS * SLOW_S_PER_MS for n in MIC_DEG}


def view_deck(t):
    """Photo-3 crop for time t: (x0, y0, scale) so that out = (photo - (x0, y0)) * scale.
    The crop fills the left PANEL_X px; it pushes in slowly around the deck."""
    k = ease((t - T_XFADE[0]) / (DUR - T_XFADE[0]))
    z = 1.0 + 0.04 * k
    w, h = (PHOTO_X[1] - PHOTO_X[0]) / z, 1500 / z
    cx0, cy0 = (PHOTO_X[0] + PHOTO_X[1]) / 2, 750
    cx, cy = cx0 + (930 - cx0) * k, cy0 + (720 - cy0) * k
    return cx - w / 2, cy - h / 2, PANEL_X / w


def view_jetson(t):
    z = 1.0 + 0.05 * ease(t / T_XFADE[1])
    cx, cy = 1000, 760
    w, h = 2000 / z, 1125 / z
    return cx - w / 2, cy - h / 2, W / w


def warp(img, v):
    x0, y0, s = v
    M = np.float32([[s, 0, -x0 * s], [0, s, -y0 * s]])
    return cv2.warpAffine(img, M, (W, H), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def to_out(p_photo, v):
    x0, y0, s = v
    p = np.asarray(p_photo, np.float64)
    return (p - [x0, y0]) * s


def deck_to_out(p_mm, v):
    p = np.asarray(p_mm, np.float64).reshape(-1, 2)
    ph = p @ A_DP[:, :2].T + A_DP[:, 2]
    return to_out(ph, v)


# ---- the recording for the card --------------------------------------------------------------
def load_waves():
    from scipy.signal import resample
    with wave.open(TAKE_WAV) as w:
        fs = w.getframerate()
        i = int(EVENT_T * fs)
        w.setpos(i - 4800)
        x = np.frombuffer(w.readframes(9600), "<i2").reshape(-1, 3).T.astype(np.float32)
    y = D.bandpass(x, fs, 500, 10000)
    on1 = 4800 + 27                     # first mic's onset (A1), samples into the block
    pre, post = 0.55e-3, 1.95e-3
    a, b = on1 - int(pre * fs), on1 + int(post * fs)
    seg = y[:, a:b]
    up = 8
    seg = resample(seg, seg.shape[1] * up, axis=1)
    seg /= np.abs(seg).max(axis=1, keepdims=True) + 1e-9
    t_ms = (np.arange(seg.shape[1]) / (fs * up) - pre) * 1000     # ms from mic 1's onset
    ch = {"A0": seg[0], "A1": seg[1], "A2": seg[2]}
    return t_ms, ch


T_MS, WAVES = load_waves()


# ---- scene ----------------------------------------------------------------------------------
def label_pill(L, anchor, text, color, side="right", alpha=1.0, sub=None):
    """A label next to a point: dark pill, coloured bar, white mono text."""
    x, y = anchor
    tw = text_width(text, F_LABEL)
    sw = text_width(sub, F_SMALL) if sub else 0
    w = max(tw, sw) + 44
    h = 46 if not sub else 78
    gap = 40
    if side == "right":
        x0 = x + gap
    elif side == "left":
        x0 = x - gap - w
    else:
        x0 = x - w / 2
    y0 = y - h / 2 if side in ("right", "left") else (y - gap - h if side == "above" else y + gap)
    bg = Layer()
    bg.rrect(x0, y0, x0 + w, y0 + h, 10, (14, 16, 20))
    L.append((bg, 0.86 * alpha))
    fg = Layer()
    fg.rrect(x0, y0, x0 + 6, y0 + h, 3, color)
    fg.text((x0 + 22, y0 + 23 if not sub else y0 + 24), text, F_LABEL, WHITE, anchor="lm")
    if sub:
        fg.text((x0 + 22, y0 + 56), sub, F_SMALL, (200, 200, 205), anchor="lm")
    if side in ("right", "left"):
        ex = x0 if side == "right" else x0 + w
        fg.line((x, y), (ex, y), (255, 255, 255), 2)
    elif side == "above":
        fg.line((x, y), (x, y0 + h), (255, 255, 255), 2)
    L.append((fg, alpha))


def caption_steps(L, t):
    steps = [(T_MICS, ["Three microphones,", "one clock"]),
             (T_WAVE0 + 0.4, ["Sound reaches each one", "at a different time"]),
             (T_ARROW, ["The time differences", "give the direction"])]
    x, y = PANEL_X + 56, 92
    for k, (ts, lines) in enumerate(steps):
        a = ramp(t, ts, ts + 0.5)
        if a <= 0:
            continue
        nxt = steps[k + 1][0] if k + 1 < len(steps) else 1e9
        active = t < nxt
        lay = Layer()
        yy = y + k * 126 + (1 - a) * 14
        lay.rrect(x, yy - 22, x + 44, yy + 22, 10, ORANGE if active else (54, 56, 62))
        lay.text((x + 22, yy + 1), str(k + 1), F_CAP_N, (14, 16, 20) if active else (210, 210, 215), anchor="mm")
        for j, line in enumerate(lines):
            lay.text((x + 66, yy + 1 + j * 42), line, F_CAP, WHITE, anchor="lm", alpha=1.0 if active else 0.5)
        L.append((lay, a))


def wave_card(L, t):
    a = ramp(t, T_CARD, T_CARD + 0.6)
    if a <= 0:
        return
    x0, y0, x1, y1 = PANEL_X + 40, 520, W - 40, 948
    y0 += (1 - a) * 30
    y1 += (1 - a) * 30
    bg = Layer()
    bg.rrect(x0, y0, x1, y1, 16, (24, 27, 33))
    L.append((bg, a))
    fg = Layer()
    fg.text((x0 + 26, y0 + 34), "RECORDED BY THE DECK", F_SMALL, (190, 192, 200), anchor="lm")
    fg.text((x0 + 26, y0 + 64), "one knock on the table · 48 kHz", F_SMALL, (120, 122, 130), anchor="lm")
    px0, px1 = x0 + 128, x1 - 28
    tmin, tmax = T_MS[0], T_MS[-1]
    xs = px0 + (T_MS - tmin) / (tmax - tmin) * (px1 - px0)
    # playhead: sound time (ms after mic 1's onset) for the screen time t
    play = (t - T_HIT1) / SLOW_S_PER_MS
    rows = {}
    for k, n in enumerate(ORDER):
        cy = y0 + 150 + k * 82
        rows[n] = cy
        fg.text((x0 + 26, cy), NAME[n], F_LABEL, COL[n], anchor="lm")
        fg.line((px0, cy), (px1, cy), (60, 62, 70), 1)
        m = T_MS <= play
        if m.sum() > 1:
            pts = np.stack([xs[m], cy - WAVES[n][m] * 30], 1)
            fg.poly(pts, COL[n], 2)
        d = DELAYS_MS[n]
        if play >= d:
            xm = px0 + (d - tmin) / (tmax - tmin) * (px1 - px0)
            fg.line((xm, cy - 36), (xm, cy + 36), WHITE, 2)
            fg.text((xm - 10, cy - 30), DELAY_TXT[n], F_SMALL, WHITE, anchor="rm")
    # time axis
    ya = y1 - 34
    fg.line((px0, ya), (px1, ya), (90, 92, 100), 1)
    for ms in (0.0, 1.0):
        xm = px0 + (ms - tmin) / (tmax - tmin) * (px1 - px0)
        fg.line((xm, ya - 5), (xm, ya + 5), (90, 92, 100), 1)
        fg.text((xm, ya + 18), f"{ms:g} ms", F_SMALL, (120, 122, 130), anchor="mm")
    if tmin <= play <= tmax:
        xp = px0 + (play - tmin) / (tmax - tmin) * (px1 - px0)
        fg.line((xp, y0 + 92), (xp, ya), (255, 255, 255), 1)
    L.append((fg, a))


def mics(L, t, v):
    for k, n in enumerate(ORDER):
        a = ramp(t, T_MICS + 0.18 * k, T_MICS + 0.18 * k + 0.45)
        if a <= 0:
            continue
        p = to_out(MIC_PX[n], v)
        hit = t >= T_HIT[n]
        ring = Layer()
        ring.circle(p, 30, COL[n] if hit else WHITE, 3)
        ring.circle(p, 7, COL[n] if hit else WHITE, -1)
        L.append((ring.glow(6), 0.6 * a if hit else 0.25 * a))
        L.append((ring, a))
        if hit:                                   # the moment the front arrives: a pulse
            k2 = (t - T_HIT[n]) / 0.7
            if k2 < 1:
                pl = Layer()
                pl.circle(p, 30 + 70 * ease(k2), COL[n], 4)
                L.append((pl, 1 - k2))
        side = {"A1": "above", "A0": "left", "A2": "right"}[n]
        sub = None
        if hit:
            sub = "first" if n == "A1" else DELAY_TXT[n]
        label_pill(L, p, NAME[n], COL[n], side=side, alpha=a, sub=sub)


def wavefront(L, t, v):
    if t < T_WAVE0 or t > T_WAVE_OUT[1]:
        return
    fade = ramp(t, T_WAVE0, T_WAVE0 + 0.5) * (1 - ramp(t, *T_WAVE_OUT))
    r_front = DIST["A1"] + (t - T_HIT1) / SLOW_S_PER_MS * C_MM_PER_MS
    phi = np.linspace(0, 2 * np.pi, 2881)
    centre = deck_to_out([0, 0], v)[0]
    lay = Layer()
    for j in range(6):                            # the front and the ringing behind it
        r = r_front - j * 34
        if r <= 0:
            continue
        pts = deck_to_out(SRC_MM + r * np.stack([np.cos(phi), np.sin(phi)], 1), v)
        sub = Layer()
        sub.poly(pts, WHITE, 4 if j == 0 else 2)
        L_alpha = 1.0 if j == 0 else 0.55 * (1 - j / 6)
        lay.a = lay.a * (1 - sub.a[..., 3:] * L_alpha) + sub.a * L_alpha
    # keep it to the deck: fade with distance from the deck's centre
    yy, xx = np.mgrid[0:H, 0:W]
    d = np.hypot(xx - centre[0], yy - centre[1])
    mask = np.clip(1 - (d - 470) / 380, 0, 1).astype(np.float32)
    mask[:, PANEL_X - 40:] = 0
    mask = mask[..., None]
    lay.a *= mask
    L.append((lay.glow(7), 0.7 * fade))
    L.append((lay, 0.9 * fade))


def arrow(L, t, v):
    a = ramp(t, T_ARROW, T_ARROW + 0.7)
    if a <= 0:
        return
    c = deck_to_out([0, 0], v)[0]
    u = SRC_MM / np.linalg.norm(SRC_MM)
    tip_mm = u * ARROW_MM * a
    tip = deck_to_out(tip_mm, v)[0]
    lay = Layer()
    lay.line(c, tip, ORANGE, 7)
    dvec = (tip - c) / (np.linalg.norm(tip - c) + 1e-9)
    nvec = np.array([-dvec[1], dvec[0]])
    head = [tip + dvec * 26, tip - dvec * 10 + nvec * 20, tip - dvec * 10 - nvec * 20]
    cv2.fillPoly(lay.a, [np.round(np.array(head) * 16).astype(np.int32)], (*[x / 255 for x in ORANGE], 1.0),
                 cv2.LINE_AA, 4)
    lay.circle(c, 9, ORANGE, -1)
    L.append((lay.glow(10), 0.7 * a))
    L.append((lay, a))
    la = ramp(t, T_ARROW + 0.5, T_ARROW + 1.0)
    if la > 0:
        mid = deck_to_out(u * ARROW_MM * 0.55, v)[0]
        label_pill(L, mid, "THE KNOCK CAME FROM HERE", ORANGE, side="right", alpha=la,
                   sub=f"direction {ANGLE:.0f}° (deck's own estimate)")


def footnote(L, t):
    a = ramp(t, T_CARD, T_CARD + 0.6)
    if a <= 0:
        return
    lay = Layer()
    lay.text((PANEL_X + 56, H - 82), "Real recording from the deck (take 3).", F_NOTE, (170, 172, 180), anchor="lm")
    lay.text((PANEL_X + 56, H - 52), f"The wave is drawn {SLOW:,}× slower than sound.", F_NOTE,
             (170, 172, 180), anchor="lm")
    L.append((lay, a))


def panel(L, t):
    a = ramp(t, *T_XFADE)
    if a <= 0:
        return
    lay = Layer()
    m = np.zeros((H, W), np.float32)
    m[:, PANEL_X:] = 1
    edge = 60                                      # soft edge into the photo
    m[:, PANEL_X - edge:PANEL_X] = np.linspace(0, 1, edge)[None, :] ** 1.5
    lay._cover(m, PANEL_BG, 1.0)
    L.append((lay, a))


def jetson_layer(L, t, v):
    a = ramp(t, 0.4, 1.0) * (1 - ramp(t, *T_XFADE))
    if a <= 0:
        return
    p = to_out((815, 470), v)                      # the fan
    dot = Layer()
    dot.circle(p, 9, ORANGE, -1)
    dot.circle(p, 22, ORANGE, 3)
    L.append((dot, a))
    label_pill(L, p, "NVIDIA JETSON ORIN NANO", ORANGE, side="right", alpha=a,
               sub="runs all of the software, offline")


def frame(t, imgs):
    deck, jet = imgs
    if t < T_XFADE[1]:
        vj = view_jetson(t)
        bj = warp(jet, vj).astype(np.float32) / 255
    vd = view_deck(t)
    bd = warp(deck, vd).astype(np.float32) / 255
    # dim the photo once the graphic starts, so the overlay reads
    dim = 1 - 0.38 * ramp(t, T_XFADE[0], T_MICS + 0.5)
    bd = bd * dim
    edge = 60                                      # the panel, with a soft edge into the photo
    m = np.zeros(W, np.float32)
    m[PANEL_X:] = 1
    m[PANEL_X - edge:PANEL_X] = np.linspace(0, 1, edge) ** 1.5
    bd = bd * (1 - m[None, :, None]) + np.array(PANEL_BG, np.float32) / 255 * m[None, :, None]
    x = ramp(t, *T_XFADE)
    if t < T_XFADE[1]:
        bj = bj * (1 - 0.25 * ramp(t, 0.4, 1.0))
        base = bj * (1 - x) + bd * x
    else:
        base = bd
    L = []
    if t < T_XFADE[1]:
        jetson_layer(L, t, view_jetson(t))
    if t >= T_XFADE[0]:
        wavefront(L, t, vd)
        arrow(L, t, vd)
        mics(L, t, vd)
        wave_card(L, t)
        caption_steps(L, t)
        footnote(L, t)
    for lay, op in L:
        base = over(base, lay, op)
    return (np.clip(base, 0, 1) * 255).astype(np.uint8)


def load():
    deck = cv2.imread(DECK)[..., ::-1]
    jet = cv2.imread(JETSON)[..., ::-1]
    return deck, jet


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--still", nargs=2, metavar=("T", "PNG"))
    ap.add_argument("--vo", action="store_true", help="also mux Hannes' line from out/v1_original.mp4")
    ap.add_argument("--out", default=os.path.join(OUT, "tdoa_graphic.mp4"))
    a = ap.parse_args()
    imgs = load()
    if a.still:
        img = frame(float(a.still[0]), imgs)
        cv2.imwrite(a.still[1], img[..., ::-1])
        return
    os.makedirs(OUT, exist_ok=True)
    n = int(round(DUR * FPS))
    p = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
                          "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-crf", "15",
                          "-preset", "slow", "-pix_fmt", "yuv420p", "-movflags", "+faststart", a.out],
                         stdin=subprocess.PIPE)
    for i in range(n):
        p.stdin.write(frame(i / FPS, imgs).tobytes())
        if i % 60 == 0:
            print(f"{i}/{n}", flush=True)
    p.stdin.close()
    p.wait()
    print(a.out)
    if a.vo:
        src = os.path.join(OUT, "v1_original.mp4")
        vo = os.path.splitext(a.out)[0] + "_vo.mp4"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", a.out, "-ss", "60.50", "-t", f"{DUR}",
                        "-i", src, "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                        "-af", f"afade=t=in:d=0.05,afade=t=out:st={DUR - 0.8}:d=0.8", "-shortest", vo],
                       check=True)
        print(vo)


if __name__ == "__main__":
    main()
