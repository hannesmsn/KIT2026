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
page) by appearance and place, measures how alike the same / different people look in this
room (identity.Calib) and lends the tracker appearance for its matching.

HTTP, on the receiver's own port under /people/ (camera_receiver.py routes it here), and on
--people-port (default 8083) as a server of its own, where the voice service reads
/conversation.json:
  /people/              people around the deck from above, the transcript with names, who
                        spoke when, the decisions, how well appearance separates people;
                        name people, record
  /people/live          server-sent events for the camera page: each processed frame's boxes
                        with their person, who is out of view and where (10 a second at most)
  /people/events        server-sent events for the people page (5 a second)
  /people/state.json    the same once
  /people/conversation.json  attributed sentences, newest last
  /people/speakers.json who spoke when: speaker turns with their person id (also logged, and
                        written to speakers_<time>.jsonl next to the conversation file)
  POST /people/name     {"pid": 2, "name": "Hannes"}
  POST /people/name_speaker  {"name", "source", "utt", "deg"}: names the person that
                        sentence's speech bubble is on (voice command "assign name ...")
  POST /people/reset    forget the speakers: identities, names, speaker turns, who said what;
                        the tracks (where people are) stay; new log files ("reset speakers")
  POST /people/record   {"on": true}: record the session for tools/replay_people.py
