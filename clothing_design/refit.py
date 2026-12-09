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
LAYER_CLEARANCE = 0.002                   # an outer garment kept this far off the one under it
HANDS = True                              # control points bone by bone on hands and fingers
FEET = True                               # feet: True rings ankle -> ball -> toes, "axis" only along the foot (a heel key matched them), "auto" rings unless the foot changes size a lot, False none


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


HAND_SHELLS = (0.0, 0.004, 0.012)
FOOT_SHELLS = (0.0, 0.008, 0.025)
_FINGERS = ("thumb", "index", "middle", "ring", "pinky")


def _chain(pb, n=3):
    """A finger: its root bone and the bones that carry on from it."""
    out = [pb]
    while len(out) < n:
        kids = [c for c in out[-1].children if not any(w in c.name.lower() for w in ("twist", "end", "nub", "tip"))]
        if not kids:
            break
        out.append(kids[0])
    return out


def _bone_frame(arm, pb):
    M = arm.matrix_world @ pb.matrix
    R = M.to_3x3()
    head = M.translation.copy()
    tail = M @ Vector((0, pb.length, 0))
    return head, tail, (R @ Vector((1, 0, 0))).normalized(), (R @ Vector((0, 0, 1))).normalized()


def _up_frame(axis):
    x = Vector(axis).normalized()
    up = Vector((0, 0, 1)) if abs(x.z) < 0.9 else Vector((0, -1, 0))
    u = (up - x * up.dot(x)).normalized()
    return u, x.cross(u).normalized()


def _foot_axis(arm, hm, s, bvh):
    """(ankle, ball, tip of the toes) on the skin, or None. Two pieces: a heel
    shape key bends the toes down at the ball (Hanka's HighHeel), and one
    straight axis left them under the sole of the stocking and shoe."""
    from mathutils import Vector as V
    pb = hm["foot" + s]
    head, tail, _, _ = _bone_frame(arm, pb)
    toe = hm.get("toe" + s)
    ball = _bone_frame(arm, toe)[0] if toe is not None else tail
    end = _bone_frame(arm, toe)[1] if toe is not None else tail
    fwd = V((end.x - head.x, end.y - head.y, 0.0))
    if fwd.length < 1e-4:
        return None
    fwd.normalize()
    hit = bvh.ray_cast(head, V((0, 0, -1)), 1.0)
    if hit[0] is None:
        return None
    ground = hit[0].z
    if not is_inside(ball, bvh):
        # the joint off the skin: the ball halfway up the foot, below the bone
        b = bvh.ray_cast(V((ball.x, ball.y, head.z)), V((0, 0, -1)), 1.0)[0]
        if b is None:
            return None
        g2 = bvh.ray_cast(V((ball.x, ball.y, b.z - 0.002)), V((0, 0, -1)), 0.3)[0]
        ball = V((ball.x, ball.y, (b.z + g2.z) / 2 if g2 is not None else b.z - 0.015))
        if not is_inside(ball, bvh):
            return None
    # the toes: rays from in front, back along the foot, over the width of
    # the foot and from the ground to above the ball; the middle of the front
    # most hits is the tip, wherever the toes bend
    # (the sole under the ball: with a heel key the heel is off the ground,
    # above the ball)
    under = bvh.ray_cast(ball, V((0, 0, -1)), 0.3)[0]
    lo = min(ground, under.z) if under is not None else min(ground, ball.z - 0.02)
    side = V((-fwd.y, fwd.x, 0.0))
    hits = []
    for i in range(-4, 5):
        for j in range(0, 9):
            o = ball + side * (0.01 * i) + fwd * 0.3
            o.z = lo + 0.003 + (ball.z + 0.03 - lo) * j / 8
            h = bvh.ray_cast(o, -fwd, 0.6)[0]
            if h is not None and (h - ball).dot(fwd) > 0:
                hits.append(h)
    if not hits:
        return None
    front = max((h - ball).dot(fwd) for h in hits)
    near = [h for h in hits if (h - ball).dot(fwd) > front - 0.015]
    tip = sum(near, V()) / len(near)
    return head, ball, ball.lerp(tip, 0.85)


