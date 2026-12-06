#!/usr/bin/env python3
"""Run the camera page (jetson/camera_receiver.py PAGE) on a laptop, with made-up data.

For working on the page's look without the Jetson, the Pi or GStreamer:

    python software/comms/page_preview.py          # http://127.0.0.1:8090/  (?bench for Bench)

The real request handler from camera_receiver.py serves the page; only what feeds it is
fake: a drawn camera picture with two people walking, their YOLO boxes, a sound heatmap
on the one talking, Whisper partials and finals in German and English, and the settings
(the real live_settings.py, with a fake transcriber behind it). The page HTML is read
again from camera_receiver.py on every load, so an edit shows with a browser reload.

    python software/comms/page_preview.py --people  # + names (the real software/tracking
                                                    #   people service on the drawn picture),
                                                    #   and a third person who walks out of
                                                    #   the picture and back
"""

import argparse
import base64
import io
import json
import math
import os
import random
import re
import sys
import tempfile
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
JETSON = os.path.join(HERE, "jetson")
sys.path[:0] = [JETSON, HERE]

# camera_receiver imports GStreamer at the top; the web page needs none of it
gi = types.ModuleType("gi")
gi.require_version = lambda *a: None
gi.repository = types.ModuleType("gi.repository")
gi.repository.Gst = gi.repository.GstVideo = types.SimpleNamespace()
sys.modules["gi"], sys.modules["gi.repository"] = gi, gi.repository

import camera_receiver as CR   # noqa: E402
import live_settings as LS     # noqa: E402
from detector import drop_small_people   # noqa: E402

SRC = os.path.join(JETSON, "camera_receiver.py")
W, H = 1280, 960
YAW, HALF_FOV = 270.0, 48.0          # sound_overlay's camera: fov [318, 222], + = right


def load_page():
    with open(SRC, encoding="utf-8") as f:
        m = re.search(r'^PAGE = r"""(.*?)"""', f.read(), re.S | re.M)
    return m.group(1) if m else CR.PAGE


def u_to_deg(u):
    """Picture column (0..1) to deck bearing, as cols_deg gives it."""
    return (YAW - (-HALF_FOV + 2 * HALF_FOV * u)) % 360


# ---------------------------------------------------------------------------------------
# The scene: two people, one talking at a time
# ---------------------------------------------------------------------------------------
class Scene:
    def __init__(self):
        self.t0 = time.monotonic()
        self.third = False               # --people: someone who walks out of the picture and back

    def people(self):
        t = time.monotonic() - self.t0
        a = 0.30 + 0.08 * math.sin(t / 7)
        b = 0.70 + 0.06 * math.sin(t / 5 + 1)
        out = [(a, 0.42, 0.95), (b, 0.40, 0.88)]      # centre u, top v, bottom v
        if self.third:
            out.append((0.52 + 0.75 * (0.5 - 0.5 * math.cos(2 * math.pi * t / 40)), 0.47, 0.97))
        return out

    def talker(self):
        """Index of who talks now (None in the pauses), switching every 9 s."""
        t = (time.monotonic() - self.t0) % 18
        if t % 9 > 7.5:
            return None
        return 0 if t < 9 else 1


SCENE = Scene()


def _backdrop():
    y = np.linspace(0, 1, H)[:, None]
    x = np.linspace(0, 1, W)[None, :]
    wall = 52 + 20 * (1 - y) + 8 * np.cos(x * 3)
    img = np.stack([wall * 1.0, wall * 0.96, wall * 0.9], -1)
    img[int(H * 0.72):] = [38, 33, 30]                 # floor
    img[int(H * 0.12):int(H * 0.5), int(W * 0.42):int(W * 0.58)] = [120, 140, 160]   # window
    img += np.random.default_rng(1).normal(0, 3, img.shape)
    return np.clip(img, 0, 255).astype(np.uint8)


BACK = Image.fromarray(_backdrop())


