# Fase 10, sesión 4: hard cases. Several garments at once, in layers (each
# one kept outside the ones under it), shape keys kept, automatic weights,
# Shrink Body, poses and one FBX per garment.
#
#   blender -b SOURCE.blend --python refit_s4.py -- PARAMS.json
#
# PARAMS: {"target": ".../MANUKA.blend", "src_body": "BodyAll", "dst_body": "Manuka_body",
#          "garments": ["Tops", "Jacket", "Coat"], "src": "Hanka", "dst": "Manuka",
#          "out": ".../s4_a", "export": true, "tag": "a"}
import bpy, sys, os, json, math, time, importlib.util
import numpy as np
from mathutils import Vector, Matrix

a = sys.argv[sys.argv.index("--") + 1:]
P = json.load(open(a[0], encoding="utf-8"))
OUT = P["out"]
os.makedirs(OUT, exist_ok=True)
T0 = time.perf_counter()
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC, DST = P.get("src", "A"), P.get("dst", "B")


def log(*x):
    print("[s4 %6.1fs]" % (time.perf_counter() - T0), *x, flush=True)


def short(name):
    o = bpy.data.objects.get(name)
    s = o.get("cd_refit_from", name) if o is not None else name
    return s.split("_")[-1]


if not any(m.endswith("clothing_design.avatar") for m in sys.modules):
    bpy.ops.preferences.addon_enable(module="bl_ext.user_default.clothing_design")
PKG = next(m for m in sys.modules if m.endswith("clothing_design.avatar")).rsplit(".", 1)[0]