FOOT_CHANGE = 1.6       # "auto": a foot measure (length, height, width) this many times
                        # bigger or smaller leaves the rings for the axis



def _foot_shape(f, bvh):
    """(length, height at the ball, width at the ball) of a foot axis, cm."""
    from mathutils import Vector as V
    ankle, ball, tip = f
    fwd = V((tip.x - ankle.x, tip.y - ankle.y, 0.0))
    L = fwd.length
    fwd.normalize()
    side = V((-fwd.y, fwd.x, 0.0))
    up = bvh.ray_cast(ball, V((0, 0, 1)), 0.3)[0]
    dn = bvh.ray_cast(ball, V((0, 0, -1)), 0.3)[0]
    l, r = bvh.ray_cast(ball, side, 0.3)[0], bvh.ray_cast(ball, -side, 0.3)[0]
    H = (up.z - dn.z) if up is not None and dn is not None else 0
    W = (l - r).length if l is not None and r is not None else 0
    return tuple(round(100 * x, 1) for x in (L, H, W))


def _foot_line(pr, s, fa, fb, bvhA, bvhB):
    """Points along ankle -> ball -> toes: the middle, and straight up and down
    to the skin (instep and sole) with the foot's shells outside."""
    from mathutils import Vector as V
    n = 0
    for (a0, a1), (b0, b1), ts, part in (((fa[0], fa[1]), (fb[0], fb[1]), (0.4, 0.7, 1.0), "foot" + s),
                                         ((fa[1], fa[2]), (fb[1], fb[2]), (0.35, 0.7, 1.0), "toes" + s)):
        for t in ts:
            ca, cb = a0.lerp(a1, t), b0.lerp(b1, t)
            if not (is_inside(ca, bvhA) and is_inside(cb, bvhB)):
                continue
            pr.next_ring()
            pr.add(ca, cb, part, -1.0)
            for d in (V((0, 0, 1)), V((0, 0, -1))):
                ha, hb = bvhA.ray_cast(ca, d, 0.1)[0], bvhB.ray_cast(cb, d, 0.1)[0]
                if ha is None or hb is None:
                    continue
                pr.next_ring()
                for sh in FOOT_SHELLS:
                    pr.add(ha + d * sh, hb + d * sh, part, sh)
            n += 1
    return n


