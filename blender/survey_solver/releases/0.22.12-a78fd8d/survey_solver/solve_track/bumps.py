"""The Patch stage (no bpy): jumps in a solved camera path found, and those the plate doesn't call for patched
(docs/designs/solve-split.md).

1.  Find: each frame's change of motion (second difference of the centre, and of the rotation) against the frames
    round it (median and MAD over +-WINDOW frames). A frame far outside its neighbours' wobble is flagged; flagged
    frames next to each other are one bump.
2.  Investigate: a smooth camera through the bump, from cubic fits to the ANCHOR good frames on each side (keys
    inside it pin the fit and never move). Each bumped frame's spots are measured through the solved camera and the
    smooth one. Only spots that can judge: their points as cast on the lidar (the adjustment lets points slide, and
    they slide with a bad camera), and only spots cast away from the bump (one cast during it was cast from its
    cameras, so it agrees with them by construction).
3.  Decide: if the smooth camera fits the spots within PATCH_PX of the solved one, the plate doesn't call for the
    jump: the solve made it, and the frames get the smooth camera. If it fits clearly worse, the spots call for it (a
    knock on set, or spots on something that moves): kept, and reported with where on the plate those spots sit.
"""
import numpy as np

from .. import camera_math
from . import measures, review, track

WINDOW = 10               # frames each side for the local baseline
SPREAD = 6.0              # a frame's change of motion this many MADs above its neighbours' median is a jump
FLOOR_M = 0.003           # and at least this much (centre, per frame^2)...
FLOOR_DEG = 0.05          # ...or this (rotation): below these, wobble isn't worth a look
ANCHOR = 6                # good frames each side the smooth camera is fitted to
PATCH_PX = 1.0            # the smooth camera may fit the spots this much worse and still be taken (on 301_042_1000,
                          # 0.3 left a bump at 1903 over a smooth plate unpatched: it fit 0.63 px worse)
MARGIN = 3                # spots cast this close to a bump, or in it, don't judge it
MIN_JUDGES = 30           # fewer judging spots than this on a frame: all its spots judge


def _outliers(v, floor):
    out = np.zeros(len(v), bool)
    for i in range(len(v)):
        lo, hi = max(0, i - WINDOW), min(len(v), i + WINDOW + 1)
        nb = np.r_[v[lo:i], v[i + 1:hi]]
        med = np.median(nb)
        mad = np.median(np.abs(nb - med)) * 1.4826 + 1e-12
        out[i] = v[i] > floor and v[i] > med + SPREAD * mad
    return out


def _bumps(flag):
    """[(first, last)] index runs of flagged frames, each widened by one (a jump shows on the frames either side)."""
    out = []
    for i in np.flatnonzero(flag):
        s, e = max(0, i - 1), min(len(flag) - 1, i + 1)
        if out and s <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def _anchors(s, e, n, bad):
    """ANCHOR frames each side of s..e, the nearest not themselves in a bump (a bridge from bad frames is bad)."""
    before = [i for i in range(s - 1, -1, -1) if not bad[i]][:ANCHOR][::-1]
    after = [i for i in range(e + 1, n) if not bad[i]][:ANCHOR]
    return before, after


def _smooth(R, C, s, e, before, after, pinned):
    """(R list, C (k, 3)) for frames s..e: cubic fits through the anchors and the pinned frames inside (keys); the
    rotation as small turns from the last anchor before the bump."""
    use = before + [i for i in pinned if s <= i <= e] + after
    t = np.array(use, float)
    deg = min(3, len(use) - 1)
    R0 = R[before[-1]]
    turns = np.array([camera_math.rotvec(R[i] @ R0.T) for i in use])
    inside = np.arange(s, e + 1, dtype=float)
    Cs = np.stack([np.polyval(np.polyfit(t, C[use, k], deg), inside) for k in range(3)], 1)
    Ts = np.stack([np.polyval(np.polyfit(t, turns[:, k], deg), inside) for k in range(3)], 1)
    return [camera_math.rotation(tv) @ R0 for tv in Ts], Cs


def bridge(R, C, s, e, bad, pinned):
    """(R list, C (k, 3)) for frames s..e (indices into R and C, one per frame in order): the smooth camera from cubic
    fits to the ANCHOR good frames each side (bad: frames not to anchor on) and the pinned frames inside (the keys),
    or None if too near the end of the shot (under ANCHOR / 2 good frames a side)."""
    before, after = _anchors(s, e, len(C), bad)
    if len(before) < ANCHOR // 2 or len(after) < ANCHOR // 2:
        return None
    return _smooth(R, C, s, e, before, after, pinned)


def _judges(runs, f, lo, hi):
    """[(xy, points as cast, weights)] of frame f's spots cast outside lo..hi (all of them if too few are)."""
    picked, every = [], []
    for o, sp in runs:
        if f not in o:
            continue
        sid, xy = o[f].sid, o[f].xy
        w = sp.weights(sid)
        every.append((xy, sp.P0[sid], w))
        keep = (sp.cast_frame[sid] < lo) | (sp.cast_frame[sid] > hi)
        picked.append((xy[keep], sp.P0[sid][keep], w[keep]))
    return picked if sum(len(p[0]) for p in picked) >= MIN_JUDGES else every


