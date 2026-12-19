"""Lidar Track (no bpy): every frame's camera from two or more lineups, tracked against the lidar. The design is
docs/designs/lidar-track.md; the spike it comes from is spikes/lidar_track.py.

1.  Keys: the lineups that can place. The shot's focal is a straight-line fit through their focals; each key is
    re-solved from its own pins at it (a focal and a position only fit the pins as a pair).
2.  Track: forward from each key and backward from the next. Shi-Tomasi spots, cast onto the lidar mesh (skipping
    occluding edges), followed by pyramidal Lucas-Kanade from the predicted camera with a forward-backward check; each
    frame's camera by RANSAC over P3P and a weighted refine. Spots that don't fit are dropped for good; when they run
    low, new ones are cast from the camera just solved. A spot's generation counts those hand-overs; older spots weigh
    more.
3.  Adjust: each section with its keys held, then the whole shot with the keys soft (bundle.py).

Pixels: survey_core tracks in image coordinates (x right, y down, pixel centres at whole numbers); cameras and pins are
camera_math.py's (y up). camera_math.from_image / to_image convert.
"""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np

from .. import camera_math, solve
from . import bundle, measures, plates, warp
from .frame_pose import MIN_INLIERS, pose, pose_among

CELL = 24                 # px: at most one spot per grid cell
CORNER_QUALITY = 0.0005   # a corner counts from this share of the picture's strongest (see detect)
CORNER_POOL = 40          # corners asked for, per spot wanted, before the best in each cell is taken
TARGET = 600              # spots kept alive; re-seeded below RESEED of it
RESEED = 0.5
GEN_WEIGHT = 0.7          # a re-seeded spot weighs this share of the generation it was cast from
EDGE_OFFSET = 3.0         # px round a spot for the occluding-edge casts
EDGE_FRACTION = 0.02      # their depths may differ from the spot's by this share of it
FB_PX = 0.7               # forward-backward error allowed, px
ARRIVE_PX = 5.0           # a run arrives at the lineup it heads for if that lineup's pins are within this through it
OTHER_TRIES = 6           # frames with a choice of groups at which a run that didn't arrive tries the other
SHUN_FRAMES = 15          # no new spot for this many frames in a CELL where the pose has just thrown one out
LEVELS = 4                # pyramid levels for Lucas-Kanade
SECTION_ITERATIONS = 10
SHOT_ITERATIONS = 10
KEY_POS_M = 0.03          # soft keys: about this much give, and this. Looser (1 m / 3 deg) let the plate correct a key
KEY_ROT_DEG = 0.2         # only by letting its spots slide on the lidar, and then a whole solve slid along a flat set
KEY_SLIDE_M = KEY_POS_M   # (10 cm, 1 deg on 301_037_0160); with the spots held the keys stayed off anyway: a key's
                          # error is in the spots cast from it, so a lineup has to be good (not fixed after)
LOST_M = 0.5              # a run arriving this far from the key at its far end, and LOST_RATIO times further than
LOST_RATIO = 3.0          # the run the other way, is dropped (_drop_lost)
LOG_EVERY = 25           # frames between a run's progress lines in the log
PIN_WEIGHT = 10.0         # a pin on a frame between lineups (tracked, or placed by hand) counts as this many spots
PIN_DROP_PX = 10.0        # a pin's frame still this far off through its section's adjusted camera is dropped: the
                          # track was dragged there (a person passing in front) or slipped (docs/designs/tracked-pins.md;
                          # 3 dropped good pins on 301_042_1000, where they sit 2-5 px off before)
CPU_SHARE = 0.85          # of the machine's cores: runs tracked side by side, leaving some for the user
SECTION_THREADS = max(1, round((os.cpu_count() or 1) * CPU_SHARE))   # (the Rust parts release Python's lock)
READ_AHEAD = 3            # plates asked for ahead of the frame being tracked, when frame_of can prefetch


FRAME_CACHE = SECTION_THREADS * (READ_AHEAD + 2)   # plate frames kept ready: each run's current and next
GREY_CACHE_MB = 4096      # plates kept decoded (grey, 8-bit) for the reader's life, so each comes off disk once: Refine's
                          # rounds go through the shot again and again (301_042_1000 read each plate 7 times). Past it,
                          # plates are read again as needed


def frames_reader(pattern, core):
    """plates.Reader: frame -> survey_core.Frame of its plate, read straight from the sequence (8-bit, grey), ahead of
    the tracker on worker threads. Each plate is decoded once (up to GREY_CACHE_MB); its Frame is built again when it
    has left the reader's cache."""
    grey, lock, room = {}, threading.Lock(), [GREY_CACHE_MB << 20]

    def load(fr):
        with lock:
            g = grey.get(fr)
        if g is None:
            g = plates.grey8(plates.to_rgb8(plates.read(plates.path(pattern, fr))))
            with lock:
                if room[0] >= g.nbytes and fr not in grey:
                    grey[fr] = g
                    room[0] -= g.nbytes
        return core.Frame(g, LEVELS)
    return plates.Reader(load, keep=FRAME_CACHE, workers=SECTION_THREADS)


def quiet(_line):
    pass


