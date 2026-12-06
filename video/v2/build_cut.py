#!/usr/bin/env python3
"""The new cut of the 2-minute video: the hook from the current cut, then the technical part
with Hannes' explanation from the whiteboard take as voice-over (the whiteboard picture is gone).

    python video/v2/build_cut.py --scene hardware     render one scene to out/scene_<name>.mp4
    python video/v2/build_cut.py --scenes             render all scenes that need rendering
    python video/v2/build_cut.py --assemble           out/kit2026_v2.mp4 (picture + sound)
    python video/v2/build_cut.py --still hardware 6   one frame of a scene (layout check)

Sources (video/v2/src/, not in git): kit2026_video.mp4 (the current cut, "V") and
heatmaps.mp4 (the team's heatmap screen recording); recordings/takes/take9 (raw camera and
mics of the hook's take); out/tdoa_graphic.mp4 (tdoa_graphic.py); assets/photo_*.jpg.

Sound: only Hannes. The hook keeps the current cut's sound up to V 39.0, where the old cut
broke off his sentence ("...otherwise we might be"); take 9's own mic (A0, the mic the page
recording used) finishes it ("...we might have some problems with our funding"). The rest is
his whiteboard explanation from V in continuous stretches, a 1 s pause, and "Cookie, meeting end"
over the transcript card, where the video ends. No clip brings its own sound.
"""
import argparse
import json
import math
import os
import subprocess
import sys
import wave

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import tdoa_graphic as G  # noqa: E402  (drawing helpers, fonts, colours)
from tdoa_graphic import Layer, label_pill, ramp, ease, over, warp, W, H, FPS, ORANGE, WHITE  # noqa: E402

SRC = os.path.join(HERE, "src")
OUT = os.path.join(HERE, "out")
ASSETS = os.path.join(HERE, "assets")
V_FILE = os.path.join(SRC, "kit2026_video.mp4")
HEAT_FILE = os.path.join(SRC, "heatmaps.mp4")
TALK_FILE = os.path.join(SRC, "talking.mp4")    # the team's second heatmap recording (WhatsApp video)
TAKE9 = os.path.join(ROOT, "recordings", "takes", "take9")
AR = 48000

# ---- the hook's sentence -----------------------------------------------------------------
V_HOOK_END = 39.0                 # the old cut left take 9 here (picture and sound)
T9_OFF = 190.9646                 # take-9 audio time = V time + this, for V 31.0 .. 39.0 (measured)
T9_END = 232.95                   # "...problems with our funding" ends (take-9 audio time)
PUNCH_TAIL = 0.4
TAIL_BOOST_DB = 2.5               # take 9's raw mic came out ~3.5 dB under the old cut's sound there

# ---- voice-over stretches from V (word times measured on V) ---------------------------------
VO_TECH = (50.40, 84.80)          # "First we start with the hardware ... match our face to the person"
VO_END = (104.80, 121.03)         # "normally, if you want a directional microphone ... it doesn't need anything else"
PAUSE = 1.0                       # silence after that sentence
CMD = (123.33, 124.32)            # "Cookie, meeting end"
CMD_LEAD = 0.15                   # the card is there just before he says it
CARD_HOLD = 2.0                   # the card after the command, then the video ends
V_CARD = 128.10                   # "Transcript ready" card in V (picture only)

# heatmap clips
CLAP = (15.00, 18.71)             # heatmaps.mp4: the tall guy in black claps; heat on him (it lags after 18.7)
TALK = (28.00, 36.00)             # talking.mp4: Tom and Tim talking; the heat follows whoever speaks

XF = 0.3                          # crossfade between scenes, s
F_SUB = G.font(28, "Regular")


