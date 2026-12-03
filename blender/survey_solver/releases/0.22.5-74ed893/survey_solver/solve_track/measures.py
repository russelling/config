"""What a solve is measured by (no bpy): a frame's error through its camera, the pins' error, the spots' generations
and their distance from the lidar, and the per-frame measures the solve file and the app show. The stages and the
review share these, so a number means the same wherever it is printed."""
import numpy as np

from .. import camera_math, solve


def pin_frame_px(solved, pins, frames):
    """{number: {frame: px}}: each pin on frames through the solved cameras."""
    out = {}
    for n, (P, seen) in pins.items():
        for f in frames:
            if f in seen and f in solved:
                c = solved[f][0]
                px, d = camera_math.project(c.R, c.C, c.f, c.principal, np.asarray(P, float)[None])
                out.setdefault(n, {})[f] = float(np.linalg.norm(px[0] - seen[f])) if d[0] > 0 else np.inf
    return out


def pin_px(solved, pins, frames):
    """{number: median px} of each pin on frames through the solved cameras."""
    return {n: float(np.median(list(e.values()))) for n, e in pin_frame_px(solved, pins, frames).items()}


def frame_obs(runs, f):
    """[(xy image, points where the adjustment left them, weights by generation)]: frame f's spots in each of runs."""
    return [(o[f].xy, sp.points(o[f].sid), sp.weights(o[f].sid)) for o, sp in runs if f in o]


def stacked(cam, obs):
    """(pixels (N, 2), points (N, 3), weights (N,)) of obs [(xy image, points, weights)] (frame_obs's) as one, the
    pixels as cam projects them."""
    return (np.concatenate([camera_math.from_image(xy, cam.size[1]) for xy, _p, _w in obs]),
            np.concatenate([p for _xy, p, _w in obs]), np.concatenate([w for _xy, _p, w in obs]))


def fit_px(cam, obs):
    """Weighted median px of spots through cam. obs: [(xy image, points, weights)] (frame_obs's)."""
    if not obs or not sum(len(o[0]) for o in obs):
        return np.nan
    uv, P, w = stacked(cam, obs)
    px, _d = camera_math.project(cam.R, cam.C, cam.f, cam.principal, P)
    return weighted_median(np.linalg.norm(px - uv, axis=1), w)


def frame_px(cam, runs, f):
    """Frame f's error through cam as every frame's is measured (joint): all its spots, where the adjustment left
    them, weighted by generation."""
    return fit_px(cam, frame_obs(runs, f))


def weighted_median(values, weights):
    """The median of values, each counting by its weight: the frame's error as the adjustment sees it (a run that
    arrives from far off, its spots re-seeded many times, weighs little there and mustn't set the number)."""
    order = np.argsort(values)
    cum = np.cumsum(np.asarray(weights, float)[order])
    return float(values[order][np.searchsorted(cum, cum[-1] / 2)]) if len(values) else float("nan")


def pins_px(cam_or_pose, f, principal, points, pixels):
    """RMS px of pins through a camera (R, C) at focal f."""
    if not len(points):
        return float("nan")
    p, _d = camera_math.project(cam_or_pose[0], cam_or_pose[1], f, principal, np.asarray(points, float))
    return float(np.sqrt(np.mean(np.sum((p - np.asarray(pixels, float)) ** 2, axis=1))))


def lines_px(pose, f, principal, axis_lines, edge_lines):
    """(M,) px, signed: a lineup's lines through a camera (R, C) at focal f. An axis line (a, b, direction): its far
    end off the direction it should point (solve.axis_residuals); an edge line (a, b, p1, p2): the lidar edge's two
    ends off the line drawn (solve.edge_residuals; NaN with an end behind the camera)."""
    R, C = np.asarray(pose[0], float), np.asarray(pose[1], float)
    out = [solve.axis_residuals(R, f, principal, a[None], b[None], d[None]) for a, b, d in axis_lines or ()]
    for a, b, p1, p2 in edge_lines or ():
        r = solve.edge_residuals(R, C, f, principal, a[None], b[None], p1[None], p2[None])
        out.append(np.full(2, np.nan) if r is None else r)
    return np.concatenate(out) if out else np.zeros(0)


def generations(runs):
    """{frame: median generation of the spots seen on it} over the runs [(out, Spots)]: 0 is spots cast from a key,
    each re-seed adds one."""
    gens = {}
    for o, sp in runs:
        for fr, ob in o.items():
            gens.setdefault(fr, []).append(sp.gen[ob.sid])
    return {fr: float(np.median(np.concatenate(g))) for fr, g in gens.items() if sum(map(len, g))}