def repo_module(name):
    spec = importlib.util.spec_from_file_location(PKG + "." + name, os.path.join(REPO, "clothing_design", name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[PKG + "." + name] = mod
    spec.loader.exec_module(mod)
    return mod


AV = sys.modules[PKG + ".avatar"]
RIG = sys.modules[PKG + ".rig"]
SIM = sys.modules[PKG + ".sim"]
SHRINK = repo_module("shrink")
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
REFIT.HANDS = P.get("hands", True)
body_shapes, liftA, liftB = REFIT.match_heels(ctx, src_body, dst_body, src_objs, dst_objs, log=log) if P.get("heels", True) else ({}, None, None)
# a heel key put both feet in the same pose: rings along feet of different
# shapes (Hanka's long foot on tiptoe) then bent the shoe flat and tore the stocking
REFIT.FEET = P.get("feet", "axis" if body_shapes else "auto")

field, info = REFIT.build_field(ctx, src_body, dst_body, hide_a=src_objs, hide_b=dst_objs, log=log)
mA, mB, bvhA, bvhB = info["mA"], info["mB"], info["bvhA"], info["bvhB"]
srcA = REFIT.body_parts(src_body, mA)
dstB = REFIT.body_parts(dst_body, mB)

# ---------------------------------------------------------------- weights helpers
hmA, hmB = RIG.humanoid_map(src_arm), RIG.humanoid_map(dst_arm)
bone_by_part = {k: pb.name for k, pb in hmB.items()}
part_of_A = {pb.name: k for k, pb in hmA.items()}
deformB = {b.name for b in dst_arm.data.bones if b.use_deform}


def weight_table(ob):
    names = {g.index: g.name for g in ob.vertex_groups}
    return [{names[e.group]: e.weight for e in v.groups if e.weight > 1e-4 and e.group in names}
            for v in ob.data.vertices]


def set_weights(ob, table):
    keep = [vg.name for vg in ob.vertex_groups if vg.name.startswith("CD_") or vg.name in
            {kb.vertex_group for kb in (ob.data.shape_keys.key_blocks if ob.data.shape_keys else [])}]
    for vg in list(ob.vertex_groups):
        if vg.name not in keep:
            ob.vertex_groups.remove(vg)
    groups = {}
    for i, ws in enumerate(table):
        for n, w in ws.items():
            vg = groups.get(n) or ob.vertex_groups.get(n) or ob.vertex_groups.new(name=n)
            groups[n] = vg
            vg.add([i], w, 'REPLACE')


def part_of(n):
    """The humanoid part a bone of A belongs to: its own, else its nearest
    humanoid ancestor's (a skirt, coat, breast or shoe bone moves with the
    hips, chest or foot it hangs from)."""
    b = src_arm.data.bones.get(n)
    while n:
        part = part_of_A.get(n)
        if part is None:
            p, sd = RIG.parse(n)
            part = (p + sd) if p else None
        if part is not None and part in bone_by_part:
            return part
        b = b.parent if b is not None else None
        n = b.name if b is not None else None
    return None


def smooth_weights(ob, table, iters=6, a=0.5, keep=4):
    """The table smoothed along the garment's edges: a triangle whose corners
    hang from different legs (the crotch of shorts with transferred weights)
    stretched 40x when walking."""
    names = sorted({n for ws in table for n in ws})
    col = {n: i for i, n in enumerate(names)}
    W = np.zeros((len(table), len(names)))
    for i, ws in enumerate(table):
        for n, w in ws.items():
            W[i, col[n]] = w
    e = edges_of(ob)
    deg = np.bincount(e.ravel(), minlength=len(W)).astype(float)
    for _ in range(iters):
        acc = np.zeros_like(W)
        np.add.at(acc, e[:, 0], W[e[:, 1]])
        np.add.at(acc, e[:, 1], W[e[:, 0]])
        has = deg > 0
        W[has] = (1 - a) * W[has] + a * acc[has] / deg[has, None]
    return _as_table(W, names, keep)


def remap_weights(orig, robust):
    out, unmapped = [], 0
    for ws, wr in zip(orig, robust):
        mapped, rest = {}, 0.0
        for n, w in ws.items():
            part = part_of(n)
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


# ---------------------------------------------------------------- layers
def median_gap(g, bvh):
    co = REFIT.world_coords(ctx, g)
    idx = np.linspace(0, len(co) - 1, min(len(co), 600)).astype(int)
    d = [bvh.find_nearest(Vector(co[i]), 1.0)[3] or 1.0 for i in idx]
    return float(np.median(d))


src_g = [bpy.data.objects[n] for n in P["garments"]]
gap0 = {g.name: median_gap(g, bvhA) for g in src_g}
order = sorted(src_g, key=lambda g: gap0[g.name])
log("layer order (median gap to the skin):", ", ".join("%s %.1f mm" % (g.name, gap0[g.name] * 1000) for g in order))


def overlaps(a_co, b_co, pad=0.03):
    lo1, hi1 = a_co.min(0) - pad, a_co.max(0) + pad
    lo2, hi2 = b_co.min(0), b_co.max(0)
    return bool(np.all(hi1 >= lo2) and np.all(hi2 >= lo1))


def garment_bvh(co, ob):
    from mathutils.bvhtree import BVHTree
    me = ob.data
    me.calc_loop_triangles()
    return BVHTree.FromPolygons([tuple(v) for v in co], [tuple(t.vertices) for t in me.loop_triangles],
                                all_triangles=True)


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
    steps = []
    mirror = name == "caminar2"          # the same step, the other leg
    if mirror:
        name = "caminar"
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
        if mirror:
            k = k[:-1] + {"l": "r", "r": "l"}[k[-1]]
        pb = hm.get(k)
        if pb is not None:
            toward(arm, pb, tgt, deg)


def edges_of(ob):
    e = np.empty(len(ob.data.edges) * 2, dtype=np.int64)
    ob.data.edges.foreach_get("vertices", e)
    return e.reshape(-1, 2)




def _welded(ob, co):
    """Vertices closer than 0.1 mm are one (seams are split in the author's
    mesh): (id per vertex, adjacency {id: [(id, length)]}, count)."""
    key, ids = {}, np.empty(len(co), dtype=int)
    for i, p in enumerate(np.round(co * 1e4).astype(np.int64)):
        ids[i] = key.setdefault(tuple(p), len(key))
    adj = [dict() for _ in range(len(key))]
    for a, b in edges_of(ob):
        ia, ib = ids[a], ids[b]
        if ia != ib:
            l = float(np.linalg.norm(co[a] - co[b]))
            adj[ia][ib] = adj[ib][ia] = l
    return ids, adj, len(key)


def _reach(adj, starts, far):
    """{id: distance along the cloth} from starts, up to far (Dijkstra)."""
    import heapq
    d = {s: 0.0 for s in starts}
    h = [(0.0, s) for s in starts]
    while h:
        x, i = heapq.heappop(h)
        if x > d[i]:
            continue
        for j, l in adj[i].items():
            y = x + l
            if y <= far and y < d.get(j, 1e9):
                d[j] = y
                heapq.heappush(h, (y, j))
    return d


def zone_smooth(ob, table, bad, sigma, radius, keep=4):
    """The table blurred over sigma METRES of cloth, only near the vertices
    `bad`. Passes over the edges blur by edge count: in the crotch of shorts
    squeezed onto The Beast the edges measure 1.5 mm, and 40 passes spread
    the jump from one leg to the other over barely a centimetre."""
    co = np.asarray(REFIT.world_coords(ctx, ob))
    ids, adj, n = _welded(ob, co)
    names = sorted({k for ws in table for k in ws})
    col = {k: i for i, k in enumerate(names)}
    W, cnt = np.zeros((n, len(names))), np.zeros(n)
    for v, ws in enumerate(table):
        cnt[ids[v]] += 1
        for k, w in ws.items():
            W[ids[v], col[k]] += w
    W /= cnt[:, None]
    # dense spots must not outvote the rest: each vertex counts by its area
    area = np.array([(np.mean(list(a.values())) if a else 1e-4) ** 2 for a in adj])
    near = _reach(adj, sorted({int(ids[v]) for v in bad}), radius)
    out = W.copy()
    for i, di in near.items():
        loc = _reach(adj, [i], 2.5 * sigma)
        js = np.fromiter(loc.keys(), dtype=int)
        g = np.exp(-0.5 * (np.fromiter(loc.values(), dtype=float) / sigma) ** 2) * area[js]
        t = min(1.0, di / radius)
        m = 1.0 - t * t * (3 - 2 * t)
        out[i] = (1 - m) * W[i] + m * (g[:, None] * W[js]).sum(0) / g.sum()
    return _as_table(out[ids], names, keep)


def _as_table(W, names, keep=4):
    """The `keep` strongest bones of each row. What the next one has is taken
    off all of them, so a bone fades out before it is dropped: cut short, two
    vertices 2 mm apart in the crotch of shorts kept one leg each."""
    res = []
    for row in W:
        o = np.argsort(row)[::-1]
        if len(o) > keep:
            row = np.maximum(row - row[o[keep]], 0.0) if row[o[0]] - row[o[keep]] > 1e-3 else row
        top = [k for k in o[:keep] if row[k] > 1e-3]
        t = sum(row[k] for k in top) or 1.0
        res.append({names[k]: float(row[k] / t) for k in top})
    return res


def layer_weights(ob, table, inner, near=0.03, far=0.12, legs=False):
    """The table drawn toward the weights of whatever lies right under each
    vertex (a garment or the skin): layers that bend alike do not cross. Full
    within `near`, none beyond `far`: the loose part of a coat keeps its own.
    Nor does a skirt take the legs', unless `legs`: shorts are to."""
    from mathutils.kdtree import KDTree
    pts, tabs = [], []
    for x in inner:
        pts += list(REFIT.world_coords(ctx, x))
        tabs += weight_table(x)
    kd = KDTree(len(pts))
    for i, p in enumerate(pts):
        kd.insert(p, i)
    kd.balance()
    out = []
    for p, ws in zip(REFIT.world_coords(ctx, ob), table):
        hits = kd.find_n(p, 4)
        d = hits[0][2]
        t = min(1.0, max(0.0, (d - near) / (far - near)))
        m = 1.0 - t * t * (3 - 2 * t)
        mix, tot = {}, 0.0
        if m > 0:
            for _, j, dj in hits:
                k = 1.0 / (dj + 0.002)
                for b, w in tabs[j].items():
                    if b in deformB:
                        mix[b] = mix.get(b, 0.0) + k * w
                        tot += k * w
            if tot > 0 and not legs:
                m *= max(0.0, 1.0 - 2.0 * sum(w for b, w in mix.items() if b in LEG_BONES) / tot)
        if tot <= 0:
            out.append(dict(ws))
            continue
        out.append({b: m * mix.get(b, 0.0) / tot + (1 - m) * ws.get(b, 0.0) for b in set(mix) | set(ws)})
    return smooth_weights(ob, out, iters=4)


LEG_BONES = set()
for k_ in ("upper_leg.l", "upper_leg.r"):
    if k_ in hmB:
        LEG_BONES |= {hmB[k_].name} | {b.name for b in hmB[k_].bone.children_recursive}


FOOT_BONES = set()
for k_ in ("foot.l", "foot.r"):
    if k_ in hmB:
        FOOT_BONES |= {hmB[k_].name} | {b.name for b in hmB[k_].bone.children_recursive}


def dangling(g):
    """Per vertex, whether its author hung it mostly from bones that are no
    part of the body (skirt and strap chains): what swings on its own must
    not take the weights of the leg it happens to hang beside."""
    # twist bones are the arm's, whatever the humanoid map leaves out
    own = lambda b: b not in part_of_A and "twist" not in b.lower()
    return [sum(w for b, w in ws.items() if own(b)) > 0.5 for ws in weight_table(g)]


def on_legs(gname):
    """Shorts or trousers: worn close, and their author hung a good part of
    them from the legs."""
    legs = {k for k in bone_by_part if k.startswith(("upper_leg", "lower_leg"))}
    t = weight_table(bpy.data.objects[gname])
    n = sum(sum(w for b, w in ws.items() if part_of(b) in legs) > 0.3 for ws in t)
    return gap0[gname] < 0.015 and n > 0.15 * len(t)


def islands_follow(ob, table, size=0.06, reach=0.03):
    """Small loose pieces (eyelets, buttons, buckles) move rigidly with the
    cloth they sit on: with weights of their own The Beast's coat left its
    eyelets floating behind the strap."""
    from mathutils.kdtree import KDTree
    co = np.asarray(REFIT.world_coords(ctx, ob))
    ids, adj, n = _welded(ob, co)
    comp = -np.ones(n, dtype=int)
    k = 0
    for i in range(n):
        if comp[i] < 0:
            st = [i]
            comp[i] = k
            while st:
                a = st.pop()
                for b in adj[a]:
                    if comp[b] < 0:
                        comp[b] = k
                        st.append(b)
            k += 1
    cv = comp[ids]
    groups = [np.nonzero(cv == c)[0] for c in range(k)]
    small = [len(g) < len(co) * 0.2 and np.ptp(co[g], axis=0).max() < size for g in groups]
    big = [v for g, sm in zip(groups, small) if not sm for v in g]
    if not big or not any(small):
        return table
    kd = KDTree(len(big))
    for i, v in enumerate(big):
        kd.insert(co[v], v)
    kd.balance()
    out = list(table)
    for g, sm in zip(groups, small):
        if not sm:
            continue
        near = min((kd.find(co[v])[2], kd.find(co[v])[1]) for v in g)
        if near[0] > reach:
            continue
        hits = [j for _, j, _ in kd.find_n(co[near[1]], 4)]
        mix = {}
        for j in hits:
            for b, w in table[j].items():
                mix[b] = mix.get(b, 0.0) + w / len(hits)
        top = dict(sorted(mix.items(), key=lambda x: -x[1])[:4])
        t = sum(top.values()) or 1.0
        for v in g:
            out[v] = {b: w / t for b, w in top.items()}
    return out


report = {"field": {k: info[k] for k in ("knots", "points", "snap_mm", "seconds")}, "garments": {}, "body_shapes": body_shapes, "order": [g.name for g in order]}
made, done = [], []          # done: (name, rest coords, bvh) of refitted garments
masks = {}                   # (under, over): over's vertices outside under in the original
tables = {}                  # garment: {variant: weight table}
for g in order:
    gname = g.name
    orig = weight_table(g)
    gco = REFIT.world_coords(ctx, g)
    # garments under this one: for each one refitted before it, the vertices
    # that lay outside it in the original stay outside, by no more than they were
    under_src, under = [], []
    for n, _, b in done:
        y = bpy.data.objects[n]
        yco = REFIT.world_coords(ctx, y)
        if not overlaps(gco, yco):
            continue
        side = REFIT.layer_sides(gco, garment_bvh(yco, y), bvhA)
        mask = np.nan_to_num(side, nan=-1.0) > 0
        if mask.sum() < 20:
            continue
        clear = np.minimum(REFIT.LAYER_CLEARANCE, np.nan_to_num(side, nan=0.0))
        under_src.append(n)
        under.append((b, mask, clear))
        masks[(n, gname)] = mask
    ob, rep = REFIT.refit_object(ctx, g, field, bvhB, coll, name="%s_%s" % (gname, DST), under=under)
    log("%s: %d verts, %d keys; inside after field %d; clipping %d in -> %d left (%.1fs); over %s" % (
        gname, rep["verts"], rep.get("shape_keys", 0), rep["inside_mapped"], rep["clip_in"], rep["clip_left"],
        rep["clip_s"], under_src or "-"))
    rest_co = REFIT.world_coords(ctx, ob)
    for m in list(ob.modifiers):
        ob.modifiers.remove(m)
    ob.vertex_groups.clear()
    t = time.perf_counter()
    ok, msg = SIM.bind_to_armature(ctx, ob, dst_body, 'ROBUST')
    robust = weight_table(ob)
    table, unm = remap_weights(orig, robust)
    tables[gname] = {"robust": robust, "author": table,
                     "robust_suave": smooth_weights(ob, robust), "author_suave": smooth_weights(ob, table),
                     # the author's weights walk better, the transferred ones sit better
                     "mezcla": smooth_weights(ob, [{n: 0.5 * a.get(n, 0.0) + 0.5 * r.get(n, 0.0) for n in set(a) | set(r)}
                                                  for a, r in zip(table, robust)], iters=3),
                     # much smoother: big bodies (The Beast) pull hard at the
                     # seams between bones; the cloth spreads it
                     "robust_muy_suave": smooth_weights(ob, robust, iters=20),
                     "robust_40": smooth_weights(ob, robust, iters=40),
                     "mezcla_suave": smooth_weights(ob, [{n: 0.5 * a.get(n, 0.0) + 0.5 * r.get(n, 0.0) for n in set(a) | set(r)}
                                                         for a, r in zip(table, robust)], iters=12)}

    log("  bind: %s; %d verts with no humanoid bone above theirs; keys after bind %d (%.1fs)" % (
        msg, unm, len(ob.data.shape_keys.key_blocks) - 1 if ob.data.shape_keys else 0, time.perf_counter() - t))
    rep.update(bind=msg, unmapped=unm, under=under_src)
    mw = ob.matrix_world.copy()
    ob.parent = dst_arm
    ob.matrix_world = mw
    ob.cd.is_garment = True
    ob.cd.garment = "Refit_%s" % gname
    ob["cd_refit_from"] = gname
    made.append(ob)
    done.append((gname, rest_co, garment_bvh(rest_co, ob)))
    report["garments"][gname] = rep

# ---------------------------------------------------------------- weights: pick by test
def layer_inside(outer_co, inner_co, inner_ob, body_bvh, mask):
    """Vertices of an outer garment that were outside the one beneath it in
    the original and now sit under it."""
    side = REFIT.layer_sides(outer_co[mask], garment_bvh(inner_co, inner_ob), body_bvh)
    return int(np.sum(np.nan_to_num(side, nan=1.0) < 0))


def pose_scores(ob, arm, hm, m, body, inner=()):
    """Per pose (walk, arms up, sit), lower is better: edge stretch and skin
    poking through."""
    reset(arm)
    e = edges_of(ob)
    co = REFIT.world_coords(ctx, ob)
    L0 = np.linalg.norm(co[e[:, 0]] - co[e[:, 1]], axis=1)
    # cloth on the skin at rest must stay on it (Unity: p98 of the gap
    # growth under 3 cm): The Beast's coat lifted 5 cm off his back walking
    bvh0 = REFIT.body_bvh(ctx, body)
    d0 = np.array([bvh0.find_nearest(v)[3] for v in co])
    tight = np.nonzero(d0 <= 0.025)[0]
    tight = tight[np.linspace(0, len(tight) - 1, min(len(tight), 1500)).astype(int)] if len(tight) else tight
    out = []
    for pn in ("caminar", "brazos_arriba", "sentado"):
        pose(arm, hm, m, pn)
        c = REFIT.world_coords(ctx, ob)
        st = (np.linalg.norm(c[e[:, 0]] - c[e[:, 1]], axis=1) / np.maximum(L0, 1e-6))[L0 >= 1e-3]   # not sub-mm stitching
        bvh = REFIT.body_bvh(ctx, body)
        idx = np.linspace(0, len(c) - 1, min(len(c), 800)).astype(int)
        ins = REFIT.inside_count(c[idx], bvh) / len(idx)
        grow = 0.0
        if len(tight) >= 20:
            g = np.array([bvh.find_nearest(c[i])[3] for i in tight]) - d0[tight]
            grow = float(np.percentile(g, 98))
        # the worst edges count too: Unity's test fails a garment at 3x
        out.append((np.percentile(st, 99) - 1) + 0.02 * min(st.max(), 30) + 20 * float((st > 2.5).mean()) + 3 * ins
                   + 30 * max(0.0, grow)
                   + 20 * sum(layer_inside(c, REFIT.world_coords(ctx, x), x, bvh, mk) for x, mk in inner) / len(c))
    reset(arm)
    return out


POSES = ("caminar", "brazos_arriba", "sentado")


def weight_score(ob, ref, inner=()):
    """What the weights add to the stretch the original garment already has
    in each pose (its author accepts shorts that pull when sitting), plus a
    little of the plain score to break ties."""
    sc = pose_scores(ob, dst_arm, hmB, mB, dstB, inner)
    s = sum(max(0.0, a - r) + 0.25 * a for a, r in zip(sc, ref))
    return s, ["%s %.2f/%.2f" % (p, a, r) for p, a, r in zip(POSES, sc, ref)]


COVER_POSES = ("caminar", "caminar2", "brazos_arriba", "sentado")


def _outward(co, bvh):
    """Per point, the direction away from the skin."""
    d = np.zeros_like(co)
    for i, p in enumerate(co):
        l, n, _, _ = bvh.find_nearest(Vector(p))
        v = Vector(p) - l
        d[i] = (n if v.dot(n) < 0 or v.length < 1e-4 else v.normalized())
    return d


def _covered(outer_co, outer, inner_co, dirs, only=None):
    """For each vertex of the garment beneath: 1 the outer one lies over it,
    -1 it has come out through it, 0 neither; with the depth and the outer's
    triangle where it came out."""
    b = garment_bvh(outer_co, outer)
    st, dep, tri = np.zeros(len(inner_co), int), np.zeros(len(inner_co)), -np.ones(len(inner_co), int)
    for i in (range(len(inner_co)) if only is None else only):
        p, d = Vector(inner_co[i]), Vector(dirs[i])
        if b.ray_cast(p + d * 1e-4, d, 0.12)[0] is not None:
            st[i] = 1
            continue
        h = b.ray_cast(p - d * 1e-4, -d, 0.10)
        if h[0] is not None:
            st[i], tri[i], dep[i] = -1, h[2], h[3]
    return st, dep, tri


def unpoke(ob, inner, rounds=16, spread=0.05, most=0.04, poses=COVER_POSES):
    """A little more room in the garment where the ones beneath come out
    through it in a pose: the push each place needs there is taken back to
    the rest shape and spread over the cloth round it. (Weights could not do
    it: in the armpit of a coat the ribs and the arm ask the same cloth to go
    opposite ways.) Keeps the best round that does not stretch the cloth more.
    poses=("reposo",): at rest, what the original covered and has come out
    (the layers were kept apart vertex by vertex: a coarse triangle of the
    stocking still cut the shoe).
    Returns (points out before, after, largest move)."""
    from scipy.spatial import cKDTree
    at_rest = poses == ("reposo",)
    reset(dst_arm)
    reset(src_arm)
    rest = np.asarray(REFIT.world_coords(ctx, ob), dtype=float)
    bv0 = REFIT.body_bvh(ctx, dstB)

    def points(x):
        """Its vertices and the middle of its triangles."""
        c = np.asarray(REFIT.world_coords(ctx, x))
        x.data.calc_loop_triangles()
        return np.vstack([c, [c[list(t.vertices)].mean(0) for t in x.data.loop_triangles]])

    mine = on_legs(ob["cd_refit_from"])
    covered = []
    for x in inner:
        xc = points(x)
        st, dep, _ = _covered(rest, ob, xc, _outward(xc, bv0))
        # out already at rest, but not in the original
        src_x, src_o = bpy.data.objects[x["cd_refit_from"]], bpy.data.objects[ob["cd_refit_from"]]
        back = np.nonzero((st == -1) & (dep < 0.04))[0]
        if len(back):
            so = points(src_x)
            if len(so) == len(xc):
                was, _, _ = _covered(np.asarray(REFIT.world_coords(ctx, src_o), dtype=float), src_o, so, _outward(so, bvhA), back)
                st[back[was[back] == 1]] = 1
        # out by a hair in the original too, in the middle of what it covers:
        # its author's slip (Hanka's top through the shoulder of her jacket),
        # not a collar meant to lie on top
        slip = np.nonzero((st == -1) & (dep < 0.006))[0]
        if len(slip):
            near = cKDTree(xc)
            st[[i for i in slip if np.mean(st[near.query_ball_point(xc[i], 0.04)] == 1) > 0.6]] = 1
        # not the legs under a skirt: it cannot be made wide enough for a step
        leg = np.array([not at_rest and not mine and sum(w for b, w in ws.items() if b in LEG_BONES - FOOT_BONES) > 0.2 for ws in weight_table(x)])
        leg = np.r_[leg, [any(leg[v] for v in t.vertices) for t in x.data.loop_triangles]]
        covered.append(np.nonzero((st == 1) & ~leg)[0])
    e = edges_of(ob)
    tris = [tuple(t.vertices) for t in ob.data.loop_triangles]
    table = weight_table(ob)
    ids, _, nw = _welded(ob, rest)
    mw, inv = dst_arm.matrix_world, np.array(ob.matrix_world.inverted())[:3, :3]
    # how alike two places move: a push on the ribs must not drag the sleeve
    # that lies beside them with the arms out
    allb = sorted({k for ws in table for k in ws})
    W = np.array([[ws.get(k, 0.0) for k in allb] for ws in table])
    W /= np.maximum(np.linalg.norm(W, axis=1, keepdims=True), 1e-9)
    used = sorted({k for ws in table for k in ws if dst_arm.pose.bones.get(k)})
    keys = ob.data.shape_keys
    blocks = list(keys.key_blocks) if keys else [None]
    base = []
    for kb in blocks:
        a = np.empty(len(rest) * 3)
        (kb.data if kb else ob.data.vertices).foreach_get("co", a)
        base.append(a.reshape(-1, 3))

    def move(d):
        local = d @ inv.T
        for kb, a in zip(blocks, base):
            (kb.data if kb else ob.data.vertices).foreach_set("co", (a + local).ravel())
        if keys:
            ob.data.vertices.foreach_set("co", (base[0] + local).ravel())
        ob.data.update()
        ctx.view_layer.update()

    total = np.zeros_like(rest)
    best = first = limit = None
    for r in range(rounds + 1):
        move(total)
        reset(dst_arm)
        now = rest + total
        l0 = rest if at_rest else now
        l0 = np.linalg.norm(l0[e[:, 0]] - l0[e[:, 1]], axis=1)
        keep = l0 >= 1e-3
        need, n_out, p99, mx = np.zeros_like(rest), 0, 1.0, 1.0
        for pn in poses:
            pose(dst_arm, hmB, mB, pn)
            bv = REFIT.body_bvh(ctx, dstB)
            oc = np.asarray(REFIT.world_coords(ctx, ob))
            sr = (np.linalg.norm(oc[e[:, 0]] - oc[e[:, 1]], axis=1) / np.maximum(l0, 1e-6))[keep]
            p99, mx = max(p99, float(np.percentile(sr, 99))), max(mx, float(sr.max()))
            R = {k: np.array((mw @ dst_arm.pose.bones[k].matrix @ dst_arm.pose.bones[k].bone.matrix_local.inverted()
                              @ mw.inverted()).to_3x3()) for k in used}
            for x, cov in zip(inner, covered):
                xc = points(x)
                dirs = _outward(xc, bv)
                st, dep, tri = _covered(oc, ob, xc, dirs, cov)
                # deeper than that is the far side of a shoe or a sleeve, seen
                # through an opening, and pushing that wrecks it
                for i in np.nonzero((st == -1) & (dep < (0.02 if at_rest else 0.05)))[0]:
                    # deep in the armpit nobody sees it
                    if bv.ray_cast(Vector(xc[i]) + Vector(dirs[i]) * 0.01, Vector(dirs[i]), 0.03 if at_rest else 0.4)[0] is not None:
                        continue
                    n_out += 1
                    for v in tris[tri[i]]:
                        B = sum(w * R[k] for k, w in table[v].items() if k in R)
                        if not isinstance(B, np.ndarray) or abs(np.linalg.det(B)) < 0.1:
                            continue
                        d = np.linalg.solve(B, dirs[i] * (dep[i] + 0.004))
                        if d @ d > need[v] @ need[v]:
                            need[v] = d
        reset(dst_arm)
        big = float(np.linalg.norm(total, axis=1).max())
        if P.get("debug"):
            print("UNP", r, n_out, "p99 %.2f max %.2f mueve %.1f cm" % (p99, mx, big * 100))
        if first is None:
            first, limit = n_out, (max(p99 + 0.05, 1.5), max(mx, 3.0))
        # a centimetre more room for a handful of points is not worth it
        if best is None or (n_out < best[0] - 0.05 * first * (not at_rest) and p99 <= limit[0] and mx <= limit[1]):
            best = (n_out, total.copy(), big)
        src = np.nonzero((need ** 2).sum(1))[0]
        if not len(src) or first < 10:      # a point or two is not worth bending a buckle
            break
        dist, jj = cKDTree(rest[src]).query(rest, k=min(8, len(src)), distance_upper_bound=2.5 * spread)
        dist, jj = dist.reshape(len(rest), -1), jj.reshape(len(rest), -1)
        ok = np.isfinite(dist)
        g = np.where(ok, np.exp(-0.5 * (np.where(ok, dist, 0) / spread) ** 2), 0.0)
        g = g * np.einsum("ik,ijk->ij", W, W[src[np.where(ok, jj, 0)]])
        add = np.einsum("ij,ijk->ik", g, need[src[np.where(ok, jj, 0)]]) / np.maximum(g.sum(1), 1e-9)[:, None]
        total = total + 0.6 * add * g.max(1)[:, None]
        # smooth over the cloth: a step between two places pushed apart is a crease
        total = REFIT.relax_move(rest, rest + total, ob.data, 4) - rest
        n = np.linalg.norm(total, axis=1)
        total *= np.minimum(1.0, most / np.maximum(n, 1e-9))[:, None]
        # the copies of a split vertex move together: seams stay shut
        S, c = np.zeros((nw, 3)), np.zeros(nw)
        np.add.at(S, ids, total)
        np.add.at(c, ids, 1)
        total = (S / c[:, None])[ids]
    if best[0] > first * 0.5:       # centimetres of push for next to nothing: leave it as it was
        best = (first, np.zeros_like(rest), 0.0)
    move(best[1])
    reset(dst_arm)
    return first, best[0], best[2]


def untangle(ob, rounds=12):
    """A garment's own layers back in order at rest: what its author had
    under another part of it and has come out (the lining of the coat's
    turned-up cuff, through the cuff). The two sides part, half each, along
    the cloth and not across it. Returns (points out before, after)."""
    reset(dst_arm)
    reset(src_arm)
    src = bpy.data.objects[ob["cd_refit_from"]]
    me = ob.data
    me.calc_loop_triangles()
    tris = np.array([t.vertices[:] for t in me.loop_triangles])
    rest = np.asarray(REFIT.world_coords(ctx, ob), dtype=float)
    so = np.asarray(REFIT.world_coords(ctx, src), dtype=float)
    if len(so) != len(rest):
        return 0, 0
    pts = lambda c: np.vstack([c, c[tris].mean(1)])
    bv = REFIT.body_bvh(ctx, dstB)
    p0 = pts(so)
    was, _, _ = _covered(so, src, p0, _outward(p0, bvhA))
    look = np.nonzero(was == 1)[0]
    ids, _, nw = _welded(ob, rest)
    # zips and buckles are all parts one under another: left alone
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    ed = ids[edges_of(ob)]
    comp = connected_components(coo_matrix((np.ones(len(ed)), (ed[:, 0], ed[:, 1])), (nw, nw)), directed=False)[1][ids]
    trim = np.zeros(len(rest), bool)
    for c in range(comp.max() + 1):
        if np.ptp(rest[comp == c], axis=0).max() < 0.15:
            trim |= comp == c
    trim_p = np.r_[trim, trim[tris[:, 0]]]
    look = look[~trim_p[look]]
    total = np.zeros_like(rest)
    first = best = out0 = None
    for r in range(rounds + 1):
        p = pts(rest + total)
        d = _outward(p, bv)
        st, dep, tri = _covered(rest + total, ob, p, d, look)
        out = [i for i in look if st[i] == -1 and dep[i] < 0.015 and not trim[tris[tri[i]][0]]]
        if first is None:
            first, out0 = len(out), out
        if best is None or len(out) < best[0]:
            best = (len(out), total.copy(), out)
        if P.get("debug"):
            print("UNT", r, len(out), "%.1f mm" % (np.linalg.norm(total, axis=1).max() * 1000))
        if not out or first < 10:
            break
        need, n = np.zeros((nw, 3)), np.zeros(nw)
        for i in out:
            v = d[i] * (dep[i] + 0.004) * 0.5
            for k in ([i] if i < len(rest) else tris[i - len(rest)]):
                need[ids[k]] -= v
                n[ids[k]] += 1
            for k in tris[tri[i]]:
                need[ids[k]] += v
                n[ids[k]] += 1
        total = total + (need / np.maximum(n, 1)[:, None])[ids]
        total = REFIT.relax_move(rest, rest + total, me, 2, link=1e-4) - rest
        m, c = np.zeros((nw, 3)), np.zeros(nw)
        np.add.at(m, ids, total)
        np.add.at(c, ids, 1)
        total = (m / c[:, None])[ids]
    if first < 10:
        return first, first
    # place by place: only where it did come apart, and is big enough to see
    from scipy.spatial import cKDTree
    q = pts(rest)
    a0, a1 = q[out0], q[best[2]].reshape(-1, 3)
    pairs = cKDTree(a0).sparse_distance_matrix(cKDTree(a0), 0.025)
    lab = connected_components(pairs, directed=False)[1]
    good, fixed = [], 0
    for c in range(lab.max() + 1):
        g = a0[lab == c]
        left = int((cKDTree(g).query(a1, k=1)[0] < 0.015).sum()) if len(a1) else 0
        if P.get("debug"):
            print("UNT place", g.mean(0).round(3), len(g), "->", left)
        if len(g) >= 8 and left <= 0.25 * len(g):
            good.append(g)
            fixed += len(g) - left
    if not good:
        return first, first
    far = cKDTree(np.vstack(good)).query(rest, k=1)[0]
    t = np.clip((far - 0.02) / 0.03, 0.0, 1.0)
    best = (first - fixed, best[1] * (1 - t * t * (3 - 2 * t))[:, None])
    local = best[1] @ np.array(ob.matrix_world.inverted())[:3, :3].T
    for dat in [kb.data for kb in me.shape_keys.key_blocks] + [me.vertices] if me.shape_keys else [me.vertices]:
        a = np.empty(len(rest) * 3)
        dat.foreach_get("co", a)
        dat.foreach_set("co", a + local.ravel())
    me.update()
    ctx.view_layer.update()
    return first, best[0]


for ob in made:
    gname = ob["cd_refit_from"]
    under = report["garments"][gname]["under"]
    inner = [(x, masks[(x["cd_refit_from"], gname)]) for x in made if x["cd_refit_from"] in under]
    ref = pose_scores(bpy.data.objects[gname], src_arm, hmA, mA, srcA,
                      [(bpy.data.objects[n], masks[(n, gname)]) for n in under])
    base = tables[gname]["robust"]
    set_weights(ob, base)
    # where the cloth stretches, on either step and sitting
    reset(dst_arm)
    e_ = edges_of(ob)
    co_ = REFIT.world_coords(ctx, ob)
    l_ = np.linalg.norm(co_[e_[:, 0]] - co_[e_[:, 1]], axis=1)
    bad = set()
    for pn in ("caminar", "caminar2", "sentado", "brazos_arriba"):
        pose(dst_arm, hmB, mB, pn)
        c_ = REFIT.world_coords(ctx, ob)
        s_ = np.linalg.norm(c_[e_[:, 0]] - c_[e_[:, 1]], axis=1) / np.maximum(l_, 1e-6)
        bad |= set(e_[(s_ > 1.4) & (l_ >= 1e-3)].ravel().tolist())
    reset(dst_arm)
    if len(bad) >= 10:
        for cm in (3, 6, 10):
            tables[gname]["zona_%dcm" % cm] = zone_smooth(ob, base, bad, cm / 100, max(0.08, 1.5 * cm / 100))
            tables[gname]["zona_%dcm_suave" % cm] = smooth_weights(ob, tables[gname]["zona_%dcm" % cm], iters=10)
    def stretched(table, over=1.4):
        set_weights(ob, table)
        b = set()
        for pn in ("caminar", "caminar2", "sentado", "brazos_arriba"):
            pose(dst_arm, hmB, mB, pn)
            c = REFIT.world_coords(ctx, ob)
            r = np.linalg.norm(c[e_[:, 0]] - c[e_[:, 1]], axis=1) / np.maximum(l_, 1e-6)
            b |= set(e_[(r > over) & (l_ >= 1e-3)].ravel().tolist())
        reset(dst_arm)
        return b

    extra = {}
    if inner:
        # (the layers beneath already have theirs: made runs inside out)
        extra["capa"] = layer_weights(ob, base, [x for x, _ in inner] + [dst_body])
        # the author's skirt and straps, the layer's armpits: with its own
        # weights The Beast's coat followed the arm there and the jacket,
        # which follows the chest, came out through it
        extra["capa_autor"] = layer_weights(ob, tables[gname]["author_suave"], [x for x, _ in inner] + [dst_body])
        if on_legs(gname):
            extra["piernas"] = layer_weights(ob, base, [x for x, _ in inner] + [dst_body], legs=True)
    dang = dangling(bpy.data.objects[gname])
    if sum(dang) > 0.05 * len(dang):
        log("  %s: %d of %d vertices hang from bones of their own" % (short(ob.name), sum(dang), len(dang)))
        for n, t in (("", base), ("capa_", extra.get("capa"))):
            if t is not None:
                extra[n + "cuelga"] = smooth_weights(ob, [a if d else r for a, r, d in zip(tables[gname]["author"], t, dang)], iters=6)
    for n, t in list(extra.items()):
        tables[gname][n] = t
        b = stretched(t)
        if len(b) >= 10:
            for cm in (3, 6):
                tables[gname]["%s_%dcm" % (n, cm)] = zone_smooth(ob, t, b, cm / 100, max(0.08, 1.5 * cm / 100))
    tables[gname] = {v: islands_follow(ob, t) for v, t in tables[gname].items()}
    res = {}
    for v, table in tables[gname].items():
        set_weights(ob, table)
        res[v] = weight_score(ob, ref, inner)
        if inner:
            # what the eye sees most: one garment coming out through another
            pose(dst_arm, hmB, mB, "caminar")
            bv = REFIT.body_bvh(ctx, dstB)
            c_ = REFIT.world_coords(ctx, ob)
            res[v][1].append("cruza %d" % sum(layer_inside(c_, REFIT.world_coords(ctx, x), x, bv, mk) for x, mk in inner))
            reset(dst_arm)
    best = min(res, key=lambda v: res[v][0])
    # shorts that score about as well with the thighs' own weights: their hems
    # keep to the legs, where the blurred ones let the stocking cut through
    leg_v = [v for v in res if v.startswith("piernas")]
    if leg_v:
        lv = min(leg_v, key=lambda v: res[v][0])
        if res[lv][0] <= 1.1 * res[best][0]:
            best = lv
    if inner:
        log("  cruces al caminar: " + "  ".join("%s %s" % (v, r[1][-1][6:]) for v, r in res.items()))
    set_weights(ob, tables[gname][best])
    if inner:
        # a shoe is too small for the spread a coat wants: tighter if it fails
        for sp in (0.05, 0.02, 0.01):
            n0, n1, big = unpoke(ob, [x for x, _ in inner], poses=("reposo",), spread=sp)
            if n1 < 10:
                break
        log("  %s: at rest, %d points out -> %d (%.1f cm more room)" % (short(ob.name), n0, n1, big * 100))
        n0, n1, big = unpoke(ob, [x for x, _ in inner])
        log("  %s: the garments beneath come out through it at %d points of the poses -> %d (%.1f cm more room)" % (short(ob.name), n0, n1, big * 100))
    n0, n1 = untangle(ob)
    if n0:
        log("  %s: its own layers crossed at %d points -> %d" % (short(ob.name), n0, n1))
    report["garments"][gname]["weights"] = best
    log("weights %s: %s -> %s" % (gname, "  ".join("%s %.2f" % (v, r[0]) for v, r in res.items()), best))
    log("   %s (refit/original)" % ", ".join(res[best][1]))
# ---------------------------------------------------------------- shrink body
t = time.perf_counter()
cover = SHRINK.Cover(ctx, dst_body, made)
key, moved = SHRINK.shrink_key(dst_body, cover, "OpenSew_Shrink_Refit")
log("shrink body: %d vertices pulled in, %d hidden for good (%.1fs)" % (moved, sum(cover.hidden()), time.perf_counter() - t))

# ---------------------------------------------------------------- export
if P.get("export", True):
    scn.cd.avatar = dst_body
    report["export"] = []
    sk_ = dst_body.data.shape_keys
    shrink_kb = sk_.key_blocks.get("OpenSew_Shrink_Refit") if sk_ else None
    nb_ = [[] for _ in dst_body.data.vertices]
    for e in dst_body.data.edges:
        a, b = e.vertices
        nb_[a].append(b)
        nb_[b].append(a)
    gnames_ = {g.index: g.name for g in dst_body.vertex_groups}
    legs_ = {hmB[k].name for k in ("upper_leg.l", "upper_leg.r", "lower_leg.l", "lower_leg.r") if k in hmB}
    on_leg = []
    for v in dst_body.data.vertices:
        top = max(((g.weight, gnames_.get(g.group)) for g in v.groups), default=(0, None), key=lambda x: x[0])
        on_leg.append(top[1] in legs_)

    def poking(o):
        """Body vertices under this garment at rest, away from its hems, that
        come out through it in a pose: The Beast's armpits through the back of
        the coat. Unity has no shrink key, so without it. Thighs under a
        loose skirt stay: a hole there would be seen from the front."""
        was = shrink_kb.value if shrink_kb else 0.0
        if shrink_kb:
            shrink_kb.value = 0.0
        reset(dst_arm)
        rest_c = SHRINK.Cover(ctx, dst_body, [o])
        ok = [g is not None and g <= 0.10 and e >= SHRINK.EDGE_MARGIN and not (leg and g > SHRINK.HIDE_GAP)
              for g, e, leg in zip(rest_c.gap, rest_c.edge, on_leg)]
        out = [False] * len(ok)
        for pn in ("caminar", "caminar2", "brazos_arriba", "sentado"):
            pose(dst_arm, hmB, mB, pn)
            c = SHRINK.Cover(ctx, dst_body, [o])
            for i, g in enumerate(c.gap):
                if ok[i] and g is not None and g < 0.002:
                    out[i] = True
        reset(dst_arm)
        if shrink_kb:
            shrink_kb.value = was
        ctx.view_layer.update()
        return [x or (ok[i] and any(out[j] for j in nb_[i])) for i, x in enumerate(out)]

    for o in made:
        EXPORT.EXTRA_HIDDEN = poking(o)
        log("  %s: %d body vertices come out through it in the poses, hidden" % (short(o.name), sum(EXPORT.EXTRA_HIDDEN)))
        for x in made:
            x.cd.is_garment = x is o
        path = os.path.join(OUT, "%s_Refit%s.fbx" % (DST, short(o.name).capitalize()))
        try:
            inf = EXPORT.export_outfit(ctx, path, garments=[o], subdiv=0, thickness=False, body_mask=True)
            log("export:", os.path.basename(path), {k: inf[k] for k in ("bones", "triangles", "trimmed")},
                "mask hides", (inf.get("mask") or {}).get("hidden_vertices"))
            report["export"].append(path)
            # the heel key is the shoes' (and stockings') business: only a
            # garment that reaches below the ankles sets it
            ankle = min((dst_arm.matrix_world @ hmB[k].head).z for k in ("foot.l", "foot.r") if k in hmB) if any(k in hmB for k in ("foot.l", "foot.r")) else None
            low = min((o.matrix_world @ v.co).z for v in o.data.vertices)
            mp = os.path.splitext(path)[0] + ".opensew.json"
            meta = json.load(open(mp, encoding="utf-8")) if os.path.exists(mp) else {}
            # the body's name in its own file: loading The Beast beside a scene
            # that has a "Body" too made it "Body.001", and Unity then
            # measured against another mesh
            meta["body"] = P["dst_body"]
            if body_shapes and (ankle is None or low < ankle):
                meta["body_shapes"] = [{"name": k, "value": round(v * 100, 1)} for k, v in body_shapes.items()]
            json.dump(meta, open(mp, "w", encoding="utf-8"), indent=1)
        except Exception as e:
            import traceback; traceback.print_exc()
            log("export FAILED:", e)
    for x in made:
        x.cd.is_garment = True



def stats(objs, body_objs, rest, pairs):
    bvh = REFIT.body_bvh(ctx, body_objs)
    out = {}
    cos = {o.name: REFIT.world_coords(ctx, o) for o in objs}
    for o in objs:
        co = cos[o.name]
        e, L0 = rest[o.name]
        L = np.linalg.norm(co[e[:, 0]] - co[e[:, 1]], axis=1)
        st = (L / np.maximum(L0, 1e-6))[L0 >= 1e-3]
        out[o.name] = {"inside": REFIT.inside_count(co, bvh), "n": len(co),
                       "p99": float(np.percentile(st, 99)), "max": float(st.max())}
        if out[o.name]["p99"] > 1.6:
            # where: the bones the worst 1 % of the edges hang from most
            ee = e[L0 >= 1e-3][st >= out[o.name]["p99"]]
            names = {g.index: g.name for g in o.vertex_groups}
            cnt = {}
            for vi in set(ee.ravel().tolist()):
                gs_ = [(g.weight, names.get(g.group, "?")) for g in o.data.vertices[vi].groups]
                if gs_:
                    cnt[max(gs_)[1]] = cnt.get(max(gs_)[1], 0) + 1
            out[o.name]["worst_at"] = sorted(cnt.items(), key=lambda kv: -kv[1])[:3]
    for inner, outer in pairs:
        mk = masks[(inner.get("cd_refit_from", inner.name), outer.get("cd_refit_from", outer.name))]
        out[outer.name]["under_" + short(inner.name)] = layer_inside(cos[outer.name], cos[inner.name], inner, bvh, mk)
    return out


POSES = ["reposo", "caminar", "brazos_arriba", "sentado"]
by_src = {o["cd_refit_from"]: o for o in made}
pairs_src = [(bpy.data.objects[i], bpy.data.objects[o]) for o, r in report["garments"].items() for i in r["under"]]
pairs_dst = [(by_src[i], by_src[o]) for o, r in report["garments"].items() for i in r["under"]]
sets = [("%s (original)" % SRC, src_arm, hmA, mA, order, srcA, pairs_src),
        ("%s (refit)" % DST, dst_arm, hmB, mB, made, dstB, pairs_dst)]
rest = {}
for _, arm, hm, m, gs, _, _ in sets:
    reset(arm)
    for o in gs:
        e = edges_of(o)
        co = REFIT.world_coords(ctx, o)
        rest[o.name] = (e, np.linalg.norm(co[e[:, 0]] - co[e[:, 1]], axis=1))
# the skin under each garment stretches too (The Beast's thighs when sitting):
# its own p99 is the yardstick for what the garment can do there
from mathutils.kdtree import KDTree
skin = {}
for (label, arm, hm, m, gs, _, _), body in zip(sets, (src_body, dst_body)):
    reset(arm)
    be = edges_of(body)
    bco = REFIT.world_coords(ctx, body)
    for o in gs:
        gco = REFIT.world_coords(ctx, o)
        kd = KDTree(len(gco))
        for i, c in enumerate(gco):
            kd.insert(c, i)
        kd.balance()
        near = np.array([kd.find(c)[2] < 0.02 for c in bco])
        sel = be[near[be[:, 0]] & near[be[:, 1]]]
        if len(sel):
            skin[o.name] = (body, sel, np.linalg.norm(bco[sel[:, 0]] - bco[sel[:, 1]], axis=1))
tight0 = {}
for label, arm, hm, m, gs, bodies, pairs in sets:
    reset(arm)
    bv = REFIT.body_bvh(ctx, bodies)
    for o in gs:
        c = REFIT.world_coords(ctx, o)
        d = np.array([bv.find_nearest(v)[3] for v in c])
        ti = np.nonzero(d <= 0.025)[0]
        if len(ti) >= 20:
            tight0[o.name] = (ti, d[ti])
report["poses"] = {}
for label, arm, hm, m, gs, bodies, pairs in sets:
    for pn in POSES:
        pose(arm, hm, m, pn)
        st = stats(gs, bodies, rest, pairs)
        for n, s in st.items():
            if n in skin:
                body, sel, l0 = skin[n]
                bc = REFIT.world_coords(ctx, body)
                bs = (np.linalg.norm(bc[sel[:, 0]] - bc[sel[:, 1]], axis=1) / np.maximum(l0, 1e-6))[l0 >= 1e-3]
                s["skin_p99"] = float(np.percentile(bs, 99)) if len(bs) else 1.0
        # tight cloth lifting off the skin (Unity's "sigue al cuerpo")
        bv = REFIT.body_bvh(ctx, bodies)
        for o in gs:
            if o.name not in tight0:
                continue
            ti, d0 = tight0[o.name]
            c = REFIT.world_coords(ctx, o)
            gr = np.array([bv.find_nearest(c[i])[3] for i in ti]) - d0
            st[o.name]["sep_p98"] = float(np.percentile(gr, 98))
            far = ti[gr > max(0.02, st[o.name]["sep_p98"] * 0.8)]
            if len(far):
                names = {g.index: g.name for g in o.vertex_groups}
                cnt = {}
                for vi in far.tolist():
                    gs_ = [(g.weight, names.get(g.group, "?")) for g in o.data.vertices[vi].groups]
                    if gs_:
                        cnt[max(gs_)[1]] = cnt.get(max(gs_)[1], 0) + 1
                st[o.name]["sep_at"] = sorted(cnt.items(), key=lambda kv: -kv[1])[:3]
        report["poses"].setdefault(label, {})[pn] = st
        log("%-18s %-14s " % (label, pn) + "  ".join(
            "%s: in %d (%.1f%%) p99 %.2f (piel %.2f) max %.1f%s" % (
                short(n), s["inside"], 100.0 * s["inside"] / s["n"], s["p99"], s.get("skin_p99", 1.0), s["max"],
                "".join(" bajo %s %d" % (k[6:], v) for k, v in s.items() if k.startswith("under_"))
                + (" en %s" % s["worst_at"] if "worst_at" in s else "")
                + (" sep %.1f cm%s" % (100 * s["sep_p98"], " en %s" % s["sep_at"] if s.get("sep_at") and s["sep_p98"] > 0.02 else "") if "sep_p98" in s else ""))
            for n, s in st.items()))
    reset(arm)
json.dump(report, open(os.path.join(OUT, "report.json"), "w"), indent=1, default=str)

# ---------------------------------------------------------------- render
eng = scn.render
eng.engine = 'BLENDER_WORKBENCH'
scn.display.shading.light = 'STUDIO'
scn.display.shading.color_type = 'OBJECT'
scn.display.shading.show_cavity = True
eng.resolution_x, eng.resolution_y = 640, 900
SKIN = (0.93, 0.78, 0.68, 1)
PAL = [(0.25, 0.45, 0.85, 1), (0.85, 0.35, 0.3, 1), (0.3, 0.7, 0.4, 1), (0.85, 0.7, 0.25, 1),
       (0.6, 0.4, 0.8, 1), (0.3, 0.75, 0.8, 1), (0.5, 0.5, 0.5, 1)]
hide_words = ("hair", "kemo", "tail", "ear", "accessor", "ring", "jacket", "coat", "belt", "boots",
              "costume", "underwear", "ribbon", "hairpin", "atama", "tops", "pants",
              "outfit", "_cd_overlays")    # The Beast's own clothes, its face panel


def visible_body(objs):
    return [o for o in objs if o.type == 'MESH' and not o.name.startswith("CD_")
            and not any(w in o.name.lower() for w in hide_words) and "cd_refit_from" not in o
            and o not in src_g]


def render_set(tag, m, show, garments, views):
    for o in scn.objects:
        o.hide_render = o not in show + garments
    for o in show:
        o.color = SKIN
    for o in garments:
        k = P["garments"].index(o.get("cd_refit_from", o.name))
        o.color = PAL[k % len(PAL)]
    f, s = AV.basis(m["_facing"])
    zlo, zhi = m["zmin"], m["zmax"]
    zc = (zlo + zhi) / 2
    c = AV.center_at(m, zc)
    files = []
    for vn in views:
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


bodyA = visible_body(src_objs)
bodyB = visible_body(dst_objs)
rows = []
for label, arm, hm, m, gs, _, _ in sets:
    show = bodyA if arm == src_arm else bodyB
    r = []
    for pn in POSES:
        pose(arm, hm, m, pn)
        r += render_set("%s_%s" % (label.split()[0], pn), m, show, list(gs), ["34" if pn != "sentado" else "side"])
    reset(arm)
    rows.append(r)
montage(rows, "poses")
rA = render_set("src_reposo", mA, bodyA, list(order), ["front", "side", "34", "back"])
rB = render_set("dst_reposo", mB, bodyB, made, ["front", "side", "34", "back"])
montage([rA, rB], "final")
bpy.ops.wm.save_as_mainfile(filepath=os.path.join(OUT, "refit_s4.blend"), compress=True)
log("done", OUT)
