# Marvelous Designer's avatar conversion / re-drape: a garment already sewn on
# one avatar moved onto another and settled there, without placing and
# sewing it again. Every cloth point is written in body coordinates on the
# old avatar - height between landmarks, angle round the body (or round the
# leg / arm it hangs on), distance off the skin - and put back at the same
# coordinates on the new one; then a short simulation settles it.
import json
import math
import bpy
import numpy as np
from bpy.types import Operator
from mathutils import Vector

LANDMARKS = ("knee", "crotch", "hip", "waist", "chest", "shoulder", "neck")
MIN_OFF = 0.004          # never start inside the new skin
SETTLE_FRAMES = 160


def _keep_off(off):
    """Distance off the new skin: at least MIN_OFF, but rising with the old
    distance everywhere (a plain max() put every layer that was within MIN_OFF
    of the old skin on one surface, crossed through each other: 3000 crossings
    on a lapped Waralee)."""
    k = 300.0
    x = k * off
    soft = (x if x > 30 else math.log1p(math.exp(x))) / k
    return MIN_OFF + soft


def _levels(m):
    from . import avatar
    zs = [m["zmin"]] + [avatar.z_of(m, n) for n in LANDMARKS] + [m["zmin"] + m["height"]]
    out = [zs[0]]
    for z in zs[1:]:
        out.append(max(z, out[-1] + 1e-3))       # strictly rising
    return np.array(out)


class BodyMap:
    """Old avatar -> new avatar, point by point."""

    def __init__(self, context, m_old, m_new):
        from . import avatar, build
        self.av, self.build = avatar, build
        self.mo, self.mn = m_old, m_new
        self.zo, self.zn = _levels(m_old), _levels(m_new)
        self.fwd, self.side = avatar.basis(context.scene.cd.facing)
        self.chains = {}

    # -- the trunk: height, angle round the body, distance off the skin
    def z_map(self, z):
        return float(np.interp(z, self.zo, self.zn, left=None, right=None)) if self.zo[0] <= z <= self.zo[-1] \
            else (self.zn[0] + (z - self.zo[0]) if z < self.zo[0] else self.zn[-1] + (z - self.zo[-1]))

    def trunk(self, p):
        av = self.av
        c = av.center_at(self.mo, p.z)
        v = Vector((p.x - c.x, p.y - c.y, 0.0))
        th = math.atan2(v.dot(self.side), v.dot(self.fwd))
        off = v.length - av.radius_at(self.mo, p.z, th)
        z2 = self.z_map(p.z)
        c2 = av.center_at(self.mn, z2)
        r2 = av.radius_at(self.mn, z2, th) + _keep_off(off)
        d = self.build._dir(self.fwd, self.side, th)
        return Vector((c2.x, c2.y, z2)) + d * r2

    # -- a limb: along the bone chain, angle round it, distance off it
    def _chain(self, m, anchor):
        key = (id(m), anchor)
        if key not in self.chains:
            ch = self.build.LimbChain(m, self.build.LIMB_ANCHORS[anchor])
            ts = np.linspace(0.0, 1.0, 81)
            smp = [ch.sample(float(t)) for t in ts]
            root = Vector(ch.segs[0]["p0"]) if ch.valid() else Vector()
            c = self.av.center_at(m, root.z)
            out = Vector((root.x - c.x, root.y - c.y, 0.0))
            out = out.normalized() if out.length > 1e-6 else self.side.copy()
            self.chains[key] = (ch, ts, smp, out)
        return self.chains[key]

    def _frame(self, ax, out):
        u = out - ax * out.dot(ax)
        if u.length < 1e-6:
            u = self.side - ax * self.side.dot(ax)
        u.normalize()
        v = ax.cross(u)
        if v.dot(self.fwd) > 0.0:
            v = -v
        return u, v

    def limb(self, p, anchor):
        cho, ts, smp, out_o = self._chain(self.mo, anchor)
        chn, _, smpn, out_n = self._chain(self.mn, anchor)
        if not (cho.valid() and chn.valid()):
            return self.trunk(p)
        k = min(range(len(smp)), key=lambda i: (p - smp[i][0]).length)
        pos, r, ax = smp[k]
        w = p - pos
        along = w.dot(ax)
        perp = w - ax * along
        u, v = self._frame(ax, out_o)
        phi = math.atan2(perp.dot(v), perp.dot(u))
        off = perp.length - r
        pos2, r2, ax2 = smpn[k]
        u2, v2 = self._frame(ax2, out_n)
        scale = chn.total / max(cho.total, 1e-6)
        return pos2 + ax2 * (along * scale) + (u2 * math.cos(phi) + v2 * math.sin(phi)) * (r2 + _keep_off(off))

    def point(self, p, anchor):
        from . import build
        if anchor in build.LIMB_ANCHORS:
            cho = self._chain(self.mo, anchor)[0]
            if cho.valid():
                if not anchor.startswith("LEG"):
                    return self.limb(p, anchor)    # a sleeve cap goes with its arm
                # a trouser leg: on the leg below the hip joint, on the trunk
                # above it, blended across (a hard switch tore and crossed the
                # cloth at crotch height)
                root = Vector(cho.segs[0]["p0"])
                lo, hi = root.z - 0.10, root.z + 0.04
                if p.z <= lo:
                    return self.limb(p, anchor)
                if p.z >= hi:
                    return self.trunk(p)
                t = (p.z - lo) / (hi - lo)
                t = t * t * (3.0 - 2.0 * t)
                return self.limb(p, anchor).lerp(self.trunk(p), t)
        return self.trunk(p)


