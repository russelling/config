"""The Refine stage (no bpy): once every frame has a rough camera, each spot is looked for on every frame near the one it
was cast on, where that frame's camera puts its lidar point, by matching its cast-frame patch there (the warp refine
alone). The cameras are then adjusted together, the spots cast again from the cameras their frames now have, the reach
doubled, and so on (docs/designs/lidar-track.md, The Refine stage).

Frame-to-frame following loses the set's spots fast (10 of 217 left after 12 frames of a fast pan, tests/hard_shot.py),
replaces them with spots cast from the estimated camera, and never follows one across a lineup. Looked for from its
lidar point, a spot is found wherever it shows: after something passed in front of it, and on both sides of a lineup.
"""
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from .. import camera_math, solve
from . import bundle, measures, track, warp

PER_FRAME = 150           # spots taken from each frame they were cast on, spread over the plate
SPREAD_CELL = 48          # px: one spot per cell of this size, the lowest generation first
REACHES = (4, 8, 16, 32, 64)   # frames either side of a spot's cast frame it's looked for on, a round each. The long
                          # ones are what stop a stretch sliding sideways with a small turn, which spots seen over 16
                          # frames can't tell from the truth: stopped at 16, 1645-1951 of 301_042_1000 sat 5-9 cm to
                          # the side of where 64 puts it, and the spots 20 cm from the lidar, not 9 (0.13.9)
ROUNDS = len(REACHES)
SEEN_SHARE = 0.4          # a spot found on under this share of the frames it was looked for on is dropped: it is on
                          # something that moves, or its lidar point is wrong
MIN_LOOKS = 6             # ... once it has been looked for on this many
CAST_EVERY = 16           # frames: where the runs cast no spot for this long, spots are cast here (cast_between)
KEY_GIVE = (0.2, 1.0)     # m, degrees: a lineup's camera this far from where it was lined up costs as much as one spot
                          # 1 px off, which against the hundreds of spots on its frame holds next to nothing: here the
                          # spots, and the lineup's pins among them, place the lineups. Made to hold (costing as much
                          # as every spot on the frame 1 px off) the lineups' own error stays in the solve: 12.3 cm
                          # median against 3.6 on the hard shot lined up as by hand, 6.8 at (0.5, 3), 4.5 at (1, 5)
PIN_GEN = -6              # a lineup's pin counts as a spot of this generation: GEN_WEIGHT ** -6, about 8 spots


