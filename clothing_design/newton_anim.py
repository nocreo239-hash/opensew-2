# Simulate Animation: Marvelous Designer's animation simulation, on Newton.
#
# The garments sewn with Newton follow the avatar through the scene's frame
# range and the result is saved as a point cache (PC2) that a Mesh Cache
# modifier plays back. Garments go from the inside out, so each outer one
# collides with the cached motion of the ones under it.
#
# Each frame:
#   - the colliders (body without horns, head proxy, lower layers) are read
#     where they are now and moved in Newton (their search trees refitted);
#   - the cloth near the skin is carried by the skin's own motion (the four
#     nearest body points, weighted). Cloth far from the body (a skirt's hem,
#     a loose sleeve) is not, and swings with its own inertia. Without this,
#     contact alone has to drag the cloth along, and a fast arm went through
#     the sleeve;
#   - one Newton frame is run and the cloth recorded.
# Before the first frame, TRANSITION frames take the body from the pose the
# garment was sewn in (stored at the sew, see store_sew_pose) to the pose of
# the first frame, as MD does.
import os, json, struct
import numpy as np
import bpy
from bpy.types import Operator
from mathutils import Matrix
from mathutils.kdtree import KDTree

from . import newton_live as NL, build, avatar, sim

CACHE_MOD = "CD_AnimCache"
FOLLOW_NEAR = 0.015     # m: cloth this close to the skin moves with it fully
FOLLOW_FAR = 0.10       # m: and from this far on not at all


# ---------------------------------------------------------------- the sew pose

def _rig(context):
    av = context.scene.cd.avatar
    return avatar.find_armature(av) if av is not None else None


def store_sew_pose(context, g):
    """Remember the rig's pose the garment was sewn in (each bone's basis)."""
    rig = _rig(context)
    if rig is None:
        return
    g["cd_sew_pose"] = json.dumps({pb.name: [x for row in pb.matrix_basis for x in row]
                                   for pb in rig.pose.bones})


class _SewPose:
    """With: the rig shows the stored sew pose (its action switched off)."""

    def __init__(self, context, g):
        self.context, self.g = context, g
        self.rig = _rig(context)
        self.saved = None

    def __enter__(self):
        rig = self.rig
        raw = self.g.get("cd_sew_pose")
        if rig is None or not raw:
            return False
        pose = json.loads(raw)
        ad = rig.animation_data
        self.saved = ({pb.name: pb.matrix_basis.copy() for pb in rig.pose.bones},
                      ad.action_influence if ad else None)
        if ad is not None:
            ad.action_influence = 0.0
        for pb in rig.pose.bones:
            m = pose.get(pb.name)
            if m:
                pb.matrix_basis = Matrix([m[0:4], m[4:8], m[8:12], m[12:16]])
        self.context.view_layer.update()
        return True

    def __exit__(self, *exc):
        if self.saved is None:
            return False
        basis, infl = self.saved
        for pb in self.rig.pose.bones:
            if pb.name in basis:
                pb.matrix_basis = basis[pb.name]
        ad = self.rig.animation_data
        if ad is not None and infl is not None:
            ad.action_influence = infl
        self.context.view_layer.update()
        return False


# ---------------------------------------------------------------- reading

def _points(context, srcs):
    out = []
    dg = context.evaluated_depsgraph_get()
    for src in srcs:
        with sim.sim_cage_only(src):
            context.view_layer.update()
            dg = context.evaluated_depsgraph_get()
            ev = src.evaluated_get(dg)
            me = ev.to_mesh()
            try:
                out.append(NL._mesh_world(ev, me))
            finally:
                ev.to_mesh_clear()
    return out


def _caches_off(objs):
    off = []
    for o in objs:
        m = o.modifiers.get(CACHE_MOD)
        if m is not None and m.show_viewport:
            m.show_viewport = False
            off.append(m)
    return off


def cache_dir():
    """Next to the .blend (cd_cache), or for an unsaved file the system temp
    folder: not Blender's own temp folder, which goes when Blender closes."""
    if bpy.data.filepath:
        d = bpy.path.abspath("//cd_cache")
    else:
        import tempfile
        d = os.path.join(tempfile.gettempdir(), "cd_cache")
    os.makedirs(d, exist_ok=True)
    return d


def write_pc2(path, frames, start, rate=1.0):
    frames = np.asarray(frames, dtype=np.float32)
    n_s, n_p = frames.shape[0], frames.shape[1]
    with open(path, "wb") as f:
        f.write(struct.pack("<12siiffi", b"POINTCACHE2\0", 1, n_p, float(start), float(rate), n_s))
        f.write(frames.tobytes())