On --people-port the same paths also work without /people/, and /people.json (= state.json)
and /people (= events) as before. The receiver's /people.json is page_state(): the state with
the speaker turns and who said which sentence (the voice service's "watch" and meeting names).

Recording (off until switched on from the page): rec_dir/<date_time>/events.jsonl has every
detection result (boxes, deck angle, the people as the tracker gets them), the sound peaks,
the transcriber's events, names and resets; frames/<seq>.jpg every 2nd detection frame (the
receiver's JPEG of that very frame). tools/replay_people.py runs the whole pipeline on it
offline, with any embedder or parameters.

Run inside the receiver: camera_receiver.py --people (see software/tracking/README.md).
Standalone without a camera: python3 people_service.py --selftest
"""

import collections
import json
import logging
import os
import shutil
import socket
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

    def __init__(self, overlay, on_session=None):
        self.overlay = overlay
        self.offset = {}                 # session -> offset added to its angles
        self.last = None                 # (session, angle) last seen
        self.on_session = on_session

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
            if self.on_session:
                self.on_session(session, prev)
        if newest is not None:
            self.last = (session, newest)
        return self.offset[session] + deg


class Recorder:
    """One recorded session: events.jsonl + frames/<seq>.jpg (see the module's docstring)."""

    def __init__(self, root, every=2, max_mb=4000, min_free_mb=2000):
        self.dir = os.path.join(root, time.strftime("%Y%m%d_%H%M%S"))
        os.makedirs(os.path.join(self.dir, "frames"), exist_ok=True)
        self.f = open(os.path.join(self.dir, "events.jsonl"), "a", buffering=1 << 16)
        self.every, self.max_mb, self.min_free_mb = every, max_mb, min_free_mb
        self.k = self.jpegs = self.lines = 0
        self.bytes = 0
        self.started = time.time()
        self.stopped = None              # why it stopped by itself, if it did
        self.lock = threading.Lock()

    def write(self, obj):
        with self.lock:
            if self.f is None:
                return
            s = json.dumps(obj, default=_jsonable, separators=(",", ":")) + "\n"
            self.f.write(s)
            self.lines += 1
            self.bytes += len(s)

    def want_jpeg(self):
        self.k += 1
        return self.k % self.every == 0

    def jpeg(self, seq, data):
        with self.lock:
            if self.f is None:
                return
            with open(os.path.join(self.dir, "frames", f"{seq}.jpg"), "wb") as f:
                f.write(data)
            self.jpegs += 1
            self.bytes += len(data)
        if self.jpegs % 50 == 0:
            self._check_space()

    def _check_space(self):
        free = shutil.disk_usage(self.dir).free / 1e6
        if self.bytes / 1e6 > self.max_mb or free < self.min_free_mb:
            self.stopped = f"stopped at {self.bytes / 1e6:.0f} MB ({free:.0f} MB free on the disk)"
            log.warning("people: recording %s", self.stopped)
            self.close()

    def close(self):
        with self.lock:
            if self.f is not None:
                self.f.close()
                self.f = None

    @property
    def on(self):
        return self.f is not None

    def status(self):
        return {"on": self.on, "dir": self.dir, "frames": self.jpegs, "lines": self.lines,
                "mb": round(self.bytes / 1e6, 1), "s": round(time.time() - self.started),
                "stopped": self.stopped}


ROUTE_PAD = 5.0      # deg around a person's box where the heatmap's spot is still theirs


def route_key(room_deg, boxes, pad=ROUTE_PAD):
    """Whose box a heatmap spot at room_deg is on: "t<track>", or "-" for nobody's.
    boxes: [(track id, room deg of the box centre, angular width)] of the people in the
    picture. A spot within pad deg of a box (beyond its edges) is still that box's; where
    two boxes with their padding overlap, the one whose head is nearest. YOLO gives boxes,
    not keypoints: the head is the top of the box's middle column, so its bearing is the
    box centre's."""
    best = None
    for tid, deg, width in boxes:
        d = abs(PT.wrap180(room_deg - deg))
        if d <= (width or 0.0) / 2 + pad and (best is None or d < best[0]):
            best = (d, tid)
    return "-" if best is None else f"t{best[1]}"


class PeopleService:
    def __init__(self, overlay=None, embedder=None, speech_url="http://127.0.0.1:8081/events",
                 speech_sources=("tcp:5701", "tcp:5703"), port=0, log_dir=None, fov=None,
                 rec_dir=None, route_to=("127.0.0.1", 5704), cam_lag_s=0.13, settle_s=0.2):
        # cam_lag_s: a frame shows the deck where its angle record had it this long before
        # the frame's capture time. Measured on the deck 2026-12-06 (recording
        # 20261206_114754, turns up to 400 deg/s): seated people's room bearings line up
        # best through turns with the angle 0.12-0.16 s earlier (mean miss 3.8 deg instead
        # of 5.6). Without it, the first frames after the deck stops counted as still while
        # the picture was still turning: boxes rate x lag off in the room, smeared crops
        # learned. settle_s: a frame counts as taken while the deck stood still only if it
        # also stood still this long before (for quality(), which drops smeared crops).
        self.cam_lag_ns, self.settle_s = int(cam_lag_s * 1e9), settle_s
        self._rates = collections.deque()   # (t, |deck rate|) of the last frames
        # route_to: where the transcriber listens for person labels (--route): for each
        # heatmap period, whose box the loudest spot was on (_route_labels); None = off
        self.route_to, self.route_pad = route_to, ROUTE_PAD
        self._route_t = None             # audio time (ns) of the last period labelled
        self._route_sent = 0.0           # time.monotonic() of the last message sent
        self._route_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM) if route_to else None
        self.overlay = overlay
        self.deck = DeckFrame(overlay, self._on_session)
        self.embedder = embedder or A.ColorEmbedder()
        self.fov, self.log_dir = fov, log_dir
        self._fov_set = fov is not None
        self._fresh()
        self.speech_url, self.speech_sources = speech_url, set(speech_sources or ())
        self.port = port
        self.rec_dir = rec_dir or os.path.join(log_dir or os.path.expanduser("~/kit2026"), "..", "people_rec")
        self.rec = None
        self._jpegs = collections.OrderedDict()   # seq -> JPEG bytes (while recording)
        self._want = {}                  # seq -> deadline: frames to record once their JPEG is in
        self.lock = threading.Lock()
        self._frame = None
        self._cond = threading.Condition()
        self._live = threading.Condition()
        self._last_cam = None            # (t, deck angle) of the last camera frame
        self._cam = None                 # sound_overlay.CameraModel when the overlay has none yet
        self.frame_ids = None            # the last processed frame's boxes with their person
        self._last_resolve = 0.0
        self._ft = None                  # (track, t): the direction filter's speaker (filter_target)
        self.stats = {"frames": 0, "samples": 0, "embed_ms": None, "frame_ms": None, "speech": 0,
                      "speech_ok": None, "embedder": getattr(self.embedder, "name", "?")}
        self.version = 0

    def _fresh(self, tracker=True):
        """A new identity book, conversation and speaker turns (and log files); with tracker,
        a new tracker too (at start). The tracker's tracks are where people are, not who."""
        if tracker:
            self.tracker = PT.PersonTracker(fov=self.fov) if self.fov else PT.PersonTracker()
        self.book = ID.IdentityBook(prior=getattr(self.embedder, "prior", None))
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
        if self.rec is not None and self.rec.on:
            self.rec.write({"type": "reset", "t": round(time.monotonic(), 4)})
        log.info("people: reset, forgot %d (%s)", len(forgot), ", ".join(forgot) or "nobody")
        return {"ok": True, "forgot": forgot}

    # -- camera geometry ----------------------------------------------------------------
    def _camera_model(self):
        """The overlay's camera model, which it makes when the first mic message comes;
        until then (no mics running) one of our own from its settings."""
        ov = self.overlay
        cam = getattr(ov, "cam", None)
        if cam is not None:
            return cam
        if self._cam is None and ov is not None:
            try:
                import sound_overlay as SO
                aspect = float(ov.aspect_fn() or 4 / 3) if getattr(ov, "aspect_fn", None) else 4 / 3
                self._cam = SO.CameraModel(getattr(ov, "camera_cfg", None), aspect)
            except Exception:
                log.exception("people: no camera model")
        return self._cam

    def _flipped(self, cam=None):
        """Is the picture upside down as the detector sees it (mount roll + rotation 180)?"""
        ov = self.overlay
        try:
            if getattr(ov, "cam", None) is not None:
                return bool(ov._flipped())
            cam = cam or self._camera_model()
            if cam is None:
                return False
            rot = float(ov.rotation_fn() or 0) if getattr(ov, "rotation_fn", None) else 0.0
            roll = (float(cam.cfg["mount_roll_deg"]) + rot) % 360
            return abs(roll - 180) < 1
        except Exception:
            return False

    def _set_fov(self, cam):
        if self._fov_set or cam is None:
            return
        try:
            hz = float(cam.project(cam.centre + np.array([0.0, -10.0, 0.0]))[1])
            edge = cam.rays(np.array([0.0, 1.0]), np.array([hz, hz]))
            self.tracker.set_fov([float(np.degrees(np.arctan2(e[1], e[0])) % 360) for e in edge])
            self.fov = list(self.tracker.fov)
            self._fov_set = True
            log.info("people: picture spans %.1f..%.1f deg (deck frame)", *self.tracker.fov)
        except Exception:
            log.exception("people: field of view")

    def _on_session(self, session, offset):
        if self.rec is not None and self.rec.on:
            self.rec.write({"type": "deck_session", "t": time.monotonic(), "session": session,
                            "offset": offset})

    # -- inputs -------------------------------------------------------------------------
    def on_frame(self, rgb, dets, info, frame_size=None):
        """DetectorWorker listener: newest only, handled in our own thread."""
        with self._cond:
            self._frame = (rgb, dets, info, frame_size)
            self._cond.notify()

    def on_jpeg(self, data, info):
        """CameraReceiver jpeg listener: keeps the last frames' JPEGs while recording."""
        rec = self.rec
        if rec is None or not rec.on or info is None:
            return
        seq = info.seq
        if seq in self._want:
            del self._want[seq]
            rec.jpeg(seq, data)
            return
        self._jpegs[seq] = data
        while len(self._jpegs) > 20:
            self._jpegs.popitem(last=False)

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
        t_start = time.monotonic()
        t_ns = getattr(info, "jetson_ns", None) or time.monotonic_ns()
        t = t_ns / 1e9
        theta = self.deck.at(t_ns - self.cam_lag_ns)
        rate = 0.0
        if self._last_cam is not None and t > self._last_cam[0] + 1e-3:
            rate = PT.wrap180(theta - self._last_cam[1]) / (t - self._last_cam[0])
        self._last_cam = (t, theta)
        self._rates.append((t, abs(rate)))
        while self._rates and self._rates[0][0] < t - self.settle_s:
            self._rates.popleft()
        rate_q = max(r for _, r in self._rates)     # still only once it has been still a while
        dets = [d._asdict() if hasattr(d, "_asdict") else dict(d) for d in dets]
        frame_size = tuple(frame_size or (1640, 1232))
        img_hw = rgb.shape[:2]
        cam = self._camera_model()
        self._set_fov(cam)
        flipped = self._flipped(cam) if cam is not None else False
        pdets = [d for d in dets if d.get("name", "person") == "person"]
        persons = PT.boxes_to_people(pdets, cam, flipped) if cam is not None else []
        q = A.quality(pdets, frame_size, img_hw, rate_q)
        good = [i for i, qq in enumerate(q) if qq > 0 and i < len(persons)]
        t0 = time.monotonic()
        vecs = self.embedder.embed(rgb, [A.letterbox_rect(pdets[i]["box"], frame_size, img_hw) for i in good],
                                   frame_size=frame_size, flipped=flipped) if good else []
        if good:
            ms = (time.monotonic() - t0) * 1000
            e = self.stats["embed_ms"]
            self.stats["embed_ms"] = round(ms if e is None else 0.9 * e + 0.1 * ms, 2)
        for i, v in zip(good, vecs):
            persons[i]["vec"], persons[i]["q"] = v, q[i]
        boxes = []
        with self.lock:
            self.tracker.camera(t, theta, persons)
            tracks = {id(x.box): x for x in self.tracker.tracks if x.seen == t}
            for d, p in zip(pdets, persons):
                tr = tracks.get(id(p["box"]))
                if tr is not None and p.get("vec") is not None:
                    self.book.observe(t, tr.id, p["vec"], p["q"])
                    self.stats["samples"] += 1
                boxes.append((d, p, tr))
            self._after(t, theta)
            out = []
            for d, p, tr in boxes:
                pid = self.book.who(tr.id) if tr is not None and tr.confirmed else None
                pid = None if pid is None else self.book.resolve(pid)
                out.append({"box": [round(float(x), 5) for x in d["box"]], "tid": None if tr is None else tr.id,
                            "pid": pid, "label": self.book.label(pid) if pid is not None else None,
                            "good": p.get("vec") is not None})
            skipped = abs(self.tracker.deck_rate) > self.tracker.cam_turn_rate
            if out and skipped and self.frame_ids:
                _carry(out, self.frame_ids.get("boxes") or [])
        self.frame_ids = {"seq": getattr(info, "seq", None), "t": round(t, 3), "boxes": out}
        rec = self.rec
        if rec is not None and rec.on:
            seq = getattr(info, "seq", None)
            jpeg = rec.want_jpeg() and seq is not None
            rec.write({"type": "cam", "t": round(t, 4), "seq": seq, "theta": round(theta, 3),
                       "rate": round(rate, 2), "frame": list(frame_size), "img_hw": list(img_hw),
                       "flipped": flipped, "jpeg": jpeg,
                       "dets": [{"box": [round(float(x), 5) for x in d["box"]], "conf": round(float(d.get("conf") or 0), 3)}
                                for d in pdets],
                       "persons": [{k: (round(v, 3) if isinstance(v, float) else v) for k, v in p.items()
                                    if k in ("deg", "width", "cut")} for p in persons],
                       "q": q, "ids": [(b["tid"], b["pid"]) for b in out]})
            if jpeg:
                data = self._jpegs.pop(seq, None)
                if data is not None:
                    rec.jpeg(seq, data)
                else:
                    self._want[seq] = t + 2.0
                    for s in [s for s, dl in self._want.items() if dl < t]:
                        del self._want[s]
        ms = (time.monotonic() - t_start) * 1000
        e = self.stats["frame_ms"]
        self.stats["frame_ms"] = round(ms if e is None else 0.9 * e + 0.1 * ms, 2)
        self.stats["frames"] += 1
        with self._live:
            self._live.notify_all()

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
                    labels = self._route_labels(t_ns / 1e9, theta)
                self._send_routes(labels)
                rec = self.rec
                if rec is not None and rec.on and peaks:
                    rec.write({"type": "snd", "t": round(t_ns / 1e9, 4), "theta": round(theta, 3),
                               "peaks": [(round(float(d), 2), round(float(r), 3)) for d, r in peaks]})
            except Exception:
                log.exception("people: sound update failed")
                time.sleep(0.5)

    def _route_labels(self, t, theta):
        """Under self.lock: a label for each heatmap period since the last call, for the
        transcriber's one-stream-per-person split (transcriber.py --route, PersonRouter):
        [t_ns (the period's audio time), key, deck deg then, rel]. The spot is the heatmap's
        loudest (SoundOverlay._sig: the ring's peaks at >= 0.95 of its max, kept while it is
        above its floor; the strongest of them); key is whose box it is on (route_key)."""
        sig = getattr(self.overlay, "_sig", None)
        if sig is None or self._route_sock is None:
            return []
        if self._route_t is None:
            self._route_t = time.monotonic_ns() - int(1e9)
        with self.overlay._lock:
            new = [s for s in sig if s[0] > self._route_t]
        if not new:
            return []
        self._route_t = new[-1][0]
        boxes = [(p["id"], p["deg"], p["width"]) for p in self.tracker.people(t, theta)
                 if p["kind"] == "seen" and p["width"]]
        out = []
        for t_ns, peaks, _then in new:
            if not peaks:
                continue
            deg, rel = peaks[0]
            room = (float(deg) + self.deck.at(t_ns)) % 360.0
            out.append([int(t_ns), route_key(room, boxes, self.route_pad), round(float(deg), 1),
                        round(float(rel), 3)])
        return out

    def _send_routes(self, labels):
        """Send labels; with none, at least every 0.5 s an empty message, so the transcriber
        knows the receiver is there while the room is quiet (else it transcribes unsplit)."""
        if self._route_sock is None:
            return
        now = time.monotonic()
        if not labels and now - self._route_sent < 0.5:
            return
        self._route_sent = now
        try:
            self._route_sock.sendto(json.dumps({"labels": labels}).encode(), self.route_to)
        except OSError:
            pass                         # no transcriber listening: nothing to do
        rec = self.rec
        if labels and rec is not None and rec.on:
            rec.write({"type": "route", "t": round(time.monotonic(), 4), "labels": labels})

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
        heard = self._heard(ev) if ev.get("type") in ("final", "partial") else None
        rec = self.rec
        if rec is not None and rec.on and ev.get("type") in ("final", "partial"):
            rec.write({"type": "speech", "t": round(time.monotonic(), 4), "ev": ev, "heard": heard})
        with self.lock:
            line = self.conv.speech(ev, self.deck.at, heard)
            if line is not None and line["final"]:
                self.stats["speech"] += 1
                pid = self.conv.pid(line)
                log.info("said by %s (pid %s, track #%s): %s",
                         self.book.label(pid) if pid is not None else "?", pid, line["track"],
                         line["text"][:80])
            self.version += 1
        return line

    def _heard(self, ev):
        """Where the mics heard a transcriber event's audio (SoundOverlay.heard over its
        t_start..t_end), in the room frame: [[deg, rel], ...] strongest first, or None.
        conversation.from_where decides with it whether the steered bearing ("deg") holds."""
        fn = getattr(self.overlay, "heard", None)
        t0, t1 = ev.get("t_start_ns"), ev.get("t_end_ns")
        if fn is None or not t0 or not t1:
            return None
        try:
            h = fn(int(t0), int(t1))
        except Exception:
            log.exception("people: where the sound came from failed")
            return None
        if not h or not h.get("peaks"):
            return None
        th = self.deck.at(time.monotonic_ns())   # heard() gives the deck frame now
        return [[round((float(d) + th) % 360.0, 1), round(float(r), 3)] for d, r in h["peaks"]]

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
                pid = None if pid is None else self.book.resolve(pid)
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
                    # identities neither seen nor heard for memory_s (30 s) are not shown (the
                    # book keeps them: a returning person gets their name back)
                    "identities": [x for x in self.book.snapshot(t) if x["track"] is not None
                                   or (x["age"] is not None and x["age"] <= self.tracker.memory_s)],
                    "separation": self.book.separation(),
                    "events": [(round(a, 2), b) for a, b in
                               sorted(self.tracker.events[-10:] + self.book.events[-16:])][-20:],
                    "stats": dict(self.stats), "rec": self.rec.status() if self.rec else None}

    def filter_target(self, hold=6.0, seen_s=1.5):
        """For the Whisper direction filter (SoundOverlay.speaker_fn, so doa_live's
        --speech-filter and follow_speaker's "visual" bearing): the speaker as (bearing in the
        deck frame now, half their box width in deg or None), or None. It is the open speaker
        turn's track (the same speaker as the page, the speakers panel and the turn log),
        kept hold s after the turn ends (a pause between sentences), as long as the camera
        has seen them in the last seen_s s. A voice the camera hasn't seen there (behind the
        deck, a radio) gets no filter, as before."""
        t = time.monotonic()
        with self.lock:
            cur = self.turns.current()
            if cur is not None and cur["track"] is not None:
                self._ft = (cur["track"], t)
            elif self._ft is not None and t - self._ft[1] > hold:
                self._ft = None
            if self._ft is None:
                return None
            theta = self.deck.at(int(t * 1e9))
            p = next((p for p in self.tracker.people(t, theta) if p["id"] == self._ft[0]), None)
        if p is None or p["kind"] == "sound" or p["seen_age"] is None or p["seen_age"] > seen_s:
            return None
        return p["deck_deg"], (None if p["width"] is None else p["width"] / 2)

    def live(self):
        """For the camera page, which takes everything about people from here: the last
        frame's boxes with their track and person; who is speaking (the open speaker turn:
        its track, pid and label, as in /people.json and the turn log); whose the recent
        sentences are (said); and everyone with an identity: in view (the camera sees them
        now), out (outside the picture, rel deg from its middle, >0 = counterclockwise) or
        gone (last seen inside the picture, not any more: they left, or the tracker lost them).
        Someone neither seen nor heard for the tracker's memory_s (30 s) is not listed; their
        identity stays, so they get their name back when they return."""
        t = time.monotonic()
        with self.lock:
            theta = self.deck.at(int(t * 1e9))
            fc, half = self.tracker.fov_centre, self.tracker.fov_half
            tracks = {p["id"]: p for p in self.tracker.people(t, theta)}
            people = []
            for ident in sorted(self.book.ids.values(), key=lambda x: x.pid):
                if ident.deg is None:
                    continue
                p = tracks.get(ident.track) if ident.track is not None else None
                rel = PT.wrap180(ident.deg - theta - fc)
                seen = p is not None and p["kind"] == "seen"
                where = "in view" if seen else ("gone" if abs(rel) < half else "out")
                age = None if ident.t_deg is None else round(t - ident.t_deg, 1)
                if not seen and (age is None or age > self.tracker.memory_s):
                    continue
                people.append({"pid": ident.pid, "label": ident.label, "rel": round(rel, 1),
                               "in_view": seen, "where": where, "kind": p["kind"] if p else "away",
                               "talking": bool(p and p["talking"]), "age": age})
            cal = self.book.calib.summary()
            cur = self.turns.current()
            said = self._said(12)
        f = self.frame_ids or {}
        return {"seq": f.get("seq"), "boxes": f.get("boxes", []), "people": people,
                "speaker": None if cur is None else cur["track"],
                "speaker_pid": None if cur is None else cur["pid"],
                "speaker_label": None if cur is None else cur["label"], "said": said,
                "calib": {"verdict": cal["verdict"], "d": cal["d"]},
                "rec": self.rec.status() if self.rec else None}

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
            snap["said"] = self._said(60)
        return snap

    def _said(self, n):
        """Under self.lock: whose the last n sentences are, finals and partials (by source and
        utt): the person, else the track that said it (a voice not yet seen) or nobody."""
        return [{"source": x["source"], "utt": x["utt"], "pid": x["pid"], "label": x["label"],
                 "track": x["track"], "final": x["final"]} for x in self.conv.lines(n)]

    def name_speaker(self, name, source=None, utt=None, deck_deg=None, wait=2.0):
        """Give a name to whoever said one sentence (a voice command "assign name ..."):
        the person whose speech bubble that sentence (source, utt) is on, i.e. the person this
        service gave it to (conv.pid, what /people/live's "said" shows), partial or final:
        voice commands often act on a partial. Not the main speaker, not the person nearest
        the voice: when the sentence is known but its bubble has no person yet (a voice not
        seen yet, a person not recognised yet), nobody is named. The transcriber's event may
        reach us a moment after the voice command script, so this waits up to `wait` s for
        the sentence and its person (keep it under the caller's HTTP timeout).
        Without (source, utt), as before: the person nearest the voice's bearing (deck frame
        now, within 25 deg), else the last speaker turn of the last 10 s.
        {"ok", "pid", "label", "how"}."""
        t_end = time.monotonic() + wait
        pid, how = None, None
        by_bubble = source is not None and utt is not None
        line = None
        while True:
            with self.lock:
                if by_bubble:
                    line = self.conv.utts.get((source, utt))
                    if line is not None:
                        pid = self.conv.pid(line)
                        how = ("the speech bubble's person" + ("" if line["final"] else " (partial)")
                               if pid is not None else None)
                elif pid is None and deck_deg is not None:
                    t = time.monotonic()
                    best = None
                    for p in self.tracker.people(t, self.deck.at(int(t * 1e9))):
                        q = self.book.who(p["id"])
                        d = abs(PT.wrap180(p["deck_deg"] - float(deck_deg)))
                        if q is not None and d <= 25.0 and (best is None or d < best[0]):
                            best = (d, q)
                    if best is not None:
                        pid, how = best[1], f"nearest to the voice ({best[0]:.0f} deg off)"
                if pid is None and not by_bubble and deck_deg is None:
                    now = time.monotonic()
                    for turn in reversed(self.turns.lines(20) + ([self.turns.current()] if self.turns.cur else [])):
                        if turn["pid"] is not None and now - turn["t1"] < 10.0:
                            pid, how = turn["pid"], "last speaker"
                            break
                if pid is not None:
                    old = self.book.label(pid)
                    ok = self.book.set_name(int(pid), name)
                    if ok:
                        self._rec_name(pid, name)
                        self.turns.note(event="name", pid=int(pid), label=self.book.label(int(pid)),
                                        was=old, how="voice: " + how)
                        log.info("person %s (%s) is now called %s (voice command, %s)", pid, old,
                                 self.book.label(int(pid)), how)
                    return {"ok": ok, "pid": pid, "label": self.book.label(pid), "was": old, "how": how}
            if time.monotonic() >= t_end:
                if not by_bubble:
                    why = "nobody known said it (not seen by the camera yet?)"
                elif line is None:
                    why = "that sentence hasn't reached the people service"
                elif line["track"] is None:
                    why = "its speech bubble is on nobody (a voice nobody was seen at)"
                else:
                    why = f"its speech bubble's person (track #{line['track']}) isn't recognised yet"
                return {"ok": False, "pid": None, "label": None, "how": why}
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
        if ok:
            self._rec_name(pid, name)
        return ok

    def _rec_name(self, pid, name):
        if self.rec is not None and self.rec.on:
            self.rec.write({"type": "name", "t": round(time.monotonic(), 4), "pid": int(pid), "name": name})

    def record(self, on):
        if on and (self.rec is None or not self.rec.on):
            self.rec = Recorder(os.path.abspath(self.rec_dir))
            cam = self._camera_model()
            ov = self.overlay
            self.rec.write({"type": "meta", "t": round(time.monotonic(), 4), "wall": time.time(),
                            "embedder": self.stats["embedder"], "fov": list(self.tracker.fov),
                            "camera_cfg": getattr(ov, "camera_cfg", None),
                            "aspect": float(ov.aspect_fn() or 4 / 3) if getattr(ov, "aspect_fn", None) else None,
                            "flipped": self._flipped(cam) if cam is not None else False,
                            "names": {x.pid: x.name for x in self.book.ids.values() if x.name}})
            log.info("people: recording to %s", self.rec.dir)
        elif not on and self.rec is not None and self.rec.on:
            self.rec.close()
            log.info("people: recording stopped: %s", self.rec.status())
        return self.rec.status() if self.rec else {"on": False}

    # -- running ------------------------------------------------------------------------
    def start(self, rx=None):
        """Threads, the HTTP server (if a port is given), and (with rx, the CameraReceiver)
        hooking into its detector as soon as it is loaded (the first TensorRT build takes
        minutes) and into its JPEGs (for recording)."""
        for fn in (self._camera_loop, self._sound_loop, self._speech_loop):
            threading.Thread(target=fn, daemon=True, name="people-" + fn.__name__.strip("_")).start()
        if rx is not None:
            threading.Thread(target=self._attach, args=(rx,), daemon=True, name="people-attach").start()
            if hasattr(rx, "jpeg_listeners"):
                rx.jpeg_listeners.append(self.on_jpeg)
        if self.port:
            ThreadingHTTPServer.daemon_threads = True
            srv = ThreadingHTTPServer(("0.0.0.0", self.port), make_handler(self))
            threading.Thread(target=srv.serve_forever, daemon=True, name="people-http").start()
            log.info("people: page on port %d", self.port)
        log.info("people: on (%s)", self.stats["embedder"])

    def _attach(self, rx):
        while getattr(rx, "detector", None) is None:
            time.sleep(1)
        det = rx.detector
        if not hasattr(det, "listeners"):
            log.error("people: detector has no listeners (old detector.py?); no camera input")
            return
        det.listeners.append(lambda rgb, dets, info: self.on_frame(rgb, dets, info, tuple(det.frame_size)))
        log.info("people: getting detector frames")


