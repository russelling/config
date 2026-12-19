"""The solve (docs/designs/solve-split.md, The solve engine): a saved lineup file's camera solved in the solve engine's
own Blender session, its stages in order (Track, Adjust, Refine, Patch, Review, Write), with no UI and no timer. solve()
returns the report; the engine (engines/solve.py) owns the files: progress, log, report, lock.

Every lineup is a key: the solve's quality is read from its own numbers, then reviewed in the solve file.
"""
import os
import time

import bpy
import numpy as np

from . import camera_math, track_result, track_scene
from .solve_track import bumps, measures, plates, refine, review, steady, track, workspace

TRACKED, ADJUSTED, REFINED, PATCHED, FLAGGED, BAD = workspace.FRAME_STATES
PATH_EVERY = 3             # a run's camera centre goes in its progress line every this many frames (the app's path view)
FAIL_AT = "SURVEY_ENGINE_FAIL_AT"   # tests: the stage at which to raise, to check a failed run's report


class Stop(Exception):
    """The run can't go on: the reason, for the report."""


class Cancelled(Exception):
    pass


def path_line(name, solved):
    """A progress line with the whole camera path as it stands after name (the app's path view draws it over the
    runs: the path as the stages mend it): {"path": name, "C": [[x, y, z] every PATH_EVERY frames]}."""
    return {"path": name, "C": [[float(c) for c in solved[f][0].C] for f in sorted(solved) if f % PATH_EVERY == 0]}


class _Task:
    """What track_sections reads and reports to: cancelled (the engine's check), report() as Track's progress."""

    def __init__(self, is_cancelled, progress):
        self._is_cancelled, self._progress = is_cancelled, progress

    @property
    def cancelled(self):
        return self._is_cancelled()

    def report(self, count, total):
        self._progress({"stage": "Track", "state": "running", "count": int(count), "total": int(total)})


def _adjust_and_refine(frames, keys, solved, runs, key_cam, summary, pins, reader, mesh, core, stage, progress, log,
                       cancelled):
    """(solved, runs) after the Adjust stage (the rough solve's whole-shot adjustment) and the Refine stage (refine.py),
    whose matches are the run the stages after judge the cameras by."""
    for sec in summary["sections"]:
        progress({"section": f"{sec['from'] or frames[0]}-{sec['to'] or frames[-1]}", "dropped": sec["dropped"],
                  "arrival_cm": sec["arrival_cm"]})
    stage("Track", "done", status=f"{len(solved)}/{len(frames)}")

    stage("Adjust", "running", count=0, total=track.SHOT_ITERATIONS)
    adjust_t = time.time()

    def adjust_step(done, total):
        if cancelled():
            raise Cancelled()
        progress({"stage": "Adjust", "state": "running", "count": done, "total": total})
        log(f"   iteration {done}/{total}, {time.time() - adjust_t:.1f}s")

    solved = track.adjust_shot(frames, runs, solved, key_cam, summary, core, log, step=adjust_step, pins=pins)
    progress({"frames": {str(f): ADJUSTED for f in solved}})
    progress(path_line("adjusted", solved))
    stage("Adjust", "done", status=f"{len(solved)} frames")

    stage("Refine", "running", count=0, total=refine.ROUNDS)

    def on_round(n, reach, result):
        if cancelled():
            raise Cancelled()
        progress({"stage": "Refine", "state": "running", "count": n, "total": refine.ROUNDS})
        progress(path_line(f"refined \u00b1{reach}", result))

    def on_match(reach, fr, spots):                            # the frame matrix's refine rows
        if cancelled():
            raise Cancelled()
        progress({"refine": int(reach), "frame": int(fr), "spots": int(spots)})

    solved, run = refine.refine_shot(frames, runs, solved, key_cam, reader, mesh, core,
                                   pins=track.without(pins, summary.get("pins_dropped", {})), lineups=keys, log=log,
                                   on_round=on_round, on_frame=on_match)
    progress({"frames": {str(f): REFINED for f in solved}})
    stage("Refine", "done", status=f"{len(run[1].P0)} spots")
    return solved, [run]


