#!/usr/bin/env python3
"""Benchmark how precisely position reads can be timestamped (servo stays still).

For every read it records
    t0  just before write()        t_w  write() returned        t1  full reply parsed
The midpoint (t0+t1)/2 is off from the true sampling instant by at most (t1-t0)/2, so the
spread of the round trip, especially its tail, is what limits timestamp quality.

    sudo python3 timing_bench.py --config all     # sudo only needed for rt/pinned/noidle
"""

import argparse
import gc
import os
import statistics
import sys
import termios
import time

_here = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [_here, os.path.dirname(_here)]  # this folder + software/servo (sts3215.py)
import sts3215 as S  # noqa: E402

READ_POS = S.make_packet(1, S.READ, bytes([S.REG_PRESENT_POS, 2]))
REPLY_LEN = 8  # FF FF id len err lo hi chk


def open_blocking(path):
    """Blocking fd: read() returns as soon as >= 1 byte is there (VMIN=1 semantics via
    VMIN=0/VTIME=1 => at most 0.1 s wait)."""
    fd = os.open(path, os.O_RDWR | os.O_NOCTTY)
    a = termios.tcgetattr(fd)
    a[0] = a[1] = a[3] = 0
    a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
    a[4] = a[5] = termios.B1000000
    a[6][termios.VMIN] = 0
    a[6][termios.VTIME] = 1
    termios.tcsetattr(fd, termios.TCSANOW, a)
    termios.tcflush(fd, termios.TCIOFLUSH)
    return fd


def fast_read(fd):
    t0 = time.monotonic_ns()
    os.write(fd, READ_POS)
    tw = time.monotonic_ns()
    buf = b""
    while len(buf) < REPLY_LEN:
        chunk = os.read(fd, REPLY_LEN - len(buf))
        if not chunk:
            raise TimeoutError("no reply")
        buf += chunk
    t1 = time.monotonic_ns()
    if buf[:3] != b"\xff\xff\x01" or buf[-1] != S._checksum(buf[2:-1]):
        termios.tcflush(fd, termios.TCIFLUSH)
        raise ValueError("bad reply %s" % buf.hex())
    return t0, tw, t1


def run(name, n, hz, rt=False, cpu=None):
    if cpu is not None:
        os.sched_setaffinity(0, {cpu})
    if rt:
        os.sched_setscheduler(0, os.SCHED_FIFO, os.sched_param(80))
    period = 1e9 / hz
    rows, fails = [], 0
    if name == "baseline":
        port = S.Port("/dev/ttyTHS1")
        bus = S.Bus(port)
        servo = S.STS3215(bus, 1)
    else:
        fd = open_blocking("/dev/ttyTHS1")
    gc.collect()
    gc.disable()
    nxt = time.monotonic_ns()
    for _ in range(n):
        nxt += period
        while time.monotonic_ns() < nxt - 300_000:      # sleep most of the gap...
            time.sleep(0.0002)
        while time.monotonic_ns() < nxt:                 # ...spin the last 0.3 ms
            pass
        try:
            if name == "baseline":
                t0 = time.monotonic_ns()
                servo.position()
                t1 = time.monotonic_ns()
                rows.append((t0, t0, t1))
            else:
                rows.append(fast_read(fd))
        except (S.ServoError, TimeoutError, ValueError):
            fails += 1
    gc.enable()
    if name == "baseline":
        port.close()
    else:
        os.close(fd)
    if rt:
        os.sched_setscheduler(0, os.SCHED_OTHER, os.sched_param(0))
    rtt = sorted((t1 - t0) / 1000 for t0, _, t1 in rows)
    wr = sorted((tw - t0) / 1000 for t0, tw, _ in rows)
    q = lambda xs, p: xs[min(len(xs) - 1, int(p * len(xs)))]
    print("%-22s n=%d fail=%d | rtt µs: min %4.0f med %4.0f p90 %4.0f p99 %5.0f p99.9 %5.0f max %6.0f "
          "sd %4.0f | write() µs med %3.0f p99 %4.0f" % (
              name, len(rows), fails, rtt[0], q(rtt, .5), q(rtt, .9), q(rtt, .99), q(rtt, .999),
              rtt[-1], statistics.pstdev(rtt), q(wr, .5), q(wr, .99)))
    return rtt


def set_idle(cpu, disable):
    base = "/sys/devices/system/cpu/cpu%d/cpuidle" % cpu
    if not os.path.isdir(base):
        return []
    changed = []
    for st in sorted(os.listdir(base)):
        if st.startswith("state") and st != "state0":
            p = os.path.join(base, st, "disable")
            with open(p) as f:
                old = f.read().strip()
            with open(p, "w") as f:
                f.write("1" if disable else "0")
            changed.append((p, old))
    return changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=5000)
    ap.add_argument("--hz", type=float, default=500)
    ap.add_argument("--cpu", type=int, default=5)
    ap.add_argument("--config", default="all")
    a = ap.parse_args()
    cfgs = ["baseline", "fast", "fast+rt", "fast+rt+pinned", "fast+rt+pinned+noidle"] \
        if a.config == "all" else a.config.split(",")
    print("%d reads per config at %.0f Hz, servo id 1, 1 Mbaud" % (a.n, a.hz))
    for c in cfgs:
        restore = []
        try:
            if "noidle" in c:
                restore = set_idle(a.cpu, True)
            run(c, a.n, a.hz, rt="rt" in c, cpu=a.cpu if "pinned" in c else None)
        finally:
            for p, old in restore:
                with open(p, "w") as f:
                    f.write(old)
            os.sched_setaffinity(0, set(range(os.cpu_count())))


if __name__ == "__main__":
    main()
