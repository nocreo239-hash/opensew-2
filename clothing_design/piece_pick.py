# Select Piece: pick one pattern piece on the 3D garment and move it, as in
# Marvelous Designer's 3D window.
#
# The garment is one mesh object, so Blender's own click selected all of it.
# This tool finds the piece under the mouse (the garment's vertex groups are
# named after the pieces), makes that pattern piece the active object (its
# Piece Arrangement settings show in the sidebar) and outlines it. Dragging
# moves it on a plane facing the view:
#   - a sewn garment (Newton): the piece's cloth is moved where it is put;
#     Live Drape then carries on from there and the seams pull it back in;
#   - a garment not sewn yet: the move goes into the piece's Shift and the
#     garment is laid out again.
# Esc / right click ends the tool.
import bpy
import numpy as np
import gpu
import blf
from gpu_extras.batch import batch_for_shader
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from bpy.types import Operator
from bpy_extras import view3d_utils

from . import build, props


def _wrap_pi(a):
    import math
    while a > math.pi:
        a -= 2 * math.pi
    while a < -math.pi:
        a += 2 * math.pi
    return a


def placement_from_hit(context, p):
    """Marvelous Designer's arrangement points, from a click on the body:
    (anchor, height, spin) that put a piece's centre at world point p - on
    the torso (front or back) or wrapped round the arm or leg it is on."""
    import math
    from . import avatar
    m = avatar.measure(context)
    if not m:
        return None
    fwd, side = avatar.basis(context.scene.cd.facing)
    p = Vector(p)
    # torso: angle round the body axis at that height
    c = avatar.center_at(m, p.z)
    d = Vector((p.x - c.x, p.y - c.y, 0.0))
    theta = math.atan2(d.dot(side), d.dot(fwd))      # build._dir: fwd*cos + side*sin
    torso_res = abs(d.length - avatar.radius_at(m, p.z, theta))
    best = None
    if abs(theta) <= math.pi * 0.5:
        best = (torso_res, 'TORSO_FRONT', (p.z - m["zmin"]) / m["height"], _wrap_pi(theta))
    else:
        best = (torso_res, 'TORSO_BACK', (p.z - m["zmin"]) / m["height"], _wrap_pi(theta - math.pi))
    # limbs: distance to the limb's axis against its radius
    for anchor, keys in build.LIMB_ANCHORS.items():
        chain = build.LimbChain(m, keys)
        if not chain.valid():
            continue
        acc, hit = 0.0, None
        for lp in chain.segs:
            p0, p1 = Vector(lp["p0"]), Vector(lp["p1"])
            ax = p1 - p0
            L = max(1e-9, ax.length)
            u = max(0.0, min(1.0, (p - p0).dot(ax) / (L * L)))
            q = p0 + ax * u
            dist = (p - q).length
            if hit is None or dist < hit[0]:
                hit = (dist, (acc + u * L) / chain.total, avatar.limb_radius_at(lp, u))
            acc += L
        dist, t, r = hit
        if t < 0.03 or t > 1.0:
            continue          # at the root it is the torso
        res = abs(dist - r)
        # below the crotch it is a leg, past the shoulder joint an arm: the
        # torso's cross-sections there take in the limbs as well, and a click
        # on The Beast's thigh was put on the torso front
        root = Vector(chain.segs[0]["p0"])
        sure = False
        if anchor.startswith('LEG'):
            try:
                cl = avatar.center_at(m, p.z)
                sure = (p.z < avatar.z_of(m, "crotch") - 0.01
                        and (p - cl).dot(side) * (root - cl).dot(side) > 0)    # this leg's side
            except Exception:
                sure = False
        else:
            cr = avatar.center_at(m, root.z)
            lat_root = abs((root - cr).dot(side))
            sure = abs((p - cr).dot(side)) > lat_root and (p - cr).dot(side) * (root - cr).dot(side) > 0
        if (sure and dist < r * 2.5 + 0.05) or (res < best[0] and dist < r * 2.0 + 0.03):
            res = -1.0 if sure else res
            # spin: the angle limb_f uses (u away from the body, v round)
            pos, rr, axd = chain.sample(t)
            root = Vector(chain.segs[0]["p0"])
            cc = avatar.center_at(m, root.z)
            out = Vector((root.x - cc.x, root.y - cc.y, 0.0))
            if out.length < 1e-6:
                out = side.copy()
            out.normalize()
            uu = out - axd * out.dot(axd)
            if uu.length < 1e-6:
                uu = side - axd * side.dot(axd)
            uu.normalize()
            vv = axd.cross(uu)
            if vv.dot(fwd) > 0.0:
                vv = -vv
            w = p - pos
            w = w - axd * w.dot(axd)
            best = (res, anchor, t, math.atan2(w.dot(vv), w.dot(uu)))
    return best[1], max(-0.5, min(1.5, best[2])), max(-3.15, min(3.15, best[3]))


