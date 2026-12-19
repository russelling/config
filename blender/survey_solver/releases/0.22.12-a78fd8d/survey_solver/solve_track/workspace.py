"""The workspace beside the .blend: names, the lock and the run files (no bpy).

Every folder, file and scene-object name the solve uses is a template here, and only here, so the naming can change
in one place.
"""
import json
import os
import re
import secrets
import time

CONTRACT = 1               # the app and the engines' files (docs/designs/solve-split.md): bumped when they change

# Folders
WORKSPACE = "{label}_solvetrack"   # label: shot_label(blend, camera)
# Run files, in reports/
REPORTS = "reports"
REPORT = "{run}.json"
RUN_LOG = "{run}.log"        # beside the report: what the run did, section by section, with timings
LOCK = "run.lock"
# The app and the solve engine (docs/designs/solve-split.md, The contract)
PROGRESS = "{run}.progress.jsonl"
ENGINE = "{run}.engine.json"
HEARTBEAT = "{run}.heartbeat"
CANCEL = "{run}.cancel"
STDOUT = "{run}.stdout"
HEARTBEAT_S = 5            # the engine touches its heartbeat this often
ALIVE_S = 30               # a run is alive while its heartbeat is younger than this
LOST_S = 60                # older than this (or none, this long after the lock), with no report: lost
# The words the solve engine and the app share, in progress lines and the report: one copy of each
STAGES = ("Track", "Adjust", "Refine", "Patch", "Review", "Write")
FRAME_STATES = ("tracked", "adjusted", "refined", "patched", "flagged", "bad")   # a frame's state, in the order it takes them
FLAG_PX = 2.0              # a frame's error over this is flagged (amber: worth a look); 1 px flagged 152 frames of
BAD_PX = 4.0               # 301_042_1000's 951, the worst at 1.55 px, which is no fault. Over BAD_PX it is bad (red)
VERDICTS = ("done", "look", "next", "failed")
MEASURES = ("spots", "px", "gap_cm", "generation", "focal", "patched")    # the report's per_frame: a list per measure
FLAG_KINDS = ("px", "spots")                                              # why a frame is flagged: its error, too few spots
# Scene objects
SOLVE = "{camera}_solve"
SPOTS = "{camera}_solve_spots"     # the spots on the lidar, coloured by generation
GRID = "{camera}_solve_grid"       # the solve file's markers through the lidar's bounding box (one mesh object)
LINEUPS = "{camera}_lineups"       # the solve file's collection of lineup markers, an object a lineup:
LINEUP = "{camera}_lineup_{frame}"  # a cone on each of its pins' lidar points, a bar along each lidar edge drawn
CLOUD_COLLECTION = "{camera}_solvetrack"   # the collection the spots are made in
LIDAR_COLLECTION = "Lidar"                 # Create Lineups puts the lidar in it
MEASURE_PROP = "solve_{measure}"           # a per-frame measure's curve on the solved camera (MEASURES)
SOLVE_TAG = "survey_solve_track"           # custom property on the solve's own objects: not lidar
CREATING = ".creating.blend"               # a lineup file while Create Lineups writes it, in place of .blend
# The solve file beside the .blend, and its scene
CAMERA_SOLVE_FILE = "{label}_solve_v{version:03d}.blend"
SOLVE_SCENE = "{label}_solve"

_VERSION = re.compile(r"_v\d+$")
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def blend_stem(path):
    """The .blend's name without its extension or a trailing _v and digits: versions of a shot share a workspace."""
    return _VERSION.sub("", os.path.splitext(os.path.basename(path))[0])


def shot_name(plate):
    """The shot a plate belongs to, from its sequence name (frame number and extension dropped): the leading
    _-separated parts that are all digits (301_042_1000_BG01_V001 -> 301_042_1000); a name not starting with digits
    loses a trailing _V<digits> instead (plate_BG01_v002 -> plate_BG01)."""
    stem = re.sub(r"[._]?\d*$", "", os.path.splitext(os.path.basename(plate))[0]) or "shot"
    parts = stem.split("_")
    digits = []
    for p in parts:
        if not p.isdigit():
            break
        digits.append(p)
    return "_".join(digits) if digits else re.sub(r"_[vV]\d+$", "", stem)


LINEUP_FILE = "{shot}_lineup_v001.blend"   # Create Lineups' file name, offered in its save dialog
LINEUP_CAMERA = "{shot}_shotcam"


