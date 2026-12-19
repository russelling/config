"""Render Setup's operators (needs bpy; design *Files* 9 and *UI*).

The dialog (`render.render_setup`) is a popup (`invoke_popup`), with Close at the top
(`template_popup_confirm`, which runs `render.rs_close` and closes the popup). Blender calls the dialog's
`cancel` whenever the popup closes without running `execute`: Close, Esc, or clicking outside it. `cancel` runs
Apply, so every way of closing leaves the scene set up; if Apply cannot run, it reports why and the popup closes
anyway. `execute` (Python, `EXEC_DEFAULT`) applies too.
"""
from pathlib import Path

import bpy

from . import apply, config, deadline, engines, farm_paths, frame_files, pass_list, paths, plan, presets, ui
from .props import RENDER_MODES

ERRORS = (apply.ApplyError, config.ConfigError, paths.PathError, plan.PlanError)


def _facility():
    return config.load(apply.data_dir() / "facility.json")


def run_apply(op, scene):
    """Apply; report the result or why it could not run. Returns True if Render Setup is applied."""
    try:
        report = apply.run(scene)
    except ERRORS as e:
        op.report({"ERROR"}, f"Render Setup not applied: {e}")
        return False
    op.report({"INFO"}, f"Render Setup applied: {', '.join(report.rendered)}")
    for note in report.notes:
        op.report({"WARNING"}, note)
    return True


def open_setup(scene):
    """What opening the dialog does: read the data folder (ui.refresh) and, on first open (no preset loaded),
    choose the engine: V-Ray if its add-on is enabled, else Cycles. No view layer is changed."""
    ui.refresh(scene)
    if not apply.get_engine(scene):
        apply.set_engine(scene, "VRAY" if engines.get("VRAY").available() else "CYCLES")


class RENDER_OT_render_setup(bpy.types.Operator):
    """Set up this shot's render layers, utility layers, quality and EXR outputs"""
    bl_idname = "render.render_setup"
    bl_label = "Render Setup"
    bl_options = {"REGISTER", "UNDO"}

    def invoke(self, context, event):
        open_setup(context.scene)
        return context.window_manager.invoke_popup(self, width=720)

    def draw(self, context):
        ui.draw_setup(self.layout, context)

    def execute(self, context):
        run_apply(self, context.scene)
        return {"FINISHED"}

    def cancel(self, context):
        """The popup closed (Close, Esc, click outside): apply, unless a render is running."""
        if bpy.app.is_job_running("RENDER"):
            self.report({"WARNING"}, "Render Setup not applied: a render is running")
            return
        try:
            if run_apply(self, context.scene):
                bpy.ops.ed.undo_push(message="Render Setup")
        except Exception as e:  # noqa: BLE001 -- a closing dialog must never fail: report and close
            self.report({"ERROR"}, f"Render Setup not applied: {type(e).__name__}: {e}")


class RENDER_OT_rs_close(bpy.types.Operator):
    """Close Render Setup; the dialog applies the setup as it closes"""
    bl_idname = "render.rs_close"
    bl_label = "Close"
    bl_options = {"INTERNAL"}

    def execute(self, context):
        return {"FINISHED"}


class RENDER_OT_rs_load_preset(bpy.types.Operator):
    """Load this preset: its engine, the view layers it renders, its utility layers and quality"""
    bl_idname = "render.rs_load_preset"
    bl_label = "Load Render Setup Preset"
    bl_options = {"REGISTER", "UNDO"}

    engine: bpy.props.StringProperty()
    user: bpy.props.StringProperty()
    name: bpy.props.StringProperty()

    def execute(self, context):
        scene = context.scene
        try:
            tree = presets.tree(apply.data_dir())[0]
        except apply.ApplyError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        preset = next((p for p in tree.get(self.engine, {}).get(self.user, []) if p.name == self.name), None)
        if preset is None:
            self.report({"ERROR"}, f"Preset {self.engine} › {self.user} › {self.name} not found")
            return {"CANCELLED"}
        missing, off = apply.load_preset(scene, preset)
        rs = scene.render_setup
        rs.preset_user, rs.preset_name = preset.user, preset.name
        ui.CACHE["switched_off"] = off
        if off:
            self.report({"INFO"}, f"{preset.name} switched off view layers {', '.join(off)}")
        if missing:
            self.report({"WARNING"}, f"{preset.name} expects view layers {', '.join(missing)}, not in this scene")
        return {"FINISHED"}


