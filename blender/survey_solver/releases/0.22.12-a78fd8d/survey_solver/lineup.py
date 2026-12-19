"""A lineup's logic, behind the operators and the tools (bpy, no UI): the plate (its sequence, loading and showing it),
the pins and lines in use on a frame, and solving the camera from them (the lineup's solve, Fixed Lens's shared focal,
a pull by eye), keyed on that frame. The Blender readers and writers and the engines use these too.
"""
import os
import re

import bpy
import numpy as np

from . import camera_math, pick, solve
from .solve_track import plates

LIMIT_HINT = "change the Rough Focal or widen the ± Range"
PLATE_OPACITY = 0.5        # a plate in front of the lidar at half opacity: both show, so the fit can be judged
WILD = 10                  # a solve off by more than this many times the outlier distance (RMS) isn't applied
                           # (40 px on an HD plate)


def sequence_range(filepath):
    """(first, last, picked) frame numbers of the image sequence filepath belongs to (plate.1001.exr,
    plate_0042.png), or None for a lone file."""
    directory, name = os.path.split(bpy.path.abspath(filepath))
    parts = plates.numbered(name)
    if parts is None:
        return None
    head, digits, tail = parts
    pattern = re.compile(re.escape(head) + r"(\d+)" + re.escape(tail) + "$", re.IGNORECASE)
    try:
        frames = sorted(int(n.group(1)) for n in map(pattern.match, os.listdir(directory or ".")) if n)
    except OSError:
        return None
    if len(frames) < 2:
        return None
    return frames[0], frames[-1], int(digits)


def key_record(survey, frame, create=False):
    """(index, SurveyKey) of the solve on frame, or (-1, None); create adds it in frame order."""
    for i, k in enumerate(survey.keys):
        if k.frame == frame:
            return i, k
    if not create:
        return -1, None
    survey.keys.add().frame = frame
    i = sum(k.frame < frame for k in survey.keys)
    survey.keys.move(len(survey.keys) - 1, i)
    return i, survey.keys[i]


def constraints(survey, frame, used=True):
    """(pins, axis lines, edge lines) ready on frame (only those in use, unless used=False)."""
    pins = [p for p in survey.pins if pick.ready(p, frame) and (p.use or not used)]
    lines = [ln for ln in survey.lines if pick.line_ready(ln, frame) and (ln.use or not used)]
    return pins, [ln for ln in lines if ln.axis != "EDGE"], [ln for ln in lines if ln.axis == "EDGE"]


def enough(survey, frame):
    """Whether frame has enough pins and lines in use to solve (solve.enough)."""
    pins, axis, edges = constraints(survey, frame)
    return solve.enough(len(pins), len(axis), len(edges), not survey.lock_focal)


def missing(survey, frame):
    """solve.missing for what is in use on frame."""
    pins, axis, edges = constraints(survey, frame)
    return solve.missing(len(pins), [ln.axis for ln in axis], len(edges), not survey.lock_focal)


def held_in_shot(survey, frame):
    """Whether the shot's solve leaves this frame's lineup where the rough solve puts it: under solve.MIN_PINS pins
    on their features, too few to hold it in the Refine stage (docs/designs/lidar-track.md, What holds the solve to
    its lineups)."""
    pins, _axis, _edges = constraints(survey, frame)
    return sum(not getattr(pick.pin_frame(p, frame), "by_eye", False) for p in pins) < solve.MIN_PINS


def _segment(scene, line, frame):
    f = pick.line_frame(line, frame)
    return pick.plate_pixels(scene, f.a), pick.plate_pixels(scene, f.b)


def key_unkeyed():
    """Key the auto-solve waiting to be keyed, if any."""
    if pick.unkeyed is None:
        return
    name, frame = pick.unkeyed
    pick.unkeyed = None
    camera = bpy.data.objects.get(name)
    if camera is not None and camera.type == "CAMERA":
        pick.key_camera(camera, frame)


