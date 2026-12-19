"""One frame's camera from its spots (no bpy): RANSAC over P3P and a weighted refine (pose), and the choice among the
groups of spots that each agree on a camera (pose_among), for the tracker (track.py; docs/designs/lidar-track.md, The
tracker and people)."""
import numpy as np

from .. import camera_math
from . import bundle

RANSAC_PX = 2.0           # a spot within this of its projection is an inlier
RANSAC_TRIES = 100
POSE_ITERATIONS = 10       # the refine's, per pass
MIN_INLIERS = 25
POSE_GROUPS = 3           # groups of spots agreeing on a camera looked for on a frame (pose_among)
GROUP_SHARE = 0.25        # a group counts with at least this share of the biggest's spots


def refine(cam, points, pixels, weights, iterations=POSE_ITERATIONS):
    """cam's pose fitted to 2D-3D pairs (camera_math.py's pixels), weighted, robust: one free camera in bundle.adjust."""
    n = len(points)
    obs = [(np.asarray(pixels, float), np.arange(n), np.asarray(weights, float))]
    R, C, _ab = bundle.adjust([cam.R], cam.C[None], np.array([cam.f]), cam.principal[None], np.array([True]), obs,
                              np.asarray(points, float), np.zeros((n, 2, 3)), np.zeros((n, 2)), np.ones(n, bool),
                              iterations=iterations)
    return cam.moved(R[0], C[0])


def ransac_picks(rng, n):
    """(RANSAC_TRIES, 3) random triples of distinct indices below n (none below 3)."""
    if n <= 3:
        return np.arange(n)[None] if n == 3 else np.zeros((0, 3), int)
    return np.argpartition(rng.random((RANSAC_TRIES, n)), 3, axis=1)[:, :3]


def pose(pred, points, xy, weights, rng, core=None):
    """(camera, inlier mask) for spots at image xy with lidar points: RANSAC over P3P (the prediction counted too),
    then refine on the inliers. None if fewer than MIN_INLIERS fit. core: survey_core, whose pose() does the same
    with Python's lock released, so the tracker's threads run side by side; this is its reference."""
    h = pred.size[1]
    px = camera_math.from_image(xy, h)
    picks = ransac_picks(rng, len(points))
    if core is not None:
        found, R, C, best = core.pose(pred.R, pred.C, float(pred.f), np.asarray(pred.principal, float),
                                      np.ascontiguousarray(points, float), px, np.asarray(weights, float),
                                      picks.astype(np.int64), RANSAC_PX, MIN_INLIERS, POSE_ITERATIONS, bundle.HUBER_PX)
        return (pred.moved(R, C) if found else None), best
    rays = camera_math.rays(np.eye(3), pred.f, pred.principal, px)

    def inliers(R, C):
        p, d = camera_math.project(R, C, pred.f, pred.principal, points)
        return (d > 0) & (np.linalg.norm(p - px, axis=1) < RANSAC_PX)

    best = inliers(pred.R, pred.C)
    start = pred
    n = len(points)
    if n >= 3:
        for pick in picks:
            if best.mean() > 0.9:
                break
            for R, C in camera_math.p3p(points[pick], rays[pick]):
                m = inliers(R, C)
                if m.sum() > best.sum():
                    best, start = m, pred.moved(R, C)
    if best.sum() < MIN_INLIERS:
        return None, best
    cam = start
    for _ in range(2):                                         # refine from the best pose, then on its own inliers
        cam = refine(cam, points[best], px[best], weights[best])
        best = inliers(cam.R, cam.C)
        if best.sum() < MIN_INLIERS:
            return None, best
    return cam, best


def pose_among(start, expected, points, xy, weights, rng, core=None, other=False):
    """(camera, inlier mask, whether there was a choice) as pose(), but looking for every group of spots that agrees
    on a camera: the biggest, then the biggest of what's left, up to POSE_GROUPS, each counting with GROUP_SHARE of
    the biggest's spots. The group whose camera is nearest `expected` is taken; other=True takes the next nearest.
    In a fast pan the set's spots are blurred, and fewer of them agree within RANSAC_PX than the spots on people the
    camera is following: the biggest group is then the people (tests/hard_shot.py)."""
    left = np.arange(len(points))
    groups = []
    while len(groups) < POSE_GROUPS and len(left) >= MIN_INLIERS:
        cam, inl = pose(start, points[left], xy[left], weights[left], rng, core)
        if cam is None:
            break
        mask = np.zeros(len(points), bool)
        mask[left[inl]] = True
        groups.append((cam, mask))
        left = left[~inl]
    if not groups:
        return None, np.zeros(len(points), bool), False
    depth = float(np.median(np.linalg.norm(points - expected.C, axis=1))) or 1.0

    def off(cam):                                              # px: how far its turn and its move are from expected
        turn = np.linalg.norm(camera_math.rotvec(cam.R @ expected.R.T)) * expected.f
        return turn + np.linalg.norm(cam.C - expected.C) / depth * expected.f

    enough = max(MIN_INLIERS, GROUP_SHARE * groups[0][1].sum())
    groups = sorted((g for g in groups if g[1].sum() >= enough), key=lambda g: off(g[0]))
    cam, mask = groups[1 if other and len(groups) > 1 else 0]
    return cam, mask, len(groups) > 1
