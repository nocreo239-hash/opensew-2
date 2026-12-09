# Marvelous Designer's Retopology: the simulated garment remade as a clean,
# mostly-quad mesh, piece by piece. Each flat pattern piece is filled with a
# square grid along its grain (joined to its outline by a band of triangles),
# both edges of every seam get the same points so they weld exactly, and
# every new point takes its 3D position, UVs and weights from the simulated
# cloth at the same place on the pattern.
import math
import bpy
import bmesh
import numpy as np
from bpy.types import Operator
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.geometry import delaunay_2d_cdt, barycentric_transform

BACKUP_KEY = "cd_preretopo"        # garment: name of the simulation mesh kept for going back


def _affine(src, dst):
    """Least-squares 2D affine map src (n,2) -> dst (n,2): returns f(p)."""
    A = np.c_[src, np.ones(len(src))]
    M, *_ = np.linalg.lstsq(A, dst, rcond=None)
    return lambda p: np.c_[np.atleast_2d(p), np.ones(len(np.atleast_2d(p)))] @ M


def _seg_counts(context, g, pieces, fmap, size):
    """Points along each (piece, edge): the same count on both sides of a seam."""
    from . import pattern_edit as PE
    L = {}
    for ob in pieces:
        for n, pts in PE.outline_of(ob):
            P = fmap[ob.name](np.array([[p.x, p.y] for p in pts]))
            L[(ob.name, n)] = float(np.sum(np.linalg.norm(np.diff(P, axis=0), axis=1)))
    cnt = {k: max(1, int(round(v / size))) for k, v in L.items()}
    pairs = []
    names = {o.name for o in pieces}
    for s in context.scene.cd.seams:
        if not (s.enabled and s.obj_a and s.obj_b and s.obj_a.name in names and s.obj_b.name in names):
            continue
        ka, kb = (s.obj_a.name, s.seg_a), (s.obj_b.name, s.seg_b)
        if ka not in cnt or kb not in cnt:
            continue
        whole = (getattr(s, "a_from", 0.0) <= 1e-6 and getattr(s, "a_to", 1.0) >= 1 - 1e-6 and
                 getattr(s, "b_from", 0.0) <= 1e-6 and getattr(s, "b_to", 1.0) >= 1 - 1e-6)
        if not whole:
            continue
        n = max(cnt[ka], cnt[kb])
        cnt[ka] = cnt[kb] = n
        pairs.append((ka, kb))
    return cnt, pairs


def _resample(P, n):
    d = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(P, axis=0), axis=1))]
    t = np.linspace(0.0, d[-1], n + 1)
    return np.c_[np.interp(t, d, P[:, 0]), np.interp(t, d, P[:, 1])]


def _point_in_poly(x, y, poly):
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]; xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


def _seg_dist(p, poly):
    best = 1e18
    for i in range(len(poly)):
        a, b = poly[i], poly[(i + 1) % len(poly)]
        ab = b - a
        t = 0.0 if ab @ ab < 1e-18 else max(0.0, min(1.0, (p - a) @ ab / (ab @ ab)))
        best = min(best, float(np.linalg.norm(p - (a + ab * t))))
    return best


