# Clothing Design - refit a ready-made garment from one avatar to another.
#
# OpenSew can re-cut its own garments for a new body (Set Avatar, Change
# Garment, Sew). A garment bought or modelled elsewhere has no pattern to
# re-cut, so it is moved instead: a smooth displacement field carries space
# around body A onto the same places around body B, and the garment's
# vertices go with it.
#
# The two bodies are paired with no hand-made profile, from the measuring
# avatar.measure already does (cross-sections x angular sectors, landmarks,
# limb axes). The same section and sector on each body is one pair of control
# points: on the torso the heights are spread between the same landmarks
# (crotch, waist, chest, shoulder, neck, foot of the head), on each limb the
# same share along its bone axis and the same angle round it, and the head
# box is scaled box to box. Each point is snapped to its body's real skin, and
# shells at fixed distances out from it keep the ease in centimetres, not in
# proportion. The field is an RBF (scipy's RBFInterpolator, thin plate spline
# with a linear term), applied in a few steps.
#
# After the move: what still pokes into the body is pushed out with the push
# spread over its neighbourhood (resolve_clipping), the garment takes the new
# rig's weights (sim.bind_to_armature, robust transfer), and the body gets a
# shrink key under it (shrink.shrink_key).
#
# Written from scratch for OpenSew (GPL-3.0-or-later); the general approach
# (a template-free RBF field between bodies, applied in steps) is a common
# technique, no third-party code is used.
import math
import time

import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

from . import avatar

TORSO_SHELLS = (0.0, 0.03, 0.08, 0.15)   # metres out from the skin
LIMB_SHELLS = (0.0, 0.025, 0.06)
NSEC = 16                                 # sectors round a torso section
LIMB_ANG = 12                             # angles round a limb
TORSO_SUB = 5                             # sections between two landmarks
ARM_T0 = 0.0                              # upper-arm rings start this far along the bone (0: the shoulder joint)
SNAP = 0.04                               # ring points snap to skin this close
CONFLICT = 0.03                           # an outer shell this near another part's points is dropped
KERNEL = "thin_plate_spline"
SMOOTHING = 1e-5
STEPS = 4
CLEARANCE = 0.003                         # cloth kept this far off the skin
CLIP_RINGS = 8                            # how far (edges) a push spreads
CLIP_LINK = 0.008                         # verts this close move together (layers, double-sided)
FIELD_RELAX = 10                          # smoothing passes on the field's move (0: off)
CLIP_ROUNDS = 6                           # push out, then relax the push, this many times
CLIP_RELAX = 30                           # smoothing passes on the push each round


# ---------------------------------------------------------------- meshes

def world_coords(context, ob):
    """(#v x 3) world coordinates of ob as shown (modifiers, pose, keys)."""
    dg = context.evaluated_depsgraph_get()
    ev = ob.evaluated_get(dg)
    me = ev.to_mesh()
    try:
        mw = np.array(ev.matrix_world)
        co = np.empty(len(me.vertices) * 3)
        me.vertices.foreach_get("co", co)
        return co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]
    finally:
        ev.to_mesh_clear()


def body_bvh(context, obs):
    verts, tris = [], []
    dg = context.evaluated_depsgraph_get()
    for ob in obs:
        co = world_coords(context, ob)
        ev = ob.evaluated_get(dg)
        me = ev.to_mesh()
        me.calc_loop_triangles()
        base = len(verts)
        verts += [tuple(v) for v in co]
        tris += [tuple(base + i for i in t.vertices) for t in me.loop_triangles]
        ev.to_mesh_clear()
    return BVHTree.FromPolygons(verts, tris, all_triangles=True)


def body_parts(body, m):
    """The body and its separate head mesh (no helper proxies)."""
    out = [body]
    for n in m.get("companions", []):
        o = bpy.data.objects.get(n)
        if o is not None and not n.startswith("CD_"):
            out.append(o)
    return out