def frame_inputs(scene, camera, frame):
    """(pins, axis, edges, points, pixels, axis_lines, edge_lines, principal, prior) of the pins and lines in use on
    frame, as solve.solve takes them; prior is the Rough Focal in pixels."""
    survey = camera.data.survey
    pins, axis, edges = constraints(survey, frame)
    focal, principal = pick.intrinsics(scene, camera)
    prior = focal * survey.focal_prior / camera.data.lens
    points = np.array([pick.pin_world(p) for p in pins]).reshape(-1, 3)
    pixels = np.array([pick.plate_pixels(scene, pick.plate_uv(p, frame)) for p in pins]).reshape(-1, 2)
    axis_lines = [(*_segment(scene, ln, frame), np.array(pick.AXES[ln.axis])) for ln in axis]
    edge_lines = [(*_segment(scene, ln, frame), *map(np.array, pick.edge_world(ln))) for ln in edges]
    return pins, axis, edges, points, pixels, axis_lines, edge_lines, principal, prior


def pull_camera(scene, camera, start, follow=False):
    """A pull by eye's solve on the current frame (docs/designs/tracked-pins.md, Pulling the camera by eye): the
    lineup's solve with no pin left out where there is enough to solve; with fewer pins the camera turned to fit them
    where it stands, from start (R, C), its pose when the drag began. follow: while the mouse moves, the solve goes on
    from the camera as it stands and tries no other. Not keyed until key_unkeyed. (ok, message)."""
    survey, frame = camera.data.survey, scene.frame_current
    if enough(survey, frame):
        return solve_camera(scene, camera, key=False, reject=False, follow=follow)
    pins, _axis, _edges, points, pixels, _al, _el, principal, _prior = frame_inputs(scene, camera, frame)
    if not len(points):
        return False, f"Frame {frame}: no pin to pull by"
    focal, _principal = pick.intrinsics(scene, camera)
    try:
        sol = solve.solve(points, pixels, focal, principal, initial=start, plate_width=scene.render.resolution_x,
                          reject=False, fixed_position=True)
    except ValueError as e:
        return False, f"Frame {frame}: {e}"
    if pick.unkeyed is not None and pick.unkeyed != (camera.name, frame):
        key_unkeyed()
    pick.set_pose(camera, sol.R, start[1])
    pick.unkeyed = (camera.name, frame)
    for p, r in zip(pins, sol.residuals):
        pick.pin_frame(p, frame).error = float(np.linalg.norm(r))
    return True, (f"Frame {frame}: {len(pins)} pin{'s' if len(pins) > 1 else ''}, the camera turned to fit where it "
                  f"stands ({sol.rms:.1f} px); pull more to place it")


