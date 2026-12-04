#!/usr/bin/env python3
"""Find and test Feetech STS3215 servos on a Waveshare Bus Servo Adapter (A).

    python3 tools/servo_check.py            # scan bus, print ID / position / voltage / temp
    python3 tools/servo_check.py --wiggle   # also move each servo +/- ~9 deg and back

Needs: jumpers on B (USB <-> servo), external 5-7.4 V on DC+/DC- or the barrel jack,
`pip install feetech-servo-sdk`.
"""
import argparse
import glob
import sys
import time

from scservo_sdk import COMM_SUCCESS, PacketHandler, PortHandler

# STS control table (SMS/STS series)
ADDR_TORQUE_ENABLE = 40
ADDR_GOAL_ACC = 41
ADDR_GOAL_POSITION = 42
ADDR_GOAL_SPEED = 46
ADDR_PRESENT_POSITION = 56
ADDR_PRESENT_VOLTAGE = 62   # units of 0.1 V
ADDR_PRESENT_TEMP = 63      # deg C

BAUDS = [1_000_000, 500_000, 250_000, 128_000, 115_200, 76_800, 57_600, 38_400]


def find_port():
    ports = sorted(glob.glob("/dev/cu.usbmodem*") + glob.glob("/dev/cu.wchusbserial*")
                   + glob.glob("/dev/cu.usbserial*"))
    if not ports:
        sys.exit("No adapter found. Is the USB-C cable a data cable?")
    return ports[0]


def scan(port, pkt, max_id):
    found = []
    for sid in range(0, max_id + 1):
        model, res, _ = pkt.ping(port, sid)
        if res == COMM_SUCCESS:
            found.append((sid, model))
    return found


def read_status(port, pkt, sid):
    pos, r1, _ = pkt.read2ByteTxRx(port, sid, ADDR_PRESENT_POSITION)
    volt, r2, _ = pkt.read1ByteTxRx(port, sid, ADDR_PRESENT_VOLTAGE)
    temp, r3, _ = pkt.read1ByteTxRx(port, sid, ADDR_PRESENT_TEMP)
    if any(r != COMM_SUCCESS for r in (r1, r2, r3)):
        return None
    return pos, volt / 10, temp


def move_to(port, pkt, sid, goal, speed=800, acc=50):
    pkt.write1ByteTxRx(port, sid, ADDR_GOAL_ACC, acc)
    pkt.write2ByteTxRx(port, sid, ADDR_GOAL_SPEED, speed)
    pkt.write2ByteTxRx(port, sid, ADDR_GOAL_POSITION, goal)


def wiggle(port, pkt, sid, delta=100):
    start = read_status(port, pkt, sid)[0]
    pkt.write1ByteTxRx(port, sid, ADDR_TORQUE_ENABLE, 1)
    for goal in (start + delta, start - delta, start):
        goal = max(0, min(4095, goal))
        move_to(port, pkt, sid, goal)
        time.sleep(0.6)
        print(f"    goal {goal:4d} -> now {read_status(port, pkt, sid)[0]:4d}")
    pkt.write1ByteTxRx(port, sid, ADDR_TORQUE_ENABLE, 0)  # leave it limp


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default=None)
    ap.add_argument("--max-id", type=int, default=20)
    ap.add_argument("--wiggle", action="store_true")
    args = ap.parse_args()

    port_name = args.port or find_port()
    port = PortHandler(port_name)
    pkt = PacketHandler(0)  # protocol end 0 = STS
    if not port.openPort():
        sys.exit(f"Could not open {port_name}")
    print(f"Port: {port_name}")

    try:
        for baud in BAUDS:
            port.setBaudRate(baud)
            found = scan(port, pkt, args.max_id)
            if found:
                break
            print(f"  {baud:>9} baud: nothing")
        else:
            sys.exit("No servo answered. Check: external power on, jumpers on B, cable seated.")

        print(f"Found at {baud} baud:")
        for sid, model in found:
            st = read_status(port, pkt, sid)
            if st is None:
                print(f"  ID {sid}: model {model}, status read failed")
                continue
            pos, volt, temp = st
            print(f"  ID {sid}: model {model}  position {pos} ({pos * 360 / 4096:.1f} deg)"
                  f"  {volt:.1f} V  {temp} C")
            if args.wiggle:
                wiggle(port, pkt, sid)
    finally:
        port.closePort()


if __name__ == "__main__":
    main()
