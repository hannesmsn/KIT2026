"""
Option 1b: the turntable rig with no screws, nuts, inserts or bearing. Every part is printed (CadQuery).

Same idea as option 1 (cad/option1-turntable): the STS3215 turns a platform step by step, three SEN0487
mics face up, the power bank lies flat on the hub. Changes:
  - No lazy-Susan bearing. The hub slides on the round wall of the base (a printed plain thrust bearing).
    The servo horn centres the hub and drives it through four printed dowels.
  - Mic radius 70 mm (mics 121 mm apart). Each mic sits on its own post, no arm.
  - Joints: servo pressed into a pocket; upper deck on the hub legs by a keyhole bayonet that the bank pin
    locks; mic posts and camera mast in bayonet sockets locked by a printed key; boards on snap pins;
    camera slid into a channel; mics snapped into their pockets.
  - Feather in the middle of the deck next to the camera mast; the Pi 4 pose is a parameter (PI4_POSE).

The only metal left: the servo's own horn screw (it comes with the servo).

Exports (print orientation, no supports needed):
  cad/archive/option1b-screwless/out/stl/*.stl
  cad/archive/option1b-screwless/out/rig_screwless.step / .glb

Run:  .venv/Scripts/python cad/archive/option1b-screwless/rig_screwless.py
Coordinates as option 1: mm, z up, rotation axis = z axis, z = 0 top of the base floor.
"""
import math
import sys
from pathlib import Path

import cadquery as cq

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent.parent / "option1-turntable"))
import rig  # noqa: E402  (bought-part sizes, helpers and placeholders from option 1)
from rig import box, cbox, cyl, cone, polar, board_xy, place_board  # noqa: E402

OUT = HERE / "out"

# --------------------------------------------------------------------------
# Fit tolerances (tune after the test print; all in mm)
# --------------------------------------------------------------------------
FIT = 0.25                 # radial clearance in sliding / bayonet fits
SERVO_FIT = 0.15           # per side, servo in its pocket (snug press fit)
SNAP_BARB = 0.5            # snap-pin barb diameter over the pin
KEY_FIT = 0.12             # per side, bayonet key in its notch (friction fit)

# --------------------------------------------------------------------------
# Height stack
# --------------------------------------------------------------------------
CASE_Z0 = rig.CASE_Z0                                   # 2.5: servo case bottom
CASE_TOP = CASE_Z0 + rig.SERVO_BODY_H                   # 34.5
HORN_TOP_Z = rig.HORN_TOP_Z                             # 38.1 (ESTIMATE, see option 1)
HUB_Z0 = CASE_TOP + 1.0                                 # hub underside = top of the base wall (sliding face)
HUB_T = 8.0
HUB_TOP = HUB_Z0 + HUB_T
HORN_POCKET = HORN_TOP_Z - HUB_Z0 + 1.0                 # pocket in the hub underside, 1 mm over the horn
BANK_CLEAR = 6.0                                        # over the bank; bayonet lugs hang into this gap
UDECK_T = 7.0
UDECK_Z0 = HUB_TOP + rig.BANK_H + BANK_CLEAR
MOUNT_TOP = UDECK_Z0 + UDECK_T

# --------------------------------------------------------------------------
# Base and plain bearing
# --------------------------------------------------------------------------
FLOOR_T = 4.0
BASE_W = 180.0
RACE_R, RACE_W = 70.0, 6.0          # round wall; its top face carries the hub
RIB_T, RIB_L, RIB_H = 5.0, 16.0, 22.0

