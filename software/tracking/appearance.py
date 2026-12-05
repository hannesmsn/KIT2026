#!/usr/bin/env python3
"""What a person looks like, as a vector: appearance descriptors from YOLO person boxes.

The deck spins, so the camera sees each person only now and then. Between two looks a person
may have moved, sat down elsewhere, or been confused with a neighbour by position alone.
Appearance doesn't change while nobody looks: the same shirt, hair and trousers. This module
turns each good person box into a vector; identity.py compares those vectors with what each
known person looked like before.

The pixels come for free: the detector already gets a 640x640 letterboxed RGB copy of every
frame it runs on (camera_receiver.Decoder's "det" branch), and its boxes come from exactly
that picture, so a crop matches its box even while the deck turns. No second decode.

Two embedders, same interface (embed(img, boxes) -> list of unit vectors or None):

  ColorEmbedder   numpy only, always available. A colour histogram per body part (head/hair,
                  torso, legs), in hue/saturation for coloured pixels and brightness for grey
                  ones, after a grey-world white balance of the whole frame, so the colour
                  cast that changes as the camera turns from a window to a lamp mostly
                  cancels. Good for a handful of people in different clothes; two people both
                  in black look alike to it.
  TrtReidEmbedder a person re-identification network (e.g. OSNet, 256x128 input) as ONNX, run
                  with TensorRT like detector.py. Tells apart people that colour histograms
                  can't. NOT TESTED: needs a re-ID ONNX on the Jetson (see README).

quality() decides which boxes are worth learning from: big enough, not cut off at the
picture's edge, not overlapping another person, confident, and the deck not turning so fast
that the picture smears.

    python appearance.py            self-test on synthetic crops
"""

import math
import os

import numpy as np


# ---------------------------------------------------------------------------------------
# geometry: frame boxes -> pixels of the detector's letterboxed picture
# ---------------------------------------------------------------------------------------
def letterbox_rect(box, frame_size, img_hw):
    """box: x1, y1, x2, y2 normalised to the camera frame; frame_size: (w, h) of the camera
    frame; img_hw: (h, w) of the letterboxed picture (centred, black borders, as the
    receiver's det branch makes it). -> integer pixel rect (x1, y1, x2, y2) in that picture."""
    fw, fh = frame_size
    ih, iw = img_hw
    s = min(iw / fw, ih / fh)
    px, py = (iw - fw * s) / 2, (ih - fh * s) / 2
    x1, y1, x2, y2 = box
    r = (int(round(px + x1 * fw * s)), int(round(py + y1 * fh * s)),
         int(round(px + x2 * fw * s)), int(round(py + y2 * fh * s)))
    return (max(0, r[0]), max(0, r[1]), min(iw, r[2]), min(ih, r[3]))


def content_rect(frame_size, img_hw):
    """The picture's area inside the letterbox borders, in pixels."""
    return letterbox_rect((0.0, 0.0, 1.0, 1.0), frame_size, img_hw)


def _cover(a, b):
    """Share of box a covered by box b."""
    w = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    h = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    area = max(1e-9, (a[2] - a[0]) * (a[3] - a[1]))
    return w * h / area


def quality(dets, frame_size, img_hw, deck_rate=0.0, min_h=56, min_conf=0.45, max_cover=0.15,
            max_rate=60.0, edge=0.02):
    """For each detection (dicts with "box", "conf", "name"): 0..1, how good it is for learning
    what this person looks like (0 = don't use it). Small boxes, boxes cut off at the edge,
    boxes another person overlaps, low confidence and a fast-turning deck (smeared picture)
    give 0; above that, bigger and sharper is better."""
    persons = [d for d in dets if d.get("name", "person") == "person"]
    out = []
    for d in dets:
        if d.get("name", "person") != "person":
            out.append(0.0)
            continue
        x1, y1, x2, y2 = d["box"]
        r = letterbox_rect(d["box"], frame_size, img_hw)
        h = r[3] - r[1]
        cov = max((_cover(d["box"], o["box"]) for o in persons if o is not d), default=0.0)
        if (h < min_h or (r[2] - r[0]) < min_h / 4 or (d.get("conf") or 1.0) < min_conf
                or x1 < edge or x2 > 1 - edge or cov > max_cover or abs(deck_rate) > max_rate):
            out.append(0.0)
            continue
        q = min(1.0, h / (3 * min_h)) * (1.0 - cov / max_cover * 0.5)
        q *= 1.0 - 0.5 * abs(deck_rate) / max_rate
        out.append(round(q, 3))
    return out


