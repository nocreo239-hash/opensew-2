# Live Drape: the garment sewn and draped by Newton on the GPU, in the
# viewport, while you pull it with the mouse and change the pattern.
#
#   Live Drape        builds the garment from its pieces (as Sew does), sews it
#                     with gravity off, then lets it fall, all live.
#   Left mouse drag   pulls the fabric; Shift on release leaves it pinned.
#   Pattern changes   (a piece's Width/Length/Ease, Size, a seam...) are picked
#                     up live: same mesh, the cloth takes the new shape where it
#                     is; a new mesh (Resolution, new piece) is sewn again.
#   Esc / Done        keeps the shape as the sewn garment (Finalize works on it).
#
# Newton and Warp are not bundled: Settings > Newton Folder points at a
# folder where they are installed for Blender's Python (pip --target).
import os
import sys
import time
import bpy
import numpy as np
from bpy.props import BoolProperty, FloatProperty, IntProperty, StringProperty, PointerProperty
from bpy.types import Operator, Panel, PropertyGroup

from . import avatar, build, sim, patterns

DEFAULT_SITE = r"E:\assets\DOWNLOADS\Newton_test\site"

# the running session (one at a time)
LIVE = {"op": False, "engine": None, "garment": "", "cmd": [], "status": "", "paused": False}


def running():
    return LIVE["op"]


class CDNewtonSettings(PropertyGroup):
    site: StringProperty(name="Newton Folder", subtype='DIR_PATH', default=DEFAULT_SITE,
                         description="Folder with the newton and warp packages for Blender's Python")
    substeps: IntProperty(name="Substeps", default=10, min=2, max=40,
                          description="Solver steps per frame (even). More: stiffer, slower")
    iterations: IntProperty(name="Iterations", default=5, min=1, max=30)
    sew_frames: IntProperty(name="Sew Frames", default=90, min=10, max=600,
                            description="Frames with gravity off while the seams close")
    contact: FloatProperty(name="Body Contact", default=1.0e5, min=1.0e3, max=1.0e7,
                           description="Contact stiffness against the body. Higher: less poking through")
    stiffness: FloatProperty(name="Fabric Stiffness", default=1.0e3, min=50.0, max=1.0e5,
                             description="Stretch stiffness of the fabric")
    use_for_sew: BoolProperty(name="Sew with Newton", default=True,
                              description="Sew and Sew All run on Newton (GPU, seconds) instead of "
                                          "Blender's cloth solver (CPU, minutes)")
    self_collision: BoolProperty(name="Self Collision", default=True,
                                 description="The fabric collides with itself, so folds stack up instead "
                                             "of passing through each other (slower)")
    self_thickness: FloatProperty(name="Thickness", default=0.0025, min=0.001, max=0.02, unit='LENGTH',
                                  description="How far the fabric keeps off itself when it folds")
    anim_transition: IntProperty(name="Transition", default=30, min=0, max=300,
                                 description="Frames taking the body from the pose the garment was "
                                             "sewn in to the first frame of the animation")
    anim_subframes: IntProperty(name="Steps per Frame", default=2, min=1, max=8,
                                description="Simulation steps per animation frame, the body moving a "
                                            "share each time. More for fast moves (slower)")
    anim_follow: FloatProperty(name="Follow Body", default=1.0, min=0.0, max=1.0, subtype='FACTOR',
                               description="How much the cloth close to the skin is carried along by "
                                           "it each frame. 0: only contact and friction move it")
    grab_radius: FloatProperty(name="Grab Radius", default=0.03, min=0.005, max=0.3,
                               unit='LENGTH', description="Fabric taken with each click")
    strain_map: BoolProperty(name="Strain Map", default=False,
                             update=lambda self, context: _strain_update(self, context),
                             description="Colour the garment by how far the fabric is stretched past "
                                         "its pattern: blue relaxed, green 5%, yellow 10%, red 20% "
                                         "or more. Updates live during Live Drape")


def _site(context):
    return bpy.path.abspath(context.scene.cd_newton.site).rstrip("\\/")


def newton_available(context):
    s = _site(context)
    return bool(s) and os.path.isdir(os.path.join(s, "newton")) and os.path.isdir(os.path.join(s, "warp"))


def _engine_module(context):
    s = _site(context)
    if s not in sys.path:
        sys.path.append(s)
    from . import newton_engine
    return newton_engine


# Loading Warp and Newton the first time takes 4-8 s (DLLs, CUDA, imports).
# Done in a thread as soon as the Live Drape panel is shown, so the button
# itself starts in well under a second.
_WARM = {"started": False}


def warm_up(context):
    if _WARM["started"] or not newton_available(context):
        return
    _WARM["started"] = True
    s = _site(context)

    def work():
        try:
            if s not in sys.path:
                sys.path.append(s)
            from . import newton_engine
            newton_engine._init()
            from newton.solvers import SolverVBD  # noqa: F401  (lazy import, ~1 s)
        except Exception as e:
            print("[clothing_design] Newton warm-up failed:", e)

    import threading
    threading.Thread(target=work, name="newton-warmup", daemon=True).start()


# Blender's Collision modifier rebuilds its BVH on every change of the mesh:
# 13-18 ms per frame on The Beast's jacket, three times the cloth solve. Live
# Drape does its own contact, so it is off while the garment runs.
def _mute_collision(g, muted):
    for m in g.modifiers:
        if m.type == 'COLLISION' and m.show_viewport:
            m.show_viewport = False
            muted.add(m.name)


def _unmute_collision(g, muted):
    for m in g.modifiers:
        if m.type == 'COLLISION' and m.name in muted:
            m.show_viewport = True
    muted.clear()


# ---------------------------------------------------------------- data

def _mesh_world(ob, me):
    n = len(me.vertices)
    co = np.empty(n * 3, dtype=np.float32)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    mw = np.array(ob.matrix_world, dtype=np.float64)
    return (co @ mw[:3, :3].T + mw[:3, 3]).astype(np.float32)


def _tris(me):
    me.calc_loop_triangles()
    t = np.empty(len(me.loop_triangles) * 3, dtype=np.int32)
    me.loop_triangles.foreach_get("vertices", t)
    return t.reshape(-1, 3)


def garment_signature(g):
    """Changes whenever OpenSew rebuilds the garment with another pattern:
    the flat pattern (Fabric UV), the vertex count and the stitches."""
    me = g.data
    uv = me.uv_layers.get(build.UV_FABRIC)
    if uv is None:
        return (len(me.vertices), len(me.edges))
    a = np.empty(len(me.loops) * 2, dtype=np.float32)
    uv.data.foreach_get("uv", a)
    return (len(me.vertices), len(me.edges), hash(a.round(5).tobytes()))


def garment_arrays(g):
    me = g.data
    n = len(me.vertices)
    uv = me.uv_layers.get(build.UV_FABRIC)
    if uv is None:
        raise RuntimeError("the garment has no flat pattern (Fabric UV): press Unsew or Sync first")
    nl = len(me.loops)
    luv = np.empty(nl * 2, dtype=np.float32)
    uv.data.foreach_get("uv", luv)
    lv = np.empty(nl, dtype=np.int32)
    me.loops.foreach_get("vertex_index", lv)
    rest = np.zeros((n, 2), dtype=np.float32)
    rest[lv] = luv.reshape(-1, 2)
    ev = np.empty(len(me.edges) * 2, dtype=np.int32)
    me.edges.foreach_get("vertices", ev)
    ev = ev.reshape(-1, 2)
    loose = build.loose_edges(me)
    pairs = ev[loose] if loose else np.zeros((0, 2), dtype=np.int32)
    tris = _garment_tris(me, rest)
    # Shrink Width / Length (Marvelous Designer's shrinkage): the rest shape
    # the cloth pulls towards, after the triangles are made in the true one
    sw, sh = getattr(g.cd, "shrink_w", 0.0), getattr(g.cd, "shrink_h", 0.0)
    if sw or sh:
        rest = rest * np.array([1.0 - sw, 1.0 - sh], dtype=np.float32)
    return _mesh_world(g, me), rest, tris, pairs


