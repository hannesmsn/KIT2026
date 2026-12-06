#!/usr/bin/env python3
"""Always-on transcript: every sentence Whisper hears, with time and speaker, written to
~/kit2026/transcripts/transcript_<date>.md (and .jsonl) as it is said. No voice command
needed; it runs as the service kit2026-transcript from boot.

    python3 transcript_log.py                         # on the Jetson (the service does this)
    python3 transcript_log.py --receiver http://192.168.55.1:8080 --out-dir ./t   # from the laptop

Source: the camera receiver's /speech?all (every final Whisper result, commands included).
Speaker: the people service's decision (P1, P2 or the name given with "assign name"), read
from its conversation_*.jsonl in --conversations; a line waits up to 3 s for it, then gets
"?" (also when the receiver runs without --people). The files are also served read-only on
--port (default 8085): http://<jetson>:8085/ lists them.
"""
import argparse
import glob
import http.server
import json
import os
import queue
import socketserver
import threading
import time
import urllib.request
from datetime import datetime
from functools import partial

WAIT_LABEL_S = 3.0


def speech_reader(url, q):
    """Final Whisper results from the receiver's event stream; reconnects forever."""
    m2w = time.time() - time.monotonic()
    while True:
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                print("connected to %s" % url, flush=True)
                for raw in r:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    try:
                        d = json.loads(line[5:])
                    except ValueError:
                        continue
                    if d.get("type") != "final" or not str(d.get("text", "")).strip():
                        continue
                    t = d["t_start_ns"] / 1e9 + m2w if d.get("t_start_ns") else d.get("wall_time", time.time())
                    q.put({"t": t, "source": d.get("source"), "utt": d.get("utt"), "text": d["text"].strip(),
                           "deg": d.get("deg"), "lang": d.get("language"), "got": time.time()})
        except Exception as e:
            print("speech stream: %r; retrying in 2 s" % (e,), flush=True)
            time.sleep(2)


class Labels:
    """Who said each line, from the people service's conversation_*.jsonl (followed as they grow)."""

    def __init__(self, folder):
        self.folder, self.pos, self.map = folder, {}, {}
        for p in glob.glob(os.path.join(folder, "conversation_*.jsonl")):
            self.pos[p] = os.path.getsize(p)          # old files: skip what is already there

    def poll(self):
        for p in glob.glob(os.path.join(self.folder, "conversation_*.jsonl")):
            size = os.path.getsize(p)
            at = self.pos.get(p, 0)
            if size <= at:
                continue
            with open(p, encoding="utf-8", errors="replace") as f:
                f.seek(at)
                chunk = f.read()
            end = chunk.rfind("\n") + 1                # leave a half-written line for next time
            self.pos[p] = at + len(chunk[:end].encode("utf-8"))
            for line in chunk[:end].splitlines():
                try:
                    c = json.loads(line)
                except ValueError:
                    continue
                if c.get("final"):
                    self.map[(c.get("source"), c.get("utt"))] = c.get("label") or "?"
        if len(self.map) > 5000:
            for k in list(self.map)[:-2000]:
                del self.map[k]

    def get(self, source, utt):
        return self.map.get((source, utt))


def write(out_dir, row):
    day = datetime.fromtimestamp(row["t"]).strftime("%Y%m%d")
    md = os.path.join(out_dir, "transcript_%s.md" % day)
    new = not os.path.exists(md)
    with open(md, "a", encoding="utf-8") as f:
        if new:
            f.write("# Transcript %s\n\nEverything Whisper heard on the deck, as it was said "
                    "(voice commands included). Speaker: people tracking (P1, P2, names); "
                    "? = nobody.\n\n" % datetime.fromtimestamp(row["t"]).strftime("%Y-%m-%d"))
        deg = "" if row.get("deg") is None else " (%d°)" % round(row["deg"])
        f.write("- **%s** %s%s: %s\n" % (datetime.fromtimestamp(row["t"]).strftime("%H:%M:%S"),
                                         row["speaker"], deg, row["text"]))
    with open(os.path.join(out_dir, "transcript_%s.jsonl" % day), "a", encoding="utf-8") as f:
        f.write(json.dumps({k: row[k] for k in ("t", "speaker", "deg", "text", "lang", "source", "utt")},
                           ensure_ascii=False) + "\n")


def serve(out_dir, port):
    class Quiet(http.server.SimpleHTTPRequestHandler):
        extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                          ".md": "text/plain; charset=utf-8", ".jsonl": "text/plain; charset=utf-8"}

        def log_message(self, *a):
            pass

    socketserver.ThreadingTCPServer.allow_reuse_address = True
    srv = socketserver.ThreadingTCPServer(("0.0.0.0", port), partial(Quiet, directory=out_dir))
    print("transcripts on http://0.0.0.0:%d/" % port, flush=True)
    srv.serve_forever()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--receiver", default="http://127.0.0.1:8080")
    ap.add_argument("--conversations", default=os.path.expanduser("~/kit2026/conversations"))
    ap.add_argument("--out-dir", default=os.path.expanduser("~/kit2026/transcripts"))
    ap.add_argument("--port", type=int, default=8085, help="serve the transcripts read-only (0 = off)")
    args = ap.parse_args()
    os.makedirs(args.out_dir, exist_ok=True)
    if args.port:
        threading.Thread(target=serve, args=(args.out_dir, args.port), daemon=True).start()
    q = queue.Queue()
    threading.Thread(target=speech_reader, args=(args.receiver.rstrip("/") + "/speech?all", q), daemon=True).start()
    labels = Labels(args.conversations)
    pending, seen = [], set()
    while True:
        try:
            pending.append(q.get(timeout=0.3))
        except queue.Empty:
            pass
        labels.poll()
        now = time.time()
        keep = []
        for row in sorted(pending, key=lambda r: r["t"]):
            key = (row["source"], row["utt"])
            if key in seen:                           # the same final again (crosstalk revision)
                continue
            who = labels.get(*key)
            if who is None and now - row["got"] < WAIT_LABEL_S:
                keep.append(row)
                continue
            row["speaker"] = who or "?"
            seen.add(key)
            write(args.out_dir, row)
        pending = keep
        if len(seen) > 5000:
            seen = set(list(seen)[-2000:])


if __name__ == "__main__":
    main()
