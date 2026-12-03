"""Survey Solver solve: camera pose and focal length from pins and perspective lines. numpy only (no bpy).

Cameras and pixels are camera_math.py's: (R, C, f), looking down -Z, pixels from the bottom-left corner, y up.

Constraints, all measured in pixels on the plate:
    pins        a world point and its pixel (2 equations each)
    axis lines  a segment drawn on the plate along a known world direction: the line must run through that
                direction's vanishing point (1 equation; rotation and focal only)
    edge lines  a segment drawn on the plate along an edge known by two world points: both points must project onto
                the line (2 equations)

The solve is Levenberg-Marquardt on all of them (robust: far-off ones pull less, and any still too far off from
the result are then left out), started from several guesses: the current camera, vanishing points (two axes with 2+
lines each, as fSpy) and, with 3+ pins, the cameras most of the pins and lines agree with among exact solves from
three pins at a time (P3P, RANSAC-style). With fewer pins a sweep of cameras looking at the points from all round
stands in for those.

With focal free, the rough focal is a prior: a soft pull toward it (one standard deviation is half the range), so
the constraints decide the focal where they can and it stays near the rough focal where they can't, with the range a
hard limit either side. "Too far off" is OUTLIER_PX on a REFERENCE_WIDTH plate, scaled with the plate, or four times
the noise of the clicks that fit if that's more.
"""
from dataclasses import dataclass, field

import numpy as np

from .camera_math import look_at, p3p, project, rotation, rotvec, skew, vanishing

MIN_PINS = 4               # pins alone, the focal known; MIN_PINS_FREE with it free: what the panel recommends
MIN_PINS_FREE = 6
MIN_POSITIONAL = 2         # pins + edge lines: what fixes where the camera is
SWEEP_DIRECTIONS = 48
SWEEP_ITERATIONS = 15
SWEEP_KEEP = 4
ITERATIONS = 200


@dataclass
class Solution:
    R: np.ndarray            # 3x3, world -> camera
    C: np.ndarray            # camera centre, world
    f: float                 # focal length, pixels
    residuals: np.ndarray    # (N, 2) pins: projected - observed, pixels
    rms: float               # pixels, over the pins and lines kept (each counts once)
    focal_sigma: float       # one standard deviation of f, pixels (0 when the focal is locked)
    at_limit: bool = False   # f ended at the edge of the focal range
    axis_errors: np.ndarray = field(default_factory=lambda: np.zeros(0))   # (M,) px off the vanishing point
    edge_errors: np.ndarray = field(default_factory=lambda: np.zeros(0))   # (K,) px, rms of both ends
    position_fixed: bool = False                               # lines only: the camera kept where it was
    focal_determined: bool = True                              # False: the focal is mostly the rough focal
    left_out: tuple = ()                                       # (pins, axis, edges) masks: too far off, left out
    outlier_px: float = 0.0                                    # how far off counted as too far, pixels


def axis_residuals(R, f, principal, A, B, D):
    """(M,) for segments A-B drawn along world directions D: how far B sits off the line from the segment's middle
    to the vanishing point (pixels, signed; half the length times the sine of the angle)."""
    v = vanishing(R, f, principal, D)
    m = (A + B) / 2
    u = v[:, :2] - m * v[:, 2:3]
    n = np.linalg.norm(u, axis=1)
    u = u / np.where(n > 1e-12, n, 1.0)[:, None]
    h = B - m
    return h[:, 0] * u[:, 1] - h[:, 1] * u[:, 0]


def edge_residuals(R, C, f, principal, A, B, P1, P2):
    """(2K,) signed distances (pixels) of the projected edge ends P1, P2 from the lines through A-B, or None if an
    end is behind the camera."""
    k = len(A)
    p, depth = project(R, C, f, principal, np.r_[P1, P2])
    if np.any(depth <= 0):
        return None
    t = B - A
    n = np.c_[-t[:, 1], t[:, 0]] / np.linalg.norm(t, axis=1)[:, None]
    return np.r_[np.sum((p[:k] - A) * n, axis=1), np.sum((p[k:] - A) * n, axis=1)]


