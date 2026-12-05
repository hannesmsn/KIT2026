#!/usr/bin/env python3
"""Pi side: capture H.264 from the camera with rpicam-vid (hardware encoder) and stream it to
the Jetson over the KIT2026 protocol (see protocol.py).

    python3 camera_sender.py                      # camera -> 10.42.0.1:5600
    python3 camera_sender.py --source test.h264   # loop a recorded H.264 file instead (no camera)

Each H.264 access unit (one frame) is one VIDEO_H264 message stamped with the Pi's
monotonic clock at the moment the encoder handed it over. If the Wi-Fi can't keep up, the
send queue is flushed and sending resumes at the next keyframe, so latency never builds up.
The Jetson can change the stream settings at runtime with a CONTROL message
{"cmd": "set", "width": ..., "height": ..., "fps": ..., "bitrate": ..., "intra": ...,
"rotation": 0 | 180};
the sender then reconnects with the new settings.
"""

import argparse
import json
import logging
import os
import queue
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time

try:
    import protocol as P
except ImportError:  # running from the repo checkout: protocol.py is one level up
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    import protocol as P

log = logging.getLogger("camera_sender")

START_CODE = b"\x00\x00\x01"


class AccessUnitSplitter:
    """Splits an H.264 Annex-B byte stream into access units (one encoded frame each).

    Assumes one slice per frame start (true for the Pi's encoder and x264 defaults): a new AU
    begins at an AUD/SPS/PPS/SEI or at a slice with first_mb_in_slice == 0, once the current
    AU already holds a slice. A NAL is only known to be complete when the next start code
    arrives, so live output lags the encoder by one frame.
    """

    def __init__(self):
        self._buf = bytearray()
        self._search_from = 0
        self._au = []
        self._au_t = 0
        self._has_slice = False
        self._key = False

    def feed(self, data: bytes, t_ns: int):
        """Returns a list of (au_bytes, is_keyframe, t_ns_of_first_nal)."""
        self._buf += data
        out = []
        while True:
            start = self._buf.find(START_CODE)
            if start < 0:
                break
            nxt = self._buf.find(START_CODE, max(start + 3, self._search_from))
            if nxt < 0:
                self._search_from = max(start + 3, len(self._buf) - 3)
                break
            end = nxt
            while end > start + 3 and self._buf[end - 1] == 0:
                end -= 1  # zero byte(s) belong to the next 4-byte start code
            self._on_nal(bytes(self._buf[start + 3:end]), t_ns, out)
            del self._buf[:nxt]
            self._search_from = 0
        return out

    def flush(self, t_ns: int):
        out = []
        start = self._buf.find(START_CODE)
        if start >= 0 and len(self._buf) > start + 3:
            self._on_nal(bytes(self._buf[start + 3:]), t_ns, out)
        self._buf.clear()
        self._search_from = 0
        self._emit(out)
        return out

    def _on_nal(self, nal: bytes, t_ns: int, out) -> None:
        if not nal:
            return
        nal_type = nal[0] & 0x1F
        if nal_type in (1, 5):
            first_mb_zero = len(nal) > 1 and bool(nal[1] & 0x80)  # ue(v) == 0 -> leading bit 1
            if self._has_slice and first_mb_zero:
                self._emit(out)
        elif nal_type in (6, 7, 8, 9):
            if self._has_slice:
                self._emit(out)
        if not self._au:
            self._au_t = t_ns
        self._au.append(nal)
        if nal_type in (1, 5):
            self._has_slice = True
        if nal_type == 5:
            self._key = True

    def _emit(self, out) -> None:
        if self._au and self._has_slice:
            out.append((b"".join(b"\x00\x00\x00\x01" + n for n in self._au), self._key, self._au_t))
        self._au = []
        self._has_slice = False
        self._key = False


