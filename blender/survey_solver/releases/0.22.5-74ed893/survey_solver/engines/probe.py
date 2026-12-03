"""The probe engine: what's in a lineup .blend, without solving (docs/designs/solve-split.md, The probe engine).

    <blender> -b --factory-startup --python-exit-code 1 <lineup.blend> --python engines/probe.py -- --out <json>

The app runs it when a shot is opened and after the lineup file is saved, to fill its Shot panel, offer the scene and
camera, and refuse Solve early with a reason. Reads only; never saves.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _boot  # noqa: E402

addon = _boot.boot()

import bpy  # noqa: E402

from survey_solver import libs, track_scene  # noqa: E402
from survey_solver.solve_track import workspace  # noqa: E402


def main():
    ap = argparse.ArgumentParser(prog="probe")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(_boot.argv())
    core = libs.core
    workspace.write_json(args.out, {
        "contract": workspace.CONTRACT,
        "blend": bpy.data.filepath, "blend_mtime": os.path.getmtime(bpy.data.filepath) if bpy.data.filepath else None,
        "blender": bpy.app.version_string,
        "survey_core": getattr(core, "__version__", None) if core else None,
        "survey_core_reason": libs.reason,
        "scenes": [track_scene.scene_info(s) for s in bpy.data.scenes],
    })


main()
