# Marvelous Designer's pleats on any piece (Pleats + Pleat Sewing + folding
# them into place before the simulation).
#
# A knife pleat takes 2d of cloth: three lines a depth d apart, P (where the
# pleat is placed), I (the inner fold) and F (the outer fold). F is brought
# onto P, the cloth between them tucked under in a Z: P..I underneath, I..F
# folded back over it, and everything past F laid on top. So F and I are
# fold lines (F outward, I inward) and F is stitched to P down from the top
# for the pleat's stitch length. A box pleat is two knife pleats turned away
# from each other. The piece is placed in 3D already folded (the layers a
# few mm apart), so the simulation starts from the pleats and holds them.
import json
import math
import bpy
from bpy.types import Operator
from mathutils import Vector

PLEAT_KEY = "cd_pleat_lines"       # piece: [{"P": line, "I": line, "F": line, "dir": +1|-1, "stitch": m}]
LAYER_GAP = 0.004
PLEAT_KE = 1.5e4                 # the pleat stitches' thread (a seam's is 2e3)
LINE_FOLD_KEY = "cd_fold_"          # as newton_live.LINE_FOLD_KEY


def pleats_of(ob):
    try:
        return json.loads(ob.get(PLEAT_KEY, "[]"))
    except Exception:
        return []


def has_pleats(ob):
    return bool(pleats_of(ob))


def _edge_point(pts, u):
    """The point at share u of the polyline's length."""
    L = sum((b - a).length for a, b in zip(pts, pts[1:]))
    s, acc = u * L, 0.0
    for a, b in zip(pts, pts[1:]):
        l = (b - a).length
        if acc + l >= s - 1e-12:
            return a.lerp(b, 0.0 if l < 1e-12 else (s - acc) / l)
        acc += l
    return pts[-1].copy()


def _oriented(pts):
    """The edge running towards +x (so share u means the same side on top and hem)."""
    return pts if pts[-1].x >= pts[0].x else list(reversed(pts))


def make_pleats(ob, top, bottom, count, depth, kind='KNIFE', direction=1, start=0.1, end=0.9,
                stitch=0.08, angle=170.0, strength=1.0, spread=True, context=None):
    """Lay out pleats between edges top and bottom of piece ob: internal lines,
    their folds and the pleat records. Returns the number of pleats made."""
    from . import pattern_edit as PE
    outl = dict(PE.outline_of(ob))
    T, B = _oriented(outl[top]), _oriented(outl[bottom])
    LT = sum((b - a).length for a, b in zip(T, T[1:]))
    LB = sum((b - a).length for a, b in zip(B, B[1:]))
    recs = []
    units = []
    if kind == 'BOX':
        # box pleats: a pair per pleat, turned away from each other round a face
        for k in range(count):
            c = start + (end - start) * (k + 0.5) / count
            face = (end - start) / count * 0.5
            units.append((c - face * 0.5, 1))       # left half: cloth to its right folds over
            units.append((c + face * 0.5, -1))
    else:
        for k in range(count):
            units.append((start + (end - start) * (k + 0.5) / count, direction))
    remove_pleats(ob)
    n0 = len(pleats_of(ob))
    plan = []                 # per pleat: (role -> (top point, bottom point)), s
    if spread and context is not None:
        # slash and spread: the piece opened at each pleat by the 2d of cloth
        # the pleat takes, so it finishes as wide as it was cut before
        units.sort()
        locs = [(_edge_point(T, u), _edge_point(B, u)) for u, _ in units]
        N = len(units)

        def xl(j, y):
            t, b = locs[j]
            if abs(t.y - b.y) < 1e-9:
                return t.x
            return t.x + (b.x - t.x) * (y - t.y) / (b.y - t.y)

        def moved(p):
            k = sum(1 for j in range(N) if p.x > xl(j, p.y) + 1e-7)
            return Vector((p.x + 2.0 * depth * k - depth * N, p.y))
        segs = [(nm, [moved(p) for p in pts]) for nm, pts in PE.outline_of(ob)]
        if not PE.remesh_piece(context, ob, segs):
            return 0
        for j, (u, s) in enumerate(units):
            t, b = locs[j]
            roles = {}
            for role, off in (("F", 0.0), ("I", 1.0), ("P", 2.0)):
                # the opened gap runs from the line (shifted by the j gaps
                # before it) 2d to the right; s=+1 puts P at its left end
                o = (2.0 - off) if s > 0 else off
                dx = 2.0 * depth * j - depth * N + depth * o
                roles[role] = (Vector((t.x + dx, t.y)), Vector((b.x + dx, b.y)))
            plan.append((roles, s))
    else:
        for u, s in units:
            roles = {}
            for role, mult in (("F", 0.0), ("I", 1.0), ("P", 2.0)):
                # F at u; I and P a depth and two depths beyond it, against the
                # direction the cloth past F is carried (s=+1: carried to -x)
                ut = u - s * mult * depth / max(LT, 1e-6)
                ub = u - s * mult * depth / max(LB, 1e-6)
                if not (0.0 < ut < 1.0 and 0.0 < ub < 1.0):
                    return 0
                roles[role] = (_edge_point(T, ut), _edge_point(B, ub))
            plan.append((roles, s))
    for j, (roles, s) in enumerate(plan):
        names = {}
        for role in ("F", "I", "P"):
            nm = PE._fresh_name([], ob, "pleat%d%s" % (n0 + j + 1, role.lower()))
            PE.add_line(ob, list(roles[role]), nm)
            names[role] = nm
        ob[LINE_FOLD_KEY + names["F"]] = float(angle)
        ob[LINE_FOLD_KEY + names["I"]] = -float(angle)
        ob[LINE_FOLD_KEY + names["F"] + "_strength"] = float(strength)
        ob[LINE_FOLD_KEY + names["I"] + "_strength"] = float(strength)
        recs.append({"P": names["P"], "I": names["I"], "F": names["F"], "dir": s, "stitch": float(stitch), "top": top})
    ob[PLEAT_KEY] = json.dumps(recs)
    return len(recs)


