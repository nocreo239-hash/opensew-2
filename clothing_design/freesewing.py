# FreeSewing bridge: the avatar's measurements in FreeSewing's terms (to
# draft made-to-measure patterns at freesewing.eu), and importing the SVG
# patterns it exports as pattern pieces.
import bpy, math, json
from mathutils import Vector
from bpy.types import Operator

from . import avatar

TEXT_NAME = "FreeSewing measurements"

# FreeSewing's measurement names (display names on freesewing.eu), in the
# order its forms ask for them
ORDER = [
    ("chest", "Chest circumference"), ("highBust", "High bust"), ("waist", "Waist circumference"),
    ("hips", "Hips circumference"), ("seat", "Seat circumference"), ("neck", "Neck circumference"),
    ("head", "Head circumference"), ("biceps", "Biceps circumference"), ("wrist", "Wrist circumference"),
    ("shoulderToShoulder", "Shoulder to shoulder"), ("shoulderSlope", "Shoulder slope (degrees)"),
    ("hpsToWaistBack", "HPS to waist back"), ("hpsToWaistFront", "HPS to waist front"),
    ("hpsToBust", "HPS to bust"), ("waistToArmpit", "Waist to armpit"), ("waistToHips", "Waist to hips"),
    ("waistToSeat", "Waist to seat"), ("waistToUpperLeg", "Waist to upper leg"),
    ("waistToKnee", "Waist to knee"), ("waistToFloor", "Waist to floor"),
    ("shoulderToElbow", "Shoulder to elbow"), ("shoulderToWrist", "Shoulder to wrist"),
    ("waistBack", "Waist back"), ("seatBack", "Seat back"), ("crossSeam", "Cross seam"),
    ("crossSeamFront", "Cross seam front"), ("crotchDepth", "Crotch depth"), ("inseam", "Inseam"),
    ("upperLeg", "Upper leg circumference"), ("knee", "Knee circumference"), ("ankle", "Ankle circumference"),
]


def _limb(m, key):
    return m.get("limbs", {}).get(key)


def _ring(r):
    return 2.0 * math.pi * r


