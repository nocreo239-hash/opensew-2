# Edit Pattern: Marvelous Designer's 2D point editing, in the pattern view.
#
# Every pattern piece keeps its outline (ob["cd_outline"]: the named segments
# as polylines in the piece's own X/Z plane). The tool shows the outline
# points over the pieces:
#   - drag a corner: the two edges that meet there follow, curves keep their
#     shape (each point moves by its share of the way along its edge);
#   - drag a curve point: it moves, its neighbours follow with a falloff;
#   - Shift+click on an edge: insert a point there;  X / Delete: remove it;
#   - S: symmetric editing (the mirror point across the piece's centre line
#     moves the mirror way);  Ctrl while dragging: snap to the Draw Snap grid;
#   - Esc / right click: done.
# On release the piece is meshed again from the new outline - same segment
# names, so every seam stays - and the garment is rebuilt (a running Live
# Drape picks the new pattern up).
import bpy, json, math
import gpu
import blf
from gpu_extras.batch import batch_for_shader
from mathutils import Vector
from bpy.types import Operator

from . import patterns, props, build

HIT_PX = 10.0
RUNNING = {"edit": False, "pick": False}   # modal tools running (one of each at a time)


# ---------------------------------------------------------------- outline data

def outline_of(ob):
    """[(segment, [Vector2 ...])] in the piece's local X/Z, each segment
    running to the start of the next (a closed loop)."""
    raw = ob.get("cd_outline")
    if raw:
        try:
            return [(n, [Vector((p[0], p[1])) for p in pts]) for n, pts in json.loads(raw)]
        except Exception:
            pass
    order = [s for s in ob.cd.seg_order.split(",") if s] or patterns.segment_names(ob)
    names = set(patterns.segment_names(ob))
    order = [s for s in order if s in names]
    vs = ob.data.vertices
    chains = []
    for s in order:
        idx = patterns.orient_chain(ob, s, list(patterns.segment_verts(ob, s)))
        if idx:
            chains.append((s, [Vector((vs[i].co.x, vs[i].co.z)) for i in idx]))
    out = []
    for k, (s, pts) in enumerate(chains):
        nxt = chains[(k + 1) % len(chains)][1][0]
        out.append((s, pts + [nxt.copy()]))
    return out


