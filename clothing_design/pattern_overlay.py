# Pattern overlay: what Marvelous Designer's 2D window shows over the pieces.
#
# In every front orthographic view (the Clothing Design workspace's pattern
# view, or any view switched to Front Ortho) the pattern pieces get:
#   - each outline segment drawn in colour: sewn segments in their seam's
#     colour, free edges grey;
#   - the segment's length in cm at its middle;
#   - a thin line from each sewn segment to its partner;
#   - in red, a seam whose two sides differ by more than MISMATCH (they will
#     pucker or stretch when sewn), with the difference.
# Drawn with gpu/blf from a cache rebuilt only after a depsgraph update.
import bpy, math
import gpu
import blf
from gpu_extras.batch import batch_for_shader
from mathutils import Vector, Euler
from bpy.app.handlers import persistent

from . import patterns

FRONT_ROT = Euler((math.pi * 0.5, 0.0, 0.0)).to_quaternion()
MISMATCH = 0.005           # m: seam sides differing more than this show red
FREE = (0.55, 0.55, 0.55, 1.0)
BAD = (1.0, 0.2, 0.15, 1.0)
PALETTE = [(0.20, 0.65, 1.00), (1.00, 0.60, 0.15), (0.35, 0.85, 0.35), (0.85, 0.40, 0.95),
           (0.95, 0.85, 0.20), (0.25, 0.90, 0.85), (1.00, 0.45, 0.60), (0.60, 0.75, 0.30)]

_STATE = {"handles": [], "dirty": True, "cache": None}


def _front_ortho(rv3d):
    return (rv3d is not None and rv3d.view_perspective == 'ORTHO'
            and (rv3d.view_rotation - FRONT_ROT).magnitude < 1e-3)


def _enabled(context):
    try:
        return context.scene.cd.show_pattern_overlay
    except Exception:
        return False


