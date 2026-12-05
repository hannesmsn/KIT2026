"""Full model of the current option 1 turntable: upper deck v2 + lower level + the bought parts, in one GLB.

Run:  .venv/Scripts/python cad/assembly/build_assembly.py

- Printed parts: the committed STLs (cad/upper-deck/out/stl/upper_deck.stl, cad/lower-level/out/stl/lower_level.stl).
  Export them again from the SCAD files first if those changed.
- Bought parts (Pi 4, Feather, camera, 3 mics, power bank, lazy-Susan bearing, servo): built here with the same
  placement as the preview modules in upper_deck.scad / mounts.scad / lower_level.scad. Their dimensions are read
  from the SCAD constants, so a change there shows up here on the next run. No OpenSCAD needed.

Frame: the SCAD files' frame (mm, z up, rotation axis = z axis, z = 0 = upper deck underside, camera looks along -y).
The GLB root node turns it into glTF's y-up metres.

Writes
  cad/assembly/out/full_assembly.glb     opens in Windows 3D Viewer, Blender, any glTF viewer
  cad/assembly/viewer/full_assembly.json meshes for viewer/index.html (same format as option1-turntable/viewer/rig_web.json)
"""
import base64
import json
import math
import re
import struct
from pathlib import Path

import cadquery as cq
import numpy as np

CAD = Path(__file__).resolve().parent.parent
OUT = Path(__file__).resolve().parent / "out"


# --------------------------------------------------------------------------
# SCAD constants
# --------------------------------------------------------------------------
def scad_constants(*files):
    """Top-level UPPER_CASE constants of the given SCAD files, in order (later files see earlier ones).
    Literal numbers, vectors and plain arithmetic on them; anything else (comprehensions, functions) is skipped."""
    ns = {}
    for f in files:
        text = (CAD / f).read_text(encoding="utf-8")
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        text = re.sub(r"//[^\n]*", "", text)
        for name, expr in re.findall(r"^([A-Z_][A-Z0-9_]*)\s*=\s*(.*?);", text, flags=re.M | re.S):
            if re.search(r"\bfor\b|\?|[a-z_]\w*\s*\(", expr):
                continue
            try:
                ns[name] = eval(expr, {"__builtins__": {}}, dict(ns))
            except Exception:
                continue
    return ns


U = scad_constants("upper-deck/mounts.scad", "upper-deck/upper_deck.scad")
L = scad_constants("lower-level/lower_level.scad")


