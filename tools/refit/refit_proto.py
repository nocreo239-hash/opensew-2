# Fase 10 prototype: refit a ready-made garment from one avatar to another,
# with no hand-made profile. Both bodies are measured by avatar.measure (torso
# cross-sections x angular sectors, landmarks, limb axes); the same section and
# sector on each body gives a pair of control points, and an RBF displacement
# field built from those pairs moves the garment.
#
#   blender -b SOURCE.blend --python refit_proto.py -- PARAMS.json
#
# PARAMS (all optional but target/garments):
#   {"target": "E:/.../MANUKA.blend",          avatar to fit to
#    "src_body": "BodyAll", "dst_body": "Manuka_body",   (auto if missing)
#    "garments": ["Tops", "Pants"],
#    "hide_src": [...], "hide_dst": [...],      substrings of meshes not rendered
#    "out": "E:/assets/Testes/refit_fase10/run1",
#    "kernel": "thin_plate_spline", "epsilon": 10.0, "smoothing": 1e-5,
#    "steps": 4, "push": 0.003}
import bpy, sys, json, math, time, os
import numpy as np
from mathutils import Vector, Matrix
from mathutils.bvhtree import BVHTree

a = sys.argv[sys.argv.index("--") + 1:]
P = json.load(open(a[0], encoding="utf-8")) if a else {}
OUT = P.get("out", "E:/assets/Testes/refit_fase10/run")
os.makedirs(OUT, exist_ok=True)
T0 = time.perf_counter()


def log(*x):
    print("[refit %6.1fs]" % (time.perf_counter() - T0), *x, flush=True)


if not any(m.endswith("clothing_design.avatar") for m in sys.modules):
    bpy.ops.preferences.addon_enable(module="bl_ext.user_default.clothing_design")
AV = sys.modules[next(m for m in sys.modules if m.endswith("clothing_design.avatar"))]
ctx = bpy.context
scn = ctx.scene

# ---------------------------------------------------------------- scene
src_objs = set(bpy.data.objects)
src_arm = next(o for o in scn.objects if o.type == 'ARMATURE')

with bpy.data.libraries.load(P["target"], link=False) as (df, dt):
    dt.objects = list(df.objects)
coll = bpy.data.collections.new("DST")
scn.collection.children.link(coll)
for o in dt.objects:
    if o is not None and o.type in ('MESH', 'ARMATURE', 'EMPTY'):
        coll.objects.link(o)
dst_objs = [o for o in dt.objects if o is not None]
dst_arm = next(o for o in dst_objs if o.type == 'ARMATURE')
ctx.view_layer.update()


def pick_body(objs, name):
    if name:
        return next(o for o in objs if o.name == name or o.name.startswith(name + "."))
    cands = [o for o in objs if o.type == 'MESH']
    return max(cands, key=lambda o: AV.mesh_height(o) * (0.25 + AV._humanoid_share(o)))


src_body = pick_body([o for o in src_objs if o.name in scn.objects], P.get("src_body"))
dst_body = pick_body(dst_objs, P.get("dst_body"))
log("bodies", src_body.name, "->", dst_body.name)
for o in (src_body, dst_body):
    if o.data.shape_keys:
        on = [(k.name, round(k.value, 2)) for k in o.data.shape_keys.key_blocks[1:] if k.value > 0.01]
        log("  active shape keys on", o.name, on[:12])


def measure(ob, arm_hide):
    # the other avatar out of the way, so nothing of it is read as this body
    for o in arm_hide:
        o.hide_set(True)
    ctx.view_layer.update()
    scn.cd.facing = AV.auto_facing(ctx, ob)
    m = AV.measure(ctx, ob, force=True)
    for o in arm_hide:
        o.hide_set(False)
    m["_facing"] = scn.cd.facing
    return m


src_side = [o for o in scn.objects if o not in dst_objs]
mA = measure(src_body, dst_objs)
mB = measure(dst_body, [o for o in src_side if o.type in ('MESH', 'ARMATURE')])
for nm, m in (("A", mA), ("B", mB)):
    lm = m["landmarks"]
    log(nm, "facing", m["_facing"], "height %.3f" % m["height"],
        " ".join("%s %.3f" % (k, lm[k]) for k in sorted(lm, key=lambda k: lm[k])),
        "limbs", sorted(m["limbs"]), "head", bool(m.get("head")))