def measure(context, body, hide=()):
    """avatar.measure for body, with the objects in hide out of the way (the
    other avatar standing in the same place)."""
    scn = context.scene
    was = [(o, o.hide_get()) for o in hide]
    for o, _ in was:
        o.hide_set(True)
    try:
        context.view_layer.update()
        scn.cd.facing = avatar.auto_facing(context, body)
        m = avatar.measure(context, body, force=True)
    finally:
        for o, h in was:
            o.hide_set(h)
    m["_facing"] = scn.cd.facing
    return m


# ---------------------------------------------------------------- pairing

def _knots(m):
    """Torso heights in order, by name."""
    lm = m["landmarks"]
    ks = [(k, lm[k]) for k in ("crotch", "hip", "waist", "chest", "shoulder", "neck") if k in lm]
    if m.get("head"):
        ks.append(("head_lo", m["head"]["z_lo"]))
    out = []
    for k, z in ks:
        # strictly increasing: a landmark out of order (Manuka's hip under her
        # crotch) is left out rather than fold the torso over itself
        if not out or z > out[-1][1] + 0.01:
            out.append((k, z))
    return out


class Pairs:
    """Control points: src on body A, dst the same place on body B, the part
    each belongs to and its shell (distance out from the skin; -1 on a bone
    axis or section centre)."""

    def __init__(self):
        self.src, self.dst, self.part, self.shell, self.ring = [], [], [], [], []
        self._ring = 0

    def add(self, p, q, part, shell):
        self.src.append(tuple(p)); self.dst.append(tuple(q))
        self.part.append(part); self.shell.append(shell); self.ring.append(self._ring)

    def next_ring(self):
        self._ring += 1

    def arrays(self):
        return (np.array(self.src), np.array(self.dst), np.array(self.part),
                np.array(self.shell), np.array(self.ring))


def pair_bodies(mA, mB, torso_shells=TORSO_SHELLS, limb_shells=LIMB_SHELLS):
    pr = Pairs()
    fA, sA = avatar.basis(mA["_facing"])
    fB, sB = avatar.basis(mB["_facing"])
    kA, kB = dict(_knots(mA)), dict(_knots(mB))
    common = [k for k, _ in _knots(mA) if k in kB]
    for i in range(len(common) - 1):
        a0, a1 = kA[common[i]], kA[common[i + 1]]
        b0, b1 = kB[common[i]], kB[common[i + 1]]
        for j in range(TORSO_SUB):
            s = j / TORSO_SUB
            if i == 0 and j == 0:
                s = 0.15        # the crotch section still holds both thighs
            za, zb = a0 + (a1 - a0) * s, b0 + (b1 - b0) * s
            ca, cb = avatar.center_at(mA, za), avatar.center_at(mB, zb)
            pr.add(ca, cb, "torso", -1.0)
            for k in range(NSEC):
                th = 2 * math.pi * (k + 0.5) / NSEC
                ra, rb = avatar.radius_at(mA, za, th), avatar.radius_at(mB, zb, th)
                da = fA * math.cos(th) + sA * math.sin(th)
                db = fB * math.cos(th) + sB * math.sin(th)
                pr.next_ring()
                for d in torso_shells:
                    pr.add(ca + da * (ra + d), cb + db * (rb + d), "torso", d)
            pr.next_ring()
    for name in sorted(set(mA["limbs"]) & set(mB["limbs"])):
        la, lb = mA["limbs"][name], mB["limbs"][name]
        oa, xa, ua, va = avatar.limb_frame(la)
        ob, xb, ub, vb = avatar.limb_frame(lb)
        ext = 1.3 if name.startswith("farm") else 1.0     # past the wrist: the hand
        t = ARM_T0 if name.startswith("arm") else 0.15
        while t <= ext + 1e-6:
            tt = min(max(t, 0.0), 1.0)
            ra, rb = avatar.limb_radius_at(la, tt), avatar.limb_radius_at(lb, tt)
            ca, cb = oa + xa * (la["len"] * t), ob + xb * (lb["len"] * t)
            pr.next_ring()
            pr.add(ca, cb, name, -1.0)
            for k in range(LIMB_ANG):
                th = 2 * math.pi * k / LIMB_ANG
                pr.next_ring()
                for d in limb_shells:
                    pr.add(ca + (ua * math.cos(th) + va * math.sin(th)) * (ra + d),
                           cb + (ub * math.cos(th) + vb * math.sin(th)) * (rb + d), name, d)
            t += 0.1
    if mA.get("head") and mB.get("head"):
        ha, hb = mA["head"], mB["head"]
        cA, cB = Vector(ha["center"]), Vector(hb["center"])
        for ix in (-1, 0, 1):
            for iy in (-1, 0, 1):
                for iz in (-1, 0, 1):
                    for g in (0.6, 1.0, 1.4):
                        pr.next_ring()
                        pa = cA + (sA * (ix * ha["width"] / 2) + fA * (iy * ha["depth"] / 2)) * g \
                            + Vector((0, 0, iz * ha["len"] / 2 * g))
                        pb = cB + (sB * (ix * hb["width"] / 2) + fB * (iy * hb["depth"] / 2)) * g \
                            + Vector((0, 0, iz * hb["len"] / 2 * g))
                        pr.add(pa, pb, "head", -2.0)
    return pr.arrays(), common


