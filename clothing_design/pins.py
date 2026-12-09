# Marvelous Designer's 3D pins: Pin (Box), Pin (Lasso), Fix Pins to Avatar.
# Points of a garment held where they are while it simulates, kept with the
# garment (not only for one Live Drape run). A pin "fixed to the avatar"
# rides on the body when an animation is simulated; a plain one stays put
# in space.
import json
import math
import bpy
import numpy as np
from bpy.types import Operator
from mathutils import Vector

PIN_KEY = "cd_pins"            # garment: JSON [[vertex, x, y, z, on_avatar], ...]


def pins_of(g):
    try:
        return json.loads(g.get(PIN_KEY, "[]"))
    except Exception:
        return []


def set_pins(g, pins):
    if pins:
        g[PIN_KEY] = json.dumps(pins)
    elif PIN_KEY in g.keys():
        del g[PIN_KEY]


def add_pins(g, idx, q, on_avatar=False):
    """Pin vertices idx at world positions q[idx] (replacing older pins on them)."""
    cur = {p[0]: p for p in pins_of(g)}
    for i in np.asarray(idx, dtype=np.int64).tolist():
        x, y, z = (float(v) for v in q[i])
        cur[i] = [i, round(x, 5), round(y, 5), round(z, 5), bool(on_avatar)]
    set_pins(g, sorted(cur.values()))
    return len(cur)


def remove_pins(g, idx):
    drop = set(np.asarray(idx, dtype=np.int64).tolist())
    left = [p for p in pins_of(g) if p[0] not in drop]
    set_pins(g, left)
    return len(left)


def set_on_avatar(g, on):
    set_pins(g, [[p[0], p[1], p[2], p[3], bool(on)] for p in pins_of(g)])


def pin_arrays(g, n):
    """(index, position (k,3), on_avatar (k,)) of g's valid pins."""
    ps = [p for p in pins_of(g) if 0 <= p[0] < n]
    if not ps:
        return np.zeros(0, np.int64), np.zeros((0, 3), np.float32), np.zeros(0, bool)
    return (np.array([p[0] for p in ps], np.int64), np.array([p[1:4] for p in ps], np.float32),
            np.array([bool(p[4]) for p in ps]))


def bind_to_body(body_pts, pos):
    """Nearest body point of each pin and the offset from it: an avatar pin
    then moves with that bit of skin."""
    from mathutils.kdtree import KDTree
    kd = KDTree(len(body_pts))
    for i, p in enumerate(body_pts):
        kd.insert(p.tolist(), i)
    kd.balance()
    bv = np.zeros(len(pos), np.int64)
    for k, p in enumerate(pos):
        bv[k] = kd.find(p.tolist())[1]
    return bv, pos - body_pts[bv]


def _garment_world(g):
    from . import newton_live as NL
    q = NL._evaluated_world(g)
    if q is None:
        me = g.data
        co = np.empty(len(me.vertices) * 3)
        me.vertices.foreach_get("co", co)
        M = np.array(g.matrix_world)
        q = co.reshape(-1, 3) @ M[:3, :3].T + M[:3, 3]
    return q


def _visible(context, g, q, idx):
    """The points of idx not hidden behind the cloth or the body from the view."""
    from mathutils.bvhtree import BVHTree
    region, rv3d = context.region, context.region_data
    dg = context.evaluated_depsgraph_get()
    trees = []
    for ob in (g, context.scene.cd.avatar):
        if ob is None:
            continue
        try:
            trees.append(BVHTree.FromObject(ob, dg))
        except Exception:
            pass
    eye = rv3d.view_matrix.inverted().translation
    ortho = not rv3d.is_perspective
    vdir = rv3d.view_rotation @ Vector((0.0, 0.0, -1.0))
    keep = []
    for i in idx:
        p = Vector(q[i])
        if ortho:
            o = p - vdir * 50.0
            d = vdir
        else:
            o, d = eye, (p - eye).normalized()
        dist = (p - o).length
        hidden = False
        for t in trees:
            hit = t.ray_cast(o, d, dist - 0.006)
            if hit[0] is not None:
                hidden = True
                break
        if not hidden:
            keep.append(i)
    return np.array(keep, np.int64)