def measurements(context):
    """{FreeSewing name: value} in metres (shoulderSlope in degrees), from
    the avatar's measured body."""
    m = avatar.measure(context)
    if not m:
        return None
    z = lambda k: avatar.z_of(m, k)
    g = lambda zz: avatar.girth_at(m, zz)
    zw, zh, zc, zs, zn, zcr, zk = (z(k) for k in ("waist", "hip", "chest", "shoulder", "neck", "crotch", "knee"))
    out = {}
    out["chest"] = g(zc)
    out["highBust"] = g(zc + 0.35 * (zs - zc))
    out["waist"] = g(zw)
    # FreeSewing's hips: where trousers sit, between the waist and the seat
    z_hips = zw - max(0.45 * (zw - zh), 0.06 * m["height"])
    out["hips"] = g(z_hips)
    out["seat"] = g(zh)
    hd = m.get("head") if isinstance(m.get("head"), dict) else {}
    z_head = float(hd.get("z_lo", m["zmax"] - 0.12 * m["height"]))

    def lateral(zz):
        return 0.5 * (avatar.radius_at(m, zz, math.pi * 0.5) + avatar.radius_at(m, zz, -math.pi * 0.5))

    # the neck: the narrowest section between the shoulders and the head.
    # (The neck landmark sits on a big trapezius: The Beast measured 132 cm)
    steps = 40
    zs_n = [zs + (z_head - zs) * k / steps for k in range(1, steps)]
    z_neck = min(zs_n, key=g) if zs_n else zn
    out["neck"] = g(z_neck) * 1.04            # taken over the base of the neck
    if hd.get("width") and hd.get("depth"):
        a_, b_ = float(hd["width"]) * 0.5, float(hd["depth"]) * 0.5
        out["head"] = math.pi * (3 * (a_ + b_) - math.sqrt((3 * a_ + b_) * (a_ + 3 * b_)))
    else:
        out["head"] = g(z_head + 0.06)
    arm, farm = _limb(m, "arm_l"), _limb(m, "farm_l")
    arm_r = _limb(m, "arm_r")
    if arm:
        out["biceps"] = _ring(max(arm["rad"]))
        out["shoulderToElbow"] = arm["len"]
    if farm:
        out["wrist"] = _ring(avatar.limb_radius_at(farm, 0.97))
    if arm and farm:
        out["shoulderToWrist"] = arm["len"] + farm["len"]
    # shoulder tip to shoulder tip, across the back: the arm roots plus the
    # shoulder's own roundness
    if arm and arm_r:
        span = (Vector(arm["p0"]) - Vector(arm_r["p0"])).length
        out["shoulderToShoulder"] = span + 0.6 * max(arm["rad"])
    else:
        out["shoulderToShoulder"] = 0.23 * m["height"]
    # the top of the shoulder, seen from the front: the highest height at
    # which the body reaches out sideways to x
    bvh = avatar.body_bvh(context)
    fwd, side = avatar.basis(context.scene.cd.facing)
    cxy = avatar.center_at(m, zs)

    def top(x):
        """Height of the top of the shoulder x out from the body's axis:
        rays cast straight down onto the body (both sides, averaged). The
        smoothed cross-sections round the shoulder off and read it ~30 deg
        steep on every avatar."""
        hs = []
        for sgn in (1.0, -1.0):
            o = Vector((cxy.x, cxy.y, z_head)) + side * (x * sgn)
            hit = bvh.ray_cast(o, Vector((0, 0, -1))) if bvh is not None else (None,)
            if hit[0] is not None:
                hs.append(hit[0].z)
        if hs:
            return sum(hs) / len(hs)
        zz = z_head
        while zz > zs - 0.25:
            if lateral(zz) >= x:
                return zz
            zz -= 0.004
        return zs

    neck_half = lateral(z_neck)
    hps = top(neck_half + 0.01)                       # high point shoulder: side of the neck
    x_tip = max(neck_half + 0.03, out["shoulderToShoulder"] * 0.5)
    # the slope of the shoulder line itself: a straight fit along the top of
    # the shoulder, clear of the curve where the trapezius meets the neck
    # (from the neck point it read 31-36 deg on every avatar, about twice a
    # real shoulder's)
    # and clear of the rounded tip (the deltoid, droopier still with the arms
    # lowered for sewing): the flat middle of the shoulder
    x0, x1 = neck_half + 0.25 * (x_tip - neck_half), neck_half + 0.65 * (x_tip - neck_half)
    xs_ = [x0 + (x1 - x0) * k / 8 for k in range(9)]
    zs_ = [top(x) for x in xs_]
    mx_, mz_ = sum(xs_) / 9, sum(zs_) / 9
    sl = sum((x - mx_) * (zz - mz_) for x, zz in zip(xs_, zs_)) / max(1e-9, sum((x - mx_) ** 2 for x in xs_))
    out["shoulderSlope"] = max(10.0, min(30.0, math.degrees(math.atan(max(0.0, -sl)))))
    out["hpsToWaistBack"] = (hps - zw) * 1.04
    out["hpsToWaistFront"] = (hps - zw) * 1.12
    out["hpsToBust"] = max((hps - zc) * 1.10, 0.13 * m["height"])
    # armpit: below the shoulder joint by about the upper arm's thickness
    z_pit = zs - (1.4 * max(arm["rad"]) if arm else 0.08 * m["height"])
    out["waistToArmpit"] = max(0.05, z_pit - zw)
    # the crotch itself, not the thigh bones' heads (the crotch landmark sits
    # several cm above it): a ray up between the legs. With the bone heads
    # The Beast's crotch depth read 27 cm and its Waralee came out tight
    zcr_s = zcr
    if bvh is not None:
        cl = avatar.center_at(m, zcr - 0.1)
        hit = bvh.ray_cast(Vector((cl.x, cl.y, m["zmin"] + 0.02)), Vector((0, 0, 1)), zcr + 0.3 - m["zmin"])
        if hit[0] is not None and zcr - 0.25 < hit[0].z < zcr + 0.05:
            zcr_s = hit[0].z
    zcr = zcr_s
    out["waistToHips"] = zw - z_hips
    out["waistToSeat"] = zw - zh
    out["waistToUpperLeg"] = zw - zcr
    out["waistToKnee"] = zw - zk
    out["waistToFloor"] = zw - m["zmin"]
    out["waistBack"] = out["waist"] * 0.5
    out["seatBack"] = out["seat"] * 0.52
    # seated, waist to chair: down to the crotch and the seat's own fullness
    out["crotchDepth"] = (zw - zcr) * 1.08 + 0.02
    # waist at the front, down and round the crotch, up to the waist at the back
    out["crossSeam"] = 2.0 * out["crotchDepth"] * 1.15 + 0.10 * out["seat"]
    out["crossSeamFront"] = out["crossSeam"] * 0.43
    out["inseam"] = zcr - m["zmin"]
    thigh, calf = _limb(m, "thigh_l"), _limb(m, "calf_l")
    if thigh:
        out["upperLeg"] = _ring(max(thigh["rad"]))
    if calf:
        out["knee"] = _ring(avatar.limb_radius_at(calf, 0.03))
        out["ankle"] = _ring(avatar.limb_radius_at(calf, 0.97))
    return out


