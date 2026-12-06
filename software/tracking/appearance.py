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
            max_rate=60.0, edge=0.02, cut_h=2.0, cut_aspect=1.3, cut_max_aspect=3.5, cut_q=0.6):
    """For each detection (dicts with "box", "conf", "name"): 0..1, how good it is for learning
    what this person looks like (0 = don't use it). Small boxes, boxes another person overlaps,
    low confidence and a fast-turning deck (smeared picture) give 0; above that, bigger and
    sharper is better.

    Boxes cut off at the picture's left or right edge: people seated close to the deck are
    nearly always cut there (seen on the deck 2026-12-06: both people at the table cut, so
    none of their crops counted and their names came from place alone). Such a box counts,
    at cut_q of the score, if most of the person is still in the picture: the head inside
    (not cut at the top too), not cut on both sides, at least cut_h * min_h tall and at least
    cut_aspect times as tall as wide. An arm reaching in from the side (a box about as wide
    as tall, often cut at the top) stays out, and so does a sliver of someone mostly outside
    the picture (taller than cut_max_aspect times its width; a seated person's whole box is
    about 1.6)."""
    persons = [d for d in dets if d.get("name", "person") == "person"]
    out = []
    for d in dets:
        if d.get("name", "person") != "person":
            out.append(0.0)
            continue
        x1, y1, x2, y2 = d["box"]
        r = letterbox_rect(d["box"], frame_size, img_hw)
        h, w = r[3] - r[1], r[2] - r[0]
        cov = max((_cover(d["box"], o["box"]) for o in persons if o is not d), default=0.0)
        cut_l, cut_r = x1 < edge, x2 > 1 - edge
        cut = cut_l or cut_r
        if (h < min_h or w < min_h / 4 or (d.get("conf") or 1.0) < min_conf
                or cov > max_cover or abs(deck_rate) > max_rate
                or (cut and (cut_l and cut_r or y1 < edge or h < cut_h * min_h
                             or h < cut_aspect * w or h > cut_max_aspect * w))):
            out.append(0.0)
            continue
        q = min(1.0, h / (3 * min_h)) * (1.0 - cov / max_cover * 0.5)
        q *= 1.0 - 0.5 * abs(deck_rate) / max_rate
        if cut:
            q *= cut_q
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
    """Body-part colour histograms: head/hair, torso, legs, each the middle share of the box's
    width (that keeps most of the background out).

    layout "width" (default): the bands are measured in units of the box's width from its
    top (head 0.45 w, torso the next 1.05 w, legs below), the proportions of a body. So the
    same person gives the same bands standing (a tall box) and seated behind a table (a
    short box cut off by the table: no legs band), and when the table cuts them at another
    height. layout "fraction": fixed shares of the box's height (the first version).

    bg_sub: the colours just left and right of the box (same rows) are the background behind
    the person; the share of each band's histogram that looks like them is taken out. So a
    wall or the table behind two people doesn't make them look alike, and the same person in
    front of another wall still looks like themself.

    cut_hw: a box cut off at the picture's left or right edge (within edge of it) is narrower
    than the person, so bands measured from its width would be too short and off-centre. The
    bands are then laid out on the box the whole person would have: cut_hw is a seated
    person's box height over width as the deck sees them (1.57 for both people at the table,
    2026-12-06), capped at twice the visible width, continuing past the edge; the part of each
    band outside the picture is left out. None: as uncut."""

    # layout "fraction": (name, top, bottom, left, right, weight)
    PARTS = (("head", 0.00, 0.16, 0.30, 0.70, 0.6),
             ("torso", 0.17, 0.50, 0.22, 0.78, 1.0),
             ("legs", 0.52, 0.88, 0.28, 0.72, 0.5))
    # what comparing two vectors typically gives (identity.Calib starts from it and then
    # measures it on the people in the room): same person, different people
    PRIOR = {"pos": 0.85, "neg": 0.30}

    def __init__(self, hue_bins=16, sat_split=0.55, grey_bins=5, min_sat=0.22, min_val=0.18,
                 max_px=48 * 24, grey=110.0, layout="width", bg_sub=True, strip=0.3,
                 bg_max=0.6, cut_hw=1.6, edge=0.02):
        self.cut_hw, self.edge = cut_hw, edge
        self.grey = grey                # the picture's mean after white balance (0..255)
        self.hue_bins, self.sat_split, self.grey_bins = hue_bins, sat_split, grey_bins
        self.min_sat, self.min_val = min_sat, min_val
        self.max_px = max_px            # pixels per part after subsampling (speed)
        self.layout, self.bg_sub, self.strip, self.bg_max = layout, bg_sub, strip, bg_max
        self.part_dim = 2 * hue_bins + grey_bins
        self.dim = self.part_dim * len(self.PARTS)
        self.name = "color" + ("" if layout == "width" else "-" + layout) + ("" if bg_sub else "-nobg")
        self.prior = dict(self.PRIOR)

    def _bands(self, h, w):
        """[(row0, row1, col0 share, col1 share, weight)] in crop pixels; row1 <= row0 = no band."""
        if self.layout != "width":
            return [(int(top * h), max(int(top * h) + 1, int(bot * h)), left, right, wt)
                    for _, top, bot, left, right, wt in self.PARTS]
        hh = int(round(min(0.30 * h, max(0.10 * h, 0.45 * w))))
        te = int(round(min(h, hh + 1.05 * w)))
        l0 = int(round(min(h, te + 0.02 * h)))
        le = int(round(min(0.95 * h, te + 1.4 * w)))
        if le - l0 < max(3, 0.06 * h):
            le = l0                       # no legs in the box (seated behind a table, cut off)
        return [(0, hh, 0.30, 0.70, 0.6), (hh, te, 0.22, 0.78, 1.0), (l0, le, 0.28, 0.72, 0.5)]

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

    def _bins(self, px):
        """px: (n, 3) float RGB 0..1 -> per pixel two neighbouring bins and the share of the
        second (soft binning): hue x 2 saturation levels for coloured pixels, brightness for
        grey / dark ones."""
        h, s, v = rgb_to_hsv(px)
        col = (s >= self.min_sat) & (v >= self.min_val)
        hb = h * self.hue_bins - 0.5
        lo_h = np.floor(hb).astype(int)
        f_h = hb - lo_h
        sat = (s >= self.sat_split).astype(int) * self.hue_bins
        gb = np.clip(v, 0, 0.999) * self.grey_bins - 0.5
        lo_g = np.floor(gb).astype(int)
        f_g = gb - lo_g
        g0 = 2 * self.hue_bins + np.clip(lo_g, 0, self.grey_bins - 1)
        g1 = 2 * self.hue_bins + np.clip(lo_g + 1, 0, self.grey_bins - 1)
        i0 = np.where(col, lo_h % self.hue_bins + sat, g0)
        i1 = np.where(col, (lo_h + 1) % self.hue_bins + sat, g1)
        f = np.where(col, f_h, f_g).astype(np.float32)
        return i0, i1, f

    def _hist(self, px, wts=None, bins=None):
        """px: (n, 3) float RGB 0..1 -> band histogram (unnormalised) and pixel count."""
        i0, i1, f = self._bins(px) if bins is None else bins
        w = np.ones(len(f), np.float32) if wts is None else wts.astype(np.float32)
        out = np.zeros(self.part_dim, np.float32)
        np.add.at(out, i0, w * (1.0 - f))
        np.add.at(out, i1, w * f)
        return out, len(f)

    def _px(self, p, gain, step=None):
        if step is None:
            step = max(1, int(math.sqrt(p.shape[0] * p.shape[1] / self.max_px)))
        px = p[::step, ::step].reshape(-1, 3).astype(np.float32)
        if gain is not None:
            px = px * gain
        return np.clip(px / 255.0, 0.0, 1.0)

    def embed_one(self, img, rect, gain=None, flipped=False, content=None):
        x1, y1, x2, y2 = rect
        if x2 - x1 < 4 or y2 - y1 < 8:
            return None
        w = x2 - x1
        cx1, cy1, cx2, cy2 = content or (0, 0, img.shape[1], img.shape[0])
        sw = max(3, int(self.strip * w)) if self.bg_sub else 0
        wx1, wx2 = max(cx1, x1 - sw), min(cx2, x2 + sw)
        wide = img[y1:y2, wx1:wx2]
        ml, mr = x1 - wx1, wx2 - x2
        e = self.edge * (cx2 - cx1)
        cut_l, cut_r = x1 <= cx1 + e, x2 >= cx2 - e
        if flipped:                     # picture upside down: head at the bottom of the box
            wide = wide[::-1, ::-1]
            ml, mr = mr, ml
            cut_l, cut_r = cut_r, cut_l
        crop = wide[:, ml:ml + w]
        h = crop.shape[0]
        sides = [s for s in (wide[:, :ml], wide[:, ml + w:]) if s.shape[1] >= 2]
        # the whole person's box, in crop columns: [-off, wv - off) (= [0, w) when not cut)
        wv, off = w, 0
        if self.cut_hw and cut_l != cut_r:
            wv = int(round(max(w, min(2 * w, h / self.cut_hw))))
            off = wv - w if cut_l else 0
        parts = []
        for r0, r1, left, right, wt in self._bands(h, wv):
            v0 = int(left * wv) - off
            v1 = max(int(left * wv) + 1, int(right * wv)) - off
            c0, c1 = max(0, v0), min(w, v1)
            if r1 - r0 < 2 or c1 - c0 < 2:
                parts.append(np.zeros(self.part_dim, np.float32))
                continue
            p = crop[r0:r1, c0:c1]
            step = max(1, int(math.sqrt(p.shape[0] * p.shape[1] / self.max_px)))
            px = self._px(p, gain, step)
            if len(px) < 6:
                parts.append(np.zeros(self.part_dim, np.float32))
                continue
            # where in the band each pixel is across: 0 at the middle, 1 at its sides
            ub = (c0 + np.arange(0, p.shape[1], step) + 0.5 - v0) / (v1 - v0)
            edge = np.broadcast_to(np.abs(2 * ub - 1), (len(range(0, p.shape[0], step)), len(ub))).ravel()
            wts = 1.0 - 0.75 * edge ** 2        # the middle of the body counts most
            bins = self._bins(px)
            hist, _ = self._hist(px, wts, bins)
            if sides and hist.sum() > 0:
                # pixels towards the band's sides whose colour is more common beside the box
                # than inside it are background showing past the body
                bpx = np.concatenate([self._px(s[r0:r1], gain) for s in sides])
                bh, bn = self._hist(bpx)
                if bn >= 6 and bh.sum() > 0:
                    bh, hi = bh / bh.sum(), hist / hist.sum()
                    pb = bh / (bh + hi + 1e-6)
                    i0, i1, f = bins
                    pbg = pb[i0] * (1 - f) + pb[i1] * f
                    hist, _ = self._hist(px, wts * (1.0 - edge * pbg), bins)
            if hist.sum() <= 0:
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
        content = content_rect(frame_size, img.shape[:2]) if frame_size else None
        return [self.embed_one(img, r, gain, flipped, content) for r in rects]