def snap_to_skin(src, dst, shell, ring, bvhA, bvhB, reach=SNAP):
    """Each ring's points laid out again from the real skin: the profile's
    radii are a smoothed percentile, a few mm off on average and a few cm at a
    bust or a hip. Returns the moves (m) of the snapped points."""
    moved = []
    for r in np.unique(ring):
        idx = np.flatnonzero((ring == r) & (shell >= 0))
        if len(idx) < 2:
            continue
        base, far = idx[np.argmin(shell[idx])], idx[np.argmax(shell[idx])]
        for arr, bvh in ((src, bvhA), (dst, bvhB)):
            p0 = Vector(arr[base])
            dirv = Vector(arr[far]) - p0
            if dirv.length < 1e-6:
                continue
            dirv.normalize()
            loc, _, _, dd = bvh.find_nearest(p0, reach)
            if loc is None:
                continue
            moved.append(dd)
            for j in idx:
                arr[j] = tuple(loc + dirv * shell[j])
    return np.array(moved)


def drop_conflicts(src, dst, part, shell, radius=CONFLICT):
    """Outer-shell points lying on another part's points go: an arm hanging
    by the side has its shells inside the torso's, and two neighbouring
    sources asking for different moves tear the field. Also duplicates."""
    from scipy.spatial import cKDTree
    tree = cKDTree(src)
    keep = np.ones(len(src), bool)
    for i in np.argsort(-shell):
        if shell[i] <= 0 or not keep[i]:
            continue
        for j in tree.query_ball_point(src[i], radius):
            if j != i and keep[j] and part[j] != part[i] and shell[j] <= shell[i]:
                keep[i] = False
                break
    _, uniq = np.unique(np.round(src, 3), axis=0, return_index=True)
    sel = np.zeros(len(src), bool)
    sel[uniq] = True
    return keep & sel


# ---------------------------------------------------------------- field

class Field:
    """The displacement from body A to body B, as STEPS RBFs."""

    def __init__(self, src, dst, kernel=KERNEL, smoothing=SMOOTHING, steps=STEPS, epsilon=10.0):
        from scipy.interpolate import RBFInterpolator
        self.parts = []
        cur = src.copy()
        for k in range(1, steps + 1):
            nxt = src + (dst - src) * (k / steps)
            self.parts.append(RBFInterpolator(cur, nxt - cur, kernel=kernel, epsilon=epsilon,
                                              smoothing=smoothing, degree=1))
            cur = nxt

    def __call__(self, pts):
        out = np.array(pts, dtype=float)
        for f in self.parts:
            out = out + f(out)
        return out


