"""YOLO object detection on the Jetson GPU with TensorRT (no PyTorch, no OpenCV needed).

The ONNX model is exported on a PC with Ultralytics, e.g.

    yolo export model=yolo26n.pt format=onnx imgsz=640 opset=17

and converted to a TensorRT FP16 engine on the Jetson the first time it is used (a few
minutes; cached next to the .onnx as <name>.<trt version>.fp16.engine).

Input frames come from the receiver's GStreamer pipeline already letterboxed to 640x640 RGB,
so preprocessing here is only a dtype/layout change. Both output layouts are handled:
  - end-to-end models (YOLO26, YOLOv10): (1, N, 6) = x1, y1, x2, y2, score, class
  - classic models (YOLOv8/YOLO11): (1, 4 + classes, anchors), decoded here with NMS
Boxes are returned normalised to the original camera frame (0..1).
"""

import ctypes
import glob
import logging
import os
import threading
import time
from typing import List, NamedTuple, Optional

import numpy as np

log = logging.getLogger("detector")

COCO = ("person bicycle car motorcycle airplane bus train truck boat traffic_light fire_hydrant "
        "stop_sign parking_meter bench bird cat dog horse sheep cow elephant bear zebra giraffe "
        "backpack umbrella handbag tie suitcase frisbee skis snowboard sports_ball kite "
        "baseball_bat baseball_glove skateboard surfboard tennis_racket bottle wine_glass cup "
        "fork knife spoon bowl banana apple sandwich orange broccoli carrot hot_dog pizza donut "
        "cake chair couch potted_plant bed dining_table toilet tv laptop mouse remote keyboard "
        "cell_phone microwave oven toaster sink refrigerator book clock vase scissors teddy_bear "
        "hair_drier toothbrush").split()
COCO = tuple(n.replace("_", " ") for n in COCO)
assert len(COCO) == 80


class Detection(NamedTuple):
    cls: int
    name: str
    conf: float
    box: tuple  # x1, y1, x2, y2, normalised to the original frame


# ---------------------------------------------------------------------------------------
# Minimal CUDA runtime access through ctypes (TensorRT needs device buffers)
# ---------------------------------------------------------------------------------------
class _Cuda:
    H2D, D2H = 1, 2

    def __init__(self):
        candidates = (glob.glob("/usr/local/cuda/lib64/libcudart.so*")
                      + glob.glob("/usr/local/cuda-*/targets/aarch64-linux/lib/libcudart.so*")
                      + ["libcudart.so.12", "libcudart.so"])
        last = None
        for path in candidates:
            try:
                self.lib = ctypes.CDLL(path)
                break
            except OSError as e:
                last = e
        else:
            raise OSError("CUDA runtime (libcudart) not found: %s" % last)
        L = self.lib
        L.cudaMalloc.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_size_t]
        L.cudaFree.argtypes = [ctypes.c_void_p]
        L.cudaMemcpyAsync.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                      ctypes.c_int, ctypes.c_void_p]
        L.cudaStreamCreate.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        L.cudaStreamSynchronize.argtypes = [ctypes.c_void_p]
        L.cudaGetErrorString.restype = ctypes.c_char_p

    def check(self, err: int, what: str) -> None:
        if err != 0:
            raise RuntimeError("%s failed: %s" % (what, self.lib.cudaGetErrorString(err).decode()))

    def malloc(self, nbytes: int) -> int:
        p = ctypes.c_void_p()
        self.check(self.lib.cudaMalloc(ctypes.byref(p), nbytes), "cudaMalloc")
        return p.value

    def stream(self) -> int:
        s = ctypes.c_void_p()
        self.check(self.lib.cudaStreamCreate(ctypes.byref(s)), "cudaStreamCreate")
        return s.value

    def copy(self, dst: int, src: int, nbytes: int, kind: int, stream: int) -> None:
        self.check(self.lib.cudaMemcpyAsync(dst, src, nbytes, kind, stream), "cudaMemcpyAsync")

    def sync(self, stream: int) -> None:
        self.check(self.lib.cudaStreamSynchronize(stream), "cudaStreamSynchronize")


