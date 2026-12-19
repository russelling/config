"""Lidar Track's adjustment (no bpy, numpy only): the cameras of a run of frames and the spots they see, solved
together (from the spike's window_adjust).

Cameras are camera_math.py's: R world -> camera, C the centre, looking down -Z, pixels with y up. A spot's point stays on
the lidar: it may slide in the surface's tangent plane where it was cast, P = P0 + a t1 + b t2, held there by a weak
prior (SLIDE_M, or per spot). Fixed spots don't move. A camera moves by a small turn applied to its rotation,
R <- rotation(d) R, and a shift of its centre, so a camera turned past 180 degrees has no seam.

Options: smoothness (the frames are consecutive; a change of velocity of SMOOTH_M or SMOOTH_RAD in one frame costs as
much as 1 px), and soft poses (keys pulled toward their lineups). Levenberg-Marquardt, the spots eliminated first
(the Schur complement), so the system solved has six unknowns per free camera.

With survey_core the work that goes with the number of observations is Rust on all threads: what each observation
adds to the equations and the cost (adjust_terms, adjust_cost), and the reduced camera system, built banded with the
spots eliminated and solved there (camera_system: never dense, which at 951 frames is 260 MB a step). The numpy here
does the same, dense, and is the check on it (tests/test_lidar_track.py, CoreAdjust).
"""
import numpy as np

from .. import camera_math

SLIDE_M = 0.2              # a spot sliding this far along the surface costs as much as 1 px on one observation
SMOOTH_M = 0.005
SMOOTH_RAD = np.radians(0.1)
HUBER_PX = 1.5


def tangents(normals):
    """(N, 2, 3): two unit vectors spanning the plane perpendicular to each normal."""
    n = normals / np.linalg.norm(normals, axis=1, keepdims=True)
    helper = np.where(np.abs(n[:, [2]]) < 0.9, np.array([[0.0, 0, 1]]), np.array([[1.0, 0, 0]]))
    t1 = np.cross(n, helper)
    t1 /= np.linalg.norm(t1, axis=1, keepdims=True)
    return np.stack([t1, np.cross(n, t1)], axis=1)


def points(P0, T, ab, sid):
    return P0[sid] + ab[sid, :1] * T[sid, 0] + ab[sid, 1:] * T[sid, 1]


def _skew(v):
    """(N, 3, 3): skew(v) @ u = v x u."""
    s = np.zeros(v.shape[:-1] + (3, 3))
    s[..., 0, 1], s[..., 0, 2], s[..., 1, 2] = -v[..., 2], v[..., 1], -v[..., 0]
    s[..., 1, 0], s[..., 2, 0], s[..., 2, 1] = v[..., 2], -v[..., 1], v[..., 0]
    return s


def robust(r, wo):
    """(Huber weights times the observations' own, robust cost)."""
    e = np.linalg.norm(r, axis=1)
    hub = np.where(e <= HUBER_PX, 1.0, HUBER_PX / np.maximum(e, 1e-12))
    return wo * hub, float(np.sum(wo * np.where(e <= HUBER_PX, e ** 2, 2 * HUBER_PX * e - HUBER_PX ** 2)))


class _State:
    def __init__(self, R, C, ab):
        self.R, self.C, self.ab = [np.asarray(r, float) for r in R], np.asarray(C, float), ab


def _flat(obs):
    """(starts (F + 1,), pixels (M, 2), sid (M,), weights (M,)): the frames' observations end to end, as survey_core
    takes them; frame i's are starts[i]..starts[i + 1]."""
    starts = np.cumsum([0] + [len(o[1]) for o in obs]).astype(np.int64)
    if not starts[-1]:
        return starts, np.zeros((0, 2)), np.zeros(0, np.int64), np.zeros(0)
    return (starts, np.ascontiguousarray(np.concatenate([o[0] for o in obs]), float),
            np.concatenate([o[1] for o in obs]).astype(np.int64),
            np.ascontiguousarray(np.concatenate([o[2] for o in obs]), float))


def _cost(state, f, pp, obs, P0, T, moving, slide_w, sw, prior, core=None, flat=None):
    if core is not None:
        cost = core.adjust_cost(np.array(state.R), state.C, f, pp, P0, T, state.ab, *flat, HUBER_PX)
    else:
        cost = 0.0
        for i, (uv, sid, wo) in enumerate(obs):
            px, _d = camera_math.project(state.R[i], state.C[i], f[i], pp[i], points(P0, T, state.ab, sid))
            cost += robust(px - uv, wo)[1]
    cost += float(np.sum(slide_w[:, None] * state.ab[moving] ** 2))
    if sw[0] and len(state.R) >= 3:
        turn, move = camera_math.second_differences(state.R, state.C)
        cost += sw[0] * float(sum(np.sum(t ** 2) for t in turn))
        cost += sw[1] * float(np.sum(move ** 2))
    for i, (R0, C0, wr, wc) in prior.items():
        cost += wr * float(np.sum(camera_math.rotvec(state.R[i] @ R0.T) ** 2)) + wc * float(np.sum((state.C[i] - C0) ** 2))
    return cost