def _iou(a, b):
    x1, y1, x2, y2 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    i = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - i
    return i / u if u > 0 else 0.0


def _carry(out, prev, min_iou=0.3):
    """The tracker skipped this frame (the deck turns faster than cam_turn_rate, so it
    trusts no box): give each box the track and person of the previous frame's box it
    overlaps most, so the page's names and bubbles stay on the moving boxes. Only for the
    page: the tracker and the identities learn nothing from it. Marks them "carried"."""
    pairs = sorted(((_iou(b["box"], q["box"]), i, j) for i, b in enumerate(out)
                    for j, q in enumerate(prev) if q.get("tid") is not None), reverse=True)
    used_b, used_q = set(), set()
    for v, i, j in pairs:
        if v < min_iou:
            break
        if i in used_b or j in used_q:
            continue
        used_b.add(i)
        used_q.add(j)
        q = prev[j]
        out[i].update(tid=q["tid"], pid=q.get("pid"), label=q.get("label"), carried=True)


def _jsonable(o):
    """numpy scalars (the tracker's in_view is a numpy bool) for json.dumps."""
    if isinstance(o, np.generic):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    raise TypeError(f"{type(o).__name__} is not JSON serializable")


def dumps(o):
    return json.dumps(o, default=_jsonable).encode()