def timeline():
    """Scenes in order: (name, start, duration). Times follow the voice-over."""
    t = 0.0
    sc = []

    def add(name, dur):
        nonlocal t
        sc.append((name, t, dur))
        t += dur

    add("hook", V_HOOK_END)
    add("punch", (T9_END - (V_HOOK_END + T9_OFF)) + PUNCH_TAIL)
    lead = 0.35
    vo_tech_start = t + lead
    add("hardware", lead + (60.50 - VO_TECH[0]))          # until "And the Jetson ..."
    add("tdoa", 73.45 - 60.50)                             # the graphic, until "And that's also ..."
    add("heat", (CLAP[1] - CLAP[0]) + (TALK[1] - TALK[0]))   # covers "...match our face to the person"
    assert sc[-1][2] >= VO_TECH[1] - 73.45, "the heatmap clips must cover the voice-over"
    lead2 = 0.45
    vo_end_start = t + lead2
    add("mics", lead2 + (114.14 - VO_END[0]))
    add("offline", (VO_END[1] - 114.14) + PAUSE)
    cmd_start = t + CMD_LEAD
    add("card", CMD_LEAD + (CMD[1] - CMD[0]) + CARD_HOLD)
    return sc, vo_tech_start, vo_end_start, cmd_start, t


# ---- small helpers ----------------------------------------------------------------------------
class Reader:
    """Sequential frame reader with a time map; keeps the last frame for times past the end."""

    def __init__(self, path, t0):
        self.cap = cv2.VideoCapture(path)
        self.fps = self.cap.get(cv2.CAP_PROP_FPS) or 30
        self.cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, t0) * 1000)
        self.pos = max(0.0, t0)
        self.frame = None
        self._read()

    def _read(self):
        ok, f = self.cap.read()
        if ok:
            self.frame = f[..., ::-1]
            self.pos += 1.0 / self.fps
        return ok

    def at(self, t):
        while self.pos <= t + 1e-6:
            if not self._read():
                break
        return self.frame


def fit_16x9(img, cx=0.5, cy=0.5, zoom=1.0):
    """Crop an image to 16:9 around (cx, cy) (fractions) with a zoom, resized to W x H."""
    h, w = img.shape[:2]
    cw = w / zoom
    ch = cw * 9 / 16
    if ch > h / zoom:
        ch = h / zoom
        cw = ch * 16 / 9
    x0 = min(max(cx * w - cw / 2, 0), w - cw)
    y0 = min(max(cy * h - ch / 2, 0), h - ch)
    s = W / cw
    return warp(img, (x0, y0, s))


def to_f(img):
    return img.astype(np.float32) / 255


def to_u8(img):
    return (np.clip(img, 0, 1) * 255).astype(np.uint8)


def compose(base, L):
    for lay, op in L:
        base = over(base, lay, op)
    return base


def text_block(L, x, y, lines, f, color=WHITE, alpha=1.0, lh=None):
    lay = Layer()
    lh = lh or int(f.size * 1.25)
    for k, s in enumerate(lines):
        lay.text((x, y + k * lh), s, f, color, anchor="ls")
    L.append((lay, alpha))


def ring(L, p, color, alpha, r=30):
    lay = Layer()
    lay.circle(p, r, color, 3)
    lay.circle(p, 7, color, -1)
    L.append((lay.glow(6), 0.5 * alpha))
    L.append((lay, alpha))


# ---- scenes -------------------------------------------------------------------------------------
class Hook:
    """The current cut V 0 .. 39.0, untouched."""
    def __init__(self):
        self.r = Reader(V_FILE, 0.0)

    def frame(self, t):
        return self.r.at(t)


class Punch:
    """Take 9's raw camera, punched in on Hannes, while he finishes the sentence."""
    def __init__(self):
        info = json.load(open(os.path.join(TAKE9, "info.json")))
        self.voff = info["video_t0"] - info["audio_t0"]       # audio time = video time + voff
        self.a0 = V_HOOK_END + T9_OFF                          # take-9 audio time at t = 0
        self.r = Reader(os.path.join(TAKE9, "camera.mp4"), self.a0 - self.voff)

    def frame(self, t):
        img = self.r.at(self.a0 - self.voff + t)
        return fit_16x9(img, cx=0.50, cy=0.50, zoom=1.55)     # held still: no zoom here


