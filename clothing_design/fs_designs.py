# Assembly of FreeSewing designs whose construction the generic import cannot
# guess: where each piece goes on the body and what sews to what.
import json
import math
import bpy
from mathutils import Vector

SELF_SEW_KEY = "cd_self_sew"     # garment flag: self-collision while sewing too
DESIGN_KEY = "cd_design"         # garment: the known design it was assembled as


def detect(filepath, pieces):
    """Name of a known design for this SVG, or None."""
    name = bpy.path.basename(filepath).lower()
    titles = {p["name"].lower().replace("_", "") for p in pieces}
    if "waralee" in name or ({"pants", "strapfront", "strapback"} <= titles):
        return "waralee"
    return None


def _remove_piece(context, ob):
    scn = context.scene
    for i in reversed(range(len(scn.cd.seams))):
        s = scn.cd.seams[i]
        if s.obj_a is ob or s.obj_b is ob:
            scn.cd.seams.remove(i)
    bpy.data.objects.remove(ob)


def assemble_waralee(context, g):
    """Waralee (Thai wrap trousers): one panel per leg, wrapped round it with
    the crotch cut-out on the inside of the thigh; the two legs sewn only along
    the cut-out (front half to front half, back to back); the sides open; the
    waist held by the knotted straps, here tacks to the body (the back edge,
    raised in the draft, laps over the front). Returns a list of notes."""
    from . import pattern_edit as PE, build, patterns, avatar, ops, props
    from . import newton_live as NL
    scn = context.scene
    notes = []
    L = bpy.data.objects.get("%s_Pants" % g)
    if L is None:
        return ["Waralee: no Pants piece, left as imported"]
    m = avatar.measure(context)
    if m is None:
        return ["Waralee: set the avatar first, pieces left as imported"]
    for o in list(scn.objects):
        if o.type == 'MESH' and o.cd.is_pattern and o.cd.garment == g and "Strap" in o.name:
            _remove_piece(context, o)
            if "straps replaced by waist tacks" not in notes:
                notes.append("straps replaced by waist tacks")
    tw = bpy.data.objects.get("%s_Pants_Mirror" % g)
    if tw is not None:
        _remove_piece(context, tw)
    PE.unlink_twin(L)
    # FreeSewing draws the back half on the left; the leg frame runs round
    # towards the back for +x, so the panel is turned over
    segs = [(n, [Vector((-p.x, p.y)) for p in pts]) for n, pts in PE.outline_of(L)]
    PE.remesh_piece(context, L, segs)
    chain = build.LimbChain(m, build.LIMB_ANCHORS['LEG_L'])
    zw = avatar.z_of(m, "waist")
    top0 = Vector(chain.segs[0]["p0"])
    ax = (Vector(chain.segs[0]["p1"]) - top0).normalized()
    t_top = -(zw + 0.02 - top0.z) / max(0.2, -ax.z) / chain.total
    H = (max(v.co.z for v in L.data.vertices) - min(v.co.z for v in L.data.vertices)) * L.scale.z
    L.cd.anchor = 'LEG_L'
    L.cd.spin = math.pi
    L.cd.height = t_top + (H * 0.5) / chain.total
    L.cd.ease = 0.03
    for o in context.selected_objects:
        o.select_set(False)
    L.select_set(True)
    context.view_layer.objects.active = L
    R = ops.mirror_piece(context, L)
    R.cd.ease = L.cd.ease
    # the crotch: the two edges that start at the top and dip deepest
    outl = PE.outline_of(L)
    tops = max(v.co.z for v in L.data.vertices)
    d = dict(outl)

    def depth(n):
        return tops - min(p.y for p in d[n])

    def top_ended(n):
        e0, e1 = d[n][0].y, d[n][-1].y
        return min(e0, e1) > tops - 0.12 or (max(e0, e1) > tops - 0.12 and min(e0, e1) > tops - 0.75)
    mids = sorted([n for n, _ in outl if top_ended(n) and 0.12 < depth(n) < 0.8], key=lambda n: -depth(n))[:2]
    if len(mids) < 2:
        notes.append("Waralee: crotch edges not found, sew them in Edit Sewing")
    with props.muted():
        for n in mids:
            s = scn.cd.seams.add()
            s.name = "crotch %s" % n
            s.obj_a, s.seg_a, s.obj_b, s.seg_b = L, n, R, n
            s.auto_flip = True
    build.sync_garment(context, None, g)
    gob = build.garment_object(context, g, create=False)
    if gob is None:
        return notes
    tacks = waralee_waist_tacks(context, gob, L, R, m)
    if tacks is None:
        tacks = []
        notes.append("Waralee: waist edges not found, no tacks")
    gob[DESIGN_KEY] = "waralee"
    # the wide panels lap over themselves round each leg: self-collision is
    # needed from the first frame, or the layers sew through each other
    gob[SELF_SEW_KEY] = 1
    notes.insert(0, "Waralee assembled on the legs (crotch sewn, %d waist tacks)" % len(tacks))
    return notes


