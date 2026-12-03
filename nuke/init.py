# Buffalo VFX Nuke - plugin paths
# ==============================
#
# STUDIO_NUKE_PLUGINPATH_2026_11_30
#
# Nuke reads init.py before menu.py, and plugin paths belong here: a node
# class has to be resolvable before anything tries to create one.
#
#   plugins/   the 18 LD_3DE4* / LD_OpenCV* lens-distortion DLLs. If this
#              folder is not on the plugin path, every 3DE4 entry in
#              menu.py fails with "unknown node class".
#   presets/   mmColorTarget's colorspace-transforms JSON and the Buffalo
#              camera presets. The gizmo looks its JSON up on the plugin
#              path, so the folder has to be on it.
#
# Three things this file does that the first version did not, each of which
# was a way for it to fail without saying so:
#
#   ABSOLUTE PATHS.  nuke.pluginAddPath("plugins") depends on Nuke
#       resolving a relative path against the file being executed. menu.py's
#       header already records the decision not to trust that for the icon;
#       the same applies here, and more so with the share mounted at
#       C:\Volumes\... on Windows.
#
#   scanForPlugins().  Nuke builds its node-class table by scanning the
#       plugin path. A path added later needs an explicit rescan before the
#       classes in it resolve.
#
#   IT PRINTS.  pluginAddPath is a no-op on a missing folder and reports
#       nothing, so a wrong path looked exactly like a working one. Now the
#       Script Editor gets one line per folder, with the file count.
#
# If the 3DE4 nodes are still unknown after this, the printed lines say
# which part failed. The fallback is to move the DLLs back to this folder,
# the config/nuke root, which is itself on NUKE_PATH and found them for
# free - tidiness is not worth a broken lens workflow.

import os
import traceback

import nuke

_HERE = os.path.dirname(os.path.abspath(__file__))


def _add(folder, pattern_note):
    path = os.path.join(_HERE, folder)
    if not os.path.isdir(path):
        print("[Buffalo VFX] plugin path MISSING: %s" % path)
        return
    try:
        count = len(os.listdir(path))
    except OSError:
        count = -1
    nuke.pluginAddPath(path)
    print("[Buffalo VFX] plugin path added: %s  (%d files, %s)"
          % (path, count, pattern_note))


_add("plugins", "LD_3DE4 lens distortion DLLs")
_add("presets", "mmColorTarget JSON, camera presets")

# Make the classes in the paths just added resolvable. Without this the
# DLLs are on the path but Nuke's node-class table does not know them.
try:
    nuke.scanForPlugins()
    print("[Buffalo VFX] scanForPlugins() done")
except Exception:
    print("[Buffalo VFX] scanForPlugins() failed:\n%s" % traceback.format_exc())
