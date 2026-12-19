"""Tracked pins (docs/designs/tracked-pins.md): Track follows a pin's plate position from the current frame, forwards
and backwards, a frame at a time with the playhead following, until it's lost, stopped (Esc) or meets a frame where
the pin was placed by hand; Lock to Pin keeps the active pin in
the middle of the camera view as the frame changes, so a track that slips shows as the plate sliding under it."""
import math

import bpy
from bpy.app.handlers import persistent
from bpy.props import EnumProperty, IntProperty
from bpy.types import Operator

from . import libs, operators, pick, track_scene
from .solve_track import follow, plates, track


TICK = 0.005               # seconds between Track's frames: the view redraws after each
WHEEL = {"WHEELUPMOUSE", "WHEELDOWNMOUSE", "MIDDLEMOUSE", "TRACKPADPAN", "TRACKPADZOOM"}   # the view stays yours


def _stops(survey, pin):
    """Frames a Track stops at and never writes over: where the pin is placed by hand, and every lineup (its pins are
    the lineup's, whatever placed them)."""
    return sorted({f.frame for f in pin.frames if not f.tracked} | {k.frame for k in survey.keys})


def _clear_tracked(survey, pin, lo, hi):
    """Remove the pin's tracked positions on frames lo < frame < hi, never on a lineup."""
    lineups = {k.frame for k in survey.keys}
    pin.track_note = ""
    for i in reversed(range(len(pin.frames))):
        f = pin.frames[i]
        if f.tracked and lo < f.frame < hi and f.frame not in lineups:
            pin.frames.remove(i)


def track_steps(scene, camera, index):
    """A generator that follows pin index from the current frame, forward then back (follow.steps, as Track Settings
    say), to the next frame either side where it's placed by hand or that's a lineup, or the plate's ends, replacing
    its tracked positions between. It yields each frame as its position is written; send it True to stop there. Its
    return value is (ok, message); the message without the pin's number is kept on the pin (track_note)."""
    core = libs.core
    if core is None:
        return False, f"Track needs survey_core: {libs.reason}"
    survey = camera.data.survey
    pin, here = survey.pins[index], scene.frame_current
    uv = pick.plate_uv(pin, here)
    if uv is None:
        return False, f"Pin {index + 1} isn't placed on frame {here}: place it, then Track"
    if getattr(pick.pin_frame(pin, here), "by_eye", False):
        return False, (f"Pin {index + 1} was pulled into place by eye on frame {here}: Track from a frame where its "
                       f"feature shows")
    plate = survey.plate
    if plate is None:
        return False, "Load the plate first"
    frames = track_scene.plate_frames(scene, plate)
    pattern = track_scene.plate_pattern(plate)
    h, w = plates.read(plates.path(pattern, here)).shape[:2]
    hand = [f for f in _stops(survey, pin) if f != here]
    after = min((f for f in hand if f > here), default=None)
    before = max((f for f in hand if f < here), default=None)
    ahead = [f for f in frames if f >= here and (after is None or f < after)]
    back = [f for f in frames if f <= here and (before is None or f > before)][::-1]
    _clear_tracked(survey, pin, here, after if after is not None else math.inf)
    _clear_tracked(survey, pin, before if before is not None else -math.inf, here)
    start = (uv[0] * w - 0.5, (1 - uv[1]) * h - 0.5)          # 0-1 from the bottom-left -> image pixels, y down
    how = scene.survey
    ends, stopped, got = [], False, [here]
    reader = track.frames_reader(pattern, core)
    try:
        for word, run, edge in (("forward", ahead, after), ("back", back, before)):
            if stopped:
                ends.append(f"{word} not tracked")
                continue
            last, why = here, None
            going = follow.steps(core, reader, run, start, radius=how.track_patch // 2, min_match=how.track_match,
                                 match=how.track_to) if len(run) > 1 else iter(())
            while True:
                try:
                    fr, xy = next(going)
                except StopIteration as done:
                    why = done.value
                    break
                pick.set_plate_uv(pin, fr, ((xy[0] + 0.5) / w, 1 - (xy[1] + 0.5) / h), tracked=True)
                last = fr
                got.append(fr)
                if (yield fr):
                    stopped, why = True, "stopped"
                    break
            if why is None or last == run[-1]:
                ends.append(f"{word} to {last}" + (f" (placed by hand, or a lineup, on {edge})" if edge is not None
                                                  else " (end of the plate)"))
            else:
                ends.append(f"{word} to {last}: {why}")
    finally:
        reader.close()
    pin.track_note = f"tracked {min(got)}-{max(got)}\n" + "\n".join(ends)
    return True, f"Pin {index + 1}: tracked {min(got)}-{max(got)}; " + ", ".join(ends)