ANCHOR_WEIGHT = 0.1        # px per radian: holds what lines alone can't fix (e.g. turning about the verticals)
CLICK_ACCURACY = 1.0       # px: the error assumed of a click before the fit says, and the least for focal_sigma
NOISE_FLOOR = 0.01         # px: the least click error assumed from the fit
NOISE_DOF = 3              # with fewer spare equations than this the fit can't say: CLICK_ACCURACY
NOISE_ROUNDS = 4           # noise estimate / refine rounds
TIE = 0.01                 # robust costs this close (share) are a tie, e.g. mirror images
PRIOR_SIGMA = 0.5          # the focal prior's standard deviation, as a share of the focal range
FROM_DATA = 0.9            # focal sigma over this share of the prior's: the focal is mostly the rough focal
ROBUST_ROUNDS = 3          # reweighting rounds
REFERENCE_WIDTH = 1920     # px: plate width OUTLIER_PX is for (scaled with the plate)
OUTLIER_PX = 4.0           # px: off by more than this from the robust solve, a pin or line is left out
OUTLIER_NOISE = 4.0        # or more than this many times the clicks' noise (robust estimate), if that's more
RAYLEIGH_MEDIAN = 1.1774   # a pin's error (two axes) over one axis's spread, at the median
HALF_NORMAL_MEDIAN = 0.6745   # an axis line's (one axis), at the median
EDGE_MEDIAN = 0.8326       # a lidar edge's (the mean square of two), at the median
OUTLIER_SHARE = 1 / 3      # but never more than this share of them (beyond that it's the lineup, not outliers)
SUBSETS = 150              # most three-pin sets tried for the consensus guesses
INSIDE_CUBE = 0.1          # px: a lidar point at the edge of its cube (solve's cube) counts as this far off; inside, in
                           # proportion: a slight pull to the centre, so a solve fitting every cube still has one answer
LIST_TRIPLES_UP_TO = 60    # pins: up to this many, every triple is listed and SUBSETS sampled from them; past it
                           # (tracked pins, hundreds a frame) SUBSETS triples are drawn directly
CONSENSUS_KEEP = 4         # consensus guesses refined