@dataclass
class Lineup:
    """A lineup as the stages take it (track_scene.lineups reads them from the scene): its camera and its pins and
    lines in use."""
    frame: int
    R: np.ndarray
    C: np.ndarray
    f: float                  # px
    principal: np.ndarray     # camera_math.py's pixels
    points: np.ndarray        # (N, 3) world points of the pins in use
    pixels: np.ndarray        # (N, 2) their plate pixels
    axis_lines: list = None   # solve.solve's lines in use: a lineup may be solved from lines more than pins
    edge_lines: list = None
    by_eye: np.ndarray = None  # (N,) bool: pins pulled into place by eye, the plate under them not their feature

    def __post_init__(self):
        if self.by_eye is None:
            self.by_eye = np.zeros(len(self.points), bool)


class Cam:
    """camera_math.py's camera (R world -> camera, C centre, f px, principal px) on a plate of size (w, h)."""

    def __init__(self, R, C, f, principal, size):
        self.R, self.C, self.f = np.asarray(R, float), np.asarray(C, float), float(f)
        self.principal, self.size = np.asarray(principal, float), size

    def image_xy(self, points):
        """(image coordinates (N, 2), depth (N,)) of world points."""
        px, depth = camera_math.project(self.R, self.C, self.f, self.principal, points)
        return camera_math.to_image(px, self.size[1]), depth

    def moved(self, R, C):
        return Cam(R, C, self.f, self.principal, self.size)


