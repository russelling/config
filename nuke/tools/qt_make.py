"""
qt_make -- the "Make QT" button on the Flow Write node's Render tab.

An alternative to Send to Review that bakes the review QT on the artist's own
machine instead of waiting for qt_watcher. The watcher stays exactly as it
is; this is a second road to the same place.

    Send to Review   writes a flag; the Mac watcher bakes and files the QT.
    Make QT          bakes the QT here, in Nuke, and files it the same way:
                     same colour, slate and burn-ins (decided by the
                     watcher's own bake, see qt_make_plan), same ProRes /
                     DNx / H.264 files, same submission package and CSV
                     (the watcher's own buf code, see qt_make_package).

Use ONE of the two for a version, not both: both would deliver it, and the
second would replace the first's files and CSV row.

WHERE IT RUNS
-------------
1. In the background (normal): a second Nuke process in terminal mode, which
   takes a Nuke RENDER licence. The artist keeps working; a message pops up
   when the QT is filed. The studio has two render licences, shared with the
   farm.
2. In this session, if no render licence is free (the farm is using both),
   after asking. Nuke is busy until the QT is done.

As with Send to Review, the script is saved and versioned up once the bake
has started, so the next render cannot land on the frames being baked.

Wired onto the Render tab by farm_render.py (marker STUDIO_MAKE_QT_2026_12_18).
Button command:  __import__('tools.qt_make', fromlist=['make_qt']).make_qt()
2026-12-18.
"""

from __future__ import annotations

import datetime
import getpass
import json
import os
import subprocess
import sys
import tempfile
import time

import nuke

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import qt_make_job as job_mod          # noqa: E402
import qt_make_package as package_mod  # noqa: E402

TITLE = "Make QT"
START_WAIT_S = 60          # how long to wait for the background Nuke to start
POLL_MS = 5000
WORK_ROOT = os.path.join(tempfile.gettempdir(), "buf_make_qt")
_TIMERS = []               # keep Qt timers alive


def _log(msg):
    try:
        nuke.tprint("[qt_make] %s" % msg)
    except Exception:
        print("[qt_make] %s" % msg)


# ---------------------------------------------------------------------------
# The payload -- the same fields Send to Review puts in its flag
# ---------------------------------------------------------------------------

def build_payload(node, engine, rcc):
    """(payload, artist) for this WriteTank, or raise RuntimeError.

    Same steps as render_complete_callback.run_render_complete(), using its
    helpers, except the EXR pattern is resolved for THIS machine (the bake
    runs here, not on the Mac), and no flag is written.
    """
    ctx, tk, sg = engine.context, engine.sgtk, engine.shotgun
    wn_app = rcc._get_writenode_app(engine)
    if wn_app is None:
        raise RuntimeError("the Flow Write node app is not running")
    out_path = wn_app.get_node_render_path(node)
    if not out_path:
        raise RuntimeError("could not resolve this node's render path")
    template = tk.templates["ep_nuke_shot_render_work"]
    fields = template.get_fields(out_path, skip_keys=["SEQ"])
    pattern_fields = dict(fields, SEQ="%04d")
    exr_pattern = template.apply_fields(pattern_fields).replace("\\", "/")

    render_files = wn_app.get_node_render_files(node) or []
    first, last = rcc._frame_range_from_files(render_files, template)
    if first is None:
        first, last = rcc._frame_range_root()
    cut_in, cut_out = rcc._cut_range(sg, ctx.entity["id"]) if ctx.entity else (None, None)
    start_tc = rcc._read_embedded_start_tc(render_files, first, template)
    sg_user, user_source = rcc._flow_user(tk, sg)
    if sg_user:
        artist, user_id = sg_user.get("name") or sg_user.get("login") or "", sg_user["id"]
    else:
        artist, user_id = getpass.getuser(), None

    payload = {
        "project_id": ctx.project["id"] if ctx.project else None,
        "project_name": ctx.project["name"] if ctx.project else None,
        "entity_type": ctx.entity["type"] if ctx.entity else None,
        "entity_id": ctx.entity["id"] if ctx.entity else None,
        "shot_code": fields.get("Shot"),
        "episode": fields.get("Episode"),
        "scene": fields.get("Scene"),
        "step": fields.get("Step"),
        "vendor_code": fields.get("vendor_code") or "INH",
        "version": fields.get("version"),
        "output": fields.get("output"),
        "artist": artist,
        "user_id": user_id,
        "user_source": user_source,
        "date": datetime.datetime.now().strftime("%Y-%m-%d"),
        "frame_first": first,
        "frame_last": last,
        "start_timecode": start_tc,
        "cut_in": cut_in,
        "cut_out": cut_out,
        "exr_path_pattern": exr_pattern,
        "task_id": ctx.task["id"] if ctx.task else None,
        "source": "make_qt",
    }
    return payload, artist