def track_all_steps(scene, camera):
    """track_steps for every pin placed on its feature on the current frame, one after the other from that frame,
    each made the active pin while it's tracked (Lock to Pin and the trail follow it). Yields each frame as its
    position is written; send it True to stop: the pin being tracked keeps what it has and the rest aren't
    started. Its return value is (ok, message); each pin's own note says how its track went."""
    survey, here = camera.data.survey, scene.frame_current
    todo = [i for i, pin in enumerate(survey.pins) if pick.plate_uv(pin, here) is not None
            and not getattr(pick.pin_frame(pin, here), "by_eye", False)]
    if not todo:
        return False, f"No pin is placed on its feature on frame {here}: place some, then Track All"
    was, done, short, stop = survey.active_pin, 0, [], False
    for i in todo:
        if stop:
            break
        scene.frame_set(here)                                  # each pin starts from the frame they share
        survey.active_pin = i
        going = track_steps(scene, camera, i)
        while True:
            try:
                frame = going.send(True) if stop else next(going)
            except StopIteration as ended:
                ok = ended.value[0]
                break
            stop = bool((yield frame))
        done += ok
        if ok and (": lost" in survey.pins[i].track_note or "too near" in survey.pins[i].track_note):
            short.append(i + 1)
    scene.frame_set(here)
    survey.active_pin = was
    return True, (f"{done} of {len(todo)} pins tracked from frame {here}" + ("; stopped" if stop else "")
                  + (f"; lost before a lineup or the plate's end: pin{'s' if len(short) > 1 else ''} "
                     f"{', '.join(map(str, short))}" if short else ""))


def run(going):
    """A track_steps or track_all_steps generator run to its end, in one go: (ok, message)."""
    while True:
        try:
            next(going)
        except StopIteration as done:
            return done.value


def track_pin(scene, camera, index):
    return run(track_steps(scene, camera, index))


class _Live:
    """A Track operator: steps(context) is its generator. Invoked, it runs a frame at a time on a timer, the playhead
    following, so the track shows as it's made; Esc or a right-click stops it. Executed (a script, a test, no
    window), it runs in one go."""
    bl_options = {"REGISTER", "UNDO"}

    def _end(self, context, result):
        ok, message = result
        operators.redraw(context)
        self.report({"INFO"} if ok else {"WARNING"}, message)
        return {"FINISHED"} if ok else {"CANCELLED"}

    def execute(self, context):
        if context.window is not None:
            context.window.cursor_set("WAIT")
        try:
            result = run(self.steps(context))
        finally:
            if context.window is not None:
                context.window.cursor_set("DEFAULT")
        return self._end(context, result)

    def invoke(self, context, event):
        if context.window is None or bpy.app.background:
            return self.execute(context)
        self._home = context.scene.frame_current
        self._going = self.steps(context)
        self._stop = self._begun = False
        self._timer = context.window_manager.event_timer_add(TICK, window=context.window)
        context.window_manager.modal_handler_add(self)
        context.workspace.status_text_set("Tracking: Esc stops it and keeps what it has")
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        if event.type in {"ESC", "RIGHTMOUSE"} and event.value == "PRESS":
            self._stop = True
            return {"RUNNING_MODAL"}
        if event.type != "TIMER":
            return {"PASS_THROUGH"} if event.type in WHEEL else {"RUNNING_MODAL"}
        try:
            stop, self._begun = self._stop and self._begun, True
            frame = self._going.send(True) if stop else next(self._going)
        except StopIteration as done:
            context.window_manager.event_timer_remove(self._timer)
            context.workspace.status_text_set(None)
            context.scene.frame_set(self._home)
            return self._end(context, done.value)
        context.scene.frame_set(frame)                         # the playhead follows; Lock to Pin's handler too
        operators.redraw(context)
        return {"RUNNING_MODAL"}


class SURVEY_OT_track_pin(_Live, Operator):
    """Follow the pin on the plate from this frame, forwards then backwards, until it's lost or reaches a frame where
    it's placed by hand. The playhead follows it; Esc stops it and keeps what it has. Fix a slip with Re-pick Plate
    on that frame and Track again from there"""
    bl_idname = "survey.track_pin"
    bl_label = "Track"

    index: IntProperty(default=-1, description="Pin to track (-1: the active pin)")

    @classmethod
    def poll(cls, context):
        camera = operators.survey_camera(context)
        return camera is not None and 0 <= camera.data.survey.active_pin < len(camera.data.survey.pins)

    def steps(self, context):
        camera = operators.survey_camera(context)
        return track_steps(context.scene, camera, camera.data.survey.active_pin if self.index < 0 else self.index)


class SURVEY_OT_track_all(_Live, Operator):
    """Track every pin placed on this frame, one after the other, each forwards then backwards from here. The
    playhead follows; Esc stops it, keeping what it has. Each pin's note under the list says how far it went"""
    bl_idname = "survey.track_all"
    bl_label = "Track All"

    @classmethod
    def poll(cls, context):
        camera = operators.survey_camera(context)
        return camera is not None and camera.data.survey.plate is not None and any(
            pick.plate_uv(pin, context.scene.frame_current) is not None for pin in camera.data.survey.pins)

    def steps(self, context):
        return track_all_steps(context.scene, operators.survey_camera(context))


