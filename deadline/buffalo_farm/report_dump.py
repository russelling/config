"""report_dump.py -- runs INSIDE deadlinecommand, never on its own.

    deadlinecommand -ExecuteScriptNoGui report_dump.py

Prints the text of a job's reports as one JSON blob between markers, for the
Buffalo farm viewer. Needed because this studio's clients connect through a
Remote Connection Server: `-GetJobErrorReportFilenames` lists
repository-relative .bz2 paths that no workstation can open, so the text has
to come through Deadline's own scripting API.

Read-only. Arguments arrive as environment variables (set by farm.reports):
    BUF_FARM_JOB_ID        job id (required)
    BUF_FARM_TASK_ID       only reports for this task ('' = all tasks)
    BUF_FARM_REPORT_KIND   error | log | all
    BUF_FARM_MAX_REPORTS   newest N reports (default 5)

RepositoryUtils.GetJobReports / GetJobReportLog are the calls Thinkbox staff
point to on their forum. Everything else is read defensively with getattr,
and failures are returned as text, so a mismatch shows up in the viewer
rather than as a crash.
"""

import json
import os

MARK = "@@BUF_FARM_JSON@@"
END = "@@BUF_FARM_END@@"
MAX_CHARS = 200000

GETTERS = {"error": "GetErrorReports", "log": "GetLogReports",
           "all": "GetAllReports"}
FIELDS = ("ReportType", "ReportTaskID", "ReportSlaveName", "ReportMessage",
          "ReportDateTime", "ReportPluginName", "ReportID")


def _emit(obj):
    print(MARK + json.dumps(obj) + END)


def _collect():
    from Deadline.Scripting import RepositoryUtils

    job_id = os.environ.get("BUF_FARM_JOB_ID", "")
    task_id = os.environ.get("BUF_FARM_TASK_ID", "")
    kind = os.environ.get("BUF_FARM_REPORT_KIND", "error")
    limit = int(os.environ.get("BUF_FARM_MAX_REPORTS", "5") or 5)

    coll = RepositoryUtils.GetJobReports(job_id)
    if coll is None:
        return {"ok": False, "error": "No reports object for job %s" % job_id}
    getter = getattr(coll, GETTERS.get(kind, "GetAllReports"), None)
    if getter is None:
        names = [n for n in dir(coll) if n.startswith("Get")]
        return {"ok": False,
                "error": "Report collection has no %s (has: %s)"
                         % (GETTERS.get(kind), ", ".join(names))}
    reps = list(getter() or [])
    total = len(reps)
    if task_id != "":
        reps = [r for r in reps
                if str(getattr(r, "ReportTaskID", "")).strip() == task_id]
    matched = len(reps)
    reps = reps[-limit:][::-1]  # newest first, assuming oldest-first order

    out = []
    for r in reps:
        item = {}
        for f in FIELDS:
            v = getattr(r, f, None)
            item[f] = None if v is None else str(v)
        try:
            text = RepositoryUtils.GetJobReportLog(r) or ""
        except Exception as e:  # some report kinds may have no log body
            text = ""
            item["log_error"] = "%s: %s" % (type(e).__name__, e)
        text = str(text)
        if len(text) > MAX_CHARS:
            text = "[... %d earlier characters cut ...]\n" % (len(text) - MAX_CHARS) + text[-MAX_CHARS:]
        item["text"] = text
        out.append(item)
    return {"ok": True, "kind": kind, "total": total, "matched": matched,
            "reports": out}


def __main__(*args):
    try:
        _emit(_collect())
    except Exception as e:
        _emit({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})
