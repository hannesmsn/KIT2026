#!/usr/bin/env python3
"""One-command mic check for firmware/mic_test.

    python3 tools/mic_check.py

Scans A0..A3, plays a short 2 kHz beep through the Mac speakers, and says for
each input whether a working SEN0487 is on it. Turn the Mac volume up.
"""
import glob
import os
import subprocess
import sys
import tempfile
import time
import wave

import numpy as np
import serial

NCH = 4            # A0..A3
RATE = 8000        # per channel: 1024 frames = 128 ms, enough to see 50 Hz hum
BEEP_HZ = 2000
ADC_MAX, VREF = 4095, 3.3
MIC_REST_V = (1.1, 1.9)  # SEN0487 rests near 1.5 V


def open_board():
    ports = sorted(glob.glob("/dev/cu.usbmodem*"))
    if not ports:
        sys.exit("FAIL  No board found. Plug in the Feather (and allow the accessory if macOS asks).")
    s = serial.Serial(ports[0], 115200, timeout=2)
    s.write(b"q")
    time.sleep(0.3)
    s.reset_input_buffer()
    s.write(f"c{NCH}\n".encode())
    time.sleep(0.1)
    s.write(f"r{RATE}\n".encode())
    reply = ""
    t0 = time.time()
    while time.time() - t0 < 2 and not reply.startswith("#"):
        reply = s.readline().decode(errors="replace").strip()
    if f"x {NCH} ch" not in reply:
        sys.exit("FAIL  Board doesn't run the current mic_test firmware. Run: tools/flash.sh firmware/mic_test")
    return s


def grab(s):
    s.reset_input_buffer()
    s.write(b"w")
    while not (h := s.readline().decode(errors="replace").strip()).startswith("W "):
        pass
    _, n, f, _ = h.split()
    n, f = int(n), int(f)
    return np.frombuffer(s.read(n * f * 2), "<u2").reshape(f, n).astype(float)


def tone_amp(x, hz):
    x = x - x.mean()
    k = np.arange(len(x))
    return 2 * abs(np.sum(x * np.exp(-2j * np.pi * hz * k / RATE))) / len(x)


def make_beep(path, secs=2.0):
    sr = 44100
    t = np.arange(int(sr * secs)) / sr
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((0.6 * 32767 * np.sin(2 * np.pi * BEEP_HZ * t)).astype("<i2").tobytes())


def main():
    s = open_board()
    quiet = [grab(s) for _ in range(4)]

    beep = os.path.join(tempfile.mkdtemp(), "beep.wav")
    make_beep(beep)
    print("Beeping...")
    player = subprocess.Popen(["afplay", "-v", "1", beep])
    time.sleep(0.5)
    loud = [grab(s) for _ in range(4)]
    player.wait()

    s.write(b"c3\n")
    time.sleep(0.1)
    s.write(b"r48000\n")
    s.write(b"s")
    s.close()

    print(f"\n{'pin':4} {'rest':>7} {'50Hz hum':>9} {'beep':>13}  verdict")
    found = []
    stuck_high = False
    for ch in range(NCH):
        q = np.concatenate([b[:, ch] for b in quiet])
        volts = q.mean() / ADC_MAX * VREF
        hum = np.mean([tone_amp(b[:, ch], 50) for b in quiet])
        clipped = np.mean([(b[:, ch] < 5).mean() for b in quiet]) > 0.01
        b_quiet = np.mean([tone_amp(b[:, ch], BEEP_HZ) for b in quiet])
        b_loud = np.mean([tone_amp(b[:, ch], BEEP_HZ) for b in loud])
        heard = b_loud > 8 and b_loud > 4 * max(b_quiet, 1)

        if hum > 150 or clipped:
            verdict = "FLOATING: picks up mains hum, nothing is driving this pin"
        elif heard and MIC_REST_V[0] <= volts <= MIC_REST_V[1]:
            verdict = "MIC OK"
            found.append(ch)
        elif heard:
            # A real SEN0487 rests at ~1.5 V. An empty pin sampled right after a
            # live one picks up a faint copy of it through the shared ADC.
            verdict = f"faint beep at {volts:.2f} V rest: crosstalk from a neighbor, empty pin"
        elif volts > 2.5:
            verdict = "STUCK HIGH, deaf: mic VCC and A pins probably swapped"
            stuck_high = True
        elif MIC_REST_V[0] <= volts <= MIC_REST_V[1]:
            # An empty pin next to a driven one gets dragged into this range too.
            verdict = "~1.5 V but deaf: empty pin, or volume too low"
        else:
            verdict = "no mic"
        print(f"A{ch:<3} {volts:6.2f}V {hum:9.0f} {b_quiet:5.1f} -> {b_loud:5.1f}  {verdict}")

    print()
    if found:
        print("Mic found on " + ", ".join(f"A{c}" for c in found) + ".")
    elif stuck_high:
        print("No working mic found. A pin stuck near 3 V usually means the mic's VCC and A "
              "pins are swapped. Follow the labels printed on the mic: + / VCC -> 3V, "
              "- / GND -> GND, A -> A0.")
    else:
        print("No working mic found. Check: VCC -> 3V, GND -> GND, A -> A0 (follow the labels "
              "printed on the mic), and that the Feather's header pins are soldered.")
    sys.exit(0 if found else 1)


if __name__ == "__main__":
    main()
