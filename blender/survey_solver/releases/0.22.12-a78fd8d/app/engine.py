"""The app's side of the engines (docs/designs/solve-split.md, The contract between the app and the solve engine): the
probe, starting a solve, following it through its files, cancelling it, a lost run, the runs list. No Qt: the window
polls a Run from a timer.

A run is followed through the camera workspace's files only (progress, heartbeat, report), never through the process
the app started, so a restarted app picks up a live run the same way.
"""
import json
import os
import subprocess
import tempfile
import time

from . import blender as blender_mod

CONTRACT = 1               # the engines' files this app reads (survey_solver.solve_track.workspace.CONTRACT)
CANCEL_KILL_S = 15         # a cancelled engine still beating after this long has its process tree killed
TAIL_BYTES = 4000          # of the stdout file, in a lost run's report


class Busy(Exception):
    """A solve is running on this camera: .run is it, picked up."""

    def __init__(self, run):
        super().__init__("a solve is running on this camera")
        self.run = run


class Engine:
    """One Blender and one add-on folder: the engines run with them."""

    def __init__(self, blender, addon):
        self.blender, self.addon = blender, addon
        self.workspace, self.jobs = blender_mod.load_addon(addon)
        if self.workspace.CONTRACT != CONTRACT:
            raise ValueError(f"the add-on at {addon} is {'newer' if self.workspace.CONTRACT > CONTRACT else 'older'} "
                             f"than the app (contract {self.workspace.CONTRACT}, the app's {CONTRACT}): update both")

    def command(self, name, blend, args):
        """The command line of engine name on blend (None: a factory scene)."""
        return [self.blender, "-b", "--factory-startup", "--python-exit-code", "1", *([blend] if blend else []),
                "--python", blender_mod.engine_script(self.addon, name), "--", *[str(a) for a in args]]

    def probe(self, blend, timeout=600):
        """What's in blend (engines/probe.py's JSON). Blocks: run it off the window's thread. Raises RuntimeError."""
        fd, out = tempfile.mkstemp(prefix="survey_probe_", suffix=".json")
        os.close(fd)
        try:
            r = subprocess.run(self.command("probe", blend, ["--out", out]), capture_output=True, text=True,
                               errors="replace", timeout=timeout, stdin=subprocess.DEVNULL, **self.jobs.new_group())
            if r.returncode != 0 or not os.path.getsize(out):
                raise RuntimeError(f"the probe failed on {blend} (exit {r.returncode}):\n"
                                   + (r.stdout + r.stderr)[-TAIL_BYTES:])
            with open(out, encoding="utf-8") as f:
                info = json.load(f)
        finally:
            os.remove(out)
        if info.get("contract") != CONTRACT:
            raise RuntimeError(f"the probe speaks contract {info.get('contract')}, the app {CONTRACT}: update both")
        return info

    def create(self, plate, lidar, out, sensor, focal=None, fps=24.0, timeout=1800):
        """A new lineup file at out from one plate frame and the survey geo (engines/create.py): its info {blend,
        camera, scene, frames, resolution, lidar_faces, lidar_size_m}. Blocks: run it off the window's thread. Raises
        RuntimeError with the engine's reason."""
        camera = self.workspace.name(self.workspace.LINEUP_CAMERA, shot=self.workspace.shot_name(plate))
        fd, info_path = tempfile.mkstemp(prefix="survey_create_", suffix=".json")
        os.close(fd)
        args = ["--plate", plate, "--lidar", lidar, "--sensor", sensor, "--fps", fps, "--camera", camera,
                "--out", out, "--info", info_path] + (["--focal", focal] if focal else [])
        try:
            r = subprocess.run(self.command("create", None, args), capture_output=True, text=True, errors="replace",
                               timeout=timeout, stdin=subprocess.DEVNULL, cwd=os.path.dirname(os.path.abspath(out)),
                               **self.jobs.new_group())
            info = _read_json(info_path)
        finally:
            os.remove(info_path)
        if r.returncode != 0 or not info:
            text = (r.stdout + r.stderr).strip().splitlines()
            reason = next((ln for ln in reversed(text) if ln and not ln.startswith(("Blender quit", "Error: Not freed"))),
                          f"exit {r.returncode}")
            raise RuntimeError(f"Create Lineups failed: {reason}\n\n" + "\n".join(text[-30:]))
        return info

    def workspace_of(self, blend, camera):
        return self.workspace.Workspace(blend, camera)

    def live(self, blend, camera):
        """The run holding this camera's lock, picked up and polled once; None if there is none (or it had ended:
        a dead lock is cleared by that poll, writing the lost report)."""
        ws = self.workspace_of(blend, camera)
        owner = ws.lock_owner()
        if not owner or not owner.get("token"):
            return None
        run = Run(self, ws, owner["token"], owner)
        run.poll()
        return run if run.state == "running" else None

    def start(self, blend, scene, camera, plates=None, smooth=()):
        """A new solve of blend's camera, as saved. Raises Busy with the live run, or RuntimeError if Blender didn't
        start (the lock removed again)."""
        live = self.live(blend, camera)
        if live is not None:
            raise Busy(live)
        ws = self.workspace_of(blend, camera)
        token = self.workspace.run_id()
        record = {"contract": CONTRACT, "token": token, "app_pid": os.getpid(), "started": time.time(),
                  "blend": os.path.abspath(blend), "scene": scene, "camera": camera}
        if not ws.take_lock(record):
            live = self.live(blend, camera)
            raise Busy(live) if live else RuntimeError(f"couldn't take the lock {ws.path(self.workspace.LOCK)}")
        args = ["--scene", scene, "--camera", camera, "--run", token]
        if plates:
            args += ["--plates", plates]
        if smooth:
            args += ["--smooth", ",".join(f"{a}-{b}" for a, b in smooth)]
        os.makedirs(ws.path(self.workspace.REPORTS), exist_ok=True)
        job = self.jobs.Job(self.command("solve", blend, args), os.path.dirname(os.path.abspath(blend)),
                            ws.run_file(self.workspace.STDOUT, token), label="Blender")
        try:
            job.start()
        except OSError as e:
            ws.release_lock(token)
            raise RuntimeError(f"Blender didn't start ({self.blender}): {e}") from e
        return Run(self, ws, token, record, job)

    def runs(self, blend, camera):
        """This camera's reports, newest first: [{token, state, verdict, started, seconds, solve_file, log, stale,
        old, path, report}]. stale: the lineup file changed since the run read it; old: from before the contract."""
        ws = self.workspace_of(blend, camera)
        folder = ws.path(self.workspace.REPORTS)
        try:
            names = os.listdir(folder)
        except OSError:
            return []
        try:
            blend_mtime = os.path.getmtime(blend)
        except OSError:
            blend_mtime = None
        out = []
        for n in names:
            token, ext = os.path.splitext(n)
            if ext != ".json" or "." in token:                 # <token>.json only (not .engine.json and the like)
                continue
            path = os.path.join(folder, n)
            report = _read_json(path)
            if not isinstance(report, dict):
                continue
            old = "contract" not in report
            seen = report.get("blend_mtime")
            out.append({"token": token, "state": report.get("state"), "verdict": report.get("verdict"),
                        "started": report.get("started") or os.path.getmtime(path), "seconds": report.get("seconds"),
                        "solve_file": report.get("solve_file"), "log": report.get("log") or ws.run_log(token),
                        "reason": report.get("reason"), "old": old, "path": path, "report": report,
                        "stale": bool(not old and seen and blend_mtime and blend_mtime > seen + 1e-3)})
        return sorted(out, key=lambda r: r["started"] or 0, reverse=True)


