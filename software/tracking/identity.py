#!/usr/bin/env python3
"""Who is who: long-lived person identities (P1, P2, ...) over person_tracker's tracks.

person_tracker.PersonTracker follows people in the room's frame by bearing. Its track ids are
short-lived where it matters: someone who walks while the camera looks elsewhere, leaves and
comes back, or crosses another person can come back with a new id or someone else's. This
layer keeps one identity per person for the whole session and binds each track to one,
from two kinds of evidence:

  appearance  what the track's recent crops look like (appearance.py vectors) against what
              each identity looked like before (a gallery of up to gallery_max vectors,
              kept diverse). Each crop counts by the mean of its best matches (a fifth of
              the gallery, so a few stray vectors can't make a stranger look like them),
              logistic around app_mid; crops add up, up to app_full.
  place       where the identity was last seen or heard, against where the track is. The
              uncertainty grows with time unseen (faster for someone who was walking), and a
              share `moved` of "could be anywhere now" means place never outvotes a clear look.

Every update, all live tracks are assigned to identities at once (Hungarian, so two tracks
can't both be P2), with a bonus (stick) for the current binding that fades while its track
goes unseen. A track that matches nobody becomes a new identity once it has min_new
consistent crops, or once the camera has seen it for new_blind_s without enough crops good
enough to learn from (cut off at the picture's edge, overlapped by someone nearer): it then
starts by place alone and learns its look from the first good crops. A heard-only track (a voice behind the deck) can be bound by place alone;
when the camera turns there, appearance confirms or corrects it.

Keeping the galleries clean is most of the work:
  - an identity learns from a track only while that track's look confirms it, nobody else
    comes close, and each crop on its own looks like them;
  - a track whose last crops don't look like its identity slid onto someone else: it is cut
    loose at once, the crops learned from it lately that don't fit are taken back out, and
    the identity's place goes back to where its look last confirmed it (_switched);
  - a gallery drops crops that don't fit itself (_clean).
A track in view that clearly looks like someone whose identity sits on a track out of sight
takes the identity, and the tracker folds the old track in (_reclaim, _ghost). Two
identities that look alike are merged, unless both are confirmed in the picture together.

The thresholds come from the room (Calib): a track's crops against its own a moment earlier
(same person) and against another track in the same frame (different people).

    python identity.py          self-test
"""

import collections
import math

import numpy as np

try:
    from person_tracker import assign, wrap180
except ImportError:                      # run from elsewhere
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from person_tracker import assign, wrap180


class Identity:
    def __init__(self, pid, t):
        self.pid = pid
        self.name = None                 # set by a person (the page), else "P<pid>"
        self.gallery = []                # unit vectors
        self.n = 0                       # appearance samples learned
        self.deg = None                  # last known room bearing
        self.t_deg = None                # when it was last confirmed (seen or heard)
        self.t_seen = None               # last appearance sample
        self.born = t
        self.track = None                # bound track id
        self.last_track = None           # the track it was last bound to
        self.how = None                  # "look", "place" or "new": what bound it
        self.talk_s = 0.0                # seconds of speech attributed (conversation.py)
        self.rate = 0.0                  # how fast they move around the deck, deg/s (smoothed)
        self.src = []                    # (track id, t) each gallery vector was learned from
        self.anchor = None               # (deg, t): last place where their look confirmed them
        self._G = None                   # gallery as an array (cached)
        self.ver = 0                     # bumps when the gallery changes

    def G(self):
        if self._G is None and self.gallery:
            self._G = np.asarray(self.gallery)
        return self._G

    @property
    def label(self):
        return self.name or f"P{self.pid}"

    def mean(self):
        if not self.gallery:
            return None
        m = np.mean(self.gallery, 0)
        n = float(np.linalg.norm(m))
        return m / n if n > 0 else None


