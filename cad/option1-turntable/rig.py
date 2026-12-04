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

# Raspberry Pi 4 Model B (official mechanical drawing): 85 x 56 mm, 4x M2.5 holes on 58 x 49 mm,
# 3.5 mm in from the left (SD card) end. Board-local u runs along the long axis toward the USB/Ethernet end.
PI4_L, PI4_W = 85.0, 56.0
PI4_HOLES = [(-10.0 + su * 29.0, sv * 24.5) for su in (-1, 1) for sv in (-1, 1)]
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
# Power bank: the team's, measured by hand (160 x 82 x 28 mm)
BANK_L, BANK_W, BANK_H = 160.0, 82.0, 28.0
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

HUB_L, HUB_W = 176.0, 152.0         # rounded rectangle: bank, end stop, pin and the bearing's corner holes
HUB_CORNER_R = 10.0
UDECK_D = 200.0
HUB_T = 6.0
HUB_Z0 = HORN_TOP_Z                 # hub rests on horn and bearing together
HUB_TOP = HUB_Z0 + HUB_T

# The power bank lies flat on the hub. Three hub legs carry the upper deck over it; the arms,
# boards and camera mast stand on the upper deck.
BANK_CLEAR = 4.0                    # gap over the bank (its size is only roughly known)
UDECK_T = 5.0
UDECK_Z0 = HUB_TOP + BANK_H + BANK_CLEAR
MOUNT_TOP = UDECK_Z0 + UDECK_T      # top face of the upper deck
LEG_SQ = 12.0
# Bank holder: side rails on the hub, end stop at +x, and a square pin through the upper deck
# into the hub that blocks the -x (loading) end. Pull the pin and the bank slides out.
RAIL_GAP = 0.75                     # per side, between bank and rail
RAIL_T, RAIL_H = 3.0, 8.0
RAIL_X = (-70.0, 70.0)
PIN_SQ, PIN_CLEAR = 5.0, 0.4
PIN_XY = (-(BANK_L / 2 - 1) - 1.0 - PIN_SQ / 2, 24.0)   # 1 mm past the bank's -x end
PIN_HUB_DEPTH = 4.0
# hub legs: clear of the bank's long sides, the Pi standoffs and the deck's wire holes
LEG_XY = [(0.0, BANK_W / 2 + BANK_CLEAR + 1 + LEG_SQ / 2),
          (52.0, -(BANK_W / 2 + BANK_CLEAR + 3 + LEG_SQ / 2)),
          (-52.0, -(BANK_W / 2 + BANK_CLEAR + 3 + LEG_SQ / 2))]

M3_CLEAR, M3_HEAD, M3_HEAD_DEPTH = 3.4, 6.5, 3.0
# No heat-set inserts: every threaded joint uses a standard M3 hex nut (5.5 mm across flats, 2.4 mm),
# either pressed into a hex pocket or slid into a slot from the side. Both print without supports.
NUT_AF = 5.7                        # pocket / slot width across flats (5.5 nut + 0.2 clearance)
NUT_POCKET = 2.6                    # hex pocket depth (2.4 nut + 0.2)
NUT_SLOT_H = 2.8                    # side slot height
NUT_SLOT_DEPTH = 4.0                # plastic between the mating face and the top of a side slot

ARM_ANGLES = (90.0, 210.0, 330.0)
ARM_W, ARM_T = 18.0, 6.0
ARM_R0 = 64.0
ARM_SCREW_R = (72.0, 92.0)
MIC_RADII = (100.0, 125.0, 150.0)   # one arm set per radius is exported
MIC_RADIUS_SHOWN = 150.0
POST_H = 25.0
PAD_T = 3.0