class FakeRx:
    """What CameraReceiver gives the page: JPEG frames, detections, link stats."""

    def __init__(self, fps=12, people=None):
        self.fps = fps
        self.people = people             # software/tracking/people_service.PeopleService (--people)
        self._jid = 0
        self._jpeg = None
        self._did = 0
        self._det = None
        self._cond = threading.Condition()
        threading.Thread(target=self._run, daemon=True).start()

    def _frame(self):
        im = BACK.copy()
        g = ImageDraw.Draw(im)
        boxes = []
        for i, (u, top, bot) in enumerate(SCENE.people()):
            cx, ty, by = u * W, top * H, bot * H
            hw = (by - ty) * 0.2
            g.ellipse([cx - hw * 0.55, ty, cx + hw * 0.55, ty + hw * 1.25], fill=(196, 160, 132))
            g.ellipse([cx - hw * 0.55, ty, cx + hw * 0.55, ty + hw * 0.5], fill=[(40, 30, 25), (150, 110, 60), (25, 25, 25)][i])
            g.rounded_rectangle([cx - hw, ty + hw * 1.3, cx + hw, by], radius=int(hw * 0.5),
                                fill=[(70, 92, 130), (130, 70, 60), (60, 140, 80)][i])
            if (cx + hw * 1.15) / W > 0.97:
                continue                 # (mostly) out of the picture: YOLO doesn't see them
            boxes.append({"cls": 0, "name": "person", "conf": round(0.86 + 0.05 * math.sin(time.time() + i), 2),
                          "box": [round((cx - hw * 1.15) / W, 4), round((ty - 8) / H, 4),
                                  round((cx + hw * 1.15) / W, 4), round(min(by + 6, H) / H, 4)]})
        boxes.append({"cls": 56, "name": "chair", "conf": 0.61,
                      "box": [0.05, 0.62, 0.17, 0.92]})
        g.rectangle([0.05 * W, 0.62 * H, 0.17 * W, 0.92 * H], outline=(90, 80, 70), width=6)
        boxes = drop_small_people(boxes)  # as the receiver's DetectorWorker does
        buf = io.BytesIO()
        im.filter(ImageFilter.GaussianBlur(0.6)).save(buf, "JPEG", quality=78)
        return buf.getvalue(), boxes

    def _run(self):
        while True:
            data, boxes = self._frame()
            with self._cond:
                self._jpeg, self._jid = data, self._jid + 1
                self._det = {"seq": self._jid, "pi_ns": time.time_ns(), "capture_to_result_ms": 61.0,
                             "infer_ms": 14.2, "frame": [1640, 1232], "detections": boxes}
                self._did += 1
                self._cond.notify_all()
            if self.people is not None:
                # what the detector's listeners get: the frame letterboxed to 640x640, its boxes
                info = types.SimpleNamespace(seq=self._jid, jetson_ns=time.monotonic_ns())
                im = Image.open(io.BytesIO(data)).convert("RGB").resize((640, 481))
                rgb = np.zeros((640, 640, 3), np.uint8)
                rgb[80:561] = np.asarray(im)
                self.people.on_jpeg(data, info)
                self.people.on_frame(rgb, [b for b in boxes if b["name"] == "person"], info, (1640, 1232))
            time.sleep(1 / self.fps)

    def wait_jpeg(self, last_id, timeout=2.0):
        with self._cond:
            self._cond.wait_for(lambda: self._jid != last_id, timeout)
            return self._jid, self._jpeg

    def latest_detections(self):
        return self._det

    def wait_detections(self, last_id, timeout=2.0):
        with self._cond:
            self._cond.wait_for(lambda: self._did != last_id, timeout)
            return self._did, self._det

    def send_control(self, cmd):
        return True

    def stats(self):
        return {"pi_connected": True, "pi_address": "192.168.55.100", "connected_for_s": 812.4,
                "receive_fps": float(self.fps), "receive_mbps": 3.1, "decode_fps": float(self.fps),
                "frames_received": self._jid, "frames_lost_in_transit": 0,
                "frames_skipped_decoder_behind": 0, "rtt_ms": 4.8, "clock_offset_ms": 0.21,
                "capture_to_jetson_ms": 38.5, "h264_viewers": 0, "detector": "on",
                "detect_fps": 10.0, "infer_ms": 14.2,
                "pi_hello": {"hostname": "kit-pi"},
                "pi_status": {"dropped": 0, "cpu_temp_c": 51.2, "throttled": "0x0",
                              "settings": {"width": 1640, "height": 1232, "fps": 30}}}