# ---------------------------------------------------------------- correspondences
TORSO_SHELLS = P.get("torso_shells", [0.0, 0.03, 0.08, 0.15])
LIMB_SHELLS = P.get("limb_shells", [0.0, 0.025, 0.06])
NSEC = 16
LIMB_ANG = 12


def knots(m):
    """Torso heights in order, the same names on both bodies."""
    lm = m["landmarks"]
    ks = []
    for k in ("crotch", "hip", "waist", "chest", "shoulder", "neck"):
        if k in lm:
            ks.append((k, lm[k]))
    if m.get("head"):
        ks.append(("head_lo", m["head"]["z_lo"]))
    # keep them strictly increasing (a rig convention can swap two)
    out = []
    for k, z in ks:
        if not out or z > out[-1][1] + 0.01:
            out.append((k, z))
    return out


kA, kB = dict(knots(mA)), dict(knots(mB))
common = [k for k, _ in knots(mA) if k in kB]
log("torso knots", common)


def basis(m):
    return AV.basis(m["_facing"])


def ring_dir(fwd, side, th):
    return fwd * math.cos(th) + side * math.sin(th)


src, dst, part, shell = [], [], [], []


def add(p, q, prt, sh):
    src.append(tuple(p)); dst.append(tuple(q)); part.append(prt); shell.append(sh)


# torso: the same height share between the same two landmarks, the same sector
fA, sA = basis(mA)
fB, sB = basis(mB)
SUB = P.get("torso_sub", 5)
for i in range(len(common) - 1):
    a0, a1 = kA[common[i]], kA[common[i + 1]]
    b0, b1 = kB[common[i]], kB[common[i + 1]]
    for j in range(SUB):
        s = j / SUB
        if i == 0 and j == 0:
            s = 0.15   # the crotch section still holds both thighs
        za, zb = a0 + (a1 - a0) * s, b0 + (b1 - b0) * s
        ca, cb = AV.center_at(mA, za), AV.center_at(mB, zb)
        add(ca, cb, "torso", -1)
        for k in range(NSEC):
            th = 2 * math.pi * (k + 0.5) / NSEC
            ra, rb = AV.radius_at(mA, za, th), AV.radius_at(mB, zb, th)
            da, db = ring_dir(fA, sA, th), ring_dir(fB, sB, th)
            for d in TORSO_SHELLS:
                add(ca + da * (ra + d), cb + db * (rb + d), "torso", d)

# limbs: the same share along the bone axis, the same angle round it
for name in sorted(set(mA["limbs"]) & set(mB["limbs"])):
    la, lb = mA["limbs"][name], mB["limbs"][name]
    oa, xa, ua, va = AV.limb_frame(la)
    ob_, xb, ub, vb = AV.limb_frame(lb)
    ext = 1.3 if name.startswith("farm") else 1.0   # past the wrist: the hand
    t = 0.15
    while t <= ext + 1e-6:
        tt = min(t, 1.0)
        ra, rb = AV.limb_radius_at(la, tt), AV.limb_radius_at(lb, tt)
        ca, cb = oa + xa * (la["len"] * t), ob_ + xb * (lb["len"] * t)
        add(ca, cb, name, -1)
        for k in range(LIMB_ANG):
            th = 2 * math.pi * k / LIMB_ANG
            da = ua * math.cos(th) + va * math.sin(th)
            db = ub * math.cos(th) + vb * math.sin(th)
            for d in LIMB_SHELLS:
                add(ca + da * (ra + d), cb + db * (rb + d), name, d)
        t += 0.1

