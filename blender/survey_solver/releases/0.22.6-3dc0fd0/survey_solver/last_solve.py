"""The shot's solve, from the lineup file (docs/designs/solve-split.md, The add-on): Solve Shot, which saves the file
and asks the app to solve it; and the last solve, for the panel: read from the newest
finished run's report beside the file (workspace.last_solve), kept, and read again only when the reports folder
changes. The folder is looked at no more than once every CHECK_EVERY seconds: the panel draws many times a second
and the shot is often on a network drive."""
import os
import re
import subprocess
import sys
import time

import bpy
from bpy.props import IntProperty, StringProperty
from bpy.types import Operator

from .solve_track import workspace

CHECK_EVERY = 5.0
_kept = {"key": None, "at": 0.0, "stamp": None, "solve": None}


def get(camera):
    """workspace.last_solve for camera in the open file, or None (unsaved, or never solved)."""
    blend = bpy.data.filepath
    if not blend or camera is None:
        return None
    key, now = (blend, camera.name), time.monotonic()
    if key == _kept["key"] and now - _kept["at"] < CHECK_EVERY:
        return _kept["solve"]
    folder = workspace.Workspace(blend, camera.name).path(workspace.REPORTS)
    try:
        stamp = os.stat(folder).st_mtime_ns
    except OSError:
        stamp = None
    if key != _kept["key"] or stamp != _kept["stamp"]:
        _kept["solve"] = workspace.last_solve(folder) if stamp is not None else None
    _kept.update(key=key, at=now, stamp=stamp)
    return _kept["solve"]


def title(solve):
    """"Last solve v037, 23:52: done"."""
    version = re.search(r"_solve_(v\d+)\.blend$", solve["solve_file"])
    when = time.strftime("%H:%M", time.localtime(solve["started"])) if solve.get("started") else ""
    return (f"Last solve{' ' + version[1] if version else ''}{', ' + when if when else ''}: "
            + VERDICT.get(solve["verdict"], solve["verdict"] or "?")
            + (f", {solve['flags']} frames flagged" if solve["flags"] else ""))


VERDICT = {"done": "done", "look": "have a look", "next": "it asks for more", "failed": "failed"}


class SURVEY_OT_goto_frame(Operator):
    """Go to the frame"""
    bl_idname = "survey.goto_frame"
    bl_label = "Go To Frame"
    bl_options = {"INTERNAL"}

    frame: IntProperty()
    note: StringProperty()

    @classmethod
    def description(cls, context, properties):
        return properties.note or f"Go to frame {properties.frame}"

    def execute(self, context):
        context.scene.frame_set(self.frame)
        return {"FINISHED"}


def app_in(root):
    """(command, folder) that starts the app in root (the folder holding app/ and its .venv), or None if it isn't
    there."""
    python = next((p for p in (os.path.join(root, ".venv", "Scripts", "python.exe"),
                               os.path.join(root, ".venv", "bin", "python")) if os.path.exists(p)), None)
    if python is None or not os.path.exists(os.path.join(root, "app", "__main__.py")):
        return None
    return [python, "-m", "app"], root


def beside():
    """The app beside the add-on, as in the repository (the add-on a link to its survey_solver/) and in a release
    tools/deploy.py made, or None."""
    return app_in(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))


def find_app(context=None):
    """((command, folder), "") to start the app, or (None, why not). Where it is: the add-on's App Folder
    preference; else beside the add-on (its own release's, so a new release starts its own app); else as it was last
    started on this machine (workspace.app_command)."""
    from . import prefs
    set_ = prefs.get(context)
    folder = bpy.path.abspath(set_.app_folder).rstrip("/\\") if set_ is not None and set_.app_folder else ""
    if folder:
        found = app_in(folder)
        return found, "" if found else f"No app/ with a .venv in {folder}"
    found = beside() or workspace.app_command()
    return found, "" if found else "Not found: set the folder Survey Solver is in"


def start_app(blend, context=None):
    """Start the app on blend (find_app). False if it isn't found."""
    found, _why = find_app(context)
    if found is None:
        return False
    command, root = found
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}   # Blender's Python is not the app's
    detached = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
                if sys.platform == "win32" else {"start_new_session": True})
    subprocess.Popen(command + [blend], cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, **detached)
    return True


class SURVEY_OT_solve_shot(Operator):
    """Solve the whole shot: save this lineup file and have Survey Solver (the app) solve it. Its window comes up
    and shows the run; when it's done the solve file opens in Blender. The app is started if it isn't running"""
    bl_idname = "survey.solve_shot"
    bl_label = "Solve Shot"

    @classmethod
    def poll(cls, context):
        camera = context.scene.camera
        return camera is not None and camera.type == "CAMERA" and len(camera.data.survey.keys) >= 2

    def execute(self, context):
        if not bpy.data.filepath:
            self.report({"WARNING"}, "Save the lineup file first: the solve is written beside it")
            return {"CANCELLED"}
        if bpy.ops.wm.save_mainfile() != {"FINISHED"}:
            self.report({"WARNING"}, "The lineup file wasn't saved: not solved")
            return {"CANCELLED"}
        running = workspace.app_alive()
        workspace.request_solve(bpy.data.filepath, context.scene.name, context.scene.camera.name)
        if not running and not start_app(bpy.data.filepath, context):
            self.report({"WARNING"}, "Saved. Survey Solver isn't running and Blender doesn't know where it is: set "
                                     "App Folder in the add-on's preferences, or start it yourself and Solve Shot again")
            return {"CANCELLED"}
        self.report({"INFO"}, "Saved and sent to Survey Solver" if running else "Saved; starting Survey Solver")
        return {"FINISHED"}


CLASSES = (SURVEY_OT_goto_frame, SURVEY_OT_solve_shot)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
