# Clothing Design - a pattern-based garment workflow for Blender.
#
#   2D pattern pieces  ->  arranged on the measured body  ->  sewn by cloth
#   sewing springs  ->  draped against the body  ->  welded, thickened, rigged.
bl_info = {
    "name": "Clothing Design",
    "author": "Marcello Morettoni",
    "version": (1, 0, 0),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar > Clothing  |  Workspace: Clothing Design",
    "description": "Draw 2D patterns, sew them into a garment and simulate it onto your character",
    "category": "Physics",
}

import importlib
import bpy

from . import (rig, fitpose, props, avatar, patterns, library, build, sim, workspace, ops, ui, newton_live,
               pattern_overlay, pattern_edit, newton_anim, piece_pick, freesewing, pins, redrape, shapes, pleats, retopo)

_MODULES = (rig, fitpose, props, avatar, patterns, library, build, sim, workspace, ops, ui, newton_live,
            pattern_overlay, pattern_edit, newton_anim, piece_pick, freesewing, pins, redrape, shapes, pleats, retopo)

if "_LOADED" in locals():
    for m in _MODULES:
        importlib.reload(m)
_LOADED = True


def register():
    props.register()
    ops.register()
    ui.register()
    newton_live.register()
    workspace.register()
    pattern_overlay.register()
    pattern_edit.register()
    newton_anim.register()
    piece_pick.register()
    freesewing.register()
    pins.register()
    redrape.register()
    shapes.register()
    pleats.register()
    retopo.register()


def unregister():
    retopo.unregister()
    pleats.unregister()
    shapes.unregister()
    redrape.unregister()
    pins.unregister()
    freesewing.unregister()
    piece_pick.unregister()
    newton_anim.unregister()
    pattern_edit.unregister()
    pattern_overlay.unregister()
    workspace.unregister()
    newton_live.unregister()
    ui.unregister()
    ops.unregister()
    props.unregister()