def _solve_cameras(S, damp, rhs):
    """x with (S + diag(damp)) x = rhs. S is survey_core's CameraSystem (an envelope Cholesky: the system is banded,
    cameras coupling only through the spots they share and their neighbours; a dense solve of 951 frames took 25 s)
    or dense (numpy); numpy's general solve when dense, or if it isn't positive definite."""
    if not isinstance(S, np.ndarray):
        x = S.solve(np.ascontiguousarray(damp), np.ascontiguousarray(rhs))
        if x is not None:
            return x
        S = S.dense()
    return np.linalg.solve(S + np.diag(damp), rhs)


def _between(state, free, col, sw, prior):
    """The terms between free cameras that are diagonal per 6 x 6 block, in the order they're added: the smoothness
    (second differences, [1, -2, 1] over three frames; sw its weights, 0 for none) and the soft poses. (a (K,), b (K,),
    d (K, 6)): the block of cameras (a, b) (columns among the free) gets d along its diagonal; (gi (L,), gd (L, 6)):
    camera gi's gradient gets gd."""
    a, b, d, gi, gd = [], [], [], [], []
    nf = len(state.R)
    if sw[0] and nf >= 3:
        turn, move = camera_math.second_differences(state.R, state.C)
        wd = np.r_[np.full(3, sw[0]), np.full(3, sw[1])]
        d2 = np.concatenate([turn, move], axis=1)              # (F - 2, 6)
        coef = np.array([1.0, -2.0, 1.0])
        three = np.arange(nf - 2)[:, None] + np.arange(3)      # (F - 2, 3): each frame with one either side
        ok = free[three]
        gi.append(col[three][ok])
        gd.append((coef[None, :, None] * wd * d2[:, None, :])[ok])
        fa, fb = np.broadcast_arrays(three[:, :, None], three[:, None, :])
        ok = free[fa] & free[fb]
        a.append(col[fa][ok])
        b.append(col[fb][ok])
        d.append(np.broadcast_to((coef[:, None] * coef[None, :])[None, :, :, None] * wd, fa.shape + (6,))[ok])
    for i, (R0, C0, wr, wc) in prior.items():                  # soft poses
        if free[i]:
            a.append([col[i]])
            b.append([col[i]])
            d.append([[wr] * 3 + [wc] * 3])
            gi.append([col[i]])
            gd.append([np.r_[wr * camera_math.rotvec(state.R[i] @ R0.T), wc * (state.C[i] - C0)]])

    def cat(parts, dtype, width=None):
        shape = (-1,) if width is None else (-1, width)
        return (np.concatenate([np.asarray(p, dtype).reshape(shape) for p in parts]) if parts
                else np.zeros((0,) if width is None else (0, width), dtype))
    return cat(a, np.int64), cat(b, np.int64), cat(d, float, 6), cat(gi, np.int64), cat(gd, float, 6)