# head: its box, scaled box to box
if mA.get("head") and mB.get("head"):
    ha, hb = mA["head"], mB["head"]
    cA, cB = Vector(ha["center"]), Vector(hb["center"])
    for ix in (-1, 0, 1):
        for iy in (-1, 0, 1):
            for iz in (-1, 0, 1):
                for g in (0.6, 1.0, 1.4):
                    pa = cA + (sA * (ix * ha["width"] / 2) + fA * (iy * ha["depth"] / 2)) * g \
                        + Vector((0, 0, iz * ha["len"] / 2 * g))
                    pb = cB + (sB * (ix * hb["width"] / 2) + fB * (iy * hb["depth"] / 2)) * g \
                        + Vector((0, 0, iz * hb["len"] / 2 * g))
                    add(pa, pb, "head", g)

src = np.array(src); dst = np.array(dst); part = np.array(part); shell = np.array(shell)
log("control points", len(src), {p: int((part == p).sum()) for p in sorted(set(part))})


def world_coords(ob):
    dg = ctx.evaluated_depsgraph_get()
    ev = ob.evaluated_get(dg)
    me = ev.to_mesh()
    mw = np.array(ev.matrix_world)
    co = np.empty(len(me.vertices) * 3)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]
    ev.to_mesh_clear()
    return co


def body_bvh(obs):
    verts, polys = [], []
    for ob in obs:
        co = world_coords(ob)
        dg = ctx.evaluated_depsgraph_get()
        me = ob.evaluated_get(dg).to_mesh()
        base = len(verts)
        verts += [tuple(v) for v in co]
        polys += [tuple(base + i for i in p.vertices) for p in me.polygons]
        ob.evaluated_get(dg).to_mesh_clear()
    return BVHTree.FromPolygons(verts, polys)


def body_parts(body, m):
    return [body] + [bpy.data.objects[n] for n in m.get("companions", []) if not n.startswith("CD_")]


bvhA = body_bvh(body_parts(src_body, mA))
bvhB = body_bvh(body_parts(dst_body, mB))

# The profile's radii are a smoothed 90th percentile per sector: a few mm
# off on average, a few cm at a bust or a hip. Snap each ring point to the
# real surface of its own body (searching only near the profile's guess) and
# lay the shells out from there, so shell 0 is the skin itself on both sides.
SNAP = P.get("snap", 0.04)
if SNAP > 0:
    groups = {}
    for i in range(len(src)):
        if part[i] == "head" or shell[i] < 0:
            continue
        # every shell of one ring point shares the same direction: key on the
        # shell-0 position, recovered from the next shell 0 before it
        groups.setdefault((part[i], i - list(TORSO_SHELLS if part[i] == "torso" else LIMB_SHELLS).index(shell[i])), []).append(i)
    moved = []
    for (_, i0), idx in groups.items():
        sh = shell[idx]
        base = idx[int(np.argmin(sh))]
        far = idx[int(np.argmax(sh))]
        if base == far:
            continue
        for arr, bvh in ((src, bvhA), (dst, bvhB)):
            p0 = Vector(arr[base]); dirv = Vector(arr[far]) - p0
            if dirv.length < 1e-6:
                continue
            dirv.normalize()
            loc, nrm, _, dd = bvh.find_nearest(p0, SNAP)
            if loc is None:
                continue
            moved.append(dd)
            for j in idx:
                arr[j] = tuple(loc + dirv * shell[j])
    log("snapped %d ring points to the skin, median move %.1f mm, p90 %.1f mm" % (
        len(moved), np.median(moved) * 1000, np.percentile(moved, 90) * 1000))

# Drop the outer-shell points that land on another part's points: the arm
# hanging by the side has its 6 cm shell inside the torso's, and two
# neighbouring sources asking for different moves tear the field.
from scipy.spatial import cKDTree
CONFLICT = P.get("conflict", 0.03)
tree = cKDTree(src)
keep = np.ones(len(src), bool)
for i in np.argsort(-shell):
    if shell[i] <= 0 or not keep[i]:
        continue
    for j in tree.query_ball_point(src[i], CONFLICT):
        if j != i and keep[j] and part[j] != part[i] and shell[j] <= shell[i]:
            keep[i] = False
            break
src, dst, part, shell = src[keep], dst[keep], part[keep], shell[keep]
# duplicates (two sources within 1 mm) make the RBF system singular
_, uniq = np.unique(np.round(src, 3), axis=0, return_index=True)
uniq = np.sort(uniq)
src, dst, part, shell = src[uniq], dst[uniq], part[uniq], shell[uniq]
log("after conflicts", len(src))