class _Problem:
    """State is (R, C, f). The focal moves in log steps, clamped into focal +- focal_range, pulled toward focal by
    the prior (the last residual). With fixed_position the centre stays put and only rotation (and focal) move;
    anchor (a rotation) then weakly holds what the lines leave free. outlier_px is how far off is too far."""

    def __init__(self, points, pixels, principal, focal, focal_range, axis=None, edges=None, fixed_position=False,
                 anchor=None, outlier_px=OUTLIER_PX, cube=0.0):
        self.points = points
        self.cube = cube                                       # world size of the cube each lidar point may sit in
        self.pixels = pixels
        self.principal = principal
        self.axis = axis                                       # (A, B, D) or None
        self.edges = edges                                     # (A, B, P1, P2) or None
        self.anchor = anchor
        self.focal = focal
        self.outlier_px = outlier_px
        self.reject = True                                     # False: nothing is left out (pins already chosen)
        self.lo, self.hi = focal - focal_range, focal + focal_range
        self.free_position = not fixed_position
        self.free_focal = focal_range > 0
        self.prior_sigma = PRIOR_SIGMA * focal_range / focal if self.free_focal else 0.0   # of log f
        self.noise = CLICK_ACCURACY                            # px: the clicks' error, weighing the prior
        self.nparams = 3 + 3 * self.free_position + self.free_focal
        world = np.r_[points, edges[2], edges[3]] if edges is not None else points
        spread = np.sqrt(np.mean(np.sum((world - world.mean(0)) ** 2, axis=1))) if len(world) else 1.0
        self.eps = np.array([1e-6] * 3 + [1e-6 * max(spread, 1e-9)] * 3 * self.free_position + [1e-6] * self.free_focal)
        self.set_weights(np.ones(len(points)), np.ones(0 if axis is None else len(axis[0])),
                         np.ones(0 if edges is None else len(edges[0])))

    def set_weights(self, pins, axis, edges):
        """Per pin / axis line / edge line weight on its residuals (0 leaves it out)."""
        self.weights = (np.asarray(pins, float), np.asarray(axis, float), np.asarray(edges, float))

    def in_cube(self, error, depth, f):
        """error (pixels, signed or not) of a lidar point at depth, less what its cube explains. The cube's half-size
        at that depth is its reach in pixels (at least CLICK_ACCURACY): inside it, the error counts as the share of
        the reach it uses, times INSIDE_CUBE, so a near point with a wide reach pulls less than a far one; past it,
        the pixels beyond count in full."""
        if not self.cube:
            return error
        reach = np.maximum(f * self.cube / 2 / np.maximum(depth, 1e-9), CLICK_ACCURACY)
        size = np.abs(error)
        return np.sign(error) * (np.maximum(size - reach, 0) + INSIDE_CUBE * np.minimum(size, reach) / reach)

    def item_errors(self, state, raw=False):
        """(pins (N,), axis lines (M,), edge lines (K,)) errors in pixels, unweighted; past the lidar points' cubes
        unless raw."""
        R, C, f = state
        pins = np.zeros(0)
        if len(self.points):
            pixels, depth = project(R, C, f, self.principal, self.points)
            pins = np.linalg.norm(pixels - self.pixels, axis=1)
            pins = np.where(depth > 0, pins if raw else self.in_cube(pins, depth, f), np.inf)
        axis = np.abs(axis_residuals(R, f, self.principal, *self.axis)) if self.axis is not None else np.zeros(0)
        edges = np.zeros(0)
        if self.edges is not None:
            k = len(self.edges[0])
            r = self._edge_residuals(state, raw)
            edges = np.full(k, np.inf) if r is None else np.sqrt((r[:k] ** 2 + r[k:] ** 2) / 2)
        return pins, axis, edges

    def _edge_residuals(self, state, raw=False):
        R, C, f = state
        r = edge_residuals(R, C, f, self.principal, *self.edges)
        if r is None or raw or not self.cube:
            return r
        _p, depth = project(R, C, f, self.principal, np.r_[self.edges[2], self.edges[3]])
        return self.in_cube(r, depth, f)

    def residuals(self, state):
        R, C, f = state
        parts = [] if self.anchor is None else [ANCHOR_WEIGHT * rotvec(R @ self.anchor.T)]
        if len(self.points):
            pixels, depth = project(R, C, f, self.principal, self.points)
            if np.any(depth <= 0):
                return None
            d = pixels - self.pixels
            if self.cube:
                size = np.linalg.norm(d, axis=1)
                d = d * np.where(size > 0, self.in_cube(size, depth, f) / np.maximum(size, 1e-12), 1.0)[:, None]
            parts.append((d * self.weights[0][:, None]).ravel())
        if self.axis is not None:
            parts.append(axis_residuals(R, f, self.principal, *self.axis) * self.weights[1])
        if self.edges is not None:
            r = self._edge_residuals(state)
            if r is None:
                return None
            parts.append(r * np.r_[self.weights[2], self.weights[2]])
        if self.free_focal:
            parts.append([self.noise * np.log(f / self.focal) / self.prior_sigma])
        return np.concatenate(parts)

    def step(self, state, d, clamp=True):
        R, C, f = state
        if self.free_position:
            C = C + d[3:6]
        if self.free_focal:
            f = f * np.exp(d[-1])
            if clamp:
                f = min(max(f, self.lo), self.hi)
        return rotation(d[:3]) @ R, C, f

    def jacobian(self, state, r):
        """Each unknown's effect on the residuals, by a small step forward, or backward where forward puts a pin or an
        edge behind the camera; zero (it says nothing) where both do: a camera all but on one of them."""
        J = np.zeros((len(r), self.nparams))
        for i in range(self.nparams):
            for sign in (1.0, -1.0):
                d = np.zeros(self.nparams)
                d[i] = sign * self.eps[i]
                ri = self.residuals(self.step(state, d, clamp=False))
                if ri is not None:
                    J[:, i] = sign * (ri - r) / self.eps[i]
                    break
        return J

    def refine(self, state, iterations):
        """(state, cost) after Levenberg-Marquardt from a valid state."""
        r = self.residuals(state)
        cost = r @ r
        lam = 1e-3
        for _ in range(iterations):
            J = self.jacobian(state, r)
            A = J.T @ J
            g = J.T @ r
            damping = np.diag(np.diag(A)) + 1e-12 * np.eye(self.nparams)
            accepted = False
            while lam < 1e12:
                try:
                    d = np.linalg.solve(A + lam * damping, -g)
                except np.linalg.LinAlgError:
                    lam *= 10
                    continue
                new = self.step(state, d)
                rn = self.residuals(new)
                if rn is not None and rn @ rn < cost:
                    accepted = True
                    break
                lam *= 10
            if not accepted:
                break
            done = cost - rn @ rn < 1e-12 * cost + 1e-15
            state, r, cost = new, rn, rn @ rn
            lam = max(lam / 10, 1e-12)
            if done:
                break
        return state, cost