def attach_cache(g, path, start):
    m = g.modifiers.get(CACHE_MOD)
    if m is None:
        m = g.modifiers.new(CACHE_MOD, 'MESH_CACHE')
    m.cache_format = 'PC2'
    m.filepath = path
    m.frame_start = float(start)
    m.frame_scale = 1.0
    m.play_mode = 'SCENE'
    m.deform_mode = 'OVERWRITE'
    m.interpolation = 'LINEAR'
    m.forward_axis, m.up_axis = 'POS_Y', 'POS_Z'
    m.show_viewport = m.show_render = True
    i = list(g.modifiers).index(m)
    if i != 0:
        g.modifiers.move(i, 0)       # before subdivision / solidify
    return m


def clear_cache(g):
    m = g.modifiers.get(CACHE_MOD)
    if m is not None:
        g.modifiers.remove(m)


# ---------------------------------------------------------------- the run

def _binding(body_rest, cloth):
    """For each cloth point: the 4 nearest body points, their weights, and
    how much it follows the skin (1 close to it, 0 far)."""
    kd = KDTree(len(body_rest))
    for i, p in enumerate(body_rest):
        kd.insert(p.tolist(), i)
    kd.balance()
    idx = np.zeros((len(cloth), 4), dtype=np.int64)
    w = np.zeros((len(cloth), 4), dtype=np.float64)
    near = np.zeros(len(cloth), dtype=np.float64)
    for c, p in enumerate(cloth):
        hits = kd.find_n(p.tolist(), 4)
        ds = np.array([h[2] for h in hits]) + 1e-4
        ii = np.array([h[1] for h in hits])
        ww = 1.0 / ds
        idx[c, :len(ii)] = ii
        w[c, :len(ii)] = ww / ww.sum()
        near[c] = ds.min()
    follow = np.clip(1.0 - (near - FOLLOW_NEAR) / (FOLLOW_FAR - FOLLOW_NEAR), 0.0, 1.0)
    return idx, w, follow


def targets_of(context, all_garments=True):
    scn = context.scene
    gs = [o for o in scn.objects if o.cd.is_garment and o.data and len(o.data.vertices)]
    if not all_garments:
        a = context.active_object
        gs = [o for o in gs if o is a or (a is not None and a.cd.garment == o.cd.garment)]
    return sorted([g for g in gs if NL.can_continue(g)], key=lambda o: (o.cd.layer, o.name))


def anim_steps(context, targets, msgs, transition=None, follow=None):
    """Simulate targets (inner first) over the scene's frame range. Yields
    (garment, done, planned) after every frame."""
    scn = context.scene
    S = scn.cd_newton
    transition = S.anim_transition if transition is None else transition
    follow = S.anim_follow if follow is None else follow
    f0, f1 = scn.frame_start, scn.frame_end
    keep_frame = scn.frame_current
    n_frames = f1 - f0 + 1
    plan = len(targets) * (n_frames + transition)
    done = 0
    for g in targets:
        clear_cache(g)
    try:
        for g in targets:
            # the colliders where the garment was sewn: sew pose, no caches
            srcs = []
            off = _caches_off([o for o in scn.objects if o.cd.is_garment])
            with _SewPose(context, g) as had_pose:
                cols = NL.colliders(context, g, keep=srcs)
            for m in off:
                m.show_viewport = True
            rest_pts = [c[0] for c in cols]
            scn.frame_set(f0)
            start_pts = _points(context, srcs)
            sub = max(1, int(S.anim_subframes))
            extra = dict(fps=sub * scn.render.fps / max(scn.render.fps_base, 1e-6),
                         substeps=max(S.substeps, 12))
            eng = NL.make_engine(context, g, sew_frames=0, cols=cols, extra=extra)
            body_i = 0
            bind = _binding(rest_pts[body_i], eng.positions())
            idx, w, fol = bind
            fol = fol * follow
            # 3D pins: in space they stay, fixed to the avatar they ride on
            # their bit of skin exactly
            p_idx = getattr(eng, "pin_idx", np.zeros(0, np.int64))
            p_av = getattr(eng, "pin_av", np.zeros(0, bool))
            av_idx = p_idx[p_av]
            av_bv = None
            if len(av_idx):
                from . import pins as _pins
                av_bv, _ = _pins.bind_to_body(rest_pts[body_i], eng.positions()[av_idx].astype(np.float64))
            still = p_idx[~p_av]
            prev = rest_pts
            rec = []
            good = eng.positions()

            def advance(new):
                # the frame in `sub` steps, the colliders moving a share each
                # time: a walking leg moves ~10 cm a frame, and in one jump
                # it went through the trouser leg round it
                nonlocal prev
                old = prev
                for s in range(1, sub + 1):
                    t = s / sub
                    mid = [a + (b - a) * t if len(a) == len(b) else b for a, b in zip(old, new)]
                    eng.move_colliders(mid)
                    b0, b1 = prev[body_i], mid[body_i]
                    if len(b0) == len(b1):
                        d = ((b1[idx] - b0[idx]) * w[..., None]).sum(1) * fol[:, None]
                        if len(still):
                            d[still] = 0.0
                        if av_bv is not None:
                            d[av_idx] = b1[av_bv] - b0[av_bv]
                        eng.shift(d)
                    prev = mid
                    eng.frame()

            for k in range(transition):
                t = (k + 1) / transition
                t = t * t * (3 - 2 * t)
                advance([a + (b - a) * t if len(a) == len(b) else b for a, b in zip(rest_pts, start_pts)])
                done += 1
                yield g, done, plan
            for f in range(f0, f1 + 1):
                if f != f0:
                    scn.frame_set(f)
                    advance(_points(context, srcs))
                else:
                    advance(start_pts)
                q = eng.positions()
                if not eng.healthy(q):
                    msgs.append("%s: the solver blew up at frame %d; kept the frames before" % (g.cd.garment, f))
                    break
                rec.append(q)
                done += 1
                yield g, done, plan
            if rec:
                mw = np.array(g.matrix_world, dtype=np.float64)
                inv = np.linalg.inv(mw)
                frames = [(q.astype(np.float64) @ inv[:3, :3].T + inv[:3, 3]) for q in rec]
                path = os.path.join(cache_dir(), "%s.pc2" % bpy.path.clean_name(g.name))
                write_pc2(path, frames, f0)
                attach_cache(g, path, f0)
                n_open, gap = eng.open_seams()
                msgs.append("%s: %d frames%s%s" % (
                    g.cd.garment, len(rec), "" if had_pose else " (no sew pose stored: started from frame %d)" % f0,
                    ", %d stitches open (widest %.0f mm)" % (n_open, gap * 1000) if n_open else ""))
    finally:
        scn.frame_set(keep_frame)