def piece_mesh(outline, counts, size):
    """Quad-dominant mesh of one flat piece (in its rest / fabric coords).
    outline: [(edge, (k,2) points)], counts: edge -> divisions.
    Returns (verts (n,2), faces, boundary {edge: [vertex index, ...]})."""
    loop, owner = [], []
    runs = {}
    for name, P in outline:
        R = _resample(P, counts[name])
        start = len(loop)
        loop.extend(R[:-1].tolist())
        runs[name] = (start, len(R))
    nb = len(loop)
    poly = np.array(loop)
    # interior: a square grid along the grain, kept clear of the outline
    lo, hi = poly.min(0), poly.max(0)
    xs = np.arange(lo[0] + size * 0.5, hi[0], size)
    ys = np.arange(lo[1] + size * 0.5, hi[1], size)
    inner = []
    pl = poly.tolist()
    for y in ys:
        for x in xs:
            if _point_in_poly(x, y, pl) and _seg_dist(np.array([x, y]), poly) > size * 0.55:
                inner.append([x, y])
    verts = [Vector((p[0], p[1])) for p in loop + inner]
    edges = [(i, (i + 1) % nb) for i in range(nb)]
    out = delaunay_2d_cdt(verts, edges, [list(range(nb))], 1, 1e-7)   # 1: the inside only
    v2, e2, f2, orig_v = out[0], out[1], out[2], out[3]
    # outline vertex k -> output index
    remap = {}
    for oi, origs in enumerate(orig_v):
        for k in origs:
            remap[k] = oi
    boundary = {}
    for name, (start, m) in runs.items():
        idx = [(start + j) % nb for j in range(m)]
        boundary[name] = [remap.get(k) for k in idx]
    V = np.array([[v.x, v.y] for v in v2])
    return V, join_to_quads(V, [list(f) for f in f2]), boundary


def join_to_quads(V, tris, max_dev=35.0):
    """Triangle pairs sharing an edge joined into quads where the quad is
    convex and its corners within max_dev degrees of square, best first.
    (bmesh.ops.join_triangles joined nothing in Blender 5.2.)"""
    def ccw(t):
        a, b, c = (V[i] for i in t)
        return t if (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]) > 0 else [t[0], t[2], t[1]]
    tris = [ccw(t) for t in tris if len(t) == 3]
    edge = {}
    for fi, t in enumerate(tris):
        for k in range(3):
            edge.setdefault(frozenset((t[k], t[(k + 1) % 3])), []).append(fi)
    cands = []
    for e, fs in edge.items():
        if len(fs) != 2:
            continue
        t1, t2 = tris[fs[0]], tris[fs[1]]
        i, j = None, None
        for k in range(3):
            if frozenset((t1[k], t1[(k + 1) % 3])) == e:
                i, j, kk = t1[k], t1[(k + 1) % 3], t1[(k + 2) % 3]
        l = next(x for x in t2 if x not in e)
        quad = [i, l, j, kk]
        P = V[quad]
        dev, convex = 0.0, True
        for m in range(4):
            a, b, c = P[m - 1], P[m], P[(m + 1) % 4]
            u, w = a - b, c - b
            cr = (c[0] - b[0]) * (a[1] - b[1]) - (c[1] - b[1]) * (a[0] - b[0])
            if cr <= 0:
                convex = False
                break
            cosv = (u @ w) / max(np.linalg.norm(u) * np.linalg.norm(w), 1e-12)
            dev = max(dev, abs(math.degrees(math.acos(max(-1.0, min(1.0, cosv)))) - 90.0))
        if convex and dev < max_dev:
            cands.append((dev, fs[0], fs[1], quad))
    cands.sort(key=lambda x: x[0])
    used = set()
    out = []
    for dev, f1, f2, quad in cands:
        if f1 in used or f2 in used:
            continue
        used.update((f1, f2))
        out.append(quad)
    out += [t for fi, t in enumerate(tris) if fi not in used]
    return out


