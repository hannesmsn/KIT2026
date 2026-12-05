#!/usr/bin/env python3
"""Measure how well position reads can be timestamped, using a constant-speed spin.

While the servo turns at a steady speed, angle is a smooth function of time, so any timing
error of a sample shows up as an angle error (error_deg = speed * error_s). For each sample
we keep t0 (request written), t1 (reply complete) and the position, then compare candidate
timestamps:
    t0      request time
    mid     (t0 + t1) / 2
    t1      reply time
The residual from a local linear fit (+-20 ms, fitted on well-behaved samples only) gives
each candidate's timing jitter. Slow round trips tell us on which side the delay happens:
if their t0-based residual stays ~0, the extra time was spent after the servo sampled
(receive side), and t0 + constant is the better timestamp.

Also polls back-to-back for 2 s per speed to see how often the servo refreshes its
position register.

    sudo python3 spin_timing_test.py --speeds 90,180,360,-360
"""

import argparse
import gc
import os
import statistics
import sys
import time

_here = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [_here, os.path.dirname(_here)]  # this folder + software/servo (sts3215.py)
import sts3215 as S  # noqa: E402
from timing_bench import REPLY_LEN, READ_POS, open_blocking  # noqa: E402


def read_pos(fd):
    t0 = time.monotonic_ns()
    os.write(fd, READ_POS)
    buf = b""
    while len(buf) < REPLY_LEN:
        chunk = os.read(fd, REPLY_LEN - len(buf))
        if not chunk:
            raise TimeoutError
        buf += chunk
    t1 = time.monotonic_ns()
    if buf[:3] != b"\xff\xff\x01" or buf[-1] != S._checksum(buf[2:-1]):
        raise ValueError(buf.hex())
    return t0, t1, int.from_bytes(buf[5:7], "little") & 0x0FFF


def collect(fd, seconds, hz):
    rows = []
    period = 1e9 / hz if hz else 0
    nxt = time.monotonic_ns()
    end = nxt + seconds * 1e9
    gc.collect()
    gc.disable()
    while time.monotonic_ns() < end:
        if period:
            nxt += period
            while time.monotonic_ns() < nxt - 300_000:
                time.sleep(0.0002)
            while time.monotonic_ns() < nxt:
                pass
        try:
            rows.append(read_pos(fd))
        except (TimeoutError, ValueError):
            pass
    gc.enable()
    return rows


def unwrap(pos):
    out, acc = [], 0
    for i, p in enumerate(pos):
        if i:
            d = (p - pos[i - 1] + 2048) % 4096 - 2048
            acc += d
        out.append(acc)
    return out


def local_residuals(t, y, good, half_window_ns):
    """Residual of each sample vs a linear fit through the *good* neighbours within
    +-half_window (the sample itself excluded)."""
    n = len(t)
    res = [None] * n
    j0 = 0
    for i in range(n):
        while t[j0] < t[i] - half_window_ns:
            j0 += 1
        xs, ys = [], []
        j = j0
        while j < n and t[j] <= t[i] + half_window_ns:
            if j != i and good[j]:
                xs.append((t[j] - t[i]) / 1e9)
                ys.append(y[j])
            j += 1
        if len(xs) < 6:
            continue
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        sxx = sum((x - mx) ** 2 for x in xs)
        if sxx == 0:
            continue
        slope = sum((x - mx) * (yy - my) for x, yy in zip(xs, ys)) / sxx
        res[i] = y[i] - (my - slope * mx)   # fitted value at x = 0 (the sample's own time)
    return res


