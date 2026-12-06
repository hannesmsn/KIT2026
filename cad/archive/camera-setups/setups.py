"""
Camera/mic setups B, C and D for the rotating three-mic sound mapper (CadQuery).

Setup A is option 1 (cad/option1-turntable): flat turntable, mics facing up, camera facing out.
This script reuses option 1's parts and constants (imported from rig.py) and adds:

  B  panning face   The three mics and the camera all face the same way, in a vertical triangle
                    (r = 100 mm) on a mast. The option 1 turntable pans the whole face.
                    New prints: face_mast, face_spider, camera_post. Reused: base, deck, hub, upper_deck,
                    3x mic_arm_r100.
  C  spinning face  The same face (spider, arms, camera post) sits straight on the servo horn and turns
                    about the camera axis, like a commercial acoustic camera. No lazy-Susan bearing;
                    all electronics stay on the stand; the power bank lies on the table beside it.
                    New print: spin_stand.
  D  raised mic     Option 1 with one arm replaced by a tall one (mic 80 mm higher), so the mic
                    plane tilts. New print: mic_arm_r150_tall.

Exports, for each setup X:
  cad/archive/camera-setups/out/stl/*.stl            new printable parts (option 1 parts are in option 1's folder)
  cad/archive/camera-setups/out/setup_X.step / .glb  full assembly

Run:  .venv/Scripts/python cad/archive/camera-setups/setups.py

Coordinates (mm), z up. B and D: same origin as option 1 (z = 0 top of base floor, rotation axis = z).
C: z = 0 is the table, the rotation axis is horizontal along y at height SPIN_AXIS_Z, the face looks along -y.
"""
import contextlib
import math
import sys
from pathlib import Path

import cadquery as cq

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent.parent / "option1-turntable"))
import rig  # noqa: E402  (option 1)
from rig import box, cbox, cyl, polar, rect_holes  # noqa: E402

OUT = HERE / "out"

# --------------------------------------------------------------------------
# Face (B and C): a vertical triangle of mics, camera at the centre, all facing forward
# Built in face-local coordinates: x right, y up, z forward (out of the face, toward the scene).
# --------------------------------------------------------------------------
FACE_R = 100.0                      # mic radius in the face plane (pairs 173 mm apart)
FACE_ANGLES = (90.0, 210.0, 330.0)  # one mic on top, two below
SPIDER_T = 7.0                      # plate thickness
SPIDER_HUB_D = 64.0
SPOKE_W = 22.0
SPOKE_END_R = 96.0                  # spoke ends (round) at this radius; arm screws at 72 and 92
BOSS = 30.0                         # square boss on the back: mast or servo horn mounts here
BOSS_T = 8.0
MAST_SCREWS = rect_holes(20.0, 20.0)        # back of the boss, M3 nuts in side slots (setup B)
CAMPOST_SCREW_X = 22.0                       # front of the plate, M3 nuts in pockets on the back (camera post)
MIC_FRONT_Z = rig.ARM_T + rig.POST_H + rig.PAD_T - 0.2 + 1.0   # MEMS top above the spider front
CAM_BOARD_FRONT_Z = 34.0            # camera board front face, level with the mic boards
CAM_STANDOFF = 4.0

# B: face on a mast on the option 1 upper deck. Face centre height above the upper-deck top:
FACE_CENTRE_ABOVE_DECK = 95.0       # lowest mics then clear the Pi 4 and Feather
SPIDER_FRONT_Y = 33.8               # puts the mic plane on the rotation axis (y ~ 0)

# C: spin stand. Mic plane at y ~ 0, rotation axis along y.
SPIN_AXIS_Z = 135.0                 # lowest mic position still clears the base plate
STAND_PLATE_T = 5.0
TOWER_T = 6.0
TOWER_HALF_W = 37.0
C_PI4_Z = 55.0                      # Pi 4 board centre height on the tower back
C_FEATHER_Z = 130.5

# D: one tall arm
TALL_EXTRA = 80.0                   # extra column height for one mic
TALL_ARM_ANGLE = 90.0               # the arm behind the camera


@contextlib.contextmanager
def post_height(h):
    old = rig.POST_H
    rig.POST_H = h
    try:
        yield
    finally:
        rig.POST_H = old


