#!/usr/bin/env python3
"""Who said what: each transcribed sentence goes to the person identity that said it.

Whisper's results (software/whisper/transcriber.py events) arrive 0.5-3 s after the words
were spoken, by which time the deck may have turned and the speaker may be out of the
picture. So this keeps a short history of where every tracked person was and whether the
mics heard them, and judges each sentence against the moments it was actually spoken
(t_start_ns..t_end_ns, Jetson monotonic):

  - The bearing it came from (room frame): where the mics heard it while it was said
    (`heard`, SoundOverlay.heard's peaks over t_start..t_end), see from_where(). The
    bearing its stream was steered at ("deg", deck frame then, + the deck angle then) only
    holds if someone was heard there: the direction filter turns a talker 20-40 deg off its
    beam down by just a few dB, and it stays on the last speaker for a while after they
    stop, so a stream steered at B transcribes A when A takes over. Judged by "deg" alone,
    the first sentences after every change of speaker went to the one before.
  - Each tracked person scores by how close they were to that bearing (Gaussian, their
    uncertainty plus sigma, a quarter of their width as slack), times how much the
    tracker heard them talking.
  - Without any bearing (laptop input), only the tracker's talk evidence counts.
  - A sentence from a person's own stream (transcriber.py --route: "stream" and "track")
    is that track's: the transcriber only gave it what was said on their box.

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

STEER_TOL = 15.0     # deg: a heard peak this near the steered bearing is its talker
STEER_REL = 0.35     # ... if it is at least this high relative to the strongest


def from_where(steered, heard, tol=STEER_TOL, rel=STEER_REL):
    """The room bearing a sentence came from, and how it was found: (deg, "steered" |
    "heard") or (None, None). steered: where its stream was steered (room deg) or None;
    heard: [(room deg, height relative to the strongest), ...] strongest first, or None.
    The steered bearing holds when a peak was heard there (also when two talk at once:
    each stream keeps its own talker); else the strongest peak, whoever the beam was on."""
    if heard:
        if steered is not None and any(
                r >= rel and abs(((d - steered + 180.0) % 360.0) - 180.0) <= tol for d, r in heard):
            return steered, "steered"
        return float(heard[0][0]) % 360.0, "heard"
    return steered, None if steered is None else "steered"


class Conversation:
    def __init__(self, book, hist_s=40.0, sigma=8.0, talk_floor=0.25, near=0.15, log_path=None,
                 max_lines=500):
        self.book = book
        self.hist = collections.deque()  # (t, [(tid, deg, sigma, talk, kind, pid, width)])
        self.hist_s, self.sigma, self.talk_floor, self.near = hist_s, sigma, talk_floor, near
        self.utts = collections.OrderedDict()   # (source, utt) -> line
        self.max_lines = max_lines
        self.log_path = log_path
        self.version = 0                 # bumps on every change (for SSE)
        self.unresolved = {}             # key -> line logged without a person yet

    def record(self, t, people, talk):
        """One moment: people = PersonTracker.people(t), talk = {track id: talk evidence}."""
        if self.hist and t - self.hist[-1][0] < 0.08:
            return
        snap = [(p["id"], p["deg"], p.get("sigma") or 0.0,
                 talk.get(p["id"], 0.0) if p.get("talking") else 0.0, p["kind"],
                 self.book.who(p["id"]), p.get("width") or 0.0) for p in people]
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
            for tid, deg, sig, talk, kind, pid, width in snap:
                if kind == "sound":
                    continue
                if room_deg is not None:   # a mouth is near the box's middle, not on its edge
                    d = max(0.0, abs(((deg - room_deg + 180.0) % 360.0) - 180.0) - width / 4)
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

    def by_track(self, tid, t0, t1):
        """(track id, its pid then, 1, 1): a sentence from that track's own stream."""
        pid = None
        for t, snap in self.hist:
            if t0 - 0.3 <= t <= t1 + 0.6:
                for x in snap:
                    if x[0] == tid and x[5] is not None:
                        pid = x[5]
        return tid, pid, 1.0, 1.0

    def speech(self, ev, deck_at=None, heard=None):
        """One transcriber event. deck_at(t_ns) -> deck angle (deg) then, or None; heard:
        where the mics heard it, [(room deg, relative height), ...] strongest first, or None
        (see from_where). Returns the line it made or changed, or None."""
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
        steer = None
        if ev.get("deg") is not None:
            th = deck_at(int(1e9 * (t0 + t1) / 2)) if deck_at else 0.0
            steer = (float(ev["deg"]) + (th or 0.0)) % 360.0
        room, how = from_where(steer, heard)
        if ev.get("stream") and ev.get("track") is not None:
            # a person's own stream (transcriber --route): only what was said on their box
            got, how = self.by_track(int(ev["track"]), t0, t1), "stream"
            room = steer                 # its deg is where their spot was
        else:
            got = self.attribute(t0, t1, room)
        old = self.utts.get(key)
        r1 = lambda x: None if x is None else round(x, 1)
        line = {"source": key[0], "utt": key[1], "text": text, "final": typ == "final",
                "t0": round(t0, 3), "t1": round(t1, 3), "room_deg": r1(room), "steer_deg": r1(steer),
                "how": how, "stream": ev.get("stream"), "track": None, "pid_at": None, "conf": None,
                "wall_time": ev.get("wall_time") or time.time(), "revised": ev.get("revised")}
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

    def _log(self, line, **extra):
        pid = self.pid(line)
        key = (line["source"], line["utt"])
        if pid is None and line["track"] is not None:
            self.unresolved[key] = line
        else:
            self.unresolved.pop(key, None)
        if not self.log_path:
            return
        try:
            with open(self.log_path, "a") as f:
                f.write(json.dumps(dict(line, pid=pid, label=self.book.label(pid) if pid else None,
                                        **extra)) + "\n")
        except OSError:
            pass

    def resolve_pending(self):
        """Lines logged before their voice had a person (heard behind the deck, seen later):
        once the track has an identity, log the line again with "resolved": true, so the
        file names the right person. Returns the lines resolved."""
        done = []
        for key, line in list(self.unresolved.items()):
            if self.utts.get(key) is not line:   # revised, retracted or dropped since
                self.unresolved.pop(key, None)
                continue
            if self.pid(line) is not None:
                self._log(line, resolved=True)
                ident = self.book.ids.get(self.pid(line))
                if ident is not None:
                    ident.talk_s += max(0.0, line["t1"] - line["t0"])
                done.append(line)
        return done