class Hardware:
    """photo_1 with labels as Hannes names the parts (VO V 50.40 at t = 0.35)."""
    MICS = [(720, 244), (1756, 524), (244, 856)]
    CAM, FEATHER, PI, SERVO = (948, 524), (690, 598), (1112, 468), (1010, 905)

    def __init__(self):
        self.img = cv2.imread(os.path.join(ASSETS, "photo_1.jpg"))[..., ::-1]
        self.lead = 0.35

    def view(self, t):
        k = ease((t - XF) / 10.7)                      # the push starts once the photo is fully in
        z = 1.0 + 0.05 * k
        w, h = 2000 / z, 1125 / z
        cx, cy = 1000 + (980 - 1000) * k, 712 + (650 - 712) * k
        return cx - w / 2, cy - h / 2, W / w

    def frame(self, t):
        v = self.view(t)
        base = to_f(warp(self.img, v)) * (1 - 0.32 * ramp(t, 1.5, 2.8))
        P = lambda p: G.to_out(p, v)
        vt = t - self.lead + VO_TECH[0]                        # V time of the voice-over
        L = []
        # "like with the three microphones" (V 52.58)
        for k, m in enumerate(self.MICS):
            a = ramp(vt, 52.9 + 0.15 * k, 53.3 + 0.15 * k)
            if a > 0:
                ring(L, P(m), ORANGE, a)
        a = ramp(vt, 53.2, 53.6)
        if a > 0:
            label_pill(L, P(self.MICS[0]), "3 × MEMS MICROPHONE", ORANGE, side="right", alpha=a,
                       sub="on a 15 cm circle")
        # "circle the camera in the middle" (V 55.58)
        a = ramp(vt, 55.5, 55.9)
        if a > 0:
            ring(L, P(self.CAM), WHITE, a, r=22)
            label_pill(L, P(self.CAM), "CAMERA", WHITE, side="above", alpha=a, sub="IMX219, 120°")
        # "feeding the data into the Pi" (V ~56.5 .. 58)
        a = ramp(vt, 56.6, 57.0)
        if a > 0:
            ring(L, P(self.FEATHER), (255, 216, 77), a, r=22)
            label_pill(L, P(self.FEATHER), "FEATHER RP2350", (255, 216, 77), side="left", alpha=a,
                       sub="records all 3 mics on one clock")
        a = ramp(vt, 57.4, 57.8)
        if a > 0:
            ring(L, P(self.PI), (120, 230, 120), a, r=22)
            label_pill(L, P(self.PI), "RASPBERRY PI 4", (120, 230, 120), side="right", alpha=a,
                       sub="sends it on to the Jetson")
        a = ramp(vt, 58.4, 58.8)
        if a > 0:
            ring(L, P(self.SERVO), (255, 79, 163), a, r=22)
            label_pill(L, P(self.SERVO), "SERVO STS3215", (255, 79, 163), side="right", alpha=a,
                       sub="turns the deck to the speaker")
        return to_u8(compose(base, L))


class Tdoa:
    def __init__(self):
        self.r = Reader(os.path.join(OUT, "tdoa_graphic.mp4"), 0.0)

    def frame(self, t):
        return self.r.at(t)