def as_text(vals, units="cm"):
    lines = ["FreeSewing measurements - %s" % (bpy.context.scene.cd.avatar.name if bpy.context.scene.cd.avatar else ""),
             "(enter them in freesewing.eu > Measurements > Edit measurements by hand, metric)", ""]
    for key, label in ORDER:
        if key not in vals:
            continue
        v = vals[key]
        if key == "shoulderSlope":
            lines.append("%-26s %6.1f deg" % (label, v))
        else:
            lines.append("%-26s %6.1f cm" % (label, v * 100.0))
    return "\n".join(lines)


class CD_OT_freesewing_measurements(Operator):
    bl_idname = "cd.freesewing_measurements"
    bl_label = "Measurements for FreeSewing"
    bl_description = ("Measure the avatar the way FreeSewing (freesewing.eu, free made-to-measure "
                      "patterns) asks for it. The list goes to the clipboard and to a text block "
                      "named 'FreeSewing measurements'")
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return context.scene.cd.avatar is not None

    def execute(self, context):
        vals = measurements(context)
        if not vals:
            self.report({'ERROR'}, "Could not measure the avatar")
            return {'CANCELLED'}
        txt = as_text(vals)
        t = bpy.data.texts.get(TEXT_NAME) or bpy.data.texts.new(TEXT_NAME)
        t.clear()
        t.write(txt + "\n")
        context.window_manager.clipboard = txt
        context.scene["cd_freesewing"] = json.dumps(vals)
        self.report({'INFO'}, "FreeSewing measurements copied (chest %.0f cm, waist %.0f cm); "
                              "also in the text '%s'" % (vals["chest"] * 100, vals["waist"] * 100, TEXT_NAME))
        return {'FINISHED'}


# ---------------------------------------------------------------- SVG import

import re
import xml.etree.ElementTree as ET

CUT_CLASSES = {"fabric", "lining", "interfacing", "canvas", "various", "contrast"}
SKIP_CLASSES = {"sa", "help", "hidden", "note", "mark", "dotted", "dashed", "lashed", "grainline",
                "cutonfold", "title", "logo", "scalebox", "dimension", "notch"}
CORNER_DEG = 32.0          # an outline turning more than this at a point starts a new edge
MIN_AREA = 0.0012          # m2: closed paths smaller than this (notches, labels) are not pieces

_NUM = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _mat_mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def _transform(attr):
    M = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
    for name, args in re.findall(r"(\w+)\s*\(([^)]*)\)", attr or ""):
        v = [float(x) for x in _NUM.findall(args)]
        if name == "translate":
            T = [[1, 0, v[0]], [0, 1, v[1] if len(v) > 1 else 0], [0, 0, 1]]
        elif name == "scale":
            sx = v[0]; sy = v[1] if len(v) > 1 else v[0]
            T = [[sx, 0, 0], [0, sy, 0], [0, 0, 1]]
        elif name == "rotate":
            a = math.radians(v[0]); c, s = math.cos(a), math.sin(a)
            R = [[c, -s, 0], [s, c, 0], [0, 0, 1]]
            if len(v) >= 3:
                T = _mat_mul(_mat_mul([[1, 0, v[1]], [0, 1, v[2]], [0, 0, 1]], R), [[1, 0, -v[1]], [0, 1, -v[2]], [0, 0, 1]])
            else:
                T = R
        elif name == "matrix" and len(v) == 6:
            T = [[v[0], v[2], v[4]], [v[1], v[3], v[5]], [0, 0, 1]]
        elif name == "skewX":
            T = [[1, math.tan(math.radians(v[0])), 0], [0, 1, 0], [0, 0, 1]]
        elif name == "skewY":
            T = [[1, 0, 0], [math.tan(math.radians(v[0])), 1, 0], [0, 0, 1]]
        else:
            continue
        M = _mat_mul(M, T)
    return M


def _apply(M, p):
    return (M[0][0] * p[0] + M[0][1] * p[1] + M[0][2], M[1][0] * p[0] + M[1][1] * p[1] + M[1][2])


def _bez(p0, p1, p2, p3, n=10):
    out = []
    for i in range(1, n + 1):
        t = i / n; s = 1 - t
        out.append((s ** 3 * p0[0] + 3 * s * s * t * p1[0] + 3 * s * t * t * p2[0] + t ** 3 * p3[0],
                    s ** 3 * p0[1] + 3 * s * s * t * p1[1] + 3 * s * t * t * p2[1] + t ** 3 * p3[1]))
    return out