def _send(h, code, ctype, body):
    h.send_response(code)
    h.send_header("Content-Type", ctype)
    h.send_header("Content-Length", str(len(body)))
    h.send_header("Cache-Control", "no-store")
    h.end_headers()
    h.wfile.write(body)


def _sse(h, fn, period, cond=None):
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream")
    h.send_header("Cache-Control", "no-store")
    h.send_header("Access-Control-Allow-Origin", "*")
    h.end_headers()
    try:
        while True:
            h.wfile.write(b"data: " + dumps(fn()) + b"\n\n")
            h.wfile.flush()
            if cond is not None:
                with cond:
                    cond.wait(0.5)          # a new frame, or every 0.5 s
                time.sleep(period)          # at most 1 / period a second
            else:
                time.sleep(period)
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass


def route(svc, h, method, sub):
    """Serve one request for the people service. sub: the path below its prefix ("/",
    "/live", ...); h: the BaseHTTPRequestHandler. Used by the receiver's own server under
    /people/ and by make_handler() (--people-port)."""
    sub = sub.split("?")[0] or "/"
    if method == "GET":
        if sub in ("/", "/index.html"):
            return _send(h, 200, "text/html; charset=utf-8", PAGE.encode())
        if sub == "/state.json":
            return _send(h, 200, "application/json", dumps(svc.snapshot()))
        if sub == "/conversation.json":
            return _send(h, 200, "application/json", dumps(svc.conversation()))
        if sub == "/speakers.json":
            return _send(h, 200, "application/json", dumps(svc.speakers()))
        if sub == "/events":
            def full():
                snap = svc.snapshot()
                snap["conversation"] = svc.conversation(30)
                return snap
            return _sse(h, full, 0.2)
        if sub == "/live":
            return _sse(h, svc.live, 0.1, svc._live)
        return _send(h, 404, "text/plain", b"not found")
    if method == "POST":
        try:
            n = int(h.headers.get("Content-Length") or 0)
            body = json.loads(h.rfile.read(n) or b"{}")
        except ValueError:
            return _send(h, 400, "text/plain", b"bad json")
        if sub == "/name":
            try:
                ok = svc.set_name(body["pid"], body.get("name"))
            except (KeyError, TypeError, ValueError):
                return _send(h, 400, "text/plain", b'want {"pid": 2, "name": "..."}')
            return _send(h, 200 if ok else 404, "application/json", dumps({"ok": ok}))
        if sub == "/name_speaker":          # voice command "assign name ..."
            try:
                name = str(body["name"]).strip()[:40]
                if not name:
                    raise ValueError("empty name")
                res = svc.name_speaker(name, body.get("source"), body.get("utt"), body.get("deg"))
            except (KeyError, TypeError, ValueError) as e:
                return _send(h, 400, "text/plain", ("%s\n" % e).encode())
            return _send(h, 200 if res["ok"] else 404, "application/json", dumps(res))
        if sub == "/reset":                 # voice command "reset speakers"
            return _send(h, 200, "application/json", dumps(svc.reset()))
        if sub == "/record":
            return _send(h, 200, "application/json", dumps(svc.record(bool(body.get("on")))))
        return _send(h, 404, "text/plain", b"not found")
    return _send(h, 405, "text/plain", b"method not allowed")


