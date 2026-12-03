"""The create engine: a new lineup file from a plate and the survey geo (docs/designs/solve-split.md, Create Lineups).

    <blender> -b --factory-startup --python-exit-code 1 --python engines/create.py -- --plate <one frame> \\
        --lidar <ply|obj|usd|abc|stl|fbx> --sensor <mm> [--focal <mm>] --fps <fps> --camera <name> --out <.blend> \\
        --info <json>

The factory scene made a lineup file's (survey_solver/lineup_file.py), saved beside out first and renamed, so a failed
run leaves no half file. --info gets what the app shows: the frames, the resolution, the lidar's faces and size.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _boot  # noqa: E402

_boot.boot()

import bpy  # noqa: E402

from survey_solver import lineup_file  # noqa: E402
from survey_solver.solve_track import workspace  # noqa: E402

def main():
    ap = argparse.ArgumentParser(prog="create")
    ap.add_argument("--plate", required=True, help="one frame of the plate sequence")
    ap.add_argument("--lidar", required=True, help="the survey geo")
    ap.add_argument("--sensor", type=float, required=True, help="sensor width, mm")
    ap.add_argument("--focal", type=float, default=35.0, help="the lens, mm, if known (the first lineup replaces it)")
    ap.add_argument("--fps", type=float, default=24.0)
    ap.add_argument("--camera", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--info", required=True)
    args = ap.parse_args(_boot.argv())
    scene = bpy.context.scene
    try:
        camera, seq, meshes, faces, extent = lineup_file.build(scene, args.camera, args.plate, args.lidar, args.sensor,
                                                               args.focal, args.fps)
    except ValueError as e:
        raise SystemExit(str(e)) from None
    tmp = os.path.splitext(args.out)[0] + workspace.CREATING
    bpy.ops.wm.save_as_mainfile(filepath=tmp, relative_remap=True)
    os.replace(tmp, args.out)
    workspace.write_json(args.info, {
        "contract": workspace.CONTRACT, "blend": args.out, "camera": camera.name, "scene": scene.name,
        "frames": [scene.frame_start, scene.frame_end],
        "resolution": [scene.render.resolution_x, scene.render.resolution_y], "sequence": bool(seq),
        "lidar_faces": faces, "lidar_size_m": extent, "lidar_objects": len(meshes)})


main()
