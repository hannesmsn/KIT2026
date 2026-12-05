#!/usr/bin/env python3
"""Record read-out sentences from the deck mics, to test and tune Whisper.

    python software/whisper/record_prompts.py                 # Jetson on USB-C
    python software/whisper/record_prompts.py --list          # just print the sentences

Shows one sentence at a time. Press Enter, read it out, press Enter again. All three
mics are recorded (3-channel WAV, 48 kHz) from the Jetson's audio tap (tools/doa_live.py
--tap 5702, part of the kit2026-doa service), so the recordings can be replayed through
different Whisper models, mic combinations and settings and scored against the text.

Each session asks where you stand (distance, direction, loudness), because that's what
changes the results most; do a few sessions from different places. Files go to
recordings/speech/<session>/NN.wav (+ .json with the rate, for tools/doa_live.py --replay)
and recordings/speech/<session>/manifest.jsonl, one line per take:
    {"file": "03.wav", "text": "...", "distance_m": 1.0, "direction": "front", ...}
recordings/speech/ is git-ignored: these are voice recordings.

Commands at the prompt: Enter = record, s = skip, r = redo the last take,
f = free speech (you type what you said afterwards), q = quit.
"""
import argparse
import json
import os
import socket
import sys
import threading
import time
import wave
from datetime import datetime

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "..", "recordings", "speech")

# Demo words first (names, commands, technical terms Whisper may not know), then
# everyday sentences with varied sounds.
PROMPTS = [
    "Hello, my name is Alex and I am an electrical engineer.",
    "Turn the camera to the left and look at the person who is talking.",
    "The Jetson runs Whisper and YOLO at the same time.",
    "The microphones sit on a circle with a radius of fifteen centimetres.",
    "Stop the turntable and point at the water bottle on the table.",
    "We are presenting in English at the hackathon in Karlsruhe.",
    "The Raspberry Pi streams the camera to the Jetson over Wi-Fi.",
    "Can you hear me from the other side of the room?",
    "Rotate ninety degrees to the right, then wait for five seconds.",
    "Edge AI means running the model where the data is created.",
    "The sound source turret finds whoever is speaking.",
    "Three, seven, twelve, forty-two, one hundred and eight.",
    "Please show me the heatmap and the speech bubble.",
    "Who is speaking right now?",
    "The quick brown fox jumps over the lazy dog.",
    "She sells sea shells by the sea shore.",
    "It is a quarter past three on Saturday afternoon.",
    "Could you please pass me the cup of coffee?",
    "The weather in Karlsruhe is cold and grey today.",
    "Artificial intelligence does not need the cloud for this.",
    "I would like to order two pizzas and a large salad.",
    "Thank you very much, that was a great demo.",
    "Switch off the device with the red button.",
    "Whisper turns speech into text on the graphics card.",
]


def connect(host, port):
    s = socket.create_connection((host, port), timeout=5)
    s.settimeout(5)
    buf = b""
    while b"\n" not in buf:
        d = s.recv(4096)
        if not d:
            raise ConnectionError("tap closed the connection")
        buf += d
    line, _, rest = buf.partition(b"\n")
    return s, json.loads(line), rest


class Recorder(threading.Thread):
    """Reads the tap continuously; keeps the last second for pre-roll."""

    def __init__(self, sock, head, rest):
        super().__init__(daemon=True)
        self.sock, self.head = sock, head
        self.nch = int(head["channels"])
        self.rate = float(head["rate"])
        self.pending = rest
        self.lock = threading.Lock()
        self.pre = []                     # recent blocks (pre-roll)
        self.take = None                  # list of blocks while recording
        self.level = np.full(self.nch, -120.0)
        self.error = None

    def run(self):
        fb = 2 * self.nch
        buf = self.pending
        try:
            while True:
                d = self.sock.recv(65536)
                if not d:
                    raise ConnectionError("the Jetson closed the audio tap")
                buf += d
                n = len(buf) // fb * fb
                if not n:
                    continue
                x = np.frombuffer(buf[:n], "<i2").reshape(-1, self.nch)
                buf = buf[n:]
                pk = np.abs(x.astype(np.int32)).max(0)
                with self.lock:
                    self.level = np.maximum(20 * np.log10(np.maximum(pk, 1) / 32768), self.level - 3)
                    if self.take is not None:
                        self.take.append(x)
                    self.pre.append(x)
                    while sum(len(b) for b in self.pre) > self.rate:
                        self.pre.pop(0)
        except Exception as e:  # noqa: BLE001 - shown to the user
            self.error = f"{type(e).__name__}: {e}"

    def start_take(self, preroll_s=0.25):
        with self.lock:
            keep = int(preroll_s * self.rate)
            pre = np.concatenate(self.pre) if self.pre else np.zeros((0, self.nch), np.int16)
            self.take = [pre[-keep:]]

    def stop_take(self):
        with self.lock:
            t, self.take = self.take, None
        return np.concatenate(t) if t else np.zeros((0, self.nch), np.int16)