def crossings(q, tris):
    """How many triangle pairs of the cloth pass through each other (not
    sharing a point)."""
    from mathutils.bvhtree import BVHTree
    verts = [tuple(p) for p in np.asarray(q, dtype=np.float64).tolist()]
    T = np.asarray(tris, dtype=np.int64).reshape(-1, 3)
    t = BVHTree.FromPolygons(verts, T.tolist(), all_triangles=True)
    n = 0
    for a, b in t.overlap(t):
        if a < b and not (set(T[a].tolist()) & set(T[b].tolist())):
            n += 1
    return n


def vertex_anchors(context, g):
    """Each garment vertex's piece anchor."""
    from . import newton_live as NL
    n = len(g.data.vertices)
    anc = np.array(["TORSO_FRONT"] * n, dtype=object)
    pieces = {}
    for name, idx in NL.piece_index_map(context, g).items():
        ob = bpy.data.objects.get(name)
        if ob is not None:
            anc[np.asarray(idx, dtype=np.int64)] = ob.cd.anchor
            pieces[name] = ob.cd.anchor
    return anc, pieces


def map_garment(context, g, bm):
    """New world positions of g's points, its pins and its body tacks."""
    from . import newton_live as NL, pins as P
    q = NL._mesh_world(g, g.data)
    anc, pieces = vertex_anchors(context, g)
    q2 = np.array([tuple(bm.point(Vector(p), a)) for p, a in zip(q.tolist(), anc)], dtype=np.float64)
    # the two sides of a seam were mapped each by its own limb (a crotch seam:
    # one leg each) and came apart ~1 cm; joined again at their middle, as
    # sewn, since self-collision (on from the start for lapped garments)
    # holds back points that have to travel to close a seam
    try:
        pr = np.asarray(NL.garment_arrays(g)[3], dtype=np.int64).reshape(-1, 2)
        if len(pr):
            for _ in range(3):           # a point stitched to two others
                mid = (q2[pr[:, 0]] + q2[pr[:, 1]]) * 0.5
                q2[pr[:, 0]] = mid
                q2[pr[:, 1]] = mid
    except Exception as e:
        print("[clothing_design] re-drape: seams not joined:", e)
    ps = P.pins_of(g)
    for p in ps:
        a = anc[p[0]] if 0 <= p[0] < len(anc) else "TORSO_FRONT"
        p[1:4] = [round(x, 5) for x in bm.point(Vector(p[1:4]), a)]
    tk = json.loads(g.get(NL.TACK_KEY, "[]"))
    for t in tk:
        if t[2] == "BODY" and isinstance(t[3], list):
            a = pieces.get(t[0], "TORSO_FRONT")
            t[3] = [round(x, 5) for x in bm.point(Vector(t[3]), a)]
    return q2, ps, tk


