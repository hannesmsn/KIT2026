#!/usr/bin/env python3
"""Simulated STS3215 on a pseudo-terminal, to test sts3215.py without hardware.

    python3 sim_servo.py            # prints e.g. /dev/pts/5
    python3 sts3215.py --port /dev/pts/5

Answers PING/READ/WRITE like a real servo (id 1, 12 V, 1:147-ish speeds), integrates
position in wheel mode, moves toward the goal in position mode. --echo makes it behave
like an adapter that echoes every packet it receives back to the host first.
"""

import argparse
import os
import select
import sys
import time
import tty

_here = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [_here, os.path.dirname(_here)]  # this folder + software/servo (sts3215.py)
from sts3215 import (REG_GOAL_POS, REG_GOAL_SPEED, REG_ID, REG_MODE, REG_MOVING,  # noqa: E402
                     REG_PRESENT_LOAD, REG_PRESENT_POS, REG_PRESENT_SPEED, REG_TEMP,
                     REG_TORQUE, REG_VOLTAGE, REG_LOCK, REG_MAX_ANGLE, _checksum, from_sm,
                     to_sm)


class SimServo:
    def __init__(self, servo_id=1):
        self.mem = bytearray(128)
        self.mem[REG_ID] = servo_id
        self.mem[REG_MAX_ANGLE:REG_MAX_ANGLE + 2] = (4095).to_bytes(2, "little")
        self.mem[REG_VOLTAGE] = 120
        self.mem[REG_TEMP] = 31
        self.mem[REG_TORQUE] = 1
        self.mem[REG_LOCK] = 1
        self.pos = 2048.0
        self.speed = 0.0
        self.t = time.monotonic()

    def u16(self, addr):
        return int.from_bytes(self.mem[addr:addr + 2], "little")

    def step(self):
        now = time.monotonic()
        dt, self.t = now - self.t, now
        if self.mem[REG_MODE] == 1:      # wheel: approach goal speed with finite acceleration
            target = from_sm(self.u16(REG_GOAL_SPEED))
            self.speed += max(-8000 * dt, min(8000 * dt, target - self.speed))
        else:                             # position: move toward goal at goal speed
            goal = self.u16(REG_GOAL_POS)
            v = max(1, self.u16(REG_GOAL_SPEED) or 2000)
            err = (goal - self.pos + 2048) % 4096 - 2048
            self.speed = max(-v, min(v, err / max(dt, 1e-3))) if abs(err) > 0.5 else 0.0
        if not self.mem[REG_TORQUE]:
            self.speed = 0.0
        self.pos = (self.pos + self.speed * dt) % 4096
        self.mem[REG_PRESENT_POS:REG_PRESENT_POS + 2] = int(self.pos).to_bytes(2, "little")
        self.mem[REG_PRESENT_SPEED:REG_PRESENT_SPEED + 2] = to_sm(int(self.speed)).to_bytes(2, "little")
        self.mem[REG_PRESENT_LOAD:REG_PRESENT_LOAD + 2] = to_sm(int(abs(self.speed) / 40), 10).to_bytes(2, "little")
        self.mem[REG_MOVING] = 1 if abs(self.speed) > 1 else 0

    def handle(self, sid, instr, params):
        """Returns the reply data, or None for no reply."""
        self.step()
        if sid != self.mem[REG_ID]:
            return None
        if instr == 0x01:
            return b""
        if instr == 0x02:
            addr, n = params[0], params[1]
            return bytes(self.mem[addr:addr + n])
        if instr == 0x03:
            addr = params[0]
            self.mem[addr:addr + len(params) - 1] = params[1:]
            return b""
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--echo", action="store_true", help="echo received packets like some adapters")
    args = ap.parse_args()
    master, slave = os.openpty()
    tty.setraw(master)
    print(os.ttyname(slave), flush=True)
    servo = SimServo()
    buf = bytearray()
    while True:
        r, _, _ = select.select([master], [], [], 0.01)
        if not r:
            servo.step()
            continue
        buf += os.read(master, 256)
        while True:
            i = buf.find(b"\xff\xff")
            if i < 0 or len(buf) < i + 4 or len(buf) < i + 4 + buf[i + 3]:
                break
            length = buf[i + 3]
            pkt = bytes(buf[i:i + 4 + length])
            del buf[:i + 4 + length]
            body = pkt[2:-1]
            if pkt[-1] != _checksum(body):
                continue
            sid, instr, params = body[0], body[2], body[3:]
            data = servo.handle(sid, instr, params)
            out = pkt if args.echo else b""
            if data is not None:
                rbody = bytes([sid, len(data) + 2, 0]) + data
                out += b"\xff\xff" + rbody + bytes([_checksum(rbody)])
            if out:
                os.write(master, out)


if __name__ == "__main__":
    main()
