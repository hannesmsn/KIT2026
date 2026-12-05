#!/usr/bin/env python3
"""Lock onto the servo's internal position-update clock and compare timestamp methods.

The STS3215 refreshes its present-position register about once per millisecond, so a plain
read is 0..~1 ms stale. Polling back-to-back (~3 kHz) shows *when* the value changes; the
updates come from a regular internal clock, so a straight-line fit of change times against
update number gives that clock's period and phase. Every sample can then be stamped with
the instant of the update that produced it.

Methods compared on a constant-speed spin (lower jitter = better):
    t0          request time of each read
    t0-T/2      same, minus the average staleness (constant shift: same jitter as t0)
    locked      time of the servo update that produced the value (clock-locked)

    sudo python3 clock_lock_test.py --speeds 360,-360,180
"""

import argparse
import gc
import os
import sys
import time

import numpy as np

_here = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [_here, os.path.dirname(_here)]  # this folder + software/servo (sts3215.py)
import sts3215 as S  # noqa: E402
from timing_bench import REPLY_LEN, READ_POS, open_blocking  # noqa: E402


def collect(fd, seconds):
    t0s, t1s, pos, errors = [], [], [], {}
    end = time.monotonic_ns() + seconds * 1e9
    gc.collect()
    gc.disable()
    while time.monotonic_ns() < end:
        t0 = time.monotonic_ns()
        os.write(fd, READ_POS)
        buf = b""
        while len(buf) < REPLY_LEN:
            chunk = os.read(fd, REPLY_LEN - len(buf))
            if not chunk:
                break
            buf += chunk
        t1 = time.monotonic_ns()
        if len(buf) < REPLY_LEN:
            errors["timeout"] = errors.get("timeout", 0) + 1
            continue
        if buf[:3] != b"\xff\xff\x01" or buf[-1] != S._checksum(buf[2:-1]):
            errors["bad"] = errors.get("bad", 0) + 1
            errors.setdefault("examples", []).append(buf.hex())
            os.read(fd, 64)  # drain
            continue
        if buf[4]:
            errors["status 0x%02x" % buf[4]] = errors.get("status 0x%02x" % buf[4], 0) + 1
        t0s.append(t0)
        t1s.append(t1)
        pos.append(int.from_bytes(buf[5:7], "little") & 0x0FFF)
    gc.enable()
    return np.array(t0s, np.int64), np.array(t1s, np.int64), np.array(pos), errors


def unwrap(pos):
    d = (np.diff(pos) + 2048) % 4096 - 2048
    return np.concatenate([[0], np.cumsum(d)]).astype(float)


def lock_clock(t0, steps):
    """Fit the servo's update clock from value-change events.

    A change seen in read i happened between request i-1 and request i. Assign each change
    an update number k = round((mid - first) / T0) and fit mid = a + k*T (least squares),
    then refine T with the fitted value. Returns (a, T, residual_sd_us, n_changes)."""
    ch = np.nonzero(np.diff(steps) != 0)[0] + 1
    mid = (t0[ch - 1] + t0[ch]) / 2.0
    gaps = np.diff(mid)
    T = np.median(gaps[gaps > 0])
    a = mid[0]
    for _ in range(3):
        k = np.round((mid - a) / T)
        A = np.vstack([np.ones_like(k), k]).T
        (a, T), *_ = np.linalg.lstsq(A, mid, rcond=None)
    res = mid - (a + k * T)
    return a, T, res.std() / 1000, len(ch), ch


def timing_jitter_us(ts, angle_deg, speed, quant_deg=S.DEG_PER_STEP):
    """Residual sd of angle vs a smooth (cubic, per 0.1 s block) fit, converted to time,
    with the step quantisation noise removed."""
    res = []
    t = (ts - ts[0]) / 1e9
    for start in np.arange(0, t[-1], 0.1):
        m = (t >= start) & (t < start + 0.1)
        if m.sum() < 20:
            continue
        x = t[m] - start
        p = np.polyfit(x, angle_deg[m], 3)
        res.append(angle_deg[m] - np.polyval(p, x))
    r = np.concatenate(res)
    total = r.std()
    q = quant_deg / np.sqrt(12)
    timing = np.sqrt(max(total ** 2 - q ** 2, 0)) / abs(speed) * 1e6
    return timing, total / abs(speed) * 1e6


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--speeds", default="360,-360,180")
    ap.add_argument("--seconds", type=float, default=6)
    a = ap.parse_args()
    try:
        os.sched_setscheduler(0, os.SCHED_FIFO, os.sched_param(80))
    except PermissionError:
        print("warning: not real-time (run with sudo)")
    try:
        for sp in [float(x) for x in a.speeds.split(",")]:
            port = S.Port("/dev/ttyTHS1")
            S.STS3215(S.Bus(port), 1, max_speed_deg_s=400).spin(sp, acc=30)
            port.close()
            time.sleep(1.5)
            fd = open_blocking("/dev/ttyTHS1")
            t0, t1, pos, errors = collect(fd, a.seconds)
            os.close(fd)
            steps = unwrap(pos)
            ang = steps * S.DEG_PER_STEP
            dur = (t0[-1] - t0[0]) / 1e9
            speed = (ang[-1] - ang[0]) / dur
            a0, T, clk_sd, nch, ch = lock_clock(t0, steps)
            # stamp each sample with the latest update instant at or before its request
            k = np.floor((t0 - a0) / T)
            locked = (a0 + k * T).astype(np.int64)
            print("\n== spin %+.0f°/s: measured %+.1f°/s, %d reads (%.0f/s), errors %s" % (
                sp, speed, len(t0), len(t0) / dur, errors or "none"))
            print("   servo update clock: period %.1f µs (%.1f Hz), change times fit the clock "
                  "within %.0f µs sd over %d changes" % (T / 1000, 1e9 / T, clk_sd, nch))
            for name, ts in (("t0", t0), ("locked", locked)):
                timing, raw = timing_jitter_us(ts, ang, speed)
                print("   %-7s timing jitter %4.0f µs (raw residual %4.0f µs incl. step quantisation)" % (
                    name, timing, raw))
            np.savez("/tmp/clock_lock_%+d.npz" % int(sp), t0=t0, t1=t1, pos=pos)
    finally:
        port = S.Port("/dev/ttyTHS1")
        S.STS3215(S.Bus(port), 1).stop(acc=30)
        port.close()
        print("\nservo stopped")


if __name__ == "__main__":
    main()
