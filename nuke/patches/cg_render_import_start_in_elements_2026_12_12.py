#!/usr/bin/env python3
"""cg_render_import: open the file dialog in the shot's render/elements/ folder.

    python3 cg_render_import_start_in_elements_2026_12_12.py            # dry run
    python3 cg_render_import_start_in_elements_2026_12_12.py --apply

Idempotent (marker STUDIO_CGRI_START_DIR_2026_12_12); each anchor must occur exactly once.
"""
import os
import sys

TOOL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "cg_render_import.py")
MARKER = "STUDIO_CGRI_START_DIR_2026_12_12"

PURE_ANCHOR = '''# --------------------------------------------------------------------------
# facility.json
'''
PURE_BLOCK = '''# %s -- where the file dialog opens.
ELEMENTS = "render/elements"


def shot_dir_from_path(path):
    """`.../shots/<episode>/<scene>/<shot>` from any path inside a shot, else None."""
    parts = (path or "").replace("\\\\", "/").split("/")
    for i in range(len(parts) - 4, -1, -1):
        if parts[i] == "shots" and all(parts[i + 1:i + 4]):
            return "/".join(parts[:i + 4])
    return None


def start_dir(shot_dirs, isdir=os.path.isdir):
    """First existing `<shot>/render/elements/`, else the first existing shot folder, else None."""
    shots = [d.rstrip("/") for d in shot_dirs if d]
    for d in shots:
        if isdir(d + "/" + ELEMENTS):
            return d + "/" + ELEMENTS + "/"
    for d in shots:
        if isdir(d):
            return d + "/"
    return None


''' % MARKER

NUKE_OLD = '''    path = _selected_read_path() or nuke.getFilename("%s: pick a beauty EXR" % TOOL, "*.exr") or ""
'''
NUKE_NEW = '''    path = _selected_read_path() or nuke.getFilename("%s: pick a beauty EXR" % TOOL, "*.exr",
                                                     default=_start_dir() or "") or ""
'''
HELPER_ANCHOR = '''def build_cg_render_import():
'''
HELPER = '''def _start_dir():
    """The shot's render/elements/: the shot folder from the root's project_directory (set by
    hooks/shot_workdir.py when a shot is opened through Flow), else from the script's path."""
    import nuke
    candidates = []
    try:
        candidates.append(nuke.root()["project_directory"].evaluate())
    except Exception:
        pass
    candidates.append(shot_dir_from_path(nuke.root().name()))
    return start_dir([shot_dir_from_path(c) or c for c in candidates if c])


'''

text = open(TOOL).read()
if MARKER in text:
    sys.exit("already applied: %s" % TOOL)
for a in (PURE_ANCHOR, NUKE_OLD, HELPER_ANCHOR):
    n = text.count(a)
    if n != 1:
        sys.exit("anchor found %d times (need 1): %r; nothing written" % (n, a[:50]))
new = text.replace(PURE_ANCHOR, PURE_BLOCK + PURE_ANCHOR)
new = new.replace(NUKE_OLD, NUKE_NEW).replace(HELPER_ANCHOR, HELPER + HELPER_ANCHOR)
compile(new, TOOL, "exec")
if "--apply" not in sys.argv:
    print("dry run OK: %s (+%d lines)" % (TOOL, new.count("\n") - text.count("\n")))
    sys.exit(0)
i = 1
while os.path.exists("%s.bak.%d" % (TOOL, i)):
    i += 1
open("%s.bak.%d" % (TOOL, i), "w").write(text)
open(TOOL, "w").write(new)
print("written %s (backup .bak.%d)" % (TOOL, i))