def remove_pleats(ob):
    from . import pattern_edit as PE
    for r in pleats_of(ob):
        for role in ("P", "I", "F"):
            nm = r.get(role)
            if nm:
                PE.remove_line(ob, nm)
                for k in (LINE_FOLD_KEY + nm, LINE_FOLD_KEY + nm + "_strength"):
                    if k in ob.keys():
                        del ob[k]
    if PLEAT_KEY in ob.keys():
        del ob[PLEAT_KEY]


# ---------------------------------------------------------------- folding into place

def line_pleat_map(ob):
    """f(x, z) -> (x once folded, depth under the outside) for a piece with
    pleat lines, with f.pleat(x, z) the number of pleats left of a point -
    the same interface as build._pleat_map, so placement and the sewing of a
    pleated edge (build.fold_params) work alike."""
    from . import patterns
    recs = pleats_of(ob)
    if not recs:
        return None
    lines = dict(patterns.lines_of(ob))
    rows = []
    for r in recs:
        try:
            rows.append(([lines[r[k]] for k in ("P", "I", "F")], int(r["dir"])))
        except KeyError:
            continue
    if not rows:
        return None

    def x_at(pts, z):
        a, b = pts[0], pts[-1]
        if abs(b.y - a.y) < 1e-9:
            return a.x
        t = min(1.0, max(0.0, (z - a.y) / (b.y - a.y)))
        return a.x + (b.x - a.x) * t

    def at(z):
        return [(x_at(P, z), x_at(I, z), x_at(F, z), s) for (P, I, F), s in rows]

    def f(x, z):
        xs = at(z)
        shift, depth, xo = 0.0, 0.0, x
        n_plus = n_minus = 0.0
        for xp, xi, xf, s in xs:
            d2 = abs(xf - xp)
            if s > 0:
                n_plus += d2
                lo, hi = min(xp, xf), max(xp, xf)
                if x >= hi:
                    shift -= d2
                elif x >= lo:
                    # inside: P..I underneath (2 gaps in), I..F folded back (1 gap)
                    if (x - xp) * (xi - xp) >= 0 and abs(x - xp) <= abs(xi - xp):
                        depth = max(depth, 2 * LAYER_GAP)
                    else:
                        xo = 2 * xi - x
                        depth = max(depth, LAYER_GAP)
                    shift += 0.0
            else:
                n_minus += d2
                lo, hi = min(xp, xf), max(xp, xf)
                if x <= lo:
                    shift += d2
                elif x <= hi:
                    if (x - xp) * (xi - xp) >= 0 and abs(x - xp) <= abs(xi - xp):
                        depth = max(depth, 2 * LAYER_GAP)
                    else:
                        xo = 2 * xi - x
                        depth = max(depth, LAYER_GAP)
        centre = (n_minus - n_plus) * 0.5
        return xo + shift - centre, depth

    def which(x, z):
        return sum(1 for xp, _, _, _ in at(z) if xp <= x)
    f.pleat = which
    return f


