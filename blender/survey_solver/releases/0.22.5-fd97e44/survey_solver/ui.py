"""3D Viewport > Sidebar > Survey."""
import bpy

from . import last_solve, lineup, operators, pick, solve, tools
from .solve_track import workspace


class SURVEY_UL_pins(bpy.types.UIList):
    """Pins, with their state on the current frame."""

    def draw_item(self, context, layout, data, pin, icon, active_data, active_propname, index):
        frame = context.scene.frame_current
        row = layout.row(align=True)
        row.prop(pin, "use", text="")
        row.label(text=str(index + 1))
        self._in_solve(row, operators.survey_camera(context), index)
        if not pick.has_3d(pin):
            row.label(text="no lidar point", icon="ERROR")
            return
        if pick.plate_uv(pin, frame) is None:
            sub = row.row()
            sub.active = False
            sub.label(text="not on this frame")
            return
        entry = pick.pin_frame(pin, frame)
        _i, key = lineup.key_record(data, frame)
        if entry is not None and entry.error >= 0 and key is not None:
            sub = row.row()
            sub.alert = pin.use and (entry.left_out or entry.error > max(2 * key.rms, 1.0))
            sub.label(text=f"left out  {entry.error:.1f} px" if pin.use and entry.left_out else f"{entry.error:.2f} px")

    @staticmethod
    def _in_solve(row, camera, index):
        """A pin the last solve couldn't fit says so, and no other does: its tracked positions sat over
        workspace.PIN_OFF_PX from its lidar point through the result, or frames of it were dropped."""
        was = (last_solve.get(camera) or {}).get("pins", {}).get(index + 1)
        if not was:
            return
        off = was["px"] is not None and was["px"] > workspace.PIN_OFF_PX
        if off or was["dropped"]:
            sub = row.row()
            sub.alert = True
            sub.label(text=f"solve {was['px']:.1f} px" if off else f"{was['dropped']} dropped", icon="ERROR")

    def filter_items(self, context, data, propname):
        """With This Frame Only: the pins placed on the current frame, and any without a lidar point yet."""
        pins = getattr(data, propname)
        if not data.pins_this_frame:
            return [self.bitflag_filter_item] * len(pins), []
        frame = context.scene.frame_current
        return [self.bitflag_filter_item if pick.plate_uv(p, frame) is not None or not pick.has_3d(p) else 0
                for p in pins], []


class SURVEY_UL_lines(bpy.types.UIList):
    """Lines, with their state on the current frame."""

    def draw_item(self, context, layout, data, line, icon, active_data, active_propname, index):
        frame = context.scene.frame_current
        row = layout.row(align=True)
        row.prop(line, "use", text="")
        name = "Edge" if line.axis == "EDGE" else line.axis
        row.label(text=f"{name} {index + 1}")
        if not pick.line_has_3d(line):
            row.label(text="edge not picked", icon="ERROR")
            return
        entry = pick.line_frame(line, frame)
        if entry is None:
            sub = row.row()
            sub.active = False
            sub.label(text="not on this frame")
            return
        _i, key = lineup.key_record(data, frame)
        if entry.error >= 0 and key is not None:
            sub = row.row()
            sub.alert = line.use and (entry.left_out or entry.error > max(2 * key.rms, 1.0))
            left_out = line.use and entry.left_out
            sub.label(text=f"left out  {entry.error:.1f} px" if left_out else f"{entry.error:.2f} px")


