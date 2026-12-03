"""The Add Pins plate tool (place and drag pins on the plate, pick their lidar points, pull the camera by eye), the pin
and line menus and the right-click that opens them. Draw Lines is tools_lines.py's; what the two tools share,
plate_tool.py's."""
import bpy
from bpy.props import EnumProperty, IntProperty
from bpy.types import Operator
from bpy_extras import view3d_utils
from mathutils import Vector

from . import pick, plate_tool
from .lineup import pull_camera
from .operators import redraw, survey_camera
from .tools_lines import SURVEY_OT_lines


class SURVEY_OT_pick(plate_tool.PlateTool, Operator):
    """Add pins (on / off): click a feature on the plate (camera view), then the same feature on the lidar (any 3D
    view). Drag a pin's marker to move it on this frame. Alt-drag a pin or the lidar to pull the camera by eye: the
    point follows the mouse and the camera with it, until the lidar lines up with the plate"""
    bl_idname = "survey.pick"
    bl_label = "Add Pins"
    bl_options = {"REGISTER", "UNDO"}
    TOOL = "PINS"

    index: IntProperty(default=-1, options={"SKIP_SAVE"}, description="Pin to re-pick (-1: add new pins)")
    what: EnumProperty(items=[("BOTH", "Both", "Plate, then lidar"), ("PLATE", "Plate", "Plate only (re-pick)"),
                              ("GEO", "Lidar", "Lidar only (re-pick)")], default="BOTH", options={"SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return survey_camera(context) is not None and context.area is not None

    def invoke(self, context, event):
        if self._toggled_off(context):
            return {"FINISHED"}
        survey = self.camera.data.survey
        if self.index >= len(survey.pins):
            return {"CANCELLED"}
        if self.index < 0:
            self.what = "BOTH"                                # new pins: plate, then lidar
        self.picker = pick.Picker(context) if self.what != "PLATE" else None
        if self.what != "PLATE" and not self.picker:
            self.report({"WARNING"}, pick.no_lidar_reason(context))
            return {"CANCELLED"}
        self.new_pin = self.index < 0
        self.step = "GEO" if self.what == "GEO" else "PLATE"
        self.current = self.index
        self.dragging = self.pull = None
        self.alt_down, self.button = event.alt, "LEFTMOUSE"
        if self.index >= 0:
            survey.active_pin = self.index
        return self._begin(context)

    def _prompt(self, context):
        n = (len(self.camera.data.survey.pins) if self.new_pin and self.step == "PLATE" else self.current) + 1
        frame = context.scene.frame_current
        if self.step == "GEO":
            text = f"Pin {n}: click the same feature on the lidar (snaps to its nearest vertex; Shift: the surface)   ·   H (hold): hide pins"
        elif self.new_pin:
            text = (f"Frame {frame}: press on a feature on the plate, release to place (Shift: fine, Ctrl+wheel: "
                    f"zoom)   ·   drag a marker to move that pin   ·   Ctrl: new pin next to a marker   ·   Alt-drag a "
                    f"pin or the lidar: pull the camera by eye   ·   H (hold): hide pins")
        else:
            text = f"Pin {n}: click the feature on the plate (camera view), frame {frame}"
        self._status(context, text)

    def _reset(self):
        self.step = "PLATE" if self.new_pin or self.what != "GEO" else "GEO"
        self.dragging = self.pull = None

    def _finish(self, context):
        camera = self.camera
        if camera is not None and self.new_pin and self.step == "GEO" and self.what == "BOTH" and not self._replaced():
            survey = camera.data.survey
            if 0 <= self.current < len(survey.pins):
                survey.pins.remove(self.current)              # half-placed pin
                survey.active_pin = min(survey.active_pin, len(survey.pins) - 1)
        pick.pins_hidden = False
        self._end(context)
        return {"FINISHED"}

    def _placed(self, context):
        """A pin is complete: solve if asked, then carry on or stop."""
        self._auto_solve(context)
        if not self.new_pin:
            return self._finish(context)
        self.step = "PLATE"
        self._prompt(context)
        return {"RUNNING_MODAL"}

    def _drag(self, context, event):
        """A point held on the plate: a pin's marker being moved, or (plate_tool.NEW_POINT) where the next pin goes. It
        follows the mouse and lands on release."""
        if self._zoomed(context, event):
            return {"RUNNING_MODAL"}
        uv = self._held_uv(event)
        pins = self.camera.data.survey.pins
        moving = self.dragging != plate_tool.NEW_POINT
        if moving and not 0 <= self.dragging < len(pins):     # the pin went (undo, removed)
            self.dragging = self.pull = pick.loupe = None
            return {"RUNNING_MODAL"}
        pulling, message = self.pull is not None, None
        if moving and event.type in {"MOUSEMOVE", self.button}:
            pick.set_plate_uv(pins[self.dragging], context.scene.frame_current, uv, by_eye=pulling)
            if pulling:                                       # the camera follows; no loupe over what's being judged
                pick.loupe = None
                _ok, message = pull_camera(context.scene, self.camera, self.pull, follow=event.type == "MOUSEMOVE")
                context.workspace.status_text_set(f"{message}   ·   release to leave the pin there")
        redraw(context)
        if event.type != self.button or event.value != "RELEASE":
            return {"RUNNING_MODAL"}
        self.dragging = self.pull = pick.loupe = None
        if not moving:
            return self._place(context, uv)
        if pulling:
            self.report({"INFO"}, message or "Pulled")
        else:
            self._auto_solve(context)
        self._prompt(context)
        return {"RUNNING_MODAL"}

    def _pull(self, context, event, region, rv3d, rect, mouse):
        """Alt-press on the plate: a pull by eye begins (docs/designs/tracked-pins.md), by the pin under the mouse
        or, with none there, by a new pin on the lidar vertex under it (Shift: the surface point)."""
        survey, frame = self.camera.data.survey, context.scene.frame_current
        hit = pick.marker_under(survey, frame, region, rv3d, rect, mouse,
                                plate_tool.DRAG_RADIUS * context.preferences.system.ui_scale)
        if hit is not None and pick.has_3d(survey.pins[hit[0]]):
            index, marker = hit
        else:
            got = self.picker.pick(region, rv3d, mouse, snap=not event.shift)
            if got is None:
                self.report({"WARNING"}, "No pin or lidar under the mouse to pull by")
                return {"RUNNING_MODAL"}
            pin = survey.pins.add()
            pin.target, pin.co = got
            pin.has_co = True
            index = len(survey.pins) - 1
            marker = view3d_utils.location_3d_to_region_2d(region, rv3d, pick.pin_world(pin)) or mouse
        survey.active_pin, self.dragging, self.pull = index, index, pick.pose(self.camera)
        pick.set_plate_uv(survey.pins[index], frame, self._hold(region, rect, marker, mouse), by_eye=True)
        pick.loupe = None
        redraw(context)
        return {"RUNNING_MODAL"}

    def _place(self, context, uv):
        """The plate position of a new (or re-picked) pin is chosen: on to the lidar, or done."""
        survey = self.camera.data.survey
        if self.new_pin:
            survey.pins.add()
            self.current = survey.active_pin = len(survey.pins) - 1
        elif not 0 <= self.current < len(survey.pins):
            return self._finish(context)
        pick.set_plate_uv(survey.pins[self.current], context.scene.frame_current, uv, by_eye=False)
        redraw(context)
        if self.what == "PLATE":
            return self._placed(context)
        self.step = "GEO"
        self._prompt(context)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        if self._stopped(context, event):
            return self._finish(context)
        if self._undone(context):
            return {"PASS_THROUGH"}
        if event.type == "H" and event.value in {"PRESS", "RELEASE"}:    # held: no pins drawn
            pick.pins_hidden = event.value == "PRESS"
            redraw(context)
            return {"RUNNING_MODAL"}
        if event.type in {"LEFT_ALT", "RIGHT_ALT"}:           # kept by hand: an emulated middle press doesn't say
            self.alt_down = event.value == "PRESS"
        elif event.type == "MOUSEMOVE":
            self.alt_down = event.alt
        if self.dragging is not None:
            return self._drag(context, event)
        if event.type in {"MOUSEMOVE", "LEFT_SHIFT", "RIGHT_SHIFT", "LEFT_ALT", "RIGHT_ALT"}:
            self._hover(context, event, self.step == "GEO" or (self.alt_down and self.new_pin))   # Alt: a pull's vertex
        # With Emulate 3 Button Mouse on (Alt), Blender hands Alt + left press over as a middle press with no Alt.
        inputs = context.preferences.inputs
        emulated = (event.type == "MIDDLEMOUSE" and self.alt_down and self.new_pin and self.step == "PLATE"
                    and inputs.use_mouse_emulate_3_button and inputs.mouse_emulate_3_button_modifier == "ALT")
        if event.value != "PRESS" or not (event.type == "LEFTMOUSE" or emulated):
            return {"PASS_THROUGH"}
        self.button = event.type
        under = plate_tool.view3d_under_mouse(context, event)
        if under is None:
            return {"PASS_THROUGH"}
        region, rv3d, mouse, space = under
        survey = self.camera.data.survey
        frame = context.scene.frame_current
        if self.step == "GEO" and not 0 <= self.current < len(survey.pins):
            if not self.new_pin:
                return self._finish(context)                  # the pin being re-picked is gone
            self._reset()

        if self.step == "PLATE":
            rect = self._plate_rect(context, region, rv3d, space)
            if rect is None:
                return {"RUNNING_MODAL"}
            if self.new_pin and (event.alt or emulated):
                return self._pull(context, event, region, rv3d, rect, mouse)
            if self.new_pin and not event.ctrl:
                hit = pick.marker_under(self.camera.data.survey, context.scene.frame_current, region, rv3d, rect,
                                        mouse, plate_tool.DRAG_RADIUS * context.preferences.system.ui_scale)
                if hit is not None:
                    self.dragging, marker = hit
                    survey.active_pin = self.dragging
                    pick.set_plate_uv(survey.pins[self.dragging], frame, self._hold(region, rect, marker, mouse),
                                      by_eye=False)
                    redraw(context)
                    return {"RUNNING_MODAL"}
            uv = pick.region_to_uv(rect, mouse)
            if not (0 <= uv[0] <= 1 and 0 <= uv[1] <= 1):
                self.report({"WARNING"}, "Click inside the camera frame")
                return {"RUNNING_MODAL"}
            self.dragging = plate_tool.NEW_POINT                         # placed on release
            self._hold(region, rect, mouse, mouse)
            redraw(context)
            return {"RUNNING_MODAL"}

        hit = self.picker.pick(region, rv3d, mouse, snap=not event.shift)
        if hit is None:
            self.report({"WARNING"}, "No lidar under the mouse")
            return {"RUNNING_MODAL"}
        pick.hover = None
        pin = survey.pins[self.current]
        pin.target, pin.co = hit
        pin.has_co = True
        redraw(context)
        return self._placed(context)


def repick_buttons(layout, index):
    """Re-pick Plate and Re-pick Lidar for pin index (the Pins panel and the right-click menu)."""
    op = layout.operator("survey.pick", text="Re-pick Plate", icon="IMAGE_PLANE")
    op.index, op.what = index, "PLATE"
    op = layout.operator("survey.pick", text="Re-pick Lidar", icon="MESH_DATA")
    op.index, op.what = index, "GEO"


def line_buttons(layout, survey, index, frame):
    """(Re)draw on this frame and, for a lidar-edge line, (Re-)pick Lidar Edge, for line index (the Lines panel and
    the right-click menu)."""
    line = survey.lines[index]
    on_frame = pick.line_frame(line, frame) is not None
    op = layout.operator("survey.lines", text="Redraw on This Frame" if on_frame else "Draw on This Frame",
                         icon="GREASEPENCIL")
    op.index, op.what = index, "PLATE"
    if line.axis == "EDGE":
        text = "Re-pick Lidar Edge" if pick.line_has_3d(line) else "Pick Lidar Edge"
        layout.operator("survey.lines", text=text, icon="MESH_DATA").index = index


class SURVEY_MT_pin(bpy.types.Menu):
    bl_label = "Pin"

    def draw(self, context):
        camera = survey_camera(context)
        if camera is None or not 0 <= camera.data.survey.active_pin < len(camera.data.survey.pins):
            return
        index = camera.data.survey.active_pin
        layout = self.layout
        layout.operator_context = "INVOKE_REGION_WIN"        # opened from Python it would be EXEC: the tools need invoke
        layout.label(text=f"Pin {index + 1}")
        repick_buttons(layout, index)
        layout.separator()
        layout.operator("survey.track_pin", icon="TRACKING").index = index
        for direction, text, icon in (("FORWARD", "Clear Track Forward", "TRACKING_CLEAR_FORWARDS"),
                                      ("BACKWARD", "Clear Track Backward", "TRACKING_CLEAR_BACKWARDS")):
            op = layout.operator("survey.clear_track", text=text, icon=icon)
            op.index, op.direction = index, direction
        layout.prop(context.scene.survey, "lock_pin")
        layout.separator()
        layout.operator("survey.unplace_pin", icon="X")
        layout.operator("survey.remove_pin", icon="REMOVE")


class SURVEY_MT_line(bpy.types.Menu):
    bl_label = "Line"

    def draw(self, context):
        camera = survey_camera(context)
        if camera is None or not 0 <= camera.data.survey.active_line < len(camera.data.survey.lines):
            return
        survey = camera.data.survey
        index = survey.active_line
        line = survey.lines[index]
        layout = self.layout
        layout.operator_context = "INVOKE_REGION_WIN"        # opened from Python it would be EXEC: the tools need invoke
        layout.label(text=f"Line {'E' if line.axis == 'EDGE' else line.axis}{index + 1}")
        line_buttons(layout, survey, index, context.scene.frame_current)
        layout.separator()
        layout.operator("survey.unplace_line", icon="X")
        layout.operator("survey.remove_line", icon="REMOVE")


class SURVEY_OT_context_menu(Operator):
    """Right-click a pin (its plate cross or lidar point) or a line (on the plate, or its lidar edge) in camera view:
    select it and open its menu (re-pick, redraw, remove). Anywhere else, Blender's own right-click"""
    bl_idname = "survey.context_menu"
    bl_label = "Pin / Line Menu"
    bl_options = {"INTERNAL"}

    @classmethod
    def poll(cls, context):
        return survey_camera(context) is not None

    def invoke(self, context, event):
        camera = survey_camera(context)
        survey = camera.data.survey
        region, rv3d = context.region, context.region_data
        if (pick.tool is not None or not survey.show_overlay or rv3d is None or region is None
                or region.type != "WINDOW" or rv3d.view_perspective != "CAMERA"):
            return {"PASS_THROUGH"}
        frame = context.scene.frame_current
        rect = pick.camera_frame(context.scene, camera, region, rv3d) if pick.view_camera(context) == camera else None
        mouse = Vector((event.mouse_region_x, event.mouse_region_y))
        radius = plate_tool.DRAG_RADIUS * context.preferences.system.ui_scale
        hit = pick.pin_under(survey, frame, region, rv3d, rect, mouse, radius)       # pins first: they're small
        if hit is not None:
            survey.active_pin, menu = hit[0], SURVEY_MT_pin
        else:
            index = pick.line_under(survey, frame, region, rv3d, rect, mouse, radius)
            if index is None:
                return {"PASS_THROUGH"}
            survey.active_line, menu = index, SURVEY_MT_line
        redraw(context)
        bpy.ops.wm.call_menu(name=menu.__name__)
        return {"FINISHED"}


CLASSES = (SURVEY_OT_pick, SURVEY_OT_lines, SURVEY_MT_pin, SURVEY_MT_line, SURVEY_OT_context_menu)

_keymaps = []


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    kc = bpy.context.window_manager.keyconfigs.addon
    if kc:                                                   # None in background mode
        km = kc.keymaps.new(name="Object Mode")              # ahead of Blender's own right-click menu there
        _keymaps.append((km, km.keymap_items.new(SURVEY_OT_context_menu.bl_idname, "RIGHTMOUSE", "PRESS")))


def unregister():
    for km, kmi in _keymaps:
        km.keymap_items.remove(kmi)
    _keymaps.clear()
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