# --------------------------------------------------------------------------
# Hub
# --------------------------------------------------------------------------
HUB_D = 200.0
HORN_PIN_D = 2.4                    # printed dowel into the horn holes (ESTIMATE: horn holes taken as M3)
HORN_PIN_INTO_HORN = 3.0
LEG_SQ = 14.0
LEG_Y = rig.BANK_W / 2 + rig.RAIL_GAP + rig.RAIL_T + 2.0 + LEG_SQ / 2
LEG_XY = [(0.0, LEG_Y), (52.0, -LEG_Y), (-52.0, -LEG_Y)]
NECK_D = 6.0                        # mushroom on each leg top
CS = 2.4                            # 45 deg countersink depth (keyholes and bayonet sockets)
KEY_TURN = 12.0                     # deg the upper deck turns to lock on the legs
PIN_XY = rig.PIN_XY
PIN_SQ, PIN_CLEAR, PIN_HUB_DEPTH = rig.PIN_SQ, rig.PIN_CLEAR, 4.0

# --------------------------------------------------------------------------
# Bayonets, mic posts, camera mast, boards
# --------------------------------------------------------------------------
LUG_T = 3.0
LUG_TURN = 60.0                     # deg a foot turns (clockwise seen from above) to lock
MIC_R = 70.0
MIC_ANGLES = (30.0, 150.0, 270.0)   # camera looks along +y, between the 30 and 150 deg mics
MIC_RC, MIC_RL, MIC_LUG_DEG = 13.0, 17.0, 30.0
MIC_TOP = 34.0                      # pocket top above the upper deck
COL_L, COL_W = 24.0, 17.0           # column, radial x tangential
POCKET_D, LIP, LIP_T = 2.6, 0.4, 0.8

CAM_RC, CAM_RL, CAM_LUG_DEG = 16.0, 20.0, 30.0
CAM_LENS_Z = 80.0                   # lens height over the upper-deck top
CAM_FACING = 90.0                   # camera looks along +y
MAST_W, MAST_T = 32.0, 8.0
CAM_BACK_GAP = 3.0                  # room behind the camera board for its connector

FEATHER_POSE = (-10.0, -23.0, 0.0)  # flat on the deck, behind the camera mast
FEATHER_STANDOFF = 5.0
PI4_POSE = (53.7, -31.0, 60.0)      # between the 270 and 30 deg mics, USB-C side outward. Move freely.
PI4_STANDOFF = 10.0


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def sector(ri, ro, a_deg, w_deg, z0, h):
    """Annular sector solid between radii ri..ro, centred on angle a_deg, w_deg wide."""
    ring = cyl(0, 0, z0, h, 2 * ro).cut(cyl(0, 0, z0 - 1, h + 2, 2 * ri))
    n = 8
    a0, a1 = math.radians(a_deg - w_deg / 2), math.radians(a_deg + w_deg / 2)
    R = ro * 2
    pts = [(0, 0)] + [(R * math.cos(a0 + (a1 - a0) * i / n), R * math.sin(a0 + (a1 - a0) * i / n)) for i in range(n + 1)]
    wedge = cq.Workplane("XY").polyline(pts).close().extrude(h + 2).translate((0, 0, z0 - 1))
    return ring.intersect(wedge)


def deg_of(mm, r):
    return math.degrees(mm / r)


def snap_pin(x, y, z0, hole_d, pcb_t):
    """Split snap pin standing on a standoff top at z0: pushes through a board hole and clicks over it."""
    d = hole_d - 0.3
    p = cyl(x, y, z0, pcb_t + 0.2, d).union(cone(x, y, z0 + pcb_t + 0.2, 1.4, d + SNAP_BARB, d - 0.5))
    slot = cbox(x, y, z0 - 1.5, 0.8, d + SNAP_BARB + 1, pcb_t + 4)
    return p, slot


def placed(shape, xy, ang, z):
    return shape.rotate((0, 0, 0), (0, 0, 1), ang).translate((xy[0], xy[1], z))