# ---------------------------------------------------------------------------------------
# re-identification network with TensorRT (optional, untested)
# ---------------------------------------------------------------------------------------
class _ReidBase:
    """Shared by the re-ID runners: crops -> (B, 3, H, W) float RGB, ImageNet-normalised (the
    torchreid / OSNet convention), features -> unit vectors."""

    MEAN = np.array([0.485, 0.456, 0.406], np.float32)
    STD = np.array([0.229, 0.224, 0.225], np.float32)
    # (x / 255 - MEAN) / STD as one multiply and one subtract, per channel of (3, H, W)
    _SCALE = (1.0 / (255.0 * STD))[:, None, None]
    _SHIFT = (MEAN / STD)[:, None, None]
    # cosine similarities of OSNet-like features: same person, different people (a start
    # for identity.Calib, which measures them in the room). OSNet's features come after a
    # ReLU, so even strangers score well above 0: OSNet-AIN x1.0 on the self-test's rendered
    # people gave 0.83 same, 0.55 different.
    PRIOR = {"pos": 0.8, "neg": 0.5}
    hw = (256, 128)

    @staticmethod
    def _taps(n_out, n_in):
        """Bilinear sample positions: first index, second index, weight of the second."""
        s = np.clip((np.arange(n_out) + 0.5) * n_in / n_out - 0.5, 0, n_in - 1)
        i0 = np.floor(s).astype(np.intp)
        return i0, np.minimum(i0 + 1, n_in - 1), (s - i0).astype(np.float32)

    def _resize(self, crop):
        """Bilinear resize to the network's input with numpy (no OpenCV on the Jetson): rows
        first, then columns, so each step only touches what it needs."""
        H, W = self.hw
        h, w = crop.shape[:2]
        y0, y1, fy = self._taps(H, h)
        x0, x1, fx = self._taps(W, w)
        rows = crop[y0].astype(np.float32)
        rows += (crop[y1].astype(np.float32) - rows) * fy[:, None, None]
        out = rows[:, x0]
        out += (rows[:, x1] - out) * fx[None, :, None]
        return out

    def _prep(self, img, rect, flipped, out=None):
        """One crop as (3, H, W), ImageNet-normalised; written into out if given."""
        x1, y1, x2, y2 = rect
        crop = img[y1:y2, x1:x2]
        if flipped:
            crop = crop[::-1, ::-1]
        x = self._resize(crop).transpose(2, 0, 1)
        if out is None:
            out = np.empty(x.shape, np.float32)
        np.multiply(x, self._SCALE, out=out)
        out -= self._SHIFT
        return out

    @staticmethod
    def _unit(v):
        v = np.asarray(v, np.float32).ravel()
        n = float(np.linalg.norm(v))
        return v / n if n > 0 and np.all(np.isfinite(v)) else None