# ---------------------------------------------------------------- operators

class CD_OT_newton_animate(Operator):
    bl_idname = "cd.newton_animate"
    bl_label = "Simulate Animation"
    bl_description = ("Simulate the garments sewn with Newton over the scene's frame range as the avatar "
                      "moves (Marvelous Designer's animation simulation), and play the result back from a "
                      "cache. Esc stops")
    bl_options = {'REGISTER'}

    all_garments: bpy.props.BoolProperty(name="All Garments", default=True)

    @classmethod
    def poll(cls, context):
        return context.scene.cd.avatar is not None and NL.newton_available(context) and not NL.running()

    def _start(self, context):
        self.targets = targets_of(context, self.all_garments)
        if not self.targets:
            self.report({'ERROR'}, "No garment sewn with Newton to animate: Sew first (not Finalize)")
            return False
        self.msgs = []
        self.gen = anim_steps(context, self.targets, self.msgs)
        return True

    def execute(self, context):
        if not self._start(context):
            return {'CANCELLED'}
        for _ in self.gen:
            pass
        self.report({'INFO'}, "Animated: " + "; ".join(self.msgs))
        return {'FINISHED'}

    def invoke(self, context, event):
        if not self._start(context):
            return {'CANCELLED'}
        wm = context.window_manager
        self._timer = wm.event_timer_add(0.001, window=context.window)
        wm.modal_handler_add(self)
        wm.progress_begin(0, 100)
        return {'RUNNING_MODAL'}

    def _end(self, context):
        wm = context.window_manager
        wm.event_timer_remove(self._timer)
        wm.progress_end()
        context.workspace.status_text_set(None)

    def modal(self, context, event):
        if event.type == 'ESC':
            self.gen.close()
            self._end(context)
            self.report({'WARNING'}, "Simulate Animation stopped; garments finished so far keep their cache")
            return {'CANCELLED'}
        if event.type != 'TIMER':
            return {'PASS_THROUGH'}
        try:
            g, done, plan = next(self.gen)
        except StopIteration:
            self._end(context)
            self.report({'INFO'}, "Animated: " + "; ".join(self.msgs))
            return {'FINISHED'}
        except Exception as e:
            self._end(context)
            self.report({'ERROR'}, "Simulate Animation failed: %s" % e)
            return {'CANCELLED'}
        context.window_manager.progress_update(int(100 * done / max(1, plan)))
        context.workspace.status_text_set("Simulate Animation: %s, %d / %d (Esc stops)" % (g.cd.garment, done, plan))
        for a in context.screen.areas:
            if a.type == 'VIEW_3D':
                a.tag_redraw()
        return {'RUNNING_MODAL'}


class CD_OT_clear_anim_cache(Operator):
    bl_idname = "cd.clear_anim_cache"
    bl_label = "Clear Animation"
    bl_description = "Remove the simulated animation from the garments (back to the sewn drape)"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        n = 0
        for o in context.scene.objects:
            if o.modifiers.get(CACHE_MOD):
                clear_cache(o)
                n += 1
        self.report({'INFO'}, "Cleared %d garment(s)" % n)
        return {'FINISHED'}


CLASSES = (CD_OT_newton_animate, CD_OT_clear_anim_cache)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