def face_to_world(shape, origin):
    """face-local (x right, y up, z forward) -> world (x, z up, -y forward), then move to origin."""
    return shape.rotate((0, 0, 0), (1, 0, 0), 90).translate(origin)


# --------------------------------------------------------------------------
# New printed parts
# --------------------------------------------------------------------------
def make_spider():
    """Face plate: hub disc + three spokes for the option 1 arms. Face-local, front face at z = 0.
    Prints flat on its front face, boss up; no supports."""
    t = SPIDER_T
    s = cyl(0, 0, -t, t, SPIDER_HUB_D)
    for a in FACE_ANGLES:
        spoke = box(0, SPOKE_END_R, -SPOKE_W / 2, SPOKE_W / 2, -t, 0).union(cyl(SPOKE_END_R, 0, -t, t, SPOKE_W))
        s = s.union(spoke.rotate((0, 0, 0), (0, 0, 1), a))
    s = s.union(cbox(0, 0, -t - BOSS_T, BOSS, BOSS, BOSS_T).edges("|Z").fillet(3))
    # arm mounts: M3 through holes, nut in a hex pocket on the back (open on top while printing)
    for a in FACE_ANGLES:
        for r in rig.ARM_SCREW_R:
            x, y = polar(r, a)
            s = s.cut(cyl(x, y, -t - 1, t + 2, rig.M3_CLEAR))
            s = s.cut(rig.hex_pocket(x, y, -t - 0.01, rig.NUT_POCKET + 0.01))
        # wire holes at the arm roots, to run mic leads behind the face
        for side in (-1, 1):
            x, y = polar(rig.ARM_R0 - 8, a + side * 16)
            s = s.cut(cyl(x, y, -t - 1, t + 2, 6.0))
    # servo horn (setup C): 4x M3 on a 14 mm circle, counterbored from the front; centre hole
    s = s.cut(cyl(0, 0, -t - BOSS_T - 1, t + BOSS_T + 2, 8.0))
    for k in range(4):
        x, y = polar(rig.HORN_HOLE_CIRCLE / 2, 45 + 90 * k)
        s = s.cut(cyl(x, y, -t - BOSS_T - 1, t + BOSS_T + 2, rig.M3_CLEAR))
        s = s.cut(cyl(x, y, -rig.M3_HEAD_DEPTH, rig.M3_HEAD_DEPTH + 1, rig.M3_HEAD))
    # mast mount (setup B): M3 holes in the back of the boss, nuts slid in from the boss sides (+/-x)
    for (x, y) in MAST_SCREWS:
        s = s.cut(cyl(x, y, -t - BOSS_T - 0.01, 9.0, rig.M3_CLEAR))
        z_top = -t - BOSS_T + rig.NUT_SLOT_DEPTH + rig.NUT_SLOT_H     # 4 mm of boss behind the nut
        s = s.cut(rig.nut_slot(x, y, z_top, 0 if x > 0 else 180, BOSS / 2 - abs(x) + 1))
    # camera post: M3 through holes, nut in a hex pocket on the back of the plate
    for sx in (-1, 1):
        s = s.cut(cyl(sx * CAMPOST_SCREW_X, 0, -t - 1, t + 2, rig.M3_CLEAR))
        s = s.cut(rig.hex_pocket(sx * CAMPOST_SCREW_X, 0, -t - 0.01, rig.NUT_POCKET + 0.01))
    # ribbon slot for the camera cable, below the boss
    s = s.cut(box(-9, 9, -BOSS / 2 - 7, -BOSS / 2 - 2, -t - 1, 1))
    return s


def make_camera_post():
    """Holds the camera at the face centre, board front level with the mics. Face-local.
    Prints standing on its base plate; no supports."""
    p = cbox(0, 0, 0, 2 * CAMPOST_SCREW_X + 12, 12, 4).edges("|Z").fillet(3)
    z_plate = CAM_BOARD_FRONT_Z - 1.0 - CAM_STANDOFF - 3.0
    p = p.union(cbox(0, 0, 4, 14, 12, z_plate - 4))
    top = rig.CAM_LENS_FROM_TOP                       # lens on the axis
    plate = box(-rig.CAM_W / 2, rig.CAM_W / 2, top - rig.CAM_H, top, z_plate, z_plate + 3)
    p = p.union(plate)
    for hz in rig.CAM_HOLES_FROM_TOP:
        for sx in (-1, 1):
            x, y = sx * rig.CAM_HOLE_DX / 2, top - hz
            p = p.union(cyl(x, y, z_plate + 3, CAM_STANDOFF, 5.0))
            p = p.cut(cyl(x, y, z_plate - 1, CAM_STANDOFF + 5, 1.7))
    for sx in (-1, 1):
        p = p.cut(cyl(sx * CAMPOST_SCREW_X, 0, -1, 6, rig.M3_CLEAR))
    return p