def parse_path(d):
    """SVG path data -> [(points, closed)] (one per subpath), curves sampled."""
    toks = re.findall(r"[MmLlHhVvCcSsQqTtAaZz]|" + _NUM.pattern, d or "")
    subs, cur, pts = [], (0.0, 0.0), []
    start = (0.0, 0.0)
    cmd, i = None, 0
    last_ctrl = None
    closed = False

    def num():
        nonlocal i
        v = float(toks[i]); i += 1
        return v

    while i < len(toks):
        t = toks[i]
        if re.match(r"[A-Za-z]", t):
            cmd = t; i += 1
            if cmd in "Zz":
                if pts:
                    subs.append((pts, True))
                pts, cur = [], start
                last_ctrl = None
                continue
        if cmd is None:
            i += 1
            continue
        rel = cmd.islower()
        c = cmd.upper()
        ox, oy = (cur if rel else (0.0, 0.0))
        try:
            if c == "M":
                if pts:
                    subs.append((pts, False))
                cur = (ox + num(), oy + num()); start = cur; pts = [cur]
                cmd = "l" if rel else "L"; last_ctrl = None
            elif c == "L":
                cur = (ox + num(), oy + num()); pts.append(cur); last_ctrl = None
            elif c == "H":
                x = num(); cur = ((cur[0] + x) if rel else x, cur[1]); pts.append(cur); last_ctrl = None
            elif c == "V":
                y = num(); cur = (cur[0], (cur[1] + y) if rel else y); pts.append(cur); last_ctrl = None
            elif c == "C":
                p1 = (ox + num(), oy + num()); p2 = (ox + num(), oy + num()); p3 = (ox + num(), oy + num())
                pts += _bez(cur, p1, p2, p3); cur = p3; last_ctrl = p2
            elif c == "S":
                p1 = (2 * cur[0] - last_ctrl[0], 2 * cur[1] - last_ctrl[1]) if last_ctrl else cur
                p2 = (ox + num(), oy + num()); p3 = (ox + num(), oy + num())
                pts += _bez(cur, p1, p2, p3); cur = p3; last_ctrl = p2
            elif c == "Q":
                q = (ox + num(), oy + num()); p3 = (ox + num(), oy + num())
                p1 = (cur[0] + 2 / 3 * (q[0] - cur[0]), cur[1] + 2 / 3 * (q[1] - cur[1]))
                p2 = (p3[0] + 2 / 3 * (q[0] - p3[0]), p3[1] + 2 / 3 * (q[1] - p3[1]))
                pts += _bez(cur, p1, p2, p3); cur = p3; last_ctrl = q
            elif c == "T":
                q = (2 * cur[0] - last_ctrl[0], 2 * cur[1] - last_ctrl[1]) if last_ctrl else cur
                p3 = (ox + num(), oy + num())
                p1 = (cur[0] + 2 / 3 * (q[0] - cur[0]), cur[1] + 2 / 3 * (q[1] - cur[1]))
                p2 = (p3[0] + 2 / 3 * (q[0] - p3[0]), p3[1] + 2 / 3 * (q[1] - p3[1]))
                pts += _bez(cur, p1, p2, p3); cur = p3; last_ctrl = q
            elif c == "A":
                for _ in range(5):
                    num()
                cur = (ox + num(), oy + num()); pts.append(cur); last_ctrl = None   # arcs: straight
            else:
                i += 1
        except (IndexError, ValueError):
            break
    if pts:
        subs.append((pts, len(pts) > 2 and math.dist(pts[0], pts[-1]) < 1e-6))
    return subs


def _unit_scale(root):
    """SVG user units -> metres."""
    def length(s):
        m_ = re.match(r"\s*([-+]?[\d.]+)\s*([a-z%]*)", s or "")
        if not m_:
            return None, None
        return float(m_.group(1)), m_.group(2)
    w, wu = length(root.get("width"))
    vb = [float(x) for x in _NUM.findall(root.get("viewBox", ""))]
    per = {"mm": 0.001, "cm": 0.01, "in": 0.0254, "pt": 0.0254 / 72, "pc": 0.0254 / 6, "px": 0.0254 / 96, "": 0.0254 / 96}
    if w and wu in per and len(vb) == 4 and vb[2] > 0:
        return w * per[wu] / vb[2]
    if w and wu in per:
        return per[wu]
    return 0.0254 / 96


def _area(pts):
    a = 0.0
    for i in range(len(pts)):
        x0, y0 = pts[i]; x1, y1 = pts[(i + 1) % len(pts)]
        a += x0 * y1 - x1 * y0
    return a * 0.5


