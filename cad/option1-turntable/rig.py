"""
Rotating three-microphone sound mapper: parametric CAD (CadQuery).

Builds the 3D-printed parts and simple placeholder models of the bought parts,
places them in one assembly, and exports:
  cad/option1-turntable/out/stl/*.stl        printable parts (one file per part)
  cad/option1-turntable/out/rig_assembly.step full assembly with colours (open in FreeCAD / Fusion / Onshape)
  cad/option1-turntable/out/rig_assembly.glb  same assembly for the web viewer

Run:  .venv/Scripts/python cad/option1-turntable/rig.py

Coordinate system (mm): z up, rotation axis = z axis.
z = 0 is the top surface of the base floor; the table is at z = -FLOOR_T.

Bought-part dimensions and their sources are listed in cad/option1-turntable/README.md.
Values marked ESTIMATE were not found in a datasheet: measure your part.
"""
import math
from pathlib import Path

import cadquery as cq

OUT = Path(__file__).parent / "out"

# --------------------------------------------------------------------------
# Bought parts
# --------------------------------------------------------------------------
# Feetech STS3215 / Waveshare ST3215 (Waveshare dimension drawing)
SERVO_L, SERVO_W = 45.22, 24.72
SERVO_BODY_H = 32.0                 # case height without horns
SERVO_SHAFT_FROM_END = 10.11        # output shaft axis from the short end
HORN_D = 19.2
HORN_HOLE_CIRCLE = 14.0             # 4 horn holes, on a 14 mm circle
HORN_TOP_ABOVE_CASE = 3.6           # ESTIMATE: 37.25 mm horn-to-horn split as 3.6 top / 1.65 bottom
IDLER_BELOW_CASE = 1.65
# bottom-face M2 holes, measured from the shaft axis
SERVO_BOTTOM_HOLES = [(18.41 - 10.11, 10.25), (18.41 - 10.11, -10.25),
                      (42.86 - 10.11, 10.25), (42.86 - 10.11, -10.25)]

# 6" square lazy-Susan bearing (Rockler / RF Parts listings)
BEARING_SQ = 152.4
BEARING_T = 7.9
BEARING_OPENING = 117.5
BEARING_BALL_CIRCLE = 139.7
BEARING_HOLE = 66.0                 # ESTIMATE: hole offset from centre, check your bearing

# Raspberry Pi Zero W (official mechanical drawing)
PIZ_L, PIZ_W = 65.0, 30.0
PIZ_HOLES = (58.0, 23.0)            # M2.5
# Adafruit Feather RP2350 (Feather form factor: 2.0" x 0.9")
FEA_L, FEA_W = 50.8, 22.86
FEA_HOLES = (45.72, 17.78)          # 2.5 mm holes
# Joy-IT RB-CAMERA-JT-V2-120 (25 x 24 x 6 mm, Pi Camera v2 hole pattern)
CAM_W, CAM_H = 25.0, 24.0
CAM_HOLE_DX = 21.0
CAM_HOLES_FROM_TOP = (2.0, 14.5)
CAM_LENS_FROM_TOP = 9.5             # ESTIMATE (Pi Camera v2 layout)
# DFRobot SEN0487 Fermion MEMS mic (18 x 12.5 mm, no mounting holes)
MIC_L, MIC_W = 18.0, 12.5
# Power bank (generic 10 000 mAh); set to yours
BANK_L, BANK_W, BANK_H = 92.0, 62.0, 22.0
# Jetson Orin Nano Super dev kit (NVIDIA kit: 100 x 79 x 21 mm incl. heatsink)
JET_L, JET_W, JET_H = 100.0, 79.0, 21.0

# --------------------------------------------------------------------------
# Printed-part design parameters
# --------------------------------------------------------------------------
FLOOR_T = 4.0
BASE_W = 180.0
WALL = 3.0
SERVO_BOSS_H = 2.5                  # lifts the case so the idler horn clears the floor
DECK_T = 4.0
DECK_OPENING = 100.0
DECK_SCREW = 82.0                   # deck-to-base screws at (+/-82, +/-82)

CASE_Z0 = SERVO_BOSS_H
HORN_TOP_Z = CASE_Z0 + SERVO_BODY_H + HORN_TOP_ABOVE_CASE      # 38.1
BEARING_Z0 = HORN_TOP_Z - BEARING_T                             # deck top
WALL_TOP_Z = BEARING_Z0 - DECK_T