class CD_OT_redrape(Operator):
    bl_idname = "cd.redrape"
    bl_label = "Re-drape on Avatar"
    bl_description = ("Marvelous Designer's avatar conversion: move the sewn garments from the current avatar "
                      "onto the selected one (the active mesh) and settle them there, without placing and "
                      "sewing them again. The pattern stays the same size: for a fit, change it after")
    bl_options = {'REGISTER', 'UNDO'}

    settle: bpy.props.IntProperty(name="Settle Frames", default=SETTLE_FRAMES, min=20, max=1000)
    method: bpy.props.EnumProperty(
        name="Method", default='AUTO',
        items=[('AUTO', "Auto", "Move the draped garment over; if that crosses its layers, lay it out and "
                                "sew it again on the new avatar"),
               ('MOVE', "Move Over", "Carry the draped shape over point by point and settle it (fast)"),
               ('RESEW', "Sew Again", "Lay the pieces out on the new avatar and sew them again (sure)")])

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        scn = context.scene
        return (ob is not None and ob.type == 'MESH' and scn.cd.avatar is not None and ob is not scn.cd.avatar
                and not ob.cd.is_garment and not ob.cd.is_pattern)

    def execute(self, context):
        from . import avatar, newton_live as NL, pins as P, build
        scn = context.scene
        old, new = scn.cd.avatar, context.active_object
        gs = sorted([o for o in scn.objects if o.cd.is_garment and o.type == 'MESH' and len(o.data.vertices)],
                    key=lambda o: (o.cd.layer, o.name))
        if not gs:
            self.report({'ERROR'}, "No sewn garment to move")
            return {'CANCELLED'}
        for g in gs:
            m = g.modifiers.get("CD_AnimCache")
            if m is not None:
                g.modifiers.remove(m)
        m_old = avatar.measure(context, old, force=True)
        if m_old is None:
            self.report({'ERROR'}, "The current avatar could not be measured")
            return {'CANCELLED'}
        # the new avatar: Set Avatar on it (it measures it and lowers its arms
        # for sewing, as the old one was)
        for o in context.selected_objects:
            o.select_set(False)
        new.select_set(True)
        context.view_layer.objects.active = new
        r = bpy.ops.cd.set_avatar()
        if 'FINISHED' not in r or scn.cd.avatar is not new:
            self.report({'ERROR'}, "Set Avatar failed on %s" % new.name)
            return {'CANCELLED'}
        m_new = avatar.measure(context, new, force=True)
        bm = BodyMap(context, m_old, m_new)
        mapped = {}
        for g in gs:
            x0 = crossings(NL._mesh_world(g, g.data), NL.garment_arrays(g)[2])
            mapped[g.name] = map_garment(context, g, bm) + (x0,)
        old.hide_set(True)
        old.hide_render = True
        msgs = []
        for g in gs:
            q2, ps, tk, _ = mapped[g.name]
            P.set_pins(g, ps)
            if tk:
                g[NL.TACK_KEY] = json.dumps(tk)
            # a known design's waist is laid again round the new body by the
            # fabric's length (mapped tacks are hard pins: on a bigger waist
            # they spread wider than the cloth between them and tore the
            # Waralee's crotch seam open)
            from . import fs_designs
            if fs_designs.is_waralee(g):
                fs_designs.waralee_waist_tacks(context, g, m=m_new)
            # Mapped point by point, close layers (a lapped Waralee) can come
            # out crossed, which no simulation untangles. Then the pieces are
            # laid out again on the new avatar - OpenSew's layout is made not
            # to cross - and sewn again: same pattern, seams, pins and waist.
            tris = NL.garment_arrays(g)[2]
            x0, x1 = mapped[g.name][3], crossings(q2, tris)
            resew = self.method == 'RESEW' or (self.method == 'AUTO' and x1 > x0 * 1.3 + 150)
            if resew:
                NL.prepare(context, g, keep_sewn=False)
                eng = NL.make_engine(context, g)
                eng.run(eng.P["sew_frames"] + self.settle)
                how = "laid out and sewn again"
            else:
                NL.write_back(g, q2.astype(np.float32))
                NL.prepare(context, g, keep_sewn=True)
                # the garment comes over already sewn and untangled: self-
                # collision only once the seams are closed again (on from the
                # first frame it held the crotch seam ~1 cm open)
                eng = NL.make_engine(context, g, start=q2.astype(np.float32), sew_frames=30,
                                     extra={"self_during_sew": False})
                eng.run(eng.P["sew_frames"] + self.settle)
                how = "moved over"
            print("[clothing_design] re-drape %s: crossings %d -> %d mapped, %s" % (g.name, x0, x1, how))
            q = eng.positions()
            if not eng.healthy(q):
                msgs.append("%s: the solver blew up; left where it was mapped" % g.cd.garment)
                continue
            n_open, gap = NL.finish(g, eng)
            msgs.append("%s %s%s" % (g.cd.garment, how, ", %d stitches open" % n_open if n_open else ""))
        self.report({'INFO'}, "Re-draped on %s: %s" % (new.name, "; ".join(msgs)))
        return {'FINISHED'}


CLASSES = (CD_OT_redrape,)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