def make_face_mast():
    """Setup B: foot plate on the four upper-deck camera-mast inserts and a post that carries the face.
    Built in place, z = 0 is the upper-deck top. Prints on its side (x up)."""
    hw = 15.0
    post_y0 = SPIDER_FRONT_Y + SPIDER_T + BOSS_T       # 48.8: back of the spider boss
    post_y1 = post_y0 + 12.0
    zc = FACE_CENTRE_ABOVE_DECK
    m = box(-hw, hw, rig.CAM_FOOT_Y[0], post_y1, 0, 4)             # foot
    m = m.union(box(-hw, hw, post_y0, post_y1, 0, zc + 22))        # post
    gus = (cq.Workplane("YZ").polyline([(post_y0, 4), (post_y0, 60), (22, 4)]).close()
           .extrude(2, both=True))
    m = m.union(gus)
    for (x, y) in rig.cam_mast_screw_xy():
        m = m.cut(cyl(x, y, -1, 6, rig.M3_CLEAR))
    # face screws: through the post along y, counterbored at the back
    for (x, dz) in MAST_SCREWS:
        hole = cq.Workplane("XZ").circle(rig.M3_CLEAR / 2).extrude(-20).translate((x, post_y0 - 1, zc + dz))
        cb = cq.Workplane("XZ").circle(rig.M3_HEAD / 2).extrude(-4).translate((x, post_y1 - 3, zc + dz))
        m = m.cut(hole).cut(cb)
    return m


def make_spin_stand():
    """Setup C: base plate, tower that holds the servo with its shaft horizontal, gussets.
    World coordinates, z = 0 table. Prints plate down; the horn opening is a teardrop (no supports)."""
    yt = spin_tower_y()
    zc = SPIN_AXIS_Z
    hw = TOWER_HALF_W
    y0, y1 = yt - 80.0, yt + 118.0
    s = box(-80, 80, y0, y1, 0, STAND_PLATE_T)
    s = s.union(box(-hw, hw, yt, yt + TOWER_T, 0, zc + 25))
    for sx in (-1, 1):
        g = (cq.Workplane("YZ").polyline([(yt + TOWER_T, STAND_PLATE_T), (yt + TOWER_T, 110),
                                           (yt + 90, STAND_PLATE_T)]).close()
             .extrude(2).translate((sx * (hw - 2) - 1, 0, 0)))
        s = s.union(g)
    # idler-horn clearance: teardrop through the tower (point up)
    r = 11.0
    td = (cq.Workplane("XZ").circle(r).extrude(-20)
          .union(cq.Workplane("XZ").polyline([(-r * 0.707, r * 0.707), (0, r * 1.414), (r * 0.707, r * 0.707)])
                 .close().extrude(-20))
          .translate((0, yt - 1, zc)))
    s = s.cut(td)
    # servo bottom-face M2 holes: body hangs below the shaft, long axis along -z
    for (u, v) in rig.SERVO_BOTTOM_HOLES:
        s = s.cut(cq.Workplane("XZ").circle(1.2).extrude(-20).translate((v, yt - 1, zc - u)))
        s = s.cut(cq.Workplane("XZ").circle(2.2).extrude(-3).translate((v, yt + TOWER_T - 2, zc - u)))
    # boards on the back of the tower: Pi 4 (long axis vertical, USB end up) and Feather above it
    for (bx, bz, holes, pilot, d) in ((0, C_PI4_Z, rig.PI4_HOLES, 2.2, 6.0),
                                      (0, C_FEATHER_Z, rect_holes(*rig.FEA_HOLES), 1.7, 5.0)):
        for (hu, hv) in holes:
            x, z = bx + hv, bz + hu
            so = cq.Workplane("XZ").circle(d / 2).extrude(-rig.STANDOFF_H).translate((x, yt + TOWER_T, z))
            pl = cq.Workplane("XZ").circle(pilot / 2).extrude(-rig.STANDOFF_H - 3).translate((x, yt + TOWER_T - 2, z))
            s = s.union(so).cut(pl)
    # wire notch in the tower edge for the mic leads and camera ribbon
    s = s.cut(box(hw - 8, hw + 1, yt - 1, yt + TOWER_T + 1, zc - 50, zc - 30))
    s = s.cut(box(-hw - 1, -hw + 8, yt - 1, yt + TOWER_T + 1, zc - 50, zc - 30))
    # rubber-foot recesses
    for x in (-68, 68):
        for y in (y0 + 12, y1 - 12):
            s = s.cut(cyl(x, y, -0.01, 1.0, 12.5))
    return s