# Board poses on the upper deck: (centre x, centre y, direction of the board's u axis in degrees)
# The Pi 4 lies along y with its USB/Ethernet end toward +y. Its tall standoffs let it overhang
# the flat root of the 210 deg arm, and it stays clear of the setup B face mast (x > -15).
PI4_POSE = (-46.0, 18.5, 90.0)
PI4_STANDOFF_H = 10.0
FEATHER_POSE = (74.0 * math.cos(math.radians(30.0)), 74.0 * math.sin(math.radians(30.0)), 120.0)
STANDOFF_H = 5.0

CAM_FACING = 270.0                  # camera looks along -y
CAM_LENS_Z = 80.0                   # lens height above the upper-deck top
CAM_MAST_W = 30.0

# Holes in the hub and upper deck: save filament and let cables through. Round holes on a hex grid;
# each hole shrinks to keep HOLE_WEB of plastic to its neighbours, the rim and every screw, standoff,
# leg or rail, and is left out below HOLE_D_MIN.
HOLE_PITCH = 22.0
HOLE_WEB = 4.0
HOLE_D_MAX = HOLE_PITCH - HOLE_WEB  # 18 mm: a USB-C, micro-USB or micro-HDMI plug passes
HOLE_D_MIN = 8.0
HOLE_RIM = 6.0                      # solid band along the plate edge
MIC_SLOT_L, MIC_SLOT_W = 16.0, 7.0  # slot either side of each arm root, for the mic leads (a row of jumper plugs)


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


def board_xy(u, v, pose):
    """Board-local (u along long axis, v across) -> world xy, for a pose (cx, cy, direction of u)."""
    cx, cy, d = pose
    a = math.radians(d)
    return cx + u * math.cos(a) - v * math.sin(a), cy + u * math.sin(a) + v * math.cos(a)


def place_board(shape, pose, z):
    cx, cy, d = pose
    return shape.rotate((0, 0, 0), (0, 0, 1), d).translate((cx, cy, z))


def rect_holes(dx, dy):
    return [(sx * dx / 2, sy * dy / 2) for sx in (-1, 1) for sy in (-1, 1)]


def hex_pocket(x, y, z0, h, af=None):
    """Vertical hex prism (an M3 nut pocket), flats parallel to x."""
    af = NUT_AF if af is None else af
    return cq.Workplane("XY").polygon(6, af / math.cos(math.radians(30))).extrude(h).translate((x, y, z0))


def slot(x, y, z0, h, length, width, ang):
    """Vertical slot with round ends, `length` end to end, long axis at ang degrees."""
    return cq.Workplane("XY").slot2D(length, width, ang).extrude(h).translate((x, y, z0))


# keep-out areas for the hole pattern (2D, plan view)
def keep_seg(x0, y0, x1, y1, r):
    """Everything within r of the segment (x0, y0)-(x1, y1)."""
    return ("seg", x0, y0, x1, y1, r)


def keep_circle(x, y, r):
    return keep_seg(x, y, x, y, r)


def keep_box(cx, cy, lx, ly, ang=0.0):
    return ("box", cx, cy, lx / 2, ly / 2, ang)


def keep_slot(x, y, length, width, ang):
    dx, dy = polar((length - width) / 2, ang)
    return keep_seg(x - dx, y - dy, x + dx, y + dy, width / 2)


def keep_dist(px, py, k):
    """Distance from a point to a keep-out area (negative inside)."""
    if k[0] == "seg":
        _, x0, y0, x1, y1, r = k
        vx, vy = x1 - x0, y1 - y0
        L2 = vx * vx + vy * vy
        t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - x0) * vx + (py - y0) * vy) / L2))
        return math.hypot(px - x0 - t * vx, py - y0 - t * vy) - r
    _, cx, cy, hx, hy, ang = k
    a = math.radians(ang)
    u = (px - cx) * math.cos(a) + (py - cy) * math.sin(a)
    v = -(px - cx) * math.sin(a) + (py - cy) * math.cos(a)
    qx, qy = abs(u) - hx, abs(v) - hy
    return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0)


