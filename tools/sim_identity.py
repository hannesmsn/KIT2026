#!/usr/bin/env python3
"""Who said what, simulated: person tracking + appearance identities + transcript attribution.

Builds on tools/sim_people.py's scenes (people around the deck, a conversation, the deck
following the speaker or spinning, camera boxes and sound peaks). On top of that:

  appearance  every person gets clothes (appearance.Look). Each camera box good enough to
              learn from (appearance.quality) is rendered as a crop at its real size in the
              detector's 640x640 picture, lit by where the person is in the room (a warm
              window on one side) and by the frame's auto exposure, then white-balanced as
              the grey world over the frame would, and run through the real ColorEmbedder.
              False boxes give crops of background.
  speech      each conversation turn becomes a Whisper final 0.8-2.5 s after it ends, with
              t_start/t_end and, 85 % of the time, the bearing its deck stream was steered at
              (speaker's bearing + their DOA bias + 4 deg noise, in the deck's frame then).

Three ways of naming the person, on the same inputs:
  track       person_tracker ids only (what the tracker alone gives)
  place       identity.IdentityBook without appearance (position memory only)
  look        IdentityBook with appearance + position (this work)

Scores, per scenario (mean over seeds):
  said        share of sentences given to the right person in the final transcript (lines
              are re-resolved later, e.g. a voice behind the deck once it is seen). Each
              person counts under one label only: labels and people are paired one-to-one
              by the frames they shared (as diarisation is scored), so splitting a person
              into several labels costs as much as giving their words to someone else
  live        the same, as decided when the sentence arrived
  unknown     share of sentences with no person
  ids/person  different labels each person had while tracked (1.0 = one name all along)
  pure        share of a label's frames that were its majority person (1.0 = never swapped)

These are simulated sensors and
rendered crops, not YOLO on real people: compare methods, not absolute numbers.

    python tools/sim_identity.py                       all scenarios, 4 seeds
    python tools/sim_identity.py --scenario table --deck spin
    python tools/sim_identity.py --twins               two people in the same shirt colour
    python tools/sim_identity.py --scenario party --log   identity decisions of seed 0
"""
import argparse
import collections
import math
import os
import sys

import numpy as np

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
sys.path.insert(0, os.path.join(here, "..", "software", "tracking"))
import sim_people as SP          # noqa: E402
import person_tracker as PT      # noqa: E402
import appearance as A           # noqa: E402
import identity as ID            # noqa: E402
import conversation as CV        # noqa: E402

FRAME, IMG = (1640, 1232), (640, 640)
VARIANTS = ("track", "place", "look")
SCENARIOS = ["meeting"] + SP.SCENARIOS


class Shifter(SP.Person):
    """Seated, swaying around their seat; at each (t, deg, dist) in moves they stand up,
    walk slowly (speed m/s) to the new seat and sit down again. Gone between leave and back."""

    def __init__(self, pid, deg, dist, rng, moves=(), speed=0.3, leave=math.inf, back=math.inf):
        super().__init__(pid, deg, dist, rng, mode="sit")
        self.moves, self.walk_speed = list(moves), speed
        self.gone = (leave, back)
        self.sit_z = (self.z_top, self.z_bot)

    def present(self, t):
        return not (self.gone[0] <= t < self.gone[1])

    def step(self, t, dt):
        while self.moves and t >= self.moves[0][0]:
            _, deg, dist = self.moves.pop(0)
            a = math.radians(deg)
            self.home = np.array([dist * math.cos(a), dist * math.sin(a)])
        d = self.home - self.pos
        n = float(np.hypot(*d))
        if n > 0.15:                              # walking to the new seat, standing
            self.z_top, self.z_bot = 0.95, -0.75
            self.mode = "walk"
            self.pos += d / n * min(n, self.walk_speed * dt)
            r = float(np.hypot(*self.pos))
            if r < 0.8:
                self.pos *= 0.8 / r
        else:
            self.z_top, self.z_bot = self.sit_z
            self.mode = "sit"
            self.pos += (self.home - self.pos) * dt / 2.0 + self.rng.normal(0, 0.03, 2) * math.sqrt(dt)