class RENDER_OT_rs_toggle_utility(bpy.types.Operator):
    """Tick or untick this utility layer: written for every render layer, in its _UTIL file"""
    bl_idname = "render.rs_toggle_utility"
    bl_label = "Toggle Utility Layer"
    bl_options = {"REGISTER", "UNDO"}

    pass_id: bpy.props.StringProperty()

    def execute(self, context):
        scene = context.scene
        try:
            facility = _facility()
        except (apply.ApplyError, config.ConfigError) as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        ticked = list(plan.utility_passes(facility, apply.get_engine(scene), apply.get_utility(scene)))
        if self.pass_id in ticked:
            ticked.remove(self.pass_id)
        else:
            ticked.append(self.pass_id)
        apply.set_utility(scene, plan.utility_passes(facility, apply.get_engine(scene), ticked))
        return {"FINISHED"}


class RENDER_OT_rs_save_preset(bpy.types.Operator):
    """Save the render layers, utility layers and quality as your own preset"""
    bl_idname = "render.rs_save_preset"
    bl_label = "Save as My Preset"

    def execute(self, context):
        scene = context.scene
        rs = scene.render_setup
        engine = apply.get_engine(scene)
        try:
            data = apply.data_dir()
            utility = plan.utility_passes(_facility(), engine, apply.get_utility(scene))
            path = presets.save(data, engine, presets.current_user(), rs.save_name, apply.get_layers(scene),
                                utility, apply.get_quality(scene), rs.overwrite)
        except presets.PresetExists:
            self.report({"WARNING"}, f"Preset '{rs.save_name}' exists: tick Overwrite to replace it")
            return {"CANCELLED"}
        except (presets.PresetError, apply.ApplyError, config.ConfigError) as e:
            self.report({"ERROR"}, f"Preset not saved: {e}")
            return {"CANCELLED"}
        saved = presets.load(path)
        rs.preset_user, rs.preset_name = saved.user, saved.name
        rs.overwrite = rs.show_save = False
        ui.refresh(scene)
        self.report({"INFO"}, f"Preset saved: {path}")
        return {"FINISHED"}


class RENDER_OT_rs_select(bpy.types.Operator):
    """Select the objects that are not V-Ray native (Blender lights, objects with non-V-Ray materials)"""
    bl_idname = "render.rs_select"
    bl_label = "Select Non-V-Ray Objects"

    def execute(self, context):
        scene = context.scene
        try:
            issues = engines.get(apply.get_engine(scene) or "CYCLES").check(scene)
        except engines.EngineError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        names = {n for i in issues for n in i.objects}
        chosen = [o for o in context.view_layer.objects
                  if o.name in names or any(s.material is not None and s.material.name in names
                                            for s in o.material_slots)]
        for obj in context.view_layer.objects:
            obj.select_set(obj in chosen)
        self.report({"INFO"}, f"Selected {len(chosen)} object(s)")
        return {"FINISHED"}


class RENDER_OT_rs_output_folder(bpy.types.Operator):
    """Choose the folder for the render layers' folders, instead of the default one, from the file's location"""
    bl_idname = "render.rs_output_folder"
    bl_label = "Choose Output Folder"
    bl_options = {"REGISTER", "UNDO"}

    directory: bpy.props.StringProperty(subtype="DIR_PATH")
    filter_folder: bpy.props.BoolProperty(default=True, options={"HIDDEN"})
    relative_path: bpy.props.BoolProperty(name="Relative Path", default=True,
                                          description="Store the folder relative to the .blend")

    def invoke(self, context, event):
        folder = ui.output_folder(context.scene)
        if folder:
            self.directory = folder
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        folder = self.directory
        if self.relative_path and bpy.data.filepath:
            try:
                folder = bpy.path.relpath(folder)
            except ValueError:      # another drive on Windows: keep it absolute
                pass
        apply.set_output_dir(context.scene, folder)
        self.report({"INFO"}, f"Render Setup output folder: {folder}")
        return {"FINISHED"}