class SpeakerTurns:
    """Who spoke when, from the tracker's speaker alone (no Whisper needed): a list of turns
    {t0, t1, dur, track, pid, label, deg, wall0, wall1}.

    update(t, track id or None, room deg) is called after every tracker update. A new
    speaker takes over only after switch_s of being the speaker without a break (a one-ring
    flicker changes nothing); a turn ends after gap_s of nobody talking. Turns shorter than
    min_s are dropped. The pid is the identity the track had during the turn, else the one
    it gets later (a voice heard behind the deck before it was seen), through merges.
    Finished turns go to the log (one line each) and, with log_path, to a JSONL file."""

    def __init__(self, book, switch_s=0.3, gap_s=0.7, min_s=0.4, log_path=None, max_turns=500,
                 on_turn=None):
        self.book = book
        self.switch_s, self.gap_s, self.min_s = switch_s, gap_s, min_s
        self.log_path, self.max_turns, self.on_turn = log_path, max_turns, on_turn
        self.turns = collections.deque(maxlen=max_turns)
        self.unresolved = []             # turns logged without a person yet
        self.cur = None                  # open turn
        self.cand = None                 # (track, t first, t last) a possible next speaker
        self.version = 0

    @staticmethod
    def _wall(t):
        return time.time() - (time.monotonic() - t)

    def _open(self, tid, t, deg):
        self.cur = {"t0": t, "t1": t, "track": tid, "pid": self.book.who(tid), "degs": [deg]}

    def _close(self, t_end=None):
        cur, self.cur = self.cur, None
        if cur is None:
            return None
        if t_end is not None:
            cur["t1"] = max(cur["t0"], min(cur["t1"], t_end))
        if cur["t1"] - cur["t0"] < self.min_s:
            return None
        degs = sorted(d for d in cur["degs"] if d is not None)
        turn = {"t0": round(cur["t0"], 2), "t1": round(cur["t1"], 2),
                "dur": round(cur["t1"] - cur["t0"], 2), "track": cur["track"], "pid_at": cur["pid"],
                "deg": round(degs[len(degs) // 2], 1) if degs else None,
                "wall0": round(self._wall(cur["t0"]), 2), "wall1": round(self._wall(cur["t1"]), 2)}
        self.turns.append(turn)
        self.version += 1
        out = self.resolved(turn)
        if out["pid"] is None:
            self.unresolved.append(turn)
        self._write(out)
        return out

    def _write(self, out):
        if self.log_path:
            try:
                with open(self.log_path, "a") as f:
                    f.write(json.dumps(out) + "\n")
            except OSError:
                pass
        if self.on_turn:
            self.on_turn(out)

    def resolve_pending(self):
        """Turns of a voice that got its person later: logged again with "resolved": true."""
        done = []
        for turn in list(self.unresolved):
            out = self.resolved(turn)
            if out["pid"] is not None:
                self.unresolved.remove(turn)
                self._write(dict(out, resolved=True))
                done.append(out)
            elif turn not in self.turns:
                self.unresolved.remove(turn)
        return done

    def note(self, **ev):
        """A plain event in the turn log (a name given on the page)."""
        if self.log_path:
            try:
                with open(self.log_path, "a") as f:
                    f.write(json.dumps(dict(ev, wall=round(time.time(), 2))) + "\n")
            except OSError:
                pass

    def update(self, t, tid, deg=None):
        cur = self.cur
        if cur is not None and tid == cur["track"]:
            cur["t1"] = t
            cur["degs"] = (cur["degs"] + [deg])[-200:]
            if cur["pid"] is None:
                cur["pid"] = self.book.who(tid)
            self.cand = None
            return
        if cur is not None and t - cur["t1"] > self.gap_s:
            self._close()
            cur = None
        if tid is None:
            self.cand = None
            return
        if cur is None:
            self._open(tid, t, deg)
            self.cand = None
            return
        # someone else while a turn is open: switch only once they hold it for switch_s
        if self.cand is None or self.cand[0] != tid or t - self.cand[2] > self.gap_s:
            self.cand = (tid, t, t)
        else:
            self.cand = (tid, self.cand[1], t)
        if t - self.cand[1] >= self.switch_s:
            t_switch = self.cand[1]
            self._close(t_switch)
            self._open(tid, t_switch, deg)
            self.cur["t1"] = t
            self.cand = None

    def flush(self):
        return self._close()

    def resolved(self, turn):
        pid = turn["pid_at"]
        if pid is None and turn["track"] is not None:
            pid = self.book.who(turn["track"])
        pid = None if pid is None else self.book.resolve(pid)
        label = self.book.label(pid) if pid is not None else (
            f"voice at {turn['deg']:.0f}°" if turn["deg"] is not None else f"#{turn['track']}")
        return dict(turn, pid=pid, label=label)

    def current(self):
        """The open turn, resolved, or None."""
        if self.cur is None:
            return None
        c = self.cur
        degs = sorted(d for d in c["degs"] if d is not None)
        return self.resolved({"t0": round(c["t0"], 2), "t1": round(c["t1"], 2),
                              "dur": round(c["t1"] - c["t0"], 2), "track": c["track"], "pid_at": c["pid"],
                              "deg": round(degs[len(degs) // 2], 1) if degs else None,
                              "wall0": round(self._wall(c["t0"]), 2), "wall1": round(self._wall(c["t1"]), 2)})

    def lines(self, n=100):
        return [self.resolved(x) for x in list(self.turns)[-n:]]