def pleat_stitches(context, g):
    """Cloth-cloth stitch pairs (garment indices) holding each pleat's F onto
    its P from the top down for the pleat's stitch length (Pleat Sewing)."""
    import numpy as np
    from . import patterns, build
    from . import newton_live as NL
    pmap = NL.piece_index_map(context, g)
    out = []
    for ob in build.garment_pieces(context, g.cd.garment):
        recs = pleats_of(ob)
        if not recs or ob.name not in pmap:
            continue
        idx = pmap[ob.name]
        lines = dict(patterns.lines_of(ob))
        vs = ob.data.vertices
        for r in recs:
            L = r.get("stitch", 0.0)
            if L <= 0 or r["P"] not in lines or r["F"] not in lines:
                continue
            side = {}
            for role in ("P", "I", "F"):
                if r.get(role) not in lines:
                    continue
                pts = lines[r[role]]
                vv = patterns._line_verts(ob, r[role])
                prm = [patterns._poly_param(pts, Vector((vs[i].co.x, vs[i].co.z)))[0] for i in vv]
                side[role] = [(s, i) for s, i in zip(prm, vv) if s <= L + 1e-6]
            if not side.get("P"):
                continue
            # the outer fold onto the placement line, down the stitch length
            for s, i in side.get("F", []):
                j = min(side["P"], key=lambda t: abs(t[0] - s))[1]
                if i != j:
                    out.append((int(idx[i]), int(idx[j])))
        # and the top edge basted through every layer, as pleats are before a
        # waistband goes on: each hidden point to the outside point over it
        # (only the outer folds held, the layers between splayed open and a
        # skirt's waist grew 7 cm and slid down its hips)
        top = next((r.get("top") for r in recs if r.get("top")), None)
        fmap = line_pleat_map(ob)
        if top and fmap is not None and top in patterns.segment_names(ob):
            chain = patterns.segment_verts(ob, top, True)
            fx = [(fmap(vs[i].co.x, vs[i].co.z), i) for i in chain]
            faces = [(f[0], i) for f, i in fx if f[1] == 0.0]
            if faces:
                fxs = np.array([x for x, _ in faces])
                for (x, dep), i in fx:
                    if dep > 0.0:
                        j = faces[int(np.argmin(np.abs(fxs - x)))][1]
                        if i != j:
                            out.append((int(idx[i]), int(idx[j])))
    return np.array(out, dtype=np.int32).reshape(-1, 2)


# ---------------------------------------------------------------- operator

def _edge_items(self, context):
    from . import patterns
    ob = context.active_object
    if ob is None or not ob.cd.is_pattern:
        return [('NONE', "None", "")]
    return [(n, n, "") for n in patterns.segment_names(ob)] or [('NONE', "None", "")]


