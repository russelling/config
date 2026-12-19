"""Survey Solver: solve a camera to an undistorted plate from pins placed on the plate and on lidar geometry. Each
solve keyframes the camera on its frame, so a shot can be lined up frame by frame where it is needed.

    camera_math projection, rays, rotations, pixel conventions (numpy only)
    solve       pure: pose + focal from 2D-3D pins (numpy only, testable with any Python)
    pick        Blender's camera to and from camera_math's, plate <-> camera view, snapping to the lidar
    lineup      the pins and lines on a frame, solving and keying the camera from them, the plate
    props       camera.data.survey (pins, focal), scene.survey (lidar collection)
    operators   the buttons: load plate, solve, keys, remove / clear pins and lines
    tools       the Add Pins tool and the pin and line menus; tools_lines Draw Lines; plate_tool what they share
    smooth      Smooth in the solve file: right-click a marker
    pin_track   Track a pin along the plate; Lock to Pin
    last_solve  The file's last solve, for the panel: its verdict, what it asks for, the pins it couldn't fit
    draw        viewport overlay of the pins and their errors
    ui          3D Viewport > Sidebar > Survey
    track_scene the solve engine's Blender readers and the solved camera; track_result the solve file
    solve_run   the solve's stages in order, for the solve engine (engines/solve.py)
    prefs, libs Preferences and survey_core (the Rust core)
    solve_track the stages, no bpy
    engines     the scripts the app runs in a background Blender: probe, solve, create

bpy is only imported on register(), so survey_solver.solve can be used without Blender.
"""

bl_info = {
    "name": "Survey Solver",
    "author": "AuraFX",
    "version": (0, 22, 12),
    "blender": (5, 2, 0),
    "location": "3D Viewport > Sidebar > Survey",
    "description": "Line a camera up to a plate: pins on lidar and perspective lines; solve and keyframe",
    "category": "Camera",
}


def _modules():
    """The modules with classes or handlers to register, in order."""
    from . import draw, last_solve, operators, pin_track, prefs, props, smooth, tools, ui
    return (props, prefs, operators, tools, pin_track, last_solve, smooth, ui, draw)


def _reload():
    """Re-enabling the add-on (or Reload Scripts) only re-runs this file: reload the rest so edits are picked up."""
    import importlib

    from . import (camera_math, draw, last_solve, libs, lineup, operators, pick, pin_track, plate_tool, prefs, props,
                   smooth, solve, solve_run, tools, tools_lines, track_result, track_scene, ui)
    from .solve_track import (bumps, bundle, follow, frame_pose, jobs, plates, refine, review, steady, track, warp,
                              workspace)
    for m in (camera_math, solve, workspace, jobs, plates, bundle, warp, frame_pose, track, refine, follow, review,
              bumps, steady, pick, props, libs, prefs, lineup, operators, plate_tool, tools_lines, tools,
              smooth, last_solve, ui, draw, track_scene, track_result, solve_run, pin_track):
        importlib.reload(m)


def register():
    _reload()
    from . import libs
    libs.load()
    for m in _modules():
        m.register()


def unregister():
    for m in reversed(_modules()):
        m.unregister()