def _inside(p, poly):
    x, y = p; inside = False; j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]; xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def read_svg(path):
    """[(name, [(x, y) m ...])]: the pieces of an SVG pattern (see read_svg_info)."""
    return [(p["name"], p["pts"]) for p in read_svg_info(path)]


def read_svg_info(path):
    """The pieces of an SVG pattern: [{name, pts (outline in metres, y up),
    cut (how many), mirrored, fold (the cut-on-fold mark's points or None),
    title}]. FreeSewing: the seam line (class fabric/lining/..., not sa) of
    each part, or the part's unclassed outline (its straps have no class),
    with the part's own "Cut 2 mirrored" / "Cut on fold" notes. Any other
    SVG: every closed outline not inside another."""
    root = ET.parse(path).getroot()
    k = _unit_scale(root)
    found = []          # (part name, classes, points)
    notes = {}          # part -> {"text": [...], "fold": pts}

    def walk(el, M, part, classes_in):
        tag = _local(el.tag)
        M = _mat_mul(M, _transform(el.get("transform")))
        eid = el.get("id") or ""
        if tag == "g" and ("part" in eid or "stack" in eid):
            part = eid
        cls = set((el.get("class") or "").split()) | (classes_in if tag == "g" else set())
        if tag == "text":
            s = " ".join("".join(el.itertext()).split())
            notes.setdefault(part, {}).setdefault("text", []).append(s)
            # FreeSewing's piece title is its large bold text ("Strap front")
            if "text-lg" in (el.get("class") or "") and s and "title" not in notes[part]:
                notes[part]["title"] = s
        if tag == "path" and "cutOnFold" in (el.get("data-text") or ""):
            subs = parse_path(el.get("d"))
            if subs:
                notes.setdefault(part, {})["fold"] = [(x * k, -y * k) for x, y in
                                                     (_apply(M, p) for p in subs[0][0])]
        if tag in ("path", "polygon", "polyline", "rect"):
            if tag == "path":
                subs = parse_path(el.get("d"))
            elif tag == "rect":
                x, y = float(el.get("x", 0)), float(el.get("y", 0))
                w, h = float(el.get("width", 0)), float(el.get("height", 0))
                subs = [([(x, y), (x + w, y), (x + w, y + h), (x, y + h)], True)]
            else:
                v = [float(t) for t in _NUM.findall(el.get("points", ""))]
                subs = [(list(zip(v[0::2], v[1::2])), tag == "polygon")]
            for pts, closed in subs:
                if not closed or len(pts) < 3:
                    continue
                w = [_apply(M, p) for p in pts]
                found.append((part, cls, [(x * k, -y * k) for x, y in w]))
        for ch in el:
            walk(ch, M, part, cls if tag == "g" else classes_in)

    walk(root, [[1, 0, 0], [0, 1, 0], [0, 0, 1]], None, set())
    is_fs = "freesewing" in (root.get("class") or "") or any(f[1] & CUT_CLASSES for f in found)
    if is_fs:
        by = {}
        for part, cls, pts in found:
            if cls & SKIP_CLASSES:
                continue
            a = abs(_area(pts))
            if a < MIN_AREA:
                continue
            # a cut line wins; a part with none (FreeSewing's straps) gives
            # its largest unclassed outline
            rank = (1 if cls & CUT_CLASSES else (0 if not cls else -1), a)
            if rank[0] < 0:
                continue
            if part not in by or rank > by[part][0]:
                by[part] = (rank, pts)
        out = []
        for n, (part, (rank, pts)) in enumerate(sorted(by.items(), key=lambda kv: str(kv[0]))):
            info = notes.get(part, {})
            text = " | ".join(info.get("text", []))
            m_ = re.search(r"Cut\s+(\d+)", text)
            title = info.get("title", "")
            for t in ([] if title else info.get("text", [])):
                tt = t.strip()
                if tt and not tt[0].isdigit() and "FreeSewing" not in tt and "Cut" not in tt \
                        and not re.match(r"(Mon|Tue|Wed|Thu|Fri|Sat|Sun)", tt) and len(tt) < 40:
                    title = tt
                    break
            out.append({"name": _part_name(part, n, title), "pts": pts,
                        "cut": int(m_.group(1)) if m_ else (1 if info.get("fold") else 1),
                        "mirrored": "mirrored" in text.lower(),
                        "fold": info.get("fold"), "title": title, "text": text})
        return out
    # a plain SVG: the outermost closed shapes
    shapes = [(abs(_area(p)), p) for _, cls, p in found if not (cls & SKIP_CLASSES)]
    shapes = [s for s in shapes if s[0] >= MIN_AREA]
    shapes.sort(key=lambda s: -s[0])
    keep = []
    for a, p in shapes:
        c = (sum(x for x, _ in p) / len(p), sum(y for _, y in p) / len(p))
        if any(_inside(c, q) for _, q in keep):
            continue
        keep.append((a, p))
    return [{"name": "Piece_%d" % (n + 1), "pts": p, "cut": 1, "mirrored": False, "fold": None,
             "title": "", "text": ""} for n, (a, p) in enumerate(keep)]