# ---- bayonet (local: z = 0 is the upper-deck top, axis = local z) ----
def bayonet_foot(rc, rl, lug_deg):
    zb = -UDECK_T - LUG_T
    f = cyl(0, 0, zb, UDECK_T + LUG_T - CS + 0.01, 2 * rc).union(cone(0, 0, -CS, CS, 2 * rc, 2 * (rc + CS)))
    for k in range(3):
        f = f.union(sector(rc - 1, rl, 120 * k, lug_deg, zb, LUG_T - 0.25))
    return f


def notch_deg(rl, lug_deg):
    return lug_deg + 2 * deg_of(0.4, rl)


def bayonet_socket(rc, rl, lug_deg):
    s = cyl(0, 0, -UDECK_T - 1, UDECK_T + 2, 2 * (rc + FIT))
    s = s.union(cone(0, 0, -CS, CS, 2 * (rc + FIT), 2 * (rc + FIT + CS))).union(cyl(0, 0, -0.01, 1, 2 * (rc + FIT + CS)))
    for k in range(3):
        s = s.union(sector(rc - 1, rl + 0.4, LUG_TURN + 120 * k, notch_deg(rl, lug_deg), -UDECK_T - 1, UDECK_T + 2))
    return s


def bayonet_key(rc, rl, lug_deg, a):
    """Plug for the notch at angle a that the lug has left: stops the foot turning back."""
    w = notch_deg(rl, lug_deg) - 2 * deg_of(KEY_FIT, rl)
    body = sector(rc + FIT + 0.1, rl + 0.4 - KEY_FIT, a, w, -UDECK_T, UDECK_T)
    clear = cyl(0, 0, -UDECK_T - 1, UDECK_T + 2, 2 * (rc + FIT + 0.1)).union(
        cone(0, 0, -CS, CS + 0.01, 2 * (rc + FIT + 0.1), 2 * (rc + FIT + 0.1 + CS)))
    body = body.cut(clear)
    head = sector(rc + FIT + CS + 0.4, rl + 3.5, a, notch_deg(rl, lug_deg) + 2 * deg_of(2.0, rl), 0, 1.5)
    return body.union(head)


# --------------------------------------------------------------------------
# Printed parts
# --------------------------------------------------------------------------
def make_base():
    """Floor, round bearing wall, servo pocket. Prints floor down."""
    h = BASE_W / 2
    b = box(-h, h, -h, h, -FLOOR_T, 0).edges("|Z").fillet(8)
    ro, ri = RACE_R + RACE_W / 2, RACE_R - RACE_W / 2
    b = b.union(cyl(0, 0, 0, HUB_Z0, 2 * ro).cut(cyl(0, 0, -1, HUB_Z0 + 2, 2 * ri)))
    # ribs outside the wall, toward the corners
    for a in (45, 135, 225, 315):
        rib = (cq.Workplane("XZ").polyline([(ro - 1, 0), (ro + RIB_L, 0), (ro - 1, RIB_H)]).close()
               .extrude(RIB_T / 2, both=True).rotate((0, 0, 0), (0, 0, 1), a))
        b = b.union(rib)
    # servo: shaft on the axis, body toward +x, pressed into a pocket on a pad
    x0, x1 = -rig.SERVO_SHAFT_FROM_END - SERVO_FIT, rig.SERVO_L - rig.SERVO_SHAFT_FROM_END + SERVO_FIT
    y1 = rig.SERVO_W / 2 + SERVO_FIT
    t, wall_h = 3.0, 16.0
    b = b.union(box(x0 - t, x1 + t, -y1 - t, y1 + t, 0, wall_h).cut(box(x0, x1, -y1, y1, CASE_Z0, wall_h + 1)))
    b = b.cut(cyl(0, 0, 0.6, CASE_Z0, 22.0))                       # idler horn clears the pad
    b = b.cut(box(x1 - 1, x1 + t + 1, -y1 + 5, y1 - 5, CASE_Z0, wall_h + 1))   # cable end of the servo
    b = b.cut(box(x0 + 6, x1 - 6, -y1 - t - 1, -y1 + 1, CASE_Z0 + 4, wall_h + 1))   # finger slot to lift it out
    # servo cable out through the bearing wall (+x)
    b = b.cut(box(ri - 1, ro + 1, -10, 10, 0, 14))
    return b


