#!/usr/bin/env python3
"""Who is who: long-lived person identities (P1, P2, ...) over person_tracker's tracks.

person_tracker.PersonTracker follows people in the room's frame by bearing. Its track ids are
short-lived where it matters: someone who walks while the camera looks elsewhere, leaves and
comes back, or crosses another person can come back with a new id or someone else's. This
layer keeps one identity per person for the whole session and binds each track to one,
from two kinds of evidence:

  appearance  what the track's recent boxes look like (appearance.py vectors) against what
              each identity looked like before (a gallery of up to gallery_max vectors,
              kept diverse: a new vector replaces the most similar old one). Similarity ->
              log-likelihood ratio, logistic around app_mid.
  place       where the identity was last seen or heard, against where the track is. The
              uncertainty grows with time unseen (drift deg/s), so after a minute place says
              little and appearance decides.

Every update, all live tracks are assigned to identities at once (Hungarian, so two tracks
can't both be P2), with a bonus (stick) for the current binding, so one bad crop doesn't
switch anybody. A track that matches nobody well enough becomes a new identity once it has
min_new appearance samples. A heard-only track (a voice behind the deck) can be bound by
place alone; when the camera turns there, appearance confirms or corrects it.

Two identities that were never seen at the same time and whose galleries look alike are
merged (the younger becomes an alias of the older), so a person split in two early on joins up.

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
        self.how = None                  # "look", "place" or "new": what bound it
        self.talk_s = 0.0                # seconds of speech attributed (conversation.py)
        self.rate = 0.0                  # how fast they move around the deck, deg/s (smoothed)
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


class TrackLook:
    def __init__(self, t):
        self.buf = collections.deque(maxlen=10)    # (t, vector, quality, learned)
        self.n = 0
        self.ver = 0                               # bumps when buf changes
        self._V = None
        self.free = 0                              # samples while not bound to anyone
        self.first = t
        self.last = t


class IdentityBook:
    def __init__(self, app_mid=0.55, app_scale=0.08, app_full=3, pos_sigma=8.0, drift=1.5,
                 drift_rate=1.0, moved=0.1, max_pos_sigma=120.0, stick=2.5, new_score=0.0, min_new=3, gallery_max=40,
                 topk=3, learn_margin=2.0, learn_sim=0.5, switch_sim=0.4, merge_sim=0.82,
                 merge_every=2.0, forget_s=1800.0, max_ids=40):
        for k, v in dict(app_mid=app_mid, app_scale=app_scale, app_full=app_full,
                         pos_sigma=pos_sigma, drift=drift, drift_rate=drift_rate, moved=moved,
                         max_pos_sigma=max_pos_sigma,
                         stick=stick, new_score=new_score, min_new=min_new,
                         gallery_max=gallery_max, topk=topk, learn_margin=learn_margin,
                         learn_sim=learn_sim, switch_sim=switch_sim, merge_sim=merge_sim, merge_every=merge_every, forget_s=forget_s,
                         max_ids=max_ids).items():
            setattr(self, k, v)
        self.ids = {}                    # pid -> Identity
        self.alias = {}                  # merged pid -> pid it joined
        self.looks = {}                  # track id -> TrackLook
        self.bind = {}                   # track id -> pid
        self.together = set()            # (pid, pid) seen at the same time: never merge
        self.track_alias = {}            # vanished track -> the track it merged into
        self._last_pos = {}              # track id -> room bearing at the last update
        self.next_pid = 1
        self.events = []                 # (t, text)
        self._last_merge = -1e9
        self._sim_cache = {}             # (tid, pid) -> (track ver, gallery ver, sim)

    # -- input ----------------------------------------------------------------------------
    def observe(self, t, tid, vec, q=1.0):
        """One appearance sample of track tid (a box the camera just matched to it)."""
        if vec is None:
            return
        lk = self.looks.get(tid)
        if lk is None:
            lk = self.looks[tid] = TrackLook(t)
        lk.buf.append([t, vec, q, False])
        lk.n += 1
        lk.ver += 1
        lk._V = None
        if tid not in self.bind:
            lk.free += 1
        lk.last = t

    def update(self, t, people):
        """people: PersonTracker.people(t): the live confirmed tracks. Binds each to an
        identity; returns {track id: pid}."""
        live = [p for p in people if p["kind"] != "sound"]
        ids_live = {p["id"] for p in live}
        for tid in list(self.looks):
            if tid not in ids_live and t - self.looks[tid].last > 2.0:
                del self.looks[tid]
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
        for p in live:                   # the track slid onto someone else: forget the old look
            pid = self.bind.get(p["id"])
            lk = self.looks.get(p["id"])
            if pid is None or lk is None or len(lk.buf) < 6 or self.ids[pid].n < 5:
                continue
            last = [self.sample_sim(b[1], self.ids[pid]) for b in list(lk.buf)[-3:]]
            if max(last) < self.switch_sim:
                keep = list(lk.buf)[-3:]
                lk.buf.clear()
                lk.buf.extend(keep)
                lk.ver += 1
                lk._V = None
                self.events.append((t, f"track #{p['id']} doesn't look like {self.ids[pid].label} any more"))
        idents = list(self.ids.values())
        if live:
            self._assign(t, live, idents)
        for p in live:                   # bound identities follow their track
            pid = self.bind.get(p["id"])
            if pid is None:
                continue
            ident = self.ids[pid]
            if p["kind"] == "seen" and ident.deg is not None and ident.t_deg is not None \
                    and 0 < t - ident.t_deg < 1.0:
                r = abs(wrap180(p["deg"] - ident.deg)) / (t - ident.t_deg)
                a = min(1.0, (t - ident.t_deg) / 3.0)
                ident.rate = (1 - a) * ident.rate + a * min(r, 60.0)
            ident.deg = p["deg"]
            if p["kind"] in ("seen", "heard") or p.get("talking"):
                ident.t_deg = t
        seen_now = sorted(self.bind[p["id"]] for p in live
                          if p["kind"] == "seen" and p["id"] in self.bind)
        for i, a in enumerate(seen_now):
            for b in seen_now[i + 1:]:
                self.together.add((a, b))
        if t - self._last_merge > self.merge_every:
            self._last_merge = t
            self._merge(t)
            self._forget(t)
        return dict(self.bind)

    # -- appearance inside the tracker ----------------------------------------------------
    def attach(self, tracker, weight=0.6, bonus=2.5, penalty=8.0):
        """Let the tracker use appearance when it matches boxes to tracks (look_cost) and
        when it gives a newly confirmed track an old person's id (same_look). Boxes then
        need their vector as det["vec"]."""
        self.look_w, self.look_lo, self.look_hi = weight, bonus, penalty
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
        k = min(self.topk, len(S))
        sim = float(np.sort(S)[-k:].mean())
        return self.look_w * float(np.clip((self.app_mid - sim) / self.app_scale, -self.look_lo, self.look_hi))

    def same_look(self, ta, tb):
        A, B = self._model(ta.id), self._model(tb.id)
        if A is None or B is None:
            return None
        S = A @ B.T
        k = min(self.topk, S.shape[1])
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
        k = min(self.topk, S.shape[1])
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
        S = ident.G() @ v
        k = min(self.topk, len(S))
        return float(np.sort(S)[-k:].mean())

    def app_llr(self, lk, ident):
        s = self.app_sim(lk, ident)
        if s is None:
            return 0.0, None
        n = min(1.0, len(lk.buf) / self.app_full)
        return float(np.clip((s - self.app_mid) / self.app_scale, -6, 6)) * n, s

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
    def _assign(self, t, live, idents):
        nI = len(idents)
        S = np.full((len(live), nI + len(live)), -np.inf)
        seen_tid = {p["id"] for p in live if p["kind"] == "seen"}
        for i, p in enumerate(live):
            tid = p["id"]
            for j, ident in enumerate(idents):
                other = ident.track
                if other is not None and other != tid and other in seen_tid and tid in seen_tid:
                    continue                     # both in the picture now: two people
                s = self.score(t, p, ident)
                if other == tid:
                    s += self.stick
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
            if ident is None:
                if old is None and (lk.free if lk else 0) >= self.min_new and p["kind"] == "seen" \
                        and self._consistent(lk):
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
                if ident.track is not None and ident.track != tid:
                    self.bind.pop(ident.track, None)
                a, sim = self.app_llr(lk, ident)
                if ident.how != "new" or ident.born != t:
                    ident.how = "look" if sim is not None and a > 1.0 else "place"
                self.events.append((t, f"track #{tid} is {ident.label}"
                                    + (f" (was {self.ids[old].label})" if old in self.ids else "")
                                    + f" by {ident.how}"))
            self.bind[tid] = ident.pid
            ident.track = tid
            self._learn(t, ident, lk, S[i], idents, i)

    def _learn(self, t, ident, lk, row, idents, i):
        """Add the track's new vectors to the identity's gallery when the binding is clear."""
        if lk is None:
            return
        fresh = [b for b in lk.buf if not b[3]]
        if not fresh:
            return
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
            self._add(ident, b[1])
            ident.t_seen = t

    def _add(self, ident, v):
        ident.n += 1
        ident.ver += 1
        ident._G = None
        if len(ident.gallery) < self.gallery_max:
            ident.gallery.append(v)
            return
        G = np.asarray(ident.gallery)
        k = int(np.argmax(G @ v))                 # replace the most similar: keeps it diverse
        ident.gallery[k] = v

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
        self.events.append((t, f"new person {ident.label} at {p['deg']:.0f} deg"))
        return ident

    def _merge(self, t):
        ids = sorted(self.ids.values(), key=lambda x: x.pid)
        means = {x.pid: x.mean() for x in ids}
        for a in ids:
            for b in ids:
                if b.pid <= a.pid or means[a.pid] is None or means[b.pid] is None:
                    continue
                if (a.pid, b.pid) in self.together or a.n < 5 or b.n < 5:
                    continue
                if a.track is not None and b.track is not None:
                    continue                      # both bound right now: two people
                if float(means[a.pid] @ means[b.pid]) < self.merge_sim:
                    continue
                self._join(t, b, a)
                return                            # one per round; ids changed

    def _join(self, t, b, a):
        """Identity b is a: b's samples and binding go to a, b becomes an alias."""
        for v in b.gallery:
            self._add(a, v)
        a.talk_s += b.talk_s
        a.name = a.name or b.name
        if b.track is not None:
            self.bind[b.track] = a.pid
            a.track = b.track
            a.deg, a.t_deg = b.deg, b.t_deg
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
    looks = {"red": A.Look(rng, shirt=0), "blue": A.Look(rng, shirt=1), "white": A.Look(rng, shirt=2)}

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