# ---------------------------------------------------------------------------------------
# TensorRT YOLO
# ---------------------------------------------------------------------------------------
class TrtYolo:
    def __init__(self, onnx_path: str, conf: float = 0.35, iou: float = 0.5,
                 names=COCO, fp16: bool = True):
        import tensorrt as trt  # imported here so the receiver runs without TensorRT

        self.trt = trt
        self.conf = conf
        self.iou = iou
        self.names = names
        self.cuda = _Cuda()
        self._logger = trt.Logger(trt.Logger.WARNING)
        engine_path = "%s.trt%s.%s.engine" % (os.path.splitext(onnx_path)[0], trt.__version__,
                                              "fp16" if fp16 else "fp32")
        if os.path.exists(engine_path):
            with open(engine_path, "rb") as f:
                serialized = f.read()
            log.info("loaded TensorRT engine %s", engine_path)
        else:
            serialized = self._build(onnx_path, fp16)
            with open(engine_path, "wb") as f:
                f.write(serialized)
            log.info("saved TensorRT engine %s", engine_path)
        self.engine = trt.Runtime(self._logger).deserialize_cuda_engine(serialized)
        self.context = self.engine.create_execution_context()
        self.stream = self.cuda.stream()

        self.inputs, self.outputs = [], []
        for i in range(self.engine.num_io_tensors):
            name = self.engine.get_tensor_name(i)
            shape = tuple(self.engine.get_tensor_shape(name))
            dtype = np.dtype(trt.nptype(self.engine.get_tensor_dtype(name)))
            host = np.empty(shape, dtype)
            dev = self.cuda.malloc(host.nbytes)
            self.context.set_tensor_address(name, dev)
            io = {"name": name, "shape": shape, "host": host, "dev": dev}
            if self.engine.get_tensor_mode(name) == trt.TensorIOMode.INPUT:
                self.inputs.append(io)
            else:
                self.outputs.append(io)
        shape = self.inputs[0]["shape"]  # (1, 3, H, W)
        self.input_hw = (shape[2], shape[3])
        log.info("model input %s, outputs %s", shape, [o["shape"] for o in self.outputs])

    def _build(self, onnx_path: str, fp16: bool) -> bytes:
        trt = self.trt
        log.info("building TensorRT engine from %s (first run only, takes a few minutes)",
                 onnx_path)
        t0 = time.monotonic()
        builder = trt.Builder(self._logger)
        network = builder.create_network(0)
        parser = trt.OnnxParser(network, self._logger)
        with open(onnx_path, "rb") as f:
            if not parser.parse(f.read()):
                errors = [str(parser.get_error(i)) for i in range(parser.num_errors)]
                raise RuntimeError("ONNX parse failed: %s" % "; ".join(errors))
        config = builder.create_builder_config()
        config.set_memory_pool_limit(trt.MemoryPoolType.WORKSPACE, 1 << 30)
        if fp16 and builder.platform_has_fast_fp16:
            config.set_flag(trt.BuilderFlag.FP16)
        serialized = builder.build_serialized_network(network, config)
        if serialized is None:
            raise RuntimeError("TensorRT engine build failed")
        log.info("engine built in %.0f s", time.monotonic() - t0)
        return bytes(serialized)

    def infer(self, rgb: np.ndarray, frame_w: int, frame_h: int) -> List[Detection]:
        """rgb: HxWx3 uint8, letterboxed (centred, black borders) from a frame_w x frame_h image."""
        inp = self.inputs[0]
        x = np.ascontiguousarray(rgb.transpose(2, 0, 1)[None], dtype=inp["host"].dtype)
        x *= 1.0 / 255.0
        inp["host"][...] = x
        self.cuda.copy(inp["dev"], inp["host"].ctypes.data, inp["host"].nbytes,
                       self.cuda.H2D, self.stream)
        if not self.context.execute_async_v3(self.stream):
            raise RuntimeError("TensorRT execution failed")
        for o in self.outputs:
            self.cuda.copy(o["host"].ctypes.data, o["dev"], o["host"].nbytes,
                           self.cuda.D2H, self.stream)
        self.cuda.sync(self.stream)
        return self._postprocess(self.outputs[0]["host"][0], frame_w, frame_h)

    def _postprocess(self, out: np.ndarray, frame_w: int, frame_h: int) -> List[Detection]:
        out = out.astype(np.float32, copy=False)
        if out.ndim == 2 and out.shape[1] == 6:  # end-to-end: N x (x1 y1 x2 y2 score cls)
            keep = out[:, 4] >= self.conf
            boxes, scores, classes = out[keep, :4], out[keep, 4], out[keep, 5].astype(int)
        else:  # (4 + nc) x anchors, boxes as cx cy w h
            out = out.T
            cls_scores = out[:, 4:]
            classes = cls_scores.argmax(1)
            scores = cls_scores[np.arange(len(out)), classes]
            keep = scores >= self.conf
            cx, cy, w, h = out[keep, :4].T
            boxes = np.stack([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], 1)
            scores, classes = scores[keep], classes[keep]
            idx = _nms_per_class(boxes, scores, classes, self.iou)
            boxes, scores, classes = boxes[idx], scores[idx], classes[idx]
        # undo the letterbox
        ih, iw = self.input_hw
        scale = min(iw / frame_w, ih / frame_h)
        pad_x, pad_y = (iw - frame_w * scale) / 2, (ih - frame_h * scale) / 2
        dets = []
        for (x1, y1, x2, y2), s, c in zip(boxes, scores, classes):
            nx1 = min(max((x1 - pad_x) / scale / frame_w, 0.0), 1.0)
            ny1 = min(max((y1 - pad_y) / scale / frame_h, 0.0), 1.0)
            nx2 = min(max((x2 - pad_x) / scale / frame_w, 0.0), 1.0)
            ny2 = min(max((y2 - pad_y) / scale / frame_h, 0.0), 1.0)
            name = self.names[c] if 0 <= c < len(self.names) else str(c)
            dets.append(Detection(int(c), name, round(float(s), 3),
                                  (round(nx1, 4), round(ny1, 4), round(nx2, 4), round(ny2, 4))))
        dets.sort(key=lambda d: -d.conf)
        return dets