def scenario(name, rng):
    """sim_people's scenes, plus "meeting": 5 seated round the deck, two of them slowly move
    to another seat, one leaves for 15 s and comes back to a different seat."""
    if name != "meeting":
        return SP.scenario(name, rng)
    T = 100.0
    seats = [270, 340, 45, 125, 200]
    people = [Shifter(i, d + rng.uniform(-10, 10), rng.uniform(1.0, 1.6), rng)
              for i, d in enumerate(seats)]
    people[1].moves = [(30.0, 15.0, 1.3)]                  # shifts 35 deg along the table
    people[1].walk_speed = 0.25
    people[3].moves = [(55.0, 165.0, 1.5)]                 # walks over to another place
    people[4].gone = (62.0, 77.0)                          # out of the room, back elsewhere
    people[4].moves = [(70.0, 235.0, 1.4)]
    segs = SP.conversation(rng, people, T)
    return people, segs, [], "follow", T


class TrackBook:
    """Stand-in 'book' for the track-only variant: a track id is the identity."""

    def __init__(self):
        self.ids, self.alias = {}, {}

    def who(self, tid):
        return tid

    def resolve(self, pid):
        return pid

    def label(self, pid):
        return f"#{pid}"


def make_looks(people, rng, twins):
    pal = list(rng.permutation(len(A.SHIRT)))
    looks = {}
    for k, p in enumerate(people):
        shirt = pal[k % len(pal)]
        if twins and k == 1:
            shirt = pal[0]               # the second person dresses like the first
        looks[p.pid] = A.Look(rng, shirt=int(shirt))
    return looks