class RENDER_OT_rs_render(bpy.types.Operator):
    """Apply Render Setup, then render with Blender's own render operator"""
    bl_idname = "render.rs_render"
    bl_label = "Render"
    bl_options = {"REGISTER", "UNDO"}

    mode: bpy.props.EnumProperty(items=RENDER_MODES)
    frame: bpy.props.IntProperty()

    def execute(self, context):
        scene = context.scene
        if not run_apply(self, scene):
            return {"CANCELLED"}
        animation = self.mode == "SEQUENCE"
        if not animation:
            scene.frame_set(self.frame)
        # Blender's own operator, never V-Ray's menu one (design *UI*); a window is needed for INVOKE_DEFAULT.
        if bpy.app.background:
            bpy.ops.render.render(animation=animation, write_still=False)
        else:
            bpy.ops.render.render("INVOKE_DEFAULT", animation=animation)
        return {"FINISHED"}


class RENDER_OT_rs_passes(bpy.types.Operator):
    """Apply Render Setup, then list every pass it will write, your own included"""
    bl_idname = "render.rs_passes"
    bl_label = "Show Passes"
    bl_options = {"INTERNAL"}

    def _apply(self, scene):
        """Apply and read the list from the outputs it made. False if Apply could not run."""
        if bpy.app.is_job_running("RENDER"):
            self.report({"WARNING"}, "A render is running: try again when it has finished")
            return False
        try:
            self.notes = apply.run(scene).notes
        except ERRORS as e:
            self.report({"ERROR"}, f"Render Setup not applied: {e}")
            return False
        self.groups = pass_list.groups(apply.file_outputs(scene), engines.NODE_PREFIX)
        return True

    def invoke(self, context, event):
        if not self._apply(context.scene):
            return {"CANCELLED"}
        bpy.ops.ed.undo_push(message="Render Setup")
        return context.window_manager.invoke_popup(self, width=ui.PASSES_WIDTH)

    def draw(self, context):
        ui.draw_passes(self.layout, self.groups, self.notes)

    def execute(self, context):
        """From Python, without the popup: the list as reports."""
        if not self._apply(context.scene):
            return {"CANCELLED"}
        for names, files in self.groups:
            for kind, found in files.items():
                self.report({"INFO"}, f"{', '.join(names)}, {ui.FILE_TITLES[kind]}: {', '.join(found)}")
        return {"FINISHED"}


_GROUPS = []        # the farm's groups, asked of Deadline when the farm dialog opens (kept: Blender needs the strings)


def _farm_groups(command=None):
    if not _GROUPS:
        _GROUPS.extend(deadline.groups(command or deadline.find_command()))
    return _GROUPS


def _group_items(self, context):
    try:
        return [(g, g, "") for g in _farm_groups()]
    except deadline.FarmError:
        return [("none", "none", "")]


def _sent_popup(context, lines):
    """Say that the job went, in a popup the artist cannot miss."""
    def draw(popup, _context):
        for line in lines:
            popup.layout.label(text=line)
    context.window_manager.popup_menu(draw, title="Sent to the farm", icon="CHECKMARK")


