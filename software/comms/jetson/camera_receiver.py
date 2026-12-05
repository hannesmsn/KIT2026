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
PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>KIT2026 camera</title>
<style>
 body{margin:0;background:#111;color:#ddd;font:14px/1.4 system-ui,sans-serif;display:flex;flex-wrap:wrap}
 #v{flex:1 1 640px;display:flex;align-items:center;justify-content:center;min-height:60vh;background:#000;align-self:flex-start;position:sticky;top:0}
 #wrap{position:relative;line-height:0}
 #wrap img{max-width:100%;max-height:100vh;height:auto;aspect-ratio:4/3;display:block;background:#1a1a1a}
 #ov{position:absolute;left:0;top:0;width:100%;height:100%;pointer-events:none}
 #s{flex:0 0 320px;padding:16px;box-sizing:border-box}
 h1{font-size:16px;margin:0 0 12px} h2{font-size:14px;margin:18px 0 6px}
 table{border-collapse:collapse;width:100%}
 td{padding:3px 0;border-bottom:1px solid #222} td:last-child{text-align:right;font-variant-numeric:tabular-nums}
 .bad{color:#f66} .ok{color:#6c6} code{color:#9cf;word-break:break-all}
 #dets td:first-child{display:flex;align-items:center;gap:6px}
 .sw{display:inline-block;width:10px;height:10px;border-radius:2px}
 label{display:block;margin:4px 0;cursor:pointer}
</style></head><body>
<div id="v"><div id="wrap"><img id="img" src="/stream.mjpg" width="1280" height="960" alt="waiting for the Pi camera..."><canvas id="ov"></canvas></div></div>
<div id="s"><h1>Pi &rarr; Jetson camera + YOLO + sound</h1>
<h2>Sound</h2><table id="snd"><tr><td>waiting...</td><td></td></tr></table>
<label><input type="checkbox" id="showHeat" checked> heatmap over the picture</label>
<label><input type="checkbox" id="showRing" checked> 360&deg; bar (bottom)</label>
<label><input type="checkbox" id="showSpeech" checked> speech bubble on the speaking person (Whisper)</label>
<p style="margin:4px 0 0;color:#aaa">Last said: <span id="said" style="color:#ddd">-</span></p>
<h2>Detections</h2><table id="dets"><tr><td>waiting for the detector...</td><td></td></tr></table>
<h2>Link</h2><table id="t"></table>
<p>Full-quality H.264:<br><code id="ff">ffplay -fflags nobuffer -flags low_delay -framedrop -f h264 tcp://HOST:8554</code></p>
<p>Raw detections: <code>/detections</code> (event stream), <code>/detections.json</code></p>
<p>Sound map: <code>/sound</code> (event stream), <code>/sound.json</code>. The mics lie in one plane, so the heatmap shows the bearing well but not the height: a sound shows as a vertical band.</p></div>
<script>
const ff=document.getElementById('ff'); ff.textContent=ff.textContent.replace('HOST',location.hostname);
const rows=[["Pi connected","pi_connected"],["Receive fps","receive_fps"],["Receive Mbit/s","receive_mbps"],
["Capture &rarr; Jetson ms","capture_to_jetson_ms"],["Wi-Fi RTT ms","rtt_ms"],["Detector","detector"],
["Detections / s","detect_fps"],["Inference ms (GPU)","infer_ms"],["Lost in transit","frames_lost_in_transit"],
["Pi dropped (slow link)","pi_status.dropped"],["Pi CPU &deg;C","pi_status.cpu_temp_c"],["Pi power flags","pi_status.throttled"],
["Resolution","res"],["H.264 viewers","h264_viewers"]];
const get=(o,p)=>p.split('.').reduce((a,k)=>a==null?a:a[k],o);
async function tick(){try{const s=await (await fetch('/stats.json')).json();
 const set=(s.pi_status||{}).settings||{};s.res=set.width?set.width+'x'+set.height+' @ '+set.fps:null;
 if(set.width&&set.height) document.getElementById("img").style.aspectRatio=set.width+"/"+set.height;
 document.getElementById('t').innerHTML=rows.map(([n,p])=>{const v=get(s,p);
 const c=p=='pi_connected'?(v?'ok':'bad'):'';return `<tr><td>${n}</td><td class="${c}">${v==null?'-':v}</td></tr>`}).join('')}
 catch(e){} setTimeout(tick,1000)}
tick();
// boxes over the video
const img=document.getElementById('img'), cv=document.getElementById('ov'), ctx=cv.getContext('2d');
const color=c=>`hsl(${(c*47)%360} 90% 55%)`;
let last=null, lastT=0;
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
  sndTable();};
const wrapDeg=a=>((a%360)+540)%360-180;
// x on the 360 bar: the camera's direction in the middle, the same left/right as the picture
const ringX=(az,w)=>(0.5+(snd&&snd.flipped?wrapDeg(az-snd.yaw):wrapDeg(snd.yaw-az))/360)*w;
function heatAt(d){ // hottest heatmap cell inside a detection box, 0..1
  if(!sndMap||!snd.connected) return 0; const [x1,y1,x2,y2]=d.box; let m=0;
  for(let y=Math.max(0,Math.floor(y1*snd.h));y<Math.min(snd.h,Math.ceil(y2*snd.h));y++)
    for(let x=Math.max(0,Math.floor(x1*snd.w));x<Math.min(snd.w,Math.ceil(x2*snd.w));x++) m=Math.max(m,sndMap[y*snd.w+x]);
  return m/255;}
function drawSound(w,h){
  if(!snd||!snd.map||!snd.connected) return;
  if(document.getElementById('showHeat').checked){
    ctx.imageSmoothingEnabled=true; ctx.imageSmoothingQuality='high'; ctx.drawImage(hc,0,0,w,h);}
  ctx.font='12px system-ui,sans-serif'; ctx.textBaseline='top';
  for(const t of snd.hits.slice(-4)){ if(t.u==null||t.age>2.5) continue;   // the bearing of the last few sound onsets
    const x=t.u*w, a=1-t.age/2.5; ctx.globalAlpha=a; ctx.strokeStyle='#fff'; ctx.lineWidth=2;
    ctx.setLineDash([6,5]); ctx.beginPath(); ctx.moveTo(x,0); ctx.lineTo(x,h); ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle='#fff'; ctx.fillText(`${t.deg.toFixed(0)}\u00b0`,x+4,t.v*h+4); ctx.globalAlpha=1;}
  if(!document.getElementById('showRing').checked) return;
  const bh=22, by=h-bh; ctx.fillStyle='rgba(0,0,0,.55)'; ctx.fillRect(0,by,w,bh);
  const n=sndRing.length;
  for(let i=0;i<n;i++){const c=LUT[sndRing[i]], x=ringX(i,w), x2=ringX(i+1,w); if(Math.abs(x2-x)>w/2) continue;
    ctx.fillStyle=`rgba(${c[0]},${c[1]},${c[2]},${Math.min(1,c[3]/255*1.4)})`; ctx.fillRect(Math.min(x,x2),by,Math.abs(x2-x)+0.6,bh);}
  ctx.strokeStyle='rgba(255,255,255,.8)'; ctx.lineWidth=1; const f0=ringX(snd.fov[0],w), f1=ringX(snd.fov[1],w);
  ctx.strokeRect(Math.min(f0,f1),by+0.5,Math.abs(f1-f0),bh-1);
  ctx.fillStyle='rgba(255,255,255,.7)'; ctx.font='10px system-ui,sans-serif';
  for(const a of [0,90,180,270]){const x=ringX(a,w); ctx.fillRect(x,by,1,5); ctx.fillText(a+'\u00b0',x+2,by+1);}
  for(const t of snd.hits){ if(t.age>5) continue; ctx.globalAlpha=1-t.age/5; ctx.fillStyle='#fff';
    ctx.beginPath(); ctx.arc(ringX(t.deg,w),by+bh/2+3,4,0,7); ctx.fill(); ctx.globalAlpha=1;}
}
function sndTable(){
  const s=snd||{}, rows=s.off?[['Sound overlay','off']]:[
   ['Mics (doa_live --map-to)', s.connected?`<span class="ok">${s.source}</span>`:'<span class="bad">no data</span>'],
   ['Loudest bearing', s.peak_deg==null?'-':s.peak_deg+'&deg;'],
   ['Sound activity', s.act==null?'-':(s.act*100).toFixed(0)+' %'],
   ['Last onset', s.hits&&s.hits.length?`${s.hits[s.hits.length-1].deg}&deg; (${s.hits[s.hits.length-1].age.toFixed(1)} s ago)`:'-'],
   ['Sound &rarr; sent ms', s.lag_ms==null?'-':s.lag_ms]];
  document.getElementById('snd').innerHTML=rows.map(([n,v])=>`<tr><td>${n}</td><td>${v}</td></tr>`).join('');}
function draw(){
  const w=img.clientWidth, h=img.clientHeight, dpr=window.devicePixelRatio||1;
  if(cv.width!=Math.round(w*dpr)||cv.height!=Math.round(h*dpr)){cv.width=Math.round(w*dpr);cv.height=Math.round(h*dpr);}
  ctx.setTransform(dpr,0,0,dpr,0,0); ctx.clearRect(0,0,w,h);
  drawSound(w,h);
  const now=performance.now();
  if(last && now-lastT<1500){
    ctx.font='13px system-ui,sans-serif'; ctx.textBaseline='top';
    // the box with the most sound in it (if any is clearly hot) is marked as the source
    let best=null, bestHeat=0.5;
    for(const d of last.detections){const v=heatAt(d); if(v>bestHeat){best=d; bestHeat=v;}}
    trackSpeaker(best, now);
    for(const d of last.detections){
      const [x1,y1,x2,y2]=d.box, X=x1*w, Y=y1*h, W=(x2-x1)*w, H=(y2-y1)*h, col=color(d.cls);
      ctx.lineWidth=d===best?5:2; ctx.strokeStyle=d===best?'#fff':col; ctx.strokeRect(X,Y,W,H);
      const label=`${d.name} ${(d.conf*100).toFixed(0)}%`+(d===best?'  \u266a sound':''), tw=ctx.measureText(label).width+8;
      ctx.fillStyle=d===best?'#fff':col; ctx.fillRect(X,Math.max(0,Y-18),tw,18);
      ctx.fillStyle='#000'; ctx.fillText(label,X+4,Math.max(0,Y-18)+2);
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
  const words=text.split(/\\s+/), lines=[]; let cur='';
  for(const wd of words){const t=cur?cur+' '+wd:wd; if(ctx.measureText(t).width>maxW&&cur){lines.push(cur); cur=wd;} else cur=t;}
  if(cur) lines.push(cur);
  return lines.length>3?['\u2026'+lines.slice(-3)[0]].concat(lines.slice(-2)):lines;
}
function drawBubble(w,h,now){
  if(!speech||!speech.text||!speaker||!document.getElementById('showSpeech').checked) return;
  if(now-speaker.seenT>1000) return;      // the speaker's box is gone (turned away, out of view)
  if(now-speech.t>FINAL_MS) return;      // also a partial that never got its final
  const fs=Math.max(14,Math.round(w/45)); ctx.font=`${speech.final?'':'italic '}${fs}px system-ui,sans-serif`;
  const lines=wrapText(speech.text, Math.min(w*0.42, 460)), lh=fs*1.25, pad=fs*0.6;
  const bw=Math.max(...lines.map(l=>ctx.measureText(l).width))+2*pad, bh=lines.length*lh+2*pad-(lh-fs);
  const [x1,y1,x2]=speaker.box, cx=(x1+x2)/2*w, top=y1*h, tail=fs*0.9;
  let bx=Math.min(Math.max(cx-bw/2,4),w-bw-4), by=top-tail-bh-22;        // above the box and its label
  let below=false; if(by<4){by=Math.min(top+30+tail, h-bh-30); below=true;}   // no room above: inside the box
  const tx=Math.min(Math.max(cx,bx+pad+tail),bx+bw-pad-tail);
  ctx.globalAlpha=speech.final?Math.min(1,(FINAL_MS-(now-speech.t))/800):0.92;
  ctx.fillStyle='#fff'; ctx.strokeStyle='#222'; ctx.lineWidth=2;
  ctx.beginPath(); ctx.roundRect(bx,by,bw,bh,fs*0.6); ctx.fill(); ctx.stroke();
  ctx.beginPath();
  if(below){ctx.moveTo(tx-tail*0.6,by+1); ctx.lineTo(tx,by-tail); ctx.lineTo(tx+tail*0.6,by+1);}
  else{ctx.moveTo(tx-tail*0.6,by+bh-1); ctx.lineTo(tx,by+bh+tail); ctx.lineTo(tx+tail*0.6,by+bh-1);}
  ctx.fill(); ctx.stroke(); ctx.fillRect(tx-tail*0.6+1,below?by+1:by+bh-3,tail*1.2-2,3);
  ctx.fillStyle=speech.final?'#111':'#555'; ctx.textBaseline='top';
  lines.forEach((l,i)=>ctx.fillText(l,bx+pad,by+pad+i*lh));
  ctx.globalAlpha=1;
}
// Whisper (software/whisper/transcriber.py, port 8081), relayed by this server as /speech:
// only the deck mics (input tcp:5701), not the laptop mic.
const wes=new EventSource('/speech');
wes.onmessage=e=>{let r; try{r=JSON.parse(e.data);}catch(_){return;}
  if(!r||(r.type!=='partial'&&r.type!=='final')||r.source!=='tcp:5701') return;
  if(r.type==='final'&&!r.text){ if(speech&&speech.utt===r.utt&&!speech.final) speech=null; return; }
  if(r.type==='partial'&&speech&&speech.final&&speech.utt===r.utt) return;   // late partial
  speech={utt:r.utt, text:r.text, final:r.type==='final', t:performance.now()};
  const s=document.getElementById('said'); if(s&&r.type==='final') s.textContent=r.text;};
requestAnimationFrame(draw);
function list(r){
  const counts={}; for(const d of r.detections){(counts[d.name]=counts[d.name]||{n:0,c:d.cls,best:0}).n++; counts[d.name].best=Math.max(counts[d.name].best,d.conf);}
  const names=Object.keys(counts).sort((a,b)=>counts[b].n-counts[a].n);
  document.getElementById('dets').innerHTML=names.length?names.map(n=>
   `<tr><td><span class="sw" style="background:${color(counts[n].c)}"></span>${n}</td><td>${counts[n].n} &times; (best ${(counts[n].best*100).toFixed(0)}%)</td></tr>`).join('')
   :'<tr><td>nothing detected</td><td></td></tr>';
}
let lastList=0;
const es=new EventSource('/detections');
es.onmessage=e=>{last=JSON.parse(e.data); lastT=performance.now();
  if(lastT-lastList>250){lastList=lastT; list(last);}};
</script></body></html>"""


def make_http_handler(rx: CameraReceiver, sound=None,
                      speech_url="http://127.0.0.1:8081/events", speech_source="tcp:5701"):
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
                snap = sound.snapshot() if sound else {"connected": False, "off": True}
                self._send(200, "application/json", json.dumps(snap).encode())
            elif path == "/sound":
                self._sound_sse()
            elif path == "/speech":
                self._speech_sse()
            else:
                self._send(404, "text/plain", b"not found\n")

        def do_POST(self):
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
                    snap = sound.snapshot() if sound else {"connected": False, "off": True}
                    self.wfile.write(b"data: " + json.dumps(snap).encode() + b"\n\n")
                    self.wfile.flush()
                    time.sleep(1 / 12 if snap.get("connected") else 1.0)
            except OSError:
                pass
            self.close_connection = True

        def _speech_sse(self):
            """Server-sent events: the Whisper transcriber's results for the deck mics, relayed
            from its own event stream (another port, which some browsers block from this page)."""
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
                                    not speech_source or speech_source.encode() in line):
                                self.wfile.write(line + b"\n")
                                self.wfile.flush()
                            elif line.startswith(b":"):
                                self.wfile.write(b": keepalive\n\n")
                                self.wfile.flush()
            except OSError:
                pass
            self.close_connection = True

        def _stream(self):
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
    ap.add_argument("--sound-port", type=int, default=5900,
                    help="udp port for tools/doa_live.py --map-to (0 = no sound overlay)")
    ap.add_argument("--sound-range", type=float, default=1.5,
                    help="assumed distance of sounds in m, for the parallax between mics and camera")
    ap.add_argument("--speech-url", default="http://127.0.0.1:8081/events",
                    help="Whisper transcriber's event stream, relayed as /speech for the speech bubbles")
    ap.add_argument("--speech-source", default="tcp:5701",
                    help="only this transcriber input (the deck mics); '' = all")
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
                worker = DetectorWorker(TrtYolo(args.model, conf=args.conf), None)
                worker.start()
                rx.attach_detector(worker)
                log.info("detector ready: %s", os.path.basename(args.model))
            except Exception:
                log.exception("detector disabled")
        threading.Thread(target=load_detector, daemon=True).start()
    elif args.model:
        log.warning("no model at %s, detection off", args.model)
    rx.start()
    sound = None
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
    ThreadingHTTPServer.daemon_threads = True
    http = ThreadingHTTPServer(("0.0.0.0", args.http_port), make_http_handler(rx, sound, args.speech_url,
                                                                       args.speech_source))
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