def _where(cam, obs, smooth):
    """[x, y]: where the fifth of the spots that most favour the solved camera over the smooth one sit, their centre
    as shares of the plate's width and height from the top left. None where no spot is seen."""
    if not sum(len(xy) for xy, _p, _w in obs):
        return None
    xy = np.concatenate([xy for xy, _p, _w in obs])
    P = np.concatenate([p for _xy, p, _w in obs])
    a, _d = cam.image_xy(P)
    b, _d = smooth.image_xy(P)
    gain = np.linalg.norm(b - xy, axis=1) - np.linalg.norm(a - xy, axis=1)
    top = xy[gain >= np.percentile(gain, 80)] / np.array(cam.size, float)
    return [float(top[:, 0].mean()), float(top[:, 1].mean())]


def patch(solved, runs, log=track.quiet, force=(), keys=()):
    """(solved with the solve's jumps patched, bumps [{from, to, action, cost_px, moved_cm, where}]). solved: {frame:
    (Cam, spots, px)}; runs: [(out, Spots)]; force: [(first, last)] frame ranges smoothed whatever the spots say;
    keys: the key frames, never moved. action: "patched", "kept" (the spots call for it; where: [x, y] on the plate,
    see _where) or "left" (too near the end of the shot to bridge)."""
    frames = sorted(solved)
    n = len(frames)
    if n < 2 * ANCHOR + 3:
        return solved, []
    R = [solved[f][0].R for f in frames]
    C = np.array([solved[f][0].C for f in frames])
    a, r = review.accel(R, C)
    flag = _outliers(a, FLOOR_M) | _outliers(r, FLOOR_DEG)
    at = {f: i for i, f in enumerate(frames)}
    forced = [(at[lo], at[hi]) for lo, hi in force if lo in at and hi in at]
    found = [b for b in _bumps(flag) if not any(fs <= b[1] and b[0] <= fe for fs, fe in forced)]
    is_key = np.array([f in set(keys) for f in frames])
    bad = np.zeros(n, bool)
    for s, e in found + forced:
        bad[s:e + 1] = True
    bad &= ~is_key                                             # a key is never bad: it anchors
    out, bumps = dict(solved), []
    for s, e in sorted(found + forced):
        by_hand = (s, e) in forced
        span = f"{frames[s]}-{frames[e]}"
        jump = f"jump {a[s:e + 1].max() * 1000:.1f} mm, {r[s:e + 1].max():.2f} deg"
        rec = {"from": frames[s], "to": frames[e], "action": "left", "cost_px": None, "moved_cm": None, "where": None}
        bridged = bridge(R, C, s, e, bad, np.flatnonzero(is_key))
        if bridged is None:
            bumps.append(rec)
            log(f"   bump {span} ({jump}): too near the end of the shot to bridge, left")
            continue
        Rs, Cs = bridged
        rows = []                                              # (frame, smooth camera, how much worse it fits)
        for k, i in enumerate(range(s, e + 1)):
            if is_key[i]:
                continue
            f, cam = frames[i], solved[frames[i]][0]
            smooth = cam.moved(Rs[k], Cs[k])
            obs = _judges(runs, f, frames[s] - MARGIN, frames[e] + MARGIN)
            rows.append((f, smooth, measures.fit_px(smooth, obs) - measures.fit_px(cam, obs)))
        if not rows:
            continue
        cost = float(np.nanmax([w for _f, _s, w in rows]))
        moved = max(np.linalg.norm(sm.C - solved[f][0].C) for f, sm, _w in rows) * 100
        rec.update(cost_px=cost, moved_cm=float(moved))
        if by_hand or cost <= PATCH_PX:
            for f, smooth, _w in rows:
                out[f] = (smooth, solved[f][1], measures.frame_px(smooth, runs, f))
            rec["action"] = "patched"
            log(f"   bump {span}: " + ("smoothed by hand" if by_hand else "the solve's, patched")
                + f" ({jump}; a smooth camera fits its spots {cost:+.2f} px; moved up to {moved:.1f} cm)")
        else:
            seen = [k for k, (_f, _s, w) in enumerate(rows) if np.isfinite(w)] or [len(rows) // 2]
            f, smooth, _w = rows[min(seen, key=lambda k: abs(k - len(rows) // 2))]    # nearest the middle with spots
            where = _where(solved[f][0], _judges(runs, f, frames[s] - MARGIN, frames[e] + MARGIN), smooth)
            rec.update(action="kept", where=where)
            log(f"   bump {span}: the spots call for it, kept ({jump}; a smooth camera fits {cost:+.2f} px worse; "
                + (f"the spots favouring it sit round {where[0]:.0%}, {where[1]:.0%} of the plate)" if where
                   else "no spots seen to place it)"))
        bumps.append(rec)
    return out, bumps
