#!/usr/bin/env python3
"""Jetson side: accept the Pi's camera stream (protocol.py), decode it, and share it.

    python3 camera_receiver.py

Ports (all interfaces, so both the hotspot 10.42.0.1 and the USB link 192.168.55.1):
    5600  Pi connects here (KIT2026 protocol)
    8080  browser view:  http://192.168.55.1:8080/   (MJPEG, stats, snapshot, control)
    8554  raw H.264 relay, full quality, no re-encode:
          ffplay -fflags nobuffer -flags low_delay -framedrop -f h264 tcp://192.168.55.1:8554
    5900  (udp) sound maps from tools/doa_live.py --map-to, drawn as a heatmap over the
          picture (sound_overlay.py)

For processing code on the Jetson, import this module and use CameraReceiver directly:

    rx = CameraReceiver(decode_bgr=True); rx.start()
    frame, info = rx.wait_frame()   # numpy BGR image + FrameInfo (Pi/Jetson timestamps)

Needs only what JetPack ships: python3-gi + GStreamer (h264parse, avdec_h264, jpegenc), numpy.
"""

import argparse
import json
import logging
import math
import os
import queue
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import NamedTuple, Optional

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gst, GstVideo  # noqa: E402

try:
    import numpy as np
except ImportError:  # BGR frames need numpy; the relay and the web view don't
    np = None

try:
    import protocol as P
except ImportError:  # running from the repo checkout: protocol.py is one level up
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    import protocol as P

log = logging.getLogger("camera_receiver")
FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
# meeting transcripts of software/voice (--out-dir default: ~/kit2026/meetings, next to this file)
MEETINGS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "meetings")
MEETING_RE = re.compile(r"meeting_\d{8}_\d{6}")


def meeting_html(name, rows, md_tail=""):
    """A transcript to read in the browser: time, speaker (one colour each), text."""
    from html import escape as esc
    cols = ["#ff8a00", "#4fc3f7", "#aed581", "#f06292", "#ffd54f", "#9575cd", "#4db6ac", "#e57373"]
    who = {}
    items = []
    for r in rows:
        sp = str(r.get("speaker") or "?")
        c = who.setdefault(sp, cols[len(who) % len(cols)])
        t = time.strftime("%H:%M:%S", time.localtime(r["t"])) if isinstance(r.get("t"), (int, float)) else ""
        items.append('<li><time>%s</time><b style="color:%s">%s</b><span>%s</span></li>'
                     % (t, c, esc(sp), esc(str(r.get("text") or ""))))
    day = "%s-%s-%s %s:%s" % (name[8:12], name[12:14], name[14:16], name[17:19], name[19:21])
    return ("""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Meeting %s</title>
<style>body{font:16px/1.5 system-ui,sans-serif;margin:0 auto;padding:28px 20px;max-width:860px;background:#111;color:#eee}
h1{font-size:22px;margin:0 0 4px}p.m{color:#999;margin:0 0 20px;font-size:14px}a{color:#ff8a00}
ul{list-style:none;padding:0;margin:0}li{display:grid;grid-template-columns:76px 130px 1fr;gap:10px;padding:8px 0;border-top:1px solid #2a2a2a}
time{color:#888;font:13px/1.9 ui-monospace,monospace}b{font-weight:600;overflow-wrap:anywhere}
@media(max-width:600px){li{grid-template-columns:1fr}}@media print{body{background:#fff;color:#000}a{display:none}}</style></head>
<body><h1>Meeting %s</h1><p class="m">%d lines · %d speakers: %s · <a href="%s.md?download=1">Download .md</a> ·
<a href="%s.jsonl?download=1">.jsonl</a> · <a href="javascript:print()">Print</a></p><ul>%s</ul>
<p class="m" style="margin-top:20px">%s</p></body></html>"""
            % (day, day, len(rows), len(who), esc(", ".join(who)) or "nobody", name, name,
               "".join(items) or '<li><span>Nothing was said.</span></li>', esc(md_tail))).encode()


class FrameInfo(NamedTuple):
    seq: int               # Pi's VIDEO sequence number
    pi_ns: int             # capture time on the Pi's monotonic clock
    jetson_ns: Optional[int]  # the same instant on the Jetson's monotonic clock (None until synced)
    received_ns: int       # Jetson monotonic time the frame arrived
    keyframe: bool


