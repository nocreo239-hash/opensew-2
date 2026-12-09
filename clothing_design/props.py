# Clothing Design - property definitions
import bpy
from bpy.props import (StringProperty, BoolProperty, FloatProperty, IntProperty,
                       EnumProperty, PointerProperty, CollectionProperty,
                       FloatVectorProperty)
from bpy.types import PropertyGroup, AddonPreferences

ANCHORS = [
    ('TORSO_FRONT', "Torso Front",  "Wrap on the front of the torso"),
    ('TORSO_BACK',  "Torso Back",   "Wrap on the back of the torso"),
    ('TORSO_LEFT',  "Torso Left",   "Wrap on the character's left side"),
    ('TORSO_RIGHT', "Torso Right",  "Wrap on the character's right side"),
    ('HIP_FRONT',   "Hip Front",    "Wrap on the front of the hips"),
    ('HIP_BACK',    "Hip Back",     "Wrap on the back of the hips"),
    ('ARM_L',       "Arm Left",     "Wrap around the left upper arm"),
    ('ARM_R',       "Arm Right",    "Wrap around the right upper arm"),
    ('LEG_L',       "Leg Left",     "Wrap around the left leg"),
    ('LEG_R',       "Leg Right",    "Wrap around the right leg"),
    ('HEAD_L',      "Head Left",    "Lay over the left half of the head, like a hood"),
    ('HEAD_R',      "Head Right",   "Lay over the right half of the head, like a hood"),
    ('FREE',        "Free",         "Use the object's own transform"),
]

FACING = [
    ('-Y', "-Y (default)", "Character faces -Y"),
    ('+Y', "+Y", "Character faces +Y"),
    ('-X', "-X", "Character faces -X"),
    ('+X', "+X", "Character faces +X"),
]

FIGURES = [
    ('AUTO',  "Auto",  "Tell man from woman by the measured proportions"),
    ('WOMAN', "Woman", "Draft women's blocks: shaped side seams, hem from the hip, "
                       "deeper neckline, sloped shoulder"),
    ('MAN',   "Man",   "Draft men's blocks: straight side seams, wider shoulder, "
                       "longer body, lower trouser rise"),
]


_MUTE = 0


class muted:
    """Suppress live re-sync while a batch of properties is being set."""
    def __enter__(self):
        global _MUTE
        _MUTE += 1
        return self

    def __exit__(self, *a):
        global _MUTE
        _MUTE -= 1
        return False


FABRICS = [
    ('CRISP', "Crisp / Tailored", "Holds its shape: fewer, larger folds"),
    ('SOFT',  "Soft / Jersey",    "Clings closely with fine folds"),
    ('STIFF', "Stiff / Denim",    "Very firm, broad folds"),
    ('LIGHT', "Light / Silk",     "Fluid, lots of fine folds"),
]

FABRIC_VALUES = {
    'CRISP': dict(tension=20.0, compress=120.0, shear=8.0,  bend=25.0,
                  quality=12, damping=1.6, mass=0.28, shrink=0.05),
    'SOFT':  dict(tension=15.0, compress=15.0,  shear=5.0,  bend=0.5,
                  quality=7,  damping=1.0, mass=0.30, shrink=0.0),
    'STIFF': dict(tension=25.0, compress=200.0, shear=15.0, bend=60.0,
                  quality=14, damping=1.8, mass=0.45, shrink=0.03),
    'LIGHT': dict(tension=12.0, compress=8.0,   shear=3.0,  bend=0.15,
                  quality=8,  damping=1.0, mass=0.15, shrink=0.0),
}


def _apply_fabric(self, context):
    v = FABRIC_VALUES.get(self.fabric)
    if not v:
        return
    global _MUTE
    _MUTE += 1
    try:
        self.stiff_tension = v["tension"]
        self.stiff_compress = v["compress"]
        self.stiff_shear = v["shear"]
        self.stiff_bend = v["bend"]
        self.quality = v["quality"]
        self.air_damping = v["damping"]
        self.mass = v["mass"]
        self.shrink = v["shrink"]
    finally:
        _MUTE -= 1