# ---------------------------------------------------------------------------------------
# colour histograms
# ---------------------------------------------------------------------------------------
def rgb_to_hsv(x):
    """x: (..., 3) float RGB in 0..1 -> h (0..1), s, v, each (...)."""
    r, g, b = x[..., 0], x[..., 1], x[..., 2]
    v = x.max(-1)
    c = v - x.min(-1)
    s = np.where(v > 1e-6, c / np.maximum(v, 1e-6), 0.0)
    cc = np.maximum(c, 1e-6)
    h = np.where(v == r, ((g - b) / cc) % 6.0,
                 np.where(v == g, (b - r) / cc + 2.0, (r - g) / cc + 4.0)) / 6.0
    return np.where(c > 1e-6, h, 0.0), s, v


class ColorEmbedder:
    """Body-part colour histograms. Parts are horizontal bands of the box (fractions of its
    height) and the middle share of its width, which keeps most of the background out.
    For seated people the lower band is often the table: it weighs less."""

    # (name, top, bottom, left, right, weight)
    PARTS = (("head", 0.00, 0.16, 0.30, 0.70, 0.6),
             ("torso", 0.17, 0.50, 0.22, 0.78, 1.0),
             ("legs", 0.52, 0.88, 0.28, 0.72, 0.5))

    def __init__(self, hue_bins=16, sat_split=0.55, grey_bins=5, min_sat=0.22, min_val=0.18,
                 max_px=48 * 24, grey=110.0):
        self.grey = grey                # the picture's mean after white balance (0..255)
        self.hue_bins, self.sat_split, self.grey_bins = hue_bins, sat_split, grey_bins
        self.min_sat, self.min_val = min_sat, min_val
        self.max_px = max_px            # pixels per part after subsampling (speed)
        self.part_dim = 2 * hue_bins + grey_bins
        self.dim = self.part_dim * len(self.PARTS)
        self.name = "color"

    def _balance(self, img, frame_size):
        """Grey world: per-channel gains that make the picture's mean a fixed mid grey (inside
        the letterbox, subsampled). Cancels the colour cast and the exposure, which both
        change as the camera turns between a window and a lamp."""
        ih, iw = img.shape[:2]
        if frame_size is None:
            cr = (0, 0, iw, ih)
        else:
            cr = content_rect(frame_size, (ih, iw))
        sub = img[cr[1]:cr[3]:8, cr[0]:cr[2]:8].reshape(-1, 3).astype(np.float32)
        m = sub.mean(0) + 1.0
        return (self.grey / m).astype(np.float32)

    def _hist(self, px):
        """px: (n, 3) float RGB 0..1 -> part histogram (unnormalised) and pixel count."""
        h, s, v = rgb_to_hsv(px)
        col = (s >= self.min_sat) & (v >= self.min_val)
        out = np.zeros(self.part_dim, np.float32)
        if col.any():                   # hue, soft-binned (linear between neighbours), 2 sat levels
            hb = h[col] * self.hue_bins - 0.5
            lo = np.floor(hb).astype(int)
            f = (hb - lo).astype(np.float32)
            hi_sat = (s[col] >= self.sat_split).astype(int) * self.hue_bins
            np.add.at(out, (lo % self.hue_bins) + hi_sat, 1.0 - f)
            np.add.at(out, ((lo + 1) % self.hue_bins) + hi_sat, f)
        grey = ~col
        if grey.any():                  # brightness of grey / dark pixels, soft-binned
            gb = np.clip(v[grey], 0, 0.999) * self.grey_bins - 0.5
            lo = np.floor(gb).astype(int)
            f = (gb - lo).astype(np.float32)
            np.add.at(out, 2 * self.hue_bins + np.clip(lo, 0, self.grey_bins - 1), 1.0 - f)
            np.add.at(out, 2 * self.hue_bins + np.clip(lo + 1, 0, self.grey_bins - 1), f)
        return out, len(px)

    def embed_one(self, img, rect, gain=None, flipped=False):
        x1, y1, x2, y2 = rect
        if x2 - x1 < 4 or y2 - y1 < 8:
            return None
        crop = img[y1:y2, x1:x2]
        if flipped:                     # picture upside down: head at the bottom of the box
            crop = crop[::-1, ::-1]
        h, w = crop.shape[:2]
        parts = []
        for _, top, bot, left, right, wt in self.PARTS:
            p = crop[int(top * h):max(int(top * h) + 1, int(bot * h)),
                     int(left * w):max(int(left * w) + 1, int(right * w))]
            step = max(1, int(math.sqrt(p.shape[0] * p.shape[1] / self.max_px)))
            px = p[::step, ::step].reshape(-1, 3).astype(np.float32)
            if gain is not None:
                px = px * gain
            px = np.clip(px / 255.0, 0.0, 1.0)
            hist, n = self._hist(px)
            if n < 6 or hist.sum() <= 0:
                parts.append(np.zeros(self.part_dim, np.float32))
                continue
            parts.append(np.sqrt(hist / hist.sum()) * wt)    # Hellinger: dot = Bhattacharyya
        v = np.concatenate(parts)
        n = float(np.linalg.norm(v))
        return v / n if n > 0 else None

    def embed(self, img, rects, frame_size=None, flipped=False, gain=None):
        """img: HxWx3 uint8 RGB (the detector's letterboxed picture); rects: pixel rects
        (letterbox_rect). -> one unit vector (or None) per rect. gain: per-channel white
        balance; None = grey world over img."""
        if not rects:
            return []
        if gain is None:
            gain = self._balance(img, frame_size)
        return [self.embed_one(img, r, gain, flipped) for r in rects]