def _consensus(problem, focal, focal_range):
    """(R, C, f) guesses: exact cameras through three pins at a time (at the rough focal and across the range when
    it's free), the ones the most pins and lines agree with (MSAC: each counts its squared error, capped)."""
    points, pixels, principal = problem.points, problem.pixels, problem.principal
    n = len(points)
    if n < 3:
        return []
    rng = np.random.default_rng(0)
    if n <= LIST_TRIPLES_UP_TO:
        triples = np.array([(i, j, k) for i in range(n) for j in range(i + 1, n) for k in range(j + 1, n)])
        if len(triples) > SUBSETS:
            triples = triples[rng.choice(len(triples), SUBSETS, replace=False)]
    else:
        triples = _random_triples(rng, n, SUBSETS)
    focals = [focal] + ([focal + focal_range * s for s in (-1.0, -0.5, 0.5, 1.0)] if focal_range > 0 else [])
    cap = (2 * problem.outlier_px) ** 2
    scored = []
    for f in focals:
        rays = np.c_[(pixels - principal) / f, -np.ones(n)]
        rays /= np.linalg.norm(rays, axis=1)[:, None]
        for t in triples:
            for R, C in p3p(points[t], rays[t]):
                errors = np.concatenate(problem.item_errors((R, C, f)))
                scored.append((float(np.sum(np.minimum(errors ** 2, cap))), (R, C, f)))
    scored.sort(key=lambda s: s[0])
    guesses = []
    spread = np.sqrt(np.mean(np.sum((points - points.mean(0)) ** 2, axis=1)))
    for _score, (R, C, f) in scored:                            # the best few, not near repeats of each other
        if all(np.linalg.norm(C - g[1]) > 0.01 * spread for g in guesses):
            guesses.append((R, C, f))
            if len(guesses) == CONSENSUS_KEEP:
                break
    return guesses


def _random_triples(rng, n, count):
    """count random triples of distinct indices below n (n > 3), without listing all n^3 / 6 of them."""
    triples = np.empty((0, 3), int)
    while len(triples) < count:
        draw = rng.integers(0, n, (2 * count, 3))
        draw = draw[(draw[:, 0] != draw[:, 1]) & (draw[:, 0] != draw[:, 2]) & (draw[:, 1] != draw[:, 2])]
        triples = np.r_[triples, draw]
    return triples[:count]


def _sweep(points, pixels, focal, principal):
    """(R, C) guesses: cameras all round the points, looking at them, rolled and backed off to fit the plate."""
    if len(points) < 2:
        return []
    centre = points.mean(0)
    spread3 = np.sqrt(np.mean(np.sum((points - centre) ** 2, axis=1)))
    q = pixels - pixels.mean(0)
    spread2 = np.sqrt(np.mean(np.sum(q ** 2, axis=1)))
    if spread3 < 1e-12 or spread2 < 1e-12:
        return []
    distance = focal * spread3 / spread2
    n = SWEEP_DIRECTIONS
    i = np.arange(n) + 0.5
    z = 1 - 2 * i / n
    a = np.pi * (1 + 5 ** 0.5) * i
    dirs = np.c_[np.sqrt(1 - z * z) * np.cos(a), np.sqrt(1 - z * z) * np.sin(a), z]
    guesses = []
    for direction in dirs:
        C = centre + direction * distance
        R = look_at(C, centre)
        projected, depth = project(R, C, focal, principal, points)
        if np.any(depth <= 0):
            continue
        p = projected - projected.mean(0)
        theta = np.arctan2(np.sum(p[:, 0] * q[:, 1] - p[:, 1] * q[:, 0]), np.sum(p * q))
        c, s = np.cos(theta), np.sin(theta)
        guesses.append((np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]]) @ R, C))
    return guesses


def _position(R, f, principal, points, pixels, edges):
    """Least-squares camera centre for a known rotation and focal, from pins and edge lines (linear), or None."""
    rows, rhs = [], []
    for X, x in zip(points, pixels):
        Q = skew(np.array([(x[0] - principal[0]) / f, (x[1] - principal[1]) / f, -1.0])) @ R
        rows.append(Q)
        rhs.append(Q @ X)
    if edges is not None:
        A, B, P1, P2 = edges
        for k in range(len(A)):
            l = np.cross([*A[k], 1.0], [*B[k], 1.0])
            g = np.array([l[0] * f, l[1] * f, -(l[0] * principal[0] + l[1] * principal[1] + l[2])]) @ R
            for P in (P1[k], P2[k]):
                rows.append(g[None])
                rhs.append(np.array([g @ P]))
    if not rows:
        return None
    M, b = np.vstack(rows), np.concatenate(rhs)
    if np.linalg.matrix_rank(M, tol=1e-9 * max(np.abs(M).max(), 1e-12)) < 3:
        return None
    return np.linalg.lstsq(M, b, rcond=None)[0]


def _axis_key(d):
    d = d / np.linalg.norm(d)
    i = np.flatnonzero(np.abs(d) > 1e-9)[0]
    return tuple(np.round(d * np.sign(d[i]), 6))               # X and -X are the same axis


