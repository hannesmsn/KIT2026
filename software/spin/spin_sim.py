#!/usr/bin/env python3
"""Simulated spinning deck, for spin_panorama.py --sim (live, in the browser) and --selftest.

Two things turn with a simulated servo here:
  - World / SimCamera: a made-up room, drawn as a 360 deg picture, and the deck camera
    filming it. Every pixel's ray comes from the same lens model the panorama and the
    sound overlay use (software/comms/jetson/sound_overlay.py: CameraModel), so a panorama
    that comes out straight shows the timing and the geometry fit together.
  - SpinAudio: the three deck mics hearing sources that stay put in the room while the
    deck turns. Per sample, each mic's distance to each source at the deck's angle then
    (near field, fractional delay), the ADC's channel offsets as on the real Feather,
    servo noise that reaches all three mics at once (it sits on the axis) and mic noise.
    The source signals are tools/sim_room.py's (speech-like, babble, music, clicks), plus
    a 3 kHz tone in bursts: well above the array's ~660 Hz aliasing limit, so a still
    deck sees ghost directions; spinning is what tells them apart.

Bearings in this file are "beta": degrees clockwise from the direction the camera looked
when the deck started (the panorama's x axis), unless named otherwise. Room bearings
counterclockwise from the deck's +x axis at the start ("phi", as everywhere in this repo)
are phi = 270 - beta.

Free field only: no walls. Treat results as a check of the mechanics, not of the accuracy
the deck reaches in a real room (tools/sim_room.py and tools/multi_source_bench.py do rooms).
"""

import math
import os
import sys

import numpy as np

FS = 48000
ADC_RATE = FS * 9                    # A1 is sampled 1/ADC_RATE after A0, A2 2/ADC_RATE (firmware)
C = 343.0
RADIUS = 0.1502
MIC_DEG = (330.0, 210.0, 90.0)       # A0, A1, A2, deck frame (tools/doa_live.py MIC_DEG)

_TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools")


def wrap180(d):
    return (np.asarray(d, float) + 180.0) % 360.0 - 180.0


# --------------------------------------------------------------------------- the picture
class World:
    """A 360 deg picture of a made-up room (equirectangular): x is beta + 180 at `ppd` px
    per deg, rows from el_max at the top down to el_min."""

    def __init__(self, ppd=8, el=(-45.0, 60.0), marks=(), seed=1):
        from PIL import Image, ImageDraw
        self.ppd, self.el = ppd, el
        W, H = int(360 * ppd), int((el[1] - el[0]) * ppd)
        rng = np.random.default_rng(seed)
        y = np.arange(H)[:, None]
        el_row = el[1] - (y + 0.5) / ppd
        img = np.zeros((H, W, 3), np.float32)
        wall = np.array([150, 160, 172], np.float32)
        floor = np.array([92, 76, 60], np.float32)
        img[:] = np.where(el_row[..., None] > -12, wall, floor)
        img *= (0.85 + 0.15 * np.clip((el_row[..., None] + 45) / 105, 0, 1))
        im = Image.fromarray(img.astype(np.uint8))
        d = ImageDraw.Draw(im)
        font = _font(int(5 * ppd))
        small = _font(int(2.2 * ppd))

        def X(beta):
            return (beta + 180.0) * ppd

        def Y(e):
            return (el[1] - e) * ppd

        def rect(b0, b1, e0, e1, col, outline=None):
            for k in (-1, 0, 1):                          # draw across the wrap
                d.rectangle([X(b0) + k * W, Y(e1), X(b1) + k * W, Y(e0)], fill=col, outline=outline)

        # furniture: pillars, cupboards, a window, a door, a few posters
        for _ in range(14):
            b = rng.uniform(-180, 180)
            w = rng.uniform(3, 14)
            top = rng.uniform(5, 45)
            col = tuple(int(c) for c in rng.integers(40, 230, 3))
            rect(b, b + w, -40, top, col, outline=(30, 30, 30))
        for _ in range(10):
            b, e = rng.uniform(-180, 180), rng.uniform(5, 40)
            col = tuple(int(c) for c in rng.integers(0, 255, 3))
            rect(b, b + rng.uniform(4, 9), e, e + rng.uniform(4, 10), col, outline=(255, 255, 255))
        # a bearing scale on the wall: every 30 deg a black tick and its number
        for b in range(-180, 180, 10):
            big = b % 30 == 0
            rect(b - 0.15, b + 0.15, -8, 2 if big else -3, (0, 0, 0))
            if big:
                for k in (-1, 0, 1):
                    d.text((X(b) + k * W + 0.6 * ppd, Y(1.0)), "%+d" % b if b else "0",
                           fill=(0, 0, 0), font=font)
        # the sound sources: a figure with a label
        for b, label in marks:
            rect(b - 3.5, b + 3.5, -30, 12, (200, 60, 40), outline=(20, 20, 20))
            for k in (-1, 0, 1):
                d.ellipse([X(b - 3) + k * W, Y(25), X(b + 3) + k * W, Y(13)], fill=(230, 190, 160),
                          outline=(20, 20, 20))
                d.text((X(b - 3.5) + k * W, Y(30)), label, fill=(255, 255, 0), font=small)
        self.img = np.asarray(im)
        self.W, self.H = W, H

    def sample(self, beta, el):
        x = (((np.asarray(beta) + 180.0) % 360.0) * self.ppd).astype(np.int64) % self.W
        y = np.clip(((self.el[1] - np.asarray(el)) * self.ppd).astype(np.int64), 0, self.H - 1)
        return self.img[y, x]

    def column_beta(self):
        return np.arange(self.W) / self.ppd - 180.0