def _chain_world(ob, idx):
    """World points of chain idx and its pattern length (the piece's own
    scale applies, its place in the 2D area does not); a jump across a dart
    cut into the edge is neither drawn nor counted."""
    mw = ob.matrix_world
    vs = ob.data.vertices
    sc = ob.matrix_world.to_scale()
    steps = []
    for a, b in zip(idx, idx[1:]):
        d = vs[b].co - vs[a].co
        steps.append(Vector((d.x * sc.x, d.y * sc.y, d.z * sc.z)).length)
    med = sorted(steps)[len(steps) // 2] if steps else 0.0
    pts = [mw @ vs[i].co for i in idx]
    pairs, L = [], 0.0
    for k, st in enumerate(steps):
        if med > 0 and st > 2.5 * med:
            continue
        L += st
        pairs.append((pts[k], pts[k + 1]))
    return pts, pairs, L


def _seg_world(ob, seg):
    idx = patterns.segment_verts(ob, seg)
    return _chain_world(ob, idx)


def _build_cache(context):
    scn = context.scene
    pieces = [o for o in scn.objects if o.cd.is_pattern and o.type == 'MESH' and o.visible_get()]
    segs = {}
    inner = set()
    for ob in pieces:
        for s in patterns.segment_names(ob) + patterns.line_names(ob):
            try:
                pts, pairs, L = _seg_world(ob, s)
            except Exception:
                continue
            if len(pts) >= 2:
                segs[(ob.name, s)] = (pts, pairs, L)
                if s not in patterns.segment_names(ob):
                    inner.add((ob.name, s))
    colour = {}
    links, labels, parts = [], [], []
    for k, seam in enumerate(scn.cd.seams):
        if not seam.obj_a or not seam.obj_b:
            continue
        a, b = (seam.obj_a.name, seam.seg_a), (seam.obj_b.name, seam.seg_b)
        if a not in segs or b not in segs:
            continue
        sides = []
        for ob, sg, t0, t1, key in ((seam.obj_a, seam.seg_a, seam.a_from, seam.a_to, a),
                                    (seam.obj_b, seam.seg_b, seam.b_from, seam.b_to, b)):
            whole = min(t0, t1) < 1e-3 and max(t0, t1) > 1 - 1e-3
            if whole:
                pts, pairs, L = segs[key]
            else:
                try:
                    pts, pairs, L = _chain_world(ob, patterns.seam_side(ob, sg, False, t0, t1))
                except Exception:
                    pts, pairs, L = segs[key]
            sides.append((key, whole, pts, pairs, L))
        la, lb = sides[0][4], sides[1][4]
        bad = seam.enabled and abs(la - lb) > MISMATCH
        c = BAD if bad else PALETTE[k % len(PALETTE)] + ((1.0,) if seam.enabled else (0.35,))
        for key, whole, pts, pairs, L in sides:
            if whole:
                colour[key] = c
            elif len(pts) >= 2:
                # a part of the edge: drawn over it, with its own length
                parts.append((pairs, c))
                labels.append((pts[len(pts) // 2], "%.1f" % (L * 100.0), c, 18))
        pa, pb = sides[0][2], sides[1][2]
        if pa and pb:
            links.append((pa[len(pa) // 2], pb[len(pb) // 2], c, bad, la - lb))
    lines = []
    for key, (pts, pairs, L) in segs.items():
        c = colour.get(key, (0.3, 1.0, 0.9, 1.0) if key in inner else FREE)
        lines.append((pairs, c))
        mid = pts[len(pts) // 2]
        labels.append((mid, "%.1f" % (L * 100.0), c, 4))
    lines += parts
    for pa, pb, c, bad, dl in links:
        if bad:
            # under the length of each side, so it reads "38.2 / Δ 4.9 cm"
            for p in (pa, pb):
                labels.append((p, "Δ %.1f cm" % (abs(dl) * 100.0), BAD, -14))
    _STATE["cache"] = (lines, links, labels)
    _STATE["dirty"] = False


def _draw_view():
    context = bpy.context
    if not _enabled(context) or not _front_ortho(context.region_data):
        return
    if _STATE["dirty"] or _STATE["cache"] is None:
        try:
            _build_cache(context)
        except Exception as e:
            print("[clothing_design] pattern overlay:", e)
            _STATE["cache"] = ([], [], [])
            _STATE["dirty"] = False
    lines, links, _ = _STATE["cache"]
    if not lines:
        return
    sh = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
    region = context.region
    sh.uniform_float("viewportSize", (region.width, region.height))
    gpu.state.blend_set('ALPHA')
    gpu.state.depth_test_set('NONE')
    for pairs, c in lines:
        coords = []
        for p, q in pairs:
            coords += [p[:], q[:]]
        if not coords:
            continue
        b = batch_for_shader(sh, 'LINES', {"pos": coords})
        sh.uniform_float("lineWidth", 3.0)
        sh.uniform_float("color", c)
        b.draw(sh)
    for pa, pb, c, bad, _ in links:
        b = batch_for_shader(sh, 'LINES', {"pos": [pa[:], pb[:]]})
        sh.uniform_float("lineWidth", 1.0)
        sh.uniform_float("color", (c[0], c[1], c[2], 0.45))
        b.draw(sh)
    gpu.state.blend_set('NONE')


def _draw_text():
    context = bpy.context
    if not _enabled(context) or not _front_ortho(context.region_data) or _STATE["cache"] is None:
        return
    from bpy_extras.view3d_utils import location_3d_to_region_2d
    region, rv3d = context.region, context.region_data
    _, _, labels = _STATE["cache"]
    font = 0
    size = max(10, int(11 * context.preferences.system.ui_scale))
    blf.size(font, size)
    for p, text, c, dy in labels:
        xy = location_3d_to_region_2d(region, rv3d, p)
        if xy is None:
            continue
        w, h = blf.dimensions(font, text)
        blf.color(font, c[0], c[1], c[2], 1.0)
        blf.position(font, xy.x - w * 0.5, xy.y + dy, 0)
        blf.draw(font, text)


def _seam_sig(scene):
    return tuple((s.obj_a.name if s.obj_a else "", s.seg_a, s.obj_b.name if s.obj_b else "", s.seg_b,
                  s.enabled, round(s.a_from, 4), round(s.a_to, 4), round(s.b_from, 4), round(s.b_to, 4))
                 for s in scene.cd.seams)


@persistent
def _on_depsgraph(scene, depsgraph):
    # only pattern pieces and the seam list matter: Live Drape updates the
    # garment every frame and must not make this rebuild every frame
    if _STATE["dirty"]:
        return
    try:
        for u in depsgraph.updates:
            idb = u.id
            if isinstance(idb, bpy.types.Object) and idb.cd.is_pattern:
                _STATE["dirty"] = True
                return
            if isinstance(idb, bpy.types.Mesh) and idb.users and any(
                    o.data is idb and o.cd.is_pattern for o in scene.objects if o.type == 'MESH'):
                _STATE["dirty"] = True
                return
        sig = _seam_sig(scene)
        if sig != _STATE.get("seams"):
            _STATE["seams"] = sig
            _STATE["dirty"] = True
    except Exception:
        _STATE["dirty"] = True


def _redraw(self, context):
    _STATE["dirty"] = True
    for win in context.window_manager.windows:
        for a in win.screen.areas:
            if a.type == 'VIEW_3D':
                a.tag_redraw()


def register():
    if not _STATE["handles"]:
        _STATE["handles"] = [
            bpy.types.SpaceView3D.draw_handler_add(_draw_view, (), 'WINDOW', 'POST_VIEW'),
            bpy.types.SpaceView3D.draw_handler_add(_draw_text, (), 'WINDOW', 'POST_PIXEL'),
        ]
    if _on_depsgraph not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph)


def unregister():
    for h in _STATE["handles"]:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(h, 'WINDOW')
        except Exception:
            pass
    _STATE["handles"] = []
    if _on_depsgraph in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_on_depsgraph)