def make_handler(svc):
    """A server of its own (--people-port): the same routes at the root and under /people/."""
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            self._go("GET")

        def do_POST(self):
            self._go("POST")

        def _go(self, method):
            p = self.path.split("?")[0]
            if p == "/people.json":            # the paths of this port before /people/ existed
                p = "/state.json"
            elif p == "/people":
                p = "/events"
            elif p.startswith("/people/"):
                p = p[len("/people"):]
            route(svc, self, method, p)

    return Handler


PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>People · who said what</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{margin:0;font:14px system-ui,sans-serif;background:#111;color:#ddd;display:flex;height:100vh}
#map{flex:0 0 46%;display:flex;flex-direction:column;align-items:center;justify-content:center}
#side{flex:1;display:flex;flex-direction:column;border-left:1px solid #333;min-width:0}
h2{font-size:12px;font-weight:600;color:#999;margin:10px 14px 6px;text-transform:uppercase;letter-spacing:.05em}
#tx{flex:1;overflow:auto;padding:0 14px}
.line{margin:6px 0;line-height:1.35}.who{font-weight:600;margin-right:6px}.partial{color:#888;font-style:italic}
.meta{color:#777;font-size:11px;margin-left:6px}
#ids{padding:0 14px 8px;display:flex;flex-wrap:wrap;gap:6px}
.id{border:2px solid #444;border-radius:14px;padding:3px 10px;cursor:pointer;background:#1b1b1b}
.id:hover{background:#262626}
#turns{font:12px ui-monospace,monospace;padding:0 14px 8px;max-height:16vh;overflow:auto}
.turn.open{font-weight:600}
#ev{font:11px ui-monospace,monospace;color:#888;padding:0 14px 10px;max-height:24vh;overflow:auto;white-space:pre}
#bar{display:flex;gap:10px;align-items:center;padding:8px 14px;border-bottom:1px solid #333;flex-wrap:wrap}
button{background:#222;color:#ddd;border:1px solid #555;border-radius:6px;padding:4px 10px;cursor:pointer;font:inherit}
button.on{background:#7a1d1d;border-color:#c33}
#sep{font-size:12px;color:#aaa;padding:0 14px 6px}
.good{color:#5c5}.fair{color:#db3}.poor{color:#e55}
a{color:#8bf}
</style></head><body>
<div id="map"><canvas id="c" width="560" height="560"></canvas><div id="stats" class="meta"></div></div>
<div id="side">
<div id="bar"><button id="rec">Record</button><span id="recst" class="meta"></span>
<span style="flex:1"></span><a href="../">camera page</a></div>
<h2>People <small class="meta">click to name</small></h2><div id="ids"></div>
<h2>Does appearance tell them apart?</h2><div id="sep"></div>
<h2>Who spoke when</h2><div id="turns"></div>
<h2>Who said what</h2><div id="tx"></div>
<h2>Decisions</h2><div id="ev"></div></div>
<script>
const COL=['#4e9be6','#f08a4b','#3cc48c','#e8566f','#a07ae6','#e0b93c','#53c9d8','#d3d3d3','#ff7fbf','#9acd32'];
const col=pid=>pid==null?'#777':COL[(pid-1)%COL.length];
const cv=document.getElementById('c'), g=cv.getContext('2d');
let last=null;
function draw(s){
  const W=cv.width, R=W*0.42, cx=W/2, cy=W/2; g.clearRect(0,0,W,W);
  // room frame, seen from above, 0 deg to the right, counterclockwise
  const xy=(deg,r)=>[cx+r*Math.cos(deg*Math.PI/180), cy-r*Math.sin(deg*Math.PI/180)];
  g.strokeStyle='#333'; g.beginPath(); g.arc(cx,cy,R,0,7); g.stroke();
  const a=s.fov[0]+s.deck, b=s.fov[1]+s.deck;          // the picture's wedge, turned with the deck
  g.fillStyle='rgba(255,255,255,0.07)'; g.beginPath(); g.moveTo(cx,cy);
  for(let k=0;k<=24;k++){const d=a+((((b-a)%360)+360)%360-360)*k/24; const p=xy(d,R); g.lineTo(p[0],p[1]);}
  g.closePath(); g.fill();
  g.fillStyle='#555'; g.beginPath(); g.arc(cx,cy,10,0,7); g.fill();
  for(const p of s.people){
    const [x,y]=xy(p.deg,R*0.78), c=col(p.pid);
    g.globalAlpha=p.kind==='seen'?1:0.5;
    g.fillStyle=c; g.beginPath(); g.arc(x,y,p.talking?16:11,0,7); g.fill();
    if(p.kind==='sound'){g.strokeStyle='#999'; g.setLineDash([3,3]); g.beginPath(); g.arc(x,y,14,0,7); g.stroke(); g.setLineDash([]);}
    g.globalAlpha=1; g.fillStyle='#fff'; g.font='600 13px system-ui'; g.textAlign='center';
    g.fillText(p.label||('#'+p.id),x,y-20);
    g.fillStyle='#888'; g.font='11px system-ui'; g.fillText(p.kind+' #'+p.id,x,y+26);}
}
const esc=t=>String(t).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
function render(s){
  draw(s);
  document.getElementById('ids').innerHTML=s.identities.map(i=>
    `<span class="id" data-pid="${i.pid}" style="border-color:${col(i.pid)}">${esc(i.label)}`+
    `<span class="meta">${i.track!=null?'here':'away'} · ${i.samples} looks · ${i.talk_s}s talk</span></span>`).join('');
  const sp=s.separation||{}, c=sp.calib||{};
  const pairs=(sp.pairs||[]).filter(p=>p.llr>-3).sort((a,b)=>b.llr-a.llr).slice(0,4)
    .map(p=>`${esc(lab(s,p.a))}~${esc(lab(s,p.b))} ${p.sim.toFixed(2)}`).join(', ');
  document.getElementById('sep').innerHTML=c.verdict?`<span class="${c.verdict}">${c.verdict}</span>`+
    ` · same person ${(+c.pos).toFixed(2)}, different people ${(+c.neg).toFixed(2)} (d' ${(+c.d).toFixed(1)}; `+
    `${c.n_pos} / ${c.n_neg} comparisons) · threshold ${(+c.mid).toFixed(2)}`+
    (pairs?`<br>most alike: ${pairs}`:''):'';
  const hm=w=>new Date(w*1000).toTimeString().slice(0,8);
  document.getElementById('turns').innerHTML=(s.turns||[]).slice().reverse().map((u,k)=>
    `<div class="turn ${k===0&&s.speaker_label?'open':''}">`+
    `<span style="color:${col(u.pid)}">${esc(u.label)}</span>  ${hm(u.wall0)}–${hm(u.wall1)}  ${u.dur.toFixed(1)}s`+
    `${u.deg!=null?'  '+u.deg.toFixed(0)+'°':''}</div>`).join('');
  const tx=document.getElementById('tx'), atEnd=tx.scrollTop+tx.clientHeight>=tx.scrollHeight-20;
  tx.innerHTML=(s.conversation||[]).map(l=>`<div class="line ${l.final?'':'partial'}">`+
    `<span class="who" style="color:${col(l.pid)}">${esc(l.label||'?')}</span>${esc(l.text)}`+
    `<span class="meta">${l.room_deg!=null?l.room_deg.toFixed(0)+'°':''}${l.conf!=null?' · '+Math.round(100*l.conf)+'%':''}</span></div>`).join('');
  if(atEnd) tx.scrollTop=tx.scrollHeight;
  document.getElementById('ev').textContent=s.events.slice().reverse().map(e=>e[0].toFixed(1)+'  '+e[1]).join('\n');
  const st=s.stats||{};
  document.getElementById('stats').textContent=`${st.embedder} · ${st.frames} frames · ${st.samples} looks · `+
    `${st.frame_ms??'-'} ms per frame · transcriber ${st.speech_ok?'connected':'not connected'}`;
  const r=s.rec, rb=document.getElementById('rec');
  rb.classList.toggle('on',!!(r&&r.on)); rb.textContent=r&&r.on?'Stop recording':'Record';
  document.getElementById('recst').textContent=r?(r.on?`${r.s}s · ${r.frames} frames · ${r.mb} MB → ${r.dir}`:
    `last: ${r.dir} (${r.frames} frames, ${r.mb} MB)${r.stopped?' — '+r.stopped:''}`):'';
}
const lab=(s,pid)=>{const i=s.identities.find(x=>x.pid===pid); return i?i.label:'P'+pid;};
document.getElementById('ids').onclick=e=>{const el=e.target.closest('.id'); if(!el) return;
  const name=prompt('Name for this person:'); if(name==null) return;
  fetch('name',{method:'POST',body:JSON.stringify({pid:+el.dataset.pid,name})});};
document.getElementById('rec').onclick=()=>fetch('record',{method:'POST',
  body:JSON.stringify({on:!(last&&last.rec&&last.rec.on)})});
new EventSource('events').onmessage=e=>{try{last=JSON.parse(e.data); render(last);}catch(err){console.error(err);}};
</script></body></html>"""


def selftest():
    """No camera or mics: synthetic frames through the whole service (embedding, tracker,
    identities, speech attribution, the live feed, recording) with a fake overlay."""
    import sys
    import tempfile
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "comms", "jetson"))
    import sound_overlay as SO

    class FakeOverlay:
        def __init__(self):
            self.cam = None               # no mic message yet: the service makes its own
            self.camera_cfg = None
            self.aspect_fn = lambda: 4 / 3
            self.rotation_fn = lambda: 0
            self._lock = threading.Lock()
            self._angles = []
            self.peaks = []
            self.heard_peaks = None       # what heard() says: [[deck deg, rel], ...]
            self._sig = collections.deque()   # the heatmap's loudest spots (route labels)

        def _deck_at(self, t_ns):
            return ("s1", 0.0)

        def heard(self, t0_ns, t1_ns):
            return {"peaks": self.heard_peaks, "n": 20} if self.heard_peaks else None

        def sources(self):
            return list(self.peaks)

    ov = FakeOverlay()
    tmp = tempfile.mkdtemp()
    svc = PeopleService(ov, port=0, speech_url="http://127.0.0.1:9/none", rec_dir=tmp, route_to=None)
    rng = np.random.default_rng(0)
    looks = [A.Look(rng, shirt=0), A.Look(rng, shirt=1)]
    boxes = [[0.25, 0.35, 0.40, 0.95], [0.60, 0.35, 0.75, 0.95]]
    fs, hw = (1640, 1232), (640, 640)
    t_ns = time.monotonic_ns()
    cam = SO.CameraModel(None, 4 / 3)

    class Info:
        pass
    svc.record(True)
    for k in range(40):
        img = np.full((640, 640, 3), 120, np.uint8)
        for lk, b in zip(looks, boxes):
            r = A.letterbox_rect(b, fs, hw)
            m = 12
            pic = lk.render(r[3] - r[1], r[2] - r[0], rng, bg=(120, 120, 120), margin=m)
            img[r[1]:r[3], r[0] - m:r[2] + m] = pic
        info = Info()
        info.jetson_ns = t_ns + int(k * 1e9 / 10)
        info.seq = 1000 + k
        svc.on_jpeg(b"\xff\xd8fake\xff\xd9", info)
        dets = [{"cls": 0, "name": "person", "conf": 0.9, "box": b} for b in boxes]
        svc._camera(img, dets, info, fs)
        if k >= 20:                       # the left person talks
            deg_left = PT.boxes_to_people([dets[0]], cam)[0]["deg"]
            with svc.lock:
                svc.tracker.sound(info.jetson_ns / 1e9, 0.0, [(deg_left, 1.0)])
                svc._after(info.jetson_ns / 1e9, 0.0)
    snap = json.loads(dumps(svc.snapshot()))
    live = json.loads(dumps(svc.live()))
    ok = True

    def check(name, cond):
        nonlocal ok
        print(("ok    " if cond else "FAIL  ") + name)
        ok &= bool(cond)
    check("two people with identities, without a mic message (own camera model)",
          len(snap["identities"]) == 2 and all(p["pid"] is not None for p in snap["people"]))
    check(f"embedding is quick ({snap['stats']['embed_ms']} ms per frame, all {snap['stats']['frame_ms']} ms)",
          (snap["stats"]["embed_ms"] or 99) < 50)
    check("the live feed has each box with its person", len(live["boxes"]) == 2
          and len({b["pid"] for b in live["boxes"]}) == 2 and all(b["label"] for b in live["boxes"])
          and live["boxes"][0]["box"] == boxes[0])
    check("the live feed has the speaker turn and whose sentences are whose",
          all(k in live for k in ("speaker", "speaker_pid", "speaker_label", "said")))
    prev = [dict(b) for b in live["boxes"]]
    moved = [{"box": [b["box"][0] + 0.02, b["box"][1], b["box"][2] + 0.02, b["box"][3]],
              "tid": None, "pid": None, "label": None} for b in prev]
    _carry(moved, prev)
    check("a frame the tracker skips (fast turn) keeps each box's person",
          [(b["tid"], b["pid"]) for b in moved] == [(b["tid"], b["pid"]) for b in prev]
          and all(b.get("carried") for b in moved))
    left = min(snap["people"], key=lambda p: abs(PT.wrap180(p["deg"] - deg_left)))
    ft = svc.filter_target()
    check(f"the direction filter's speaker is the open turn's person ({ft})", ft is not None
          and abs(PT.wrap180(ft[0] - left["deck_deg"])) < 0.5 and ft[1] is not None and ft[1] > 1)
    so = SO.SoundOverlay(0, camera=None)
    so.speaker_fn = svc.filter_target
    tg = so.speaker_target(None)
    check(f"the overlay sends the people service's speaker to the filter ({tg})", tg is not None
          and abs(PT.wrap180(tg[0] - ft[0])) < 0.2 and tg[1] >= so.min_half)
    so.speaker_fn = lambda: None
    check("no speaker from the people service: no filter target", so.speaker_target(None) is None)
    ev = {"type": "final", "utt": 1, "source": "tcp:5701", "text": "hello there",
          "t_start_ns": t_ns + int(2.2e9), "t_end_ns": t_ns + int(3.5e9), "deg": deg_left}
    line = svc.speech(ev)
    check("the sentence goes to the person at its bearing", line is not None
          and svc.conv.pid(line) == left["pid"])
    svc.set_name(left["pid"], "Kai")
    check("names show in the transcript", svc.conversation()[-1]["label"] == "Kai")
    st = svc.record(False)
    lines = [json.loads(x) for x in open(os.path.join(st["dir"], "events.jsonl"))]
    kinds = collections.Counter(x["type"] for x in lines)
    check(f"recording: {dict(kinds)}, {st['frames']} frames",
          kinds["meta"] == 1 and kinds["cam"] == 40 and kinds["speech"] == 1 and kinds["name"] == 1
          and st["frames"] == 20)
    shutil.rmtree(tmp, ignore_errors=True)
    # the stream is still steered at the left person (the filter holds the last speaker),
    # but the right one talks: the mics heard it from the right, so it is theirs
    right = max(snap["people"], key=lambda p: abs(PT.wrap180(p["deg"] - deg_left)))
    ov.heard_peaks = [[right["deck_deg"], 1.0]]
    line = svc.speech(dict(ev, utt=2, text="my turn now"))
    check(f"steered at the left person, heard from the right one: the right one's ({line['how']})",
          svc.conv.pid(line) == right["pid"] and line["how"] == "heard")
    ov.heard_peaks = [[right["deck_deg"], 1.0], [left["deck_deg"], 0.6]]   # both talk at once
    line = svc.speech(dict(ev, utt=3, text="me too"))
    check("both heard: the stream keeps the one it was steered at",
          svc.conv.pid(line) == left["pid"] and line["how"] == "steered")
    ov.heard_peaks = None
    # one stream per person (transcriber --route): which box the heatmap's loudest spot is on
    bx = [(1, 100.0, 20.0), (2, 125.0, 20.0)]   # boxes 90..110 and 115..135 deg
    got = [route_key(d, bx) for d in (100.0, 85.0, 84.0, 114.0, 116.0, 112.4, 112.6, 140.0, 141.0)]
    check(f"spot to box: inside, 5 deg padding, overlap to the nearest head, else nobody ({got})",
          got == ["t1", "t1", "-", "t2", "t2", "t1", "t2", "t2", "-"])
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(2.0)
    svc.route_to = rx.getsockname()
    svc._route_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    now = time.monotonic_ns()
    tlast = info.jetson_ns / 1e9
    with svc.lock:
        seen = [p for p in svc.tracker.people(tlast, 0.0) if p["kind"] == "seen"]
    ppl_l = min(seen, key=lambda p: abs(PT.wrap180(p["deg"] - left["deg"])))
    ppl_r = max(seen, key=lambda p: abs(PT.wrap180(p["deg"] - left["deg"])))
    svc._route_t = now - int(5e9)
    ov._sig.extend([(now - int(0.12e9), [(ppl_l["deck_deg"], 1.0)], ("s1", 0.0)),
                    (now - int(0.08e9), [(ppl_r["deck_deg"] + 1.0, 1.0)], ("s1", 0.0)),
                    (now - int(0.04e9), [((ppl_r["deck_deg"] + 90.0) % 360, 1.0)], ("s1", 0.0))])
    with svc.lock:
        labels = svc._route_labels(tlast, 0.0)
    svc._send_routes(labels)
    try:
        sent = json.loads(rx.recv(65536))["labels"]
    except OSError:
        sent = []
    check(f"route labels: left box, right box, nobody ({[x[1] for x in sent]})",
          [x[1] for x in sent] == [f"t{ppl_l['id']}", f"t{ppl_r['id']}", "-"]
          and sent[0][0] == now - int(0.12e9))
    with svc.lock:
        again = svc._route_labels(tlast, 0.0)
    check("each heatmap period is labelled once", again == [])
    line = svc.speech(dict(ev, utt=4, text="from my own stream", stream=f"t{ppl_r['id']}",
                           track=ppl_r["id"], deg=left["deck_deg"]))
    check(f"a sentence from a person's stream is theirs, wherever deg points ({line['how']})",
          line["track"] == ppl_r["id"] and svc.conv.pid(line) == right["pid"] and line["how"] == "stream")
    svc._route_sock = None
    r = svc.name_speaker("Hannes", "tcp:5701", 1, wait=0.2)
    check(f"voice command names whoever said the sentence ({r['how']})",
          r["ok"] and r["pid"] == left["pid"] and r["was"] == "Kai" and svc.book.label(left["pid"]) == "Hannes")
    r = svc.name_speaker("Nobody", "tcp:5701", 999, wait=0.2)
    check("unknown sentence: nobody is named", not r["ok"])
    # "Cookie, my name is Tom" still a partial, its bubble on the right person, while the voice's
    # bearing (and the main speaker) is the left one: the bubble's person gets the name
    old_r = svc.book.label(right["pid"])
    svc.speech(dict(ev, type="partial", utt=5, text="Cookie, my name is Tom", stream=f"t{ppl_r['id']}",
                    track=ppl_r["id"], deg=left["deck_deg"]))
    r = svc.name_speaker("Tom", "tcp:5701", 5, deck_deg=left["deck_deg"], wait=0.2)
    check(f"voice naming follows the speech bubble, also on a partial, not the voice's bearing ({r['how']})",
          r["ok"] and r["pid"] == right["pid"] and svc.book.label(right["pid"]) == "Tom"
          and svc.book.label(left["pid"]) == "Hannes" and "bubble" in r["how"])
    r = svc.name_speaker("Nobody", "tcp:5701", 998, deck_deg=left["deck_deg"], wait=0.2)
    check(f"no bubble: nobody is named, not the person nearest the voice ({r['how']})",
          not r["ok"] and svc.book.label(left["pid"]) == "Hannes")
    svc.set_name(right["pid"], old_r if old_r and not old_r.startswith("P") else "")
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
            m = 12
            img[r[1]:r[3], r[0] - m:r[2] + m] = lk.render(r[3] - r[1], r[2] - r[0], rng,
                                                          bg=(120, 120, 120), margin=m)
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
