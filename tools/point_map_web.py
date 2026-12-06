#!/usr/bin/env python3
"""3D point map as a web page: tools/point_map.py's locator, live, drawn in the browser.
Nothing to install beyond point_map.py's needs; the page works offline.

Test tool. Tried live on the deck on 2026-12-06: not convincing, so it is not part of the
live system (see the main README, "3D point map").

    ssh -N -L 5702:127.0.0.1:5702 jetson          the Jetson's raw mic stream (doa_live --tap 5702)
    python3 tools/point_map_web.py                 then open http://localhost:8086/

The Jetson keeps running (direction finding, Whisper, camera): this only listens in on
its tap. Other sources: --source usb (the Feather plugged into this machine),
--source tap:HOST:PORT. All of point_map.py's options work (--table, --cal-file,
--record, --save, ...). --bind 0.0.0.0 to open the page from other machines.

Frame and limits as in tools/point_map.py: the deck's frame (it turns with the servo),
every sound drawn above the mics, distances only with a gain calibration
(python3 tools/point_map.py --calibrate).
"""
import json
import os
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import numpy as np

import dist_map as dm
import doa_live as d
import point_map as pm
from sound_map import FOV, GRID, INK, INK2

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "point_map_web.html")
KEEP = 600                                   # events kept for the page


class Live:
    """Runs the locator on the stream in a thread; the HTTP handler reads from it."""

    def __init__(self, args):
        self.args = args
        self.gains, spread = dm.load_cal(args.cal_file)
        if args.sigma is None:
            args.sigma = max(0.5, spread) if self.gains is not None else 1.0
        self.events, self.seq = [], 0
        self.lock = threading.Lock()
        self.now, self.st, self.error = 0.0, None, None
        self.t_start = time.time()
        self.busy_s = 0.0                        # time spent in the locator, for the status line

    def geometry(self):
        a = self.args
        return dict(radius=a.radius, mics=pm.to_cam(pm.mic_positions3(a.radius, a.mics)).round(4).tolist(),
                    cam_z=pm.CAM_Z, cam_half_w=pm.CAM_HALF_W, cam_tilt=pm.CAM_TILT, cam_half_h=pm.CAM_HALF_H,
                    table=a.table, R=a.max_range, H=a.max_height, rmax=float(pm.R3[-1]), memory=a.memory,
                    loud_db=list(dm.LOUD_DB), loud_ramp=dm.LOUD_RAMP,
                    colors=dict(ink=INK, ink2=INK2, grid=GRID, fov=FOV),
                    calibrated=self.gains is not None, sigma=a.sigma,
                    source=a.source or "feather usb")

    def run(self):
        a = self.args
        try:
            st = self.st = d.open_stream(a, record=a.record is not None)
            st.start()
            st.wait_ready()
            meta = getattr(st, "tap_meta", None)
            if meta and (abs(meta["radius"] - a.radius) > 1e-4 or
                         any(abs(x - y) > 0.01 for x, y in zip(meta["mics"], a.mics))):
                print(f"WARNING: the tap's geometry (radius {meta['radius']}, mics {meta['mics']}) differs "
                      f"from this one (radius {a.radius}, mics {a.mics})", flush=True)
            fs, adc_rate = st.rate, st.adc_rate
            rails = (np.zeros(d.NCH), np.full(d.NCH, float(d.ADC_MAX)))
            loc = pm.Locator(a, fs, adc_rate, rails, self.gains)
            done = st.total
            loc.det.reset(done)
            print("listening", flush=True)
            while not st.error:
                if st.total - done > st.ring.shape[1] // 2:           # fell far behind: skip ahead
                    done = st.total - loc.hop
                    loc.det.reset(done)
                while st.total - done >= loc.hop:
                    xh = st.read(done, done + loc.hop)
                    done += loc.hop
                    if xh is None:                                     # gap in the stream
                        loc.det.reset(done)
                        continue
                    t0 = time.perf_counter()
                    evs = loc.feed(xh, st.read)
                    self.busy_s += time.perf_counter() - t0
                    for ev in evs:
                        print(pm.fmt_event(ev, a.max_range, " deg"), flush=True)
                        with self.lock:
                            self.seq += 1
                            ev["seq"] = self.seq
                            self.events.append(ev)
                            del self.events[:-KEEP]
                self.now = done / st.rate
                time.sleep(0.005)
            self.error = st.error
        except SystemExit as e:                  # wait_ready / open_stream give up this way
            self.error = str(e)
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            raise
        finally:
            if self.error:
                print(f"stopped: {self.error}", flush=True)

    def state(self, since):
        st = self.st
        with self.lock:
            evs = [e for e in self.events if e["seq"] > since]
            n = self.seq
        up = time.time() - self.t_start
        return dict(now=self.now, seq=n, events=evs, error=self.error,
                    status=dict(stream=bool(st and st.chunks), rate=st.rate if st else None,
                                gaps=st.gaps if st else 0, uptime=round(up, 1),
                                load=round(self.busy_s / max(up, 1e-9), 3)))

    def finish(self):
        a, st = self.args, self.st
        if st is None:
            return
        st.close()
        if a.record is not None:
            d.save_recording(a.record or os.path.join(
                d.RECORDINGS, datetime.now().strftime("points_%Y%m%d_%H%M%S.wav")), st)
        if a.save is not None:
            with self.lock:
                evs = list(self.events)
            pm.save(a.save or os.path.join(d.RECORDINGS, datetime.now().strftime("pointmap_%Y%m%d_%H%M%S")),
                    evs, a, a.source or "feather usb", self.gains)


def handler(live):
    class H(BaseHTTPRequestHandler):
        def _send(self, body, ctype, code=200):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            if u.path in ("/", "/index.html"):
                with open(PAGE, "rb") as f:
                    self._send(f.read(), "text/html; charset=utf-8")
            elif u.path == "/geometry":
                self._send(json.dumps(live.geometry()).encode(), "application/json")
            elif u.path == "/state":
                since = int(parse_qs(u.query).get("since", ["0"])[0] or 0)
                self._send(json.dumps(live.state(since)).encode(), "application/json")
            else:
                self._send(b"not found", "text/plain", 404)

        def log_message(self, *a):           # quiet: the page polls several times a second
            pass
    return H


def main():
    p = pm.make_parser()
    p.description = __doc__.split("\n")[0]
    p.set_defaults(source="tap:127.0.0.1:5702")
    p.add_argument("--http-port", type=int, default=8086, help="web page port (default 8086)")
    p.add_argument("--bind", default="127.0.0.1", help="address to serve on (0.0.0.0 = all)")
    args = p.parse_args()
    if args.source == "usb":
        args.source = None
    if args.replay or args.selftest or args.calibrate:
        p.error("--replay, --selftest and --calibrate: use tools/point_map.py")
    live = Live(args)
    print("NOT CALIBRATED: distances are off (python3 tools/point_map.py --calibrate)" if live.gains is None
          else f"gains A0 A1 A2: {' '.join(f'{g:+.2f}' for g in live.gains)} dB, sigma {args.sigma:.2f} dB")
    threading.Thread(target=live.run, daemon=True).start()
    srv = ThreadingHTTPServer((args.bind, args.http_port), handler(live))
    host = "localhost" if args.bind in ("127.0.0.1", "0.0.0.0") else args.bind
    print(f"3D point map page: http://{host}:{args.http_port}/", flush=True)
    try:
        if args.seconds:
            threading.Timer(args.seconds, srv.shutdown).start()
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        live.finish()


if __name__ == "__main__":
    main()