# --------------------------------------------------------------------------
# Meshes
# --------------------------------------------------------------------------
def load_stl(path):
    """ASCII or binary STL -> (positions float32 (n,3), indices uint32 (m,3)), duplicate vertices merged."""
    data = path.read_bytes()
    if data[:5] == b"solid" and b"facet" in data[:400]:
        v = np.array(re.findall(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", data), dtype=np.float64)
    else:
        n = struct.unpack("<I", data[80:84])[0]
        rec = np.frombuffer(data[84:84 + 50 * n], dtype=np.dtype([("n", "<3f4"), ("v", "<9f4"), ("a", "<u2")]))
        v = rec["v"].reshape(-1, 3).astype(np.float64)
    key = np.round(v, 4)
    uniq, inv = np.unique(key, axis=0, return_inverse=True)
    return uniq.astype(np.float32), inv.reshape(-1, 3).astype(np.uint32)


def mesh(shape, matrix=None):
    """cadquery shape -> (positions, indices), optionally moved by a 4x4 matrix."""
    verts, tris = shape.tessellate(0.05, 0.2)
    pos = np.array([(p.x, p.y, p.z) for p in verts], dtype=np.float64)
    if matrix is not None:
        pos = pos @ matrix[:3, :3].T + matrix[:3, 3]
    return pos.astype(np.float32), np.array(tris, dtype=np.uint32).reshape(-1, 3)


def merge(*meshes):
    pos, idx, off = [], [], 0
    for p, i in meshes:
        pos.append(p)
        idx.append(i + off)
        off += len(p)
    return np.vstack(pos), np.vstack(idx)


def box(x, y, z, lx, ly, lz):
    """OpenSCAD translate([x, y, z]) cube([lx, ly, lz])."""
    return cq.Solid.makeBox(lx, ly, lz, cq.Vector(x, y, z))


def cyl(x, y, z, d, h):
    return cq.Solid.makeCylinder(d / 2, h, cq.Vector(x, y, z))


def T(x, y, z):
    m = np.eye(4)
    m[:3, 3] = (x, y, z)
    return m


def Rx(deg):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return np.array([[1, 0, 0, 0], [0, c, -s, 0], [0, s, c, 0], [0, 0, 0, 1]], dtype=float)


def Rz(deg):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return np.array([[c, -s, 0, 0], [s, c, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]], dtype=float)


def chain(*ms):
    out = np.eye(4)
    for m in ms:
        out = out @ m
    return out


# --------------------------------------------------------------------------
# Bought parts, placed as in the SCAD preview modules
# --------------------------------------------------------------------------
# upper_deck.scad, PI_PARTS (a multi-line list): [x from the SD-card end, y from the USB-C edge, size x, size y, height]
PI_PARTS = U["PI_PARTS"]


def pi4():
    """upper_deck.scad pi_board()"""
    at = T(U["PI_POS"][0] - U["PI_L"] / 2, U["PI_POS"][1] - U["PI_W"] / 2, U["DECK_T"] + U["PI_STANDOFF_H"])
    pcb = box(0, 0, 0, U["PI_L"], U["PI_W"], U["PI_PCB_T"])
    for u in U["PI_HOLES_U"]:
        for v in U["PI_HOLES_V"]:
            pcb = pcb.cut(cyl(u + U["PI_L"] / 2, v + U["PI_W"] / 2, -1, U["PI_HOLE"], 4))
    parts = [mesh(box(c[0] - c[2] / 2, c[1] - c[3] / 2, U["PI_PCB_T"], c[2], c[3], c[4]), at) for c in PI_PARTS]
    return mesh(pcb, at), merge(*parts)


def feather():
    """upper_deck.scad feather_board()"""
    at = T(U["FEA_POS"][0], U["FEA_POS"][1], U["DECK_T"] + U["FEA_STANDOFF_H"])
    w, l = U["FEA_W"], U["FEA_L"]
    pcb = box(-w / 2, -l / 2, 0, w, l, U["FEA_PCB_T"])
    for a in (-1, 1):
        for b in (-1, 1):
            pcb = pcb.cut(cyl(a * U["FEA_HOLES"][1] / 2, b * U["FEA_HOLES"][0] / 2, -1, U["FEA_HOLE"], 4))
    usb = box(-4.5, l / 2 - 3 - 3.75, U["FEA_PCB_T"], 9, 7.5, 3.2)
    return mesh(pcb, at), mesh(usb, at)


def camera():
    """upper_deck.scad camera_on_stand() with mounts.scad camera_board(): board, then lens block + connector."""
    deck_t, lens_z, cam_y = U["DECK_T"], U["CAM_LENS_Z"], U["CAM_Y"]
    cam_top = lens_z + U["CAM_LENS_FROM_TOP"]
    rows_z = cam_top - U["CAM_HOLE_FROM_TOP"] - U["CAM_HOLE_DY"] / 2
    tilt = chain(T(0, 0, deck_t), T(0, cam_y, lens_z), Rx(-U["CAM_TILT"]), T(0, -cam_y, -lens_z), T(0, 0, -deck_t))
    at = chain(tilt, T(0, cam_y + U["CAM_FRAME_T"], deck_t + rows_z), Rx(90))
    z0 = U["CAM_FRAME_T"] + U["STANDOFF_L"]
    y_top = U["CAM_HOLE_DY"] / 2 + U["CAM_HOLE_FROM_TOP"]
    pcb = box(-U["CAM_W"] / 2, y_top - U["CAM_H"], z0, U["CAM_W"], U["CAM_H"], U["CAM_PCB_T"])
    for sx in (-1, 1):
        for sy in (-1, 1):
            pcb = pcb.cut(cyl(sx * U["CAM_HOLE_DX"] / 2, sy * U["CAM_HOLE_DY"] / 2, z0 - 1, U["CAM_HOLE"], 3))
    lens = box(-3.25, y_top - 12.0, z0 + U["CAM_PCB_T"], 6.5, 6.5, 4)
    conn = box(-10.95, y_top - 22.8, z0 + U["CAM_PCB_T"], 21.9, 5.5, 2.5)
    return mesh(pcb, at), merge(mesh(lens, at), mesh(conn, at))


def mic(k):
    """upper_deck.scad mic_place(a) translate([0, 0, DECK_T]) mic_board(MIC_Z): board, then the 3 pins."""
    a = U["MIC_ANGLES"][k]
    head_r = U["MIC_R"] - (U["MIC_PORT_FROM_PIN_EDGE"] - U["MIC_W"] / 2)
    at = chain(T(head_r * math.cos(math.radians(a)), head_r * math.sin(math.radians(a)), 0), Rz(a - 90),
               T(0, 0, U["DECK_T"]))
    top, ml, mw = U["MIC_Z"], U["MIC_L"], U["MIC_W"]
    zb = top - U["MIC_POCKET_DEPTH"]
    board = box(-ml / 2, -mw / 2, zb, ml, mw, U["MIC_PCB_T"])
    n = U["MIC_PINS"]
    pins = [mesh(box((i - (n - 1) / 2) * U["MIC_PIN_PITCH"] - 0.32, -mw / 2 + U["MIC_PIN_FROM_EDGE"] - 0.32, zb - 6,
                     0.64, 0.64, 6), at) for i in range(n)]
    return mesh(board, at), merge(*pins)


ZF = -(L["BANK_TOP_GAP"] + L["BANK_T"])   # lower_level.scad: floor top = bank underside
Z0 = ZF - L["FLOOR_T"]                    # floor underside = horn top = bearing top


def bank():
    """lower_level.scad bank()"""
    s = (cq.Workplane("XY").workplane(offset=ZF).center(0, L["BANK_Y"])
         .rect(L["BANK_L"], L["BANK_W"]).extrude(L["BANK_T"]).edges("|Z").fillet(L["BANK_R"]).val())
    return mesh(s)


def bearing_and_servo():
    """lower_level.scad bearing(): bearing, servo horn, servo body (its orientation is still open there)"""
    h = L["BEARING_SQ"]
    br = box(-h / 2, -h / 2, Z0 - L["BEARING_T"], h, h, L["BEARING_T"]).cut(
        cyl(0, 0, Z0 - L["BEARING_T"] - 1, L["BEARING_OPENING"], L["BEARING_T"] + 2))
    horn = cyl(0, 0, Z0 - 3.6, 20, 3.6)
    servo = box(-12.4, -10.1, Z0 - 3.6 - 32, 24.7, 45.2, 32)
    return mesh(br), mesh(horn), mesh(servo)


# --------------------------------------------------------------------------
# Assembly
# --------------------------------------------------------------------------
PRINT_UP = (0.27, 0.51, 0.71)      # upper deck (SteelBlue, as in the lower level's preview)
PRINT_LO = (0.85, 0.65, 0.13)      # lower level (Goldenrod)
PCB_GREEN = (0.13, 0.55, 0.13)
PCB_BLUE = (0.10, 0.10, 0.44)
SILVER = (0.75, 0.75, 0.75)
DARK = (0.18, 0.31, 0.31)
GRAY = (0.41, 0.41, 0.41)
BANK = (0.17, 0.18, 0.21)
SERVO = (0.13, 0.13, 0.15)
METAL = (0.85, 0.82, 0.70)


def build():
    parts = []

    def add(name, group, color, m, metal=False):
        parts.append({"name": name, "group": group, "color": color, "mesh": m, "metal": metal})

    add("Upper deck v2 [printed]", "Upper deck", PRINT_UP, load_stl(CAD / "upper-deck/out/stl/upper_deck.stl"))
    pcb, comp = pi4()
    add("Raspberry Pi 4", "Upper deck", PCB_GREEN, pcb)
    add("Pi 4 parts", "Upper deck", SILVER, comp, metal=True)
    pcb, usb = feather()
    add("Feather RP2350", "Upper deck", PCB_BLUE, pcb)
    add("Feather USB-C", "Upper deck", SILVER, usb, metal=True)
    pcb, lens = camera()
    add("Camera (Joy-IT IMX219-120)", "Upper deck", DARK, pcb)
    add("Camera lens and connector", "Upper deck", SERVO, lens)
    for k, a in enumerate(U["MIC_ANGLES"]):
        board, pins = mic(k)
        add(f"Mic A{k} (SEN0487, {a}°)", "Upper deck", GRAY, board)
        add(f"Mic A{k} pins", "Upper deck", METAL, pins, metal=True)

    add("Lower level [printed]", "Lower level", PRINT_LO, load_stl(CAD / "lower-level/out/stl/lower_level.stl"))
    add("Power bank 135 x 69 x 16", "Lower level", BANK, bank())

    br, horn, servo = bearing_and_servo()
    add("Lazy-Susan bearing 6\"", "Drive", SILVER, br, metal=True)
    add("Servo horn", "Drive", SILVER, horn, metal=True)
    add("STS3215 servo (orientation open)", "Drive", SERVO, servo)
    return parts


def write_glb(parts, path):
    bin_chunks, views, accessors, meshes, nodes, materials = [], [], [], [], [], []
    offset = 0
    for i, p in enumerate(parts):
        pos, idx = p["mesh"]
        for arr, target, comp in ((pos.astype("<f4"), 34962, 5126), (idx.astype("<u4"), 34963, 5125)):
            b = arr.tobytes()
            b += b"\0" * (-len(b) % 4)
            views.append({"buffer": 0, "byteOffset": offset, "byteLength": arr.nbytes, "target": target})
            acc = {"bufferView": len(views) - 1, "componentType": comp}
            if target == 34962:
                acc.update(count=len(pos), type="VEC3", min=pos.min(0).tolist(), max=pos.max(0).tolist())
            else:
                acc.update(count=idx.size, type="SCALAR")
            accessors.append(acc)
            bin_chunks.append(b)
            offset += len(b)
        materials.append({"name": p["name"], "pbrMetallicRoughness": {
            "baseColorFactor": [*p["color"], 1.0], "metallicFactor": 0.6 if p["metal"] else 0.0,
            "roughnessFactor": 0.45 if p["metal"] else 0.7}, "doubleSided": True})
        meshes.append({"name": p["name"], "primitives": [
            {"attributes": {"POSITION": 2 * i}, "indices": 2 * i + 1, "material": i}]})
    groups = list(dict.fromkeys(p["group"] for p in parts))
    for g in groups:
        nodes.append({"name": g, "children": []})
    for i, p in enumerate(parts):
        nodes[groups.index(p["group"])]["children"].append(len(nodes))
        nodes.append({"name": p["name"], "mesh": i})
    root = len(nodes)
    # z-up millimetres -> glTF y-up metres: -90 deg about x, scale 1/1000
    nodes.append({"name": "Option 1 turntable (full assembly)", "children": list(range(len(groups))),
                  "rotation": [-math.sqrt(0.5), 0, 0, math.sqrt(0.5)], "scale": [0.001] * 3})
    binary = b"".join(bin_chunks)
    gltf = {"asset": {"version": "2.0", "generator": "cad/assembly/build_assembly.py"},
            "scene": 0, "scenes": [{"nodes": [root]}], "nodes": nodes, "meshes": meshes,
            "materials": materials, "accessors": accessors, "bufferViews": views,
            "buffers": [{"byteLength": len(binary)}]}
    js = json.dumps(gltf, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    total = 12 + 8 + len(js) + 8 + len(binary)
    with open(path, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, total))
        f.write(struct.pack("<II", len(js), 0x4E4F534A) + js)
        f.write(struct.pack("<II", len(binary), 0x004E4942) + binary)


def write_web_json(parts, path):
    def b64(a):
        return base64.b64encode(np.ascontiguousarray(a).tobytes()).decode("ascii")
    out = [{"name": p["name"], "group": p["group"], "color": [round(c, 3) for c in p["color"]],
            "metal": p["metal"], "pos": b64(p["mesh"][0].astype("<f4")), "idx": b64(p["mesh"][1].astype("<u4"))}
           for p in parts]
    path.write_text(json.dumps({"units": "mm", "up": "z", "parts": out}, separators=(",", ":")))


def main():
    OUT.mkdir(exist_ok=True)
    parts = build()
    write_glb(parts, OUT / "full_assembly.glb")
    (OUT.parent / "viewer").mkdir(exist_ok=True)
    write_web_json(parts, OUT.parent / "viewer" / "full_assembly.json")
    lo = np.min([p["mesh"][0].min(0) for p in parts], axis=0)
    hi = np.max([p["mesh"][0].max(0) for p in parts], axis=0)
    tris = sum(len(p["mesh"][1]) for p in parts)
    print(f"{len(parts)} parts, {tris} triangles, "
          f"size {hi[0] - lo[0]:.1f} x {hi[1] - lo[1]:.1f} x {hi[2] - lo[2]:.1f} mm (z {lo[2]:.1f} to {hi[2]:.1f})")
    for p in parts:
        a, b = p["mesh"][0].min(0), p["mesh"][0].max(0)
        print(f"  {p['name']:<38} x {a[0]:7.1f}..{b[0]:7.1f}  y {a[1]:7.1f}..{b[1]:7.1f}  z {a[2]:6.1f}..{b[2]:6.1f}")


if __name__ == "__main__":
    main()