class SURVEY_UL_keys(bpy.types.UIList):
    """Solved frames; clicking one jumps to it."""

    def draw_item(self, context, layout, data, key, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        row.label(text=str(key.frame), icon="DECORATE_KEYFRAME")
        row.label(text=f"{key.rms:.2f} px")
        row.label(text=f"{key.pins}p {key.lines}l" if key.lines else f"{key.pins}p")
        sub = row.row()
        sub.alert = key.at_limit
        sub.label(text=f"{key.lens:.1f} mm")


class SurveyPanel:
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Survey"




def step_header(layout, done):
    """A step's header: ticked once the step is done."""
    layout.label(text="", icon="CHECKMARK" if done else "RADIOBUT_OFF")


def plate_done(camera):
    return camera.data.survey.plate is not None


def lidar_done(context):
    coll = context.scene.survey.lidar
    return coll is not None and any(o.type == "MESH" for o in coll.all_objects)


def lineup_done(camera):
    return len(camera.data.survey.keys) >= 2


def missing_steps(context, camera, lineup=False):
    """What a step still needs, naming only what's missing ("" when nothing is)."""
    missing = [text for done, text in ((plate_done(camera), "a plate (1)"),
                                       (lidar_done(context), "the lidar collection set (2)"),
                                       (not lineup or lineup_done(camera),
                                        "2+ lineups not marked Check (3)")) if not done]
    return "Needs " + " and ".join(missing) if missing else ""


class VIEW3D_PT_survey(SurveyPanel, bpy.types.Panel):
    """Survey Solver: the steps from a plate to a solved shot."""
    bl_label = "Survey Solver"

    def draw(self, context):
        layout = self.layout
        camera = operators.survey_camera(context)
        if camera is not None:
            layout.label(text=camera.name, icon="CAMERA_DATA")
            return
        cam = context.scene.camera
        if cam is not None and cam.type == "CAMERA" and cam.data.survey.source is not None:
            layout.label(text=f"Solve camera of {cam.data.survey.source.name}", icon="CAMERA_DATA")
        else:
            layout.label(text="Set a scene camera", icon="ERROR")


class LineupStep(SurveyPanel):
    bl_parent_id = "VIEW3D_PT_survey"

    @classmethod
    def poll(cls, context):
        return operators.survey_camera(context) is not None


class VIEW3D_PT_survey_step_plate(LineupStep, bpy.types.Panel):
    bl_label = "1  Plate"

    def draw_header(self, context):
        step_header(self.layout, plate_done(operators.survey_camera(context)))

    def draw(self, context):
        layout = self.layout
        camera = operators.survey_camera(context)
        survey = camera.data.survey
        layout.operator("survey.load_plate", icon="IMAGE_DATA")
        if survey.plate is None:
            return
        image = survey.plate
        layout.label(text=f"{image.name}  {image.size[0]} x {image.size[1]}")
        layout.prop(image.colorspace_settings, "name", text="Colour Space")
        bg = pick.plate_background(camera)
        if bg is not None:
            row = layout.row(align=True)
            row.prop(bg, "alpha", text="Opacity")
            row.prop(bg, "display_depth", text="")
            row.operator("survey.toggle_plate_depth", text="", icon="ARROW_LEFTRIGHT")
        r = context.scene.render
        if image.size[0] and (r.resolution_x, r.resolution_y) != tuple(image.size):
            layout.label(text="Render resolution differs from the plate", icon="ERROR")


class VIEW3D_PT_survey_step_lidar(LineupStep, bpy.types.Panel):
    bl_label = "2  Lidar & Lens"

    def draw_header(self, context):
        step_header(self.layout, lidar_done(context))

    def draw(self, context):
        layout = self.layout
        survey = operators.survey_camera(context).data.survey
        layout.prop(context.scene.survey, "lidar")
        layout.prop(context.scene.survey, "pin_cube")
        col = layout.column(align=True)
        col.prop(survey, "focal_prior")
        sub = col.row(align=True)
        sub.active = not survey.lock_focal
        sub.prop(survey, "focal_range")
        col.prop(survey, "lock_focal")
        row = col.row()
        row.active = not survey.lock_focal
        row.prop(survey, "fixed_lens")
        if survey.fixed_lens and survey.shared_lens > 0 and not survey.lock_focal:
            row.label(text=f"{survey.shared_lens:.2f} mm")


class VIEW3D_PT_survey_step_lineup(LineupStep, bpy.types.Panel):
    bl_label = "3  Line Up"

    def draw_header(self, context):
        step_header(self.layout, lineup_done(operators.survey_camera(context)))

    def draw(self, context):
        layout = self.layout
        camera = operators.survey_camera(context)
        keys = camera.data.survey.keys
        needs = missing_steps(context, camera)
        if needs:
            layout.label(text=needs, icon="INFO")
            return
        if not keys and context.scene.survey.from_app:
            col = layout.column(align=True)
            for line in operators.FIRST_RUN[1:]:
                col.label(text=line)
        elif not keys:
            layout.label(text="Pin a frame to the lidar and line it up", icon="INFO")
        else:
            layout.label(text=f"{len(keys)} lineup{'s' if len(keys) != 1 else ''}")
            if not lineup_done(camera):
                layout.label(text="The shot needs 2 or more lineups", icon="INFO")


class VIEW3D_PT_survey_pins(SurveyPanel, bpy.types.Panel):
    bl_label = "Pins"
    bl_parent_id = "VIEW3D_PT_survey_step_lineup"

    @classmethod
    def poll(cls, context):
        return operators.survey_camera(context) is not None

    def draw(self, context):
        layout = self.layout
        survey = operators.survey_camera(context).data.survey
        layout.operator("survey.pick", icon="PIVOT_CURSOR", depress=pick.tool == "PINS")

        row = layout.row()
        row.template_list("SURVEY_UL_pins", "", survey, "pins", survey, "active_pin", rows=4)
        side = row.column(align=True)
        side.prop(survey, "pins_this_frame", text="", icon="FILTER")
        side.separator()
        side.operator("survey.remove_pin", text="", icon="REMOVE")
        side.separator()
        side.operator("survey.clear_pins", text="", icon="TRASH")

        if 0 <= survey.active_pin < len(survey.pins):
            col = layout.column(align=True)
            tools.repick_buttons(col.row(align=True), survey.active_pin)
            col.operator("survey.unplace_pin", icon="X")
            note = survey.pins[survey.active_pin].track_note
            if note:                                           # what its last Track did, and why it stopped
                col = layout.column(align=True)
                for n, line in enumerate(note.split("\n")):
                    col.label(text=line, icon="TRACKING" if n == 0 else
                              "ERROR" if ": lost" in line or "too near" in line else "BLANK1")
        row = layout.row(align=True)
        row.operator("survey.track_all", icon="TRACKING")
        row.operator("survey.clear_all_tracks", text="Clear All", icon="TRACKING_CLEAR_FORWARDS")
        layout.prop(survey, "show_overlay")


class VIEW3D_PT_survey_track_settings(SurveyPanel, bpy.types.Panel):
    bl_label = "Track Settings"
    bl_parent_id = "VIEW3D_PT_survey_pins"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        col = self.layout.column()
        col.use_property_split = True
        for name in ("track_patch", "track_match", "track_to"):
            col.prop(context.scene.survey, name)


class VIEW3D_PT_survey_lines(SurveyPanel, bpy.types.Panel):
    bl_label = "Lines"
    bl_parent_id = "VIEW3D_PT_survey_step_lineup"
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context):
        return operators.survey_camera(context) is not None

    def draw(self, context):
        layout = self.layout
        survey = operators.survey_camera(context).data.survey
        row = layout.row(align=True)
        row.prop(survey, "line_axis", expand=True)
        layout.operator("survey.lines", icon="GREASEPENCIL", depress=pick.tool == "LINES")

        row = layout.row()
        row.template_list("SURVEY_UL_lines", "", survey, "lines", survey, "active_line", rows=3)
        side = row.column(align=True)
        side.operator("survey.remove_line", text="", icon="REMOVE")
        side.separator()
        side.operator("survey.clear_lines", text="", icon="TRASH")

        if 0 <= survey.active_line < len(survey.lines):
            col = layout.column(align=True)
            tools.line_buttons(col, survey, survey.active_line, context.scene.frame_current)
            col.operator("survey.unplace_line", icon="X")