# fold element stiffness at strength 1. Alone on a strip 0.05 held a 90 deg
# fold, but on The Beast's jacket under gravity it folded a line across the
# back only 20-40 deg; 0.5 folds it ~75 deg (+90 out, -90 in, both ways)
FOLD_KE = 0.5
FOLD_REACH = 2.0        # opposite points this many rows from the fold line (1 row folded to 134)
LINE_FOLD_KEY = "cd_fold_"   # ob["cd_fold_<line>"]: an internal line's fold angle, degrees


ELASTIC_KEY = "cd_elastic_"   # ob["cd_elastic_<edge>"]: the edge pulls itself to this share of its length
ELASTIC_KE = 3.0e3
PRESSURE_KEY = "cd_pressure"  # garment: Pressure (MD), 0 = none; 1 = 1 mm of push a frame
GATHER_LINE_K = 6.0           # an internal line's gathering thread, times ELASTIC_KE


def piece_index_map(context, g):
    """{piece name: garment vertex indices of its vertices, in its own order}."""
    me = g.data
    names = [vg.name for vg in g.vertex_groups]
    member = np.full(len(me.vertices), -1, dtype=np.int64)
    for v in me.vertices:
        for x in v.groups:
            if x.weight > 0.5:
                member[v.index] = x.group
                break
    out = {}
    for ob in build.garment_pieces(context, g.cd.garment):
        if ob.name in names:
            idx = np.nonzero(member == names.index(ob.name))[0]
            if len(idx) == len(ob.data.vertices):
                out[ob.name] = idx
    return out


def material_extras(context, g, rest):
    """(elastic springs, per-point stiffness factor) for the engine: Elastic
    edges and each piece's Strengthen (Marvelous Designer)."""
    pmap = piece_index_map(context, g)
    n = len(g.data.vertices)
    stiff = np.ones(n, dtype=np.float64)
    elastic = []
    for ob in build.garment_pieces(context, g.cd.garment):
        idx = pmap.get(ob.name)
        if idx is None:
            continue
        st = float(getattr(ob.cd, "strengthen", 1.0))
        if abs(st - 1.0) > 1e-6:
            stiff[idx] = st
        for k in list(ob.keys()):
            if not k.startswith(ELASTIC_KEY):
                continue
            seg = k[len(ELASTIC_KEY):]
            ratio = float(ob[k])
            if ratio >= 0.999:
                continue
            ke = ELASTIC_KE
            if seg in patterns.segment_names(ob):
                chain = [int(idx[i]) for i in patterns.segment_verts(ob, seg, True)]
            elif seg in patterns.line_names(ob):
                # gathering along an internal line (shirring): the thread
                # sewn across the piece pulls it in. The cloth round it holds
                # it back more than round an edge (60% asked, 87% reached at
                # the edge's stiffness), so its thread is firmer
                chain = [int(idx[i]) for i in patterns._line_verts(ob, seg)]
                ke = ELASTIC_KE * GATHER_LINE_K
            else:
                continue
            for a, b in zip(chain, chain[1:]):
                L = float(np.hypot(*(rest[a] - rest[b])))
                if L > 1e-6:
                    elastic.append((a, b, L * max(0.3, ratio), ke))
    return elastic, stiff


TACK_KEY = "cd_tacks"   # g["cd_tacks"]: [[piece, i, piece, j] | [piece, i, "BODY", [x, y, z]], ...]


def tacks_of(g):
    import json
    try:
        return json.loads(g.get(TACK_KEY, "[]"))
    except Exception:
        return []


def tack_arrays(context, g):
    """(cloth-cloth pairs (k,2), [(cloth point, body point)]) in garment
    indices, for the tacks still valid (a piece meshed again since may have
    fewer points: those are skipped)."""
    pmap = piece_index_map(context, g)
    pairs, body = [], []
    for t in tacks_of(g):
        try:
            pa, ia = t[0], int(t[1])
            if pa not in pmap or ia >= len(pmap[pa]):
                continue
            a = int(pmap[pa][ia])
            if t[2] == "BODY":
                body.append((a, np.array(t[3], dtype=np.float32)))
            else:
                pb, ib = t[2], int(t[3])
                if pb in pmap and ib < len(pmap[pb]):
                    pairs.append((a, int(pmap[pb][ib])))
        except Exception:
            continue
    return np.array(pairs, dtype=np.int32).reshape(-1, 2), body


def elastic_specs(context, g):
    out = []
    for ob in build.garment_pieces(context, g.cd.garment):
        st = float(getattr(ob.cd, "strengthen", 1.0))
        if abs(st - 1.0) > 1e-6:
            out.append(("strengthen", ob.name, round(st, 3)))
        for k in ob.keys():
            if k.startswith(ELASTIC_KEY):
                out.append(("elastic", ob.name, k, round(float(ob[k]), 3)))
    return tuple(out)


def fold_specs(context, g):
    """What folds the garment has: [(kind, piece, name, ...)] - for the
    signature that rebuilds a Live Drape engine when one changes."""
    out = []
    for s in context.scene.cd.seams:
        if s.enabled and abs(s.fold_angle) > 1e-4 and s.obj_a and s.obj_b \
                and g.cd.garment in (s.obj_a.cd.garment, s.obj_b.cd.garment):
            out.append(("seam", s.obj_a.name, s.seg_a, s.obj_b.name, s.seg_b, round(s.fold_angle, 4),
                        round(s.fold_strength, 3)))
    for ob in build.garment_pieces(context, g.cd.garment):
        for n, _ in patterns.lines_of(ob):
            a = ob.get(LINE_FOLD_KEY + n, 0.0)
            if abs(a) > 1e-3:
                out.append(("line", ob.name, n, round(float(a), 3),
                            round(float(ob.get(LINE_FOLD_KEY + n + "_strength", 1.0)), 3)))
            pf = float(ob.get(build.PREFOLD_KEY + n, 0.0))
            if abs(pf) > 0.5:
                out.append(("prefold", ob.name, n, round(pf, 2),
                            float(ob.get(build.PREFOLD_KEY + n + "_side", 1.0))))
    return tuple(out)


