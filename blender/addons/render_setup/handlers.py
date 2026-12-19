"""Render handlers for scenes Apply set up (needs bpy; design Decision 14). Phase 4 calls `register_handlers()`
from the add-on's `register()`, so the add-on must be enabled wherever Blender renders (workstations and farm).

*   `render_init` (once per render job, before any frame), for a Render Setup of either engine: clear the
    reports of the last job, report why the setup is out of date (`apply.stale`) and mute the File Outputs of
    render layers deleted after Apply (`apply.mute_deleted`). For V-Ray: V-Ray renders
    one frame per Blender render call, so the compositor writes every frame (`engines.vray.prepare_render`, A3).
    Overscan (docs/designs/render-setup-overscan.md): restore a record a job left behind, then widen the
    resolution and cameras for this job (`overscan_apply.begin`) or report why not.
*   `render_write` (after Blender wrote the scene's own output for a frame, which an animation render always
    does): delete that file, and its folder once empty, if it is the placeholder Apply pointed the scene output at
    (Decision 9). Nothing uses it.
*   `render_complete` / `render_cancel`: restore what overscan changed, undo `prepare_render`, forget the job.
*   `load_post`, `undo_post`, `redo_post`, when no render job runs: restore what overscan recorded, so a file
    saved, or an undo step taken, during a render gets the artist's values back.

After each frame, for a scene Apply set up for V-Ray that still renders with V-Ray, or a job with overscan:

*   `render_pre` (before each frame): note the state (mtime, size) of the frame's beauty and utility EXRs.
    For V-Ray, once per job, if the utility files have Cryptomatte, collect the manifest names (it walks every
    instance) and report render layers without a depsgraph.
*   `render_post` (after each frame's File Outputs have written; A1): rewrite the EXRs whose state changed, i.e.
    that this frame wrote, once each (`frame_files.finish`): V-Ray's Cryptomatte metadata on the utility files,
    and overscan's display window on beauty and utility files. Then, for V-Ray, in the job's first frame that
    wrote files, report their empty passes (gate checklist item 4).

Errors never stop a render: every report is printed as `Render Setup: <text>` and kept on the scene
(`apply.get_render_errors`), where Phase 4's dialog shows them. In an interactive render Blender runs these
handlers on the render thread, so they never update a depsgraph (`crypto_meta.layer_depsgraphs`).
"""
import traceback
from pathlib import Path

import bpy

from . import apply, crypto_meta, engines, frame_files, overscan_apply, paths

ENGINE = "VRAY"
LIGHTING_PASSES = ("lighting", "gi")        # empty only when the render went wrong (A3, checklist item 4)
# Per render job: file path -> file_state before the frame; scene_names() of the job (None: not collected);
# whether the empty-pass report has run; the overscan_apply.Job of the job (None: no overscan).
_job = {"before": {}, "names": None, "checked": False, "overscan": None}


def _reset_job():
    _job.update(before={}, names=None, checked=False, overscan=None)


def _applies(scene):
    if scene is None or apply.get_applied(scene)[0] != ENGINE:
        return False
    vray = engines.get(ENGINE)
    return vray.available() and scene.render.engine == vray.engine_id()


def _report(scene, text):
    print(f"Render Setup: {text}")
    if scene is not None:
        apply.set_render_errors(scene, "\n".join(filter(None, (apply.get_render_errors(scene), text))))


def _guard(what):
    def wrap(func):
        def handler(scene, *_):
            try:
                func(scene)
            except Exception as e:
                traceback.print_exc()
                _report(scene, f"{what} failed (the render goes on): {type(e).__name__}: {e}")
        handler.__name__ = func.__name__
        return bpy.app.handlers.persistent(handler)
    return wrap


@_guard("starting the render job")
def on_job_start(scene):
    _reset_job()
    if scene is not None and apply.get_applied(scene)[0] and apply.get_render_errors(scene):
        apply.set_render_errors(scene, "")


@_guard("preparing overscan")
def on_overscan_init(scene):
    if scene is None:
        return
    overscan_apply.end(scene)                   # a record left by a job whose end handler never ran
    reason = overscan_apply.reason(scene)
    if reason == "":
        try:
            _job["overscan"] = overscan_apply.begin(scene)
        except Exception as e:
            _report(scene, f"No overscan: {type(e).__name__}: {e}")
    elif reason != overscan_apply.OFF:
        _report(scene, f"No overscan: {reason}")


@_guard("preparing the render")
def on_render_init(scene):
    if scene is None or not apply.get_applied(scene)[0]:
        return
    for message in apply.stale(scene):
        _report(scene, message)
    apply.mute_deleted(scene)
    if _applies(scene):
        engines.get(ENGINE).prepare_render(scene)


