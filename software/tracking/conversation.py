#!/usr/bin/env python3
"""Who said what: each transcribed sentence goes to the person identity that said it.

Whisper's results (software/whisper/transcriber.py events) arrive 0.5-3 s after the words
were spoken, by which time the deck may have turned and the speaker may be out of the
picture. So this keeps a short history of where every tracked person was and whether the
mics heard them, and judges each sentence against the moments it was actually spoken
(t_start_ns..t_end_ns, Jetson monotonic):

  - With a bearing ("deg": where the deck's speech stream was steered, deck frame then),
    the room bearing is deg + the deck angle at that time, and each tracked person scores
    by how close they were to it (Gaussian, their uncertainty plus sigma), times how much
    the tracker heard them talking.
  - Without one (laptop input), only the tracker's talk evidence counts.

The sentence goes to the track with the highest score, and through identity.IdentityBook
to a person. If that track had no identity yet (a voice behind the deck, never seen), the
line keeps the track id and is resolved later: once the camera turns there and the track
gets an identity, earlier lines show it too. Merged identities resolve the same way.

Corrections from the transcriber are applied: a "revised" final replaces its line, an
empty or "retracted" final removes it. Finals can be appended to a JSONL file.
"""

import collections
import json
import math
import time


class Conversation:
    def __init__(self, book, hist_s=40.0, sigma=8.0, talk_floor=0.25, near=0.15, log_path=None,
                 max_lines=500):
        self.book = book
        self.hist = collections.deque()  # (t, [(tid, deg, sigma, talk, kind, pid)])
        self.hist_s, self.sigma, self.talk_floor, self.near = hist_s, sigma, talk_floor, near
        self.utts = collections.OrderedDict()   # (source, utt) -> line
        self.max_lines = max_lines
        self.log_path = log_path
        self.version = 0                 # bumps on every change (for SSE)

    def record(self, t, people, talk):
        """One moment: people = PersonTracker.people(t), talk = {track id: talk evidence}."""
        if self.hist and t - self.hist[-1][0] < 0.08:
            return
        snap = [(p["id"], p["deg"], p.get("sigma") or 0.0,
                 talk.get(p["id"], 0.0) if p.get("talking") else 0.0, p["kind"],
                 self.book.who(p["id"])) for p in people]
        self.hist.append((t, snap))
        while self.hist and t - self.hist[0][0] > self.hist_s:
            self.hist.popleft()

    def attribute(self, t0, t1, room_deg=None):
        """(track id, pid at the time, score share, closest angular fit) of whoever spoke
        between t0 and t1 (s), or None when nobody fits."""
        score, fit, pid_at = collections.defaultdict(float), collections.defaultdict(float), {}
        for t, snap in self.hist:
            if t < t0 - 0.3 or t > t1 + 0.6:
                continue
            for tid, deg, sig, talk, kind, pid in snap:
                if kind == "sound":
                    continue
                if room_deg is not None:
                    d = ((deg - room_deg + 180.0) % 360.0) - 180.0
                    s2 = self.sigma ** 2 + sig ** 2
                    w = math.exp(-0.5 * d * d / s2)
                else:
                    w = 1.0
                fit[tid] = max(fit[tid], w)
                score[tid] += w * (self.talk_floor + talk)
                if pid is not None:
                    pid_at[tid] = pid
        if not score:
            return None
        tid = max(score, key=score.get)
        if room_deg is not None and fit[tid] < self.near:
            return None                  # nobody near that bearing: an unknown voice
        if room_deg is None and score[tid] <= self.talk_floor * 3:
            return None
        total = sum(score.values())
        return tid, pid_at.get(tid), score[tid] / total, fit[tid]

    def speech(self, ev, deck_at=None):
        """One transcriber event. deck_at(t_ns) -> deck angle (deg) then, or None. Returns the
        line it made or changed, or None."""
        typ = ev.get("type")
        if typ not in ("final", "partial"):
            return None
        key = (ev.get("source"), ev.get("utt"))
        text = (ev.get("text") or "").strip()
        if typ == "final" and (not text or ev.get("retracted")):
            if self.utts.pop(key, None) is not None:
                self.version += 1
            return None
        t0n, t1n = ev.get("t_start_ns"), ev.get("t_end_ns")
        now = time.monotonic()
        t0 = t0n / 1e9 if t0n else now - (ev.get("audio_s") or 2.0)
        t1 = t1n / 1e9 if t1n else now
        room = None
        if ev.get("deg") is not None:
            th = deck_at(int(1e9 * (t0 + t1) / 2)) if deck_at else 0.0
            room = (float(ev["deg"]) + (th or 0.0)) % 360.0
        got = self.attribute(t0, t1, room)
        old = self.utts.get(key)
        line = {"source": key[0], "utt": key[1], "text": text, "final": typ == "final",
                "t0": round(t0, 3), "t1": round(t1, 3), "room_deg": None if room is None else round(room, 1),
                "track": None, "pid_at": None, "conf": None, "wall_time": ev.get("wall_time") or time.time(),
                "revised": ev.get("revised")}
        if got is not None:
            line["track"], line["pid_at"], line["conf"] = got[0], got[1], round(got[2], 2)
        if old is not None and old["final"] and typ == "partial":
            return None                  # a late partial after its final
        self.utts[key] = line
        self.utts.move_to_end(key)
        while len(self.utts) > self.max_lines:
            self.utts.popitem(last=False)
        self.version += 1
        if line["final"]:
            pid = self.pid(line)
            if pid is not None and (old is None or not old["final"]):
                ident = self.book.ids.get(pid)
                if ident is not None:
                    ident.talk_s += max(0.0, t1 - t0)
            self._log(line)
        return line

    def pid(self, line):
        """The line's person now: the identity its track had then, else the one it has now
        (a voice heard before it was seen), through merges."""
        pid = line["pid_at"]
        if pid is None and line["track"] is not None:
            pid = self.book.who(line["track"])
        return None if pid is None else self.book.resolve(pid)

    def lines(self, n=100):
        out = []
        for line in list(self.utts.values())[-n:]:
            pid = self.pid(line)
            out.append(dict(line, pid=pid, label=self.book.label(pid) if pid is not None
                            else (None if line["room_deg"] is None else f"voice at {line['room_deg']:.0f}°")))
        return out

    def _log(self, line):
        if not self.log_path:
            return
        try:
            pid = self.pid(line)
            with open(self.log_path, "a") as f:
                f.write(json.dumps(dict(line, pid=pid, label=self.book.label(pid) if pid else None)) + "\n")
        except OSError:
            pass
