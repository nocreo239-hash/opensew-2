# Marvelous Designer's shape tools for the pattern view: Rectangle, Ellipse
# and Spiral make new pieces; dragged inside a piece, Rectangle and Ellipse
# make an internal rectangle / ellipse (a closed internal line: sew a pocket
# or a patch to it, or fold along it).
import math
import bpy
import blf
import gpu
from bpy.types import Operator
from gpu_extras.batch import batch_for_shader
from mathutils import Vector

ELLIPSE_PTS = 48           # points round an ellipse (12 per quarter edge)
SPIRAL_TURNS = 2.0


# ---------------------------------------------------------------- outlines

def rect_segs(w, h):
    """Four edges, counter-clockwise from the bottom left, centred on 0."""
    a, b, c, d = (Vector((-w / 2, -h / 2)), Vector((w / 2, -h / 2)),
                  Vector((w / 2, h / 2)), Vector((-w / 2, h / 2)))
    return [("e1", [a, b]), ("e2", [b, c]), ("e3", [c, d]), ("e4", [d, a])]


def ellipse_pts(rx, ry, n=ELLIPSE_PTS, c=Vector((0.0, 0.0))):
    return [c + Vector((rx * math.cos(2 * math.pi * i / n), ry * math.sin(2 * math.pi * i / n)))
            for i in range(n)]


def ellipse_segs(rx, ry):
    """Four quarter edges (corners at right, top, left, bottom): an ellipse
    sews by its quarters like Marvelous Designer's four-point ellipse."""
    pts = ellipse_pts(rx, ry)
    q = len(pts) // 4
    segs = []
    for k in range(4):
        run = [pts[(k * q + i) % len(pts)] for i in range(q + 1)]
        segs.append(("e%d" % (k + 1), run))
    return segs


def spiral_segs(R, width=None, turns=SPIRAL_TURNS, per_turn=40):
    """A strip wound as a spiral (a cascade ruffle): its outer edge an
    Archimedean spiral ending at radius R, the inner edge a strip width
    inside it, the turns apart by more than the strip so it never overlaps."""
    width = width or R * 0.22
    pitch = width * 1.35                     # gap between turns
    r0 = max(width * 1.2, R - pitch * turns)
    k = (R - r0) / (2 * math.pi * turns)
    n = max(8, int(per_turn * turns))
    th = [2 * math.pi * turns * i / n for i in range(n + 1)]
    outer = [Vector((math.cos(t), math.sin(t))) * (r0 + k * t) for t in th]
    inner = [Vector((math.cos(t), math.sin(t))) * (r0 + k * t - width) for t in th]
    return [("outer", outer), ("end", [outer[-1], inner[-1]]),
            ("inner", list(reversed(inner))), ("start", [inner[0], outer[0]])]


def internal_rect(c, w, h):
    a, b, cc, d = (c + Vector((-w / 2, -h / 2)), c + Vector((w / 2, -h / 2)),
                   c + Vector((w / 2, h / 2)), c + Vector((-w / 2, h / 2)))
    return [a, b, cc, d, a.copy()]


def internal_ellipse(c, rx, ry):
    pts = ellipse_pts(rx, ry, c=c)
    return pts + [pts[0].copy()]


# ---------------------------------------------------------------- the tool

KINDS = {'RECT': "Rectangle", 'ELLIPSE': "Ellipse", 'SPIRAL': "Spiral"}