HUB_D = 200.0
HUB_T = 6.0
HUB_Z0 = HORN_TOP_Z                 # hub rests on horn and bearing together
HUB_TOP = HUB_Z0 + HUB_T

INSERT_D, INSERT_DEPTH = 4.0, 5.0   # M3 x 4 heat-set insert
M3_CLEAR, M3_HEAD, M3_HEAD_DEPTH = 3.4, 6.5, 3.0

ARM_ANGLES = (90.0, 210.0, 330.0)
ARM_W, ARM_T = 18.0, 6.0
ARM_R0 = 64.0
ARM_SCREW_R = (72.0, 92.0)
MIC_RADII = (100.0, 125.0, 150.0)   # one arm set per radius is exported
MIC_RADIUS_SHOWN = 150.0
POST_H = 25.0
PAD_T = 3.0

PI_POS = (77.0, 150.0)              # (radius, angle) of board centre
FEATHER_POS = (74.0, 30.0)
STANDOFF_H = 5.0

CAM_FACING = 270.0                  # camera looks along -y
CAM_LENS_Z = 80.0                   # lens height above hub top
GANTRY_WIDTH = 30.0
GANTRY_LEG_Y = BANK_W / 2 + 2.0     # inner face of legs


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def box(x0, x1, y0, y1, z0, z1):
    return cq.Workplane("XY").box(x1 - x0, y1 - y0, z1 - z0, centered=False).translate((x0, y0, z0))


def cbox(cx, cy, z0, lx, ly, h):
    return cq.Workplane("XY").box(lx, ly, h, centered=(True, True, False)).translate((cx, cy, z0))


def cyl(x, y, z0, h, d):
    return cq.Workplane("XY").circle(d / 2).extrude(h).translate((x, y, z0))


def cone(x, y, z0, h, d0, d1):
    return cq.Workplane(obj=cq.Solid.makeCone(d0 / 2, d1 / 2, h, cq.Vector(x, y, z0), cq.Vector(0, 0, 1)))


def polar(r, deg):
    a = math.radians(deg)
    return r * math.cos(a), r * math.sin(a)


def board_xy(u, v, pos):
    """Board-local (u along long axis, v across) -> world xy.
    The long axis is tangential at the board's (radius, angle)."""
    rc, ang = pos
    cx, cy = polar(rc, ang)
    a = math.radians(ang + 90)
    return cx + u * math.cos(a) - v * math.sin(a), cy + u * math.sin(a) + v * math.cos(a)


def place_board(shape, pos, z):
    rc, ang = pos
    cx, cy = polar(rc, ang)
    return shape.rotate((0, 0, 0), (0, 0, 1), ang + 90).translate((cx, cy, z))


def rect_holes(dx, dy):
    return [(sx * dx / 2, sy * dy / 2) for sx in (-1, 1) for sy in (-1, 1)]


# --------------------------------------------------------------------------
# Printed parts
# --------------------------------------------------------------------------
def make_base():
    """Stationary base: floor, perimeter walls, servo cradle. Prints floor-down."""
    h = BASE_W / 2
    b = box(-h, h, -h, h, -FLOOR_T, 0)
    b = b.union(box(-h, h, -h, h, 0, WALL_TOP_Z).cut(box(-h + WALL, h - WALL, -h + WALL, h - WALL, 0, WALL_TOP_Z)))

    # corner blocks carrying the deck screws (M3 heat-set inserts from the top)
    for sx in (-1, 1):
        for sy in (-1, 1):
            blk = box(min(sx * (h - 14), sx * h), max(sx * (h - 14), sx * h),
                      min(sy * (h - 14), sy * h), max(sy * (h - 14), sy * h), 0, WALL_TOP_Z)
            b = b.union(blk)
            b = b.cut(cyl(sx * DECK_SCREW, sy * DECK_SCREW, WALL_TOP_Z - 8, 8, INSERT_D))

    # servo: shaft on the axis, body toward +x, screwed from below with 4x M2
    for (x, y) in SERVO_BOTTOM_HOLES:
        b = b.union(cyl(x, y, 0, SERVO_BOSS_H, 6.0))
        b = b.cut(cyl(x, y, -FLOOR_T, FLOOR_T + SERVO_BOSS_H, 2.4))
        b = b.cut(cyl(x, y, -FLOOR_T, 2.0, 4.4))          # head counterbore
    # L-shaped locating stops at the four case corners
    c = 0.3
    x0, x1 = -SERVO_SHAFT_FROM_END - c, SERVO_L - SERVO_SHAFT_FROM_END + c
    y1 = SERVO_W / 2 + c
    t, leg, hs = 2.5, 8.0, 12.0
    for xe, sx in ((x0, -1), (x1, 1)):
        for sy in (-1, 1):
            ye = sy * y1
            b = b.union(box(min(xe, xe + sx * t), max(xe, xe + sx * t),
                            min(ye - sy * leg, ye + sy * t), max(ye - sy * leg, ye + sy * t), 0, hs))
            b = b.union(box(min(xe - sx * leg, xe + sx * t), max(xe - sx * leg, xe + sx * t),
                            min(ye, ye + sy * t), max(ye, ye + sy * t), 0, hs))
    # cable slot (servo bus cable out to the bus adapter) in the -x wall
    b = b.cut(box(-h - 1, -h + WALL + 1, -20, 20, 0, 16))
    # rubber-foot recesses
    for (x, y) in rect_holes(150, 150):
        b = b.cut(cyl(x, y, -FLOOR_T, 1.0, 12.5))
    return b