def rrect_inside(hx, hy, rc):
    """Distance from a point to the edge of a centred rounded rectangle (positive inside)."""
    def d(px, py):
        qx, qy = abs(px) - (hx - rc), abs(py) - (hy - rc)
        return -(math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - rc)
    return d


def hole_pattern(z0, h, inside, keeps):
    """Through holes for a plate from z0 to z0 + h. inside(x, y) is the distance to the plate edge."""
    p, holes = HOLE_PITCH, []
    row = p * math.sqrt(3) / 2
    n = int(130 / row) + 1
    for j in range(-n, n + 1):
        for i in range(-n, n + 1):
            x, y = i * p + (j % 2) * p / 2, j * row
            r = min(HOLE_D_MAX / 2, inside(x, y) - HOLE_RIM,
                    min(keep_dist(x, y, k) for k in keeps) - HOLE_WEB)
            if 2 * r >= HOLE_D_MIN:
                holes.append(cq.Solid.makeCylinder(r, h + 2, cq.Vector(x, y, z0 - 1)))
    return cq.Workplane(obj=cq.Compound.makeCompound(holes))


def nut_slot(x, y, z_top, out_deg, length):
    """Horizontal slot for an M3 nut, centred on a vertical screw at (x, y). Its top is at z_top
    (the nut is pressed up against it). It opens in direction out_deg, `length` mm from the screw axis,
    and reaches 0.6 mm past the axis so the nut can be pushed in until it lines up."""
    back = NUT_AF / 2 / math.cos(math.radians(30)) + 0.3
    s = box(-back, length, -NUT_AF / 2, NUT_AF / 2, z_top - NUT_SLOT_H, z_top)
    return s.rotate((0, 0, 0), (0, 0, 1), out_deg).translate((x, y, 0))


# --------------------------------------------------------------------------
# Printed parts
# --------------------------------------------------------------------------
def make_base():
    """Stationary base: floor, perimeter walls, servo cradle. Prints floor-down."""
    h = BASE_W / 2
    b = box(-h, h, -h, h, -FLOOR_T, 0)
    b = b.union(box(-h, h, -h, h, 0, WALL_TOP_Z).cut(box(-h + WALL, h - WALL, -h + WALL, h - WALL, 0, WALL_TOP_Z)))

    # corner blocks carrying the deck screws: M3 hole from the top, nut slid in through a slot
    # in the outer x wall (stays reachable after assembly)
    for sx in (-1, 1):
        for sy in (-1, 1):
            blk = box(min(sx * (h - 14), sx * h), max(sx * (h - 14), sx * h),
                      min(sy * (h - 14), sy * h), max(sy * (h - 14), sy * h), 0, WALL_TOP_Z)
            b = b.union(blk)
    for sx in (-1, 1):
        for sy in (-1, 1):
            x, y = sx * DECK_SCREW, sy * DECK_SCREW
            b = b.cut(cyl(x, y, WALL_TOP_Z - 12, 12.01, M3_CLEAR))
            b = b.cut(nut_slot(x, y, WALL_TOP_Z - NUT_SLOT_DEPTH, 0 if sx > 0 else 180, h - DECK_SCREW + 1))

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
    """Rotating platform hub. Carries the power bank and, on three legs, the upper deck.
    Prints flat, legs up; no supports."""
    z0, zt = HUB_Z0, HUB_TOP
    hub = box(-HUB_L / 2, HUB_L / 2, -HUB_W / 2, HUB_W / 2, z0, zt).edges("|Z").fillet(HUB_CORNER_R)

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

    # power bank: end stop on the +x end, side rails, and the blind hole for the locking pin at -x
    hub = hub.union(box(BANK_L / 2 + 1, BANK_L / 2 + 4, -18, 18, zt, zt + 6))
    for sy in (-1, 1):
        y_in = sy * (BANK_W / 2 + RAIL_GAP)
        y_out = sy * (BANK_W / 2 + RAIL_GAP + RAIL_T)
        hub = hub.union(box(*RAIL_X, min(y_in, y_out), max(y_in, y_out), zt, zt + RAIL_H))
    ps = PIN_SQ + PIN_CLEAR
    hub = hub.cut(cbox(*PIN_XY, zt - PIN_HUB_DEPTH, ps, ps, PIN_HUB_DEPTH + 0.01))

    # legs for the upper deck: M3 hole from the top, nut slid in through a slot in the leg's outer face
    leg_h = UDECK_Z0 - zt
    for (x, y) in LEG_XY:
        hub = hub.union(cbox(x, y, zt, LEG_SQ, LEG_SQ, leg_h).edges("|Z").fillet(2))
    for (x, y) in LEG_XY:
        hub = hub.cut(cyl(x, y, UDECK_Z0 - 11, 11.01, M3_CLEAR))
        hub = hub.cut(nut_slot(x, y, UDECK_Z0 - NUT_SLOT_DEPTH, 90 if y > 0 else 270, LEG_SQ / 2 + 1))

    # holes: cables come up from under the hub through them; the bank spans them
    rail_y = BANK_W / 2 + RAIL_GAP + RAIL_T / 2
    keeps = [keep_circle(0, 0, 11.0),                                   # horn and its screw heads
             keep_box(BANK_L / 2 + 2.5, 0, 3.0, 36.0),                  # end stop
             keep_box(*PIN_XY, ps, ps)]
    keeps += [keep_box(0, sy * rail_y, RAIL_X[1] - RAIL_X[0], RAIL_T) for sy in (-1, 1)]
    keeps += [keep_circle(x, y, 3.5) for (x, y) in rect_holes(2 * BEARING_HOLE, 2 * BEARING_HOLE)]
    keeps += [keep_box(x, y, LEG_SQ, LEG_SQ) for (x, y) in LEG_XY]
    return hub.cut(hole_pattern(z0, HUB_T, rrect_inside(HUB_L / 2, HUB_W / 2, HUB_CORNER_R), keeps))