# ---------------------------------------------------------------------------------------
# re-identification network with TensorRT (optional, untested)
# ---------------------------------------------------------------------------------------
class TrtReidEmbedder:
    """A person re-ID network as ONNX: input (B, 3, H, W) float RGB, ImageNet-normalised (the
    torchreid / OSNet convention), output (B, D) features. Built into a TensorRT engine on
    first use and cached next to the ONNX, like detector.py. A static batch size in the ONNX
    is padded up to; a dynamic one gets an optimisation profile up to max_batch.

    NOT TESTED on the Jetson yet."""

    MEAN = np.array([0.485, 0.456, 0.406], np.float32)
    STD = np.array([0.229, 0.224, 0.225], np.float32)

    def __init__(self, onnx_path, max_batch=8, fp16=True):
        import tensorrt as trt
        from detector import _Cuda       # same folder on the Jetson (~/kit2026)

        self.trt, self.cuda = trt, _Cuda()
        self.name = "reid:" + os.path.basename(onnx_path)
        self._logger = trt.Logger(trt.Logger.WARNING)
        engine_path = "%s.trt%s.%s.b%d.engine" % (os.path.splitext(onnx_path)[0], trt.__version__,
                                                  "fp16" if fp16 else "fp32", max_batch)
        if os.path.exists(engine_path):
            with open(engine_path, "rb") as f:
                serialized = f.read()
        else:
            serialized = self._build(onnx_path, fp16, max_batch)
            with open(engine_path, "wb") as f:
                f.write(serialized)
        self.engine = trt.Runtime(self._logger).deserialize_cuda_engine(serialized)
        self.context = self.engine.create_execution_context()
        self.stream = self.cuda.stream()
        names = [self.engine.get_tensor_name(i) for i in range(self.engine.num_io_tensors)]
        self.inp = next(n for n in names if self.engine.get_tensor_mode(n) == trt.TensorIOMode.INPUT)
        self.out = next(n for n in names if self.engine.get_tensor_mode(n) == trt.TensorIOMode.OUTPUT)
        shape = tuple(self.engine.get_tensor_shape(self.inp))
        self.dynamic = shape[0] == -1
        self.batch = max_batch if self.dynamic else shape[0]
        self.hw = (shape[2], shape[3])
        if self.dynamic:
            self.context.set_input_shape(self.inp, (self.batch, 3) + self.hw)
        oshape = tuple(self.context.get_tensor_shape(self.out))
        self.h_in = np.empty((self.batch, 3) + self.hw, np.float32)
        self.h_out = np.empty(oshape, np.float32)
        self.d_in = self.cuda.malloc(self.h_in.nbytes)
        self.d_out = self.cuda.malloc(self.h_out.nbytes)
        self.context.set_tensor_address(self.inp, self.d_in)
        self.context.set_tensor_address(self.out, self.d_out)
        self.dim = oshape[1]

    def _build(self, onnx_path, fp16, max_batch):
        trt = self.trt
        builder = trt.Builder(self._logger)
        network = builder.create_network(0)
        parser = trt.OnnxParser(network, self._logger)
        with open(onnx_path, "rb") as f:
            if not parser.parse(f.read()):
                raise RuntimeError("ONNX parse failed: %s" % "; ".join(
                    str(parser.get_error(i)) for i in range(parser.num_errors)))
        config = builder.create_builder_config()
        config.set_memory_pool_limit(trt.MemoryPoolType.WORKSPACE, 1 << 29)
        if fp16 and builder.platform_has_fast_fp16:
            config.set_flag(trt.BuilderFlag.FP16)
        inp = network.get_input(0)
        if inp.shape[0] == -1:
            prof = builder.create_optimization_profile()
            c, h, w = inp.shape[1:]
            prof.set_shape(inp.name, (1, c, h, w), (max_batch, c, h, w), (max_batch, c, h, w))
            config.add_optimization_profile(prof)
        serialized = builder.build_serialized_network(network, config)
        if serialized is None:
            raise RuntimeError("TensorRT engine build failed")
        return bytes(serialized)

    def _resize(self, crop):
        """Bilinear resize to the network's input with numpy (no OpenCV on the Jetson)."""
        H, W = self.hw
        h, w = crop.shape[:2]
        ys = np.clip((np.arange(H) + 0.5) * h / H - 0.5, 0, h - 1)
        xs = np.clip((np.arange(W) + 0.5) * w / W - 0.5, 0, w - 1)
        y0, x0 = np.floor(ys).astype(int), np.floor(xs).astype(int)
        y1, x1 = np.minimum(y0 + 1, h - 1), np.minimum(x0 + 1, w - 1)
        fy, fx = (ys - y0)[:, None, None], (xs - x0)[None, :, None]
        c = crop.astype(np.float32)
        top = c[y0][:, x0] * (1 - fx) + c[y0][:, x1] * fx
        bot = c[y1][:, x0] * (1 - fx) + c[y1][:, x1] * fx
        return top * (1 - fy) + bot * fy

    def embed(self, img, rects, frame_size=None, flipped=False, gain=None):
        out = [None] * len(rects)
        idx = [i for i, r in enumerate(rects) if r[2] - r[0] >= 8 and r[3] - r[1] >= 16]
        for k in range(0, len(idx), self.batch):
            chunk = idx[k:k + self.batch]
            self.h_in[...] = 0
            for b, i in enumerate(chunk):
                x1, y1, x2, y2 = rects[i]
                crop = img[y1:y2, x1:x2]
                if flipped:
                    crop = crop[::-1, ::-1]
                x = (self._resize(crop) / 255.0 - self.MEAN) / self.STD
                self.h_in[b] = x.transpose(2, 0, 1)
            self.cuda.copy(self.d_in, self.h_in.ctypes.data, self.h_in.nbytes, self.cuda.H2D, self.stream)
            if not self.context.execute_async_v3(self.stream):
                raise RuntimeError("TensorRT execution failed")
            self.cuda.copy(self.h_out.ctypes.data, self.d_out, self.h_out.nbytes, self.cuda.D2H, self.stream)
            self.cuda.sync(self.stream)
            for b, i in enumerate(chunk):
                v = self.h_out[b].astype(np.float32)
                n = float(np.linalg.norm(v))
                out[i] = v / n if n > 0 else None
        return out