class OrtReidEmbedder(_ReidBase):
    """The same network with onnxruntime (CUDA if this onnxruntime has it, else CPU). For the
    laptop (tools/replay_people.py) and as a fallback where TensorRT isn't available."""

    def __init__(self, onnx_path, max_batch=8):
        import onnxruntime as ort
        prov = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
                if p in ort.get_available_providers()]
        self.sess = ort.InferenceSession(onnx_path, providers=prov)
        i = self.sess.get_inputs()[0]
        self.inp = i.name
        self.hw = (int(i.shape[2]), int(i.shape[3]))
        self.batch = i.shape[0] if isinstance(i.shape[0], int) else max_batch
        self.name = "reid-ort:" + os.path.basename(onnx_path)
        self.prior = dict(self.PRIOR)
        self.dim = None

    def embed(self, img, rects, frame_size=None, flipped=False, gain=None):
        out = [None] * len(rects)
        idx = [i for i, r in enumerate(rects) if r[2] - r[0] >= 8 and r[3] - r[1] >= 16]
        for k in range(0, len(idx), self.batch):
            chunk = idx[k:k + self.batch]
            x = np.zeros((self.batch, 3) + self.hw, np.float32)
            for b, i in enumerate(chunk):
                self._prep(img, rects[i], flipped, out=x[b])
            if not isinstance(self.sess.get_inputs()[0].shape[0], int):
                x = x[:len(chunk)]
            y = self.sess.run(None, {self.inp: x})[0]
            for b, i in enumerate(chunk):
                out[i] = self._unit(y[b])
        return out