class Calib:
    """What appearance similarities look like with these people, in this room, measured as it
    runs (the thresholds would otherwise be guesses tuned on rendered people, and a re-ID
    network has a different scale altogether). Two kinds of comparisons come for free:

      same person       a track's new vector against its own vectors from before a break
                        (no crop for at least seg_gap s: the deck turned away, someone
                        stood in front) and at least pos_gap s earlier; the tracker
                        followed them in between. Comparing with the last second instead
                        (the first version) measured near-copies of the same crop: on the
                        deck (2026-12-06) same 0.97, so the midpoint went to 0.71 and the
                        merge threshold to 0.89, while people seen again after a turn
                        scored 0.6-0.67 against their own name, got new ones and never
                        merged back
      different people  a vector against another track's vectors when both are in the
                        same frame (two people at once can't be one)

    Each is the statistic the book scores with (mean of the top-k similarities against a
    set). From their medians and tails come the appearance score's midpoint and scale, the
    learning gate, the switch threshold and the merge threshold. Until enough comparisons
    are in, the embedder's prior ({"pos", "neg"} medians) fills in."""

    def __init__(self, prior=None, n0=150, keep=3000, pos_gap=2.0, pos_max=120.0, seg_gap=1.0,
                 hist_every=0.5):
        self.prior = dict(prior or {"pos": 0.85, "neg": 0.30})
        self.n0, self.pos_gap, self.pos_max = n0, pos_gap, pos_max
        self.seg_gap, self.hist_every = seg_gap, hist_every
        self.pos = collections.deque(maxlen=keep)
        self.neg = collections.deque(maxlen=keep)
        self.cur = None

    def compute(self):
        P, N = np.asarray(self.pos, float), np.asarray(self.neg, float)
        pp, pn = self.prior["pos"], self.prior["neg"]

        def blend(x, q, pri):
            if len(x) == 0:
                return pri
            return (len(x) * float(np.percentile(x, q)) + self.n0 * pri) / (len(x) + self.n0)
        pm, p10, p5 = blend(P, 50, pp), blend(P, 10, pp - 0.12), blend(P, 5, pp - 0.16)
        nm, n90, n99 = blend(N, 50, pn), blend(N, 90, pn + 0.08), blend(N, 99, pn + 0.15)
        gap = max(0.04, pm - nm)
        mid = 0.5 * (p10 + n90) if p10 > n90 else 0.5 * (pm + nm)
        scale = max(0.02, gap / 6.0)
        iqr = lambda x, lo, hi: (float(np.percentile(x, 75)) - float(np.percentile(x, 25))) / 1.35 \
            if len(x) >= 20 else (hi - lo) / 2.5
        spread = math.sqrt(0.5 * (iqr(P, p10, pm) ** 2 + iqr(N, nm, n90) ** 2)) + 1e-6
        self.cur = {"mid": mid, "scale": scale,
                    "learn": max(n90, min(p5, mid)),
                    "switch": 0.5 * (mid + n90),
                    "merge": max(mid + 2.0 * scale, n99 + 0.02),
                    "pos": pm, "pos10": p10, "neg": nm, "neg90": n90,
                    "d": (pm - nm) / spread, "n_pos": len(P), "n_neg": len(N)}
        return self.cur

    def summary(self):
        c = self.cur or self.compute()
        d = c["d"]
        verdict = ("measuring" if c["n_pos"] < 50 or c["n_neg"] < 50 else
                   "good" if d >= 3 else "fair" if d >= 1.5 else "poor")
        out = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in c.items()}
        out["verdict"] = verdict
        return out


class TrackLook:
    def __init__(self, t, tid=None):
        self.tid = tid
        self.buf = collections.deque(maxlen=10)    # (t, vector, quality, learned)
        self.hist = collections.deque(maxlen=40)   # (t, vector, segment), one per Calib.hist_every
        self.seg = 0                               # bumps after a break without crops
        self.n = 0
        self.ver = 0                               # bumps when buf changes
        self._V = None
        self.free = 0                              # samples while not bound to anyone
        self.first = t
        self.last = t