class RENDER_OT_rs_farm(bpy.types.Operator):
    """Send this render to the Deadline farm: choose the group, then Render Setup is applied, the file is saved \
and the job is sent"""
    bl_idname = "render.rs_farm"
    bl_label = "Send to Farm"
    bl_options = {"REGISTER"}

    mode: bpy.props.EnumProperty(items=RENDER_MODES)
    frame: bpy.props.IntProperty()
    group: bpy.props.EnumProperty(name="Group", items=_group_items, options={"SKIP_SAVE"},
                                  description="The farm group that renders the job")
    machines: bpy.props.IntProperty(name="Machines at once", min=0, options={"SKIP_SAVE"},
                                    description="How many machines may render this job at once; 0: no limit")
    chunk: bpy.props.IntProperty(name="Frames per task", min=1, default=1, options={"SKIP_SAVE"})
    priority: bpy.props.IntProperty(name="Priority", min=0, max=100, default=50, options={"SKIP_SAVE"})
    relative: bpy.props.BoolProperty(name="Make paths relative", default=True, options={"SKIP_SAVE"},
                                     description="Textures and other files on the shared drive that the file "
                                                 "names by a full path: change them to paths relative to the "
                                                 "file, which the farm can follow")

    def _paths(self):
        """The path check: (fix, lost) of `farm_paths.scan`; False if the .blend is not on the shared drive; None
        without shared folders in facility.json (no check)."""
        shared = _facility().shared
        return (farm_paths.scan(bpy.data, bpy.data.filepath, shared) or False) if shared else None

    def _frames(self, scene):
        first, last = (scene.frame_start, scene.frame_end) if self.mode == "SEQUENCE" else (self.frame,) * 2
        return first, deadline.frame_list(first, last)

    def _settings(self, scene, command):
        """The facility's farm settings with this dialog's choices over them. A choice not made (a call from
        Python without the dialog) is the facility's; the group is then the one last used in this file, if the
        farm still has it, else the facility's, else the farm's first."""
        farm = _facility().farm
        engine = apply.get_engine(scene)
        mine = dict(farm[engine])
        names = _farm_groups(command)
        chosen = [self.group] if self.properties.is_property_set("group") else []
        mine["group"] = next((g for g in chosen + [scene.render_setup.farm_group, mine["group"]] if g in names),
                             names[0])
        for key in ("machines", "chunk"):
            if self.properties.is_property_set(key):
                mine[key] = getattr(self, key)
        priority = self.priority if self.properties.is_property_set("priority") else farm["priority"]
        return dict(farm, priority=priority, **{engine: mine}), engine

    def invoke(self, context, event):
        scene = context.scene
        try:
            self._frames(scene)
            _GROUPS.clear()                             # ask the farm again each time the dialog opens
            farm, engine = self._settings(scene, deadline.find_command())
        except (deadline.FarmError, *ERRORS) as e:
            self.report({"ERROR"}, f"Not sent to the farm: {e}")
            return {"CANCELLED"}
        self.group, self.priority = farm[engine]["group"], farm["priority"]
        self.machines, self.chunk = farm[engine]["machines"], farm[engine]["chunk"]
        found = self._paths()
        self.found = found and (len(found[0]), found[1])        # for draw: counts and strings, no data blocks
        return context.window_manager.invoke_props_dialog(self, title="Send to farm", confirm_text="Send to farm",
                                                          width=380)

    def draw(self, context):
        scene = context.scene
        col = self.layout.column()
        col.use_property_split = True
        col.label(text=f"{Path(bpy.data.filepath).stem}, frames {self._frames(scene)[1]}"
                       f"{ui.resolution_text(scene)}")
        for name in ("group", "machines", "chunk", "priority"):
            col.prop(self, name)
        ui.draw_farm_paths(self.layout.column(), self, getattr(self, "found", None))
        self.layout.label(text="Sending applies Render Setup and saves the file.")

    def execute(self, context):
        scene = context.scene
        try:
            command = deadline.find_command()          # before anything is changed or saved
            first, frames = self._frames(scene)
            farm, engine = self._settings(scene, command)
        except (deadline.FarmError, *ERRORS) as e:
            self.report({"ERROR"}, f"Not sent to the farm: {e}")
            return {"CANCELLED"}
        if not run_apply(self, scene):
            return {"CANCELLED"}
        scene.render_setup.farm_group = farm[engine]["group"]
        found = self._paths()
        if self.relative and found and found[0]:
            self.report({"INFO"}, f"Made {farm_paths.make_relative(found[0])} full paths relative")
        bpy.ops.wm.save_mainfile()                      # the farm renders the file on disk
        folders = list(dict.fromkeys(str(p.parent) for p in frame_files.frame_outputs(scene, first, apply.FILE_KINDS)))
        name = Path(bpy.data.filepath).stem
        try:
            job_id = deadline.submit(command, deadline.job_info(farm, engine, name, frames, folders),
                                     deadline.plugin_info(bpy.data.filepath))
        except deadline.FarmError as e:
            self.report({"ERROR"}, f"Not sent to the farm: {e}")
            return {"CANCELLED"}
        self.report({"INFO"}, f"Sent to the farm: {name}, frames {frames}, group {farm[engine]['group']}, job {job_id}")
        if not bpy.app.background:
            _sent_popup(context, [name, f"Frames {frames}, group {farm[engine]['group']}", f"Job {job_id}"])
        return {"FINISHED"}


CLASSES = (RENDER_OT_render_setup, RENDER_OT_rs_close, RENDER_OT_rs_load_preset, RENDER_OT_rs_toggle_utility,
           RENDER_OT_rs_save_preset, RENDER_OT_rs_select, RENDER_OT_rs_output_folder, RENDER_OT_rs_render,
           RENDER_OT_rs_passes, RENDER_OT_rs_farm)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