class CD_OT_add_pleats(Operator):
    bl_idname = "cd.add_pleats"
    bl_label = "Add Pleats"
    bl_description = ("Marvelous Designer's Pleats on the active piece: knife or box pleats spread between two "
                      "edges (the waist and the hem), with their fold lines, the pleat sewing that holds them "
                      "at the top, and the piece placed already folded")
    bl_options = {'REGISTER', 'UNDO'}

    top: bpy.props.EnumProperty(name="Top Edge", items=_edge_items,
                                description="The edge the pleats hang from (a skirt's waist)")
    bottom: bpy.props.EnumProperty(name="Bottom Edge", items=_edge_items,
                                   description="The opposite edge (the hem)")
    kind: bpy.props.EnumProperty(name="Type", items=[('KNIFE', "Knife", "All folded the same way"),
                                                     ('BOX', "Box", "Pairs folded away from each other")])
    direction: bpy.props.EnumProperty(name="Direction", items=[('RIGHT', "Right", ""), ('LEFT', "Left", "")])
    count: bpy.props.IntProperty(name="Pleats", default=6, min=1, max=40)
    depth: bpy.props.FloatProperty(name="Depth", default=0.025, min=0.005, max=0.2, unit='LENGTH',
                                   description="How deep each pleat folds in (it takes twice this of cloth)")
    start: bpy.props.FloatProperty(name="From", default=0.08, min=0.0, max=1.0, subtype='FACTOR')
    end: bpy.props.FloatProperty(name="To", default=0.92, min=0.0, max=1.0, subtype='FACTOR')
    stitch: bpy.props.FloatProperty(name="Stitched Down", default=0.08, min=0.0, max=1.0, unit='LENGTH',
                                    description="How far from the top each pleat is sewn shut (0: only folded)")
    angle: bpy.props.FloatProperty(name="Fold Angle", default=170.0, min=30.0, max=180.0)
    spread: bpy.props.BoolProperty(name="Add the Cloth for Them", default=True,
                                   description="Open the piece at each pleat by the cloth it takes (slash and "
                                               "spread), so it finishes as wide as it is now")

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return ob is not None and ob.cd.is_pattern

    def invoke(self, context, event):
        from . import pattern_edit as PE
        ob = context.active_object
        outl = PE.outline_of(ob)
        # a guess: the highest edge is the top, the lowest the hem
        mid = lambda pts: sum(p.y for p in pts) / len(pts)
        span = lambda pts: abs(pts[-1].x - pts[0].x)
        wide = [n for n, pts in outl if span(pts) > 0.3 * max(span(p) for _, p in outl)]
        if len(wide) >= 2:
            self.top = max(wide, key=lambda n: mid(dict(outl)[n]))
            self.bottom = min(wide, key=lambda n: mid(dict(outl)[n]))
        return context.window_manager.invoke_props_dialog(self, width=320)

    def execute(self, context):
        from . import build
        ob = context.active_object
        if self.top == self.bottom or 'NONE' in (self.top, self.bottom):
            self.report({'ERROR'}, "Pick two different edges")
            return {'CANCELLED'}
        n = make_pleats(ob, self.top, self.bottom, self.count, self.depth, self.kind,
                        1 if self.direction == 'RIGHT' else -1, min(self.start, self.end),
                        max(self.start, self.end), self.stitch, self.angle, spread=self.spread, context=context)
        if not n:
            self.report({'ERROR'}, "Those pleats do not fit between the edges: fewer, shallower, or a wider range")
            return {'CANCELLED'}
        g = build.garment_object(context, ob.cd.garment, create=False)
        if g is None or not build.is_locked(g):
            build.sync_garment(context, None, ob.cd.garment)
        self.report({'INFO'}, "%d %s pleat%s on %s (%.0f cm deep): %s"
                    % (self.count, self.kind.lower(), "" if self.count == 1 else "s", ob.name, self.depth * 100,
                       "cut %.0f cm wider to finish the same" % (2 * self.depth * n * 100) if self.spread else "it now finishes %.0f cm narrower" % (2 * self.depth * n * 100)))
        return {'FINISHED'}


class CD_OT_remove_pleats(Operator):
    bl_idname = "cd.remove_pleats"
    bl_label = "Remove Pleats"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return ob is not None and ob.cd.is_pattern and has_pleats(ob)

    def execute(self, context):
        from . import build
        ob = context.active_object
        remove_pleats(ob)
        g = build.garment_object(context, ob.cd.garment, create=False)
        if g is None or not build.is_locked(g):
            build.sync_garment(context, None, ob.cd.garment)
        return {'FINISHED'}