class Heat:
    """The team's live heatmap recording (no sound): the clap, then two people talking."""
    PANEL_X = 1424                 # 1231 x 934 (after the edge crop) at full height
    PANEL_BG = (13, 15, 19)

    def __init__(self):
        self.r1 = Reader(HEAT_FILE, CLAP[0])
        self.r2 = None
        self.d1 = CLAP[1] - CLAP[0]

    def frame(self, t):
        if t < self.d1:
            img = self.r1.at(CLAP[0] + t)
            clip, tc = 1, t
        else:
            if self.r2 is None:
                self.r2 = Reader(TALK_FILE, TALK[0])
            img = self.r2.at(TALK[0] + (t - self.d1))
            clip, tc = 2, t - self.d1
        base = np.zeros((H, W, 3), np.float32)
        base[:] = np.array(self.PANEL_BG, np.float32) / 255
        h0, w0 = img.shape[:2]
        if clip == 1:
            img = img[:, :int(w0 * 0.985)]             # this recording has a dark strip on its right edge
            w0 = img.shape[1]
        want = int(round(h0 * self.PANEL_X / H))       # full height, cropped to the picture's width
        x0 = max(0, (w0 - want) // 2)
        img = img[:, x0:x0 + want]
        v = cv2.resize(img, (self.PANEL_X, H), interpolation=cv2.INTER_CUBIC)
        base[:, :self.PANEL_X] = to_f(v)
        L = []
        x = self.PANEL_X + 48
        hd = Layer()
        hd.text((x, 92), "LIVE ON THE DECK", G.F_SMALL, (170, 172, 180), anchor="lm")
        hd.text((x, 140), "Sound heatmap", G.F_CAP, WHITE, anchor="lm")
        hd.text((x, 184), "over the camera picture", G.F_CAP, WHITE, anchor="lm")
        L.append((hd, 1.0))
        if clip == 1:
            lines, sub = ["A clap"], ["The heat lands", "on the person", "who clapped."]
        else:
            lines, sub = ["Two people talking"], ["The heat moves to", "whoever is speaking."]
        a = ramp(tc, 0.15, 0.6)
        cap = Layer()
        cap.rrect(x, 300, x + 44, 344, 10, ORANGE)
        cap.text((x + 22, 323), "1" if clip == 1 else "2", G.F_CAP_N, (14, 16, 20), anchor="mm")
        cap.text((x + 64, 323), lines[0], G.F_CAP, WHITE, anchor="lm")
        for k, s in enumerate(sub):
            cap.text((x + 64, 382 + k * 40), s, F_SUB, (205, 207, 214), anchor="lm")
        L.append((cap, a))
        nt = Layer()
        nt.text((x, H - 82), "Screen recording of the", G.F_NOTE, (150, 152, 160), anchor="lm")
        nt.text((x, H - 52), "deck's own camera page.", G.F_NOTE, (150, 152, 160), anchor="lm")
        L.append((nt, 1.0))
        return to_u8(compose(base, L))


class Mics:
    """Close on one mic board: 80 € directional mic vs three cheap MEMS mics."""
    MIC = (244, 856)

    def __init__(self):
        self.img = cv2.imread(os.path.join(ASSETS, "photo_1.jpg"))[..., ::-1]
        self.lead = 0.45

    def view(self, t):
        k = ease(t / 10.0)
        z = 1.25 + 1.25 * k
        w, h = 2000 / z, 1125 / z
        cx, cy = 760 + (560 - 760) * k, 760 + (830 - 760) * k
        return cx - w / 2, cy - h / 2, W / w

    def frame(self, t):
        v = self.view(t)
        base = to_f(warp(self.img, v)) * 0.8
        # dark gradient on the right for the text
        g = np.clip((np.arange(W) - 1000) / 500, 0, 1).astype(np.float32)[None, :, None] * 0.78
        base = base * (1 - g) + np.array([13, 15, 19], np.float32) / 255 * g
        vt = t - self.lead + VO_END[0]
        L = []
        x = 1240
        a = ramp(vt, 105.6, 106.1)                      # "...a directional microphone"
        if a > 0:
            lay = Layer()
            lay.text((x, 300), "A directional microphone", G.font(34, "Semibold"), (205, 207, 214), anchor="lm")
            lay.text((x, 372), "80 € and up", G.font(64, "Bold"), WHITE, anchor="lm")
            L.append((lay, a * (1 - 0.5 * ramp(vt, 111.3, 111.8))))
        a = ramp(vt, 111.5, 112.0)                      # "...three really cheap microphones"
        if a > 0:
            lay = Layer()
            lay.text((x, 520), "Ours: 3 MEMS microphones", G.font(34, "Semibold"), ORANGE, anchor="lm")
            lay.text((x, 592), "2–3 € each", G.font(64, "Bold"), WHITE, anchor="lm")
            L.append((lay, a))
            p = G.to_out(self.MIC, v)
            ring(L, p, ORANGE, a, r=44)
            label_pill(L, p, "DFRobot SEN0487", ORANGE, side="above", alpha=a)
        return to_u8(compose(base, L))


class Offline:
    """Where everything runs: a small diagram of the real chain, no cloud."""
    BOXES = [("3 MICS", "+ Feather RP2350"), ("RASPBERRY PI", "on the deck"),
             ("JETSON ORIN NANO", "direction · Whisper · YOLO"), ("TRANSCRIPT", "+ speech bubbles")]

    def __init__(self):
        img = cv2.imread(os.path.join(ASSETS, "photo_6.jpg"))[..., ::-1]
        self.bg = cv2.GaussianBlur(to_f(fit_16x9(img, 0.5, 0.45, 1.0)), (0, 0), 18) * 0.28

    def frame(self, t):
        base = self.bg.copy()
        vt = t + 114.14                                   # V time of the voice-over
        L = []
        hd = Layer()
        a0 = ramp(vt, 114.3, 114.8)
        hd.text((W / 2, 200), "Everything runs on the table", G.font(54, "Bold"), WHITE, anchor="mm")
        L.append((hd, a0))
        bw, bh, gap = 390, 150, 50
        x0 = (W - (4 * bw + 3 * gap)) / 2
        y0 = 420
        for k, (title, sub) in enumerate(self.BOXES):
            a = ramp(vt, 114.6 + 0.35 * k, 115.0 + 0.35 * k)
            if a <= 0:
                continue
            x = x0 + k * (bw + gap)
            hi = k == 2
            bg = Layer()
            bg.rrect(x, y0, x + bw, y0 + bh, 16, (30, 22, 14) if hi else (24, 27, 33))
            L.append((bg, 0.95 * a))
            fg = Layer()
            fg.rrect(x, y0, x + 6, y0 + bh, 3, ORANGE if hi else (120, 122, 130))
            fg.text((x + bw / 2, y0 + 58), title, G.F_LABEL, WHITE, anchor="mm")
            fg.text((x + bw / 2, y0 + 100), sub, G.F_SMALL, (200, 200, 205), anchor="mm")
            if k > 0:
                ax = x - gap + 10
                fg.line((ax, y0 + bh / 2), (x - 14, y0 + bh / 2), (200, 200, 205), 3)
                pts = np.array([[x - 6, y0 + bh / 2], [x - 20, y0 + bh / 2 - 9], [x - 20, y0 + bh / 2 + 9]])
                cv2.fillPoly(fg.a, [np.round(pts * 16).astype(np.int32)], (200 / 255, 200 / 255, 205 / 255, 1.0),
                             cv2.LINE_AA, 4)
            L.append((fg, a))
        # the frame around it all: the room
        a = ramp(vt, 116.0, 116.5)
        if a > 0:
            fr = Layer()
            fx0, fy0, fx1, fy1 = x0 - 40, y0 - 70, x0 + 4 * bw + 3 * gap + 40, y0 + bh + 60
            for (p0, p1) in [((fx0, fy0), (fx1, fy0)), ((fx1, fy0), (fx1, fy1)), ((fx1, fy1), (fx0, fy1)),
                             ((fx0, fy1), (fx0, fy0))]:
                n = int(math.hypot(p1[0] - p0[0], p1[1] - p0[1]) // 24)
                for i in range(n):
                    if i % 2 == 0:
                        q0 = np.array(p0) + (np.array(p1) - p0) * i / n
                        q1 = np.array(p0) + (np.array(p1) - p0) * (i + 1) / n
                        fr.line(q0, q1, ORANGE, 2)
            fr.text((fx0 + 20, fy0 - 24), "ON THE DECK AND IN THE ROOM · LOCAL ONLY", G.F_SMALL, ORANGE, anchor="lm")
            L.append((fr, a))
        # "It doesn't need the internet" (V 118.5): a crossed-out cloud
        a = ramp(vt, 118.6, 119.1)
        if a > 0:
            cl = Layer()
            cx, cy = W / 2, 860
            for (dx, dy, r) in [(-46, 10, 34), (0, -12, 46), (48, 8, 36), (-20, 22, 30), (24, 24, 30)]:
                cl.circle((cx + dx, cy + dy), r, (200, 200, 205), 3)
            mask = Layer()
            for (dx, dy, r) in [(-46, 10, 31), (0, -12, 43), (48, 8, 33), (-20, 22, 27), (24, 24, 27)]:
                mask.circle((cx + dx, cy + dy), r, (0, 0, 0), -1)
            cl.a = cl.a * (1 - mask.a[..., 3:])
            cl.line((cx - 90, cy + 70), (cx + 90, cy - 70), ORANGE, 6)
            L.append((cl, a))
            tx = Layer()
            tx.text((cx + 140, cy), "no internet · no cloud", G.font(36, "Semibold"), WHITE, anchor="lm")
            L.append((tx, a))
        return to_u8(compose(base, L))


class Card:
    """The old cut's "Transcript ready" card while he says "Cookie, meeting end", then the end."""
    def __init__(self):
        self.r = Reader(V_FILE, V_CARD)
        self.d = CMD_LEAD + (CMD[1] - CMD[0]) + CARD_HOLD

    def frame(self, t):
        img = to_f(self.r.at(V_CARD + t))
        return to_u8(img * (1 - ramp(t, self.d - 0.6, self.d)))


SCENES = {"hook": Hook, "punch": Punch, "hardware": Hardware, "tdoa": Tdoa, "heat": Heat,
          "mics": Mics, "offline": Offline, "card": Card}
RENDERED = ["hardware", "heat", "mics", "offline", "punch"]     # slow ones go to out/scene_*.mp4 first


def render_scene(name, dur):
    sc = SCENES[name]()
    path = os.path.join(OUT, f"scene_{name}.mp4")
    n = int(math.ceil((dur + XF) * FPS))
    p = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
                          "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-crf", "15",
                          "-preset", "medium", "-pix_fmt", "yuv420p", path], stdin=subprocess.PIPE)
    for i in range(n):
        p.stdin.write(np.ascontiguousarray(sc.frame(i / FPS)).tobytes())
    p.stdin.close()
    p.wait()
    print(path, flush=True)


