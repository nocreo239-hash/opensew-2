# Fase 10: try field variants on one garment and measure the damage near the
# shoulders: triangles that turn over (a spike or a fold flips its face),
# edges stretched or crushed against the garment's overall scale, and the gap
# to the skin round the shoulder and armpit. Renders a close-up per variant.
#   blender -b SOURCE.blend --python field_lab.py -- PARAMS.json
# PARAMS: {"target", "src_body", "dst_body", "garment", "out", "variants": [{"name", ...refit overrides}]}
import bpy, sys, os, json, math, time, importlib.util
import numpy as np
from mathutils import Vector

a = sys.argv[sys.argv.index("--") + 1:]
P = json.load(open(a[0], encoding="utf-8"))
OUT = P["out"]; os.makedirs(OUT, exist_ok=True)
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if not any(m.endswith("clothing_design.avatar") for m in sys.modules):
    bpy.ops.preferences.addon_enable(module="bl_ext.user_default.clothing_design")
PKG = next(m for m in sys.modules if m.endswith("clothing_design.avatar")).rsplit(".", 1)[0]
spec = importlib.util.spec_from_file_location(PKG + ".refit", os.path.join(REPO, "clothing_design", "refit.py"))
R = importlib.util.module_from_spec(spec); sys.modules[PKG + ".refit"] = R; spec.loader.exec_module(R)
AV = sys.modules[PKG + ".avatar"]
RIG = sys.modules[PKG + ".rig"]
ctx = bpy.context; scn = ctx.scene

src_objs = list(scn.objects)
with bpy.data.libraries.load(P["target"], link=False) as (df, dt):
    dt.objects = list(df.objects)
coll = bpy.data.collections.new("DST"); scn.collection.children.link(coll)
dst_objs = [o for o in dt.objects if o is not None]
for o in dst_objs:
    coll.objects.link(o)
ctx.view_layer.update()
src_body = next(o for o in src_objs if o.name == P["src_body"])
dst_body = next(o for o in dst_objs if o.name.split(".")[0] == P["dst_body"])
dst_arm = next(o for o in dst_objs if o.type == 'ARMATURE')
mA = R.measure(ctx, src_body, dst_objs)
mB = R.measure(ctx, dst_body, src_objs)
bvhA = R.body_bvh(ctx, R.body_parts(src_body, mA))
bvhB = R.body_bvh(ctx, R.body_parts(dst_body, mB))
g = bpy.data.objects[P["garment"]]
co = R.world_coords(ctx, g)
me = g.data
me.calc_loop_triangles()
T = np.array([t.vertices[:] for t in me.loop_triangles])
E = np.empty(len(me.edges) * 2, dtype=np.int64); me.edges.foreach_get("vertices", E); E = E.reshape(-1, 2)
hmB = RIG.humanoid_map(dst_arm)
shB = [dst_arm.matrix_world @ hmB[k].head for k in ("upper_arm.l", "upper_arm.r")]
scale_ab = (mB["landmarks"]["shoulder"] - mB["zmin"]) / (mA["landmarks"]["shoulder"] - mA["zmin"])


def tri_normals(X):
    n = np.cross(X[T[:, 1]] - X[T[:, 0]], X[T[:, 2]] - X[T[:, 0]])
    return n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)


def metrics(new):
    n0, n1 = tri_normals(co), tri_normals(new)
    flip = (np.einsum('ij,ij->i', n0, n1) < 0)
    cen = new[T].mean(axis=1)
    dsh = np.min([np.linalg.norm(cen - np.array(s), axis=1) for s in shB], axis=0)
    zone = dsh < 0.12 * scale_ab / 0.75
    L0 = np.linalg.norm(co[E[:, 0]] - co[E[:, 1]], axis=1)
    L1 = np.linalg.norm(new[E[:, 0]] - new[E[:, 1]], axis=1)
    r = L1 / np.maximum(L0, 1e-7)
    r /= np.median(r)
    ecen = new[E].mean(axis=1)
    ezone = np.min([np.linalg.norm(ecen - np.array(s), axis=1) for s in shB], axis=0) < 0.12 * scale_ab / 0.75
    vz = np.min([np.linalg.norm(new - np.array(s), axis=1) for s in shB], axis=0) < 0.12 * scale_ab / 0.75
    gaps = []
    for p in new[vz]:
        loc, nrm, _, d = bvhB.find_nearest(Vector(p), 0.3)
        gaps.append(d if (Vector(p) - loc).dot(nrm) >= 0 else -d)
    gaps = np.array(gaps)
    return {"flipped": int(flip.sum()), "flipped_shoulder": int((flip & zone).sum()),
            "edge_p1": float(np.percentile(r[ezone], 1)), "edge_p99": float(np.percentile(r[ezone], 99)),
            "edge_max": float(r[ezone].max()),
            "gap_med_mm": float(np.median(gaps) * 1000), "gap_p95_mm": float(np.percentile(gaps, 95) * 1000),
            "inside_shoulder": int((gaps < 0).sum())}


