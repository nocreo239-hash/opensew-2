# Fase 10, sesión 3: refit + clipping + pesos + Shrink Body + poses + FBX.
#
#   blender -b SOURCE.blend --python refit_s3.py -- PARAMS.json
#
# PARAMS: {"target": ".../MANUKA.blend", "src_body": "BodyAll", "dst_body": "Manuka_body",
#          "garments": ["Tops", "Pants"], "out": ".../s3",
#          "weights": ["robust", "remap"],  variants to bind and test (the first is exported)
#          "export": true}
import bpy, sys, os, json, math, time, importlib.util
import numpy as np
from mathutils import Vector, Matrix

a = sys.argv[sys.argv.index("--") + 1:]
P = json.load(open(a[0], encoding="utf-8"))
OUT = P["out"]
os.makedirs(OUT, exist_ok=True)
T0 = time.perf_counter()
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def log(*x):
    print("[s3 %6.1fs]" % (time.perf_counter() - T0), *x, flush=True)


if not any(m.endswith("clothing_design.avatar") for m in sys.modules):
    bpy.ops.preferences.addon_enable(module="bl_ext.user_default.clothing_design")
PKG = next(m for m in sys.modules if m.endswith("clothing_design.avatar")).rsplit(".", 1)[0]


def repo_module(name):
    """A module of the add-on taken from the repo (the working copy), loaded
    into the installed add-on's package so its relative imports resolve."""
    spec = importlib.util.spec_from_file_location(PKG + "." + name, os.path.join(REPO, "clothing_design", name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[PKG + "." + name] = mod
    spec.loader.exec_module(mod)
    return mod


AV = sys.modules[PKG + ".avatar"]
RIG = sys.modules[PKG + ".rig"]
SIM = sys.modules[PKG + ".sim"]
SHRINK = sys.modules[PKG + ".shrink"]
EXPORT = repo_module("export")
REFIT = repo_module("refit")
ctx = bpy.context
scn = ctx.scene

# ---------------------------------------------------------------- scene
src_objs = [o for o in scn.objects]
src_arm = next(o for o in src_objs if o.type == 'ARMATURE')
with bpy.data.libraries.load(P["target"], link=False) as (df, dt):
    dt.objects = list(df.objects)
coll = bpy.data.collections.new("DST")
scn.collection.children.link(coll)
dst_objs = [o for o in dt.objects if o is not None]
for o in dst_objs:
    coll.objects.link(o)
dst_arm = next(o for o in dst_objs if o.type == 'ARMATURE')
ctx.view_layer.update()
src_body = next(o for o in src_objs if o.name == P["src_body"])
dst_body = next(o for o in dst_objs if o.name.split(".")[0] == P["dst_body"])
log("bodies", src_body.name, "->", dst_body.name)

# ---------------------------------------------------------------- field
field, info = REFIT.build_field(ctx, src_body, dst_body, hide_a=src_objs, hide_b=dst_objs, log=log)
mA, mB, bvhA, bvhB = info["mA"], info["mB"], info["bvhA"], info["bvhB"]
srcA = REFIT.body_parts(src_body, mA)
dstB = REFIT.body_parts(dst_body, mB)

# ---------------------------------------------------------------- refit + weights
hmA, hmB = RIG.humanoid_map(src_arm), RIG.humanoid_map(dst_arm)
bone_by_part = {k: pb.name for k, pb in hmB.items()}
part_of_A = {pb.name: k for k, pb in hmA.items()}
deformB = {b.name for b in dst_arm.data.bones if b.use_deform}


def weight_table(ob):
    """{vertex: {group name: weight}}"""
    names = {g.index: g.name for g in ob.vertex_groups}
    return [{names[e.group]: e.weight for e in v.groups if e.weight > 1e-4 and e.group in names}
            for v in ob.data.vertices]


def set_weights(ob, table):
    ob.vertex_groups.clear()
    groups = {}
    for i, ws in enumerate(table):
        for n, w in ws.items():
            vg = groups.get(n) or ob.vertex_groups.get(n) or ob.vertex_groups.new(name=n)
            groups[n] = vg
            vg.add([i], w, 'REPLACE')


def remap_weights(orig, robust):
    """The garment author's weights moved bone to bone through the humanoid
    parts (Hanka's UpperArm_L -> Manuka's upper arm); what was on bones with
    no humanoid part (breasts, skirt or coat bones) takes the robust
    transfer's weights instead, in the same share."""
    out, unmapped = [], 0
    for ws, wr in zip(orig, robust):
        mapped, rest = {}, 0.0
        for n, w in ws.items():
            part = part_of_A.get(n)
            # a group not on a humanoid bone may still be named like one
            if part is None:
                p, sd = RIG.parse(n)
                part = (p + sd) if p else None
            tgt = bone_by_part.get(part) if part else None
            if tgt is not None and tgt in deformB:
                mapped[tgt] = mapped.get(tgt, 0.0) + w
            else:
                rest += w
        tot = sum(mapped.values()) + rest
        if tot < 1e-6:
            out.append(dict(wr)); unmapped += 1
            continue
        res = {n: w / tot for n, w in mapped.items()}
        share = rest / tot
        if share > 1e-4:
            unmapped += share > 0.5
            st = sum(wr.values()) or 1.0
            for n, w in wr.items():
                res[n] = res.get(n, 0.0) + share * w / st
        out.append(res)
    return out, unmapped


variants = P.get("weights", ["robust", "remap"])
made = {v: [] for v in variants}
report = {"field": {k: info[k] for k in ("knots", "points", "snap_mm", "seconds")}, "garments": {}}
for gname in P["garments"]:
    g = bpy.data.objects[gname]
    orig = weight_table(g)
    ob, rep = REFIT.refit_object(ctx, g, field, bvhB, coll, name="%s_robust" % gname)
    log("%s: %d verts; inside after field %d; clipping: %d in -> %d left (%.1fs)" % (
        gname, rep["verts"], rep["inside_mapped"], rep["clip_in"], rep["clip_left"], rep["clip_s"]))
    ob.vertex_groups.clear()
    for m in list(ob.modifiers):
        ob.modifiers.remove(m)
    log("  check after refit: inside %d" % REFIT.inside_count(REFIT.world_coords(ctx, ob), bvhB))
    t = time.perf_counter()
    ok, msg = SIM.bind_to_armature(ctx, ob, dst_body, 'ROBUST')
    log("  bind:", msg, "(%.1fs)" % (time.perf_counter() - t),
        "inside %d" % REFIT.inside_count(REFIT.world_coords(ctx, ob), bvhB),
        "mods", [m.type for m in ob.modifiers])
    robust = weight_table(ob)
    rep["bind"] = msg
    pairs = [("robust", ob)]
    table, unm = remap_weights(orig, robust)
    rep["remap_unmapped_verts"] = unm
    # auto: the author's weights when nearly all of them land on humanoid
    # bones (a pair of trousers), the robust transfer when many sit on bones
    # the new rig lacks (breast, coat or skirt bones)
    pick = "remap" if unm < P.get("auto_share", 0.05) * len(orig) else "robust"
    rep["auto_pick"] = pick
    log("  remap: %d verts mostly on non-humanoid bones (robust weights there); auto -> %s" % (unm, pick))
    for v in [v for v in variants if v in ("remap", "auto")]:
        ob2 = ob.copy(); ob2.data = ob.data.copy(); ob2.name = "%s_%s" % (gname, v)
        coll.objects.link(ob2)
        if v == "remap" or pick == "remap":
            set_weights(ob2, table)
        pairs.append((v, ob2))
    for v, o in pairs:
        if v not in made:
            bpy.data.objects.remove(o); continue
        mw = o.matrix_world.copy()
        o.parent = dst_arm
        o.matrix_world = mw
        o.cd.is_garment = True
        o.cd.garment = "Refit_%s" % gname if v == variants[0] else "Refit_%s_%s" % (gname, v)
        o["cd_refit_from"] = gname
        made[v].append(o)
    report["garments"][gname] = rep

# ---------------------------------------------------------------- shrink body
main = made[variants[0]]
t = time.perf_counter()
cover = SHRINK.Cover(ctx, dst_body, main)
key, moved = SHRINK.shrink_key(dst_body, cover, "OpenSew_Shrink_Refit")
hidden = sum(cover.hidden())
log("shrink body: %d vertices pulled in, %d hidden for good (%.1fs)" % (moved, hidden, time.perf_counter() - t))
report["shrink"] = {"moved": moved, "hidden": hidden}
bvhB_shrunk = REFIT.body_bvh(ctx, dstB)
for o in main:
    co = REFIT.world_coords(ctx, o)
    log("  %s inside: unshrunk body %d, shrunk body %d" % (o.name, REFIT.inside_count(co, bvhB),
                                                          REFIT.inside_count(co, bvhB_shrunk)))
bco0 = np.array([tuple(v.co) for v in dst_body.data.shape_keys.reference_key.data])
bco1 = np.array([tuple(v.co) for v in key.data])
mv = np.linalg.norm(bco1 - bco0, axis=1)
log("  shrink key local move: max %.4f, scale %s, rot %s" % (mv.max(), tuple(dst_body.matrix_world.to_scale()),
                                                          tuple(round(x, 2) for x in dst_body.matrix_world.to_euler())))

# ---------------------------------------------------------------- export (rest pose)
if P.get("export", True):
    scn.cd.avatar = dst_body
    # only the variant to ship counts as a garment while exporting
    others = [o for v in variants[1:] for o in made[v]]
    for o in others:
        o.cd.is_garment = False
    who = P.get("who", "Manuka")
    report["export"] = []
    for o in main:
        # one FBX per garment (the Unity test checks one garment per file);
        # the name gives the avatar before the first "_"
        path = os.path.join(OUT, "%s_Refit%s.fbx" % (who, o["cd_refit_from"]))
        try:
            inf = EXPORT.export_outfit(ctx, path, garments=[o], subdiv=0, thickness=False, body_mask=True)
            log("export:", os.path.basename(path), {k: inf[k] for k in ("garments", "bones", "triangles", "refilled", "trimmed")},
                "mask hides", (inf.get("mask") or {}).get("hidden_vertices"))
            report["export"].append({k: inf[k] for k in ("path", "garments", "bones", "triangles")})
        except Exception as e:
            import traceback; traceback.print_exc()
            log("export FAILED:", e)
    for o in others:
        o.cd.is_garment = True

# ---------------------------------------------------------------- poses
def reset(arm):
    for pb in arm.pose.bones:
        pb.matrix_basis = Matrix.Identity(4)
    ctx.view_layer.update()


def toward(arm, pb, target, deg):
    mw = arm.matrix_world
    M = mw @ pb.matrix
    cur = (M.to_3x3() @ Vector((0, 1, 0))).normalized()
    target = Vector(target).normalized()
    ax = cur.cross(target)
    if ax.length < 1e-5:
        return
    ang = min(math.radians(deg), cur.angle(target))
    head = M.translation
    R = Matrix.Translation(head) @ Matrix.Rotation(ang, 4, ax.normalized()) @ Matrix.Translation(-head)
    pb.matrix = mw.inverted() @ R @ M
    ctx.view_layer.update()


def pose(arm, hm, m, name):
    reset(arm)
    f, s = AV.basis(m["_facing"])
    up, down = Vector((0, 0, 1)), Vector((0, 0, -1))
    B = lambda k: hm.get(k)
    steps = []
    if name in ("caminar", "sentado"):
        steps += [("upper_arm.l", down, 70), ("upper_arm.r", down, 70)]
    if name == "caminar":
        steps += [("upper_leg.l", f, 30), ("upper_leg.r", -f, 30), ("lower_leg.l", -f, 40), ("lower_leg.r", -f, 10),
                  ("upper_arm.l", -f, 20), ("upper_arm.r", f, 20), ("lower_arm.l", f, 15), ("lower_arm.r", f, 15)]
    elif name == "brazos_arriba":
        steps += [("upper_arm.l", up, 60), ("upper_arm.r", up, 60)]
    elif name == "sentado":
        steps += [("upper_leg.l", f, 85), ("upper_leg.r", f, 85), ("lower_leg.l", down, 85), ("lower_leg.r", down, 85)]
    for k, tgt, deg in steps:
        pb = B(k)
        if pb is not None:
            toward(arm, pb, tgt, deg)


def edges_of(ob):
    e = np.empty(len(ob.data.edges) * 2, dtype=np.int64)
    ob.data.edges.foreach_get("vertices", e)
    return e.reshape(-1, 2)


def stats(objs, body_objs, rest):
    bvh = REFIT.body_bvh(ctx, body_objs)
    out = {}
    for o in objs:
        co = REFIT.world_coords(ctx, o)
        e, L0 = rest[o.name]
        L = np.linalg.norm(co[e[:, 0]] - co[e[:, 1]], axis=1)
        st = L / np.maximum(L0, 1e-6)
        out[o.name] = {"inside": REFIT.inside_count(co, bvh), "n": len(co),
                       "stretch_p99": float(np.percentile(st, 99)), "stretch_max": float(st.max())}
    return out


POSES = ["reposo", "caminar", "brazos_arriba", "sentado"]
src_g = [bpy.data.objects[n] for n in P["garments"]]
sets = [("Hanka (original)", src_arm, hmA, mA, src_g, srcA)] + \
       [("Manuka %s" % v, dst_arm, hmB, mB, made[v], dstB) for v in variants]
rest = {}
for _, arm, hm, m, gs, _ in sets:
    reset(arm)
    for o in gs:
        e = edges_of(o)
        co = REFIT.world_coords(ctx, o)
        rest[o.name] = (e, np.linalg.norm(co[e[:, 0]] - co[e[:, 1]], axis=1))
report["poses"] = {}
for label, arm, hm, m, gs, bodies in sets:
    for pn in POSES:
        pose(arm, hm, m, pn)
        st = stats(gs, bodies, rest)
        report["poses"].setdefault(label, {})[pn] = st
        log("%-18s %-14s " % (label, pn) + "  ".join(
            "%s: dentro %d (%.1f%%) estira p99 %.2f máx %.2f" % (n.split("_")[0], s["inside"], 100.0 * s["inside"] / s["n"],
                                                                s["stretch_p99"], s["stretch_max"]) for n, s in st.items()))
    reset(arm)

json.dump(report, open(os.path.join(OUT, "report.json"), "w"), indent=1, default=str)

# ---------------------------------------------------------------- render
eng = scn.render
eng.engine = 'BLENDER_WORKBENCH'
scn.display.shading.light = 'STUDIO'
scn.display.shading.color_type = 'OBJECT'
scn.display.shading.show_cavity = True
eng.resolution_x, eng.resolution_y = 640, 900
SKIN, C1, C2 = (0.93, 0.78, 0.68, 1), (0.25, 0.45, 0.85, 1), (0.85, 0.35, 0.3, 1)
hide_words = ("hair", "kemo", "tail", "ear", "accessor", "ring", "jacket", "coat", "belt", "boots",
              "costume", "underwear", "ribbon", "hairpin", "atama")


def visible_body(objs):
    return [o for o in objs if o.type == 'MESH' and not o.name.startswith("CD_")
            and not any(w in o.name.lower() for w in hide_words) and "cd_refit_from" not in o
            and o not in src_g]


def render_set(tag, m, show, garments, views):
    for o in scn.objects:
        o.hide_render = o not in show + garments
    for o in show:
        o.color = SKIN
    for i, o in enumerate(garments):
        o.color = C1 if i % 2 == 0 else C2
    f, s = AV.basis(m["_facing"])
    zlo, zhi = m["zmin"], m["zmax"]
    zc = (zlo + zhi) / 2
    c = AV.center_at(m, zc)
    files = []
    for vn, d in views:
        cd = bpy.data.cameras.new("C"); cd.type = 'ORTHO'; cd.ortho_scale = (zhi - zlo) * 1.35
        cam = bpy.data.objects.new("C", cd); scn.collection.objects.link(cam)
        dv = {"front": f, "side": s, "34": (f + s).normalized(), "back": -f}[vn]
        loc = Vector((c.x, c.y, zc)) + dv * 5.0
        cam.location = loc
        cam.rotation_euler = (Vector((c.x, c.y, zc)) - loc).to_track_quat('-Z', 'Y').to_euler()
        scn.camera = cam
        fp = os.path.join(OUT, "%s_%s.png" % (tag, vn))
        eng.filepath = fp
        bpy.ops.render.render(write_still=True)
        bpy.data.objects.remove(cam)
        files.append(fp)
    return files


def load(fp):
    im = bpy.data.images.load(fp)
    w, h = im.size
    px = np.array(im.pixels[:]).reshape(h, w, 4)
    bpy.data.images.remove(im)
    return px


def montage(rows, name):
    grid = np.concatenate([np.concatenate([load(f) for f in r], axis=1) for r in rows[::-1]], axis=0)
    H, W = grid.shape[:2]
    im = bpy.data.images.new(name, W, H, alpha=True)
    im.pixels[:] = grid.reshape(-1)
    im.filepath_raw = os.path.join(OUT, name + ".png"); im.file_format = 'PNG'; im.save()


bodyA = visible_body([o for o in src_objs])
bodyB = visible_body(dst_objs)
rows = []
for label, arm, hm, m, gs, _ in sets:
    show = bodyA if arm == src_arm else bodyB
    tag = label.split()[0] + "_" + label.split()[1].strip("()")
    r = []
    for pn in POSES:
        pose(arm, hm, m, pn)
        view = "34" if pn != "sentado" else "side"
        r += render_set("%s_%s" % (tag, pn), m, show, gs, [(view, None)])
    reset(arm)
    rows.append(r)
montage(rows, "poses")
# rest, the exported variant: front / side / 3-4 / back, and the shrunk body alone
r1 = render_set("final_reposo", mB, bodyB, main, [("front", 0), ("side", 0), ("34", 0), ("back", 0)])
r2 = render_set("final_cuerpo", mB, bodyB, [], [("front", 0), ("side", 0), ("34", 0), ("back", 0)])
montage([r1, r2], "final")
bpy.ops.wm.save_as_mainfile(filepath=os.path.join(OUT, "refit_s3.blend"), compress=True)
log("done", OUT)