def solve_camera(scene, camera, key=True, focal=None, reject=True, follow=False):
    """Solve camera on the current frame from the pins and lines placed there: moves it, sets its lens and keys both
    on this frame (or, with key=False, leaves that to key_unkeyed: auto-solve while placing pins, so the keys aren't
    rewritten on every click). focal (pixels): solve with the focal locked there (Fixed Lens's shared focal; with
    Fixed Lens on and none given, the last one found). A solve too far off to be right is not applied. reject=False:
    no pin or line is left out for being far off (a pull by eye); follow: solve.solve's. Returns (ok, message)."""
    cam = camera.data
    survey = cam.survey
    frame = scene.frame_current
    if cam.type != "PERSP":
        return False, "Survey needs a perspective camera"
    if abs(scene.render.pixel_aspect_x - scene.render.pixel_aspect_y) > 1e-6:
        return False, "Survey needs square pixels (Output > Format > Aspect)"
    pins, axis, edges, points, pixels, axis_lines, edge_lines, principal, prior = frame_inputs(scene, camera, frame)
    if focal is None and survey.fixed_lens and survey.shared_lens > 0 and not survey.lock_focal:
        focal = prior * survey.shared_lens / survey.focal_prior
    shared = focal is not None
    R, C = pick.pose(camera)
    try:
        focal_range = 0.0 if survey.lock_focal or shared else prior * survey.focal_range / survey.focal_prior
        sol = solve.solve(points, pixels, focal if shared else prior, principal, focal_range=focal_range,
                          initial=(R, C), axis_lines=axis_lines, edge_lines=edge_lines,
                          plate_width=scene.render.resolution_x, cube=scene.survey.pin_cube, reject=reject,
                          follow=follow)
    except ValueError as e:
        return False, f"Frame {frame}: {e}"
    if sol.rms > WILD * solve.OUTLIER_PX * scene.render.resolution_x / solve.REFERENCE_WIDTH:
        return False, (f"Frame {frame}: no camera fits (RMS {sol.rms:.0f} px), left as it was. Check the pins (a lidar "
                       f"point on the wrong feature?) and the Rough Focal")

    if pick.unkeyed is not None and pick.unkeyed != (camera.name, frame):
        key_unkeyed()                                         # another camera or frame's auto-solve
    pick.set_pose(camera, sol.R, sol.C)
    # A shared focal is the one number on every key: worked back from pixels it came out a rounding apart per frame.
    cam.lens = survey.shared_lens if shared and survey.shared_lens > 0 else survey.focal_prior * sol.f / prior
    if key:
        pick.key_camera(camera, frame)
    else:
        pick.unkeyed = (camera.name, frame)

    # Errors for everything on this frame, in use or not; which ones the solve left out (too far off).
    all_pins, all_axis, all_edges = constraints(survey, frame, used=False)
    out = {x.as_pointer() for items, mask in zip((pins, axis, edges), sol.left_out)
           for x, gone in zip(items, mask) if gone}
    if all_pins:
        world = np.array([pick.pin_world(p) for p in all_pins])
        projected, _depth = camera_math.project(sol.R, sol.C, sol.f, principal, world)
        for p, xy in zip(all_pins, projected):
            uv = pick.plate_uv(p, frame)
            entry = pick.set_plate_uv(p, frame, uv)          # also moves an older pin onto this frame; solved, the
                                                              # frame is a lineup and its pins are by hand
            entry.error = float(np.linalg.norm(xy - pick.plate_pixels(scene, uv)))
            entry.left_out = p.as_pointer() in out
    for ln in all_axis:
        a, b = _segment(scene, ln, frame)
        r = solve.axis_residuals(sol.R, sol.f, principal, a[None], b[None], np.array([pick.AXES[ln.axis]]))
        pick.line_frame(ln, frame).error = float(abs(r[0]))
        pick.line_frame(ln, frame).left_out = ln.as_pointer() in out
    for ln in all_edges:
        a, b = _segment(scene, ln, frame)
        p1, p2 = pick.edge_world(ln)
        r = solve.edge_residuals(sol.R, sol.C, sol.f, principal, a[None], b[None], np.array([p1]), np.array([p2]))
        pick.line_frame(ln, frame).error = float(np.sqrt(np.mean(r ** 2))) if r is not None else -1.0
        pick.line_frame(ln, frame).left_out = ln.as_pointer() in out
    i, key = key_record(survey, frame, create=True)
    key.pins = len(pins)
    key.lines = len(axis) + len(edges)
    key.rms = sol.rms
    key.left_out = len(out)
    key.left_out_px = sol.outlier_px
    key.lens = cam.lens
    key.focal_sigma = sol.focal_sigma * cam.lens / sol.f
    key.focal_shared = shared
    key.at_limit = sol.at_limit and not survey.lock_focal and not shared
    key.focal_held = not sol.focal_determined and not survey.lock_focal and not shared
    survey.active_key = i

    focal_text = f"{cam.lens:.2f} mm" + (f" ±{key.focal_sigma:.2f}" if key.focal_sigma > 0 else "")
    if key.at_limit:
        focal_text += f" at the edge of the range: {LIMIT_HINT}"
    if key.focal_held:
        focal_text += (" (mostly the Rough Focal: these barely fix it; spread pins in depth, or draw horizontals "
                       "on X and Y)")
    key.position_fixed = sol.position_fixed
    counted = f"{len(pins)} pins" + (f", {key.lines} lines" if key.lines else "")
    placed = ""
    if sol.position_fixed:
        placed = "  (rotation and focal from the lines; position kept: add 2 pins to place it)"
    dropped = f", {len(out)} left out (over {sol.outlier_px:.1f} px)" if out else ""
    return True, f"Frame {frame}: {counted}{dropped}, RMS {sol.rms:.2f} px, focal {focal_text}{placed}"


