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


def run(name, seed, deck_mode=None, twins=False, log=False, book_kw=None, look_tracker=True):
    rng = np.random.default_rng(seed)
    people, segs, noise, mode, T = SP.scenario(name, rng)
    arng = np.random.default_rng(seed + 1000)       # appearance has its own stream
    looks = make_looks(people, arng, twins)
    cam = SP.SO.CameraModel(None, 4 / 3)
    hz = float(cam.project(cam.centre + np.array([0.0, -10.0, 0.0]))[1])
    edge = cam.rays(np.array([0.0, 1.0]), np.array([hz, hz]))
    fov = [float(np.degrees(np.arctan2(e[1], e[0])) % 360) for e in edge]
    tk = PT.PersonTracker(fov=fov)
    deck = SP.Deck(deck_mode or mode)
    emb = A.ColorEmbedder()
    books = {"track": TrackBook(), "place": ID.IdentityBook(**dict(book_kw or {}, min_new=0)),
             "look": ID.IdentityBook(**(book_kw or {}))}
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
        t = t_ns / 1e9
        for tt, th in reversed(theta_hist):
            if tt <= t:
                return th
        return theta_hist[0][1] if theta_hist else 0.0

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
            tk.sound(t, deck.theta, peaks)
            changed = True
        if t >= next_cam:
            next_cam += SP.CAM_DT
            dets, visible = SP.camera_frame(people, t, deck.theta, cam, rng)
            known |= {d["pid"] for d in dets if d["pid"] is not None}
            persons = PT.boxes_to_people(dets, cam)
            # appearance of the good boxes (before the tracker, which may use it)
            rate = PT.wrap180(deck.theta - prev_theta) / SP.CAM_DT
            prev_theta = deck.theta
            q = A.quality(dets, FRAME, IMG, rate)
            view = (deck.theta + SP.CAM_YAW) % 360.0
            expo = math.exp(arng.normal(0, 0.15))
            gain = (1.0 / (A.room_light(view) * expo) * np.exp(arng.normal(0, 0.04, 3))).astype(np.float32)
            bg = arng.uniform(70, 190, 3)
            for d, pp, qq in zip(dets, persons, q):
                if qq <= 0:
                    continue
                r = A.letterbox_rect(d["box"], FRAME, IMG)
                h, w = r[3] - r[1], r[2] - r[0]
                if d["pid"] is None:
                    img = arng.uniform(40, 220, (max(8, h), max(4, w), 3)).astype(np.uint8)
                else:
                    per = people[d["pid"]]
                    light = A.room_light(per.deg) * expo
                    img = looks[d["pid"]].render(h, w, arng, light=light, seated=per.mode != "walk",
                                                 occl=arng.choice([0.0, 0.0, 0.0, 0.12]), bg=bg)
                pp["vec"] = emb.embed(img, [(0, 0, img.shape[1], img.shape[0])], gain=gain)[0]
                pp["q"] = qq
            tk.camera(t, deck.theta, persons)
            for pp in persons:
                if pp.get("vec") is None:
                    continue
                tr = next((x for x in tk.tracks if x.box is pp["box"] and x.seen == t), None)
                if tr is not None:
                    books["look"].observe(t, tr.id, pp["vec"], pp["q"])
            changed = True
            if t >= 2.0:
                gt = [(p.pid, p.deg) for p in people if p.present(t) and p.pid in known]
                ppl = [x for x in tk.people(t, deck.theta) if x["kind"] != "sound"]
                got = score.frame(gt, [(x["id"], x["deg"]) for x in ppl], visible)
                for k in VARIANTS:
                    for true_pid, tid in got.items():
                        lab = books[k].who(tid)
                        if lab is None:
                            continue
                        lab = books[k].resolve(lab)
                        co[k][lab][true_pid] += 1
                        labels_of[k][true_pid].add(lab)
        if changed:
            ppl = tk.people(t, deck.theta)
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
        out[kv] = {"said": ok / n if n else float("nan"), "live": ok_live / n if n else float("nan"),
                   "unknown": unk / n if n else float("nan"),
                   "ids": float(np.mean(ids)) if ids else float("nan"),
                   "pure": pure_n / pure_d if pure_d else float("nan"), "n": n}
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--scenario", choices=SP.SCENARIOS, action="append")
    ap.add_argument("--seeds", type=int, default=4)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--deck", choices=["follow", "fixed", "spin"], help="override the scenario's deck")
    ap.add_argument("--twins", action="store_true", help="the second person wears the first's shirt colour")
    ap.add_argument("--set", action="append", default=[], metavar="NAME=VALUE",
                    help="an IdentityBook parameter, e.g. --set stick=4")
    ap.add_argument("--log", action="store_true", help="identity decisions (look) of the first seed")
    ap.add_argument("--tracker-look", choices=["on", "off"], default="on",
                    help="the tracker itself uses appearance to match boxes (IdentityBook.attach)")
    a = ap.parse_args()
    kw = {k: float(v) for k, v in (x.split("=", 1) for x in a.set)}
    names = a.scenario or SP.SCENARIOS
    head = f"{'scenario':10} {'naming':6} {'said':>6} {'live':>6} {'unknown':>8} {'ids/person':>10} {'pure':>6} {'sentences':>9}"
    print(head)
    print("-" * len(head))
    pct = lambda v: "    -" if math.isnan(v) else f"{100 * v:4.0f}%"
    for name in names:
        rows = {k: [] for k in VARIANTS}
        for s in range(a.seed, a.seed + a.seeds):
            if a.log and s == a.seed:
                print(f"{name}, seed {s}:")
            r = run(name, s, a.deck, a.twins, log=a.log and s == a.seed, book_kw=kw,
                    look_tracker=a.tracker_look == "on")
            for k in VARIANTS:
                rows[k].append(r[k])
        for k in VARIANTS:
            m = {c: float(np.nanmean([x[c] for x in rows[k]])) for c in ("said", "live", "unknown", "ids", "pure")}
            n = sum(x["n"] for x in rows[k])
            print(f"{name:10} {k:6} {pct(m['said']):>6} {pct(m['live']):>6} {pct(m['unknown']):>8} "
                  f"{m['ids']:10.2f} {pct(m['pure']):>6} {n:9d}")
    print("\nsaid: sentences given to the right person (final transcript); live: as decided on arrival;\n"
          "ids/person: labels per person (1.00 = one name all along); pure: a label stays on one person.\n"
          "track = tracker ids only, place = identities by position, look = identities by position + appearance.")


if __name__ == "__main__":
    main()
