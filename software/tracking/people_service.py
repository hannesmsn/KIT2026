#!/usr/bin/env python3
"""People and who said what, live on the Jetson, inside the camera receiver.

Glue between the receiver's parts and software/tracking:

  detector frames  DetectorWorker.listeners gets (rgb, dets, info) for every result: the
                   640x640 letterboxed RGB picture YOLO ran on, its boxes and the frame's
                   capture time. A worker thread (newest frame only, never queues) cuts the
                   good person boxes out of that picture, makes appearance vectors
                   (appearance.py) and feeds person_tracker.PersonTracker.camera() with the
                   deck angle at the frame's capture time.
  sound            12 times a second, SoundOverlay.sources() -> PersonTracker.sound().
  deck angle       SoundOverlay._deck_at(t_ns): the turn follow_speaker.py / spin_panorama.py
                   report. Each of their sessions starts again at 0; here each new session
                   continues from where the last one ended, so the room's frame stays put as
                   long as nobody turns the deck by hand in between.
  speech           the transcriber's event stream (default http://127.0.0.1:8081/events,
                   the deck inputs only) -> conversation.Conversation: each sentence to a person.

identity.IdentityBook binds the tracker's tracks to people (P1, P2, ... or names set on the
page) by appearance and place, and lends the tracker appearance for its matching.

It serves its own small page and JSON on --people-port (default 8083), so the camera page
(and whoever else works on it) is untouched:
  /                 people around the deck from above + the transcript with names
  /people.json      tracks with identities, identities, recent decisions
  /people           the same as server-sent events, 5 a second
  /conversation.json  attributed sentences, newest last
  /speakers.json    who spoke when: speaker turns with their person id (also logged, and
                    written to speakers_<time>.jsonl next to the conversation file)
  POST /people/name {"pid": 2, "name": "Hannes"}
  POST /people/reset  forget the speakers: identities, names, speaker turns, who said what;
                    the tracks (where people are) stay; new log files ("reset speakers")

Run inside the receiver: camera_receiver.py --people (see software/tracking/README.md).
Standalone without a camera: python3 people_service.py --selftest
"""

import json
import logging
import os
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

import appearance as A
import conversation as CV
import identity as ID
import person_tracker as PT

log = logging.getLogger("people")


class DeckFrame:
    """The deck's angle in one continuous room frame across follow/spin sessions."""

    def __init__(self, overlay):
        self.overlay = overlay
        self.offset = {}                 # session -> offset added to its angles
        self.last = None                 # (session, angle) last seen

    def at(self, t_ns):
        ov = self.overlay
        if ov is None:
            return 0.0
        with ov._lock:
            r = ov._deck_at(int(t_ns))
            newest = ov._angles[-1][1] if ov._angles else None
        if r is None:
            return 0.0 if self.last is None else self.offset.get(self.last[0], 0.0) + self.last[1]
        session, deg = r
        if session not in self.offset:
            prev = 0.0 if self.last is None else self.offset.get(self.last[0], 0.0) + self.last[1]
            self.offset[session] = prev
            log.info("deck session %s: room frame continues at %.1f deg", session, prev)
        if newest is not None:
            self.last = (session, newest)
        return self.offset[session] + deg