def _pick_garment(self, context):
    """Follow the garment list selection: everything else works on this one."""
    try:
        ob = bpy.data.objects[self.active_garment]
    except Exception:
        return
    if ob and ob.cd.is_garment:
        self.garment_name = ob.cd.garment


def _locked(context, garment):
    """A sewn or finished garment is not rebuilt from its flat pieces by a
    live update: that threw away a 5-minute sew (and the rig binding) on any
    click of Size, Subdivision, a piece's slider or a seam's checkbox. The
    value is kept and used at the next Unsew."""
    from . import build, ops
    if ops.sewing():
        return True             # never rebuild a garment under a running Sew
    g = bpy.data.objects.get("CD_Garment_" + garment) if garment else None
    if g is not None and build.is_locked(g):
        context.scene.cd.locked_note = g.cd.garment
        return True
    return False


def _hide_under_update(self, context):
    try:
        from . import shrink
        shrink.hide_covered(context, on=self.hide_under_layers)
    except Exception as e:
        print("[clothing_design] hide under layers failed:", e)


def _flip_update(self, context):
    if not _MUTE and self.auto_flip:
        self["auto_flip"] = False       # raw write: one rebuild, below
    _resync(self, context)


def _resync(self, context):
    """Live-update the 3D garment when an arrangement value changes."""
    if _MUTE or context.scene is None or not context.scene.cd.live_sync:
        return
    owner = getattr(self, "id_data", None)
    garment = (owner.cd.garment if isinstance(owner, bpy.types.Object) and owner.cd.is_pattern
               else context.scene.cd.garment_name)
    if _locked(context, garment):
        return
    try:
        from . import build
        build.sync_garment(context, report=None, garment=garment)
    except Exception as e:
        print("[clothing_design] live sync failed:", e)


class CDSeam(PropertyGroup):
    """One sewing relationship between a segment of piece A and a segment of piece B."""
    name:   StringProperty(default="Seam")
    obj_a:  PointerProperty(type=bpy.types.Object)
    seg_a:  StringProperty(default="")
    obj_b:  PointerProperty(type=bpy.types.Object)
    seg_b:  StringProperty(default="")
    # Pressing Flip did nothing while Auto Direction was on (the default): the
    # direction was worked out again on every rebuild. Flip from the UI now
    # turns Auto Direction off for that seam; code writes it inside muted().
    flip:   BoolProperty(default=False, description="Reverse the pairing direction "
                         "(turns Auto Direction off for this seam)",
                         update=_flip_update)
    auto_flip: BoolProperty(default=True, name="Auto Direction",
                            description="Work the stitch direction out from the arrangement. "
                                        "Turn off to use the Flip setting as given")
    enabled: BoolProperty(default=True, update=_resync)
    closed: BoolProperty(default=False, name="Include End Corners",
                         description="Stitch each segment through its end corner too. A "
                                     "segment's verts stop one short of the next segment, so a "
                                     "seam paired end to start sews one row off (about 18 mm)",
                         update=_resync)
    # free sewing (Marvelous Designer's Free Sewing): each side can be a part
    # of its edge, as a share of the edge's length from its start. Several
    # seams on parts of one edge sew it to several edges (N:1)
    # Fold Angle (MD): the seam is pressed to this angle - a collar turned
    # down, a lapel rolled back. Positive folds outward, negative toward the body
    fold_angle: FloatProperty(name="Fold Angle", default=0.0, min=-3.1416, max=3.1416, unit='ROTATION',
                              description="Angle the seam is pressed to (0 = no fold). Positive folds "
                                          "outward, negative toward the body. Used by Newton",
                              update=_resync)
    fold_strength: FloatProperty(name="Fold Strength", default=1.0, min=0.0, max=10.0,
                                 description="How firmly the fold holds", update=_resync)
    a_from: FloatProperty(name="A From", default=0.0, min=0.0, max=1.0, subtype='FACTOR', update=_resync)
    a_to:   FloatProperty(name="A To", default=1.0, min=0.0, max=1.0, subtype='FACTOR', update=_resync)
    b_from: FloatProperty(name="B From", default=0.0, min=0.0, max=1.0, subtype='FACTOR', update=_resync)
    b_to:   FloatProperty(name="B To", default=1.0, min=0.0, max=1.0, subtype='FACTOR', update=_resync)