def fold_elements(context, g, verts, rest, edge_ke):
    """Bending elements for the folds (Marvelous Designer's Fold Angle):
    (i, j, k, l, rest angle, stiffness) along each folded seam and internal
    line. k-l runs along the fold; i and j are cloth points FOLD_REACH rows
    to each side of it (across a seam: one on each piece). Each element is
    turned so a positive angle folds outward, away from the garment's
    outside face."""
    import math
    me = g.data
    pieces = build.garment_pieces(context, g.cd.garment)
    if not pieces or not fold_specs(context, g):
        return []
    # garment index of each piece's vertices (built piece by piece, in order)
    gidx, member = {}, np.full(len(me.vertices), -1, dtype=np.int64)
    names = [vg.name for vg in g.vertex_groups]
    for v in me.vertices:
        for x in v.groups:
            if x.weight > 0.5:
                member[v.index] = x.group
                break
    for ob in pieces:
        if ob.name in names:
            gi = names.index(ob.name)
            idx = np.nonzero(member == gi)[0]
            if len(idx) == len(ob.data.vertices):
                gidx[ob.name] = (gi, idx)
    vn = np.empty(len(me.vertices) * 3, dtype=np.float32)
    me.vertices.foreach_get("normal", vn)
    rot = np.array(g.matrix_world.to_3x3(), dtype=np.float64)
    vn = vn.reshape(-1, 3) @ rot.T
    # spacing of the cloth, for how far the opposite points sit
    lens = []
    for ob in pieces[:2]:
        e = ob.data.edges
        for k in range(0, len(e), max(1, len(e) // 200)):
            a, b = e[k].vertices
            lens.append((ob.data.vertices[a].co - ob.data.vertices[b].co).length)
    h = (sorted(lens)[len(lens) // 2] if lens else 0.02) * FOLD_REACH
    ke0 = max(FOLD_KE, 3.0 * edge_ke)

    def across(gi, k, l, sign=None):
        """The cloth point of piece gi about h from the middle of k-l, on the
        given side (+1/-1) of it in the flat pattern, or on whichever side
        has cloth (sign None)."""
        mid = (rest[k] + rest[l]) * 0.5
        d = rest[l] - rest[k]
        L = float(np.hypot(d[0], d[1]))
        if L < 1e-9:
            return None
        nrm = np.array([-d[1], d[0]]) / L
        sel = np.nonzero(member == gi)[0]
        best = None
        for s in ((sign,) if sign else (1.0, -1.0)):
            target = mid + nrm * h * s
            dd = np.hypot(*(rest[sel] - target).T)
            c = int(np.argmin(dd))
            if dd[c] < h * 0.75 and (best is None or dd[c] < best[0]):
                best = (dd[c], int(sel[c]))
        return None if best is None else best[1]

    out = []

    def add(i, j, k, l, angle, strength):
        if None in (i, j) or len({i, j, k, l}) < 4:
            return
        xi, xk, xl = verts[i], verts[k], verts[l]
        n1 = np.cross(xk - xi, xl - xi)
        if np.dot(n1, vn[k] + vn[l]) < 0:
            k, l = l, k
        out.append((i, j, k, l, -angle, ke0 * strength))

    for s in context.scene.cd.seams:
        if not (s.enabled and abs(s.fold_angle) > 1e-4 and s.obj_a and s.obj_b):
            continue
        if s.obj_a.name not in gidx or s.obj_b.name not in gidx:
            continue
        ga, ia = gidx[s.obj_a.name]
        gb, ib = gidx[s.obj_b.name]
        A = [int(ia[i]) for i in patterns.seam_side(s.obj_a, s.seg_a, s.closed, s.a_from, s.a_to)]
        B = [int(ib[i]) for i in patterns.seam_side(s.obj_b, s.seg_b, s.closed, s.b_from, s.b_to)]
        if len(A) < 2 or len(B) < 2:
            continue
        # B in A's direction (the nearer pairing of the ends, as Sew does)
        if (np.linalg.norm(verts[A[0]] - verts[B[-1]]) + np.linalg.norm(verts[A[-1]] - verts[B[0]])
                < np.linalg.norm(verts[A[0]] - verts[B[0]]) + np.linalg.norm(verts[A[-1]] - verts[B[-1]])):
            B = B[::-1]
        nA, nB = len(A), len(B)
        for t in range(nA - 1):
            k, l = A[t], A[t + 1]
            pk = int(round(t / (nA - 1) * (nB - 1)))
            pl = int(round((t + 1) / (nA - 1) * (nB - 1)))
            if pl == pk:
                pl = min(nB - 1, pk + 1) if pk + 1 < nB else pk - 1
            bk, bl = B[pk], B[pl]
            i = across(ga, k, l)
            j = across(gb, bk, bl) if bk != bl else None
            add(i, j, k, l, s.fold_angle, s.fold_strength)
    for ob in pieces:
        if ob.name not in gidx:
            continue
        gi, idx = gidx[ob.name]
        from . import pleats as _pleats
        pleat_lines = {r[k] for r in _pleats.pleats_of(ob) for k in ("I", "F") if k in r}
        # lines folded into place (Fold Arrangement) hold the fold they start with
        pleat_lines |= {n for n, _ in patterns.lines_of(ob)
                        if abs(float(ob.get(build.PREFOLD_KEY + n, 0.0))) > 0.5}
        for n, _ in patterns.lines_of(ob):
            ang = float(ob.get(LINE_FOLD_KEY + n, 0.0))
            if abs(ang) < 1e-3 and n not in pleat_lines:
                continue
            if abs(ang) < 1e-3:
                ang = 1.0          # any: the rest angle is measured (NaN)
            st = float(ob.get(LINE_FOLD_KEY + n + "_strength", 1.0))
            chain = [int(idx[i]) for i in patterns.segment_verts(ob, n)]
            for k, l in zip(chain, chain[1:]):
                i, j = across(gi, k, l, 1.0), across(gi, k, l, -1.0)
                if n in pleat_lines:
                    # a pleat's fold is placed already folded: its rest angle
                    # is the one it is placed with (NaN: Newton measures it).
                    # A set angle fought it - the middle layer lies reversed,
                    # so "outward" there is the other way - and dragged a
                    # skirt down its hips either way round
                    if None not in (i, j) and len({i, j, k, l}) == 4:
                        out.append((i, j, k, l, float("nan"), ke0 * st))
                    continue
                add(i, j, k, l, math.radians(ang), st)
    return out


def _garment_tris(me, rest):
    """Triangles for the solver, made in the flat pattern.

    Blender's own triangulation of the long boundary n-gons leaves
    triangles of almost no area along straight edges (1e-10 m2 on The
    Beast's t-shirt); a rest shape that thin is a near-infinite stiffness and
    the cloth blows up. Triangulate each face in the pattern plane (beauty),
    and drop whatever is still degenerate."""
    import bmesh
    from mathutils import Vector
    bm = bmesh.new()
    bm.from_mesh(me)
    for v in bm.verts:
        r = rest[v.index]
        v.co = Vector((float(r[0]), float(r[1]), 0.0))
    faces = [f for f in bm.faces]
    bmesh.ops.triangulate(bm, faces=faces, quad_method='BEAUTY', ngon_method='BEAUTY')
    t = np.array([[v.index for v in f.verts] for f in bm.faces if len(f.verts) == 3], dtype=np.int32)
    bm.free()
    if not len(t):
        return _tris(me)
    p = rest[t]
    e1, e2 = p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]
    area = 0.5 * np.abs(e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0])
    l2 = (e1 ** 2).sum(1) + (e2 ** 2).sum(1) + ((p[:, 2] - p[:, 1]) ** 2).sum(1)
    quality = 4.0 * np.sqrt(3.0) * area / np.maximum(l2, 1e-12)     # 1 = equilateral
    keep = (area > 1e-8) & (quality > 0.02)
    return t[keep]


# ---------------------------------------------------------------- strain map
#
# Marvelous Designer's strain map: how far each bit of fabric is stretched
# past its pattern, blue (relaxed) through green and yellow to red (20% or
# more). Written as the colour attribute STRAIN_ATTR on the garment and shown
# with the viewport's Attribute colouring.

STRAIN_ATTR = "CD_Strain"
STRAIN_STOPS = ((0.0, (0.15, 0.30, 0.95)), (0.05, (0.15, 0.80, 0.30)),
                (0.10, (0.95, 0.90, 0.15)), (0.20, (0.95, 0.15, 0.10)))
_STRAIN_CACHE = {}


def strain_per_vertex(q, rest, tris):
    """Largest stretch of each vertex's triangles past the pattern (0.1 =
    10% longer than cut), area weighted."""
    P = q[tris].astype(np.float64)
    R = rest[tris].astype(np.float64)
    e1, e2 = P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]
    r1, r2 = R[:, 1] - R[:, 0], R[:, 2] - R[:, 0]
    det = r1[:, 0] * r2[:, 1] - r2[:, 0] * r1[:, 1]
    ok = np.abs(det) > 1e-12
    det = np.where(ok, det, 1.0)
    # inverse of [[r1x, r2x], [r1y, r2y]]
    i00, i01 = r2[:, 1] / det, -r2[:, 0] / det
    i10, i11 = -r1[:, 1] / det, r1[:, 0] / det
    f1 = e1 * i00[:, None] + e2 * i10[:, None]       # F's columns (3D)
    f2 = e1 * i01[:, None] + e2 * i11[:, None]
    a, b, c = (f1 * f1).sum(1), (f1 * f2).sum(1), (f2 * f2).sum(1)
    tr, dt = a + c, a * c - b * b
    lam = tr * 0.5 + np.sqrt(np.maximum(tr * tr * 0.25 - dt, 0.0))
    s = np.where(ok, np.sqrt(np.maximum(lam, 0.0)) - 1.0, 0.0)
    area = 0.5 * np.abs(det) * ok
    n = len(q)
    acc = np.zeros(n); w = np.zeros(n)
    for k in range(3):
        np.add.at(acc, tris[:, k], s * area)
        np.add.at(w, tris[:, k], area)
    return acc / np.maximum(w, 1e-12)


def _strain_colors(s):
    xs = np.array([p[0] for p in STRAIN_STOPS])
    cols = np.array([p[1] for p in STRAIN_STOPS])
    s = np.clip(s, xs[0], xs[-1])
    out = np.ones((len(s), 4), dtype=np.float32)
    for ch in range(3):
        out[:, ch] = np.interp(s, xs, cols[:, ch])
    return out


def write_strain(g, q=None):
    """Colour garment g by its strain; q: world positions (default: as it is).
    Returns (mean, max) strain, or None without a flat pattern."""
    me = g.data
    try:
        key = (g.name, garment_signature(g))
        hit = _STRAIN_CACHE.get(key)
        if hit is None:
            _, rest, tris, _ = garment_arrays(g)
            _STRAIN_CACHE.clear()
            hit = _STRAIN_CACHE[key] = (rest, tris)
        rest, tris = hit
    except Exception:
        return None
    if q is None:
        q = _mesh_world(g, me)
    if len(q) != len(me.vertices):
        return None
    s = strain_per_vertex(q, rest, tris)
    attr = me.color_attributes.get(STRAIN_ATTR)
    if attr is None or attr.domain != 'POINT' or attr.data_type != 'FLOAT_COLOR':
        if attr is not None:
            me.color_attributes.remove(attr)
        attr = me.color_attributes.new(STRAIN_ATTR, 'FLOAT_COLOR', 'POINT')
    attr.data.foreach_set("color", _strain_colors(s).ravel())
    me.color_attributes.active_color = attr
    me.update()
    # the legend's "tightest": 95th percentile; the very top is single tacked
    # or pinned points, which pull on one vertex
    STRAIN_STATS[g.name] = (float(s.mean()), float(np.percentile(s, 95)), float(np.mean(s > 0.10)))
    return float(s.mean()), float(np.percentile(s, 99))


STRAIN_STATS = {}      # garment name -> (mean, p99, share over 10%)


def _evaluated_world(g):
    """World positions of g as shown (with its animation cache), or None."""
    try:
        dg = bpy.context.evaluated_depsgraph_get()
        ge = g.evaluated_get(dg)
        me = ge.data
        n = len(me.vertices)
        if n != len(g.data.vertices):
            return None
        co = np.empty(n * 3, dtype=np.float64)
        me.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3)
        M = np.array(ge.matrix_world, dtype=np.float64)
        return co @ M[:3, :3].T + M[:3, 3]
    except Exception:
        return None