def _point_in_poly(x, y, poly):
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]; xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


class CD_OT_pin_fabric(Operator):
    bl_idname = "cd.pin_fabric"
    bl_label = "Pin Fabric"
    bl_description = ("Marvelous Designer's 3D pins: drag a box over the garment to pin those points where "
                      "they are (Ctrl+drag: lasso; Alt+drag: unpin). They hold while it simulates. A: fix "
                      "the pins to the avatar (they ride on it in animations). Esc when done")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.area is not None and context.area.type == 'VIEW_3D' and \
            any(o.cd.is_garment for o in context.scene.objects)

    def _garment(self, context):
        from . import ops
        g = ops._active_garment(context)
        if g is None or not g.cd.is_garment:
            g = next((o for o in context.scene.objects if o.cd.is_garment and o.visible_get()), None)
        return g

    def invoke(self, context, event):
        self.g = self._garment(context)
        if self.g is None:
            self.report({'ERROR'}, "No garment to pin")
            return {'CANCELLED'}
        self._area = context.area
        self.drag = None          # (mode, [points]) mode: 'BOX' 'LASSO'; unpin flag
        self.unpin = False
        self.on_avatar = any(p[4] for p in pins_of(self.g))
        self.q = _garment_world(self.g)
        self._h = bpy.types.SpaceView3D.draw_handler_add(self._draw, (context,), 'WINDOW', 'POST_PIXEL')
        context.window_manager.modal_handler_add(self)
        context.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def _end(self, context):
        if self._h is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self._h, 'WINDOW')
            self._h = None
        self._area.tag_redraw()

    def _screen(self, context):
        from bpy_extras.view3d_utils import location_3d_to_region_2d
        region, rv3d = context.region, context.region_data
        P = np.c_[self.q, np.ones(len(self.q))]
        M = np.array(rv3d.perspective_matrix)
        c = P @ M.T
        w = np.where(np.abs(c[:, 3]) < 1e-9, 1e-9, c[:, 3])
        x = (c[:, 0] / w * 0.5 + 0.5) * region.width
        y = (c[:, 1] / w * 0.5 + 0.5) * region.height
        return x, y, c[:, 3] > 0

    def _select(self, context):
        mode, pts = self.drag
        x, y, front = self._screen(context)
        if mode == 'BOX':
            (x0, y0), (x1, y1) = pts[0], pts[-1]
            lo_x, hi_x, lo_y, hi_y = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
            idx = np.nonzero(front & (x >= lo_x) & (x <= hi_x) & (y >= lo_y) & (y <= hi_y))[0]
        else:
            if len(pts) < 3:
                return np.zeros(0, np.int64)
            xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
            box = front & (x >= min(xs)) & (x <= max(xs)) & (y >= min(ys)) & (y <= max(ys))
            cand = np.nonzero(box)[0]
            idx = np.array([i for i in cand if _point_in_poly(x[i], y[i], pts)], np.int64)
        if len(idx) and len(idx) < 20000:
            idx = _visible(context, self.g, self.q, idx)
        return idx

    def _apply(self, context, idx):
        from . import newton_live as NL
        g = self.g
        if self.unpin:
            n = remove_pins(g, idx)
            msg = "Unpinned %d point(s); %d pinned" % (len(idx), n)
        else:
            n = add_pins(g, idx, self.q, self.on_avatar)
            msg = "Pinned %d point(s)%s; %d in all" % (len(idx), " to the avatar" if self.on_avatar else "", n)
        # Live Drape running: the pins take hold now
        eng = NL.LIVE.get("engine") if NL.running() else None
        if eng is not None and eng.n == len(self.q):
            eng.pinned[idx] = not self.unpin
            eng._set_flags()
        self.report({'INFO'}, msg)

    def modal(self, context, event):
        if context.area != self._area:
            return {'PASS_THROUGH'}
        mx, my = event.mouse_region_x, event.mouse_region_y
        if self.drag is not None:
            if event.type == 'MOUSEMOVE':
                if self.drag[0] == 'BOX':
                    self.drag[1][1:] = [(mx, my)]
                else:
                    self.drag[1].append((mx, my))
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                if NL_running_positions(self):
                    pass
                idx = self._select(context)
                if len(idx):
                    self._apply(context, idx)
                self.drag = None
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
                self.drag = None
                context.area.tag_redraw()
            return {'RUNNING_MODAL'}
        r = context.region
        if not (0 <= mx < r.width and 0 <= my < r.height):
            return {'PASS_THROUGH'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            self.q = _garment_world(self.g)
            self.unpin = event.alt
            self.drag = ('LASSO' if event.ctrl else 'BOX', [(mx, my), (mx, my)])
            return {'RUNNING_MODAL'}
        if event.type == 'A' and event.value == 'PRESS':
            self.on_avatar = not self.on_avatar
            set_on_avatar(self.g, self.on_avatar)
            self.report({'INFO'}, "Pins %s" % ("fixed to the avatar (they ride on it)" if self.on_avatar
                                               else "held in place in space"))
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'X' and event.value == 'PRESS' and event.shift:
            set_pins(self.g, [])
            from . import newton_live as NL
            eng = NL.LIVE.get("engine") if NL.running() else None
            if eng is not None:
                eng.clear_pins()
            self.report({'INFO'}, "All pins removed")
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type in {'ESC', 'RIGHTMOUSE', 'RET'} and event.value == 'PRESS':
            self._end(context)
            return {'FINISHED'}
        return {'PASS_THROUGH'}

    def cancel(self, context):
        self._end(context)

    def _draw(self, context):
        import gpu, blf
        from gpu_extras.batch import batch_for_shader
        if context.area != self._area:
            return
        sh = gpu.shader.from_builtin('UNIFORM_COLOR')
        gpu.state.blend_set('ALPHA')
        idx, pos, av = pin_arrays(self.g, len(self.q))
        if len(idx):
            from bpy_extras.view3d_utils import location_3d_to_region_2d
            region, rv3d = context.region, context.region_data
            for flag, col in ((False, (1.0, 0.25, 0.2, 1.0)), (True, (1.0, 0.75, 0.1, 1.0))):
                pts = []
                for i in idx[av == flag][::max(1, len(idx) // 3000)]:
                    s = location_3d_to_region_2d(region, rv3d, Vector(self.q[i]))
                    if s is not None:
                        pts.append((s.x, s.y))
                if pts:
                    gpu.state.point_size_set(5.0)
                    sh.uniform_float("color", col)
                    batch_for_shader(sh, 'POINTS', {"pos": pts}).draw(sh)
        if self.drag is not None:
            mode, pts = self.drag
            if mode == 'BOX':
                (x0, y0), (x1, y1) = pts[0], pts[-1]
                loop = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
            else:
                loop = pts
            if len(loop) > 1:
                gpu.state.line_width_set(1.5)
                sh.uniform_float("color", (1.0, 0.4, 0.3, 0.9) if not self.unpin else (0.6, 0.8, 1.0, 0.9))
                batch_for_shader(sh, 'LINE_LOOP', {"pos": loop}).draw(sh)
        gpu.state.point_size_set(1.0)
        gpu.state.line_width_set(1.0)
        gpu.state.blend_set('NONE')
        blf.size(0, 12)
        blf.color(0, 1, 1, 1, 0.9)
        blf.position(0, 20, 20, 0)
        blf.draw(0, "Pin: drag a box | Ctrl+drag: lasso | Alt+drag: unpin | A: fixed to avatar %s | "
                    "Shift+X: remove all | Esc: done" % ("ON" if self.on_avatar else "off"))


def NL_running_positions(op):
    """While Live Drape runs the cloth moves: pin where it is now."""
    from . import newton_live as NL
    eng = NL.LIVE.get("engine") if NL.running() else None
    if eng is not None and eng.n == len(op.q):
        op.q = eng.positions().astype(np.float64)
        return True
    return False


class CD_OT_clear_pins(Operator):
    bl_idname = "cd.clear_pins3d"
    bl_label = "Remove Pins"
    bl_description = "Remove every 3D pin of the active garment"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        from . import ops
        g = ops._active_garment(context)
        if g is None:
            return {'CANCELLED'}
        set_pins(g, [])
        return {'FINISHED'}


CLASSES = (CD_OT_pin_fabric, CD_OT_clear_pins)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
