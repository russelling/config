"""What the plate tools share (tools.py's Add Pins, tools_lines.py's Draw Lines): the view under the mouse, holding a
point on the plate with the loupe, and the toggle that makes a tool stop when the other starts."""
import bpy
from mathutils import Vector

from . import pick
from .lineup import enough, key_unkeyed, solve_camera
from .operators import redraw, survey_camera


def view3d_under_mouse(context, event):
    """(region, rv3d, mouse in region pixels, space) of the 3D view main region under the mouse, or None (also when
    the mouse is over a sidebar, header or toolbar)."""
    x, y = event.mouse_x, event.mouse_y
    for area in context.window.screen.areas:
        if area.type != "VIEW_3D" or not (area.x <= x < area.x + area.width and area.y <= y < area.y + area.height):
            continue
        over_ui = any(r.type != "WINDOW" and r.width > 1 and r.x <= x < r.x + r.width and r.y <= y < r.y + r.height
                      for r in area.regions)
        if over_ui:
            return None
        for r in area.regions:
            if r.type == "WINDOW" and r.x <= x < r.x + r.width and r.y <= y < r.y + r.height:
                return r, r.data, Vector((x - r.x, y - r.y)), area.spaces.active
    return None


DRAG_RADIUS = 10           # px: how close a click must be to a marker or line end to drag it
FINE = 0.1                 # held point speed with Shift
ZOOM_STEP = 1.25           # loupe zoom per Ctrl+wheel notch
STOP_HINT = "Stop: click the button again, Solve, Esc or right-click"


class PlateTool:
    """What the pin and line tools share. They are toggles: clicking the lit button again, starting the other tool,
    or Solve stops the running one (pick.tool / pick.session say which one should run; a tool stops on its next event
    once it isn't that one). Nothing Blender owns is kept on the tool between events, since undo replaces it all: the
    camera is looked up each time, and the lidar snapping is rebuilt after an undo."""

    TOOL = ""

    @property
    def camera(self):
        return survey_camera(bpy.context)

    def _toggled_off(self, context):
        """Clicking the lit button turns the tool off (the running one stops on its next event)."""
        if self.index < 0 and pick.tool == self.TOOL:
            pick.tool = None
            redraw(context)
            return True
        return False

    def _begin(self, context):
        pick.session += 1
        pick.tool = self.TOOL
        self.session = pick.session
        self.generation = pick.undo_generation
        self._prompt(context)
        context.window_manager.modal_handler_add(self)
        redraw(context)
        return {"RUNNING_MODAL"}

    def _replaced(self):
        """Another pin / line tool has started since this one (it may be working on what this one left half done,
        e.g. Re-pick Lidar on a half-placed pin), so that is left as it is."""
        return pick.session != self.session

    def _hold(self, region, rect, at, mouse):
        """Start holding a point on the plate at region position at (the mouse is at mouse)."""
        self.drag_view = (region, rect)
        self.drag_pos = Vector(at)
        self.last_mouse = Vector(mouse)
        pick.loupe = {"region": region, "at": self.drag_pos.copy(),
                      "uv": clamp_uv(pick.region_to_uv(rect, self.drag_pos))}
        return pick.loupe["uv"]

    def _zoomed(self, context, event):
        """Ctrl+wheel while holding a point zooms the loupe."""
        if not event.ctrl or event.type not in {"WHEELUPMOUSE", "WHEELDOWNMOUSE"}:
            return False
        step = 1 / ZOOM_STEP if event.type == "WHEELUPMOUSE" else ZOOM_STEP
        pick.loupe_pixels = min(max(pick.loupe_pixels * step, pick.LOUPE_ZOOM[0]), pick.LOUPE_ZOOM[1])
        redraw(context)
        return True

    def _held_uv(self, event):
        """Move the held point with the mouse (a tenth as fast with Shift); its plate position."""
        region, rect = self.drag_view
        mouse = Vector((event.mouse_x - region.x, event.mouse_y - region.y))
        if event.type == "MOUSEMOVE":
            self.drag_pos += (mouse - self.last_mouse) * (FINE if event.shift else 1.0)
        self.last_mouse = mouse
        uv = clamp_uv(pick.region_to_uv(rect, self.drag_pos))
        pick.loupe = {"region": region, "at": self.drag_pos.copy(), "uv": uv}
        return uv

    def _end(self, context):
        key_unkeyed()
        pick.loupe = pick.hover = None
        if not self._replaced():
            pick.tool = None
        context.workspace.status_text_set(None)
        redraw(context)

    def cancel(self, context):
        """Blender stopped the tool (e.g. a file load)."""
        self._end(context)

    def _status(self, context, text):
        context.workspace.status_text_set(f"{text}   ·   {STOP_HINT}")

    def _stopped(self, context, event):
        """The tool should stop: switched off or over to the other tool, the camera gone, or Esc / right-click."""
        if pick.session != self.session or pick.tool != self.TOOL or self.camera is None:
            return True
        return event.type in {"ESC", "RIGHTMOUSE"} and event.value == "PRESS"

    def _undone(self, context):
        """After an undo: snapping rebuilt, and whatever was half done dropped (it may no longer exist)."""
        if self.generation == pick.undo_generation:
            return False
        self.generation = pick.undo_generation
        self.picker = pick.Picker(context)
        self._reset()
        self._prompt(context)
        return True

    def _hover(self, context, event, active):
        """The cube cursor (pick.hover): where a lidar click would land, the snapped vertex (Shift: the surface point),
        while active (picking on the lidar)."""
        old, pick.hover = pick.hover, None
        under = view3d_under_mouse(context, event) if active and self.picker else None
        if under is not None:
            region, rv3d, mouse, _space = under
            hit = self.picker.pick(region, rv3d, mouse, snap=not event.shift)
            if hit is not None:
                pick.hover = hit[0].matrix_world @ hit[1]
        if pick.hover != old:
            redraw(context)

    def _plate_rect(self, context, region, rv3d, space):
        """The camera frame in region pixels if this view looks through the lineup camera, else None (and a hint)."""
        camera = space.camera if space.use_local_camera and space.camera else context.scene.camera
        if rv3d.view_perspective != "CAMERA" or camera != self.camera:
            self.report({"WARNING"}, f"Click the plate in camera view through {self.camera.name}")
            return None
        return pick.camera_frame(context.scene, self.camera, region, rv3d)

    def _auto_solve(self, context):
        survey = self.camera.data.survey
        if survey.auto_solve and enough(survey, context.scene.frame_current):
            ok, message = solve_camera(context.scene, self.camera, key=False)
            self.report({"INFO"} if ok else {"WARNING"}, message)


NEW_POINT = "NEW"          # dragging: a new point held on the plate, not yet a pin


def clamp_uv(uv):
    return min(max(uv[0], 0.0), 1.0), min(max(uv[1], 0.0), 1.0)