# ---------------------------------------------------------------------------------------
# Sound: what sound_overlay.SoundOverlay.snapshot() sends
# ---------------------------------------------------------------------------------------
class FakeSound:
    GW, GH = 64, 48

    def __init__(self):
        self.speech_filter = {"enabled": False, "deg": None, "half": 25}
        self._hits = []

    def bearing_now(self, deg, t_ns):
        return None if deg is None else round(float(deg) % 360, 1)

    def snapshot(self):
        now = time.monotonic()
        people, who = SCENE.people(), SCENE.talker()
        xs = (np.arange(self.GW) + 0.5) / self.GW
        ys = (np.arange(self.GH) + 0.5) / self.GH
        heat = np.zeros((self.GH, self.GW), np.float32)
        ring = np.full(360, 0.05, np.float32)
        az = np.arange(360)
        jitter = 0.6 + 0.4 * abs(math.sin(now * 5))
        for i, (u, top, bot) in enumerate(people):
            amp = (1.0 * jitter if i == who else 0.12)
            v = top + (bot - top) * 0.2
            heat += amp * np.exp(-((xs[None, :] - u) ** 2 / 0.004 + (ys[:, None] - v) ** 2 / 0.02))
            d = (az - u_to_deg(u) + 180) % 360 - 180
            ring += amp * np.exp(-0.5 * (d / 9) ** 2)
        ring += 0.25 * np.exp(-0.5 * (((az - 110 + 180) % 360 - 180) / 14) ** 2)   # a ghost behind
        ref = max(1.0, float(heat.max()))
        b = lambda x: base64.b64encode(np.clip(x / ref * 255, 0, 255).astype(np.uint8).tobytes()).decode()
        if who is not None and random.random() < 0.04:
            u = people[who][0]
            self._hits.append({"t": now, "u": u, "v": 0.5, "deg": round(u_to_deg(u), 1)})
        self._hits = [h for h in self._hits if now - h["t"] < 60][-20:]
        peak = int(np.argmax(ring))
        if self.speech_filter["enabled"]:
            self.speech_filter["deg"] = peak
        return {"connected": True, "age_s": 0.03, "source": "udp:5900", "lag_ms": 72,
                "act": None, "messages": 0,
                "w": self.GW, "h": self.GH, "map": b(heat), "ring": b(ring),
                "fov": [YAW + HALF_FOV, YAW - HALF_FOV], "flipped": False, "yaw": YAW,
                "hits": [{"u": h["u"], "v": h["v"], "deg": h["deg"], "age": round(now - h["t"], 2)}
                         for h in self._hits],
                "level": round(float(ring.max()), 2), "peak_deg": peak if who is not None else None,
                "sources": [{"deg": peak, "rel": 1.0}] if who is not None else [],
                "cols_deg": [round(u_to_deg(u), 2) for u in xs],
                "speech_filter": dict(self.speech_filter), "deck": None,
                "follow_ring": b(ring), "follow_level": 0.8}


class FakeFlink:
    def __init__(self, sound):
        self.sound = sound

    @property
    def enabled(self):
        return self.sound.speech_filter["enabled"]

    @enabled.setter
    def enabled(self, on):
        self.sound.speech_filter["enabled"] = on


# ---------------------------------------------------------------------------------------
# A fake transcriber.py: /events (SSE), /raw.json, /stats.json, /config, /control
# ---------------------------------------------------------------------------------------
LINES = {
    0: ["Hallo zusammen, willkommen bei unserem Projekt.",
        "Das Gerät hört, aus welcher Richtung gesprochen wird.",
        "Die Kamera dreht sich dann zur sprechenden Person."],
    1: ["Hi, I'm testing the acoustic camera.",
        "The speech bubble should follow whoever is talking.",
        "Three microphones are enough to find the direction."],
}