def make_hub():
    """Rotating hub: slides on the base wall, carries the bank and three legs. Prints underside down."""
    z0, zt = HUB_Z0, HUB_TOP
    hub = cyl(0, 0, z0, HUB_T, HUB_D)
    hub = hub.cut(cyl(0, 0, z0 - 0.01, HORN_POCKET, rig.HORN_D + 2 * FIT + 0.1))      # servo horn
    hub = hub.cut(cyl(0, 0, z0 - 1, HUB_T + 2, 8.0))                                  # horn screw
    for k in range(4):
        x, y = polar(rig.HORN_HOLE_CIRCLE / 2, 45 + 90 * k)
        hub = hub.cut(cyl(x, y, z0 - 1, HUB_T + 2, HORN_PIN_D + 0.3))                 # dowels from the top
    # power bank: end stop (+x), side rails, hole for the locking pin (-x)
    L, W = rig.BANK_L, rig.BANK_W
    hub = hub.union(box(L / 2 + 1, L / 2 + 4, -18, 18, zt, zt + 6))
    for sy in (-1, 1):
        y_in, y_out = sy * (W / 2 + rig.RAIL_GAP), sy * (W / 2 + rig.RAIL_GAP + rig.RAIL_T)
        hub = hub.union(box(*rig.RAIL_X, min(y_in, y_out), max(y_in, y_out), zt, zt + rig.RAIL_H))
    ps = PIN_SQ + PIN_CLEAR
    hub = hub.cut(cbox(*PIN_XY, zt - PIN_HUB_DEPTH, ps, ps, PIN_HUB_DEPTH + 0.01))
    # legs, each with a mushroom head for the keyhole in the upper deck
    for (x, y) in LEG_XY:
        hub = hub.union(cbox(x, y, zt, LEG_SQ, LEG_SQ, UDECK_Z0 - zt).edges("|Z").fillet(2.5))
        neck_top = MOUNT_TOP - CS
        hub = hub.union(cyl(x, y, UDECK_Z0 - 0.01, neck_top - UDECK_Z0 + 0.02, NECK_D))
        hub = hub.union(cone(x, y, neck_top, CS, NECK_D, NECK_D + 2 * CS))
    return hub


def keyhole_cut(x, y):
    """Keyhole in the upper deck for one leg: arc slot (countersunk) from the lock position to a big hole
    KEY_TURN deg further counter-clockwise."""
    r = math.hypot(x, y)
    a0 = math.degrees(math.atan2(y, x))
    sw = NECK_D + 2 * FIT + 0.1
    c = None
    steps = 12
    for i in range(steps + 1):
        px, py = polar(r, a0 + KEY_TURN * i / steps)
        s = cyl(px, py, UDECK_Z0 - 1, UDECK_T + 2, sw).union(
            cone(px, py, MOUNT_TOP - CS, CS + 0.01, sw, sw + 2 * CS)).union(cyl(px, py, MOUNT_TOP, 1, sw + 2 * CS))
        c = s if c is None else c.union(s)
    bx, by = polar(r, a0 + KEY_TURN)
    return c.union(cyl(bx, by, UDECK_Z0 - 1, UDECK_T + 2, NECK_D + 2 * CS + 0.8))


