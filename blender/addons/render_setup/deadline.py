"""Send a render to the Deadline farm (pure, no bpy; design Decision 18).

A job for Deadline's own Blender plugin, the one the facility's Blender jobs already use: it runs
`blender -b <scene> -s <first> -e <last> -a` for each task, so the file renders on the farm exactly as it does
with Render sequence. The job is two small text files handed to `deadlinecommand`, the Deadline client program
on the artist's machine; nothing is installed and nothing on the farm is changed.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

PLUGIN = "Blender"
ENV_COMMAND = "RENDER_SETUP_DEADLINECOMMAND"      # a specific deadlinecommand, e.g. for tests
LOCATIONS = (r"C:\Program Files\Thinkbox\Deadline10\bin\deadlinecommand.exe",
             "/Applications/Thinkbox/Deadline10/Resources/deadlinecommand",
             "/opt/Thinkbox/Deadline10/bin/deadlinecommand")
# Farm settings when `facility.json` has no `farm` section, or leaves a key out: what the Send to farm dialog
# starts with; the artist can change them there. Per engine: the group offered first (the dialog lists the
# farm's own groups), how many machines may render one job at once (the facility has 2 V-Ray licences and 10 CPU nodes) and frames
# per task. A V-Ray task is one frame: V-Ray then needs nothing but the file to write every frame's passes.
# `blender_scripts`: the shared Blender folder (the one holding `addons/` and `startup/`) as the farm nodes see
# it. The job hands it to the node's Blender as BLENDER_SYSTEM_SCRIPTS, so the node loads this add-on from the
# shared drive (`render_setup_startup/render_setup_farm.py`) with nothing installed on it. Empty: not set.
SCRIPTS_ENV = "BLENDER_SYSTEM_SCRIPTS"
DEFAULTS = {"priority": 50, "pool": "none", "blender_scripts": "",
            "CYCLES": {"group": "3d", "machines": 10, "chunk": 5, "limits": []},
            "VRAY": {"group": "3d", "machines": 2, "chunk": 1, "limits": []}}
ENGINE_KEYS = {"group": str, "machines": int, "chunk": int, "limits": list}
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0       # no console window flashing up on Windows


class FarmError(Exception):
    """The job could not be sent; the message is shown to the artist."""


def find_command(env=None):
    """The Deadline client's `deadlinecommand`: `RENDER_SETUP_DEADLINECOMMAND`, the client's `DEADLINE_PATH`,
    the standard install folders, then the search path. Raises FarmError."""
    env = os.environ if env is None else env
    if env.get(ENV_COMMAND):
        return env[ENV_COMMAND]
    folder = env.get("DEADLINE_PATH")
    candidates = [os.path.join(folder, name) for name in ("deadlinecommand.exe", "deadlinecommand")] if folder else []
    for candidate in candidates + list(LOCATIONS):
        if os.path.isfile(candidate):
            return candidate
    found = shutil.which("deadlinecommand")
    if found:
        return found
    raise FarmError("Could not find deadlinecommand. Is the Deadline client installed on this machine?")


def job_info(farm, engine, name, frames, out_dirs, comment=""):
    """The job's settings ({key: value}, in file order). `farm`: the facility's farm settings (`config`);
    `frames`: Deadline's frame list ("1001-1100"); `out_dirs`: folders for the farm viewer's Open output."""
    mine = farm[engine]
    info = {"Plugin": PLUGIN, "Name": name, "Comment": comment, "Frames": frames, "ChunkSize": mine["chunk"],
            "Group": mine["group"], "Pool": farm["pool"], "Priority": farm["priority"],
            "MachineLimit": mine["machines"]}
    if mine["limits"]:
        info["LimitGroups"] = ",".join(mine["limits"])
    info.update((f"OutputDirectory{i}", folder) for i, folder in enumerate(out_dirs))
    if farm["blender_scripts"]:
        info["EnvironmentKeyValue0"] = f"{SCRIPTS_ENV}={farm['blender_scripts']}"
    return info


def plugin_info(scene_file):
    """The Blender plugin's settings. No OutputFile: the file's own output path is used, which Apply set
    (Decision 9); threads 0 is all of the machine's."""
    return {"SceneFile": scene_file, "OutputFile": "", "Threads": 0, "Build": "None"}


def file_text(info):
    for key, value in info.items():
        if "\n" in str(value) or "\r" in str(value):
            raise FarmError(f"'{key}' must be one line")
    return "".join(f"{key}={value}\n" for key, value in info.items())


def frame_list(first, last):
    if last < first:
        raise FarmError("The last frame is before the first")
    return str(first) if first == last else f"{first}-{last}"


def _run(command, args, timeout):
    try:
        return subprocess.run([command] + list(args), capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=timeout, creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired as e:
        raise FarmError(f"deadlinecommand took longer than {timeout} s") from e
    except OSError as e:
        raise FarmError(f"Could not run deadlinecommand: {e}") from e


def groups(command, timeout=60):
    """The farm's groups as they are now, asked of Deadline (`-Json -Groups` prints {"ok": true, "result":
    [...]}; farm probe of 2026-12-04), so no group name is kept in this add-on. Raises FarmError."""
    out = _run(command, ["-Json", "-Groups"], timeout).stdout.decode("utf-8", "replace")
    try:
        data = json.loads(out[out.index("{"):])
        names = data["result"] if data.get("ok") else None
    except (ValueError, KeyError, TypeError):
        names = None
    if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
        raise FarmError(f"Could not read the farm's groups from Deadline: {out.strip()[-300:] or 'no answer'}")
    return names


def submit(command, job, plugin, timeout=120):
    """Hand the job to Deadline. Returns the job id. Raises FarmError with Deadline's own words."""
    with tempfile.TemporaryDirectory(prefix="render_setup_farm_") as folder:
        files = []
        for name, info in (("job_info.job", job), ("plugin_info.job", plugin)):
            files.append(str(Path(folder) / name))
            Path(files[-1]).write_text(file_text(info), encoding="utf-8")
        done = _run(command, files, timeout)
    out = done.stdout.decode("utf-8", "replace")
    found = re.search(r"^JobID=(\S+)", out, re.M)
    if done.returncode != 0 or not found:
        words = (out.strip() or done.stderr.decode("utf-8", "replace").strip())[-400:]
        raise FarmError(f"Deadline did not take the job: {words or f'exit {done.returncode}'}")
    return found.group(1)