def pair_hands(pr, armA, armB, bvhA, bvhB):
    """Hands and fingers: rings round each bone of the hand and every finger,
    bone to bone, sized from the real skin (the arm's rings stop at the wrist
    and a forearm stretched over the hand misses the fingers)."""
    from . import rig
    hA, hB = rig.humanoid_map(armA), rig.humanoid_map(armB)
    n = 0
    for s in (".l", ".r"):
        segs = []
        if "hand" + s in hA and "hand" + s in hB:
            segs.append(("hand" + s, hA["hand" + s], hB["hand" + s], (0.15, 0.4, 0.65, 0.9)))
        for fn in _FINGERS:
            ka = "finger_" + fn + s
            if ka in hA and ka in hB:
                for i, (pa, pb) in enumerate(zip(_chain(hA[ka]), _chain(hB[ka]))):
                    segs.append(("%s%d%s" % (fn, i, s), pa, pb, (0.2, 0.5, 0.8)))
        # feet: the shin's rings stop at the ankle, the toes poked through
        # boots. The axis runs from the ankle to the tip of the foot found on
        # the skin: toe bones point anywhere (Hanka's into the floor)
        if FEET and "foot" + s in hA and "foot" + s in hB:
            fa, fb = _foot_axis(armA, hA, s, bvhA), _foot_axis(armB, hB, s, bvhB)
            mode = FEET
            if fa and fb and FEET == "auto":
                # a much bigger or smaller foot (Manuka's shoes on The Beast,
                # length x2, height x3): rings bent the shoe lumpy round the
                # new shape and the toes came out; the axis keeps it smooth
                sa, sb = _foot_shape(fa, bvhA), _foot_shape(fb, bvhB)
                k = max(max(b, 0.1) / max(a, 0.1) for a, b in zip(sa, sb))
                k = max(k, max(max(a, 0.1) / max(b, 0.1) for a, b in zip(sa, sb)))
                mode = "axis" if k > FOOT_CHANGE else True
                print("[refit] foot%s %s -> %s cm (x%.1f): %s" % (s, sa, sb, k, "axis" if mode == "axis" else "rings"))
            if fa and fb and mode == "axis":
                # only the length of the foot and its sole and instep: a whole
                # ring round feet of different shapes bent the shoe flat
                n += _foot_line(pr, s, fa, fb, bvhA, bvhB)
            elif fa and fb:
                segs.append(("foot" + s, (fa[0], fa[1]), (fb[0], fb[1]), (0.15, 0.35, 0.55, 0.75, 0.95)))
                segs.append(("toes" + s, (fa[1], fa[2]), (fb[1], fb[2]), (0.25, 0.5, 0.75, 1.0)))
        for part, pa, pb, ts in segs:
            shells = FOOT_SHELLS if part.startswith(("foot", "toes")) else HAND_SHELLS
            if isinstance(pa, tuple):
                (a0, a1), (b0, b1) = pa, pb
            else:
                a0, a1, _, _ = _bone_frame(armA, pa)
                b0, b1, _, _ = _bone_frame(armB, pb)
            # the angle round the bone from world up, not from the bone's roll,
            # which differs between rigs
            ax, az = _up_frame(a1 - a0)
            bx, bz = _up_frame(b1 - b0)
            for t in ts:
                ca, cb = a0.lerp(a1, t), b0.lerp(b1, t)
                # a leaf bone's tail is wherever the rigger left it (toes
                # running past the foot): only points inside both bodies
                if not (is_inside(ca, bvhA) and is_inside(cb, bvhB)):
                    continue
                la, lb = bvhA.find_nearest(ca, 0.08), bvhB.find_nearest(cb, 0.08)
                if la[0] is None or lb[0] is None:
                    continue
                ra, rb = la[3], lb[3]
                pr.next_ring()
                pr.add(ca, cb, part, -1.0)
                for k in range(8):
                    th = 2 * math.pi * k / 8
                    da = ax * math.cos(th) + az * math.sin(th)
                    db = bx * math.cos(th) + bz * math.sin(th)
                    pr.next_ring()
                    for d in shells:
                        pr.add(ca + da * (ra + d), cb + db * (rb + d), part, d)
                n += 1
    return n


def pair_bodies(mA, mB, torso_shells=TORSO_SHELLS, limb_shells=LIMB_SHELLS, hands=None):
    """Control point pairs. hands: (armature A, armature B, bvhA, bvhB) to
    add the hands and fingers bone by bone."""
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
        ext = 1.3 if name.startswith("farm") and not hands else 1.0     # past the wrist: the hand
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
    if hands:
        pair_hands(pr, *hands)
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


# ---------------------------------------------------------------- feet

HEEL_WORDS = ("heel", "footup", "foot_up", "tiptoe")


def foot_lift(context, body, m):
    """How far the heel stands above the ball of the foot, over the foot's
    length (0: flat; a heeled shoe's foot 0.3 or more), left foot."""
    if "calf_l" not in m["limbs"]:
        return None
    f, s = avatar.basis(m["_facing"])
    ank = Vector(m["limbs"]["calf_l"]["p1"])
    co = world_coords(context, body)
    c = np.array(avatar.center_at(m, ank.z))
    side = np.array(s)
    rel = co - np.array(ank)
    pts = co[(co[:, 2] < ank.z + 0.01) & (np.linalg.norm(rel[:, :2], axis=1) < 0.25)
             & (((co - c) @ side) * float((np.array(ank) - c) @ side) > 0)]
    if len(pts) < 20:
        return None
    fw = (pts - np.array(ank)) @ np.array(f)
    lo, hi = fw.min(), fw.max()
    if hi - lo < 0.03:
        return None
    heel = pts[fw <= 0][:, 2]
    ball = pts[fw >= 0.4 * hi][:, 2]
    if not len(heel) or not len(ball):
        return None
    return float((heel.min() - ball.min()) / (hi - lo))