def make_upper_deck():
    """Plate over the power bank. Prints flat, standoffs up."""
    z0, zt = UDECK_Z0, MOUNT_TOP
    d = cyl(0, 0, z0, UDECK_T, HUB_D)
    for (x, y) in LEG_XY:
        d = d.cut(keyhole_cut(x, y))
    for a in MIC_ANGLES:
        d = d.cut(placed(bayonet_socket(MIC_RC, MIC_RL, MIC_LUG_DEG), polar(MIC_R, a), a, zt))
    d = d.cut(placed(bayonet_socket(CAM_RC, CAM_RL, CAM_LUG_DEG), (0, 0), CAM_FACING, zt))
    ps = PIN_SQ + PIN_CLEAR
    d = d.cut(cbox(*PIN_XY, z0 - 1, ps, ps, UDECK_T + 2))
    for sx in (-1, 1):                                       # power-cable slots over both bank ends
        d = d.cut(box(min(sx * 80, sx * 94), max(sx * 80, sx * 94), -20, -4, z0 - 1, zt + 1))
    # boards on standoffs with snap pins
    slots = []
    for (u, v) in rig.PI4_HOLES:
        x, y = board_xy(u, v, PI4_POSE)
        d = d.union(cyl(x, y, zt, PI4_STANDOFF, 6.5))
        p, s = snap_pin(x, y, zt + PI4_STANDOFF, 2.7, 1.4)
        d = d.union(p); slots.append(s)
    for (u, v) in rig.rect_holes(*rig.FEA_HOLES):
        x, y = board_xy(u, v, FEATHER_POSE)
        d = d.union(cyl(x, y, zt, FEATHER_STANDOFF, 5.5))
        p, s = snap_pin(x, y, zt + FEATHER_STANDOFF, 2.5, 1.6)
        d = d.union(p); slots.append(s)
    for s in slots:
        d = d.cut(s)
    return d


def make_mic_post():
    """Mic post, local: z = 0 deck top, mic on the axis, +x radial outward. Prints standing, lugs down."""
    p = bayonet_foot(MIC_RC, MIC_RL, MIC_LUG_DEG)
    p = p.union(cbox(0, 0, -0.01, COL_L, COL_W, MIC_TOP + 0.01))
    # pocket for the 18 x 12.5 mm board; two lips at the radial ends hold it once pressed in
    pl, pw = rig.MIC_L + 0.4, rig.MIC_W + 0.4
    p = p.cut(cbox(0, 0, MIC_TOP - POCKET_D, pl, pw, POCKET_D + 0.01))
    for sx in (-1, 1):
        p = p.union(box(min(sx * pl / 2, sx * (pl / 2 - LIP)), max(sx * pl / 2, sx * (pl / 2 - LIP)),
                        -pw / 2 + 2, pw / 2 - 2, MIC_TOP - LIP_T, MIC_TOP))
    # pry notch on one long side, to lever the board out
    p = p.cut(box(-3, 3, pw / 2 - 0.5, COL_W / 2 + 1, MIC_TOP - POCKET_D + 0.6, MIC_TOP + 1))
    # hollow for the header pins (row at the inner end) and a window toward the rig axis for the leads
    p = p.cut(box(-8.9, 6.0, -4.5, 4.5, 6.0, MIC_TOP))
    p = p.cut(box(-COL_L / 2 - 1, -4.0, -4.5, 4.5, 6.0, 20.0))
    return p


def mic_key():
    """Key in the notch that faces the rig axis (local 180 deg)."""
    return bayonet_key(MIC_RC, MIC_RL, MIC_LUG_DEG, LUG_TURN + 120)