def _vanishing_guesses(points, pixels, focal, principal, focal_range, axis, edges, centre=None):
    """(R, C, f) guesses from the vanishing points of two world directions with 2+ lines each (as fSpy): focal from
    the two (if free), rotation from their directions (four sign choices), position from pins and edge lines (or
    centre, when given)."""
    if axis is None:
        return []
    A, B, D = axis
    groups = {}
    for i, d in enumerate(D):
        groups.setdefault(_axis_key(d), []).append(i)
    vps = []
    for key, idx in groups.items():
        if len(idx) < 2:
            continue
        lines = np.cross(np.c_[A[idx], np.ones(len(idx))], np.c_[B[idx], np.ones(len(idx))])
        lines /= np.linalg.norm(lines[:, :2], axis=1)[:, None]
        vps.append((np.array(key), np.linalg.svd(lines)[2][-1]))
    if len(vps) < 2:
        return []
    (d1, v1), (d2, v2) = sorted(((a, b) for a in vps for b in vps if a is not b),
                                key=lambda ab: abs(ab[0][0] @ ab[1][0]))[0]   # the most nearly square pair

    f = focal
    if focal_range > 0 and abs(v1[2]) > 1e-9 and abs(v2[2]) > 1e-9:
        a = v1[:2] / v1[2] - principal
        b = v2[:2] / v2[2] - principal
        if -(a @ b) > 0:
            f = float(np.clip(np.sqrt(-(a @ b)), focal - focal_range, focal + focal_range))

    def camera_direction(v):
        c = np.array([(v[0] - principal[0] * v[2]) / f, (v[1] - principal[1] * v[2]) / f, -v[2]])
        return c / np.linalg.norm(c)

    c1, c2 = camera_direction(v1), camera_direction(v2)
    guesses = []
    for s1 in (1.0, -1.0):
        for s2 in (1.0, -1.0):
            a, b = s1 * c1, s2 * c2
            M = np.outer(a, d1) + np.outer(b, d2) + np.outer(np.cross(a, b), np.cross(d1, d2))
            U, _S, Vt = np.linalg.svd(M)
            R = U @ np.diag([1.0, 1.0, np.linalg.det(U @ Vt)]) @ Vt
            C = centre if centre is not None else _position(R, f, principal, points, pixels, edges)
            if C is not None:
                guesses.append((R, C, f))
    return guesses


def _robust(problem, state):
    """(state, robust cost) after reweighted refines: far-off pins and lines pull less and less (Cauchy, past half
    the outlier distance), so the ones that agree decide the camera."""
    scale = problem.outlier_px / 2
    for _ in range(ROBUST_ROUNDS):
        problem.set_weights(*(1.0 / np.sqrt(1.0 + (e / scale) ** 2) for e in problem.item_errors(state)))
        state, _cost = problem.refine(state, ITERATIONS)
    return state, sum(float(np.sum(np.log1p((e / scale) ** 2))) for e in problem.item_errors(state))


def enough(pins, axis, edges, free_focal):
    """Whether this many pins, axis lines and edge lines can be solved from: with too few pins and edges to place the
    camera (MIN_POSITIONAL), two axis lines give its rotation and focal; else more equations than unknowns."""
    if pins + edges < MIN_POSITIONAL:
        return axis >= 2
    return 2 * pins + axis + 2 * edges > 6 + bool(free_focal)


def missing(pins, axes, edges, free_focal):
    """(enough, [what the panel says, up to two lines]) for this many pins, axis lines along axes (a list of "X", "Y",
    "Z") and edge lines: when it can't be solved, the least that would make it so; when lines alone turn the camera
    where it stands, what would place it too. Nothing to say: (True, [])."""
    axis, place = len(axes), pins + edges

    def more(n, what):
        return f"{n} more {what}{'' if n == 1 else 's'}"

    k = next(k for k in range(1, 9) if enough(pins + k, axis, edges, free_focal) and place + k >= MIN_POSITIONAL)
    add = f"{more(k, 'pin')} (or lidar-edge lines)"
    if enough(pins, axis, edges, free_focal):
        if place >= MIN_POSITIONAL:
            return True, []
        along = f"Lines along {axes[0]} only can't fix the turn about {axes[0]}" if len(set(axes)) == 1 else \
            "Lines only turn the camera: it stays where it stands"
        return True, [along, f"To place the camera: add {add}"]
    if place < MIN_POSITIONAL:
        return False, [f"Nothing fixes where the camera is: add {add}",
                       f"or {more(2 - axis, 'axis line')} to turn it where it stands"]
    short = next(m for m in range(1, 9) if enough(pins, axis + m, edges, free_focal))
    return False, [f"Not enough to solve: add {add}", f"or {more(short, 'axis line')}"]


def _enough(problem, keep):
    pins, axis, edges = (int(np.sum(k)) for k in keep)
    equations = 2 * pins + axis + 2 * edges
    if problem.free_position:
        return pins + edges >= MIN_POSITIONAL and equations > problem.nparams
    return equations >= 2


