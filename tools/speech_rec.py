#!/usr/bin/env python3
"""Record the camera page's live streams for working on the speech bubbles offline.

Reads the receiver's server-sent events over HTTP (nothing is changed on the Jetson):
/detections, /sound and /speech?all. Writes one JSON line per event with the laptop's
receive time, so the streams can be replayed with their real timing.

    python3 tools/speech_rec.py                         # -> recordings/speech_<time>.jsonl
    python3 tools/speech_rec.py --minutes 5 --host 192.168.55.1:8080
    python3 tools/speech_rec.py --snapshots 2           # also a JPEG every 2 s (snapshots/ next to it)

Each line: {"t": <laptop time.time()>, "s": "det"|"snd"|"asr", "d": <the event's JSON>}.
"""
import argparse, json, os, threading, time, urllib.request

STREAMS = {"det": "/detections", "snd": "/sound", "asr": "/speech?all"}


def follow(host, kind, path, out, lock, stop):
    while not stop.is_set():
        try:
            with urllib.request.urlopen(f"http://{host}{path}", timeout=10) as r:
                for line in r:
                    if stop.is_set():
                        return
                    if not line.startswith(b"data: "):
                        continue
                    t = time.time()
                    try:
                        d = json.loads(line[6:])
                    except ValueError:
                        continue
                    with lock:
                        out.write(json.dumps({"t": round(t, 4), "s": kind, "d": d}, separators=(",", ":")) + "\n")
        except OSError as e:
            print(f"{kind}: {e}; retrying")
            time.sleep(1)


def snapshots(host, folder, every, stop):
    os.makedirs(folder, exist_ok=True)
    while not stop.wait(every):
        try:
            data = urllib.request.urlopen(f"http://{host}/snapshot.jpg", timeout=5).read()
            with open(os.path.join(folder, f"{time.time():.2f}.jpg"), "wb") as f:
                f.write(data)
        except OSError:
            pass


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="192.168.55.1:8080")
    ap.add_argument("--minutes", type=float, default=10)
    ap.add_argument("--out", default=None)
    ap.add_argument("--snapshots", type=float, default=0, help="seconds between JPEG snapshots (0: none)")
    a = ap.parse_args()
    out_path = a.out or time.strftime("recordings/speech_%Y%m%d_%H%M%S.jsonl")
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    stop, lock = threading.Event(), threading.Lock()
    with open(out_path, "w", buffering=1) as out:
        ths = [threading.Thread(target=follow, args=(a.host, k, p, out, lock, stop), daemon=True)
               for k, p in STREAMS.items()]
        if a.snapshots > 0:
            ths.append(threading.Thread(target=snapshots, daemon=True, args=(
                a.host, out_path.rsplit(".", 1)[0] + "_snapshots", a.snapshots, stop)))
        for th in ths:
            th.start()
        print(f"recording to {out_path} for {a.minutes} min (Ctrl-C to stop)")
        try:
            time.sleep(a.minutes * 60)
        except KeyboardInterrupt:
            pass
        stop.set()
    print("done:", out_path)


if __name__ == "__main__":
    main()
