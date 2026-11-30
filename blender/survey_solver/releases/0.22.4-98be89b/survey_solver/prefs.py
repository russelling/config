"""Preferences > Add-ons > Survey Solver: survey_core, and cargo to build it."""
import os
import shutil
import subprocess
import tempfile

import bpy
from bpy.props import StringProperty
from bpy.types import AddonPreferences, Operator

from . import libs
from .solve_track import jobs

TOOLS = (("cargo_path", "cargo", ["--version"]),)

_checks = {}               # property -> first line of its check, or the error
_build = None              # the running Build Libraries sequence


def get(context=None):
    """The add-on's preferences, or None when it isn't enabled as an add-on (registered by a script)."""
    addon = (context or bpy.context).preferences.addons.get(__package__)
    return addon.preferences if addon is not None else None


# Where installers put these tools, searched after PATH: a Blender started from the Dock or Start menu doesn't get the
# shell's PATH (so it misses ~/.cargo/bin and Homebrew).
SEARCH = [os.path.join(os.path.expanduser("~"), ".cargo", "bin"), "/opt/homebrew/bin", "/usr/local/bin"]


def executable(prefs, prop):
    """The path set, or the command found on PATH or in SEARCH, or ""."""
    value = bpy.path.abspath(getattr(prefs, prop)) if prefs is not None and getattr(prefs, prop) else ""
    if value:
        return value
    name = dict((p, n) for p, n, _a in TOOLS)[prop]
    names = {name, name.lower()}
    for n in names:
        found = shutil.which(n) or shutil.which(n, path=os.pathsep.join(SEARCH))
        if found:
            return found
    return ""


def _check(exe, args):
    """First line a tool prints, run in a throwaway folder."""
    with tempfile.TemporaryDirectory() as d:
        out = subprocess.run([exe, *args], cwd=d, capture_output=True, text=True, timeout=30)
    text = (out.stdout or out.stderr).strip().splitlines()
    return text[0] if text else f"exit code {out.returncode}"


class SURVEY_OT_check_tool(Operator):
    """Run the tool to check it works, and show what it says"""
    bl_idname = "survey.check_tool"
    bl_label = "Check"

    prop: StringProperty()

    def execute(self, context):
        exe = executable(get(context), self.prop)
        if not exe:
            self.report({"ERROR"}, "No path set, and not found on PATH or in " + ", ".join(SEARCH))
            return {"CANCELLED"}
        args = dict((p, a) for p, _n, a in TOOLS)[self.prop]
        try:
            _checks[self.prop] = _check(exe, args)
        except (OSError, subprocess.SubprocessError) as e:
            _checks[self.prop] = f"failed: {e}"
            self.report({"ERROR"}, _checks[self.prop])
            return {"CANCELLED"}
        self.report({"INFO"}, _checks[self.prop])
        return {"FINISHED"}


class SURVEY_OT_build_libraries(Operator):
    """Build survey_core with cargo from the source beside the add-on and install it (restart Blender to use it)"""
    bl_idname = "survey.build_libraries"
    bl_label = "Build Libraries"

    def invoke(self, context, _event):
        global _build
        cargo = executable(get(context), "cargo_path")
        if not cargo:
            self.report({"ERROR"}, "cargo not found on PATH or in " + ", ".join(SEARCH)
                        + ": set its path above, or install Rust from rustup.rs")
            return {"CANCELLED"}
        log = os.path.join(libs.folder(), "build.log")
        try:
            _build = libs.build(cargo, log)
        except RuntimeError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        self._timer = context.window_manager.event_timer_add(0.5, window=context.window)
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        if event.type != "TIMER":
            return {"PASS_THROUGH"}
        p = _build.poll()
        for area in context.screen.areas:
            area.tag_redraw()
        if p.state == jobs.RUNNING:
            return {"PASS_THROUGH"}
        context.window_manager.event_timer_remove(self._timer)
        if p.state == jobs.OK:
            self.report({"INFO"}, "survey_core installed: restart Blender to use it")
            return {"FINISHED"}
        self.report({"ERROR"}, f"Build failed: {p.message}; see {os.path.join(libs.folder(), 'build.log')}")
        return {"CANCELLED"}


class SurveyPreferences(AddonPreferences):
    bl_idname = __package__

    cargo_path: StringProperty(name="cargo", subtype="FILE_PATH",
                               description="Rust's cargo, for Build Libraries (empty: found on PATH or in "
                                           "~/.cargo/bin)")

    app_folder: StringProperty(name="App Folder", subtype="DIR_PATH",
                               description="Where Survey Solver (the app) is, for Solve Shot to start it: the folder "
                                           "holding app/ and its .venv. Empty: beside the add-on, or as it was "
                                           "last started on this machine")

    def draw(self, context):
        layout = self.layout
        box = layout.box()
        box.label(text="Survey Solver, the app (Solve Shot starts it)")
        box.prop(self, "app_folder")
        from . import last_solve
        found, why = last_solve.find_app(context)
        box.label(text=f"Starts {found[0][0]}" if found else why, icon="CHECKMARK" if found else "ERROR")
        box = layout.box()
        box.label(text="survey_core")
        if libs.core is not None:
            box.label(text=f"Loaded: version {libs.core.__version__}", icon="CHECKMARK")
        else:
            box.label(text=libs.reason or "Not loaded", icon="ERROR")
        self._tool_row(box, "cargo_path")
        row = box.row()
        row.enabled = _build is None or _build.progress.state != jobs.RUNNING
        row.operator("survey.build_libraries", icon="TOOL_SETTINGS")
        if _build is not None:
            box.label(text=_build.progress.message or _build.progress.state)

    def _tool_row(self, layout, prop):
        row = layout.row(align=True)
        row.prop(self, prop)
        row.operator("survey.check_tool", text="Check").prop = prop
        if prop in _checks:
            layout.label(text=_checks[prop])


CLASSES = (SURVEY_OT_check_tool, SURVEY_OT_build_libraries, SurveyPreferences)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