class FromFile:
    def __init__(self, name):
        self.r = Reader(os.path.join(OUT, f"scene_{name}.mp4"), 0.0)

    def frame(self, t):
        return self.r.at(t)


# ---- sound --------------------------------------------------------------------------------------
def load_audio(path, t0=None, t1=None):
    cmd = ["ffmpeg", "-loglevel", "error"]
    if t0 is not None:
        cmd += ["-ss", f"{t0}"]
    cmd += ["-i", path]
    if t1 is not None:
        cmd += ["-t", f"{t1 - t0}"]
    cmd += ["-ac", "1", "-ar", str(AR), "-f", "f32le", "-"]
    return np.frombuffer(subprocess.run(cmd, capture_output=True, check=True).stdout, np.float32).copy()


def take9_a0(t0, t1):
    from scipy.signal import butter, sosfilt
    with wave.open(os.path.join(TAKE9, "deck_3ch.wav")) as w:
        fs = w.getframerate()
        pad = int(0.5 * fs)
        w.setpos(int(t0 * fs) - pad)
        x = np.frombuffer(w.readframes(int((t1 - t0) * fs) + pad), "<i2").reshape(-1, 3)[:, 0].astype(np.float32)
    x -= x.mean()
    x = sosfilt(butter(2, 80, btype="high", fs=fs, output="sos"), x)[pad:]
    return x


