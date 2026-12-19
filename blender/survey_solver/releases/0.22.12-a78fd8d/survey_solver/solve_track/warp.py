"""The warp refine (no bpy): a spot's position refined against its own patch on the frame it was cast on, warped
through its lidar surface plane (docs/designs/solve-split.md, the Track stage; the Rust warp_refine matched the
spike's numpy version to 0.0000 px).

Every pixel of the patch round the spot on its cast frame is a ray from that frame's camera; it meets the spot's
tangent plane at a 3D point, which this frame's predicted camera projects to where that pixel should be now: the
patch's perspective change from the camera's move (both cameras pinhole at their own focal; nothing about the lens
is fitted). What's left is a shift, with a gain and bias per spot so a change of exposure doesn't count. survey_core
does both, a spot at a time on its worker threads (warp_refine_planes); patch_map is the same warp in numpy, kept as
the check on it (tests/test_lidar_track.py). The reference patches are cut once, when a spot is cast
(survey_core.patches).
"""
import numpy as np

from .. import camera_math

RADIUS = 7                 # the patch: (2 RADIUS + 1)^2 pixels
ITERATIONS = 12
MIN_ZNCC = 0.8             # zero-mean normalised correlation of the patches after the refine, to keep it
MAX_MOVE_PX = 4.0          # a refine moving the start further than this has found something else

OFFSETS = np.stack(np.meshgrid(np.arange(-RADIUS, RADIUS + 1), np.arange(-RADIUS, RADIUS + 1)), -1).reshape(-1, 2)


def patch_map(cam_a, xy_a, points, normals, cam_c):
    """(N, M, 2): where each pixel of the patch round xy_a on the cast frame (camera cam_a) lands on the current frame
    (camera cam_c), relative to where the spot's own point lands: through the plane at points with normals."""
    n, m = len(xy_a), len(OFFSETS)
    pos = (xy_a[:, None] + OFFSETS[None]).reshape(-1, 2)
    d = camera_math.rays(cam_a.R, cam_a.f, cam_a.principal, camera_math.from_image(pos, cam_a.size[1])).reshape(n, m, 3)
    nrm = normals / np.linalg.norm(normals, axis=1, keepdims=True)
    denom = np.einsum("nmk,nk->nm", d, nrm)
    t = np.einsum("nk,nk->n", points - cam_a.C, nrm)[:, None] / np.where(np.abs(denom) > 1e-9, denom, np.nan)
    X = cam_a.C + t[..., None] * d
    px, _depth = cam_c.image_xy(X.reshape(-1, 3))
    centre, _d = cam_c.image_xy(points)
    return px.reshape(n, m, 2) - centre[:, None]


def cut(core, frame, xy):
    """(N, M) float32: the reference patches round xy on frame (a NaN row where a patch isn't wholly inside)."""
    return core.patches(frame, np.ascontiguousarray(xy, float), RADIUS)


def refine(core, frame, spots, sid, xy, pred):
    """(xy (N, 2), refined (N,)): spots sid, followed to xy on frame (a survey_core.Frame), refined against their
    reference patches through the predicted camera pred. A spot whose refine fails keeps its followed position."""
    if not len(sid):
        return xy, np.zeros(0, bool)
    cast_frames, cast = np.unique(spots.cast_frame[sid], return_inverse=True)
    cams = [spots.cast_cam[int(fr)] for fr in cast_frames]
    c = np.ascontiguousarray                                   # the spots' own arrays: survey_core reads sid's rows
    out, ok, _zncc = core.warp_refine_planes(
        c(spots.patch, np.float32), c(sid, np.int64), frame, c([cam.R for cam in cams], float),
        c([cam.C for cam in cams], float), c([cam.f for cam in cams], float), c([cam.principal for cam in cams], float),
        c(cast, np.int64), c(spots.cast_xy, float), c(spots.P0, float), c(spots.T, float), c(spots.ab, float),
        c(pred.R), c(pred.C), pred.f, c(pred.principal), float(pred.size[1]), c(xy, float), RADIUS, ITERATIONS,
        MIN_ZNCC, MAX_MOVE_PX)
    return np.where(ok[:, None], out, xy), ok