def analyse(rows, speed):
    t0 = [r[0] for r in rows]
    t1 = [r[1] for r in rows]
    rtt = [(b - a) / 1000 for a, b in zip(t0, t1)]
    ang = [s * S.DEG_PER_STEP for s in unwrap([r[2] for r in rows])]
    dur = (t0[-1] - t0[0]) / 1e9
    measured = (ang[-1] - ang[0]) / dur
    srt = sorted(rtt)
    p90 = srt[int(0.9 * len(srt))]
    good = [x <= p90 for x in rtt]
    out = {"speed_cmd": speed, "speed_meas": measured, "n": len(rows),
           "rtt_med": statistics.median(rtt), "rtt_p99": srt[int(0.99 * len(srt))]}
    w = abs(measured) or 1
    for name, ts in (("t0", t0), ("mid", [(a + b) // 2 for a, b in zip(t0, t1)]), ("t1", t1)):
        res = local_residuals(ts, ang, good, 20_000_000)
        g = [r for r, ok in zip(res, good) if ok and r is not None]
        slow = [(r, x) for r, x in zip(res, rtt) if r is not None and x > 2 * out["rtt_med"]]
        out[name + "_sd_us"] = statistics.pstdev(g) / w * 1e6
        # timing error of slow samples, in µs, signed so that + = timestamp too early
        out[name + "_slow_us"] = (statistics.mean(r for r, _ in slow) / measured * 1e6) if slow else None
        out["n_slow"] = len(slow)
        out["slow_extra_us"] = statistics.mean(x - out["rtt_med"] for _, x in slow) if slow else None
    return out


def refresh_rate(rows):
    """Back-to-back reads: how often does the reported position change?"""
    changes = [rows[i][0] for i in range(1, len(rows)) if rows[i][2] != rows[i - 1][2]]
    gaps = sorted((b - a) / 1000 for a, b in zip(changes, changes[1:]))
    reads_per_s = len(rows) / ((rows[-1][0] - rows[0][0]) / 1e9)
    return reads_per_s, gaps


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--speeds", default="90,180,360,-360")
    ap.add_argument("--seconds", type=float, default=10)
    ap.add_argument("--hz", type=float, default=500)
    a = ap.parse_args()
    try:
        os.sched_setscheduler(0, os.SCHED_FIFO, os.sched_param(80))
        rt = "SCHED_FIFO 80"
    except PermissionError:
        rt = "normal priority (run with sudo for real-time)"
    print("polling at %.0f Hz, %s" % (a.hz, rt))
    try:
        for sp in [float(x) for x in a.speeds.split(",")]:
            port = S.Port("/dev/ttyTHS1")
            servo = S.STS3215(S.Bus(port), 1, max_speed_deg_s=400)
            servo.spin(sp, acc=30)
            port.close()
            time.sleep(1.5)
            fd = open_blocking("/dev/ttyTHS1")
            rows = collect(fd, a.seconds, a.hz)
            fast = collect(fd, 2.0, 0)
            os.close(fd)
            r = analyse(rows, sp)
            rate, gaps = refresh_rate(fast)
            print("\n== spin %+.0f°/s: measured %+.1f°/s, %d samples, rtt median %.0f µs, p99 %.0f µs"
                  % (sp, r["speed_meas"], r["n"], r["rtt_med"], r["rtt_p99"]))
            print("   timing jitter of normal samples (1 sd): t0 %.0f µs | mid %.0f µs | t1 %.0f µs"
                  % (r["t0_sd_us"], r["mid_sd_us"], r["t1_sd_us"]))
            if r["n_slow"]:
                print("   %d slow reads (avg %.0f µs extra): their timing error t0 %+.0f µs | mid %+.0f µs | t1 %+.0f µs"
                      % (r["n_slow"], r["slow_extra_us"], r["t0_slow_us"], r["mid_slow_us"], r["t1_slow_us"]))
            q = lambda p: gaps[min(len(gaps) - 1, int(p * len(gaps)))] if gaps else float("nan")
            print("   back-to-back %.0f reads/s: position changes every %.0f µs median (p10 %.0f, p90 %.0f); "
                  "%.1f steps/ms expected" % (rate, q(.5), q(.1), q(.9), abs(r["speed_meas"]) / S.DEG_PER_STEP / 1000))
    finally:
        port = S.Port("/dev/ttyTHS1")
        S.STS3215(S.Bus(port), 1).stop(acc=30)
        port.close()
        print("\nservo stopped")


if __name__ == "__main__":
    main()