def make_deck():
    """Flat square frame the bearing's lower plate bolts to. Prints flat."""
    h = BASE_W / 2
    z0 = WALL_TOP_Z
    d = box(-h, h, -h, h, z0, z0 + DECK_T)
    d = d.cut(cyl(0, 0, z0 - 1, DECK_T + 2, DECK_OPENING))
    # deck-to-base screws: 4.5 mm (oversize) holes, pan head + washer. The deck can shift
    # about 0.5 mm, so the bearing self-centres on the servo axis before these are tightened.
    # They sit outside the hub's 200 mm circle, so they stay reachable after assembly.
    for (x, y) in rect_holes(2 * DECK_SCREW, 2 * DECK_SCREW):
        d = d.cut(cyl(x, y, z0 - 1, DECK_T + 2, 4.5))
    # bearing lower plate: M3 button head from above, nut under the deck
    for (x, y) in rect_holes(2 * BEARING_HOLE, 2 * BEARING_HOLE):
        d = d.cut(cyl(x, y, z0 - 1, DECK_T + 2, M3_CLEAR))
    return d


def make_hub():
    """Rotating platform hub. Carries the electronics; prints flat."""
    z0, zt = HUB_Z0, HUB_TOP
    hub = cyl(0, 0, z0, HUB_T, HUB_D)

    # servo horn: 4x M3 through, counterbored from the top; centre hole for the horn screw
    hub = hub.cut(cyl(0, 0, z0 - 1, HUB_T + 2, 8.0))
    for k in range(4):
        x, y = polar(HORN_HOLE_CIRCLE / 2, 45 + 90 * k)
        hub = hub.cut(cyl(x, y, z0 - 1, HUB_T + 2, M3_CLEAR))
        hub = hub.cut(cyl(x, y, zt - M3_HEAD_DEPTH, M3_HEAD_DEPTH + 1, M3_HEAD))

    # bearing top plate: M3 countersunk from the top, thin nut under the top plate
    # (the nut sits in the 5.5 mm gap between the bearing plates)
    for (x, y) in rect_holes(2 * BEARING_HOLE, 2 * BEARING_HOLE):
        hub = hub.cut(cyl(x, y, z0 - 1, HUB_T + 2, M3_CLEAR))
        hub = hub.cut(cone(x, y, zt - 1.8, 1.81, M3_CLEAR, 7.0))

    # arm mounts: M3 inserts from the top
    for a in ARM_ANGLES:
        for r in ARM_SCREW_R:
            x, y = polar(r, a)
            hub = hub.cut(cyl(x, y, zt - INSERT_DEPTH, INSERT_DEPTH + 0.01, INSERT_D))

    # camera gantry feet: M3 inserts from the top
    for (x, y) in gantry_screw_xy():
        hub = hub.cut(cyl(x, y, zt - INSERT_DEPTH, INSERT_DEPTH + 0.01, INSERT_D))

    # power-bank end stop on the +x end (other end held with a hook-and-loop strap)
    hub = hub.union(box(BANK_L / 2 + 1, BANK_L / 2 + 4, -18, 18, zt, zt + 6))
    # strap slots either side of the bank, under the gantry-free -x half
    for sy in (-1, 1):
        hub = hub.cut(box(-30, -10, sy * (BANK_W / 2 + 4) - 2, sy * (BANK_W / 2 + 4) + 2, z0 - 1, zt + 1))

    # standoffs: Pi Zero W (M2.5) and Feather (M2), self-tapping pilots
    for (u, v) in rect_holes(*PIZ_HOLES):
        x, y = board_xy(u, v, PI_POS)
        hub = hub.union(cyl(x, y, zt, STANDOFF_H, 6.0)).cut(cyl(x, y, zt, STANDOFF_H + 0.01, 2.2))
    for (u, v) in rect_holes(*FEA_HOLES):
        x, y = board_xy(u, v, FEATHER_POS)
        hub = hub.union(cyl(x, y, zt, STANDOFF_H, 5.0)).cut(cyl(x, y, zt, STANDOFF_H + 0.01, 1.7))

    # cable pass-throughs next to each arm root (mic wires can run underneath if wanted)
    for a in ARM_ANGLES:
        for side in (-1, 1):
            x, y = polar(ARM_R0 - 6, a + side * 14)
            hub = hub.cut(cyl(x, y, z0 - 1, HUB_T + 2, 6.0))
    return hub