def make_upper_deck():
    """Plate over the power bank, on the three hub legs. Carries the arms, Pi 4, Feather and
    camera mast. Prints flat, standoffs up; no supports."""
    z0, zt = UDECK_Z0, MOUNT_TOP
    d = cyl(0, 0, z0, UDECK_T, UDECK_D)

    # leg screws: M3 counterbored from the top
    for (x, y) in LEG_XY:
        d = d.cut(cyl(x, y, z0 - 1, UDECK_T + 2, M3_CLEAR))
        d = d.cut(cyl(x, y, zt - M3_HEAD_DEPTH, M3_HEAD_DEPTH + 1, M3_HEAD))

    # arm mounts and camera mast: M3 through holes, nut pressed into a hex pocket in the underside
    # (the underside is the bed face, so the pockets print without bridging)
    arm_xy = [polar(r, a) for a in ARM_ANGLES for r in ARM_SCREW_R]
    for (x, y) in arm_xy + cam_mast_screw_xy():
        d = d.cut(cyl(x, y, z0 - 1, UDECK_T + 2, M3_CLEAR))
        d = d.cut(hex_pocket(x, y, z0 - 0.01, NUT_POCKET + 0.01))

    # standoffs: Pi 4 (M2.5, tall) and Feather (M2), self-tapping pilots
    for (u, v) in PI4_HOLES:
        x, y = board_xy(u, v, PI4_POSE)
        d = d.union(cyl(x, y, zt, PI4_STANDOFF_H, 6.0)).cut(cyl(x, y, zt, PI4_STANDOFF_H + 0.01, 2.2))
    for (u, v) in rect_holes(*FEA_HOLES):
        x, y = board_xy(u, v, FEATHER_POSE)
        d = d.union(cyl(x, y, zt, STANDOFF_H, 5.0)).cut(cyl(x, y, zt, STANDOFF_H + 0.01, 1.7))

    # wire slots either side of each arm root (mic leads can run under the deck)
    keeps = []
    for (x, y, ang) in mic_slot_poses():
        d = d.cut(slot(x, y, z0 - 1, UDECK_T + 2, MIC_SLOT_L, MIC_SLOT_W, ang))
        keeps.append(keep_slot(x, y, MIC_SLOT_L, MIC_SLOT_W, ang))

    # square hole for the bank's locking pin
    ps = PIN_SQ + PIN_CLEAR
    d = d.cut(cbox(*PIN_XY, z0 - 1, ps, ps, UDECK_T + 2))
    keeps.append(keep_box(*PIN_XY, ps, ps))

    # power-cable slots over both ends of the bank (its USB port side is not known)
    for sx in (-1, 1):
        d = d.cut(box(min(sx * 80, sx * 94), max(sx * 80, sx * 94), -20, -4, z0 - 1, zt + 1))
        keeps.append(keep_box(sx * 87, -12, 14, 16))

    # holes everywhere else (cables, filament); the arms, mast foot, legs and standoffs stay on solid plate
    rd = UDECK_D / 2
    for a in ARM_ANGLES:
        keeps.append(keep_box(*polar((ARM_R0 + rd + 10) / 2, a), rd + 10 - ARM_R0, ARM_W, a))
    keeps.append(keep_box(0, sum(CAM_FOOT_Y) / 2, CAM_MAST_W, CAM_FOOT_Y[1] - CAM_FOOT_Y[0]))
    keeps += [keep_circle(x, y, M3_HEAD / 2) for (x, y) in LEG_XY]
    keeps += [keep_circle(*board_xy(u, v, PI4_POSE), 3.0) for (u, v) in PI4_HOLES]
    keeps += [keep_circle(*board_xy(u, v, FEATHER_POSE), 2.5) for (u, v) in rect_holes(*FEA_HOLES)]
    return d.cut(hole_pattern(z0, UDECK_T, lambda x, y: rd - math.hypot(x, y), keeps))