def waralee_pieces(gob):
    """The two leg panels (left, right) of a Waralee garment, or None."""
    g = gob.cd.garment
    L = bpy.data.objects.get("%s_Pants" % g)
    R = bpy.data.objects.get("%s_Pants_Mirror" % g)
    if L is None or R is None:
        return None
    return L, R


def is_waralee(gob):
    return gob.get(DESIGN_KEY) == "waralee" or (
        waralee_pieces(gob) is not None and any(t[2] == "BODY" for t in _tacks(gob)))


def _tacks(gob):
    from . import newton_live as NL
    try:
        return json.loads(gob.get(NL.TACK_KEY, "[]"))
    except Exception:
        return []


def waralee_waist_tacks(context, gob, L=None, R=None, m=None):
    """The waist held as the knotted straps hold it: tacks from each top edge
    round the body at the waist, the front edge from the centre front to this
    leg's side, the back one (higher in the draft) from the centre back,
    lapping over it. Spaced by the fabric's own length along the edge, so on
    any avatar the waist is neither stretched nor gathered by them. Written to
    gob; returns the list, or None when the edges are not found."""
    from . import pattern_edit as PE, build, patterns, avatar
    from . import newton_live as NL
    scn = context.scene
    if L is None:
        pr = waralee_pieces(gob)
        if pr is None:
            return None
        L, R = pr
    m = m or avatar.measure(context)
    outl = PE.outline_of(L)
    d = dict(outl)
    tops = max(v.co.z for v in L.data.vertices)

    def depth(n):
        return tops - min(p.y for p in d[n])

    def top_ended(n):
        e0, e1 = d[n][0].y, d[n][-1].y
        return min(e0, e1) > tops - 0.12 or (max(e0, e1) > tops - 0.12 and min(e0, e1) > tops - 0.75)
    mids = sorted([n for n, _ in outl if top_ended(n) and 0.12 < depth(n) < 0.8], key=lambda n: -depth(n))[:2]
    waist = [n for n, pts in outl if min(p.y for p in pts) > tops - 0.09 and n not in mids]
    if len(waist) < 2:
        return None
    back_edge = max(waist, key=lambda n: max(p.y for p in d[n]))
    front_edge = next(n for n in waist if n != back_edge)
    fwd, side = avatar.basis(scn.cd.facing)
    z_t = avatar.z_of(m, "waist") + 0.01
    EASE = {"front": 0.012, "back": 0.032}
    tacks = []
    for ob, leg in ((L, 'LEG_L'), (R, 'LEG_R')):
        root = Vector(build.LimbChain(m, build.LIMB_ANCHORS[leg]).segs[0]["p0"])
        cc = avatar.center_at(m, root.z)
        sgn = 1.0 if (root - cc).dot(side) > 0 else -1.0
        vs = ob.data.vertices
        for part, edge, th0, way in (("front", front_edge, 0.0, sgn), ("back", back_edge, math.pi, -sgn)):
            ch = list(patterns.segment_verts(ob, edge, True))
            if abs(vs[ch[0]].co.x) > abs(vs[ch[-1]].co.x):
                ch.reverse()
            am = build.ArcMap(m, z_t, th0, EASE[part])
            s = 0.0
            c = avatar.center_at(m, z_t)
            for k, i in enumerate(ch):
                if k:
                    dv = vs[i].co - vs[ch[k - 1]].co
                    s += math.hypot(dv.x * ob.scale.x, dv.z * ob.scale.z)
                if k % 2:
                    continue
                th = am.theta_of(way * s)
                r = avatar.radius_at(m, z_t, th) + EASE[part]
                p = Vector((c.x, c.y, z_t)) + build._dir(fwd, side, th) * r
                tacks.append([ob.name, i, "BODY", [round(x, 5) for x in p]])
    gob[NL.TACK_KEY] = json.dumps(tacks)
    return tacks