def refresh_strain(context, g=None):
    """Recolour the strain map of g (default: every garment) as it is shown."""
    if not context.scene.cd_newton.strain_map:
        return
    gs = [g] if g is not None else [o for o in context.scene.objects if o.cd.is_garment]
    for o in gs:
        if o is None or o.type != 'MESH':
            continue
        q = _evaluated_world(o) if o.modifiers.get("CD_AnimCache") else None
        write_strain(o, q)


_STRAIN_BUSY = [False]
from bpy.app.handlers import persistent


@persistent
def _strain_load(*_):
    try:
        _legend(bpy.context.scene.cd_newton.strain_map)
    except Exception:
        pass


@persistent
def _strain_frame(scene, *_):
    # the simulated animation plays: the map follows it frame by frame
    if _STRAIN_BUSY[0] or not scene.cd_newton.strain_map:
        return
    _STRAIN_BUSY[0] = True
    try:
        for o in scene.objects:
            if o.cd.is_garment and o.modifiers.get("CD_AnimCache"):
                q = _evaluated_world(o)
                if q is not None:
                    write_strain(o, q)
    finally:
        _STRAIN_BUSY[0] = False


_LEGEND = {"handle": None}


def _draw_legend():
    """Marvelous Designer's strain legend: the colour scale and the numbers."""
    import gpu, blf
    from gpu_extras.batch import batch_for_shader
    ctx = bpy.context
    if not ctx.scene.cd_newton.strain_map:
        return
    region = ctx.region
    w, x0, y0, h = 220, region.width - 250, 40, 14
    sh = gpu.shader.from_builtin('SMOOTH_COLOR')
    pos, col = [], []
    xs = [p[0] for p in STRAIN_STOPS]
    for (a, ca), (b, cb) in zip(STRAIN_STOPS, STRAIN_STOPS[1:]):
        xa, xb = x0 + w * a / xs[-1], x0 + w * b / xs[-1]
        quad = [(xa, y0), (xb, y0), (xb, y0 + h), (xa, y0), (xb, y0 + h), (xa, y0 + h)]
        cs = [ca, cb, cb, ca, cb, ca]
        pos += quad
        col += [(c[0], c[1], c[2], 1.0) for c in cs]
    gpu.state.blend_set('ALPHA')
    batch_for_shader(sh, 'TRIS', {"pos": pos, "color": col}).draw(sh)
    gpu.state.blend_set('NONE')
    blf.size(0, 11)
    blf.color(0, 1, 1, 1, 0.95)
    for v in xs:
        lab = "%d%%%s" % (round(v * 100), "+" if v == xs[-1] else "")
        blf.position(0, x0 + w * v / xs[-1] - 8, y0 - 14, 0)
        blf.draw(0, lab)
    blf.position(0, x0, y0 + h + 22, 0)
    blf.draw(0, "Strain: stretched past the pattern")
    g = None
    try:
        from . import ops
        g = ops._active_garment(ctx)
    except Exception:
        pass
    st = STRAIN_STATS.get(g.name) if g is not None else None
    if st:
        blf.position(0, x0, y0 + h + 6, 0)
        blf.draw(0, "%s: mean %.1f%%, tightest %.0f%%, %.0f%% of it over 10%%"
                 % (g.cd.garment, st[0] * 100, st[1] * 100, st[2] * 100))


def _legend(on):
    if on and _LEGEND["handle"] is None:
        _LEGEND["handle"] = bpy.types.SpaceView3D.draw_handler_add(_draw_legend, (), 'WINDOW', 'POST_PIXEL')
    elif not on and _LEGEND["handle"] is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_LEGEND["handle"], 'WINDOW')
        _LEGEND["handle"] = None


_SHADING_PREV = {}


def show_strain(context, on):
    """Viewport solid colouring by attribute (the strain map) on or off."""
    for win in context.window_manager.windows:
        for area in win.screen.areas:
            if area.type != 'VIEW_3D':
                continue
            sp = area.spaces.active
            key = area.as_pointer()
            if on:
                if key not in _SHADING_PREV:
                    _SHADING_PREV[key] = sp.shading.color_type
                sp.shading.color_type = 'VERTEX'      # "Attribute" in the UI
            elif key in _SHADING_PREV:
                try:
                    sp.shading.color_type = _SHADING_PREV.pop(key)
                except Exception:
                    pass
            area.tag_redraw()


def _strain_update(self, context):
    from . import ops
    if self.strain_map:
        refresh_strain(context)
    show_strain(context, self.strain_map)
    _legend(self.strain_map)


def colliders(context, g, keep=None):
    """The body and every garment worn under this one, as they are now.
    keep: a list that gets the source object of each collider, in order
    (Simulate Animation reads their new positions every frame)."""
    scn = context.scene
    out = []
    av = scn.cd.avatar
    # the same body OpenSew's own sew collides with: without horns or ears
    # (avatar.collision_body), plus a separate head or its proxy
    body = [av]
    if av is not None:
        try:
            body = [avatar.collision_body(context, av)] + list(avatar.collider_meshes(context, av))
        except Exception as e:
            print("[clothing_design] Newton: body collider fallback (%s)" % e)
    srcs = body + [o for o in scn.objects
                              if o.cd.is_garment and o is not g and o.data
                              and len(o.data.vertices) and o.cd.layer < g.cd.layer]
    body_bvh = None
    for src in srcs:
        if src is None or src.type != 'MESH':
            continue
        with sim.sim_cage_only(src):
            context.view_layer.update()
            dg = context.evaluated_depsgraph_get()
            ev = src.evaluated_get(dg)
            me = ev.to_mesh()
            try:
                pts, tris = _mesh_world(ev, me), _tris(me)
            finally:
                ev.to_mesh_clear()
        if keep is not None:
            keep.append(src)
        if src.cd.is_garment:
            if LAYER_ORIENT and body_bvh is not None:
                tris = _face_out(pts, tris, body_bvh)
            out.append((pts, tris, LAYER_MARGIN))
        else:
            if body_bvh is None and len(tris):
                from mathutils import Vector
                from mathutils.bvhtree import BVHTree
                body_bvh = BVHTree.FromPolygons([Vector(p) for p in pts.tolist()],
                                                [tuple(t) for t in tris.tolist()], all_triangles=True)
            out.append((pts, tris))
    return out