def build_field(context, body_a, body_b, mA=None, mB=None, hide_a=(), hide_b=(), log=print):
    """(Field, info). mA/mB: measurements, made here if missing."""
    t = time.perf_counter()
    mA = mA or measure(context, body_a, hide_b)
    mB = mB or measure(context, body_b, hide_a)
    (src, dst, part, shell, ring), common = pair_bodies(mA, mB, TORSO_SHELLS, LIMB_SHELLS)
    bvhA = body_bvh(context, body_parts(body_a, mA))
    bvhB = body_bvh(context, body_parts(body_b, mB))
    moved = snap_to_skin(src, dst, shell, ring, bvhA, bvhB, SNAP)
    keep = drop_conflicts(src, dst, part, shell, CONFLICT)
    src, dst, part, shell = src[keep], dst[keep], part[keep], shell[keep]
    field = Field(src, dst, KERNEL, SMOOTHING, STEPS)
    info = {"knots": common, "points": int(len(src)), "snap_mm": float(np.median(moved) * 1000) if len(moved) else 0.0,
            "mA": mA, "mB": mB, "bvhA": bvhA, "bvhB": bvhB, "seconds": time.perf_counter() - t}
    log("refit field: %d control points, torso knots %s, %.1fs" % (len(src), common, info["seconds"]))
    return field, info


# ---------------------------------------------------------------- clipping

def _neighbours(me, co, link=CLIP_LINK):
    """Vertex adjacency: mesh edges plus vertices within link of each other
    (the two sides of a double-sided garment, a lining, a collar's layers),
    so layers lying together are pushed together."""
    from scipy.spatial import cKDTree
    n = len(me.vertices)
    ev = np.empty(len(me.edges) * 2, dtype=np.int64)
    me.edges.foreach_get("vertices", ev)
    pairs = [ev.reshape(-1, 2)]
    if link > 0:
        close = cKDTree(co).query_pairs(link, output_type='ndarray')
        if len(close):
            pairs.append(close)
    e = np.vstack(pairs)
    e = np.vstack([e, e[:, ::-1]])
    order = np.argsort(e[:, 0], kind="stable")
    e = e[order]
    starts = np.searchsorted(e[:, 0], np.arange(n + 1))
    return e[:, 1], starts


def resolve_clipping(co, me, bvh, clearance=CLEARANCE, rings=CLIP_RINGS, iters=12, reach=0.06):
    """Cloth pushed out of the body: every vertex inside the skin (or nearer
    than clearance) moves out along the skin's normal, and the move spreads
    over its neighbourhood so the cloth slides out as a sheet rather than in
    spikes. Returns (new coordinates, vertices that were in, left in)."""
    co = np.array(co, dtype=float)
    nbr, starts = _neighbours(me, co)
    deg = np.diff(starts).astype(float)
    src_i = np.repeat(np.arange(len(co)), np.diff(starts))

    def violations(pts):
        need = np.zeros_like(pts)
        bad = np.zeros(len(pts), bool)
        for i, p in enumerate(pts):
            loc, nrm, _, d = bvh.find_nearest(Vector(p), reach)
            if loc is None:
                continue
            s = (Vector(p) - loc).dot(nrm)
            if s < clearance:
                need[i] = np.array(nrm) * (clearance - s)
                bad[i] = True
        return need, bad

    disp = np.zeros_like(co)
    need, bad = violations(co)
    first = int(bad.sum())
    for _ in range(iters):
        if not bad.any():
            break
        disp[bad] += need[bad]
        # spread: a few Jacobi passes of the umbrella operator on the move,
        # each vertex keeping at least the push it needs itself
        for _ in range(rings):
            acc = np.zeros_like(disp)
            np.add.at(acc, src_i, disp[nbr])
            avg = acc / np.maximum(deg, 1)[:, None]
            grow = np.linalg.norm(avg, axis=1) > np.linalg.norm(disp, axis=1)
            disp[grow] = avg[grow]
        need, bad = violations(co + disp)
    return co + disp, first, int(bad.sum())