def _garments(context):
    return [o for o in context.scene.objects
            if o.cd.is_garment and o.type == 'MESH' and o.data and len(o.data.vertices) and o.visible_get()]


class _Garment:
    """A garment's base mesh in world space, with the piece of every vertex."""

    def __init__(self, g):
        self.g = g
        me = g.data
        n = len(me.vertices)
        co = np.empty(n * 3, dtype=np.float32)
        me.vertices.foreach_get("co", co)
        mw = np.array(g.matrix_world, dtype=np.float64)
        self.co = co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]
        names = [vg.name for vg in g.vertex_groups]
        self.piece = np.full(n, -1, dtype=np.int64)
        best = np.zeros(n)
        for v in me.vertices:
            for x in v.groups:
                if x.weight > best[v.index]:
                    best[v.index] = x.weight
                    self.piece[v.index] = x.group
        self.names = names
        self.polys = [tuple(p.vertices) for p in me.polygons]
        self.bvh = BVHTree.FromPolygons([Vector(p) for p in self.co.tolist()], self.polys)

    def hit(self, origin, direction):
        loc, nrm, fi, d = self.bvh.ray_cast(origin, direction)
        if loc is None:
            return None
        gi = self.piece[self.polys[fi][0]]
        if gi < 0:
            return None
        return d, loc, self.names[gi]

    def outline(self, name):
        """Boundary edges of piece name (world points, as line pairs)."""
        if name not in self.names:
            return []
        gi = self.names.index(name)
        count = {}
        for p in self.polys:
            if self.piece[p[0]] != gi:
                continue
            for i in range(len(p)):
                k = (min(p[i], p[i - 1]), max(p[i], p[i - 1]))
                count[k] = count.get(k, 0) + 1
        out = []
        for (a, b), c in count.items():
            if c == 1:
                out += [tuple(self.co[a]), tuple(self.co[b])]
        return out

    def verts_of(self, name):
        return np.nonzero(self.piece == self.names.index(name))[0] if name in self.names else np.zeros(0, int)