def mic_slot_poses():
    """(x, y, angle) of the mic-lead slots: tangential, beside each arm root, inside the arm's inner end."""
    out = []
    for a in ARM_ANGLES:
        cx, cy = polar(ARM_R0 - 8, a)
        tx, ty = polar(1.0, a + 90)
        for side in (-1, 1):
            off = side * (ARM_W / 2 + 1 + MIC_SLOT_L / 2)
            out.append((cx + off * tx, cy + off * ty, a + 90))
    return out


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


def make_bank_pin():
    """Square pin with a flat head that locks the power bank. Built in place (z = 0 at the hub top
    face, shaft down into the hub). Prints lying on its side, T profile on the bed."""
    shaft_l = PIN_HUB_DEPTH + (UDECK_Z0 - HUB_TOP) + UDECK_T - 0.5
    p = cbox(*PIN_XY, -PIN_HUB_DEPTH + 0.5, PIN_SQ, PIN_SQ, shaft_l)
    p = p.union(cbox(*PIN_XY, -PIN_HUB_DEPTH + 0.5 + shaft_l, 12.0, PIN_SQ, 3.0))
    return p


CAM_FOOT_Y = (-24.0, 26.0)


def cam_mast_screw_xy():
    """Upper-deck screw holes for the camera mast (setup B's face mast uses the same four)."""
    return [(sx * 10.0, sy * 18.0) for sx in (-1, 1) for sy in (-1, 1)]


