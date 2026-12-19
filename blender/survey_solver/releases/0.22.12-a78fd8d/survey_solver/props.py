"""Survey settings (saved with the .blend): pins, solves and focal live on the camera (camera.data.survey), the lidar
choice on the scene (scene.survey).

A pin is one point on the lidar with a plate position per frame (the feature moves on the plate, not on the scan).
A line is a straight edge on the plate per frame, along a world axis or a lidar edge.
Each solve keys the camera on that frame and is recorded in keys.
"""
import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatProperty, FloatVectorProperty, IntProperty,
                       PointerProperty, StringProperty)


class SurveyPinFrame(bpy.types.PropertyGroup):
    frame: IntProperty()
    uv: FloatVectorProperty(name="Plate", size=2, description="Position on the plate, 0-1 from the bottom-left")
    error: FloatProperty(name="Error", default=-1.0, description="Reprojection error after the last solve on this "
                                                                 "frame, pixels (-1: not solved)")
    left_out: BoolProperty(description="The last solve on this frame left this pin out: too far off")
    tracked: BoolProperty(description="Placed by Track, not by hand: a new Track may replace it")
    by_eye: BoolProperty(description="Pulled into place by eye (Alt-drag) until the lidar lined up, not clicked on its "
                                     "feature: the plate under it may show something else")


class SurveyPin(bpy.types.PropertyGroup):
    use: BoolProperty(name="Use", default=True, description="Use this pin in the solve")
    frames: CollectionProperty(type=SurveyPinFrame)
    target: PointerProperty(name="Object", type=bpy.types.Object, description="Lidar object the pin is on")
    co: FloatVectorProperty(name="Point", size=3, subtype="XYZ", description="Point on the lidar, object space")
    has_co: BoolProperty()
    track_note: StringProperty(description="What the pin's last Track did: the frames it reached and why it stopped "
                                           "each way, a line each")
    # Before per-frame plate positions: one position for every frame. Moved into frames when the pin is next edited.
    uv: FloatVectorProperty(size=2, options={"HIDDEN"})
    has_uv: BoolProperty(options={"HIDDEN"})


LINE_AXES = [("X", "X", "Along world X"), ("Y", "Y", "Along world Y"),
             ("Z", "Z", "Along world Z (verticals, with the lidar Z up)"),
             ("EDGE", "Edge", "Along an edge picked on the lidar (two points on it)")]


class SurveyLineFrame(bpy.types.PropertyGroup):
    frame: IntProperty()
    a: FloatVectorProperty(size=2, description="One end on the plate, 0-1 from the bottom-left")
    b: FloatVectorProperty(size=2, description="The other end on the plate")
    error: FloatProperty(default=-1.0, description="Error after the last solve on this frame, pixels (-1: not "
                                                   "solved)")
    left_out: BoolProperty(description="The last solve on this frame left this line out: too far off")


class SurveyLine(bpy.types.PropertyGroup):
    """A straight edge drawn on the plate: along a world axis (rotation and focal) or along an edge picked on the
    lidar (rotation, focal and position)."""
    use: BoolProperty(name="Use", default=True, description="Use this line in the solve")
    axis: EnumProperty(name="Along", items=LINE_AXES, default="Z")
    frames: CollectionProperty(type=SurveyLineFrame)
    target_a: PointerProperty(type=bpy.types.Object)
    co_a: FloatVectorProperty(size=3, subtype="XYZ", description="One point on the lidar edge, object space")
    target_b: PointerProperty(type=bpy.types.Object)
    co_b: FloatVectorProperty(size=3, subtype="XYZ", description="Another point on the lidar edge, object space")
    has_edge: BoolProperty()


class SurveyKey(bpy.types.PropertyGroup):
    frame: IntProperty()
    pins: IntProperty()
    lines: IntProperty()
    rms: FloatProperty()
    lens: FloatProperty(unit="CAMERA")
    focal_sigma: FloatProperty(unit="CAMERA")
    at_limit: BoolProperty()
    position_fixed: BoolProperty(description="Lines only: rotation and focal solved, the camera kept where it was")
    focal_held: BoolProperty(description="Little on this frame fixed the focal: it is mostly the rough focal")
    focal_shared: BoolProperty(description="The focal was fitted across every key (Fixed Lens)")
    left_out: IntProperty(description="Pins and lines the solve left out on this frame (too far off)")
    left_out_px: FloatProperty(description="How far off counted as too far on this frame, pixels")


def _goto_key(self, context):
    if 0 <= self.active_key < len(self.keys) and context.scene.frame_current != self.keys[self.active_key].frame:
        context.scene.frame_current = self.keys[self.active_key].frame