class CD_OT_pick_piece(Operator):
    bl_idname = "cd.pick_piece"
    bl_label = "Select Piece"
    bl_description = ("Click a piece of a garment in the 3D view to select just that pattern piece; "
                      "drag to move it, R to turn it, P then a click on the avatar to place it there "
                      "(arrangement point). Esc or right click when done")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        from . import newton_live
        return (context.area is not None and context.area.type == 'VIEW_3D'
                and not newton_live.running() and bool(_garments(context)))

    def _load(self, context):
        self.data = {g.name: _Garment(g) for g in _garments(context)}

    def _ray(self, context, event):
        region, rv3d = context.region, context.region_data
        co = (event.mouse_region_x, event.mouse_region_y)
        o = view3d_utils.region_2d_to_origin_3d(region, rv3d, co)
        d = view3d_utils.region_2d_to_vector_3d(region, rv3d, co)
        return o, d

    def _pick(self, context, event):
        o, d = self._ray(context, event)
        best = None
        for gname, gd in self.data.items():
            h = gd.hit(o, d)
            if h and (best is None or h[0] < best[0]):
                best = (h[0], h[1], h[2], gname)
        return best

    def _select(self, context, piece):
        ob = bpy.data.objects.get(piece)
        if ob is None:
            return
        for o in context.selected_objects:
            o.select_set(False)
        ob.select_set(True)
        context.view_layer.objects.active = ob
        context.scene.cd.garment_name = ob.cd.garment

    # -- drawing
    def _draw(self, context):
        if context.area != self._area:
            return
        segs, pts = self._tack_lines()
        if self._tack_a is not None:
            pts = pts + [tuple(self._tack_a[4])]
        if segs or pts:
            gpu.state.depth_test_set('NONE')
            gpu.state.blend_set('ALPHA')
            if segs:
                sh = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
                sh.uniform_float("viewportSize", (context.region.width, context.region.height))
                sh.uniform_float("lineWidth", 2.5)
                sh.uniform_float("color", (1.0, 0.95, 0.2, 1.0))
                batch_for_shader(sh, 'LINES', {"pos": segs}).draw(sh)
            sp = gpu.shader.from_builtin('UNIFORM_COLOR')
            gpu.state.point_size_set(9.0)
            sp.uniform_float("color", (1.0, 0.95, 0.2, 1.0))
            batch_for_shader(sp, 'POINTS', {"pos": pts}).draw(sp)
            gpu.state.point_size_set(1.0)
            gpu.state.blend_set('NONE')
        if self.sel:
            gd = self.data.get(self.sel[0])
            if gd is not None:
                pts = gd.outline(self.sel[1]) if self._outline is None else self._outline
                self._outline = pts
                if pts:
                    sh = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
                    sh.uniform_float("viewportSize", (context.region.width, context.region.height))
                    sh.uniform_float("lineWidth", 3.0)
                    sh.uniform_float("color", (1.0, 0.65, 0.1, 1.0))
                    gpu.state.depth_test_set('NONE')
                    gpu.state.blend_set('ALPHA')
                    batch_for_shader(sh, 'LINES', {"pos": pts}).draw(sh)
                    gpu.state.blend_set('NONE')

    def _draw_px(self, context):
        if context.area != self._area:
            return
        blf.size(0, 12)
        blf.color(0, 1, 1, 1, 0.9)
        blf.position(0, 20, 20, 0)
        name = self.sel[1] if self.sel else "none"
        if self._turn is not None:
            import math
            blf.draw(0, "Turn %s: %.0f° | move the mouse round it, Ctrl: 15° steps | click: done, "
                        "right click: cancel" % (name, math.degrees(self._turn["angle"])))
        elif self._placing:
            blf.draw(0, "Place %s: click where it goes on the avatar (chest, back, side, arm, leg) | "
                        "Esc: cancel" % name)
        elif self._tacking:
            blf.draw(0, ("Tack: now click another point of the cloth, or the body | Esc: drop"
                         if self._tack_a else
                         "Tack: click a point of the cloth | X over a tack: delete | T / Esc: back"))
        else:
            blf.draw(0, "Select Piece: %s | click a piece, drag to move it | R: turn | "
                        "P: place on the body | T: tack | Esc: done" % name)

    # -- modal
    def invoke(self, context, event):
        from .pattern_edit import RUNNING
        if RUNNING.get("pick"):
            self.report({'INFO'}, "Select Piece is already running (Esc in the view ends it)")
            return {'CANCELLED'}
        if RUNNING.get("edit"):
            self.report({'INFO'}, "Edit Pattern is running: press Esc in its view first")
            return {'CANCELLED'}
        RUNNING["pick"] = True
        self._area = context.area
        self._load(context)
        self.sel = None          # (garment name, piece name)
        self._outline = None
        self._drag = None
        self._turn = None
        self._placing = False
        self._tacking = False
        self._tack_a = None
        args = (context,)
        self._h3d = bpy.types.SpaceView3D.draw_handler_add(self._draw, args, 'WINDOW', 'POST_VIEW')
        self._h2d = bpy.types.SpaceView3D.draw_handler_add(self._draw_px, args, 'WINDOW', 'POST_PIXEL')
        context.window_manager.modal_handler_add(self)
        context.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def _finish(self, context):
        from .pattern_edit import RUNNING
        RUNNING["pick"] = False
        for h, kind in ((self._h3d, 'WINDOW'), (self._h2d, 'WINDOW')):
            if h is not None:
                bpy.types.SpaceView3D.draw_handler_remove(h, kind)
        self._h3d = self._h2d = None
        if self._area:
            self._area.tag_redraw()

    def _plane_point(self, context, event, origin, normal):
        o, d = self._ray(context, event)
        den = d.dot(normal)
        if abs(den) < 1e-8:
            return None
        t = (origin - o).dot(normal) / den
        return o + d * t

    def _move_preview(self, delta):
        gname, piece, idx, base = self._drag[:4]
        g = bpy.data.objects.get(gname)
        gd = self.data[gname]
        inv = np.array(g.matrix_world.inverted(), dtype=np.float64)
        w = base + np.array(delta, dtype=np.float64)
        local = (w @ inv[:3, :3].T + inv[:3, 3]).astype(np.float32)
        co = np.empty(len(g.data.vertices) * 3, dtype=np.float32)
        g.data.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3)
        co[idx] = local
        g.data.vertices.foreach_set("co", co.ravel())
        g.data.update()
        gd.co[idx] = w
        self._outline = None

    def _commit(self, context, delta):
        gname, piece, idx, base, sewn = self._drag
        g = bpy.data.objects.get(gname)
        ob = bpy.data.objects.get(piece)
        if delta.length < 1e-5 or g is None or ob is None:
            return
        if sewn:
            # the cloth stays where it was put; Live Drape carries on from here
            self.report({'INFO'}, "%s moved; run Live Drape to let the seams pull it in" % piece)
        else:
            with props.muted():
                ob.cd.shift = Vector(ob.cd.shift) + delta
            prev = context.scene.cd.garment_name
            try:
                build.sync_garment(context, None, ob.cd.garment)
            finally:
                context.scene.cd.garment_name = prev
            self.report({'INFO'}, "%s moved %.0f cm" % (piece, delta.length * 100))
        self._load(context)
        self._outline = None

    # -- tacks (T: a cloth point, then another cloth point or the body)
    def _cloth_point(self, context, event):
        """(distance, garment, piece, local index, world point) of the cloth
        point nearest the click, or None."""
        h = self._pick(context, event)
        if h is None:
            return None
        d, loc, piece, gname = h
        gd = self.data[gname]
        idx = gd.verts_of(piece)
        if not len(idx):
            return None
        j = int(np.argmin(np.linalg.norm(gd.co[idx] - np.array(loc), axis=1)))
        return d, gname, piece, j, Vector(gd.co[idx[j]].tolist())

    def _tack_click(self, context, event):
        import json
        from . import avatar, newton_live
        cp = self._cloth_point(context, event)
        bvh = avatar.body_bvh(context)
        o, dvec = self._ray(context, event)
        bhit = bvh.ray_cast(o, dvec) if bvh is not None else (None, None, None, None)
        if self._tack_a is None:
            if cp is None:
                self.report({'INFO'}, "Tack: click a point of the cloth first")
                return
            self._tack_a = cp
            return
        _, ga, pa, ia, _ = self._tack_a
        g = bpy.data.objects.get(ga)
        if cp is not None and (bhit[0] is None or cp[0] <= bhit[3] + 0.005):
            if cp[1] != ga:
                self.report({'WARNING'}, "Tacks join points of the same garment (or the cloth to the body)")
                return
            if cp[2] == pa and cp[3] == ia:
                return
            t = [pa, ia, cp[2], cp[3]]
            what = "%s to %s" % (pa, cp[2])
        elif bhit[0] is not None:
            t = [pa, ia, "BODY", [round(x, 5) for x in bhit[0]]]
            what = "%s to the body" % pa
        else:
            return
        tacks = newton_live.tacks_of(g)
        tacks.append(t)
        g[newton_live.TACK_KEY] = json.dumps(tacks)
        self._tack_a = None
        self.report({'INFO'}, "Tacked %s (%d tack%s); Sew or Live Drape applies it"
                    % (what, len(tacks), "" if len(tacks) == 1 else "s"))

    def _tack_lines(self):
        from . import newton_live
        segs, pts = [], []
        for gname, gd in self.data.items():
            g = bpy.data.objects.get(gname)
            for t in newton_live.tacks_of(g) if g else []:
                try:
                    ia = gd.verts_of(t[0])[int(t[1])]
                    a = tuple(gd.co[ia])
                    b = tuple(t[3]) if t[2] == "BODY" else tuple(gd.co[gd.verts_of(t[2])[int(t[3])]])
                except Exception:
                    continue
                segs += [a, b]
                pts += [a, b]
        return segs, pts

    def _tack_delete(self, context, event):
        import json
        from . import newton_live
        region, rv3d = context.region, context.region_data
        best = None
        for gname, gd in self.data.items():
            g = bpy.data.objects.get(gname)
            tacks = newton_live.tacks_of(g) if g else []
            for k, t in enumerate(tacks):
                try:
                    a = Vector(gd.co[gd.verts_of(t[0])[int(t[1])]].tolist())
                except Exception:
                    continue
                s = view3d_utils.location_3d_to_region_2d(region, rv3d, a)
                if s is None:
                    continue
                d = (s - Vector((event.mouse_region_x, event.mouse_region_y))).length
                if d < 14 and (best is None or d < best[0]):
                    best = (d, g, k)
        if best:
            _, g, k = best
            tacks = newton_live.tacks_of(g)
            tacks.pop(k)
            g[newton_live.TACK_KEY] = json.dumps(tacks)
            self.report({'INFO'}, "Tack removed (%d left)" % len(tacks))

    # -- arrangement points (P, then a click on the body)
    def _place(self, context, event):
        from . import avatar, newton_live
        gname, piece = self.sel
        ob = bpy.data.objects.get(piece)
        g = bpy.data.objects.get(gname)
        bvh = avatar.body_bvh(context)
        if ob is None or g is None or bvh is None:
            return False
        o, d = self._ray(context, event)
        loc, nrm, _, _ = bvh.ray_cast(o, d)
        if loc is None:
            self.report({'INFO'}, "Click on the avatar to place %s there" % piece)
            return False
        pl = placement_from_hit(context, loc)
        if pl is None:
            return False
        anchor, height, spin = pl
        with props.muted():
            ob.cd.anchor, ob.cd.height, ob.cd.spin = anchor, height, spin
            ob.cd.shift = (0.0, 0.0, 0.0)
            ob.cd.turn = (0.0, 0.0, 0.0)
        if newton_live.can_continue(g) or build.is_locked(g):
            if any(m.type == 'ARMATURE' for m in g.modifiers):
                self.report({'WARNING'}, "Finalized garment: placement saved, applies after Unsew")
                return True
            # sewn: only this piece is laid out again, the rest keeps its drape
            m = avatar.measure(context)
            fwd, side = avatar.basis(context.scene.cd.facing)
            f = build.piece_transform(ob, m, fwd, side)
            idx = self.data[gname].verts_of(piece)
            if len(idx) == len(ob.data.vertices):
                inv = g.matrix_world.inverted()
                co = np.empty(len(g.data.vertices) * 3, dtype=np.float32)
                g.data.vertices.foreach_get("co", co)
                co = co.reshape(-1, 3)
                for gi, v in zip(idx, ob.data.vertices):
                    co[gi] = tuple(inv @ f(v.co.copy()))
                g.data.vertices.foreach_set("co", co.ravel())
                g.data.update()
            self.report({'INFO'}, "%s placed on %s; run Live Drape to sew it in" % (piece, anchor.replace("_", " ").title()))
        else:
            prev = context.scene.cd.garment_name
            try:
                build.sync_garment(context, None, ob.cd.garment)
            finally:
                context.scene.cd.garment_name = prev
            self.report({'INFO'}, "%s placed on %s" % (piece, anchor.replace("_", " ").title()))
        self._load(context)
        self._outline = None
        return True

    # -- turning (R)
    def _pivot(self, context, gname, piece, idx, sewn):
        """Where the piece turns round: for a piece laid out from its pattern
        the point its centre is placed at (what Rotation turns round), for a
        sewn one the middle of its cloth."""
        gd = self.data[gname]
        if not sewn:
            try:
                from . import avatar
                ob = bpy.data.objects[piece]
                m = avatar.measure(context)
                fwd, side = avatar.basis(context.scene.cd.facing)
                return Vector(build.piece_transform(ob, m, fwd, side)(Vector((0.0, 0.0, 0.0))))
            except Exception as e:
                print("[clothing_design] Select Piece: pivot fallback (%s)" % e)
        return Vector(gd.co[idx].mean(axis=0).tolist())

    def _start_turn(self, context, event):
        gname, piece = self.sel
        g = bpy.data.objects.get(gname)
        if g is None or any(m.type == 'ARMATURE' for m in g.modifiers):
            self.report({'WARNING'}, "Finalized garment: pieces cannot be turned")
            return
        from . import newton_live
        sewn = build.is_locked(g) or newton_live.can_continue(g)
        gd = self.data[gname]
        idx = gd.verts_of(piece)
        pivot = self._pivot(context, gname, piece, idx, sewn)
        cs = view3d_utils.location_3d_to_region_2d(context.region, context.region_data, pivot)
        if cs is None:
            return
        import math
        a0 = math.atan2(event.mouse_region_y - cs.y, event.mouse_region_x - cs.x)
        axis = context.region_data.view_rotation @ Vector((0.0, 0.0, 1.0))     # towards the eye
        self._turn = dict(g=gname, piece=piece, idx=idx, base=gd.co[idx].copy(), sewn=sewn,
                          pivot=pivot, cs=cs, a0=a0, axis=axis, angle=0.0)

    def _turn_preview(self, angle):
        from mathutils import Quaternion
        T = self._turn
        R = np.array(Quaternion(T["axis"], angle).to_matrix(), dtype=np.float64)
        p = np.array(T["pivot"], dtype=np.float64)
        w = (T["base"] - p) @ R.T + p
        g = bpy.data.objects.get(T["g"])
        inv = np.array(g.matrix_world.inverted(), dtype=np.float64)
        local = (w @ inv[:3, :3].T + inv[:3, 3]).astype(np.float32)
        co = np.empty(len(g.data.vertices) * 3, dtype=np.float32)
        g.data.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3)
        co[T["idx"]] = local
        g.data.vertices.foreach_set("co", co.ravel())
        g.data.update()
        self.data[T["g"]].co[T["idx"]] = w
        self._outline = None

    def _commit_turn(self, context):
        import math
        from mathutils import Quaternion, Euler
        T = self._turn
        self._turn = None
        if abs(T["angle"]) < 1e-4:
            return
        ob = bpy.data.objects.get(T["piece"])
        if T["sewn"]:
            self.report({'INFO'}, "%s turned %.0f°; run Live Drape to let the seams pull it in"
                        % (T["piece"], math.degrees(T["angle"])))
        else:
            R = Quaternion(T["axis"], T["angle"]).to_matrix() @ Euler(Vector(ob.cd.turn), 'XYZ').to_matrix()
            with props.muted():
                ob.cd.turn = R.to_euler('XYZ')
            prev = context.scene.cd.garment_name
            try:
                build.sync_garment(context, None, ob.cd.garment)
            finally:
                context.scene.cd.garment_name = prev
            self.report({'INFO'}, "%s turned %.0f°" % (T["piece"], math.degrees(T["angle"])))
        self._load(context)
        self._outline = None

    def modal(self, context, event):
        if context.area != self._area:
            return {'PASS_THROUGH'}
        if self._turn is not None:
            import math
            T = self._turn
            if event.type == 'MOUSEMOVE':
                a = math.atan2(event.mouse_region_y - T["cs"].y, event.mouse_region_x - T["cs"].x) - T["a0"]
                if event.ctrl:
                    step = math.radians(15)
                    a = round(a / step) * step
                T["angle"] = a
                self._turn_preview(a)
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if (event.type in {'LEFTMOUSE', 'RET', 'NUMPAD_ENTER', 'R'}) and event.value == 'PRESS':
                self._commit_turn(context)
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.type in {'RIGHTMOUSE', 'ESC'} and event.value == 'PRESS':
                self._turn_preview(0.0)
                self._turn = None
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            return {'RUNNING_MODAL'}
        if self._drag is not None:
            if event.type == 'MOUSEMOVE':
                p = self._plane_point(context, event, self._drag_origin, self._drag_normal)
                if p is not None:
                    self._delta = p - self._drag_origin
                    self._move_preview(self._delta)
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                self._commit(context, self._delta)
                self._drag = None
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.type in {'RIGHTMOUSE', 'ESC'} and event.value == 'PRESS':
                self._move_preview(Vector((0, 0, 0)))
                self._drag = None
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            return {'RUNNING_MODAL'}

        r = context.region
        inside = r is not None and 0 <= event.mouse_region_x < r.width and 0 <= event.mouse_region_y < r.height
        if not inside:
            return {'PASS_THROUGH'}
        if self._tacking:
            if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
                self._tack_click(context, event)
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.type in {'X', 'DEL'} and event.value == 'PRESS':
                self._tack_delete(context, event)
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.type in {'ESC', 'RIGHTMOUSE', 'T'} and event.value == 'PRESS':
                if self._tack_a is not None and event.type != 'T':
                    self._tack_a = None
                else:
                    self._tacking, self._tack_a = False, None
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            return {'PASS_THROUGH'}
        if event.type == 'T' and event.value == 'PRESS':
            self._tacking, self._tack_a = True, None
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}
        if self._placing:
            if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
                if self._place(context, event):
                    self._placing = False
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.type in {'ESC', 'RIGHTMOUSE', 'P'} and event.value == 'PRESS':
                self._placing = False
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            return {'PASS_THROUGH'}
        if event.type == 'P' and event.value == 'PRESS' and self.sel:
            self._placing = True
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            h = self._pick(context, event)
            if h is None:
                return {'PASS_THROUGH'}
            _, loc, piece, gname = h
            if self.sel != (gname, piece):
                self.sel = (gname, piece)
                self._outline = None
                self._select(context, piece)
            g = bpy.data.objects.get(gname)
            gd = self.data[gname]
            idx = gd.verts_of(piece)
            from . import newton_live
            sewn = build.is_locked(g) or newton_live.can_continue(g)
            if any(m.type == 'ARMATURE' for m in g.modifiers):
                self.report({'WARNING'}, "Finalized garment: pieces can be selected but not moved")
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            self._drag = (gname, piece, idx, gd.co[idx].copy(), sewn)
            self._drag_origin = Vector(loc)
            self._drag_normal = context.region_data.view_rotation @ Vector((0, 0, 1))
            self._delta = Vector((0, 0, 0))
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'R' and event.value == 'PRESS' and self.sel:
            self._start_turn(context, event)
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            self._finish(context)
            return {'FINISHED'}
        return {'PASS_THROUGH'}

    def cancel(self, context):
        self._finish(context)


class CD_OT_clear_tacks(Operator):
    bl_idname = "cd.clear_tacks"
    bl_label = "Clear Tacks"
    bl_description = "Remove every tack of the active garment"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        from . import ops, newton_live
        g = ops._active_garment(context)
        if g is None or newton_live.TACK_KEY not in g.keys():
            return {'CANCELLED'}
        del g[newton_live.TACK_KEY]
        self.report({'INFO'}, "Tacks cleared")
        return {'FINISHED'}


CLASSES = (CD_OT_pick_piece, CD_OT_clear_tacks)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
