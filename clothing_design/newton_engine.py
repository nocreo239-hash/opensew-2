# Live cloth on the GPU with Newton (SolverVBD), for the Live Drape tool.
#
# Imported only when Live Drape starts (newton_live adds Newton's folder to
# sys.path first), so the add-on loads without Newton installed.
#
# The garment is the one OpenSew builds: the 3D arrangement is the start,
# the flat pattern (the "Fabric" UV, in metres) is the rest shape, and the
# loose edges are the stitches. Stitches are implicit springs whose rest
# length is brought down to 0 while the gravity is off, then gravity comes on.
import time
import numpy as np
import warp as wp
import newton
from newton import Mesh, ParticleFlags

wp.config.quiet = True
_READY = [False]

MAX_GRAB = 1024
SELF_REBUILD = 30      # frames between rebuilds of the self-contact search tree

DEFAULTS = dict(
    substeps=10, iterations=5, fps=60,
    density=0.2, radius=0.004,
    tri_ke=1.0e3, tri_ka=1.0e3, tri_kd=1.0e-4,
    edge_ke=1.0e-4, edge_kd=1.0e-3,
    sew_ke=2.0e3, sew_kd=1.0e-2,
    contact_ke=1.0e5, contact_kd=1.0e-2, mu=0.3, contact_gap=0.005,
    sew_frames=90, gravity=-9.81, graph=True,
    # softer body contact while the seams close: at full stiffness a lowered
    # arm holds the armpit seams open (The Beast: 21 open), softer they close
    sew_contact_ke=1.0e4,
    # OpenSew's mesher leaves sliver triangles, and the points on them get
    # almost no mass (7e-12 kg on The Beast's t-shirt): stiffer stitches then
    # blow them up. Every point weighs at least this share of the median.
    min_mass=0.5,
    # force cap while sewing: a stitch never pulls with more than
    # sew_ke * sew_slack, so wide seams over the shoulder wrap around the body
    # instead of being dragged straight through it (0 = no cap)
    sew_slack=0.0,
    # frames over which each triangle's rest shape goes from the shape it has
    # at the start (OpenSew's wrapped arrangement, or the drape before a
    # pattern edit) to the flat pattern. OpenSew wraps a jacket's pieces with
    # up to 4x strain (fronts +37%, sleeves -30% at p95 on The Beast); taken
    # at once that springs back and crumples the fronts in 8 frames.
    rest_morph=45,
    # friction of a garment worn underneath, as a shape (the body's is 1.0).
    # It was 0 to help a jacket's seams close over a t-shirt, but on a slippery
    # t-shirt the jacket's pieces, shrinking from their wrapped shape to the
    # pattern while the seams close, slid up it: hem 13-19 cm above the
    # t-shirt's and sleeves bunched at the elbow (The Beast, 2026-11-29). At
    # 1.0 the jacket and hoodie end at the t-shirt hem and the cuffs at the
    # wrist (Nora and Theo too); 3-13 stitches stay open, all under 30 mm,
    # which Finalize welds.
    layer_mu=1.0,
    # self-collision (Marvelous Designer has it on): the cloth keeps self_margin
    # off itself, so folds stack instead of passing through each other. The two
    # ends of a stitch, and the cloth round them, are left out of it, or the
    # seams could never close past the margin.
    # 3 rows round each stitch left out: on The Beast's sewn jacket 1 row let
    # 18-20 stitches open again, 3 rows 4-8 (all < 20 mm, at the shoulder
    # by the neck, where front and back overlapped after sewing)
    self_contact=True, self_margin=0.0025, self_gap=0.0018, self_seam_rings=3,
    # Newton uses soft_contact_ke for the cloth against itself as well as (as
    # half of an average with the shape's) against the body. At the body's
    # 1e5, fifty times the stitches, a silk jacket's seams were pushed open
    # and it slid off The Beast to the floor. Self-contact gets its own
    # stiffness; the shapes' are raised so the body stays as firm.
    self_ke=3.0e3,
)


def _init():
    if not _READY[0]:
        wp.init()
        _READY[0] = True