def make_camera_mast():
    """Foot plate and mast for the camera, on the middle of the upper deck.
    Built in place (z = 0 is the upper-deck top). Prints lying on its side (x up): no supports."""
    hw = CAM_MAST_W / 2
    foot_y0, foot_y1 = CAM_FOOT_Y
    foot_t = 4.0
    # mast: its -y face carries the camera, lens close to the rotation axis
    mast_y0, mast_y1 = 4.0, 10.0
    board_top = CAM_LENS_Z + CAM_LENS_FROM_TOP
    mast_top = board_top + 3
    g = box(-hw, hw, foot_y0, foot_y1, 0, foot_t)
    g = g.union(box(-hw, hw, mast_y0, mast_y1, 0, mast_top))
    # gusset behind the mast
    gus = (cq.Workplane("YZ").polyline([(mast_y1, foot_t), (foot_y1, foot_t), (mast_y1, foot_t + 40)]).close()
           .extrude(4, both=True))
    g = g.union(gus)
    # camera standoffs (4 mm) and M2 pilot holes
    for hz in CAM_HOLES_FROM_TOP:
        for sx in (-1, 1):
            z = board_top - hz
            so = cq.Workplane("XZ").circle(2.5).extrude(4).translate((sx * CAM_HOLE_DX / 2, mast_y0, z))
            g = g.union(so)
            hole = cq.Workplane("XZ").circle(0.85).extrude(20).translate((sx * CAM_HOLE_DX / 2, mast_y1 + 1, z))
            g = g.cut(hole)
    # ribbon slot just under the camera board: the 16 mm ribbon goes through the mast to the back
    # (18 mm bridge when printed on its side)
    g = g.cut(box(-9.0, 9.0, mast_y0 - 1, mast_y1 + 1, board_top - CAM_H - 20.0, board_top - CAM_H - 2.0))
    # foot screw holes
    for (x, y) in cam_mast_screw_xy():
        g = g.cut(cyl(x, y, -1, foot_t + 2, M3_CLEAR))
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


def pi4_local():
    """Pi 4 board and main parts, board-local (u along +x toward the USB/Ethernet end, PCB bottom at z = 0).
    Positions follow the official drawing, rounded; heights are typical."""
    pcb = cbox(0, 0, 0, PI4_L, PI4_W, 1.4).edges("|Z").fillet(3)
    for (u, v) in PI4_HOLES:
        pcb = pcb.cut(cyl(u, v, -1, 4, 2.75))
    x = lambda mm: mm - PI4_L / 2          # drawing x (from the SD end) -> u
    y = lambda mm: mm - PI4_W / 2          # drawing y (from the USB-C edge) -> v
    comps = [cbox(x(29.0), y(32.0), 1.4, 15, 15, 2.4),          # SoC
             cbox(x(32.5), y(52.5), 1.4, 51, 5, 8.5),           # GPIO header
             cbox(x(77.0), y(9.0), 1.4, 17.5, 13.5, 16.0),      # USB 2.0 pair
             cbox(x(77.0), y(27.0), 1.4, 17.5, 13.5, 16.0),     # USB 3.0 pair
             cbox(x(76.5), y(45.75), 1.4, 21, 16, 13.5),        # Ethernet
             cbox(x(11.2), y(3.0), 1.4, 9, 7.5, 3.2),           # USB-C power
             cbox(x(26.0), y(3.0), 1.4, 7.5, 6.5, 3.0),         # micro-HDMI 0
             cbox(x(39.5), y(3.0), 1.4, 7.5, 6.5, 3.0),         # micro-HDMI 1
             cbox(x(45.0), y(11.5), 1.4, 4, 22, 5.5),           # camera (CSI) connector
             cbox(x(54.0), y(5.0), 1.4, 7, 12, 6.0)]            # audio jack
    c = comps[0]
    for p in comps[1:]:
        c = c.union(p)
    return pcb, c


def make_pi4():
    zb = MOUNT_TOP + PI4_STANDOFF_H
    pcb, c = pi4_local()
    return place_board(pcb, PI4_POSE, zb), place_board(c, PI4_POSE, zb)