def _font(px):
    from PIL import ImageFont
    try:
        return ImageFont.load_default(size=max(8, px))      # Pillow >= 10.1
    except TypeError:
        return ImageFont.load_default()


class SimCamera:
    """The deck camera filming a World: frame(deck_turn) is the upright RGB picture with the
    deck turned deck_turn deg counterclockwise (seen from above) from its start."""

    def __init__(self, world, cam, w=640, h=480, flipped=False):
        self.world, self.flipped = world, flipped
        u, v = np.meshgrid((np.arange(w) + 0.5) / w, (np.arange(h) + 0.5) / h)
        r = cam.rays(u, v)                                         # deck frame
        b = np.degrees(np.arctan2(r[..., 1], r[..., 0]))
        self.beta_deck = wrap180(270.0 - b)                        # beta of each pixel at turn 0
        self.el = np.degrees(np.arcsin(np.clip(r[..., 2], -1, 1)))

    def frame(self, deck_turn):
        # a room direction phi = deck bearing + turn, so beta = beta_deck - turn
        img = self.world.sample(self.beta_deck - deck_turn, self.el)
        return img[::-1, ::-1].copy() if self.flipped else img


# ----------------------------------------------------------------------------- the sound
def _tone_bursts(n, rng, f=3000.0, on=0.4, period=1.0):
    t = np.arange(n) / FS
    env = ((t % period) < on).astype(float)
    ramp = int(0.01 * FS)                         # 10 ms fades: onsets the detector can see
    k = np.convolve(env, np.ones(ramp) / ramp, mode="same")
    return np.sin(2 * np.pi * f * t + rng.uniform(0, 6.28)) * k


def source_signal(kind, n, rng):
    """Unit-RMS dry signal: tools/sim_room.py's kinds, or "tone3k" (3 kHz, 0.4 s on / 0.6 off)."""
    if kind == "tone3k":
        x = _tone_bursts(n, rng)
    else:
        if _TOOLS not in sys.path:
            sys.path.append(_TOOLS)
        import sim_room
        x = sim_room.signal(kind, n, rng)
    return x / (x.std() + 1e-12)


class SpinAudio:
    """Three deck mics hearing fixed room sources while the deck turns.

    sources: [{"kind": ..., "beta": deg, "dist": m, "height": m above the mics, "db": level}]
    deck_turn(t_ns): the deck's turn (deg, counterclockwise from above) at a sample time;
    sample n of the stream is heard at t0_ns + n / fs. The source signals loop every loop_s."""

    def __init__(self, sources, deck_turn, t0_ns=0, loop_s=12.0, servo_db=-18.0, noise_db=-30.0,
                 radius=RADIUS, mics=MIC_DEG, up=4, seed=0):
        rng = np.random.default_rng(seed)
        self.deck_turn, self.t0, self.up = deck_turn, t0_ns, up
        self.mic = np.deg2rad(np.asarray(mics, float))
        self.radius = radius
        n = int(loop_s * FS)
        self.n_loop = n
        self.src = []
        for s in sources:
            x = source_signal(s.get("kind", "voice"), n, rng) * 10 ** (s.get("db", 0.0) / 20)
            phi = math.radians(270.0 - s["beta"])
            pos = np.array([s.get("dist", 1.5) * math.cos(phi), s.get("dist", 1.5) * math.sin(phi),
                            s.get("height", 0.3)])
            self.src.append((pos, _upsample(x, up)))
        # the servo: on the axis, so it arrives at all three mics at the same time
        t = np.arange(n) / FS
        hum = sum(np.sin(2 * np.pi * f * t) / k for k, f in enumerate((1150.0, 2300.0, 3450.0), 1))
        self.servo = (hum / hum.std() + 0.5 * rng.standard_normal(n)) * 10 ** (servo_db / 20)
        self.noise_amp = 10 ** (noise_db / 20)
        self.rng = rng

    def chunk(self, n0, n):
        """Samples n0 .. n0 + n of the three mics, (3, n) float32."""
        k = np.arange(n0, n0 + n)
        # the deck's turn over the chunk: exact at both ends, linear between (10 ms chunks)
        d0 = self.deck_turn(self.t0 + int(n0 / FS * 1e9))
        d1 = self.deck_turn(self.t0 + int((n0 + n) / FS * 1e9))
        d = np.deg2rad(d0 + (d1 - d0) * (k - n0) / max(n, 1))
        out = np.zeros((3, n), np.float64)
        for m in range(3):
            a = self.mic[m] + d
            mx, my = self.radius * np.cos(a), self.radius * np.sin(a)
            t_samp = k / FS + m / ADC_RATE                # the ADC reads A0, A1, A2 in turn
            for pos, x4 in self.src:
                tau = np.sqrt((pos[0] - mx) ** 2 + (pos[1] - my) ** 2 + pos[2] ** 2) / C
                out[m] += _lerp(x4, (t_samp - tau) * FS * self.up)
            out[m] += self.servo[k % self.n_loop]
            out[m] += self.noise_amp * self.rng.standard_normal(n)
        return out.astype(np.float32)


def _upsample(x, up):
    n = len(x)
    X = np.fft.rfft(x)
    Y = np.zeros(n * up // 2 + 1, complex)
    Y[:len(X)] = X
    return (np.fft.irfft(Y, n * up) * up).astype(np.float32)


def _lerp(x, pos):
    n = len(x)
    i = np.floor(pos).astype(np.int64)
    f = pos - i
    i %= n
    return x[i] * (1 - f) + x[(i + 1) % n] * f