class IdentityBook:
    def __init__(self, app_mid=0.55, app_scale=0.08, app_full=5, pos_sigma=8.0, drift=1.5,
                 drift_rate=1.0, moved=0.1, max_pos_sigma=120.0, stick=2.5, new_score=0.0, min_new=3, gallery_max=40,
                 topk=3, learn_margin=2.0, learn_sim=0.5, switch_sim=0.4, merge_sim=0.75,
                 merge_every=2.0, forget_s=1800.0, max_ids=40, auto=True, prior=None,
                 calib_every=2.0, stale_rate=0.1, ghost_llr=3.0, new_blind_s=2.0):
        """auto: app_mid, app_scale, learn_sim, switch_sim and merge_sim follow Calib (what
        the room's similarities turn out to be); the values given here are only used with
        auto=False. prior: the embedder's {"pos", "neg"} similarity medians.
        new_blind_s: a track the camera has seen this long without an identity gets a new one
        even without min_new good crops (None: never without them); with min_new crops that
        don't agree with each other, after 3x as long."""
        for k, v in dict(app_mid=app_mid, app_scale=app_scale, app_full=app_full,
                         pos_sigma=pos_sigma, drift=drift, drift_rate=drift_rate, moved=moved,
                         max_pos_sigma=max_pos_sigma,
                         stick=stick, new_score=new_score, min_new=min_new,
                         gallery_max=gallery_max, topk=topk, learn_margin=learn_margin,
                         learn_sim=learn_sim, switch_sim=switch_sim, merge_sim=merge_sim, merge_every=merge_every, forget_s=forget_s,
                         max_ids=max_ids, auto=auto, calib_every=calib_every, stale_rate=stale_rate,
                         ghost_llr=ghost_llr, new_blind_s=new_blind_s).items():
            setattr(self, k, v)
        self.calib = Calib(prior)
        self._last_calib = -1e9
        self._frame = (None, [])         # (t, [(tid, vector)]) of the camera frame being observed
        if auto:
            self._calibrate()
        self.ids = {}                    # pid -> Identity
        self.alias = {}                  # merged pid -> pid it joined
        self.looks = {}                  # track id -> TrackLook
        self.bind = {}                   # track id -> pid
        self.together = set()            # (pid, pid) seen at the same time: never merge
        self.block = {}                  # (track id, pid) -> until when that binding is ruled out
        self._live_now = {}              # track id -> people() entry, this update
        self.track_alias = {}            # vanished track -> the track it merged into
        self._last_pos = {}              # track id -> room bearing at the last update
        self._unbound_seen = {}          # track id -> since when the camera sees it without an identity
        self.next_pid = 1
        self.events = []                 # (t, text)
        self.tracker = None              # set by attach(): stale duplicate tracks are folded in
        self._last_merge = -1e9
        self._sim_cache = {}             # (tid, pid) -> (track ver, gallery ver, sim)

    # -- input ----------------------------------------------------------------------------
    def observe(self, t, tid, vec, q=1.0):
        """One appearance sample of track tid (a box the camera just matched to it)."""
        if vec is None:
            return
        lk = self.looks.get(tid)
        if lk is None:
            lk = self.looks[tid] = TrackLook(t, tid)
        c = self.calib
        if lk.n and t - lk.last > c.seg_gap:
            lk.seg += 1
        self._measure(t, tid, vec, lk)
        if not lk.hist or t - lk.hist[-1][0] >= c.hist_every:
            lk.hist.append((t, vec, lk.seg))
        lk.buf.append([t, vec, q, False])
        lk.n += 1
        lk.ver += 1
        lk._V = None
        if tid not in self.bind:
            lk.free += 1
        lk.last = t

    def _k(self, n):
        """How many of a set's best matches to average: topk, or a fifth of a big set (a few
        stray vectors in a gallery then can't make a stranger look like them)."""
        return max(1, min(n, max(self.topk, int(round(0.2 * n)))))

    def _topk(self, v, V):
        S = V @ v
        k = self._k(len(S))
        return float(np.sort(S)[-k:].mean())

    def _measure(self, t, tid, vec, lk):
        """Comparisons for Calib: vec against its own track's older vectors (same person)
        and against the other tracks in this frame (different people)."""
        c = self.calib
        old = [v for tb, v, seg in lk.hist if seg < lk.seg and c.pos_gap <= t - tb <= c.pos_max]
        if len(old) >= 2:
            self.calib.pos.append(self._topk(vec, np.asarray(old)))
        ft, members = self._frame
        if ft != t:
            members = []
            self._frame = (t, members)
        for otid, _ in members:
            if otid == tid:
                continue
            olk = self.looks.get(otid)
            if olk is not None and len(olk.buf) >= 2:
                self.calib.neg.append(self._topk(vec, np.asarray([b[1] for b in olk.buf])))
        members.append((tid, vec))

    def _calibrate(self):
        c = self.calib.compute()
        self.app_mid, self.app_scale = c["mid"], c["scale"]
        self.learn_sim, self.switch_sim, self.merge_sim = c["learn"], c["switch"], c["merge"]

    def update(self, t, people):
        """people: PersonTracker.people(t): the live confirmed tracks. Binds each to an
        identity; returns {track id: pid}."""
        if self.auto and t - self._last_calib > self.calib_every:
            self._last_calib = t
            self._calibrate()
        live = [p for p in people if p["kind"] != "sound"]
        ids_live = {p["id"] for p in live}
        for tid in list(self.looks):
            if tid not in ids_live and t - self.looks[tid].last > 2.0:
                del self.looks[tid]
        for tid in [k for k in self._unbound_seen if k not in ids_live]:
            del self._unbound_seen[tid]
        for tid, deg in list(self._last_pos.items()):
            if tid in ids_live:
                continue
            del self._last_pos[tid]
            if tid in self.bind:
                continue
            # an unbound track vanished right on top of a live one (the tracker absorbed a
            # voice into the person it found there): its lines belong to that one
            near = [p for p in live if abs(wrap180(p["deg"] - deg)) < 8.0]
            if near:
                self.track_alias[tid] = min(near, key=lambda p: abs(wrap180(p["deg"] - deg)))["id"]
        for tid in list(self.bind):
            if tid not in ids_live:
                ident = self.ids.get(self.bind.pop(tid))
                if ident is not None and ident.track == tid:
                    ident.track = None
        for p in live:
            self._last_pos[p["id"]] = p["deg"]
        if len(self.track_alias) > 2000:
            for k in list(self.track_alias)[:1000]:
                del self.track_alias[k]
        for p in live:                   # the track slid onto someone else
            pid = self.bind.get(p["id"])
            lk = self.looks.get(p["id"])
            if pid is None or lk is None or len(lk.buf) < 4 or self.ids[pid].n < 5:
                continue
            last = [self.sample_sim(b[1], self.ids[pid]) for b in list(lk.buf)[-3:]]
            if max(last) < self.switch_sim:
                self._switched(t, p["id"], self.ids[pid], lk)
        for k in [k for k, until in self.block.items() if until < t]:
            del self.block[k]
        self._live_now = {p["id"]: p for p in live}
        if live:
            self._reclaim(t, live)
        idents = list(self.ids.values())
        if live:
            self._assign(t, live, idents)
        for p in live:                   # bound identities follow their track
            pid = self.bind.get(p["id"])
            if pid is None:
                continue
            ident = self.ids[pid]
            lk = self.looks.get(p["id"])
            a, _ = self.app_llr(lk, ident)
            if lk is not None and len(lk.buf) >= 2 and ident.n >= 5 and a < -1.0:
                continue                  # its look says it may not be them: their place stays
            if p["kind"] == "seen" and ident.deg is not None and ident.t_deg is not None \
                    and 0 < t - ident.t_deg < 1.0:
                r = abs(wrap180(p["deg"] - ident.deg)) / (t - ident.t_deg)
                w = min(1.0, (t - ident.t_deg) / 3.0)
                ident.rate = (1 - w) * ident.rate + w * min(r, 60.0)
            ident.deg = p["deg"]
            if p["kind"] in ("seen", "heard") or p.get("talking"):
                ident.t_deg = t
            if self._fresh_seen(p) and (a >= 1.0 or ident.n < 5):
                ident.anchor = (p["deg"], t)
        # two people at once: both matched to a box in this very frame (a track keeps the kind
        # "seen" for 0.5 s after losing its box, which a duplicate of the same person does)
        # Only bindings their look confirms count: a track that slid onto someone else would
        # otherwise mark its identity as "seen with" that person's own, forbidding the merge
        # that later fixes the split.
        seen_now = sorted(self.bind[p["id"]] for p in live
                          if self._fresh_seen(p) and p["id"] in self.bind
                          and self.app_llr(self.looks.get(p["id"]), self.ids[self.bind[p["id"]]])[0] >= 1.0)
        for i, a in enumerate(seen_now):
            for b in seen_now[i + 1:]:
                self.together.add((a, b))
        if t - self._last_merge > self.merge_every:
            self._last_merge = t
            self._clean(t)
            self._merge(t)
            self._forget(t)
        return dict(self.bind)

    # -- appearance inside the tracker ----------------------------------------------------
    def attach(self, tracker, weight=0.6, bonus=2.5, penalty=8.0):
        """Let the tracker use appearance when it matches boxes to tracks (look_cost) and
        when it gives a newly confirmed track an old person's id (same_look). Boxes then
        need their vector as det["vec"]."""
        self.look_w, self.look_lo, self.look_hi = weight, bonus, penalty
        self.tracker = tracker
        tracker.look_cost = self.look_cost
        tracker.same_look = self.same_look

    def _model(self, tid):
        """Vectors standing for track tid: its identity's gallery, else its own recent ones."""
        pid = self.bind.get(tid)
        if pid is not None and self.ids[pid].n >= 3:
            return self.ids[pid].G()
        lk = self.looks.get(tid)
        if lk is not None and len(lk.buf) >= 2:
            if lk._V is None:
                lk._V = (np.asarray([b[1] for b in lk.buf]),
                         np.asarray([b[2] for b in lk.buf], float) + 1e-3)
            return lk._V[0]
        return None

    def look_cost(self, tr, d):
        v = d.get("vec")
        if v is None:
            return 0.0
        G = self._model(tr.id)
        if G is None:
            return 0.0
        S = G @ v
        k = self._k(len(S))
        sim = float(np.sort(S)[-k:].mean())
        return self.look_w * float(np.clip((self.app_mid - sim) / self.app_scale, -self.look_lo, self.look_hi))

    def same_look(self, ta, tb):
        A, B = self._model(ta.id), self._model(tb.id)
        if A is None or B is None:
            return None
        S = A @ B.T
        k = self._k(S.shape[1])
        sim = float(np.sort(S, 1)[:, -k:].mean())
        return float(np.clip((sim - self.app_mid) / self.app_scale, -6, 6))

    # -- scoring --------------------------------------------------------------------------
    def app_sim(self, lk, ident):
        """Quality-weighted mean over the track's recent vectors of the mean of their topk
        similarities to the identity's gallery; None without data."""
        if lk is None or not lk.buf or not ident.gallery:
            return None
        key = (id(lk), ident.pid)
        c = self._sim_cache.get(key)
        if c is not None and c[0] == lk.ver and c[1] == ident.ver:
            return c[2]
        if lk._V is None:
            lk._V = (np.asarray([b[1] for b in lk.buf]),
                     np.asarray([b[2] for b in lk.buf], float) + 1e-3)
        V, w = lk._V
        S = V @ ident.G().T
        k = self._k(S.shape[1])
        top = np.sort(S, 1)[:, -k:].mean(1)
        sim = float((top * w).sum() / w.sum())
        if len(self._sim_cache) > 5000:
            self._sim_cache.clear()
        self._sim_cache[key] = (lk.ver, ident.ver, sim)
        return sim

    def sample_sim(self, v, ident):
        """One vector against an identity's gallery: mean of its topk similarities."""
        if not ident.gallery:
            return None
        return self._topk(v, ident.G())

    def app_llr(self, lk, ident):
        """Appearance evidence that track lk is ident: the per-crop log-likelihood ratio of
        the track's recent crops (their mean similarity to the gallery, logistic around
        app_mid), times how much several crops say more than one: 0.6 per crop up to
        app_full crops (crops of one track are far from independent, so not more)."""
        s = self.app_sim(lk, ident)
        if s is None:
            return 0.0, None
        w = 0.6 * min(len(lk.buf), self.app_full)
        return float(np.clip((s - self.app_mid) / self.app_scale, -6, 6)) * w, s

    def pos_llr(self, t, p, ident):
        """Where they were vs where the track is: a Gaussian around the last bearing that
        widens with time unseen (faster for someone who was walking), mixed with a share
        `moved` of "could be anywhere now", against anywhere around the deck. So place can
        say a lot for someone who just sat there, but never so much against (floor
        log(moved)) that a clear appearance match can't override it."""
        if ident.deg is None:
            return 0.0
        age = t - (ident.t_deg if ident.t_deg is not None else ident.born)
        drift = self.drift + self.drift_rate * ident.rate
        sig = math.sqrt(self.pos_sigma ** 2 + (p.get("sigma") or 0) ** 2 + (drift * age) ** 2)
        sig = min(self.max_pos_sigma, sig)
        d = wrap180(p["deg"] - ident.deg)
        dens = 360.0 / (math.sqrt(2 * math.pi) * sig) * math.exp(-0.5 * (d / sig) ** 2)
        return float(min(3.0, math.log((1 - self.moved) * dens + self.moved)))

    def score(self, t, p, ident):
        """Log-likelihood ratio that track p is identity ident (vs someone else / new)."""
        a, _ = self.app_llr(self.looks.get(p["id"]), ident)
        return a + self.pos_llr(t, p, ident)

    # -- assignment -----------------------------------------------------------------------
    @staticmethod
    def _fresh_seen(p):
        return p["kind"] == "seen" and p.get("seen_age") is not None and p["seen_age"] <= 0.15

    def _stale(self, p):
        """0..1, how far a track's hold on its identity has faded: 0 while the camera sees it
        or the mics hear it, growing with the time since it was last seen (stale_rate per s)
        otherwise. Its stick bonus fades with it."""
        if p["kind"] == "heard" or p.get("talking") or self._fresh_seen(p):
            return 0.0
        age = p.get("seen_age")
        return 0.0 if age is None else min(1.0, self.stale_rate * age)

    def _reclaim(self, t, live):
        """A track the camera sees now that clearly looks like someone whose identity is held
        by a track it doesn't see (remembered, not heard): the person was found again under
        a new track id, so the old track is a leftover. It lets go, so the assignment can give
        the identity to the track that sees them, and the tracker folds it in (_ghost)."""
        byid = {p["id"]: p for p in live}
        for p in live:
            if not self._fresh_seen(p):
                continue
            lk = self.looks.get(p["id"])
            if lk is None or len(lk.buf) < 2:
                continue
            mine = self.bind.get(p["id"])
            best, ba = None, self.ghost_llr
            for ident in self.ids.values():
                if ident.n < 5 or ident.track is None or ident.track == p["id"]:
                    continue
                if (p["id"], ident.pid) in self.block:
                    continue
                q = byid.get(ident.track)
                if q is None or self._fresh_seen(q) or q["kind"] == "heard" or q.get("talking"):
                    continue
                a, _ = self.app_llr(lk, ident)
                if a > ba:
                    best, ba = ident, a
            if best is None:
                continue
            if mine is not None and mine in self.ids:
                am, _ = self.app_llr(lk, self.ids[mine])
                if am >= ba:
                    continue              # it looks even more like its own identity
            old = best.track
            self.bind.pop(old, None)
            best.track = None
            self.block[(old, best.pid)] = t + 3.0     # and doesn't take it straight back
            self.events.append((t, f"#{p['id']} looks like {best.label}, whose track #{old} is out of sight"))

    def _assign(self, t, live, idents):
        nI = len(idents)
        S = np.full((len(live), nI + len(live)), -np.inf)
        seen_tid = {p["id"] for p in live if self._fresh_seen(p)}
        stale = {p["id"]: self._stale(p) for p in live}
        for i, p in enumerate(live):
            tid = p["id"]
            for j, ident in enumerate(idents):
                other = ident.track
                if other is not None and other != tid and other in seen_tid and tid in seen_tid:
                    continue                     # both in the picture now: two people
                if (tid, ident.pid) in self.block:
                    continue                     # just found not to be them
                s = self.score(t, p, ident)
                if other == tid:
                    s += self.stick * (1.0 - stale[tid])
                S[i, j] = s
            S[i, nI + i] = self.new_score        # nobody known (new, or not sure yet)
        cost = np.where(np.isfinite(S), -S, np.inf)
        pairs = assign(cost + 50.0, 1e5)          # all costs positive for the gate
        newbind = {}
        for i, j in pairs:
            p = live[i]
            if j < nI:
                newbind[p["id"]] = (idents[j], S[i, j])
            else:
                newbind[p["id"]] = (None, S[i, j])
        for i, p in enumerate(live):
            tid = p["id"]
            ident, s = newbind.get(tid, (None, None))
            old = self.bind.get(tid)
            lk = self.looks.get(tid)
            if old is None and p["kind"] == "seen":
                self._unbound_seen.setdefault(tid, t)
            else:
                self._unbound_seen.pop(tid, None)
            if ident is None:
                if old is None and p["kind"] == "seen" and self._ready_new(t, tid, lk):
                    ident = self._create(t, p, lk)
                elif old is not None:
                    # lost its identity (another track took it, or it doesn't look like them
                    # any more): unbound; a new identity only after min_new fresh samples
                    del self.bind[tid]
                    if self.ids[old].track == tid:
                        self.ids[old].track = None
                    if lk is not None:
                        lk.free = 0
                    self.events.append((t, f"track #{tid} is no longer {self.ids[old].label}"))
                    continue
                else:
                    continue
            if old != ident.pid:
                if old is not None and self.ids.get(old) is not None and self.ids[old].track == tid:
                    self.ids[old].track = None
                prev = ident.track if ident.track is not None and ident.track != tid else ident.last_track
                if ident.track is not None and ident.track != tid:
                    self.bind.pop(ident.track, None)
                if prev is not None and prev != tid and prev not in self.bind and prev in self._live_now:
                    self._ghost(t, prev, tid, p, lk, ident, live)
                a, sim = self.app_llr(lk, ident)
                if ident.how != "new" or ident.born != t:
                    ident.how = "look" if sim is not None and a > 1.0 else "place"
                self.events.append((t, f"track #{tid} is {ident.label}"
                                    + (f" (was {self.ids[old].label})" if old in self.ids else "")
                                    + f" by {ident.how}"))
            self.bind[tid] = ident.pid
            ident.track = tid
            ident.last_track = tid
            self._learn(t, ident, lk, S[i], idents, i)

    def _ghost(self, t, prev, tid, p, lk, ident, live):
        """ident moved from track prev to track tid, which the camera sees now and which
        clearly looks like them: prev, if not seen now, was a stale duplicate of the same
        person (a remembered track, or a voice heard before they were found again). The
        tracker drops it; its lines resolve to tid."""
        if not self._fresh_seen(p):
            return
        a, _ = self.app_llr(lk, ident)
        if a < self.ghost_llr:
            return
        q = next((x for x in live if x["id"] == prev), None)
        if q is not None and self._fresh_seen(q):
            return
        self.track_alias[prev] = tid
        self.looks.pop(prev, None)
        self._last_pos.pop(prev, None)
        if self.tracker is not None and hasattr(self.tracker, "absorb"):
            self.tracker.absorb(prev, tid, t, f"{ident.label} found again")
        self.events.append((t, f"track #{prev} was a leftover of {ident.label}: now #{tid}"))

    def _switched(self, t, tid, ident, lk):
        """Track tid's last crops don't look like ident: the tracker slid it onto someone
        else. Unbind it now, rule the pair out for a while, take back what the gallery learned
        from it lately that doesn't fit the rest, and put ident's place back where their look
        last confirmed them."""
        self.events.append((t, f"track #{tid} doesn't look like {ident.label} any more"))
        keep = list(lk.buf)[-3:]
        lk.buf.clear()
        lk.buf.extend(keep)
        # its older looks were someone else: not "same person" for Calib
        lk.hist = collections.deque([h for h in lk.hist if h[0] >= keep[0][0]], maxlen=lk.hist.maxlen)
        lk.ver += 1
        lk._V = None
        lk.free = 0
        self.bind.pop(tid, None)
        if ident.track == tid:
            ident.track = None
        self.block[(tid, ident.pid)] = t + 8.0
        recent = [i for i, (st, sti) in enumerate(ident.src) if st == tid and t - sti < 20.0]
        if recent and len(ident.gallery) > len(recent):
            rest = np.asarray([v for i, v in enumerate(ident.gallery) if i not in set(recent)])
            drop = {i for i in recent if self._topk(ident.gallery[i], rest) < self.learn_sim}
            if drop:
                self._remove(ident, drop)
                self.events.append((t, f"{ident.label}: {len(drop)} crops of someone else taken out"))
        if ident.anchor is not None:
            ident.deg, ident.t_deg = ident.anchor

    def _learn(self, t, ident, lk, row, idents, i):
        """Add the track's new vectors to the identity's gallery when the binding is clear:
        its look confirms it (not only its place), nobody else comes close, and each crop
        on its own looks like them."""
        if lk is None:
            return
        fresh = [b for b in lk.buf if not b[3]]
        if not fresh:
            return
        if ident.n >= 5:
            a, _ = self.app_llr(lk, ident)
            if a < 1.0:
                return                            # bound by place, or unsure: don't teach it
        j = next((k for k, x in enumerate(idents) if x is ident), None)
        if j is not None:
            mine = row[j]
            others = [row[k] for k in range(len(idents)) if k != j and np.isfinite(row[k])]
            if ident.n >= 5 and others and mine - max(others) < self.learn_margin:
                return                            # not sure enough: don't teach it
        for b in fresh:
            b[3] = True
            if ident.n >= 5 and self.sample_sim(b[1], ident) < self.learn_sim:
                continue                          # doesn't look like them: someone else's box
            self._add(ident, b[1], lk.tid, t)
            ident.t_seen = t

    def _add(self, ident, v, tid=None, t=None):
        ident.n += 1
        ident.ver += 1
        ident._G = None
        while len(ident.src) < len(ident.gallery):
            ident.src.append((None, None))
        if len(ident.gallery) < self.gallery_max:
            ident.gallery.append(v)
            ident.src.append((tid, t))
            return
        G = np.asarray(ident.gallery)
        k = int(np.argmax(G @ v))                 # replace the most similar: keeps it diverse
        ident.gallery[k] = v
        ident.src[k] = (tid, t)

    def _remove(self, ident, idx):
        while len(ident.src) < len(ident.gallery):
            ident.src.append((None, None))
        ident.gallery = [v for i, v in enumerate(ident.gallery) if i not in idx]
        ident.src = [x for i, x in enumerate(ident.src) if i not in idx]
        ident.ver += 1
        ident._G = None

    def _clean(self, t):
        """Each gallery keeps what fits itself: a vector whose best matches among the others
        (a fifth of them) are below switch_sim is someone else's crop that got in."""
        for ident in self.ids.values():
            n = len(ident.gallery)
            if n < 12:
                continue
            G = ident.G()
            S = G @ G.T
            np.fill_diagonal(S, -1.0)
            k = self._k(n - 1)
            fit = np.sort(S, 1)[:, -k:].mean(1)
            drop = set(np.nonzero(fit < self.switch_sim)[0].tolist())
            if drop and len(drop) < n / 2:
                self._remove(ident, drop)
                self.events.append((t, f"{ident.label}: {len(drop)} stray crops taken out"))

    def _ready_new(self, t, tid, lk):
        """May unbound track tid (seen now, matching nobody known) become a new identity?
        With min_new consistent crops, yes. Without them, once the camera has seen it for
        new_blind_s: someone the camera keeps seeing at the picture's edge or behind another
        person never gives a crop good enough to learn from, and would otherwise stay
        nameless however long they sit there (seen on the deck, 2026-12-06). It starts by
        place, learns its look from its first good crops, and a duplicate of someone known
        is merged once both look alike (_merge). Crops that don't agree with each other (a
        track that slid between people) hold it 3x as long."""
        free = lk.free if lk else 0
        if free >= self.min_new and self._consistent(lk):
            return True
        since = self._unbound_seen.get(tid)
        if since is None or self.new_blind_s is None:
            return False
        waited = t - since
        return waited >= (self.new_blind_s if free < self.min_new else 3 * self.new_blind_s)

    def _consistent(self, lk):
        """The track's newest min_new vectors look like one person (not a track that slid
        from one person to another): mean pairwise similarity at least learn_sim."""
        if lk is None or self.min_new < 2:
            return True
        V = np.asarray([b[1] for b in list(lk.buf)[-int(self.min_new):]])
        S = V @ V.T
        n = len(V)
        return n >= 2 and (S.sum() - n) / (n * (n - 1)) >= self.learn_sim

    def _create(self, t, p, lk):
        ident = Identity(self.next_pid, t)
        self.next_pid += 1
        ident.deg, ident.t_deg, ident.how = p["deg"], t, "new"
        self.ids[ident.pid] = ident
        self._unbound_seen.pop(p["id"], None)
        blind = (lk.free if lk else 0) < max(1, self.min_new)
        self.events.append((t, f"new person {ident.label} at {p['deg']:.0f} deg"
                            + (" (no clear look yet)" if blind else "")))
        return ident

    def gallery_sim(self, a, b):
        """How alike two identities look: each one's gallery vectors against the other's
        (mean of top-k), both ways, averaged. The same statistic Calib measures."""
        A, B = a.G(), b.G()
        if A is None or B is None:
            return None
        S = A @ B.T
        k1, k2 = self._k(S.shape[1]), self._k(S.shape[0])
        return 0.5 * (float(np.sort(S, 1)[:, -k1:].mean()) + float(np.sort(S, 0)[-k2:, :].mean()))

    def _merge(self, t):
        ids = sorted(self.ids.values(), key=lambda x: x.pid)
        for a in ids:
            for b in ids:
                if b.pid <= a.pid or (a.pid, b.pid) in self.together or a.n < 5 or b.n < 5:
                    continue
                live = self._live_now
                if a.track is not None and b.track is not None and a.track in live and b.track in live \
                        and self._fresh_seen(live[a.track]) and self._fresh_seen(live[b.track]):
                    continue                      # both in the picture right now: two people
                s = self.gallery_sim(a, b)
                if s is None or s < self.merge_sim:
                    continue
                self._join(t, b, a)
                return                            # one per round; ids changed

    def _join(self, t, b, a):
        """Identity b is a: b's samples and binding go to a, b becomes an alias."""
        for k, v in enumerate(b.gallery):
            st = b.src[k] if k < len(b.src) else (None, None)
            self._add(a, v, *st)
        a.talk_s += b.talk_s
        a.name = a.name or b.name
        if b.track is not None:
            keep_b = a.track is None or (b.track in self._live_now and self._fresh_seen(self._live_now[b.track]))
            if keep_b:
                if a.track is not None:
                    self.bind.pop(a.track, None)
                self.bind[b.track] = a.pid
                a.track = b.track
                a.deg, a.t_deg = b.deg, b.t_deg
            else:
                self.bind.pop(b.track, None)
        self.alias[b.pid] = a.pid
        for k, v in list(self.alias.items()):
            if v == b.pid:
                self.alias[k] = a.pid
        self.together = {(min(self.resolve(x), self.resolve(y)), max(self.resolve(x), self.resolve(y)))
                         for x, y in self.together}
        del self.ids[b.pid]
        self.events.append((t, f"{b.label} is {a.label}: merged"))

    def _forget(self, t):
        if self.min_new > 0:                      # made, then never learned anything: a mistake
            for x in [x for x in self.ids.values() if x.track is None and x.n == 0 and not x.name]:
                del self.ids[x.pid]
        if len(self.ids) <= self.max_ids:
            stale = [x for x in self.ids.values() if x.track is None
                     and t - (x.t_deg or x.born) > self.forget_s]
        else:                                     # too many: the least seen go first
            stale = sorted((x for x in self.ids.values() if x.track is None),
                           key=lambda x: (x.n, x.t_deg or x.born))[:len(self.ids) - self.max_ids]
        for x in stale:
            del self.ids[x.pid]

    # -- output ---------------------------------------------------------------------------
    def resolve(self, pid):
        while pid in self.alias:
            pid = self.alias[pid]
        return pid

    def who(self, tid):
        """pid bound to track tid (or to the track it merged into), or None."""
        for _ in range(10):
            if tid in self.bind or tid not in self.track_alias:
                break
            tid = self.track_alias[tid]
        return self.bind.get(tid)

    def label(self, pid):
        pid = self.resolve(pid)
        ident = self.ids.get(pid)
        return ident.label if ident else (None if pid is None else f"P{pid}")

    def set_name(self, pid, name):
        ident = self.ids.get(self.resolve(pid))
        if ident is None:
            return False
        ident.name = (name or "").strip()[:40] or None
        return True

    def separation(self):
        """Pairwise look similarity of the identities (gallery_sim) and the calibration, for
        the page: is appearance telling these people apart?"""
        ids = sorted(self.ids.values(), key=lambda x: x.pid)
        pairs = []
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                s = self.gallery_sim(a, b)
                if s is not None:
                    pairs.append({"a": a.pid, "b": b.pid, "sim": round(s, 3),
                                  "llr": round(float(np.clip((s - self.app_mid) / self.app_scale, -9, 9)), 1)})
        return {"calib": self.calib.summary(), "pairs": pairs}

    def snapshot(self, t):
        return [{"pid": x.pid, "label": x.label, "deg": None if x.deg is None else round(x.deg, 1),
                 "age": None if x.t_deg is None else round(t - x.t_deg, 1),
                 "track": x.track, "how": x.how, "samples": x.n, "talk_s": round(x.talk_s, 1)}
                for x in sorted(self.ids.values(), key=lambda x: x.pid)]


