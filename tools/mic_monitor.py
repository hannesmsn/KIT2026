#!/usr/bin/env python3
"""Mac-side reader for firmware/mic_test.

  python3 tools/mic_monitor.py          live level meters for A0, A1, A2
  python3 tools/mic_monitor.py --wave   grab one raw block and plot it

The port is found automatically (first /dev/cu.usbmodem*); pass --port to override.
"""
import argparse
import glob
import sys
import time

import serial

ADC_MAX = 4095
VREF = 3.3


def find_port():
    ports = sorted(glob.glob("/dev/cu.usbmodem*"))
    if not ports:
        sys.exit("No /dev/cu.usbmodem* port. Is the Feather plugged in and running mic_test?")
    return ports[0]


def bar(value, full, width=40):
    n = min(width, int(width * value / full)) if full else 0
    return "#" * n + "." * (width - n)


def live(ser):
    ser.write(b"s")
    print("Clap, talk or snap near the mic. Ctrl-C to stop.\n")
    print("        DC level         RMS        p-p   level")
    while True:
        line = ser.readline().decode(errors="replace").strip()
        if not line.startswith("S "):
            continue
        v = [float(x) for x in line.split()[1:]]
        out = []
        for ch in range(len(v) // 3):
            mean, rms, pp = v[3 * ch: 3 * ch + 3]
            out.append(
                f"A{ch}  {mean:6.0f} ({mean / ADC_MAX * VREF:4.2f} V)  {rms:7.1f}  {pp:5.0f}   |{bar(pp, 2000)}|"
            )
        sys.stdout.write("\x1b[2K" + "\n\x1b[2K".join(out) + f"\x1b[{len(out) - 1}F\r")
        sys.stdout.flush()


def wave(ser):
    import numpy as np
    import matplotlib.pyplot as plt

    ser.write(b"q")
    time.sleep(0.2)
    ser.reset_input_buffer()
    ser.write(b"w")
    while True:
        header = ser.readline().decode(errors="replace").strip()
        if header.startswith("W "):
            break
    _, nch, frames, rate = header.split()
    nch, frames, rate = int(nch), int(frames), int(rate)
    raw = ser.read(nch * frames * 2)
    data = np.frombuffer(raw, dtype="<u2").reshape(frames, nch)
    ser.write(b"s")

    t = np.arange(frames) / rate * 1000
    fig, axes = plt.subplots(nch, 1, sharex=True, figsize=(10, 2.2 * nch))
    for ch, ax in enumerate(axes):
        ax.plot(t, data[:, ch], lw=0.8)
        ax.set_ylabel(f"A{ch}")
        ax.set_ylim(0, ADC_MAX)
    axes[-1].set_xlabel(f"ms ({rate} Hz per channel)")
    fig.suptitle("Raw ADC block")
    plt.tight_layout()
    plt.show()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--port")
    p.add_argument("--wave", action="store_true")
    a = p.parse_args()
    with serial.Serial(a.port or find_port(), 115200, timeout=2) as ser:
        try:
            wave(ser) if a.wave else live(ser)
        except KeyboardInterrupt:
            print("\n" * 3)


if __name__ == "__main__":
    main()