class Settings:
    def __init__(self, args):
        self.width = args.width
        self.height = args.height
        self.fps = args.fps
        self.bitrate = args.bitrate
        self.intra = args.intra
        self.sensor_mode = args.sensor_mode
        self.rotation = args.rotation
        self.extra = args.rpicam_args

    def as_dict(self):
        return {"width": self.width, "height": self.height, "fps": self.fps,
                "bitrate": self.bitrate, "intra": self.intra, "sensor_mode": self.sensor_mode,
                "rotation": self.rotation}

    def update(self, changes: dict) -> bool:
        changed = False
        if changes.get("rotation") is not None and int(changes["rotation"]) % 360 not in (0, 180):
            log.warning("ignoring rotation %s: rpicam-vid can only do 0 or 180", changes["rotation"])
            changes = {k: v for k, v in changes.items() if k != "rotation"}
        for key in ("width", "height", "fps", "bitrate", "intra", "rotation"):
            if key in changes and changes[key] is not None:
                value = int(changes[key]) if key != "fps" else float(changes[key])
                value = value % 360 if key == "rotation" else value
                if value != getattr(self, key):
                    setattr(self, key, value)
                    changed = True
        if "sensor_mode" in changes and changes["sensor_mode"] != self.sensor_mode:
            self.sensor_mode = changes["sensor_mode"] or ""
            changed = True
        return changed


def rpicam_command(s: Settings):
    exe = shutil.which("rpicam-vid") or shutil.which("libcamera-vid")
    if not exe:
        raise RuntimeError("rpicam-vid not found")
    cmd = [exe, "-t", "0", "-n", "--codec", "h264", "--inline", "--flush",
           "--width", str(s.width), "--height", str(s.height), "--framerate", str(s.fps),
           "--bitrate", str(s.bitrate), "--intra", str(s.intra),
           "--profile", "high", "--level", "4.1"]
    if s.sensor_mode:
        cmd += ["--mode", s.sensor_mode]
    if s.rotation:  # done by the sensor (h + v flip), so it costs nothing
        cmd += ["--rotation", str(s.rotation)]
    cmd += s.extra.split() if s.extra else []
    cmd += ["-o", "-"]
    return cmd