def _schur(S, ncam, e_cam, e_pt, B, E, chunk=1_000_000):
    """S -= the spots' share of the camera system: for each spot, every pair (a, b) of its observations adds
    B[a] E[b]^T to the block of cameras (e_cam[a], e_cam[b]). Pairs are built in chunks and summed per camera pair
    by sorting (a loop over spots in Python was most of the adjustment's time)."""
    if not len(e_pt):
        return
    order = np.argsort(e_pt, kind="stable")
    pt = e_pt[order]
    starts = np.flatnonzero(np.r_[True, pt[1:] != pt[:-1]])
    counts = np.diff(np.r_[starts, len(pt)])
    k = np.repeat(counts, counts)                              # per observation (sorted): its spot's count
    s = np.repeat(starts, counts)                              # and where its spot's observations start
    S4 = S.reshape(ncam, 6, ncam, 6)
    q0 = 0
    while q0 < len(pt):
        q1 = q0 + max(1, int(np.searchsorted(np.cumsum(k[q0:]), chunk)))
        reps = k[q0:q1]
        ii = np.repeat(np.arange(q0, q1), reps)
        first = np.repeat(np.cumsum(reps) - reps, reps)
        jj = np.repeat(s[q0:q1], reps) + np.arange(len(ii)) - first
        a, b = order[ii], order[jj]
        key = e_cam[a] * ncam + e_cam[b]
        by = np.argsort(key, kind="stable")
        a, b, key = a[by], b[by], key[by]
        Ba, Eb = B[a], E[b]
        blocks = (Ba[:, :, None, 0] * Eb[:, None, :, 0] + Ba[:, :, None, 1] * Eb[:, None, :, 1]).reshape(-1, 36)
        first = np.flatnonzero(np.r_[True, key[1:] != key[:-1]])
        uk = key[first]
        S4[uk // ncam, :, uk % ncam, :] -= np.add.reduceat(blocks, first, axis=0).reshape(-1, 6, 6)
        q0 = q1


def _terms(state, f, pp, free, obs, P0, T, col, pcol, ncam, npt):
    """(Hcc (ncam, 6, 6), g (ncam, 6), Hpp (npt, 2, 2), gp (npt, 2), e_cam (m,), e_pt (m,), E (m, 6, 2)): the normal
    equations from the observations. Per free camera its block and gradient; per moving spot its block and gradient
    (without its slide prior); per observation of a moving spot from a free camera, the block that couples them."""
    Hcc, g = np.zeros((ncam, 6, 6)), np.zeros((ncam, 6))
    Hpp, gp = np.zeros((npt, 2, 2)), np.zeros((npt, 2))
    e_cam, e_pt, e_mat = [], [], []
    for i, (uv, sid, wo) in enumerate(obs):
        X = points(P0, T, state.ab, sid)
        Xc = (X - state.C[i]) @ state.R[i].T
        d = -Xc[:, 2]
        r = pp[i] + f[i] * Xc[:, :2] / d[:, None] - uv
        w, _c = robust(r, wo)
        Jxc = np.zeros((len(d), 2, 3))                         # d pixel / d camera-space point
        Jxc[:, 0, 0] = Jxc[:, 1, 1] = f[i] / d
        Jxc[:, 0, 2], Jxc[:, 1, 2] = f[i] * Xc[:, 0] / d ** 2, f[i] * Xc[:, 1] / d ** 2
        Jc = np.concatenate([Jxc @ -_skew(Xc), Jxc @ -state.R[i]], axis=2)   # (n, 2, 6): turn, then centre
        if free[i]:
            Hcc[col[i]] = np.einsum("nai,n,naj->ij", Jc, w, Jc)
            g[col[i]] = np.einsum("nai,n,na->i", Jc, w, r)
        m = pcol[sid] >= 0
        if not m.any():
            continue
        Jp = Jxc[m] @ state.R[i] @ T[sid[m]].transpose(0, 2, 1)             # (n, 2, 2): d pixel / d (a, b)
        pc, wm, rm = pcol[sid[m]], w[m], r[m]
        np.add.at(Hpp, pc, np.einsum("nai,n,naj->nij", Jp, wm, Jp))
        np.add.at(gp, pc, np.einsum("nai,n,na->ni", Jp, wm, rm))
        if free[i]:
            e_cam.append(np.full(len(pc), col[i]))
            e_pt.append(pc)
            e_mat.append(np.einsum("nai,n,naj->nij", Jc[m], wm, Jp))
    if e_cam:
        return Hcc, g, Hpp, gp, np.concatenate(e_cam), np.concatenate(e_pt), np.concatenate(e_mat)
    return Hcc, g, Hpp, gp, np.zeros(0, int), np.zeros(0, int), np.zeros((0, 6, 2))


def _sum_by(index, values, n):
    """(n, K): values (M, K) summed into the rows index (M,) names (np.add.at, many times faster)."""
    return np.stack([np.bincount(index, values[:, k], n) for k in range(values.shape[1])], axis=1)


def adjust(R, C, f, pp, free, obs, P0, T, ab, fixed, iterations=6, smooth=False, prior=None, slide=None, core=None,
           step=None, trace=None):
    """Refined (R list, C (F, 3), ab). R, C, f (F,), pp (F, 2): the cameras; free (F,) which move; obs [(pixels (n, 2)
    camera_math.py's, sid (n,), weight (n,))] per frame; P0 (S, 3), T (S, 2, 3), ab (S, 2) the spots and their slides; fixed
    (S,) spots that don't move. prior {frame index: (R0, C0, weight per rad^2, weight per m^2)}: soft poses. slide
    (S,): each spot's slide prior, m (default SLIDE_M). core: survey_core, which does the work that goes with the
    number of observations (numpy otherwise). step(done, iterations): called after each iteration (progress; it may
    raise to stop). trace: a list the cost is added to, at the start and after each iteration (has it settled?)."""
    prior = dict(prior or {})
    state = _State(R, C, np.array(ab, float))
    cams = np.flatnonzero(free)
    col = -np.ones(len(free), int)
    col[cams] = np.arange(len(cams))
    seen = np.unique(np.concatenate([o[1] for o in obs])) if obs else np.zeros(0, int)
    moving = seen[~fixed[seen]]
    pcol = -np.ones(len(P0), int)
    pcol[moving] = np.arange(len(moving))
    nc, npt = 6 * len(cams), len(moving)
    slide_w = 1.0 / (np.full(len(moving), SLIDE_M) if slide is None else np.asarray(slide, float)[moving]) ** 2
    sw = (1.0 / SMOOTH_RAD ** 2, 1.0 / SMOOTH_M ** 2) if smooth else (0.0, 0.0)
    f, pp = np.ascontiguousarray(f, float), np.ascontiguousarray(pp, float)
    P0, T = np.ascontiguousarray(P0, float), np.ascontiguousarray(T, float)
    flat = _flat(obs) if core is not None else None
    cost = _cost(state, f, pp, obs, P0, T, moving, slide_w, sw, prior, core, flat)
    lam = 1e-3
    trace = [] if trace is None else trace
    trace.append(cost)
    for it in range(iterations):
        if step is not None and it:
            step(it, iterations)
        if core is not None:
            Hcc, gc, Hpp, gp, e_cam, e_pt, e_mat = core.adjust_terms(
                np.array(state.R), state.C, f, pp, P0, T, state.ab, *flat, col.astype(np.int64),
                pcol.astype(np.int64), len(cams), npt, HUBER_PX)
        else:
            Hcc, gc, Hpp, gp, e_cam, e_pt, e_mat = _terms(state, f, pp, free, obs, P0, T, col, pcol, len(cams), npt)
        ea, eb, ed, gi, gd = _between(state, free, col, sw, prior)
        g = gc.reshape(-1)
        np.add.at(g.reshape(len(cams), 6), gi, gd)
        Hpp = Hpp + np.eye(2)[None] * slide_w[:, None, None]
        gp = gp + slide_w[:, None] * state.ab[moving]
        Hpp_inv = np.linalg.inv(Hpp)
        if core is not None:                                   # banded, in Rust, each observation's B worked out there
            e_cam, e_pt = e_cam.astype(np.int64), e_pt.astype(np.int64)
            e_mat = np.ascontiguousarray(e_mat)
            S, share = core.camera_system(len(cams), np.ascontiguousarray(Hcc), ea, eb, ed, e_cam, e_pt,
                                          np.ascontiguousarray(Hpp_inv), np.ascontiguousarray(gp), e_mat)
            rhs = g - share
            diag = S.diagonal()
        else:                                                  # dense, the check
            B = e_mat @ Hpp_inv[e_pt]                           # (m, 6, 2)
            rhs = g.copy()
            if len(e_pt):
                rhs -= _sum_by(e_cam, np.einsum("mij,mj->mi", B, gp[e_pt]), len(cams)).reshape(-1)
            S, k, six = np.zeros((nc, nc)), np.arange(len(cams)), np.arange(6)
            S4 = S.reshape(len(cams), 6, len(cams), 6)
            S4[k, :, k, :] = Hcc
            np.add.at(S4, (ea[:, None], six, eb[:, None], six), ed)
            _schur(S, len(cams), e_cam, e_pt, B, e_mat)
            diag = np.diag(S)
        while True:
            dc = -_solve_cameras(S, lam * (diag + 1e-9), rhs) if nc else np.zeros(0)
            back = np.zeros((npt, 2))
            if len(e_pt) and core is not None:
                back = core.spots_back(npt, e_cam, e_pt, e_mat, np.ascontiguousarray(dc))
            elif len(e_pt):
                back = _sum_by(e_pt, np.einsum("mij,mi->mj", e_mat, dc.reshape(-1, 6)[e_cam]), npt)
            Hl = Hpp + lam * np.eye(2) * Hpp[:, [0, 1], [0, 1]][:, :, None]
            dp = -np.linalg.solve(Hl, (gp + back)[..., None])[..., 0]
            trial = _State(state.R, state.C.copy(), state.ab.copy())
            if len(cams):
                step6 = dc.reshape(-1, 6)
                turned = camera_math.rotations(step6[:, :3]) @ np.array([state.R[i] for i in cams])
                for k, i in enumerate(cams):
                    trial.R[i] = turned[k]
                trial.C[cams] = state.C[cams] + step6[:, 3:]
            trial.ab[moving] += dp
            cost2 = _cost(trial, f, pp, obs, P0, T, moving, slide_w, sw, prior, core, flat)
            if cost2 <= cost:
                state, cost = trial, cost2
                trace.append(cost)
                lam = max(lam / 3, 1e-7)
                break
            lam *= 4
            if lam > 1e6:
                return state.R, state.C, state.ab
        if np.abs(dc).max(initial=0) < 1e-9 and np.abs(dp).max(initial=0) < 1e-8:
            break
    return state.R, state.C, state.ab