def frame_measures(solved, summary, runs, patched=()):
    """(frames, {measure: [value per frame]}): what the run did on each solved frame, for the solve file's curves and
    the app's frame matrix. spots, px (weighted median), gap_cm (between the section's runs; -1 where there's one),
    generation (median; -1 none), focal (px), patched (1 where the Patch stage changed it)."""
    frames = sorted(solved)
    gap, gen, patched = summary.get("gap_cm", {}), generations(runs), set(patched)
    return frames, {"spots": [int(solved[f][1]) for f in frames],
                    "px": [float(solved[f][2]) for f in frames],
                    "gap_cm": [float(gap.get(f, -1.0)) for f in frames],
                    "generation": [float(gen.get(f, -1.0)) for f in frames],
                    "focal": [float(solved[f][0].f) for f in frames],
                    "patched": [1.0 if f in patched else 0.0 for f in frames]}


def spot_points(runs):
    """(points (N, 3) where the adjustment left them, generation (N,)) of every spot of the runs."""
    if not runs:
        return np.zeros((0, 3)), np.zeros(0, int)
    return (np.concatenate([sp.points(np.arange(len(sp.P0))) for _o, sp in runs]),
            np.concatenate([sp.gen for _o, sp in runs]))


def spot_distance(mesh, cams, runs):
    """Median distance of the spots, placed where the solved cameras {frame: Cam} rays meet, from the lidar: along
    the ray from a camera that saw each, to where that ray hits the lidar mesh (NaN with too few)."""
    points, origins = triangulate(cams, runs)
    if len(points) < 20:
        return float("nan")
    hit_at, _n, hit = mesh.cast(origins, points - origins)
    d = np.abs(np.linalg.norm(points - origins, axis=1) - np.linalg.norm(hit_at - origins, axis=1))
    return float(np.median(d[hit])) if hit.sum() >= 20 else float("nan")


def triangulate(cams, runs, min_views=3, min_angle_deg=2.0):
    """(points (N, 3), origins (N, 3)): each spot seen on min_views or more frames placed where its rays from the solved cameras {frame: Cam}
    meet (least squares), ignoring where it was cast: a measure of the cameras against the lidar that no lineup
    gave. origins: a camera centre that saw each (to measure it along its ray). Spots whose rays span less than
    min_angle_deg are left out (too little parallax to place them)."""
    out, origins = [], []
    for o, _sp in runs:
        sid, C, D = [], [], []
        for fr, ob in o.items():                                 # every observation, in the order seen
            if fr not in cams or not len(ob.sid):
                continue
            c = cams[fr]
            sid.append(np.asarray(ob.sid, np.int64))
            C.append(np.broadcast_to(c.C, (len(ob.sid), 3)))
            D.append(camera_math.rays(c.R, c.f, c.principal, camera_math.from_image(ob.xy, c.size[1])))
        if not sid:
            continue
        sid, C, D = np.concatenate(sid), np.concatenate(C), np.concatenate(D)
        D = D / np.linalg.norm(D, axis=1, keepdims=True)
        # each spot's observations together, in the order seen (a stable sort), the spots in the order first seen
        order = np.argsort(sid, kind="stable")
        sid, C, D = sid[order], C[order], D[order]
        starts = np.flatnonzero(np.r_[True, sid[1:] != sid[:-1]])
        n = np.diff(np.r_[starts, len(sid)])
        mean = np.add.reduceat(D, starts) / n[:, None]
        spot = np.repeat(np.arange(len(starts)), n)
        cos = np.einsum("ij,ij->i", D, mean[spot]) / np.linalg.norm(mean, axis=1)[spot]
        spread = np.maximum.reduceat(np.degrees(np.arccos(np.clip(cos, -1, 1))), starts) * 2
        # where the rays meet: sum over the rays of (I - d d^T) p = (I - d d^T) c
        dd = D[:, :, None] * D[:, None, :]
        A = n[:, None, None] * np.eye(3) - np.add.reduceat(dd, starts)
        b = np.add.reduceat(C - D * np.einsum("ij,ij->i", D, C)[:, None], starts)
        keep = (n >= min_views) & (spread >= min_angle_deg)
        first = np.argsort(order[starts][keep], kind="stable")   # the spots in the order first seen
        out.append(np.linalg.solve(A[keep], b[keep][..., None])[..., 0][first])
        origins.append(C[starts][keep][first])
    return (np.concatenate(out).reshape(-1, 3) if out else np.zeros((0, 3)),
            np.concatenate(origins).reshape(-1, 3) if origins else np.zeros((0, 3)))
