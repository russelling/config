"""Finding Blender and the add-on, and loading the add-on's no-bpy modules (docs/designs/solve-split.md, The pieces).
No Qt."""
import glob
import importlib
import os
import re
import shutil
import subprocess
import sys

MINIMUM = (5, 2)           # the engines need Blender 5.2 or later
WINDOWS, MAC = sys.platform == "win32", sys.platform == "darwin"
_VERSION = re.compile(r"Blender (\d+)\.(\d+)")


def _version_key(path):
    m = re.search(r"(\d+)\.(\d+)", path)
    return (int(m[1]), int(m[2])) if m else (0, 0)


def candidates():
    """Blender executables in their usual places, newest first (never blender-launcher.exe: it exits at once)."""
    found = []
    if WINDOWS:
        for root in {os.environ.get("ProgramFiles", r"C:\Program Files"), r"C:\Program Files"}:
            found += glob.glob(os.path.join(root, "Blender Foundation", "Blender *", "blender.exe"))
    elif MAC:
        found += [p for p in ("/Applications/Blender.app/Contents/MacOS/Blender",) if os.path.exists(p)]
    on_path = shutil.which("blender")
    if on_path and "launcher" not in os.path.basename(on_path).lower():
        found.append(on_path)
    return sorted(dict.fromkeys(found), key=_version_key, reverse=True)


def version(blender):
    """(major, minor) from `blender --version`, or None if it doesn't run or says no version."""
    if not blender or "launcher" in os.path.basename(blender).lower():
        return None
    try:
        r = subprocess.run([blender, "--factory-startup", "--version"], capture_output=True, text=True, timeout=60,
                           creationflags=subprocess.CREATE_NO_WINDOW if WINDOWS else 0)
    except (OSError, subprocess.SubprocessError):
        return None
    m = _VERSION.search(r.stdout)
    return (int(m[1]), int(m[2])) if m else None


def check_blender(blender):
    """None if blender is one the engines can use, else why not."""
    if not blender:
        return "Blender not found: set it in Settings"
    if not os.path.isfile(blender):
        return f"Blender not found at {blender}: set it in Settings"
    v = version(blender)
    if v is None:
        return f"{blender} didn't say its version: is it Blender (not blender-launcher)?"
    if v < MINIMUM:
        return f"Blender {v[0]}.{v[1]} at {blender}: {MINIMUM[0]}.{MINIMUM[1]} or later is needed"
    return None


def beside_app():
    """The survey_solver folder beside the app (the repo, or a release tools/deploy.py made), or None."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "survey_solver")
    return path if os.path.isfile(os.path.join(path, "solve_track", "workspace.py")) else None


def default_addon(ver):
    """The survey_solver folder in Blender's user add-ons for version (major, minor), real path followed (a junction or
    symlink to the repo), else the installed extension (from any extension repository: user_default, or a facility's
    shared one), or None if neither is there."""
    v = f"{ver[0]}.{ver[1]}"
    if WINDOWS:
        base = os.path.join(os.environ.get("APPDATA", ""), "Blender Foundation", "Blender", v)
    elif MAC:
        base = os.path.expanduser(f"~/Library/Application Support/Blender/{v}")
    else:
        base = os.path.expanduser(f"~/.config/blender/{v}")
    extensions = sorted(glob.glob(os.path.join(base, "extensions", "*", "survey_solver")))
    for path in [os.path.join(base, "scripts", "addons", "survey_solver")] + extensions:
        if os.path.isfile(os.path.join(path, "__init__.py")):
            return os.path.realpath(path)
    return None


def load_addon(folder):
    """(workspace, jobs): the add-on's no-bpy modules, imported from folder (the survey_solver folder): one copy of the
    paths, names and process handling. Raises ValueError with the reason."""
    folder = os.path.realpath(folder or "")
    if not os.path.isfile(os.path.join(folder, "solve_track", "workspace.py")):
        raise ValueError(f"no Survey Solver add-on at {folder}: set its folder in Settings")
    if os.path.basename(folder) != "survey_solver":
        raise ValueError(f"the add-on folder must be named survey_solver ({folder})")
    parent = os.path.dirname(folder)
    loaded = sys.modules.get("survey_solver")
    if loaded is not None and os.path.dirname(os.path.realpath(loaded.__file__)) != folder:
        raise ValueError(f"another Survey Solver add-on is loaded ({loaded.__file__}): restart the app")
    if parent not in sys.path:
        sys.path.insert(0, parent)
    return (importlib.import_module("survey_solver.solve_track.workspace"),
            importlib.import_module("survey_solver.solve_track.jobs"))


def engine_script(folder, name):
    return os.path.join(os.path.realpath(folder), "engines", f"{name}.py")


def open_in_blender(blender, blend):
    """The user's Blender on blend, with their preferences (the add-on enabled there), not waited for."""
    kwargs = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS \
        else {"start_new_session": True}
    subprocess.Popen([blender, blend], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True, **kwargs)