def feather_local():
    pcb = cbox(0, 0, 0, FEA_L, FEA_W, 1.6).edges("|Z").fillet(2.5)
    for (u, v) in rect_holes(*FEA_HOLES):
        pcb = pcb.cut(cyl(u, v, -1, 4, 2.5))
    c = cbox(-22.4, 0, 1.6, 7.5, 9.0, 3.2).union(cbox(2, 0, 1.6, 7, 7, 0.9)).union(cbox(14, 0, 1.6, 6, 6, 0.8))
    return pcb, c


def make_feather():
    zb = MOUNT_TOP + STANDOFF_H
    pcb, c = feather_local()
    return place_board(pcb, FEATHER_POSE, zb), place_board(c, FEATHER_POSE, zb)


def make_camera():
    board_top = MOUNT_TOP + CAM_LENS_Z + CAM_LENS_FROM_TOP
    y_back = 0.0                                          # front of the standoffs
    pcb = box(-CAM_W / 2, CAM_W / 2, y_back - 1.0, y_back, board_top - CAM_H, board_top)
    for hz in CAM_HOLES_FROM_TOP:
        for sx in (-1, 1):
            pcb = pcb.cut(cq.Workplane("XZ").circle(1.1).extrude(5)
                          .translate((sx * CAM_HOLE_DX / 2, y_back + 2, board_top - hz)))
    zc = MOUNT_TOP + CAM_LENS_Z
    holder = box(-4.5, 4.5, y_back - 1 - 4.0, y_back - 1, zc - 4.5, zc + 4.5)
    lens = cq.Workplane("XZ").circle(3.6).extrude(4.0).translate((0, y_back - 5.0, zc))
    return pcb, holder.union(lens)


def make_mic(mic_r, ang):
    top = MOUNT_TOP + ARM_T + POST_H + PAD_T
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
    # Base and deck are left out for now (first print: check that everything on the turntable fits).
    # make_base() and make_deck() stay: camera-setups still uses them, and they come back later.
    parts = {
        "hub": make_hub(),
        "upper_deck": make_upper_deck(),
        "camera_mast": make_camera_mast().translate((0, 0, MOUNT_TOP)),
        "bank_pin": make_bank_pin().translate((0, 0, HUB_TOP)),
    }
    for r in MIC_RADII:
        parts[f"mic_arm_r{int(r)}"] = make_arm(r)

    assy = cq.Assembly(name="rotating_mic_rig")
    stationary = cq.Assembly(name="stationary")
    rotating = cq.Assembly(name="rotating")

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
    rotating.add(parts["upper_deck"], name="upper deck [printed]", color=PRINT)
    rotating.add(parts["camera_mast"], name="camera mast [printed]", color=PRINT2)
    rotating.add(parts["bank_pin"], name="bank pin [printed]", color=PRINT2)
    for k, a in enumerate(ARM_ANGLES):
        arm = parts[f"mic_arm_r{int(MIC_RADIUS_SHOWN)}"].translate((0, 0, MOUNT_TOP)).rotate((0, 0, 0), (0, 0, 1), a)
        rotating.add(arm, name=f"mic arm {k + 1} [printed]", color=PRINT2)
        mp, mc = make_mic(MIC_RADIUS_SHOWN, a)
        rotating.add(mp, name=f"SEN0487 mic {k + 1}", color=PCB_BLUE)
        rotating.add(mc, name=f"mic {k + 1} parts", color=METAL)
    rotating.add(make_bank(), name="power bank", color=cq.Color(0.20, 0.22, 0.26))
    pp, pc = make_pi4()
    rotating.add(pp, name="Raspberry Pi 4", color=PCB_GREEN)
    rotating.add(pc, name="Pi 4 parts", color=CHIP)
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
          f"upper deck {UDECK_Z0:.2f} -> {MOUNT_TOP:.2f}, "
          f"mic plane z = {MOUNT_TOP + ARM_T + POST_H + PAD_T - 0.2:.1f}, lens z = {MOUNT_TOP + CAM_LENS_Z:.1f}")
    export(parts, assy)
    print("exported to", OUT)