class VIEW3D_PT_survey_solve(SurveyPanel, bpy.types.Panel):
    bl_label = "Lineup"
    bl_parent_id = "VIEW3D_PT_survey_step_lineup"

    @classmethod
    def poll(cls, context):
        return operators.survey_camera(context) is not None

    def draw(self, context):
        layout = self.layout
        camera = operators.survey_camera(context)
        survey = camera.data.survey
        frame = context.scene.frame_current
        row = layout.row(align=True)
        row.scale_y = 1.4
        row.operator("survey.solve", text=f"Line Up Frame {frame}", icon="CON_CAMERASOLVER")
        row.prop(survey, "auto_solve", text="", icon="FILE_REFRESH")

        pins, axis, edges = lineup.constraints(survey, frame)
        can, says = lineup.missing(survey, frame)              # what it lacks, by name
        if says:
            col = layout.column(align=True)
            col.label(text=says[0], icon="INFO" if can else "ERROR")
            for line in says[1:]:
                col.label(text=line, icon="BLANK1")
        elif not (axis or edges) and len(pins) < (solve.MIN_PINS if survey.lock_focal else solve.MIN_PINS_FREE):
            layout.label(text=f"{len(pins)} pins: {solve.MIN_PINS if survey.lock_focal else solve.MIN_PINS_FREE}+ spread in depth "
                              f"recommended", icon="INFO")

        _i, key = lineup.key_record(survey, frame)
        col = layout.column(align=True)
        if key is None:
            col.label(text="No lineup on this frame")
        else:
            counted = f"{key.pins} pins" + (f", {key.lines} lines" if key.lines else "")
            col.label(text=f"RMS error: {key.rms:.2f} px  ({counted})")
            if key.left_out:
                warn = col.column(align=True)
                warn.alert = True
                warn.label(text=f"{key.left_out} left out: over {key.left_out_px:.1f} px off", icon="ERROR")
                warn.label(text="Fix or delete them (red in the lists)")
            focal = f"Focal: {key.lens:.2f} mm"
            if key.focal_sigma > 0:
                focal += f"  ±{key.focal_sigma:.2f}"
            col.label(text=focal)
            if key.position_fixed:
                col.label(text="Rotation and focal from lines; position kept", icon="INFO")
                col.label(text="Add 2+ pins to place the camera too")
                row = col.row(align=True)
                row.label(text="Facing the wrong way? Flip:")
                for axis in "XYZ":
                    row.operator("survey.flip_facing", text=axis).axis = axis
            if lineup.held_in_shot(survey, frame):
                col.label(text=f"Under {solve.MIN_PINS} pins: the shot's solve keeps this lineup where it is", icon="INFO")
            if key.focal_held:
                note = col.column(align=True)
                note.label(text="Focal is mostly the Rough Focal: these barely fix it", icon="INFO")
                note.label(text="Spread pins in depth, or draw horizontals on X and Y")
            if key.at_limit:
                warn = col.column(align=True)
                warn.alert = True
                warn.label(text="Focal at the edge of the range", icon="ERROR")
                warn.label(text="Change the Rough Focal or widen the ± Range")
        row = layout.row(align=True)
        row.operator("survey.use_focal", icon="LOCKED")
        row.operator("survey.delete_key", icon="KEY_DEHLT")
        layout.operator("survey.solve_all", icon="CON_CAMERASOLVER")

        if len(survey.keys):
            layout.label(text="Lineups")
            layout.template_list("SURVEY_UL_keys", "", survey, "keys", survey, "active_key", rows=3)


