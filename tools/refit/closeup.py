# Fase 10: close-ups of a refitted garment (shoulders, armpits) against the
# original on its own avatar, coloured by the gap to the skin.
#   blender -b refit_s3.blend --python closeup.py -- OUTDIR [SRC_GARMENT DST_GARMENT]
import bpy, sys, os, math
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

a = sys.argv[sys.argv.index("--") + 1:]
OUT = a[0]
SRC_G = a[1] if len(a) > 1 else "Tops"
DST_G = a[2] if len(a) > 2 else "Tops_auto"
os.makedirs(OUT, exist_ok=True)
ctx = bpy.context
scn = ctx.scene
dg = ctx.evaluated_depsgraph_get()


def wco(ob):
    ev = ob.evaluated_get(dg)
    me = ev.to_mesh()
    mw = ev.matrix_world
    co = [mw @ v.co for v in me.vertices]
    tris = []
    me.calc_loop_triangles()
    tris = [tuple(t.vertices) for t in me.loop_triangles]
    ev.to_mesh_clear()
    return co, tris


def bvh_of(obs):
    V, T = [], []
    for o in obs:
        co, tr = wco(o)
        b = len(V)
        V += co
        T += [(i + b, j + b, k + b) for i, j, k in tr]
    return BVHTree.FromPolygons(V, T, all_triangles=True)


def gaps(g, bvh):
    co, _ = wco(g)
    out = []
    for p in co:
        loc, nrm, _, d = bvh.find_nearest(p, 0.5)
        out.append(d if loc is not None and (p - loc).dot(nrm) >= 0 else -d if loc is not None else 0.5)
    return co, np.array(out)


def colour(g, gap):
    """Colour attribute: blue on the skin, green 1 cm, yellow 2, red 3+ cm, magenta inside."""
    me = g.data
    attr = me.color_attributes.get("CD_Gap") or me.color_attributes.new("CD_Gap", 'FLOAT_COLOR', 'POINT')
    stops = [(0.0, (0.2, 0.3, 1.0)), (0.01, (0.2, 0.9, 0.3)), (0.02, (1.0, 0.9, 0.1)), (0.03, (1.0, 0.15, 0.1))]
    cols = []
    for d in gap:
        if d < 0:
            c = (1.0, 0.0, 1.0)
        else:
            c = stops[-1][1]
            for (d0, c0), (d1, c1) in zip(stops, stops[1:]):
                if d <= d1:
                    t = (d - d0) / (d1 - d0)
                    c = tuple(c0[k] + (c1[k] - c0[k]) * t for k in range(3))
                    break
        cols += [c[0], c[1], c[2], 1.0]
    attr.data.foreach_set("color", cols)
    me.color_attributes.active_color = attr


arms = [o for o in scn.objects if o.type == 'ARMATURE']
src_g = bpy.data.objects[SRC_G]
dst_g = bpy.data.objects[DST_G]
src_arm = next(m.object for m in src_g.modifiers if m.type == 'ARMATURE')
dst_arm = dst_g.parent
bodies = {src_arm: [bpy.data.objects["BodyAll"], bpy.data.objects["Body"]],
          dst_arm: [o for o in scn.objects if o.name.startswith("Manuka_body")] +
                   [o for o in scn.objects if o.name.startswith("Body.") and o.type == 'MESH']}
eng = scn.render
eng.engine = 'BLENDER_WORKBENCH'
sh = scn.display.shading
sh.light = 'STUDIO'
sh.show_cavity = True
eng.resolution_x, eng.resolution_y = 700, 700
report = []
rows = []
for g, arm in ((src_g, src_arm), (dst_g, dst_arm)):
    body = bodies[arm]
    bvh = bvh_of(body)
    co, gap = gaps(g, bvh)
    colour(g, gap)
    # the left shoulder: upper arm head, from the humanoid bone name
    pb = next(b for b in arm.pose.bones if b.name.lower().replace("_", "").replace(".", "").replace(" ", "")
              in ("upperarml", "leftupperarm", "upperarmleft"))
    sj = arm.matrix_world @ pb.head
    # gap stats near the shoulder and armpit
    P = np.array([tuple(p) for p in co])
    near = np.linalg.norm(P - np.array(sj), axis=1) < 0.12
    report.append("%s: cerca del hombro (12 cm) %d vértices, hueco mediana %.1f mm, p90 %.1f, p99 %.1f, máx %.1f mm" % (
        g.name, near.sum(), np.median(gap[near]) * 1000, np.percentile(gap[near], 90) * 1000,
        np.percentile(gap[near], 99) * 1000, gap[near].max() * 1000))
    for o in scn.objects:
        o.hide_render = not (o == g or o in body)
        o.color = (0.93, 0.78, 0.68, 1)
    sh.color_type = 'VERTEX'
    files = []
    for vn, d in (("frente", Vector((0, -1, 0))), ("espalda", Vector((0, 1, 0))), ("arriba", Vector((0.0, -0.3, 1))),
                  ("axila", Vector((0.15, -0.6, -0.8)))):
        cd = bpy.data.cameras.new("C"); cd.type = 'ORTHO'
        cd.ortho_scale = 0.32 * (sj.z / 1.41)
        cam = bpy.data.objects.new("C", cd); scn.collection.objects.link(cam)
        tgt = sj + Vector((-0.04, 0, -0.04)) * (sj.z / 1.41)
        if vn == "axila":
            tgt = sj + Vector((-0.02, 0, -0.07)) * (sj.z / 1.41)
        loc = tgt + d.normalized() * 3.0
        cam.location = loc
        cam.rotation_euler = (tgt - loc).to_track_quat('-Z', 'Y').to_euler()
        scn.camera = cam
        fp = os.path.join(OUT, "%s_%s.png" % (g.name, vn))
        eng.filepath = fp
        bpy.ops.render.render(write_still=True)
        bpy.data.objects.remove(cam)
        files.append(fp)
    rows.append(files)


def load(fp):
    im = bpy.data.images.load(fp); w, h = im.size
    px = np.array(im.pixels[:]).reshape(h, w, 4); bpy.data.images.remove(im); return px


grid = np.concatenate([np.concatenate([load(f) for f in r], 1) for r in rows[::-1]], 0)
H, W = grid.shape[:2]
im = bpy.data.images.new("m", W, H); im.pixels[:] = grid.reshape(-1)
im.filepath_raw = os.path.join(OUT, "hombros.png"); im.file_format = 'PNG'; im.save()
for r in report:
    print("[closeup]", r, flush=True)