def apply_piece_scale(ob):
    """Mirror a piece's Width/Length and its garment's Size into the object
    scale, so the 2D view shows the size the 3D garment is built at. The
    builder reads the object scale, so scaling a piece with S in the 2D view
    and pressing Sync does the same thing by hand."""
    import bpy as _bpy
    size = 1.0
    g = _bpy.data.objects.get("CD_Garment_" + ob.cd.garment)
    if g is not None and g.cd.is_garment:
        size = g.cd.size
    ob.scale = (ob.cd.scale_w * size, 1.0, ob.cd.scale_l * size)


def _rescale_piece(self, context):
    apply_piece_scale(self.id_data)
    _resync(self, context)


def _rescale_garment(self, context):
    g = self.id_data
    for ob in context.scene.objects:
        if ob.cd.is_pattern and ob.cd.garment == g.cd.garment:
            apply_piece_scale(ob)
    if _MUTE or not context.scene.cd.live_sync or _locked(context, g.cd.garment):
        return
    try:
        from . import build
        build.sync_garment(context, report=None, garment=g.cd.garment)
    except Exception as e:
        print("[clothing_design] live sync failed:", e)


class CDObject(PropertyGroup):
    """Lives on every Object. Marks pattern pieces and the generated garment."""
    is_pattern: BoolProperty(default=False)
    is_garment: BoolProperty(default=False)
    sewn: BoolProperty(default=False, description="Sewn and frozen: live updates leave it alone")
    draft: BoolProperty(default=False, description="Sewn with Quick Sew: fewer frames, lower quality")
    res_scale: FloatProperty(default=1.0, min=0.1,
                             description="How much coarser than Resolution this garment was meshed, "
                                         "for the avatar's size (1 up to 1.5 m at the shoulder)")
    # what Add Garment made it from, for Change Garment
    preset: StringProperty(default="")
    opt_fit: FloatProperty(default=0.08)
    opt_length: StringProperty(default="REGULAR")
    opt_sleeves: StringProperty(default="REGULAR")
    layer:      IntProperty(name="Layer", default=0, min=0, max=16,
                            description="Layering order. A garment collides with the body and "
                                        "with every garment on a lower layer, so 0 is worn "
                                        "innermost")
    # fabric of this garment for Newton (Sew, Sew All, Live Drape), as in a
    # Marvelous Designer fabric: its own preset or the scene's values
    garment_fabric: EnumProperty(
        items=[('SCENE', "Scene Fabric", "Use the Fabric And Simulation values")] + FABRICS,
        name="Fabric", default='SCENE',
        description="This garment's fabric. Bending sets how many folds it makes; "
                    "a running Live Drape picks the change up")
    shrink_w:   FloatProperty(name="Shrink Width", default=0.0, min=-0.3, max=0.3, subtype='FACTOR',
                              description="Take the fabric in across the pattern (its X): "
                                          "0.05 = 5% narrower once simulated, negative eases it out")
    shrink_h:   FloatProperty(name="Shrink Length", default=0.0, min=-0.3, max=0.3, subtype='FACTOR',
                              description="Take the fabric in along the pattern (its Y)")
    pressure:   FloatProperty(name="Pressure", default=0.0, min=0.0, max=6.0,
                              description="Marvelous Designer's Pressure: push the garment out from inside, "
                                          "for padded or inflated pieces (a pillow, a puffer). 0 = none")
    garment:    StringProperty(default="Garment")
    anchor:     EnumProperty(items=ANCHORS, default='TORSO_FRONT', update=_resync)
    height:     FloatProperty(name="Height", default=0.5, min=-0.5, max=1.5,
                              description="Placement of the piece's centre. On the torso: "
                                          "0 = floor, 1 = top of head. On an arm or leg: "
                                          "fraction of the way down the limb",
                              update=_resync)
    taper:      FloatProperty(name="Taper", default=0.0, min=0.0, max=1.0,
                              description="On a limb: 0 wraps at a constant angle (right for a "
                                          "sleeve), 1 follows the local radius (right for a "
                                          "trouser leg, whose pattern already tapers)",
                              update=_resync)
    wrap:       FloatProperty(name="Wrap", default=1.0, min=0.0, max=2.0,
                              description="0 = flat plate, 1 = wrapped around the body",
                              update=_resync)
    ease:       FloatProperty(name="Ease", default=0.02, min=0.0, max=0.5, unit='LENGTH',
                              description="Distance held off the body surface",
                              update=_resync)
    scale_w:    FloatProperty(name="Width", default=1.0, min=0.2, max=4.0, precision=3,
                              description="Scale the piece across the pattern (its X). "
                                          "1 = as drafted or drawn",
                              update=_rescale_piece)
    scale_l:    FloatProperty(name="Length", default=1.0, min=0.2, max=4.0, precision=3,
                              description="Scale the piece along the pattern (its Y). "
                                          "1 = as drafted or drawn",
                              update=_rescale_piece)
    size:       FloatProperty(name="Size", default=1.0, min=0.2, max=4.0, precision=3,
                              description="Scale every piece of this garment together, so "
                                          "seams keep matching. 1 = as drafted",
                              update=_rescale_garment)
    spin:       FloatProperty(name="Spin", default=0.0, min=-3.15, max=3.15, unit='ROTATION',
                              description="Rotate the piece around the body axis",
                              update=_resync)
    shift:      FloatVectorProperty(name="Shift", size=3, default=(0, 0, 0), subtype='TRANSLATION',
                                    description="Extra world-space offset", update=_resync)
    strengthen: FloatProperty(name="Strengthen", default=1.0, min=0.1, max=50.0,
                              description="Make this piece firmer (an interlining, as in a collar or "
                                          "placket): stretch and bending are multiplied by this. Newton")
    twin:       PointerProperty(type=bpy.types.Object, name="Linked Twin",
                                description="Symmetric twin piece (Mirror): an edit to this piece's "
                                            "outline, darts or internal lines is made to the twin as well")
    turn:       FloatVectorProperty(name="Rotation", size=3, default=(0, 0, 0), subtype='EULER',
                                    description="Turn the placed piece round its own centre (R in "
                                                "Select Piece), after Spin and Shift", update=_resync)
    seg_order:  StringProperty(default="")   # comma separated segment names, creation order
    dome_origin: FloatVectorProperty(name="Head Origin", size=2, default=(0.0, 0.0),
                                     description="On a head anchor: where the neck point "
                                                 "of the draft sits in the piece (local X, Z)",
                                     update=_resync)
    pleats:     IntProperty(name="Pleats", default=0, min=0, max=64,
                            description="Knife pleats laid into the piece when it is placed "
                                        "(0 = none). The fold is the cloth's rest shape, so "
                                        "the simulation keeps it pressed",
                            update=_resync)
    pleat_face: FloatProperty(name="Pleat Face", default=0.5, min=0.2, max=0.9,
                              description="Share of each pleat that shows on the outside; "
                                          "the rest folds under in two layers",
                              update=_resync)
    pleat_gap:  FloatProperty(name="Pleat Layer Gap", default=0.007, min=0.002, max=0.03,
                              unit='LENGTH', description="Distance between the folded layers",
                              update=_resync)