def _limit(problem, state):
    """How far off is too far: the outlier distance, or OUTLIER_NOISE times the clicks' noise if that's more. The
    noise from the median error (so the far-off ones don't count), in plain pixels (not less the cubes), each kind
    scaled to one axis's spread (a pin's error is two axes', an edge's the mean of two), and grown by how much a fit
    with few to spare shrinks the errors it fits."""
    pins, axis, edges = problem.item_errors(state, raw=True)
    every = np.r_[pins / RAYLEIGH_MEDIAN, axis / HALF_NORMAL_MEDIAN, edges / EDGE_MEDIAN]
    every = every[np.isfinite(every)]
    if not len(every):
        return problem.outlier_px
    equations = 2 * len(pins) + len(axis) + 2 * len(edges)
    spare = equations - problem.nparams
    if spare < 1:
        return problem.outlier_px
    noise = float(np.median(every)) * np.sqrt(equations / spare)
    return max(problem.outlier_px, OUTLIER_NOISE * noise)


def _settle(problem, starts):
    """(best state, kept masks (pins, axis, edges), outlier limit px): robust refine from every start, the best by
    robust cost (ties, mirror images, go to the camera the right way up, then the one nearest the anchor), then
    whatever is too far off left out and the rest refined plainly."""
    results = [_robust(problem, s) for s in starts]
    least = min(cost for _state, cost in results)

    def preference(state):
        R = state[0]
        turn = 0.0 if problem.anchor is None else float(np.linalg.norm(rotvec(R @ problem.anchor.T)))
        return round(float(R[1, 2]), 2), -turn

    best, _cost = max((sc for sc in results if sc[1] <= least * (1 + TIE) + 1e-3), key=lambda sc: preference(sc[0]))
    errors = problem.item_errors(best)
    limit = _limit(problem, best)
    keep = tuple(e <= limit for e in errors)
    total = sum(len(e) for e in errors)
    off = sum(int(np.sum(e > problem.outlier_px)) for e in errors)    # many off by the plain distance: the lineup
    if not problem.reject:
        keep = tuple(np.ones(len(e), bool) for e in errors)
    elif off > max(1, int(total * OUTLIER_SHARE)) or not _enough(problem, keep):
        keep = tuple(np.ones(len(e), bool) for e in errors)
    problem.set_weights(*(k.astype(float) for k in keep))
    for _ in range(NOISE_ROUNDS):                              # the prior's pull shows as misfit: settle the two
        problem.noise = _noise(problem, best)
        best, _cost = problem.refine(best, ITERATIONS)
    return best, keep, limit


def _noise(problem, state):
    """The clicks' error (px) from how well what's kept fits, at most CLICK_ACCURACY (a misfit from the focal range
    being too tight isn't click error), and CLICK_ACCURACY when there's too little to tell: the tighter the clicks
    fit, the less the focal prior counts against them."""
    r = problem.residuals(state)
    if problem.free_focal:
        r = r[:-1]
    weights = np.concatenate([np.repeat(problem.weights[0], 2), problem.weights[1], np.repeat(problem.weights[2], 2)])
    dof = int(np.count_nonzero(weights)) - problem.nparams
    if dof < NOISE_DOF:
        return CLICK_ACCURACY
    data = r[len(r) - len(weights):]                           # without the anchor
    return float(np.clip(np.sqrt(data @ data / dof), NOISE_FLOOR, CLICK_ACCURACY))