def fade(x, a_in, a_out):
    n_in, n_out = int(a_in * AR), int(a_out * AR)
    if n_in:
        x[:n_in] *= np.linspace(0, 1, n_in)
    if n_out:
        x[-n_out:] *= np.linspace(1, 0, n_out)
    return x


def build_audio(total, vo_tech_start, vo_end_start, cmd_start):
    from scipy.signal import butter, sosfilt
    out = np.zeros(int((total + 0.5) * AR), np.float32)

    def put(x, at):
        i = int(round(at * AR))
        out[i:i + len(x)] += x[:len(out) - i]

    v_hook = load_audio(V_FILE, 0.0, V_HOOK_END)
    put(fade(v_hook, 0.0, 0.012), 0.0)
    # take 9 finishes the sentence: match the current cut's polarity and level (measured on
    # V 31.5 .. 38.5, where V is take 9's A0)
    bp = butter(4, [200, 4000], btype="band", fs=AR, output="sos")
    ref_v = sosfilt(bp, load_audio(V_FILE, 31.5, 38.5))
    ref_9 = sosfilt(bp, take9_a0(31.5 + T9_OFF, 38.5 + T9_OFF))
    m = min(len(ref_v), len(ref_9))
    sign = np.sign(np.dot(ref_v[:m], ref_9[:m])) or 1.0
    gain = sign * np.std(ref_v[:m]) / np.std(ref_9[:m])
    tail = take9_a0(V_HOOK_END + T9_OFF, T9_END) * gain * 10 ** (TAIL_BOOST_DB / 20)
    put(fade(tail, 0.012, 0.06), V_HOOK_END)
    put(fade(load_audio(V_FILE, *VO_TECH), 0.04, 0.08), vo_tech_start)
    put(fade(load_audio(V_FILE, *VO_END), 0.04, 0.05), vo_end_start)
    put(fade(load_audio(V_FILE, *CMD), 0.02, 0.05), cmd_start)
    peak = np.abs(out).max()
    out *= 0.89 / peak                                   # -1 dBFS
    print(f"sound: take-9 gain {gain:+.3e} (+{TAIL_BOOST_DB} dB), peak normalised from {peak:.3f}")
    path = os.path.join(OUT, "kit2026_v2_audio.wav")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(AR)
        w.writeframes((out * 32767).astype("<i2").tobytes())
    return path