@_guard("noting the output files before the frame")
def on_render_pre(scene):
    _job["before"] = {}
    vray = _applies(scene)
    if not vray and not (_job["overscan"] and scene is not None and apply.get_applied(scene)[0]):
        return
    outputs = frame_files.frame_outputs(scene, scene.frame_current, apply.FILE_KINDS)
    _job["before"] = {p: frame_files.file_state(p) for p in outputs}
    if vray and outputs and _job["names"] is None and crypto_meta.has_crypto(scene):
        missing = crypto_meta.missing_depsgraphs(scene)
        if missing:
            _report(scene, "Cryptomatte manifest may lack instance names: view layers "
                           f"{', '.join(missing)} have no depsgraph")
        _job["names"] = crypto_meta.scene_names(scene)


@_guard("adding Cryptomatte metadata")
def on_render_post(scene):
    names = _job["names"] if _applies(scene) else None
    if names is None and _job["overscan"] is None:
        return
    done, errors = frame_files.finish(scene, scene.frame_current, _job["before"], names, _job["overscan"])
    action = "Cryptomatte metadata added to" if _job["overscan"] is None else "display window set in"
    for path in done:
        print(f"Render Setup: {action} {path}")
    for error in errors:
        _report(scene, error)


@_guard("checking for empty passes")
def on_render_post_check(scene):
    """The empty-pass report, once per job: on the files of the first frame that wrote any (Decision 14e)."""
    if not _applies(scene) or _job["checked"]:
        return
    written = frame_files.written(_job["before"], _job["before"])
    if not written:
        return
    _job["checked"] = True
    found = set()
    for path in written:
        try:
            empty = crypto_meta.empty_passes(path)
        except Exception as e:
            _report(scene, f"cannot check {path.name} for empty passes: {type(e).__name__}: {e}")
            continue
        if empty:
            found.update(empty)
            _report(scene, f"empty passes in {path.name}: {', '.join(empty)}")
    if found & set(LIGHTING_PASSES):
        _report(scene, "Lighting passes are empty: save the file, reopen it and render again.")
    elif found:
        _report(scene, "Passes for effects the scene lacks (caustics, SSS, ...) are expected to be empty.")


@_guard("deleting the scene's own output file")
def on_render_write(scene):
    """Delete the file Blender just wrote to the scene's own output, if that is Apply's placeholder: a file named
    after its `..._preview` folder. A path the artist set by hand since Apply is left alone."""
    if scene is None or not apply.get_applied(scene)[0]:
        return
    path = Path(bpy.path.abspath(scene.render.frame_path(frame=scene.frame_current)))
    folder = path.parent
    if not folder.name.endswith(paths.PREVIEW_SUFFIX) or not path.name.startswith(folder.name + "."):
        return
    path.unlink(missing_ok=True)
    try:
        folder.rmdir()              # only when it is empty
    except OSError:
        pass


@_guard("restoring after overscan")
def on_overscan_end(scene):
    if scene is not None:
        overscan_apply.end(scene)


@bpy.app.handlers.persistent
def on_file_change(*_):
    """After a file loads, or an undo or redo, outside a render job: restore every overscan record."""
    try:
        if not overscan_apply.render_running():
            for scene in bpy.data.scenes:
                overscan_apply.end(scene)
    except Exception as e:
        traceback.print_exc()
        print(f"Render Setup: restoring after overscan failed: {type(e).__name__}: {e}")


@_guard("finishing the render")
def on_render_end(scene):
    _reset_job()
    engines.get(ENGINE).finish_render()        # no-op unless prepare_render changed something


HANDLERS = (("render_init", on_job_start), ("render_init", on_overscan_init), ("render_init", on_render_init),
            ("render_pre", on_render_pre), ("render_post", on_render_post), ("render_post", on_render_post_check),
            ("render_write", on_render_write),
            ("render_complete", on_overscan_end), ("render_complete", on_render_end),
            ("render_cancel", on_overscan_end), ("render_cancel", on_render_end),
            ("load_post", on_file_change), ("undo_post", on_file_change), ("redo_post", on_file_change))


def _same(a, b):
    """True for the same handler, also across a reload of this module (which makes new function objects)."""
    return (getattr(a, "__module__", None), getattr(a, "__name__", None)) == (b.__module__, b.__name__)


def unregister_handlers():
    for name, func in HANDLERS:
        lst = getattr(bpy.app.handlers, name)
        lst[:] = [f for f in lst if not _same(f, func)]


def register_handlers():
    unregister_handlers()
    for name, func in HANDLERS:
        getattr(bpy.app.handlers, name).append(func)