def _part_name(part, n, title=""):
    """FreeSewing's 'fs-stack-waralee.pants-part-waralee.pants' -> 'Pants'
    (its own title, 'Strap front', when it has one)."""
    if title:
        s = re.sub(r"[^A-Za-z0-9]+", "_", title).strip("_")
        if s:
            return s[:1].upper() + s[1:]
    if not part:
        return "Piece_%d" % (n + 1)
    s = part.rsplit("part-", 1)[-1]
    for pre in ("fs-stack-", "fs-part-", "stack-"):
        if s.startswith(pre):
            s = s[len(pre):]
    s = s.rsplit(".", 1)[-1]
    s = re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")
    return s[:1].upper() + s[1:] if s else "Piece_%d" % (n + 1)


INTERIOR = ("pocket", "facing", "interfacing", "lining", "welt", "bind", "loop")


def is_interior(info):
    """Pockets, facings, linings: details inside or on the garment that do not
    help it drape. Left out by default."""
    n = (info["name"] + " " + info.get("title", "")).lower()
    return any(w in n for w in INTERIOR) or "from lining" in info.get("text", "").lower()


def fold_edge(segs, fold_pts):
    """The outline edge FreeSewing's cut-on-fold mark runs along (the mark is
    drawn a little inside the edge, parallel to it)."""
    if not fold_pts or len(fold_pts) < 2:
        return None
    # the mark's long middle stretch
    best_len, A, B = 0.0, None, None
    for p, q in zip(fold_pts, fold_pts[1:]):
        L = math.dist(p, q)
        if L > best_len:
            best_len, A, B = L, Vector(p), Vector(q)
    d = (B - A).normalized()
    mid = (A + B) * 0.5
    best = None
    for n, pts in segs:
        a, b = pts[0], pts[-1]
        L = (b - a).length
        if L < 1e-6:
            continue
        par = abs((b - a).normalized().dot(d))
        if par < 0.95:
            continue
        cm = (a + b) * 0.5
        dist = abs((cm - mid).x * d.y - (cm - mid).y * d.x)
        score = dist + 0.2 * abs((cm - mid).dot(d))
        if best is None or score < best[0]:
            best = (score, n)
    return best[1] if best else None


def unfold(context, ob, edge):
    """Mirror piece ob across its edge (a piece drafted as a half, cut on the
    fold) into the whole piece, centred. Returns True when it did."""
    from . import pattern_edit
    segs = [[n, [p.copy() for p in pts]] for n, pts in pattern_edit.outline_of(ob)]
    names = [n for n, _ in segs]
    if edge not in names:
        return False
    k = names.index(edge)
    A, B = segs[k][1][0], segs[k][1][-1]
    d = (B - A)
    if d.length < 1e-6:
        return False
    d.normalize()

    def mirror(p):
        v = p - A
        return A + d * v.dot(d) * 2 - v

    rest = segs[k + 1:] + segs[:k]                  # runs from B round to A
    back = [[n + "_m", [mirror(p) for p in reversed(pts)]] for n, pts in reversed(rest)]   # A round to B
    new = rest + back
    # centred again: the piece is placed by its centre, and the doubled
    # piece's centre is on the fold, half its width from where it was (a
    # tank top hung off one shoulder)
    allp = [p for _, pts in new for p in pts]
    c = Vector(((min(p.x for p in allp) + max(p.x for p in allp)) * 0.5,
                (min(p.y for p in allp) + max(p.y for p in allp)) * 0.5))
    new = [[n, [p - c for p in pts]] for n, pts in new]
    if not pattern_edit.remesh_piece(context, ob, [(n, p) for n, p in new]):
        return False
    scn = context.scene
    for i in reversed(range(len(scn.cd.seams))):
        s = scn.cd.seams[i]
        if (s.obj_a is ob and s.seg_a == edge) or (s.obj_b is ob and s.seg_b == edge):
            scn.cd.seams.remove(i)
    ob["cd_unfolded"] = edge
    return True


