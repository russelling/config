"""Render Setup's scene state (`scene.render_setup`) and add-on preferences (needs bpy; design *Files* 9).

`apply`'s state accessors read and write these properties; nothing else stores Render Setup state on a scene.
"""
import bpy

from .config import QUALITY_NAMES, RESOLUTIONS

RENDER_MODES = (("FRAME", "Render frame", "Render one frame"),
                ("SEQUENCE", "Render sequence", "Render the frames from start to end"))
OVERSCAN = {"min": 0, "max": 50, "soft_max": 25, "default": 0, "precision": 1, "subtype": "PERCENTAGE"}
SIDE_DESCRIPTION = "Overscan on this side, in percent of the frame"
USE_SIDE_DESCRIPTION = "Use this side's own value instead of All sides"


def _outputs_update(self, context):
    from . import apply
    apply.set_outputs(self.id_data, self.outputs_on)


class RenderSetupState(bpy.types.PropertyGroup):
    engine: bpy.props.StringProperty(description="Engine of the loaded preset")
    preset_user: bpy.props.StringProperty()
    preset_name: bpy.props.StringProperty()
    utility: bpy.props.StringProperty(description="JSON list of ticked utility pass ids; empty: nothing stored")
    quality: bpy.props.EnumProperty(name="Quality", items=[(q, q, f"{q} quality") for q in QUALITY_NAMES],
                                    default="Final")
    resolution: bpy.props.EnumProperty(name="Resolution", default="Full",
                                       items=[(name, name, f"Render at {percent}% of the scene's resolution")
                                              for name, percent in RESOLUTIONS.items()])
    outputs_on: bpy.props.BoolProperty(name="Outputs", default=True, update=_outputs_update,
                                       description="Off: the Render Setup File Outputs are muted and write nothing")
    deep: bpy.props.BoolProperty(name="Deep", default=False,
                                 description="V-Ray only: also write a deep EXR per render layer and frame, in "
                                             "its _DEEP folder")
    farm_group: bpy.props.StringProperty(description="The farm group this file was last sent to")
    save_name: bpy.props.StringProperty(name="Name", description="Name of the preset to save")
    overwrite: bpy.props.BoolProperty(name="Overwrite", description="Replace the preset file of the same name")
    show_save: bpy.props.BoolProperty(name="Save as my preset…", description="Save these settings as your preset")
    render_mode: bpy.props.EnumProperty(name="Render", items=RENDER_MODES, default="FRAME")
    output_dir: bpy.props.StringProperty(name="Output folder", subtype="DIR_PATH",
                                         options={"PATH_SUPPORTS_BLEND_RELATIVE"},
                                         description="Folder for the render layers' folders, set by hand; empty: "
                                                     "the default, from the file's location")
    overscan: bpy.props.FloatProperty(name="All sides", description="Overscan on every side, in percent of the frame",
                                      **OVERSCAN)
    overscan_left: bpy.props.FloatProperty(name="Left", description=SIDE_DESCRIPTION, **OVERSCAN)
    overscan_right: bpy.props.FloatProperty(name="Right", description=SIDE_DESCRIPTION, **OVERSCAN)
    overscan_top: bpy.props.FloatProperty(name="Top", description=SIDE_DESCRIPTION, **OVERSCAN)
    overscan_bottom: bpy.props.FloatProperty(name="Bottom", description=SIDE_DESCRIPTION, **OVERSCAN)
    overscan_use_left: bpy.props.BoolProperty(description=USE_SIDE_DESCRIPTION)
    overscan_use_right: bpy.props.BoolProperty(description=USE_SIDE_DESCRIPTION)
    overscan_use_top: bpy.props.BoolProperty(description=USE_SIDE_DESCRIPTION)
    overscan_use_bottom: bpy.props.BoolProperty(description=USE_SIDE_DESCRIPTION)
    overscan_saved: bpy.props.StringProperty(description="Originals changed by a render job's overscan (JSON, "
                                                         "overscan design Decision 3)")
    saved: bpy.props.StringProperty(description="Recorded originals (JSON, design Decision 7)")
    applied_engine: bpy.props.StringProperty()
    applied_shot: bpy.props.StringProperty()
    applied_task: bpy.props.StringProperty()
    render_errors: bpy.props.StringProperty()


class RenderSetupPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    data_dir: bpy.props.StringProperty(name="Data folder", subtype="DIR_PATH",
                                       description="Folder with facility.json and presets/ (the environment "
                                                   "variable RENDER_SETUP_DATA overrides it)")

    def draw(self, context):
        self.layout.prop(self, "data_dir")


CLASSES = (RenderSetupState, RenderSetupPreferences)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.render_setup = bpy.props.PointerProperty(type=RenderSetupState)


def unregister():
    del bpy.types.Scene.render_setup
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
