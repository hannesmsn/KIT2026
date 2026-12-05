#!/usr/bin/env python3
"""Record a WAV from the Feather mics (firmware/mic_test, streaming mode).

    python3 tools/record.py                     5 s of A0 at 48 kHz -> recordings/rec_<time>.wav
    python3 tools/record.py -s 10 --play        10 s, then play it back
    python3 tools/record.py -c 3 out.wav        A0, A1, A2 as a 3-channel WAV
    python3 tools/record.py -c 3 --split        one mono WAV per mic: rec_<time>_A0.wav, _A1, _A2
    python3 tools/record.py -c 3 --split --names front,left,right
                                                -> rec_<time>_A0_front.wav, _A1_left, _A2_right

Samples are 12-bit from the board (averaged over the ADC oversampling, see
firmware/mic_test); the WAV is 16-bit with the DC offset removed, scaled x8 so a
full-range ADC swing still fits (only --gain > 1 can clip it). A .json next to
each WAV holds the exact sample rate and ADC timing (used by the DOA tools).
"""
import argparse
import glob
import json
import os
import struct
import subprocess
import sys
import time
import wave
from datetime import datetime

import numpy as np
import serial

MAGIC = 0xA55A
FEATHER_VID = 0x239A


def find_port():
    from serial.tools import list_ports
    ports = [p.device for p in list_ports.comports() if p.vid == FEATHER_VID]
    return ports or sorted(glob.glob("/dev/cu.usbmodem*"))


def open_board(nch, rate, port=None):
    ports = [port] if port else find_port()
    if not ports:
        sys.exit("No board found. Plug in the Feather (and allow the accessory if macOS asks).")
    s = serial.Serial(ports[0], 115200, timeout=2)
    s.write(b"q")
    time.sleep(0.3)
    s.reset_input_buffer()
    # Set a low rate first so any channel count is accepted, then the real rate.
    # d0: average as many ADC conversions per sample as the 500 kS/s ADC allows.
    for cmd in (b"r8000\n", f"c{nch}\n".encode(), b"d0\n", f"r{rate}\n".encode()):
        s.write(cmd)
        time.sleep(0.1)
    time.sleep(0.2)
    reply = s.read(s.in_waiting).decode(errors="replace")
    if f"# rate {rate} Hz x {nch} ch" not in reply:
        sys.exit(f"Board didn't accept {nch} ch at {rate} Hz (max 500 k samples/s total), "
                 "or runs old firmware: tools/flash.sh firmware/mic_test")
    return s


def record(s, nch, seconds):
    want = int(seconds * s.rate) * nch
    s.reset_input_buffer()
    s.write(b"a")
    while not (h := s.readline().decode(errors="replace").strip()).startswith("A "):
        if not h and s.in_waiting == 0:
            sys.exit("No stream header from the board. Reflash: tools/flash.sh firmware/mic_test")
    p = h.split()   # "A nch rate adc_rate oversample t_first_us" (older firmware: "A nch rate")
    meta = {"rate": float(p[2]), "channels": nch, "firmware": "firmware/mic_test"}
    meta.update({"adc_rate": float(p[3]), "oversample": int(p[4])} if len(p) >= 6
                else {"adc_rate": float(p[2]) * nch, "oversample": 1})
    meta["channel_spacing_us"] = 1e6 / meta["adc_rate"]

    out = np.zeros(want, dtype=np.uint16)
    got = 0          # samples placed so far
    start = None     # sample index of the first sample we keep
    dropped = 0
    buf = b""
    while got < want:
        buf += s.read(max(1, s.in_waiting))
        while len(buf) >= 8:
            magic, n, idx = struct.unpack_from("<HHI", buf)
            if magic != MAGIC:   # lost sync: slide one byte
                buf = buf[1:]
                continue
            if len(buf) < 8 + 2 * n:
                break
            data = np.frombuffer(buf, "<u2", n, 8)
            buf = buf[8 + 2 * n:]
            if start is None:
                start = idx
            pos = idx - start
            if pos > got:
                dropped += pos - got   # gap: leave silence where samples were lost
            if pos >= want:
                got = want
                break
            k = min(n, want - pos)
            out[pos:pos + k] = data[:k]
            got = pos + k
    s.write(b"q")
    time.sleep(0.2)
    s.reset_input_buffer()
    s.write(b"c3\n")
    time.sleep(0.1)
    s.write(b"r48000\n")
    s.write(b"s")
    return out.reshape(-1, nch), dropped, meta