def detect(core, frame, existing, n):
    """Up to n new spots (image xy): Shi-Tomasi corners, the strongest in each CELL, away from the existing spots,
    the cells taken evenly over the plate, not by strength. A corner counts from CORNER_QUALITY of the strongest in
    the picture: strongest first, at 1 %, gave every spot to what was sharp. In a fast pan that is the people the
    camera follows, not the blurred set behind them (tests/hard_shot.py: 158 of 159 spots cast on people)."""
    found = core.corners(frame, max(CORNER_POOL * n, 1), CORNER_QUALITY, CELL / 2, 7,
                         avoid=np.asarray(existing, float).reshape(-1, 2) if len(existing) else None,
                         avoid_radius=CELL / 2)
    best = {}
    for x, y, _s in found:                                     # strongest first: the first seen in a cell is its best
        best.setdefault((int(x // CELL), int(y // CELL)), (x, y))
    cells = sorted(best)
    if len(cells) > n:                                         # more cells than wanted: every k-th, spread over the plate
        cells = [cells[i] for i in np.linspace(0, len(cells) - 1, n).round().astype(int)]
    return np.array([best[c] for c in cells], float).reshape(-1, 2)


def cast(mesh, cam, xy):
    """(keep, points, normals) of image spots cast onto the lidar, skipping occluding edges: four casts EDGE_OFFSET
    round each must land within EDGE_FRACTION of its depth."""
    if not len(xy):
        return np.zeros(0, bool), np.zeros((0, 3)), np.zeros((0, 3))
    around = np.array([[0, 0], [EDGE_OFFSET, 0], [-EDGE_OFFSET, 0], [0, EDGE_OFFSET], [0, -EDGE_OFFSET]])
    sample = (xy[None] + around[:, None]).reshape(-1, 2)
    dirs = camera_math.rays(cam.R, cam.f, cam.principal, camera_math.from_image(sample, cam.size[1]))
    pts, nrm, hit = mesh.cast(np.tile(cam.C, (len(dirs), 1)), dirs)
    depth = np.where(hit, -((pts - cam.C) @ cam.R.T)[:, 2], np.nan).reshape(5, -1)
    centre = depth[0]
    with np.errstate(invalid="ignore"):
        keep = np.all(np.isfinite(depth), axis=0) & np.all(np.abs(depth[1:] - centre) <= EDGE_FRACTION * centre, axis=0)
    return keep, pts.reshape(5, -1, 3)[0], nrm.reshape(5, -1, 3)[0]


class Spots:
    """Every spot of a run: where it was cast (P0), its surface's tangent plane (T), its slide (ab), its generation,
    whether it's fixed (cast from a key), and for the warp refine the frame it was cast on, where on it, and its
    reference patch there; cast_cam: each cast frame's camera."""

    def __init__(self):
        self.P0, self.T = np.zeros((0, 3)), np.zeros((0, 2, 3))
        self.ab, self.gen, self.fixed = np.zeros((0, 2)), np.zeros(0, int), np.zeros(0, bool)
        self.cast_frame, self.cast_xy = np.zeros(0, int), np.zeros((0, 2))
        self.patch = np.zeros((0, (2 * warp.RADIUS + 1) ** 2), np.float32)
        self.cast_cam = {}

    def add(self, points, normals, gen, frame=None, cam=None, xy=None, patches=None):
        start, n = len(self.P0), len(points)
        self.P0 = np.r_[self.P0, points]
        self.T = np.r_[self.T, bundle.tangents(normals)] if n else self.T
        self.ab = np.r_[self.ab, np.zeros((n, 2))]
        self.gen = np.r_[self.gen, np.full(n, gen, int)]
        self.fixed = np.r_[self.fixed, np.full(n, gen == 0)]
        self.cast_frame = np.r_[self.cast_frame, np.full(n, -1 if frame is None else frame, int)]
        self.cast_xy = np.r_[self.cast_xy, np.full((n, 2), np.nan) if xy is None else xy]
        self.patch = np.r_[self.patch, np.full((n, self.patch.shape[1]), np.nan, np.float32) if patches is None
                           else patches]
        if frame is not None and n:
            self.cast_cam[int(frame)] = cam
        return np.arange(start, len(self.P0))

    def points(self, sid):
        return bundle.points(self.P0, self.T, self.ab, sid)

    def weights(self, sid):
        """What spots sid count for: GEN_WEIGHT for each time they were re-seeded."""
        return GEN_WEIGHT ** self.gen[sid]


class Obs:
    """One frame of a run: its camera and the spots that fit it (image xy, spot ids)."""

    def __init__(self, cam, xy, sid):
        self.cam, self.xy, self.sid = cam, xy, sid


def predict(cam, prev, f):
    """This frame's camera if it moves as it did over the last: prev -> cam again, at focal f."""
    dR = cam.R @ prev.R.T
    return Cam(dR @ cam.R, cam.C + (cam.C - prev.C), f, cam.principal, cam.size)


def follow(core, f0, f1, xy, pred, points):
    """(xy on f1, followed) of spots at xy on f0 with lidar points: Lucas-Kanade from where the predicted camera puts
    them, kept only if tracking back lands within FB_PX of the start."""
    guess, depth = pred.image_xy(points)
    return there_and_back(core, f0, f1, xy, np.where((depth > 0)[:, None] & np.isfinite(guess), guess, xy))


def there_and_back(core, f0, f1, xy, guess):
    """(xy on f1, followed): points at xy on f0 found on f1 by Lucas-Kanade from guess, kept only if tracking back
    lands within FB_PX of where they started."""
    p1, ok = core.track(f0, f1, xy, guess)
    pb, okb = core.track(f1, f0, np.where(ok[:, None], p1, xy), xy)
    return p1, ok & okb & (np.linalg.norm(pb - xy, axis=1) < FB_PX)


def add_spots(spots, core, frame, fr, cam, xy, pts, nrm, gen):
    """New spots cast on frame fr from cam at xy (lidar points and normals), their reference patches cut."""
    return spots.add(pts, nrm, gen, fr, cam, xy, warp.cut(core, frame, xy) if len(xy) else None)


def run(frames, key, frame_of, mesh, core, focal_at, task=None, rng=None, log=quiet, on_frame=None, far=None,
        others=()):
    """({frame: Obs}, Spots): tracked from the key camera on frames[0] through frames in order. frame_of(frame): the
    plate as a survey_core.Frame. Each frame's spots are followed by Lucas-Kanade, then refined against their
    cast-frame patches warped through the lidar (warp.py). Stops early when too few spots fit: the result has fewer
    frames, the next one being where it stopped. log(line): its progress every LOG_EVERY frames, why it stopped, and where its time went.
    on_frame(frame, cam, run name, spots): each frame as it's solved ("1468->1623"; called from the tracking
    threads). far: the camera of the lineup on frames[-1], when the run is heading for one: each frame's pose is then
    chosen among the groups of spots that agree (pose_among), the one nearest where the camera's last move would put
    it (on the first frame, nearest its way to the far lineup). others: frames on which to take the next nearest
    group. The frames where there was a choice are left in the Spots' `choices`."""
    rng = rng or np.random.default_rng(0)
    spots = Spots()
    spots.choices = []
    name = f"{frames[0]}->{frames[-1]}"
    took = dict.fromkeys(("plates", "tracking", "refine", "cameras", "new spots"), 0.0)
    start = t0 = time.perf_counter()
    f0 = frame_of(frames[0])
    took["plates"] += time.perf_counter() - t0
    xy = detect(core, f0, [], TARGET)
    keep, pts, nrm = cast(mesh, key, xy)
    xy = xy[keep]
    sid = add_spots(spots, core, f0, frames[0], key, xy, pts[keep], nrm[keep], 0)
    cam, prev = key, key
    out = {frames[0]: Obs(key, xy, sid)}
    shun = {}                                                  # {cell: the step until which no spot is cast there}
    stop = "the end"
    ahead = getattr(frame_of, "prefetch", None)
    for n, fr in enumerate(frames[1:], 1):
        if ahead is not None:
            ahead(frames[n:n + 1 + READ_AHEAD])
        if task is not None and task.cancelled:
            stop = "cancelled"
            break
        t0 = time.perf_counter()
        f1 = frame_of(fr)
        t1 = time.perf_counter()
        took["plates"] += t1 - t0
        pts = spots.points(sid)
        pred = predict(cam, prev, focal_at(fr))
        p1, ok = follow(core, f0, f1, xy, pred, pts)
        xy, sid, pts = p1[ok], sid[ok], pts[ok]
        t2 = time.perf_counter()
        took["tracking"] += t2 - t1
        xy, _refined = warp.refine(core, f1, spots, sid, xy, pred)
        took["refine"] += time.perf_counter() - t2
        t2 = time.perf_counter()
        if len(xy) < MIN_INLIERS:
            stop = f"{fr}: {len(xy)} spots followed, {MIN_INLIERS} needed"
            break
        # The pose starts from the last frame's camera, not the prediction: in a direction the plate barely fixes
        # (a slide against a pan) the refine stays near its start, and the prediction extrapolates any error there
        # into the next frame, which grew ~1.5x a frame (to 8 deg on the synthetic room, 5 deg on 301_037_0160).
        begin = Cam(cam.R, cam.C, pred.f, cam.principal, cam.size)
        if far is None:
            new_cam, inl = pose(begin, pts, xy, spots.weights(sid), rng, core)
        else:                                                  # as it was moving; at first, on its way to the lineup
            expected = pred if n > 1 else blend(begin, far, 1.0 / (len(frames) - n))
            new_cam, inl, choice = pose_among(begin, expected, pts, xy, spots.weights(sid), rng, core,
                                              other=fr in others)
            if choice:
                spots.choices.append(fr)
        t3 = time.perf_counter()
        took["cameras"] += t3 - t2
        if new_cam is None:
            stop = f"{fr}: fewer than {MIN_INLIERS} of {len(xy)} spots fit one camera"
            break
        prev, cam = cam, new_cam
        for x, y in xy[~inl]:                                  # thrown out here: not the set here (a person), for now
            shun[(int(x // CELL), int(y // CELL))] = n + SHUN_FRAMES
        xy, sid = xy[inl], sid[inl]                            # outliers dropped for good
        out[fr] = Obs(cam, xy, sid)
        if on_frame is not None:
            on_frame(fr, cam, name, len(xy))
        if n % LOG_EVERY == 0:
            p, _d = camera_math.project(cam.R, cam.C, cam.f, cam.principal, spots.points(sid))
            err = np.linalg.norm(p - camera_math.from_image(xy, cam.size[1]), axis=1)
            log(f"   {name} at {fr}: {len(xy)} spots, median {np.median(err):.2f} px, generation "
                f"{int(np.median(spots.gen[sid]))}, camera {np.linalg.norm(cam.C - key.C) * 100:.0f} cm from where it began")
        if len(xy) < RESEED * TARGET:                          # re-seed from the camera just solved
            new = detect(core, f1, xy, TARGET - len(xy))
            new = new[[shun.get((int(x // CELL), int(y // CELL)), 0) <= n for x, y in new]].reshape(-1, 2)
            keep, npts, nnrm = cast(mesh, cam, new)
            gen = int(np.median(spots.gen[sid])) + 1
            sid = np.r_[sid, add_spots(spots, core, f1, fr, cam, new[keep], npts[keep], nnrm[keep], gen)]
            xy = np.r_[xy, new[keep]]
            took["new spots"] += time.perf_counter() - t3
        f0 = f1
    log(f"   {name}: {len(out)} of {len(frames)} frames, stopped at {stop}; {time.perf_counter() - start:.1f}s ("
        + ", ".join(f"{k} {v:.1f}s" for k, v in took.items()) + ")")
    return out, spots


def way_home(out, key, lineup, frame_of, mesh, core, focal_at, task=None, log=quiet, on_frame=None):
    """{cm, px, came}: a one-way run (out: run()'s) tracked back from the camera it arrived with to the frame it began
    on, lineup's (camera key): how far from key it comes home, lineup's pins through the camera it ends with, and
    whether those are within ARRIVE_PX (cm and px None if it never got there). A check that needs no second lineup;
    its spots go into no adjustment. on_frame: run's, so the way back shows as it goes, as a run named from the far
    frame to the lineup's. None if the run is too short to turn."""
    o, _spots = out
    span = list(o)
    if len(span) < 3:
        return None
    back, _spots = run(span[::-1], o[span[-1]].cam, frame_of, mesh, core, focal_at, task, log=log, on_frame=on_frame,
                       far=key)
    if span[0] not in back:
        return {"cm": None, "px": None, "came": False}
    c = back[span[0]].cam
    px = measures.pins_px((c.R, c.C), c.f, lineup.principal, lineup.points, lineup.pixels)
    return {"cm": float(np.linalg.norm(c.C - key.C)) * 100, "px": px, "came": bool(px <= ARRIVE_PX)}


def blend(a, b, t):
    """The camera between a and b at t in [0, 1]: centres linear, rotation along the shortest arc."""
    R = camera_math.rotation(t * camera_math.rotvec(b.R @ a.R.T)) @ a.R
    return Cam(R, (1 - t) * a.C + t * b.C, (1 - t) * a.f + t * b.f, a.principal, a.size)


def pins_on(pins, frames):
    """{frame: (points (n, 3), pixels (n, 2))} of pins {number: (point, {frame: pixels})} on frames."""
    out = {}
    for n, (P, seen) in pins.items():
        for f in frames:
            if f in seen:
                p, x = out.get(f, ([], []))
                out[f] = (p + [P], x + [seen[f]])
    return {f: (np.array(p, float), np.array(x, float)) for f, (p, x) in out.items()}


def pins_from_lineups(pins, lineups, key_cam):
    """(pins, {number: [px per lineup]}): pins {number: (point, {frame: pixels})} measured from their lineups
    (docs/designs/tracked-pins.md, Step 3). A pin's lidar point and its click are a hand's work: through its own
    lineup's camera the point lands a pixel or three from the click, which that lineup's solve balanced against its
    other pins and lines. Taken as they are between lineups, where nothing balances them, a few pins seen on every
    frame pulled the whole solve off its lineups (301_037_0160). So each position is moved by the pin's offset on
    its lineups (the point through key_cam there, less the click), blended by frame between the lineups either side
    and held past the last: through the lineups' cameras the pin fits, and between them it says how the camera
    moves. A pin on no lineup is left as it is."""
    out, offsets = {}, {}
    for n, (P, seen) in pins.items():
        P, at = np.asarray(P, float), {}
        for ln in lineups:
            pts = np.asarray(ln.points, float).reshape(-1, 3)
            hit = np.flatnonzero(np.linalg.norm(pts - P, axis=1) < 1e-6) if len(pts) else ()
            if len(hit) and ln.frame in key_cam:
                cam = key_cam[ln.frame]
                px, _d = camera_math.project(cam.R, cam.C, cam.f, cam.principal, P[None])
                at[ln.frame] = px[0] - np.asarray(ln.pixels, float).reshape(-1, 2)[hit[0]]
        if not at:
            out[n] = (P, seen)
            continue
        fs = sorted(at)
        off = np.array([at[f] for f in fs])
        out[n] = (P, {f: np.asarray(x, float) + [np.interp(f, fs, off[:, 0]), np.interp(f, fs, off[:, 1])]
                      for f, x in seen.items()})
        offsets[n] = [float(np.linalg.norm(o)) for o in off]
    return out, offsets


def without(pins, drop):
    """pins {number: (point, {frame: pixels})} less the frames in drop {number: {frame: px}}."""
    return {n: (P, {f: x for f, x in seen.items() if f not in drop.get(n, {})}) for n, (P, seen) in pins.items()}


def spans(frames):
    """"1232-1239, 1250" of frame numbers."""
    out = []
    for f in sorted(frames):
        if out and f == out[-1][1] + 1:
            out[-1][1] = f
        else:
            out.append([f, f])
    return ", ".join(f"{a}-{b}" if a != b else f"{a}" for a, b in out)


def settled(trace):
    """"cost 5210 to 4130, the last iteration 0.02%": an adjustment's cost (bundle.adjust's trace), for the log."""
    if len(trace) < 2:
        return "no iteration taken"
    return (f"cost {trace[0]:.0f} to {trace[-1]:.0f} in {len(trace) - 1} iterations, the last "
            f"{(trace[-2] - trace[-1]) / max(trace[-2], 1e-12):.2%}")


def joint(frames, runs, init, held=(), priors=None, iterations=SECTION_ITERATIONS, core=None, step=None, pins=None,
          give=None, trace=None):
    """{frame: (Cam, spots, median px)}: the frames' cameras and the runs' spots [(out, Spots)] solved together
    (bundle.adjust, smoothness on), from init {frame: Cam}. held: frames that don't move; priors {frame: Cam}: frames
    pulled toward these (KEY_POS_M, KEY_ROT_DEG), and then the keys' own spots may slide too, by KEY_SLIDE_M. pins
    {frame: (points, pixels)}: fixed points seen there (pins between lineups, PIN_WEIGHT each). give: (m, degrees) the
    priors give, where not KEY_POS_M and KEY_ROT_DEG. step, trace: bundle.adjust's."""
    off = np.cumsum([0] + [len(sp.P0) for _o, sp in runs])
    P0 = np.concatenate([sp.P0 for _o, sp in runs])
    T = np.concatenate([sp.T for _o, sp in runs])
    ab = np.concatenate([sp.ab for _o, sp in runs])
    fixed = np.concatenate([sp.fixed for _o, sp in runs])
    gen = np.concatenate([sp.gen for _o, sp in runs])
    pin_sid, n = {}, len(P0)
    for fr, (pts, _x) in (pins or {}).items():                 # one fixed point per pin and frame, after the spots
        pin_sid[fr] = np.arange(n, n + len(pts))
        n += len(pts)
    if pin_sid:
        k = n - len(P0)
        P0 = np.r_[P0, np.concatenate([pins[fr][0] for fr in pin_sid])]
        T, ab = np.r_[T, np.zeros((k, 2, 3))], np.r_[ab, np.zeros((k, 2))]
        fixed, gen = np.r_[fixed, np.ones(k, bool)], np.r_[gen, np.zeros(k, int)]
    use, obs = [], []
    seen = set()
    for fr in frames:                                          # a frame no spot is seen on stays in, held as it is:
        if fr not in init:                                     # the smoothness is between frames next to each other,
            continue                                           # and left out, the frames either side of it would
        have = [(i, o[fr]) for i, (o, _sp) in enumerate(runs) if fr in o]    # be pulled together as neighbours
        sid = np.concatenate([ob.sid + off[i] for i, ob in have] + [np.zeros(0, int)])
        xy = np.concatenate([ob.xy for _i, ob in have] + [np.zeros((0, 2))])
        if len(sid):
            seen.add(fr)
        uv, w = camera_math.from_image(xy, init[fr].size[1]), GEN_WEIGHT ** gen[sid]
        if fr in pin_sid:
            uv, sid = np.r_[uv, pins[fr][1]], np.r_[sid, pin_sid[fr]]
            w = np.r_[w, np.full(len(pin_sid[fr]), PIN_WEIGHT)]
        use.append(fr)
        obs.append((uv, sid, w))
    cams = [init[fr] for fr in use]
    free = np.array([fr not in held and fr in seen for fr in use])
    prior, slide = {}, None
    if priors:
        pos_m, rot_deg = give or (KEY_POS_M, KEY_ROT_DEG)
        prior = {i: (priors[fr].R, priors[fr].C, 1 / np.radians(rot_deg) ** 2, 1 / pos_m ** 2)
                 for i, fr in enumerate(use) if fr in priors}
        slide = np.where(fixed, KEY_SLIDE_M, bundle.SLIDE_M)
        fixed = np.zeros_like(fixed)
        fixed[off[-1]:] = True                                 # the pins' points never move
    R, C, ab = bundle.adjust([c.R for c in cams], np.array([c.C for c in cams]), np.array([c.f for c in cams]),
                             np.array([c.principal for c in cams]), free, obs, P0, T, ab, fixed,
                             iterations=iterations, smooth=True, prior=prior, slide=slide, core=core,
                             step=step, trace=trace)
    for (_o, sp), a0, a1 in zip(runs, off[:-1], off[1:]):     # the spots where they ended up
        sp.ab = ab[a0:a1]
    result = {}
    for i, fr in enumerate(use):
        cam = cams[i].moved(R[i], C[i]) if free[i] else cams[i]
        uv, sid, w = obs[i]
        px, _d = camera_math.project(cam.R, cam.C, cam.f, cam.principal, bundle.points(P0, T, ab, sid))
        result[fr] = (cam, len(sid), measures.weighted_median(np.linalg.norm(px - uv, axis=1), w))
    return result


SAME_FOCAL = 1e-4         # a lineup whose focal is within this share of the shot's there is kept as lined up


def keys(lineups, size, log=quiet):
    """({frame: Cam}, focal_at): the key lineups at the shot's focal, a straight-line fit through their focals (held
    past the ends), and that fit. A lineup already at that focal (Fixed Lens: all of them) is kept exactly as lined
    up. Another is re-solved from its pins and lines with the focal locked there and nothing left out: its pins are
    the ones its own solve kept, and left to choose again a second pass dropped the next-worst of the few left, moving
    the camera (1287 on 301_042_1000: 9 cm, at the same focal). One that can't be re-solved keeps its own pose."""
    frames = sorted(ln.frame for ln in lineups)
    by = {ln.frame: ln for ln in lineups}
    fit = np.polyfit(frames, [by[f].f for f in frames], 1) if len(frames) > 1 else np.array([0.0, by[frames[0]].f])

    def focal_at(fr):
        return float(np.polyval(fit, fr))

    out = {}
    for fr in frames:
        ln = by[fr]
        f = focal_at(fr)
        nlines = len(ln.axis_lines or ()) + len(ln.edge_lines or ())
        lined = measures.pins_px((ln.R, ln.C), ln.f, ln.principal, ln.points, ln.pixels)
        if abs(f / ln.f - 1) < SAME_FOCAL:
            out[fr] = Cam(ln.R, ln.C, f, ln.principal, size)
            log(f"   lineup {fr}: {len(ln.points)} pins, {nlines} lines; focal {ln.f:.1f} px, the shot's: as lined up "
                f"(its pins {lined:.1f} px)")
            continue
        try:
            sol = solve.solve(ln.points, ln.pixels, f, ln.principal, 0.0, initial=(ln.R, ln.C),
                              axis_lines=ln.axis_lines, edge_lines=ln.edge_lines,
                              plate_width=size[0], reject=False)
            R, C = sol.R, sol.C
        except ValueError as e:
            R, C = ln.R, ln.C
            log(f"   lineup {fr}: kept as lined up, couldn't re-solve at {f:.1f} px: {e}")
        out[fr] = Cam(R, C, f, ln.principal, size)
        turn = np.degrees(np.linalg.norm(camera_math.rotvec(R @ np.asarray(ln.R).T)))
        log(f"   lineup {fr}: {len(ln.points)} pins, {nlines} lines; lineup focal {ln.f:.1f} px, re-solved at {f:.1f} px: "
            f"moved {np.linalg.norm(C - ln.C) * 100:.1f} cm, {turn:.2f} deg; its pins "
            f"{measures.pins_px((ln.R, ln.C), f, ln.principal, ln.points, ln.pixels):.1f} px before, "
            f"{measures.pins_px((R, C), f, ln.principal, ln.points, ln.pixels):.1f} px after (lined up {lined:.1f} px)")
    return out, focal_at


def _drop_lost(a, b, runs, key_cam, log):
    """(runs, record): a section's runs without one that lost its way, and {"arrival_cm": [forward, backward] or None,
    "dropped": None, "forward" or "backward", "arrives": True when the run kept was checked to arrive}. Each run is checked where it ends, against the key there (the forward
    run at b, the backward at a). One whose arrival misses that lineup's pins by over ARRIVE_PX while the other's
    doesn't is dropped; so is one that arrives more than LOST_M from that key, and LOST_RATIO times further than the
    other run does (a pan, say, where a run can drift along the view unseen)."""
    if len(runs) != 2:
        return runs, {"arrival_cm": None, "dropped": None}
    off = [float(np.linalg.norm(o[k].cam.C - key_cam[k].C)) if k in o else np.inf
           for (o, _sp), k in zip(runs, (b, a))]
    record = {"arrival_cm": [x * 100 for x in off], "dropped": None}
    log(f"section {a}-{b}: forward arrives {off[0] * 100:.0f} cm from lineup {b}, backward {off[1] * 100:.0f} cm "
        f"from lineup {a}")
    worse = int(off[1] > off[0])
    px = [getattr(sp, "arrival_px", None) for _o, sp in runs]
    if None not in px and max(px) > ARRIVE_PX >= min(px):      # one arrives at its lineup and the other doesn't
        worse = int(px[1] > px[0])
        log(f"section {a}-{b}: the {('forward', 'backward')[worse]} run didn't arrive (the lineup's pins {px[worse]:.1f} "
            f"px off through it, {px[1 - worse]:.1f} px the other way); tracked from lineup {(a, b)[1 - worse]} only")
        record["dropped"], record["arrives"] = ("forward", "backward")[worse], True
        return [runs[1 - worse]], record
    if off[worse] > LOST_M and off[worse] > LOST_RATIO * off[1 - worse]:
        log(f"section {a}-{b}: the {('forward', 'backward')[worse]} run lost its way; tracked from lineup "
            f"{(a, b)[1 - worse]} only")
        record["dropped"] = ("forward", "backward")[worse]
        return [runs[1 - worse]], record
    return runs, record


def _section(span, a, b, runs, key_cam, core, log, pins=None, dropped=None):
    """(solved {frame: (Cam, spots, median px)}, gaps {frame: m}): a section's runs blended and adjusted with its keys
    held, and the pins {number: (point, {frame: pixels})} on its frames; a pin's frames still over PIN_DROP_PX after are
    added to dropped {number: {frame: px}} and the section adjusted again without them."""
    init = {}
    for f in span:
        have = [o[f].cam for o, _sp in runs if f in o]
        if f in (a, b):
            init[f] = key_cam[f]
        elif len(have) == 2:
            init[f] = blend(have[0], have[1], (f - a) / (b - a))
        elif have:
            init[f] = have[0]
    both = [f for f in span if len(runs) == 2 and f in runs[0][0] and f in runs[1][0]]
    gaps = {f: float(np.linalg.norm(runs[0][0][f].cam.C - runs[1][0][f].cam.C)) for f in both}
    t = time.perf_counter()
    pins = pins or {}
    solved = joint(span, runs, init, held={a, b}, core=core, pins=pins_on(pins, span))
    name = f"section {span[0]}-{span[-1]}"
    bad = {n: {f: px for f, px in e.items() if px > PIN_DROP_PX}
           for n, e in measures.pin_frame_px(solved, pins, span).items()}
    bad = {n: e for n, e in bad.items() if e}
    if bad:
        log(f"{name}: pin frames dropped, still over {PIN_DROP_PX:g} px after the adjustment: " + "; ".join(
            f"pin {n} on {spans(e)} (up to {max(e.values()):.0f} px)" for n, e in sorted(bad.items())))
        if dropped is not None:
            for n, e in bad.items():
                dropped.setdefault(n, {}).update(e)
        solved = joint(span, runs, init, held={a, b}, core=core, pins=pins_on(without(pins, bad), span))
    if gaps:
        g = np.array(list(gaps.values()))
        log(f"{name}: forward and backward {np.median(g) * 100:.1f} cm apart (median), {g.max() * 100:.1f} cm at most")
    log(f"{name}: adjusted with its lineups held in {time.perf_counter() - t:.1f}s")
    return solved, gaps


def track_sections(frames, lineups, frame_of, mesh, core, size, task=None, log=quiet, on_frame=None,
                   pins=None):
    """(solved {frame: (Cam, spots, median px)}, runs [(out, Spots)], keys {frame: Cam}, summary): the keys
    (two or more lineups), then each section tracked both ways and adjusted with its keys held. None for solved if
    cancelled. log(line): what each step did and how long it took. The runs (each section forward and backward), then
    the sections' adjustments, go side by side on up to SECTION_THREADS threads; the result is
    the same as one at a time. summary["sections"]: per section its frames, runs' lengths, median gap, arrivals at the
    far keys, the run dropped, the frames where runs stopped, and where a one-way run comes home (way_home). on_frame: passed to each run. Lineups
    outside frames are left out (a run can't start on a frame the shot doesn't have). pins {number: (point, {frame:
    pixels})}: pins on frames between lineups, in each section's adjustment, measured from their lineups
    (pins_from_lineups): summary["pins"] holds them so, for the stages after; the frames dropped are in
    summary["pins_dropped"] {number: {frame: px}}."""
    outside = sorted(ln.frame for ln in lineups if not frames[0] <= ln.frame <= frames[-1])
    if outside:
        log(f"lineups outside frames {frames[0]}-{frames[-1]}, left out: {', '.join(map(str, outside))}")
        lineups = [ln for ln in lineups if frames[0] <= ln.frame <= frames[-1]]
    key_cam, focal_at = keys(lineups, size, log)
    ks = sorted(key_cam)
    by = {ln.frame: ln for ln in lineups}
    pins, offsets = pins_from_lineups(pins or {}, lineups, key_cam)
    summary = {"keys": {k: {"focal": key_cam[k].f, "lineup_focal": next(ln.f for ln in lineups if ln.frame == k),
                            "moved_cm": None} for k in ks}, "sections": [], "gap_cm": {},
               "pins": pins, "pin_offsets": offsets}
    if pins:
        log("pins between lineups, measured from their lineups (each one's lidar point from its click there, px): "
            + ", ".join(f"pin {n} " + ("/".join(f"{o:.1f}" for o in offsets[n]) if n in offsets else "on no lineup")
                        for n in sorted(pins)))
    bounds = [None] + ks + [None]
    sections = []
    for a, b in zip(bounds[:-1], bounds[1:]):
        span = [f for f in frames if (a is None or f >= a) and (b is None or f <= b)]
        if len(span) >= 2:
            sections.append((a, b, span))
    jobs = []                                                  # (section index, frames, key camera), longest first
    for i, (a, b, span) in enumerate(sections):
        if a is not None:
            jobs.append((i, span, key_cam[a]))
        if b is not None:
            jobs.append((i, span[::-1], key_cam[b]))
    jobs.sort(key=lambda j: -len(j[1]))
    done, lock = [0], threading.Lock()

    def track_one(job):
        i, span, key = job
        far = key_cam.get(span[-1])
        out = run(span, key, frame_of, mesh, core, focal_at, task, log=log, on_frame=on_frame, far=far)
        if far is not None:                                    # it must arrive: else the other group, where it chose
            end = by[span[-1]]

            def arrival(o):
                if span[-1] not in o[0]:
                    return np.inf
                c = o[0][span[-1]].cam
                return measures.pins_px((c.R, c.C), c.f, end.principal, end.points, end.pixels)

            px, others, tried = arrival(out), set(), set()
            while px > ARRIVE_PX and len(tried) < OTHER_TRIES:
                at = next((f for f in out[1].choices if f not in tried), None)
                if at is None:
                    break
                tried.add(at)
                again = run(span, key, frame_of, mesh, core, focal_at, task, log=log, far=far, others=others | {at})
                if arrival(again) < px:
                    out, px, others = again, arrival(again), others | {at}
            out[1].arrival_px = px
            if tried:
                log(f"   {span[0]}->{span[-1]}: arrived {px:.1f} px off the lineup's pins after taking the other "
                    f"group of spots on {sorted(others) or 'no frame'} (tried {sorted(tried)})")
        else:                                                  # one way: no lineup to arrive at, so it comes home
            out[1].home = way_home(out, key, by[span[0]], frame_of, mesh, core, focal_at, task, log, on_frame)
        with lock:
            done[0] += len(span)
            if task is not None:
                task.report(done[0] // 2, len(frames))
        return out

    workers = min(SECTION_THREADS, len(jobs)) or 1
    log(f"tracking {len(sections)} sections, {len(jobs)} runs, {workers} at a time")
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="track") as pool:
        outs = list(pool.map(track_one, jobs))
        if task is not None and task.cancelled:
            return None, [], key_cam, summary
        by_section = [[] for _s in sections]
        for (i, span, _key), out in sorted(zip(jobs, outs), key=lambda jo: (jo[0][0], jo[0][1][0] != sections[jo[0][0]][2][0])):
            by_section[i].append(out)                          # forward (from a) first, then backward (from b)
        stopped = [[] for _s in sections]
        for (i, span, _key), (o, _sp) in zip(jobs, outs):
            if len(o) < len(span):
                stopped[i].append(span[len(o)])
        records = []
        for i, (a, b, span) in enumerate(sections):
            by_section[i], rec = _drop_lost(a, b, by_section[i], key_cam, log)
            home = getattr(by_section[i][0][1], "home", None) if len(by_section[i]) == 1 else None
            if home is not None:
                log(f"section {span[0]}-{span[-1]}: tracked one way; its way back "
                    + (f"comes home {home['cm']:.1f} cm from lineup {a or b}, its pins {home['px']:.1f} px"
                       + ("" if home["came"] else f" (over {ARRIVE_PX:g})") if home["px"] is not None
                       else f"never reaches lineup {a or b}"))
            records.append(dict(rec, stopped=stopped[i], home=home))
        if task is not None:
            task.report(len(frames), len(frames))
        dropped = {}
        results = list(pool.map(lambda i: _section(sections[i][2], sections[i][0], sections[i][1], by_section[i],
                                                   key_cam, core, log, pins, dropped), range(len(sections))))
        summary["pins_dropped"] = dropped
    solved, runs_all = {}, []
    for (a, b, span), runs, (sec, gaps), rec in zip(sections, by_section, results, records):
        solved.update(sec)
        runs_all += runs
        summary["gap_cm"].update({f: g * 100 for f, g in gaps.items()})
        summary["sections"].append({"from": a, "to": b, "frames": len(span), "tracked": [len(o) for o, _sp in runs],
                                    "gap_cm": float(np.median(list(gaps.values()))) * 100 if gaps else None, **rec})
    return solved, runs_all, key_cam, summary


def adjust_shot(frames, runs, solved, key_cam, summary, core=None, log=quiet, step=None, pins=None):
    """The whole shot adjusted at once, the keys soft, with the pins {number: (point, {frame: pixels})}
    (summary["pins"]: measured from their lineups) the sections didn't drop: {frame: (Cam, spots, median px)}. Records how far each key moved from its lineup (re-solved at the
    shot's focal) in summary."""
    t, trace = time.perf_counter(), []
    out = joint(frames, runs, {f: v[0] for f, v in solved.items()}, priors=key_cam, iterations=SHOT_ITERATIONS,
                core=core, step=step, pins=pins_on(without(pins or {}, summary.get("pins_dropped", {})), frames),
                trace=trace)
    log(f"whole shot adjusted, lineups soft ({KEY_POS_M * 100:.0f} cm, {KEY_ROT_DEG} deg), in "
        f"{time.perf_counter() - t:.1f}s; {settled(trace)}")
    weight = np.array([GEN_WEIGHT ** np.median(g) for g in measures.generations(runs).values()])
    log(f"   a spot's weight by its generation: on the median frame {np.median(weight):.3f} of a spot cast from a "
        f"lineup, {weight.min():.4f} on the lightest; {int((weight < 0.01).sum())} frames under 0.01")
    for k, rec in summary["keys"].items():
        if k in out:
            rec["moved_cm"] = float(np.linalg.norm(out[k][0].C - key_cam[k].C)) * 100
            turn = np.degrees(np.linalg.norm(camera_math.rotvec(out[k][0].R @ key_cam[k].R.T)))
            log(f"   lineup {k}: moved {rec['moved_cm']:.1f} cm, {turn:.2f} deg from its lineup")
    return out