def meter(rec, stop):
    """One status line while recording: time and peak level per mic."""
    t0 = time.time()
    while not stop.is_set():
        with rec.lock:
            lv = rec.level.copy()
        bars = "  ".join(f"A{i} {v:5.0f} dB {'#' * int(max(0, min(20, (v + 60) / 3))):<20}"
                         for i, v in enumerate(lv))
        sys.stdout.write(f"\r  recording {time.time() - t0:4.1f} s   {bars}   (Enter = stop) ")
        sys.stdout.flush()
        stop.wait(0.1)
    sys.stdout.write("\r" + " " * 150 + "\r")


def save(path, x, rate, head):
    with wave.open(path, "wb") as w:
        w.setnchannels(x.shape[1])
        w.setsampwidth(2)
        w.setframerate(int(round(rate)))
        w.writeframes(x.astype("<i2").tobytes())
    with open(os.path.splitext(path)[0] + ".json", "w") as f:
        json.dump({"rate": rate, "adc_rate": head.get("adc_rate"), "channels": x.shape[1],
                   "mics": head.get("mics"), "radius": head.get("radius"),
                   "firmware": "firmware/mic_test", "source": "doa_live --tap"}, f, indent=1)


def ask(question, default):
    a = input(f"{question} [{default}]: ").strip()
    return a or default


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--host", default="192.168.55.1", help="Jetson (USB-C: 192.168.55.1)")
    p.add_argument("--port", type=int, default=5702, help="doa_live --tap port")
    p.add_argument("--start", type=int, default=1, help="start at sentence N")
    p.add_argument("--list", action="store_true", help="print the sentences and exit")
    args = p.parse_args()
    if args.list:
        for i, t in enumerate(PROMPTS, 1):
            print(f"{i:2d}. {t}")
        return

    try:
        sock, head, rest = connect(args.host, args.port)
    except OSError as e:
        sys.exit(f"can't reach the audio tap at {args.host}:{args.port} ({e}).\n"
                 "Is the Jetson on USB-C and kit2026-doa running with --tap 5702?")
    sock.settimeout(None)
    rec = Recorder(sock, head, rest)
    rec.start()
    print(f"connected: {head['channels']} mics at {head['rate']:.1f} Hz from {args.host}:{args.port}")

    print("\nWhere are you? (this goes into the manifest; change it in a new session)")
    session = {
        "speaker": ask("  speaker name or initials", "anon"),
        "distance_m": float(ask("  distance from the deck's centre, m", "1.0")),
        "direction": ask("  direction (front = in the camera's view, left, right, back, or degrees)", "front"),
        "loudness": ask("  speaking loudness (quiet / normal / loud)", "normal"),
        "noise": ask("  room noise (quiet / talk / loud)", "talk"),
    }
    name = datetime.now().strftime("%Y%m%d_%H%M%S")
    folder = os.path.normpath(os.path.join(OUT, name))
    os.makedirs(folder, exist_ok=True)
    manifest = os.path.join(folder, "manifest.jsonl")
    print(f"\nsaving to {folder}")
    print("Enter = record / stop, s = skip, r = redo last, f = free speech, q = quit\n")

    i = args.start - 1
    n_take = 0
    last = None
    while i < len(PROMPTS):
        if rec.error:
            sys.exit(f"audio stopped: {rec.error}")
        text = PROMPTS[i]
        print(f"[{i + 1}/{len(PROMPTS)}]  \"{text}\"")
        cmd = input("  Enter to record > ").strip().lower()
        if cmd == "q":
            break
        if cmd == "s":
            i += 1
            continue
        if cmd == "r":
            if last is None:
                print("  nothing to redo")
                continue
            i = last
            continue
        free = cmd == "f"
        rec.start_take()
        stop = threading.Event()
        th = threading.Thread(target=meter, args=(rec, stop), daemon=True)
        th.start()
        input()
        time.sleep(0.3)                    # the end of the last word
        x = rec.stop_take()
        stop.set()
        th.join()
        if free:
            text = input("  what did you say? ").strip()
            if not text:
                print("  no text, not saved")
                continue
        dur = len(x) / rec.rate
        if dur < 0.5:
            print("  too short, not saved")
            continue
        n_take += 1
        fname = f"{n_take:02d}.wav"
        save(os.path.join(folder, fname), x, rec.rate, head)
        peak = 20 * np.log10(np.maximum(np.abs(x.astype(np.int32)).max(0), 1) / 32768)
        entry = {"file": fname, "text": text, "prompt": None if free else i + 1,
                 "duration_s": round(dur, 2), "peak_dbfs": [round(float(v), 1) for v in peak],
                 "time": datetime.now().isoformat(timespec="seconds"), **session}
        with open(manifest, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        warn = ""
        if peak.max() > -1:
            warn = "   CLIPPED: speak a bit softer or step back"
        elif peak.max() < -40:
            warn = "   very quiet: speak up or come closer"
        print(f"  saved {fname}: {dur:.1f} s, peak {peak.max():.0f} dBFS{warn}")
        last = i
        if not free:
            i += 1
    print(f"\n{n_take} takes in {folder}")


if __name__ == "__main__":
    main()