def selftest():
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import appearance as A

    ok = True

    def check(name, cond):
        nonlocal ok
        print(("ok    " if cond else "FAIL  ") + name)
        ok &= bool(cond)

    rng = np.random.default_rng(3)
    emb = A.ColorEmbedder()
    looks = {"red": A.Look(rng, shirt=0), "blue": A.Look(rng, shirt=1), "white": A.Look(rng, shirt=2),
             "green": A.Look(rng, shirt=4)}

    def vec(name, deg):
        lt, gain = A.lighting(rng, deg, deg)
        img = looks[name].render(160, 70, rng, light=lt)
        return emb.embed(img, [(0, 0, 70, 160)], gain=gain)[0]

    bk = IdentityBook()
    t = 0.0
    # red at 270 (track 1), blue at 300 (track 2), both seen
    for _ in range(10):
        bk.observe(t, 1, vec("red", 270))
        bk.observe(t, 2, vec("blue", 300))
        b = bk.update(t, [{"id": 1, "deg": 270, "kind": "seen", "sigma": 2},
                          {"id": 2, "deg": 300, "kind": "seen", "sigma": 2}])
        t += 0.2
    check("two people, two identities", len(bk.ids) == 2 and b[1] != b[2])
    red, blue = b[1], b[2]
    # both tracks lost (the deck spun away, the tracker forgot them). They swap seats.
    # New tracks 7 (now red, at 300) and 8 (now blue, at 270): place says the opposite.
    t += 90.0
    for _ in range(8):
        bk.observe(t, 7, vec("red", 300))
        bk.observe(t, 8, vec("blue", 270))
        b = bk.update(t, [{"id": 7, "deg": 300, "kind": "seen", "sigma": 2},
                          {"id": 8, "deg": 270, "kind": "seen", "sigma": 2}])
        t += 0.2
    check("after swapping seats, appearance wins over place", b.get(7) == red and b.get(8) == blue)
    # a voice behind the deck where nobody was: no identity by place
    b = bk.update(t, [{"id": 7, "deg": 300, "kind": "seen", "sigma": 2},
                      {"id": 8, "deg": 270, "kind": "seen", "sigma": 2},
                      {"id": 9, "deg": 90, "kind": "heard", "sigma": 6}])
    check("an unknown voice behind stays unknown", b.get(9) is None)
    # blue's track is dropped; blue talks from where they sat (heard only): bound by place
    t += 5
    b = bk.update(t, [{"id": 7, "deg": 300, "kind": "seen", "sigma": 2},
                      {"id": 10, "deg": 272, "kind": "heard", "sigma": 6}])
    check("a voice where someone sat a moment ago is them", b.get(10) == blue)
    # a third person
    for _ in range(6):
        bk.observe(t, 11, vec("white", 200))
        b = bk.update(t, [{"id": 7, "deg": 300, "kind": "seen", "sigma": 2},
                          {"id": 11, "deg": 200, "kind": "seen", "sigma": 2}])
        t += 0.2
    check("a new person gets a new identity", b.get(11) not in (None, red, blue) and len(bk.ids) == 3)
    # someone at the picture's edge: seen all along, never a crop good enough to learn from
    n0 = len(bk.ids)
    got = None
    for k in range(15):
        b = bk.update(t, [{"id": 7, "deg": 300, "kind": "seen", "sigma": 2, "seen_age": 0.0},
                          {"id": 11, "deg": 200, "kind": "seen", "sigma": 2, "seen_age": 0.0},
                          {"id": 12, "deg": 140, "kind": "seen", "sigma": 2, "seen_age": 0.0}])
        if got is None and b.get(12) is not None:
            got = round(k * 0.2, 1)
        t += 0.2
    check(f"someone seen without a usable crop gets an identity after {bk.new_blind_s} s (after {got} s)",
          got is not None and bk.new_blind_s - 0.01 <= got <= bk.new_blind_s + 0.4
          and b.get(12) not in (red, blue, b.get(11)) and len(bk.ids) == n0 + 1)
    for _ in range(4):                    # their first good crops teach it their look
        bk.observe(t, 12, vec("green", 140))
        b = bk.update(t, [{"id": 7, "deg": 300, "kind": "seen", "sigma": 2},
                          {"id": 11, "deg": 200, "kind": "seen", "sigma": 2},
                          {"id": 12, "deg": 140, "kind": "seen", "sigma": 2}])
        t += 0.2
    check(f"it learns its look from the first good crops ({bk.ids[b[12]].n} learned)", bk.ids[b[12]].n >= 3)
    # a duplicate identity of red, made early by mistake, gets merged
    bk2 = IdentityBook()
    t = 0.0
    for _ in range(8):
        bk2.observe(t, 1, vec("red", 270))
        bk2.update(t, [{"id": 1, "deg": 270, "kind": "seen", "sigma": 2}])
        t += 0.2
    d = bk2.ids[bk2.bind[1]]
    dup = Identity(99, t)
    dup.gallery = [vec("red", 100) for _ in range(6)]
    dup.n = 6
    dup.deg, dup.t_deg = 100.0, t
    bk2.ids[99] = dup
    bk2.update(t + 3, [{"id": 1, "deg": 270, "kind": "seen", "sigma": 2}])
    check("a duplicate that looks the same is merged", 99 not in bk2.ids and bk2.resolve(99) == d.pid)
    print("all ok" if ok else "FAILED")
    return ok


if __name__ == "__main__":
    import sys
    sys.exit(0 if selftest() else 1)