# ---------------------------------------------------------------- field
from scipy.interpolate import RBFInterpolator
KERNEL = P.get("kernel", "thin_plate_spline")
EPS = P.get("epsilon", 10.0)
SMOOTH = P.get("smoothing", 1e-5)
STEPS = max(1, int(P.get("steps", 4)))


def apply_field(pts):
    cur = src.copy()
    out = pts.copy()
    for k in range(1, STEPS + 1):
        nxt = src + (dst - src) * (k / STEPS)
        f = RBFInterpolator(cur, nxt - cur, kernel=KERNEL, epsilon=EPS,
                            smoothing=SMOOTH, degree=1)
        out = out + f(out)
        cur = nxt
    return out


# check: the source body itself through the field, against the target body
def dist_stats(pts, bvh):
    d = []
    inside = 0
    for p in pts:
        loc, nrm, _, dd = bvh.find_nearest(Vector(p))
        if loc is None:
            continue
        sgn = (Vector(p) - loc).dot(nrm)
        if sgn < 0:
            inside += 1
        d.append(dd if sgn >= 0 else -dd)
    d = np.array(d)
    return d, inside


bodyA = world_coords(src_body)
sel = np.random.default_rng(0).choice(len(bodyA), min(4000, len(bodyA)), replace=False)
mapped_body = apply_field(bodyA[sel])
d, _ = dist_stats(mapped_body, bvhB)
log("source body mapped onto target: |dist| median %.1f mm, p90 %.1f mm, p99 %.1f mm" % (
    np.median(np.abs(d)) * 1000, np.percentile(np.abs(d), 90) * 1000, np.percentile(np.abs(d), 99) * 1000))

# ---------------------------------------------------------------- garments
PUSH = P.get("push", 0.003)
results = {}
made = []
for gname in P.get("garments", []):
    g = bpy.data.objects[gname]
    co = world_coords(g)
    dA, inA = dist_stats(co, bvhA)
    t = time.perf_counter()
    new = apply_field(co)
    dt_ = time.perf_counter() - t
    dB, inB = dist_stats(new, bvhB)
    # a plain push out of the body, to show how much a Settle will have to do
    pushed = new.copy()
    for i, p in enumerate(new):
        loc, nrm, _, dd = bvhB.find_nearest(Vector(p), 0.08)
        if loc is not None and (Vector(p) - loc).dot(nrm) < PUSH:
            pushed[i] = tuple(loc + nrm * PUSH)
    _, inP = dist_stats(pushed, bvhB)
    results[gname] = {"verts": len(co), "inside_src": inA, "inside_dst": inB, "inside_pushed": inP,
                      "ease_src_mm": float(np.median(dA) * 1000), "ease_dst_mm": float(np.median(dB) * 1000),
                      "field_s": dt_}
    log("%s: %d verts, inside src %d, mapped %d, pushed %d; median gap %.1f -> %.1f mm (%.1fs)" % (
        gname, len(co), inA, inB, inP, np.median(dA) * 1000, np.median(dB) * 1000, dt_))
    for tag, arr in (("raw", new), ("push", pushed)):
        me = g.data.copy()
        ob = bpy.data.objects.new("%s_on_%s_%s" % (gname, dst_body.name, tag), me)
        coll.objects.link(ob)
        if me.shape_keys:
            ob.shape_key_clear()
        me.vertices.foreach_set("co", arr.reshape(-1))
        me.update()
        ob["refit_tag"] = tag
        made.append(ob)

json.dump({"control_points": int(len(src)), "kernel": KERNEL, "steps": STEPS, "garments": results,
           "landmarks_A": mA["landmarks"], "landmarks_B": mB["landmarks"]},
          open(os.path.join(OUT, "report.json"), "w"), indent=1)