def retopologize(context, g, size=0.02):
    """Replace garment g's mesh by the quad mesh. Returns a report dict."""
    from . import build, pattern_edit as PE
    from . import newton_live as NL
    me_old = g.data
    q, rest, tris, _ = NL.garment_arrays(g)
    pmap = NL.piece_index_map(context, g)
    pieces = [o for o in build.garment_pieces(context, g.cd.garment) if o.name in pmap]
    if not pieces:
        raise RuntimeError("the garment's pieces could not be matched to its mesh")
    # piece-local pattern -> the garment's fabric coords (rest), per piece
    fmap = {}
    for ob in pieces:
        idx = pmap[ob.name]
        src = np.array([(v.co.x, v.co.z) for v in ob.data.vertices])
        fmap[ob.name] = _affine(src, rest[idx])
    counts, seam_pairs = _seg_counts(context, g, pieces, fmap, size)
    # where each new point sits on the old cloth: a flat tree of each piece's
    # old triangles in fabric coords (one per piece: in fabric coords the
    # pieces overlap, and one tree for all put points on another piece's
    # cloth - edges half a metre long)
    tv = [Vector((u, v, 0.0)) for u, v in rest.tolist()]
    owner = np.full(len(rest), -1, dtype=np.int64)
    for k, ob in enumerate(pieces):
        owner[pmap[ob.name]] = k
    trees = {}
    for k, ob in enumerate(pieces):
        sel = np.nonzero((owner[tris] == k).all(axis=1))[0]
        trees[ob.name] = (BVHTree.FromPolygons(tv, tris[sel].tolist(), all_triangles=True), sel)
    old_uv = {}
    me_old.calc_loop_triangles()
    for layer in me_old.uv_layers:
        lu = np.empty(len(me_old.loops) * 2, dtype=np.float32)
        layer.data.foreach_get("uv", lu)
        lv = np.empty(len(me_old.loops), dtype=np.int32)
        me_old.loops.foreach_get("vertex_index", lv)
        per_v = np.zeros((len(me_old.vertices), 2), dtype=np.float32)
        per_v[lv] = lu.reshape(-1, 2)        # one island per piece: per-vertex is exact inside it
        old_uv[layer.name] = per_v
    dv = me_old.vertices
    groups = [vg.name for vg in g.vertex_groups]
    W = np.zeros((len(dv), len(groups)), dtype=np.float32)
    for v in dv:
        for x in v.groups:
            W[v.index, x.group] = x.weight

    bm = bmesh.new()
    uvl = {name: bm.loops.layers.uv.new(name) for name in old_uv}
    dl = bm.verts.layers.deform.verify()
    seam_verts = {}
    mw_inv = g.matrix_world.inverted()
    n_quads = n_tris = 0
    for ob in pieces:
        outl = [(n, fmap[ob.name](np.array([[p.x, p.y] for p in pts]))) for n, pts in PE.outline_of(ob)]
        V, F, B = piece_mesh(outl, {n: counts[(ob.name, n)] for n, _ in outl}, size)
        bvs = []
        uvs = {k: [] for k in old_uv}
        tree, sel = trees[ob.name]
        for p in V:
            loc, _n, fi, _d = tree.find_nearest(Vector((p[0], p[1], 0.0)))
            a, b, c = tris[sel[fi]]
            pt = Vector((p[0], p[1], 0.0))
            w3 = [Vector((rest[k][0], rest[k][1], 0.0)) for k in (a, b, c)]
            pos = barycentric_transform(pt, *w3, *[Vector(q[k]) for k in (a, b, c)])
            bv = bm.verts.new(mw_inv @ pos)
            # weights and UVs through the same triangle (barycentric weights)
            bw = barycentric_transform(pt, *w3, Vector((1, 0, 0)), Vector((0, 1, 0)), Vector((0, 0, 1)))
            ww = np.array([bw.x, bw.y, bw.z])
            wrow = ww @ W[[a, b, c]]
            for gi in np.nonzero(wrow > 1e-4)[0]:
                bv[dl][int(gi)] = float(wrow[gi])
            for k, per_v in old_uv.items():
                uvs[k].append(ww @ per_v[[a, b, c]])
            bvs.append(bv)
        for f in F:
            try:
                face = bm.faces.new([bvs[i] for i in f])
            except ValueError:
                continue
            for loop, i in zip(face.loops, f):
                for k, lay in uvl.items():
                    loop[lay].uv = uvs[k][i]
        for n, ids in B.items():
            seam_verts[(ob.name, n)] = [bvs[i] if i is not None else None for i in ids]
    # the seams welded: both edges have the same points, paired in the
    # direction that brings their ends together
    targets = {}
    gaps = []
    for ka, kb in seam_pairs:
        A, Bv = seam_verts.get(ka), seam_verts.get(kb)
        if not A or not Bv or len(A) != len(Bv) or None in A or None in Bv:
            continue
        if (A[0].co - Bv[-1].co).length + (A[-1].co - Bv[0].co).length < \
                (A[0].co - Bv[0].co).length + (A[-1].co - Bv[-1].co).length:
            Bv = list(reversed(Bv))
        for va, vb in zip(A, Bv):
            while va in targets:
                va = targets[va]
            if vb is va or vb in targets:
                continue
            gaps.append((va.co - vb.co).length)
            vb.co = (va.co + vb.co) * 0.5
            va.co = vb.co.copy()
            targets[vb] = va
    if targets:
        bmesh.ops.weld_verts(bm, targetmap=targets)
    for f in bm.faces:
        if len(f.verts) == 4:
            n_quads += 1
        elif len(f.verts) == 3:
            n_tris += 1
    me_new = bpy.data.meshes.new(me_old.name + "_retopo")
    bm.to_mesh(me_new)
    bm.free()
    for mat in me_old.materials:
        me_new.materials.append(mat)
    # keep the simulation mesh to go back to
    me_old.use_fake_user = True
    g[BACKUP_KEY] = me_old.name
    g.data = me_new
    # the garment's piece groups again (deform layer indices kept their order)
    for name in groups:
        if g.vertex_groups.get(name) is None:
            g.vertex_groups.new(name=name)
    for m in list(g.modifiers):
        if m.type == 'CLOTH':
            g.modifiers.remove(m)
    g.cd.sewn = True
    return {"verts": len(me_new.vertices), "quads": n_quads, "tris": n_tris, "welded": len(targets),
            "seam_gap_mm": (max(gaps) * 1000 if gaps else 0.0), "old_verts": len(me_old.vertices)}


