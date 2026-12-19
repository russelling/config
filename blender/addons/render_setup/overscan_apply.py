"""Overscan on the scene for one render job (needs bpy). Design: docs/designs/render-setup-overscan.md,
Decisions 2 to 4.

`begin` records the originals, then widens the resolution and the cameras; `end` puts every recorded value back
and deletes the records. The records are the scene's `overscan_saved` and, on each changed camera data block, the
custom property `CAMERA_KEY`, so a job that never ended, or a file saved during a render, can still be restored.
"""
import json
from collections import namedtuple

import bpy

from . import apply, config, overscan

Job = namedtuple("Job", "W H sides")
OFF = "off"                     # reason(): overscan is silently off
CAMERA_KEY = "render_setup_overscan"
CAMERA_PATHS = ("sensor_width", "sensor_height", "shift_x", "shift_y")
RESOLUTION_KEYS = ("resolution_x", "resolution_y", "resolution_percentage")
CAMERA_TYPES = {"ORTHO": "orthographic", "PANO": "panoramic", "CUSTOM": "a custom camera"}
VRAY_ENGINE = "VRAY"


def settings(scene):
    """(l, r, t, b) percents from the scene's properties: a ticked side's own value, else All sides."""
    return overscan.side_percents(
        apply.state_get(scene, "overscan", 0.0),
        [apply.state_get(scene, f"overscan_{side}") if apply.state_get(scene, f"overscan_use_{side}") else None
         for side in overscan.SIDES])


def render_running():
    return bpy.app.is_job_running("RENDER")


def cameras(scene):
    """The scene camera, then the cameras bound to timeline markers in frame order, once per camera data block.
    Objects that are not cameras are included (each once), for `reason`."""
    found, blocks = [], []
    markers = sorted(scene.timeline_markers, key=lambda m: m.frame)
    for ob in [scene.camera] + [m.camera for m in markers]:
        block = ob.data if ob is not None and ob.type == "CAMERA" else ob
        if ob is not None and block not in blocks:
            found.append(ob)
            blocks.append(block)
    return found


def _fcurves(action):
    for layer in action.layers:
        for strip in layer.strips:
            for bag in strip.channelbags:
                yield from bag.fcurves


def _nla_strips(strips):
    for strip in strips:
        yield strip
        yield from _nla_strips(strip.strips)        # the strips inside a meta strip


def _animated(id_data, paths):
    """True if a driver, or an F-curve of the active action or of an NLA strip's action (any slot), animates one
    of `paths` on `id_data`."""
    anim = id_data.animation_data
    if anim is None:
        return False
    actions = [anim.action] + [strip.action for track in anim.nla_tracks for strip in _nla_strips(track.strips)]
    curves = list(anim.drivers) + [c for action in actions if action is not None for c in _fcurves(action)]
    return any(curve.data_path in paths for curve in curves)


def _vray_fixed_fov(camera_data):
    settings_camera = getattr(getattr(camera_data, "vray", None), "SettingsCamera", None)
    return bool(getattr(settings_camera, "override_camera_settings", False)
                and getattr(settings_camera, "override_fov", False))


def reason(scene):
    """"" when overscan will be applied, `OFF` when it is silently off, else why not (Decision 4)."""
    if not apply.get_applied(scene)[0] or not any(settings(scene)):
        return OFF
    if scene.camera is None:
        return "the scene has no camera"
    vray = apply.get_applied(scene)[0] == VRAY_ENGINE
    for ob in cameras(scene):
        if ob.type != "CAMERA":
            return f"'{ob.name}' is not a camera object"
        if ob.data.type != "PERSP":
            return f"camera '{ob.name}' is {CAMERA_TYPES.get(ob.data.type, ob.data.type.lower())}"
        if _animated(ob.data, CAMERA_PATHS) or _animated(ob, [f"data.{path}" for path in CAMERA_PATHS]):
            return f"camera '{ob.name}' has animated sensor size or shift"
        if vray and _vray_fixed_fov(ob.data):
            return f"camera '{ob.name}' has V-Ray Override FOV on"
    if scene.render.use_border:
        return "render region is on"
    if scene.render.use_multiview:
        return "stereo (multiview) is on"
    return ""


def _widen_camera(camera_data, values):
    for key, value in values.items():
        setattr(camera_data, key, value)


def begin(scene):
    """Record the originals, then widen the resolution and the cameras. Assumes `reason(scene) == ""`. On any
    error everything is restored and the error raised."""
    r = scene.render
    try:
        W, H = overscan.frame_size(r.resolution_x, r.resolution_y, r.resolution_percentage)
        sides = overscan.side_pixels(W, H, settings(scene))
        blocks = [ob.data for ob in cameras(scene)]
        apply.state_set(scene, "overscan_saved", json.dumps(
            {**{key: getattr(r, key) for key in RESOLUTION_KEYS}, "frame": [W, H], "sides": list(sides)}))
        for cam in blocks:
            cam[CAMERA_KEY] = json.dumps({key: getattr(cam, key) for key in CAMERA_PATHS})
        values = [overscan.camera_values(cam.sensor_fit, W, H, sides, r.pixel_aspect_x, r.pixel_aspect_y,
                                         *(getattr(cam, key) for key in CAMERA_PATHS)) for cam in blocks]
        L, R, T, B = sides
        r.resolution_x, r.resolution_y, r.resolution_percentage = W + L + R, H + T + B, 100
        for cam, cam_values in zip(blocks, values):
            _widen_camera(cam, cam_values)
    except Exception:
        try:
            end(scene)
        except Exception:
            pass                # the error that stopped begin is the one to report
        raise
    return Job(W, H, sides)


def _saved(scene):
    text = apply.state_get(scene, "overscan_saved", "")
    return json.loads(text) if text else None


def end(scene):
    """Put back what the scene's record and every camera's record hold and delete the records. True if there was
    anything to restore. A record that cannot be restored is still deleted, so it cannot block every later job;
    the others are restored and the first error is raised at the end."""
    records = []
    if apply.state_get(scene, "overscan_saved", ""):
        records.append((scene.render, apply.state_get(scene, "overscan_saved"), RESOLUTION_KEYS,
                        lambda: apply.state_set(scene, "overscan_saved", "")))
    for cam in bpy.data.cameras:
        if cam.get(CAMERA_KEY) is not None:
            records.append((cam, cam[CAMERA_KEY], CAMERA_PATHS, lambda cam=cam: cam.pop(CAMERA_KEY)))
    errors = []
    for target, text, keys, forget in records:
        try:
            values = json.loads(text)
            for key in keys:
                setattr(target, key, values[key])
        except Exception as e:
            errors.append(e)
        finally:
            forget()
    if errors:
        raise errors[0]
    return bool(records)


def recorded(scene):
    """The running job's Job, from the scene's record; None without one."""
    saved = _saved(scene)
    return Job(*saved["frame"], tuple(saved["sides"])) if saved is not None else None


def preview(scene):
    """(W, H, W2, H2) for the current settings, from the recorded originals while a record exists. Without one the
    percentage is the dialog's resolution choice, which Apply sets on the scene when the dialog closes."""
    r = scene.render
    source = _saved(scene) or dict(zip(RESOLUTION_KEYS, (r.resolution_x, r.resolution_y,
                                                         config.RESOLUTIONS[apply.get_resolution(scene)])))
    W, H = overscan.frame_size(*(source[key] for key in RESOLUTION_KEYS))
    L, R, T, B = overscan.side_pixels(W, H, settings(scene))
    return W, H, W + L + R, H + T + B