def solve(scene, camera, core, progress, log, cancelled, out, plates_pattern=None, smooth=()):
    """The report (a dict, docs/designs/solve-split.md, The report, less what the engine adds) of camera solved, the
    solve file written to out. progress(dict): one progress line; log(text): one log line; cancelled() -> bool;
    plates_pattern: where the plates are, if not where the lineup file says or above it; smooth: [(first, last)]
    frame ranges the Patch stage smooths whatever the spots say. Raises Stop (with the reason) or Cancelled."""
    started = time.time()
    stages = {}

    def stage(name, state, **extra):
        assert name in workspace.STAGES, name
        rec = stages.setdefault(name, {"state": state, "started": time.time()})
        rec["state"] = state
        if state != "running":
            rec["seconds"] = time.time() - rec["started"]
        progress({"stage": name, "state": state, **extra})
        log(f"{name}{'' if state == 'running' else ' ' + state}" + (f": {extra['status']}" if "status" in extra else ""))
        if state == "running":
            if os.environ.get(FAIL_AT) == name:
                raise RuntimeError(f"failing at {name}, as {FAIL_AT} asks (a test)")
            if cancelled():
                raise Cancelled()

    survey = camera.data.survey
    if survey.plate is None:
        raise Stop(f"{camera.name} has no plate")
    keys = sorted(track_scene.lineups(scene, camera), key=lambda ln: ln.frame)
    if len(keys) < 2:
        raise Stop(f"{len(keys)} lineups on {camera.name}: it needs 2 or more")
    frames = track_scene.plate_frames(scene, survey.plate)
    stored = track_scene.plate_pattern(survey.plate)
    pattern = plates_pattern or plates.find_plates(stored, frames[0], bpy.data.filepath)
    if pattern is None:
        raise Stop(f"the plates aren't at {stored}, nor found above the lineup file: give their folder")
    size = (scene.render.resolution_x, scene.render.resolution_y)
    plate_size = plates.size(plates.path(pattern, frames[0]))
    if plate_size != size:                                     # spots are found in the plate's pixels, cast through
        raise Stop(f"the plates are {plate_size[0]}x{plate_size[1]} and the scene {size[0]}x{size[1]}: set the "    # the scene's
                   "scene's resolution (Output properties) to the plates' and solve again; if they are the same "
                   "shape the lineups stay as they are")
    pins = track_scene.pin_tracks(scene, camera, [k.frame for k in keys])
    verts, tris, lidar_info = track_scene.lidar_mesh(scene, bpy.context.evaluated_depsgraph_get())
    if not len(tris):
        raise Stop("the Lidar collection holds no mesh with faces")
    log(f"solving {camera.name} in {bpy.data.filepath}: frames {frames[0]}-{frames[-1]}, {size[0]}x{size[1]}, "
        f"{len(keys)} lineups ({', '.join(str(k.frame) for k in keys)}); plates {pattern}; lidar {len(tris):,} "
        f"triangles; survey_core {getattr(core, '__version__', '?')}")
    if pins:
        log(f"pins between lineups: " + ", ".join(f"pin {n} ({len(seen)} frames)" for n, (_P, seen) in sorted(pins.items())))

    # Track, Adjust, Refine
    stage("Track", "running", count=0, total=len(frames))
    mesh = core.Mesh(verts, tris)

    def on_frame(fr, cam, run, spots):
        progress({"frames": {str(fr): TRACKED}})
        line = {"run": run, "frame": int(fr), "spots": int(spots)}  # the frame matrix's run rows
        if fr % PATH_EVERY == 0:
            line["C"] = [float(c) for c in cam.C]
        progress(line)

    reader = track.frames_reader(pattern, core)
    try:
        solved, runs, key_cam, summary = track.track_sections(
            frames, keys, reader, mesh, core, size, _Task(cancelled, progress), log, on_frame=on_frame, pins=pins)
        if solved is None or cancelled():
            raise Cancelled()
        pins = summary["pins"]                                 # measured from their lineups, for every stage after
        solved, runs = _adjust_and_refine(frames, keys, solved, runs, key_cam, summary, pins, reader, mesh, core, stage,
                                          progress, log, cancelled)
    finally:
        reader.close()
    # Patch
    stage("Patch", "running")
    solved, found = bumps.patch(solved, runs, log, force=smooth, keys=[k.frame for k in keys])
    patched = [b for b in found if b["action"] == "patched"]
    progress({"frames": {str(f): PATCHED for b in patched for f in range(b["from"], b["to"] + 1) if f in solved}})
    solved, steadied = steady.steady(solved, runs, log)        # positions, within what the plate can resolve
    progress(path_line("patched and steadied", solved))
    stage("Patch", "done", status=f"{len(found)} found, {len(patched)} patched")

    # Review
    stage("Review", "running")
    cams = {f: v[0] for f, v in solved.items()}
    distance = measures.spot_distance(mesh, cams, runs)
    jitter = review.jitter({f: (c.R, c.C) for f, c in cams.items()})
    flags = review.flags({f: (n, px) for f, (_c, n, px) in solved.items()})
    steps = review.next_steps(summary["sections"], frames, set(solved))
    verdict = review.solve_verdict(flags, found, steps)
    bad = {f for f, _why, _kind in flags if solved[f][2] > workspace.BAD_PX}
    progress({"frames": {str(f): BAD if f in bad else FLAGGED for f, _why, _kind in flags}})
    log(f"spots to lidar {distance * 100:.1f} cm (median); jitter "
        + (f"{jitter[0] * 1000:.2f} mm, {jitter[1]:.4f} deg per frame" if jitter else "none")
        + f"; {len(flags)} frames flagged, {len(bad)} of them bad (over {workspace.BAD_PX:g} px); verdict {verdict}"
        + "".join(f"\n   {s['text']}" for s in steps))
    fits = {}
    for ln in keys:                                            # what shows on a lineup's frame: its clicks, the lidar
        if ln.frame in cams and ln.frame in key_cam:
            was, now = key_cam[ln.frame], cams[ln.frame]
            both = [(c.R, c.C) for c in (was, now)]
            pins_px = [measures.pins_px(pose, c.f, c.principal, ln.points, ln.pixels) for pose, c in zip(both, (was, now))]
            lines_px = [float(np.max(np.abs(r))) if len(r) else None for r in
                        (measures.lines_px(pose, c.f, c.principal, ln.axis_lines, ln.edge_lines)
                         for pose, c in zip(both, (was, now)))]
            fits[ln.frame] = {"pins_px": pins_px, "lines_px": lines_px, "R": was.R.tolist(), "C": was.C.tolist(),
                              "turned_deg": float(np.degrees(np.linalg.norm(camera_math.rotvec(now.R @ was.R.T)))),
                              "from_cm": float(np.linalg.norm(now.C - was.C)) * 100}
            log(f"   lineup {ln.frame}: the result is {fits[ln.frame]['from_cm']:.1f} cm, "
                f"{fits[ln.frame]['turned_deg']:.2f} deg from it; its pins {pins_px[0]:.1f} px as lined up, "
                f"{pins_px[1]:.1f} through the result"
                + (f"; its lines {lines_px[0]:.1f} px, {lines_px[1]:.1f}" if lines_px[0] is not None else "; no lines"))
    stage("Review", "done", status=verdict)

    dropped = summary.get("pins_dropped", {})
    px = measures.pin_px(solved, track.without(pins, dropped), frames)
    if pins:
        log("pins between lineups, through the result (median px, frames kept): " + ", ".join(
            f"pin {n} {px[n]:.2f}" + (f" ({len(dropped[n])} frames dropped)" if n in dropped else "")
            for n in sorted(px)))
    report = {
        "state": "done", "reason": None, "verdict": verdict,
        "blend": bpy.data.filepath, "blend_mtime": os.path.getmtime(bpy.data.filepath),
        "scene": scene.name, "camera": camera.name, "frames": [frames[0], frames[-1]],
        "survey_core": getattr(core, "__version__", None), "started": started, "plates": pattern,
        "lidar": [name for name, *_r in lidar_info],
        "keys": [{"frame": k, "moved_cm": rec["moved_cm"], "focal": rec["focal"], **fits.get(k, {})}
                 for k, rec in summary["keys"].items()],
        "sections": summary["sections"], "solved": len(solved),
        "unsolved": [f for f in frames if f not in solved],
        "spots_to_lidar_m": distance, "jitter_mm": jitter[0] * 1000 if jitter else None,
        "jitter_deg": jitter[1] if jitter else None,
        "flags": [{"frame": f, "why": why, "kind": kind} for f, why, kind in flags], "bumps": found, "steadied": steadied,
        "next_steps": steps,
        "cameras": {str(f): [c.R.tolist(), c.C.tolist(), c.f] for f, c in cams.items()},
        "pins": [{"pin": n, "frames": len(seen), "px": px.get(n), "dropped": sorted(dropped.get(n, {})),
                  "offsets_px": summary["pin_offsets"].get(n)}
                 for n, (_P, seen) in sorted(pins.items())],
    }
    measured, per_frame = measures.frame_measures(solved, summary, runs,
                                                  [f for b in patched for f in range(b["from"], b["to"] + 1)])
    report["per_frame"] = {"frames": measured, **per_frame}    # the app's frame matrix

    # Write
    stage("Write", "running")
    grid = track_result.write_solve_file(scene, camera, solved, runs, report, pattern, out, lineups=keys)
    if grid:
        log(f"grid: {grid[1]} markers, {grid[0]:g} m apart (Spacing, on the grid's modifier), through the lidar's bounding box")
    report["solve_file"] = out
    stage("Write", "done", status=os.path.basename(out))
    report["stages"] = stages
    report["seconds"] = time.time() - started
    return report
