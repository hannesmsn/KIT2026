#!/usr/bin/env python3
"""Replay a recorded people session (camera page > People > record) offline, on the laptop.

The Jetson records to ~/kit2026/people_rec/<date_time>/ (software/tracking/people_service.py):
events.jsonl (every detection result with the deck angle and the people as the tracker gets
them, the sound peaks, the transcriber's events, names set on the page) and frames/<seq>.jpg
(every 2nd detection frame). Copy it over:

    scp -r jetson:kit2026/people_rec/20261207_141500 recordings/

and replay it through the same tracker, identities and transcript attribution as on the
Jetson, with any appearance model or parameters:

    python tools/replay_people.py recordings/20261207_141500
    python tools/replay_people.py REC --sheet sheet.html        each person's crops, to check by eye
    python tools/replay_people.py REC --embedder color-fraction --embedder color   compare
    python tools/replay_people.py REC --embedder osnet.onnx     a re-ID network (onnxruntime)
    python tools/replay_people.py REC --set stick=4 --log       IdentityBook parameters, decisions
    python tools/replay_people.py REC --quality max_cover=0.3   let crops of overlapping people count

It prints, per embedder: how alike the same person's crops are against two different people's
(identity.Calib, measured on this room's real crops: the number that says whether appearance
can tell these people apart), the identities it made, how many of the live run's names it
agrees with, and the transcript with names. The sheet (--sheet) shows for each identity a
sample of its crops over time: one person per row means it worked.
"""
import argparse
import base64
import bisect
import collections
import io
import json
import os
import sys

import numpy as np

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "..", "software", "tracking"))
import appearance as A        # noqa: E402
import conversation as CV     # noqa: E402
import identity as ID         # noqa: E402
import person_tracker as PT   # noqa: E402


def load(rec):
    path = os.path.join(rec, "events.jsonl")
    evs = []
    with open(path) as f:
        for line in f:
            try:
                evs.append(json.loads(line))
            except ValueError:
                pass                      # a line cut off when the recording stopped
    meta = next((e for e in evs if e["type"] == "meta"), {})
    return meta, evs


def letterbox(img, size=640):
    """A PIL image -> size x size RGB array, centred with black borders (as the receiver's
    detector branch makes it), and the picture's (w, h) for letterbox_rect."""
    from PIL import Image
    w, h = img.size
    s = min(size / w, size / h)
    nw, nh = int(round(w * s)), int(round(h * s))
    out = np.zeros((size, size, 3), np.uint8)
    x0, y0 = (size - nw) // 2, (size - nh) // 2
    out[y0:y0 + nh, x0:x0 + nw] = np.asarray(img.convert("RGB").resize((nw, nh), Image.BILINEAR))
    return out, (w, h)


def make_embedder(spec):
    if spec == "color":
        return A.ColorEmbedder()
    if spec == "color-fraction":
        return A.ColorEmbedder(layout="fraction", bg_sub=False)
    if spec == "color-nobg":
        return A.ColorEmbedder(bg_sub=False)
    if spec.startswith("color+"):
        return A.ComboEmbedder(A.OrtReidEmbedder(spec[len("color+"):]))
    return A.OrtReidEmbedder(spec)