class Run:
    """One solve, followed through its files. poll() reads what's new (progress lines into .view, the end); state:
    running, done, failed, cancelled or lost; report: the report once there is one."""

    def __init__(self, engine, ws, token, lock=None, job=None):
        self.engine, self.ws, self.token, self.lock, self.job = engine, ws, token, lock or {}, job
        w = engine.workspace
        self.paths = {k: ws.run_file(t, token) for k, t in (("progress", w.PROGRESS), ("engine", w.ENGINE),
                                                              ("cancel", w.CANCEL), ("stdout", w.STDOUT))}
        self.paths["report"], self.paths["log"] = ws.report(token), ws.run_log(token)
        self.state, self.reason, self.report = "running", None, None
        self.view = View()
        self.cancel_at = None
        self._read = {"progress": 0, "log": 0}
        self._partial = ""

    # Following

    def poll(self):
        """New progress lines (already fed to .view). Ends the run when its report is there, when the engine exited
        without one, or when it's lost."""
        lines = self._new_lines()
        if self.state != "running":
            return lines
        report = _read_json(self.paths["report"])
        exited = self.job is not None and self.job.poll().state != "running"
        if report is None and exited:
            report = _read_json(self.paths["report"])
            if report is None:
                report = self._lost(f"Blender exited (code {self.job.returncode}) without writing the report")
        if report is None:
            why = self._why_lost()
            if why:
                report = self._lost(why)
        if report is not None:
            lines += self._new_lines()
            self._end(report)
        elif self.cancel_at is not None and time.time() - self.cancel_at > CANCEL_KILL_S and self.alive():
            pid = (_read_json(self.paths["engine"]) or {}).get("pid")
            self.engine.jobs.kill_tree(pid)                    # the pid only while its heartbeat is fresh
            self.cancel_at = None
        return lines

    def new_log(self):
        """The run log's text written since the last call."""
        return self._tail("log")

    def alive(self):
        age = self.ws.heartbeat_age(self.token)
        return age is not None and age < self.engine.workspace.ALIVE_S

    def cancel(self):
        """Ask the engine to stop (the cancel file); it reports cancelled. Still beating CANCEL_KILL_S later: killed."""
        if self.state != "running":
            return
        os.makedirs(os.path.dirname(self.paths["cancel"]), exist_ok=True)
        open(self.paths["cancel"], "w").close()
        self.cancel_at = time.time()

    def stdout_tail(self):
        try:
            with open(self.paths["stdout"], "rb") as f:
                f.seek(max(0, os.path.getsize(self.paths["stdout"]) - TAIL_BYTES))
                return f.read().decode(errors="replace")
        except OSError:
            return ""

    # Inside

    def _new_lines(self):
        text = self._partial + self._tail("progress")
        parts = text.split("\n")
        self._partial = parts.pop()
        lines = []
        for p in parts:
            try:
                line = json.loads(p)
            except ValueError:
                continue
            lines.append(line)
            self.view.feed(line)
        if self.state == "running" and self.view.contract not in (None, CONTRACT):
            self._end({"state": "failed", "verdict": "failed",
                       "reason": f"the engine speaks contract {self.view.contract}, the app {CONTRACT}"})
        return lines

    def _tail(self, which):
        try:
            with open(self.paths[which], "rb") as f:
                f.seek(self._read[which])
                chunk = f.read()
        except OSError:
            return ""
        if which == "progress" and not chunk.endswith(b"\n"):  # a half-written line waits for the next read
            cut = chunk.rfind(b"\n") + 1
            chunk = chunk[:cut]
        self._read[which] += len(chunk)
        return chunk.decode("utf-8", errors="replace").replace("\r", "")   # Windows line ends: one line each

    def _why_lost(self):
        """Why this run is lost (no report, its heartbeat over LOST_S old, or none LOST_S after the lock), or None."""
        lost_s = self.engine.workspace.LOST_S
        age = self.ws.heartbeat_age(self.token)
        if age is not None:
            return f"the engine stopped beating {age:.0f} s ago" if age > lost_s else None
        started = self.lock.get("started")
        if started is None:
            return "no lock, heartbeat or report"
        since = time.time() - started
        return f"the engine never started beating ({since:.0f} s)" if since > lost_s else None

    def _lost(self, why):
        """The lost report, written exclusively (two app windows can't both): the one there if another wrote it."""
        report = {"contract": CONTRACT, "token": self.token, "state": "lost", "verdict": "failed",
                  "reason": why, "stdout_tail": self.stdout_tail(), "solve_file": None, "log": self.paths["log"],
                  "blend": self.lock.get("blend"), "scene": self.lock.get("scene"), "camera": self.lock.get("camera"),
                  "started": self.lock.get("started"), "seconds": time.time() - (self.lock.get("started") or time.time())}
        os.makedirs(os.path.dirname(self.paths["report"]), exist_ok=True)
        try:
            fd = os.open(self.paths["report"], os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return _read_json(self.paths["report"]) or report
        with os.fdopen(fd, "w") as f:
            json.dump(report, f, indent=1)
        return report

    def _end(self, report):
        self.report = report
        self.state = report.get("state") or "failed"
        self.reason = report.get("reason")
        self.view.ended(report)
        self.ws.release_lock(self.token)                       # the engine's job; a lost or crashed run's, the app's


class View:
    """What a run's progress lines say so far, for the window: frames [first, last]; frame_state {frame: state};
    stages {name: {state, count, total, status}}; runs {name: {frame: spots}}; path {name: [(frame, C)]};
    refine {reach: {frame: spots}}, the Refine stage's rounds; mended (name, [C]): the whole path after the latest
    stage or Refine round, or None;
    sections [line]; t (seconds into the run); then the report's per_frame and cameras when it ends."""

    def __init__(self):
        self.contract = None
        self.frames = None
        self.frame_state, self.stages, self.runs, self.path, self.sections = {}, {}, {}, {}, []
        self.refine, self.mended = {}, None
        self.t = 0.0
        self.per_frame, self.cameras, self.end = None, None, None

    def feed(self, line):
        self.t = max(self.t, line.get("t", 0.0))
        if "contract" in line:
            self.contract, self.frames = line["contract"], line.get("frames")
        if isinstance(line.get("frames"), dict):
            self.frame_state.update({int(f): s for f, s in line["frames"].items()})
        if "stage" in line:
            rec = self.stages.setdefault(line["stage"], {})
            rec.update({k: line[k] for k in ("state", "count", "total", "status") if k in line})
        if "run" in line:
            self.runs.setdefault(line["run"], {})[line["frame"]] = line.get("spots")
            if "C" in line:
                self.path.setdefault(line["run"], []).append((line["frame"], line["C"]))
        if "path" in line:
            self.mended = (line["path"], line["C"])
        if "refine" in line:
            self.refine.setdefault(line["refine"], {})[line["frame"]] = line.get("spots")
        if "section" in line:
            self.sections.append(line)

    def ended(self, report):
        self.end = report
        self.per_frame, self.cameras = report.get("per_frame"), report.get("cameras")
        if self.frames is None and report.get("frames"):
            self.frames = report["frames"]


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def solve_refusals(probe, scene, camera, plates=None):
    """Why Solve can't start on probe's scene and camera (docs/designs/solve-split.md, The probe engine): [reason].
    plates: the plates pattern the user gave, when the probe couldn't find them."""
    why = []
    if not probe.get("survey_core"):
        why.append(probe.get("survey_core_reason") or "survey_core isn't installed: Build Libraries in Blender "
                   "(Survey Solver's preferences)")
    sc = next((s for s in probe.get("scenes", []) if s["name"] == scene), None)
    if sc is None:
        return why + [f"no scene {scene}"]
    if not sc.get("lidar"):
        why.append("no Lidar collection set in the Survey tab")
    elif not sc.get("lidar_faces"):
        why.append("the Lidar collection holds no mesh with faces: mesh the point cloud first")
    cam = next((c for c in sc.get("cameras", []) if c["name"] == camera), None)
    if cam is None:
        return why + [f"no camera {camera} with lineups in {scene}"]
    if cam.get("keys", 0) < 2:
        why.append(f"{cam.get('keys', 0)} lineups on {camera}: line up two or more frames")
    if cam.get("plate") is None:
        why.append(f"{camera} has no plate")
    elif cam.get("plates_found") is None and not plates:
        why.append(f"plates not found at {cam['plate']}: give their folder")
    return why