class FakeWhisper:
    def __init__(self):
        self.subs = []
        self.raw = []
        self.lock = threading.Lock()
        self.speaking = False
        threading.Thread(target=self._run, daemon=True).start()

    def _emit(self, ev):
        line = ("data: " + json.dumps(ev, ensure_ascii=False) + "\n\n").encode()
        with self.lock:
            subs = list(self.subs)
        for q in subs:
            q.append(line)

    def _run(self):
        n, k = 0, {0: 0, 1: 0}
        while True:
            who = SCENE.talker()
            if who is None:
                self.speaking = False
                time.sleep(0.3)
                continue
            self.speaking = True
            text = LINES[who][k[who] % len(LINES[who])]
            k[who] += 1
            n += 1
            utt = "u%d" % n
            deg = round(u_to_deg(SCENE.people()[who][0]), 1)
            words = text.split()
            base = {"source": "tcp:5701", "utt": utt, "deg": deg, "language": "de" if who == 0 else "en"}
            for i in range(2, len(words), 2):
                time.sleep(0.45)
                self._emit(dict(base, type="partial", text=" ".join(words[:i]),
                                t_end_ns=time.monotonic_ns(), infer_ms=180, audio_s=i * 0.3))
            time.sleep(0.6)
            fin = dict(base, type="final", text=text, t_end_ns=time.monotonic_ns(),
                       infer_ms=420, audio_s=len(words) * 0.3)
            self._emit(fin)
            raw = {"type": "raw", "kind": "final", "source": "tcp:5701", "utt": utt,
                   "wall_time": time.time(), "audio_s": fin["audio_s"], "infer_ms": 420,
                   "peak_dbfs": -18.5, "language": base["language"],
                   "segments": [{"text": text, "kept": True, "no_speech_prob": 0.02,
                                 "avg_logprob": -0.21}]}
            if n % 4 == 0:
                raw2 = dict(raw, utt=utt + "x", kind="vad_drop", segments=[], why="too short")
                self.raw.append(raw2)
                self._emit(raw2)
            self.raw.append(raw)
            self.raw = self.raw[-50:]
            self._emit(raw)
            time.sleep(1.2)

    def handler(self):
        fw = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _json(self, obj):
                body = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/events":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    q = []
                    with fw.lock:
                        fw.subs.append(q)
                    try:
                        while True:
                            while q:
                                self.wfile.write(q.pop(0))
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                            time.sleep(0.1)
                    except OSError:
                        pass
                    finally:
                        with fw.lock:     # by identity: list.remove() would take any equal (empty) queue,
                            fw.subs[:] = [x for x in fw.subs if x is not q]   # e.g. the people service's
                    self.close_connection = True
                elif self.path == "/raw.json":
                    self._json(fw.raw)
                elif self.path == "/stats.json":
                    lvl = -32 + 6 * math.sin(time.time() * 3) if fw.speaking else -64 + 2 * math.sin(time.time())
                    self._json({"level_db": round(lvl, 1), "threshold_db": -52.0, "speaking": fw.speaking})
                elif self.path == "/config":
                    self._json({"language": "de"})
                else:
                    self.send_error(404)

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self._json({"ok": True})

        return H


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--people", action="store_true",
                    help="names on the boxes: the real people service (software/tracking) on the drawn picture")
    args = ap.parse_args()

    whisper = FakeWhisper()
    wsrv = ThreadingHTTPServer(("127.0.0.1", 0), whisper.handler())
    wsrv.daemon_threads = True
    threading.Thread(target=wsrv.serve_forever, daemon=True).start()
    wurl = "http://127.0.0.1:%d" % wsrv.server_address[1]

    people = None
    if args.people:
        sys.path.insert(0, os.path.join(HERE, "..", "tracking"))
        import people_service as PS
        SCENE.third = True

        class Overlay:                   # what the people service reads from SoundOverlay
            cam, camera_cfg = None, None
            aspect_fn = staticmethod(lambda: 4 / 3)
            rotation_fn = staticmethod(lambda: 180)    # the board is mounted upside down, the Pi turns it
            _lock, _angles = threading.Lock(), []

            def _deck_at(self, t_ns):
                return ("preview", 0.0)

            def sources(self):
                who = SCENE.talker()
                return [] if who is None else [(u_to_deg(SCENE.people()[who][0]), 1.0)]
        people = PS.PeopleService(Overlay(), speech_url=wurl + "/events",
                                  rec_dir=os.path.join(tempfile.gettempdir(), "kit2026_preview_rec"))
        people.start()
    rx, sound = FakeRx(people=people), FakeSound()
    flink = FakeFlink(sound)
    settings = LS.LiveSettings(os.path.join(tempfile.gettempdir(), "kit2026_preview_settings.json"),
                               whisper_url=wurl)
    Base = CR.make_http_handler(rx, sound, speech_url=wurl + "/events", speech_source="tcp:5701",
                                flink=flink, settings=settings, people=people)

    class Handler(Base):
        def do_GET(self):
            if self.path.split("?")[0] in ("/", "/debug"):
                CR.PAGE = load_page()            # edits to camera_receiver.py show on reload
            super().do_GET()

    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    srv.daemon_threads = True
    print("camera page preview: http://127.0.0.1:%d/  (Bench: ?bench)" % args.port, flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