class Session:
    """One connection to the Jetson: camera/file reader -> queue -> socket, plus control."""

    def __init__(self, conn: P.Connection, settings: Settings, source: str, queue_frames: int):
        self.conn = conn
        self.settings = settings
        self.source = source
        self.q = queue.Queue(maxsize=queue_frames)
        self.done = threading.Event()
        self.reason = ""
        self.reconfigure = False
        self.proc = None
        self.frames_captured = 0
        self.frames_sent = 0
        self.frames_dropped = 0
        self.capture_rate = P.RateMeter()
        self.send_rate = P.RateMeter()

    def stop(self, reason: str) -> None:
        if not self.done.is_set():
            self.reason = reason
            self.done.set()

    # -- producer -----------------------------------------------------------------------
    def _enqueue(self, au: bytes, key: bool, t_ns: int, state: dict) -> None:
        self.frames_captured += 1
        self.capture_rate.add(len(au))
        if state["wait_key"] and not key:
            self.frames_dropped += 1
            return
        state["wait_key"] = False
        try:
            self.q.put_nowait((au, key, t_ns))
        except queue.Full:
            flushed = 0
            while True:
                try:
                    self.q.get_nowait()
                    flushed += 1
                except queue.Empty:
                    break
            self.frames_dropped += flushed + 1
            state["wait_key"] = True
            log.warning("link too slow: dropped %d queued frames, waiting for keyframe", flushed + 1)

    def _camera_reader(self) -> None:
        cmd = rpicam_command(self.settings)
        log.info("starting: %s", " ".join(cmd))
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     bufsize=0)
        threading.Thread(target=self._pipe_stderr, args=(self.proc,), daemon=True).start()
        splitter = AccessUnitSplitter()
        state = {"wait_key": True}
        fd = self.proc.stdout.fileno()
        while not self.done.is_set():
            data = os.read(fd, 1 << 16)
            if not data:
                break
            t = P.now_ns()
            for au, key, t_au in splitter.feed(data, t):
                self._enqueue(au, key, t_au, state)
        self.stop("camera process ended (exit code %s)" % self.proc.poll())

    @staticmethod
    def _pipe_stderr(proc) -> None:
        for line in iter(proc.stderr.readline, b""):
            text = line.decode("utf-8", "replace").rstrip()
            if text and not text.startswith("#"):
                log.info("rpicam: %s", text)

    def _file_reader(self) -> None:
        with open(self.source, "rb") as f:
            data = f.read()
        splitter = AccessUnitSplitter()
        aus = splitter.feed(data, 0) + splitter.flush(0)
        if not aus:
            self.stop("no H.264 frames found in %s" % self.source)
            return
        log.info("looping %s: %d frames at %.1f fps", self.source, len(aus), self.settings.fps)
        period = 1.0 / self.settings.fps
        next_t = time.monotonic()
        state = {"wait_key": True}
        while not self.done.is_set():
            for au, key, _ in aus:
                if self.done.is_set():
                    break
                next_t += period
                delay = next_t - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                else:
                    next_t = time.monotonic()
                self._enqueue(au, key, P.now_ns(), state)

    # -- consumer -----------------------------------------------------------------------
    def _sender(self) -> None:
        try:
            while not self.done.is_set():
                try:
                    au, key, t_ns = self.q.get(timeout=0.5)
                except queue.Empty:
                    continue
                self.conn.send(P.MsgType.VIDEO_H264, au,
                               flags=P.FLAG_KEYFRAME if key else 0, timestamp_ns=t_ns)
                self.frames_sent += 1
                self.send_rate.add(len(au))
        except OSError as e:
            self.stop("send failed: %s" % e)

    def _control(self) -> None:
        try:
            while not self.done.is_set():
                msg = self.conn.recv()
                if msg.type == P.MsgType.PING:
                    self.conn.send_json(P.MsgType.PONG, {"t1": msg.timestamp_ns})
                elif msg.type == P.MsgType.CONTROL:
                    self._on_control(msg.json())
                elif msg.type == P.MsgType.HELLO:
                    log.info("jetson says hello: %s", msg.json())
        except socket.timeout:
            self.stop("no ping from the Jetson for 10 s")
        except (OSError, ConnectionError, P.ProtocolError, ValueError) as e:
            self.stop("receive failed: %s" % e)

    def _on_control(self, cmd: dict) -> None:
        log.info("control: %s", cmd)
        if cmd.get("cmd") == "set":
            if self.settings.update(cmd):
                self.reconfigure = True
                self.stop("reconfiguring: %s" % self.settings.as_dict())
        elif cmd.get("cmd") == "restart":
            self.stop("restart requested")

    def _status(self) -> None:
        while not self.done.wait(2.0):
            cap_fps, cap_mbps = self.capture_rate.rates()
            out_fps, out_mbps = self.send_rate.rates()
            status = {"capture_fps": round(cap_fps, 1), "capture_mbps": round(cap_mbps, 2),
                      "send_fps": round(out_fps, 1), "send_mbps": round(out_mbps, 2),
                      "captured": self.frames_captured, "sent": self.frames_sent,
                      "dropped": self.frames_dropped, "queue": self.q.qsize(),
                      "cpu_temp_c": cpu_temp(), "throttled": throttled(), "uptime_s": uptime_s(),
                      "settings": self.settings.as_dict()}
            try:
                self.conn.send_json(P.MsgType.STATUS, status)
            except OSError as e:
                self.stop("send failed: %s" % e)
                return

    def run(self) -> None:
        reader = self._camera_reader if self.source == "camera" else self._file_reader
        threads = [threading.Thread(target=t, daemon=True, name=t.__name__)
                   for t in (reader, self._sender, self._control, self._status)]
        for t in threads:
            t.start()
        last_log = time.monotonic()
        while not self.done.wait(1.0):
            if time.monotonic() - last_log >= 10:
                last_log = time.monotonic()
                fps, mbps = self.send_rate.rates()
                log.info("sending %.1f fps, %.2f Mbit/s, dropped %d, queue %d",
                         fps, mbps, self.frames_dropped, self.q.qsize())
        log.info("session ended: %s", self.reason)
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.conn.close()


