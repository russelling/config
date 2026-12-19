"""Which EXRs a frame wrote, and the one rewrite of each after the frame (needs bpy). Design:
docs/designs/render-setup-overscan.md, Decision 5, and render-setup.md, Decision 14c.

After a frame, each file the frame wrote gets, in one rewrite: V-Ray's Cryptomatte entries (utility files;
`crypto_meta`) and, with overscan, the data and display windows (beauty and utility files; `exr`). Only files
whose state changed during the frame are touched. A file that cannot get its windows is set aside as
`<name>.no_overscan_window.exr`, so it is not mistaken for a good frame.
"""
import os
from pathlib import Path

import bpy

from . import apply, crypto_meta, exr, paths
from .overscan import windows as overscan_windows

ASIDE = ".no_overscan_window.exr"


def _view_layer_of(node):
    """The view layer the File Output reads from (through its Render Layers node)."""
    for sock in node.inputs:
        for link in sock.links:
            if link.from_node.bl_idname == "CompositorNodeRLayers":
                return link.from_node.layer
    return None


def frame_outputs(scene, frame, kinds=("utility",)):
    """The EXRs of `kinds` ("beauty", "utility") this scene writes for `frame` (absolute paths, existing or not).

    Nothing if compositing is off; skips muted File Outputs (Outputs toggle), File Outputs the artist unlinked
    from their Render Layers node, and view layers that do not render.
    """
    if not scene.render.use_compositing:
        return []
    stem = Path(bpy.data.filepath).stem
    files = []
    for node in apply.file_outputs(scene, kinds):
        layer = _view_layer_of(node)
        if node.mute or not layer or layer not in scene.view_layers or not scene.view_layers[layer].use:
            continue
        folder = os.path.normpath(bpy.path.abspath(paths.expand(node.directory, stem)))
        files.append(Path(folder) / paths.frame_file(paths.expand(node.file_name, stem), frame))
    return files


def file_state(path):
    """(mtime_ns, size) of `path`, or None if missing: compared before and after a frame, without clocks."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def written(files, before):
    """The `files` that exist and whose `file_state` differs from `before` ({path: state} taken before the frame),
    i.e. that the frame wrote. A file missing from `before` counts as written if it exists."""
    return [p for p in files if p.is_file() and file_state(p) != before.get(p)]


def _set_aside(path, reason):
    """Rename `path` to `<stem>.no_overscan_window.exr` (replacing one an earlier render left); the error line."""
    new = path.with_name(path.stem + ASIDE)
    try:
        os.replace(path, new)
    except OSError as e:
        return f"no display window in {path}: {reason}; could not rename it ({type(e).__name__}: {e})"
    return f"no display window in {path}: {reason}; renamed to {new.name}"


def finish(scene, frame, before=None, names=None, overscan=None):
    """The post-frame rewrite of the EXRs `frame` wrote. Returns (files rewritten, errors): a file that fails does
    not stop the others; `errors` has one complete line for each.

    `before` ({path: file_state} taken before the frame): only files whose state changed are considered; without
    it every existing file of the frame is. `names`: the result of `crypto_meta.scene_names` for the job, or None
    for no Cryptomatte entries (collected now if `overscan` is None too). `overscan`: None, or
    (W, H, sides): then beauty and utility files get the windows of `overscan.windows`, and a file whose picture
    is not the widened size, or that cannot be rewritten, is set aside.
    """
    kinds = ("utility",) if overscan is None else apply.FILE_KINDS
    files = [(p, kind) for kind in kinds for p in written(frame_outputs(scene, frame, (kind,)), before or {})]
    if not files:
        return [], []
    if names is None and overscan is None:
        names = crypto_meta.scene_names(scene)
    windows = size = None
    if overscan is not None:
        W, H, sides = overscan
        windows = overscan_windows(W, H, sides)
        size = (W + sides[0] + sides[1], H + sides[2] + sides[3])
    done, errors = [], []
    for path, kind in files:
        try:
            if size is not None and (got := exr.picture_size(path)) != size:
                if not before:          # no states from before the frame: this may be an older render's file
                    errors.append(f"no display window in {path}: picture is {got[0]}×{got[1]}, expected "
                                  f"{size[0]}×{size[1]}; left as it is")
                    continue
                errors.append(_set_aside(path, f"picture is {got[0]}×{got[1]}, expected {size[0]}×{size[1]}"))
                continue
            entries = crypto_meta.attributes(path, names)[1] if kind == "utility" and names is not None else {}
            if entries or windows:
                exr.rewrite(path, entries, "cryptomatte/" if entries else None, windows)
                done.append(path)
        except Exception as e:
            reason = f"{type(e).__name__}: {e}"
            errors.append(_set_aside(path, reason) if windows else f"no Cryptomatte metadata in {path}: {reason}")
    return done, errors