# ---- assembly -----------------------------------------------------------------------------------
def assemble():
    sc, vo_tech_start, vo_end_start, cmd_start, total = timeline()
    for name, start, dur in sc:
        print(f"{start:7.2f} {start + dur:7.2f}  {name}")
    print(f"total {total:.2f} s")
    scenes = [(n, s, d, FromFile(n) if n in RENDERED else SCENES[n]()) for n, s, d in sc]
    silent = os.path.join(OUT, "kit2026_v2_picture.mp4")
    p = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
                          "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-crf", "17",
                          "-preset", "medium", "-pix_fmt", "yuv420p", silent], stdin=subprocess.PIPE)
    hard = {("hook", "punch")}                         # a punch-in is a straight cut
    n = int(round(total * FPS))
    for i in range(n):
        t = i / FPS
        k = max(j for j, (_, s, _, _) in enumerate(scenes) if s <= t + 1e-9)
        name, s, d, obj = scenes[k]
        img = obj.frame(t - s)
        # crossfade into the next scene over the last XF/2 .. first XF/2 around the boundary
        if k + 1 < len(scenes) and (name, scenes[k + 1][0]) not in hard and t > s + d - XF / 2:
            nn, ns, nd, nobj = scenes[k + 1]
            x = ease((t - (s + d - XF / 2)) / XF)
            img = to_u8(to_f(img) * (1 - x) + to_f(nobj.frame(0.0)) * x)
        if k > 0 and (scenes[k - 1][0], name) not in hard and t < s + XF / 2:
            pn, ps, pd, pobj = scenes[k - 1]
            x = ease((t - (s - XF / 2)) / XF)
            img = to_u8(to_f(pobj.frame(pd)) * (1 - x) + to_f(img) * x)
        p.stdin.write(np.ascontiguousarray(img).tobytes())
    p.stdin.close()
    p.wait()
    audio = build_audio(total, vo_tech_start, vo_end_start, cmd_start)
    final = os.path.join(OUT, "kit2026_v2.mp4")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", silent, "-i", audio, "-map", "0:v", "-map", "1:a",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ac", "2", "-shortest",
                    "-movflags", "+faststart", final], check=True)
    print(final)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--scene")
    ap.add_argument("--scenes", action="store_true")
    ap.add_argument("--assemble", action="store_true")
    ap.add_argument("--still", nargs=3, metavar=("SCENE", "T", "PNG"))
    ap.add_argument("--timeline", action="store_true")
    a = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    sc = {n: d for n, s, d in timeline()[0]}
    if a.timeline:
        for n, s, d in timeline()[0]:
            print(f"{s:7.2f} {s + d:7.2f}  {n}")
    if a.still:
        name, t, png = a.still
        obj = SCENES[name]()
        img = None
        for i in range(int(float(t) * FPS) + 1 if name in ("hook", "punch", "tdoa", "heat", "card") else 1):
            img = obj.frame(i / FPS if name in ("hook", "punch", "tdoa", "heat", "card") else float(t))
        cv2.imwrite(png, img[..., ::-1])
    if a.scene:
        render_scene(a.scene, sc[a.scene])
    if a.scenes:
        for n in RENDERED:
            render_scene(n, sc[n])
    if a.assemble:
        assemble()


if __name__ == "__main__":
    main()