class CD_OT_shape_tool(Operator):
    bl_idname = "cd.shape_tool"
    bl_label = "Shapes"
    bl_description = ("Marvelous Designer's Rectangle, Ellipse and Spiral: drag in the pattern view to make a "
                      "piece that size (Shift: square / circle). Dragged inside a piece, a rectangle or ellipse "
                      "becomes an internal shape of it - sew a pocket to it or fold along it. "
                      "R / E / P switch the shape, Esc when done")
    bl_options = {'REGISTER', 'UNDO'}

    kind: bpy.props.EnumProperty(items=[(k, v, "") for k, v in KINDS.items()], default='RECT')

    @classmethod
    def poll(cls, context):
        return context.area is not None and context.area.type == 'VIEW_3D'

    def invoke(self, context, event):
        self._area = context.area
        self.drag = None          # (start world, now world, inside piece name or None)
        self._h = bpy.types.SpaceView3D.draw_handler_add(self._draw, (context,), 'WINDOW', 'POST_PIXEL')
        context.window_manager.modal_handler_add(self)
        context.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def _end(self, context):
        if self._h is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self._h, 'WINDOW')
            self._h = None
        self._area.tag_redraw()

    def cancel(self, context):
        self._end(context)

    # -- geometry
    def _world(self, context, mx, my):
        from bpy_extras.view3d_utils import region_2d_to_location_3d
        return region_2d_to_location_3d(context.region, context.region_data, (mx, my), Vector((0.0, 0.0, 0.0)))

    def _piece_at(self, context, w):
        from . import patterns
        for ob in context.scene.objects:
            if not (ob.cd.is_pattern and ob.type == 'MESH' and ob.visible_get()):
                continue
            l = ob.matrix_world.inverted() @ w
            try:
                from .pattern_edit import outline_of
                poly = [(q.x, q.y) for _, ps in outline_of(ob) for q in ps[:-1]]
            except Exception:
                continue
            if poly and patterns._point_in_poly(l.x, l.z, poly):
                return ob
        return None

    def _box(self, shift):
        a, b, _ = self.drag
        dx, dz = b.x - a.x, b.z - a.z
        if shift or self.kind == 'SPIRAL':
            s = max(abs(dx), abs(dz))
            dx, dz = math.copysign(s, dx or 1.0), math.copysign(s, dz or 1.0)
        c = Vector((a.x + dx / 2, 0.0, a.z + dz / 2))
        return c, abs(dx), abs(dz)

    def _preview(self, shift):
        """World points of the shape being dragged (closed loop)."""
        c, w, h = self._box(shift)
        if self.kind == 'RECT':
            loop = [p for _, ps in rect_segs(w, h) for p in ps[:-1]]
        elif self.kind == 'ELLIPSE':
            loop = ellipse_pts(w / 2, h / 2)
        else:
            loop = [p for _, ps in spiral_segs(w / 2) for p in ps[:-1]]
        return [Vector((c.x + p.x, 0.0, c.z + p.y)) for p in loop]

    def _make(self, context, shift):
        from . import patterns, build, avatar, pattern_edit as PE
        scn = context.scene
        c, w, h = self._box(shift)
        if w < 0.01 or h < 0.01:
            return
        inside = self.drag[2]
        ob = bpy.data.objects.get(inside) if inside else None
        if ob is not None and self.kind != 'SPIRAL':
            # internal shape, in the piece's own X/Z
            l = ob.matrix_world.inverted() @ c
            sx, sz = ob.matrix_world.to_scale().x, ob.matrix_world.to_scale().z
            lc = Vector((l.x, l.z))
            pts = (internal_rect(lc, w / sx, h / sz) if self.kind == 'RECT'
                   else internal_ellipse(lc, w / 2 / sx, h / 2 / sz))
            name = PE.add_line(ob, pts, PE._fresh_name([], ob, "rect" if self.kind == 'RECT' else "ellipse"))
            tw = PE.twin_of(ob)
            if tw is not None:
                PE.sync_twin(context, ob, [(n, ps) for n, ps in PE.outline_of(ob)])
            g = build.garment_object(context, ob.cd.garment, create=False)
            if g is None or not build.is_locked(g):
                build.sync_garment(context, None, ob.cd.garment)
            self.report({'INFO'}, "Internal %s %s on %s (%.0f x %.0f cm): sew a piece to it in Edit Sewing, "
                                  "or fold along it in the piece panel"
                        % (KINDS[self.kind].lower(), name, ob.name, w * 100, h * 100))
            return
        if self.kind == 'RECT':
            segs = rect_segs(w, h)
        elif self.kind == 'ELLIPSE':
            segs = ellipse_segs(w / 2, h / 2)
        else:
            segs = spiral_segs(w / 2)
        m = avatar.measure(context)
        gname = scn.cd.garment_name or "Garment"
        rs = max((o.cd.res_scale for o in scn.objects if o.cd.is_pattern and o.cd.garment == gname),
                 default=avatar.size_factor(m) if m else 1.0)
        height = (c.z - m["zmin"]) / m["height"] if m else 0.5
        ob = patterns.create_panel(context, "%s_%s" % (gname, KINDS[self.kind]), segs,
                                   target=scn.cd.resolution * rs, garment=gname, height=height)
        ob.cd.res_scale = rs
        ob.location = (c.x, ob.location.y, c.z)
        for o in context.selected_objects:
            o.select_set(False)
        ob.select_set(True)
        context.view_layer.objects.active = ob
        build.sync_garment(context, None, gname)
        self.report({'INFO'}, "%s piece %s, %.0f x %.0f cm: place it with Select Piece (P) and sew it"
                    % (KINDS[self.kind], ob.name, w * 100, h * 100))

    # -- modal
    def modal(self, context, event):
        if context.area != self._area:
            return {'PASS_THROUGH'}
        mx, my = event.mouse_region_x, event.mouse_region_y
        if self.drag is not None:
            if event.type == 'MOUSEMOVE':
                self.drag = (self.drag[0], self._world(context, mx, my), self.drag[2])
                self._shift = event.shift
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                self.drag = (self.drag[0], self._world(context, mx, my), self.drag[2])
                try:
                    self._make(context, event.shift)
                except Exception as e:
                    self.report({'ERROR'}, "Could not make the shape: %s" % e)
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
        if event.value == 'PRESS' and event.type in {'R', 'E', 'P'}:
            self.kind = {'R': 'RECT', 'E': 'ELLIPSE', 'P': 'SPIRAL'}[event.type]
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            w = self._world(context, mx, my)
            if w is None:
                return {'PASS_THROUGH'}
            inside = self._piece_at(context, w)
            self.drag = (w, w.copy(), inside.name if inside else None)
            self._shift = event.shift
            return {'RUNNING_MODAL'}
        if event.type in {'ESC', 'RIGHTMOUSE', 'RET'} and event.value == 'PRESS':
            self._end(context)
            return {'FINISHED'}
        return {'PASS_THROUGH'}

    def _draw(self, context):
        from bpy_extras.view3d_utils import location_3d_to_region_2d
        if context.area != self._area:
            return
        region, rv3d = context.region, context.region_data
        if self.drag is not None:
            loop = []
            for p in self._preview(getattr(self, "_shift", False)):
                s = location_3d_to_region_2d(region, rv3d, p)
                if s is not None:
                    loop.append((s.x, s.y))
            if len(loop) > 2:
                sh = gpu.shader.from_builtin('UNIFORM_COLOR')
                gpu.state.blend_set('ALPHA')
                gpu.state.line_width_set(2.0)
                internal = self.drag[2] is not None and self.kind != 'SPIRAL'
                sh.uniform_float("color", (0.3, 1.0, 0.9, 0.95) if internal else (1.0, 0.85, 0.2, 0.95))
                batch_for_shader(sh, 'LINE_LOOP', {"pos": loop}).draw(sh)
                gpu.state.line_width_set(1.0)
                gpu.state.blend_set('NONE')
                c, w, h = self._box(getattr(self, "_shift", False))
                blf.size(0, 12)
                blf.color(0, 1, 1, 1, 0.95)
                blf.position(0, loop[0][0] + 8, loop[0][1] + 8, 0)
                blf.draw(0, "%.1f x %.1f cm%s" % (w * 100, h * 100, "  (internal)" if internal else ""))
        blf.size(0, 12)
        blf.color(0, 1, 1, 1, 0.9)
        blf.position(0, 20, 20, 0)
        blf.draw(0, "Shapes: %s | drag to draw (Shift: square/circle), inside a piece: internal shape | "
                    "R rectangle  E ellipse  P spiral | Esc: done" % KINDS[self.kind])


CLASSES = (CD_OT_shape_tool,)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
