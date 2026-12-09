# Fase 10: list the meshes of an avatar file (what is body, what is clothing).
#   blender -b FILE.blend --python probe_avatar.py
#   blender -b --python probe_avatar.py -- FILE.fbx
import bpy, sys
a = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
if a and a[0].lower().endswith(".fbx"):
    bpy.ops.wm.read_homefile(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=a[0])
try:
    import scipy
    print("SCIPY", scipy.__version__)
except Exception as e:
    print("SCIPY none", e)
for o in bpy.data.objects:
    if o.type == 'ARMATURE':
        print("ARM %-30s bones %d" % (o.name, len(o.data.bones)))
for o in sorted((o for o in bpy.data.objects if o.type == 'MESH'), key=lambda o: o.name):
    me = o.data
    arm = next((m.object.name for m in o.modifiers if m.type == 'ARMATURE' and m.object), "")
    sk = len(me.shape_keys.key_blocks) if me.shape_keys else 0
    zs = [(o.matrix_world @ v.co).z for v in me.vertices] or [0]
    print("MESH %-34s v %6d  sk %3d  arm %-12s vis %d  z %.2f..%.2f  mats %s" % (
        o.name, len(me.vertices), sk, arm, not o.hide_get() and not o.hide_viewport,
        min(zs), max(zs), ",".join(m.name for m in me.materials if m)[:60]))