def solve_fixed_lens(scene, camera):
    """Fixed Lens: the one focal that fits every keyed frame and this one together (each first solved as usual for a
    starting camera), then each re-solved and re-keyed with it. Returns (ok, message) of this frame's solve."""
    survey = camera.data.survey
    current = scene.frame_current
    frames = [fr for fr in sorted({k.frame for k in survey.keys} | {current}) if enough(survey, fr)]
    starts, own, prior = [], [], None
    for fr in frames:
        scene.frame_set(fr)
        _p, _a, _e, points, pixels, axis_lines, edge_lines, principal, prior = frame_inputs(scene, camera, fr)
        if len(points) + len(edge_lines) < solve.MIN_POSITIONAL:
            continue                                          # rotation only: no say in the focal
        try:
            sol = solve.solve(points, pixels, prior, principal, prior * survey.focal_range / survey.focal_prior,
                              initial=pick.pose(camera), axis_lines=axis_lines, edge_lines=edge_lines,
                              plate_width=scene.render.resolution_x, cube=scene.survey.pin_cube)
        except ValueError:
            continue
        starts.append((points, pixels, principal, axis_lines, edge_lines, (sol.R, sol.C)))
        own.append(sol.f)
    scene.frame_set(current)
    if not starts:
        return solve_camera(scene, camera)
    f = solve.shared_focal(starts, prior, prior * survey.focal_range / survey.focal_prior,
                           scene.render.resolution_x, scene.survey.pin_cube, guesses=own)
    survey.shared_lens = survey.focal_prior * f / prior
    results = {}
    for fr in frames:
        scene.frame_set(fr)
        results[fr] = solve_camera(scene, camera, focal=f)
    scene.frame_set(current)
    ok, message = results.get(current, (False, f"Frame {current}: not enough to solve"))
    others = ", ".join(f"{fr} {'ok' if r[0] else 'failed'}" for fr, r in results.items() if fr != current)
    return ok, (f"Fixed lens {survey.shared_lens:.2f} mm from {len(starts)} frames. {message}"
                + (f"  Re-solved: {others}" if others else ""))


def load_plate(scene, camera, filepath):
    """(image, seq): filepath (one frame of a sequence, or a lone file) as camera's plate: its background, the render
    resolution, the rough focal from the camera's lens; a sequence's frames become the scene's range, on the frame
    picked. seq: sequence_range's, or None. Raises RuntimeError or ValueError when the image can't be read. Load
    Plate and the create engine (engines/create.py) both use it."""
    image = bpy.data.images.load(filepath, check_existing=True)
    image.reload()                                             # an image Blender already holds keeps the picture and
    try:                                                       # size it had: the size is read from the file itself
        w, h = plates.size(bpy.path.abspath(filepath))
    except (OSError, RuntimeError):
        w, h = image.size
    if not w or not h:
        raise ValueError(f"Could not read {os.path.basename(filepath)}")
    seq = sequence_range(filepath)
    image.source = "SEQUENCE" if seq else "FILE"
    scene.render.resolution_x, scene.render.resolution_y = w, h
    scene.render.resolution_percentage = 100
    scene.render.pixel_aspect_x = scene.render.pixel_aspect_y = 1.0
    show_plate(camera, image, seq)
    camera.data.survey.plate = image
    camera.data.survey.focal_prior = camera.data.lens
    if seq:
        first, last, picked = seq
        scene.frame_start, scene.frame_end = first, last
        scene.frame_set(picked)
    return image, seq


def show_plate(camera, image, seq=None):
    """The camera's background showing image, made if there's none (in front at PLATE_OPACITY), fitted and shown; for
    a sequence, seq = (first, last, ...) puts its file numbers on the timeline (plate.1001 shows on frame 1001)."""
    cam = camera.data
    bg = pick.plate_background(camera, image, tidy=True)
    if bg is None:
        bg = cam.background_images.new()
        bg.display_depth = "FRONT"
        bg.alpha = PLATE_OPACITY
    bg.image = image
    bg.frame_method = "FIT"
    cam.show_background_images = True
    if seq:
        first, last = seq[0], seq[1]
        user = bg.image_user
        user.frame_start = first
        user.frame_offset = first - 1
        user.frame_duration = last - first + 1
        user.use_auto_refresh = True
        user.use_cyclic = False
    return bg