class SURVEY_OT_clear_track(Operator):
    """Remove the pin's tracked positions after this frame (Forward) or before it (Backward): where a track slid off its
    feature, for example along a wall when the feature was covered. This frame, positions placed by hand and lineups
    stay"""
    bl_idname = "survey.clear_track"
    bl_label = "Clear Track"
    bl_options = {"REGISTER", "UNDO"}

    index: IntProperty(default=-1, description="Pin (-1: the active pin)")
    direction: EnumProperty(items=(("FORWARD", "Forward", "After this frame"),
                                   ("BACKWARD", "Backward", "Before this frame")), default="FORWARD")

    @classmethod
    def poll(cls, context):
        return SURVEY_OT_track_pin.poll(context)

    def execute(self, context):
        survey = operators.survey_camera(context).data.survey
        index = survey.active_pin if self.index < 0 else self.index
        pin, here = survey.pins[index], context.scene.frame_current
        before = len(pin.frames)
        if self.direction == "FORWARD":
            _clear_tracked(survey, pin, here, math.inf)
        else:
            _clear_tracked(survey, pin, -math.inf, here)
        gone = before - len(pin.frames)
        operators.redraw(context)
        side = "after" if self.direction == "FORWARD" else "before"
        self.report({"INFO"}, f"Pin {index + 1}: {gone} tracked frames {side} {here} cleared")
        return {"FINISHED"}


class SURVEY_OT_clear_all_tracks(Operator):
    """Remove every pin's tracked positions on every frame. Positions placed by hand and lineups stay. To solve
    without tracked pins: save the lineup file under a new name first, the solve reads the saved file"""
    bl_idname = "survey.clear_all_tracks"
    bl_label = "Clear All Tracks"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        camera = operators.survey_camera(context)
        return camera is not None and any(f.tracked for pin in camera.data.survey.pins for f in pin.frames)

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        survey = operators.survey_camera(context).data.survey
        lineups = {k.frame for k in survey.keys}
        gone, pins = 0, 0
        for pin in survey.pins:
            before = len(pin.frames)
            _clear_tracked(survey, pin, -math.inf, math.inf)
            gone += before - len(pin.frames)
            pins += before != len(pin.frames)
        by_hand = sum(f.frame not in lineups for pin in survey.pins for f in pin.frames)
        operators.redraw(context)
        self.report({"INFO"}, f"{gone} tracked positions cleared on {pins} pins"
                    + (f"; {by_hand} placed by hand between lineups stay" if by_hand else ""))
        return {"FINISHED"}


def _zoom_factor(zoom):
    """Blender's camera-view zoom as a scale (BKE_screen_view3d_zoom_to_fac)."""
    return (math.sqrt(2) + zoom / 50) ** 2 / 4


def lock_views(scene=None):
    """With Lock to Pin on: every 3D view looking through the survey camera in camera view panned so the active pin's
    plate position on this frame is in the middle. The pan is set outright from the pin's place in the frame (as
    Blender's camera-view pan moves the view: a change of offset d shifts it by d x 2 x zoom x the view's size), so
    frames changing faster than the view redraws can't make it overshoot."""
    scene = scene or bpy.context.scene
    if not scene.survey.lock_pin:
        return
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type != "VIEW_3D":
                continue
            space = area.spaces.active
            rv3d = space.region_3d
            region = next((r for r in area.regions if r.type == "WINDOW"), None)
            if rv3d is None or region is None or rv3d.view_perspective != "CAMERA":
                continue
            camera = space.camera if space.use_local_camera and space.camera else scene.camera
            if camera is None or camera.type != "CAMERA":
                continue
            survey = camera.data.survey
            if not 0 <= survey.active_pin < len(survey.pins):
                continue
            uv = pick.plate_uv(survey.pins[survey.active_pin], scene.frame_current)
            rect = pick.camera_frame(scene, camera, region, rv3d)
            if uv is None or rect is None:
                continue
            zf = 2 * _zoom_factor(rv3d.view_camera_zoom)
            rv3d.view_camera_offset = ((uv[0] - 0.5) * (rect[2] - rect[0]) / (region.width * zf),
                                       (uv[1] - 0.5) * (rect[3] - rect[1]) / (region.height * zf))
            area.tag_redraw()


@persistent
def _on_frame(scene, _depsgraph=None):
    if scene.survey.lock_pin:
        lock_views(scene)


CLASSES = (SURVEY_OT_track_pin, SURVEY_OT_track_all, SURVEY_OT_clear_track, SURVEY_OT_clear_all_tracks)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.app.handlers.frame_change_post.append(_on_frame)


def unregister():
    if _on_frame in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.remove(_on_frame)
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