def make_tall_arm():
    with post_height(rig.POST_H + TALL_EXTRA):
        return rig.make_arm(rig.MIC_RADIUS_SHOWN)


# --------------------------------------------------------------------------
# geometry helpers
# --------------------------------------------------------------------------
def spin_tower_y():
    """Tower front face y for setup C, chosen so that the mic plane lands at y ~ 0 (as in B)."""
    horn_top_from_tower = rig.SERVO_BODY_H + rig.HORN_TOP_ABOVE_CASE
    return SPIDER_FRONT_Y + SPIDER_T + BOSS_T + horn_top_from_tower


def face_bought(origin):
    """Camera, lens and the three mics on the face, as (shape, name, colour) in world coordinates."""
    out = []
    top = rig.CAM_LENS_FROM_TOP
    z_back = CAM_BOARD_FRONT_Z - 1.0
    pcb = box(-rig.CAM_W / 2, rig.CAM_W / 2, top - rig.CAM_H, top, z_back, z_back + 1.0)
    for hz in rig.CAM_HOLES_FROM_TOP:
        for sx in (-1, 1):
            pcb = pcb.cut(cyl(sx * rig.CAM_HOLE_DX / 2, top - hz, z_back - 1, 3, 2.2))
    lens = cbox(0, 0, CAM_BOARD_FRONT_Z, 9, 9, 4).union(cyl(0, 0, CAM_BOARD_FRONT_Z + 4, 3.0, 7.2))
    out.append((face_to_world(pcb, origin), "Joy-IT IMX219-120 camera", rig.PCB_GREEN))
    out.append((face_to_world(lens, origin), "camera lens", rig.DARK))
    for k, a in enumerate(FACE_ANGLES):
        mp, mc = rig.make_mic(FACE_R, a)
        mp = mp.translate((0, 0, -rig.MOUNT_TOP))
        mc = mc.translate((0, 0, -rig.MOUNT_TOP))
        out.append((face_to_world(mp, origin), f"SEN0487 mic {k + 1}", rig.PCB_BLUE))
        out.append((face_to_world(mc, origin), f"mic {k + 1} parts", rig.METAL))
    return out


def face_printed(origin, parts):
    """Spider, camera post and three r100 arms on the face, world coordinates."""
    out = [(face_to_world(parts["face_spider"], origin), "face spider [printed]", rig.PRINT),
           (face_to_world(parts["camera_post"], origin), "camera post [printed]", rig.PRINT2)]
    arm = rig.make_arm(FACE_R)
    for k, a in enumerate(FACE_ANGLES):
        out.append((face_to_world(arm.rotate((0, 0, 0), (0, 0, 1), a), origin), f"mic arm {k + 1} [printed]", rig.PRINT2))
    return out


def option1_stationary(assy):
    assy.add(rig.make_base(), name="base [printed]", color=rig.PRINT_BASE)
    assy.add(rig.make_deck(), name="deck [printed]", color=rig.PRINT_BASE)
    body, horn = rig.make_servo()
    assy.add(body, name="STS3215 servo", color=rig.DARK)
    assy.add(horn, name="servo horns", color=rig.STEEL)
    lower, _ = rig.make_bearing()
    assy.add(lower, name="lazy-Susan bearing (lower)", color=rig.STEEL)
    station(assy)


def station(assy, at=(0, 0, 0)):
    jc, jh = rig.make_jetson()
    assy.add(jc.translate(at), name="Jetson Orin Nano Super", color=rig.PCB_GREEN)
    assy.add(jh.translate(at), name="Jetson heatsink", color=rig.DARK)
    assy.add(rig.make_adapter().translate(at), name="bus servo adapter", color=rig.PCB_BLUE)


