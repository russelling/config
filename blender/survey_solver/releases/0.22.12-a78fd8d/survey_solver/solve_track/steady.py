"""Steadying the camera's position within what the plate can resolve (no bpy; docs/designs/lidar-track.md, Steadying).

A camera moved sideways a millimetre and turned a hundredth of a degree the other way looks the same to the spots
but for the parallax between near and far ones, and that is a fraction of a pixel. So the adjustment leaves each
frame's position a millimetre or so either side of the path the camera took, a different way each frame: jitter, which
shows on whatever is near the camera.

What the plate can't resolve is put as a tolerance in plate pixels (TOLERANCE_PX). On each frame that is a distance:
how far the camera may move before the nearest things it sees (the NEAR-th percentile of its spots' depths) shift by
that much. Each frame's position is moved toward the average of the frames round it by up to that distance and no
more, so a movement the plate can resolve stays. The camera is then turned, where it now stands, to fit its spots
again (the turn that went with the position it had no longer fits).
"""
import numpy as np

from .. import camera_math
from . import bundle, measures, review, track

TOLERANCE_PX = 0.5         # plate px: a move of the camera that shifts the nearest things by less can't be resolved
NEAR = 10                  # the nearest things: this percentile of the depths of the frame's spots
ROUNDS = 8                 # of a (1, 2, 1) / 4 average: the frames round each, about two either side
MIN_SPOTS = 3              # a frame seeing fewer in front of it isn't steadied: too few to turn the camera by
TURN_STEPS = 2             # Gauss-Newton steps of the turn fitted to the spots where the camera now stands


def bands(solved, runs):
    """{frame: metres}: how far each frame's camera may move, TOLERANCE_PX at the depth of the nearest things it
    sees. Frames with fewer than MIN_SPOTS spots in front of the camera are left out (they aren't moved)."""
    out = {}
    for f, (cam, _n, _px) in solved.items():
        P = [sp.points(o[f].sid) for o, sp in runs if f in o and len(o[f].sid)]
        if P:
            _uv, depth = camera_math.project(cam.R, cam.C, cam.f, cam.principal, np.concatenate(P))
            if (depth > 0).sum() >= MIN_SPOTS:
                out[f] = TOLERANCE_PX * float(np.percentile(depth[depth > 0], NEAR)) / cam.f
    return out


def within(C, band):
    """(F, 3): centres C (F, 3) of consecutive frames, each moved toward the average of those round it by at most
    band (F,) metres."""
    out = C.copy()
    for _ in range(ROUNDS):
        smooth = out.copy()
        smooth[1:-1] = (out[:-2] + 2 * out[1:-1] + out[2:]) / 4
        d = smooth - C
        far = np.linalg.norm(d, axis=1)
        out = C + d * np.minimum(1.0, band / np.maximum(far, 1e-12))[:, None]
    return out


def turned(cam, C, obs):
    """cam at centre C, turned to fit obs [(xy image, points, weights)] (measures.frame_obs's) there. Where the
    spots don't fix the whole turn (in a line, or all but one given no weight), it is the smallest turn that fits."""
    uv, P, w = measures.stacked(cam, obs)
    R = cam.R
    for _ in range(TURN_STEPS):
        px, _d = camera_math.project(R, C, cam.f, cam.principal, P)
        r = px - uv
        ww, _cost = bundle.robust(r, w)
        J = np.stack([(camera_math.project(camera_math.rotation(1e-6 * e) @ R, C, cam.f, cam.principal, P)[0] - px) / 1e-6
                      for e in np.eye(3)], axis=2)             # (N, 2, 3)
        A = np.einsum("nij,nik,n->jk", J, J, ww)
        g = np.einsum("nij,ni,n->j", J, r, ww)
        R = camera_math.rotation(-np.linalg.lstsq(A, g, rcond=1e-9)[0]) @ R
    return cam.moved(R, C)


def steady(solved, runs, log=track.quiet):
    """(solved with each frame's position steadied within its band and the camera turned to fit there, summary
    {tolerance_px, band_mm, moved_mm, moved_most_mm, at_limit, px, px_before, px_rose_most, jitter_mm,
    jitter_mm_before}). solved: {frame: (Cam, spots, px)}; runs: [(out, Spots)] they are judged by."""
    band = bands(solved, runs)
    frames = sorted(band)
    out, moved, limit = dict(solved), {}, 0
    start = 0
    for i in range(1, len(frames) + 1):                        # each run of consecutive frames
        if i < len(frames) and frames[i] == frames[i - 1] + 1:
            continue
        fs = frames[start:i]
        start = i
        if len(fs) < 3:
            continue
        C = np.array([solved[f][0].C for f in fs])
        b = np.array([band[f] for f in fs])
        new = within(C, b)
        for f, c, bf in zip(fs, new, b):
            cam = solved[f][0]
            obs = measures.frame_obs(runs, f)
            cam = turned(cam, c, obs)
            out[f] = (cam, solved[f][1], measures.fit_px(cam, obs))
            moved[f] = float(np.linalg.norm(c - solved[f][0].C))
            limit += moved[f] > 0.99 * bf
    if not moved:
        return solved, None

    def jitter(result):
        return review.jitter({f: (result[f][0].R, result[f][0].C) for f in frames})[0] * 1000

    before = np.array([solved[f][2] for f in moved])
    after = np.array([out[f][2] for f in moved])
    m = np.array(list(moved.values())) * 1000
    summary = {"tolerance_px": TOLERANCE_PX, "band_mm": float(np.median(list(band.values()))) * 1000,
               "moved_mm": float(np.median(m)), "moved_most_mm": float(m.max()), "at_limit": int(limit),
               "px": float(np.median(after)), "px_before": float(np.median(before)),
               "px_rose_most": float(np.max(after - before)), "jitter_mm": jitter(out), "jitter_mm_before": jitter(solved)}
    log(f"   steadied within {TOLERANCE_PX:g} px of the plate ({summary['band_mm']:.1f} mm on the median frame): "
        f"positions moved {summary['moved_mm']:.2f} mm (median), {summary['moved_most_mm']:.2f} at most, "
        f"{limit} frames by all they may; jitter {summary['jitter_mm_before']:.2f} to {summary['jitter_mm']:.2f} mm; "
        f"a frame's error {summary['px_before']:.3f} to {summary['px']:.3f} px (median), the most any rose "
        f"{summary['px_rose_most']:+.3f}")
    return out, summary