# ---------------------------------------------------------------- render
eng = scn.render
eng.engine = 'BLENDER_WORKBENCH'
scn.display.shading.light = 'STUDIO'
scn.display.shading.color_type = 'OBJECT'
scn.display.shading.show_cavity = True
eng.resolution_x, eng.resolution_y = 800, 1000
eng.film_transparent = False
scn.world = scn.world or bpy.data.worlds.new("W")
SKIN, CLOTH = (0.93, 0.78, 0.68, 1), (0.25, 0.45, 0.85, 1)
CLOTH2 = (0.85, 0.35, 0.3, 1)

hide_src = P.get("hide_src", ["hair", "kemo", "tail", "ear", "accessor", "ring", "jacket", "coat", "belt", "boots"])
hide_dst = P.get("hide_dst", ["hair", "kemono", "costume", "underwear", "ribbon", "hairpin", "atama"])


def show_only(objs):
    for o in scn.objects:
        o.hide_render = o not in objs


def frame_cams(m, tag, objs):
    fwd, side = basis(m)
    zlo, zhi = m["zmin"], m["zmax"]
    zc = (zlo + zhi) / 2
    c = AV.center_at(m, zc)
    H = zhi - zlo
    # arm span: the farthest hand from the centre line
    span = max((Vector(l["p1"]) - Vector((c.x, c.y, Vector(l["p1"]).z))).length
               for n, l in m["limbs"].items() if n.startswith("farm")) + 0.20 if m["limbs"] else H / 2
    aspect = eng.resolution_x / eng.resolution_y
    files = []
    for vn, d in (("front", fwd), ("side", side), ("34", (fwd + side).normalized())):
        cam_d = bpy.data.cameras.new("C")
        cam_d.type = 'ORTHO'
        # ortho_scale spans the longer side of the frame (here the height)
        cam_d.ortho_scale = max(H * 1.08, 2 * span / aspect)
        cam = bpy.data.objects.new("C", cam_d)
        scn.collection.objects.link(cam)
        loc = Vector((c.x, c.y, zc)) + d * 5.0
        cam.location = loc
        cam.rotation_euler = (Vector((c.x, c.y, zc)) - loc).to_track_quat('-Z', 'Y').to_euler()
        scn.camera = cam
        f = os.path.join(OUT, "%s_%s.png" % (tag, vn))
        eng.filepath = f
        bpy.ops.render.render(write_still=True)
        files.append(f)
        bpy.data.objects.remove(cam)
    return files


def tint(objs, garments):
    for o in objs:
        o.color = SKIN
    for i, o in enumerate(garments):
        o.color = CLOTH if i % 2 == 0 else CLOTH2


src_vis = [o for o in scn.objects if o not in dst_objs and o not in made and o.type == 'MESH'
           and not o.name.startswith("CD_") and not any(h in o.name.lower() for h in hide_src)]
src_g = [bpy.data.objects[n] for n in P.get("garments", [])]
tint([o for o in src_vis if o not in src_g], src_g)
show_only(src_vis)
rows = [frame_cams(mA, "A_orig", src_vis)]

dst_vis = [o for o in dst_objs if o.type == 'MESH' and not any(h in o.name.lower() for h in hide_dst)
           and not o.name.startswith("CD_")]
for tag in ("raw", "push"):
    gs = [o for o in made if o["refit_tag"] == tag]
    tint(dst_vis, gs)
    show_only(dst_vis + gs)
    rows.append(frame_cams(mB, "B_" + tag, dst_vis + gs))
show_only(dst_vis)
tint(dst_vis, [])
rows.append(frame_cams(mB, "B_body", dst_vis))


# montage: one row per state, three views per row
def load(f):
    im = bpy.data.images.load(f)
    w, h = im.size
    px = np.array(im.pixels[:]).reshape(h, w, 4)
    bpy.data.images.remove(im)
    return px


grid = np.concatenate([np.concatenate([load(f) for f in r], axis=1) for r in rows[::-1]], axis=0)
H, W = grid.shape[:2]
im = bpy.data.images.new("montage", W, H, alpha=True)
im.pixels[:] = grid.reshape(-1)
im.filepath_raw = os.path.join(OUT, "montage.png")
im.file_format = 'PNG'
im.save()
bpy.ops.wm.save_as_mainfile(filepath=os.path.join(OUT, "refit.blend"), compress=True)
log("done", OUT)