# A garment worn under the one being sewn collides as an open surface, and
# Newton takes the side its triangles face as outside: 8% of a sewn t-shirt
# faced the body, and a jacket over it was pushed in under it there.
# Each triangle is turned to face away from the body, and the layer is given
# a little thickness so the outer one rests on it instead of in it.
LAYER_ORIENT = True
LAYER_MARGIN = 0.002

def _face_out(pts, tris, bvh):
    from mathutils import Vector
    p = pts[tris]
    c = p.mean(1)
    n = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    flip = np.zeros(len(tris), dtype=bool)
    for i in range(len(tris)):
        loc, bn, _, _ = bvh.find_nearest(Vector(c[i].tolist()))
        if loc is not None:
            out = c[i] - np.array(loc)
            ref = out if np.dot(out, bn) > 0 else np.array(bn)    # outside the body: away from it
            flip[i] = np.dot(n[i], ref) < 0
    tris = tris.copy()
    tris[flip] = tris[flip][:, [0, 2, 1]]
    return tris


# The fabric values (Fabric And Simulation, or a garment's own preset) in
# Newton's units. Bending is what tells fabrics apart: measured on The
# Beast's jacket, edge_ke 1e-4 drapes like silk with fine folds, 1e-2 like
# jersey, 1e-1 crisp, 1 like denim and 10 like card; none of them changes the
# time per frame or the seams. The fabric's bend value is mapped onto that
# range through these points (log-linear between them).
BEND_MAP = ((0.15, 1.0e-4), (0.5, 1.0e-3), (25.0, 1.0e-2), (60.0, 0.3), (200.0, 3.0))
TENSION_REF = 20.0      # the scene's default tension: Fabric Stiffness as set
MASS_TO_DENSITY = 0.7   # fabric mass (kg/m2) to Newton density: 0.28 -> 0.2


def _bend_ke(bend):
    import math
    pts = BEND_MAP
    if bend <= pts[0][0]:
        return pts[0][1] * max(bend, 1e-3) / pts[0][0]
    for (b0, k0), (b1, k1) in zip(pts, pts[1:]):
        if bend <= b1:
            t = (math.log(bend) - math.log(b0)) / (math.log(b1) - math.log(b0))
            return math.exp(math.log(k0) + t * (math.log(k1) - math.log(k0)))
    return pts[-1][1] * bend / pts[-1][0]


def fabric_values(context, g=None):
    """tension, bend, mass for garment g: its own fabric preset, or the
    scene's Fabric And Simulation values."""
    from . import props
    f = getattr(g.cd, "garment_fabric", 'SCENE') if g is not None else 'SCENE'
    v = props.FABRIC_VALUES.get(f)
    if v:
        return v["tension"], v["bend"], v["mass"]
    c = context.scene.cd
    return c.stiff_tension, c.stiff_bend, c.mass


def _params(context, g=None):
    s = context.scene.cd_newton
    tension, bend, mass = fabric_values(context, g)
    ke = s.stiffness * max(tension, 0.5) / TENSION_REF
    return dict(substeps=s.substeps, iterations=s.iterations, sew_frames=s.sew_frames,
                contact_ke=s.contact, tri_ke=ke, tri_ka=ke, edge_ke=_bend_ke(bend),
                density=max(0.02, mass * MASS_TO_DENSITY),
                self_contact=s.self_collision, self_margin=s.self_thickness,
                self_gap=s.self_thickness * 0.7)


def can_continue(g):
    """A garment Newton sewed and nobody finalized since: its stitches are
    still loose edges and its flat pattern is still there, so Live Drape can
    pick the cloth up where it is instead of sewing it again from flat."""
    return (bool(g.get("cd_newton")) and g.data is not None
            and g.data.uv_layers.get(build.UV_FABRIC) is not None
            and bool(build.loose_edges(g.data)))


def prepare(context, g, keep_sewn=False):
    """Flat pieces again, no Blender cloth solver: what Live Drape starts from.
    keep_sewn: a garment Newton already sewed stays as it is (can_continue);
    returns True when it did."""
    from . import ops
    scn = context.scene
    ops._ensure_lowered(context)
    m = g.modifiers.get("CD_AnimCache")
    if m is not None:
        g.modifiers.remove(m)       # the simulated animation would hide the live cloth
    if keep_sewn and can_continue(g):
        for m in list(g.modifiers):
            if m.type == 'CLOTH':
                g.modifiers.remove(m)
        g.cd.sewn = False
        g.cd.draft = False
        return True
    if build.is_locked(g) or not build.loose_edges(g.data):
        arm = avatar.find_armature(scn.cd.avatar) if scn.cd.avatar else None
        ops._drop_finalize_mods(g, arm)
        prev = scn.cd.garment_name
        scn.cd.garment_name = g.cd.garment
        build.sync_garment(context, None, g.cd.garment)
        scn.cd.garment_name = prev
    for m in list(g.modifiers):
        if m.type == 'CLOTH':
            g.modifiers.remove(m)
    g.cd.sewn = False       # open to OpenSew's live updates while it runs
    g.cd.draft = False


# Sewn over another garment, the outer one has to close its underarm seams
# around the inner sleeve: with the defaults a jacket over a t-shirt left 20
# open there once the t-shirt really blocked it (LAYER_ORIENT). Stronger and
# longer stitching brought it to 6, and the t-shirt showing through it from
# 120 points to 59. Single garments keep the defaults (stiffer stitches pull
# them into the body).
LAYER_SEW_KE = 4.0e3
LAYER_SEW_FRAMES = 150