def gather(runs, cams):
    """One Spots of the runs' spots worth keeping (PER_FRAME from each cast frame with a camera in cams, one per
    SPREAD_CELL, low generations first, a whole reference patch), their cast cameras set to cams'."""
    by_frame = {}
    for r, (_out, sp) in enumerate(runs):
        whole = np.all(np.isfinite(sp.patch), axis=1)
        for i in np.flatnonzero(whole & (sp.cast_frame >= 0)):
            by_frame.setdefault(int(sp.cast_frame[i]), []).append((int(sp.gen[i]), r, int(i)))
    out = track.Spots()
    for fr in sorted(by_frame):
        if fr not in cams:
            continue
        taken, cells = [], set()
        for _gen, r, i in sorted(by_frame[fr]):
            sp = runs[r][1]
            cell = (int(sp.cast_xy[i, 0] // SPREAD_CELL), int(sp.cast_xy[i, 1] // SPREAD_CELL))
            if cell in cells:
                continue
            cells.add(cell)
            taken.append((r, i))
            if len(taken) >= PER_FRAME:
                break
        for r in sorted({r for r, _i in taken}):
            sp = runs[r][1]
            idx = np.array([i for rr, i in taken if rr == r])
            out.P0 = np.r_[out.P0, sp.P0[idx]]
            out.T = np.r_[out.T, sp.T[idx]]
            out.ab = np.r_[out.ab, np.zeros((len(idx), 2))]
            out.gen = np.r_[out.gen, sp.gen[idx]]
            out.fixed = np.r_[out.fixed, np.zeros(len(idx), bool)]
            out.cast_frame = np.r_[out.cast_frame, sp.cast_frame[idx]]
            out.cast_xy = np.r_[out.cast_xy, sp.cast_xy[idx]]
            out.patch = np.r_[out.patch, sp.patch[idx]]
        out.cast_cam[fr] = cams[fr]
    return out


def cast_between(spots, core, frame_of, mesh, cams, frames):
    """Spots cast where the runs cast none: [frames cast on]. A run casts spots on its lineup and again only when it
    has lost half of them, so over a stretch where the camera is nearly still it casts none, and a spot is looked for
    only within the reach of the frame it was cast on: on HD_111_010 (lineups on 1270 and 1429, the camera still
    between) frames 1335-1364 had no spot at all, and the solve there rested on six tracked pins, 2 cm from the frames
    either side. So wherever frames (in order, each with a camera in cams) go CAST_EVERY without a cast frame,
    PER_FRAME spots are cast on that frame from the camera it has, as a re-seeded spot is (generation 1)."""
    have = {int(f) for f in spots.cast_frame}
    added, last = [], None
    for fr in frames:
        if fr in have:
            last = fr
        elif last is None or fr - last >= CAST_EVERY:
            frame = frame_of(fr)
            xy = track.detect(core, frame, [], PER_FRAME)
            keep, pts, nrm = track.cast(mesh, cams[fr], xy)
            patch = warp.cut(core, frame, xy) if len(xy) else np.zeros((0, spots.patch.shape[1]), np.float32)
            keep = keep & np.all(np.isfinite(patch), axis=1)
            if keep.any():
                spots.add(pts[keep], nrm[keep], 1, fr, cams[fr], xy[keep], patch[keep])
                added.append(fr)
            last = fr
    return added


def by_eye_points(lineups, fixed):
    """fixed {frame: (points, pixels)} (track.pins_on) with the lineups' pins pulled into place by eye added on their
    own frames: fixed points seen there, as the pins between lineups are."""
    out = dict(fixed)
    for ln in lineups:
        mark = ln.by_eye
        if mark.any():
            pts, px = out.get(ln.frame, (np.zeros((0, 3)), np.zeros((0, 2))))
            out[ln.frame] = (np.r_[pts, np.asarray(ln.points, float).reshape(-1, 3)[mark]],
                             np.r_[px, np.asarray(ln.pixels, float).reshape(-1, 2)[mark]])
    return out


def add_pins(spots, core, frame_of, mesh, lineups, cams):
    """The lineups' pins added to spots as spots of their own: each one's lidar point as picked (never cast again), its
    patch cut round its click on the lineup's frame, its surface from the lidar where the click's ray lands. Returns
    (S,) bool: which spots are pins. So a pin is looked for on the frames round its lineup like any spot, and its pull
    is spread over them, not all on the one frame. Not a pin pulled into place by eye (the lineup's by_eye): the plate
    under it may not be its feature (by_eye_points)."""
    start = len(spots.P0)
    for ln in lineups:
        cam = cams[ln.frame]
        seen = ~ln.by_eye
        xy = camera_math.to_image(np.asarray(ln.pixels, float).reshape(-1, 2)[seen], cam.size[1])
        pts = np.asarray(ln.points, float).reshape(-1, 3)[seen]
        _keep, _hit, nrm = track.cast(mesh, cam, xy)
        facing = cam.C - pts                                   # where the ray lands on nothing: facing the camera
        nrm = np.where(np.all(np.isfinite(nrm), axis=1)[:, None], nrm, facing)
        patch = warp.cut(core, frame_of(ln.frame), xy)
        whole = np.all(np.isfinite(patch), axis=1)
        spots.add(pts[whole], nrm[whole], PIN_GEN, ln.frame, cam, xy[whole], patch[whole])
    pinned = np.zeros(len(spots.P0), bool)
    pinned[start:] = True
    spots.fixed[start:] = True
    return pinned


def recast(mesh, spots, cams, alive, pinned):
    """Every live spot's lidar point from the camera its cast frame now has (a pin's stays as picked). One whose ray no
    longer lands cleanly is no longer alive."""
    for fr in np.unique(spots.cast_frame[alive & ~pinned]):
        fr = int(fr)
        idx = np.flatnonzero(alive & ~pinned & (spots.cast_frame == fr))
        keep, pts, nrm = track.cast(mesh, cams[fr], spots.cast_xy[idx])
        spots.P0[idx[keep]], spots.T[idx[keep]] = pts[keep], bundle.tangents(nrm[keep])
        spots.ab[idx] = 0.0
        alive[idx[~keep]] = False
        spots.cast_cam[fr] = cams[fr]


def _match_frame(core, frame_of, spots, cam, f, reach, alive):
    """(spots looked for (K,), found (K,) bool, Obs or None): match's work on frame f."""
    w, h = cam.size
    edge = warp.RADIUS + 1
    near = np.flatnonzero(alive & (np.abs(spots.cast_frame - f) <= reach))
    here = near[spots.cast_frame[near] == f]
    there = near[spots.cast_frame[near] != f]
    sid, xy, ok = [here], [spots.cast_xy[here]], np.zeros(0, bool)
    if len(there):
        guess, depth = cam.image_xy(spots.P0[there])
        inside = ((depth > 0) & (guess[:, 0] > edge) & (guess[:, 0] < w - edge) & (guess[:, 1] > edge)
                  & (guess[:, 1] < h - edge))
        there, guess = there[inside], guess[inside]
        if len(there):
            got, ok = warp.refine(core, frame_of(f), spots, there, guess, cam)
            sid.append(there[ok])
            xy.append(got[ok])
    sid, xy = np.concatenate(sid), np.concatenate(xy)
    return there, ok, (track.Obs(cam, xy, sid) if len(sid) else None)


def match(core, frame_of, spots, cams, frames, reach, alive, on_frame=None):
    """({frame: Obs}, looked (S,), found (S,)): each live spot looked for on the frames within reach of its cast
    frame, where that frame's camera puts its lidar point. On its cast frame it is where it was cast. The frames are
    matched side by side on SECTION_THREADS threads (the Rust releases Python's lock; one at a time, a frame's few
    hundred spots left most of the machine idle), taken in order. on_frame(reach, frame, spots found): each frame as
    it's matched, in order (progress; it may raise to stop)."""
    looked, found = np.zeros(len(spots.P0), int), np.zeros(len(spots.P0), int)
    out = {}
    pool = ThreadPoolExecutor(max_workers=track.SECTION_THREADS, thread_name_prefix="refine")
    try:
        done = pool.map(lambda f: _match_frame(core, frame_of, spots, cams[f], f, reach, alive), frames)
        for f, (there, ok, obs) in zip(frames, done):
            looked[there] += 1
            found[there[ok]] += 1
            if obs is not None:
                out[f] = obs
            if on_frame is not None:
                on_frame(reach, f, 0 if obs is None else len(obs.sid))
    finally:
        pool.shutdown(cancel_futures=True)                     # stopped: the frames not started are dropped
    return out, looked, found


def _median_px(result):
    """The median of the frames' errors in result {frame: (Cam, spots, px)}, over the frames a spot is seen on."""
    px = [v[2] for v in result.values() if np.isfinite(v[2])]
    return float(np.median(px)) if px else float("nan")


def refine_shot(frames, runs, solved, key_cam, frame_of, mesh, core, pins=None, lineups=(), log=track.quiet,
                on_round=None, on_frame=None):
    """({frame: (Cam, spots, median px)}, (obs, Spots)): the rough solve's cameras refined in rounds of matching and
    adjusting, a round for each of REACHES, and what the last round matched, as a run ({frame: Obs} and
    its spots) for the stages after to judge the cameras by. solved: {frame: (Cam, ...)} from the rough stage; runs: its [(out, Spots)];
    key_cam: the lineups' cameras, held softly as in track.adjust_shot; pins: {number: (point, {frame: pixels})} as
    track.pins_on takes them; lineups: the lineups, whose pins become spots (add_pins). on_round(round, reach,
    result): called after each round (it may raise to stop); on_frame: match's."""
    cams = {f: v[0] for f, v in solved.items()}
    lineups = [ln for ln in lineups if ln.frame in cams]
    fixed_points = by_eye_points(lineups, track.pins_on(pins or {}, frames))
    stay = {ln.frame for ln in lineups if int((~ln.by_eye).sum()) < solve.MIN_PINS}
    if stay:
        log(f"refine: lineups {', '.join(map(str, sorted(stay)))} stay where the rough solve put them: each has under "
            f"{solve.MIN_PINS} pins on its features, too few to hold it here")
    frames = [f for f in frames if f in cams]
    spots = gather(runs, cams)
    between = cast_between(spots, core, frame_of, mesh, cams, frames)
    if between:
        log(f"refine: spots cast on {len(between)} frames the runs cast none near ({track.spans(between)}), "
            f"{CAST_EVERY} frames apart")
    pinned = add_pins(spots, core, frame_of, mesh, lineups, cams)
    alive = np.ones(len(spots.P0), bool)
    result = solved
    for n, reach in enumerate(REACHES, 1):
        t0 = time.perf_counter()
        recast(mesh, spots, cams, alive, pinned)
        obs, looked, found = match(core, frame_of, spots, cams, frames, reach, alive, on_frame)
        t1 = time.perf_counter()
        poor = (looked >= MIN_LOOKS) & (found < SEEN_SHARE * looked) & ~pinned
        alive &= ~poor
        obs = {f: track.Obs(o.cam, o.xy[alive[o.sid]], o.sid[alive[o.sid]]) for f, o in obs.items()}
        trace = []
        result = track.joint(frames, [(obs, spots)], cams, priors=key_cam, iterations=track.SHOT_ITERATIONS, core=core,
                             pins=fixed_points, give=KEY_GIVE, trace=trace, held=stay)
        cams = {**cams, **{f: v[0] for f, v in result.items()}}
        off = [np.linalg.norm(cams[k].C - key_cam[k].C) * 100 for k in key_cam if k in cams]
        seen = found[alive & (looked > 0)]
        log(f"refine round {n}: reach {reach} frames, {int(alive.sum())} spots ({int(poor.sum())} dropped), each found on "
            f"{np.median(seen) if len(seen) else 0:.0f} other frames (median), {np.median([len(o.sid) for o in obs.values()]):.0f} "
            f"spots a frame; matching {t1 - t0:.1f}s, adjusting {time.perf_counter() - t1:.1f}s\n"
            f"   {track.settled(trace)}; the lineups' cameras {np.median(off) if off else 0:.1f} cm from where lined up "
            f"(median), {max(off, default=0):.1f} at most; a frame's error {_median_px(result):.2f} px")
        if on_round is not None:
            on_round(n, reach, result)
    px = np.array([v[2] for v in result.values() if np.isfinite(v[2])] or [np.nan])
    bare = sorted(f for f, v in result.items() if not v[1])
    log(f"refine: a frame's error {np.median(px):.2f} px (median over the frames), {np.percentile(px, 90):.2f} at the 90th "
        f"in a hundred, {px.max():.2f} worst"
        + (f"; no spot seen on {track.spans(bare)}: left as the rough solve had them" if bare else ""))
    for k in sorted(key_cam):
        if k in result:
            turn = np.degrees(np.linalg.norm(camera_math.rotvec(result[k][0].R @ key_cam[k].R.T)))
            pins_px = next((measures.pins_px((result[k][0].R, result[k][0].C), result[k][0].f, result[k][0].principal,
                                           ln.points, ln.pixels) for ln in lineups if ln.frame == k), float("nan"))
            log(f"   lineup {k}: {np.linalg.norm(result[k][0].C - key_cam[k].C) * 100:.1f} cm, {turn:.2f} deg from "
                f"its lineup; its pins {pins_px:.1f} px through it now")
    return {**solved, **result}, (obs, spots)