def option1_hub_electronics(rot):
    _, upper = rig.make_bearing()
    rot.add(upper, name="lazy-Susan bearing (upper)", color=rig.STEEL)
    rot.add(rig.make_hub(), name="hub [printed]", color=rig.PRINT)
    rot.add(rig.make_upper_deck(), name="upper deck [printed]", color=rig.PRINT)
    rot.add(rig.make_bank(), name="power bank", color=cq.Color(0.20, 0.22, 0.26))
    pp, pc = rig.make_pi4()
    rot.add(pp, name="Raspberry Pi 4", color=rig.PCB_GREEN)
    rot.add(pc, name="Pi 4 parts", color=rig.CHIP)
    fp, fc = rig.make_feather()
    rot.add(fp, name="Feather RP2350", color=rig.PCB_BLACK)
    rot.add(fc, name="Feather parts", color=cq.Color(0.75, 0.75, 0.78))


# --------------------------------------------------------------------------
# Assemblies
# --------------------------------------------------------------------------
def build_parts():
    return {
        "face_spider": make_spider(),
        "camera_post": make_camera_post(),
        "face_mast": make_face_mast(),
        "spin_stand": make_spin_stand(),
        "mic_arm_r150_tall": make_tall_arm(),
    }


def build_b(parts):
    assy, st, rot = cq.Assembly(name="setup_B"), cq.Assembly(name="stationary"), cq.Assembly(name="rotating")
    option1_stationary(st)
    option1_hub_electronics(rot)
    rot.add(parts["face_mast"].translate((0, 0, rig.MOUNT_TOP)), name="face mast [printed]", color=rig.PRINT2)
    origin = (0, SPIDER_FRONT_Y, rig.MOUNT_TOP + FACE_CENTRE_ABOVE_DECK)
    for shape, name, color in face_printed(origin, parts) + face_bought(origin):
        rot.add(shape, name=name, color=color)
    assy.add(st, name="stationary")
    assy.add(rot, name="rotating")
    return assy


def build_c(parts):
    assy, st, rot = cq.Assembly(name="setup_C"), cq.Assembly(name="stationary"), cq.Assembly(name="rotating")
    yt, zc = spin_tower_y(), SPIN_AXIS_Z
    st.add(parts["spin_stand"], name="spin stand [printed]", color=rig.PRINT_BASE)
    # servo: bottom face on the tower, shaft along -y at the axis, body hanging below the shaft
    x0 = -rig.SERVO_SHAFT_FROM_END
    body = box(-rig.SERVO_W / 2, rig.SERVO_W / 2, yt - rig.SERVO_BODY_H, yt, zc - (x0 + rig.SERVO_L), zc - x0)
    body = body.edges("|Y").fillet(2.0)
    horn = (cq.Workplane("XZ").circle(rig.HORN_D / 2).extrude(rig.HORN_TOP_ABOVE_CASE)
            .translate((0, yt - rig.SERVO_BODY_H, zc)))
    idler = cq.Workplane("XZ").circle(rig.HORN_D / 2).extrude(-rig.IDLER_BELOW_CASE).translate((0, yt, zc))
    st.add(body, name="STS3215 servo", color=rig.DARK)
    st.add(idler, name="servo idler horn", color=rig.STEEL)
    # the power bank does not turn here: it lies on the table beside the stand
    st.add(rig.make_bank().rotate((0, 0, 0), (0, 0, 1), 90)
           .translate((80 + 10 + rig.BANK_W / 2, yt + 20, -rig.HUB_TOP)),
           name="power bank", color=cq.Color(0.20, 0.22, 0.26))
    # boards on the tower back, facing +y: board-local u -> z (up), v -> x, component side -> +y
    yb = yt + TOWER_T + rig.STANDOFF_H
    for (z, mk, nm, cols) in ((C_PI4_Z, rig.pi4_local, "Raspberry Pi 4", (rig.PCB_GREEN, rig.CHIP)),
                              (C_FEATHER_Z, rig.feather_local, "Feather RP2350",
                               (rig.PCB_BLACK, cq.Color(0.75, 0.75, 0.78)))):
        names = (nm, "Pi 4 parts" if nm == "Raspberry Pi 4" else nm + " parts")
        for shp, name, col in zip(mk(), names, cols):
            st.add(shp.rotate((0, 0, 0), (1, 1, 1), -120).translate((0, yb, z)), name=name, color=col)
    station(st, at=(60, 230, 0))
    rot.add(horn, name="servo horn", color=rig.STEEL)
    origin = (0, SPIDER_FRONT_Y, zc)
    for shape, name, color in face_printed(origin, parts) + face_bought(origin):
        rot.add(shape, name=name, color=color)
    assy.add(st, name="stationary")
    assy.add(rot, name="rotating")
    return assy