def shot_label(blend_path, camera):
    """What a camera's workspace, solve files and solve scene are named after: the camera, made safe for a file name,
    with the blend's stem in front unless the camera already names the shot: its _-parts but the last begin the stem
    (301_037_0160_shotcam in 301_037_0160_lineup_v001.blend stays 301_037_0160_shotcam; Camera becomes
    301_037_0160_lineup_Camera)."""
    cam, stem = safe_name(camera), blend_stem(blend_path)
    shot = cam.split("_")[:-1]
    if shot and stem.split("_")[:len(shot)] == shot:
        return cam
    return f"{stem}_{cam}"


def safe_name(name):
    """name with the characters Windows doesn't allow in a file name, and trailing dots and spaces, replaced by _."""
    name = _UNSAFE.sub("_", name)
    stripped = name.rstrip(". ")
    return stripped + "_" * (len(name) - len(stripped)) if stripped else "_"


def reserve_solve_file(blend_path, camera):
    """The next solve file for camera beside the .blend, <shot_label>_solve_v<NNN>.blend, created empty and
    exclusively so two runs (two cameras of a shot) can't take the same one; the engine saves over it."""
    folder, label = os.path.dirname(os.path.abspath(blend_path)), shot_label(blend_path, camera)
    pattern = re.compile(re.escape(f"{label}_solve_v") + r"(\d+)\.blend$")
    version = max([int(m.group(1)) for f in os.listdir(folder) if (m := pattern.match(f))], default=0)
    while True:
        version += 1
        path = os.path.join(folder, name(CAMERA_SOLVE_FILE, label=label, version=version))
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return path
        except FileExistsError:
            continue


def name(template, **fields):
    """A template filled in: a file or folder name."""
    return template.format(**fields)


PIN_OFF_PX = BAD_PX        # a tracked pin this far off through the result is worth a look: the panel marks it


def last_solve(folder, look=8):
    """What the lineup's panel shows of the newest finished run in a reports folder (docs/designs/solve-split.md, The
    add-on): {run, solve_file, verdict, started, flags, pins {number: {px, dropped, offsets_px}}, next_steps [{frame,
    text, kind}]}, or None with none. Looks no further back than the look newest reports."""
    try:
        names = sorted((n for n in os.listdir(folder) if n.endswith(".json") and not n.endswith(".engine.json")),
                       reverse=True)
    except OSError:
        return None
    for n in names[:look]:
        try:
            with open(os.path.join(folder, n), encoding="utf-8") as f:
                rep = json.load(f)
        except (OSError, ValueError):
            continue
        if rep.get("state") != "done":
            continue
        return {"run": n[:-5], "solve_file": rep.get("solve_file") or "", "verdict": rep.get("verdict"),
                "started": rep.get("started"), "flags": len(rep.get("flags") or ()),
                "pins": {int(p["pin"]): {"px": p.get("px"), "dropped": len(p.get("dropped") or ()),
                                         "offsets_px": p.get("offsets_px")} for p in rep.get("pins") or ()},
                "next_steps": [{"frame": int(st["frame"]), "text": st["text"], "kind": st.get("kind")}
                               for st in rep.get("next_steps") or ()]}
    return None


