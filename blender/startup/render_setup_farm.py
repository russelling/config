"""Switch the Render Setup add-on on for background renders (render farm nodes).

Deployed to the shared Blender folder's `startup/`. A Send to farm job tells the node's Blender where that folder
is (the job sets BLENDER_SYSTEM_SCRIPTS, `farm.blender_scripts` in facility.json), Blender runs every module in
its `startup/` on launch, and this one enables the add-on from the same folder's `addons/`. So no node has
anything installed, and every node runs the add-on version that is on the shared drive.

Only in background mode, and only for the session: an artist's Blender and its saved preferences are untouched.
The add-on's render handlers are what the farm needs: overscan, V-Ray's Cryptomatte names, and deleting the
placeholder file Blender writes for every frame. It never stops Blender starting.
"""
import os
import sys

import bpy

ADDON = "render_setup"
_LOG = "[Render Setup farm startup]"


def register():
    if not bpy.app.background:
        return
    try:
        import addon_utils
        if addon_utils.check(ADDON)[1]:
            return
        # Blender puts the add-on folders on the module path only after the startup modules have run.
        addons = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "addons")
        if addons not in sys.path:
            sys.path.append(addons)
        if addon_utils.enable(ADDON, default_set=False) is None:
            print(f"{_LOG} could not enable {ADDON} from {addons}")
        else:
            print(f"{_LOG} enabled the {ADDON} add-on from {addons}")
    except Exception as exc:
        print(f"{_LOG} could not enable {ADDON}: {type(exc).__name__}: {exc}")


def unregister():
    pass