eng = scn.render; eng.engine = 'BLENDER_WORKBENCH'
scn.display.shading.light = 'STUDIO'; scn.display.shading.color_type = 'OBJECT'; scn.display.shading.show_cavity = True
eng.resolution_x, eng.resolution_y = 600, 600
dst_vis = [dst_body] + [o for o in dst_objs if o.type == 'MESH' and o.name.startswith("Body")]


def shots(ob, tag):
    for o in scn.objects:
        o.hide_render = not (o == ob or o in dst_vis)
    for o in dst_vis:
        o.color = (0.93, 0.78, 0.68, 1)
    ob.color = (0.25, 0.45, 0.85, 1)
    sj = shB[0]
    k = scale_ab / 0.75
    files = []
    for vn, d, off in (("frente", Vector((0, -1, 0.15)), Vector((-0.04, 0, -0.03))),
                       ("espalda", Vector((0, 1, 0.15)), Vector((-0.04, 0, -0.03))),
                       ("arriba", Vector((0, -0.2, 1)), Vector((-0.04, 0, 0))),
                       ("axila", Vector((0.1, -0.7, -0.7)), Vector((-0.03, 0, -0.06)))):
        cd = bpy.data.cameras.new("C"); cd.type = 'ORTHO'; cd.ortho_scale = 0.24 * k
        cam = bpy.data.objects.new("C", cd); scn.collection.objects.link(cam)
        tgt = sj + off * k
        cam.location = tgt + d.normalized() * 3
        cam.rotation_euler = (tgt - cam.location).to_track_quat('-Z', 'Y').to_euler()
        scn.camera = cam
        fp = os.path.join(OUT, "%s_%s.png" % (tag, vn)); eng.filepath = fp
        bpy.ops.render.render(write_still=True); bpy.data.objects.remove(cam); files.append(fp)
    return files


rows, res = [], {}
defaults = {k: getattr(R, k) for k in ("SMOOTHING", "STEPS", "CONFLICT", "SNAP", "TORSO_SHELLS", "LIMB_SHELLS", "FIELD_RELAX", "CLIP_ROUNDS", "CLIP_RELAX", "CLEARANCE", "CLIP_RINGS", "ARM_T0")}
for var in P["variants"]:
    for k, v in defaults.items():
        setattr(R, k, v)
    for k, v in var.items():
        if k not in ("name", "clip"):
            setattr(R, k.upper(), tuple(v) if isinstance(v, list) else v)
    t = time.perf_counter()
    field, info = R.build_field(ctx, src_body, dst_body, mA=mA, mB=mB, log=lambda *x: None)
    new = R.refit_coords(co, me, field, bvhB, bool(var.get("clip")))[0]
    m = metrics(new)
    m["points"] = info["points"]; m["s"] = round(time.perf_counter() - t, 1)
    res[var["name"]] = m
    print("[lab] %-22s %s" % (var["name"], json.dumps(m)), flush=True)
    ob = bpy.data.objects.new("lab_" + var["name"], g.data.copy()); coll.objects.link(ob)
    if ob.data.shape_keys:
        ob.shape_key_clear()
    ob.data.vertices.foreach_set("co", new.reshape(-1)); ob.data.update()
    rows.append(shots(ob, var["name"]))
json.dump(res, open(os.path.join(OUT, "lab.json"), "w"), indent=1)


def load(fp):
    im = bpy.data.images.load(fp); w, h = im.size
    px = np.array(im.pixels[:]).reshape(h, w, 4); bpy.data.images.remove(im); return px


grid = np.concatenate([np.concatenate([load(f) for f in r], 1) for r in rows[::-1]], 0)
H, W = grid.shape[:2]
im = bpy.data.images.new("m", W, H); im.pixels[:] = grid.reshape(-1)
im.filepath_raw = os.path.join(OUT, "lab.png"); im.file_format = 'PNG'; im.save()