def make_camera_mast():
    """Camera mast, local: z = 0 deck top, camera looks along +y. Prints standing, lugs down."""
    # the socket is turned by CAM_FACING and the mast by CAM_FACING - 90, so the lugs sit 90 deg round
    m = bayonet_foot(CAM_RC, CAM_RL, CAM_LUG_DEG).rotate((0, 0, 0), (0, 0, 1), 90)
    board_top = CAM_LENS_Z + rig.CAM_LENS_FROM_TOP
    board_bot = board_top - rig.CAM_H
    top = board_top + 3.0
    ht = MAST_T / 2
    m = m.union(box(-MAST_W / 2, MAST_W / 2, -ht, ht, -0.01, top))
    # ribs: two in front flanking the ribbon path, one behind (clear of the Feather)
    for sx in (-1, 1):
        rib = (cq.Workplane("YZ").polyline([(ht - 0.5, 0), (12.0, 0), (ht - 0.5, 45.0)]).close()
               .extrude(2.0, both=True).translate((sx * 11.0, 0, 0)))
        m = m.union(rib)
    rib = (cq.Workplane("YZ").polyline([(-ht + 0.5, 0), (-10.0, 0), (-ht + 0.5, 30.0)]).close()
           .extrude(2.5, both=True))
    m = m.union(rib)
    # camera channel on the +y face: rails at both board edges, board slides down from the top
    edge = rig.CAM_W / 2 + FIT                  # 12.75
    lip = 1.5
    yb = ht + CAM_BACK_GAP                      # board back
    yf = yb + 1.0 + 0.2                         # board front + slack
    for sx in (-1, 1):
        rail = box(min(sx * (edge - lip), sx * MAST_W / 2), max(sx * (edge - lip), sx * MAST_W / 2),
                   ht - 0.5, yf + 1.5, board_bot - 4, top)
        groove = box(min(sx * (edge - lip - 0.01), sx * edge), max(sx * (edge - lip - 0.01), sx * edge),
                     yb, yf, board_bot, top + 1)
        m = m.union(rail).cut(groove)
    return m


def cam_key():
    return bayonet_key(CAM_RC, CAM_RL, CAM_LUG_DEG, LUG_TURN)


def make_bank_pin():
    """Square pin with a flat head: locks the power bank and the upper deck's turn. In place, z = 0 hub top."""
    shaft_l = PIN_HUB_DEPTH + (UDECK_Z0 - HUB_TOP) + UDECK_T - 0.5
    p = cbox(*PIN_XY, -PIN_HUB_DEPTH + 0.5, PIN_SQ, PIN_SQ, shaft_l)
    return p.union(cbox(*PIN_XY, -PIN_HUB_DEPTH + 0.5 + shaft_l, 12.0, PIN_SQ, 3.0))


def make_horn_pin():
    """Dowel, hub top -> horn hole. Built lying along x with a flat underside (prints lying: strong in shear)."""
    length = (HUB_TOP - 0.4) - (HORN_TOP_Z - HORN_PIN_INTO_HORN)
    p = cq.Workplane("YZ").circle(HORN_PIN_D / 2).extrude(length).faces("<X or >X").chamfer(0.3)
    return p.cut(box(-1, length + 1, -2, 2, -2, -HORN_PIN_D / 2 + 0.25))


def make_fit_test():
    """Small plate with the joints of the upper deck: one mic bayonet socket, a Pi and a Feather snap pin.
    Print it with one mic post and one mic key before the big parts. Local z = 0 is the plate top."""
    t = UDECK_T
    f = box(-36, 36, -24, 24, -t, 0).edges("|Z").fillet(4)
    f = f.cut(placed(bayonet_socket(MIC_RC, MIC_RL, MIC_LUG_DEG), (-12, 0), 0, 0))
    for (y, hole, pcb, h, d) in ((11, 2.7, 1.4, PI4_STANDOFF, 6.5), (-11, 2.5, 1.6, FEATHER_STANDOFF, 5.5)):
        f = f.union(cyl(24, y, 0, h, d))
        pin, slot = snap_pin(24, y, h, hole, pcb)
        f = f.union(pin).cut(slot)
    return f


# --------------------------------------------------------------------------
# Bought-part placeholders
# --------------------------------------------------------------------------
def make_mic(ang):
    zb = MOUNT_TOP + MIC_TOP - POCKET_D
    pcb = cbox(0, 0, 0, rig.MIC_L, rig.MIC_W, 1.6)
    mems = cbox(0, 0, 1.6, 3.5, 2.65, 1.0)
    pins = cbox(-rig.MIC_L / 2 + 1.3, 0, -6, 1.0, 7.6, 6)
    return placed(pcb, polar(MIC_R, ang), ang, zb), placed(mems.union(pins), polar(MIC_R, ang), ang, zb)