def make_engine(context, g, start=None, sew_frames=None, cols=None, extra=None):
    ne = _engine_module(context)
    verts, rest, tris, pairs = garment_arrays(g)
    if start is not None and len(start) == len(verts):
        verts = start
    if cols is None:
        cols = colliders(context, g)
    P = _params(context, g)
    # a garment that laps over itself from the start (fs_designs.SELF_SEW_KEY)
    P["self_during_sew"] = bool(g.get("cd_self_sew"))
    # Pressure (MD): the garment's slider, 1 = 1 mm of push a frame
    P["pressure"] = max(0.0, float(getattr(g.cd, "pressure", 0.0))) * 1e-3
    # (pleated garments sew without self-collision: on from the first frame
    # it held the pleat stitches open and a pleated skirt slid to the thighs)
    P.update(extra or {})
    try:
        P["folds"] = fold_elements(context, g, verts, rest, P["edge_ke"])
    except Exception as e:
        print("[clothing_design] folds skipped:", e)
    try:
        P["elastic"], P["vertex_stiff"] = material_extras(context, g, rest)
    except Exception as e:
        print("[clothing_design] elastic / strengthen skipped:", e)
    if any(len(c) > 2 for c in cols):
        P["sew_ke"] = LAYER_SEW_KE
        if sew_frames is None:
            sew_frames = max(P["sew_frames"], LAYER_SEW_FRAMES)
    # tacks (MD): cloth to cloth like a stitch, cloth to body held there
    body_tacks, tp = [], np.zeros((0, 2), dtype=np.int32)
    try:
        tp, body_tacks = tack_arrays(context, g)
        if len(tp):
            pairs = np.vstack([np.asarray(pairs, dtype=np.int32).reshape(-1, 2), tp])
        if body_tacks:
            verts = np.array(verts, dtype=np.float32, copy=True)
            for i, p in body_tacks:
                verts[i] = p
    except Exception as e:
        print("[clothing_design] tacks skipped:", e)
    # Pleat Sewing: each pleat's outer fold stitched onto its placement line
    try:
        from . import pleats as _pleats
        ps = _pleats.pleat_stitches(context, g)
        pt = _pleats.prefold_tacks(context, g)
        if len(pt):
            ps = np.vstack([ps.reshape(-1, 2), pt]) if len(ps) else pt
        if len(ps):
            pairs = np.vstack([np.asarray(pairs, dtype=np.int32).reshape(-1, 2), ps])
            # and held shut by a firm thread: at a plain stitch's stiffness
            # each pleat's stitches gave ~6 mm under a skirt's weight - 12 of
            # them let its waist out 7 cm and it slid down the hips
            P["elastic"] = list(P.get("elastic") or ()) + [(int(i), int(j), 0.0, _pleats.PLEAT_KE)
                                                           for i, j in ps.tolist()]
    except Exception as e:
        print("[clothing_design] pleat sewing skipped:", e)
    # 3D pins (MD's Pin Box / Lasso): held where they were pinned
    from . import pins as _pins
    p_idx, p_pos, p_av = _pins.pin_arrays(g, len(verts))
    if len(p_idx):
        verts = np.array(verts, dtype=np.float32, copy=True)
        verts[p_idx] = p_pos
    eng = ne.ClothEngine(verts, rest, tris, pairs, cols, P, sew_frames=sew_frames)
    eng.pin_idx, eng.pin_av = p_idx, p_av
    eng.tack_idx = np.array([i for i, _ in body_tacks], dtype=np.int64)
    if body_tacks or len(p_idx):
        if body_tacks:
            eng.pinned[[i for i, _ in body_tacks]] = True
        if len(p_idx):
            eng.pinned[p_idx] = True
        eng._set_flags()
    eng.n_tacks = len(tp) + len(body_tacks)
    return eng


def _sew_left(eng):
    """Stitching frames an engine still had: a blow-up in the middle of the
    sew used to restart with none, and the seams stayed open (200 of 241 on
    a jacket over a t-shirt in the GUI)."""
    if not eng.sewing:
        return 0
    return max(30, int(eng.P["sew_frames"]) - int(eng.frame_no))


def write_back(g, q):
    mw = np.array(g.matrix_world, dtype=np.float64)
    inv = np.linalg.inv(mw)
    local = (q.astype(np.float64) @ inv[:3, :3].T + inv[:3, 3]).astype(np.float32)
    me = g.data
    if len(me.vertices) != len(local):
        return False
    me.vertices.foreach_set("co", local.ravel())
    me.update()
    return True


def finish(g, eng):
    """Keep the draped shape as the sewn garment."""
    write_back(g, eng.positions())
    # pins made in Live Drape (Shift on release) stay with the garment
    try:
        from . import pins as _pins
        held = np.nonzero(eng.pinned)[0]
        tk = getattr(eng, "tack_idx", np.zeros(0, np.int64))
        old = set(getattr(eng, "pin_idx", np.zeros(0, np.int64)).tolist())
        new = np.array([i for i in held.tolist() if i not in old and i not in set(tk.tolist())], np.int64)
        if len(new):
            av = any(p[4] for p in _pins.pins_of(g))
            _pins.add_pins(g, new, eng.positions(), av)
    except Exception as e:
        print("[clothing_design] pins not kept:", e)
    try:
        refresh_strain(bpy.context, g)
    except Exception as e:
        print("[clothing_design] strain map:", e)
    g.cd.sewn = True
    g.cd.draft = False
    g["cd_newton"] = True
    try:
        from . import newton_anim
        newton_anim.store_sew_pose(bpy.context, g)
    except Exception as e:
        print("[clothing_design] could not store the sew pose:", e)
    return eng.open_seams()


# ---------------------------------------------------------------- Sew

def use_for_sew(context):
    """Sew and Sew All run on Newton when it is installed and the option is on."""
    s = context.scene.cd_newton
    return s.use_for_sew and newton_available(context) and not running()