class CD_OT_retopology(Operator):
    bl_idname = "cd.retopology"
    bl_label = "Retopology (Quads)"
    bl_description = ("Marvelous Designer's Retopology: remake the sewn garment as a clean, mostly-quad "
                      "mesh piece by piece, seams welded, with the pattern's UVs and the draped shape. "
                      "Then Finalize adds thickness and the rig weights")
    bl_options = {'REGISTER', 'UNDO'}

    size: bpy.props.FloatProperty(name="Quad Size", default=0.02, min=0.004, max=0.2, unit='LENGTH',
                                  description="Side of the squares (smaller: more polygons)")

    @classmethod
    def poll(cls, context):
        from . import ops
        g = ops._active_garment(context)
        return g is not None and g.cd.is_garment and BACKUP_KEY not in g.keys()

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=280)

    def execute(self, context):
        from . import ops
        g = ops._active_garment(context)
        m = g.modifiers.get("CD_AnimCache")
        if m is not None:
            g.modifiers.remove(m)
        try:
            r = retopologize(context, g, self.size)
        except Exception as e:
            import traceback; traceback.print_exc()
            self.report({'ERROR'}, "Retopology failed: %s" % e)
            return {'CANCELLED'}
        self.report({'INFO'}, "%s: %d quads + %d triangles (%d verts, was %d), %d seam points welded%s. "
                    "Back to Simulation undoes it" % (
                        g.cd.garment, r["quads"], r["tris"], r["verts"], r["old_verts"], r["welded"],
                        " (widest gap closed %.0f mm)" % r["seam_gap_mm"] if r["seam_gap_mm"] > 3 else ""))
        return {'FINISHED'}


class CD_OT_retopology_undo(Operator):
    bl_idname = "cd.retopology_undo"
    bl_label = "Back to Simulation Mesh"
    bl_description = "Put the simulated mesh back (before Retopology), to sew or drape it again"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        from . import ops
        g = ops._active_garment(context)
        return g is not None and BACKUP_KEY in g.keys()

    def execute(self, context):
        from . import ops
        g = ops._active_garment(context)
        me = bpy.data.meshes.get(g[BACKUP_KEY])
        if me is None:
            self.report({'ERROR'}, "The simulation mesh is gone")
            return {'CANCELLED'}
        cur = g.data
        g.data = me
        me.use_fake_user = False
        del g[BACKUP_KEY]
        if cur.users == 0:
            bpy.data.meshes.remove(cur)
        return {'FINISHED'}


CLASSES = (CD_OT_retopology, CD_OT_retopology_undo)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