def shared_focal(frames, focal, focal_range, plate_width=None, cube=0.0, guesses=()):
    """The one focal (pixels, within focal +- focal_range, the range kept under the focal as solve() does) that fits
    several frames shot on a fixed lens best. frames: [(points, pixels, principal, axis_lines, edge_lines, (R, C))],
    each refined from its camera with the focal locked at each trial value; their errors summed, each capped at the
    outlier distance (a stray pin can't steer it). guesses: focals to try as well as the grid (each frame's own).

    Every coarse trial starts from the frames' own cameras: carried over from the last trial, a trial far off (a wide
    range) left cameras the next ones couldn't recover from, and the search ended at the range's edge. The finer
    passes, close to the best, start from its cameras."""
    focal_range = min(max(focal_range, 0.0), 0.95 * focal)
    outlier_px = OUTLIER_PX * (plate_width / REFERENCE_WIDTH if plate_width else 1.0)
    problems, own = [], []
    for points, pixels, principal, axis_lines, edge_lines, pose in frames:
        problems.append(_Problem(np.asarray(points, float).reshape(-1, 3), np.asarray(pixels, float).reshape(-1, 2),
                                 np.asarray(principal, float), focal, 0.0, _lines(axis_lines, 3),
                                 _lines(edge_lines, 4), outlier_px=outlier_px, cube=cube))
        own.append(tuple(np.asarray(x, float) for x in pose))

    def cost(f, poses):
        """(summed capped errors, the frames' refined cameras) at focal f, each frame from its camera in poses."""
        total, out = 0.0, []
        for problem, (R, C) in zip(problems, poses):
            if problem.residuals((R, C, f)) is None:
                return np.inf, poses
            state, _cost = problem.refine((R, C, f), ITERATIONS // 4)
            out.append(state[:2])
            total += sum(float(np.sum(np.minimum(e ** 2, outlier_px ** 2))) for e in problem.item_errors(state))
        return total, out

    lo, hi = np.log(focal - focal_range), np.log(focal + focal_range)
    grid = np.linspace(lo, hi, 15)
    step = grid[1] - grid[0]
    tries = np.r_[grid, [g for g in np.log(np.asarray(guesses, float)) if lo <= g <= hi]]
    scored = [cost(np.exp(g), own) for g in tries]
    k = int(np.argmin([c for c, _p in scored]))
    best, poses = tries[k], scored[k][1]
    for _ in range(2):                                         # finer, in log focal, round the best
        grid = np.linspace(max(best - step, lo), min(best + step, hi), 15)
        scored = [cost(np.exp(g), poses) for g in grid]
        k = int(np.argmin([c for c, _p in scored]))
        best, poses, step = grid[k], scored[k][1], grid[1] - grid[0]
    return float(np.exp(best))


def _lines(lines, width):
    """Lists of tuples -> stacked arrays, or None when empty."""
    if not lines:
        return None
    return tuple(np.asarray([line[i] for line in lines], float).reshape(len(lines), -1) for i in range(width))


def solve(points, pixels, focal, principal, focal_range=0.0, initial=None, axis_lines=None, edge_lines=None,
          plate_width=None, cube=0.0, reject=True, fixed_position=False, follow=False):
    """Solution for the camera that fits the pins and lines.

    points, pixels: pins, world points and their plate pixels. focal is the rough focal length in pixels; the solved
    focal stays within focal +- focal_range (pixels; 0 locks it), pulled toward focal where the pins and lines
    don't decide it. principal is the optical centre in pixels. plate_width (pixels) scales how far off a pin or
    line must be to be left out (OUTLIER_PX at REFERENCE_WIDTH).
    initial is an optional (R, C) guess, such as the camera as it stands.
    axis_lines: [(a, b, direction)]: plate segment a-b (pixels) drawn along a world direction.
    edge_lines: [(a, b, p1, p2)]: plate segment a-b drawn along the world edge through p1 and p2.
    cube: world size (scene units) of a cube round each pin's lidar point (and each lidar edge end) in which the point
    may sit anywhere: its picked position is approximate. Within the cube (its half-size at the point's depth, in
    pixels) a point pulls only slightly, less the nearer it is; beyond, in full. 0: the points are exact.
    reject=False: nothing is left out, for pins and lines a solve has already chosen (a lineup's, re-solved: left to
    choose again, a second pass drops the next-worst pin of the few left, and the camera with it).

    With fewer than MIN_POSITIONAL pins and edges nothing fixes where the camera is: if there are axis lines (2+)
    and an initial camera, its rotation and focal are solved from the lines and it stays where it is (as fSpy
    without an origin); Solution.position_fixed says so. fixed_position: the same from one or more pins, however
    many there are: the camera turns where initial stands to fit them (a pull by eye with too few pins to place it).
    follow: start from initial alone, no other guess tried: fast, for a camera that only moves on (a drag).
    """
    points = np.asarray(points, float).reshape(-1, 3)
    pixels = np.asarray(pixels, float).reshape(-1, 2)
    principal = np.asarray(principal, float)
    if len(points) != len(pixels):
        raise ValueError("points and pixels differ in length")
    axis = _lines(axis_lines, 3)
    edges = _lines(edge_lines, 4)
    n, m, k = len(points), len(axis_lines or ()), len(edge_lines or ())
    focal_range = min(max(focal_range, 0.0), 0.95 * focal)     # keep the focal positive
    outlier_px = OUTLIER_PX * (plate_width / REFERENCE_WIDTH if plate_width else 1.0)
    if fixed_position or n + k < MIN_POSITIONAL:
        if (m < 2 and not (fixed_position and n)) or initial is None:
            raise ValueError(f"Not enough to solve: {n} pins, {k} lidar edges, {m} axis lines. Draw 2+ lines to set "
                             f"rotation and focal; add 2+ pins to also place the camera")
        return _solve_rotation(points, pixels, focal, principal, focal_range, initial, axis, edges, outlier_px, cube,
                               reject)
    if not enough(n, m, k, focal_range > 0):
        raise ValueError(f"Not enough to solve: {n} pins, {k} lidar edges, {m} axis lines. Need "
                         f"{7 + (focal_range > 0)}+ in all, counting pins and edges twice")
    problem = _Problem(points, pixels, principal, focal, focal_range, axis, edges, outlier_px=outlier_px, cube=cube)
    problem.reject = reject

    def valid(state):
        return problem.residuals(state) is not None

    starts = [(initial[0], initial[1], focal)] if initial is not None else []
    if not (follow and starts and valid(starts[0])):
        starts += _vanishing_guesses(points, pixels, focal, principal, focal_range, axis, edges)
        starts += _consensus(problem, focal, focal_range)
    starts = [s for s in starts if valid(s)]
    if len(points) < 3 or not starts:
        # Too few pins for the consensus: a sweep looking at the pins and the edges' ends (taking each end at its
        # end of the drawn segment).
        pose_only = _Problem(points, pixels, principal, focal, 0.0, axis, edges)
        sweep_points, sweep_pixels = points, pixels
        if edges is not None:
            sweep_points = np.r_[points, edges[2], edges[3]]
            sweep_pixels = np.r_[pixels, edges[0], edges[1]]
        coarse = sorted((pose_only.refine((R, C, focal), SWEEP_ITERATIONS)
                         for R, C in _sweep(sweep_points, sweep_pixels, focal, principal)
                         if valid((R, C, focal))), key=lambda sc: sc[1])
        starts += [state for state, _cost in coarse[:SWEEP_KEEP]]
    if not starts:
        raise ValueError("No camera sees every pin and edge in front of it; check them")
    best, keep, limit = _settle(problem, starts)
    return _solution(problem, best, keep, limit, points, pixels, focal, principal, focal_range)


def _solve_rotation(points, pixels, focal, principal, focal_range, initial, axis, edges, outlier_px, cube=0.0,
                    reject=True):
    """Rotation and focal from the lines, the camera kept at initial's centre; the rotation the lines leave free is
    held near initial's."""
    R0, C0 = (np.asarray(x, float) for x in initial)
    problem = _Problem(points, pixels, principal, focal, focal_range, axis, edges, fixed_position=True, anchor=R0,
                       outlier_px=outlier_px, cube=cube)
    problem.reject = reject
    starts = [(R0, C0, focal)]
    starts += [(R, C0, f) for R, _C, f in _vanishing_guesses(points, pixels, focal, principal, focal_range, axis,
                                                             edges, centre=C0)]
    starts = [s for s in starts if problem.residuals(s) is not None]
    if not starts:
        raise ValueError("The camera doesn't see every pin and edge in front of it; check them")
    best, keep, limit = _settle(problem, starts)
    sol = _solution(problem, best, keep, limit, points, pixels, focal, principal, focal_range)
    sol.position_fixed = True
    return sol


def _solution(problem, best, keep, limit, points, pixels, focal, principal, focal_range):
    R, C, f = best
    f = float(f)
    projected, _depth = project(R, C, f, principal, points)
    residuals = projected - pixels
    pin_errors, axis_errors, edge_errors = problem.item_errors(best, raw=True)     # reported in plain pixels
    kept = np.r_[pin_errors[keep[0]], axis_errors[keep[1]], edge_errors[keep[2]]]
    rms = float(np.sqrt(np.mean(kept ** 2))) if len(kept) else 0.0
    focal_sigma = 0.0
    at_limit = False
    determined = True
    if problem.free_focal:
        at_limit = abs(f - focal) > 0.98 * focal_range
        r = problem.residuals(best)
        J = problem.jacobian(best, r)
        J, r = J[:-1], r[:-1]                                  # the constraints, without the prior
        dof = int(np.count_nonzero(np.any(J != 0, axis=1))) - problem.nparams     # left-out rows don't count
        variance = max((r @ r) / dof if dof > 0 else 0.0, CLICK_ACCURACY ** 2)
        information = J.T @ J / variance
        information[-1, -1] += 1 / problem.prior_sigma ** 2
        sigma = np.sqrt(max(np.linalg.pinv(information)[-1, -1], 0.0))          # of log f, prior included
        focal_sigma = float(f * sigma)
        # Little better known than from the prior alone (e.g. verticals on a level camera and one horizontal
        # direction): the focal is mostly the rough focal.
        determined = sigma < FROM_DATA * problem.prior_sigma
    return Solution(R, C, f, residuals, rms, focal_sigma, at_limit, axis_errors, edge_errors,
                    focal_determined=determined, left_out=tuple(~k for k in keep), outlier_px=limit)