def sew_steps(targets, msgs, draft=False):
    """Sew on the GPU: the same as Live Drape run to the end, one frame per
    step, garments from the inside out (each outer one collides with the
    layers already sewn under it). Yields (garment, done, planned, phase)
    like ops._sew_steps, so Sew's modal shows the progress and Esc stops it.
    The stitches stay as loose edges: Finalize welds them."""
    context = bpy.context
    scn = context.scene
    S = scn.cd_newton
    sf = max(20, S.sew_frames // 2) if draft else None     # None: make_engine decides (layers sew longer)
    settle = 40 if draft else 120
    plan = len(targets) * ((sf or S.sew_frames) + settle)
    done = 0
    prev = scn.cd.garment_name
    try:
        for g in targets:
            context = bpy.context
            scn.cd.garment_name = g.cd.garment
            if len(targets) > 1 and not build.is_locked(g):
                # arranged again over the layers sewn beneath it
                build.sync_garment(context, garment=g.cd.garment)
            prepare(context, g)
            eng = make_engine(context, g, sew_frames=sf)
            n_frames = eng.P["sew_frames"] + settle
            plan += n_frames - ((sf or S.sew_frames) + settle)
            good = eng.positions()
            for k in range(n_frames):
                eng.frame()
                done += 1
                if k % 8 == 7 or k == n_frames - 1:
                    q = eng.positions()
                    if not eng.healthy(q):
                        print("[clothing_design] Newton Sew: solver blew up, back to the last good shape")
                        eng = make_engine(bpy.context, g, start=good, sew_frames=_sew_left(eng))
                        q = eng.positions()
                    elif k % 32 == 31:
                        good = q
                    write_back(g, q)
                yield g.cd.garment, done, plan, ("stitching" if eng.sewing else "settle")
            n_open, gap = finish(g, eng)
            g.cd.draft = draft
            note = "Newton, %d frames" % eng.frame_no
            if n_open:
                note += ", %d stitch%s still open (widest %.0f mm)" % (
                    n_open, "" if n_open == 1 else "es", gap * 1000)
            msgs.append("%s (%s)" % (g.cd.garment, note))
    finally:
        scn.cd.garment_name = prev


# ---------------------------------------------------------------- operator

def _view_under_mouse(context, event):
    """(region, rv3d) of the 3D view's main region under the mouse, or None
    when the mouse is over a panel, header or another editor."""
    x, y = event.mouse_x, event.mouse_y
    for area in context.window.screen.areas:
        if area.type != 'VIEW_3D':
            continue
        if not (area.x <= x < area.x + area.width and area.y <= y < area.y + area.height):
            continue
        for r in area.regions:
            if r.type != 'WINDOW' and r.width > 1 and r.x <= x < r.x + r.width and r.y <= y < r.y + r.height:
                return None
        for r in area.regions:
            if r.type == 'WINDOW':
                return r, r.data
    return None


CONTINUE_SEW_FRAMES = 20   # gravity-off frames when Live Drape picks up a sewn garment


def fabric_signature(context, g):
    """What a Live Drape engine was built with besides the mesh: a change
    (another fabric, shrink) rebuilds it in place."""
    s = context.scene.cd_newton
    return (fabric_values(context, g), getattr(g.cd, "shrink_w", 0.0), getattr(g.cd, "shrink_h", 0.0),
            s.stiffness, s.contact, s.self_collision, round(s.self_thickness, 5), fold_specs(context, g),
            elastic_specs(context, g), g.get(TACK_KEY, ""))


def pieces_index(g, names):
    """Garment vertex indices of the pattern pieces named (vertex groups are
    named after the pieces)."""
    idx = []
    groups = {g.vertex_groups[n].index for n in names if n in g.vertex_groups}
    if not groups:
        return np.zeros(0, dtype=np.int64)
    for v in g.data.vertices:
        for x in v.groups:
            if x.group in groups and x.weight > 0.5:
                idx.append(v.index)
                break
    return np.array(idx, dtype=np.int64)


class CD_OT_newton_live(Operator):
    bl_idname = "cd.newton_live"
    bl_label = "Live Drape (Newton)"
    bl_description = ("Sew and drape the garment on the GPU in real time. Drag the fabric with the "
                      "left mouse (Shift on release pins it), change the pattern while it runs, "
                      "Esc or Done keeps the shape")
    bl_options = {'REGISTER', 'UNDO'}

    frames: IntProperty(name="Frames", default=0, min=0, options={'SKIP_SAVE'},
                        description="Run from a script: this many frames, then keep the shape "
                                    "(0: Sew Frames + 120)")

    @classmethod
    def poll(cls, context):
        from . import ops
        return not running() and not ops.sewing() and context.scene.cd.avatar is not None

    def _start(self, context):
        from . import ops
        if not newton_available(context):
            self.report({'ERROR'}, "Newton not found in '%s' (Live Cloth settings)" % _site(context))
            return None
        g = ops._active_garment(context)
        if g is None:
            self.report({'ERROR'}, "No garment")
            return None
        # Live Drape on a garment Newton already sewed carries on from that
        # drape (a few frames to draw any open stitch in), as in Marvelous
        # Designer; it used to throw the sewing away and start from flat
        cont = prepare(context, g, keep_sewn=True)
        try:
            eng = make_engine(context, g, sew_frames=CONTINUE_SEW_FRAMES if cont else None)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.report({'ERROR'}, "Newton failed: %s" % e)
            return None
        self._continued = cont
        return g, eng

    def execute(self, context):
        got = self._start(context)
        if got is None:
            return {'CANCELLED'}
        g, eng = got
        eng.run(self.frames or eng.P["sew_frames"] + 120)
        n_open, gap = finish(g, eng)
        self.report({'INFO'}, "Live Drape: %d frames, %d stitch(es) open (widest %.0f mm)"
                    % (eng.frame_no, n_open, gap * 1000))
        return {'FINISHED'}

    def invoke(self, context, event):
        got = self._start(context)
        if got is None:
            return {'CANCELLED'}
        self._g_name = got[0].name
        LIVE.update(op=True, engine=got[1], garment=got[0].cd.garment, cmd=[], paused=False,
                    status="building")
        self._sig = garment_signature(got[0])
        self._fsig = fabric_signature(context, got[0])
        self._good = got[1].positions()
        self._pending = None
        self._grab = None
        self._last_ui = 0.0
        self._tick = 0
        self._muted = set()
        _mute_collision(got[0], self._muted)
        wm = context.window_manager
        self._timer = wm.event_timer_add(1.0 / 60.0, window=context.window)
        wm.modal_handler_add(self)
        self._ws = context.workspace
        self.report({'INFO'}, "Live Drape: built in %.1f s. Drag the fabric; Esc keeps the shape"
                    % got[1].build_seconds)
        return {'RUNNING_MODAL'}

    def _status(self, text):
        try:
            self._ws.status_text_set(text)
        except Exception:
            pass

    def _end(self, context, keep=True):
        eng = LIVE["engine"]
        g = bpy.data.objects.get(self._g_name)
        msg = ""
        if keep and g is not None and eng is not None:
            n_open, gap = finish(g, eng)
            msg = "%d stitch(es) open" % n_open if n_open else "all seams closed"
        if g is not None:
            _unmute_collision(g, self._muted)
        if self._timer is not None:
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None
        LIVE.update(op=False, engine=None, cmd=[], status="")
        self._status(None)
        for a in context.window.screen.areas:
            a.tag_redraw()
        return msg

    def cancel(self, context):
        self._end(context, keep=True)

    def _rebuild(self, context, g):
        eng = LIVE["engine"]
        same = eng is not None and len(g.data.vertices) == eng.n
        start = eng.positions() if same else None
        try:
            # same mesh: the cloth keeps its place and takes the new pattern,
            # stitches drawn in again quickly; a new mesh is sewn from the start
            new = make_engine(context, g, start=start, sew_frames=30 if same else None)
        except Exception as e:
            print("[clothing_design] Live Drape rebuild failed:", e)
            return
        if same and eng.gravity_on:
            new.set_gravity(True)
        if same:
            new.copy_holds(eng)     # pins and frozen pieces stay through the edit
        LIVE["engine"] = new
        self._good = new.positions()
        self._grab = None

    def modal(self, context, event):
        g = bpy.data.objects.get(self._g_name)
        if g is None or g.data is None:
            self._end(context, keep=False)
            return {'CANCELLED'}
        eng = LIVE["engine"]

        if event.type == 'TIMER':
            # commands from the panel
            while LIVE["cmd"]:
                c = LIVE["cmd"].pop(0)
                if c == "done":
                    msg = self._end(context)
                    self.report({'INFO'}, "Live Drape: shape kept, " + msg)
                    return {'FINISHED'}
                if c in ("freeze", "unfreeze"):
                    names = [o.name for o in context.selected_objects
                             if o.cd.is_pattern and o.cd.garment == g.cd.garment]
                    idx = pieces_index(g, names)
                    if len(idx) and len(g.data.vertices) == eng.n:
                        eng.set_frozen(idx, c == "freeze")
                    continue
                if c == "unfreeze_all":
                    if eng.frozen is not None:
                        eng.frozen[:] = False
                        eng._set_flags()
                    continue
                if c == "restart":
                    g.cd.sewn = True        # sew again from the flat pattern
                    prepare(context, g)
                    self._sig = garment_signature(g)
                    try:
                        eng = LIVE["engine"] = make_engine(context, g)
                        self._good = eng.positions()
                    except Exception as e:
                        self.report({'ERROR'}, "Newton failed: %s" % e)
                        self._end(context, keep=False)
                        return {'CANCELLED'}
                elif c == "gravity":
                    eng.set_gravity(not eng.gravity_on)
                elif c == "pause":
                    LIVE["paused"] = not LIVE["paused"]
                elif c == "pins":
                    eng.clear_pins()
            # the pattern changed (OpenSew rebuilt the garment); a rebuild can
            # bring the Collision modifier back on
            self._tick += 1
            if self._tick % 3 == 0:
                sig = garment_signature(g)
                if sig != self._sig:
                    self._sig = sig
                    self._pending = time.monotonic()
                fsig = fabric_signature(context, g)
                if fsig != self._fsig:
                    self._fsig = fsig
                    self._pending = time.monotonic()
                _mute_collision(g, self._muted)
            if self._pending is not None and time.monotonic() - self._pending > 0.15:
                self._pending = None
                self._rebuild(context, g)
                eng = LIVE["engine"]
            if not LIVE["paused"]:
                eng.frame()
            q = eng.positions()
            if not eng.healthy(q):
                # blown up (a violent pull): back to the last good shape
                print("[clothing_design] Live Drape: solver blew up, back to the last good shape")
                good = self._good
                old = eng
                try:
                    eng = LIVE["engine"] = make_engine(context, g, start=good, sew_frames=_sew_left(eng))
                except Exception as e:
                    self.report({'ERROR'}, "Newton failed: %s" % e)
                    self._end(context, keep=False)
                    return {'CANCELLED'}
                if old.gravity_on:
                    eng.set_gravity(True)
                old.grabbed = None
                eng.copy_holds(old)
                self._grab = None
                q = eng.positions()
            elif eng.frame_no % 30 == 0:
                self._good = q
            write_back(g, q)
            now = time.monotonic()
            if now - self._last_ui > 0.25:
                self._last_ui = now
                n_open, gap = eng.open_seams()
                if context.scene.cd_newton.strain_map:
                    write_strain(g, q)
                phase = "sewing" if eng.sewing else ("paused" if LIVE["paused"] else "live")
                LIVE["status"] = "%s | frame %d | %.1f ms | %d open seams" % (
                    phase, eng.frame_no, eng.last_ms, n_open)
                self._status("Live Drape (%s): drag the fabric, Shift+release pins, Esc keeps the shape"
                             "  |  %s" % (g.cd.garment, LIVE["status"]))
                for a in context.window.screen.areas:
                    if a.type == 'VIEW_3D':
                        for r in a.regions:
                            if r.type == 'UI':
                                r.tag_redraw()
            return {'PASS_THROUGH'}

        if event.type == 'Z' and event.ctrl:
            return {'RUNNING_MODAL'}     # no Undo under the running simulation

        if event.type == 'ESC' and event.value == 'PRESS' and self._grab is None:
            msg = self._end(context)
            self.report({'INFO'}, "Live Drape: shape kept, " + msg)
            return {'FINISHED'}

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS' and not (event.ctrl or event.alt):
            hit = _view_under_mouse(context, event)
            if hit is None:
                return {'PASS_THROUGH'}
            region, rv3d = hit
            from bpy_extras import view3d_utils as vu
            co = (event.mouse_x - region.x, event.mouse_y - region.y)
            o = vu.region_2d_to_origin_3d(region, rv3d, co)
            d = vu.region_2d_to_vector_3d(region, rv3d, co)
            rad = context.scene.cd_newton.grab_radius
            i = eng.pick(tuple(o), tuple(d), max(0.02, rad * 1.5))
            if i is None:
                return {'PASS_THROUGH'}
            p = eng.grab(i, rad)
            from mathutils import Vector
            self._grab = (region, rv3d, Vector(p.tolist()))
            return {'RUNNING_MODAL'}

        if self._grab is not None:
            region, rv3d, depth = self._grab
            if event.type in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
                from bpy_extras import view3d_utils as vu
                co = (event.mouse_x - region.x, event.mouse_y - region.y)
                t = vu.region_2d_to_location_3d(region, rv3d, co, depth)
                eng.move(tuple(t))
                return {'RUNNING_MODAL'}
            if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                eng.release(pin=event.shift)
                self._grab = None
                return {'RUNNING_MODAL'}
            if event.type in {'RIGHTMOUSE', 'ESC'} and event.value == 'PRESS':
                eng.release(pin=False)
                self._grab = None
                return {'RUNNING_MODAL'}
        return {'PASS_THROUGH'}


class CD_OT_newton_cmd(Operator):
    bl_idname = "cd.newton_cmd"
    bl_label = "Live Drape Command"
    bl_options = {'INTERNAL'}

    cmd: StringProperty()

    @classmethod
    def description(cls, context, props):
        return {"done": "Stop and keep the draped shape as the sewn garment",
                "restart": "Build the garment from its pieces again and sew it from the start",
                "gravity": "Turn gravity on or off",
                "pause": "Pause or resume the simulation",
                "pins": "Let go of every pinned point",
                "freeze": "Freeze the selected pattern pieces: they hold still and the rest "
                          "drapes against them",
                "unfreeze": "Let the selected pattern pieces move again"}.get(props.cmd, "")

    def execute(self, context):
        if running():
            LIVE["cmd"].append(self.cmd)
        return {'FINISHED'}


def _fabric_ui(L, context):
    """The active garment's own fabric and shrink."""
    from . import ops
    try:
        g = ops._active_garment(context)
    except Exception:
        g = None
    if g is None:
        return
    box = L.box()
    box.label(text="Fabric: " + g.cd.garment, icon='MATCLOTH')
    box.prop(g.cd, "garment_fabric", text="")
    row = box.row(align=True)
    row.prop(g.cd, "shrink_w", text="Shrink W")
    row.prop(g.cd, "shrink_h", text="Shrink L")
    box.prop(g.cd, "pressure")
    box.prop(context.scene.cd_newton, "strain_map", icon='MOD_VERTEX_WEIGHT')
    nt = len(tacks_of(g))
    row = box.row(align=True)
    row.label(text="%d tack%s (Select Piece, T)" % (nt, "" if nt == 1 else "s"), icon='PINNED')
    if nt:
        row.operator("cd.clear_tacks", text="", icon='X')
    from . import pins as _pins
    npn = len(_pins.pins_of(g))
    row = box.row(align=True)
    row.operator("cd.pin_fabric", text="Pin Fabric (%d)" % npn if npn else "Pin Fabric", icon='PINNED')
    if npn:
        row.operator("cd.clear_pins3d", text="", icon='X')
    row = box.row(align=True)
    row.prop(context.scene.cd_newton, "self_collision", icon='MOD_PHYSICS')
    sub = row.row(align=True)
    sub.active = context.scene.cd_newton.self_collision
    sub.prop(context.scene.cd_newton, "self_thickness", text="")


class CD_PT_newton(Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Clothing"
    bl_label = "Live Drape (Newton, GPU)"
    bl_idname = "CD_PT_newton"
    bl_parent_id = "CD_PT_garments"

    def draw(self, context):
        L = self.layout
        s = context.scene.cd_newton
        if running():
            eng = LIVE["engine"]
            box = L.box()
            box.label(text=LIVE["status"] or "starting", icon='PHYSICS')
            col = box.column(align=True)
            col.label(text="Left drag: pull the fabric")
            col.label(text="Shift on release: pin it there")
            col.label(text="Pattern sliders apply live")
            row = L.row(align=True)
            row.scale_y = 1.3
            row.operator("cd.newton_cmd", text="Done", icon='CHECKMARK').cmd = "done"
            row = L.row(align=True)
            row.operator("cd.newton_cmd", text="Resume" if LIVE["paused"] else "Pause",
                         icon='PLAY' if LIVE["paused"] else 'PAUSE').cmd = "pause"
            row.operator("cd.newton_cmd", text="Gravity " + ("Off" if eng and eng.gravity_on else "On"),
                         icon='FORCE_FORCE').cmd = "gravity"
            row = L.row(align=True)
            row.operator("cd.newton_cmd", text="Sew Again", icon='FILE_REFRESH').cmd = "restart"
            row.operator("cd.newton_cmd", text="Clear Pins", icon='UNPINNED').cmd = "pins"
            row = L.row(align=True)
            row.operator("cd.newton_cmd", text="Freeze Selected", icon='FREEZE').cmd = "freeze"
            row.operator("cd.newton_cmd", text="Unfreeze", icon='LIGHT_SUN').cmd = "unfreeze"
            L.prop(s, "grab_radius")
            _fabric_ui(L, context)
            return
        if not newton_available(context):
            box = L.box()
            box.alert = True
            box.label(text="Newton not found in this folder:", icon='ERROR')
            box.prop(s, "site", text="")
            return
        warm_up(context)
        row = L.row()
        row.scale_y = 1.3
        row.operator("cd.newton_live", icon='PHYSICS')
        L.prop(s, "use_for_sew")
        _fabric_ui(L, context)
        box = L.box()
        box.label(text="Animation (frames %d-%d)" % (context.scene.frame_start, context.scene.frame_end),
                  icon='ARMATURE_DATA')
        row = box.row(align=True)
        row.scale_y = 1.2
        row.operator("cd.newton_animate", icon='PLAY')
        row.operator("cd.clear_anim_cache", text="", icon='X')
        row = box.row(align=True)
        row.prop(s, "anim_transition")
        row.prop(s, "anim_subframes", text="Steps")
        box.prop(s, "anim_follow", slider=True)
        col = L.column(align=True)
        col.prop(s, "grab_radius")
        col.prop(s, "sew_frames")
        col.prop(s, "stiffness")
        col.prop(s, "contact")
        row = L.row(align=True)
        row.prop(s, "substeps")
        row.prop(s, "iterations")
        L.prop(s, "site", text="")


CLASSES = (CDNewtonSettings, CD_OT_newton_live, CD_OT_newton_cmd, CD_PT_newton)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.Scene.cd_newton = PointerProperty(type=CDNewtonSettings)
    if _strain_frame not in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.append(_strain_frame)
    if _strain_load not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_strain_load)


def unregister():
    for hl, fn in ((bpy.app.handlers.frame_change_post, _strain_frame),
                   (bpy.app.handlers.load_post, _strain_load)):
        if fn in hl:
            hl.remove(fn)
    _legend(False)
    del bpy.types.Scene.cd_newton
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