def make_camera():
    board_top = MOUNT_TOP + CAM_LENS_Z + rig.CAM_LENS_FROM_TOP
    yb = MAST_T / 2 + CAM_BACK_GAP
    pcb = box(-rig.CAM_W / 2, rig.CAM_W / 2, yb, yb + 1.0, board_top - rig.CAM_H, board_top)
    zc = MOUNT_TOP + CAM_LENS_Z
    holder = box(-4.5, 4.5, yb + 1.0, yb + 5.0, zc - 4.5, zc + 4.5)
    lens = cq.Workplane("XZ").circle(3.6).extrude(-4.0).translate((0, yb + 5.0, zc))
    rot = CAM_FACING - 90
    return pcb.rotate((0, 0, 0), (0, 0, 1), rot), holder.union(lens).rotate((0, 0, 0), (0, 0, 1), rot)


def make_bank():
    return cbox(0, 0, HUB_TOP, rig.BANK_L, rig.BANK_W, rig.BANK_H).edges("|X").fillet(6)


def make_pi4():
    pcb, c = rig.pi4_local()
    zb = MOUNT_TOP + PI4_STANDOFF
    return place_board(pcb, PI4_POSE, zb), place_board(c, PI4_POSE, zb)


def make_feather():
    pcb, c = rig.feather_local()
    zb = MOUNT_TOP + FEATHER_STANDOFF
    return place_board(pcb, FEATHER_POSE, zb), place_board(c, FEATHER_POSE, zb)


# --------------------------------------------------------------------------
# Assembly and export
# --------------------------------------------------------------------------
def rotate_x(shape, deg):
    return shape.rotate((0, 0, 0), (1, 0, 0), deg)


def build():
    parts = {
        "base": make_base(),
        "hub": make_hub(),
        "upper_deck": make_upper_deck(),
        "mic_post": make_mic_post(),
        "camera_mast": make_camera_mast(),
        "mic_key": mic_key(),
        "mast_key": cam_key(),
        "bank_pin": make_bank_pin().translate((0, 0, HUB_TOP)),
        "horn_pin": make_horn_pin(),
        "fit_test": make_fit_test(),
    }
    C = rig
    assy = cq.Assembly(name="screwless_mic_rig")
    st = cq.Assembly(name="stationary")
    ro = cq.Assembly(name="rotating")
    st.add(parts["base"], name="base [printed]", color=C.PRINT_BASE)
    sb, sh = C.make_servo()
    st.add(sb, name="STS3215 servo", color=C.DARK)
    st.add(sh, name="servo horns", color=C.STEEL)
    jc, jh = C.make_jetson()
    st.add(jc, name="Jetson Orin Nano Super", color=C.PCB_GREEN)
    st.add(jh, name="Jetson heatsink", color=C.DARK)
    st.add(C.make_adapter(), name="bus servo adapter", color=C.PCB_BLUE)

    ro.add(parts["hub"], name="hub [printed]", color=C.PRINT)
    ro.add(parts["upper_deck"], name="upper deck [printed]", color=C.PRINT)
    ro.add(parts["bank_pin"], name="bank pin [printed]", color=C.PRINT2)
    hp_len = (HUB_TOP - 0.4) - (HORN_TOP_Z - HORN_PIN_INTO_HORN)
    for k in range(4):
        x, y = polar(C.HORN_HOLE_CIRCLE / 2, 45 + 90 * k)
        pin = parts["horn_pin"].rotate((0, 0, 0), (0, 1, 0), -90).translate((x, y, HUB_TOP - 0.4 - hp_len))
        ro.add(pin, name=f"horn dowel {k + 1} [printed]", color=C.PRINT2)
    for k, a in enumerate(MIC_ANGLES):
        ro.add(placed(parts["mic_post"], polar(MIC_R, a), a, MOUNT_TOP), name=f"mic post {k + 1} [printed]",
               color=C.PRINT2)
        ro.add(placed(parts["mic_key"], polar(MIC_R, a), a, MOUNT_TOP), name=f"mic key {k + 1} [printed]",
               color=C.PRINT_BASE)
        mp, mc = make_mic(a)
        ro.add(mp, name=f"SEN0487 mic {k + 1}", color=C.PCB_BLUE)
        ro.add(mc, name=f"mic {k + 1} parts", color=C.METAL)
    mast_rot = CAM_FACING - 90
    ro.add(placed(parts["camera_mast"], (0, 0), mast_rot, MOUNT_TOP), name="camera mast [printed]", color=C.PRINT2)
    ro.add(placed(parts["mast_key"], (0, 0), CAM_FACING, MOUNT_TOP), name="mast key [printed]", color=C.PRINT_BASE)
    ro.add(make_bank(), name="power bank", color=cq.Color(0.20, 0.22, 0.26))
    pp, pc = make_pi4()
    ro.add(pp, name="Raspberry Pi 4", color=C.PCB_GREEN)
    ro.add(pc, name="Pi 4 parts", color=C.CHIP)
    fp, fc = make_feather()
    ro.add(fp, name="Feather RP2350", color=C.PCB_BLACK)
    ro.add(fc, name="Feather parts", color=cq.Color(0.75, 0.75, 0.78))
    cp, cl = make_camera()
    ro.add(cp, name="camera board", color=C.PCB_GREEN)
    ro.add(cl, name="camera lens", color=C.DARK)
    assy.add(st, name="stationary")
    assy.add(ro, name="rotating")
    return parts, assy


