# Fase 10: a quick close-up render of some objects of a saved .blend.
#   blender -b FILE.blend --python shot.py -- OUT.png "obj1,obj2" X,Y,Z DX,DY,DZ SIZE [RES]
# objects: names or prefixes (a trailing *); the camera looks at X,Y,Z from
# direction DX,DY,DZ with an orthographic frame SIZE metres wide.
import bpy, sys
from mathutils import Vector

a = sys.argv[sys.argv.index("--") + 1:]
out, names, tgt, d, size = a[0], a[1].split(","), Vector(map(float, a[2].split(","))), \
    Vector(map(float, a[3].split(","))), float(a[4])
res = int(a[5]) if len(a) > 5 else 700
scn = bpy.context.scene


def wanted(o):
    return any(o.name == n or (n.endswith("*") and o.name.startswith(n[:-1])) for n in names)


PAL = [(0.93, 0.78, 0.68, 1), (0.25, 0.45, 0.85, 1), (0.85, 0.35, 0.3, 1), (0.3, 0.7, 0.4, 1), (0.85, 0.7, 0.25, 1)]
k = 0
for o in scn.objects:
    o.hide_render = not wanted(o)
    if wanted(o):
        o.color = PAL[min(k, len(PAL) - 1)] if o.type == 'MESH' else o.color
        k += 1
eng = scn.render
eng.engine = 'BLENDER_WORKBENCH'
scn.display.shading.light = 'STUDIO'
scn.display.shading.color_type = 'OBJECT'
scn.display.shading.show_cavity = True
scn.display.shading.show_backface_culling = False
eng.resolution_x = eng.resolution_y = res
cd = bpy.data.cameras.new("C"); cd.type = 'ORTHO'; cd.ortho_scale = size
cam = bpy.data.objects.new("C", cd); scn.collection.objects.link(cam)
cam.location = tgt + d.normalized() * 4
cam.rotation_euler = (tgt - cam.location).to_track_quat('-Z', 'Y').to_euler()
scn.camera = cam
eng.filepath = out
bpy.ops.render.render(write_still=True)
