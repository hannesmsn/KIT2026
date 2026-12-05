#!/usr/bin/env python3
"""Runs on the Pi: passes the Feather's 3-mic stream (firmware/mic_test) to the Jetson.

The Feather is plugged into the Pi over USB. This program connects to the Jetson
(default 10.42.0.1:5800, where `doa_live.py --source tcp:5800` listens), then starts the
board's stream and forwards the raw chunks unchanged, after one JSON line with the stream
parameters. It does no audio processing, so the Pi's CPU stays free. Setup and parsing
come from tools/doa_live.py (copied next to this file).

When the Jetson goes away, the board stream is stopped and restarted on reconnect, so
nothing piles up on the USB side. If the Feather is unplugged, the program exits and
systemd starts it again.
"""
import argparse
import json
import socket
import sys
import time

from doa_live import RATE, SerialStream, find_port


def forward(port, dest, rate):
    import serial
    host, p = dest.rsplit(":", 1)
    while True:
        try:
            sock = socket.create_connection((host, int(p)), timeout=3)
        except OSError:
            time.sleep(2)
            continue
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(5)
        print(f"connected to {dest}", flush=True)
        st = SerialStream(port, rate)
        s = serial.Serial(port, 115200, timeout=0.1)
        sent = 0
        t0 = time.time()
        try:
            err = st._setup(s)
            if err:
                sys.exit(err)
            head = {"rate": st.rate, "adc_rate": st.adc_rate, "oversample": st.oversample,
                    "t_first": st.t_first, "channels": 3,
                    "pi_clock_sync": list(st.sync) if st.sync else None}
            sock.sendall((json.dumps(head) + "\n").encode())
            print(f"streaming {st.rate:.2f} Hz x 3 to {dest}", flush=True)
            while True:
                b = s.read(max(1, s.in_waiting))
                if b:
                    sock.sendall(b)
                    sent += len(b)
                if s.in_waiting < 2048:      # < ~2 ms of audio waiting: don't spin on
                    time.sleep(0.002)        # tiny reads (cut CPU use ~5x, adds <= 2 ms)
                if time.time() - t0 > 60:
                    print(f"{sent / (time.time() - t0) / 1000:.0f} kB/s", flush=True)
                    sent, t0 = 0, time.time()
        except OSError as e:                 # Jetson gone (the serial port raises SerialException)
            print(f"{dest}: {e}", flush=True)
        finally:
            try:
                s.write(b"q")                # stop the board stream
                time.sleep(0.2)
                s.reset_input_buffer()
                s.write(b"s")
            except Exception:
                pass
            s.close()
            sock.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--to", default="10.42.0.1:5800", help="Jetson host:port")
    ap.add_argument("--port", help="Feather serial port (default: auto)")
    ap.add_argument("--rate", type=int, default=RATE)
    args = ap.parse_args()
    forward(find_port(args.port), args.to, args.rate)


if __name__ == "__main__":
    main()