class PeopleService:
    def __init__(self, overlay=None, embedder=None, speech_url="http://127.0.0.1:8081/events",
                 speech_sources=("tcp:5701", "tcp:5703"), port=8083, log_dir=None, fov=None):
        self.overlay = overlay
        self.deck = DeckFrame(overlay)
        if fov is None and overlay is not None and getattr(overlay, "cam", None) is not None:
            cam = overlay.cam
            hz = float(cam.project(cam.centre + np.array([0.0, -10.0, 0.0]))[1])
            edge = cam.rays(np.array([0.0, 1.0]), np.array([hz, hz]))
            fov = [float(np.degrees(np.arctan2(e[1], e[0])) % 360) for e in edge]
        self.fov, self.log_dir = fov, log_dir
        self._fresh()
        self.embedder = embedder or A.ColorEmbedder()
        self.speech_url, self.speech_sources = speech_url, set(speech_sources or ())
        self.port = port
        self.lock = threading.Lock()
        self._frame = None
        self._cond = threading.Condition()
        self._last_cam = None            # (t, deck angle) of the last camera frame
        self._last_resolve = 0.0
        self.stats = {"frames": 0, "samples": 0, "embed_ms": None, "speech": 0, "speech_ok": None}
        self.version = 0

    def _fresh(self, tracker=True):
        """A new identity book, conversation and speaker turns (and log files); with tracker,
        a new tracker too (at start). The tracker's tracks are where people are, not who."""
        if tracker:
            self.tracker = PT.PersonTracker(fov=self.fov) if self.fov else PT.PersonTracker()
        self.book = ID.IdentityBook()
        self.book.attach(self.tracker)
        log_path = turns_path = None
        if self.log_dir:
            os.makedirs(self.log_dir, exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            log_path = os.path.join(self.log_dir, f"conversation_{stamp}.jsonl")
            turns_path = os.path.join(self.log_dir, f"speakers_{stamp}.jsonl")
        self.conv = CV.Conversation(self.book, log_path=log_path)
        self.turns = CV.SpeakerTurns(self.book, log_path=turns_path, on_turn=self._log_turn)

    def reset(self):
        """Forget the speakers (voice command "reset speakers"): identities and their names,
        speaker turns, who said what. Nothing else: the tracker keeps its tracks (where
        people are), so the people in view get new ids (P1, P2, ...) at once. Logging goes
        on in new files. {"ok", "forgot": [labels]}."""
        with self.lock:
            forgot = [x.label for x in sorted(self.book.ids.values(), key=lambda x: x.pid)]
            self._fresh(tracker=False)
            self.version += 1
        log.info("people: reset, forgot %d (%s)", len(forgot), ", ".join(forgot) or "nobody")
        return {"ok": True, "forgot": forgot}

    # -- inputs -------------------------------------------------------------------------
    def on_frame(self, rgb, dets, info, frame_size=None):
        """DetectorWorker listener: newest only, handled in our own thread."""
        with self._cond:
            self._frame = (rgb, dets, info, frame_size)
            self._cond.notify()

    def _flipped(self):
        try:
            return bool(getattr(self.overlay, "cam", None) is not None and self.overlay._flipped())
        except Exception:
            return False

    def _camera_loop(self):
        while True:
            with self._cond:
                self._cond.wait_for(lambda: self._frame is not None)
                rgb, dets, info, frame_size = self._frame
                self._frame = None
            try:
                self._camera(rgb, dets, info, frame_size)
            except Exception:
                log.exception("people: camera frame failed")
                time.sleep(0.5)

    def _camera(self, rgb, dets, info, frame_size):
        t_ns = getattr(info, "jetson_ns", None) or time.monotonic_ns()
        t = t_ns / 1e9
        theta = self.deck.at(t_ns)
        rate = 0.0
        if self._last_cam is not None and t > self._last_cam[0] + 1e-3:
            rate = PT.wrap180(theta - self._last_cam[1]) / (t - self._last_cam[0])
        self._last_cam = (t, theta)
        dets = [d._asdict() if hasattr(d, "_asdict") else dict(d) for d in dets]
        frame_size = frame_size or (1640, 1232)
        img_hw = rgb.shape[:2]
        cam = getattr(self.overlay, "cam", None)  # set once the first mic message came
        flipped = self._flipped()
        persons = PT.boxes_to_people(dets, cam, flipped) if cam is not None else []
        pdets = [d for d in dets if d.get("name", "person") == "person"]
        q = A.quality(pdets, frame_size, img_hw, rate)
        good = [i for i, qq in enumerate(q) if qq > 0]
        t0 = time.monotonic()
        vecs = self.embedder.embed(rgb, [A.letterbox_rect(pdets[i]["box"], frame_size, img_hw) for i in good],
                                   frame_size=frame_size, flipped=flipped) if good else []
        if good:
            ms = (time.monotonic() - t0) * 1000
            e = self.stats["embed_ms"]
            self.stats["embed_ms"] = round(ms if e is None else 0.9 * e + 0.1 * ms, 2)
        for i, v in zip(good, vecs):
            persons[i]["vec"], persons[i]["q"] = v, q[i]
        with self.lock:
            self.tracker.camera(t, theta, persons)
            for p in persons:
                if p.get("vec") is None:
                    continue
                tr = next((x for x in self.tracker.tracks if x.box is p["box"] and x.seen == t), None)
                if tr is not None:
                    self.book.observe(t, tr.id, p["vec"], p["q"])
                    self.stats["samples"] += 1
            self._after(t, theta)
        self.stats["frames"] += 1

    def _sound_loop(self, period=1 / 12):
        while True:
            time.sleep(period)
            if self.overlay is None:
                continue
            try:
                peaks = self.overlay.sources()
                t_ns = time.monotonic_ns()
                theta = self.deck.at(t_ns)
                with self.lock:
                    self.tracker.sound(t_ns / 1e9, theta, peaks)
                    self._after(t_ns / 1e9, theta)
            except Exception:
                log.exception("people: sound update failed")
                time.sleep(0.5)

    def _after(self, t, theta):
        """Under self.lock: identities and the conversation history after a tracker update."""
        ppl = self.tracker.people(t, theta)
        self.book.update(t, ppl)
        self.conv.record(t, ppl, {tr.id: tr.talk for tr in self.tracker.tracks})
        sp = self.tracker.speaker(t)
        deg = None
        if sp is not None:
            deg = next((p["deg"] for p in ppl if p["id"] == sp.id), None)
        self.turns.update(t, None if sp is None else sp.id, deg)
        if (self.conv.unresolved or self.turns.unresolved) and t - self._last_resolve > 0.5:
            self._last_resolve = t
            for line in self.conv.resolve_pending():
                pid = self.conv.pid(line)
                log.info("said by %s (pid %s, now known): %s", self.book.label(pid), pid, line["text"][:80])
            self.turns.resolve_pending()
        self.version += 1

    @staticmethod
    def _log_turn(turn):
        log.info("speaker %s (pid %s, track #%s) spoke %s - %s (%.1f s)%s",
                 turn["label"], turn["pid"], turn["track"],
                 time.strftime("%H:%M:%S", time.localtime(turn["wall0"])),
                 time.strftime("%H:%M:%S", time.localtime(turn["wall1"])), turn["dur"],
                 "" if turn["deg"] is None else f" at {turn['deg']:.0f} deg")

    def _speech_loop(self):
        while True:
            try:
                with urllib.request.urlopen(self.speech_url, timeout=30) as r:
                    self.stats["speech_ok"] = True
                    for raw in r:
                        line = raw.decode("utf-8", "replace").strip()
                        if not line.startswith("data:"):
                            continue
                        try:
                            ev = json.loads(line[5:])
                        except ValueError:
                            continue
                        self.speech(ev)
            except Exception as e:
                if self.stats["speech_ok"] is not False:
                    log.info("people: transcriber events not available (%s), retrying", e)
                self.stats["speech_ok"] = False
                time.sleep(3)

    def speech(self, ev):
        if self.speech_sources and ev.get("source") not in self.speech_sources:
            return None
        with self.lock:
            line = self.conv.speech(ev, self.deck.at)
            if line is not None and line["final"]:
                self.stats["speech"] += 1
                pid = self.conv.pid(line)
                log.info("said by %s (pid %s, track #%s): %s",
                         self.book.label(pid) if pid else "?", pid, line["track"], line["text"][:80])
            self.version += 1
        return line

    # -- output -------------------------------------------------------------------------
    def snapshot(self):
        t = time.monotonic()
        with self.lock:
            theta = self.deck.at(int(t * 1e9))
            ppl = self.tracker.people(t, theta)
            sp = self.tracker.speaker(t)
            boxes = {tr.id: tr.box for tr in self.tracker.tracks
                     if tr.box is not None and tr.seen is not None and t - tr.seen < 0.6}
            flipped = self._flipped()
            for p in ppl:
                pid = self.book.who(p["id"])
                p["pid"] = pid
                p["label"] = self.book.label(pid) if pid is not None else None
                b = boxes.get(p["id"])     # the last box, in the picture as the page shows it
                if b is not None:
                    x1, y1, x2, y2 = b
                    p["box"] = [round(v, 4) for v in ((1 - x2, 1 - y2, 1 - x1, 1 - y1) if flipped else b)]
            cur = self.turns.current()
            return {"t": round(t, 3), "deck": round(theta, 1), "fov": list(self.tracker.fov),
                    "people": ppl, "speaker": None if sp is None else sp.id,
                    "speaker_pid": None if cur is None else cur["pid"],
                    "speaker_label": None if cur is None else cur["label"],
                    "turns": self.turns.lines(12) + ([cur] if cur else []),
                    "identities": self.book.snapshot(t),
                    "events": [(round(a, 2), b) for a, b in
                               (self.tracker.events[-8:] + self.book.events[-12:])][-16:],
                    "stats": dict(self.stats)}

    def conversation(self, n=100):
        with self.lock:
            return self.conv.lines(n)

    def page_state(self):
        """For the camera page (camera_receiver.py /people.json): people with their boxes,
        identities, speaker turns, and who said which sentence (by source and utt)."""
        snap = self.snapshot()
        with self.lock:
            cur = self.turns.current()
            snap["turns"] = self.turns.lines(40) + ([cur] if cur else [])
        snap["said"] = [{"source": x["source"], "utt": x["utt"], "pid": x["pid"], "label": x["label"]}
                        for x in self.conversation(60)]
        return snap

    def name_speaker(self, name, source=None, utt=None, deck_deg=None, wait=3.0):
        """Give a name to whoever said one sentence (a voice command "assign name ..."):
        the person this service gave that sentence (source, utt) to; else the person nearest
        the voice's bearing (deck frame now, within 25 deg); else the last speaker turn of the
        last 10 s. The transcriber's event may reach us a moment after the voice command
        script, so this waits up to `wait` s for the sentence. {"ok", "pid", "label", "how"}."""
        t_end = time.monotonic() + wait
        pid, how = None, None
        while True:
            with self.lock:
                if source is not None and utt is not None:
                    line = self.conv.utts.get((source, utt))
                    if line is not None and line["final"]:
                        pid = self.conv.pid(line)
                        how = "said it" if pid is not None else None
                if pid is None and deck_deg is not None:
                    t = time.monotonic()
                    best = None
                    for p in self.tracker.people(t, self.deck.at(int(t * 1e9))):
                        q = self.book.who(p["id"])
                        d = abs(PT.wrap180(p["deck_deg"] - float(deck_deg)))
                        if q is not None and d <= 25.0 and (best is None or d < best[0]):
                            best = (d, q)
                    if best is not None and (source is None or time.monotonic() >= t_end):
                        pid, how = best[1], f"nearest to the voice ({best[0]:.0f} deg off)"
                if pid is None and source is None and deck_deg is None:
                    now = time.monotonic()
                    for turn in reversed(self.turns.lines(20) + ([self.turns.current()] if self.turns.cur else [])):
                        if turn["pid"] is not None and now - turn["t1"] < 10.0:
                            pid, how = turn["pid"], "last speaker"
                            break
                if pid is not None:
                    old = self.book.label(pid)
                    ok = self.book.set_name(int(pid), name)
                    if ok:
                        self.turns.note(event="name", pid=int(pid), label=self.book.label(int(pid)),
                                        was=old, how="voice: " + how)
                        log.info("person %s (%s) is now called %s (voice command, %s)", pid, old,
                                 self.book.label(int(pid)), how)
                    return {"ok": ok, "pid": pid, "label": self.book.label(pid), "was": old, "how": how}
            if time.monotonic() >= t_end:
                return {"ok": False, "pid": None, "label": None,
                        "how": "nobody known said it (not seen by the camera yet?)"}
            time.sleep(0.15)

    def speakers(self, n=200):
        with self.lock:
            cur = self.turns.current()
            return self.turns.lines(n) + ([dict(cur, open=True)] if cur else [])

    def set_name(self, pid, name):
        with self.lock:
            ok = self.book.set_name(int(pid), name)
            if ok:
                self.turns.note(event="name", pid=int(pid), label=self.book.label(int(pid)))
                log.info("person %s is now called %s", pid, self.book.label(int(pid)))
            return ok

    # -- running ------------------------------------------------------------------------
    def start(self, rx=None):
        """Threads, the HTTP server, and (with rx, the CameraReceiver) hooking into its
        detector as soon as it is loaded (the first TensorRT build takes minutes)."""
        for fn in (self._camera_loop, self._sound_loop, self._speech_loop):
            threading.Thread(target=fn, daemon=True, name="people-" + fn.__name__.strip("_")).start()
        if rx is not None:
            threading.Thread(target=self._attach, args=(rx,), daemon=True, name="people-attach").start()
        if self.port:
            ThreadingHTTPServer.daemon_threads = True
            srv = ThreadingHTTPServer(("0.0.0.0", self.port), make_handler(self))
            threading.Thread(target=srv.serve_forever, daemon=True, name="people-http").start()
            log.info("people: page on port %d (%s)", self.port, getattr(self.embedder, "name", "?"))

    def _attach(self, rx):
        while getattr(rx, "detector", None) is None:
            time.sleep(1)
        det = rx.detector
        if not hasattr(det, "listeners"):
            log.error("people: detector has no listeners (old detector.py?); no camera input")
            return
        det.listeners.append(lambda rgb, dets, info: self.on_frame(rgb, dets, info, tuple(det.frame_size)))
        log.info("people: getting detector frames")


def _jsonable(o):
    """numpy scalars (the tracker's in_view is a numpy bool) for json.dumps."""
    if isinstance(o, np.generic):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    raise TypeError(f"{type(o).__name__} is not JSON serializable")


def dumps(o):
    return json.dumps(o, default=_jsonable).encode()


def make_handler(svc):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, ctype, body):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/":
                return self._send(200, "text/html; charset=utf-8", PAGE.encode())
            if path == "/people.json":
                return self._send(200, "application/json", dumps(svc.snapshot()))
            if path == "/conversation.json":
                return self._send(200, "application/json", dumps(svc.conversation()))
            if path == "/speakers.json":
                return self._send(200, "application/json", dumps(svc.speakers()))
            if path == "/people":
                return self._sse()
            self._send(404, "text/plain", b"not found")

        def do_POST(self):
            if self.path.split("?")[0] == "/people/reset":
                return self._send(200, "application/json", dumps(svc.reset()))
            if self.path.split("?")[0] != "/people/name":
                return self._send(404, "text/plain", b"not found")
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                ok = svc.set_name(body["pid"], body.get("name"))
            except (ValueError, KeyError, TypeError):
                return self._send(400, "text/plain", b"want {\"pid\": 2, \"name\": \"...\"}")
            self._send(200 if ok else 404, "application/json", dumps({"ok": ok}))

        def _sse(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            try:
                while True:
                    snap = svc.snapshot()
                    snap["conversation"] = svc.conversation(30)
                    self.wfile.write(b"data: " + dumps(snap) + b"\n\n")
                    self.wfile.flush()
                    time.sleep(0.2)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    return Handler


PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>People · who said what</title>
<style>
body{margin:0;font:14px system-ui,sans-serif;background:#111;color:#ddd;display:flex;height:100vh}
#map{flex:0 0 46%;display:flex;align-items:center;justify-content:center}
#side{flex:1;display:flex;flex-direction:column;border-left:1px solid #333;min-width:0}
h2{font-size:13px;font-weight:600;color:#999;margin:10px 14px 6px;text-transform:uppercase;letter-spacing:.05em}
#tx{flex:1;overflow:auto;padding:0 14px}
.line{margin:6px 0;line-height:1.35}.who{font-weight:600;margin-right:6px}.partial{color:#888;font-style:italic}
.meta{color:#666;font-size:11px;margin-left:6px}
#ids{padding:0 14px 8px;display:flex;flex-wrap:wrap;gap:6px}
.id{border:1px solid #444;border-radius:12px;padding:2px 9px;cursor:pointer}
#turns{font:12px ui-monospace,monospace;padding:0 14px 8px;max-height:20vh;overflow:auto}
.turn.open{font-weight:600}
#ev{font:11px ui-monospace,monospace;color:#777;padding:0 14px 10px;max-height:22vh;overflow:auto;white-space:pre}
</style></head><body>
<div id="map"><canvas id="c" width="560" height="560"></canvas></div>
<div id="side"><h2>People</h2><div id="ids"></div><h2>Who spoke when</h2><div id="turns"></div>
<h2>Who said what</h2><div id="tx"></div>
<h2>Decisions</h2><div id="ev"></div></div>
<script>
const COL=['#4e9be6','#f08a4b','#3cc48c','#e8566f','#a07ae6','#e0b93c','#53c9d8','#c2c2c2'];
const col=pid=>pid==null?'#777':COL[(pid-1)%COL.length];
const cv=document.getElementById('c'), g=cv.getContext('2d');
let last=null;
function draw(s){
  const W=cv.width, R=W*0.42, cx=W/2, cy=W/2; g.clearRect(0,0,W,W);
  // room frame, seen from above, 0 deg to the right, counterclockwise
  const xy=(deg,r)=>[cx+r*Math.cos(deg*Math.PI/180), cy-r*Math.sin(deg*Math.PI/180)];
  g.strokeStyle='#333'; g.beginPath(); g.arc(cx,cy,R,0,7); g.stroke();
  // the picture's wedge, turned with the deck
  const a=s.fov[0]+s.deck, b=s.fov[1]+s.deck;
  g.fillStyle='rgba(255,255,255,0.06)'; g.beginPath(); g.moveTo(cx,cy);
  for(let k=0;k<=24;k++){const d=a+((((b-a)%360)+360)%360-360)*k/24; const p=xy(d,R); g.lineTo(p[0],p[1]);}
  g.closePath(); g.fill();
  g.fillStyle='#555'; g.beginPath(); g.arc(cx,cy,10,0,7); g.fill();
  for(const p of s.people){
    const [x,y]=xy(p.deg,R*0.78), c=col(p.pid);
    g.globalAlpha=p.kind==='seen'?1:0.55;
    g.fillStyle=c; g.beginPath(); g.arc(x,y,p.talking?16:11,0,7); g.fill();
    if(p.kind==='sound'){g.strokeStyle='#999'; g.setLineDash([3,3]); g.beginPath(); g.arc(x,y,14,0,7); g.stroke(); g.setLineDash([]);}
    g.globalAlpha=1; g.fillStyle='#fff'; g.font='600 13px system-ui'; g.textAlign='center';
    g.fillText(p.label||('#'+p.id),x,y-20);
    g.fillStyle='#888'; g.font='11px system-ui'; g.fillText(p.kind,x,y+26);}
}
function render(s){
  draw(s);
  document.getElementById('ids').innerHTML=s.identities.map(i=>
    `<span class="id" data-pid="${i.pid}" style="border-color:${col(i.pid)}">${i.label}`+
    `<span class="meta">${i.track!=null?'here':'away'} · ${i.talk_s}s</span></span>`).join('');
  const hm=w=>new Date(w*1000).toTimeString().slice(0,8);
  document.getElementById('turns').innerHTML=(s.turns||[]).slice().reverse().map((u,k)=>
    `<div class="turn ${k===0&&s.speaker_label?'open':''}">`+
    `<span style="color:${col(u.pid)}">${esc(u.label)}</span>  ${hm(u.wall0)}–${hm(u.wall1)}  ${u.dur.toFixed(1)}s`+
    `${u.deg!=null?'  '+u.deg.toFixed(0)+'°':''}</div>`).join('');
  const tx=document.getElementById('tx'), atEnd=tx.scrollTop+tx.clientHeight>=tx.scrollHeight-20;
  tx.innerHTML=(s.conversation||[]).map(l=>`<div class="line ${l.final?'':'partial'}">`+
    `<span class="who" style="color:${col(l.pid)}">${l.label||'?'}</span>${esc(l.text)}`+
    `<span class="meta">${l.room_deg!=null?l.room_deg.toFixed(0)+'°':''}${l.conf!=null?' · '+Math.round(100*l.conf)+'%':''}</span></div>`).join('');
  if(atEnd) tx.scrollTop=tx.scrollHeight;
  document.getElementById('ev').textContent=s.events.map(e=>e[0].toFixed(1)+'  '+e[1]).join('\n');
}
const esc=t=>t.replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
document.getElementById('ids').onclick=e=>{const el=e.target.closest('.id'); if(!el) return;
  const name=prompt('Name for this person:'); if(name==null) return;
  fetch('/people/name',{method:'POST',body:JSON.stringify({pid:+el.dataset.pid,name})});};
new EventSource('/people').onmessage=e=>{try{last=JSON.parse(e.data); render(last);}catch(_){}};
</script></body></html>"""


def selftest():
    """No camera or mics: synthetic frames through the whole service (embedding, tracker,
    identities, speech attribution) with a fake overlay and detector."""
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "comms", "jetson"))
    import sound_overlay as SO

    class FakeOverlay:
        def __init__(self):
            self.cam = SO.CameraModel(None, 4 / 3)
            self._lock = threading.Lock()
            self._angles = []
            self.peaks = []

        def _deck_at(self, t_ns):
            return ("s1", 0.0)

        def _flipped(self):
            return False

        def sources(self):
            return list(self.peaks)

    ov = FakeOverlay()
    svc = PeopleService(ov, port=0, speech_url="http://127.0.0.1:9/none")
    rng = np.random.default_rng(0)
    looks = [A.Look(rng, shirt=0), A.Look(rng, shirt=1)]
    boxes = [[0.25, 0.25, 0.40, 0.95], [0.60, 0.25, 0.75, 0.95]]
    fs, hw = (1640, 1232), (640, 640)
    t_ns = time.monotonic_ns()

    class Info:
        pass
    for k in range(40):
        img = np.full((640, 640, 3), 120, np.uint8)
        for lk, b in zip(looks, boxes):
            r = A.letterbox_rect(b, fs, hw)
            img[r[1]:r[3], r[0]:r[2]] = lk.render(r[3] - r[1], r[2] - r[0], rng, bg=(120, 120, 120))
        info = Info()
        info.jetson_ns = t_ns + int(k * 1e9 / 10)
        dets = [{"cls": 0, "name": "person", "conf": 0.9, "box": b} for b in boxes]
        svc._camera(img, dets, info, fs)
        if k >= 20:                       # the left person talks
            deg_left = PT.boxes_to_people([dets[0]], ov.cam)[0]["deg"]
            with svc.lock:
                svc.tracker.sound(info.jetson_ns / 1e9, 0.0, [(deg_left, 1.0)])
                svc._after(info.jetson_ns / 1e9, 0.0)
    snap = json.loads(dumps(svc.snapshot()))
    ok = True

    def check(name, cond):
        nonlocal ok
        print(("ok    " if cond else "FAIL  ") + name)
        ok &= bool(cond)
    check("two people with identities", len(snap["identities"]) == 2
          and all(p["pid"] is not None for p in snap["people"]))
    check(f"embedding is quick ({snap['stats']['embed_ms']} ms per frame)", (snap["stats"]["embed_ms"] or 99) < 50)
    left = min(snap["people"], key=lambda p: abs(PT.wrap180(p["deg"] - deg_left)))
    ev = {"type": "final", "utt": 1, "source": "tcp:5701", "text": "hello there",
          "t_start_ns": t_ns + int(2.2e9), "t_end_ns": t_ns + int(3.5e9), "deg": deg_left}
    line = svc.speech(ev)
    check("the sentence goes to the person at its bearing", line is not None
          and svc.conv.pid(line) == left["pid"])
    svc.set_name(left["pid"], "Kai")
    check("names show in the transcript", svc.conversation()[-1]["label"] == "Kai")
    r = svc.name_speaker("Hannes", "tcp:5701", 1, wait=0.2)
    check(f"voice command names whoever said the sentence ({r['how']})",
          r["ok"] and r["pid"] == left["pid"] and r["was"] == "Kai" and svc.book.label(left["pid"]) == "Hannes")
    r = svc.name_speaker("Nobody", "tcp:5701", 999, wait=0.2)
    check("unknown sentence: nobody is named", not r["ok"])
    svc.set_name(left["pid"], "Kai")
    # who spoke when: the left person talked from frame 20 on; nobody after that
    with svc.lock:
        svc._after(info.jetson_ns / 1e9 + 2.0, 0.0)
    sp = svc.speakers()
    check(f"speaker turn logged with the person id ({[(x['label'], x['dur']) for x in sp]})",
          len(sp) == 1 and sp[0]["pid"] == left["pid"] and sp[0]["label"] == "Kai"
          and 1.0 < sp[0]["dur"] < 2.5)
    tracks_before = [tr.id for tr in svc.tracker.tracks]
    r = svc.reset()
    check(f"reset forgets the speakers ({r['forgot']})", r["ok"] and "Kai" in r["forgot"]
          and not svc.snapshot()["identities"] and not svc.speakers() and not svc.conversation()
          and svc.tracker.look_cost == svc.book.look_cost)
    check("reset keeps the tracker's tracks (where people are)",
          tracks_before and [tr.id for tr in svc.tracker.tracks] == tracks_before)
    for k in range(40, 60):               # the camera goes on seeing them
        img = np.full((640, 640, 3), 120, np.uint8)
        for lk, b in zip(looks, boxes):
            r = A.letterbox_rect(b, fs, hw)
            img[r[1]:r[3], r[0]:r[2]] = lk.render(r[3] - r[1], r[2] - r[0], rng, bg=(120, 120, 120))
        info = Info()
        info.jetson_ns = t_ns + int(k * 1e9 / 10)
        svc._camera(img, [{"cls": 0, "name": "person", "conf": 0.9, "box": b} for b in boxes], info, fs)
    snap2 = svc.snapshot()
    check(f"after the reset the people in view get new ids ({[p['label'] for p in snap2['people']]})",
          len(snap2["identities"]) == 2 and "Kai" not in [p["label"] for p in snap2["people"]])
    # a line said by a track without a person yet is logged again once it has one
    class B2:
        def __init__(self): self.m = {}; self.ids = {}
        def who(self, tid): return self.m.get(tid)
        def resolve(self, pid): return pid
        def label(self, pid): return f"P{pid}"
    b2 = B2(); cv2 = CV.Conversation(b2)
    cv2.record(10.0, [{"id": 7, "deg": 180.0, "sigma": 5, "talking": True, "kind": "heard"}], {7: 1.0})
    cv2.record(10.5, [{"id": 7, "deg": 180.0, "sigma": 5, "talking": True, "kind": "heard"}], {7: 1.0})
    ln = cv2.speech({"type": "final", "utt": 9, "source": "tcp:5701", "text": "behind you",
                     "t_start_ns": int(10.0e9), "t_end_ns": int(10.5e9), "deg": 180.0}, lambda t: 0.0)
    first = cv2.resolve_pending()
    b2.m[7] = 3
    later = cv2.resolve_pending()
    check("a voice seen later: its line gets the person", ln is not None and not first
          and len(later) == 1 and cv2.pid(later[0]) == 3 and not cv2.unresolved)
    # turns: a one-ring flicker does not switch, a held change does
    class B:
        def who(self, tid): return {1: 1, 2: 2}.get(tid)
        def resolve(self, pid): return pid
        def label(self, pid): return f"P{pid}"
    tu = CV.SpeakerTurns(B())
    seq = [1] * 12 + [2] + [1] * 12 + [2] * 15 + [None] * 12
    for k, tid in enumerate(seq):
        tu.update(100 + k / 12, tid, 10.0 * (tid or 0))
    tu.flush()
    got = [(x["label"], round(x["dur"], 1)) for x in tu.lines()]
    check(f"turns: flicker ignored, switch kept ({got})", [g[0] for g in got] == ["P1", "P2"])
    print("all ok" if ok else "FAILED")
    return ok


if __name__ == "__main__":
    import argparse
    import sys
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if a.selftest:
        sys.exit(0 if selftest() else 1)
    ap.print_help()