def _roots(tk):
    """(project_root, native primary root, mac primary root)."""
    project_root = tk.project_path.replace("\\", "/")
    native = tk.roots["primary"].replace("\\", "/")
    try:
        mac = tk.pipeline_configuration.get_all_platform_data_roots()["primary"]["darwin"]
    except Exception:
        mac = None
    from qt_make_plan import MAC_PRIMARY_DEFAULT
    return project_root, native, (mac or MAC_PRIMARY_DEFAULT)


def build_job(payload, artist, tk, version_name):
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    # A fresh folder every time: a status file left by an earlier press in
    # the same second would otherwise read as this job having started.
    os.makedirs(WORK_ROOT, exist_ok=True)
    base = tempfile.mkdtemp(prefix="%s_%s_" % (version_name, stamp), dir=WORK_ROOT)
    project_root, native, mac = _roots(tk)
    return {
        "version_name": version_name,
        "payload": payload,
        "artist": artist,
        "project_root": project_root,
        "native_root": native,
        "mac_root": mac,
        "workdir": os.path.join(base, "work"),
        "status_path": os.path.join(base, "status.json"),
        "log_path": os.path.join(base, "make_qt.log"),
        "job_path": os.path.join(base, "job.json"),
        "created": stamp,
    }


# ---------------------------------------------------------------------------
# Background process
# ---------------------------------------------------------------------------

def _font_path():
    fonts = os.path.join(package_mod.pipeline_path(), "buf", "assets", "fonts", "fallback")
    return fonts if os.path.isdir(fonts) else None


def launch(job):
    """Start the background Nuke. Returns the Popen."""
    with open(job["job_path"], "w") as fh:
        json.dump(job, fh, indent=1)
    env = dict(os.environ)
    fonts = _font_path()
    if fonts:
        env["NUKE_FONT_PATH"] = os.pathsep.join(p for p in (fonts, env.get("NUKE_FONT_PATH")) if p)
    cmd = [nuke.EXE_PATH, "-t", os.path.join(HERE, "qt_make_job.py"), job["job_path"]]
    log = open(job["log_path"], "w")
    kwargs = {"stdout": log, "stderr": subprocess.STDOUT, "env": env,
              "cwd": os.path.dirname(job["job_path"])}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x08000000 | 0x00000200   # NO_WINDOW | NEW_PROCESS_GROUP
    _log("starting: %s" % " ".join('"%s"' % c for c in cmd))
    return subprocess.Popen(cmd, **kwargs)


def _read_status(job):
    try:
        with open(job["status_path"]) as fh:
            return json.load(fh)
    except Exception:
        return {}


def _log_tail(job, n=25):
    try:
        with open(job["log_path"], errors="replace") as fh:
            return "".join(fh.readlines()[-n:])
    except Exception:
        return ""


def wait_for_start(job, proc, timeout=START_WAIT_S):
    """'started', or ('failed', why, licence_problem). Shows a progress bar."""
    task = nuke.ProgressTask(TITLE)
    task.setMessage("Starting a background Nuke (render licence)...")
    try:
        t0 = time.time()
        while time.time() - t0 < timeout:
            if task.isCancelled():
                return ("cancelled", "", False)
            if _read_status(job).get("state"):
                return "started"
            code = proc.poll()
            if code is not None:
                tail = _log_tail(job)
                licence = "licen" in tail.lower() or "entitle" in tail.lower()
                return ("failed", "background Nuke exited (code %s)\n\n%s" % (code, tail[-1500:]), licence)
            task.setProgress(int(100 * (time.time() - t0) / timeout))
            time.sleep(0.5)
        return "slow"
    finally:
        del task