def make_embedder(spec=None):
    """'' or 'color' -> ColorEmbedder; a path to an .onnx -> TrtReidEmbedder."""
    if spec and spec.endswith(".onnx"):
        return TrtReidEmbedder(spec)
    return ColorEmbedder()


# ---------------------------------------------------------------------------------------
# synthetic people, for the self-test and tools/sim_identity.py
# ---------------------------------------------------------------------------------------
SKIN = [(224, 172, 140), (198, 134, 96), (141, 85, 54), (240, 200, 170)]
HAIR = [(30, 22, 18), (90, 60, 30), (190, 160, 100), (120, 120, 120), (60, 30, 20)]
SHIRT = [(200, 30, 40), (30, 60, 160), (240, 240, 235), (25, 25, 28), (40, 130, 60),
         (230, 190, 40), (120, 70, 150), (150, 150, 155), (240, 120, 40), (90, 160, 210),
         (110, 70, 40), (200, 120, 160)]
PANTS = [(30, 40, 80), (25, 25, 28), (110, 100, 80), (140, 140, 145), (60, 70, 50), (180, 160, 120)]


class Look:
    """One synthetic person's clothes, and pictures of them in a box."""

    def __init__(self, rng, shirt=None, pants=None, hair=None, skin=None, pattern=None):
        pick = lambda pal, k: np.array(pal[int(rng.integers(len(pal)))] if k is None else pal[k], np.float32)
        self.skin, self.hair = pick(SKIN, skin), pick(HAIR, hair)
        self.shirt, self.pants = pick(SHIRT, shirt), pick(PANTS, pants)
        self.shirt = np.clip(self.shirt + rng.normal(0, 12, 3), 0, 255)
        self.pants = np.clip(self.pants + rng.normal(0, 10, 3), 0, 255)
        self.pattern = rng.random() < 0.25 if pattern is None else pattern   # stripes
        self.stripe = np.clip(255 - self.shirt * 0.8, 0, 255)

    def render(self, h, w, rng, light=(1.0, 1.0, 1.0), seated=True, occl=0.0, bg=None):
        """An h x w RGB crop: background, head, torso, legs (or the table, seated), lit with
        per-channel gains `light`, sensor noise, and a share `occl` of one side hidden."""
        h, w = max(8, int(h)), max(4, int(w))
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        u, v = (xx + 0.5) / w, (yy + 0.5) / h
        img = np.empty((h, w, 3), np.float32)
        base = np.array(bg if bg is not None else rng.uniform(60, 200, 3), np.float32)
        img[...] = base + rng.normal(0, 18, (h, w, 3)) * (rng.random() < 0.5)
        head = ((u - 0.5) / 0.17) ** 2 + ((v - 0.09) / 0.085) ** 2 < 1
        hair = head & (v < 0.07 + 0.02 * np.abs(u - 0.5) / 0.17)
        torso = (np.abs(u - 0.5) < 0.34 - 0.06 * (v < 0.22)) & (v >= 0.17) & (v < 0.52)
        legs = (np.abs(u - 0.5) < 0.24) & (v >= 0.52)
        img[head] = self.skin
        img[hair] = self.hair
        img[torso] = self.shirt
        if self.pattern:
            st = torso & ((yy // max(2, h // 30)) % 2 == 0)
            img[st] = self.stripe
        if seated:
            img[legs & (v < 0.62)] = self.pants
            img[v >= 0.62] = np.array([150, 110, 70], np.float32)    # the table
        else:
            img[legs] = self.pants
        if occl > 0:
            img[:, :int(occl * w)] = base
        img *= np.asarray(light, np.float32)
        img += rng.normal(0, 4, img.shape)
        return np.clip(img, 0, 255).astype(np.uint8)


def room_light(room_deg, strength=0.35):
    """Per-channel light falling on someone at room bearing room_deg: a warm window on one
    side, cooler and dimmer light on the other."""
    warm = 0.5 + 0.5 * math.cos(math.radians(room_deg) - 1.0)
    return np.array([1 + 0.12 * warm, 1.0, 1 - 0.15 * warm]) * (1.0 - strength * 0.5 + strength * warm)


def lighting(rng, room_deg, view_deg, wb_noise=0.04):
    """(gains on a person at room_deg, the grey-world gains of a frame looking at view_deg).
    Auto exposure changes each frame's brightness; the grey world over the whole frame mostly
    takes that and the colour cast at the view's centre out again, up to wb_noise (the
    frame's content isn't really grey on average)."""
    expo = math.exp(rng.normal(0, 0.15))
    person = room_light(room_deg) * expo
    gain = 1.0 / (room_light(view_deg) * expo) * np.exp(rng.normal(0, wb_noise, 3))
    return tuple(person), gain.astype(np.float32)


def selftest():
    ok = True

    def check(name, cond):
        nonlocal ok
        print(("ok    " if cond else "FAIL  ") + name)
        ok &= bool(cond)

    r = letterbox_rect((0.0, 0.0, 1.0, 1.0), (1640, 1232), (640, 640))
    check("letterbox: frame fills the width, borders top and bottom", r[0] == 0 and r[2] == 640
          and abs(r[1] - 80) <= 1 and abs(r[3] - 560) <= 1)
    h, s, v = rgb_to_hsv(np.array([[1.0, 0, 0], [0, 1.0, 0], [0, 0, 1.0], [0.5, 0.5, 0.5]]))
    check("hsv of red, green, blue, grey", np.allclose(h[:3], [0, 1 / 3, 2 / 3]) and s[3] == 0)

    rng = np.random.default_rng(1)
    emb = ColorEmbedder()
    looks = [Look(rng, shirt=k % len(SHIRT)) for k in range(8)]
    same, diff = [], []
    for i, lk in enumerate(looks):
        vs = []
        home = rng.uniform(0, 360)
        for _ in range(6):
            deg = home + rng.normal(0, 10)
            lt, gain = lighting(rng, deg, deg + rng.uniform(-40, 40))
            img = lk.render(rng.uniform(80, 220), rng.uniform(40, 90), rng, light=lt,
                            occl=rng.choice([0.0, 0.0, 0.15]))
            vs.append(emb.embed(img, [(0, 0, img.shape[1], img.shape[0])], gain=gain)[0])
        for a in range(len(vs)):
            for b in range(a + 1, len(vs)):
                same.append(float(vs[a] @ vs[b]))
        lk.vs = vs
    for i in range(len(looks)):
        for j in range(i + 1, len(looks)):
            for a in looks[i].vs[:3]:
                for b in looks[j].vs[:3]:
                    diff.append(float(a @ b))
    same, diff = np.array(same), np.array(diff)
    print(f"      same person: median {np.median(same):.2f} (10th pct {np.percentile(same, 10):.2f}); "
          f"different: median {np.median(diff):.2f} (90th pct {np.percentile(diff, 90):.2f})")
    check("same person more alike than different people", np.median(same) > np.percentile(diff, 90))
    # rank-1: each look's first vector is nearest to its own others
    hits = 0
    for i, lk in enumerate(looks):
        best = max(range(len(looks)), key=lambda j: max(float(lk.vs[0] @ v) for v in looks[j].vs[1:]))
        hits += best == i
    check(f"nearest look is the right one ({hits}/{len(looks)})", hits >= len(looks) - 1)

    dets = [{"name": "person", "conf": 0.9, "box": [0.3, 0.2, 0.45, 0.9]},
            {"name": "person", "conf": 0.9, "box": [0.40, 0.25, 0.55, 0.9]},
            {"name": "person", "conf": 0.9, "box": [0.7, 0.2, 0.85, 0.9]},
            {"name": "person", "conf": 0.9, "box": [0.0, 0.2, 0.1, 0.9]}]
    q = quality(dets, (1640, 1232), (640, 640))
    check("quality: overlapping and cut-off boxes are not used", q[0] == 0 and q[1] == 0 and q[2] > 0 and q[3] == 0)
    check("quality: nothing while the deck turns fast", max(quality(dets, (1640, 1232), (640, 640), 90.0)) == 0)
    print("all ok" if ok else "FAILED")
    return ok


if __name__ == "__main__":
    import sys
    sys.exit(0 if selftest() else 1)
