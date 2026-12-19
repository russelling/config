"""
qt_make_job -- one Make QT bake, start to finish.

Runs either

  * in the BACKGROUND, as its own Nuke process (normal case):
        <Nuke> -t qt_make_job.py <job.json>
    A terminal-mode Nuke takes a Nuke RENDER licence, not the artist's
    interactive one, so the artist carries on working. The studio has two
    render licences, shared with the farm; if the farm holds both, this
    process cannot start and Make QT offers to bake in the session instead.
  * IN THE SESSION, from qt_make.make_qt(), when no render licence is free.
    The graph is built inside a temporary Group and deleted afterwards, so
    the artist's script is left as it was.

Either way it reports through a status file (job["status_path"]) that the
session polls:

    {"state": "running" | "rendering" | "packaging" | "done" | "failed",
     "message": ..., "package": ..., "files": {...}, "notes": [...],
     "problems": [...], "updated": ...}

The job file is written by qt_make.py; see build_job() there.
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
import socket
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import qt_make_plan as plan_mod        # noqa: E402
import qt_make_package as package_mod  # noqa: E402


def write_status(path, **fields):
    if not path:
        return
    fields["updated"] = datetime.datetime.now().isoformat(timespec="seconds")
    try:
        old = json.load(open(path)) if os.path.exists(path) else {}
    except Exception:
        old = {}
    old.update(fields)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(old, fh, indent=1)
    os.replace(tmp, path)


def nuke_meta(path):
    """What the bake reads with `oiiotool --info -v`, read with a Read node."""
    import nuke
    r = nuke.nodes.Read(file=path.replace("\\", "/"))
    try:
        fmt = r.format()
        md = r.metadata() or {}
        lens = None
        for k, v in md.items():
            if k.lower().replace("_", "").endswith("lenssqueezefactor"):
                lens = _positive(v)
        tc = md.get("input/timecode") or md.get("exr/timeCode")
        return {"width": fmt.width(), "height": fmt.height(),
                "par": fmt.pixelAspect() or 1.0, "lens_squeeze": lens,
                "timecode": str(tc) if tc else None}
    finally:
        nuke.delete(r)


def _positive(value):
    text = str(value).split("(")[0].strip().strip('"')
    try:
        if "/" in text:
            a, b = text.split("/", 1)
            v = float(a) / float(b)
        else:
            v = float(text)
    except (ValueError, ZeroDivisionError):
        return None
    return v if v > 0 else None


def _share_status():
    """qt_status.py from the watcher's scripts folder (beside the bake), so
    Make QT writes the same status files the watcher does and Buffalo Farm
    shows both. None if it cannot be found; status is a courtesy."""
    try:
        bake_dir = os.path.dirname(plan_mod.find_bake())
        if bake_dir not in sys.path:
            sys.path.append(bake_dir)
        import qt_status
        return qt_status
    except Exception:
        return None


_STATE_FOR_SHARE = {"running": "baking", "rendering": "baking", "packaging": "packaging",
                    "done": "done", "failed": "failed"}


def run_job(job, log=print):
    """Bake, then file. Returns the final status dict. Raises nothing: every
    failure is reported in the status."""
    import nuke
    import qt_make_graph as graph_mod

    status_path = job.get("status_path")
    workdir = job["workdir"]
    os.makedirs(workdir, exist_ok=True)
    result = {"notes": [], "problems": []}

    qs = _share_status()
    payload = job.get("payload") or {}
    who = {"artist": job.get("artist") or payload.get("artist") or "",
           "shot": payload.get("shot_code") or "", "version": payload.get("version")}

    def say(state, message, **extra):
        log("[qt_make] %s: %s" % (state, message))
        result.update(extra, state=state, message=message)
        write_status(status_path, **dict(result))
        if qs is not None:
            share = dict(who, state=_STATE_FOR_SHARE.get(state, state),
                         stage={"running": "planning", "rendering": "rendering"}.get(state, state),
                         message=message if state in ("failed", "done") else "")
            if extra.get("package"):
                share["package"] = os.path.basename(extra["package"])
            qs.update(job["version_name"], "make_qt", **share)

    group = None
    graph = None
    try:
        say("running", "planning %s" % job["version_name"],
            host=socket.gethostname(),
            pid=os.getpid(), mode=job.get("mode", "background"))
        if job.get("mode") == "session":
            group = nuke.nodes.Group(name="BUF_MakeQT_tmp")
            group.begin()
        m = plan_mod.load_bake(nuke_meta, mac_root=job["mac_root"],
                               native_root=job["native_root"])
        plan = plan_mod.make_plan(job["payload"], m, workdir)
        result["notes"] = plan["notes"]

        g, out = graph_mod.build(plan)
        graph = g
        stem = job["version_name"]
        files = {"prores": os.path.join(workdir, stem + ".mov"),
                 "dnx": os.path.join(workdir, stem + "_dnx.mov"),
                 "h264": os.path.join(workdir, stem + ".mp4")}
        writes = {}
        for codec in ("prores", "dnx", "h264"):
            if codec == "h264" and not plan["review_proxy"]:
                continue
            try:
                writes[codec] = graph_mod.make_write(g, out, codec, files[codec],
                                                     plan["playback_fps"])
            except graph_mod.GraphError as exc:
                if codec == "prores":
                    raise
                result["problems"].append("%s skipped: %s" % (codec, exc))
        start = plan["start_frame"]
        result["problems"].extend(p for p in g.problems if p not in result["problems"])
        # Diagnostics (2026-12-18, slate thumbnails empty): sample the slate
        # chain at the slate frame, and keep the graph as a .nk.
        if plan["slate"]:
            log("[qt_make] slate probes at frame %d:" % plan["slate_frame"])
            for line in graph_mod.debug_report(g, plan["slate_frame"]):
                log("[qt_make]   " + line)
        if job.get("mode") != "session":
            try:
                nuke.scriptSaveAs(os.path.join(os.path.dirname(workdir), "make_qt_graph.nk"), overwrite=1)
            except Exception as exc:
                log("[qt_make] could not save the graph: %s" % exc)
        say("rendering", "%d frames (%d-%d)%s" % (
            plan["last"] - start + 1, start, plan["last"],
            ", slate on %d" % start if plan["slate"] else ""))
        progress = None
        if qs is not None:
            progress = qs.Progress(job["version_name"], plan["last"] - start + 1,
                                   source="make_qt", stage="rendering")
        graph_mod.render(list(writes.values()), start, plan["last"],
                         on_frame=progress.tick if progress else None,
                         count_node=writes.get("prores"))

        made = {c: files[c] for c in writes if os.path.isfile(files[c])}
        if "prores" not in made:
            raise RuntimeError("the ProRes render produced no file")
        if "dnx" in made:
            # Nuke writes DNx frames at odd byte offsets, which QuickTime
            # Player's DNx decoder shows as black (qt_make_mov explains how
            # this was found). Re-lay the file with aligned samples.
            # A failure here keeps Nuke's file (Nuke, Resolve and Avid read
            # it) and says so, rather than costing the artist the whole QT.
            import qt_make_mov
            try:
                n = qt_make_mov.realign(made["dnx"], log=log)
                if n:
                    result["notes"].append("DNx: %d samples realigned so QuickTime Player plays it" % n)
            except Exception as exc:
                result["problems"].append("DNx not realigned (%s): it will show black in "
                                          "QuickTime Player; Nuke/Resolve/Avid read it" % exc)
        say("packaging", "filing into today's submission package")
        filed = package_mod.deliver(job["payload"], made, artist=job.get("artist"),
                                    root=job["project_root"], log=log)
        say("done", "%s in %s" % (filed["version_code"],
                                  os.path.basename(filed["package"])),
            package=filed["package"], csv=filed["csv"], files=filed["paths"])
    except Exception as exc:
        result["traceback"] = traceback.format_exc()
        if graph is not None:
            result["problems"].extend(p for p in graph.problems if p not in result["problems"])
        say("failed", "%s: %s" % (type(exc).__name__, exc))
    finally:
        if group is not None:
            try:
                group.end()
            except Exception:
                pass
            try:
                nuke.delete(group)
            except Exception:
                pass
        if result.get("state") == "done":
            shutil.rmtree(workdir, ignore_errors=True)
        _copy_logs_to_share(job, qs, log)
    return result


def _copy_logs_to_share(job, qs, log):
    """Copy this bake's log and graph to <logs>/make_qt/ on the share, so a
    problem can be looked at without the artist's machine. Never raises."""
    try:
        if qs is None:
            return
        dest = os.path.join(os.path.dirname(qs.status_dir()), "make_qt")
        os.makedirs(dest, exist_ok=True)
        stem = "%s_%s_%s" % (job["version_name"], job.get("created", ""), socket.gethostname())
        base = os.path.dirname(job.get("status_path") or "")
        for name, ext in (("make_qt.log", ".log"), ("make_qt_graph.nk", ".nk"), ("status.json", ".status.json")):
            src = os.path.join(base, name)
            if os.path.isfile(src):
                shutil.copyfile(src, os.path.join(dest, stem + ext))
    except Exception as exc:
        log("[qt_make] could not copy logs to the share: %s" % exc)


def main(argv):
    if len(argv) < 2:
        print("usage: nuke -t qt_make_job.py <job.json>")
        return 2
    with open(argv[1]) as fh:
        job = json.load(fh)
    result = run_job(job)
    return 0 if result.get("state") == "done" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