def relax_move(base, cur, me, iters, link=CLIP_LINK):
    """Smooth the move from base to cur over the mesh (not the shape: the
    garment's own folds stay), taking out zigzags a field or a push leaves
    where two neighbours were sent different ways."""
    if iters <= 0:
        return np.array(cur, dtype=float)
    base = np.asarray(base, dtype=float)
    d = np.asarray(cur, dtype=float) - base
    nbr, starts = _neighbours(me, base, link)
    deg = np.maximum(np.diff(starts), 1).astype(float)
    src_i = np.repeat(np.arange(len(base)), np.diff(starts))
    for _ in range(iters):
        acc = np.zeros_like(d)
        np.add.at(acc, src_i, d[nbr])
        d = 0.5 * d + 0.5 * acc / deg[:, None]
    return base + d


def refit_coords(co, me, field, bvhB, clipping=True):
    """The garment's new world coordinates and a report."""
    rep = {}
    new = relax_move(co, field(co), me, FIELD_RELAX)
    if clipping:
        first = None
        for r in range(max(1, CLIP_ROUNDS)):
            pushed, was, left = resolve_clipping(new, me, bvhB)
            first = was if first is None else first
            new = relax_move(new, pushed, me, CLIP_RELAX) if r < CLIP_ROUNDS - 1 else pushed
        rep.update(clip_in=first, clip_left=left)
    return new, rep


# ---------------------------------------------------------------- garment

_RAYS = [Vector(d).normalized() for d in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0),
                                          (1, 1, 0.2), (-1, -1, -0.2), (1, -1, 0.1))]


def _crossings(bvh, p, d, far=3.0):
    n, o = 0, p.copy()
    for _ in range(64):
        hit, _, _, dist = bvh.ray_cast(o, d, far)
        if hit is None:
            break
        n += 1
        o = hit + d * 1e-5
    return n


def is_inside(p, bvh, reach=0.08):
    """p inside the body: the nearest skin faces away from it, and most
    nearly horizontal rays from it cross the skin an odd number of times.
    The nearest-skin test alone is fooled where the skin folds (a shrink key
    pulling it in, an armpit), the rays alone by the open neck and wrists of a
    body with a separate head and hands, hence both."""
    p = Vector(p)
    loc, nrm, _, _ = bvh.find_nearest(p, reach)
    if loc is None or (p - loc).dot(nrm) >= 0:
        return False
    odd = sum(_crossings(bvh, p, d) % 2 for d in _RAYS)
    return odd * 2 > len(_RAYS)


def inside_count(pts, bvh, reach=0.08):
    return sum(1 for p in pts if is_inside(p, bvh, reach))


def refit_object(context, g, field, bvhB, coll=None, name=None, clipping=True):
    """A new object: garment g carried through field onto body B, as a plain
    mesh in world space (no shape keys, no armature). Its materials, UVs and
    vertex groups are kept. Returns (object, report)."""
    co = world_coords(context, g)
    t = time.perf_counter()
    new = field(co)
    rep = {"verts": len(co), "field_s": time.perf_counter() - t, "inside_mapped": inside_count(new, bvhB)}
    me = g.data.copy()
    ob = bpy.data.objects.new(name or (g.name + "_refit"), me)
    (coll or context.scene.collection).objects.link(ob)
    if me.shape_keys:
        ob.shape_key_clear()
    for vg in g.vertex_groups:               # the data copy keeps the weights by index
        if ob.vertex_groups.get(vg.name) is None:
            ob.vertex_groups.new(name=vg.name)
    t = time.perf_counter()
    new, r2 = refit_coords(co, me, field, bvhB, clipping)
    rep.update(r2, clip_s=time.perf_counter() - t)
    me.vertices.foreach_set("co", new.reshape(-1))
    me.update()
    ob["cd_refit_from"] = g.name
    return ob, rep