def _target_of(ob):
    """The piece's current boundary spacing, so a re-mesh keeps its density."""
    me = ob.data
    nface = {}
    for p in me.polygons:
        for k in p.edge_keys:
            nface[k] = nface.get(k, 0) + 1
    ls = sorted((me.vertices[a].co - me.vertices[b].co).length
                for (a, b), n in nface.items() if n == 1)
    if not ls:
        return bpy.context.scene.cd.resolution
    return max(0.004, ls[len(ls) // 2])


def remesh_piece(context, ob, segs, target=None):
    """Mesh ob again from outline segs (local X/Z, not re-centred), keeping
    its segment names. Returns False when the outline is unusable."""
    target = target or _target_of(ob)
    target, _ = patterns._cap_resolution(segs, target)
    pts2d, labels = patterns.resample_loop(segs, target)
    if len(pts2d) < 3:
        return False
    try:
        bm = patterns.panel_bmesh(pts2d, target, labels)
    except Exception as e:
        print("[clothing_design] Edit Pattern: meshing failed:", e)
        return False
    seg_verts = patterns.assign_segments(bm, pts2d, labels)
    me = ob.data
    # keep the side the piece faces: a mirrored piece's outline runs the other
    # way round and would come out facing backwards
    try:
        import bmesh as _bm
        old_y = sum(p.normal.y * p.area for p in me.polygons)
        bm.normal_update()
        new_y = sum(f.normal.y * f.calc_area() for f in bm.faces)
        if old_y * new_y < 0:
            _bm.ops.reverse_faces(bm, faces=bm.faces[:])
    except Exception:
        pass
    # The new geometry goes into the same mesh. Swapping in a new mesh and
    # deleting the old one while the tool ran crashed Blender in the next
    # depsgraph rebuild (build_materials, 2026-11-29); in place, no data-block
    # is created or freed and the material slots stay as they are.
    if me.users > 1:
        me = me.copy()
        ob.data = me
    bm.to_mesh(me)
    bm.free()
    me.update()
    for vg in list(ob.vertex_groups):
        if vg.name.startswith(patterns.SEG_PREFIX):
            ob.vertex_groups.remove(vg)
    seen = []
    for s, _ in segs:
        if s not in seen:
            seen.append(s)
    for s in seen:
        vg = ob.vertex_groups.new(name=patterns.SEG_PREFIX + s)
        idx = seg_verts.get(s, [])
        if idx:
            vg.add(idx, 1.0, 'REPLACE')
    ends = {}
    for s in seen:
        pts = [p for p, l in zip(pts2d, labels) if l == s]
        if len(pts) >= 2:
            ends[s] = [[pts[0].x, pts[0].y], [pts[-1].x, pts[-1].y]]
    ob["cd_seg_ends"] = json.dumps(ends)
    ob["cd_outline"] = json.dumps([[s, [[p.x, p.y] for p in pts]] for s, pts in segs])
    with props.muted():
        ob.cd.seg_order = ",".join(seen)
    patterns.apply_lines(ob, target)
    return True


# ---------------------------------------------------------------- linked twins

def twin_of(ob):
    """ob's linked symmetric twin (Mirror links them), or None."""
    tw = getattr(ob.cd, "twin", None)
    if tw is None or tw is ob or not tw.cd.is_pattern or tw.type != 'MESH':
        return None
    if getattr(tw.cd, "twin", None) is not ob:
        return None              # the link is one-way (the other was relinked): ignore
    return tw


def _twin_pt(p, flip):
    return Vector((-p.x, p.y)) if flip else p.copy()


def sync_twin(context, ob, segs):
    """Make ob's twin the mirror of ob: outline segs (ob's own, local X/Z),
    internal lines with their folds. Returns the twin's new segs, or None."""
    tw = twin_of(ob)
    if tw is None:
        return None
    flip = bool(ob.get("cd_twin_flip", True))
    # on the two legs (or arms) a twin has the same shape: the limbs' frames
    # are mirrored already. A pair mirrored on the torso and then put on the
    # legs (FreeSewing's Waralee) kept mirroring, and one leg came out
    # back to front
    if ob.cd.anchor in build.LIMB_ANCHORS and tw.cd.anchor in build.LIMB_ANCHORS:
        flip = False
    # keep the twin's own edge names (a preset's Front_R has side_R where
    # Front_L has side_L): its seams refer to them
    mine = set(patterns.segment_names(tw))

    def name_for(n):
        if n in mine:
            return n
        for a, b in (("_L", "_R"), ("_R", "_L"), ("Left", "Right"), ("Right", "Left")):
            if n.endswith(a) and n[:-len(a)] + b in mine:
                return n[:-len(a)] + b
        return n
    tsegs = [(name_for(n), [_twin_pt(p, flip) for p in pts]) for n, pts in segs]
    lines = [[n, [[(-q.x if flip else q.x), q.y] for q in ps]] for n, ps in patterns.lines_of(ob)]
    tw["cd_lines"] = json.dumps(lines)
    for k in list(ob.keys()):
        if k.startswith("cd_fold_"):
            tw[k] = ob[k]
    for k in list(tw.keys()):
        if k.startswith("cd_fold_") and k not in ob.keys():
            del tw[k]
    if not remesh_piece(context, tw, tsegs):
        return None
    # darts cut into ob: the twin's are sewn the same way
    have = {(s.seg_a, s.seg_b) for s in context.scene.cd.seams if s.obj_a is tw and s.obj_b is tw}
    for s in list(context.scene.cd.seams):
        if s.obj_a is ob and s.obj_b is ob and (s.seg_a, s.seg_b) not in have \
                and s.seg_a.endswith("_a") and s.seg_a[:-2] + "_b" == s.seg_b:
            add_dart_seam(context, tw, s.seg_a[:-2])
    return tsegs


ELASTIC_KEY = "cd_elastic_"


def set_elastic(ob, seg, ratio):
    """Make edge seg of ob elastic (ratio < 1: it pulls itself to that share
    of its length), or plain again (ratio None). Its linked twin too."""
    targets = [(ob, seg)]
    tw = twin_of(ob)
    if tw is not None:
        names = set(patterns.segment_names(tw)) | set(patterns.line_names(tw))
        t = seg
        if t not in names:
            for a, b in (("_L", "_R"), ("_R", "_L")):
                if seg.endswith(a) and seg[:-2] + b in names:
                    t = seg[:-2] + b
        if t in names:
            targets.append((tw, t))
    for o, s in targets:
        k = ELASTIC_KEY + s
        if ratio is None:
            if k in o.keys():
                del o[k]
        else:
            o[k] = float(ratio)
            try:
                o.id_properties_ui(k).update(min=0.3, max=1.0, soft_min=0.3, soft_max=1.0, step=1,
                                             description="Elastic edge: pulls itself to this share of "
                                                         "its cut length (Newton). 1 = not elastic")
            except Exception:
                pass


def flip_piece(context, ob):
    """Turn piece ob over (its outline and internal lines mirrored left to
    right, edge names and seams kept); its linked twin follows."""
    segs = [(n, [Vector((-p.x, p.y)) for p in pts]) for n, pts in outline_of(ob)]
    lines = [[n, [[-q.x, q.y] for q in ps]] for n, ps in patterns.lines_of(ob)]
    ob["cd_lines"] = json.dumps(lines)
    if not remesh_piece(context, ob, segs):
        return False
    sync_twin(context, ob, segs)
    return True


def link_twins(a, b, flip):
    with props.muted():
        a.cd.twin, b.cd.twin = b, a
    a["cd_twin_flip"] = b["cd_twin_flip"] = bool(flip)


def unlink_twin(ob):
    tw = getattr(ob.cd, "twin", None)
    with props.muted():
        ob.cd.twin = None
        if tw is not None and getattr(tw.cd, "twin", None) is ob:
            tw.cd.twin = None


# ---------------------------------------------------------------- darts, lines

def loop_area(segs):
    """Signed area of the outline (positive: counter-clockwise in X/Z)."""
    pts = [p for _, ps in segs for p in ps[:-1]]
    a = 0.0
    for i in range(len(pts)):
        p, q = pts[i], pts[(i + 1) % len(pts)]
        a += p.x * q.y - q.x * p.y
    return a * 0.5


def _fresh_name(segs, ob, base):
    taken = {n for n, _ in segs} | set(patterns.segment_names(ob)) | set(patterns.line_names(ob))
    taken |= {n for n, _ in patterns.lines_of(ob)}
    k = 1
    while "%s%d" % (base, k) in taken or "%s%d_a" % (base, k) in taken:
        k += 1
    return "%s%d" % (base, k)


def insert_dart(segs, ob, k, j, p, width=0.04, depth=0.10):
    """Cut a dart into segment k at point p (on the span after point j): a V
    of the given width at the edge and depth into the piece, its two legs new
    segments <dartN>_a / _b. The edge keeps its name on both sides of the
    dart, so its seams still run along all of it. Returns the dart's name
    (sew _a to _b), or None when the edge is too short there."""
    pts = segs[k][1]
    a, b = pts[j], pts[j + 1]
    tan = (b - a)
    if tan.length < 1e-9:
        return None
    tan.normalize()
    # inward: the outline runs counter-clockwise -> the inside is on the left
    left = Vector((-tan.y, tan.x))
    inward = left if loop_area(segs) > 0 else -left
    # where p sits along the segment, and room on both sides
    f, L = _fracs(pts)
    s = sum((pts[i + 1] - pts[i]).length for i in range(j)) + (p - a).length
    half = min(width * 0.5, s - 0.005, L - s - 0.005)
    if half < 0.004:
        return None

    def at(arc):
        acc = 0.0
        for i in range(len(pts) - 1):
            l = (pts[i + 1] - pts[i]).length
            if acc + l >= arc - 1e-12:
                return i, pts[i].lerp(pts[i + 1], 0.0 if l < 1e-12 else (arc - acc) / l)
            acc += l
        return len(pts) - 2, pts[-1].copy()

    i0, pl = at(s - half)
    i1, pr = at(s + half)
    apex = p + inward * depth
    name = _fresh_name(segs, ob, "dart")
    seg = segs[k][0]
    first = pts[:i0 + 1] + [pl]
    second = [pr] + pts[i1 + 1:]
    segs[k:k + 1] = [[seg, first], [name + "_a", [pl, apex]], [name + "_b", [apex, pr]], [seg, second]]
    return name


def add_dart_seam(context, ob, name):
    scn = context.scene
    with props.muted():
        s = scn.cd.seams.add()
        s.name = "%s.%s" % (ob.name, name)
        s.obj_a, s.seg_a, s.obj_b, s.seg_b = ob, name + "_a", ob, name + "_b"
        # the legs run boundary -> apex and apex -> boundary: paired reversed,
        # through the apex corner so the point closes
        s.flip, s.auto_flip, s.closed = True, False, True
    return s


def add_line(ob, pts, name=None):
    """Store an internal line (list of Vector2, piece local X/Z). Returns its name."""
    lines = [[n, [[q.x, q.y] for q in ps]] for n, ps in patterns.lines_of(ob)]
    name = name or _fresh_name([], ob, "line")
    lines.append([name, [[q.x, q.y] for q in pts]])
    ob["cd_lines"] = json.dumps(lines)
    # its fold (degrees; 0 = a plain line) and how firmly it holds
    ob["cd_fold_" + name] = 0.0
    ob["cd_fold_" + name + "_strength"] = 1.0
    try:
        ui = ob.id_properties_ui("cd_fold_" + name)
        ui.update(min=-180.0, max=180.0, soft_min=-180.0, soft_max=180.0, step=100,
                  description="Fold angle of this internal line in degrees: positive folds outward, "
                              "negative toward the body (Newton)")
        ob.id_properties_ui("cd_fold_" + name + "_strength").update(min=0.0, max=10.0)
    except Exception:
        pass
    patterns.apply_lines(ob)
    return name


def remove_line(ob, name):
    lines = [[n, [[q.x, q.y] for q in ps]] for n, ps in patterns.lines_of(ob) if n != name]
    ob["cd_lines"] = json.dumps(lines)
    patterns.apply_lines(ob)


def add_free_seam(context, oa, sa, ta, ob_, sb, tb):
    """A seam from part ta=(from, to) of oa's edge sa to part tb of ob_'s
    edge sb (Free Sewing). Direction: each range is taken the way it was
    dragged, so dragging both the same way round sews them that way."""
    scn = context.scene
    with props.muted():
        s = scn.cd.seams.add()
        s.name = "%s.%s - %s.%s" % (oa.name, sa, ob_.name, sb)
        s.obj_a, s.seg_a, s.obj_b, s.seg_b = oa, sa, ob_, sb
        s.a_from, s.a_to = sorted(ta)
        s.b_from, s.b_to = sorted(tb)
        # a side clicked rather than dragged has no direction: work it out
        whole = ((s.a_from < 1e-3 and s.a_to > 1 - 1e-3) or (s.b_from < 1e-3 and s.b_to > 1 - 1e-3))
        if whole:
            s.auto_flip = True
        else:
            s.flip = (ta[0] > ta[1]) != (tb[0] > tb[1])
            s.auto_flip = False
    return s


# ---------------------------------------------------------------- deformation

def _fracs(pts):
    d = [0.0]
    for a, b in zip(pts, pts[1:]):
        d.append(d[-1] + (b - a).length)
    L = d[-1] or 1.0
    return [x / L for x in d], d[-1]


def move_point(segs, k, i, delta):
    """Move point i of segment k by delta, in place (segs: list of [name, pts])."""
    n = len(segs)
    pts = segs[k][1]
    last = len(pts) - 1
    if i == 0 or i == last:
        # a corner: the end of one edge is the start of the next
        if i == 0:
            k_end, k_start = (k - 1) % n, k
        else:
            k_end, k_start = k, (k + 1) % n
        pe = segs[k_end][1]
        f, _ = _fracs(pe)
        for j in range(len(pe)):
            pe[j] = pe[j] + delta * f[j]
        ps = segs[k_start][1]
        f, _ = _fracs(ps)
        for j in range(len(ps)):
            ps[j] = ps[j] + delta * (1.0 - f[j])
        return
    f, L = _fracs(pts)
    R = 0.25
    for j in range(1, last):
        w = max(0.0, 1.0 - abs(f[j] - f[i]) / R)
        w = w * w * (3.0 - 2.0 * w)
        if j == i:
            w = 1.0
        pts[j] = pts[j] + delta * w


# ---------------------------------------------------------------- curves
# Marvelous Designer's Edit Curvature (C): drag an edge anywhere along it and
# it bows like a Bezier pulled by its middle handle, the corners staying put.

CURVE_MIN_PTS = 13


def resample(pts, n):
    """n points evenly spaced along the polyline pts (ends kept)."""
    f, L = _fracs(pts)
    if L < 1e-9 or n < 2:
        return [p.copy() for p in pts]
    out, j = [], 0
    for i in range(n):
        t = i / (n - 1)
        while j < len(f) - 2 and f[j + 1] < t:
            j += 1
        a, b = pts[j], pts[j + 1]
        span = f[j + 1] - f[j]
        out.append(a.lerp(b, 0.0 if span < 1e-12 else (t - f[j]) / span))
    out[0], out[-1] = pts[0].copy(), pts[-1].copy()
    return out


def curve_ready(segs, k):
    """Give edge k enough points to bend smoothly (a straight edge has two)."""
    pts = segs[k][1]
    if len(pts) < CURVE_MIN_PTS:
        segs[k][1] = resample(pts, CURVE_MIN_PTS)


def grab_param(pts, j, p):
    """Share of the edge's length at point p on span j."""
    f, L = _fracs(pts)
    if L < 1e-9:
        return 0.5
    return f[j] + (p - pts[j]).length / L


def bend_segment(pts, t0, delta):
    """pts moved so the point at share t0 moves by delta, ends fixed: the
    displacement of a quadratic Bezier whose handle is pulled (weight
    t(1-t), normalised to 1 at t0)."""
    t0 = max(0.06, min(0.94, t0))
    w0 = t0 * (1.0 - t0)
    f, _ = _fracs(pts)
    return [p + delta * (t * (1.0 - t) / w0) for p, t in zip(pts, f)]


def smooth_segment(pts, passes=6):
    """Marvelous Designer's Smooth Curve: kinks along an edge evened out
    (ends fixed), then spaced evenly again."""
    if len(pts) < 3:
        return [p.copy() for p in pts]
    q = [p.copy() for p in pts]
    for _ in range(passes):
        q = [q[0]] + [q[i] * 0.5 + (q[i - 1] + q[i + 1]) * 0.25 for i in range(1, len(q) - 1)] + [q[-1]]
    return resample(q, max(len(pts), CURVE_MIN_PTS))


def split_segment(segs, ob, k, j, p):
    """Add Point / Split Line (X): edge k cut in two at p (on span j); the
    new point is a corner, the second half a new edge. Returns its name."""
    name, pts = segs[k]
    if (p - pts[0]).length < 1e-4 or (p - pts[-1]).length < 1e-4:
        return None
    a = [q.copy() for q in pts[:j + 1]] + [p.copy()]
    b = [p.copy()] + [q.copy() for q in pts[j + 1:]]
    new = _fresh_name(segs, ob, name + "b")
    segs[k] = [name, a]
    segs.insert(k + 1, [new, b])
    return new


def find_mirror(segs, k, i, tol=0.003):
    """(k, i) of the point mirrored across x = 0, or None."""
    p = segs[k][1][i]
    if abs(p.x) < tol:
        return None
    best, bd = None, tol
    for kk, (_, pts) in enumerate(segs):
        for ii, q in enumerate(pts):
            d = math.hypot(q.x + p.x, q.y - p.y)
            if d < bd:
                best, bd = (kk, ii), d
    return best


def insert_point(segs, k, j, p):
    """Insert p after point j of segment k."""
    segs[k][1].insert(j + 1, p)


def remove_point(segs, k, i):
    pts = segs[k][1]
    if 0 < i < len(pts) - 1 and len(pts) > 2:
        pts.pop(i)
        return True
    return False


def seg_param(segs, k, j, p):
    """(edge name, share of its length) of point p on span j of outline
    segment k. An edge split by a dart counts as one, in outline order."""
    name = segs[k][0]
    total, before = 0.0, 0.0
    for kk, (n, pts) in enumerate(segs):
        if n != name:
            continue
        L = sum((b - a).length for a, b in zip(pts, pts[1:]))
        if kk < k:
            before += L
        elif kk == k:
            pts = segs[k][1]
            before += sum((pts[i + 1] - pts[i]).length for i in range(j)) + (p - pts[j]).length
        total += L
    return name, (before / total if total > 1e-9 else 0.0)


def seg_points(segs, name, t0, t1, n=24):
    """Points along edge name from share t0 to t1 (for drawing a range)."""
    parts = [pts for nn, pts in segs if nn == name]
    flat = []
    for pts in parts:
        flat.append(pts)
    total = sum((b - a).length for pts in flat for a, b in zip(pts, pts[1:]))
    if total < 1e-9:
        return []

    def at(s):
        acc = 0.0
        for pts in flat:
            for a, b in zip(pts, pts[1:]):
                l = (b - a).length
                if acc + l >= s - 1e-12:
                    return a.lerp(b, 0.0 if l < 1e-12 else (s - acc) / l)
                acc += l
        return flat[-1][-1]
    lo, hi = sorted((t0, t1))
    return [at(total * (lo + (hi - lo) * i / n)) for i in range(n + 1)]


def line_param(pts, p):
    s, d = patterns._poly_param(pts, p)
    total = sum((b - a).length for a, b in zip(pts, pts[1:]))
    return (s / total if total > 1e-9 else 0.0), d


# ---------------------------------------------------------------- the tool

def _w2r(region, rv3d, p):
    from bpy_extras.view3d_utils import location_3d_to_region_2d
    return location_3d_to_region_2d(region, rv3d, p)


class _PatternTool:
    """The 2D pattern tool: Edit Pattern and Edit Sewing are two operators
    on it. (Edit Sewing was a subclass of the registered Edit Pattern
    operator; registering it broke Edit Pattern's own registration - its
    button did nothing, poll() False. A plain mixin shared by both avoids it.)"""

    @classmethod
    def poll(cls, context):
        return (context.area is not None and context.area.type == 'VIEW_3D'
                and any(o.cd.is_pattern for o in context.scene.objects))

    # -- data
    def _load(self, context):
        self.pieces = {}
        for ob in context.scene.objects:
            if ob.cd.is_pattern and ob.type == 'MESH' and ob.visible_get():
                try:
                    segs = outline_of(ob)
                except Exception:
                    segs = []
                if segs:
                    self.pieces[ob.name] = [[n, pts] for n, pts in segs]

    def _world(self, ob, p):
        return ob.matrix_world @ Vector((p.x, 0.0, p.y))

    def _local(self, ob, region, rv3d, mx, my):
        from bpy_extras.view3d_utils import region_2d_to_location_3d
        depth = ob.matrix_world.translation
        w = region_2d_to_location_3d(region, rv3d, (mx, my), depth)
        l = ob.matrix_world.inverted() @ w
        return Vector((l.x, l.z))

    def _hit(self, context, mx, my):
        region, rv3d = context.region, context.region_data
        best, bd = None, HIT_PX
        for name, segs in self.pieces.items():
            ob = bpy.data.objects.get(name)
            if ob is None:
                continue
            for k, (_, pts) in enumerate(segs):
                for i, p in enumerate(pts):
                    if i == len(pts) - 1:
                        continue          # the next segment's start
                    s = _w2r(region, rv3d, self._world(ob, p))
                    if s is None:
                        continue
                    d = math.hypot(s.x - mx, s.y - my)
                    if d < bd:
                        best, bd = (name, k, i), d
        return best

    def _hit_edge(self, context, mx, my):
        region, rv3d = context.region, context.region_data
        best, bd = None, HIT_PX
        for name, segs in self.pieces.items():
            ob = bpy.data.objects.get(name)
            if ob is None:
                continue
            for k, (_, pts) in enumerate(segs):
                for j in range(len(pts) - 1):
                    a = _w2r(region, rv3d, self._world(ob, pts[j]))
                    b = _w2r(region, rv3d, self._world(ob, pts[j + 1]))
                    if a is None or b is None:
                        continue
                    ab = b - a
                    t = max(0.0, min(1.0, (Vector((mx, my)) - a).dot(ab) / max(ab.length_squared, 1e-9)))
                    q = a + ab * t
                    d = math.hypot(q.x - mx, q.y - my)
                    if d < bd:
                        lp = pts[j].lerp(pts[j + 1], t)
                        best, bd = (name, k, j, lp), d
        return best

    def _hit_sewable(self, context, mx, my):
        """(piece, edge or line name, share along it, is_line) under the mouse."""
        best, bd = None, HIT_PX
        e = self._hit_edge(context, mx, my)
        region, rv3d = context.region, context.region_data
        if e:
            name, k, j, lp = e
            ob = bpy.data.objects.get(name)
            s = _w2r(region, rv3d, self._world(ob, lp))
            bd = math.hypot(s.x - mx, s.y - my) if s else HIT_PX
            sn, t = seg_param(self.pieces[name], k, j, lp)
            best = (name, sn, t, False)
        for name in self.pieces:
            ob = bpy.data.objects.get(name)
            if ob is None:
                continue
            for ln, pts in patterns.lines_of(ob):
                p = self._local(ob, region, rv3d, mx, my)
                t, d = line_param(pts, p)
                q = seg_points([(ln, pts)], ln, t, t, 1)[0]
                s = _w2r(region, rv3d, self._world(ob, q))
                if s is None:
                    continue
                dd = math.hypot(s.x - mx, s.y - my)
                if dd < bd:
                    best, bd = (name, ln, t, True), dd
        return best

    def _range_pts(self, ob, sn, t0, t1, is_line):
        if is_line:
            pts = dict(patterns.lines_of(ob)).get(sn)
            return seg_points([(sn, pts)], sn, t0, t1) if pts else []
        return seg_points(self.pieces.get(ob.name, []), sn, t0, t1)

    # -- existing seams (Edit Sewing)
    def _is_line(self, ob, seg):
        return seg not in {n for n, _ in self.pieces.get(ob.name, [])} and \
            seg in {n for n, _ in patterns.lines_of(ob)}

    def _seam_sides(self, s):
        out = []
        for ob, seg, t0, t1 in ((s.obj_a, s.seg_a, s.a_from, s.a_to), (s.obj_b, s.seg_b, s.b_from, s.b_to)):
            if ob is None or ob.name not in self.pieces:
                return None
            pts = self._range_pts(ob, seg, t0, t1, self._is_line(ob, seg))
            if len(pts) < 2:
                return None
            out.append((ob, pts))
        return out

    def _seam_under(self, context, mx, my):
        """Index of the seam whose sewn part is under the mouse, or None."""
        h = self._hit_sewable(context, mx, my)
        if not h:
            return None
        name, sn, t, _ = h
        best, span = None, 9.0
        for k, s in enumerate(context.scene.cd.seams):
            for ob, seg, t0, t1 in ((s.obj_a, s.seg_a, s.a_from, s.a_to), (s.obj_b, s.seg_b, s.b_from, s.b_to)):
                if ob is None or ob.name != name or seg != sn:
                    continue
                lo, hi = min(t0, t1), max(t0, t1)
                if lo - 0.02 <= t <= hi + 0.02 and hi - lo < span:
                    best, span = k, hi - lo
        return best

    def _seam_obs(self, s):
        return [o for o in (s.obj_a, s.obj_b) if o is not None]

    def _delete_seam(self, context, k):
        scn = context.scene
        s = scn.cd.seams[k]
        obs = self._seam_obs(s)
        label = "%s.%s - %s.%s" % (s.obj_a.name if s.obj_a else "?", s.seg_a, s.obj_b.name if s.obj_b else "?", s.seg_b)
        scn.cd.seams.remove(k)
        scn.cd.active_seam = min(scn.cd.active_seam, max(0, len(scn.cd.seams) - 1))
        for g in {o.cd.garment for o in obs}:
            self._rebuild(context, next(o for o in obs if o.cd.garment == g))
        self.report({'INFO'}, "Removed seam %s" % label)

    def _flip_seam(self, context, k):
        s = context.scene.cd.seams[k]
        with props.muted():
            s.flip = not s.flip
            s.auto_flip = False
        obs = self._seam_obs(s)
        if obs:
            self._rebuild(context, obs[0])
        self.report({'INFO'}, "Seam direction flipped")

    def _draw_seams(self, context, sh):
        from .pattern_overlay import PALETTE
        region, rv3d = context.region, context.region_data
        for k, s in enumerate(context.scene.cd.seams):
            sides = self._seam_sides(s)
            if not sides:
                continue
            hot = k == self._hover_seam
            c = PALETTE[k % len(PALETTE)]
            col = (1.0, 1.0, 1.0, 1.0) if hot else (c[0], c[1], c[2], 1.0 if s.enabled else 0.35)
            mids = []
            for ob, pts in sides:
                scr = [_w2r(region, rv3d, self._world(ob, p)) for p in pts]
                seg = []
                for a, b in zip(scr, scr[1:]):
                    if a is not None and b is not None:
                        seg += [(a.x, a.y), (b.x, b.y)]
                if seg:
                    gpu.state.line_width_set(6.0 if hot else 3.5)
                    sh.uniform_float("color", col)
                    batch_for_shader(sh, 'LINES', {"pos": seg}).draw(sh)
                m = scr[len(scr) // 2]
                if m is not None:
                    mids.append((m.x, m.y))
            if len(mids) == 2:
                gpu.state.line_width_set(2.0 if hot else 1.0)
                sh.uniform_float("color", (col[0], col[1], col[2], 0.9 if hot else 0.45))
                batch_for_shader(sh, 'LINES', {"pos": mids}).draw(sh)

    def _rebuild(self, context, ob):
        scn = context.scene
        if not scn.cd.live_sync:
            return
        g = bpy.data.objects.get(build.GARMENT_PREFIX + ob.cd.garment)
        if g is not None and build.is_locked(g):
            self.report({'INFO'}, "Pattern changed; the garment is sewn, so it was not rebuilt "
                                  "(Unsew, or use Live Drape to see it)")
            return
        prev = scn.cd.garment_name
        try:
            scn.cd.garment_name = ob.cd.garment
            build.sync_garment(context, None, ob.cd.garment)
        except Exception as e:
            print("[clothing_design] Edit Pattern: rebuild failed:", e)
        finally:
            scn.cd.garment_name = prev

    def _commit(self, context, name):
        ob = bpy.data.objects.get(name)
        if ob is None:
            return
        segs = [(n, [p.copy() for p in pts]) for n, pts in self.pieces[name]]
        if not remesh_piece(context, ob, segs):
            self.report({'WARNING'}, "That outline could not be meshed; it was not applied")
            self._load(context)
            return False
        self._after_edit(context, ob, segs)
        return True

    def _after_edit(self, context, ob, segs=None):
        """The linked twin follows (Mirror links them), then rebuild."""
        if segs is None:
            segs = [(n, [p.copy() for p in pts]) for n, pts in self.pieces.get(ob.name, [])]
        tw = twin_of(ob)
        tsegs = sync_twin(context, ob, segs) if (tw is not None and segs) else None
        if tsegs is not None:
            self.pieces[tw.name] = [[n, pts] for n, pts in tsegs]
        self._rebuild(context, ob)
        if tsegs is not None and tw.cd.garment != ob.cd.garment:
            self._rebuild(context, tw)

    # -- the extra modes
    def _cut_dart(self, context, mx, my):
        e = self._hit_edge(context, mx, my)
        if not e:
            return
        name, k, j, lp = e
        ob = bpy.data.objects.get(name)
        segs = self.pieces[name]
        before = [[n, [q.copy() for q in pts]] for n, pts in segs]
        allp = [p for _, ps in segs for p in ps]
        size = min(max(p.x for p in allp) - min(p.x for p in allp),
                   max(p.y for p in allp) - min(p.y for p in allp))
        scn = context.scene
        width = max(scn.cd.dart_width, 3.0 * _target_of(ob))
        dart = insert_dart(segs, ob, k, j, lp, width, min(scn.cd.dart_depth, 0.45 * size))
        if dart is None:
            self.report({'WARNING'}, "No room for a dart there")
            return
        add_dart_seam(context, ob, dart)
        if not self._commit(context, name):
            scn.cd.seams.remove(len(scn.cd.seams) - 1)
            self.pieces[name] = before
            return
        self.report({'INFO'}, "Dart %s cut and sewn" % dart)

    def _sew_click(self, context, event, mx, my):
        h = self._hit_sewable(context, mx, my)
        if not h:
            return False
        name, sn, t, is_line = h
        self._sew_drag = (name, sn, t, t, is_line)
        return True

    def _sew_release(self, context):
        name, sn, t0, t1, is_line = self._sew_drag
        self._sew_drag = None
        if abs(t1 - t0) < 0.04:
            t0, t1 = 0.0, 1.0           # a click: all of the edge
        rng = (name, sn, t0, t1, is_line)
        if self._sew_a is None:
            self._sew_a = rng
            return
        a, self._sew_a = self._sew_a, None
        if a[0] == rng[0] and a[1] == rng[1]:
            self.report({'WARNING'}, "Pick two different edges")
            return
        oa, ob_ = bpy.data.objects.get(a[0]), bpy.data.objects.get(rng[0])
        add_free_seam(context, oa, a[1], (a[2], a[3]), ob_, rng[1], (rng[2], rng[3]))
        self._rebuild(context, oa)
        if ob_.cd.garment != oa.cd.garment:
            self._rebuild(context, ob_)
        self.report({'INFO'}, "Sewed %s.%s to %s.%s" % (a[0], a[1], rng[0], rng[1]))

    def _line_click(self, context, mx, my):
        region, rv3d = context.region, context.region_data
        if self._line_start is None:
            # the piece under the mouse: inside its outline
            for name, segs in self.pieces.items():
                ob = bpy.data.objects.get(name)
                p = self._local(ob, region, rv3d, mx, my)
                poly = [(q.x, q.y) for _, ps in segs for q in ps[:-1]]
                if patterns._point_in_poly(p.x, p.y, poly):
                    self._line_start = (name, p)
                    return
            return
        name, p0 = self._line_start
        self._line_start = None
        ob = bpy.data.objects.get(name)
        p1 = self._local(ob, region, rv3d, mx, my)
        if (p1 - p0).length < 0.01:
            return
        ln = add_line(ob, [p0, p1])
        if twin_of(ob) is not None:
            self._after_edit(context, ob)
        self.report({'INFO'}, "Internal line %s on %s - sew it with F" % (ln, name))

    def _line_delete(self, context, mx, my):
        h = self._hit_sewable(context, mx, my)
        if h and h[3]:
            name, ln = h[0], h[1]
            ob = bpy.data.objects.get(name)
            remove_line(ob, ln)
            scn = context.scene
            tw = twin_of(ob)
            for i in reversed(range(len(scn.cd.seams))):
                s = scn.cd.seams[i]
                for o in (ob, tw):
                    if o is not None and ((s.obj_a is o and s.seg_a == ln) or (s.obj_b is o and s.seg_b == ln)):
                        scn.cd.seams.remove(i)
                        break
            self._after_edit(context, ob)

    # -- drawing
    def _draw(self, context):
        if context.area != self._area:
            return
        region, rv3d = context.region, context.region_data
        sh = gpu.shader.from_builtin('UNIFORM_COLOR')
        gpu.state.blend_set('ALPHA')
        corners, curve, lines = [], [], []
        for name, segs in self.pieces.items():
            ob = bpy.data.objects.get(name)
            if ob is None:
                continue
            for k, (_, pts) in enumerate(segs):
                scr = [_w2r(region, rv3d, self._world(ob, p)) for p in pts]
                for a, b in zip(scr, scr[1:]):
                    if a is not None and b is not None:
                        lines += [(a.x, a.y), (b.x, b.y)]
                for i, s in enumerate(scr[:-1]):
                    if s is None:
                        continue
                    (corners if i == 0 else curve).append((s.x, s.y))
        if lines:
            gpu.state.line_width_set(1.5)
            sh.uniform_float("color", (1.0, 1.0, 1.0, 0.55))
            batch_for_shader(sh, 'LINES', {"pos": lines}).draw(sh)
        if curve:
            gpu.state.point_size_set(6.0)
            sh.uniform_float("color", (0.75, 0.85, 1.0, 0.9))
            batch_for_shader(sh, 'POINTS', {"pos": curve}).draw(sh)
        if corners:
            gpu.state.point_size_set(10.0)
            sh.uniform_float("color", (1.0, 0.85, 0.2, 1.0))
            batch_for_shader(sh, 'POINTS', {"pos": corners}).draw(sh)
        # elastic edges, in magenta
        elines = []
        for name, segs in self.pieces.items():
            ob = bpy.data.objects.get(name)
            if ob is None:
                continue
            for n, pts in list(segs) + patterns.lines_of(ob):
                if (ELASTIC_KEY + n) not in ob.keys():
                    continue
                scr = [_w2r(region, rv3d, self._world(ob, p)) for p in pts]
                for a, b in zip(scr, scr[1:]):
                    if a is not None and b is not None:
                        elines += [(a.x, a.y), (b.x, b.y)]
        if elines:
            gpu.state.line_width_set(4.0)
            sh.uniform_float("color", (1.0, 0.25, 0.85, 0.95))
            batch_for_shader(sh, 'LINES', {"pos": elines}).draw(sh)
        # internal lines
        ilines = []
        for name in self.pieces:
            ob = bpy.data.objects.get(name)
            if ob is None:
                continue
            for _, pts in patterns.lines_of(ob):
                scr = [_w2r(region, rv3d, self._world(ob, p)) for p in pts]
                for a, b in zip(scr, scr[1:]):
                    if a is not None and b is not None:
                        ilines += [(a.x, a.y), (b.x, b.y)]
        if self._line_start is not None:
            name, p0 = self._line_start
            ob = bpy.data.objects.get(name)
            a = _w2r(region, rv3d, self._world(ob, p0)) if ob else None
            if a is not None:
                ilines += [(a.x, a.y), self._mouse]
        if ilines:
            gpu.state.line_width_set(2.0)
            sh.uniform_float("color", (0.3, 1.0, 0.9, 0.9))
            batch_for_shader(sh, 'LINES', {"pos": ilines}).draw(sh)
        if self.mode == 'SEW':
            self._draw_seams(context, sh)
        # free sewing: the first side picked and the range being dragged
        for rng, col in ((self._sew_a, (1.0, 0.55, 0.1, 1.0)), (self._sew_drag, (1.0, 0.9, 0.2, 1.0))):
            if not rng:
                continue
            name, sn, t0, t1, is_line = rng
            ob = bpy.data.objects.get(name)
            if ob is None:
                continue
            pts = self._range_pts(ob, sn, t0, t1, is_line)
            scr = [_w2r(region, rv3d, self._world(ob, p)) for p in pts]
            seg = []
            for a, b in zip(scr, scr[1:]):
                if a is not None and b is not None:
                    seg += [(a.x, a.y), (b.x, b.y)]
            if seg:
                gpu.state.line_width_set(5.0)
                sh.uniform_float("color", col)
                batch_for_shader(sh, 'LINES', {"pos": seg}).draw(sh)
        he = self._hover_edge if self._curve is None else self._curve[:2]
        if self.mode == 'CURVE' and he:
            name, k = he[0], he[1]
            ob = bpy.data.objects.get(name)
            if ob is not None and name in self.pieces and k < len(self.pieces[name]):
                scr = [_w2r(region, rv3d, self._world(ob, p)) for p in self.pieces[name][k][1]]
                seg = []
                for a, b in zip(scr, scr[1:]):
                    if a is not None and b is not None:
                        seg += [(a.x, a.y), (b.x, b.y)]
                if seg:
                    gpu.state.line_width_set(5.0)
                    sh.uniform_float("color", (0.35, 0.8, 1.0, 1.0))
                    batch_for_shader(sh, 'LINES', {"pos": seg}).draw(sh)
        hl = self._drag or self._hover
        if hl and self.mode == 'EDIT':
            name, k, i = hl[:3]
            ob = bpy.data.objects.get(name)
            if ob is not None and name in self.pieces:
                s = _w2r(region, rv3d, self._world(ob, self.pieces[name][k][1][i]))
                if s is not None:
                    gpu.state.point_size_set(14.0)
                    sh.uniform_float("color", (1.0, 0.3, 0.2, 1.0))
                    batch_for_shader(sh, 'POINTS', {"pos": [(s.x, s.y)]}).draw(sh)
        gpu.state.point_size_set(1.0)
        gpu.state.line_width_set(1.0)
        gpu.state.blend_set('NONE')
        blf.size(0, 12)
        blf.color(0, 1, 1, 1, 0.9)
        blf.position(0, 20, 20, 0)
        if self.mode == 'SEW':
            if self._sew_a:
                msg = "Sew: now the second edge - click it (all of it) or drag along it (a part) | Esc: drop"
            else:
                msg = ("Sew: click an edge (or drag along a part of it), then the edge it sews to | "
                       "over a seam: X delete, R flip | %s"
                       % ("Esc: done" if self._sew_only else "F / Esc: back to editing"))
        elif self.mode == 'CURVE':
            msg = ("Curve: drag an edge to bend it | X: add a corner there (split the edge) | "
                   "V: smooth the edge | C / Esc: back to editing")
        elif self.mode == 'LINE':
            msg = ("Internal Line: click the start and the end inside a piece | X over a line: delete | "
                   "L / Esc: back to editing")
        else:
            msg = ("Edit Pattern: drag points | Shift+click edge: add | X: remove | S: symmetry %s | "
                   "Ctrl: snap | C: curves | D: dart | E: elastic edge | F: free sew | L: internal line | Esc: done"
                   % ("ON" if self.sym else "off"))
        blf.draw(0, msg)

    # -- modal
    def invoke(self, context, event):
        # one at a time: pressing Edit again while it ran stacked a second
        # copy of the tool, both re-meshing the same piece
        if RUNNING.get("edit"):
            self.report({'INFO'}, "Edit Pattern is already running (Esc in the view ends it)")
            return {'CANCELLED'}
        if RUNNING.get("pick"):
            self.report({'INFO'}, "Select Piece is running: press Esc in its view first")
            return {'CANCELLED'}
        self._area = context.area
        self._load(context)
        if not self.pieces:
            self.report({'ERROR'}, "No pattern pieces to edit")
            return {'CANCELLED'}
        self._hover = None
        self._drag = None
        self.sym = False
        self.mode = 'EDIT'
        self._sew_a = None
        self._sew_drag = None
        self._line_start = None
        self._mouse = (0, 0)
        self._hover_seam = None
        self._sew_only = False
        self._curve = None
        self._hover_edge = None
        self._handle =bpy.types.SpaceView3D.draw_handler_add(self._draw, (context,), 'WINDOW', 'POST_PIXEL')
        RUNNING["edit"] = True
        context.window_manager.modal_handler_add(self)
        context.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def _finish(self, context):
        RUNNING["edit"] = False
        if self._handle is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self._handle, 'WINDOW')
            self._handle = None
        if self._area:
            self._area.tag_redraw()

    def _in_region(self, context, event):
        r = context.region
        return r is not None and 0 <= event.mouse_region_x < r.width and 0 <= event.mouse_region_y < r.height

    def modal(self, context, event):
        if context.area != self._area:
            return {'PASS_THROUGH'}
        mx, my = event.mouse_region_x, event.mouse_region_y
        if self._drag is not None:
            name, k, i, start, orig = self._drag
            if event.type == 'MOUSEMOVE':
                ob = bpy.data.objects.get(name)
                p = self._local(ob, context.region, context.region_data, mx, my)
                if event.ctrl:
                    sn = context.scene.cd.draw_snap or 0.01
                    p = Vector((round(p.x / sn) * sn, round(p.y / sn) * sn))
                delta = p - start
                segs = [[n, [q.copy() for q in pts]] for n, pts in orig]
                move_point(segs, k, i, delta)
                if self.sym:
                    mi = find_mirror(orig, k, i)
                    if mi is not None:
                        move_point(segs, mi[0], mi[1], Vector((-delta.x, delta.y)))
                self.pieces[name] = segs
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                self._drag = None
                self._commit(context, name)
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.type in {'RIGHTMOUSE', 'ESC'} and event.value == 'PRESS':
                self.pieces[name] = orig
                self._drag = None
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            return {'RUNNING_MODAL'}

        self._mouse = (mx, my)
        # free sewing: a range being dragged along an edge
        if self._sew_drag is not None:
            if event.type == 'MOUSEMOVE':
                h = self._hit_sewable(context, mx, my)
                name, sn, t0, t1, il = self._sew_drag
                if h and h[0] == name and h[1] == sn:
                    self._sew_drag = (name, sn, t0, h[2], il)
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                self._sew_release(context)
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.type in {'RIGHTMOUSE', 'ESC'} and event.value == 'PRESS':
                self._sew_drag = None
                context.area.tag_redraw()
            return {'RUNNING_MODAL'}

        # Edit Curvature: an edge being bent
        if self._curve is not None:
            name, k, t0, start, orig = self._curve
            if event.type == 'MOUSEMOVE':
                ob = bpy.data.objects.get(name)
                p = self._local(ob, context.region, context.region_data, mx, my)
                segs = [[n, [q.copy() for q in pts]] for n, pts in orig]
                segs[k][1] = bend_segment(orig[k][1], t0, p - start)
                self.pieces[name] = segs
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                self._curve = None
                self._commit(context, name)
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.type in {'RIGHTMOUSE', 'ESC'} and event.value == 'PRESS':
                self._load(context)
                self._curve = None
                context.area.tag_redraw()
            return {'RUNNING_MODAL'}

        if not self._in_region(context, event):
            return {'PASS_THROUGH'}

        if self.mode == 'CURVE':
            return self._curve_modal(context, event, mx, my)

        if self.mode in {'SEW', 'LINE'}:
            if event.type == 'MOUSEMOVE':
                if self.mode == 'SEW':
                    self._hover_seam = self._seam_under(context, mx, my)
                context.area.tag_redraw()
                return {'PASS_THROUGH'}
            if self.mode == 'SEW' and self._sew_a is None and event.value == 'PRESS' \
                    and event.type in {'X', 'DEL', 'R', 'BACK_SPACE'}:
                k = self._seam_under(context, mx, my)
                if k is not None:
                    if event.type == 'R':
                        self._flip_seam(context, k)
                    else:
                        self._delete_seam(context, k)
                    self._hover_seam = self._seam_under(context, mx, my)
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
                if self.mode == 'SEW':
                    if self._sew_click(context, event, mx, my):
                        context.area.tag_redraw()
                        return {'RUNNING_MODAL'}
                    return {'PASS_THROUGH'}
                self._line_click(context, mx, my)
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if self.mode == 'LINE' and event.type in {'X', 'DEL'} and event.value == 'PRESS':
                self._line_delete(context, mx, my)
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            leave = {'ESC', 'RIGHTMOUSE', 'F' if self.mode == 'SEW' else 'L'}
            if event.type in leave and event.value == 'PRESS':
                if self.mode == 'SEW' and self._sew_a is not None and event.type != 'F':
                    self._sew_a = None             # drop the half-picked seam first
                elif self.mode == 'LINE' and self._line_start is not None and event.type != 'L':
                    self._line_start = None
                elif self.mode == 'SEW' and self._sew_only and event.type in {'ESC', 'RIGHTMOUSE'}:
                    self._finish(context)          # opened as Edit Sewing: done
                    return {'FINISHED'}
                else:
                    self.mode, self._sew_a, self._line_start = 'EDIT', None, None
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            return {'PASS_THROUGH'}

        if event.type == 'F' and event.value == 'PRESS':
            self.mode = 'SEW'
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'L' and event.value == 'PRESS':
            self.mode = 'LINE'
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'C' and event.value == 'PRESS' and not event.ctrl:
            self.mode = 'CURVE'
            self._hover_edge = self._hit_edge(context, mx, my)
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'D' and event.value == 'PRESS':
            self._cut_dart(context, mx, my)
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'E' and event.value == 'PRESS':
            e = self._hit_edge(context, mx, my)
            h = None if e else self._hit_sewable(context, mx, my)
            if h and h[3]:
                # an internal line: gathering along it (shirring)
                name, seg = h[0], h[1]
                ob = bpy.data.objects.get(name)
                on = (ELASTIC_KEY + seg) in ob.keys()
                set_elastic(ob, seg, None if on else 0.6)
                self.report({'INFO'}, "%s.%s %s" % (name, seg, "no longer gathers" if on else
                                                    "gathers (pulled to 60%% of its length; change it in the "
                                                    "piece panel)"))
                context.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if e:
                name, k, j, lp = e
                ob = bpy.data.objects.get(name)
                seg = self.pieces[name][k][0]
                on = (ELASTIC_KEY + seg) in ob.keys()
                set_elastic(ob, seg, None if on else 0.8)
                self.report({'INFO'}, "%s.%s %s" % (name, seg, "is plain again" if on else
                                                    "is elastic (80%% of its length; change it in the piece panel)"))
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'MOUSEMOVE':
            h = self._hit(context, mx, my)
            if h != self._hover:
                self._hover = h
                context.area.tag_redraw()
            return {'PASS_THROUGH'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            if event.shift:
                e = self._hit_edge(context, mx, my)
                if e:
                    name, k, j, lp = e
                    insert_point(self.pieces[name], k, j, lp)
                    self._commit(context, name)
                    context.area.tag_redraw()
                    return {'RUNNING_MODAL'}
                return {'PASS_THROUGH'}
            h = self._hit(context, mx, my)
            if h:
                name, k, i = h
                ob = bpy.data.objects.get(name)
                orig = [[n, [q.copy() for q in pts]] for n, pts in self.pieces[name]]
                start = orig[k][1][i].copy()
                self._drag = (name, k, i, start, orig)
                return {'RUNNING_MODAL'}
            return {'PASS_THROUGH'}
        if event.type in {'X', 'DEL'} and event.value == 'PRESS' and self._hover:
            name, k, i = self._hover
            if remove_point(self.pieces[name], k, i):
                self._hover = None
                self._commit(context, name)
                context.area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'S' and event.value == 'PRESS':
            self.sym = not self.sym
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            self._finish(context)
            return {'FINISHED'}
        return {'PASS_THROUGH'}

    def _edge_sewn(self, context, name, seg):
        ob = bpy.data.objects.get(name)
        return any((s.obj_a is ob and s.seg_a == seg) or (s.obj_b is ob and s.seg_b == seg)
                   for s in context.scene.cd.seams)

    def _curve_modal(self, context, event, mx, my):
        """Marvelous Designer's curve tools: Edit Curvature (drag an edge to
        bow it), Add Point / Split Line (X) and Smooth Curve (V)."""
        if event.type == 'MOUSEMOVE':
            self._hover_edge = self._hit_edge(context, mx, my)
            context.area.tag_redraw()
            return {'PASS_THROUGH'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            e = self._hit_edge(context, mx, my)
            if not e:
                return {'PASS_THROUGH'}
            name, k, j, lp = e
            ob = bpy.data.objects.get(name)
            orig = [[n, [q.copy() for q in pts]] for n, pts in self.pieces[name]]
            t0 = grab_param(orig[k][1], j, lp)
            curve_ready(orig, k)
            self._curve = (name, k, t0, lp.copy(), orig)
            return {'RUNNING_MODAL'}
        if event.type in {'X', 'V'} and event.value == 'PRESS':
            e = self._hit_edge(context, mx, my)
            if e:
                name, k, j, lp = e
                ob = bpy.data.objects.get(name)
                segs = self.pieces[name]
                seg = segs[k][0]
                if event.type == 'V':
                    segs[k][1] = smooth_segment(segs[k][1])
                    self._commit(context, name)
                    self.report({'INFO'}, "%s.%s smoothed" % (name, seg))
                elif self._edge_sewn(context, name, seg):
                    self.report({'WARNING'}, "%s.%s is sewn: delete its seam (F, X over it) before "
                                             "splitting it" % (name, seg))
                else:
                    before = [[n, [q.copy() for q in pts]] for n, pts in segs]
                    new = split_segment(segs, ob, k, j, lp)
                    if new is None:
                        self.report({'INFO'}, "Too close to a corner")
                    elif self._commit(context, name):
                        self.report({'INFO'}, "%s.%s split: new corner, the rest is edge %s" % (name, seg, new))
                    else:
                        self.pieces[name] = before
                self._hover_edge = self._hit_edge(context, mx, my)
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type in {'C', 'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            self.mode = 'EDIT'
            self._hover_edge = None
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}
        return {'PASS_THROUGH'}

    def cancel(self, context):
        self._finish(context)


class CD_OT_edit_pattern(_PatternTool, Operator):
    bl_idname = "cd.edit_pattern"
    bl_label = "Edit Pattern"
    bl_description = ("Edit the pattern pieces' outlines in this view: drag corners and curve points, "
                      "Shift+click an edge to add a point, X removes one, S symmetric, Ctrl snaps, "
                      "C curves (drag an edge to bend it, X splits it, V smooths it), "
                      "D cuts a dart, F free sewing (click or drag along two edges), "
                      "L draws an internal line. Esc when done. The garment follows")
    bl_options = {'REGISTER', 'UNDO'}


class CD_OT_edit_sewing(_PatternTool, Operator):
    """Marvelous Designer's sewing tools in the pattern view: Segment and
    Free Sewing to make seams, Edit Sewing to see, delete and flip them."""
    bl_idname = "cd.edit_sewing"
    bl_label = "Edit Sewing"
    bl_description = ("Sew pattern pieces together in this view: click an edge (or drag along part of "
                      "it), then the edge it sews to. Every seam is drawn in its colour; over one, X "
                      "deletes it and R flips its direction. Esc when done")
    bl_options = {'REGISTER', 'UNDO'}

    def invoke(self, context, event):
        r = _PatternTool.invoke(self, context, event)
        if 'RUNNING_MODAL' in r:
            self.mode = 'SEW'
            self._sew_only = True
        return r


CLASSES = (CD_OT_edit_pattern, CD_OT_edit_sewing)


from bpy.app.handlers import persistent


@persistent
def _reset_running(*_):
    # a file loaded while a tool ran: the tool is gone, its flag must go too
    RUNNING["edit"] = RUNNING["pick"] = False


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    RUNNING["edit"] = RUNNING["pick"] = False
    if _reset_running not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_reset_running)


def unregister():
    if _reset_running in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_reset_running)
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