class CDScene(PropertyGroup):
    avatar: PointerProperty(
        type=bpy.types.Object, name="Avatar",
        description="Body mesh the garment is fitted to and collides with",
        poll=lambda self, ob: ob.type == 'MESH')
    facing: EnumProperty(items=FACING, name="Facing", default='-Y',
                         description="Which way the character looks")
    figure: EnumProperty(items=FIGURES, name="Figure", default='AUTO',
                         description="Whose blocks to draft. Auto reads it off the "
                                     "measured proportions; override it if the guess is wrong")
    fit_pose: BoolProperty(
        name="Lower Arms to Sew", default=True,
        description="If the avatar stands in a T-pose, pose its arms down while measuring "
                    "and sewing, and write the finished garment back to the T-pose on "
                    "Finalize. Sleeves sewn on horizontal arms slide off them")
    fit_arm_angle: FloatProperty(
        name="Arm Angle", default=60.0, min=20.0, max=85.0, subtype='NONE',
        description="Arm angle from straight down used for sewing, in degrees")
    garment_name: StringProperty(name="Garment", default="Garment")
    resolution: FloatProperty(name="Resolution", default=0.018, min=0.004, max=0.20,
                              unit='LENGTH', description="Target edge length of new pattern pieces")
    pattern_gap: FloatProperty(name="2D Gap", default=0.35, min=0.0, unit='LENGTH',
                               description="Spacing between pieces in the 2D pattern area")
    draw_snap:   FloatProperty(name="Snap", default=0.01, min=0.0, max=0.5, unit='LENGTH',
                               description="Grid the Draw Pattern tool snaps to. 0 = off; "
                                           "holding Ctrl while drawing inverts it")
    dart_width: FloatProperty(name="Dart Width", default=0.04, min=0.01, max=0.3, unit='LENGTH',
                              description="Width at the edge of a dart cut with D in Edit Pattern")
    dart_depth: FloatProperty(name="Dart Depth", default=0.10, min=0.02, max=0.6, unit='LENGTH',
                              description="How far into the piece a dart cut with D in Edit Pattern reaches")
    show_pattern_overlay: BoolProperty(
        name="Seam Lengths", default=True,
        update=lambda self, context: __import__(__package__ + ".pattern_overlay",
                                                fromlist=["_redraw"])._redraw(self, context),
        description="In the front orthographic pattern view: colour each edge by its seam, show "
                    "its length in cm, link sewn edges, and mark in red seams whose two sides "
                    "differ by more than 5 mm")
    keep_off_body: BoolProperty(name="Keep Off Body", default=True,
                                description="Push arranged panels out of the body before "
                                            "simulating, so nothing starts inside the mesh")
    locked_note: StringProperty(default="", options={'SKIP_SAVE'},
                                description="Garment whose live update was skipped because it is sewn")
    live_sync: BoolProperty(name="Live Sync", default=True,
                            description="Rebuild the 3D garment whenever an arrangement value changes")

    seams: CollectionProperty(type=CDSeam)
    active_seam: IntProperty(default=0)
    active_garment: IntProperty(default=0, update=_pick_garment)

    # --- simulation ---
    quality:     IntProperty(name="Quality", default=12, min=1, max=80)
    mass:        FloatProperty(name="Mass", default=0.28, min=0.001)
    sew_force:   FloatProperty(name="Sew Force", default=15.0, min=0.0,
                               description="Max sewing force. 0 = unlimited. Unlimited springs "
                                           "pull a sleeve cap straight through the shoulder to "
                                           "its armhole and the seam ends up inside the body, "
                                           "leaving the top of the arm bare. 15, with more "
                                           "stitch frames, closes the seams around the body")
    fabric:      EnumProperty(items=FABRICS, name="Fabric", default='CRISP',
                              update=_apply_fabric,
                              description="Sets the stiffness values below")
    shrink:      FloatProperty(name="Take In", default=0.05, min=-0.5, max=0.5,
                               description="Shrinks the fabric onto the body once the seams are "
                                           "welded. Higher is a closer fit; negative eases it out")
    stiff_tension:  FloatProperty(name="Tension", default=20.0, min=0.0)
    stiff_compress: FloatProperty(name="Compression", default=120.0, min=0.0,
                                  description="Resistance to buckling. Low values wrinkle heavily")
    stiff_shear:    FloatProperty(name="Shear", default=8.0, min=0.0)
    stiff_bend:     FloatProperty(name="Bending", default=25.0, min=0.0,
                                  description="Resistance to folding. The strongest control over "
                                              "how many folds appear")
    air_damping:    FloatProperty(name="Damping", default=1.6, min=0.0)
    self_collision: BoolProperty(name="Self Collision", default=True)
    coll_distance:  FloatProperty(name="Collision Dist", default=0.004, min=0.0001, unit='LENGTH')
    stitch_frames:  IntProperty(name="Stitch Frames", default=80, min=1, max=1000,
                                description="Frames spent pulling the seams closed. Sewing goes "
                                            "on for up to 40 more while any stitch is still open")
    settle_frames:  IntProperty(name="Settle Frames", default=50, min=0, max=2000,
                                description="Frames spent settling after the seams are welded shut")
    stitch_gravity: FloatProperty(name="Stitch Gravity", default=0.15, min=0.0, max=1.0,
                                  description="Gravity while stitching. Low keeps the garment "
                                              "in place while the seams close")
    auto_close:     BoolProperty(name="Weld When Sewn", default=True,
                                 description="Weld the seams once they are closed and carry on "
                                             "simulating as one piece. Sewing springs never stop "
                                             "pulling, so leaving them on wrinkles the fabric")

    # --- finalize ---
    subdiv_levels: IntProperty(name="Subdivision", default=1, min=0, max=4,
                               description="Subdivision surface shown in the viewport. The cloth "
                                           "still solves on the quad cage underneath",
                               update=_resync)
    subdiv_render: IntProperty(name="Render Subdiv", default=2, min=0, max=6,
                               description="Subdivision surface used at render time")
    weld_seams:  BoolProperty(name="Weld Seams", default=True,
                              description="Merge the sewn edges into a single continuous surface")
    weld_dist:   FloatProperty(name="Max Stitch Gap", default=0.045, min=0.0001, unit='LENGTH',
                              description="Stitches still open by more than this after sewing are drawn in at the weld, "
                                          "up to 2.5 times it; wider ones are left unwelded and removed")
    thickness:   FloatProperty(name="Thickness", default=0.0015, min=0.0, unit='LENGTH')
    bind_armature: BoolProperty(name="Bind to Armature", default=True,
                                description="Transfer skin weights from the avatar so the garment follows the animation")
    weight_method: EnumProperty(
        name="Weights",
        items=(('ROBUST', "Robust",
                "Copy weights only where the garment lies on the body, facing the same way, "
                "and fill the rest smoothly (Robust Skin Weights Transfer, Abdrashitov et al. 2023)"),
               ('NEAREST', "Nearest", "Copy the weights of the nearest body surface to every vertex")),
        default='ROBUST')
    export_subdiv: IntProperty(name="Export Subdivision", default=0, min=0, max=2,
                               description=("Subdivision levels baked into the exported mesh. Each level "
                                            "is four times the triangles: 0 keeps a garment in a few "
                                            "thousand, which VRChat's performance ranks need"))
    export_thickness: BoolProperty(name="Export Thickness", default=False,
                                   description=("Bake the Finalize thickness into the export. It doubles the "
                                                "triangles; without it the installer renders the cloth "
                                                "double-sided instead"))
    export_body_mask: BoolProperty(name="Hide Body Under It", default=True,
                                   description=("Also write a mask of the avatar's body hidden under the "
                                                "garment: the Unity installer gives it to Modular Avatar's "
                                                "Mesh Cutter, which deletes that skin so it never pokes "
                                                "through. Only the mask ships, never the body"))
    hide_under_layers: BoolProperty(name="Hide Under Layers", default=True, update=_hide_under_update,
                                    description=("Hide the part of each garment covered by the garments worn "
                                                 "over it, so it never pokes through them (like skin cut away "
                                                 "under clothes in VRChat). Only hidden: it is still simulated, "
                                                 "and the export leaves those polygons out"))
    export_suffix: StringProperty(name="Bone Suffix", default="_OpenSew",
                                  description=("Added to every bone of the exported armature: Modular Avatar "
                                               "strips it when merging, and it keeps the outfit's bones from "
                                               "sharing the avatar's exact names"))


class CDPreferences(AddonPreferences):
    bl_idname = __package__

    auto_workspace: BoolProperty(
        name="Add the Clothing Design workspace automatically",
        # Off by default: building it switches the window's workspace from a
        # timer, and on Blender 5.2.0 that switch crashed inside
        # ED_workspace_change when it landed right after a script or an
        # import. The button below and the workspace menu still add it.
        default=False,
        description="Put the Clothing Design tab in the workspace bar of every file "
                    "you open. Turn this off to add it by hand instead")

    def draw(self, context):
        L = self.layout
        L.prop(self, "auto_workspace")
        row = L.row()
        row.operator("cd.build_workspace", icon='WORKSPACE')
        L.label(text="Workspaces are saved inside each .blend file.", icon='INFO')


CLASSES = (CDSeam, CDObject, CDScene, CDPreferences)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.Scene.cd = PointerProperty(type=CDScene)
    bpy.types.Object.cd = PointerProperty(type=CDObject)


def unregister():
    del bpy.types.Object.cd
    del bpy.types.Scene.cd
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