def _color_with_stitches(b, n, pairs):
    """Graph colouring for VBD with the stitches in it.

    VBD solves the points of one colour at the same time. builder.color()
    only links points that share a triangle or a bending edge, so the two
    ends of a stitch could land in the same colour and be solved against each
    other's old positions: stiff stitches then oscillate and blow up."""
    try:
        from newton._src.sim.graph_coloring import construct_particle_graph, color_graph
        tri = np.array(b.tri_indices, dtype=np.int32).reshape(-1, 3)
        bend = np.array(b.edge_indices, dtype=np.int32).reshape(-1, 4) if b.edge_indices else None
        mask_b = (np.abs(np.array(b.edge_bending_properties))[:, :2].sum(1) > 0) if bend is not None else None
        g = construct_particle_graph(tri, np.ones(len(tri), dtype=bool), bend, mask_b, None, None).numpy()
        e = np.vstack([g.reshape(-1, 2), np.sort(np.asarray(pairs, dtype=np.int32).reshape(-1, 2), axis=1)])
        e = e[e[:, 0] != e[:, 1]]
        e = np.unique(e, axis=0).astype(np.int32)
        b.particle_color_groups = color_graph(n, wp.array(e, dtype=int, device="cpu"))
    except Exception as ex:
        print("[clothing_design] Newton: stitch colouring failed (%s), using the default" % ex)
        b.color(include_bending=True)


@wp.kernel
def _place_grabbed(idx: wp.array[int], off: wp.array[wp.vec3], tgt: wp.array[wp.vec3],
                   count: wp.array[int], q0: wp.array[wp.vec3], q1: wp.array[wp.vec3],
                   v0: wp.array[wp.vec3], v1: wp.array[wp.vec3]):
    t = wp.tid()
    if t < count[0]:
        p = tgt[0] + off[t]
        i = idx[t]
        q0[i] = p
        q1[i] = p
        v0[i] = wp.vec3(0.0, 0.0, 0.0)
        v1[i] = wp.vec3(0.0, 0.0, 0.0)


PRESS_ACCEL = 100.0     # m/s of outward speed added a frame per unit of P["pressure"] (1 on the slider: 0.1 m/s)


