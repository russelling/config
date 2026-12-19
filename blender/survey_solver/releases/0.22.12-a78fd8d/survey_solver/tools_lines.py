"""The Draw Lines plate tool: along a world axis or a lidar edge."""
from bpy.props import EnumProperty, IntProperty
from bpy.types import Operator

from . import pick, plate_tool, props
from .operators import redraw, survey_camera

AXIS_KEYS = {"X": "X", "Y": "Y", "Z": "Z", "E": "EDGE"}


class SURVEY_OT_lines(plate_tool.PlateTool, Operator):
    """Draw lines (on / off): drag along a straight edge on the plate (camera view). X / Y / Z: the world axis it
    runs along; E: an edge you then click twice on the lidar. Drag a line's end to move it on this frame"""
    bl_idname = "survey.lines"
    bl_label = "Draw Lines"
    bl_options = {"REGISTER", "UNDO"}
    TOOL = "LINES"

    index: IntProperty(default=-1, options={"SKIP_SAVE"},
                       description="Line to (re-)pick the lidar edge of, or to draw on this frame (-1: new lines)")
    what: EnumProperty(items=[("EDGE", "Lidar Edge", "Pick the line's lidar edge"),
                              ("PLATE", "Plate", "Draw the line on the plate on this frame")],
                       default="EDGE", options={"SKIP_SAVE"})

    @property
    def redraw_line(self):
        """Drawing an existing line (index) on this frame, rather than new lines or its lidar edge."""
        return self.index >= 0 and self.what == "PLATE"

    @classmethod
    def poll(cls, context):
        return survey_camera(context) is not None and context.area is not None

    def invoke(self, context, event):
        if self._toggled_off(context):
            return {"FINISHED"}
        survey = self.camera.data.survey
        if self.index >= len(survey.lines):
            return {"CANCELLED"}
        self.picker = pick.Picker(context)
        self.state = "IDLE"                # IDLE, DRAW (new line), MOVE (an end), EDGE_A / EDGE_B (lidar clicks)
        self.current = self.index
        self.new_line = False
        if self.index >= 0:
            survey.active_line = self.index
            if not self.redraw_line:
                if not self.picker:
                    self.report({"WARNING"}, pick.no_lidar_reason(context))
                    return {"CANCELLED"}
                self.state = "EDGE_A"
        return self._begin(context)

    def _prompt(self, context):
        survey = self.camera.data.survey
        if self.state == "EDGE_A":
            text = (f"Line {self.current + 1}: click a point on that edge on the lidar (snaps to its nearest vertex; "
                    f"Shift: the surface)   ·   H (hold): hide lines")
        elif self.state == "EDGE_B":
            text = (f"Line {self.current + 1}: click another point along the same edge on the lidar, well apart   ·   "
                    f"H (hold): hide lines")
        elif self.redraw_line:
            text = (f"Line {self.index + 1}: drag along it on the plate, frame {context.scene.frame_current} "
                    f"(Shift: fine, Ctrl+wheel: zoom)   ·   H (hold): hide lines")
        else:
            axis = {k: n for k, n, _d in props.LINE_AXES}[survey.line_axis]
            text = (f"Frame {context.scene.frame_current}: drag along a straight {axis} edge on the plate "
                    f"(Shift: fine, Ctrl+wheel: zoom)   ·   X / Y / Z / E: change direction   ·   drag a line end to "
                    f"move it   ·   H (hold): hide lines")
        self._status(context, text)

    def _reset(self):
        self.state = "EDGE_A" if self.index >= 0 and not self.redraw_line else "IDLE"
        self.new_line = False

    def _finish(self, context):
        camera = self.camera
        if camera is not None and self.new_line and self.state in {"EDGE_A", "EDGE_B"} and not self._replaced():
            survey = camera.data.survey
            if 0 <= self.current < len(survey.lines):
                survey.lines.remove(self.current)             # its lidar edge never picked
                survey.active_line = min(survey.active_line, len(survey.lines) - 1)
        pick.lines_hidden = False
        self._end(context)
        return {"FINISHED"}

    def _end_under(self, context, region, rect, mouse):
        """(line index, 'a' or 'b', region position) of the line end nearest mouse on this frame, or None."""
        frame = context.scene.frame_current
        radius = plate_tool.DRAG_RADIUS * context.preferences.system.ui_scale
        best = None
        for i, line in enumerate(self.camera.data.survey.lines):
            f = pick.line_frame(line, frame)
            if f is None:
                continue
            for end in ("a", "b"):
                p = pick.uv_to_region(rect, getattr(f, end))
                d = (p - mouse).length
                if d < radius and (best is None or d < best[0]):
                    best = (d, i, end, p)
        return best[1:] if best else None

    def _drag(self, context, event):
        if self._zoomed(context, event):
            return {"RUNNING_MODAL"}
        _region, rect = self.drag_view
        uv = self._held_uv(event)
        survey = self.camera.data.survey
        frame = context.scene.frame_current
        if not 0 <= self.current < len(survey.lines) or pick.line_frame(survey.lines[self.current], frame) is None:
            self.state = "IDLE"                               # the line went (undo, removed)
            pick.loupe = None
            return {"RUNNING_MODAL"}
        line = survey.lines[self.current]
        if event.type in {"MOUSEMOVE", "LEFTMOUSE"}:
            setattr(pick.line_frame(line, frame), self.drag_end, uv)
            redraw(context)
        if event.type != "LEFTMOUSE" or event.value != "RELEASE":
            return {"RUNNING_MODAL"}
        pick.loupe = None
        if self.state == "DRAW":
            f = pick.line_frame(line, frame)
            if (pick.uv_to_region(rect, f.a) - pick.uv_to_region(rect, f.b)).length < 2 * plate_tool.DRAG_RADIUS:
                if self.redraw_line:                          # a click: put back what this frame had
                    if self.previous is None:
                        pick.unset_line(line, frame)
                    else:
                        pick.set_line_ends(line, frame, *self.previous)
                    self.state = "IDLE"
                    redraw(context)
                    return {"RUNNING_MODAL"}
                survey.lines.remove(self.current)             # a click, not a line
                survey.active_line = min(survey.active_line, len(survey.lines) - 1)
                self.state = "IDLE"
                redraw(context)
                return {"RUNNING_MODAL"}
            if self.redraw_line and (line.axis != "EDGE" or line.has_edge):
                self._auto_solve(context)
                return self._finish(context)
            if line.axis == "EDGE":
                if not self.picker:
                    self.report({"WARNING"}, "No visible lidar for an edge line: use X, Y or Z")
                    line.axis = "Z"
                else:
                    self.state = "EDGE_A"
                    self._prompt(context)
                    return {"RUNNING_MODAL"}
        self.state = "IDLE"
        self.new_line = False
        self._auto_solve(context)
        self._prompt(context)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        if self._stopped(context, event):
            return self._finish(context)
        if self._undone(context):
            return {"PASS_THROUGH"}
        if self.state in {"DRAW", "MOVE"}:
            return self._drag(context, event)
        survey = self.camera.data.survey
        if self.state != "IDLE" and not 0 <= self.current < len(survey.lines):
            if self.index >= 0:
                return self._finish(context)                  # the line being re-picked is gone
            self._reset()
        if event.type == "H" and event.value in {"PRESS", "RELEASE"}:    # held: no 2D lines drawn
            pick.lines_hidden = event.value == "PRESS"
            redraw(context)
            return {"RUNNING_MODAL"}
        if event.type in AXIS_KEYS and not (event.ctrl or event.alt or event.shift or event.oskey):
            # Always taken here, never passed on (X would delete in the 3D view).
            if self.state == "IDLE" and event.value == "PRESS":
                survey.line_axis = AXIS_KEYS[event.type]
                self._prompt(context)
                redraw(context)
            return {"RUNNING_MODAL"}
        if event.type in {"MOUSEMOVE", "LEFT_SHIFT", "RIGHT_SHIFT"}:
            self._hover(context, event, self.state in {"EDGE_A", "EDGE_B"})
        if event.type != "LEFTMOUSE" or event.value != "PRESS":
            return {"PASS_THROUGH"}
        under = plate_tool.view3d_under_mouse(context, event)
        if under is None:
            return {"PASS_THROUGH"}
        region, rv3d, mouse, space = under
        frame = context.scene.frame_current

        if self.state in {"EDGE_A", "EDGE_B"}:
            hit = self.picker.pick(region, rv3d, mouse, snap=not event.shift)
            if hit is None:
                self.report({"WARNING"}, "No lidar under the mouse")
                return {"RUNNING_MODAL"}
            line = survey.lines[self.current]
            if self.state == "EDGE_A":
                line.target_a, line.co_a = hit
                line.has_edge = False
                self.state = "EDGE_B"
                self._prompt(context)
                return {"RUNNING_MODAL"}
            line.target_b, line.co_b = hit
            p1, p2 = pick.edge_world(line)
            if (p1 - p2).length < 1e-4:
                self.report({"WARNING"}, "Pick two different points along the edge")
                return {"RUNNING_MODAL"}
            line.has_edge = True
            self.new_line = False
            redraw(context)
            if self.index >= 0:                               # re-picking one line's edge
                self._auto_solve(context)
                return self._finish(context)
            self.state = "IDLE"
            self._auto_solve(context)
            self._prompt(context)
            return {"RUNNING_MODAL"}

        rect = self._plate_rect(context, region, rv3d, space)
        if rect is None:
            return {"RUNNING_MODAL"}
        hit = None if event.ctrl or self.redraw_line else self._end_under(context, region, rect, mouse)
        if hit is not None:
            self.current, self.drag_end, p = hit
            self._hold(region, rect, p, mouse)
            survey.active_line = self.current
            self.state = "MOVE"
            redraw(context)
            return {"RUNNING_MODAL"}
        uv = pick.region_to_uv(rect, mouse)
        if not (0 <= uv[0] <= 1 and 0 <= uv[1] <= 1):
            self.report({"WARNING"}, "Click inside the camera frame")
            return {"RUNNING_MODAL"}
        if self.redraw_line:                                  # this line, on this frame
            line = survey.lines[self.index]
            f = pick.line_frame(line, frame)
            self.previous = None if f is None else (tuple(f.a), tuple(f.b))
            self.current = self.index
        else:
            line = survey.lines.add()
            line.axis = survey.line_axis
            self.current = survey.active_line = len(survey.lines) - 1
            self.new_line = True
        pick.set_line_ends(line, frame, uv, uv)
        self.drag_end = "b"
        self._hold(region, rect, mouse, mouse)
        self.state = "DRAW"
        redraw(context)
        return {"RUNNING_MODAL"}