class TrtReidEmbedder(_ReidBase):
    """A person re-ID network as ONNX: input (B, 3, H, W) float RGB, ImageNet-normalised (the
    torchreid / OSNet convention), output (B, D) features. Built into a TensorRT engine on
    first use and cached next to the ONNX, like detector.py. A static batch size in the ONNX
    is padded up to; a dynamic one gets an optimisation profile up to max_batch.

    The preprocessing is the same as OrtReidEmbedder's, tested on the laptop with
    tools/export_reid.py's model; the TensorRT part is NOT TESTED on the Jetson yet."""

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
        self.prior = dict(self.PRIOR)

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

    def embed(self, img, rects, frame_size=None, flipped=False, gain=None):
        out = [None] * len(rects)
        idx = [i for i, r in enumerate(rects) if r[2] - r[0] >= 8 and r[3] - r[1] >= 16]
        for k in range(0, len(idx), self.batch):
            chunk = idx[k:k + self.batch]
            # a dynamic engine runs just the crops there are; a static one is padded with zeros
            n = len(chunk) if self.dynamic else self.batch
            if self.dynamic:
                self.context.set_input_shape(self.inp, (n, 3) + self.hw)
            else:
                self.h_in[len(chunk):] = 0
            for b, i in enumerate(chunk):
                self._prep(img, rects[i], flipped, out=self.h_in[b])
            n_in, n_out = self.h_in[:n].nbytes, self.h_out[:n].nbytes
            self.cuda.copy(self.d_in, self.h_in.ctypes.data, n_in, self.cuda.H2D, self.stream)
            if not self.context.execute_async_v3(self.stream):
                raise RuntimeError("TensorRT execution failed")
            self.cuda.copy(self.h_out.ctypes.data, self.d_out, n_out, self.cuda.D2H, self.stream)
            self.cuda.sync(self.stream)
            for b, i in enumerate(chunk):
                out[i] = self._unit(self.h_out[b])
        return out


