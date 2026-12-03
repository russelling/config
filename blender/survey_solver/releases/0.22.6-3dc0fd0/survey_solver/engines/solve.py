"""The solve engine (docs/designs/solve-split.md, The contract between the app and the solve engine).

    <blender> -b --factory-startup --python-exit-code 1 <lineup.blend> --python engines/solve.py -- \\
        --scene <scene> --camera <camera> --run <token> [--plates <pattern>] [--smooth A-B,C-D]

The app has taken the camera's workspace lock for run <token> first. This session is a copy of the lineup file and
never saves over it: the other scenes go, the camera is solved (solve_run), the solve file is written to a new,
reserved name. Files, in the workspace's reports/: <run>.engine.json (this process), <run>.heartbeat (touched every
HEARTBEAT_S), <run>.progress.jsonl (one JSON line per event, one writer), <run>.log (for people) and at the end
<run>.json (the report). A <run>.cancel file stops it. Exit 0 when the report says done, else 1.
"""
import argparse
import json
import os
import queue
import sys
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _boot  # noqa: E402

_boot.boot()

import bpy  # noqa: E402

from survey_solver import libs, solve_run  # noqa: E402
from survey_solver.solve_track import review, workspace  # noqa: E402

FLUSH_S = 0.5              # progress lines go out at most this often


class Files:
    """This run's files: the log, the progress writer thread, the heartbeat thread, the cancel check."""

    def __init__(self, ws, run, frames):
        self.ws, self.run = ws, run
        os.makedirs(ws.path(workspace.REPORTS), exist_ok=True)
        self.start = time.time()
        self._lines, self._stop = queue.Queue(), threading.Event()
        self._log_lock = threading.Lock()
        self._lines.put({"contract": workspace.CONTRACT, "token": run, "frames": frames})
        self._threads = [threading.Thread(target=self._write, daemon=True),
                         threading.Thread(target=self._beat, daemon=True)]
        for t in self._threads:
            t.start()

    def progress(self, line):
        self._lines.put({"t": round(time.time() - self.start, 2), **line})

    def log(self, text):
        t = time.time() - self.start
        with self._log_lock, open(self.ws.run_log(self.run), "a", encoding="utf-8") as f:
            for line in str(text).splitlines() or [""]:
                f.write(f"{int(t // 60):3d}:{t % 60:04.1f}  {line}\n")

    def cancelled(self):
        return os.path.exists(self.ws.run_file(workspace.CANCEL, self.run))

    def close(self):
        self._stop.set()
        for t in self._threads:
            t.join(5)

    def _write(self):
        with open(self.ws.run_file(workspace.PROGRESS, self.run), "a", encoding="utf-8") as f:
            while True:
                stopping = self._stop.wait(FLUSH_S)
                pending = []
                while not self._lines.empty():
                    pending.append(self._lines.get())
                merged = {}                                    # frames lines: changes only, the newest state
                for line in pending:
                    if set(line) <= {"t", "frames"}:
                        merged.update(line["frames"])
                    else:
                        if merged:
                            f.write(json.dumps({"frames": merged}) + "\n")
                            merged = {}
                        f.write(json.dumps(line, default=float) + "\n")
                if merged:
                    f.write(json.dumps({"frames": merged}) + "\n")
                f.flush()
                if stopping:
                    return

    def _beat(self):
        path = self.ws.run_file(workspace.HEARTBEAT, self.run)
        while not self._stop.is_set():
            with open(path, "a"):
                pass
            os.utime(path, None)
            self._stop.wait(workspace.HEARTBEAT_S)


def main():
    ap = argparse.ArgumentParser(prog="solve")
    ap.add_argument("--scene", required=True)
    ap.add_argument("--camera", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--plates", default="")
    ap.add_argument("--smooth", default="", help="frame ranges smoothed whatever the spots say: 1897-1909,1770-1780")
    args = ap.parse_args(_boot.argv())
    blend = bpy.data.filepath
    ws = workspace.Workspace(blend, args.camera)
    owner = ws.lock_owner()
    if not owner or owner.get("token") != args.run:
        print(f"the workspace lock isn't run {args.run}'s ({owner}): the app takes it before starting the engine",
              file=sys.stderr)
        sys.exit(1)
    workspace.write_json(ws.run_file(workspace.ENGINE, args.run), {"pid": os.getpid(), "started": time.time()})
    report = {"contract": workspace.CONTRACT, "token": args.run, "state": "failed", "reason": None,
              "verdict": review.FAILED, "blend": blend, "scene": args.scene, "camera": args.camera, "solve_file": None,
              "log": ws.run_log(args.run), "started": time.time()}
    files, out = None, None
    try:
        scene = bpy.data.scenes.get(args.scene)
        camera = bpy.data.objects.get(args.camera)
        if scene is None or camera is None or camera.type != "CAMERA":
            raise solve_run.Stop(f"no scene {args.scene} with a camera {args.camera} in {blend}")
        for other in [s for s in bpy.data.scenes if s != scene]:   # the named scene becomes the context scene
            bpy.data.scenes.remove(other)
        frames = [scene.frame_start, scene.frame_end]
        files = Files(ws, args.run, frames)
        if libs.core is None:
            raise solve_run.Stop(libs.reason or f"survey_core {'.'.join(map(str, libs.MINIMUM))} or later is needed: "
                                 "Build Libraries in Blender")
        smooth = [tuple(int(x) for x in r.split("-")) for r in args.smooth.split(",") if r.strip()]
        out = workspace.reserve_solve_file(blend, args.camera)
        report.update(solve_run.solve(scene, camera, libs.core, files.progress, files.log, files.cancelled, out,
                                      args.plates or None, smooth))
    except solve_run.Cancelled:
        report.update(state="cancelled", reason="cancelled")
    except solve_run.Stop as e:
        report.update(reason=str(e))
    except Exception as e:                                     # noqa: BLE001 - every failure gets its report
        report.update(reason=f"{type(e).__name__}: {e}")
        if files is not None:
            files.log(traceback.format_exc())
    finally:
        if report["state"] != "done" and out and os.path.exists(out) and os.path.getsize(out) == 0:
            os.remove(out)                                     # the reserved name, unused
        report["seconds"] = time.time() - report["started"]
        if files is not None:
            files.log(f"{report['state']}" + (f": {report['reason']}" if report["reason"] else ""))
            files.progress({"state": report["state"], "verdict": report["verdict"], "reason": report["reason"]})
            files.close()
        ws.write_report(args.run, report)
        ws.release_lock(args.run)
    sys.exit(0 if report["state"] == "done" else 1)


main()
