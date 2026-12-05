#!/usr/bin/env python3
"""Replay a tools/speech_rec.py recording into the camera page, on the laptop.

Serves the page from software/comms/jetson/camera_receiver.py (your working copy) and plays
the recorded /detections, /sound and /speech events with their real timing, plus the
recorded snapshots as the video. Nothing talks to the Jetson. Loops at the end.

    python3 tools/speech_replay.py recordings/speech_20261205_160000.jsonl
    open http://127.0.0.1:8765/            # ?bench for the bench view

--start S skips the first S seconds, --speed 2 plays twice as fast. --settings FILE serves a
saved copy of the receiver's /settings (curl http://192.168.55.1:8080/settings).
The page gets window.__dbg (tracks, utterances, votes) for looking at it in the console.
"""
import argparse, ast, bisect, json, os, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

HERE = os.path.dirname(os.path.abspath(__file__))
RECEIVER = os.path.join(HERE, "..", "software", "comms", "jetson", "camera_receiver.py")


def load_page(path):
    for node in ast.parse(open(path).read()).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "PAGE":
            page = ast.literal_eval(node.value)
            hook = "let speech=null;"   # older pages; newer ones have window.kitSpeech
            if hook in page:   # a look inside the page's block scope, for the console
                page = page.replace(hook, hook + " window.__dbg={get tracks(){return tracks}, "
                                    "get votes(){return votes}, utts};", 1)
            return page
    raise SystemExit("no PAGE in " + path)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("recording")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--settings", default=None)
    ap.add_argument("--receiver", default=RECEIVER, help="file to take the page from")
    a = ap.parse_args()

    events = {"det": [], "snd": [], "asr": []}
    for line in open(a.recording):
        e = json.loads(line)
        events[e["s"]].append((e["t"], json.dumps(e["d"], separators=(",", ":")).encode()))
    t_first = min(v[0][0] for v in events.values() if v) + a.start
    t_last = max(v[-1][0] for v in events.values() if v)
    snapdir = a.recording.rsplit(".", 1)[0] + "_snapshots"
    snaps = sorted(float(f[:-4]) for f in os.listdir(snapdir) if f.endswith(".jpg")) if os.path.isdir(snapdir) else []
    settings = open(a.settings, "rb").read() if a.settings else b'{"values": {"hot": 0.5, "language": "de"}}'
    t0 = time.time()
    span = t_last - t_first

    def rec_now():                     # the recording's time being played now
        return t_first + ((time.time() - t0) * a.speed) % span

    print(f"replaying {span:.0f} s of {a.recording} on http://127.0.0.1:{a.port}/ "
          f"({len(snaps)} snapshots)")

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *x):
            pass

        def send(self, data, ctype):
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def sse(self, kind):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            ev = events[kind]
            ts = [t for t, _ in ev]
            i = bisect.bisect_right(ts, rec_now())
            last = rec_now()
            while True:
                now = rec_now()
                if now < last:                 # looped
                    i = bisect.bisect_left(ts, t_first)
                while i < len(ev) and ev[i][0] <= now:
                    self.wfile.write(b"data: " + ev[i][1] + b"\n\n")
                    i += 1
                self.wfile.write(b": k\n\n") if kind == "asr" and int(now * 10) % 50 == 0 else None
                self.wfile.flush()
                last = now
                time.sleep(0.02)

        def mjpeg(self):
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            shown = None
            while True:
                k = bisect.bisect_right(snaps, rec_now()) - 1
                if k >= 0 and snaps[k] != shown:
                    shown = snaps[k]
                    data = open(os.path.join(snapdir, f"{shown:.2f}.jpg"), "rb").read()
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                     + str(len(data)).encode() + b"\r\n\r\n" + data + b"\r\n")
                    self.wfile.flush()
                time.sleep(0.1)

        def do_GET(self):
            p = self.path.split("?")[0]
            try:
                if p == "/":
                    self.send(load_page(a.receiver).encode(), "text/html; charset=utf-8")
                elif p == "/stream.mjpg":
                    self.mjpeg()
                elif p == "/detections":
                    self.sse("det")
                elif p == "/sound":
                    self.sse("snd")
                elif p == "/speech":
                    self.sse("asr")
                elif p == "/settings":
                    self.send(settings, "application/json")
                elif p == "/replay.json":
                    self.send(json.dumps({"t": rec_now(), "offset": rec_now() - t_first}).encode(), "application/json")
                else:
                    self.send(b"{}", "application/json")
            except (OSError, ValueError):
                pass

        def do_POST(self):
            self.send(b"{}", "application/json")

    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()


if __name__ == "__main__":
    main()