def uptime_s():
    try:
        with open("/proc/uptime") as f:
            return round(float(f.read().split()[0]))
    except OSError:
        return None


def throttled():
    """Raspberry Pi power/thermal flags, e.g. '0x50005' (bit 0 = undervoltage now,
    bit 16 = undervoltage since boot). None if vcgencmd is missing."""
    try:
        out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True,
                             timeout=2).stdout
        return out.strip().split("=", 1)[1] if "=" in out else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def cpu_temp():
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return round(int(f.read()) / 1000, 1)
    except OSError:
        return None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default="10.42.0.1", help="Jetson address (hotspot gateway)")
    ap.add_argument("--port", type=int, default=P.DEFAULT_PORT)
    ap.add_argument("--source", default="camera", help="'camera' or a path to an H.264 file")
    ap.add_argument("--width", type=int, default=1640)
    ap.add_argument("--height", type=int, default=1232)
    ap.add_argument("--fps", type=float, default=30)
    ap.add_argument("--bitrate", type=int, default=6_000_000, help="bits per second")
    ap.add_argument("--intra", type=int, default=15, help="keyframe interval in frames")
    ap.add_argument("--sensor-mode", default="1640:1232:10:P",
                    help="rpicam --mode (IMX219 full-field 2x2 binned); '' to let libcamera pick")
    ap.add_argument("--rotation", type=int, choices=(0, 180), default=180,
                    help="turn the picture (default 180: on the upper deck the camera is mounted "
                         "upside down)")
    ap.add_argument("--rpicam-args", default="", help="extra arguments for rpicam-vid")
    ap.add_argument("--queue-frames", type=int, default=15,
                    help="max frames waiting for the network before flushing to the next keyframe")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    settings = Settings(args)
    stopping = threading.Event()
    current = [None]

    def on_signal(*_):
        stopping.set()
        if current[0]:
            current[0].stop("shutting down")
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    backoff = 1.0
    failures = 0
    while not stopping.is_set():
        try:
            sock = socket.create_connection((args.host, args.port), timeout=5)
        except OSError as e:
            log.info("jetson %s:%d not reachable (%s), retrying", args.host, args.port, e)
            stopping.wait(backoff)
            backoff = min(backoff * 1.5, 5.0)
            continue
        backoff = 1.0
        P.configure_socket(sock)
        sock.settimeout(10.0)  # the Jetson pings every second; 10 s of silence = dead link
        conn = P.Connection(sock)
        log.info("connected to %s:%d", args.host, args.port)
        try:
            conn.send_json(P.MsgType.HELLO, {
                "role": "pi", "hostname": socket.gethostname(), "protocol": P.VERSION,
                "source": args.source, "codec": "h264", "clock": "CLOCK_MONOTONIC",
                "uptime_s": uptime_s(), "throttled": throttled(),
                **settings.as_dict()})
        except OSError as e:
            log.warning("hello failed: %s", e)
            conn.close()
            continue
        session = Session(conn, settings, args.source, args.queue_frames)
        current[0] = session
        started = time.monotonic()
        session.run()
        current[0] = None
        if session.reconfigure or stopping.is_set():
            continue
        if session.frames_captured == 0 and time.monotonic() - started < 5:
            # camera missing or failing: retry, but slowly (up to every 15 s)
            failures += 1
            stopping.wait(min(15.0, 2.0 * failures))
        else:
            failures = 0
            stopping.wait(1.0)


if __name__ == "__main__":
    main()