def build_d(parts):
    assy, st, rot = cq.Assembly(name="setup_D"), cq.Assembly(name="stationary"), cq.Assembly(name="rotating")
    option1_stationary(st)
    option1_hub_electronics(rot)
    rot.add(rig.make_camera_mast().translate((0, 0, rig.MOUNT_TOP)), name="camera mast [printed]", color=rig.PRINT2)
    cp, cl = rig.make_camera()
    rot.add(cp, name="Joy-IT IMX219-120 camera", color=rig.PCB_GREEN)
    rot.add(cl, name="camera lens", color=rig.DARK)
    std = rig.make_arm(rig.MIC_RADIUS_SHOWN)
    for k, a in enumerate(rig.ARM_ANGLES):
        tall = a == TALL_ARM_ANGLE
        arm = (parts["mic_arm_r150_tall"] if tall else std).translate((0, 0, rig.MOUNT_TOP))
        rot.add(arm.rotate((0, 0, 0), (0, 0, 1), a),
                name=f"mic arm {k + 1}{' tall' if tall else ''} [printed]", color=rig.PRINT2)
        with post_height(rig.POST_H + (TALL_EXTRA if tall else 0)):
            mp, mc = rig.make_mic(rig.MIC_RADIUS_SHOWN, a)
        rot.add(mp, name=f"SEN0487 mic {k + 1}", color=rig.PCB_BLUE)
        rot.add(mc, name=f"mic {k + 1} parts", color=rig.METAL)
    assy.add(st, name="stationary")
    assy.add(rot, name="rotating")
    return assy


def build():
    parts = build_parts()
    return parts, {"B": build_b(parts), "C": build_c(parts), "D": build_d(parts)}


def mic_positions():
    """Mic MEMS centres (world, mm) per setup at scan angle 0, for the coverage study and the viewer."""
    zf = MIC_FRONT_Z
    b_origin = (0, SPIDER_FRONT_Y, rig.MOUNT_TOP + FACE_CENTRE_ABOVE_DECK)
    c_origin = (0, SPIDER_FRONT_Y, SPIN_AXIS_Z)
    face = lambda o: [(o[0] + FACE_R * math.cos(math.radians(a)), o[1] - zf,
                       o[2] + FACE_R * math.sin(math.radians(a))) for a in FACE_ANGLES]
    zt = rig.MOUNT_TOP + rig.ARM_T + rig.POST_H + rig.PAD_T - 0.2 + 1.0
    turn = lambda extra: [(*polar(rig.MIC_RADIUS_SHOWN, a), zt + (extra if a == TALL_ARM_ANGLE else 0))
                          for a in rig.ARM_ANGLES]
    return {"A": turn(0), "B": face(b_origin), "C": face(c_origin), "D": turn(TALL_EXTRA)}


def export(parts, assys):
    (OUT / "stl").mkdir(parents=True, exist_ok=True)
    for name, p in parts.items():
        bb = p.val().BoundingBox()
        cq.exporters.export(p.translate((0, 0, -bb.zmin)), str(OUT / "stl" / f"{name}.stl"),
                            tolerance=0.05, angularTolerance=0.15)
    for k, a in assys.items():
        a.export(str(OUT / f"setup_{k}.step"))
        a.export(str(OUT / f"setup_{k}.glb"))


if __name__ == "__main__":
    parts, assys = build()
    for name, p in parts.items():
        bb = p.val().BoundingBox()
        print(f"{name:20s} {bb.xlen:7.1f} x {bb.ylen:7.1f} x {bb.zlen:6.1f} mm  valid={p.val().isValid()}")
    for k, pts in mic_positions().items():
        print(k, [tuple(round(c, 1) for c in p) for p in pts])
    print(f"C: tower front y = {spin_tower_y():.1f}, axis z = {SPIN_AXIS_Z}")
    export(parts, assys)
    print("exported to", OUT)