class ComboEmbedder:
    """Colour histograms and a re-ID network side by side, one vector: [w_c * colour,
    w_r * reid], unit length. The network tells apart people colour can't (two in black);
    colour is steady where the network is unsure (side views, small boxes)."""

    def __init__(self, reid, color=None, w_color=0.5):
        self.reid, self.color = reid, color or ColorEmbedder()
        self.wc, self.wr = math.sqrt(w_color), math.sqrt(1.0 - w_color)
        self.name = f"{self.color.name}+{reid.name}"
        pc, pr = self.color.prior, reid.prior
        self.prior = {k: w_color * pc[k] + (1 - w_color) * pr[k] for k in ("pos", "neg")}

    def embed(self, img, rects, frame_size=None, flipped=False, gain=None):
        a = self.color.embed(img, rects, frame_size, flipped, gain)
        b = self.reid.embed(img, rects, frame_size, flipped, gain)
        out = []
        for x, y in zip(a, b):
            if x is None or y is None:
                out.append(None)
                continue
            v = np.concatenate([self.wc * x, self.wr * y])
            out.append(v / float(np.linalg.norm(v)))
        return out


def make_embedder(spec=None):
    """'' or 'color' -> ColorEmbedder; 'x.onnx' -> the re-ID network (TensorRT, else
    onnxruntime); 'color+x.onnx' -> both (ComboEmbedder)."""
    spec = (spec or "").strip()
    if not spec or spec == "color":
        return ColorEmbedder()
    combo = spec.startswith("color+")
    path = spec[len("color+"):] if combo else spec
    try:
        reid = TrtReidEmbedder(path)
    except ImportError:
        reid = OrtReidEmbedder(path)
    return ComboEmbedder(reid) if combo else reid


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

    def render(self, h, w, rng, light=(1.0, 1.0, 1.0), seated=True, occl=0.0, bg=None,
               margin=0, table=(150, 110, 70), sway=True):
        """An h x (w + 2 margin) RGB picture: a person in the middle w columns (their box),
        background around. The body is drawn in proportion to the box's width (head about
        0.45 w, torso the next 1.1 w, legs below), so a standing person's box is tall and a
        seated one behind a table is short and ends in the table. Lit with per-channel gains
        `light`, sensor noise, a share `occl` of one side hidden; bg: a colour or an
        (h, w + 2 margin, 3) picture behind them."""
        h, w = max(8, int(h)), max(4, int(w))
        W = w + 2 * margin
        yy, xx = np.mgrid[0:h, 0:W].astype(np.float32)
        u = (xx + 0.5 - margin) / w                   # 0..1 across the box
        y = (yy + 0.5) / w                            # rows in units of the box's width
        if bg is not None and np.ndim(bg) == 3:
            img = np.asarray(bg, np.float32)[:h, :W].copy()
        else:
            base = np.array(bg if bg is not None else rng.uniform(60, 200, 3), np.float32)
            img = np.empty((h, W, 3), np.float32)
            img[...] = base + rng.normal(0, 18, (h, W, 3)) * (rng.random() < 0.5)
        back = img.copy()
        dx = rng.normal(0, 0.03) if sway else 0.0     # leaning a little
        cu = u - 0.5 - dx
        head = (cu / 0.17) ** 2 + ((y - 0.24) / 0.21) ** 2 < 1
        hair = head & (y < 0.16 + 0.06 * np.abs(cu) / 0.17)
        torso = (np.abs(cu) < 0.42 - 0.12 * (y < 0.62)) & (y >= 0.45) & (y < 1.55)
        arms = (np.abs(cu) >= 0.30) & (np.abs(cu) < 0.46) & (y >= 0.55) & (y < 1.45)
        legs = (np.abs(cu) < 0.26) & (y >= 1.55)
        img[head] = self.skin
        img[hair] = self.hair
        img[torso | arms] = self.shirt
        if self.pattern:
            st = torso & ((yy // max(2, w // 12)) % 2 == 0)
            img[st] = self.stripe
        img[legs] = self.pants
        if seated:                                    # the table hides the rest
            img[yy >= h * (1 - rng.uniform(0.04, 0.12))] = np.asarray(table, np.float32)
        if occl > 0:
            hide = (u < occl)
            img[hide] = back[hide]
        img *= np.asarray(light, np.float32)
        img += rng.normal(0, 4, img.shape)
        return np.clip(img, 0, 255).astype(np.uint8)


WALLS = [(205, 200, 190), (120, 85, 60), (225, 225, 230), (70, 90, 110), (180, 170, 120),
         (150, 150, 150)]


def wall(room_deg, h, W, rng, x0=0.0, dx=1.0):
    """The background behind someone at room bearing room_deg: the room's walls change colour
    every 60 deg (a white wall, a wooden shelf, a window, ...), with some texture. h x W."""
    out = np.empty((h, W, 3), np.float32)
    cols = (room_deg + x0 + dx * (np.arange(W) - W / 2)) % 360.0
    k = (cols // 60).astype(int) % len(WALLS)
    out[:] = np.asarray(WALLS, np.float32)[k][None, :, :]
    out += rng.normal(0, 10, (h, W, 3))
    return out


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


def separation(emb, seed=1, n_people=8, views=8, moved=0.35, standing=0.3):
    """How well emb tells rendered people apart under room conditions: each person has a
    seat (and the wall behind it), sometimes sits elsewhere (moved) or stands (standing),
    lit by where they are, seen from various headings (the frame's grey world). Two people
    share each wall. -> medians and tails of same-person / different-people similarities,
    d' = (pos - neg) / pooled robust spread, and rank-1 (a view's nearest other view is the
    same person's)."""
    rng = np.random.default_rng(seed)
    seats = [rng.uniform(0, 360) for _ in range(n_people // 2)]
    looks = [Look(rng, shirt=k % len(SHIRT)) for k in range(n_people)]
    V, who = [], []
    for i, lk in enumerate(looks):
        home = seats[i % len(seats)] + rng.normal(0, 8)
        for _ in range(views):
            deg = rng.uniform(0, 360) if rng.random() < moved else home + rng.normal(0, 6)
            stand = rng.random() < standing
            w = int(rng.uniform(45, 90))
            h = int(w * (rng.uniform(3.4, 4.0) if stand else rng.uniform(1.5, 1.9)))
            m = max(3, int(0.35 * w))
            lt, gain = lighting(rng, deg, deg + rng.uniform(-40, 40))
            bg = wall(deg, h, w + 2 * m, rng)
            img = lk.render(h, w, rng, light=lt, seated=not stand, occl=rng.choice([0.0, 0.0, 0.12]),
                            bg=bg, margin=m)
            v = emb.embed(img, [(m, 0, m + w, h)], gain=gain)[0]
            if v is not None:
                V.append(v)
                who.append(i)
    V, who = np.asarray(V), np.asarray(who)
    S = V @ V.T
    same = who[:, None] == who[None, :]
    iu = np.triu_indices(len(V), 1)
    pos, neg = S[iu][same[iu]], S[iu][~same[iu]]
    np.fill_diagonal(S, -9)
    rank1 = float(np.mean(who[np.argmax(S, 1)] == who))
    iqr = lambda x: (np.percentile(x, 75) - np.percentile(x, 25)) / 1.35
    spread = math.sqrt(0.5 * (iqr(pos) ** 2 + iqr(neg) ** 2)) + 1e-6
    return {"pos": float(np.median(pos)), "pos10": float(np.percentile(pos, 10)),
            "neg": float(np.median(neg)), "neg90": float(np.percentile(neg, 90)),
            "d": float((np.median(pos) - np.median(neg)) / spread), "rank1": rank1}


def selftest():
    import sys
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

    st = separation(ColorEmbedder(), seed=1)
    print(f"      same person: median {st['pos']:.2f} (10th pct {st['pos10']:.2f}); "
          f"different: median {st['neg']:.2f} (90th pct {st['neg90']:.2f}); "
          f"nearest is right {st['rank1']:.0%}")
    check("same person more alike than different people", st["pos"] > st["neg90"])
    check(f"the nearest look is the right one ({st['rank1']:.0%})", st["rank1"] >= 0.85)
    old = separation(ColorEmbedder(layout="fraction", bg_sub=False), seed=1)
    check(f"body proportions + background removal separate people better than the first version "
          f"(d' {st['d']:.2f} vs {old['d']:.2f})", st["d"] > old["d"])

    # the re-ID runner's crop -> network input -> unit vector path, with a stand-in network
    # (onnxruntime's session replaced: no model file needed): per-crop mean colour features
    import types
    seen = []

    class FakeSession:
        def __init__(self, path, providers=None):
            pass

        def get_inputs(self):
            return [types.SimpleNamespace(name="input", shape=["batch", 3, 256, 128])]

        def run(self, out, feed):
            x = feed["input"]
            seen.append(x.shape)
            return [np.concatenate([x.mean((2, 3)), x.std((2, 3)), np.ones((len(x), 1), np.float32)], 1)]
    fake_ort = types.ModuleType("onnxruntime")
    fake_ort.InferenceSession = FakeSession
    fake_ort.get_available_providers = lambda: ["CPUExecutionProvider"]
    real = sys.modules.get("onnxruntime")
    sys.modules["onnxruntime"] = fake_ort
    try:
        reid = OrtReidEmbedder("stand-in.onnx", max_batch=2)
    finally:
        if real is not None:
            sys.modules["onnxruntime"] = real
        else:
            del sys.modules["onnxruntime"]
    rng2 = np.random.default_rng(4)
    img = rng2.integers(0, 255, (640, 640, 3), dtype=np.uint8)
    img[100:400, 100:200] = (200, 30, 40)
    rects = [(100, 100, 200, 400), (300, 120, 380, 330), (10, 10, 14, 20), (100, 100, 200, 400)]
    vs = reid.embed(img, rects)
    check("re-ID runner: crops resized to 256x128 and batched by 2, too small ones skipped, unit vectors",
          seen == [(2, 3, 256, 128), (1, 3, 256, 128)] and vs[2] is None
          and all(abs(float(np.linalg.norm(v)) - 1) < 1e-5 for v in (vs[0], vs[1], vs[3]))
          and float(vs[0] @ vs[3]) > 0.9999 and float(vs[0] @ vs[1]) < 0.99)
    combo = ComboEmbedder(reid)
    cv = combo.embed(img, rects[:2], frame_size=None)
    check("colour + re-ID side by side: one unit vector each", all(abs(float(np.linalg.norm(v)) - 1) < 1e-5 for v in cv)
          and len(cv[0]) == ColorEmbedder().dim + len(vs[0]))

    dets = [{"name": "person", "conf": 0.9, "box": [0.3, 0.2, 0.45, 0.9]},
            {"name": "person", "conf": 0.9, "box": [0.40, 0.25, 0.55, 0.9]},
            {"name": "person", "conf": 0.9, "box": [0.7, 0.2, 0.85, 0.9]},
            {"name": "person", "conf": 0.9, "box": [0.0, 0.2, 0.1, 0.9]}]
    q = quality(dets, (1640, 1232), (640, 640))
    check("quality: overlapping and cut-off boxes are not used", q[0] == 0 and q[1] == 0 and q[2] > 0 and q[3] == 0)
    check("quality: nothing while the deck turns fast", max(quality(dets, (1640, 1232), (640, 640), 90.0)) == 0)
    # boxes from the deck, 2026-12-06: two people seated at the table, each cut at one edge
    # (they count, less), an arm reaching in from the right (as wide as tall), the same arm
    # higher up and cut at the top, and a sliver of someone at the edge
    seated = quality([{"name": "person", "conf": 0.95, "box": [0.0008, 0.214, 0.373, 0.9883]}],
                     (1640, 1232), (640, 640))[0]
    seated_r = quality([{"name": "person", "conf": 0.95, "box": [0.6426, 0.2083, 0.9995, 0.9539]}],
                       (1640, 1232), (640, 640))[0]
    whole = quality([{"name": "person", "conf": 0.95, "box": [0.3, 0.214, 0.67, 0.9883]}],
                    (1640, 1232), (640, 640))[0]
    junk = quality([{"name": "person", "conf": 0.81, "box": [0.8068, 0.6134, 0.9996, 0.8669]},
                    {"name": "person", "conf": 0.92, "box": [0.6172, 0.0052, 0.9994, 0.702]}],
                   (1640, 1232), (640, 640)) + \
        quality([{"name": "person", "conf": 0.9, "box": [0.0, 0.2, 0.1, 0.9]}], (1640, 1232), (640, 640))
    check(f"quality: seated people cut at the edge count, less ({seated:.2f}, {seated_r:.2f} vs {whole:.2f} uncut);"
          f" arms and slivers don't", 0 < seated < whole and 0 < seated_r < whole and max(junk) == 0)

    # the colour bands of a box cut at the edge are laid out on the whole person: the same
    # person cut at the right edge still looks like themself
    rng2 = np.random.default_rng(11)
    lk2 = Look(rng2, shirt=1)
    emb2 = ColorEmbedder()
    pic = np.full((640, 640, 3), 120, np.uint8)
    pw, ph = 160, 256
    person = lk2.render(ph, pw, rng2, sway=False)
    pic[180:180 + ph, 300:300 + pw] = person
    v_whole = emb2.embed(pic, [(300, 180, 300 + pw, 180 + ph)])[0]
    cutpic = pic.copy()
    cutpic[:, 300 + int(0.7 * pw):] = 0      # the picture ends 70 % into the person
    plain = ColorEmbedder(cut_hw=None)
    rect = (300, 180, 300 + int(0.7 * pw), 180 + ph)
    content = (0, 0, 300 + int(0.7 * pw), 640)
    v_cut = emb2.embed_one(cutpic, rect, emb2._balance(pic, None), content=content)
    v_plain = plain.embed_one(cutpic, rect, plain._balance(pic, None), content=content)
    s_cut, s_plain = float(v_whole @ v_cut), float(v_whole @ v_plain)
    check(f"a person cut at the edge looks like themself ({s_cut:.2f}; bands from the visible width: {s_plain:.2f})",
          s_cut >= s_plain - 0.02 and s_cut > 0.8)
    print("all ok" if ok else "FAILED")
    return ok


if __name__ == "__main__":
    import sys
    sys.exit(0 if selftest() else 1)
