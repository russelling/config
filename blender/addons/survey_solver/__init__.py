"""Survey Solver from the facility share: a stand-in, written by tools/deploy.py (don't edit). It loads the release named in
../../survey_solver/current.txt; bl_info is that release's, for Blender's add-on list."""
bl_info = {
    "name": "Survey Solver",
    "author": "AuraFX",
    "version": (0, 22, 12),
    "blender": (5, 2, 0),
    "location": "3D Viewport > Sidebar > Survey",
    "description": "Line a camera up to a plate: pins on lidar and perspective lines; solve and keyframe",
    "category": "Camera",
}

import os as _os

_home = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))), "survey_solver")
with open(_os.path.join(_home, "current.txt"), encoding="utf-8") as _f:
    _real = _os.path.join(_home, "releases", _f.read().strip(), "survey_solver")
__path__ = [_real]                     # the add-on's modules come from the release
__file__ = _os.path.join(_real, "__init__.py")
with open(__file__, encoding="utf-8") as _f:
    exec(compile(_f.read(), __file__, "exec"))