def prefold_tacks(context, g, spacing=0.03):
    """Tacks holding a line folded into place flat over (|angle| >= 120, a
    cuff, a turned-down collar): every `spacing` along the line, the flap's
    far point sewn to the point of the piece it lies on once folded (its
    mirror across the line), as a cuff is tacked. The fold alone, at any
    strength, let a trouser cuff drop back down."""
    import numpy as np
    from mathutils.kdtree import KDTree
    from . import build
    from . import newton_live as NL
    pmap = NL.piece_index_map(context, g)
    out = []
    for ob in build.garment_pieces(context, g.cd.garment):
        if ob.name not in pmap:
            continue
        folds = [f for f in build.prefolds_of(ob) if abs(f[1]) >= 120.0]
        if not folds:
            continue
        idx = pmap[ob.name]
        vs = ob.data.vertices
        P = np.array([(v.co.x, v.co.z) for v in vs])
        kd = KDTree(len(vs))
        for i, p in enumerate(P):
            kd.insert((p[0], p[1], 0.0), i)
        kd.balance()
        for pts, ang, sd in folds:
            a2 = np.array([pts[0].x, pts[0].y]); b2 = np.array([pts[-1].x, pts[-1].y])
            d = b2 - a2
            L = float(np.linalg.norm(d))
            if L < 1e-6:
                continue
            t = d / L
            nrm = np.array([-t[1], t[0]]) * sd
            rel = P - a2
            dist = rel @ nrm                      # >0: on the folding side
            along = rel @ t
            flap = np.nonzero((dist > 0.005) & (along > 0.0) & (along < L))[0]
            if not len(flap):
                continue
            # one tack per stretch of the line: the flap's farthest point there
            best = {}
            for i in flap:
                k = int(along[i] // spacing)
                if k not in best or dist[i] > dist[best[k]]:
                    best[k] = i
            for k, i in best.items():
                mirror = P[i] - 2.0 * dist[i] * nrm
                co, j, dd = kd.find((mirror[0], mirror[1], 0.0))
                if j is not None and dd < spacing * 0.6 and dist[j] < 0:
                    out.append((int(idx[i]), int(idx[j])))
    return np.array(out, dtype=np.int32).reshape(-1, 2)


def _rebuild(context, ob):
    from . import build
    g = build.garment_object(context, ob.cd.garment, create=False)
    if g is None or not build.is_locked(g):
        build.sync_garment(context, None, ob.cd.garment)


class CD_OT_prefold_line(Operator):
    bl_idname = "cd.prefold_line"
    bl_label = "Fold Into Place"
    bl_description = ("Marvelous Designer's Fold Arrangement: place the piece already folded on this internal "
                      "line (a cuff turned up, a collar turned down) - the simulation starts from the fold and "
                      "holds it. The angle: 180 folds it flat over, positive outward")
    bl_options = {'REGISTER', 'UNDO'}

    line: bpy.props.StringProperty()
    angle: bpy.props.FloatProperty(name="Angle", default=180.0, min=-180.0, max=180.0)

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return ob is not None and ob.cd.is_pattern

    def execute(self, context):
        from . import build
        ob = context.active_object
        k = build.PREFOLD_KEY + self.line
        ob[k] = float(self.angle)
        ob[k + "_side"] = float(ob.get(k + "_side", 1.0))
        try:
            ob.id_properties_ui(k).update(min=-180.0, max=180.0, soft_min=-180.0, soft_max=180.0, step=500,
                                          description="Degrees this line is folded before simulating "
                                                      "(positive outward). 0 = laid flat")
        except Exception:
            pass
        _rebuild(context, ob)
        return {'FINISHED'}


class CD_OT_prefold_flip(Operator):
    bl_idname = "cd.prefold_flip"
    bl_label = "Fold the Other Side"
    bl_description = "Fold the part of the piece on the other side of this line instead"
    bl_options = {'REGISTER', 'UNDO'}

    line: bpy.props.StringProperty()

    def execute(self, context):
        from . import build
        ob = context.active_object
        k = build.PREFOLD_KEY + self.line + "_side"
        ob[k] = -float(ob.get(k, 1.0))
        _rebuild(context, ob)
        return {'FINISHED'}


CLASSES = (CD_OT_add_pleats, CD_OT_remove_pleats, CD_OT_prefold_line, CD_OT_prefold_flip)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