def write_wav(path, pcm, rate):
    with wave.open(path, "wb") as w:
        w.setnchannels(pcm.shape[1] if pcm.ndim == 2 else 1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.ascontiguousarray(pcm).tobytes())


def split_paths(out, nch, names):
    """rec.wav -> [rec_A0.wav, rec_A1.wav, ...], with optional names appended."""
    base, ext = os.path.splitext(out)
    return [f"{base}_A{ch}" + (f"_{names[ch]}" if names else "") + (ext or ".wav")
            for ch in range(nch)]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("out", nargs="?", help="output .wav (default recordings/rec_<time>.wav)")
    p.add_argument("-s", "--seconds", type=float, default=5)
    p.add_argument("-r", "--rate", type=int, default=48000, help="per channel, Hz")
    p.add_argument("-c", "--channels", type=int, default=1, choices=[1, 2, 3, 4],
                   help="1 = A0, 3 = A0..A2, ...")
    p.add_argument("--gain", type=float, default=1.0, help="extra digital gain")
    p.add_argument("--split", action="store_true",
                   help="write one mono WAV per mic instead of one multichannel WAV")
    p.add_argument("--names", help="labels per mic for --split file names, e.g. front,left,right")
    p.add_argument("--play", action="store_true", help="play the file(s) afterwards")
    p.add_argument("--port", help="serial port (default: auto)")
    a = p.parse_args()
    names = [n.strip() for n in a.names.split(",")] if a.names else None
    if names and (not a.split or len(names) != a.channels):
        p.error(f"--names needs --split and exactly {a.channels} labels")

    out = a.out or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "recordings",
        datetime.now().strftime("rec_%Y%m%d_%H%M%S.wav"))
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)

    s = open_board(a.channels, a.rate, a.port)
    s.rate = a.rate
    print(f"Recording {a.seconds:g} s, {a.channels} ch at {a.rate} Hz...")
    raw, dropped, meta = record(s, a.channels, a.seconds)
    s.close()

    data = raw.astype(np.float32) / meta["oversample"]   # 12-bit counts
    x = data
    dc = x.mean(axis=0)
    # x8 keeps any sample inside 16 bits with the DC removed (x16 clipped the
    # top of loud sounds, since the mics rest below mid-scale); only --gain > 1 can clip
    pcm = np.clip(np.round((x - dc) * 8 * a.gain), -32768, 32767).astype("<i2")
    if a.split:
        files = split_paths(out, a.channels, names)
        for ch, path in enumerate(files):
            write_wav(path, pcm[:, ch], a.rate)
    else:
        files = [out]
        write_wav(out, pcm, a.rate)
    for path in files:
        with open(os.path.splitext(path)[0] + ".json", "w") as f:
            json.dump(dict(meta, gain=a.gain), f, indent=1)

    print("Saved:" if a.split else f"Saved {os.path.relpath(out)}")
    for ch in range(a.channels):
        col = data[:, ch]
        label = os.path.relpath(files[ch]) if a.split else f"A{ch}"
        print(f"  {label}: rest {dc[ch] / 4095 * 3.3:.2f} V, "
              f"peak-to-peak {col.max() - col.min():.0f} of 4095 counts"
              + ("  (clipping!)" if col.min() < 5 or col.max() > 4090 else ""))
    if dropped:
        print(f"  {dropped / a.channels / a.rate * 1000:.0f} ms dropped (USB too slow), filled with silence")
    if a.play:
        for path in files:
            print(f"Playing {os.path.basename(path)}")
            subprocess.run(["afplay", path])


if __name__ == "__main__":
    main()