class Workspace:
    """One camera's workspace: <blend folder>/<shot_label>_solvetrack/."""

    def __init__(self, blend_path, camera_name):
        self.blend_dir = os.path.dirname(os.path.abspath(blend_path))
        self.root = os.path.join(self.blend_dir, name(WORKSPACE, label=shot_label(blend_path, camera_name)))

    def path(self, template, **fields):
        return os.path.join(self.root, name(template, **fields))

    def report(self, run):
        return os.path.join(self.path(REPORTS), name(REPORT, run=run))

    def run_log(self, run):
        return os.path.join(self.path(REPORTS), name(RUN_LOG, run=run))

    def make(self):
        os.makedirs(self.root, exist_ok=True)
        return self

    # The lock and the run files

    def lock_owner(self):
        try:
            with open(self.path(LOCK)) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def run_file(self, template, run):
        return os.path.join(self.path(REPORTS), name(template, run=run))

    def take_lock(self, record):
        """Create the lock with record ({contract, token, app_pid, started, blend, scene, camera}), exclusively: False if
        there is one, alive or not (the app tells which: app/engine.py)."""
        os.makedirs(self.root, exist_ok=True)
        try:
            fd = os.open(self.path(LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        with os.fdopen(fd, "w") as f:
            json.dump(record, f, indent=1)
        return True

    def release_lock(self, token):
        """Remove the lock if it's this run's."""
        owner = self.lock_owner()
        if owner and owner.get("token") == token:
            try:
                os.remove(self.path(LOCK))
            except OSError:
                pass

    def heartbeat_age(self, run):
        """Seconds since the run's engine last touched its heartbeat, or None if it never did."""
        try:
            return max(0.0, time.time() - os.path.getmtime(self.run_file(HEARTBEAT, run)))
        except OSError:
            return None

    def write_report(self, run, record):
        write_json(self.report(run), record)


def run_id():
    """A run's id: local time plus a short random hex, e.g. 20261121-142310-3fa9c2."""
    return time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)


def write_json(path, data):
    """Write atomically: a temporary file beside it, then a rename."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, sort_keys=True, default=_plain)
    os.replace(tmp, path)


def _plain(value):
    """JSON for numpy values."""
    if hasattr(value, "tolist"):
        return value.tolist()
    raise TypeError(f"not JSON: {type(value).__name__}")


# survey_core, the Rust library (docs/building.md): where it goes and what it is called. Shared by the add-on's libs.py
# and tools/deploy.py.
CORE_FOLDER = "survey_solver_libs"         # holds a folder per version: in Blender's user scripts, or beside the add-on
CORE_BUILT = {"darwin": "libsurvey_core.dylib", "linux": "libsurvey_core.so", "win32": "survey_core.dll"}   # by cargo
CORE_INSTALLED = {"darwin": "survey_core.abi3.so", "linux": "survey_core.abi3.so", "win32": "survey_core.pyd"}


# Solve Shot: the add-on asking the app to solve (docs/designs/solve-split.md, Solve Shot). Per user, not per shot:
# the app may not have the shot open, or not be running at all.
HOME = ".survey_solver"    # in the user's folder; SURVEY_SOLVER_HOME names another (tests)
APP = "app.json"           # {python, root}: how the app was last started, and touched while it runs
REQUESTS = "requests"      # a file a request, taken by the running app
APP_BEAT_S = 3             # the app touches APP this often
APP_ALIVE_S = 12           # and is running while APP is younger than this


def home(*parts):
    return os.path.join(os.environ.get("SURVEY_SOLVER_HOME") or os.path.join(os.path.expanduser("~"), HOME), *parts)


def app_beat(python=None, root=None):
    """The app says it is running (and, given them, how it was started: its Python and the folder `-m app` runs
    from)."""
    os.makedirs(home(), exist_ok=True)
    if python is None and os.path.exists(home(APP)):
        os.utime(home(APP))
        return
    with open(home(APP), "w", encoding="utf-8") as f:
        json.dump({"python": python, "root": root}, f)


def app_alive():
    try:
        return time.time() - os.path.getmtime(home(APP)) < APP_ALIVE_S
    except OSError:
        return False


def app_command():
    """(command, folder to run it in) that starts the app as it was last started, or None if it never was here."""
    try:
        with open(home(APP), encoding="utf-8") as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return None
    if not rec.get("python") or not os.path.exists(rec["python"]) or not os.path.isdir(rec.get("root") or ""):
        return None
    return [rec["python"], "-m", "app"], rec["root"]


def request_solve(blend, scene, camera):
    """The add-on asks for blend's camera to be solved: a request file, which it returns the path of."""
    os.makedirs(home(REQUESTS), exist_ok=True)
    path = home(REQUESTS, f"{run_id()}.json")
    with open(path + ".part", "w", encoding="utf-8") as f:
        json.dump({"contract": CONTRACT, "blend": os.path.abspath(blend), "scene": scene, "camera": camera,
                   "asked": time.time()}, f)
    os.replace(path + ".part", path)                           # whole, or not there
    return path


def take_requests(max_age=120.0):
    """The requests waiting, oldest first, each removed as it is taken; one older than max_age seconds is dropped (the
    app wasn't there to take it: solving it now would surprise)."""
    try:
        names = sorted(n for n in os.listdir(home(REQUESTS)) if n.endswith(".json"))
    except OSError:
        return []
    out = []
    for n in names:
        path = home(REQUESTS, n)
        try:
            with open(path, encoding="utf-8") as f:
                req = json.load(f)
            os.remove(path)
        except (OSError, ValueError):
            continue
        if req.get("contract") == CONTRACT and time.time() - req.get("asked", 0) <= max_age:
            out.append(req)
    return sorted(out, key=lambda req: req["asked"])           # two in a second have names in no order