class ClothEngine:
    """One garment on the GPU.

    verts (n,3) world start positions, rest2d (n,2) flat pattern in metres,
    tris (m,3), pairs (k,2) stitches, colliders [(points (p,3), tris (t,3))].
    sew_frames: frames with gravity off while the stitches close (0 = gravity
    from the start, for a garment that is already sewn)."""

    def __init__(self, verts, rest2d, tris, pairs, colliders, params=None, sew_frames=None):
        _init()
        P = dict(DEFAULTS)
        P.update(params or {})
        P["substeps"] = max(2, int(P["substeps"]) // 2 * 2)   # even: the graph swaps states
        if sew_frames is not None:
            P["sew_frames"] = int(sew_frames)
        self.P = P
        verts = np.ascontiguousarray(verts, dtype=np.float32)
        tris = np.ascontiguousarray(tris, dtype=np.int32).reshape(-1, 3)
        pairs = np.ascontiguousarray(pairs, dtype=np.int32).reshape(-1, 2)
        self.n = n = len(verts)
        self.tris, self.pairs = tris, pairs
        t0 = time.perf_counter()

        rest = np.zeros((n, 3), dtype=np.float64)
        rest[:, :2] = rest2d
        b = newton.ModelBuilder(up_axis=newton.Axis.Z)
        b.add_cloth_mesh(pos=wp.vec3(0.0, 0.0, 0.0), rot=wp.quat_identity(), scale=1.0,
                         vel=wp.vec3(0.0, 0.0, 0.0), vertices=[wp.vec3(*v) for v in rest.tolist()],
                         indices=tris.flatten().tolist(), density=P["density"],
                         tri_ke=P["tri_ke"], tri_ka=P["tri_ka"], tri_kd=P["tri_kd"],
                         edge_ke=P["edge_ke"], edge_kd=P["edge_kd"], particle_radius=P["radius"])
        for i, j in pairs.tolist():
            b.add_spring(i, j, P["sew_ke"], P["sew_kd"], control=0.0)
        # elastic edges (MD's Elastic): springs along the edge pulling it to
        # a share of its cut length; kept after the stitches in the spring list
        elastic = list(P.get("elastic") or ())
        for (ei, ej, _rest, eke) in elastic:
            b.add_spring(int(ei), int(ej), float(eke), P["sew_kd"], control=0.0)
        self.elastic_rest = np.array([e[2] for e in elastic], dtype=np.float32)
        self.col_meshes = []     # one per collider given (None if empty): move_colliders
        for col in colliders:
            pts, ct = col[0], col[1]
            margin = float(col[2]) if len(col) > 2 else 0.0    # a garment layer's thickness
            pts = np.ascontiguousarray(pts, dtype=np.float32)
            ct = np.ascontiguousarray(ct, dtype=np.int32).reshape(-1)
            if len(pts) and len(ct):
                # a garment layer is slippery (friction is the mean of the
                # cloth's and the shape's): at the body's 0.65 a jacket over a
                # t-shirt kept 10-17 seams open, caught on it; at 0.15, 2-4
                cfg = (newton.ModelBuilder.ShapeConfig(margin=margin, mu=P["layer_mu"])
                       if margin > 0 else None)
                mesh = Mesh(pts, ct)
                b.add_shape_mesh(body=-1, xform=wp.transform_identity(), mesh=mesh, cfg=cfg)
                self.col_meshes.append(mesh)
            else:
                self.col_meshes.append(None)
        # fold lines (Marvelous Designer's Fold Angle on seams and internal
        # lines): extra bending elements whose rest angle is the fold
        folds = list(P.get("folds") or ())
        self.n_folds = len(folds)
        if folds:
            fa = np.array(folds, dtype=np.float64)
            # NaN rest: the angle the cloth starts at (Newton measures it) -
            # a pleat placed already folded
            for sel, rest in ((~np.isnan(fa[:, 4]), "set"), (np.isnan(fa[:, 4]), None)):
                f = fa[sel]
                if not len(f):
                    continue
                b.add_edges(f[:, 0].astype(int).tolist(), f[:, 1].astype(int).tolist(),
                            f[:, 2].astype(int).tolist(), f[:, 3].astype(int).tolist(),
                            rest=f[:, 4].tolist() if rest else None, edge_ke=f[:, 5].tolist(),
                            edge_kd=[float(P["edge_kd"])] * len(f))
        _color_with_stitches(b, n, pairs)
        model = b.finalize()
        # Strengthen (MD): a firmer piece - its bending scaled by a per-point
        # factor. Bending only: scaling the stretch as well (x20 = 20000) left
        # VBD's few iterations unable to converge the bending, and a strip
        # held at one end drooped 12.5 cm instead of staying out (2 cm up
        # with the bending alone). Set before the solvers are made: the tiled
        # kernel is specialised from the materials at construction
        vs = P.get("vertex_stiff")
        if vs is not None and len(vs) == n and np.any(np.abs(np.asarray(vs) - 1.0) > 1e-6):
            vs = np.asarray(vs, dtype=np.float64)
            if model.edge_count:
                E = model.edge_indices.numpy().astype(np.int64)
                ebp = model.edge_bending_properties.numpy()
                # past ~1 the bending stops converging (2.0 drooped like 0.01)
                ebp[:, 0] = np.minimum(ebp[:, 0] * vs[E[:, 2:4]].mean(1), np.maximum(ebp[:, 0], 1.0))
                model.edge_bending_properties.assign(ebp.astype(np.float32))
        if P["min_mass"] > 0:
            m = model.particle_mass.numpy()
            m = np.maximum(m, float(np.median(m)) * P["min_mass"]).astype(np.float32)
            model.particle_mass.assign(m)
            model.particle_inv_mass.assign((1.0 / m).astype(np.float32))
        model.soft_contact_ke = P["contact_ke"]
        model.soft_contact_kd = P["contact_kd"]
        model.soft_contact_mu = P["mu"]
        self.model = model
        self.shape_ke0 = model.shape_material_ke.numpy().copy() if model.shape_count else None

        self.s0, self.s1 = model.state(), model.state()
        self.s0.particle_q.assign(verts)
        self.s1.particle_q.assign(verts)
        self.control = model.control()
        self.flags0 = model.particle_flags.numpy().copy()
        self.pinned = np.zeros(n, dtype=bool)
        self.frozen = None
        if len(pairs):
            self.gap0 = np.linalg.norm(verts[pairs[:, 0]] - verts[pairs[:, 1]], axis=1).astype(np.float32)
        else:
            self.gap0 = np.zeros(0, dtype=np.float32)
        if len(self.gap0) or len(self.elastic_rest):
            model.spring_rest_length.assign(np.concatenate([self.gap0, self.elastic_rest]))

        self._setup_morph(verts)

        self.pipe = newton.CollisionPipeline(model, soft_contact_gap=P["contact_gap"])
        self.contacts = self.pipe.contacts()
        self.self_contact = False
        kw = {}
        if P["self_contact"]:
            try:
                vmap, emap = self._stitch_filters(model, pairs, int(P["self_seam_rings"]))
                kw = dict(particle_enable_self_contact=True,
                          particle_self_contact_margin=float(P["self_margin"]),
                          particle_self_contact_gap=float(P["self_gap"]),
                          particle_external_vertex_contact_filtering_map=vmap,
                          particle_external_edge_contact_filtering_map=emap)
            except Exception as e:
                print("[clothing_design] Newton: self-collision off (%s)" % e)
                kw = {}
        # Self-contact caps how far a point moves per step (a share of the
        # contact distance), so seams a few cm apart could not close: 61 of
        # 262 open on The Beast's jacket at 700 ms a frame. It is used once
        # the stitching is done; the sew runs on a solver without it.
        self.solver_plain = newton.solvers.SolverVBD(model, iterations=P["iterations"],
                                                     particle_enable_self_contact=False)
        self.solver_self = None
        if kw:
            try:
                self.solver_self = newton.solvers.SolverVBD(model, iterations=P["iterations"], **kw)
                self.self_contact = True
            except Exception as e:
                print("[clothing_design] Newton: self-collision failed (%s), off" % repr(e)[:200])
        self.solver = self.solver_plain
        self.dt = 1.0 / P["fps"] / P["substeps"]

        self.g_idx = wp.zeros(MAX_GRAB, dtype=int)
        self.g_off = wp.zeros(MAX_GRAB, dtype=wp.vec3)
        self.g_tgt = wp.zeros(1, dtype=wp.vec3)
        self.g_cnt = wp.zeros(1, dtype=int)
        self.grabbed = None

        self.frame_no = 0
        self.gravity_on = P["sew_frames"] <= 0
        if (self.gravity_on or P.get("self_during_sew")) and self.solver_self is not None:
            self.solver = self.solver_self
        model.set_gravity((0.0, 0.0, P["gravity"] if self.gravity_on else 0.0))
        self._contact_ke(P["contact_ke"] if self.gravity_on else P["sew_contact_ke"])
        self.graph = None
        self._rebuilt_at = 0
        self._rebuild_self()
        self._capture()
        self.build_seconds = time.perf_counter() - t0
        self.last_ms = 0.0

    @staticmethod
    def _stitch_filters(model, pairs, rings=2):
        """Self-contact pairs to skip: each stitched point against the
        triangles round its partner (the partner and its ring), and each edge
        at a stitched point against the edges there. Without this the two
        sides of a seam push each other off at the contact margin."""
        n = model.particle_count
        T = model.tri_indices.numpy().astype(np.int64).reshape(-1, 3)
        vt = [[] for _ in range(n)]
        nb = [set() for _ in range(n)]
        for t, (a, b, c) in enumerate(T.tolist()):
            vt[a].append(t); vt[b].append(t); vt[c].append(t)
            nb[a].update((b, c)); nb[b].update((a, c)); nb[c].update((a, b))
        E = model.edge_indices.numpy().astype(np.int64).reshape(-1, 4) if model.edge_count else np.zeros((0, 4), np.int64)
        ve = [[] for _ in range(n)]
        for e, (_, _, a, b) in enumerate(E.tolist()):
            if a >= 0:
                ve[a].append(e)
            if b >= 0:
                ve[b].append(e)
        partner = {}
        for i, j in np.asarray(pairs).reshape(-1, 2).tolist():
            partner.setdefault(i, set()).add(j)
            partner.setdefault(j, set()).add(i)
        def grow(seed):
            near = set(seed)
            front = set(seed)
            for _ in range(rings):
                nxt = set()
                for v in front:
                    nxt |= nb[v]
                front = nxt - near
                near |= front
            return near

        # each side of the seam, out to `rings` rows, is left out against the
        # other side out to `rings` rows: the cloth meets there by design
        vmap, emap = {}, {}
        for i, ps in partner.items():
            other = grow(ps)
            tris, edges = set(), set()
            for v in other:
                tris.update(vt[v])
                edges.update(ve[v])
            for v in grow([i]):
                if tris:
                    vmap.setdefault(v, set()).update(tris)
                for e in ve[v]:
                    emap.setdefault(e, set()).update(edges)
        return vmap, emap

    # ------------------------------------------------------------ rest morph
    @staticmethod
    def _bases(qp, rp):
        """Triangle rest bases in Newton's own frame (first edge on x), so
        bases taken from different shapes can be blended entry by entry."""
        n = np.cross(qp, rp)
        n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-20)
        e1 = qp / np.maximum(np.linalg.norm(qp, axis=1, keepdims=True), 1e-20)
        e2 = np.cross(n, e1)
        fr = np.stack((e1, e2), axis=-1)
        return np.swapaxes(fr, -2, -1) @ np.stack((qp, rp), axis=-1)

    def _setup_morph(self, verts):
        self.morph = None
        M = int(self.P["rest_morph"])
        if M <= 0:
            return
        m = self.model
        T = m.tri_indices.numpy().astype(np.int64)
        D1 = np.linalg.inv(m.tri_poses.numpy().astype(np.float64))
        a1 = m.tri_areas.numpy().astype(np.float64)
        q = verts.astype(np.float64)
        D0 = self._bases(q[T[:, 1]] - q[T[:, 0]], q[T[:, 2]] - q[T[:, 0]])
        a0 = 0.5 * np.linalg.det(D0)
        bad = ~np.isfinite(D0).all(axis=(1, 2)) | (a0 < 0.05 * a1)
        D0[bad] = D1[bad]
        if np.abs(D0 - D1).max() < 1e-6:
            return
        self.morph = (D0, D1, M)
        self._apply_morph(0.0)

    def _apply_morph(self, t):
        D0, D1, _ = self.morph
        t = t * t * (3.0 - 2.0 * t)
        D = D0 + (D1 - D0) * t
        self.model.tri_poses.assign(np.linalg.inv(D).astype(np.float32))
        self.model.tri_areas.assign((0.5 * np.linalg.det(D)).astype(np.float32))

    # ------------------------------------------------------------ stepping
    def _simulate(self):
        self.pipe.collide(self.s0, self.contacts)
        for _ in range(self.P["substeps"]):
            self.s0.clear_forces()
            wp.launch(_place_grabbed, dim=MAX_GRAB,
                      inputs=[self.g_idx, self.g_off, self.g_tgt, self.g_cnt],
                      outputs=[self.s0.particle_q, self.s1.particle_q,
                               self.s0.particle_qd, self.s1.particle_qd])
            self.solver.step(self.s0, self.s1, self.control, self.contacts, self.dt)
            self.s0, self.s1 = self.s1, self.s0

    def _capture(self):
        self.graph = None
        if not self.P["graph"]:
            return
        try:
            with wp.ScopedCapture() as cap:
                self._simulate()
            self.graph = cap.graph
        except Exception as e:
            print("[clothing_design] Newton: CUDA graph off (%s)" % repr(e)[:200])
            self.graph = None

    def _contact_ke(self, body_ke):
        """Body contact at body_ke; with self-contact running, the cloth
        against itself at P["self_ke"] (see DEFAULTS). Takes effect at the
        next capture (the value is baked into the CUDA graph)."""
        m = self.model
        if self.solver_self is not None and self.solver is self.solver_self:
            s = float(self.P["self_ke"])
            m.soft_contact_ke = s
            if self.shape_ke0 is not None:
                # avg = (s + shape) / 2 must equal (body_ke + shape0) / 2
                m.shape_material_ke.assign((body_ke + self.shape_ke0 - s).astype(np.float32))
        else:
            m.soft_contact_ke = body_ke
            if self.shape_ke0 is not None:
                m.shape_material_ke.assign(self.shape_ke0.astype(np.float32))

    def _bvh_ids(self):
        try:
            d = self.solver_self.trimesh_collision_detector
            return (d.bvh_tris.id, d.bvh_edges.id if d.bvh_edges is not None else 0)
        except Exception:
            return None

    def _rebuild_self(self):
        """Self-contact searches a tree of the cloth's triangles and edges.
        Newton builds it from the flat pattern, where OpenSew's pieces lie on
        top of each other, and then only refits it: on The Beast's jacket each
        search then walked most of the tree, 500 ms a frame. Built again from
        where the cloth is, and every SELF_REBUILD frames as it moves. Returns
        True when the tree moved in memory (the CUDA graph must be captured
        again)."""
        if self.solver_self is None or self.solver is not self.solver_self:
            return False
        before = self._bvh_ids()
        try:
            self.solver_self.rebuild_bvh(self.s0)
        except Exception as e:
            print("[clothing_design] Newton: self-contact tree rebuild failed (%s)" % e)
        self._rebuilt_at = self.frame_no
        return self._bvh_ids() != before

    def set_gravity(self, on):
        on = bool(on)
        if on == self.gravity_on:
            return
        self.gravity_on = on
        self.model.set_gravity((0.0, 0.0, self.P["gravity"] if on else 0.0))
        if self.solver_self is not None:
            self.solver = self.solver_self if (on or self.P.get("self_during_sew")) else self.solver_plain
        try:
            from newton.solvers import SolverNotifyFlags
            for s in {id(self.solver_plain): self.solver_plain,
                      id(self.solver_self): self.solver_self}.values():
                if s is not None:
                    s.notify_model_changed(SolverNotifyFlags.MODEL_PROPERTIES)
        except Exception:
            pass
        self._contact_ke(self.P["contact_ke"] if on else self.P["sew_contact_ke"])
        self._rebuild_self()
        self._capture()

    @property
    def sewing(self):
        return self.frame_no < self.P["sew_frames"]

    def frame(self):
        t0 = time.perf_counter()
        k = self.frame_no
        sf = self.P["sew_frames"]
        if self.morph is not None and k < self.morph[2]:
            self._apply_morph(min(1.0, (k + 1) / self.morph[2]))
        slack = self.P["sew_slack"]
        if len(self.gap0) and (k < sf or slack > 0):
            ramp = max(1, int(sf * 0.66))
            rl = self.gap0 * max(0.0, 1.0 - (k + 1) / ramp)
            if slack > 0:
                # capped pull, kept after sewing too so a seam still open
                # keeps closing gently instead of snapping
                rl = np.maximum(rl, self.seam_gaps() - slack)
            self.model.spring_rest_length.assign(np.concatenate([rl.astype(np.float32), self.elastic_rest]))
        if float(self.P.get("pressure", 0.0)) > 0.0 and k >= sf:
            self._press()
        if k + 1 == sf:
            self.set_gravity(True)
        elif (self.solver_self is not None and self.solver is self.solver_self
              and k - self._rebuilt_at >= SELF_REBUILD):
            if self._rebuild_self():
                self._capture()
        if self.graph is not None:
            wp.capture_launch(self.graph)
        else:
            self._simulate()
        self.frame_no += 1
        wp.synchronize()
        self.last_ms = (time.perf_counter() - t0) * 1000.0

    PRESS_MAX = 0.006   # the slider's top (6) in its own units

    def _press(self):
        """Marvelous Designer's Pressure: the cloth pushed out along its
        normals each frame (a padded or inflated garment), turned away from
        the garment's middle; pinned points stay put."""
        q = self.positions().astype(np.float64)
        T = self.tris
        fn = np.cross(q[T[:, 1]] - q[T[:, 0]], q[T[:, 2]] - q[T[:, 0]])
        vn = np.zeros_like(q)
        for c in range(3):
            np.add.at(vn, T[:, c], fn)
        # each point's normal turned away from the garment's middle: the
        # pieces need not be wound alike (a cushion's two squares are meshed
        # the same way, and a single flip pushed both sides one way - it bent
        # instead of filling)
        # Which way is out is settled once, when the pushing starts, and kept
        # with the cloth: worked out again each frame, a sheet that drifted
        # past the middle turned round and the cushion flapped
        flip = getattr(self, "_press_flip", None)
        if flip is None or len(flip) != len(q):
            c0 = q.mean(axis=0)
            flip = ((q - c0) * vn).sum(axis=1) < 0.0
            self._press_flip = flip
        vn[flip] = -vn[flip]
        vn /= np.maximum(np.linalg.norm(vn, axis=1, keepdims=True), 1e-12)
        # a force, not a shove: velocity added outward each frame, as gravity
        # adds it downward, so the solver carries it with its own damping
        # (pushing the positions directly fought it: the cushion filled,
        # fell flat again and wandered off)
        dv = vn * min(float(self.P["pressure"]), self.PRESS_MAX) * PRESS_ACCEL
        dv[self.pinned] = 0.0
        free = ~self.pinned
        if free.any():
            dv[free] -= dv[free].mean(axis=0)     # it fills the garment, it does not carry it off
        for st in (self.s0, self.s1):
            qd = st.particle_qd.numpy() + dv.astype(np.float32)
            st.particle_qd.assign(qd)

    def run(self, frames):
        for _ in range(int(frames)):
            self.frame()

    # ------------------------------------------------------------ animation
    def move_colliders(self, points):
        """New positions for the colliders (a list in the order they were
        given, (p,3) world points each, same vertices). The search trees are
        refitted in place, so the captured CUDA graph keeps working."""
        for mesh, pts in zip(self.col_meshes, points):
            if mesh is None or pts is None:
                continue
            wm = getattr(mesh, "mesh", None)
            if wm is None:
                continue
            p = np.ascontiguousarray(pts, dtype=np.float32).reshape(-1, 3)
            if len(p) != wm.points.shape[0]:
                continue
            wm.points.assign(p)
            wm.refit()

    def shift(self, d):
        """Move every cloth point by d (n,3): carried along by the body."""
        d = np.asarray(d, dtype=np.float32).reshape(-1, 3)
        q = self.s0.particle_q.numpy() + d
        self.s0.particle_q.assign(q)
        self.s1.particle_q.assign(q)

    # ------------------------------------------------------------ reading
    def positions(self):
        return self.s0.particle_q.numpy()

    def seam_gaps(self, q=None):
        if not len(self.pairs):
            return np.zeros(0)
        q = self.positions() if q is None else q
        return np.linalg.norm(q[self.pairs[:, 0]] - q[self.pairs[:, 1]], axis=1)

    def healthy(self, q=None):
        """False when the solve has blown up (NaN, or points flung metres)."""
        q = self.positions() if q is None else q
        if not np.isfinite(q).all():
            return False
        g = self.seam_gaps(q)
        return not (len(g) and float(g.max()) > 1.0)

    def open_seams(self, tol=0.01):
        g = self.seam_gaps()
        return (int((g > tol).sum()), float(g.max()) if len(g) else 0.0)

    # ------------------------------------------------------------ grabbing
    def pick(self, ray_o, ray_d, max_dist):
        """Index of the cloth point nearest the eye within max_dist of the ray."""
        q = self.positions()
        o = np.asarray(ray_o, dtype=np.float32)
        d = np.asarray(ray_d, dtype=np.float32)
        d = d / max(1e-9, float(np.linalg.norm(d)))
        rel = q - o
        t = rel @ d
        perp = np.linalg.norm(rel - np.outer(t, d), axis=1)
        ok = np.nonzero((perp < max_dist) & (t > 0))[0]
        if not len(ok):
            return None
        # the nearest to the eye among the near ones, so the front of the
        # garment is picked rather than the back behind it
        best = ok[np.argsort(t[ok])[:8]]
        return int(best[np.argmin(perp[best])])

    def _set_flags(self):
        f = self.flags0.copy()
        off = self.pinned.copy()
        fr = getattr(self, "frozen", None)
        if fr is not None:
            off |= fr
        if self.grabbed is not None:
            off[self.grabbed] = True
        f[off] = f[off] & ~int(ParticleFlags.ACTIVE)
        self.model.particle_flags.assign(f)

    def set_frozen(self, idx, on=True):
        """Freeze points (a whole piece, as Marvelous Designer's Freeze): they
        hold still and the rest of the cloth drapes against them."""
        if getattr(self, "frozen", None) is None:
            self.frozen = np.zeros(self.n, dtype=bool)
        self.frozen[np.asarray(idx, dtype=np.int64)] = bool(on)
        self._set_flags()

    def copy_holds(self, other):
        """Take another engine's pins and frozen points (same mesh), so a
        pattern edit or a blow-up recovery does not drop them."""
        if other is None or other.n != self.n:
            return
        self.pinned = other.pinned.copy()
        fr = getattr(other, "frozen", None)
        self.frozen = fr.copy() if fr is not None else None
        self._set_flags()

    def _neighbours(self):
        nb = getattr(self, "_nb", None)
        if nb is None:
            nb = [[] for _ in range(self.n)]
            for a, b, c in self.tris.tolist():
                nb[a] += (b, c); nb[b] += (a, c); nb[c] += (a, b)
            self._nb = nb
        return nb

    def _connected_within(self, q, center, radius):
        """Points reachable over the cloth from center without leaving the
        radius: what a hand picking the fabric up takes. A plain distance test
        also took the sleeve, the other layer or the back behind it."""
        nb = self._neighbours()
        c = q[center]
        seen = {center}
        todo = [center]
        r2 = radius * radius
        while todo:
            i = todo.pop()
            for j in nb[i]:
                if j not in seen:
                    d = q[j] - c
                    if float(d @ d) < r2:
                        seen.add(j)
                        todo.append(j)
        return np.fromiter(seen, dtype=np.int64)

    def grab(self, center, radius):
        q = self.positions()
        c = q[center]
        sel = self._connected_within(q, center, radius)
        if not len(sel):
            sel = np.array([center])
        sel = sel[np.argsort(np.linalg.norm(q[sel] - c, axis=1))][:MAX_GRAB]
        self.grabbed = sel
        self.pinned[sel] = False
        idx = np.zeros(MAX_GRAB, dtype=np.int32)
        idx[:len(sel)] = sel
        off = np.zeros((MAX_GRAB, 3), dtype=np.float32)
        off[:len(sel)] = q[sel] - c
        self.g_idx.assign(idx)
        self.g_off.assign(off)
        self.g_tgt.assign(c.reshape(1, 3).astype(np.float32))
        self.g_cnt.assign(np.array([len(sel)], dtype=np.int32))
        self._set_flags()
        return c.copy()

    def move(self, target):
        self.g_tgt.assign(np.asarray(target, dtype=np.float32).reshape(1, 3))

    def release(self, pin=False):
        if self.grabbed is None:
            return
        if pin:
            self.pinned[self.grabbed] = True
        self.grabbed = None
        self.g_cnt.assign(np.array([0], dtype=np.int32))
        self._set_flags()

    def clear_pins(self):
        self.pinned[:] = False
        self._set_flags()