def make_arm(mic_r):
    """Mic arm, built along +x at the hub top (z = 0 is the hub top surface).
    Prints flat on its underside, column up; no supports."""
    x_tip = mic_r
    a = box(ARM_R0, x_tip, -ARM_W / 2, ARM_W / 2, 0, ARM_T)
    a = a.union(cyl(x_tip, 0, 0, ARM_T, 26.0))
    # column carrying the mic pad
    col_l, col_w = 22.0, 16.0
    a = a.union(cbox(x_tip, 0, ARM_T, col_l, col_w, POST_H))
    a = a.union(cbox(x_tip, 0, ARM_T + POST_H, 24.0, 20.0, PAD_T))
    top = ARM_T + POST_H + PAD_T
    # pocket for the 18 x 12.5 mm board, centred on the mic radius, long axis radial
    a = a.cut(cbox(x_tip, 0, top - 1.8, MIC_L + 0.4, MIC_W + 0.4, 2.0))
    # hollow column for header pins and wires, open toward the hub
    a = a.cut(box(x_tip - 8.9, x_tip + 6.0, -4.5, 4.5, ARM_T + 3, top))
    a = a.cut(box(x_tip - col_l / 2 - 1, x_tip - 4, -4.5, 4.5, ARM_T + 3, ARM_T + 14))
    # wire groove along the arm top
    a = a.cut(box(ARM_R0 + 4, x_tip - col_l / 2, -2.0, 2.0, ARM_T - 2.0, ARM_T + 0.01))
    # mounting screws, counterbored
    for r in ARM_SCREW_R:
        a = a.cut(cyl(r, 0, -1, ARM_T + 2, M3_CLEAR))
        a = a.cut(cyl(r, 0, ARM_T - 2.5, 3, M3_HEAD))
    return a


def gantry_screw_xy():
    return [(sx * 8.0, sy * (GANTRY_LEG_Y + 4 + 6)) for sx in (-1, 1) for sy in (-1, 1)]