def replay(rec, meta, evs, emb, book_kw=None, tracker_kw=None, log=False, sheet_n=0, quality_kw=None):
    tk = PT.PersonTracker(fov=meta.get("fov") or (318.1, 221.9), **(tracker_kw or {}))
    book = ID.IdentityBook(**dict({"prior": emb.prior}, **(book_kw or {})))
    book.attach(tk)
    conv = CV.Conversation(book)
    th_t, th_v = [], []               # deck angle history for the transcript
    crops = collections.defaultdict(list)    # replay pid -> [(t, thumbnail JPEG)]
    agree = collections.Counter()     # (live pid, replay pid) per box
    lines_live = {}
    n_vec = n_cam = 0
    ev_done = 0

    def deck_at(t_ns):
        if not th_t:
            return 0.0
        i = bisect.bisect_left(th_t, t_ns / 1e9)
        return th_v[min(i, len(th_v) - 1)]

    def after(t, theta):
        ppl = tk.people(t, theta)
        book.update(t, ppl)
        conv.record(t, ppl, {tr.id: tr.talk for tr in tk.tracks})

    for ev in evs:
        typ = ev["type"]
        if typ == "cam":
            t, theta = ev["t"], ev["theta"]
            th_t.append(t)
            th_v.append(theta)
            n_cam += 1
            flipped = ev.get("flipped", False)
            persons = []
            for d, p in zip(ev["dets"], ev["persons"]):
                x1, y1, x2, y2 = d["box"]
                box = [1 - x2, 1 - y2, 1 - x1, 1 - y1] if flipped else list(d["box"])
                persons.append(dict(p, box=box, conf=d.get("conf")))
            img = None
            jp = os.path.join(rec, "frames", f"{ev['seq']}.jpg")
            q = ev.get("q") or []
            if quality_kw is not None:      # the crop filter again, with other limits
                q = A.quality([dict(d, name="person") for d in ev["dets"]], tuple(ev.get("frame") or (1640, 1232)),
                              tuple(ev.get("img_hw") or (640, 640)), ev.get("rate", 0.0), **quality_kw)
            good = [i for i, qq in enumerate(q) if qq > 0 and i < len(persons)]
            if ev.get("jpeg") and good and os.path.exists(jp):
                from PIL import Image
                img, wh = letterbox(Image.open(jp))
                rects = [A.letterbox_rect(ev["dets"][i]["box"], wh, img.shape[:2]) for i in good]
                vecs = emb.embed(img, rects, frame_size=wh, flipped=flipped)
                for i, v, r in zip(good, vecs, rects):
                    if v is not None:
                        persons[i]["vec"], persons[i]["q"], persons[i]["_rect"] = v, q[i], r
                        n_vec += 1
            tk.camera(t, theta, persons)
            tracks = {id(x.box): x for x in tk.tracks if x.seen == t}
            for p in persons:
                tr = tracks.get(id(p["box"]))
                if tr is not None and p.get("vec") is not None:
                    book.observe(t, tr.id, p["vec"], p["q"])
            after(t, theta)
            live_ids = ev.get("ids") or []
            for k, p in enumerate(persons):
                tr = tracks.get(id(p["box"]))
                pid = book.who(tr.id) if tr is not None else None
                pid = None if pid is None else book.resolve(pid)
                if k < len(live_ids) and live_ids[k][1] is not None and pid is not None:
                    agree[(live_ids[k][1], pid)] += 1
                if sheet_n and pid is not None and img is not None and p.get("_rect") is not None:
                    r = p["_rect"]
                    crop = img[r[1]:r[3], r[0]:r[2]]
                    if flipped:
                        crop = crop[::-1, ::-1]
                    crops[pid].append((t, crop))
        elif typ == "snd":
            tk.sound(ev["t"], ev["theta"], [tuple(x) for x in ev["peaks"]])
            after(ev["t"], ev["theta"])
        elif typ == "speech":
            line = conv.speech(ev["ev"], deck_at, ev.get("heard"))
            if line is not None:
                lines_live[(line["source"], line["utt"])] = line
        if log:
            for e in book.events[ev_done:]:
                print(f"  {e[0]:9.2f}  {e[1]}")
            ev_done = len(book.events)
    for k in list(crops):             # merged identities: their crops go to who they joined
        r = book.resolve(k)
        if r != k:
            crops[r].extend(crops.pop(k))
    return {"book": book, "tracker": tk, "conv": conv, "crops": crops, "agree": agree,
            "n_cam": n_cam, "n_vec": n_vec}


def agreement(agree):
    """Share of boxes where the replay's identity is the one paired one-to-one with the live
    run's (the live run named them; the replay may number them differently)."""
    if not agree:
        return None
    lives = sorted({a for a, _ in agree})
    reps = sorted({b for _, b in agree})
    M = np.array([[agree[(a, b)] for b in reps] for a in lives], float)
    pairs = PT.assign(M.max() - M, M.max() - 0.5)
    return float(sum(M[i, j] for i, j in pairs) / M.sum())