# print orientation for each STL (applied before moving the part onto z = 0)
PRINT_POSE = {
    "mic_key": lambda s: rotate_x(s, 180),         # head on the bed
    "mast_key": lambda s: rotate_x(s, 180),
    "bank_pin": lambda s: rotate_x(s, 90),         # T profile on the bed
}
QTY = {"base": 1, "hub": 1, "upper_deck": 1, "mic_post": 3, "camera_mast": 1, "mic_key": 3, "mast_key": 1,
       "bank_pin": 1, "horn_pin": 4, "fit_test": 1}


def export(parts, assy):
    (OUT / "stl").mkdir(parents=True, exist_ok=True)
    for name, p in parts.items():
        p = PRINT_POSE.get(name, lambda s: s)(p)
        bb = p.val().BoundingBox()
        p0 = p.translate((-(bb.xmin + bb.xmax) / 2, -(bb.ymin + bb.ymax) / 2, -bb.zmin))
        cq.exporters.export(p0, str(OUT / "stl" / f"{name}.stl"), tolerance=0.03, angularTolerance=0.1)
    assy.export(str(OUT / "rig_screwless.step"))
    assy.export(str(OUT / "rig_screwless.glb"))


if __name__ == "__main__":
    parts, assy = build()
    for name, p in parts.items():
        q = PRINT_POSE.get(name, lambda s: s)(p)
        bb = q.val().BoundingBox()
        print(f"{name:12s} x{QTY[name]}  {bb.xlen:6.1f} x {bb.ylen:6.1f} x {bb.zlen:6.1f} mm  valid={p.val().isValid()}")
    print(f"hub {HUB_Z0:.1f} -> {HUB_TOP:.1f}, upper deck {UDECK_Z0:.1f} -> {MOUNT_TOP:.1f}, "
          f"mic plane z = {MOUNT_TOP + MIC_TOP - POCKET_D + 2.6:.1f}, lens z = {MOUNT_TOP + CAM_LENS_Z:.1f}, "
          f"mic spacing {MIC_R * math.sqrt(3):.0f} mm")
    export(parts, assy)
    print("exported to", OUT)