def split_edges(pts):
    """Outline points (closed, counter-clockwise) -> [(edge name, [Vector2])]:
    a new edge at each corner (turning more than CORNER_DEG)."""
    # clean: drop repeats
    P = []
    for p in pts:
        if not P or math.dist(P[-1], p) > 1e-5:
            P.append(p)
    if len(P) > 1 and math.dist(P[0], P[-1]) < 1e-5:
        P.pop()
    if _area(P) < 0:
        P.reverse()
    n = len(P)
    corners = []
    for i in range(n):
        a, b, c = P[i - 1], P[i], P[(i + 1) % n]
        u = (b[0] - a[0], b[1] - a[1]); v = (c[0] - b[0], c[1] - b[1])
        lu, lv = math.hypot(*u), math.hypot(*v)
        if lu < 1e-9 or lv < 1e-9:
            continue
        ang = math.degrees(math.acos(max(-1.0, min(1.0, (u[0] * v[0] + u[1] * v[1]) / (lu * lv)))))
        if ang > CORNER_DEG:
            corners.append(i)
    if len(corners) < 3:
        # a smooth outline (a circle): cut into four
        corners = [0, n // 4, n // 2, 3 * n // 4]
    runs = []
    for k, c0 in enumerate(corners):
        c1 = corners[(k + 1) % len(corners)]
        idx = list(range(c0, c1 + 1)) if c1 > c0 else list(range(c0, n)) + list(range(0, c1 + 1))
        runs.extend(_split_u(idx, P))
    return [("e%d" % (k + 1), [Vector(P[i]) for i in idx]) for k, idx in enumerate(runs)]


U_TURN_DEG = 150.0


def _split_u(idx, P):
    """A smooth edge that turns right round (a crotch's U, an armhole) is two
    seams - the back half and the front half sew to different edges - so it
    is cut where it has turned half way (Waralee's crotch came in as one)."""
    turn, acc = [0.0], 0.0
    for j in range(1, len(idx) - 1):
        a, b, c = P[idx[j - 1]], P[idx[j]], P[idx[j + 1]]
        a1 = math.atan2(b[1] - a[1], b[0] - a[0]); a2 = math.atan2(c[1] - b[1], c[0] - b[0])
        acc += abs((a2 - a1 + math.pi) % (2 * math.pi) - math.pi)
        turn.append(acc)
    if not turn or math.degrees(turn[-1]) < U_TURN_DEG or len(idx) < 8:
        return [idx]
    half = turn[-1] * 0.5
    j = min(range(1, len(turn)), key=lambda t: abs(turn[t] - half))
    return [idx[:j + 1], idx[j:]]


class CD_OT_import_svg_pattern(Operator):
    bl_idname = "cd.import_svg_pattern"
    bl_label = "Import Pattern (SVG)"
    bl_description = ("Import the pieces of an SVG sewing pattern (FreeSewing's export, or any SVG with "
                      "closed outlines) as pattern pieces of a new garment. Then place them on the body "
                      "(Select Piece, P) and sew them (Edit Sewing)")
    bl_options = {'REGISTER', 'UNDO'}

    filepath: bpy.props.StringProperty(subtype='FILE_PATH')
    filter_glob: bpy.props.StringProperty(default="*.svg", options={'HIDDEN'})
    garment: bpy.props.StringProperty(name="Garment", default="",
                                      description="Name of the new garment (empty: the file's name)")
    scale: bpy.props.FloatProperty(name="Scale", default=1.0, min=0.01, max=100.0,
                                   description="Extra scale (1 = the SVG's own size)")
    interior: bpy.props.BoolProperty(name="Pockets and Facings", default=False,
                                     description="Also import the pieces inside or on the garment (pockets, "
                                                 "facings, lining). They do not help it drape")
    follow_notes: bpy.props.BoolProperty(name="Follow Cutting Notes", default=True,
                                         description="Do what each piece's notes say: unfold the ones 'cut on "
                                                     "fold', add the mirrored twin of the ones 'cut 2 mirrored'")
    assemble: bpy.props.BoolProperty(name="Assemble Known Designs", default=True,
                                     description="For designs OpenSew knows (Waralee): place the pieces on the "
                                                 "body, sew them and hold the waist, ready to simulate")

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def draw(self, context):
        L = self.layout
        L.prop(self, "garment")
        L.prop(self, "follow_notes")
        L.prop(self, "assemble")
        L.prop(self, "interior")
        L.prop(self, "scale")

    def execute(self, context):
        from . import patterns, build, props, ops
        try:
            pieces = read_svg_info(bpy.path.abspath(self.filepath))
        except Exception as e:
            self.report({'ERROR'}, "Could not read the SVG: %s" % e)
            return {'CANCELLED'}
        if not pieces:
            self.report({'ERROR'}, "No closed outlines found in the SVG")
            return {'CANCELLED'}
        scn = context.scene
        g = self.garment.strip() or bpy.path.display_name_from_filepath(self.filepath).replace(" ", "_")
        scn.cd.garment_name = g
        made, skipped, notes = [], [], []
        for info in pieces:
            if not self.interior and is_interior(info):
                skipped.append(info["name"])
                continue
            pts = [(x * self.scale, y * self.scale) for x, y in info["pts"]]
            segs = split_edges(pts)
            try:
                ob = patterns.create_panel(context, "%s_%s" % (g, info["name"]), segs, garment=g,
                                           anchor='TORSO_FRONT')
            except Exception as e:
                print("[clothing_design] SVG piece %s skipped: %s" % (info["name"], e))
                continue
            props.apply_piece_scale(ob)
            ob["cd_cut_note"] = info.get("text", "")[:200]
            made.append(ob)
            if not self.follow_notes:
                continue
            if info.get("fold"):
                fs_pts = [(x * self.scale, y * self.scale) for x, y in info["fold"]]
                # the outline as created (centred): move the mark the same way
                xs = [x for x, _ in pts]; ys = [y for _, y in pts]
                cx, cy = (min(xs) + max(xs)) * 0.5, (min(ys) + max(ys)) * 0.5
                from . import pattern_edit
                e = fold_edge(pattern_edit.outline_of(ob), [(x - cx, y - cy) for x, y in fs_pts])
                if e and unfold(context, ob, e):
                    notes.append("%s unfolded" % info["name"])
            if info.get("cut", 1) >= 2 and info.get("mirrored"):
                cp = ops.mirror_piece(context, ob)
                made.append(cp)
                notes.append("%s mirrored (linked)" % info["name"])
        if not made:
            self.report({'ERROR'}, "None of the outlines could be meshed")
            return {'CANCELLED'}
        try:
            build.sync_garment(context, None, g)
        except Exception as e:
            print("[clothing_design] SVG import: build failed:", e)
        design = None
        if self.assemble and self.follow_notes:
            from . import fs_designs
            design = fs_designs.detect(self.filepath, pieces)
            if design == "waralee":
                try:
                    notes = fs_designs.assemble_waralee(context, g)
                except Exception as e:
                    import traceback; traceback.print_exc()
                    notes.append("Waralee assembly failed (%s), place and sew by hand" % e)
                    design = None
        msg = "Imported %d piece(s) into '%s'" % (len(made), g)
        if design:
            self.report({'INFO'}, msg + "; " + ", ".join(notes) + ". Next: Simulate")
            return {'FINISHED'}
        if notes:
            msg += "; " + ", ".join(notes)
        if skipped:
            msg += "; left out (pockets/facings): " + ", ".join(skipped)
        self.report({'INFO'}, msg + ". Next: place them (Select Piece, P) and sew (Edit Sewing)")
        return {'FINISHED'}


def _fold_items(self, context):
    from . import patterns
    ob = context.active_object
    if ob is None or not ob.cd.is_pattern:
        return [('NONE', "None", "")]
    return [(s, s, "Mirror the piece across this edge") for s in patterns.segment_names(ob)] or [('NONE', "None", "")]


class CD_OT_unfold_piece(Operator):
    bl_idname = "cd.unfold_piece"
    bl_label = "Unfold (Cut on Fold)"
    bl_description = ("A piece drafted as a half, to be cut on the fold: mirror it across the fold edge "
                      "into the whole piece")
    bl_options = {'REGISTER', 'UNDO'}

    edge: bpy.props.EnumProperty(name="Fold Edge", items=_fold_items)

    @classmethod
    def poll(cls, context):
        ob = context.active_object
        return ob is not None and ob.cd.is_pattern

    def invoke(self, context, event):
        # the straightest long edge is the likeliest fold
        from . import pattern_edit
        ob = context.active_object
        best, bl = None, 0.0
        for n, pts in pattern_edit.outline_of(ob):
            L = sum((b - a).length for a, b in zip(pts, pts[1:]))
            chord = (pts[-1] - pts[0]).length
            if chord > 0.95 * L and chord > bl:
                best, bl = n, chord
        if best:
            self.edge = best
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        from . import build
        ob = context.active_object
        if not unfold(context, ob, self.edge):
            self.report({'ERROR'}, "The piece could not be unfolded there")
            return {'CANCELLED'}
        build.sync_garment(context, None, ob.cd.garment)
        self.report({'INFO'}, "%s unfolded across %s" % (ob.name, self.edge))
        return {'FINISHED'}


CLASSES = [CD_OT_freesewing_measurements, CD_OT_import_svg_pattern, CD_OT_unfold_piece]


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