def make_gantry():
    """Bridge over the power bank with a mast for the camera.
    Built in place (z = 0 is the hub top). Prints lying on its side (x up): no supports."""
    hw = GANTRY_WIDTH / 2
    yi = GANTRY_LEG_Y
    leg_t, foot_l, foot_t = 4.0, 12.0, 4.0
    bridge_z0 = BANK_H + 2.0
    bridge_t = 4.0
    g = cq.Workplane("XY")
    parts = [
        box(-hw, hw, -yi - leg_t, -yi, 0, bridge_z0 + bridge_t),             # legs
        box(-hw, hw, yi, yi + leg_t, 0, bridge_z0 + bridge_t),
        box(-hw, hw, -yi - leg_t - foot_l, -yi, 0, foot_t),                  # feet
        box(-hw, hw, yi, yi + leg_t + foot_l, 0, foot_t),
        box(-hw, hw, -yi - leg_t, yi + leg_t, bridge_z0, bridge_z0 + bridge_t),  # bridge
    ]
    # mast: its -y face carries the camera, lens close to the rotation axis
    mast_y0, mast_y1 = 4.0, 10.0
    board_top = CAM_LENS_Z + CAM_LENS_FROM_TOP
    mast_top = board_top + 3
    parts.append(box(-hw, hw, mast_y0, mast_y1, bridge_z0, mast_top))
    # gusset behind the mast
    gus = (cq.Workplane("YZ").polyline([(mast_y1, bridge_z0 + bridge_t), (yi, bridge_z0 + bridge_t),
                                         (mast_y1, bridge_z0 + 40)]).close()
           .extrude(4, both=True))
    parts.append(gus)
    for p in parts:
        g = g.union(p) if g.vals() else p
    # camera standoffs (4 mm) and M2 pilot holes
    for hz in CAM_HOLES_FROM_TOP:
        for sx in (-1, 1):
            z = board_top - hz
            so = cq.Workplane("XZ").circle(2.5).extrude(4).translate((sx * CAM_HOLE_DX / 2, mast_y0, z))
            g = g.union(so)
            hole = cq.Workplane("XZ").circle(0.85).extrude(20).translate((sx * CAM_HOLE_DX / 2, mast_y1 + 1, z))
            g = g.cut(hole)
    # feet holes
    for (x, y) in gantry_screw_xy():
        g = g.cut(cyl(x, y, -1, foot_t + 2, M3_CLEAR))
    # ribbon-cable window through the bridge
    g = g.cut(box(-9, 9, mast_y0 - 6, mast_y0 - 1, bridge_z0 - 1, bridge_z0 + bridge_t + 1))
    return g


# --------------------------------------------------------------------------
# Bought-part placeholders (simplified, for fit checks and the viewer)
# --------------------------------------------------------------------------
def make_servo():
    x0 = -SERVO_SHAFT_FROM_END
    body = box(x0, x0 + SERVO_L, -SERVO_W / 2, SERVO_W / 2, CASE_Z0, CASE_Z0 + SERVO_BODY_H)
    body = body.edges("|Z").fillet(2.0)
    zt = CASE_Z0 + SERVO_BODY_H
    horn = cyl(0, 0, zt, HORN_TOP_ABOVE_CASE, HORN_D)
    idler = cyl(0, 0, CASE_Z0 - IDLER_BELOW_CASE, IDLER_BELOW_CASE, HORN_D)
    for k in range(4):
        x, y = polar(HORN_HOLE_CIRCLE / 2, 45 + 90 * k)
        horn = horn.cut(cyl(x, y, zt, 5, 2.5))
    return body, horn.union(idler)


def make_bearing():
    h = BEARING_SQ / 2
    z0 = BEARING_Z0
    lower = box(-h, h, -h, h, z0, z0 + 1.2).cut(cyl(0, 0, z0 - 1, 4, BEARING_OPENING))
    upper = box(-h, h, -h, h, z0 + BEARING_T - 1.2, z0 + BEARING_T).cut(cyl(0, 0, z0, 10, BEARING_OPENING))
    race = cyl(0, 0, z0 + 1.2, BEARING_T - 2.4, BEARING_BALL_CIRCLE + 8).cut(
        cyl(0, 0, z0, 10, BEARING_BALL_CIRCLE - 8))
    for (x, y) in rect_holes(2 * BEARING_HOLE, 2 * BEARING_HOLE):
        lower = lower.cut(cyl(x, y, z0 - 1, 4, 4))
    return lower.union(race), upper


def make_pizero():
    zb = HUB_TOP + STANDOFF_H
    pcb = cbox(0, 0, 0, PIZ_L, PIZ_W, 1.6).edges("|Z").fillet(3)
    for (u, v) in rect_holes(*PIZ_HOLES):
        pcb = pcb.cut(cyl(u, v, -1, 4, 2.75))
    comps = [cbox(-2, -2, 1.6, 12, 12, 1.2),            # SoC
             cbox(-26.5, 0, 1.6, 12, 11.5, 1.4),        # micro-SD
             cbox(-20.6, -11.0, 1.6, 11.2, 7.6, 3.3),   # mini-HDMI
             cbox(9.9, -12.0, 1.6, 8, 5.6, 2.6),        # micro-USB (data)
             cbox(22.5, -12.0, 1.6, 8, 5.6, 2.6),       # micro-USB (power)
             cbox(30.0, 0, 1.6, 4.5, 17, 1.3),          # camera connector
             cbox(0, 11.5, 1.6, 51, 5, 0.3)]            # GPIO pad row
    c = comps[0]
    for p in comps[1:]:
        c = c.union(p)
    return place_board(pcb, PI_POS, zb), place_board(c, PI_POS, zb)


