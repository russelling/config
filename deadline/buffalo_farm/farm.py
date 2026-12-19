"""farm.py -- everything the Buffalo farm viewer knows about Deadline.

The viewer never talks to the farm any other way: every read and every action
is one `deadlinecommand` call on the artist's own machine, using the Deadline
client that is already installed and already connected (through the Remote
Connection Server). Nothing changes on the farm side.

Facts this is built on were read off a real client (BUFFALO-XL-01, Deadline
10.4.2.3, 2026-12-04) by deadline/probe_deadlinecommand.ps1:

  * `-Json <command>` prints one line: {"ok": true, "result": ...}.
  * `-Json -GetJobs` returns every job (77 jobs, 270 KB, 0.84 s).
  * `-Json -GetJobTasks <id>` returns {"ID", "PreTask", "Tasks": [...], "PostTask"}.
  * Errors print "Error: ..." and exit non-zero.
  * Job report paths are repository-relative and the client connects
    remotely, so report text is read with -ExecuteScriptNoGui (report_dump.py).

Status numbers seen on the farm: job 1/2/3/4, task 5/6. The rest come from
Deadline's documented JobStatus / TaskStatus enums.

Runs on Deadline's bundled Python (3.10), standard library only.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))

JOB_STATE = {0: "unknown", 1: "active", 2: "suspended", 3: "completed",
             4: "failed", 6: "pending"}
TASK_STATE = {1: "unknown", 2: "queued", 3: "suspended", 4: "rendering",
              5: "completed", 6: "failed", 8: "pending"}

SHOT_RE = re.compile(r"^(\d{3})_(\d{3})_(\d{4})")
JOB_ID_RE = re.compile(r"^[0-9a-fA-F]{24}$")
REPORT_MARK = "@@BUF_FARM_JSON@@"
REPORT_END = "@@BUF_FARM_END@@"

# No console window flashing up for every call when run under pythonw.
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class FarmError(Exception):
    """A deadlinecommand call failed; the message is shown to the artist."""


# ---------------------------------------------------------------- locating --

def find_deadlinecommand():
    override = os.environ.get("BUF_FARM_DEADLINECOMMAND")
    if override:
        return override
    candidates = []
    dl = os.environ.get("DEADLINE_PATH")
    if dl:
        candidates += [os.path.join(dl, "deadlinecommand.exe"),
                       os.path.join(dl, "deadlinecommand")]
    candidates += [
        r"C:\Program Files\Thinkbox\Deadline10\bin\deadlinecommand.exe",
        "/Applications/Thinkbox/Deadline10/Resources/deadlinecommand",
        "/opt/Thinkbox/Deadline10/bin/deadlinecommand",
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    found = shutil.which("deadlinecommand")
    if found:
        return found
    raise FarmError("Could not find deadlinecommand. Is the Deadline client "
                    "installed on this machine?")


_DC = None


def dc():
    global _DC
    if _DC is None:
        _DC = find_deadlinecommand()
    return _DC


# ----------------------------------------------------------------- running --

def run(args, timeout=120, env_extra=None):
    """Run deadlinecommand; return (exit code, stdout, stderr)."""
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    try:
        p = subprocess.run([dc()] + list(args), capture_output=True,
                           stdin=subprocess.DEVNULL, timeout=timeout, env=env,
                           creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise FarmError("deadlinecommand %s took longer than %ds"
                        % (args[0], timeout))
    except OSError as e:
        raise FarmError("Could not run deadlinecommand: %s" % e)
    return (p.returncode,
            p.stdout.decode("utf-8", "replace"),
            p.stderr.decode("utf-8", "replace"))


def run_json(args, timeout=120):
    code, out, err = run(["-Json"] + list(args), timeout)
    text = out.strip()
    start = text.find("{")
    if start < 0:
        raise FarmError("deadlinecommand %s: %s"
                        % (args[0], (text or err or "no output").strip()[:400]))
    try:
        data = json.loads(text[start:])
    except ValueError:
        raise FarmError("deadlinecommand %s returned unreadable output"
                        % args[0])
    if not data.get("ok", False):
        raise FarmError("deadlinecommand %s: %s"
                        % (args[0], data.get("result") or data))
    return data.get("result")


def _act(args):
    code, out, err = run(args)
    msg = (out.strip() or err.strip())
    if code != 0 or msg.lower().startswith("error"):
        raise FarmError("%s failed: %s" % (args[0].lstrip("-"),
                                            msg or "exit %s" % code))
    return msg


def _check_job_id(job_id):
    if not JOB_ID_RE.match(job_id or ""):
        raise FarmError("Not a Deadline job id: %r" % job_id)
    return job_id


# ------------------------------------------------------------------- shape --

def _date(s):
    if not s or s.startswith("0001-01-01"):
        return None
    return s


def _pct(s):
    try:
        return int(float(str(s).replace("%", "").strip()))
    except ValueError:
        return 0


def job_summary(j):
    p = j.get("Props") or {}
    name = p.get("Name") or ""
    title, _, writer = name.partition(" | ")
    m = SHOT_RE.match(p.get("Batch") or title)
    stat = j.get("Stat", 0)
    if stat == 1:
        state = "rendering" if j.get("RenderingChunks", 0) > 0 else "queued"
    else:
        state = JOB_STATE.get(stat, "unknown")
    plug_info = p.get("PlugInfo") or {}
    return {
        "id": j.get("_id"),
        "title": title.strip(),
        "writer": writer.strip(),
        "batch": p.get("Batch") or "",
        "shot": m.group(0) if m else "",
        "user": p.get("User") or "",
        "plugin": j.get("Plug") or "",
        "group": p.get("Grp") or "",
        "pool": p.get("Pool") or "",
        "priority": p.get("Pri"),
        "frames": p.get("Frames") or "",
        "chunk": p.get("Chunk"),
        "tasks": p.get("Tasks") or 0,
        "completed": j.get("CompletedChunks", 0),
        "queued": j.get("QueuedChunks", 0),
        "rendering": j.get("RenderingChunks", 0),
        "failed": j.get("FailedChunks", 0),
        "suspended": j.get("SuspendedChunks", 0),
        "pending": j.get("PendingChunks", 0),
        "errors": j.get("Errs", 0),
        "state": state,
        "submitted": _date(j.get("Date")),
        "started": _date(j.get("DateStart")),
        "finished": _date(j.get("DateComp")),
        "machine": j.get("Mach") or "",
        "comment": p.get("Cmmt") or "",
        "out_dirs": j.get("OutDir") or [],
        "out_files": j.get("OutFile") or [],
        "scene": plug_info.get("SceneFile") or "",
        "depends": len(p.get("Dep") or []),
    }


def task_summary(t):
    return {
        "id": t.get("TaskID"),
        "frames": t.get("Frames") or "",
        "worker": t.get("Slave") or "",
        "state": TASK_STATE.get(t.get("Stat"), "unknown"),
        "progress": _pct(t.get("Prog")),
        "errors": t.get("Errs", 0),
        "started": _date(t.get("StartRen")) or _date(t.get("Start")),
        "finished": _date(t.get("Comp")),
        "ram_peak": t.get("RamPeak", 0),
    }


# ------------------------------------------------------------------ reads --

_user = None
_jobs_cache = {"at": 0.0, "data": None}
_jobs_lock = threading.Lock()


def current_user():
    """The Deadline user this client submits as (falls back to the login)."""
    global _user
    if _user is None:
        try:
            code, out, _ = run(["-GetCurrentUserName"], timeout=60)
            name = out.strip().splitlines()[-1].strip() if out.strip() else ""
            if code != 0 or not name or name.lower().startswith("error"):
                raise FarmError(out)
            _user = name
        except FarmError:
            _user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    return _user


def list_jobs(max_age=3.0):
    """Every job on the farm, summarised. One call, cached for a few seconds
    so two windows refreshing together cost one deadlinecommand."""
    with _jobs_lock:
        now = time.time()
        if _jobs_cache["data"] is None or now - _jobs_cache["at"] > max_age:
            raw = run_json(["-GetJobs"], timeout=180) or []
            _jobs_cache["data"] = [job_summary(j) for j in raw]
            _jobs_cache["at"] = now
        return _jobs_cache["data"]


def forget_jobs():
    with _jobs_lock:
        _jobs_cache["data"] = None


def get_job(job_id):
    res = run_json(["-GetJob", _check_job_id(job_id)])
    if not res:
        raise FarmError("Job %s not found (deleted?)" % job_id)
    return job_summary(res[0])


def job_tasks(job_id):
    res = run_json(["-GetJobTasks", _check_job_id(job_id)]) or {}
    tasks = res.get("Tasks", []) if isinstance(res, dict) else res
    return [task_summary(t) for t in tasks]


# ---------------------------------------------------------------- actions --

def suspend(job_id):
    return _act(["-SuspendJob", _check_job_id(job_id)])


def resume(job_id):
    return _act(["-ResumeJob", _check_job_id(job_id)])


def requeue(job_id):
    return _act(["-RequeueJob", _check_job_id(job_id)])


def retry_failed(job_id):
    """Put a job's failed tasks back in the queue.

    A Failed job is resumed first (ResumeFailedJob); then any task still
    Failed is resumed with ResumeFailedJobTasks. Both are documented
    deadlinecommand verbs; the order means it works whether the job itself
    failed or only some of its tasks did."""
    _check_job_id(job_id)
    done = []
    if get_job(job_id)["state"] == "failed":
        _act(["-ResumeFailedJob", job_id])
        done.append("resumed job")
    failed = [str(t["id"]) for t in job_tasks(job_id) if t["state"] == "failed"]
    if failed:
        _act(["-ResumeFailedJobTasks", job_id, ",".join(failed)])
        done.append("retried %d task%s" % (len(failed), "" if len(failed) == 1 else "s"))
    return ", ".join(done) or "nothing was failed"


# Deadline's default top priority (Repository Options can raise it; this
# farm has not been checked). Artists are held lower so that one person
# cannot jump everybody's queue; wranglers (BUF_FARM_ANY_JOB=1) get the top.
TOP_PRIORITY = 100
ARTIST_MAX_PRIORITY = int(os.environ.get("BUF_FARM_ARTIST_MAX_PRIORITY") or 75)


def set_priority(job_id, value, highest=TOP_PRIORITY):
    """SetJobSetting <id> Priority <n>, then read the job back: a value the
    farm did not keep is reported, never assumed."""
    _check_job_id(job_id)
    try:
        v = int(value)
    except (TypeError, ValueError):
        raise FarmError("Priority must be a whole number")
    if not 0 <= v <= highest:
        raise FarmError("Priority must be between 0 and %d" % highest)
    _act(["-SetJobSetting", job_id, "Priority", str(v)])
    now = get_job(job_id)["priority"]
    if now != v:
        raise FarmError("Deadline kept priority at %s (asked for %d)" % (now, v))
    return "priority set to %d" % v


def requeue_task(job_id, task_id):
    return _act(["-RequeueJobTask", _check_job_id(job_id), str(int(task_id))])


ACTIONS = {
    "suspend": suspend,
    "resume": resume,
    "requeue": requeue,
    "retry_failed": retry_failed,
}


# ---------------------------------------------------------------- reports --

def reports(job_id, task_id=None, kind="error", limit=5):
    """Report text, read inside deadlinecommand by report_dump.py."""
    if kind not in ("error", "log", "all"):
        raise FarmError("Unknown report kind %r" % kind)
    env = {
        "BUF_FARM_JOB_ID": _check_job_id(job_id),
        "BUF_FARM_TASK_ID": "" if task_id in (None, "") else str(int(task_id)),
        "BUF_FARM_REPORT_KIND": kind,
        "BUF_FARM_MAX_REPORTS": str(int(limit)),
    }
    script = os.path.join(HERE, "report_dump.py")
    code, out, err = run(["-ExecuteScriptNoGui", script], timeout=180,
                         env_extra=env)
    start = out.find(REPORT_MARK)
    end = out.find(REPORT_END, start + 1)
    if start < 0 or end < 0:
        raise FarmError("Could not read reports (exit %s): %s"
                        % (code, (out + err).strip()[-600:] or "no output"))
    data = json.loads(out[start + len(REPORT_MARK):end])
    if not data.get("ok"):
        raise FarmError("Could not read reports: %s" % data.get("error"))
    return data


# ------------------------------------------------------------------ files --

def open_folder(path):
    """Open an output folder in Explorer/Finder. The folder must exist; a
    file path opens its folder."""
    if not path:
        raise FarmError("No path")
    path = os.path.normpath(path)
    if not os.path.isdir(path):
        parent = os.path.dirname(path)
        if os.path.isdir(parent):
            path = parent
        else:
            raise FarmError("Folder does not exist (yet): %s" % path)
    if os.name == "nt":
        os.startfile(path)  # noqa -- Windows only
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])
    return path
