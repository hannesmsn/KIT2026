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
import os
import queue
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
                 decode_bgr: bool, on_bgr, on_jpeg, det_size: int = 0, on_det=None):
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
        self._on_bgr = on_bgr
        self._on_jpeg = on_jpeg
        self.pipeline.get_by_name("jpeg").connect("new-sample", self._jpeg_sample)
        if decode_bgr:
            self.pipeline.get_by_name("bgr").connect("new-sample", self._bgr_sample)
        self._on_det = on_det
        if det_size:
            self.pipeline.get_by_name("det").connect("new-sample", self._det_sample)
        self._base_pts = None
        self._stop = threading.Event()
        self.pipeline.set_state(Gst.State.PLAYING)
        threading.Thread(target=self._watch_bus, daemon=True).start()

    def push(self, au: bytes, info: FrameInfo) -> None:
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

    def _info(self, buf) -> Optional[FrameInfo]:
        return self._infos.get(buf.pts)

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
                 jpeg_width: int = 1280, jpeg_quality: int = 80, relay: Optional[H264Relay] = None):
        self.port = port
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
                              on_det=det.submit if det else None)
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
                    decoder.push(msg.payload, finfo)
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
<title>KIT2026 · acoustic camera</title>
<style>
 :root{--bg:#0a0c10;--panel:#12151b;--panel2:#181c24;--line:#232834;--text:#e8eaef;--muted:#8d95a7;--dim:#596173;
  --accent:#f8a23a;--ok:#3ecf8e;--bad:#ff6363;--r:14px}
 *{box-sizing:border-box}
 html,body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
 .num,td:last-child{font-variant-numeric:tabular-nums}
 header{position:sticky;top:0;z-index:5;display:flex;align-items:center;gap:16px;flex-wrap:wrap;padding:10px 22px;
  background:rgba(10,12,16,.82);backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px);border-bottom:1px solid var(--line)}
 .brand{display:flex;align-items:center;gap:11px;font-weight:650;font-size:15px;letter-spacing:.2px}
 .logo{width:28px;height:28px;border-radius:9px;background:conic-gradient(from 200deg,#57106e,#bc3754,#f98e09,#fcffa4,#57106e);
  box-shadow:0 0 18px rgba(248,162,58,.35);position:relative}
 .logo:after{content:"";position:absolute;inset:8px;border-radius:50%;background:var(--bg)}
 .brand small{display:block;color:var(--muted);font-weight:500;font-size:12px;letter-spacing:0}
 .pills{display:flex;gap:8px;flex-wrap:wrap;margin-left:auto}
 .pill{display:inline-flex;align-items:center;gap:7px;padding:4px 11px;border-radius:999px;background:var(--panel);
  border:1px solid var(--line);color:var(--muted);font-size:12.5px;white-space:nowrap}
 .pill i{width:8px;height:8px;border-radius:50%;background:var(--dim)}
 .pill.ok{color:var(--text)} .pill.ok i{background:var(--ok);box-shadow:0 0 8px var(--ok)}
 .pill.bad{color:var(--text)} .pill.bad i{background:var(--bad)}
 main{display:grid;grid-template-columns:minmax(0,1fr) 360px;gap:18px;padding:18px 22px 28px;align-items:start;max-width:1900px;margin:0 auto}
 @media (max-width:1100px){main{grid-template-columns:minmax(0,1fr)} .stagecard{position:static!important}}
 .card{background:var(--panel);border:1px solid var(--line);border-radius:var(--r);padding:14px 16px}
 .card+.card{margin-top:14px}
 .card h2{margin:0 0 12px;font-size:11.5px;font-weight:650;letter-spacing:.09em;text-transform:uppercase;color:var(--muted);
  display:flex;align-items:center;justify-content:space-between;gap:8px}
 .tag{font-size:11px;letter-spacing:0;text-transform:none;font-weight:500;padding:2px 8px;border-radius:999px;background:var(--panel2);color:var(--muted)}
 .tag.ok{color:var(--ok);background:rgba(62,207,142,.1)} .tag.bad{color:var(--bad);background:rgba(255,99,99,.1)}
 /* video */
 .stagecard{padding:0;overflow:hidden;position:sticky;top:68px}
 #stage{position:relative;background:#000;display:flex;justify-content:center;line-height:0}
 #wrap{position:relative;line-height:0;max-width:100%}
 #wrap img{display:block;max-width:100%;max-height:calc(100vh - 210px);width:auto;height:auto;aspect-ratio:4/3;
  background:radial-gradient(circle at 50% 45%,#1a1e28,#07080b);color:transparent}
 #ov{position:absolute;left:0;top:0;width:100%;height:100%;pointer-events:none}
 .badge{position:absolute;top:12px;line-height:1;font-size:11.5px;font-weight:600;letter-spacing:.06em;padding:6px 9px;border-radius:8px;
  background:rgba(10,12,16,.62);backdrop-filter:blur(6px);-webkit-backdrop-filter:blur(6px);color:#fff;display:flex;align-items:center;gap:7px}
 #live{left:12px} #live i{width:7px;height:7px;border-radius:50%;background:var(--bad);animation:pulse 1.6s infinite}
 #live.off i{background:var(--dim);animation:none}
 #res{right:12px;font-weight:500;letter-spacing:.02em;color:#cfd3dc}
 @keyframes pulse{50%{opacity:.25}}
 #wait{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px;line-height:1.4;
  color:var(--muted);font-size:15px;pointer-events:none}
 #wait .spin{width:30px;height:30px;border-radius:50%;border:3px solid var(--line);border-top-color:var(--accent);animation:spin 1s linear infinite}
 @keyframes spin{to{transform:rotate(360deg)}}
 .bar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:10px 14px;border-top:1px solid var(--line)}
 .tg{display:inline-flex;align-items:center;gap:8px;cursor:pointer;user-select:none;padding:5px 11px 5px 7px;border-radius:999px;
  border:1px solid var(--line);background:var(--panel2);color:var(--muted);font-size:13px;transition:.15s}
 .tg input{display:none}
 .tg b{width:26px;height:15px;border-radius:999px;background:var(--line);position:relative;transition:.15s}
 .tg b:after{content:"";position:absolute;left:2px;top:2px;width:11px;height:11px;border-radius:50%;background:var(--dim);transition:.15s}
 .tg:has(input:checked){color:var(--text);border-color:#3a3226}
 .tg input:checked+b{background:rgba(248,162,58,.35)} .tg input:checked+b:after{left:13px;background:var(--accent)}
 .legend{margin-left:auto;display:flex;align-items:center;gap:8px;color:var(--muted);font-size:12px}
 .legend b{width:120px;height:8px;border-radius:99px;background:linear-gradient(90deg,#000004,#57106e,#bc3754,#f98e09,#fcffa4)}
 .caption{display:flex;align-items:baseline;gap:12px;padding:12px 16px 14px;border-top:1px solid var(--line);min-height:50px}
 .lang{margin-left:auto;flex:none;display:inline-flex;border:1px solid var(--line);border-radius:999px;overflow:hidden}
 .lang button{background:var(--panel2);color:var(--muted);border:0;padding:4px 12px;font:600 12px system-ui,sans-serif;cursor:pointer}
 .lang button.on{background:var(--accent);color:#1a1206}
 .caption .lbl{flex:none;font-size:11.5px;font-weight:650;letter-spacing:.09em;text-transform:uppercase;color:var(--muted)}
 #said{font-size:17px;color:var(--text)} #said.partial{color:var(--muted);font-style:italic} #said.none{color:var(--dim)}
 /* sound */
 .sound{display:flex;gap:16px;align-items:center}
 #compass{width:148px;height:148px;flex:none}
 .kv{flex:1;display:grid;gap:9px;min-width:0}
 .kv span{display:block;font-size:11.5px;color:var(--muted)}
 .kv b{font-size:20px;font-weight:600;font-variant-numeric:tabular-nums}
 .kv b small{font-size:12px;color:var(--muted);font-weight:500;margin-left:4px}
 .meter{height:6px;border-radius:99px;background:var(--panel2);overflow:hidden;margin-top:5px}
 .meter i{display:block;height:100%;width:0;border-radius:99px;background:linear-gradient(90deg,#bc3754,#f98e09,#fcffa4);transition:width .2s}
 .note{margin:12px 0 0;color:var(--dim);font-size:12px}
 /* detections */
 .det{display:grid;grid-template-columns:10px 1fr auto;align-items:center;gap:4px 10px;padding:7px 0;border-bottom:1px solid var(--line)}
 .det:last-child{border-bottom:0}
 .det .sw{width:10px;height:10px;border-radius:3px}
 .det .n{font-weight:550} .det .n small{color:var(--muted);font-weight:500;margin-left:6px}
 .det .c{color:var(--muted);font-size:12px;font-variant-numeric:tabular-nums}
 .det .cb{grid-column:2/4;height:3px;border-radius:99px;background:var(--panel2);overflow:hidden}
 .det .cb i{display:block;height:100%;border-radius:99px}
 .det.src .n:after{content:"♪ sound";margin-left:8px;font-size:11px;font-weight:600;color:#1a1206;background:var(--accent);padding:1px 6px;border-radius:99px}
 .empty{color:var(--dim);padding:4px 0}
 /* speech */
 .tg.sf{margin:0 0 4px} .sfnote{margin:0 0 12px}
 #log{list-style:none;margin:0;padding:0;display:grid;gap:8px}
 #log li{display:flex;gap:10px;align-items:baseline}
 #log time{flex:none;color:var(--dim);font-size:11.5px;font-variant-numeric:tabular-nums}
 /* link */
 .tiles{display:grid;grid-template-columns:1fr 1fr;gap:8px}
 .tile{background:var(--panel2);border-radius:10px;padding:9px 11px}
 .tile span{display:block;font-size:11.5px;color:var(--muted)}
 .tile b{font-size:18px;font-weight:600;font-variant-numeric:tabular-nums}
 .tile b small{font-size:11.5px;color:var(--muted);font-weight:500;margin-left:3px}
 details{margin-top:12px} summary{cursor:pointer;color:var(--muted);font-size:12.5px;user-select:none}
 summary:hover{color:var(--text)}
 table{border-collapse:collapse;width:100%;margin-top:8px;font-size:13px}
 td{padding:5px 0;border-bottom:1px solid var(--line)} td:first-child{color:var(--muted)} td:last-child{text-align:right}
 .ok{color:var(--ok)} .bad{color:var(--bad)}
 code{font:12px ui-monospace,SFMono-Regular,Consolas,monospace;color:#a9c7ff;background:var(--panel2);padding:2px 5px;border-radius:5px;word-break:break-all}
 .dev p{margin:8px 0;color:var(--muted);font-size:12.5px}
 /* bottom: raw whisper output, settings */
 .bottom{max-width:1900px;margin:0 auto;padding:0 22px 40px;display:grid;gap:14px}
 .bottom .card+.card{margin-top:0}
 .rawbar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px}
 .vad{margin-left:auto;display:flex;align-items:center;gap:8px;color:var(--muted);font-size:12px;font-variant-numeric:tabular-nums}
 .vadm{position:relative;width:160px;height:8px;margin:0;border-radius:99px;background:var(--panel2);overflow:hidden}
 .vadm i{position:absolute;left:0;top:0;bottom:0;width:0;background:var(--ok);transition:width .15s}
 .vadm.on i{background:var(--bad)}
 .vadm s{position:absolute;top:0;bottom:0;width:2px;background:var(--accent)}
 #raw{list-style:none;margin:0;padding:0;max-height:440px;overflow:auto;font-size:13.5px;border-top:1px solid var(--line)}
 #raw li{display:grid;grid-template-columns:72px 54px 74px minmax(0,1fr);gap:2px 10px;padding:6px 4px;border-bottom:1px solid var(--line)}
 #raw time,#raw .src{color:var(--dim);font-size:12px;font-variant-numeric:tabular-nums;padding-top:1px}
 #raw .kind{font-size:11px;font-weight:650;padding:1px 7px;border-radius:99px;justify-self:start;align-self:start;background:var(--panel2);color:var(--muted)}
 #raw .k-final .kind{color:var(--ok);background:rgba(62,207,142,.1)}
 #raw .k-final.none .kind{color:var(--bad);background:rgba(255,99,99,.1)}
 #raw .k-vad_drop .kind,#raw .k-error .kind{color:var(--accent);background:rgba(248,162,58,.12)}
 #raw .k-partial{opacity:.6}
 #raw .seg{margin-right:6px} #raw .seg small{color:var(--dim);font-size:11px;margin-left:4px;font-variant-numeric:tabular-nums}
 #raw .seg.drop{color:var(--dim);text-decoration:line-through} #raw .seg.drop small{text-decoration:none;display:inline-block;color:var(--bad)}
 #raw .meta{grid-column:4;color:var(--dim);font-size:11.5px;font-variant-numeric:tabular-nums}
 #raw .why{color:var(--accent)}
 #sets{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:14px 22px}
 .sgrp h3{margin:0 0 6px;font-size:12px;font-weight:650;color:var(--text)}
 .set{display:grid;grid-template-columns:minmax(0,1fr) 150px;gap:2px 10px;align-items:center;padding:6px 0;border-bottom:1px solid var(--line)}
 .set label{font-size:13px;color:var(--text)} .set.changed label:after{content:" ●";color:var(--accent);font-size:10px}
 .set p{grid-column:1/3;margin:0;color:var(--dim);font-size:11.5px;line-height:1.35}
 .set .ctl{display:flex;gap:6px;align-items:center}
 .set input[type=range]{flex:1;min-width:0;accent-color:var(--accent)}
 .set input[type=number],.set input[type=text],.set select{width:100%;background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:6px;padding:3px 6px;font:inherit;font-size:12.5px}
 .set input[type=number]{width:64px;flex:none;font-variant-numeric:tabular-nums}
 .setbar{display:flex;align-items:center;gap:12px;margin-top:12px}
 .setbar button{background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:5px 12px;font:inherit;font-size:12.5px;cursor:pointer}
 .setbar button:hover{border-color:var(--accent)}
 .setbar .note{margin:0}
</style></head><body>
<header>
 <div class="brand"><div class="logo"></div><div>KIT2026 acoustic camera<small>Pi camera &rarr; Jetson &middot; YOLO &middot; 3-mic sound map &middot; Whisper</small></div></div>
 <div class="pills">
  <span class="pill" id="pPi"><i></i>Pi camera</span>
  <span class="pill" id="pDet"><i></i>YOLO</span>
  <span class="pill" id="pMic"><i></i>Mics</span>
  <span class="pill" id="pWsp"><i></i>Whisper</span>
  <span class="pill" id="pFol"><i></i>Servo</span>
 </div>
</header>
<main>
 <section class="card stagecard">
  <div id="stage">
   <div id="wrap"><img id="img" src="/stream.mjpg" width="1280" height="960" alt=""><canvas id="ov"></canvas></div>
   <div class="badge off" id="live"><i></i>LIVE</div>
   <div class="badge" id="res">-</div>
   <div id="wait"><div class="spin"></div>Waiting for the Pi camera&hellip;</div>
  </div>
  <div class="bar">
   <label class="tg"><input type="checkbox" id="showHeat" checked><b></b>Heatmap</label>
   <label class="tg"><input type="checkbox" id="showRing" checked><b></b>360&deg; bar</label>
   <label class="tg"><input type="checkbox" id="showBoxes" checked><b></b>Boxes</label>
   <label class="tg"><input type="checkbox" id="peopleOnly"><b></b>People only</label>
   <label class="tg"><input type="checkbox" id="showSpeech" checked><b></b>Speech bubbles</label>
   <div class="legend">quiet<b></b>loud</div>
  </div>
  <div class="caption"><span class="lbl">Said</span><span id="said" class="none">nothing yet</span>
   <span class="lang" title="Language Whisper listens for (no detection)"><button data-lang="de">DE</button><button data-lang="en">EN</button></span></div>
 </section>
 <aside>
  <section class="card">
   <h2>Sound <span class="tag" id="sndTag">waiting</span></h2>
   <div class="sound">
    <canvas id="compass"></canvas>
    <div class="kv">
     <div><span>Sound bearings</span><b id="kPeak">-</b></div>
     <div><span>Last onset</span><b id="kHit">-</b></div>
     <div><span>Activity</span><div class="meter"><i id="kAct"></i></div></div>
    </div>
   </div>
   <p class="note">Seen from above, the camera's direction up. The mics lie in one plane: the heatmap shows the bearing well but not the height, so a sound is a vertical band in the picture.</p>
  </section>
  <section class="card">
   <h2>Camera turn <span class="tag" id="folTag">-</span></h2>
   <label class="tg sf"><input type="checkbox" id="follow"><b></b>Turn to the speaker</label>
   <p class="note sfnote" id="folState">-</p>
   <p class="note">Turns the deck to whoever is talking (what Whisper turns into words), or to the middle of several speakers. Green on the 360&deg; bar and the compass: the speakers, and the triangle where the camera is heading.</p>
  </section>
  <section class="card">
   <h2><span id="detTitle">Detections</span> <span class="tag" id="detTag">-</span></h2>
   <div id="dets"><div class="empty">waiting for the detector&hellip;</div></div>
  </section>
  <section class="card">
   <h2>Speech <span class="tag">deck mics</span></h2>
   <label class="tg sf"><input type="checkbox" id="speechFilter"><b></b>Only the speaker's direction</label>
   <p class="note sfnote" id="sfState">-</p>
   <ol id="log"><li class="empty">nothing transcribed yet</li></ol>
  </section>
  <section class="card">
   <h2>Link</h2>
   <div class="tiles">
    <div class="tile"><span>Frames</span><b id="tFps">-</b></div>
    <div class="tile"><span>Bit rate</span><b id="tMb">-</b></div>
    <div class="tile"><span>Capture &rarr; Jetson</span><b id="tLat">-</b></div>
    <div class="tile"><span>Inference (GPU)</span><b id="tInf">-</b></div>
   </div>
   <details><summary>All link stats</summary><table id="t"></table></details>
   <details class="dev"><summary>Streams &amp; endpoints</summary>
    <p>Full-quality H.264:<br><code id="ff">ffplay -fflags nobuffer -flags low_delay -framedrop -f h264 tcp://HOST:8554</code></p>
    <p>Detections: <code>/detections</code> (event stream), <code>/detections.json</code></p>
    <p>Sound map: <code>/sound</code> (event stream), <code>/sound.json</code></p>
    <p>Speech: <code>/speech</code> &middot; still frame: <code>/snapshot.jpg</code> &middot; numbers: <code>/stats.json</code></p>
   </details>
  </section>
 </aside>
</main>
<div class="bottom">
 <section class="card">
  <h2>Whisper raw output <span class="tag" id="rawTag">-</span></h2>
  <div class="rawbar">
   <label class="tg"><input type="checkbox" id="rawRejected" checked><b></b>Rejected &amp; VAD drops</label>
   <label class="tg"><input type="checkbox" id="rawPartials"><b></b>Partials</label>
   <label class="tg"><input type="checkbox" id="rawLaptop"><b></b>Laptop mic</label>
   <span class="vad"><span>VAD</span><span class="meter vadm" id="vadM"><i id="vadLvl"></i><s id="vadThr"></s></span><span id="vadTxt">-</span></span>
  </div>
  <ol id="raw"><li class="empty">waiting for Whisper&hellip;</li></ol>
  <p class="note">Every Whisper run in order, oldest at the top: what it returned, struck through when it was rejected (and why), with its confidence (avg logprob, 0 = sure) / no-speech probability per segment. "vad drop": too little speech, never sent to Whisper. If someone talks and nothing appears, the VAD meter didn't cross the orange threshold.</p>
 </section>
 <section class="card">
  <h2>Settings <span class="tag" id="setTag">-</span></h2>
  <div id="sets"><div class="empty">loading&hellip;</div></div>
  <div class="setbar"><button id="setReset">Reset all to defaults</button><span class="note" id="setNote"></span></div>
 </section>
</div>
<script>
const $=id=>document.getElementById(id);
const ff=$('ff'); ff.textContent=ff.textContent.replace('HOST',location.hostname);
const setPill=(id,state)=>{$(id).className='pill'+(state==null?'':state?' ok':' bad');};
// ---- link stats
const rows=[["Pi connected","pi_connected"],["Receive fps","receive_fps"],["Receive Mbit/s","receive_mbps"],
["Capture &rarr; Jetson ms","capture_to_jetson_ms"],["Wi-Fi RTT ms","rtt_ms"],["Detector","detector"],
["Detections / s","detect_fps"],["Inference ms (GPU)","infer_ms"],["Lost in transit","frames_lost_in_transit"],
["Pi dropped (slow link)","pi_status.dropped"],["Pi CPU &deg;C","pi_status.cpu_temp_c"],["Pi power flags","pi_status.throttled"],
["Resolution","res"],["H.264 viewers","h264_viewers"]];
const get=(o,p)=>p.split('.').reduce((a,k)=>a==null?a:a[k],o);
const unit=(v,u)=>v==null?'-':`${v}<small>${u}</small>`;
let piOn=false, lastSpeechT=-1e9;
async function tick(){try{const s=await (await fetch('/stats.json')).json();
 const set=(s.pi_status||{}).settings||{};s.res=set.width?set.width+'&times;'+set.height+' @ '+set.fps:null;
 if(set.width&&set.height) $('img').style.aspectRatio=set.width+"/"+set.height;
 $('t').innerHTML=rows.map(([n,p])=>{const v=get(s,p);
  const c=p=='pi_connected'?(v?'ok':'bad'):'';return `<tr><td>${n}</td><td class="${c}">${v==null?'-':v}</td></tr>`}).join('');
 piOn=!!s.pi_connected; setPill('pPi',piOn);
 setPill('pDet',s.detector=='on'?s.detect_fps>0:null);
 $('live').className='badge'+(piOn?'':' off'); $('wait').style.display=piOn?'none':'flex';
 $('res').innerHTML=s.res?`${s.res} fps`:'-';
 $('tFps').innerHTML=unit(s.receive_fps,'fps'); $('tMb').innerHTML=unit(s.receive_mbps,'Mbit/s');
 $('tLat').innerHTML=unit(s.capture_to_jetson_ms,'ms'); $('tInf').innerHTML=unit(s.infer_ms,'ms');}
 catch(e){setPill('pPi',false);}
 setPill('pWsp',performance.now()-lastSpeechT<120000?true:null);
 setTimeout(tick,1000)}
tick();
// ---- video watchdog. An <img> showing /stream.mjpg never reconnects by itself: when its
// connection drops (receiver restarted, USB network blip) or the browser stops updating it
// (some versions do after the tab was in the background), the last frame stays up until a
// reload. Every 0.5 s a 64x48 copy of the picture is compared with the last one; sensor
// noise makes every real frame differ. 3 s without a change while the Pi is sending, or
// the tab coming back into view, reopens the stream.
const vw={c:document.createElement('canvas'), h:null, t:performance.now(), n:0};
vw.c.width=64; vw.c.height=48; vw.g=vw.c.getContext('2d',{willReadFrequently:true});
function reopenStream(why){
  vw.n++; vw.t=performance.now(); vw.h=null;
  console.info('video: reopening the stream ('+why+', '+vw.n+')');
  $('img').src='/stream.mjpg?r='+Date.now();}
setInterval(()=>{
  const im=$('img'); if(!im.complete||!im.naturalWidth) return;
  try{vw.g.drawImage(im,0,0,64,48); const d=vw.g.getImageData(0,0,64,48).data; let h=0;
    for(let i=0;i<d.length;i+=5) h=(h*31+d[i])|0;
    if(h!==vw.h){vw.h=h; vw.t=performance.now(); return;}}catch(e){return;}
  if(piOn&&!document.hidden&&performance.now()-vw.t>3000) reopenStream('frozen');},500);
document.addEventListener('visibilitychange',()=>{if(!document.hidden) reopenStream('tab visible');});
$('img').addEventListener('error',()=>setTimeout(()=>reopenStream('error'),1000));
// ---- overlay on the video
const img=$('img'), cv=$('ov'), ctx=cv.getContext('2d');
const color=c=>`hsl(${(c*47)%360} 85% 60%)`;
const ACCENT='#f8a23a';
let last=null, lastT=0, srcName=null;
// sound heatmap (sound_overlay.py): a small grid, coloured and scaled up smoothly
const hc=document.createElement('canvas'), hctx=hc.getContext('2d');
const stops=[[0,0,0,4],[.25,87,16,110],[.5,188,55,84],[.75,249,142,9],[1,252,255,164]];
const LUT=[...Array(256)].map((_,i)=>{const t=i/255; let k=0; while(k<stops.length-2&&t>stops[k+1][0])k++;
  const [t0,...a]=stops[k], [t1,...b]=stops[k+1], f=(t-t0)/(t1-t0);
  const al=t<0.15?0:Math.min(1,(t-0.15)/0.45)*0.72;
  return [...a.map((v,j)=>Math.round(v+(b[j]-v)*f)), Math.round(al*255)];});
let snd=null, sndMap=null, sndRing=null;
const b64=s=>Uint8Array.from(atob(s),c=>c.charCodeAt(0));
const ses=new EventSource('/sound');
ses.onmessage=e=>{snd=JSON.parse(e.data);
  if(snd.map){sndMap=b64(snd.map); sndRing=b64(snd.ring);
    if(hc.width!=snd.w||hc.height!=snd.h){hc.width=snd.w;hc.height=snd.h;}
    const im=hctx.createImageData(snd.w,snd.h);
    for(let i=0;i<sndMap.length;i++){const c=LUT[sndMap[i]]; im.data.set(c,i*4);}
    hctx.putImageData(im,0,0);}
  sndPanel(); drawCompass();};
const wrapDeg=a=>((a%360)+540)%360-180;
// bearing relative to the camera, + = right in the picture (the 360 bar and the compass)
const rel=az=>snd&&snd.flipped?wrapDeg(az-snd.yaw):wrapDeg(snd.yaw-az);
const ringX=(az,w)=>(0.5+rel(az)/360)*w;
function heatAt(d){ // hottest heatmap cell inside a detection box, 0..1
  if(!sndMap||!snd.connected) return 0; const [x1,y1,x2,y2]=d.box; let m=0;
  for(let y=Math.max(0,Math.floor(y1*snd.h));y<Math.min(snd.h,Math.ceil(y2*snd.h));y++)
    for(let x=Math.max(0,Math.floor(x1*snd.w));x<Math.min(snd.w,Math.ceil(x2*snd.w));x++) m=Math.max(m,sndMap[y*snd.w+x]);
  return m/255;}
function pillLabel(text,x,y,bg,fg,fs){ // rounded label; returns its width
  ctx.font=`600 ${fs}px system-ui,sans-serif`; const tw=ctx.measureText(text).width+fs*1.1, th=fs*1.65;
  ctx.fillStyle=bg; ctx.beginPath(); ctx.roundRect(x,y,tw,th,th/2); ctx.fill();
  ctx.fillStyle=fg; ctx.textBaseline='middle'; ctx.fillText(text,x+fs*0.55,y+th/2+0.5); return tw;}
function drawSound(w,h){
  if(!snd||!snd.map||!snd.connected) return;
  if($('showHeat').checked){
    ctx.imageSmoothingEnabled=true; ctx.imageSmoothingQuality='high'; ctx.drawImage(hc,0,0,w,h);}
  for(const t of snd.hits.slice(-4)){ if(t.u==null||t.age>2.5) continue;   // the last few sound onsets, where they came from
    const x=t.u*w, a=1-t.age/2.5, y0=Math.max(0,(t.v-0.12)*h), y1=Math.min(h,(t.v+0.12)*h), ly=t.v*h-8;
    ctx.globalAlpha=a; ctx.strokeStyle='rgba(255,255,255,.85)'; ctx.lineWidth=1.5;
    ctx.setLineDash([5,6]); ctx.beginPath(); ctx.moveTo(x,y0); ctx.lineTo(x,y1); ctx.stroke(); ctx.setLineDash([]);
    pillLabel(`${t.deg.toFixed(0)}°`,x+6,ly,'rgba(10,12,16,.7)','#fff',12); ctx.globalAlpha=1;}
  if(!$('showRing').checked) return;
  const m=12, bh=20, bx=m, bw=w-2*m, by=h-bh-m;
  ctx.save(); ctx.beginPath(); ctx.roundRect(bx,by,bw,bh,bh/2); ctx.fillStyle='rgba(10,12,16,.62)'; ctx.fill(); ctx.clip();
  const n=sndRing.length, X=az=>bx+ringX(az,bw);
  for(let i=0;i<n;i++){const c=LUT[sndRing[i]], x=X(i), x2=X(i+1); if(Math.abs(x2-x)>bw/2||!c[3]) continue;
    ctx.fillStyle=`rgba(${c[0]},${c[1]},${c[2]},${Math.min(1,c[3]/255*1.4)})`; ctx.fillRect(Math.min(x,x2),by,Math.abs(x2-x)+0.6,bh);}
  const sf=snd.speech_filter; if(sf&&sf.enabled&&sf.deg!=null){   // the sector Whisper listens to
    const s0=X(sf.deg-sf.half), s1=X(sf.deg+sf.half);
    if(Math.abs(s1-s0)<bw/2){ctx.fillStyle='rgba(90,200,250,.35)'; ctx.fillRect(Math.min(s0,s1),by,Math.abs(s1-s0),bh);}}
  ctx.fillStyle='rgba(255,255,255,.55)'; ctx.font='500 10px system-ui,sans-serif'; ctx.textBaseline='middle';
  for(const a of [0,90,180,270]){const x=X(a); ctx.fillRect(x,by+bh-5,1,5); ctx.fillText(a+'°',x+3,by+bh/2);}
  for(const t of snd.hits){ if(t.age>5) continue; ctx.globalAlpha=1-t.age/5; ctx.fillStyle='#fff';
    ctx.beginPath(); ctx.arc(X(t.deg),by+bh/2,3.5,0,7); ctx.fill(); ctx.globalAlpha=1;}
  const fo=folOn();
  if(fo) for(const s of fo.speakers_deck||[]){ctx.fillStyle=FOL; ctx.fillRect(X(s)-1.5,by,3,bh);}
  ctx.restore();
  if(fo&&fo.target_deck!=null){const x=X(fo.target_deck); ctx.fillStyle=FOL;
    ctx.beginPath(); ctx.moveTo(x,by-1); ctx.lineTo(x-7,by-11); ctx.lineTo(x+7,by-11); ctx.closePath(); ctx.fill();}
  const f0=X(snd.fov[0]), f1=X(snd.fov[1]);
  ctx.strokeStyle='rgba(255,255,255,.85)'; ctx.lineWidth=1.5; ctx.beginPath();
  ctx.roundRect(Math.min(f0,f1),by-1,Math.abs(f1-f0),bh+2,6); ctx.stroke();
}
// ---- compass: the 360 ring seen from above, the camera's direction up
function drawCompass(){
  const c=$('compass'), dpr=window.devicePixelRatio||1, S=c.clientWidth;
  if(c.width!=Math.round(S*dpr)){c.width=c.height=Math.round(S*dpr);}
  const g=c.getContext('2d'); g.setTransform(dpr,0,0,dpr,0,0); g.clearRect(0,0,S,S);
  const cx=S/2, cy=S/2, R=S/2-4, A=d=>d*Math.PI/180-Math.PI/2;
  g.fillStyle='#0d1015'; g.beginPath(); g.arc(cx,cy,R,0,7); g.fill();
  g.strokeStyle='#232834'; g.lineWidth=1;
  for(const r of [R,R*0.66,R*0.33]){g.beginPath(); g.arc(cx,cy,r,0,7); g.stroke();}
  g.beginPath(); g.moveTo(cx-R,cy); g.lineTo(cx+R,cy); g.moveTo(cx,cy-R); g.lineTo(cx,cy+R); g.stroke();
  const on=snd&&snd.connected&&snd.map;
  if(on){
    const a0=rel(snd.fov[0]), a1=rel(snd.fov[1]);          // the picture's span
    g.fillStyle='rgba(255,255,255,.07)'; g.beginPath(); g.moveTo(cx,cy);
    g.arc(cx,cy,R-1,A(Math.min(a0,a1)),A(Math.max(a0,a1))); g.closePath(); g.fill();
    g.lineWidth=14;
    for(let i=0;i<360;i++){const v=sndRing[i], col=LUT[v]; if(!col[3]) continue;
      const r0=rel(i), r1=rel(i+1); if(Math.abs(r1-r0)>180) continue;
      g.strokeStyle=`rgba(${col[0]},${col[1]},${col[2]},${Math.min(1,col[3]/255*1.4)})`;
      g.beginPath(); g.arc(cx,cy,R-9,A(Math.min(r0,r1))-0.01,A(Math.max(r0,r1))+0.01); g.stroke();}
    // one needle per separate source on the ring (sound_overlay.ring_peaks), the strongest brightest
    const srcs=snd.sources||(snd.peak_deg!=null?[{deg:snd.peak_deg,rel:1}]:[]);
    for(const sv of srcs){const a=A(rel(sv.deg));
      const gr=g.createLinearGradient(cx,cy,cx+Math.cos(a)*R,cy+Math.sin(a)*R);
      gr.addColorStop(0,'rgba(248,162,58,0)'); gr.addColorStop(1,ACCENT);
      g.globalAlpha=0.45+0.55*sv.rel; g.strokeStyle=gr; g.lineWidth=2.5; g.lineCap='round';
      g.beginPath(); g.moveTo(cx,cy); g.lineTo(cx+Math.cos(a)*(R-18),cy+Math.sin(a)*(R-18)); g.stroke();
      g.lineCap='butt'; g.globalAlpha=1;}
    for(const t of snd.hits){ if(t.age>5) continue; const a=A(rel(t.deg));
      g.globalAlpha=1-t.age/5; g.fillStyle='#fff';
      g.beginPath(); g.arc(cx+Math.cos(a)*(R-9),cy+Math.sin(a)*(R-9),3.5,0,7); g.fill(); g.globalAlpha=1;}
  }
  const fo=on&&folOn();           // (on is false on the first call, before folOn exists)
  if(fo){ g.fillStyle=FOL;
    for(const s of fo.speakers_deck||[]){const a=A(rel(s)); g.beginPath(); g.arc(cx+Math.cos(a)*(R-22),cy+Math.sin(a)*(R-22),4,0,7); g.fill();}
    if(fo.target_deck!=null){const a=A(rel(fo.target_deck)), p=(r,da)=>[cx+Math.cos(a+da)*r,cy+Math.sin(a+da)*r];
      g.beginPath(); g.moveTo(...p(R-30,0)); g.lineTo(...p(R-42,-0.12)); g.lineTo(...p(R-42,0.12)); g.closePath(); g.fill();}}
  g.fillStyle='#e8eaef'; g.beginPath(); g.arc(cx,cy,4,0,7); g.fill();           // the deck
  g.beginPath(); g.moveTo(cx,cy-R-1); g.lineTo(cx-6,cy-R+9); g.lineTo(cx+6,cy-R+9); g.closePath(); g.fill();   // camera
  g.fillStyle='#596173'; g.font='600 9px system-ui,sans-serif'; g.textAlign='center'; g.textBaseline='middle';
  g.fillText('CAM',cx,cy-R*0.5); g.textAlign='start';
}
function sndPanel(){
  const s=snd||{}, tag=$('sndTag'), on=s.connected&&!s.off;
  tag.textContent=s.off?'off':on?`live · ${s.lag_ms==null?'-':s.lag_ms} ms`:'no data'; tag.className='tag '+(on?'ok':s.off?'':'bad');
  setPill('pMic',s.off?null:!!on); sfShow(); folShow();
  const sb=on?(s.sources&&s.sources.length?s.sources.map(v=>Math.round(v.deg)):s.peak_deg!=null?[s.peak_deg]:[]):[];
  $('kPeak').innerHTML=sb.length?sb.map(d=>`${d}°`).join(' · '):'-';
  const h=on&&s.hits&&s.hits.length?s.hits[s.hits.length-1]:null;
  $('kHit').innerHTML=h?`${Math.round(h.deg)}°<small>${h.age.toFixed(1)} s ago</small>`:'-';
  $('kAct').style.width=on&&s.act!=null?Math.min(100,s.act*100)+'%':'0';}
drawCompass(); window.addEventListener('resize',drawCompass);
// ---- speech direction filter: the switch sets it on the server (POST /speech_filter), /sound reports it back
const sfBox=$('speechFilter'); let sfInit=false;
sfBox.onchange=()=>fetch('/speech_filter',{method:'POST',body:JSON.stringify({enabled:sfBox.checked})});
function sfShow(){ const f=snd&&snd.speech_filter, el=$('sfState');
  if(!f){el.textContent='-'; return;}
  if(!sfInit){sfBox.checked=f.enabled; sfInit=true;}
  el.textContent=!f.enabled?'Off: Whisper hears the mic closest to the sound.'
    :f.deg==null?'On, no speaker in view: Whisper hears the mic closest to the sound.'
    :`On: Whisper hears ${f.deg.toFixed(0)}° ± ${f.half.toFixed(0)}° (blue on the 360° bar).`;}
// ---- turn to the speaker: the switch sets it on the server (POST /follow), /sound reports it back
// together with what software/servo/follow_speaker.py is doing
const folBox=$('follow'); let folClick=-1e9;
const FOL='#3ecf8e';
folBox.onchange=()=>{folClick=performance.now();
  fetch('/follow',{method:'POST',body:JSON.stringify({enabled:folBox.checked})});};
const folOn=()=>{const f=snd&&snd.follow; return f&&f.running&&f.active&&!f.error?f:null;};
function folShow(){ const f=snd&&snd.follow, el=$('folState'), tag=$('folTag');
  if(!f){el.textContent='-'; tag.textContent='-'; tag.className='tag'; return;}
  if(performance.now()-folClick>1500) folBox.checked=f.enabled;
  const dry=f.dry_run?' (dry run: simulated servo, nothing moves)':'';
  let txt, t='-', cls='';
  if(!f.running){
    t='not running'; cls=f.enabled?'bad':'';
    txt='follow_speaker.py is not running on the Jetson: sudo systemctl start kit2026-follow-speaker';}
  else if(f.error){t='servo error'; cls='bad'; txt='Servo: '+f.error;}
  else if(!f.active){t='off'; txt='Off: the deck stays where it is and the servo port is free.';}
  else{
    t=f.moving?'turning':'on'; cls='ok';
    const n=(f.speakers_deck||[]).length, r=f.target_deck==null?null:Math.round(rel(f.target_deck));
    const what=n>1?`the middle of ${n} speakers`:n==1?'the speaker':'the target';
    txt=r==null?'On, no speaker yet: holding.'
      :`${f.moving?'Turning to':'Facing'} ${what}`+(Math.abs(r)>2?` (${r>0?'+':''}${r}°)`:'')+'.';
    if(!f.web) txt+=' Started by hand: it follows whatever this switch says.';}
  el.textContent=txt+dry; tag.textContent=t; tag.className='tag '+cls;
  setPill('pFol',!f.running?null:f.error?false:f.active?true:null);}
function draw(){
  const w=img.clientWidth, h=img.clientHeight, dpr=window.devicePixelRatio||1;
  if(cv.width!=Math.round(w*dpr)||cv.height!=Math.round(h*dpr)){cv.width=Math.round(w*dpr);cv.height=Math.round(h*dpr);}
  ctx.setTransform(dpr,0,0,dpr,0,0); ctx.clearRect(0,0,w,h);
  drawSound(w,h);
  const now=performance.now();
  srcName=null;
  if(last && last.detections && now-lastT<1500){
    // the box with the most sound in it (if any is clearly hot) is marked as the source
    let best=null, bestHeat=HOT;
    const dets=shown(last);
    for(const d of dets){const v=heatAt(d); if(v>bestHeat){best=d; bestHeat=v;}}
    trackSpeaker(best, now);
    if(best) srcName=best.name;
    const fs=Math.max(11,Math.min(14,Math.round(w/90)));
    if($('showBoxes').checked) for(const d of dets){
      const [x1,y1,x2,y2]=d.box, X=x1*w, Y=y1*h, W=(x2-x1)*w, H=(y2-y1)*h, hot=d===best, col=hot?ACCENT:color(d.cls);
      ctx.beginPath(); ctx.roundRect(X,Y,W,H,8);
      if(hot){ctx.fillStyle='rgba(248,162,58,.08)'; ctx.fill(); ctx.shadowColor=ACCENT; ctx.shadowBlur=18;}
      ctx.lineWidth=hot?3:2; ctx.strokeStyle=col; ctx.stroke(); ctx.shadowBlur=0;
      const label=`${d.name} ${(d.conf*100).toFixed(0)}%`+(hot?'  ♪ sound':'');
      pillLabel(label,X,Math.max(2,Y-fs*1.65-4),col,'#111',fs);
    }
  }
  drawBubble(w,h,now);
  requestAnimationFrame(draw);
}
// ---- speech bubbles: Whisper's text from the deck mics on the person making the sound
// The speaker is the person box that was last the hottest in the sound heatmap. While they
// talk the heat can dip between words, so the speaker is followed from frame to frame by box
// overlap and kept for SPEAKER_MS after their box was last hot.
const SPEAKER_MS=6000, FINAL_MS=6000;
let speaker=null, speech=null;   // speaker {box, hotT, seenT}; speech {utt, text, final, t}
const iou=(a,b)=>{const x1=Math.max(a[0],b[0]),y1=Math.max(a[1],b[1]),x2=Math.min(a[2],b[2]),y2=Math.min(a[3],b[3]);
  const i=Math.max(0,x2-x1)*Math.max(0,y2-y1), u=(a[2]-a[0])*(a[3]-a[1])+(b[2]-b[0])*(b[3]-b[1])-i; return u>0?i/u:0;};
function trackSpeaker(best, now){
  if(best&&best.name==='person'){speaker={box:best.box, hotT:now, seenT:now}; return;}
  if(!speaker) return;
  let m=null, mv=0.3;
  for(const d of last.detections) if(d.name==='person'){const v=iou(d.box,speaker.box); if(v>mv){m=d; mv=v;}}
  if(m){speaker.box=m.box; speaker.seenT=now;}
  if(now-speaker.hotT>SPEAKER_MS) speaker=null;
}
function wrapText(text, maxW){
  const words=text.split(/\s+/), lines=[]; let cur='';
  for(const wd of words){const t=cur?cur+' '+wd:wd; if(ctx.measureText(t).width>maxW&&cur){lines.push(cur); cur=wd;} else cur=t;}
  if(cur) lines.push(cur);
  return lines.length>3?['…'+lines.slice(-3)[0]].concat(lines.slice(-2)):lines;
}
function drawBubble(w,h,now){
  if(!speech||!speech.text||!speaker||!$('showSpeech').checked) return;
  if(now-speaker.seenT>1000) return;      // the speaker's box is gone (turned away, out of view)
  if(now-speech.t>FINAL_MS) return;      // also a partial that never got its final
  const fs=Math.max(14,Math.round(w/48)); ctx.font=`${speech.final?'500 ':'italic '}${fs}px system-ui,sans-serif`;
  const lines=wrapText(speech.text, Math.min(w*0.42, 460)), lh=fs*1.3, pad=fs*0.75;
  const bw=Math.max(...lines.map(l=>ctx.measureText(l).width))+2*pad, bh=lines.length*lh+2*pad-(lh-fs);
  const [x1,y1,x2]=speaker.box, cx=(x1+x2)/2*w, top=y1*h, tail=fs*0.8;
  let bx=Math.min(Math.max(cx-bw/2,6),w-bw-6), by=top-tail-bh-fs*2;          // above the box and its label
  let below=false; if(by<6){by=Math.min(top+fs*2.4+tail, h-bh-44); below=true;}   // no room above: inside the box
  const tx=Math.min(Math.max(cx,bx+pad+tail),bx+bw-pad-tail);
  ctx.globalAlpha=speech.final?Math.min(1,(FINAL_MS-(now-speech.t))/800):0.94;
  ctx.fillStyle='#fff'; ctx.shadowColor='rgba(0,0,0,.45)'; ctx.shadowBlur=18; ctx.shadowOffsetY=4;
  ctx.beginPath(); ctx.roundRect(bx,by,bw,bh,fs*0.9);
  if(below){ctx.moveTo(tx-tail*0.7,by); ctx.lineTo(tx,by-tail); ctx.lineTo(tx+tail*0.7,by);}
  else{ctx.moveTo(tx+tail*0.7,by+bh); ctx.lineTo(tx,by+bh+tail); ctx.lineTo(tx-tail*0.7,by+bh);}
  ctx.fill(); ctx.shadowBlur=0; ctx.shadowOffsetY=0;
  ctx.fillStyle=speech.final?'#14161b':'#6b7280'; ctx.textBaseline='top';
  lines.forEach((l,i)=>ctx.fillText(l,bx+pad,by+pad+i*lh));
  ctx.globalAlpha=1;
}
// Whisper (software/whisper/transcriber.py, port 8081), relayed by this server as /speech:
// only the deck mics (input tcp:5701), not the laptop mic.
const said=$('said'), logEl=$('log'), heard=[];
const esc=s=>s.replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
const wes=new EventSource('/speech?all');
wes.onmessage=e=>{let r; try{r=JSON.parse(e.data);}catch(_){return;}
  if(r&&r.type==='raw'){addRaw(r); return;}
  if(!r||(r.type!=='partial'&&r.type!=='final')||r.source!=='tcp:5701') return;
  lastSpeechT=performance.now(); setPill('pWsp',true);
  if(r.type==='final'&&!r.text){ if(speech&&speech.utt===r.utt&&!speech.final) speech=null; return; }
  if(r.type==='partial'&&speech&&speech.final&&speech.utt===r.utt) return;   // late partial
  speech={utt:r.utt, text:r.text, final:r.type==='final', t:performance.now()};
  said.textContent=r.text; said.className=r.type==='final'?'':'partial';
  if(r.type==='final'){
    heard.unshift({text:r.text, t:new Date().toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',second:'2-digit'})});
    heard.length=Math.min(heard.length,6);
    logEl.innerHTML=heard.map(x=>`<li><time>${x.t}</time><span>${esc(x.text)}</span></li>`).join('');}};
requestAnimationFrame(draw);
// ---- Whisper raw output (transcriber raw events, relayed: /speech?all, /whisper/raw.json)
let HOT=0.5;
const rawEl=$('raw'), rawAll=[], rawSeen=new Set();
const srcLabel=s=>s==='tcp:5701'?'deck':s==='tcp:5700'?'laptop':s;
const fmtT=w=>new Date(w*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',second:'2-digit'});
function rawShown(r){
  if(r.source!=='tcp:5701'&&!$('rawLaptop').checked) return false;
  if(r.kind==='partial'&&!$('rawPartials').checked) return false;
  const kept=(r.segments||[]).some(x=>x.kept);
  if(!kept&&r.kind!=='partial'&&!$('rawRejected').checked) return false;
  return true;}
function rawItem(r){
  const segs=r.segments||[], kept=segs.some(x=>x.kept);
  const li=document.createElement('li');
  li.className='k-'+r.kind+(r.kind==='final'&&!kept?' none':'');
  const kind=r.kind==='vad_drop'?'vad drop':r.kind==='final'&&!kept?'rejected':r.kind;
  let body='';
  if(segs.length) body=segs.map(x=>`<span class="seg ${x.kept?'kept':'drop'}"${x.why?` title="${esc(x.why)}"`:''}>${esc(x.text||'')}`+
     `<small>${x.avg_logprob.toFixed(2)} / ${x.no_speech_prob.toFixed(2)}${x.why?' · '+esc(x.why):''}</small></span>`).join('');
  else if(r.kind==='final') body='<span class="why">Whisper returned nothing</span>';
  else if(r.why) body=`<span class="why">${esc(r.why)}</span>`;
  const meta=[r.audio_s!=null?r.audio_s.toFixed(1)+' s':null, r.peak_dbfs!=null?`peak ${r.peak_dbfs} dBFS`:null,
    r.language?`lang ${r.language}${r.language_set&&r.language_set!=='auto'?' (set '+r.language_set+')':''}`:null,
    r.infer_ms!=null?r.infer_ms+' ms':null].filter(Boolean).join(' · ');
  li.innerHTML=`<time>${fmtT(r.wall_time)}</time><span class="src">${esc(srcLabel(r.source||''))}</span>`+
    `<span class="kind">${kind}</span><div>${body}</div>`+(meta?`<span class="meta">${meta}</span>`:'');
  return li;}
function rawCount(){
  const f=rawAll.filter(r=>r.kind==='final'), ok=f.filter(r=>(r.segments||[]).some(x=>x.kept)).length;
  $('rawTag').textContent=`${f.length} runs · ${ok} kept · ${f.length-ok} rejected · ${rawAll.filter(r=>r.kind==='vad_drop').length} VAD drops`;}
function addRaw(r, bulk){
  const key=[r.source,r.utt,r.kind,r.wall_time].join('|'); if(rawSeen.has(key)) return; rawSeen.add(key);
  rawAll.push(r); if(rawAll.length>400) rawAll.shift();
  if(bulk) return;
  if(r.source==='tcp:5701'){lastSpeechT=performance.now(); setPill('pWsp',true);}
  rawCount(); if(!rawShown(r)) return;
  const stick=rawEl.scrollHeight-rawEl.scrollTop-rawEl.clientHeight<40;
  const e=rawEl.querySelector('.empty'); if(e) e.remove();
  rawEl.appendChild(rawItem(r)); while(rawEl.children.length>400) rawEl.firstChild.remove();
  if(stick) rawEl.scrollTop=rawEl.scrollHeight;}
function rawRender(){
  const items=rawAll.filter(rawShown).map(rawItem); rawEl.replaceChildren(...items);
  if(!items.length) rawEl.innerHTML='<li class="empty">nothing yet</li>';
  rawEl.scrollTop=rawEl.scrollHeight; rawCount();}
for(const id of ['rawRejected','rawPartials','rawLaptop']) $(id).addEventListener('change',rawRender);
fetch('/whisper/raw.json').then(r=>r.json()).then(a=>{a.forEach(r=>addRaw(r,true)); rawRender();}).catch(()=>{});
const vpct=db=>Math.max(0,Math.min(100,(db+90)/80*100));
async function vadPoll(){try{const s=await (await fetch('/whisper/stats.json')).json();
  $('vadLvl').style.width=vpct(s.level_db)+'%'; $('vadThr').style.left=vpct(s.threshold_db)+'%';
  $('vadM').className='meter vadm'+(s.speaking?' on':'');
  $('vadTxt').textContent=`${s.level_db} dB · threshold ${s.threshold_db} (floor ${s.floor_db}) · ${srcLabel(s.source)}${s.speaking?' · speaking':''}`;}
 catch(e){$('vadTxt').textContent='transcriber not reachable';}
 setTimeout(vadPoll,300)}
vadPoll();
// ---- settings (live_settings.py): saved on the Jetson, applied at once
let setDef=null;
function langShow(l){for(const b of document.querySelectorAll('.lang button')) b.classList.toggle('on',b.dataset.lang===l);}
for(const b of document.querySelectorAll('.lang button')) b.onclick=()=>{langShow(b.dataset.lang); setSend({language:b.dataset.lang});};
function setRender(d){
  setDef=d; HOT=+d.values.hot; langShow(d.values.language);
  $('setTag').textContent=d.changed.length?`${d.changed.length} changed`:'defaults';
  $('setNote').textContent=(d.whisper_error?d.whisper_error+' · ':'')+'saved in '+d.file;
  const groups={}; for(const f of d.schema)(groups[f.group]=groups[f.group]||[]).push(f);
  $('sets').innerHTML=Object.entries(groups).map(([g,fs])=>`<div class="sgrp"><h3>${esc(g)}</h3>`+fs.map(f=>{
    const v=d.values[f.key], id='s_'+f.key; let ctl;
    if(f.kind==='num'){const [lo,hi,st]=f.options;
      ctl=`<input type="range" min="${lo}" max="${hi}" step="${st}" value="${v}" data-k="${f.key}">`+
          `<input type="number" id="${id}" min="${lo}" max="${hi}" step="${st}" value="${v}" data-k="${f.key}">`;}
    else if(f.kind==='select') ctl=`<select id="${id}" data-k="${f.key}">`+f.options.map(o=>`<option${o===v?' selected':''}>${o}</option>`).join('')+'</select>';
    else ctl=`<input type="text" id="${id}" value="${esc(String(v??''))}" data-k="${f.key}" placeholder="(none)">`;
    return `<div class="set${d.changed.includes(f.key)?' changed':''}" title="default: ${esc(String(f.default))}"><label for="${id}">${esc(f.label)}</label>`+
      `<div class="ctl">${ctl}</div><p>${esc(f.help)}</p></div>`;}).join('')+'</div>').join('');}
async function setSend(body){
  try{const r=await fetch('/settings',{method:'POST',body:JSON.stringify(body)});
    if(!r.ok){$('setNote').textContent=await r.text(); return;} setRender(await r.json());}
  catch(e){$('setNote').textContent='not saved: '+e;}}
$('sets').addEventListener('input',e=>{const k=e.target.dataset.k; if(!k||e.target.type==='text') return;
  for(const el of document.querySelectorAll(`#sets [data-k="${k}"]`)) if(el!==e.target) el.value=e.target.value;});
$('sets').addEventListener('change',e=>{const k=e.target.dataset.k; if(k) setSend({[k]:e.target.value});});
$('setReset').onclick=()=>{if(confirm('Reset every setting to its default?')) setSend({reset:true});};
fetch('/settings').then(r=>r.json()).then(setRender).catch(()=>{$('sets').innerHTML='<div class="empty">settings not available</div>';});
setInterval(()=>{if(!document.querySelector('#sets :focus')) fetch('/settings').then(r=>r.json()).then(d=>{
  if(JSON.stringify(d.values)!==JSON.stringify(setDef&&setDef.values)||d.whisper_error!==(setDef&&setDef.whisper_error)) setRender(d);}).catch(()=>{});},5000);
// ---- detections list
// "People only": boxes, this list and the sound source keep only the person detections
const peopleOnly=()=>$('peopleOnly').checked;
const shown=r=>peopleOnly()?r.detections.filter(d=>d.name==='person'):r.detections;
function list(r){
  const ds=shown(r), po=peopleOnly();
  const counts={}; for(const d of ds){(counts[d.name]=counts[d.name]||{n:0,c:d.cls,best:0}).n++; counts[d.name].best=Math.max(counts[d.name].best,d.conf);}
  const names=Object.keys(counts).sort((a,b)=>counts[b].n-counts[a].n||counts[b].best-counts[a].best);
  $('detTag').textContent=po?(ds.length==1?'1 person':`${ds.length||'no'} people`):ds.length?`${ds.length} in view`:'none';
  $('detTitle').textContent=po?'People':'Detections';
  $('dets').innerHTML=names.length?names.map(n=>{const k=counts[n], col=color(k.c), p=(k.best*100).toFixed(0);
   return `<div class="det${n===srcName?' src':''}"><span class="sw" style="background:${col}"></span>`+
    `<span class="n">${n}${k.n>1?`<small>&times;${k.n}</small>`:''}</span><span class="c">${p}%</span>`+
    `<span class="cb"><i style="width:${p}%;background:${col}"></i></span></div>`}).join('')
   :`<div class="empty">${po?'no people in view':'nothing detected'}</div>`;
}
// the switches keep their state over a reload
for(const el of document.querySelectorAll('.tg input:not(#speechFilter):not(#follow)')){
  const v=localStorage.getItem('kit2026.'+el.id); if(v!=null) el.checked=v==='1';
  el.addEventListener('change',()=>{localStorage.setItem('kit2026.'+el.id,el.checked?'1':'0'); if(last) list(last);});}
if(new URLSearchParams(location.search).has('people')) $('peopleOnly').checked=true;   // link: /?people
let lastList=0;
const es=new EventSource('/detections');
es.onmessage=e=>{last=JSON.parse(e.data); lastT=performance.now();
  if(last&&lastT-lastList>250){lastList=lastT; list(last);}};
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
        self._lock = threading.Lock()

    def report(self, status):
        with self._lock:
            self.status, self.t_status = status, time.monotonic()

    def snapshot(self):
        with self._lock:
            age = None if self.t_status is None else time.monotonic() - self.t_status
            out: dict = {"enabled": self.enabled, "running": age is not None and age < 3.0}
            if out["running"]:
                out.update(self.status)
            return out


def make_http_handler(rx: CameraReceiver, sound=None,
                      speech_url="http://127.0.0.1:8081/events", speech_source="tcp:5701",
                      flink=None, settings=None, follow=None):
    whisper_base = speech_url.rsplit("/", 1)[0]
    follow = follow or FollowState()

    def sound_snapshot():
        snap: dict = sound.snapshot() if sound else {"connected": False, "off": True}
        snap["follow"] = follow.snapshot()
        return snap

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
            if path == "/":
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
            elif path == "/follow.json":
                self._send(200, "application/json", json.dumps(follow.snapshot()).encode())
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
            elif path == "/settings":
                if settings is None:
                    return self._send(503, "text/plain", b"no settings\n")
                self._send(200, "application/json", json.dumps(settings.snapshot()).encode())
            else:
                self._send(404, "text/plain", b"not found\n")

        def do_POST(self):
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
                else:                                   # the page's switch
                    follow.enabled = bool(body.get("enabled"))
                    log.info("turn to the speaker %s", "on" if follow.enabled else "off")
                return self._send(200, "application/json", json.dumps(follow.snapshot()).encode())
            if self.path != "/control":
                return self._send(404, "text/plain", b"not found\n")
            try:
                n = int(self.headers.get("Content-Length", 0))
                cmd = json.loads(self.rfile.read(n) or b"{}")
                ok = rx.send_control(cmd)
            except (ValueError, OSError) as e:
                return self._send(400, "text/plain", ("%s\n" % e).encode())
            self._send(200 if ok else 503, "application/json", json.dumps({"sent": ok}).encode())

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
                                self.wfile.write(line + b"\n")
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
    ap.add_argument("--no-bgr", action="store_true",
                    help="skip BGR conversion (nothing on the Jetson consumes frames yet)")
    ap.add_argument("--model", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "models", "yolo26n.onnx"),
        help="YOLO ONNX model for detection on the GPU ('' = no detection)")
    ap.add_argument("--conf", type=float, default=0.35, help="detection confidence threshold")
    ap.add_argument("--detect-fps", type=float, default=10.0,
                    help="run YOLO at most this often (default 10; 0 = on every frame, 30 fps); frees "
                         "the GPU for Whisper")
    ap.add_argument("--sound-port", type=int, default=5900,
                    help="udp port for tools/doa_live.py --map-to (0 = no sound overlay)")
    ap.add_argument("--sound-range", type=float, default=1.5,
                    help="assumed distance of sounds in m, for the parallax between mics and camera")
    ap.add_argument("--speech-filter", choices=("on", "off"), default="on",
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
                        jpeg_quality=args.jpeg_quality, relay=relay)
    if args.model and os.path.exists(args.model):
        def load_detector():  # the first run builds the TensorRT engine, which takes minutes
            try:
                from detector import DetectorWorker, TrtYolo
                worker = DetectorWorker(TrtYolo(args.model, conf=args.conf), None,
                                        max_fps=args.detect_fps)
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
                             aspect_fn=aspect)
        sound.start()
        from sound_overlay import SpeechFilterLink

        def fresh_dets():                 # only detections from the last second count
            return rx.latest_detections() if time.monotonic() - rx.det_time < 1.0 else None
        flink = SpeechFilterLink(sound, fresh_dets, args.speech_filter_port,
                                 enabled=args.speech_filter == "on")
        flink.start()
    from live_settings import LiveSettings
    settings = LiveSettings(args.settings, sound, flink, args.speech_url.rsplit("/", 1)[0])
    ThreadingHTTPServer.daemon_threads = True
    http = ThreadingHTTPServer(("0.0.0.0", args.http_port), make_http_handler(
        rx, sound, args.speech_url, args.speech_source, flink, settings))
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
