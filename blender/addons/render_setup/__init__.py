"""Render Setup: one dialog where the artist picks which of their view layers render, the utility layers, the
quality and the output folder; Apply wires the EXR outputs the same way for every shot. It never creates,
renames or deletes view layers.

The pure modules (passes, config, presets, paths, plan, cryptomatte, overscan) never import bpy; Blender modules
are imported only inside register(). Design: docs/designs/render-setup.md.
"""

bl_info = {
    "name": "Render Setup",
    "author": "AuraFX",
    "version": (0, 2, 0),
    "blender": (5, 2, 0),
    "location": "Render > Render Setup...",
    "description": "Choose render layers, utility layers, quality and output folder; wire the EXR outputs",
    "category": "Render",
}


def register():
    from . import handlers, operators, props, ui
    props.register()
    operators.register()
    ui.register()
    handlers.register_handlers()


def unregister():
    from . import handlers, operators, props, ui
    handlers.unregister_handlers()
    ui.unregister()
    operators.unregister()
    props.unregister()
