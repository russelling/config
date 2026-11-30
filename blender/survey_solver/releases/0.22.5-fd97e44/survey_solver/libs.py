"""survey_core, Solve Track's native library: where it is installed, loading it, and building it with cargo.

Installed as an extension, the add-on carries survey_core as a wheel, which Blender installs on Python's path. A
release deployed to a share (tools/deploy.py) has it beside the add-on, in survey_solver_libs/<version>/. In
development (the add-on a symlink to the repo) Build Libraries puts it in Blender's user scripts folder, one subfolder
per version (survey_solver_libs/<version>/), never in the add-on folder. A new version goes in a new folder and needs
a Blender restart, so a loaded library is never overwritten (Windows locks it).
"""
import importlib.util
import os
import shutil
import sys

import bpy

from .solve_track import jobs, workspace

MINIMUM = (0, 4, 0)        # survey_core this add-on needs: this major.minor, at least this patch (camera_system)

core = None                # the loaded module, or None
reason = ""                # why it isn't loaded


def _root():
    """The folder holding the add-on (the repo, or a deployed release), links followed."""
    return os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


def folder():
    """Where Build Libraries installs: Blender's user scripts."""
    return bpy.utils.user_resource("SCRIPTS", path=workspace.CORE_FOLDER, create=True)


def source():
    """The survey_core crate beside the add-on: the repo's, when the add-on is the development symlink."""
    return os.path.join(_root(), "survey_core")


def _version(name):
    try:
        return tuple(int(x) for x in name.split("."))
    except ValueError:
        return None


def installed():
    """[(version tuple, path)] of the installed versions this add-on can use (MINIMUM's major.minor, at least
    MINIMUM): those beside the add-on (a deployed release's own) first, then Build Libraries', each newest first."""
    found = []
    for root in (os.path.join(_root(), workspace.CORE_FOLDER), folder()):
        here = []
        for name in os.listdir(root) if os.path.isdir(root) else ():
            v = _version(name)
            if (v and v[:2] == MINIMUM[:2] and v >= MINIMUM
                    and os.path.exists(os.path.join(root, name, workspace.CORE_INSTALLED.get(sys.platform, "")))):
                here.append((v, os.path.join(root, name)))
        found += sorted(here, reverse=True)
    return found


def load():
    """Import survey_core: from SURVEY_CORE_PATH if set, else the extension's wheel, else the first of installed().
    Called once, on register. The engines put the add-on's parent on Python's path, which in the repo holds the
    crate's survey_core/ folder: importable as an empty namespace package (a spec with no origin), not the wheel."""
    global core, reason
    if core is not None:
        return core
    need = ".".join(map(str, MINIMUM))
    override = os.environ.get("SURVEY_CORE_PATH")             # development and tests: a folder with the built library
    if override:
        path, source = override, f"SURVEY_CORE_PATH ({override})"
    elif getattr(importlib.util.find_spec("survey_core"), "origin", None):    # a module, not the repo's crate folder
        path, source = None, "the extension's wheel"
    elif versions := installed():
        path, source = versions[0][1], f"{versions[0][1]}"
    else:
        reason = (f"survey_core {need} or later is not installed: reinstall the extension, or (development) "
                  "Preferences > Add-ons > Survey Solver > Build Libraries")
        return None
    if path and path not in sys.path:
        sys.path.insert(0, path)
    try:
        import survey_core
    except ImportError as e:
        reason = f"survey_core did not load from {source}: {e}"
        return None
    have = _version(getattr(survey_core, "__version__", ""))
    if have is None or have[:2] != MINIMUM[:2] or have < MINIMUM:
        reason = (f"{source} holds survey_core {getattr(survey_core, '__version__', '?')}; {need} or later "
                  f"({MINIMUM[0]}.{MINIMUM[1]}.x) is needed")
        return None
    core = survey_core
    reason = ""
    return core


def crate_version():
    """The version in the crate's Cargo.toml."""
    try:
        with open(os.path.join(source(), "Cargo.toml")) as f:
            for line in f:
                if line.startswith("version"):
                    return line.split('"')[1]
    except (OSError, IndexError):
        pass
    return None


def build(cargo, log_path):
    """A jobs.Sequence that builds survey_core with cargo and installs it as a new version folder (restart Blender to
    use it). The crate must be beside the add-on (the repo)."""
    crate, version = source(), crate_version()
    if version is None:
        raise RuntimeError(f"survey_core's source is not at {crate}")
    built = os.path.join(crate, "target", "release", workspace.CORE_BUILT[sys.platform])

    def install(task):
        dest = os.path.join(folder(), version)
        os.makedirs(dest, exist_ok=True)
        target = os.path.join(dest, workspace.CORE_INSTALLED[sys.platform])
        tmp = target + ".new"
        shutil.copyfile(built, tmp)
        os.replace(tmp, target)
        return dest

    return jobs.Sequence([
        jobs.Job([cargo, "build", "--release", "--locked"], crate, log_path, label="cargo build"),
        jobs.Task(install, label="Install"),
    ], label="Build Libraries")