def match_heels(context, body_a, body_b, hide_a=(), hide_b=(), log=print):
    """Set body B's heel shape key (HighHeel, Foot_heel...) to the value that
    lifts its heel most like body A's, so shoes made for one fit the other.
    Returns ({key: value}, lift A, lift B)."""
    mA = measure(context, body_a, hide_b)
    la = foot_lift(context, body_a, mA)
    sk = body_b.data.shape_keys
    keys = [kb for kb in (sk.key_blocks[1:] if sk else [])
            if any(w in kb.name.lower().replace(" ", "") for w in HEEL_WORDS)]
    if la is None or not keys:
        return {}, la, None
    mB = measure(context, body_b, hide_a)
    old = {kb.name: kb.value for kb in keys}

    def lift_with(kb, v):
        for k in keys:
            k.value = 0.0
        if kb is not None:
            kb.value = v
        context.view_layer.update()
        return foot_lift(context, body_b, mB)

    base = lift_with(None, 0.0)
    best = (abs(base - la) if base is not None else 9, None, 0.0, base)
    for kb in keys:
        for v in (0.25, 0.5, 0.75, 1.0):
            l = lift_with(kb, v)
            if l is not None and abs(l - la) < best[0] - 0.02:
                best = (abs(l - la), kb, v, l)
    for k in keys:
        k.value = 0.0
    if best[1] is None:
        for k in keys:
            k.value = old[k.name] if base is None else 0.0
        context.view_layer.update()
        log("heels: %s lifts %.2f, %s %.2f: left flat" % (body_a.name, la, body_b.name, base if base is not None else -1))
        return {}, la, base
    best[1].value = best[2]
    context.view_layer.update()
    log("heels: %s lifts %.2f, %s %.2f -> %s = %.2f lifts %.2f" % (
        body_a.name, la, body_b.name, base, best[1].name, best[2], best[3]))
    return {best[1].name: best[2]}, la, best[3]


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
    bvhA = body_bvh(context, body_parts(body_a, mA))
    bvhB = body_bvh(context, body_parts(body_b, mB))
    arms = [next((md.object for md in b.modifiers if md.type == 'ARMATURE' and md.object), None) for b in (body_a, body_b)]
    hands = (arms[0], arms[1], bvhA, bvhB) if HANDS and all(arms) else None
    (src, dst, part, shell, ring), common = pair_bodies(mA, mB, TORSO_SHELLS, LIMB_SHELLS, hands)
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


def resolve_clipping(co, me, bvh, clearance=CLEARANCE, rings=CLIP_RINGS, iters=12, reach=0.06,
                     under=(), under_clearance=LAYER_CLEARANCE):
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
            p = Vector(p)
            loc, nrm, _, d = bvh.find_nearest(p, reach)
            if loc is not None:
                s = (p - loc).dot(nrm)
                if s < clearance:
                    need[i] = np.array(nrm) * (clearance - s)
                    bad[i] = True
            # garments underneath: their faces may point either way (double
            # sided, flipped), so "out" is away from the skin under them
            for u in under:
                # u: a BVH, or (BVH, mask, clearance per vertex) to hold only
                # the vertices that lay outside that garment in the original
                ub, um, uc = u if isinstance(u, tuple) else (u, None, None)
                if um is not None and not um[i]:
                    continue
                clr = under_clearance if uc is None else float(uc[i])
                ul, un, _, ud = ub.find_nearest(p, clr * 4 + 0.01)
                if ul is None:
                    continue
                bl, bn, _, _ = bvh.find_nearest(ul, 0.3)
                out = (ul - bl) if bl is not None else un
                if out.length < 1e-6:
                    out = bn if bl is not None else un
                out = out.normalized()
                if un.dot(out) < 0:
                    un = -un
                s = (p - ul).dot(un)
                if s < clr:
                    push = np.array(un) * (clr - s)
                    if np.dot(push, push) > np.dot(need[i], need[i]):
                        need[i] = push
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