# ---------------------------------------------------------------------------------------
# Decoder: appsrc (H.264 AUs) -> avdec_h264 -> tee -> BGR appsink / JPEG appsink
# ---------------------------------------------------------------------------------------
class Decoder:
    def __init__(self, width: int, height: int, jpeg_width: int, jpeg_quality: int,
                 decode_bgr: bool, on_bgr, on_jpeg, det_size: int = 0, on_det=None,
                 max_backlog: int = 4):
        jw = min(jpeg_width, width) // 2 * 2
        jh = max(2, round(height * jw / width) // 2 * 2)
        branches = [
            "t. ! queue leaky=downstream max-size-buffers=2 ! videoscale ! "
            "video/x-raw,width=%d,height=%d ! jpegenc quality=%d ! "
            "appsink name=jpeg emit-signals=true max-buffers=1 drop=true sync=false" % (
                jw, jh, jpeg_quality)]
        if decode_bgr:
            branches.append(
                "t. ! queue leaky=downstream max-size-buffers=2 ! videoconvert n-threads=2 ! "
                "video/x-raw,format=BGR ! "
                "appsink name=bgr emit-signals=true max-buffers=1 drop=true sync=false")
        if det_size:  # letterboxed square RGB for the detector (black borders, centred)
            branches.append(
                "t. ! queue leaky=downstream max-size-buffers=1 ! videoscale add-borders=true ! "
                "video/x-raw,width=%d,height=%d,pixel-aspect-ratio=1/1 ! videoconvert ! "
                "video/x-raw,format=RGB ! "
                "appsink name=det emit-signals=true max-buffers=1 drop=true sync=false" % (
                    det_size, det_size))
        desc = ("appsrc name=src is-live=true format=time do-timestamp=false "
                "caps=video/x-h264,stream-format=byte-stream,alignment=au ! "
                "h264parse ! avdec_h264 name=dec ! tee name=t " + " ".join(branches))
        self.pipeline = Gst.parse_launch(desc)
        dec = self.pipeline.get_by_name("dec")
        for prop, value in (("thread-type", "slice"), ("max-threads", 4)):
            try:  # frame threading adds frames of latency; slice threading doesn't
                dec.set_property(prop, value)
            except TypeError:
                pass
        self.src = self.pipeline.get_by_name("src")
        self._infos = {}
        self.info_near = self.info_miss = 0   # _info: found by a nearby stamp / not found
        self._info_logged = -1e9
        self._on_bgr = on_bgr
        self._on_jpeg = on_jpeg
        self.pipeline.get_by_name("jpeg").connect("new-sample", self._jpeg_sample)
        if decode_bgr:
            self.pipeline.get_by_name("bgr").connect("new-sample", self._bgr_sample)
        self._on_det = on_det
        if det_size:
            self.pipeline.get_by_name("det").connect("new-sample", self._det_sample)
        self._base_pts = None
        # The decoder (avdec_h264, on the CPU) takes frames from appsrc's queue. When the
        # Jetson's CPU is short, it falls behind and the queue, unbounded, grows: the picture
        # lagged a whole second once. With more than max_backlog frames waiting, new frames
        # are dropped until a keyframe (every 0.5 s from the Pi) arrives with the queue short
        # again: the decoder only ever sees a valid stream (dropping single frames would smear
        # the picture until the next keyframe), and the lag can't build up.
        self.max_backlog = max_backlog
        self._skipping = False
        self.dropped = 0
        self._stop = threading.Event()
        self.pipeline.set_state(Gst.State.PLAYING)
        threading.Thread(target=self._watch_bus, daemon=True).start()

    def push(self, au: bytes, info: FrameInfo) -> bool:
        """Hand one access unit to the decoder; False if it was dropped (see max_backlog)."""
        if self.max_backlog > 0:
            backlog = self.src.get_property("current-level-buffers")
            if backlog > self.max_backlog or (self._skipping and not info.keyframe):
                if not self._skipping:
                    log.warning("decoder %d frames behind (CPU busy?): skipping to the next "
                                "keyframe", backlog)
                self._skipping = True
                self.dropped += 1
                return False
            self._skipping = False
        if self._base_pts is None:
            self._base_pts = info.pi_ns
        pts = max(0, info.pi_ns - self._base_pts)
        self._infos[pts] = info
        if len(self._infos) > 120:
            for k in sorted(self._infos)[:-60]:
                del self._infos[k]
        buf = Gst.Buffer.new_wrapped(au)
        buf.pts = buf.dts = pts
        self.src.emit("push-buffer", buf)
        return True

    def _info(self, buf) -> Optional[FrameInfo]:
        """The FrameInfo pushed with this frame. On the deck (2026-12-06) about 1 detection
        frame in 9 came back from the decoder with a time stamp that wasn't one we pushed,
        so it had no frame number and no capture time: the people service then paired its
        boxes with the deck angle of when the result arrived, and the page couldn't find the
        service's names for that frame. A stamp within 15 ms of a pushed one (frames are
        33 ms apart) is taken as that frame."""
        pts = buf.pts
        info = self._infos.get(pts)
        if info is not None:
            return info
        items = list(self._infos.items())      # push() changes the dict from another thread
        if not items:
            return None
        k, info = min(items, key=lambda kv: abs(kv[0] - pts))
        d = abs(k - pts)
        if d <= 15_000_000:
            self.info_near += 1
            return info
        self.info_miss += 1
        now = time.monotonic()
        if now - self._info_logged > 60:
            self._info_logged = now
            log.info("decoder frame without info: pts %d, nearest pushed %+.1f ms "
                     "(%d near, %d missed so far)", pts, (k - pts) / 1e6, self.info_near, self.info_miss)
        return None

    def _jpeg_sample(self, sink):
        sample = sink.emit("pull-sample")
        buf = sample.get_buffer()
        ok, m = buf.map(Gst.MapFlags.READ)
        if ok:
            try:
                self._on_jpeg(bytes(m.data), self._info(buf))
            finally:
                buf.unmap(m)
        return Gst.FlowReturn.OK

    def _bgr_sample(self, sink):
        return self._image_sample(sink, self._on_bgr)

    def _det_sample(self, sink):
        return self._image_sample(sink, self._on_det)

    def _image_sample(self, sink, callback):
        """Packed 3-channel frame (BGR or RGB) -> numpy HxWx3 -> callback(img, FrameInfo)."""
        sample = sink.emit("pull-sample")
        buf = sample.get_buffer()
        vinfo = GstVideo.VideoInfo.new_from_caps(sample.get_caps())
        ok, m = buf.map(Gst.MapFlags.READ)
        if ok:
            try:
                w, h, stride = vinfo.width, vinfo.height, vinfo.stride[0]
                img = np.frombuffer(m.data, np.uint8, count=stride * h).reshape(h, stride)
                img = img[:, :w * 3].reshape(h, w, 3).copy()
            finally:
                buf.unmap(m)
            callback(img, self._info(buf))
        return Gst.FlowReturn.OK

    def _watch_bus(self) -> None:
        bus = self.pipeline.get_bus()
        while not self._stop.is_set():
            msg = bus.timed_pop_filtered(
                200 * Gst.MSECOND, Gst.MessageType.ERROR | Gst.MessageType.WARNING)
            if msg is None:
                continue
            if msg.type == Gst.MessageType.ERROR:
                err, dbg = msg.parse_error()
                log.error("gstreamer: %s (%s)", err.message, dbg)
            else:
                warn, dbg = msg.parse_warning()
                log.warning("gstreamer: %s", warn.message)

    def close(self) -> None:
        self._stop.set()
        self.pipeline.set_state(Gst.State.NULL)


# ---------------------------------------------------------------------------------------
# Raw H.264 relay to laptops (each client starts at the next keyframe)
# ---------------------------------------------------------------------------------------
class H264Relay:
    def __init__(self, port: int):
        self.port = port
        self._clients = []
        self._lock = threading.Lock()

    def start(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", self.port))
        srv.listen(4)
        threading.Thread(target=self._accept, args=(srv,), daemon=True).start()

    def _accept(self, srv) -> None:
        while True:
            sock, addr = srv.accept()
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            client = {"sock": sock, "q": queue.Queue(maxsize=30), "wait_key": True, "addr": addr}
            with self._lock:
                self._clients.append(client)
            log.info("h264 relay: %s:%d connected", *addr)
            threading.Thread(target=self._writer, args=(client,), daemon=True).start()

    def _writer(self, client) -> None:
        try:
            while True:
                data = client["q"].get()
                if data is None:
                    break
                client["sock"].sendall(data)
        except OSError:
            pass
        finally:
            with self._lock:
                if client in self._clients:
                    self._clients.remove(client)
            client["sock"].close()
            log.info("h264 relay: %s:%d disconnected", *client["addr"])

    def push(self, au: bytes, key: bool) -> None:
        with self._lock:
            clients = list(self._clients)
        for c in clients:
            if c["wait_key"] and not key:
                continue
            c["wait_key"] = False
            try:
                c["q"].put_nowait(au)
            except queue.Full:  # slow viewer: drop and resync at the next keyframe
                while not c["q"].empty():
                    try:
                        c["q"].get_nowait()
                    except queue.Empty:
                        break
                c["wait_key"] = True

    @property
    def client_count(self) -> int:
        with self._lock:
            return len(self._clients)


# ---------------------------------------------------------------------------------------
# The receiver: Pi connection, clock sync, stats, decoded frames
# ---------------------------------------------------------------------------------------
class CameraReceiver:
    def __init__(self, port: int = P.DEFAULT_PORT, decode_bgr: bool = True,
                 jpeg_width: int = 1280, jpeg_quality: int = 80, relay: Optional[H264Relay] = None,
                 max_backlog: int = 4):
        self.port = port
        self.max_backlog = max_backlog
        self.decode_bgr = decode_bgr and np is not None
        self.jpeg_width = jpeg_width
        self.jpeg_quality = jpeg_quality
        self.relay = relay
        self.clock = P.ClockSync()
        self.rx_rate = P.RateMeter()
        self.decode_rate = P.RateMeter()
        self.pi_hello = {}
        self.pi_status = {}
        self.frames_received = 0
        self.frames_lost = 0
        self.frames_skipped = 0       # dropped before the decoder because it fell behind
        self.connected_since = None
        self.pi_addr = None
        self._conn = None
        self._session = 0
        self._lock = threading.Lock()
        self._jpeg = (None, None)
        self._jpeg_cond = threading.Condition()
        self._jpeg_id = 0
        self._bgr = (None, None)
        self._bgr_cond = threading.Condition()
        self._latency_ms = None
        self._callbacks = []
        self.jpeg_listeners = []      # fn(jpeg bytes, FrameInfo) per encoded frame (people recording)
        self.detector = None          # detector.DetectorWorker, set by attach_detector()
        self.det_size = 0
        self.det_rate = P.RateMeter()
        self._det = None
        self._det_id = 0
        self._det_cond = threading.Condition()
        self._infer_ms = None
        self.det_time = 0.0

    # -- public API for processing code -----------------------------------------------
    def add_frame_callback(self, fn) -> None:
        """fn(bgr_image, FrameInfo), called from the decoder thread for every decoded frame."""
        self._callbacks.append(fn)

    def latest_frame(self):
        """(BGR numpy image, FrameInfo) of the newest decoded frame, or (None, None)."""
        with self._bgr_cond:
            return self._bgr

    def wait_frame(self, timeout: float = 5.0):
        with self._bgr_cond:
            old = self._bgr[1]
            self._bgr_cond.wait_for(lambda: self._bgr[1] is not old, timeout)
            return self._bgr

    def wait_jpeg(self, last_id: int, timeout: float = 2.0):
        with self._jpeg_cond:
            self._jpeg_cond.wait_for(lambda: self._jpeg_id != last_id, timeout)
            return self._jpeg_id, self._jpeg[0]

    def attach_detector(self, worker) -> None:
        """Run `worker` (detector.DetectorWorker) on every new connection's frames. Takes
        effect at the next Pi connection; call it before the Pi connects, or it reconnects."""
        worker.on_result = self._on_detections
        self.det_size = worker.model.input_hw[0]
        self.detector = worker
        if self._conn is not None:  # rebuild the pipeline with the detection branch
            self.send_control({"cmd": "restart"})

    def latest_detections(self):
        with self._det_cond:
            return self._det

    def wait_detections(self, last_id: int, timeout: float = 2.0):
        with self._det_cond:
            self._det_cond.wait_for(lambda: self._det_id != last_id, timeout)
            return self._det_id, self._det

    def _on_detections(self, dets, info, infer_ms) -> None:
        self.det_rate.add()
        self._infer_ms = round(infer_ms, 1)
        now = P.now_ns()
        result = {
            "seq": info.seq if info else None,
            "pi_ns": info.pi_ns if info else None,
            "capture_to_result_ms": round((now - info.jetson_ns) / 1e6, 1)
            if info and info.jetson_ns else None,
            "infer_ms": self._infer_ms,
            "frame": list(self.detector.frame_size),
            "detections": [d._asdict() for d in dets],
        }
        with self._det_cond:
            self._det = result
            self.det_time = time.monotonic()
            self._det_id += 1
            self._det_cond.notify_all()

    def send_control(self, cmd: dict) -> bool:
        conn = self._conn
        if conn is None:
            return False
        conn.send_json(P.MsgType.CONTROL, cmd)
        return True

    def stats(self) -> dict:
        fps, mbps = self.rx_rate.rates()
        best = self.clock.best()
        rtt = self.clock.last_rtt_ns()
        return {
            "pi_connected": self._conn is not None,
            "pi_address": self.pi_addr,
            "connected_for_s": round(time.monotonic() - self.connected_since, 1)
            if self.connected_since else None,
            "receive_fps": round(fps, 1), "receive_mbps": round(mbps, 2),
            "decode_fps": round(self.decode_rate.fps, 1),
            "frames_received": self.frames_received, "frames_lost_in_transit": self.frames_lost,
            "frames_skipped_decoder_behind": self.frames_skipped,
            "rtt_ms": round(rtt / 1e6, 1) if rtt is not None else None,
            "clock_offset_ms": round(best[1] / 1e6, 3) if best else None,
            "capture_to_jetson_ms": self._latency_ms,
            "h264_viewers": self.relay.client_count if self.relay else 0,
            "detector": "on" if self.detector else "off",
            "detect_fps": round(self.det_rate.fps, 1), "infer_ms": self._infer_ms,
            "pi_hello": self.pi_hello, "pi_status": self.pi_status,
        }

    # -- server --------------------------------------------------------------------------
    def start(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", self.port))
        srv.listen(2)
        log.info("waiting for the Pi on port %d", self.port)
        threading.Thread(target=self._accept, args=(srv,), daemon=True).start()

    def _accept(self, srv) -> None:
        while True:
            sock, addr = srv.accept()
            old = self._conn
            if old is not None:
                log.info("new connection from %s replaces the current one", addr[0])
                old.close()
            threading.Thread(target=self._handle, args=(sock, addr), daemon=True).start()

    def _handle(self, sock, addr) -> None:
        P.configure_socket(sock)
        sock.settimeout(10.0)
        conn = P.Connection(sock)
        with self._lock:
            self._session += 1
            session = self._session
        decoder = None
        try:
            hello = conn.recv()
            if hello.type != P.MsgType.HELLO:
                raise P.ProtocolError("expected HELLO, got type %d" % hello.type)
            info = hello.json()
            log.info("pi connected from %s: %s", addr[0], info)
            if info.get("uptime_s") is not None and info["uptime_s"] < 120:
                log.warning("pi has just booted (uptime %s s); last status before that: %s",
                            info["uptime_s"], self.pi_status or "none")
            conn.send_json(P.MsgType.HELLO, {"role": "jetson", "hostname": socket.gethostname(),
                                             "protocol": P.VERSION})
            self.pi_hello, self.pi_addr = info, addr[0]
            self.clock = P.ClockSync()
            self.connected_since = time.monotonic()
            self._conn = conn
            frame_w, frame_h = int(info.get("width", 1640)), int(info.get("height", 1232))
            det = self.detector
            if det:
                det.frame_size = (frame_w, frame_h)
            decoder = Decoder(frame_w, frame_h, self.jpeg_width, self.jpeg_quality,
                              self.decode_bgr, self._on_bgr, self._on_jpeg,
                              det_size=self.det_size if det else 0,
                              on_det=det.submit if det else None,
                              max_backlog=self.max_backlog)
            threading.Thread(target=self._pinger, args=(conn, session), daemon=True).start()
            expected_seq = None
            while True:
                msg = conn.recv()
                t_rx = P.now_ns()
                if msg.type == P.MsgType.VIDEO_H264:
                    self.frames_received += 1
                    self.rx_rate.add(len(msg.payload))
                    if expected_seq is not None and msg.seq != expected_seq:
                        self.frames_lost += (msg.seq - expected_seq) & 0xFFFFFFFF
                    expected_seq = (msg.seq + 1) & 0xFFFFFFFF
                    local = self.clock.to_local(msg.timestamp_ns)
                    if local is not None:
                        self._latency_ms = round((t_rx - local) / 1e6, 1)
                    finfo = FrameInfo(msg.seq, msg.timestamp_ns, local, t_rx, msg.keyframe)
                    if self.relay:
                        self.relay.push(msg.payload, msg.keyframe)
                    if not decoder.push(msg.payload, finfo):
                        self.frames_skipped += 1
                elif msg.type == P.MsgType.PONG:
                    self.clock.add(msg.json()["t1"], msg.timestamp_ns, t_rx)
                elif msg.type == P.MsgType.STATUS:
                    status = msg.json()
                    flags = status.get("throttled")
                    if flags not in (None, "0x0") and flags != self.pi_status.get("throttled"):
                        log.warning("pi power/thermal flags %s (0x1 = undervoltage now, "
                                    "0x10000 = undervoltage since boot), %s C",
                                    flags, status.get("cpu_temp_c"))
                    self.pi_status = status
                else:
                    log.debug("ignoring message type %d", msg.type)
        except socket.timeout:
            log.warning("pi %s silent for 10 s, dropping connection; last status: %s",
                        addr[0], self.pi_status)
        except (OSError, ConnectionError, P.ProtocolError, ValueError) as e:
            log.info("pi %s disconnected: %s", addr[0], e)
        finally:
            with self._lock:
                if self._session == session:
                    self._conn = None
                    self.connected_since = None
            conn.close()
            if decoder:
                decoder.close()

    def _pinger(self, conn: P.Connection, session: int) -> None:
        while self._session == session and self._conn is conn:
            try:
                conn.send(P.MsgType.PING)
            except OSError:
                return
            time.sleep(1.0)

    def _on_jpeg(self, data: bytes, info) -> None:
        self.decode_rate.add()
        with self._jpeg_cond:
            self._jpeg = (data, info)
            self._jpeg_id += 1
            self._jpeg_cond.notify_all()
        for fn in self.jpeg_listeners:
            try:
                fn(data, info)
            except Exception:
                log.exception("jpeg listener failed")

    def _on_bgr(self, img, info) -> None:
        with self._bgr_cond:
            self._bgr = (img, info)
            self._bgr_cond.notify_all()
        for fn in self._callbacks:
            try:
                fn(img, info)
            except Exception:
                log.exception("frame callback failed")


# ---------------------------------------------------------------------------------------
# Browser view
# ---------------------------------------------------------------------------------------
PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>KIT2026 acoustic camera</title>
<style>
 :root{--bg:#18191c;--panel:#1e1f23;--line:#2e3036;--ink:#e9e9ea;--mut:#8a8f98;--or:#ff7a1a;--red:#ff5a4f;--ok:#3ecf8e;
  --mono:ui-monospace,"Cascadia Mono","SF Mono",Consolas,monospace;color-scheme:dark}
 *{box-sizing:border-box;min-width:0}
 @font-face{font-family:"Comic Neue";font-weight:700;src:url(/fonts/ComicNeue-Bold.ttf) format("truetype")}  /* bubbles; OFL, fonts/ */
 html,body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
 button{font:inherit;color:inherit}
 button:focus-visible,input:focus-visible,select:focus-visible{outline:2px solid var(--or);outline-offset:2px}
 header{display:flex;align-items:center;gap:8px 22px;flex-wrap:wrap;padding:10px 16px;border-bottom:1px solid var(--line)}
 h1{margin:0;font-size:14px;font-weight:600}
 h1 span{color:var(--mut);font-weight:400;margin-left:6px}
 .leds{display:flex;gap:4px 16px;flex-wrap:wrap;margin:0 0 0 auto;padding:0;list-style:none;font:12px var(--mono);color:var(--mut)}
 .led{display:flex;align-items:center;gap:6px;white-space:nowrap}
 .led i{width:6px;height:6px;background:#4a4d55}
 .led b{font-weight:400}
 .led.ok{color:var(--ink)} .led.ok i{background:var(--ok)}
 .led.bad{color:var(--red)} .led.bad i{background:var(--red)}
 #benchBtn{font-size:13px;color:var(--mut);background:none;border:1px solid var(--line);padding:5px 12px;cursor:pointer}
 #benchBtn:hover{color:var(--ink)}
 #benchBtn[aria-pressed=true]{color:var(--bg);background:var(--ink);border-color:var(--ink)}
 #recBtn{font:13px var(--mono);color:var(--mut);background:none;border:1px solid var(--line);padding:5px 12px;cursor:pointer;white-space:nowrap}
 #recBtn:hover{color:var(--ink)}
 #recBtn.on{color:#fff;background:var(--red);border-color:var(--red)}
 main{display:grid;grid-template-columns:minmax(0,1fr) 330px;grid-template-areas:"video inst";gap:16px 20px;padding:16px;align-items:start}
 #stage{grid-area:video;position:relative;display:flex;justify-content:center;line-height:0}
 #wrap{position:relative;background:#000;overflow:hidden}
 #wrap img,#ov{transform-origin:50% 50%;transition:transform .35s ease}
 #zoomBadge{position:absolute;top:10px;right:10px;font:600 13px/1 var(--mono);color:#fff;background:rgba(0,0,0,.55);border:1px solid var(--or);padding:6px 9px;cursor:pointer;z-index:2}
 #zoomBadge[hidden]{display:none}
 #wrap img{display:block;max-width:100%;max-height:calc(100vh - 84px);min-height:180px;width:auto;height:auto;aspect-ratio:4/3;color:transparent}
 #ov{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}
 #wait{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:var(--mut);font:13px/1.4 var(--mono)}
 #wait[hidden]{display:none}
 #inst{grid-area:inst;display:flex;flex-direction:column;gap:16px}
 #scope{display:block;width:100%;aspect-ratio:1}
 .rd{border-top:1px solid var(--line);padding-top:14px}
 #rdName{display:block;font-size:26px;font-weight:600;line-height:1.15}
 #rdDir{display:block;font:500 22px/1.3 var(--mono);color:var(--or);white-space:nowrap}
 #rdDir:empty{display:none}
 #sub{margin:10px 0 0;font-size:16px;line-height:1.35}
 #sub small{display:block;font:12px var(--mono);color:var(--mut)}
 #sub[hidden]{display:none}
 #tx{border-top:1px solid var(--line);padding-top:12px}
 #spk{border-top:1px solid var(--line);padding-top:12px}
 #spk[hidden]{display:none}
 #spk h2 small{color:var(--or)}
 .spkids{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 8px}
 .spkids button{display:inline-flex;align-items:center;gap:7px;height:30px;padding:0 10px;background:none;border:1px solid var(--line);cursor:pointer;font-size:13px}
 .spkids button i{width:8px;height:8px;flex:none}
 .spkids button.talk{border-color:var(--or)}
 .spkids small{font:11px var(--mono);color:var(--mut)}
 #spkTl{display:block;width:100%;height:40px}
 #spkTurns{list-style:none;margin:6px 0 0;padding:0;max-height:22vh;overflow:auto;font:12px var(--mono);color:var(--mut)}
 #spkTurns li{display:grid;grid-template-columns:62px minmax(0,1fr) 48px;gap:8px;padding:2px 0}
 #spkTurns li.none{display:block}
 #spkTurns b{font-weight:500} #spkTurns span:last-child{text-align:right}
 #txList .who{font-weight:600;margin-right:6px}
 #tx[hidden]{display:none}
 #txList{list-style:none;margin:0;padding:0;max-height:38vh;overflow:auto}
 #txList li{display:grid;grid-template-columns:40px minmax(0,1fr);gap:8px;padding:4px 0;font-size:15px;line-height:1.35}
 #txList time{font:11.5px/1.9 var(--mono);color:var(--mut)}
 #txList .o{display:block;color:var(--mut);font-size:12.5px}
 #txList .p{color:var(--mut);font-style:italic}
 #txList .none{display:block;color:var(--mut);font-size:13px}
 .pick{display:inline-flex;border:1px solid var(--line);margin:0 0 8px}
 .pick button{background:none;border:0;color:var(--mut);padding:0 12px;height:30px;cursor:pointer;font-size:13px}
 .pick button.on{background:var(--ink);color:var(--bg)}
 .rng{display:grid;grid-template-columns:120px minmax(0,1fr) 40px;gap:10px;align-items:center;margin:4px 0;font-size:13px}
 .rng input[type=range]{accent-color:var(--or);margin:0}
 .rng output{font:12px var(--mono);color:var(--mut);text-align:right}
 .rng select{grid-column:2/4;font-size:13px;background:var(--bg);color:var(--ink);border:1px solid var(--line);padding:4px}
 .act{display:flex;align-items:center;gap:10px 12px;flex-wrap:wrap;border-top:1px solid var(--line);padding-top:14px}
 .sw{display:inline-flex;align-items:center;gap:10px;height:40px;padding:0 14px 0 10px;background:none;border:1px solid var(--line);font-weight:500;cursor:pointer}
 .sw:hover{border-color:var(--mut)}
 .sw .k{width:28px;height:16px;border:1px solid var(--mut);position:relative;flex:none}
 .sw .k:after{content:"";position:absolute;top:2px;left:2px;width:10px;height:10px;background:var(--mut);transition:left .15s}
 .sw[aria-checked=true]{border-color:var(--or)}
 .sw[aria-checked=true] .k{border-color:var(--or);background:var(--or)}
 .sw[aria-checked=true] .k:after{left:14px;background:var(--bg)}
 #folState{font:12px var(--mono);color:var(--mut)} #folState.bad{color:var(--red)}
 #voiceState{font:12px var(--mono);color:var(--or)} #voiceState.bad{color:var(--red)}
 #pplBar{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
 #pplBar .pp{border:2px solid;padding:2px 9px;cursor:pointer;font:13px var(--sans,system-ui);background:none;color:var(--ink);border-radius:12px}
 #pplBar .pp i{font-style:normal;color:var(--mut);font-size:11px;margin-left:5px}
 #pplBar .st{font:12px var(--mono);color:var(--mut)} #pplRec.on{border-color:var(--red);color:var(--red)}
 #txReady{display:flex;align-items:center;gap:8px 14px;flex-wrap:wrap;border:1px solid var(--or);padding:10px 12px;margin-top:12px;font-size:14px}
 #txReady[hidden]{display:none} #txReady b{color:var(--or);font-weight:600} #txReady a{color:var(--ink)}
 #txReady small{color:var(--mut);font:12px var(--mono)} #txReady button{margin-left:auto;background:none;border:0;color:var(--mut);font-size:18px;cursor:pointer}
 .lang{display:inline-flex;border:1px solid var(--line);margin-left:auto}
 .lang button{font:500 13px var(--mono);background:none;border:0;color:var(--mut);padding:0 12px;height:38px;cursor:pointer}
 .lang button.on{background:var(--ink);color:var(--bg)}
 /* bench */
 #panel{display:none}
 body.bench main{grid-template-columns:minmax(0,1fr) minmax(380px,560px);grid-template-rows:auto 1fr;grid-template-areas:"video panel" "inst panel"}
 body.bench #panel{display:block;grid-area:panel;max-height:calc(100vh - 84px);overflow:auto;border-left:1px solid var(--line);padding-left:20px}
 body.bench #wrap img{max-height:56vh}
 body.bench #inst{display:grid;grid-template-columns:240px minmax(0,1fr);align-items:start}
 body.bench #scope{grid-row:1/3}
 body.bench .rd,body.bench .act{border:0;padding:0}
 body.bench #tx{grid-column:1/-1}
 #panel section{padding:14px 0;border-bottom:1px solid var(--line)}
 #panel section:first-child{padding-top:0}
 h2{margin:0 0 8px;font-size:13px;font-weight:600;display:flex;align-items:baseline;gap:10px}
 h2 small{font:12px var(--mono);color:var(--mut);font-weight:400;margin-left:auto}
 .chips{display:flex;flex-wrap:wrap;gap:6px}
 .chips label{display:inline-flex;align-items:center;gap:7px;height:32px;padding:0 11px;border:1px solid var(--line);cursor:pointer;user-select:none;color:var(--mut)}
 .chips input{appearance:none;-webkit-appearance:none;width:10px;height:10px;margin:0;border:1px solid var(--mut)}
 .chips input:checked{background:var(--ink);border-color:var(--ink)}
 .chips label:has(input:checked){color:var(--ink);border-color:var(--mut)}
 .state{margin:6px 0 0;font:12px/1.4 var(--mono);color:var(--mut)}
 table{border-collapse:collapse;width:100%;font:12px var(--mono)}
 td{padding:3px 0;border-bottom:1px solid var(--line);color:var(--mut)} td:last-child{text-align:right;color:var(--ink)}
 #onsets{list-style:none;margin:0;padding:0;display:flex;flex-wrap:wrap;gap:4px 14px;font:12px var(--mono);color:var(--mut)}
 #onsets b{color:var(--ink);font-weight:500}
 .rawbar{display:flex;align-items:center;flex-wrap:wrap;gap:6px;margin:0 0 8px}
 .vad{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 10px;align-items:center;margin:0 0 10px;font:12px var(--mono);color:var(--mut)}
 .vadm{position:relative;height:8px;background:#2a2c31;overflow:hidden}
 .vadm i{position:absolute;left:0;top:0;bottom:0;width:0;background:var(--mut);transition:width .15s}
 .vadm.on i{background:var(--or)}
 .vadm s{position:absolute;top:-2px;bottom:-2px;width:2px;background:var(--ink)}
 #raw{list-style:none;margin:0;padding:0;max-height:360px;overflow:auto;font-size:13px}
 #raw li{display:grid;grid-template-columns:62px 44px 62px minmax(0,1fr);gap:2px 8px;padding:5px 0;border-bottom:1px solid var(--line)}
 #raw time,#raw .src,#raw .kind,#raw .meta{font:11.5px var(--mono);color:var(--mut)}
 #raw .k-final .kind{color:var(--ok)} #raw .k-final.none .kind{color:var(--red)}
 #raw .k-vad_drop .kind{color:var(--or)} #raw .k-partial{color:var(--mut)}
 #raw .seg small{font:11px var(--mono);color:var(--mut);margin-left:4px}
 #raw .seg.drop{text-decoration:line-through;color:var(--mut)} #raw .seg.drop small{text-decoration:none;display:inline-block;color:var(--red)}
 #raw .meta{grid-column:4} #raw .why{color:var(--or)} #raw .empty{display:block;color:var(--mut)}
 #sets{display:grid;gap:14px}
 .sgrp h3{margin:0 0 2px;font-size:12px;font-weight:600;color:var(--mut)}
 .set{display:grid;grid-template-columns:minmax(0,1fr) 170px;gap:2px 10px;align-items:center;padding:5px 0;border-bottom:1px solid var(--line)}
 .set label{font-size:13px} .set.changed label:after{content:" \2022";color:var(--or)}
 .set p{grid-column:1/3;margin:0;color:var(--mut);font-size:12px;line-height:1.35}
 .set .ctl{display:flex;gap:6px;align-items:center}
 .set input[type=range]{flex:1;min-width:0;accent-color:var(--or)}
 .set input[type=number],.set input[type=text],.set select{width:100%;font:12px var(--mono);background:var(--bg);color:var(--ink);border:1px solid var(--line);padding:3px 5px}
 .set input[type=number]{width:62px;flex:none}
 .setbar{display:flex;align-items:center;gap:12px;margin-top:10px;font:12px var(--mono);color:var(--mut)}
 .setbar button{background:none;border:1px solid var(--line);padding:5px 10px;cursor:pointer}
 @media (max-width:900px){
  main{grid-template-columns:minmax(0,1fr);grid-template-areas:"video" "inst"}
  #inst,body.bench #inst{display:grid;grid-template-columns:minmax(0,42%) minmax(0,1fr);align-items:start;gap:12px 16px}
  #scope{grid-row:1/3} .rd,.act{border:0;padding:0} #tx{grid-column:1/-1}
  body.bench main{grid-template-columns:minmax(0,1fr);grid-template-areas:"video" "inst" "panel"}
  body.bench #panel{max-height:none;border:0;padding:0}
  .leds{margin-left:0;order:3;width:100%}
  #recBtn{margin-left:auto}}
</style></head><body>
<header>
 <h1>KIT2026<span>acoustic camera</span></h1>
 <ul class="leds">
  <li class="led" id="lCam"><i></i>CAM <b></b></li><li class="led" id="lDet"><i></i>DET <b></b></li>
  <li class="led" id="lMic"><i></i>MIC <b></b></li><li class="led" id="lAsr"><i></i>ASR <b></b></li>
  <li class="led" id="lSrv"><i></i>SRV <b></b></li>
 </ul>
 <button id="recBtn" title="Record the picture with everything drawn on it (heatmap, boxes, names, bubbles) to a video file on this computer (key R)">Rec</button>
 <button id="benchBtn" aria-pressed="false" title="Debug and tuning (key D)">Bench</button>
</header>
<main>
 <div id="stage"><div id="wrap"><img id="img" src="/stream.mjpg" width="1280" height="960" alt=""><canvas id="ov"></canvas><button id="zoomBadge" hidden title="Digital zoom (voice: zoom in / zoom out). Click: back to 1x"></button></div>
  <div id="wait">No picture from the Pi camera</div></div>
 <div id="inst">
  <canvas id="scope"></canvas>
  <div class="rd"><span id="rdName">No mics</span><span id="rdDir"></span>
   <p id="sub" hidden><small id="subDir"></small><span id="subTxt"></span></p></div>
  <div class="act">
   <button class="sw" id="follow" role="switch" aria-checked="false"><span class="k"></span>Follow speaker</button>
   <span id="folState"></span>
   <span id="voiceState" title="Last voice command (software/voice)"></span>
   <span class="lang" title="Language Whisper listens for"><button data-lang="de">DE</button><button data-lang="en">EN</button></span>
  </div>
  <div id="txReady" hidden title="The meeting transcript (software/voice, status page :8084)"></div>
  <section id="spk" hidden><h2>Speakers<small id="spkNow"></small></h2>
   <div class="spkids" id="spkIds" title="Click a person to give them a name"></div>
   <canvas id="spkTl" title="Who spoke when, the last 2 minutes"></canvas>
   <ol id="spkTurns"></ol></section>
  <section id="tx" hidden><ul id="txList"><li class="none">Nothing said yet</li></ul></section>
 </div>
 <div id="panel">
  <section><h2>View<small>stays when Bench is closed</small></h2><div class="chips opts">
   <label><input type="checkbox" id="showBoxes" checked>Boxes</label>
   <label><input type="checkbox" id="showNames" checked>Names</label>
   <label><input type="checkbox" id="peopleOnly" checked>People only</label>
   <label><input type="checkbox" id="markSpk" checked>Mark speaker</label>
   <label><input type="checkbox" id="showSpeech" checked>Speech bubbles</label>
   <label><input type="checkbox" id="showTx">Transcript</label>
   <label><input type="checkbox" id="showSpk" checked>Speakers</label></div></section>
  <section id="pplSec" hidden><h2>People<small><a href="/people/" target="_blank">people page</a></small></h2>
   <div id="pplBar"></div></section>
  <section><h2>Sound in the picture</h2>
   <div class="pick" id="sndStyle"><button data-v="band">Band</button><button data-v="heat">Heatmap</button><button data-v="glow">Glow</button><button data-v="off">Off</button></div>
   <div class="rng"><label for="sndOp">Opacity</label><input type="range" id="sndOp" min="0.2" max="1" step="0.05" value="0.8"><output id="sndOpV"></output></div>
   <div class="rng"><label for="sndThr">Hide below</label><input type="range" id="sndThr" min="0" max="0.9" step="0.05" value="0.45"><output id="sndThrV"></output></div>
   <div class="rng"><label for="sndPal">Colours</label><select id="sndPal" class="keep"><option value="inferno">Inferno</option><option value="turbo">Turbo</option><option value="viridis">Viridis</option><option value="ice">Ice</option><option value="orange">Orange</option><option value="white">White</option></select></div>
   <div class="rng"><label for="sndGam">Contrast</label><input type="range" id="sndGam" class="keep" min="0.4" max="3" step="0.1" value="0.6"><output id="sndGamV"></output></div>
   <div class="rng"><label for="sndGlow">Afterglow</label><input type="range" id="sndGlow" class="keep" min="0" max="3" step="0.1" value="0"><output id="sndGlowV"></output></div>
   <div class="rng"><label for="sndBlend">Blend</label><select id="sndBlend" class="keep"><option value="source-over">Normal</option><option value="screen">Screen</option><option value="lighter">Add</option><option value="multiply">Multiply</option></select></div>
   <div class="chips opts"><label><input type="checkbox" id="sndHeight" checked>Height</label>
    <label><input type="checkbox" id="sndSmooth" checked>Smooth</label>
    <label><input type="checkbox" id="sndInBoxes">Only in boxes</label>
    <label><input type="checkbox" id="peakLine">Peak line</label>
    <label><input type="checkbox" id="showOnsets">Onset pulses</label></div>
   <div class="setbar"><button id="sndReset">Defaults</button><span>colours and blend: heatmap only · contrast, height: heatmap and glow</span></div></section>
  <section><h2>Translation<small id="trState"></small></h2>
   <div class="rng"><label for="trLang">Translate speech to</label><select id="trLang" class="keep"><option value="off">off</option><option value="en">English</option><option value="de">Deutsch</option><option value="fr">Français</option><option value="es">Español</option><option value="it">Italiano</option><option value="tr">Türkçe</option><option value="uk">Українська</option><option value="ar">العربية</option><option value="zh">中文</option></select></div>
   <p class="state">Bubbles and transcript show the translation. The browser translates (Chrome 138+); the first use of a language downloads it.</p></section>
  <section><h2>Onsets<small>+ = right of the camera</small></h2><ul id="onsets"><li>none yet</li></ul></section>
  <section><h2>Servo<small id="folTag"></small></h2><p class="state" id="folDetail">-</p></section>
  <section><h2>Speech filter</h2><div class="chips"><label><input type="checkbox" id="speechFilter">Only the speaker's direction</label></div>
   <p class="state" id="sfState">-</p></section>
  <section><h2>Whisper<small id="rawTag"></small></h2>
   <div class="vad"><span class="vadm" id="vadM"><i id="vadLvl"></i><s id="vadThr"></s></span><span id="vadTxt">-</span></div>
   <div class="rawbar chips">
    <label><input type="checkbox" id="rawRejected" checked>Rejected</label>
    <label><input type="checkbox" id="rawPartials">Partials</label>
    <label><input type="checkbox" id="rawLaptop">Laptop mic</label></div>
   <ul id="raw"><li class="empty">Waiting for Whisper</li></ul></section>
  <section><h2>Settings<small id="setTag"></small></h2><div id="sets"><div class="state">Loading</div></div>
   <div class="setbar"><button id="setReset">Reset all</button><span id="setNote"></span></div></section>
  <section><h2>Stats</h2><table id="t"></table></section>
 </div>
</main>
<script>
{
const $=id=>document.getElementById(id);
const FONT='system-ui,-apple-system,"Segoe UI",Roboto,sans-serif', MONO='ui-monospace,"Cascadia Mono",Consolas,monospace';
const OR='#ff7a1a', INK='#e9e9ea', MUT='#8a8f98', LINE='#2e3036', BG='#18191c';
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const led=(id,state,text)=>{const el=$(id); el.className='led'+(state==null?'':state?' ok':' bad'); el.querySelector('b').textContent=text??'';};
// ---- demo / bench: button, key D, ?bench
const bench=()=>document.body.classList.contains('bench');
function setBench(on){document.body.classList.toggle('bench',on); $('benchBtn').setAttribute('aria-pressed',on);
  const q=new URLSearchParams(location.search); on?q.set('bench',''):q.delete('bench');
  history.replaceState(null,'',location.pathname+(q.toString()?'?'+q.toString().replace(/=(&|$)/g,'$1'):''));}
$('benchBtn').onclick=()=>setBench(!bench());
addEventListener('keydown',e=>{if((e.key==='d'||e.key==='D')&&!/INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName)) setBench(!bench());});
const Q=new URLSearchParams(location.search);
if(Q.has('bench')||location.pathname==='/debug') setBench(true);
// ---- link stats
const rows=[["Pi connected","pi_connected"],["Resolution","res"],["Receive fps","receive_fps"],["Receive Mbit/s","receive_mbps"],
["Capture → Jetson ms","capture_to_jetson_ms"],["Wi-Fi RTT ms","rtt_ms"],["Detector","detector"],
["Detections / s","detect_fps"],["Inference ms","infer_ms"],["Lost in transit","frames_lost_in_transit"],
["Pi dropped","pi_status.dropped"],["Pi CPU °C","pi_status.cpu_temp_c"],["Pi power flags","pi_status.throttled"],
["H.264 viewers","h264_viewers"],["Sound delay ms","sound_lag_ms"]];
const get=(o,p)=>p.split('.').reduce((a,k)=>a==null?a:a[k],o);
let piOn=false;
async function tick(){try{const s=await (await fetch('/stats.json')).json();
 const set=(s.pi_status||{}).settings||{}; s.res=set.width?set.width+'×'+set.height+' @ '+set.fps:null;
 s.sound_lag_ms=snd&&snd.connected?snd.lag_ms:null;
 if(set.width&&set.height) $('img').style.aspectRatio=set.width+'/'+set.height;
 $('t').innerHTML=rows.map(([n,p])=>{const v=get(s,p);return `<tr><td>${n}</td><td>${v==null?'-':esc(v)}</td></tr>`}).join('');
 piOn=!!s.pi_connected; led('lCam',piOn,piOn?Math.round(s.receive_fps):'no Pi'); $('wait').hidden=piOn;
 const don=s.detector=='on'; led('lDet',don?s.detect_fps>0:null,don?(s.detect_fps>0?'':'stalled'):'off');}
 catch(e){piOn=false; led('lCam',false,'Jetson unreachable');}
 setTimeout(tick,1000)}
tick();
// ---- video watchdog: an <img> on /stream.mjpg never reconnects by itself. Every 0.5 s a
// 64x48 copy is compared with the last; 3 s without a change while the Pi sends, or the tab
// coming back into view, reopens the stream.
const vw={c:document.createElement('canvas'), h:null, t:performance.now()};
vw.c.width=64; vw.c.height=48; vw.g=vw.c.getContext('2d',{willReadFrequently:true});
function reopenStream(why){vw.t=performance.now(); vw.h=null; console.info('video: reopening ('+why+')'); $('img').src='/stream.mjpg?r='+Date.now();}
setInterval(()=>{const im=$('img'); if(!im.complete||!im.naturalWidth) return;
  try{vw.g.drawImage(im,0,0,64,48); const d=vw.g.getImageData(0,0,64,48).data; let h=0;
    for(let i=0;i<d.length;i+=5) h=(h*31+d[i])|0;
    if(h!==vw.h){vw.h=h; vw.t=performance.now(); return;}}catch(e){return;}
  if(piOn&&!document.hidden&&performance.now()-vw.t>3000) reopenStream('frozen');},500);
document.addEventListener('visibilitychange',()=>{if(!document.hidden) reopenStream('tab visible');});
$('img').addEventListener('error',()=>setTimeout(()=>reopenStream('error'),1000));
// ---- sound (sound_overlay.py)
const img=$('img'), cv=$('ov'), ctx=cv.getContext('2d');
let last=null, lastT=0, srcName=null;
const hc=document.createElement('canvas'), hctx=hc.getContext('2d');          // inferno heatmap (bench)
const bc=document.createElement('canvas'), bctx=bc.getContext('2d'); bc.height=1; // the orange band: one row
const stops=[[0,0,0,4],[.25,87,16,110],[.5,188,55,84],[.75,249,142,9],[1,252,255,164]];
const LUT=[...Array(256)].map((_,i)=>{const t=i/255; let k=0; while(k<stops.length-2&&t>stops[k+1][0])k++;
  const [t0,...a]=stops[k], [t1,...b]=stops[k+1], f=(t-t0)/(t1-t0), al=t<0.15?0:Math.min(1,(t-0.15)/0.45)*0.72;
  return [...a.map((v,j)=>Math.round(v+(b[j]-v)*f)), Math.round(al*255)];});
let snd=null, sndMap=null, sndRing=null, colMax=0, colAt=-1;
// colour scales for the heatmap (rgb; alpha comes from the level). Inferno is Tim's (33a5b8d).
const mkLUT=st=>[...Array(256)].map((_,i)=>{const t=i/255; let k=0; while(k<st.length-2&&t>st[k+1][0])k++;
  const [t0,...a]=st[k], [t1,...b]=st[k+1], f=Math.max(0,Math.min(1,(t-t0)/(t1-t0))); return a.map((v,j)=>Math.round(v+(b[j]-v)*f));});
const LUTS={inferno:LUT, turbo:mkLUT([[0,48,18,59],[.2,65,129,237],[.4,40,215,187],[.6,166,252,60],[.8,250,163,34],[1,228,70,16]]),
  viridis:mkLUT([[0,68,1,84],[.25,59,82,139],[.5,33,145,140],[.75,94,201,98],[1,253,231,37]]),
  ice:mkLUT([[0,8,16,48],[.5,40,110,220],[1,230,245,255]]), orange:mkLUT([[0,60,20,0],[.6,255,122,26],[1,255,220,170]]),
  white:mkLUT([[0,40,40,40],[1,255,255,255]])};
let disp=null, dispT=0;   // the levels shown: the map, with afterglow
function updateDisp(){const now=performance.now(), tau=+$('sndGlow').value;
  if(!disp||disp.length!==sndMap.length){disp=new Float32Array(sndMap.length); dispT=now;}
  const k=tau>0?Math.exp(-(now-dispT)/1000/tau):0; dispT=now;
  for(let i=0;i<sndMap.length;i++) disp[i]=Math.max(sndMap[i],disp[i]*k);}
const b64=s=>Uint8Array.from(atob(s),c=>c.charCodeAt(0));
new EventSource('/sound').onmessage=e=>{snd=JSON.parse(e.data);
  if(snd.map){sndMap=b64(snd.map); sndRing=b64(snd.ring);
    if(hc.width!=snd.w||hc.height!=snd.h){hc.width=snd.w; hc.height=snd.h; bc.width=snd.w;}
    updateDisp(); buildSound();}
  sndPanel();};
// the picture's sound layer from the display settings (Bench: Sound in the picture)
const sndOp=()=>+$('sndOp').value, sndThr=()=>+$('sndThr').value*255;
function buildSound(){if(!sndMap||!disp) return;
  const W=snd.w, Hn=snd.h, o=sndOp(), th=sndThr(), g=+$('sndGam').value, L=LUTS[$('sndPal').value]||LUT, hgt=$('sndHeight').checked;
  const im=hctx.createImageData(W,Hn), bm=bctx.createImageData(W,1), d=im.data, cm=new Float32Array(W); colMax=0; colAt=-1;
  for(let x=0;x<W;x++){let m=0; for(let y=0;y<Hn;y++) m=Math.max(m,disp[y*W+x]); cm[x]=m;
    if(m>colMax){colMax=m; colAt=x;} const a=m<=th?0:(m-th)/(255-th);
    bm.data.set([255,122,26,Math.round(a*a*150*o)],x*4);}
  for(let i=0;i<disp.length;i++){let v=hgt?disp[i]:cm[i%W]; if(g!==1) v=255*Math.pow(v/255,g);
    const c=L[Math.min(255,Math.round(v))]; d[i*4]=c[0]; d[i*4+1]=c[1]; d[i*4+2]=c[2];
    d[i*4+3]=v<th?0:Math.min(1,(v-th)/114.75)*0.72*255*o;}
  hctx.putImageData(im,0,0); bctx.putImageData(bm,0,0);
  if(sndStyle==='glow') buildGlow(W,Hn,cm,o,th,g,L,hgt);}
// ---- Glow: the sound as night lights seen from above: a deep indigo haze, blue-violet cores and a fine
// grain of bright specks, added onto the picture as light. The map (64x48) is drawn through a smooth
// curve (cubic B-spline) on an 8x finer grid, so the light has no grid edges. The specks are a fixed
// pattern at the screen's own pixels that the sound lights up, so they stay sharp at any size.
const gc=document.createElement('canvas'), gctx=gc.getContext('2d');   // the light
const gs=document.createElement('canvas'), gsx=gs.getContext('2d');    // speck colours (brighter)
const sc=document.createElement('canvas'), scx=sc.getContext('2d');    // the specks, screen pixels
const mk=document.createElement('canvas'), mkx=mk.getContext('2d');    // where the specks are
let glowDirty=true;
const UP=8;
// no white anywhere: added onto the picture, even the loudest spot stays violet
const NIGHT=mkLUT([[0,14,5,40],[.35,42,14,122],[.65,80,38,215],[1,112,66,255]]);
const SPECK=mkLUT([[0,42,16,128],[.5,95,56,240],[1,150,122,255]]);
const smooth=(a,b,x)=>{const t=Math.max(0,Math.min(1,(x-a)/(b-a))); return t*t*(3-2*t);};
const bspl=(n,N)=>{const o=[];           // for each fine sample: 4 source indices and weights
  for(let x=0;x<N;x++){const g=(x+0.5)/UP-0.5, i=Math.floor(g), t=g-i, t2=t*t, t3=t2*t;
    o.push([i-1,i,i+1,i+2].map(k=>Math.max(0,Math.min(n-1,k))),
           [(1-t)*(1-t)*(1-t)/6,(3*t3-6*t2+4)/6,(-3*t3+3*t2+3*t+1)/6,t3/6]);}
  return o;};
let bsX=null, bsY=null;
function buildGlow(W,Hn,cm,o,th,g,L,hgt){
  const UW=W*UP, UH=Hn*UP;
  if(gc.width!=UW||gc.height!=UH){gc.width=gs.width=UW; gc.height=gs.height=UH; bsX=bspl(W,UW); bsY=bspl(Hn,UH);}
  const f=new Float32Array(W*Hn);
  for(let i=0;i<f.length;i++){let v=hgt?disp[i]:cm[i%W]; if(g!==1) v=255*Math.pow(v/255,g); f[i]=v;}
  const r=new Float32Array(UW*Hn);                                   // along x, row by row
  for(let y=0;y<Hn;y++) for(let x=0;x<UW;x++){const k=bsX[2*x], w=bsX[2*x+1], b=y*W;
    r[y*UW+x]=f[b+k[0]]*w[0]+f[b+k[1]]*w[1]+f[b+k[2]]*w[2]+f[b+k[3]]*w[3];}
  const im=gctx.createImageData(UW,UH), d=im.data, sp=gsx.createImageData(UW,UH), e=sp.data;
  for(let y=0;y<UH;y++){const k=bsY[2*y], w=bsY[2*y+1], r0=k[0]*UW, r1=k[1]*UW, r2=k[2]*UW, r3=k[3]*UW;
    for(let x=0;x<UW;x++){                                           // then along y
      const v=r[r0+x]*w[0]+r[r1+x]*w[1]+r[r2+x]*w[2]+r[r3+x]*w[3], a=smooth(th,255,v); if(a<=0) continue;
      const n=v/255, c=NIGHT[Math.max(0,Math.min(255,Math.round(n*255)))], i=(y*UW+x)*4;
      d[i]=c[0]; d[i+1]=c[1]; d[i+2]=c[2]; d[i+3]=Math.round(Math.min(1,Math.pow(a,0.7)*(0.55+0.6*n))*255*o);
      const q=SPECK[Math.max(0,Math.min(255,Math.round(n*255)))];
      e[i]=q[0]; e[i+1]=q[1]; e[i+2]=q[2]; e[i+3]=Math.round(Math.min(1,a*(0.4+0.8*n))*255*o);}}
  gctx.putImageData(im,0,0); gsx.putImageData(sp,0,0); glowDirty=true;}
function speckMask(W,H,dpr){            // a few % of the pixels, single points and some 2x2 lights
  mk.width=W; mk.height=H; const im=mkx.createImageData(W,H), d=im.data, p=Math.max(1,Math.round(dpr));
  for(let y=0;y<H;y+=p) for(let x=0;x<W;x+=p){const r=Math.random(); if(r<0.9) continue;
    const a=Math.round(Math.pow((r-0.9)/0.1,1.6)*255), q=r>0.993?2*p:p;
    for(let yy=y;yy<Math.min(H,y+q);yy++) for(let xx=x;xx<Math.min(W,x+q);xx++){const i=(yy*W+xx)*4;
      d[i]=d[i+1]=d[i+2]=255; d[i+3]=Math.max(d[i+3],a);}}
  mkx.putImageData(im,0,0);}
function drawGlow(w,h){
  const dpr=window.devicePixelRatio||1, W=Math.round(w*dpr), H=Math.round(h*dpr), cell=W/snd.w;
  if(mk.width!=W||mk.height!=H){speckMask(W,H,dpr); sc.width=W; sc.height=H; glowDirty=true;}
  if(glowDirty){scx.globalCompositeOperation='copy'; scx.imageSmoothingEnabled=true; scx.imageSmoothingQuality='high';
    scx.drawImage(gs,0,0,W,H);                                                     // smooth colours...
    scx.globalCompositeOperation='destination-in'; scx.drawImage(mk,0,0); glowDirty=false;}   // ...on the specks only
  ctx.save(); ctx.globalCompositeOperation='lighter'; ctx.imageSmoothingEnabled=true; ctx.imageSmoothingQuality='high';
  ctx.filter=`blur(${Math.round(cell*2)}px)`; ctx.globalAlpha=0.7; ctx.drawImage(gc,0,0,w,h);   // the haze
  ctx.filter='none'; ctx.globalAlpha=0.6; ctx.drawImage(gc,0,0,w,h);                              // the light itself
  ctx.globalAlpha=0.85; ctx.drawImage(sc,0,0,w,h);                                                  // the specks
  ctx.restore();}
let sndStyle=localStorage.getItem('kit2026.sndStyle')||'glow';
// opacity and threshold are kept per style; the page starts on the glow at Tim's tuning (2026-12-06)
const SND_DEF={band:{op:0.8,thr:0.45}, heat:{op:1,thr:0.25}, glow:{op:0.75,thr:0}, off:{op:0.8,thr:0.45}};
function sliders(){const d=SND_DEF[sndStyle];
  $('sndOp').value=localStorage.getItem('kit2026.sndOp.'+sndStyle)??d.op;
  $('sndThr').value=localStorage.getItem('kit2026.sndThr.'+sndStyle)??d.thr;}
function styleShow(){for(const b of document.querySelectorAll('#sndStyle button')) b.classList.toggle('on',b.dataset.v===sndStyle);}
for(const b of document.querySelectorAll('#sndStyle button')) b.onclick=()=>{sndStyle=b.dataset.v; localStorage.setItem('kit2026.sndStyle',sndStyle);
  styleShow(); sliders(); rngShow(); buildSound();};
for(const id of ['sndOp','sndThr']) $(id).addEventListener('input',()=>{localStorage.setItem(`kit2026.${id}.${sndStyle}`,$(id).value); rngShow(); buildSound();});
styleShow(); sliders();
const wrapDeg=a=>((a%360)+540)%360-180;
const live=()=>snd&&snd.connected&&snd.map;
const rel=az=>snd&&snd.flipped?wrapDeg(az-(snd.yaw??270)):wrapDeg((snd&&snd.yaw!=null?snd.yaw:270)-az);  // + = right
function dirText(az){const r=rel(az), a=Math.round(Math.abs(r)); return a<=5?'straight ahead':a>=175?'behind':`${a}° ${r<0?'left':'right'}`;}
function fit(c,w,h){const dpr=window.devicePixelRatio||1;
  if(c.width!=Math.round(w*dpr)||c.height!=Math.round(h*dpr)){c.width=Math.round(w*dpr);c.height=Math.round(h*dpr);}
  const g=c.getContext('2d'); g.setTransform(dpr,0,0,dpr,0,0); g.clearRect(0,0,w,h); return g;}
function drawSound(w,h){
  if(!live()) return;
  ctx.save(); ctx.globalCompositeOperation=$('sndBlend').value;
  ctx.imageSmoothingEnabled=$('sndSmooth').checked; ctx.imageSmoothingQuality='high';
  if($('sndInBoxes').checked){ctx.beginPath();                    // only inside the (shown) detection boxes
    if(last&&last.detections&&performance.now()-lastT<1500) for(const d of shown(last)){const [x1,y1,x2,y2]=d.box; ctx.rect(x1*w,y1*h,(x2-x1)*w,(y2-y1)*h);}
    ctx.clip();}
  if(sndStyle==='heat') ctx.drawImage(hc,0,0,w,h);                 // the full heatmap
  else if(sndStyle==='band') ctx.drawImage(bc,0,0,w,h);             // the bearing band, opacity = energy
  else if(sndStyle==='glow') drawGlow(w,h);                         // night lights
  ctx.restore();
  if(sndStyle!=='off'&&$('peakLine').checked&&colAt>=0&&colMax>Math.max(170,sndThr())){   // the line at the loudest column
    const x=Math.round((colAt+.5)/snd.w*w)+.5; ctx.strokeStyle=OR; ctx.lineWidth=1.5; ctx.beginPath(); ctx.moveTo(x,0); ctx.lineTo(x,h); ctx.stroke();}
  if($('showOnsets').checked) for(const t of snd.hits){if(t.u==null||t.age>0.8) continue;        // an onset: a short white pulse
    const k=1-t.age/0.8, x=Math.round(t.u*w)+.5; ctx.strokeStyle=`rgba(255,255,255,${k})`; ctx.lineWidth=1+3*k;
    ctx.beginPath(); ctx.moveTo(x,0); ctx.lineTo(x,h); ctx.stroke();}
}
// ---- the scope: the rig from above, camera up; ring energy as a curve (radius = level, not distance)
const MICS=[330,210,90];   // deck mics A0..A2, deck degrees
function drawScope(){
  const c=$('scope'), S=c.clientWidth; if(!S) return;
  const g=fit(c,S,S), cx=S/2, cy=S/2, small=S<240, R=S/2-(small?36:40), R0=R*0.3;
  const A=r=>(r-90)*Math.PI/180, P=(r,rad)=>[cx+Math.cos(A(r))*rad, cy+Math.sin(A(r))*rad];
  const fov=snd&&snd.fov?snd.fov:[318,222], f0=rel(fov[0]), f1=rel(fov[1]);
  g.fillStyle='rgba(255,255,255,.045)'; g.beginPath(); g.moveTo(cx,cy); g.arc(cx,cy,R,A(Math.min(f0,f1)),A(Math.max(f0,f1))); g.closePath(); g.fill();
  g.strokeStyle=LINE; g.lineWidth=1; g.beginPath(); g.arc(cx,cy,R,0,7); g.stroke(); g.beginPath(); g.arc(cx,cy,R0,0,7); g.stroke();
  g.strokeStyle='#4a4d55'; g.beginPath();
  for(let r=-180;r<180;r+=10){const big=r%90==0, mid=r%30==0, [x0,y0]=P(r,R), [x1,y1]=P(r,R+(big?7:mid?4:2)); g.moveTo(x0,y0); g.lineTo(x1,y1);}
  for(const f of [f0,f1]){const [x,y]=P(f,R); g.moveTo(cx,cy); g.lineTo(x,y);} g.stroke();
  g.fillStyle=MUT; g.font=`${small?10:11}px ${MONO}`; g.textAlign='center'; g.textBaseline='middle';
  for(const [r,t] of [[0,'0°'],[90,'90°R'],[180,'180°'],[-90,'90°L']]){const [x,y]=P(r,R+(small?13:18));
    g.textAlign=r==90?'left':r==-90?'right':'center'; g.fillText(t,x+(r==90?-4:r==-90?4:0),y);} g.textAlign='center';
  const on=live(), fo=folOn();
  if(on){const sf=snd.speech_filter; if(sf&&sf.enabled&&sf.deg!=null){const r=rel(sf.deg);   // what Whisper listens to
    g.fillStyle='rgba(255,255,255,.07)'; g.beginPath(); g.moveTo(cx,cy); g.arc(cx,cy,R,A(r-sf.half),A(r+sf.half)); g.closePath(); g.fill();}}
  if(on){const pts=[]; for(let i=0;i<360;i++){const r=rel(i); pts.push([r,R0+(R-R0)*sndRing[i]/255]);}
    pts.sort((a,b)=>a[0]-b[0]); g.beginPath(); pts.forEach(([r,rad],i)=>{const [x,y]=P(r,rad); i?g.lineTo(x,y):g.moveTo(x,y);}); g.closePath();
    g.strokeStyle=OR; g.lineWidth=1.5; g.stroke(); g.moveTo(cx+R0,cy); g.arc(cx,cy,R0,0,Math.PI*2,true);
    g.fillStyle='rgba(255,122,26,.16)'; g.fill('evenodd');
    for(const t of snd.hits){if(t.age>4) continue; const [x0,y0]=P(rel(t.deg),R+2), [x1,y1]=P(rel(t.deg),R+(small?7:10));
      g.globalAlpha=1-t.age/4; g.strokeStyle=INK; g.lineWidth=2; g.beginPath(); g.moveTo(x0,y0); g.lineTo(x1,y1); g.stroke(); g.globalAlpha=1;}
    }
  if(fo&&fo.target_deck!=null){const r=rel(fo.target_deck);           // where the servo is turning the camera
    if(fo.moving&&Math.abs(r)>3){g.strokeStyle=INK; g.lineWidth=1; g.setLineDash([3,3]); g.beginPath();
      g.lineWidth=1.5; g.arc(cx,cy,R-16,A(Math.min(0,r)),A(Math.max(0,r))); g.stroke(); g.setLineDash([]);}
    const [x,y]=P(r,R-1), [xl,yl]=P(r-3.5,R-11), [xr,yr]=P(r+3.5,R-11);
    g.fillStyle=INK; g.beginPath(); g.moveTo(x,y); g.lineTo(xl,yl); g.lineTo(xr,yr); g.closePath(); g.fill();}
  // the people (camera_receiver.py --people) by direction from the camera; the distance is
  // not known, so all sit on one circle. Filled: in the picture now; faded: remembered (out of
  // view); a ring: only heard so far; grey dot: a sound with nobody there. Orange halo: speaking.
  if(pplOn()&&$('showNames').checked){
    const rp=R*0.8, items=(ppl.people||[]).map(p=>({p, r:rel(p.deck_deg)})).sort((a,b)=>a.r-b.r);
    let prevR=-1e9, alt=0;
    for(const {p,r} of items){
      alt=r-prevR<14?1-alt:0; prevR=r;                       // neighbours: labels on alternating sides
      const [x,y]=P(r,rp), col=pcol(p.pid), rad=small?5:6.5, talk=p.talking||ppl.speaker===p.id;
      if(p.kind==='sound'){g.fillStyle='#5a5e66'; g.beginPath(); g.arc(x,y,3,0,7); g.fill(); continue;}
      if(talk){g.strokeStyle=OR; g.lineWidth=2.5; g.beginPath(); g.arc(x,y,rad+4,0,7); g.stroke();}
      g.globalAlpha=p.kind==='remembered'?0.5:1;
      if(p.kind==='heard'){g.strokeStyle=col; g.lineWidth=2; g.beginPath(); g.arc(x,y,rad,0,7); g.stroke();}
      else{g.fillStyle=col; g.beginPath(); g.arc(x,y,rad,0,7); g.fill();}
      g.globalAlpha=1;
      const name=p.label||(p.kind==='heard'?'voice':'#'+p.id);
      const [lx,ly]=P(r,alt?rp+rad+(small?12:15):rp-rad-(small?11:14));
      g.font=`600 ${small?10:12}px ${FONT}`; g.fillStyle=p.kind==='remembered'?MUT:INK;
      g.textAlign='center'; g.textBaseline='middle'; g.fillText(name,lx,ly);}
  }
  // the deck: three mics (lit when the mics send), the camera at the top
  const dr=R0*0.62; g.strokeStyle='#5a5e66'; g.lineWidth=1; g.beginPath();
  MICS.forEach((m,i)=>{const [x,y]=P(rel(m),dr); i?g.lineTo(x,y):g.moveTo(x,y);}); g.closePath(); g.stroke();
  for(const m of MICS){const [x,y]=P(rel(m),dr); g.fillStyle=on?INK:'#4a4d55'; g.fillRect(x-3,y-3,6,6);}
  g.fillStyle=piOn?INK:'#4a4d55'; g.fillRect(cx-6,cy-dr*0.55-5,12,8); g.fillRect(cx-2.5,cy-dr*0.55-8,5,3);
}
addEventListener('resize',drawScope);
// ---- the readout: what and where
const cap=s=>s.charAt(0).toUpperCase()+s.slice(1);
function readout(){const s=snd||{};
  if(s.off) return ['Sound map off',''];
  if(!s.connected) return ['No mics',''];
  if(s.peak_deg==null) return ['Quiet',''];
  const n=s.sources&&s.sources.length>1?s.sources.length+' sources':'Sound';
  return [srcName?cap(srcName):n, dirText(s.peak_deg)];}
function sndPanel(){const s=snd||{};
  led('lMic',s.off?null:!!s.connected,s.off?'off':s.connected?'':'no data');
  const [a,b]=readout(); $('rdName').textContent=a; $('rdDir').textContent=b;
  sfShow(); folShow(); modesShow(); onsetList();}
// ---- voice commands (software/voice/voice_commands.py, POST /modes; /sound "modes")
// Marking and meeting are applied when the voice changes them; the checkboxes work as before.
let modesV=0;
function modesShow(){const m=snd&&snd.modes; if(!m) return;
  if(m.version!==modesV){modesV=m.version;
    const set=(id,v)=>{const el=$(id); if(v==null||el.checked===v) return; el.checked=v; el.dispatchEvent(new Event('change'));};
    if(m.marking!=null){set('markSpk',m.marking); set('showSpeech',m.marking);}
    if(m.meeting!=null) set('showTx',m.meeting);
    if(m.sound!=null&&m.sound!==sndStyle){const b=document.querySelector(`#sndStyle button[data-v="${m.sound}"]`); if(b) b.click();}
    if(m.meeting) $('txReady').hidden=true;   // a meeting is running: the last transcript waits
    else txReadyShow(m.transcript);}
  zoomShow(m.zoom,m.pan);
  const v=m.voice, el=$('voiceState');
  if(!v||v.age>8){el.textContent=''; return;}
  el.textContent=v.ok?'\u{1F3A4} '+v.command:'\u{1F3A4} ? "'+v.heard+'"'; el.className=v.ok?'':'bad';
  el.title=`heard: "${v.heard}"`;}
// the transcript of a meeting that just ended ("stop meeting", "show transcript"): links to the
// voice status page (port 8084), which serves the files
// digital zoom ("zoom in" / "zoom out", /modes "zoom"): the picture and its overlay together,
// about the middle (where "follow me" keeps the person); the receiver holds the factor
let zoomNow='1,0,0';
function zoomShow(z,pan){z=+z||1; const [px,py]=pan||[0,0], key=z+','+px+','+py; if(key===zoomNow) return; zoomNow=key;
  // pan: the middle of the view, as a fraction of the picture from its centre (+ = right / down)
  for(const el of [img,cv]) el.style.transform=z>1?`scale(${z}) translate(${-px*100}%,${-py*100}%)`:'';
  const b=$('zoomBadge'); b.hidden=z<=1; b.textContent='×'+(Math.round(z*10)/10)+' ⟲';}
$('zoomBadge').onclick=()=>fetch('/modes',{method:'POST',body:JSON.stringify({zoom:1})});
let txReadyId=null;
function txReadyShow(t){if(!t||t.id===txReadyId) return; txReadyId=t.id;
  // every meeting that just ended is downloaded once (.md), by one open page (localStorage)
  const got=t.id+':'+t.name;
  if(t.age<120&&localStorage.getItem('kit2026.txGot')!==got){localStorage.setItem('kit2026.txGot',got);
    const a=document.createElement('a'); a.href=`/meetings/${encodeURIComponent(t.name)}.md?download=1`;
    a.download=t.name+'.md'; document.body.appendChild(a); a.click(); a.remove();}
  if(t.age>600||localStorage.getItem('kit2026.txDone')===t.id+':'+t.name) return;
  const base=`/meetings/${encodeURIComponent(t.name)}`;   // served by this receiver too
  const el=$('txReady');
  el.innerHTML=`<b>Transcript ready</b><small>${esc(t.name)} · ${t.lines} lines · ${t.speakers} speakers</small>`+
    `<a href="${base}.html" target="_blank">Open</a><a href="${base}.md?download=1">Download .md</a>`+
    `<a href="${base}.jsonl?download=1">.jsonl</a><button title="Close">×</button>`;
  el.querySelector('button').onclick=()=>{el.hidden=true; localStorage.setItem('kit2026.txDone',t.id+':'+t.name);};
  el.hidden=false;}
function onsetList(){if(!bench()) return; const h=(snd&&snd.hits||[]).filter(t=>t.age<60).slice(-8).reverse();
  $('onsets').innerHTML=h.length?h.map(t=>{const r=Math.round(rel(t.deg)); return `<li><b>${r>0?'+':''}${r}°</b> ${t.age.toFixed(1)} s</li>`;}).join(''):'<li>none yet</li>';}
// ---- speech filter (POST /speech_filter; /sound reports it back)
const sfBox=$('speechFilter'); let sfInit=false;
sfBox.onchange=()=>fetch('/speech_filter',{method:'POST',body:JSON.stringify({enabled:sfBox.checked})});
function sfShow(){const f=snd&&snd.speech_filter, el=$('sfState'); if(!f){el.textContent='-'; return;}
  if(!sfInit){sfBox.checked=f.enabled; sfInit=true;}
  el.textContent=!f.enabled?'off: Whisper hears the mic closest to the sound'
    :f.deg==null?'on, no speaker in view: closest mic':`on: Whisper hears ${dirText(f.deg)} ± ${f.half.toFixed(0)}° (light sector in the scope)`+
     (f.other!=null?`, each sound weighed against the other one at ${dirText(f.other)}`:'');}
// ---- follow the speaker (POST /follow; software/servo/follow_speaker.py reports via /sound)
const folBtn=$('follow'); let folClick=-1e9;
folBtn.onclick=()=>{const on=folBtn.getAttribute('aria-checked')!=='true'; folBtn.setAttribute('aria-checked',on); folClick=performance.now();
  fetch('/follow',{method:'POST',body:JSON.stringify({enabled:on})});};
const folOn=()=>{const f=snd&&snd.follow; return f&&f.running&&f.active&&!f.error?f:null;};
function folShow(){const f=snd&&snd.follow, st=$('folState');
  if(!f){st.textContent=''; return;}
  if(performance.now()-folClick>1500) folBtn.setAttribute('aria-checked',!!f.enabled);
  let s, cls='', d;
  if(!f.running){s=f.enabled?'not running':''; cls=f.enabled?'bad':'';
    d='follow_speaker.py is not running on the Jetson: sudo systemctl start kit2026-follow-speaker';}
  else if(f.error){s='servo error'; cls='bad'; d='Servo: '+f.error;}
  else if(!f.active){s=''; d='Off: the deck stays where it is and the servo port is free.';}
  else{const r=f.target_deck==null?null:Math.round(rel(f.target_deck)), n=(f.speakers_deck||[]).length;
    s=r==null?'holding':f.moving?`turning ${r>0?'+':''}${r}°`:'facing speaker';
    d=r==null?'On, no speaker yet: holding.':`${f.moving?'Turning to':'Facing'} ${n>1?`the middle of ${n} speakers`:'the speaker'}`+(Math.abs(r)>2?` (${r>0?'+':''}${r}°).`:'.');
    if(!f.web) d+=' Started by hand: it follows this switch.';}
  if(f.dry_run) d+=' Dry run: nothing moves.';
  st.textContent=s; st.className=cls; $('folDetail').textContent=d; $('folTag').textContent=s;
  led('lSrv',!f.running?null:f.error?false:f.active?true:null,!f.running?'off':f.error?'error':f.active?'':'idle');}
// ---- draw loop: band, boxes, bubble, scope
// ---- people: everything about who is where, who is speaking and who said what comes from the
// people service (software/tracking/people_service.py, receiver --people); this page tracks
// nobody itself. /people/live sends one message per processed frame: each person box with the
// service's track (tid) and person (pid, label), the open speaker turn (speaker: a track),
// whose the recent sentences are (said) and everyone with an identity, in the picture or not.
// People out of the picture get a chip at the side they are on, with how far the deck would
// have to turn. (/people.json further down adds the speakers panel and the radar: ppl, pcol.)
// Without --people the page shows no names, no speaker mark and no bubbles on people: every
// sentence shows as a caption.
let pLive=null, pLiveT=0, pplErr=0, pplBarT=0;
let tracks=[];                         // the service's tracks in the picture: {id, box, seenT, pid, plabel}
const liveSeq=new Map();               // detection seq -> the service's boxes in that frame
const saidBy=new Map();                // "source|utt" -> {pid, label, track}: whose sentence it is
const iou=(a,b)=>{const x1=Math.max(a[0],b[0]),y1=Math.max(a[1],b[1]),x2=Math.min(a[2],b[2]),y2=Math.min(a[3],b[3]);
  const i=Math.max(0,x2-x1)*Math.max(0,y2-y1), u=(a[2]-a[0])*(a[3]-a[1])+(b[2]-b[0])*(b[3]-b[1])-i; return u>0?i/u:0;};
function addSaid(list){let ch=false;
  for(const x of list||[]){const k=x.source+'|'+x.utt, o=saidBy.get(k);
    if(!o||o.pid!==x.pid||o.track!==x.track||o.label!==x.label||o.final!==x.final){saidBy.set(k,x); ch=true;}}
  while(saidBy.size>200) saidBy.delete(saidBy.keys().next().value);
  if(ch){markCopies(); showTx();}}
function liveTracks(m){const now=performance.now();
  if(m.seq!=null){liveSeq.set(m.seq,m.boxes||[]); while(liveSeq.size>40) liveSeq.delete(liveSeq.keys().next().value);}
  for(const b of m.boxes||[]){if(b.tid==null) continue;
    let tr=tracks.find(t=>t.id===b.tid); if(!tr){tr={id:b.tid}; tracks.push(tr);}
    Object.assign(tr,{box:b.box, seenT:now, pid:b.pid, plabel:b.label});}
  tracks=tracks.filter(tr=>now-tr.seenT<DROP_MS);
  addSaid(m.said);}
function tidOf(d,seq){  // the service's track for a /detections box: from the same frame, else the nearest recent one
  if(!d||d.name!=='person') return null;
  const bs=seq!=null?liveSeq.get(seq):null, now=performance.now();
  const cand=bs||tracks.filter(t=>now-t.seenT<=LOST_MS).map(t=>({box:t.box, tid:t.id}));
  let best=null, bv=bs?0.9:0.4;
  for(const b of cand){const v=iou(d.box,b.box); if(v>bv){bv=v; best=b;}}
  return best?best.tid:null;}
function pplOf(d,seq){const tid=tidOf(d,seq); if(tid==null) return null;
  const tr=tracks.find(t=>t.id===tid); return tr&&tr.pid!=null?{pid:tr.pid, label:tr.plabel, tid}:null;}
const liveOn=()=>!!pLive&&performance.now()-pLiveT<3000;
const speakerTid=()=>liveOn()?pLive.speaker:null;   // the track of the open speaker turn
function chip(text,x,y,colour,fs,alpha){ctx.font='600 '+fs+'px system-ui'; const pw=ctx.measureText(text).width+fs*0.8, ph=fs*1.45;
  ctx.globalAlpha=alpha??1; ctx.fillStyle=colour; ctx.beginPath(); ctx.roundRect(x,y,pw,ph,4); ctx.fill();
  ctx.fillStyle='#111'; ctx.textAlign='left'; ctx.textBaseline='middle'; ctx.fillText(text,x+fs*0.4,y+ph/2+1); ctx.globalAlpha=1; return [pw,ph];}
function drawNames(dets,seq,w,h){const fs=Math.max(12,Math.round(w/85));
  for(const d of dets){const nm=pplOf(d,seq); if(!nm) continue;
    const X=d.box[0]*w, Y=d.box[1]*h, ph=fs*1.45, y=Y-ph-3<2?Y+3:Y-ph-3;
    const [pw,ph2]=chip(nm.label,Math.max(2,X),y,pcol(nm.pid),fs);
    if(nm.tid===speakerTid()){ctx.fillStyle=OR; ctx.beginPath(); ctx.arc(Math.max(2,X)+pw+fs*0.6,y+ph2/2,fs*0.35,0,7); ctx.fill();}}}
function drawAway(w,h){if(!pLive||!pLive.people) return;
  const fs=Math.max(12,Math.round(w/90)), a=colDeg(0), b=colDeg(1), left=[], right=[];
  for(const p of pLive.people){if(p.in_view) continue;
    (p.rel>0?left:right).push(p);}
  const show=(list,side)=>{list.sort((p,q)=>Math.abs(p.rel)-Math.abs(q.rel)); let y=h*0.3;
    for(const p of list){const deg=p.where==='gone'?'gone':Math.round(Math.abs(p.rel))+'°', t=side<0?`‹ ${p.label} ${deg}`:`${p.label} ${deg} ›`;
      ctx.font='600 '+fs+'px system-ui'; const pw=ctx.measureText(t).width+fs*0.8;
      const [,ph]=chip(t,side<0?6:w-6-pw,y,pcol(p.pid),fs,p.talking?1:p.where==='gone'?0.45:0.75); y+=ph+5;}};
  // which side of the picture a bearing is on: the side whose edge is nearer (the picture may be flipped)
  const flip=a!=null&&b!=null&&wrapDeg(a-b)<0;
  show(flip?right:left,-1); show(flip?left:right,1);}
function pplBar(m){const now=performance.now(); if(now-pplBarT<1000) return; pplBarT=now;
  $('pplSec').hidden=false;
  const c=m.calib||{}, r=m.rec||{};
  const chips=(m.people||[]).map(p=>`<button class="pp" data-pid="${p.pid}" style="border-color:${pcol(p.pid)}" title="click to name">${esc(p.label)}<i>${p.in_view?'in view':p.where==='gone'?'gone':Math.round(Math.abs(p.rel))+'°'}</i></button>`).join('');
  $('pplBar').innerHTML=(chips||'<span class="st">nobody yet</span>')+
    `<button class="pp" id="pplRec" style="border-color:var(--line)">${r.on?'stop recording':'record'}</button>`+
    `<span class="st">${r.on?`rec ${r.s}s ${r.frames} frames ${r.mb} MB`:''} look ${c.verdict||'-'}${c.d!=null?' d\' '+c.d.toFixed(1):''}</span>`;
  const rb=$('pplRec'); rb.classList.toggle('on',!!r.on);}
$('pplBar').onclick=e=>{const b=e.target.closest('button'); if(!b) return;
  if(b.id==='pplRec'){fetch('/people/record',{method:'POST',body:JSON.stringify({on:!(pLive&&pLive.rec&&pLive.rec.on)})}); pplBarT=0; return;}
  const name=prompt('Name for '+b.firstChild.textContent+':'); if(name==null) return;
  fetch('/people/name',{method:'POST',body:JSON.stringify({pid:+b.dataset.pid,name})}); pplBarT=0;};
function pplStart(){const es=new EventSource('/people/live');
  es.onmessage=e=>{pplErr=0; try{pLive=JSON.parse(e.data);}catch(_){return;} pLiveT=performance.now(); liveTracks(pLive); pplBar(pLive);};
  es.onerror=()=>{if(++pplErr>=3&&!pLive){es.close(); setTimeout(pplStart,60000);}};}   // receiver without --people: try again later
pplStart();
function draw(){
  const w=img.clientWidth, h=img.clientHeight, now=performance.now();
  fit(cv,w,h); drawSound(w,h); srcName=null;
  if(last&&last.detections&&now-lastT<1500){
    // the speaker: the box of the people service's open speaker turn, if they are in the picture
    const dets=shown(last), seq=last.seq, spk=speakerTid();
    const best=spk==null?null:dets.find(d=>tidOf(d,seq)===spk)||null;
    if(best){const nm=pplOf(best,seq); srcName=nm?nm.label:best.name;}
    if($('showBoxes').checked) for(const d of dets){          // no labels; slightly rounded corners
      const [x1,y1,x2,y2]=d.box, X=Math.round(x1*w), Y=Math.round(y1*h), W=Math.round((x2-x1)*w), H=Math.round((y2-y1)*h);
      const r=Math.min(10,W*0.08,H*0.08);
      const nm=$('showNames').checked?pplOf(d,seq):null;
      if(d===best&&$('markSpk').checked){ctx.lineWidth=2.5; ctx.strokeStyle=OR; ctx.beginPath(); ctx.roundRect(X,Y,W,H,r); ctx.stroke();}
      else if(nm){ctx.lineWidth=2; ctx.strokeStyle=pcol(nm.pid); ctx.beginPath(); ctx.roundRect(X,Y,W,H,r); ctx.stroke();}
      else{ctx.globalAlpha=.75; ctx.lineWidth=1; ctx.strokeStyle='#fff'; ctx.beginPath(); ctx.roundRect(X+.5,Y+.5,W,H,r); ctx.stroke(); ctx.globalAlpha=1;}}
    if($('showNames').checked) drawNames(dets,seq,w,h);
  }
  if($('showNames').checked) drawAway(w,h);
  drawBubbles(w,h,now); drawScope();
  if(rec) recFrame(w,h);
  requestAnimationFrame(draw);
}
// ---- record (button Rec, key R): the picture and the overlay as they are on screen (sound,
// boxes, names, bubbles, digital zoom), drawn together into a canvas each frame and recorded by
// the browser (MediaRecorder). Stopping downloads the file to this computer: MP4 where the
// browser can (Chrome 126+), else WebM. No sound. The video is kept in memory until then
// (about 45 MB a minute), and it stands still while the tab is hidden (no frames drawn).
let rec=null;
const recC=document.createElement('canvas'), recX=recC.getContext('2d');
const recType=()=>window.MediaRecorder&&['video/mp4;codecs=avc1.640028','video/mp4','video/webm;codecs=vp9','video/webm;codecs=vp8','video/webm']
  .find(t=>MediaRecorder.isTypeSupported(t));
function recStart(){const type=recType();
  if(!type||!recC.captureStream){alert('This browser cannot record video (no MediaRecorder).'); return;}
  const w=img.clientWidth||4, h=img.clientHeight||3, W=Math.min(1920,Math.max(1280,cv.width))&~1;
  recC.width=W; recC.height=Math.round(W*h/w)&~1; recFrame(w,h);
  const d=new Date(), p=n=>String(n).padStart(2,'0'), ext=type.startsWith('video/mp4')?'mp4':'webm';
  const name=`kit2026_view_${d.getFullYear()}${p(d.getMonth()+1)}${p(d.getDate())}_${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}.${ext}`;
  const mr=new MediaRecorder(recC.captureStream(30),{mimeType:type,videoBitsPerSecond:6e6}), chunks=[], r={mr,name,t0:performance.now(),bytes:0};
  mr.ondataavailable=e=>{if(e.data.size){chunks.push(e.data); r.bytes+=e.data.size;}};
  mr.onstop=()=>{const a=document.createElement('a'); a.href=URL.createObjectURL(new Blob(chunks,{type:type.split(';')[0]}));
    a.download=name; document.body.appendChild(a); a.click(); a.remove(); setTimeout(()=>URL.revokeObjectURL(a.href),60000);
    console.info('rec: saved '+name+' ('+(r.bytes/1e6).toFixed(1)+' MB)');};
  mr.start(1000); rec=r; recShow(); r.timer=setInterval(recShow,1000);}
function recStop(){if(!rec) return; clearInterval(rec.timer); rec.mr.stop(); rec=null; recShow();}
function recShow(){const b=$('recBtn'); b.classList.toggle('on',!!rec);
  if(!rec){b.textContent='Rec'; return;}
  const s=Math.floor((performance.now()-rec.t0)/1000);
  b.textContent=`■ ${Math.floor(s/60)}:${String(s%60).padStart(2,'0')} · ${Math.round(rec.bytes/1e6)} MB`;}
function recFrame(w,h){const W=recC.width, H=recC.height, g=recX;
  g.setTransform(1,0,0,1,0,0); g.fillStyle='#000'; g.fillRect(0,0,W,H);
  if(!w||!h) return;
  // the same transform as on screen (digital zoom, also halfway through its transition), about the middle
  const t=getComputedStyle(img).transform, m=t&&t!=='none'?new DOMMatrix(t):new DOMMatrix();
  g.setTransform(new DOMMatrix().scale(W/w,H/h).translate(w/2,h/2).multiply(m).translate(-w/2,-h/2));
  if($('wait').hidden&&img.complete&&img.naturalWidth) try{g.drawImage(img,0,0,w,h);}catch(_){}
  g.drawImage(cv,0,0,w,h); g.setTransform(1,0,0,1,0,0);}
$('recBtn').onclick=()=>rec?recStop():recStart();
addEventListener('keydown',e=>{if((e.key==='r'||e.key==='R')&&!e.ctrlKey&&!e.metaKey&&!e.altKey&&!/INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName)) rec?recStop():recStart();});
addEventListener('beforeunload',e=>{if(rec){e.preventDefault(); e.returnValue='';}});   // leaving would lose the recording
// ---- speech: a bubble on the head of whoever said it; a sentence whose speaker is not in view
// becomes a caption under the readout. Whose sentence it is comes from the people service
// (saidBy, see "people" above), which judges it at the moment it was spoken; the bubble sits on
// that person's box, or on the box of the voice's track while it has no person yet.
const FINAL_MS=6000;                   // how long a final text stays
const LOST_MS=1000, DROP_MS=4000;      // a bubble hides when its person is out of the picture this long; track forgotten
const SAY_WAIT_MS=800;                 // a new sentence waits this long for the people service before it shows as a caption
const utts=new Map();                  // utt -> {utt, text, final, t, first, source, deg, ...}
let speech=null;                       // the latest utterance (the transcript's live line)
window.kitSpeech={get tracks(){return tracks}, utts, saidBy};   // read-only look for debugging (console)
const saidOf=u=>saidBy.get(u.source+'|'+u.utt)||null;
function ownerTrack(u,now){  // the box of whoever said u, if they are in the picture
  const sb=saidOf(u); if(!sb) return null;
  const fresh=t=>now-t.seenT<=LOST_MS;
  return (sb.pid!=null&&tracks.find(t=>t.pid===sb.pid&&fresh(t)))
       ||(sb.track!=null&&tracks.find(t=>t.id===sb.track&&fresh(t)))||null;}
// The deck's own speech streams (transcriber inputs): the speaking person, and a second
// person talking at the same time (doa_live --speech2-to, only while there is one).
const DECK=new Set(['tcp:5701','tcp:5703']);
function colDeg(u){  // bearing (deck frame, now) of picture column u (0..1), from /sound cols_deg
  const c=snd&&snd.cols_deg; if(!c||c.length<2) return null;
  const x=Math.min(Math.max(u,0),1)*(c.length-1), i=Math.min(Math.floor(x),c.length-2), f=x-i;
  return ((c[i]+f*wrapDeg(c[i+1]-c[i]))%360+360)%360;}
function sayDeg(r){  // the bearing the sentence r came from (deck frame, now), or null
  // Each deck stream is steered at one person ("deg", the bearing then; "deg_now", turned with
  // the deck since), but the filter turns a talker 20-40 deg away down by only a few dB, so a
  // stream steered at A also transcribes B. "doa" (receiver) has the heat map's peaks while it
  // was said: the steered bearing holds if one of them is there (also when two talk at once),
  // else the sentence goes to the strongest one.
  const deg=r.deg_now??r.deg, pk=r.doa&&r.doa.peaks;
  if(!pk||!pk.length) return deg;
  if(deg!=null&&pk.some(([d,rel])=>rel>=0.35&&Math.abs(wrapDeg(d-deg))<=STEER_TOL)) return deg;
  return pk[0][0];}
const STEER_TOL=15;   // deg: a heard peak this near the steered bearing is its talker
function markCopies(){  // the same sentence from both deck streams (the other one's talker leaked in): hide one
  const us=[...utts.values()].filter(u=>u.text&&u.t1n!=null);
  const who=x=>{const s=saidOf(x); return !s?'':s.pid!=null?'p'+s.pid:s.track!=null?'t'+s.track:'';};   // as the people service has it
  for(const u of us) u.copy=false;
  for(let i=0;i<us.length;i++) for(let j=i+1;j<us.length;j++){const u=us[i], v=us[j];
    if(u.source===v.source||who(u)!==who(v)||u.copy||v.copy) continue;
    const ov=Math.min(u.t1n,v.t1n)-Math.max(u.t0n,v.t0n), short=Math.min(u.t1n-u.t0n,v.t1n-v.t0n);
    if(ov<0.5*short) continue;
    // keep the one whose stream was steered where it came from; else the first stream's
    const lose=u.moved!==v.moved?(u.moved?u:v):(u.source==='tcp:5703'?u:v);
    lose.copy=true;}}
// "follow me" / "watch Anna" (voice, /modes "watch"): the deck stays on one person, and their
// bubble only gets sentences that came from their direction, not ones from elsewhere that the
// bearing or the people service gave them.
const WATCH_TOL=20;   // deg beyond the half width of their box
function watchedTrack(now){const w=snd&&snd.modes&&snd.modes.watch; if(!w) return null;
  return tracks.find(t=>t.pid===w.pid&&now-t.seenT<=LOST_MS)||null;}
function fromTrack(u,tr){  // did sentence u come from where track tr's box is?
  if(u.deg==null) return false;                              // no bearing: not sure it was them
  const a=colDeg(tr.box[0]), b=colDeg(tr.box[2]); if(a==null||b==null) return true;   // no geometry yet
  const half=Math.abs(wrapDeg(b-a))/2, c=(a+wrapDeg(b-a)/2+360)%360;
  return Math.abs(wrapDeg(u.deg-c))<=half+WATCH_TOL;}
function wrapText(text,maxW){const words=text.split(/\s+/), lines=[]; let cur='';
  for(const wd of words){const t=cur?cur+' '+wd:wd; if(ctx.measureText(t).width>maxW&&cur){lines.push(cur); cur=wd;} else cur=t;}
  if(cur) lines.push(cur); return lines.length>3?['…'+lines.slice(-3)[0]].concat(lines.slice(-2)):lines;}
// Bubbles: each frame works out where every body should sit (beside its speaker, at chin height,
// moved aside just enough not to overlap another), then each body eases towards that spot. No springs,
// so nothing overshoots or wobbles: a body slides there and stops. Its tail's tip stays on the head,
// so while the body is aside the tail stretches.
const BUB={TAU:0.16, ITER:24};               // easing time constant (s); passes of the overlap solve
const bubSim=new Map();                      // tid -> {x,y,side}: where each body is now
// The layout is worked out again every frame from jittery boxes, so every either/or in it (push two
// bubbles apart sideways or up/down, dodge a head upwards or downwards) remembers what it chose and
// only changes its mind when the other way is clearly better. Without that, two bubbles that just
// touch flip between the two answers frame by frame and the bodies jump back and forth.
const bubPair=new Map();                     // "tidA|tidB" -> {ax:'x'|'y', aFirst, t}: how a pair is kept apart
const BUB_MEM_MS=1500;                       // a choice is forgotten when unused this long
let simT=null;
function drawBubbles(w,h,now){
  const on=$('showSpeech').checked, per=new Map(), wt=watchedTrack(now); let newest=null;
  // the part of the picture on screen: all of it, or the digitally zoomed view (the canvas is scaled
  // and cut by CSS together with the picture), so bubbles stay inside what is visible
  const zp=zoomNow.split(',').map(Number), Z=zp[0]>1?zp[0]:1, zx=Z>1?zp[1]||0:0, zy=Z>1?zp[2]||0:0;
  const V={x0:w*(0.5-0.5/Z+zx), x1:w*(0.5+0.5/Z+zx), y0:h*(0.5-0.5/Z+zy), y1:h*(0.5+0.5/Z+zy)};
  const seen=b=>{const cx=(b[0]+b[2])/2*w, cy=(b[1]*0.8+b[3]*0.2)*h; return cx>V.x0&&cx<V.x1&&cy>V.y0&&cy<V.y1;};
  if(on) for(const u of utts.values()){
    if(!u.text||u.copy||now-u.t>FINAL_MS) continue;
    if(!saidOf(u)&&now-u.first<SAY_WAIT_MS) continue;   // the people service hasn't judged it yet
    if(!newest||u.utt>newest.utt) newest=u;
    const tr=ownerTrack(u,now); if(!tr) continue;      // nobody, or they are out of the picture
    if(!seen(tr.box)) continue;               // zoomed in: they are outside the view
    if(tr===wt&&!fromTrack(u,tr)) continue;   // following this person: only what came from their direction
    const p=per.get(tr.id); if(!p||u.utt>p.u.utt) per.set(tr.id,{u,tr});}
  const inView=!!newest&&[...per.values()].some(p=>p.u===newest);
  const sub=$('sub'), showSub=!!(newest&&!inView);   // the newest sentence has no one in view to sit on
  if(sub.hidden===showSub){sub.hidden=!showSub;}
  const said=newest&&(newest.tr||newest.text);
  if(showSub&&$('subTxt').textContent!==said){$('subTxt').textContent=said;
    const from=newest.deg??(snd?snd.peak_deg:null);   // where its stream was listening, else the loudest sound
    const who=(saidOf(newest)||{}).label;
    $('subDir').textContent=(who?who+(from!=null?' · ':''):'')+(from!=null?'from '+dirText(from):'');}
  const fs=Math.max(15,Math.round(w/40))/Z, lh=fs*1.25, tail=fs*1.1, M=6/Z;   // same size on screen when zoomed
  // where each body wants to be: beside its speaker, on the side with more room
  const items=[];
  // beside the speaker, not over a face: on the side of their box with more free room up to the next
  // person or the picture's edge (it keeps its side until the other has clearly more); the tail from the
  // bubble's side to their shoulder. With no room on either side: above their head (below at the top).
  const others=tracks.filter(t=>now-t.seenT<=LOST_MS);
  const need=fs*7.5;
  for(const [tid,p] of per){
    const u=p.u; ctx.font=bubbleFont(fs);
    const [x1,y1,x2,y2]=p.tr.box, bwid=(x2-x1)*w, bh0=(y2-y1)*h;
    const st=bubSim.get(tid)||{x:null,y:0,side:null,below:false};
    let limR=V.x1, limL=V.x0;                     // the next person's box at head height, each way
    for(const o of others){ if(o===p.tr||!o.box) continue;
      const [a1,b1,a2,b2]=o.box; if(b2*h<y1*h||b1*h>y1*h+bh0*0.45) continue;
      if(a1>=x2-0.02) limR=Math.min(limR,a1*w); else if(a2<=x1+0.02) limL=Math.max(limL,a2*w);}
    const roomR=limR-x2*w-tail*0.6-2*M, roomL=x1*w-limL-tail*0.6-2*M;
    const fits=(sd,ex=0)=>(sd==='r'?roomR:roomL)>=need+ex;
    if(st.side==null||st.side==='a'||!fits(st.side)||(st.side==='r'?roomL>roomR+fs*4:roomR>roomL+fs*4)){
      const ex=st.side==='a'?fs*2:0;              // from above the head back to the side only with room to spare
      st.side=fits('r',ex)||fits('l',ex)?(roomR>=roomL?'r':'l'):'a';}
    const size=room=>{const lines=wrapText(u.tr||u.text,Math.max(fs*5,Math.min((V.x1-V.x0)*0.36,420/Z,room-2*fs*0.95)));
      const tw=Math.max(...lines.map(l=>ctx.measureText(l).width)), th=fs+(lines.length-1)*lh;
      return {lines,bw:tw+2*fs*0.95,bh:th+2*fs*0.7+(u.final?0:fs*0.6)};};   // a partial keeps room for its dots
    let {lines,bw,bh}=size(st.side==='r'?roomR:st.side==='l'?roomL:V.x1-V.x0);
    if(st.side!=='a'&&bw>(st.side==='r'?roomR:roomL)){   // a long word doesn't fit beside them: above
      st.side='a'; ({lines,bw,bh}=size(V.x1-V.x0));}
    st.own=p.tr;
    if(st.side==='a'){                            // above the head, or below it when there is no room above
      const cx=(x1+x2)/2*w, top=y1*h, aboveY=top-fs*0.35-tail-bh;
      st.below=st.below?aboveY<V.y0+M+fs:aboveY<V.y0+M;
      st.tipX=cx; st.tipY=st.below?top+bh0*0.3:top-fs*0.35;          // below: from the chin, onto the chest
      st.tgx=Math.min(Math.max(cx-bw/2,V.x0+M),V.x1-bw-M);
      st.tgy=st.below?st.tipY+tail:st.tipY-tail-bh;
    }else{
      st.edge=st.side==='r'?x2*w+tail*0.6:x1*w-tail*0.6;          // the body stays outside their box
      st.tipX=st.side==='r'?x2*w-bwid*0.1:x1*w+bwid*0.1;          // at the shoulder, just inside the box
      st.tipY=y1*h+Math.min(bh0*0.18,fs*2.2);                      // about chin height
      st.tgx=st.side==='r'?st.edge:st.edge-bw;
      st.tgy=st.tipY-bh*0.6;}
    if(st.x==null){st.x=st.tgx; st.y=st.tgy;}   // a new bubble starts where it belongs
    Object.assign(st,{u,lines,bw,bh,tid});
    bubSim.set(tid,st); items.push(st);}
  for(const k of [...bubSim.keys()]) if(!per.has(k)) bubSim.delete(k);
  // layout: start every body on its spot, then move overlapping pairs apart, each by half the overlap,
  // along the axis where the overlap is smaller. Bubbles side by side are told apart by where their
  // speakers stand, not where the bodies are now, so the order of two bubbles does not flip mid-slide.
  const inside=st=>{   // the view wins over everything: never (partly) out of the picture
    st.lx=Math.min(Math.max(st.lx,V.x0+M),V.x1-st.bw-M);
    st.ly=Math.min(Math.max(st.ly,V.y0+M),V.y1-st.bh-M);};
  const keep=st=>{   // on the tail's side (the tail is what reaches the speaker), inside the view
    if(st.side==='r') st.lx=Math.max(st.lx,st.edge);
    else if(st.side==='l') st.lx=Math.min(st.lx,st.edge-st.bw);
    else st.ly=st.below?Math.max(st.ly,st.tipY+4):Math.min(st.ly,st.tipY-4-st.bh);
    inside(st);};
  const heads=others.filter(t=>t.box).map(t=>({t,x1:t.box[0]*w,x2:t.box[2]*w,y1:t.box[1]*h,
                                              y2:t.box[1]*h+(t.box[3]-t.box[1])*h*0.3}));
  const dodge=st=>{   // off other people's heads (the top of their boxes): up or down, whichever is less,
    if(!st.dg) st.dg=new Map();                    // and the same way as last frame unless the other is clearly less
    for(const hd of heads){ if(hd.t===st.own&&st.side==='a') continue;
      if(st.lx+st.bw<=hd.x1||st.lx>=hd.x2||st.ly+st.bh<=hd.y1||st.ly>=hd.y2) continue;
      const up=hd.y1-st.bh-4, dn=hd.y2+4, upOK=up>=V.y0+M, dnOK=dn+st.bh<=V.y1-M, cu=st.ly-up, cd=dn-st.ly;
      const was=st.dg.get(hd.t.id); let d=was&&now-was.t<BUB_MEM_MS?was.d:null;
      if(d==null||(d==='u'&&!upOK)||(d==='d'&&!dnOK&&upOK)) d=upOK&&(cu<=cd||!dnOK)?'u':'d';
      else if(d==='u'&&dnOK&&cd<cu-fs*2) d='d';
      else if(d==='d'&&upOK&&cu<cd-fs*2) d='u';
      st.dg.set(hd.t.id,{d,t:now});
      st.ly=d==='u'?up:dn; keep(st);}};
  // a fixed order (the pairwise solve below depends on it), not "whoever spoke last"
  items.sort((a,b)=>String(a.tid)<String(b.tid)?-1:String(a.tid)>String(b.tid)?1:0);
  for(const st of items){st.lx=st.tgx; st.ly=st.tgy; keep(st); dodge(st);}
  const m=fs*0.5;   // a small margin: bubbles keep a gap
  // which of A and B goes left (or up): by where their speakers are; ties by who spoke first
  const firstOf=(A,B,ax)=>ax==='x'?(A.tipX<B.tipX||(A.tipX===B.tipX&&A.u.t<B.u.t))
                                  :(A.tipY<B.tipY||(A.tipY===B.tipY&&A.u.t<B.u.t));
  for(let it=0;it<BUB.ITER;it++){let moved=false;
    for(let i=0;i<items.length;i++) for(let j=i+1;j<items.length;j++){
      const A=items[i], B=items[j];
      const ox=Math.min(A.lx+A.bw,B.lx+B.bw)-Math.max(A.lx,B.lx)+m, oy=Math.min(A.ly+A.bh,B.ly+B.bh)-Math.max(A.ly,B.ly)+m;
      if(ox<=0.5||oy<=0.5) continue; moved=true;
      // the axis with the smaller overlap, kept until the other one's is less than half of it; the
      // order along it kept until the speakers have clearly swapped places
      const key=A.tid+'|'+B.tid; let pr=bubPair.get(key);
      if(!pr||now-pr.t>BUB_MEM_MS){const ax=ox<oy?'x':'y'; pr={ax, aFirst:firstOf(A,B,ax)};}
      else if(pr.ax==='x'?oy<ox*0.5:ox<oy*0.5){pr.ax=pr.ax==='x'?'y':'x'; pr.aFirst=firstOf(A,B,pr.ax);}
      else{const d=pr.ax==='x'?B.tipX-A.tipX:B.tipY-A.tipY; if(pr.aFirst?d<-fs:d>fs) pr.aFirst=!pr.aFirst;}
      pr.t=now; bubPair.set(key,pr);
      const s=pr.aFirst?-1:1;
      if(pr.ax==='x'){A.lx+=s*ox/2; B.lx-=s*ox/2;} else {A.ly+=s*oy/2; B.ly-=s*oy/2;}
      keep(A); keep(B); dodge(A); dodge(B);}
    if(!moved) break;}
  for(const [k,pr] of bubPair) if(now-pr.t>BUB_MEM_MS) bubPair.delete(k);
  // motion: each body eases towards its spot (exponential, frame-rate independent): fast at first, then settles
  const dt=simT==null?0:Math.min(0.1,Math.max(0,(now-simT)/1000)); simT=now;
  const a=1-Math.exp(-dt/BUB.TAU);
  for(const st of items){
    st.x+=(st.lx-st.x)*a; st.y+=(st.ly-st.y)*a;
    if(Math.abs(st.lx-st.x)<0.3) st.x=st.lx; if(Math.abs(st.ly-st.y)<0.3) st.y=st.ly;
    // the tail side is a hard rule: the body never crosses its speaker, even mid-slide
    if(st.side==='r') st.x=Math.max(st.x,st.edge);
    else if(st.side==='l') st.x=Math.min(st.x,st.edge-st.bw);
    else st.y=st.below?Math.max(st.y,st.tipY+4):Math.min(st.y,st.tipY-4-st.bh);
    st.x=Math.min(Math.max(st.x,V.x0+M),V.x1-st.bw-M); st.y=Math.min(Math.max(st.y,V.y0+M),V.y1-st.bh-M);}
  // draw: oldest first, so the newest body is on top
  const dpr=window.devicePixelRatio||1;
  if(bub.width!==cv.width||bub.height!==cv.height){bub.width=cv.width; bub.height=cv.height;}
  for(const st of items.sort((a,b)=>a.u.t-b.u.t)){
    const {u,lines,bw,bh,x:bx,y:by,tipX,tipY}=st, P=bubblePath(bx,by,bw,bh,Math.min(bh/2,fs*1.05),tipX,tipY,fs);
    const g=bub.getContext('2d'); g.setTransform(dpr,0,0,dpr,0,0); g.clearRect(0,0,w,h);
    // the whole bubble at full strength on its own layer, then faded as one: no overlaps showing through
    g.save(); g.shadowColor='rgba(0,0,0,.45)'; g.shadowBlur=fs*1.4; g.shadowOffsetY=fs*0.35;      // depth below
    g.fillStyle='#fff'; g.fill(P); g.restore();
    const gr=g.createLinearGradient(0,by,0,by+bh); gr.addColorStop(0,'#ffffff'); gr.addColorStop(0.55,'#f7f7fa'); gr.addColorStop(1,'#dfe1ea');
    g.fillStyle=gr; g.fill(P);                                                                       // light from above
    g.save(); g.clip(P);                               // inner shadow: a frame around the bubble whose shadow falls inside
    const L=Math.min(bx,tipX)-fs*4, T=Math.min(by,tipY)-fs*4, R=Math.max(bx+bw,tipX)+fs*4, B=Math.max(by+bh,tipY)+fs*4;
    const F=new Path2D(); F.rect(L,T,R-L,B-T); F.addPath(P);
    g.shadowColor='rgba(30,30,60,.35)'; g.shadowBlur=fs*0.9; g.shadowOffsetY=-fs*0.3; g.fillStyle='#000'; g.fill(F,'evenodd');
    g.shadowColor='rgba(255,255,255,.9)'; g.shadowBlur=fs*0.5; g.shadowOffsetY=fs*0.2; g.fill(F,'evenodd');   // a soft highlight at the top
    g.restore();
    g.lineJoin='round'; g.lineWidth=Math.max(1.5,fs*0.1); g.strokeStyle='#1a1a1f'; g.stroke(P);       // ink outline
    const sb=saidOf(u);
    const nm=!$('showNames').checked?null:sb&&sb.pid!=null?{pid:sb.pid, label:sb.label}
            :st.own&&st.own.pid!=null?{pid:st.own.pid, label:st.own.plabel}:null;
    if(nm){   // who said it: a tag in their colour on the bubble's top edge
      g.font='700 '+Math.round(fs*0.62)+'px system-ui'; const ph=fs*0.86, pw=g.measureText(nm.label).width+fs*0.7, px=bx+fs*0.7, py=by-ph*0.55;
      g.fillStyle=pcol(nm.pid); g.beginPath(); g.roundRect(px,py,pw,ph,ph/2); g.fill(); g.lineWidth=Math.max(1,fs*0.06); g.strokeStyle='#1a1a1f'; g.stroke();
      g.fillStyle='#111'; g.textAlign='left'; g.textBaseline='middle'; g.fillText(nm.label,px+fs*0.35,py+ph/2+fs*0.03);}
    g.font=bubbleFont(fs); g.fillStyle=u.final?'#141418':'#7a7a85'; g.textAlign='center'; g.textBaseline='middle';
    lines.forEach((l,i)=>g.fillText(l,bx+bw/2,by+fs*0.7+fs/2+i*lh+fs*0.06));
    if(!u.final){   // a partial: three dots that pulse under the text, so it reads as still being heard
      const th=fs+(lines.length-1)*lh, dy=by+fs*0.7+th+fs*0.65;
      for(let k=0;k<3;k++){g.globalAlpha=0.3+0.7*Math.max(0,Math.sin(now/160-k*1.1));
        g.beginPath(); g.arc(bx+bw/2+(k-1)*fs*0.42,dy,fs*0.13,0,Math.PI*2); g.fill();}
      g.globalAlpha=1;}
    ctx.globalAlpha=u.final?Math.max(0,Math.min(1,(FINAL_MS-(now-u.t))/800)):1;
    ctx.drawImage(bub,0,0,w,h); ctx.globalAlpha=1;}}
const bub=document.createElement('canvas');
// a rounded rectangle and its tail as one outline, clockwise. The tail leaves the top or bottom edge
// (whichever faces the tip) as a short neck, waists in, and ends in a soft point on the tip. A tip far
// to the side makes the tail longer and more slanted, which is how a stretched tail looks.
function bubblePath(x,y,W,H,r,tipX,tipY,fs){
  if(tipX<x||tipX>x+W) return bubblePathSide(x,y,W,H,Math.min(r,fs*0.7),tipX,tipY,fs);
  const bw2=Math.min(fs*0.8,(W-2*r)/2-1), below=tipY<y, e=below?y:y+H, s=below?-1:1;
  const Lv=Math.max(4,Math.abs(tipY-e)), tx=Math.min(Math.max(tipX,x+r+bw2),x+W-r-bw2), P=new Path2D();
  const ny=e+s*Lv*0.1, ty=tipY-s*Lv*0.55;   // the neck leaves the edge; the sides come in to the tip
  P.moveTo(x+r,y);
  if(below){P.lineTo(tx-bw2,y);
    P.bezierCurveTo(tx-bw2*0.6,ny, tipX-bw2*0.2,ty, tipX,tipY);
    P.bezierCurveTo(tipX+bw2*0.2,ty, tx+bw2*0.6,ny, tx+bw2,y);}
  P.lineTo(x+W-r,y); P.arcTo(x+W,y,x+W,y+r,r); P.lineTo(x+W,y+H-r); P.arcTo(x+W,y+H,x+W-r,y+H,r);
  if(!below){P.lineTo(tx+bw2,y+H);
    P.bezierCurveTo(tx+bw2*0.6,ny, tipX+bw2*0.2,ty, tipX,tipY);
    P.bezierCurveTo(tipX-bw2*0.2,ty, tx-bw2*0.6,ny, tx-bw2,y+H);}
  P.lineTo(x+r,y+H); P.arcTo(x,y+H,x,y+H-r,r); P.lineTo(x,y+r); P.arcTo(x,y,x+r,y,r); P.closePath();
  return P;}
// the same with the tail leaving the left or right edge (the tip is beside the body)
function bubblePathSide(x,y,W,H,r,tipX,tipY,fs){
  const left=tipX<x, e=left?x:x+W, s=left?-1:1, bw2=Math.max(2,Math.min(fs*0.6,(H-2*r)/2-1));
  const Lh=Math.max(4,Math.abs(tipX-e)), ty=Math.min(Math.max(tipY,y+r+bw2),y+H-r-bw2), P=new Path2D();
  const nx=e+s*Lh*0.1, tx=tipX-s*Lh*0.55;
  P.moveTo(x+r,y); P.lineTo(x+W-r,y); P.arcTo(x+W,y,x+W,y+r,r);
  if(!left){P.lineTo(x+W,ty-bw2);
    P.bezierCurveTo(nx,ty-bw2*0.6, tx,tipY-bw2*0.2, tipX,tipY);
    P.bezierCurveTo(tx,tipY+bw2*0.2, nx,ty+bw2*0.6, x+W,ty+bw2);}
  P.lineTo(x+W,y+H-r); P.arcTo(x+W,y+H,x+W-r,y+H,r); P.lineTo(x+r,y+H); P.arcTo(x,y+H,x,y+H-r,r);
  if(left){P.lineTo(x,ty+bw2);
    P.bezierCurveTo(nx,ty+bw2*0.6, tx,tipY+bw2*0.2, tipX,tipY);
    P.bezierCurveTo(tx,tipY-bw2*0.2, nx,ty-bw2*0.6, x,ty-bw2);}
  P.lineTo(x,y+r); P.arcTo(x,y,x+r,y,r); P.closePath();
  return P;}
const bubbleFont=fs=>`700 ${fs}px "Comic Neue","Comic Sans MS",${FONT}`;
document.fonts.load('700 16px "Comic Neue"').catch(()=>{});   // canvas text does not load a font by itself
// ---- Whisper (transcriber.py via /speech?all): finals and partials of the deck mics, raw runs for the bench
let lastAsr=-1e9;
new EventSource('/speech?all').onmessage=e=>{let r; try{r=JSON.parse(e.data);}catch(_){return;}
  if(r&&r.type==='raw'){addRaw(r); return;}
  if(!r||(r.type!=='partial'&&r.type!=='final')||!DECK.has(r.source)) return;
  const now=performance.now(); lastAsr=now;
  for(const [k,v] of utts) if(now-v.t>FINAL_MS) utts.delete(k);
  let u=utts.get(r.utt);
  const item=heard.find(x=>x.utt===r.utt);
  if(r.type==='final'&&!r.text){   // nothing usable, or (two talkers) the other stream had it louder
    if(u&&(!u.final||r.retracted)){utts.delete(r.utt); if(speech===u) speech=null;}
    if(item&&r.retracted) heard.splice(heard.indexOf(item),1);
    showTx(); return;}
  if(r.type==='partial'&&u&&u.final) return;   // late partial
  if(r.revised){   // a final again, with a sentence of the other talker cut out: update in place
    if(u) Object.assign(u,{text:r.text, tr:null});
    if(item){item.text=r.text; item.tr=null; translate(r.text).then(tr=>{if(tr){item.tr=tr; if(u) u.tr=tr; showTx();}});}
    showTx(); return;}
  if(!u){u={utt:r.utt, first:now}; utts.set(r.utt,u);}
  const deg=sayDeg(r), steer=r.deg_now??r.deg;   // where it came from: for the caption and "watch"
  Object.assign(u,{text:r.text, final:r.type==='final', t:now, deg, source:r.source,
    moved:steer!=null&&deg!==steer, t0n:r.t_start_ns, t1n:r.t_end_ns}); speech=u;   // speech: the latest, for the transcript
  markCopies();
  if(u.final&&!u.copy){const it={utt:r.utt, source:r.source, text:r.text, t:new Date().toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'})}, sp=u;
    heard.unshift(it); heard.length=Math.min(heard.length,30);
    translate(r.text).then(tr=>{if(tr&&it.text===r.text){it.tr=tr; sp.tr=tr; showTx();}});}
  showTx();};
// ---- transcript in the main window (Bench: View > Transcript)
const heard=[];
function showTx(){const box=$('tx'); box.hidden=!$('showTx').checked; if(box.hidden) return;
  const p=speech&&!speech.final?`<li><time>now</time><span class="p">${esc(speech.text)}</span></li>`:'';
  const who=x=>{const s=saidOf(x);   // whose it is, as the people service has it
    return s?`<span class="who" style="color:${pcol(s.pid)}">${esc(s.label||'?')}</span>`:'';};
  $('txList').innerHTML=p+heard.map(x=>`<li><time>${x.t}</time><span>${who(x)}${esc(x.tr||x.text)}${x.tr?`<span class="o">${esc(x.text)}</span>`:''}</span></li>`).join('')
    ||'<li class="none">Nothing said yet</li>';}
// ---- translation with the browser's on-device Translator API (Chrome 138+), finals only
let trObj=null, trKey='';
const trState=t=>{$('trState').textContent=t;};
async function translator(){
  const src=setDef&&setDef.values.language||'en', tgt=$('trLang').value;
  if(tgt==='off'||tgt===src){trState(tgt==='off'?'':'same language'); return null;}
  if(!('Translator' in self)){trState('not supported in this browser'); return null;}
  const key=src+'>'+tgt; if(trKey===key&&trObj) return trObj;
  try{const av=await Translator.availability({sourceLanguage:src,targetLanguage:tgt});
    if(av==='unavailable'){trState(`${src} → ${tgt} not available`); return null;}
    trState(av==='available'?'':'downloading');
    trObj=await Translator.create({sourceLanguage:src,targetLanguage:tgt,
      monitor(m){m.addEventListener('downloadprogress',e=>trState(`downloading ${Math.round(e.loaded*100)}%`));}});
    trKey=key; trState(`${src} → ${tgt}`); return trObj;}
  catch(e){trState('could not start: '+e.message); trObj=null; trKey=''; return null;}}
async function translate(text){const t=await translator(); if(!t) return null; try{return await t.translate(text);}catch(e){return null;}}
$('trLang').addEventListener('change',()=>{trObj=null; trKey=''; translator();});   // a click: may download the language
async function trCheck(){   // the state without starting anything (no download without a click)
  const src=setDef&&setDef.values.language||'en', tgt=$('trLang').value;
  if(tgt==='off'||tgt===src){trState(tgt==='off'?'':'same language'); return;}
  if(!('Translator' in self)){trState('not supported in this browser'); return;}
  try{const av=await Translator.availability({sourceLanguage:src,targetLanguage:tgt});
    trState(av==='available'?`${src} → ${tgt}`:av==='unavailable'?`${src} → ${tgt} not available in this browser`:'pick the language again to download it');}
  catch(e){trState('');}}
const rawEl=$('raw'), rawAll=[], rawSeen=new Set();
const srcLabel=s=>s==='tcp:5701'?'deck':s==='tcp:5703'?'deck 2':s==='tcp:5700'?'laptop':s;
const fmtT=w=>new Date(w*1000).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',second:'2-digit'});
function rawShown(r){
  if(!DECK.has(r.source)&&!$('rawLaptop').checked) return false;
  if(r.kind==='partial'&&!$('rawPartials').checked) return false;
  const kept=(r.segments||[]).some(x=>x.kept);
  return kept||r.kind==='partial'||$('rawRejected').checked;}
function rawItem(r){
  const segs=r.segments||[], kept=segs.some(x=>x.kept), li=document.createElement('li');
  li.className='k-'+r.kind+(r.kind==='final'&&!kept?' none':'');
  const kind=r.kind==='vad_drop'?'vad drop':r.kind==='final'&&!kept?'rejected':r.kind;
  let body='';
  if(segs.length) body=segs.map(x=>`<span class="seg ${x.kept?'kept':'drop'}">${esc(x.text||'')}`+
     `<small>${x.avg_logprob.toFixed(2)} / ${x.no_speech_prob.toFixed(2)}${x.why?' · '+esc(x.why):''}</small></span>`).join('');
  else if(r.kind==='final') body='<span class="why">Whisper returned nothing</span>';
  else if(r.why) body=(r.text?`<span class="seg drop">${esc(r.text)}</span>`:'')+`<span class="why">${esc(r.why)}</span>`;   // crosstalk: the cut sentence and why
  const meta=[r.audio_s!=null?r.audio_s.toFixed(1)+' s':null, r.peak_dbfs!=null?`peak ${r.peak_dbfs} dBFS`:null,
    r.language?`lang ${r.language}`:null, r.infer_ms!=null?r.infer_ms+' ms':null].filter(Boolean).join(' · ');
  li.innerHTML=`<time>${fmtT(r.wall_time)}</time><span class="src">${esc(srcLabel(r.source||''))}</span>`+
    `<span class="kind">${kind}</span><div>${body}</div>`+(meta?`<span class="meta">${meta}</span>`:'');
  return li;}
function rawCount(){const f=rawAll.filter(r=>r.kind==='final'), ok=f.filter(r=>(r.segments||[]).some(x=>x.kept)).length;
  const xt=rawAll.filter(r=>r.kind==='crosstalk').length;
  $('rawTag').textContent=`${ok} kept · ${f.length-ok} rejected · ${rawAll.filter(r=>r.kind==='vad_drop').length} VAD drops`+
    (xt?` · ${xt} cut as the other talker's`:'');}
function addRaw(r,bulk){
  const key=[r.source,r.utt,r.kind,r.wall_time].join('|'); if(rawSeen.has(key)) return; rawSeen.add(key);
  rawAll.push(r); if(rawAll.length>400) rawAll.shift();
  if(bulk) return;
  if(DECK.has(r.source)) lastAsr=performance.now();
  rawCount(); if(!rawShown(r)) return;
  const stick=rawEl.scrollHeight-rawEl.scrollTop-rawEl.clientHeight<40, e=rawEl.querySelector('.empty'); if(e) e.remove();
  rawEl.appendChild(rawItem(r)); while(rawEl.children.length>400) rawEl.firstChild.remove();
  if(stick) rawEl.scrollTop=rawEl.scrollHeight;}
function rawRender(){const items=rawAll.filter(rawShown).map(rawItem); rawEl.replaceChildren(...items);
  if(!items.length) rawEl.innerHTML='<li class="empty">nothing yet</li>'; rawEl.scrollTop=rawEl.scrollHeight; rawCount();}
for(const id of ['rawRejected','rawPartials','rawLaptop']) $(id).addEventListener('change',rawRender);
fetch('/whisper/raw.json').then(r=>r.json()).then(a=>{a.forEach(r=>addRaw(r,true)); rawRender();}).catch(()=>{});
const vpct=db=>Math.max(0,Math.min(100,(db+90)/80*100));
async function vadPoll(){let ok=false; try{const s=await (await fetch('/whisper/stats.json')).json(); ok=true;
  $('vadLvl').style.width=vpct(s.level_db)+'%'; $('vadThr').style.left=vpct(s.threshold_db)+'%';
  $('vadM').className='vadm'+(s.speaking?' on':'');
  $('vadTxt').textContent=`${s.level_db} dB / ${s.threshold_db}${s.speaking?' · speech':''}`;}
 catch(e){$('vadTxt').textContent='transcriber not reachable';}
 led('lAsr',ok,ok?'':'down');
 setTimeout(vadPoll,ok&&!bench()?1000:300)}
vadPoll();
// ---- settings (live_settings.py): saved on the Jetson, applied at once
let setDef=null;
function langShow(l){for(const b of document.querySelectorAll('.lang button')) b.classList.toggle('on',b.dataset.lang===l);}
for(const b of document.querySelectorAll('.lang button')) b.onclick=()=>{langShow(b.dataset.lang); setSend({language:b.dataset.lang});};
function setRender(d){
  const langWas=setDef&&setDef.values.language; setDef=d; langShow(d.values.language);
  if(langWas!==d.values.language){trObj=null; trKey=''; trCheck();}
  $('setTag').textContent=d.changed.length?`${d.changed.length} changed`:'defaults';
  $('setNote').textContent=d.whisper_error||'';
  const groups={}; for(const f of d.schema)(groups[f.group]=groups[f.group]||[]).push(f);
  $('sets').innerHTML=Object.entries(groups).map(([g,fs])=>`<div class="sgrp"><h3>${esc(g)}</h3>`+fs.map(f=>{
    const v=d.values[f.key], id='s_'+f.key; let ctl;
    if(f.kind==='num'){const [lo,hi,st]=f.options;
      ctl=`<input type="range" min="${lo}" max="${hi}" step="${st}" value="${v}" data-k="${f.key}">`+
          `<input type="number" id="${id}" min="${lo}" max="${hi}" step="${st}" value="${v}" data-k="${f.key}">`;}
    else if(f.kind==='select') ctl=`<select id="${id}" data-k="${f.key}">`+f.options.map(o=>`<option${o===v?' selected':''}>${esc(o)}</option>`).join('')+'</select>';
    else ctl=`<input type="text" id="${id}" value="${esc(v??'')}" data-k="${f.key}" placeholder="(none)">`;
    return `<div class="set${d.changed.includes(f.key)?' changed':''}" title="default: ${esc(f.default)}"><label for="${id}">${esc(f.label)}</label>`+
      `<div class="ctl">${ctl}</div><p>${esc(f.help)}</p></div>`;}).join('')+'</div>').join('');}
async function setSend(body){try{const r=await fetch('/settings',{method:'POST',body:JSON.stringify(body)});
    if(!r.ok){$('setNote').textContent=await r.text(); return;} setRender(await r.json());}
  catch(e){$('setNote').textContent='not saved: '+e;}}
$('sets').addEventListener('input',e=>{const k=e.target.dataset.k; if(!k||e.target.type==='text') return;
  for(const el of document.querySelectorAll(`#sets [data-k="${k}"]`)) if(el!==e.target) el.value=e.target.value;});
$('sets').addEventListener('change',e=>{const k=e.target.dataset.k; if(k) setSend({[k]:e.target.value});});
$('setReset').onclick=()=>{if(confirm('Reset every setting to its default?')) setSend({reset:true});};
fetch('/settings').then(r=>r.json()).then(setRender).catch(()=>{$('sets').innerHTML='<div class="state">settings not available</div>';});
setInterval(()=>{if(!document.querySelector('#sets :focus')) fetch('/settings').then(r=>r.json()).then(d=>{
  if(JSON.stringify(d.values)!==JSON.stringify(setDef&&setDef.values)||d.whisper_error!==(setDef&&setDef.whisper_error)) setRender(d);}).catch(()=>{});},5000);
// ---- detections: "People only" keeps just the person boxes (and the sound source among them)
const peopleOnly=()=>$('peopleOnly').checked;
const shown=r=>peopleOnly()?r.detections.filter(d=>d.name==='person'):r.detections;
for(const el of document.querySelectorAll('.opts input, .rawbar input')){
  const v=localStorage.getItem('kit2026.'+el.id); if(v!=null) el.checked=v==='1';
  el.addEventListener('change',()=>{localStorage.setItem('kit2026.'+el.id,el.checked?'1':'0'); showTx();});}
for(const el of document.querySelectorAll('.keep')){
  const v=localStorage.getItem('kit2026.'+el.id); if(v!=null) el.value=v;
  el.addEventListener('input',()=>{localStorage.setItem('kit2026.'+el.id,el.value); rngShow(); buildSound();});}
function rngShow(){$('sndOpV').textContent=Math.round(sndOp()*100)+'%'; $('sndThrV').textContent=$('sndThr').value;
  $('sndGamV').textContent=(+$('sndGam').value).toFixed(1); $('sndGlowV').textContent=+$('sndGlow').value?$('sndGlow').value+' s':'off';}
$('sndReset').onclick=()=>{   // the sound display back to its defaults
  for(const k of Object.keys(localStorage)) if(/^kit2026\.(snd|peakLine|showOnsets)/.test(k)&&k!=='kit2026.sndStyle') localStorage.removeItem(k);
  for(const el of document.querySelectorAll('#sndPal,#sndGam,#sndGlow,#sndBlend')) el.tagName==='SELECT'?el.selectedIndex=0:el.value=el.defaultValue;
  for(const id of ['sndHeight','sndSmooth','sndInBoxes','peakLine','showOnsets']) $(id).checked=$(id).defaultChecked;
  sliders(); rngShow(); buildSound();};
rngShow(); showTx();
if(Q.has('people')) $('peopleOnly').checked=true;
// ---- people with identities (camera_receiver.py --people, software/tracking): a name on each
// person box, who spoke when, and whose sentence each line and bubble is. These are the same
// decisions the people service logs (conversations/*.jsonl), so page and log agree.
const PCOL=['#4e9be6','#3cc48c','#e8566f','#a07ae6','#e0b93c','#53c9d8','#f0a3c8','#c2c2c2'];
const pcol=pid=>pid==null?MUT:PCOL[(pid-1)%PCOL.length];
let ppl=null, pplT=0, idsSig='';
const pplOn=()=>!!ppl&&performance.now()-pplT<3000;
const hms=w=>new Date(w*1000).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',second:'2-digit'});
function spkShow(){
  const box=$('spk'); box.hidden=!$('showSpk').checked||!pplOn(); if(box.hidden) return;
  $('spkNow').textContent=ppl.speaker_label?'now: '+ppl.speaker_label:'';
  const ids=ppl.identities||[], sig=JSON.stringify(ids.map(i=>[i.pid,i.label,Math.round(i.talk_s),i.track!=null]))+ppl.speaker_pid;
  if(sig!==idsSig){idsSig=sig;
    $('spkIds').innerHTML=ids.map(i=>`<button data-pid="${i.pid}" class="${ppl.speaker_pid===i.pid?'talk':''}">`+
      `<i style="background:${pcol(i.pid)}"></i>${esc(i.label)}<small>${Math.round(i.talk_s)} s${i.track!=null?'':' · away'}</small></button>`).join('')
      ||'<span class="state">Nobody recognised yet</span>';}
  // timeline: the last 2 minutes, one bar per turn in the speaker's colour (grey: a voice without a person yet)
  const c=$('spkTl'), W=c.clientWidth, H=c.clientHeight; if(!W) return;
  const g=fit(c,W,H), span=120, t1=Date.now()/1000, t0=t1-span, X=t=>(t-t0)/span*W;
  g.fillStyle='#232428'; g.fillRect(0,4,W,H-20);
  for(const u of ppl.turns||[]){if(u.wall1<t0) continue;
    g.fillStyle=pcol(u.pid); g.fillRect(X(Math.max(u.wall0,t0)),4,Math.max(2,X(u.wall1)-X(Math.max(u.wall0,t0))),H-20);}
  g.fillStyle=MUT; g.font='10px '+MONO; g.textBaseline='bottom';
  for(let k=0;k<=4;k++){const x=k/4*W; g.textAlign=k===0?'left':k===4?'right':'center'; g.fillText(k===4?'now':`-${(4-k)*30}s`,x,H);}
  $('spkTurns').innerHTML=(ppl.turns||[]).slice(-10).reverse().map(u=>`<li><span>${hms(u.wall0)}</span>`+
    `<b style="color:${pcol(u.pid)}">${esc(u.label)}</b><span>${u.dur.toFixed(1)} s</span></li>`).join('')
    ||'<li class="none">Nobody has spoken yet</li>';}
$('spkIds').onclick=e=>{const b=e.target.closest('button'); if(!b) return;
  const name=prompt('Name for this person:'); if(name==null) return;
  fetch('/people/name',{method:'POST',body:JSON.stringify({pid:+b.dataset.pid,name})}).then(()=>{idsSig='';});};
async function pplPoll(){let ok=false;
  try{const r=await fetch('/people.json'); if(r.ok){ppl=await r.json(); pplT=performance.now(); ok=true;
    addSaid(ppl.said); spkShow();}}
  catch(e){}
  if(!ok){ppl=null; $('spk').hidden=true;}
  setTimeout(pplPoll,ok?250:5000);}
pplPoll();
$('showSpk').addEventListener('change',spkShow);
new EventSource('/detections').onmessage=e=>{last=JSON.parse(e.data); lastT=performance.now();};
requestAnimationFrame(draw);
}
</script></body></html>"""


class FollowState:
    """The page's "Turn to the speaker" switch and what software/servo/follow_speaker.py
    reports back. The switch reaches the follower inside every /sound event ("follow");
    the follower POSTs its state to /follow/status about twice a second. Off after every
    restart of the receiver, so the deck never starts turning by itself."""

    def __init__(self):
        self.enabled = False
        self.status: dict = {}
        self.t_status = None
        self.turn = None                # {"id", "deg", "t"}: the last turn request
        self._turn_id = 0
        self._lock = threading.Lock()

    def request_turn(self, deg):
        """Turn the deck by deg (+ = right, clockwise seen from above); None cancels a turn
        on the way. The follower takes it from /sound "follow" "turn" (shown for 10 s)."""
        with self._lock:
            self._turn_id += 1
            self.turn = {"id": self._turn_id, "deg": deg, "t": time.monotonic()}

    def report(self, status):
        with self._lock:
            self.status, self.t_status = status, time.monotonic()

    def snapshot(self):
        with self._lock:
            age = None if self.t_status is None else time.monotonic() - self.t_status
            out: dict = {"enabled": self.enabled, "running": age is not None and age < 3.0}
            if out["running"]:
                out.update(self.status)
            tr = self.turn
            if tr is not None and time.monotonic() - tr["t"] < 10.0:
                out["turn"] = {"id": tr["id"], "deg": tr["deg"],
                               "age": round(time.monotonic() - tr["t"], 2)}
            return out


ZOOMS = (1.0, 1.5, 2.0, 3.0)    # the page's digital zoom steps ("zoom in" / "zoom out")


class ModeState:
    """What the voice commands switched (software/voice/voice_commands.py, POST /modes), for
    the page: "marking" (orange box and speech bubbles on whoever speaks), "meeting" (the
    meeting transcript is being written; the page shows its transcript list), "sound" (the
    sound display: band, heat, glow or off; voice "heatmap on/off"), "transcript" (a meeting
    transcript that just ended: the page shows links to it on the voice status page), "watch"
    (the person "follow me" stays on: their bubble only gets what came from them), "zoom" (the
    page's digital zoom, 1-3; POST {"zoom": "in" | "out" | factor}), "pan" (where the zoomed
    view sits; POST {"pan": "up" | "down" | "left" | "right" | "center" | [x, y]}), and the last
    command heard ("voice"), which the page shows for a few seconds. "version" counts the
    changes: the page applies marking/meeting only when it changes, so its own checkboxes
    keep working in between. None = never set since the receiver started."""

    def __init__(self):
        self.marking = None
        self.meeting = None
        self.sound = None               # the sound display: band, heat, glow or off ("heatmap off")
        self.transcript = None          # {"name", "lines", "speakers", "id", "t"}: a meeting that ended
        self.watch = None               # {"pid", "label"}: "follow me" / "watch Anna"
        self.zoom = 1.0                 # the page's digital zoom: "zoom in" / "zoom out"
        self.pan = [0.0, 0.0]           # middle of the zoomed view, from the picture's centre
        self.pan_at_edge = False        # the last pan hit the edge of the picture
        self.voice = None               # {"heard", "command", "ok", "t"}
        self.version = 0
        self._lock = threading.Lock()

    def _clamp_pan(self):
        """Keep the zoomed view inside the picture: at zoom z the middle may move
        (z - 1) / (2 z) of the picture from its centre each way."""
        lim = (self.zoom - 1.0) / (2.0 * self.zoom)
        self.pan = [round(min(max(c, -lim), lim), 4) + 0.0 for c in self.pan]

    def update(self, body):
        with self._lock:
            changed = False
            for k in ("marking", "meeting"):
                if k in body:
                    v = None if body[k] is None else bool(body[k])
                    if k == "meeting" and v and not self.meeting:
                        self.transcript = None   # a new meeting: the last one's box goes away
                    changed |= v != getattr(self, k)
                    setattr(self, k, v)
            if body.get("sound") in ("band", "heat", "glow", "off"):
                self.sound = body["sound"]
                changed = True          # every time: the page may have switched it back since
            if "zoom" in body:
                z = body["zoom"]
                if z == "in":
                    z = next((x for x in ZOOMS if x > self.zoom), ZOOMS[-1])
                elif z == "out":
                    z = next((x for x in reversed(ZOOMS) if x < self.zoom), ZOOMS[0])
                try:
                    z = min(max(float(z), ZOOMS[0]), ZOOMS[-1])
                except (TypeError, ValueError):
                    z = self.zoom
                changed |= z != self.zoom
                self.zoom = z
                self._clamp_pan()
            if "pan" in body:            # "Cookie, left": move the zoomed view
                v = body["pan"]
                step = 1.0 / self.zoom / 3   # a third of what is in view
                dx, dy = {"left": (-step, 0), "right": (step, 0), "up": (0, -step),
                          "down": (0, step)}.get(v, (None, None)) if isinstance(v, str) else (None, None)
                if dx is not None:
                    self.pan = [self.pan[0] + dx, self.pan[1] + dy]
                elif v == "center":
                    self.pan = [0.0, 0.0]
                elif isinstance(v, (list, tuple)) and len(v) == 2:
                    try:
                        self.pan = [float(v[0]), float(v[1])]
                    except (TypeError, ValueError):
                        pass
                old = list(self.pan)
                self._clamp_pan()
                self.pan_at_edge = any(abs(a - b) > 1e-3 for a, b in zip(old, self.pan))
                changed = True
            if "watch" in body:
                w = body["watch"]
                try:
                    w = None if w is None else {"pid": int(w["pid"]), "label": str(w.get("label") or "")[:40]}
                except (TypeError, ValueError, KeyError):
                    w = self.watch
                changed |= w != self.watch
                self.watch = w
            tx = body.get("transcript")
            if isinstance(tx, dict) and re.fullmatch(r"meeting_\d{8}_\d{6}", str(tx.get("name"))):
                try:
                    lines, spk = int(tx.get("lines") or 0), int(tx.get("speakers") or 0)
                except (TypeError, ValueError):
                    lines = spk = 0
                self.transcript = {"name": tx["name"], "lines": lines, "speakers": spk,
                                   "id": self.version + 1, "t": time.monotonic()}
                changed = True
            if changed:
                self.version += 1
            v = body.get("voice")
            if isinstance(v, dict):
                self.voice = {"heard": str(v.get("heard", ""))[:300],
                              "command": str(v.get("command", ""))[:120],
                              "ok": bool(v.get("ok", True)), "t": time.monotonic()}

    def snapshot(self):
        with self._lock:
            out = {"marking": self.marking, "meeting": self.meeting, "sound": self.sound,
                   "watch": self.watch, "zoom": self.zoom, "pan": list(self.pan),
                   "pan_at_edge": self.pan_at_edge, "version": self.version}
            tx = self.transcript
            if tx is not None:
                out["transcript"] = {"name": tx["name"], "lines": tx["lines"], "speakers": tx["speakers"],
                                     "id": tx["id"], "age": round(time.monotonic() - tx["t"], 1)}
            v = self.voice
            if v is not None and time.monotonic() - v["t"] < 30.0:
                out["voice"] = {"heard": v["heard"], "command": v["command"], "ok": v["ok"],
                                "age": round(time.monotonic() - v["t"], 1)}
            return out


def people_dumps(o) -> bytes:
    """json for people_service snapshots (numpy scalars in them)."""
    return json.dumps(o, default=lambda v: v.item() if hasattr(v, "item") else str(v)).encode()


def make_http_handler(rx: CameraReceiver, sound=None,
                      speech_url="http://127.0.0.1:8081/events", speech_source="tcp:5701",
                      flink=None, settings=None, follow=None, modes=None, people=None):
    whisper_base = speech_url.rsplit("/", 1)[0]
    follow = follow or FollowState()
    modes = modes or ModeState()

    def sound_snapshot():
        snap: dict = sound.snapshot() if sound else {"connected": False, "off": True}
        snap["follow"] = follow.snapshot()
        snap["modes"] = modes.snapshot()
        return snap

    def with_deg_now(line):
        """A transcriber event line, with "deg_now": its "deg" (the bearing its stream was
        steered at when it was heard) turned with the deck since then, so the page can
        match it with the person boxes it shows now (snapshot cols_deg). Partials and
        finals also get "doa": where the sound came from while it was said (heard())."""
        if sound is None or not (b'"t_end_ns": ' in line or
                                 (b'"deg": ' in line and b'"deg": null' not in line)):
            return line                                     # as it came, with its newline
        try:
            r = json.loads(line[6:])
            if r.get("deg") is not None:
                r["deg_now"] = sound.bearing_now(r["deg"], r.get("t_end_ns") or time.monotonic_ns())
            if r.get("type") in ("partial", "final") and r.get("text") and r.get("t_start_ns"):
                r["doa"] = sound.heard(int(r["t_start_ns"]), int(r["t_end_ns"]))
        except (ValueError, TypeError, KeyError):
            return line
        return b"data: " + json.dumps(r, ensure_ascii=False).encode() + b"\n"

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            log.debug("http %s: " + fmt, self.client_address[0], *args)

        def _send(self, code, ctype, body: bytes):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/people" or path.startswith("/people/"):   # software/tracking/people_service.py
                if people is None:
                    return self._send(503, "text/plain", b"people off: start the receiver with --people\n")
                if path == "/people":
                    self.send_response(301)
                    self.send_header("Location", "/people/")
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
                from people_service import route
                return route(people, self, "GET", path[len("/people"):])
            if path in ("/", "/debug"):
                self._send(200, "text/html; charset=utf-8", PAGE.encode())
            elif path == "/stats.json":
                self._send(200, "application/json", json.dumps(rx.stats()).encode())
            elif path == "/snapshot.jpg":
                _, data = rx.wait_jpeg(-1, 0)
                if data is None:
                    self._send(503, "text/plain", b"no frame yet\n")
                else:
                    self._send(200, "image/jpeg", data)
            elif path == "/stream.mjpg":
                self._stream()
            elif path == "/detections.json":
                self._send(200, "application/json", json.dumps(rx.latest_detections()).encode())
            elif path == "/detections":
                self._detections_sse()
            elif path == "/sound.json":
                self._send(200, "application/json", json.dumps(sound_snapshot()).encode())
            elif path == "/people.json":      # --people: names, speaker turns, who said what
                if people is None:
                    return self._send(404, "text/plain", b"people off (camera_receiver.py --people)\n")
                self._send(200, "application/json", people_dumps(people.page_state()))
            elif path == "/follow.json":
                self._send(200, "application/json", json.dumps(follow.snapshot()).encode())
            elif path == "/modes.json":
                self._send(200, "application/json", json.dumps(modes.snapshot()).encode())
            elif path == "/sound":
                self._sound_sse()
            elif path == "/speech":
                self._speech_sse(all_sources="all" in self.path.partition("?")[2])
            elif path in ("/whisper/raw.json", "/whisper/stats.json"):
                try:                              # relayed: some browsers block port 8081
                    with urllib.request.urlopen(whisper_base + path[8:], timeout=3) as r:
                        self._send(200, "application/json", r.read())
                except (urllib.error.URLError, OSError) as e:
                    self._send(503, "text/plain", ("transcriber: %s\n" % e).encode())
            elif path.startswith("/meetings/"):        # transcripts (voice "stop meeting")
                self._meeting(os.path.basename(path), "download=1" in self.path)
            elif path.startswith("/fonts/") and path.endswith(".ttf"):
                self._font(os.path.basename(path))
            elif path == "/settings":
                if settings is None:
                    return self._send(503, "text/plain", b"no settings\n")
                self._send(200, "application/json", json.dumps(settings.snapshot()).encode())
            else:
                self._send(404, "text/plain", b"not found\n")

        def do_POST(self):
            if self.path.startswith("/people/"):    # name, name_speaker (voice "assign name ..."),
                if people is None:                  # reset (voice "reset speakers"), record
                    return self._send(404, "text/plain", b"people off\n")
                from people_service import route
                return route(people, self, "POST", self.path[len("/people"):])
            if self.path == "/settings":
                if settings is None:
                    return self._send(503, "text/plain", b"no settings\n")
                try:
                    n = int(self.headers.get("Content-Length", 0))
                    settings.update(json.loads(self.rfile.read(n) or b"{}"))
                except (ValueError, TypeError, AttributeError) as e:
                    return self._send(400, "text/plain", ("%s\n" % e).encode())
                return self._send(200, "application/json", json.dumps(settings.snapshot()).encode())
            if self.path == "/speech_filter":
                if flink is None:
                    return self._send(503, "text/plain", b"sound overlay off\n")
                try:
                    n = int(self.headers.get("Content-Length", 0))
                    flink.enabled = bool(json.loads(self.rfile.read(n) or b"{}").get("enabled"))
                except ValueError as e:
                    return self._send(400, "text/plain", ("%s\n" % e).encode())
                log.info("speech direction filter %s", "on" if flink.enabled else "off")
                return self._send(200, "application/json",
                                  json.dumps({"enabled": flink.enabled}).encode())
            if self.path in ("/follow", "/follow/status"):
                try:
                    n = int(self.headers.get("Content-Length", 0))
                    body = json.loads(self.rfile.read(n) or b"{}")
                    if not isinstance(body, dict):
                        raise ValueError("expected a JSON object")
                except ValueError as e:
                    return self._send(400, "text/plain", ("%s\n" % e).encode())
                if self.path == "/follow/status":       # from software/servo/follow_speaker.py
                    follow.report(body)
                else:              # the page's switch; voice commands: also {"turn": deg}
                    if "turn" in body:
                        try:
                            deg = None if body["turn"] is None else float(body["turn"])
                            if deg is not None and not math.isfinite(deg):
                                raise ValueError
                        except (TypeError, ValueError):
                            return self._send(400, "text/plain", b"turn: degrees or null\n")
                        follow.request_turn(deg)
                        log.info("turn request %s", "cancelled" if deg is None else "%+.0f deg" % deg)
                    if "enabled" in body or "turn" not in body:
                        follow.enabled = bool(body.get("enabled"))
                        log.info("turn to the speaker %s", "on" if follow.enabled else "off")
                return self._send(200, "application/json", json.dumps(follow.snapshot()).encode())
            if self.path == "/modes":                   # software/voice/voice_commands.py
                try:
                    n = int(self.headers.get("Content-Length", 0))
                    body = json.loads(self.rfile.read(n) or b"{}")
                    if not isinstance(body, dict):
                        raise ValueError("expected a JSON object")
                except ValueError as e:
                    return self._send(400, "text/plain", ("%s\n" % e).encode())
                modes.update(body)
                return self._send(200, "application/json", json.dumps(modes.snapshot()).encode())
            if self.path != "/control":
                return self._send(404, "text/plain", b"not found\n")
            try:
                n = int(self.headers.get("Content-Length", 0))
                cmd = json.loads(self.rfile.read(n) or b"{}")
                ok = rx.send_control(cmd)
            except (ValueError, OSError) as e:
                return self._send(400, "text/plain", ("%s\n" % e).encode())
            self._send(200 if ok else 503, "application/json", json.dumps({"sent": ok}).encode())

        def _meeting(self, fname, download):
            stem, _, ext = fname.rpartition(".")
            if not MEETING_RE.fullmatch(stem) or ext not in ("md", "jsonl", "html"):
                return self._send(404, "text/plain", b"not found\n")
            src = os.path.join(MEETINGS_DIR, stem + (".jsonl" if ext == "html" else "." + ext))
            try:
                with open(src, "rb") as f:
                    body = f.read()
            except OSError:
                return self._send(404, "text/plain", b"no such transcript\n")
            if ext == "html":
                rows = []
                for line in body.decode("utf-8", "replace").splitlines():
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        pass
                tail = ""
                try:
                    with open(os.path.join(MEETINGS_DIR, stem + ".md"), encoding="utf-8") as f:
                        md = f.read()
                    tail = md.rsplit("---\n", 1)[1].strip() if "\n---\n" in md else ""
                except OSError:
                    pass
                return self._send(200, "text/html; charset=utf-8", meeting_html(stem, rows, tail))
            ctype = "text/plain; charset=utf-8" if ext == "md" else "application/json; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if download:
                self.send_header("Content-Disposition", 'attachment; filename="%s"' % fname)
            self.end_headers()
            self.wfile.write(body)

        def _font(self, name):
            """The bubble font (fonts/ next to this file), so the page needs no internet."""
            try:
                with open(os.path.join(FONT_DIR, name), "rb") as f:
                    body = f.read()
            except OSError:
                return self._send(404, "text/plain", b"not found\n")
            self.send_response(200)
            self.send_header("Content-Type", "font/ttf")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=86400")
            self.end_headers()
            self.wfile.write(body)

        def _detections_sse(self):
            """Server-sent events: one JSON object per inference result."""
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            last = -1
            try:
                while True:
                    new_id, det = rx.wait_detections(last, 2.0)
                    if new_id == last:
                        self.wfile.write(b": keepalive\n\n")
                    else:
                        last = new_id
                        self.wfile.write(b"data: " + json.dumps(det).encode() + b"\n\n")
                    self.wfile.flush()
            except OSError:
                pass
            self.close_connection = True

        def _sound_sse(self):
            """Server-sent events: the sound heatmap (sound_overlay.py), about 12 per second."""
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                while True:
                    snap = sound_snapshot()
                    self.wfile.write(b"data: " + json.dumps(snap).encode() + b"\n\n")
                    self.wfile.flush()
                    time.sleep(1 / 12 if snap.get("connected") else 1.0)
            except OSError:
                pass
            self.close_connection = True

        def _speech_sse(self, all_sources=False):
            """Server-sent events: the Whisper transcriber's results for the deck mics, relayed
            from its own event stream (another port, which some browsers block from this page).
            /speech?all: every input and the raw events too (the page's raw output list)."""
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                while True:
                    try:
                        up = urllib.request.urlopen(speech_url, timeout=30)
                    except (urllib.error.URLError, OSError):
                        self.wfile.write(b": transcriber not reachable\n\n")   # browser gone: raises
                        self.wfile.flush()
                        time.sleep(3)
                        continue
                    with up:
                        while True:
                            try:
                                line = up.readline()
                            except OSError:                 # transcriber restarted: reconnect
                                break
                            if not line:
                                break
                            if line.startswith(b"data: ") and (
                                    all_sources or not speech_source
                                    or speech_source.encode() in line):
                                self.wfile.write(with_deg_now(line) + b"\n")
                                self.wfile.flush()
                            elif line.startswith(b":"):
                                self.wfile.write(b": keepalive\n\n")
                                self.wfile.flush()
            except OSError:
                pass
            self.close_connection = True

        def _stream(self):
            # A viewer that stops reading (tab gone without closing, USB unplugged) would
            # otherwise block this thread in write() forever; drop it after 10 s instead.
            self.connection.settimeout(10)
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            last = -1
            try:
                while True:
                    last, data = rx.wait_jpeg(last, 2.0)
                    if data is None:
                        continue
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                     + str(len(data)).encode() + b"\r\n\r\n" + data + b"\r\n")
            except OSError:
                pass
            self.close_connection = True

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, default=P.DEFAULT_PORT, help="port the Pi connects to")
    ap.add_argument("--http-port", type=int, default=8080)
    ap.add_argument("--relay-port", type=int, default=8554, help="raw H.264 relay (0 = off)")
    ap.add_argument("--jpeg-width", type=int, default=1280)
    ap.add_argument("--jpeg-quality", type=int, default=80)
    ap.add_argument("--decode-backlog", type=int, default=4,
                    help="frames waiting for the H.264 decoder before new ones are skipped to "
                         "the next keyframe, so the picture can't lag behind (0 = never skip)")
    ap.add_argument("--no-bgr", action="store_true",
                    help="skip BGR conversion (nothing on the Jetson consumes frames yet)")
    ap.add_argument("--model", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "models", "yolo26n.onnx"),
        help="YOLO ONNX model for detection on the GPU ('' = no detection)")
    ap.add_argument("--conf", type=float, default=0.35, help="detection confidence threshold")
    ap.add_argument("--min-person-height", type=float, default=0.25,
                    help="drop person boxes shorter than this share of the picture's height, "
                         "everywhere: page, sound overlay, people service (0 = keep all)")
    ap.add_argument("--detect-fps", type=float, default=10.0,
                    help="run YOLO at most this often (default 10; 0 = on every frame, 30 fps); frees "
                         "the GPU for Whisper")
    ap.add_argument("--sound-port", type=int, default=5900,
                    help="udp port for tools/doa_live.py --map-to (0 = no sound overlay)")
    ap.add_argument("--sound-range", type=float, default=1.5,
                    help="assumed distance of sounds in m, for the parallax between mics and camera")
    ap.add_argument("--deck-angle-port", type=int, default=5902,
                    help="udp port for the deck's turn from software/servo/follow_speaker.py, so "
                         "the heatmap turns with the deck (0 = off)")
    ap.add_argument("--speech-filter", choices=("on", "off"), default="off",
                    help="start with the speech direction filter on or off (the page switches it); "
                         "needs doa_live --speech-filter 5901")
    ap.add_argument("--speech-filter-port", type=int, default=5901)
    ap.add_argument("--speech-url", default="http://127.0.0.1:8081/events",
                    help="Whisper transcriber's event stream, relayed as /speech for the speech bubbles")
    ap.add_argument("--speech-source", default="tcp:5701",
                    help="only this transcriber input (the deck mics); '' = all")
    ap.add_argument("--settings", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "settings.json"),
        help="where the page's settings are saved (see live_settings.py)")
    ap.add_argument("--camera", metavar="CAMERA.json",
                    help="camera model overrides for the overlay (see sound_overlay.CAMERA)")
    ap.add_argument("--people", action="store_true",
                    help="people with identities and who said what (software/tracking/"
                         "people_service.py; needs the detector and the sound overlay): names "
                         "on the camera page, its own page at /people/")
    ap.add_argument("--people-port", type=int, default=8083,
                    help="also serve the people service on a port of its own (0 = only /people/ "
                         "here); the voice service reads /conversation.json there")
    ap.add_argument("--people-reid", default="",
                    help="appearance model: '' = colour histograms (numpy); x.onnx = a person re-ID "
                         "network (TensorRT, else onnxruntime; tools/export_reid.py); color+x.onnx = both")
    ap.add_argument("--people-log", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "conversations"),
        help="folder for the attributed transcript (JSONL, one file per start; '' = none)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    Gst.init(None)

    relay = None
    if args.relay_port:
        relay = H264Relay(args.relay_port)
        relay.start()
    rx = CameraReceiver(args.port, decode_bgr=not args.no_bgr, jpeg_width=args.jpeg_width,
                        jpeg_quality=args.jpeg_quality, relay=relay,
                        max_backlog=args.decode_backlog)
    if args.model and os.path.exists(args.model):
        def load_detector():  # the first run builds the TensorRT engine, which takes minutes
            try:
                from detector import DetectorWorker, TrtYolo
                worker = DetectorWorker(TrtYolo(args.model, conf=args.conf), None,
                                        max_fps=args.detect_fps,
                                        min_person_h=args.min_person_height)
                worker.start()
                rx.attach_detector(worker)
                log.info("detector ready: %s", os.path.basename(args.model))
            except Exception:
                log.exception("detector disabled")
        threading.Thread(target=load_detector, daemon=True).start()
    elif args.model:
        log.warning("no model at %s, detection off", args.model)
    rx.start()
    sound = flink = None
    if args.sound_port:
        from sound_overlay import SoundOverlay
        cam = None
        if args.camera:
            with open(args.camera) as f:
                cam = json.load(f)

        def aspect():
            h = rx.pi_hello or {}
            return h["width"] / h["height"] if h.get("width") and h.get("height") else 4 / 3
        sound = SoundOverlay(args.sound_port, range_m=args.sound_range, camera=cam,
                             rotation_fn=lambda: (rx.pi_hello or {}).get("rotation", 0),
                             aspect_fn=aspect, angle_port=args.deck_angle_port,
                             video_t_fn=lambda: getattr(rx._jpeg[1], "jetson_ns", None))
        sound.start()
        from sound_overlay import SpeechFilterLink

        def fresh_dets():                 # only detections from the last second count
            return rx.latest_detections() if time.monotonic() - rx.det_time < 1.0 else None
        flink = SpeechFilterLink(sound, fresh_dets, args.speech_filter_port,
                                 enabled=args.speech_filter == "on")
        flink.start()
    people = None
    if args.people:
        if sound is None:
            log.warning("--people needs the sound overlay (--sound-port): off")
        else:
            try:
                here = os.path.dirname(os.path.abspath(__file__))
                sys.path.append(os.path.join(here, "..", "..", "tracking"))   # run from the repo
                import appearance
                from people_service import PeopleService
                try:
                    emb = appearance.make_embedder(args.people_reid)
                except Exception:
                    log.exception("people: appearance model %r failed, using colour", args.people_reid)
                    emb = appearance.ColorEmbedder()
                people = PeopleService(sound, emb, speech_url=args.speech_url, port=args.people_port,
                                       log_dir=args.people_log or None)
                people.start(rx)
                sound.speaker_fn = people.filter_target   # the direction filter's speaker, too
            except Exception:
                people = None
                log.exception("people disabled")
                people = None
    from live_settings import LiveSettings
    settings = LiveSettings(args.settings, sound, flink, args.speech_url.rsplit("/", 1)[0])
    ThreadingHTTPServer.daemon_threads = True
    http = ThreadingHTTPServer(("0.0.0.0", args.http_port), make_http_handler(
        rx, sound, args.speech_url, args.speech_source, flink, settings, people=people))
    log.info("browser view on port %d, H.264 relay on port %s", args.http_port,
             args.relay_port or "off")
    threading.Thread(target=http.serve_forever, daemon=True).start()

    last = time.monotonic()
    try:
        while True:
            time.sleep(1)
            if time.monotonic() - last >= 10 and rx._conn is not None:
                last = time.monotonic()
                s = rx.stats()
                log.info("rx %.1f fps %.2f Mbit/s, decode %.1f fps, lost %d, rtt %s ms, "
                         "capture->jetson %s ms", s["receive_fps"], s["receive_mbps"],
                         s["decode_fps"], s["frames_lost_in_transit"], s["rtt_ms"],
                         s["capture_to_jetson_ms"])
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
