# Fase 10: export an avatar's own garments, untouched (their author's
# weights), through the same OpenSew export, as the baseline the refitted
# ones are compared with in Unity.
#   blender -b AVATAR.blend --python export_original.py -- BODY OUTDIR WHO GARMENT [GARMENT...]
import bpy, sys, os, importlib.util
a = sys.argv[sys.argv.index("--") + 1:]
body_name, out, who, garments = a[0], a[1], a[2], a[3:]
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if not any(m.endswith("clothing_design.avatar") for m in sys.modules):
    bpy.ops.preferences.addon_enable(module="bl_ext.user_default.clothing_design")
PKG = next(m for m in sys.modules if m.endswith("clothing_design.avatar")).rsplit(".", 1)[0]
spec = importlib.util.spec_from_file_location(PKG + ".export", os.path.join(REPO, "clothing_design", "export.py"))
EXPORT = importlib.util.module_from_spec(spec); sys.modules[PKG + ".export"] = EXPORT; spec.loader.exec_module(EXPORT)
ctx = bpy.context
scn = ctx.scene
body = bpy.data.objects[body_name]
scn.cd.avatar = body
os.makedirs(out, exist_ok=True)
for gname in garments:
    g = bpy.data.objects[gname]
    g.cd.is_garment = True
    g.cd.garment = "Orig_" + gname
    g["cd_refit_from"] = gname          # keep its materials
    path = os.path.join(out, "%s_Orig%s.fbx" % (who, gname))
    inf = EXPORT.export_outfit(ctx, path, garments=[g], subdiv=0, thickness=False, body_mask=True)
    print("[orig] %s bones %d tris %d mask %s" % (os.path.basename(path), inf["bones"], inf["triangles"],
                                                  (inf.get("mask") or {}).get("hidden_vertices")), flush=True)