class SurveySettings(bpy.types.PropertyGroup):
    pins: CollectionProperty(type=SurveyPin)
    active_pin: IntProperty(name="Active Pin", default=-1)
    lines: CollectionProperty(type=SurveyLine)
    active_line: IntProperty(name="Active Line", default=-1)
    line_axis: EnumProperty(name="New Lines Along", items=LINE_AXES, default="Z",
                            description="Direction of the next line drawn (X, Y, Z or E while drawing)")
    keys: CollectionProperty(type=SurveyKey)
    source: PointerProperty(name="Source", type=bpy.types.Object,
                            description="Set on a Solve Track result camera: the camera whose lineups it was solved "
                                        "from (its pins and lineups live there)")
    active_key: IntProperty(name="Solved Frame", default=-1, update=_goto_key)
    plate: PointerProperty(name="Plate", type=bpy.types.Image, description="Undistorted plate to line up to")
    focal_prior: FloatProperty(name="Rough Focal", default=35.0, min=1.0, soft_max=300.0, unit="CAMERA",
                               description="Rough focal length (mm, on this camera's sensor) the solve starts from")
    focal_range: FloatProperty(name="± Range", default=10.0, min=0.01, soft_max=50.0, unit="CAMERA",
                               description="The solved focal stays within Rough Focal ± this (mm); inside it the "
                                           "pins alone decide")
    fixed_lens: BoolProperty(name="Fixed Lens",
                             description="A prime: one focal for every key, fitted to all of them together. Solve "
                                         "re-solves and re-keys every key with it")
    shared_lens: FloatProperty(name="Shared Focal", unit="CAMERA", options={"HIDDEN"},
                               description="The focal Fixed Lens last fitted across the keys (0: none yet)")
    lock_focal: BoolProperty(name="Lock Focal",
                             description="Solve the position and rotation only, using the rough focal as it is")
    auto_solve: BoolProperty(name="Auto Line Up", default=True,
                             description="Line the frame up again each time a pin is placed or moved")
    show_overlay: BoolProperty(name="Show Pins", default=True, description="Draw the pins in the viewport")
    pins_this_frame: BoolProperty(name="This Frame Only",
                                  description="List and draw only the pins placed on the current frame (the list also "
                                              "keeps any not yet picked on the lidar; the viewport the selected pin)")


def _lock_pin(context):
    from . import pin_track
    pin_track.lock_views()


class SurveyScene(bpy.types.PropertyGroup):
    lidar: PointerProperty(name="Lidar", type=bpy.types.Collection,
                           description="Collection holding the lidar: pins and lines pick on it, the shot's solve "
                                       "tracks on it. Needed before picking")
    pin_cube: FloatProperty(name="Pin Cube", default=0.01, min=0.0, soft_max=0.5, subtype="DISTANCE", unit="LENGTH",
                            description="Size of the cube round each pin's lidar point (and each lidar edge end) in "
                                        "which the true point may be: within it a pin barely pulls the solve, the "
                                        "nearer the less; 0 treats picked points as exact")
    lock_pin: BoolProperty(name="Lock to Pin", update=lambda self, context: _lock_pin(context),
                           description="In camera view, keep the active pin's plate position in the middle of the "
                                       "view as the frame changes: scrub, and a track that slips shows as the plate "
                                       "sliding under the cross")
    track_patch: IntProperty(name="Patch Size", default=15, min=7, max=61, step=2, subtype="PIXEL",
                             description="Track: the patch round the pin that is matched from frame to frame, pixels "
                                         "across (odd). Bigger holds on soft or repeating detail; smaller stays on "
                                         "a feature near an edge or something moving")
    track_match: FloatProperty(name="Minimum Match", default=0.8, min=0.3, max=0.99, step=1, precision=2,
                               description="Track: how alike the patch must still look to keep a frame (1 is "
                                           "identical). Lower goes further and risks following something else")
    track_to: EnumProperty(name="Match To", default="START", items=(
        ("START", "Start Frame", "The patch from the frame Track started on: it stops when the feature no longer "
                                 "looks like that, and it can't slide"),
        ("PREVIOUS", "Previous Frame", "The patch from the frame before: it goes further as the feature changes, "
                                       "and it can slide off slowly without stopping. Check it with Lock to Pin")))
    from_app: BoolProperty(name="From the App", options={"HIDDEN"},
                           description="Made by Survey Solver's Create Lineups: shows the first-run message once")


CLASSES = (SurveyPinFrame, SurveyPin, SurveyLineFrame, SurveyLine, SurveyKey, SurveySettings, SurveyScene)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.Camera.survey = PointerProperty(type=SurveySettings)
    bpy.types.Scene.survey = PointerProperty(type=SurveyScene)


def unregister():
    del bpy.types.Scene.survey
    del bpy.types.Camera.survey
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