def make_feather():
    zb = HUB_TOP + STANDOFF_H
    pcb = cbox(0, 0, 0, FEA_L, FEA_W, 1.6).edges("|Z").fillet(2.5)
    for (u, v) in rect_holes(*FEA_HOLES):
        pcb = pcb.cut(cyl(u, v, -1, 4, 2.5))
    c = cbox(-22.4, 0, 1.6, 7.5, 9.0, 3.2).union(cbox(2, 0, 1.6, 7, 7, 0.9)).union(cbox(14, 0, 1.6, 6, 6, 0.8))
    return place_board(pcb, FEATHER_POS, zb), place_board(c, FEATHER_POS, zb)


def make_camera():
    board_top = HUB_TOP + CAM_LENS_Z + CAM_LENS_FROM_TOP
    y_back = 0.0                                          # front of the standoffs
    pcb = box(-CAM_W / 2, CAM_W / 2, y_back - 1.0, y_back, board_top - CAM_H, board_top)
    for hz in CAM_HOLES_FROM_TOP:
        for sx in (-1, 1):
            pcb = pcb.cut(cq.Workplane("XZ").circle(1.1).extrude(5)
                          .translate((sx * CAM_HOLE_DX / 2, y_back + 2, board_top - hz)))
    zc = HUB_TOP + CAM_LENS_Z
    holder = box(-4.5, 4.5, y_back - 1 - 4.0, y_back - 1, zc - 4.5, zc + 4.5)
    lens = cq.Workplane("XZ").circle(3.6).extrude(4.0).translate((0, y_back - 5.0, zc))
    return pcb, holder.union(lens)


def make_mic(mic_r, ang):
    top = HUB_TOP + ARM_T + POST_H + PAD_T
    z = top - 1.8
    pcb = cbox(0, 0, 0, MIC_L, MIC_W, 1.6)
    mems = cbox(0, 0, 1.6, 3.5, 2.65, 1.0)
    pins = cbox(-MIC_L / 2 + 1.3, 0, -6, 1.0, 7.6, 6)
    rot = lambda s: s.translate((mic_r, 0, z)).rotate((0, 0, 0), (0, 0, 1), ang)
    return rot(pcb), rot(mems.union(pins))


def make_bank():
    return cbox(0, 0, HUB_TOP, BANK_L, BANK_W, BANK_H).edges("|X").fillet(6)


def make_jetson():
    x, y, z = -225.0, 45.0, -FLOOR_T
    carrier = cbox(x, y, z + 5, JET_L, JET_W, 1.6)
    feet = [cyl(x + sx * 44, y + sy * 34, z, 5, 6) for sx in (-1, 1) for sy in (-1, 1)]
    for f in feet:
        carrier = carrier.union(f)
    ports = cbox(x - JET_L / 2 + 8, y, z + 6.6, 14, 60, 13)
    heatsink = cbox(x + 8, y, z + 9, 70, 70, JET_H - 9)
    fins = heatsink
    for i in range(-6, 7):
        fins = fins.cut(cbox(x + 8 + i * 5, y, z + 15, 1.6, 72, 20))
    return carrier.union(ports), fins


def make_adapter():
    return cbox(-130, -45, -FLOOR_T, 42, 32, 12).edges("|Z").fillet(2)


# --------------------------------------------------------------------------
# Assembly and export
# --------------------------------------------------------------------------
PRINT = cq.Color(0.93, 0.47, 0.17)       # printed parts
PRINT2 = cq.Color(0.98, 0.62, 0.30)
PRINT_BASE = cq.Color(0.32, 0.36, 0.42)
STEEL = cq.Color(0.72, 0.74, 0.77)
DARK = cq.Color(0.13, 0.13, 0.15)
PCB_GREEN = cq.Color(0.08, 0.42, 0.22)
PCB_BLACK = cq.Color(0.10, 0.10, 0.11)
PCB_BLUE = cq.Color(0.10, 0.24, 0.55)
CHIP = cq.Color(0.20, 0.20, 0.22)
METAL = cq.Color(0.85, 0.82, 0.70)