def run(name, seed, deck_mode=None, twins=False, log=False, book_kw=None, look_tracker=True,
        emb=None, deck_err=(0.0, 0.0)):
    """deck_err: (lag s, noise deg) of the deck angle the tracker gets (the camera sees the
    true one): the servo's angle reaches the receiver late, frame times are a little off."""
    rng = np.random.default_rng(seed)
    people, segs, noise, mode, T = scenario(name, rng)
    arng = np.random.default_rng(seed + 1000)       # appearance has its own stream
    looks = make_looks(people, arng, twins)
    cam = SP.SO.CameraModel(None, 4 / 3)
    hz = float(cam.project(cam.centre + np.array([0.0, -10.0, 0.0]))[1])
    edge = cam.rays(np.array([0.0, 1.0]), np.array([hz, hz]))
    fov = [float(np.degrees(np.arctan2(e[1], e[0])) % 360) for e in edge]
    tk = PT.PersonTracker(fov=fov)
    deck = SP.Deck(deck_mode or mode)
    emb = emb or A.ColorEmbedder()
    books = {"track": TrackBook(), "place": ID.IdentityBook(**dict(book_kw or {}, min_new=0)),
             "look": ID.IdentityBook(**dict({"prior": emb.prior}, **(book_kw or {})))}
    shown = []                                   # (variant, label, true pid) per person in view
    convs = {k: CV.Conversation(b) for k, b in books.items()}
    if look_tracker:
        books["look"].attach(tk)
    score = SP.Score()
    known = set()
    # label co-occurrence with true people, per variant
    co = {k: collections.defaultdict(collections.Counter) for k in VARIANTS}
    labels_of = {k: collections.defaultdict(set) for k in VARIANTS}
    # sentences: (time it arrives, event, true pid)
    utts = []
    for k, (t0, t1, pid) in enumerate(sorted(segs)):
        utts.append([t1 + rng.uniform(0.8, 2.5), t0, t1, pid, k])
    utts.sort()
    live = {k: {} for k in VARIANTS}             # utt -> pid as decided on arrival
    theta_hist = []                              # (t, deck angle)

    def deck_at(t_ns):
        t = t_ns / 1e9 - deck_err[0]
        for tt, th in reversed(theta_hist):
            if tt <= t:
                return th
        return theta_hist[0][1] if theta_hist else 0.0

    ph = rng.uniform(0, 2 * math.pi, 2)

    def told(t):
        """The deck angle as the receiver knows it: deck_err[0] s late, plus a slowly drifting
        offset of about deck_err[1] deg (backlash, the frame times a little off; the encoder
        angle itself is smooth, so no jitter from one reading to the next)."""
        off = deck_err[1] * (math.sin(2 * math.pi * t / 3.7 + ph[0]) + 0.5 * math.sin(2 * math.pi * t / 1.3 + ph[1]))
        return (deck_at(int(t * 1e9)) + off) % 360.0

    t, next_cam, next_ring, ui, ev_done = 0.0, 0.0, 0.0, 0, 0
    prev_theta = deck.theta
    while t < T:
        for p in people:
            p.step(t, SP.STEP)
        sp = tk.speaker(t)
        deck.step(SP.STEP, None if sp is None else sp.deg)
        theta_hist.append((t, deck.theta))
        if len(theta_hist) > 4000:
            del theta_hist[:1000]
        turning = abs(deck.omega) > 20
        changed = False
        if t >= next_ring:
            next_ring += SP.RING_DT
            peaks, audible = SP.ring_frame(people, segs, noise, t, deck.theta, rng, turning)
            known |= audible
            tk.sound(t, told(t), peaks)
            changed = True
        if t >= next_cam:
            next_cam += SP.CAM_DT
            dets, visible = SP.camera_frame(people, t, deck.theta, cam, rng)
            known |= {d["pid"] for d in dets if d["pid"] is not None}
            persons = PT.boxes_to_people(dets, cam)
            # appearance of the good boxes (before the tracker, which may use it)
            th_cam = told(t)
            rate = PT.wrap180(th_cam - prev_theta) / SP.CAM_DT
            prev_theta = th_cam
            q = A.quality(dets, FRAME, IMG, rate)
            view = (deck.theta + SP.CAM_YAW) % 360.0
            expo = math.exp(arng.normal(0, 0.15))
            gain = (1.0 / (A.room_light(view) * expo) * np.exp(arng.normal(0, 0.04, 3))).astype(np.float32)
            for d, pp, qq in zip(dets, persons, q):
                if qq <= 0:
                    continue
                r = A.letterbox_rect(d["box"], FRAME, IMG)
                h, w = max(8, r[3] - r[1]), max(4, r[2] - r[0])
                m = max(3, int(0.35 * w))         # what is beside the box (background)
                room = (pp["deg"] + deck.theta) % 360.0
                bg = A.wall(room, h, w + 2 * m, arng, dx=0.15)
                if d["pid"] is None:
                    img = np.clip(bg + arng.normal(0, 30, bg.shape), 0, 255).astype(np.uint8)
                else:
                    per = people[d["pid"]]
                    light = A.room_light(per.deg) * expo
                    img = looks[d["pid"]].render(h, w, arng, light=light, seated=per.mode != "walk",
                                                 occl=arng.choice([0.0, 0.0, 0.0, 0.12]), bg=bg, margin=m)
                pp["vec"] = emb.embed(img, [(m, 0, m + w, h)], gain=gain)[0]
                pp["q"] = qq
            tk.camera(t, th_cam, persons)
            for pp in persons:
                if pp.get("vec") is None:
                    continue
                tr = next((x for x in tk.tracks if x.box is pp["box"] and x.seen == t), None)
                if tr is not None:
                    books["look"].observe(t, tr.id, pp["vec"], pp["q"])
            changed = True
            if t >= 2.0:
                gt = [(p.pid, p.deg) for p in people if p.present(t) and p.pid in known]
                ppl = [x for x in tk.people(t, th_cam) if x["kind"] != "sound"]
                got = score.frame(gt, [(x["id"], x["deg"]) for x in ppl], visible)
                detected = {d["pid"] for d in dets}
                for k in VARIANTS:
                    for true_pid, tid in got.items():
                        lab = books[k].who(tid)
                        lab = None if lab is None else books[k].resolve(lab)
                        if true_pid in visible and true_pid in detected:
                            shown.append((k, lab, true_pid))
                        if lab is None:
                            continue
                        co[k][lab][true_pid] += 1
                        labels_of[k][true_pid].add(lab)
                    for true_pid in visible & detected:
                        if true_pid not in got and true_pid in known:
                            shown.append((k, None, true_pid))
        if changed:
            ppl = tk.people(t, told(t))
            talk = {tr.id: tr.talk for tr in tk.tracks}
            for k in ("place", "look"):
                books[k].update(t, ppl)
            for k in VARIANTS:
                convs[k].record(t, ppl, talk)
        while ui < len(utts) and utts[ui][0] <= t:
            _, t0, t1, pid, k = utts[ui]
            ui += 1
            per = people[pid]
            ev = {"type": "final", "utt": k, "source": "tcp:5701", "text": f"sentence {k}",
                  "t_start_ns": int(t0 * 1e9), "t_end_ns": int(t1 * 1e9)}
            if rng.random() < 0.85:
                tm = 0.5 * (t0 + t1)
                ev["deg"] = (per.deg + per.bias + rng.normal(0, 4.0) - deck_at(int(tm * 1e9))) % 360.0
            for kk in VARIANTS:
                line = convs[kk].speech(ev, deck_at)
                live[kk][k] = None if line is None else convs[kk].pid(line)
        if log:
            bk = books["look"]
            for e in bk.events[ev_done:]:
                print(f"  {e[0]:6.2f} s  {e[1]}")
            ev_done = len(bk.events)
        t += SP.STEP
    # score
    out = {}
    truth = {k: pid for _, _, _, pid, k in utts}
    for kv in VARIANTS:
        # one name per person, as diarisation is scored: the one-to-one pairing of labels and
        # people that covers the most frames (a person split into several labels, or a label
        # that moved to someone else, is wrong outside its paired part)
        labs = sorted(co[kv])
        pids = sorted({p for c in co[kv].values() for p in c})
        owner = {}
        if labs and pids:
            M = np.array([[co[kv][lab][p] for p in pids] for lab in labs], float)
            for i, j in PT.assign(M.max() - M, M.max() - 0.5):
                owner[labs[i]] = pids[j]
        pure_n = sum(c.most_common(1)[0][1] for c in co[kv].values())
        pure_d = sum(sum(c.values()) for c in co[kv].values())
        n = ok = ok_live = unk = 0
        lines = {ln["utt"]: ln for ln in convs[kv].lines(10000)}
        for k, pid in truth.items():
            if pid not in known:
                continue
            n += 1
            ln = lines.get(k)
            p_final = None if ln is None else ln["pid"]
            unk += p_final is None
            ok += p_final is not None and owner.get(p_final) == pid
            pl = live[kv].get(k)
            ok_live += pl is not None and owner.get(books[kv].resolve(pl)) == pid
        ids = [len(v) for v in labels_of[kv].values()]
        sh = [owner.get(lab) == pid if lab is not None else False for k2, lab, pid in shown if k2 == kv]
        cats = collections.Counter("no name" if lab is None else "right" if owner.get(lab) == pid
                                   else "split" if lab not in owner else "someone else's"
                                   for k2, lab, pid in shown if k2 == kv)
        out.setdefault("why", {})[kv] = {k: v / max(1, len(sh)) for k, v in cats.items()}
        out[kv] = {"said": ok / n if n else float("nan"), "live": ok_live / n if n else float("nan"),
                   "shown": float(np.mean(sh)) if sh else float("nan"),
                   "unknown": unk / n if n else float("nan"),
                   "ids": float(np.mean(ids)) if ids else float("nan"),
                   "pure": pure_n / pure_d if pure_d else float("nan"), "n": n}
    out["calib"] = books["look"].calib.summary()
    out["timeline"] = shown
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--scenario", choices=SCENARIOS, action="append")
    ap.add_argument("--seeds", type=int, default=4)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--deck", choices=["follow", "fixed", "spin"], help="override the scenario's deck")
    ap.add_argument("--twins", action="store_true", help="the second person wears the first's shirt colour")
    ap.add_argument("--set", action="append", default=[], metavar="NAME=VALUE",
                    help="an IdentityBook parameter, e.g. --set stick=4 (--set auto=0: fixed thresholds)")
    ap.add_argument("--log", action="store_true", help="identity decisions (look) of the first seed")
    ap.add_argument("--tracker-look", choices=["on", "off"], default="on",
                    help="the tracker itself uses appearance to match boxes (IdentityBook.attach)")
    ap.add_argument("--embedder", default="color",
                    help="color (body proportions + background), color-fraction (the first version)")
    ap.add_argument("--deck-err", default="0.03,0.5", metavar="LAG,NOISE",
                    help="the deck angle the tracker gets is LAG s late and off by a slowly drifting NOISE deg (default 0.03,0.5)")
    a = ap.parse_args()
    kw = {k: float(v) for k, v in (x.split("=", 1) for x in a.set)}
    emb = (A.ColorEmbedder(layout="fraction", bg_sub=False) if a.embedder == "color-fraction"
           else A.ColorEmbedder())
    lag, noise = (float(x) for x in a.deck_err.split(","))
    names = a.scenario or SCENARIOS
    head = (f"{'scenario':10} {'naming':6} {'shown':>6} {'said':>6} {'live':>6} {'unknown':>8} "
            f"{'ids/person':>10} {'pure':>6} {'sentences':>9}")
    print(head)
    print("-" * len(head))
    pct = lambda v: "    -" if math.isnan(v) else f"{100 * v:4.0f}%"
    for name in names:
        rows = {k: [] for k in VARIANTS}
        cal = []
        for s in range(a.seed, a.seed + a.seeds):
            if a.log and s == a.seed:
                print(f"{name}, seed {s}:")
            r = run(name, s, a.deck, a.twins, log=a.log and s == a.seed, book_kw=kw,
                    look_tracker=a.tracker_look == "on", emb=emb, deck_err=(lag, noise))
            for k in VARIANTS:
                rows[k].append(r[k])
            cal.append(r["calib"])
        for k in VARIANTS:
            m = {c: float(np.nanmean([x[c] for x in rows[k]]))
                 for c in ("shown", "said", "live", "unknown", "ids", "pure")}
            n = sum(x["n"] for x in rows[k])
            print(f"{name:10} {k:6} {pct(m['shown']):>6} {pct(m['said']):>6} {pct(m['live']):>6} "
                  f"{pct(m['unknown']):>8} {m['ids']:10.2f} {pct(m['pure']):>6} {n:9d}")
        c = {k: float(np.mean([x[k] for x in cal])) for k in ("pos", "neg", "mid", "d")}
        print(f"{'':10} calibration: same person {c['pos']:.2f}, different {c['neg']:.2f}, "
              f"threshold {c['mid']:.2f}, d' {c['d']:.1f}")
    print("\nshown: people in the picture whose name on the page is theirs; said: sentences given to the\n"
          "right person (final transcript); live: as decided on arrival; ids/person: names per person\n"
          "(1.00 = one name all along); pure: a name stays on one person. track = tracker ids only,\n"
          "place = identities by position, look = identities by position + appearance.")


if __name__ == "__main__":
    main()
