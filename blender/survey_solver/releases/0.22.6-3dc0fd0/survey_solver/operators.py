"""Operators: load a plate, solve and keyframe the camera per frame, manage pins, lines and solves (their logic is
lineup.py's; placing pins and drawing lines are tools.py's)."""
import bpy
import numpy as np
from bpy.props import EnumProperty, IntProperty, StringProperty
from bpy.app.handlers import persistent
from bpy.types import Operator
from bpy_extras.io_utils import ImportHelper

from . import lineup, pick


def survey_camera(context):
    """The scene camera, when its pins and lineups can be edited: not a Solve Track result camera (its review is
    read-only; the pins live on the camera it was solved from)."""
    cam = context.scene.camera
    if cam is None or cam.type != "CAMERA" or cam.data.survey.source is not None:
        return None
    return cam


def redraw(context):
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


def frame_timelines(context):
    """View All in every timeline / dope sheet, so a new frame range is in view."""
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type != "DOPESHEET_EDITOR":
                continue
            region = next((r for r in area.regions if r.type == "WINDOW"), None)
            if region is None:
                continue
            with context.temp_override(window=window, area=area, region=region):
                try:
                    bpy.ops.action.view_all()
                except RuntimeError:                          # e.g. nothing to frame in this editor
                    pass


class SURVEY_OT_load_plate(Operator, ImportHelper):
    """Load an undistorted plate onto the scene camera: background image, render resolution, rough focal"""
    bl_idname = "survey.load_plate"
    bl_label = "Load Plate"
    bl_options = {"REGISTER", "UNDO"}

    filter_glob: StringProperty(default="*.exr;*.png;*.jpg;*.jpeg;*.tif;*.tiff;*.dpx;*.hdr", options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        return survey_camera(context) is not None

    def execute(self, context):
        try:
            image, seq = lineup.load_plate(context.scene, survey_camera(context), self.filepath)
        except (RuntimeError, ValueError) as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        frames = ""
        if seq:
            frame_timelines(context)
            frames = f", frames {seq[0]}-{seq[1]}"
        redraw(context)
        self.report({"INFO"}, f"Plate {image.name}: {image.size[0]} x {image.size[1]}{frames}")
        return {"FINISHED"}


class SURVEY_OT_toggle_plate_depth(Operator):
    """Flip the plate between in front of and behind the geometry"""
    bl_idname = "survey.toggle_plate_depth"
    bl_label = "Toggle Plate Front/Back"

    @classmethod
    def poll(cls, context):
        camera = survey_camera(context)
        return camera is not None and pick.plate_background(camera) is not None

    def execute(self, context):
        bg = pick.plate_background(survey_camera(context))
        bg.display_depth = "BACK" if bg.display_depth == "FRONT" else "FRONT"
        redraw(context)
        return {"FINISHED"}


class SURVEY_OT_solve(Operator):
    """Line this frame up: place the scene camera from the pins and lines on it, and keyframe it. (Solving the whole
    shot is the app's Solve Frames)"""
    bl_idname = "survey.solve"
    bl_label = "Line Up Frame"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return survey_camera(context) is not None

    def execute(self, context):
        pick.tool = None                                      # Solve switches the pin / line tools off
        camera = survey_camera(context)
        survey = camera.data.survey
        fixed = survey.fixed_lens and not survey.lock_focal
        ok, message = (lineup.solve_fixed_lens if fixed else lineup.solve_camera)(context.scene, camera)
        redraw(context)
        self.report({"INFO"} if ok else {"WARNING"}, message)
        return {"FINISHED"} if ok else {"CANCELLED"}


class SURVEY_OT_solve_all(Operator):
    """Line every lineup up again (each frame in Lineups) from its pins and lines, and re-key it: after moving lidar
    points shared between lineups"""
    bl_idname = "survey.solve_all"
    bl_label = "Redo All Lineups"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        camera = survey_camera(context)
        return camera is not None and len(camera.data.survey.keys) > 0

    def execute(self, context):
        pick.tool = None
        scene, camera = context.scene, survey_camera(context)
        survey = camera.data.survey
        current = scene.frame_current
        frames = [k.frame for k in survey.keys]
        if survey.fixed_lens and not survey.lock_focal:       # re-solves every lineup itself, from one of them
            scene.frame_set(frames[0])
            ok, message = lineup.solve_fixed_lens(scene, camera)
            scene.frame_set(current)
            redraw(context)
            self.report({"INFO"} if ok else {"WARNING"}, message)
            return {"FINISHED"}
        failed, worst = [], None
        for fr in frames:
            scene.frame_set(fr)
            ok, message = lineup.solve_camera(scene, camera)
            _i, key = lineup.key_record(survey, fr)
            if not ok:
                failed.append(message)
            elif worst is None or key.rms > worst[1]:
                worst = (fr, key.rms)
        scene.frame_set(current)
        redraw(context)
        text = f"Solved {len(frames) - len(failed)} of {len(frames)} lineups"
        if worst is not None:
            text += f", worst RMS {worst[1]:.2f} px on frame {worst[0]}"
        if failed:
            self.report({"WARNING"}, text + ". " + "  ".join(failed))
        else:
            self.report({"INFO"}, text)
        return {"FINISHED"}


def _active_pin(context):
    camera = survey_camera(context)
    if camera is None:
        return None
    survey = camera.data.survey
    return survey.pins[survey.active_pin] if 0 <= survey.active_pin < len(survey.pins) else None


class SURVEY_OT_unplace_pin(Operator):
    """Take the active pin off the plate on this frame (the feature is hidden or out of shot here)"""
    bl_idname = "survey.unplace_pin"
    bl_label = "Remove From Frame"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        pin = _active_pin(context)
        return pin is not None and pick.plate_uv(pin, context.scene.frame_current) is not None

    def execute(self, context):
        pick.unset_plate_uv(_active_pin(context), context.scene.frame_current)
        redraw(context)
        return {"FINISHED"}


class SURVEY_OT_remove_pin(Operator):
    """Remove a pin (from every frame)"""
    bl_idname = "survey.remove_pin"
    bl_label = "Remove Pin"
    bl_options = {"REGISTER", "UNDO"}

    index: IntProperty(default=-1, description="Pin to remove (-1: the active pin)")

    @classmethod
    def poll(cls, context):
        camera = survey_camera(context)
        return camera is not None and len(camera.data.survey.pins) > 0

    def execute(self, context):
        survey = survey_camera(context).data.survey
        index = survey.active_pin if self.index < 0 else self.index
        if not 0 <= index < len(survey.pins):
            return {"CANCELLED"}
        survey.pins.remove(index)
        survey.active_pin = min(index, len(survey.pins) - 1)
        redraw(context)
        return {"FINISHED"}


class SURVEY_OT_clear_pins(Operator):
    """Remove every pin from the scene camera (its solved keyframes stay)"""
    bl_idname = "survey.clear_pins"
    bl_label = "Clear Pins"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        camera = survey_camera(context)
        return camera is not None and len(camera.data.survey.pins) > 0

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        survey = survey_camera(context).data.survey
        survey.pins.clear()
        survey.active_pin = -1
        redraw(context)
        return {"FINISHED"}


class SURVEY_OT_delete_key(Operator):
    """Delete the lineup on this frame: the camera's keyframes here and the record"""
    bl_idname = "survey.delete_key"
    bl_label = "Delete Lineup"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        camera = survey_camera(context)
        return camera is not None and lineup.key_record(camera.data.survey, context.scene.frame_current)[1] is not None

    def execute(self, context):
        camera = survey_camera(context)
        survey = camera.data.survey
        frame = context.scene.frame_current
        if pick.unkeyed == (camera.name, frame):
            pick.unkeyed = None                               # an auto-solve not keyed yet: it never will be
        for owner, path in pick.camera_keys(camera):
            try:
                owner.keyframe_delete(path, frame=frame)
            except RuntimeError:                              # not keyed here (removed by hand)
                pass
        i, _key = lineup.key_record(survey, frame)
        survey.keys.remove(i)
        for pin in survey.pins:
            entry = pick.pin_frame(pin, frame)
            if entry is not None:
                entry.error = -1.0
        survey.active_key = min(i, len(survey.keys) - 1)
        redraw(context)
        return {"FINISHED"}


class SURVEY_OT_flip_facing(Operator):
    """Turn the camera 180° about a world axis, in place. Lines don't say which way along an axis is positive, so a
    lines-only solve fits four ways round (as it is, or turned about X, Y or Z): this picks another (and keys it on
    this frame)"""
    bl_idname = "survey.flip_facing"
    bl_label = "Flip"
    bl_options = {"REGISTER", "UNDO"}

    axis: EnumProperty(items=[("X", "X", "Turn 180° about world X"), ("Y", "Y", "Turn 180° about world Y"),
                              ("Z", "Z", "Turn 180° about world Z (the vertical)")], default="Z")

    @classmethod
    def poll(cls, context):
        camera = survey_camera(context)
        if camera is None:
            return False
        _i, key = lineup.key_record(camera.data.survey, context.scene.frame_current)
        return key is not None and key.position_fixed

    def execute(self, context):
        camera = survey_camera(context)
        R, C = pick.pose(camera)
        turn = np.diag([-1.0, -1.0, -1.0])
        i = "XYZ".index(self.axis)
        turn[i, i] = 1.0                                               # 180° about the axis: the other two reversed
        pick.set_pose(camera, R @ turn, C)
        pick.key_camera(camera, context.scene.frame_current)
        redraw(context)
        return {"FINISHED"}


class SURVEY_OT_use_focal(Operator):
    """Lock the focal to the camera's lens on this frame, so every other frame solves with the same lens"""
    bl_idname = "survey.use_focal"
    bl_label = "Use This Focal"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return survey_camera(context) is not None

    def execute(self, context):
        camera = survey_camera(context)
        camera.data.survey.focal_prior = camera.data.lens
        camera.data.survey.lock_focal = True
        self.report({"INFO"}, f"Focal locked at {camera.data.lens:.2f} mm")
        return {"FINISHED"}


def _active_line(context):
    camera = survey_camera(context)
    if camera is None:
        return None
    survey = camera.data.survey
    return survey.lines[survey.active_line] if 0 <= survey.active_line < len(survey.lines) else None


class SURVEY_OT_unplace_line(Operator):
    """Take the active line off the plate on this frame (the edge is hidden or out of shot here)"""
    bl_idname = "survey.unplace_line"
    bl_label = "Remove From Frame"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        line = _active_line(context)
        return line is not None and pick.line_frame(line, context.scene.frame_current) is not None

    def execute(self, context):
        pick.unset_line(_active_line(context), context.scene.frame_current)
        redraw(context)
        return {"FINISHED"}


class SURVEY_OT_remove_line(Operator):
    """Remove the active line (from every frame)"""
    bl_idname = "survey.remove_line"
    bl_label = "Remove Line"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return _active_line(context) is not None

    def execute(self, context):
        survey = survey_camera(context).data.survey
        index = survey.active_line
        survey.lines.remove(index)
        survey.active_line = min(index, len(survey.lines) - 1)
        redraw(context)
        return {"FINISHED"}


class SURVEY_OT_clear_lines(Operator):
    """Remove every line from the scene camera (its solved keyframes stay)"""
    bl_idname = "survey.clear_lines"
    bl_label = "Clear Lines"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        camera = survey_camera(context)
        return camera is not None and len(camera.data.survey.lines) > 0

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        survey = survey_camera(context).data.survey
        survey.lines.clear()
        survey.active_line = -1
        redraw(context)
        return {"FINISHED"}


CLASSES = (SURVEY_OT_load_plate, SURVEY_OT_toggle_plate_depth, SURVEY_OT_solve, SURVEY_OT_solve_all,
           SURVEY_OT_unplace_pin, SURVEY_OT_remove_pin, SURVEY_OT_clear_pins, SURVEY_OT_unplace_line,
           SURVEY_OT_remove_line, SURVEY_OT_clear_lines, SURVEY_OT_delete_key, SURVEY_OT_flip_facing,
           SURVEY_OT_use_focal)

_keymaps = []


@persistent
def _on_undo(*_args):
    """Undo / redo replace every object and camera: a running pin or line tool rebuilds on its next event. An
    auto-solve waiting to be keyed is undone with it."""
    pick.undo_generation += 1
    pick.unkeyed = None


@persistent
def _on_load(*_args):
    pick.tool = None
    pick.unkeyed = None
    if (not bpy.app.background and any(sc.survey.from_app for sc in bpy.data.scenes)
            and not any(len(c.survey.keys) for c in bpy.data.cameras) and bpy.data.filepath not in _welcomed):
        _welcomed.add(bpy.data.filepath)
        bpy.app.timers.register(_welcome, first_interval=0.5)


FIRST_RUN = ("This shot was made by Survey Solver. To line it up:",
             "1.  Go to a frame near the start of the shot.",
             "2.  Survey tab > Pins > Add Pins: click a feature on the plate, then the same point on the lidar.",
             "    The cube snaps to the lidar's nearest vertex; hold Shift for the surface point.",
             "3.  Six or more pins spread across the frame, then Line Up Frame: the frame is keyed.",
             "4.  Do the same on two or more frames: the ends of the shot, and where the camera turns.",
             "5.  Solve Shot, in this panel: it saves, and Survey Solver solves the shot.")
_welcomed = set()          # lineup files the first-run message was shown for, this session


def _welcome():
    """The first-run message, once the window is up (a load handler runs before it is), and every timeline fitted to
    the shot's frame range."""
    wm = bpy.context.window_manager
    if not wm.windows:
        return 0.5
    with bpy.context.temp_override(window=wm.windows[0]):
        frame_timelines(bpy.context)

    def draw(menu, _context):
        for line in FIRST_RUN:
            menu.layout.label(text=line)

    with bpy.context.temp_override(window=wm.windows[0]):
        wm.popup_menu(draw, title="Survey Solver: line up this shot", icon="INFO")
    return None


@persistent
def _on_frame_or_save(*_args):
    """Before the frame changes (the keys would replace the camera's pose) or the file is saved."""
    lineup.key_unkeyed()


HANDLERS = ((bpy.app.handlers.undo_post, _on_undo), (bpy.app.handlers.redo_post, _on_undo),
            (bpy.app.handlers.load_post, _on_load), (bpy.app.handlers.frame_change_pre, _on_frame_or_save),
            (bpy.app.handlers.save_pre, _on_frame_or_save))


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    for handlers, fn in HANDLERS:
        handlers.append(fn)
    kc = bpy.context.window_manager.keyconfigs.addon
    if kc:                                                   # None in background mode
        km = kc.keymaps.new(name="3D View", space_type="VIEW_3D")
        _keymaps.append((km, km.keymap_items.new(SURVEY_OT_toggle_plate_depth.bl_idname, "F", "PRESS", alt=True)))


def unregister():
    for handlers, fn in HANDLERS:
        if fn in handlers:
            handlers.remove(fn)
    pick.tool = None
    for km, kmi in _keymaps:
        km.keymap_items.remove(kmi)
    _keymaps.clear()
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