def build():
    parts = {
        "base": make_base(),
        "deck": make_deck(),
        "hub": make_hub(),
        "camera_gantry": make_gantry().translate((0, 0, HUB_TOP)),
    }
    for r in MIC_RADII:
        parts[f"mic_arm_r{int(r)}"] = make_arm(r)

    assy = cq.Assembly(name="rotating_mic_rig")
    stationary = cq.Assembly(name="stationary")
    rotating = cq.Assembly(name="rotating")

    stationary.add(parts["base"], name="base [printed]", color=PRINT_BASE)
    stationary.add(parts["deck"], name="deck [printed]", color=PRINT_BASE)
    servo_body, servo_horn = make_servo()
    stationary.add(servo_body, name="STS3215 servo", color=DARK)
    stationary.add(servo_horn, name="servo horns", color=STEEL)
    b_lower, b_upper = make_bearing()
    stationary.add(b_lower, name="lazy-Susan bearing (lower)", color=STEEL)
    jc, jh = make_jetson()
    stationary.add(jc, name="Jetson Orin Nano Super", color=PCB_GREEN)
    stationary.add(jh, name="Jetson heatsink", color=DARK)
    stationary.add(make_adapter(), name="bus servo adapter", color=PCB_BLUE)

    rotating.add(b_upper, name="lazy-Susan bearing (upper)", color=STEEL)
    rotating.add(parts["hub"], name="hub [printed]", color=PRINT)
    rotating.add(parts["camera_gantry"], name="camera gantry [printed]", color=PRINT2)
    for k, a in enumerate(ARM_ANGLES):
        arm = parts[f"mic_arm_r{int(MIC_RADIUS_SHOWN)}"].translate((0, 0, HUB_TOP)).rotate((0, 0, 0), (0, 0, 1), a)
        rotating.add(arm, name=f"mic arm {k + 1} [printed]", color=PRINT2)
        mp, mc = make_mic(MIC_RADIUS_SHOWN, a)
        rotating.add(mp, name=f"SEN0487 mic {k + 1}", color=PCB_BLUE)
        rotating.add(mc, name=f"mic {k + 1} parts", color=METAL)
    rotating.add(make_bank(), name="power bank", color=cq.Color(0.20, 0.22, 0.26))
    pp, pc = make_pizero()
    rotating.add(pp, name="Pi Zero W", color=PCB_GREEN)
    rotating.add(pc, name="Pi Zero parts", color=CHIP)
    fp, fc = make_feather()
    rotating.add(fp, name="Feather RP2350", color=PCB_BLACK)
    fc_color = cq.Color(0.75, 0.75, 0.78)
    rotating.add(fc, name="Feather parts", color=fc_color)
    cp, cl = make_camera()
    rotating.add(cp, name="Joy-IT IMX219-120 camera", color=PCB_GREEN)
    rotating.add(cl, name="camera lens", color=DARK)

    assy.add(stationary, name="stationary")
    assy.add(rotating, name="rotating")
    return parts, assy


def export(parts, assy):
    (OUT / "stl").mkdir(parents=True, exist_ok=True)
    # STL files are exported in print orientation-neutral positions: moved to z = 0
    for name, p in parts.items():
        bb = p.val().BoundingBox()
        p0 = p.translate((0, 0, -bb.zmin))
        cq.exporters.export(p0, str(OUT / "stl" / f"{name}.stl"), tolerance=0.05, angularTolerance=0.15)
    assy.export(str(OUT / "rig_assembly.step"))
    assy.export(str(OUT / "rig_assembly.glb"))


if __name__ == "__main__":
    parts, assy = build()
    for name, p in parts.items():
        bb = p.val().BoundingBox()
        print(f"{name:18s} {bb.xlen:7.1f} x {bb.ylen:7.1f} x {bb.zlen:6.1f} mm  valid={p.val().isValid()}")
    print(f"horn top / hub underside z = {HORN_TOP_Z:.2f}, hub top = {HUB_TOP:.2f}, "
          f"mic plane z = {HUB_TOP + ARM_T + POST_H + PAD_T - 0.2:.1f}, lens z = {HUB_TOP + CAM_LENS_Z:.1f}")
    export(parts, assy)
    print("exported to", OUT)