def watch(job, proc):
    """Pop a message when the background bake finishes."""
    try:
        from sgtk.platform.qt import QtCore, QtGui
    except Exception:
        _log("no Qt here; follow %s" % job["status_path"])
        return

    timer = QtCore.QTimer()
    _TIMERS.append(timer)

    def tick():
        st = _read_status(job)
        state = st.get("state")
        if state in ("done", "failed") or (proc.poll() is not None and state not in ("done", "failed")):
            timer.stop()
            _TIMERS.remove(timer)
            if state not in ("done", "failed"):
                st = {"state": "failed",
                      "message": "the background Nuke stopped without finishing\n\n" + _log_tail(job)[-1200:]}
            box = QtGui.QMessageBox(QtGui.QMessageBox.Information if st["state"] == "done"
                                    else QtGui.QMessageBox.Warning,
                                    TITLE, _report(job, st))
            box.setModal(False)
            box.show()
            _TIMERS.append(box)

    timer.timeout.connect(tick)
    timer.start(POLL_MS)


def _report(job, st):
    if st.get("state") == "done":
        lines = ["QT made: %s" % job["version_name"], "",
                 "Package: %s" % st.get("package", ""), ""]
        for codec, path in sorted((st.get("files") or {}).items()):
            lines.append("  %s  %s" % (codec, os.path.basename(path)))
    else:
        lines = ["Make QT FAILED for %s" % job["version_name"], "",
                 str(st.get("message", ""))]
    warn = [n for n in st.get("notes", []) if "WARNING" in n or "UNGRADED" in n
            or "NOT FOUND" in n or "Not the show look" in n]
    if warn or st.get("problems"):
        lines += ["", "Check:"] + ["  " + w for w in warn] + ["  " + p for p in st.get("problems", [])]
    lines += ["", "Log: %s" % job["log_path"]]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# The button
# ---------------------------------------------------------------------------

def make_qt():
    try:
        _make_qt(nuke.thisNode())
    except Exception as exc:
        import traceback
        _log(traceback.format_exc())
        nuke.message("%s failed:\n\n%s" % (TITLE, exc))


def _make_qt(node):
    import sgtk
    import render_complete_callback as rcc

    if node is None or node.Class() != "WriteTank":
        nuke.message("%s: run this from a Flow Write node." % TITLE)
        return
    engine = sgtk.platform.current_engine()
    if engine is None:
        nuke.message("%s: no Flow (SGTK) engine running." % TITLE)
        return
    wn_app = rcc._get_writenode_app(engine)
    files = wn_app.get_node_render_files(node) if wn_app else None
    if files == [] and rcc._is_repeat_after_version_up():
        return
    if files == []:
        nuke.message("%s: no rendered frames for this Write node yet.\n\n"
                     "Render it first, then press Make QT." % TITLE)
        return

    with nuke.root():
        payload, artist = build_payload(node, engine, rcc)

    dialog = rcc.RenderCompleteDialog(rcc._get_submitted_for_options(engine.shotgun))
    dialog.setWindowTitle("%s - %s" % (TITLE, os.path.basename(payload["exr_path_pattern"])))
    if not dialog.exec_():
        return
    values = dialog.values()
    payload["submitted_for"] = values["submitted_for"]
    payload["description"] = values["description"]

    flags, _m, sg, _s, _st = package_mod.import_buf()
    version_name = sg.version_code(flags.parse(payload, validate_now=False))
    job = build_job(payload, artist, engine.sgtk, version_name)

    proc = launch(job)
    started = wait_for_start(job, proc)
    if started in ("started", "slow"):
        note = _version_up(engine, rcc)
        watch(job, proc)
        nuke.message("%s: baking %s in the background.\n\nYou can keep working; "
                     "a message will say when it is filed.%s\n\n%s"
                     % (TITLE, version_name,
                        "\n\n(Still starting -- the licence is slow to come.)" if started == "slow" else "",
                        note))
        return
    if started[0] == "cancelled":
        try:
            proc.kill()
        except Exception:
            pass
        return

    why, licence = started[1], started[2]
    _log(why)
    ask = ("No Nuke render licence is free (the farm may be using both)."
           if licence else "The background Nuke did not start:\n\n%s" % why[-600:])
    if not nuke.ask("%s\n\nBake %s in THIS session instead?\n\nNuke will be "
                    "busy until the QT is done." % (ask, version_name)):
        return
    job["mode"] = "session"
    result = job_mod.run_job(job, log=_log)
    note = _version_up(engine, rcc) if result.get("state") == "done" else ""
    nuke.message(_report(job, result) + ("\n\n" + note if note else ""))


def _version_up(engine, rcc):
    """Save and version up, as Send to Review does."""
    try:
        return rcc._save_and_version_up(engine) or ""
    except Exception as exc:
        return "Could not version up the script: %s" % exc