def write_sheet(path, results, names=None, per_row=16):
    from PIL import Image
    parts = ["<!doctype html><meta charset=utf-8><title>people sheet</title>",
             "<style>body{font:14px system-ui;background:#111;color:#ddd;margin:16px}"
             "h2{font-size:15px;margin:22px 0 6px}img{height:110px;margin:2px;border-radius:3px}"
             ".m{color:#888;font-size:12px}</style>"]
    for name, res in results:
        book = res["book"]
        parts.append(f"<h1>{name}</h1>")
        for pid, items in sorted(res["crops"].items()):
            items.sort(key=lambda x: x[0])
            if not items:
                continue
            idx = np.linspace(0, len(items) - 1, min(per_row, len(items))).round().astype(int)
            imgs = []
            for i in idx:
                t, crop = items[i]
                im = Image.fromarray(np.ascontiguousarray(crop))
                im.thumbnail((200, 200))
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=80)
                imgs.append(f"<img title='{t:.1f}s' src='data:image/jpeg;base64,{base64.b64encode(buf.getvalue()).decode()}'>")
            lab = book.label(pid)
            parts.append(f"<h2>{lab} <span class=m>{len(items)} crops, {items[0][0]:.0f}..{items[-1][0]:.0f} s</span></h2>"
                         + "".join(imgs))
    with open(path, "w") as f:
        f.write("\n".join(parts))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("rec", help="a recording folder (with events.jsonl and frames/)")
    ap.add_argument("--embedder", action="append",
                    help="color (default), color-fraction, color-nobg, x.onnx, color+x.onnx; repeat to compare")
    ap.add_argument("--set", action="append", default=[], metavar="NAME=VALUE",
                    help="an IdentityBook parameter (e.g. stick=4, auto=0)")
    ap.add_argument("--tracker", action="append", default=[], metavar="NAME=VALUE",
                    help="a PersonTracker parameter")
    ap.add_argument("--quality", action="append", default=None, metavar="NAME=VALUE",
                    help="appearance.quality() limits for which crops count, e.g. max_cover=0.3, min_h=40")
    ap.add_argument("--log", action="store_true", help="print the identity decisions")
    ap.add_argument("--sheet", metavar="HTML", help="write each identity's crops to an HTML page")
    ap.add_argument("--lines", type=int, default=20, help="transcript lines to print")
    a = ap.parse_args()
    num = lambda kv: {k: float(v) for k, v in (x.split("=", 1) for x in kv)}
    meta, evs = load(a.rec)
    n = collections.Counter(e["type"] for e in evs)
    cams = [e for e in evs if e["type"] == "cam"]
    span = (cams[-1]["t"] - cams[0]["t"]) if len(cams) > 1 else 0.0
    print(f"{a.rec}: {span:.0f} s, {n['cam']} detection results ({sum(1 for e in cams if e.get('jpeg'))} with a "
          f"picture), {n['snd']} sound updates, {n['speech']} transcriber events; live run: "
          f"{meta.get('embedder', '?')}")
    results = []
    for spec in a.embedder or ["color"]:
        emb = make_embedder(spec)
        res = replay(a.rec, meta, evs, emb, num(a.set), num(a.tracker), log=a.log, sheet_n=1 if a.sheet else 0,
                     quality_kw=num(a.quality) if a.quality is not None else None)
        results.append((spec, res))
        book = res["book"]
        c = book.calib.summary()
        print(f"\n== {spec}: {res['n_vec']} crops")
        print(f"   look: {c['verdict']}. Same person {c['pos']:.2f} (10% below {c['pos10']:.2f}), different people "
              f"{c['neg']:.2f} (10% above {c['neg90']:.2f}); d' {c['d']:.1f} from {c['n_pos']} / {c['n_neg']} comparisons")
        ids = book.snapshot(cams[-1]["t"] if cams else 0)
        print(f"   {len(ids)} identities: " + ", ".join(f"{i['label']} ({i['samples']} looks, {i['talk_s']} s talk)" for i in ids))
        ag = agreement(res["agree"])
        if ag is not None:
            print(f"   agrees with the live run's names on {100 * ag:.0f}% of boxes")
        sep = book.separation()["pairs"]
        close = sorted(sep, key=lambda p: -p["sim"])[:3]
        if close:
            print("   most alike: " + ", ".join(f"{book.label(p['a'])}~{book.label(p['b'])} {p['sim']:.2f}" for p in close))
        lines = [ln for ln in res["conv"].lines(10000) if ln["final"]]
        if lines and a.lines:
            print(f"   transcript ({len(lines)} sentences, last {min(a.lines, len(lines))}):")
            for ln in lines[-a.lines:]:
                print(f"     {ln['label'] or '?':>14}: {ln['text'][:90]}")
    if a.sheet:
        write_sheet(a.sheet, results)
        print(f"\nsheet: {a.sheet}")


if __name__ == "__main__":
    main()