class VIEW3D_PT_survey_step_solve(LineupStep, bpy.types.Panel):
    """The last step, under the lineup's panels: the shot's solve. Solve Shot, the last solve in a line, and what it
    asks for next."""
    bl_label = "4  Solve"

    def draw_header(self, context):
        solved = last_solve.get(operators.survey_camera(context))
        step_header(self.layout, bool(solved) and solved["verdict"] == "done")

    def draw(self, context):
        layout = self.layout
        camera = operators.survey_camera(context)
        if not lineup_done(camera):
            layout.label(text="Line up 2 or more frames first (3)", icon="INFO")
            return
        row = layout.row()
        row.scale_y = 1.4
        row.operator("survey.solve_shot", icon="PLAY")
        if not workspace.app_alive() and last_solve.find_app(context)[0] is None:
            col = layout.column(align=True)                    # it couldn't start the app: say where to set it
            col.label(text="Survey Solver isn't running, and where it is isn't set", icon="ERROR")
            col.operator("preferences.addon_show", text="Set App Folder", icon="PREFERENCES").module = __package__
        solved = last_solve.get(camera)
        if solved:                                             # the last solve, and what it asks for: a line each
            col = layout.column(align=True)
            col.label(text=last_solve.title(solved), icon="CHECKMARK" if solved["verdict"] == "done" else "INFO")
            for step in solved["next_steps"]:
                row = col.row(align=True)
                row.label(text=step["text"].split(":")[0].capitalize(), icon="BLANK1")
                op = row.operator("survey.goto_frame", text=str(step["frame"]), icon="FRAME_NEXT")
                op.frame, op.note = step["frame"], step["text"]


CLASSES = (SURVEY_UL_pins, SURVEY_UL_lines, SURVEY_UL_keys, VIEW3D_PT_survey, VIEW3D_PT_survey_step_plate,
           VIEW3D_PT_survey_step_lidar, VIEW3D_PT_survey_step_lineup, VIEW3D_PT_survey_pins, VIEW3D_PT_survey_track_settings,
           VIEW3D_PT_survey_lines, VIEW3D_PT_survey_solve, VIEW3D_PT_survey_step_solve)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