def refit_coords(co, me, field, bvhB, clipping=True, under=()):
    """The garment's new world coordinates and a report. under: BVHs of the
    garments already refitted that this one lies over."""
    rep = {}
    new = relax_move(co, field(co), me, FIELD_RELAX)
    if clipping:
        first = None
        for r in range(max(1, CLIP_ROUNDS)):
            pushed, was, left = resolve_clipping(new, me, bvhB, under=under)
            first = was if first is None else first
            new = relax_move(new, pushed, me, CLIP_RELAX) if r < CLIP_ROUNDS - 1 else pushed
        rep.update(clip_in=first, clip_left=left)
    return new, rep


def layer_sides(co, under_bvh, body_bvh, reach=0.03):
    """For each point: its distance outside the garment surface under_bvh
    (negative: under it), nan where that garment is not within reach. "Out"
    is away from the skin under the garment, whatever way its faces point."""
    out = np.full(len(co), np.nan)
    for i, p in enumerate(co):
        p = Vector(p)
        ul, un, _, _ = under_bvh.find_nearest(p, reach)
        if ul is None:
            continue
        bl, bn, _, _ = body_bvh.find_nearest(ul, 0.3)
        o = (ul - bl) if bl is not None else un
        if o.length < 1e-6:
            o = bn if bl is not None else un
        if un.dot(o) < 0:
            un = -un
        out[i] = (p - ul).dot(un)
    return out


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


def key_coords(g):
    """{shape key name: (#v x 3) world coordinates of that key alone}, the
    garment at rest (its armature not posed)."""
    out = {}
    sk = g.data.shape_keys
    if not sk:
        return out
    mw = np.array(g.matrix_world)
    for kb in sk.key_blocks:
        c = np.empty(len(kb.data) * 3)
        kb.data.foreach_get("co", c)
        out[kb.name] = c.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]
    return out


def refit_object(context, g, field, bvhB, coll=None, name=None, clipping=True, under=(), keep_keys=True):
    """A new object: garment g carried through field onto body B, as a mesh
    in world space (no armature). Its materials, UVs, vertex groups and shape
    keys are kept: each key is the move the field gives the key's shape,
    added to the refitted basis. under: BVHs of garments it lies over.
    Returns (object, report)."""
    keys = key_coords(g) if keep_keys else {}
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
    new, r2 = refit_coords(co, me, field, bvhB, clipping, under)
    rep.update(r2, clip_s=time.perf_counter() - t)
    me.vertices.foreach_set("co", new.reshape(-1))
    me.update()
    if len(keys) > 1:
        ref = g.data.shape_keys.reference_key.name
        base_w = keys[ref]
        mapped = field(base_w)
        # new is the garment as shown, its active keys mixed in: the basis
        # is that less what the active keys add, carried through the field
        shown = np.abs(co - base_w).max() > 1e-6
        if shown:
            new = new + mapped - field(co)
            me.vertices.foreach_set("co", new.reshape(-1))
            me.update()
        ob.shape_key_add(name=ref, from_mix=False)
        for kn, kc in keys.items():
            if kn == ref:
                continue
            d = np.linalg.norm(kc - base_w, axis=1) > 1e-7
            kco = new.copy()
            if d.any():
                kco[d] = new[d] + field(kc[d]) - mapped[d]
            kb = ob.shape_key_add(name=kn, from_mix=False)
            kb.data.foreach_set("co", kco.reshape(-1))
            src_kb = g.data.shape_keys.key_blocks[kn]
            kb.value, kb.slider_min, kb.slider_max = src_kb.value, src_kb.slider_min, src_kb.slider_max
            kb.vertex_group, kb.interpolation = src_kb.vertex_group, src_kb.interpolation
        rep["shape_keys"] = len(keys) - 1
    ob["cd_refit_from"] = g.name
    return ob, rep