def _nms_per_class(boxes, scores, classes, iou_thr, max_det=300):
    if len(boxes) == 0:
        return np.zeros(0, dtype=int)
    offset = classes[:, None] * 4096.0  # separate classes so they never suppress each other
    b = boxes + offset
    x1, y1, x2, y2 = b.T
    areas = (x2 - x1) * (y2 - y1)
    order = scores.argsort()[::-1]
    keep = []
    while order.size and len(keep) < max_det:
        i = order[0]
        keep.append(i)
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        inter = np.clip(xx2 - xx1, 0, None) * np.clip(yy2 - yy1, 0, None)
        iou = inter / (areas[i] + areas[order[1:]] - inter + 1e-9)
        order = order[1:][iou <= iou_thr]
    return np.array(keep, dtype=int)


# ---------------------------------------------------------------------------------------
# Small people: too far away to matter, dropped before anything else sees them
# ---------------------------------------------------------------------------------------
MIN_PERSON_H = 0.25   # a person box must be at least this share of the picture's height


def drop_small_people(dets, min_h=MIN_PERSON_H):
    """Person boxes shorter than min_h of the picture's height (boxes normalised 0..1) are
    left out: people across the room, on a screen or in a poster. Applied to every detection
    result, so the page, the sound overlay (which box is talking, the speech filter's target)
    and the people service (tracking, identities, per-person Whisper streams) never see them.
    Other classes are kept. Takes Detection tuples or dicts; min_h 0 keeps everything."""
    if not min_h:
        return list(dets)
    out = []
    for d in dets:
        name, box = (d.get("name"), d.get("box")) if isinstance(d, dict) else (d.name, d.box)
        if name != "person" or box[3] - box[1] >= min_h:
            out.append(d)
    return out


# ---------------------------------------------------------------------------------------
# Background worker: always runs on the newest frame, never queues
# ---------------------------------------------------------------------------------------
class DetectorWorker:
    def __init__(self, model: TrtYolo, on_result, max_fps: float = 0.0,
                 min_person_h: float = MIN_PERSON_H):
        self.model = model
        self.max_fps = max_fps            # 0 = as fast as frames come (and the GPU allows)
        self.min_person_h = min_person_h  # drop_small_people: 0 = keep every person box
        self.on_result = on_result
        # more consumers of each result: fn(rgb, dets, info) with the letterboxed RGB picture
        # the boxes came from (software/tracking/people_service.py). Called on this thread:
        # keep them quick (hand the frame to your own thread).
        self.listeners = []
        self._frame = None
        self._cond = threading.Condition()
        self.frame_size = (1640, 1232)

    def submit(self, rgb: np.ndarray, info) -> None:
        with self._cond:
            self._frame = (rgb, info)
            self._cond.notify()

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True, name="detector").start()

    def _run(self) -> None:
        while True:
            with self._cond:
                self._cond.wait_for(lambda: self._frame is not None)
                rgb, info = self._frame
                self._frame = None
            t0 = time.monotonic()
            try:
                dets = self.model.infer(rgb, *self.frame_size)
            except Exception:
                log.exception("inference failed")
                time.sleep(1)
                continue
            dets = drop_small_people(dets, self.min_person_h)
            self.on_result(dets, info, (time.monotonic() - t0) * 1000)
            for fn in self.listeners:
                try:
                    fn(rgb, dets, info)
                except Exception:
                    log.exception("detector listener failed")
            if self.max_fps > 0:          # leave the GPU to Whisper in between
                time.sleep(max(0.0, t0 + 1.0 / self.max_fps - time.monotonic()))
