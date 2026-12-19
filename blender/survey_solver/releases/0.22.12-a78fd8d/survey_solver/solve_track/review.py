"""The Review stage (no bpy): the solve's own numbers (docs/designs/solve-split.md, The verdict and next steps).

Every lineup is a key: nothing is held out to score the solve. Cameras are camera_math.py's: R world -> camera, C the
centre in world space.
"""
import re

import numpy as np

from .. import camera_math
from . import workspace


def accel(R, C):
    """(centre (F,) m, rotation (F,) degrees): each frame's change of motion, its second difference over the frames
    either side (0 at the ends). R: rotations, C (F, 3): centres, of consecutive frames."""
    C = np.asarray(C, float)
    a, r = np.zeros(len(C)), np.zeros(len(C))
    if len(C) >= 3:
        turn, move = camera_math.second_differences(R, C)
        a[1:-1] = np.linalg.norm(move, axis=1)
        r[1:-1] = np.degrees(np.linalg.norm(turn, axis=1))
    return a, r


def jitter(cameras):
    """(median change of motion of the centre, m; of the rotation, degrees) over every frame with a solved frame
    either side (accel), or None when there is none. cameras: frame -> (R, C)."""
    frames = sorted(cameras)
    dc, dr, start = [], [], 0
    for i in range(1, len(frames) + 1):                        # each run of consecutive frames
        if i < len(frames) and frames[i] == frames[i - 1] + 1:
            continue
        run, start = frames[start:i], i
        a, r = accel([cameras[f][0] for f in run], [cameras[f][1] for f in run])
        dc += list(a[1:-1])
        dr += list(r[1:-1])
    if not dc:
        return None
    return float(np.median(dc)), float(np.median(dr))


FLAG_MIN_OBSERVATIONS = 200


def flags(frames):
    """[(frame, reason, kind)] for frames to look at: too few spots, or a high error (kind: workspace.FLAG_KINDS).
    frames: {frame: (spots, median px)}."""
    px, spots = workspace.FLAG_KINDS
    out = []
    for fr, (count, rms) in sorted(frames.items()):
        if count < FLAG_MIN_OBSERVATIONS:
            out.append((fr, f"{count} observations", spots))
        elif rms > workspace.FLAG_PX:
            out.append((fr, f"{rms:.1f} px", px))
    return out


FLAG_JOIN = 3              # flagged frames this close together are one stretch (one marker in the solve file)


def flag_ranges(flags, frames):
    """[(first, last, label)]: the flagged frames as stretches, for the solve file's markers (one a frame was 180
    markers on 301_042_1000). flags: flags()'s, or just their frames; frames: {frame: (spots, median px)}. A stretch's
    label says how many of its frames are flagged and its worst: "12 frames, up to 1.4 px"."""
    out = []
    for fr in sorted({f[0] if isinstance(f, tuple) else f for f in flags} & set(frames)):
        if out and fr - out[-1][-1] <= FLAG_JOIN:
            out[-1].append(fr)
        else:
            out.append([fr])
    ranges = []
    for fs in out:
        few = min(frames[f][0] for f in fs)
        worst = [f"up to {max(frames[f][1] for f in fs):.1f} px"]
        if few < FLAG_MIN_OBSERVATIONS:
            worst.append(f"as few as {few} observations")
        ranges.append((fs[0], fs[-1], (f"{len(fs)} frames, " if len(fs) > 1 else "") + ", ".join(worst)))
    return ranges


# The solve file's timeline markers: their labels written (track_result) and read back (smooth) here

BUMP = "bump"              # in a kept bump's label
_SPAN = re.compile(r"^\s*(\d+)(?:\s*-\s*(\d+))?\s*:")


def marker_label(first, last, text):
    """"1531-1537: text", or "1302: text" for one frame: a marker that stands for those frames."""
    return f"{first}-{last}: {text}" if last > first else f"{first}: {text}"


def marker_span(label):
    """(first, last) frames a marker_label stands for, or None if label isn't one."""
    m = _SPAN.match(label)
    return (int(m[1]), int(m[2] or m[1])) if m else None


# The solve engine's verdict and next steps (docs/designs/solve-split.md, The verdict and next steps)

DONE, LOOK, NEXT, FAILED = workspace.VERDICTS
DISAGREE_M = 0.3           # a section whose runs both end further than this from the other key: advise a lineup
ONE_WAY_FRAMES = 120       # a stretch before the first key or after the last longer than this that doesn't come
                           # home (track.way_home): advise a lineup


def next_steps(sections, frames, solved):
    """[{kind, frame, from, to, text}]: where a lineup would help. sections: track_sections' summary["sections"] (from
    and to are None at the shot's ends); frames: the shot's frames; solved: the frames solved."""
    out = []

    def add(kind, n, a, b, text):
        out.append({"kind": kind, "frame": int(n), "from": int(a), "to": int(b), "text": f"add a lineup near {n}: {text}"})

    for s in sections:
        a = frames[0] if s["from"] is None else s["from"]
        b = frames[-1] if s["to"] is None else s["to"]
        span = [f for f in frames if a <= f <= b]
        mid = span[len(span) // 2]
        arrival = s.get("arrival_cm")
        if s.get("dropped") and not s.get("arrives"):          # a run dropped for not arriving, the other arriving,
                                                               # leaves a stretch that is checked: nothing to add
            lost = f"the run back from {b}" if s["dropped"] == "backward" else f"the run on from {a}"
            add("lost_run", mid, a, b, f"{lost} lost its way and was dropped")
        elif arrival and min(arrival) > DISAGREE_M * 100:
            add("disagree", mid, a, b, f"the runs between {a} and {b} end {min(arrival):.0f} cm or more from the "
                                       "other key")
        unsolved = [f for f in span if f not in solved]
        if unsolved:
            add("unsolved", unsolved[len(unsolved) // 2], unsolved[0], unsolved[-1],
                f"frames {unsolved[0]}-{unsolved[-1]} are unsolved")
        home = s.get("home") or {}                             # track.way_home: the run tracked back to its lineup
        if (s["from"] is None or s["to"] is None) and len(span) > ONE_WAY_FRAMES and not home.get("came"):
            add("one_way", mid, a, b, f"{a}-{b} is tracked one way only (before the first lineup or after the last)"
                + (f", and tracked back it comes home {home['cm']:.0f} cm from its lineup"
                   if home.get("cm") is not None else ""))
    return out


def solve_verdict(flags, bumps, steps):
    """NEXT, LOOK or DONE, the first that holds (FAILED is the engine's, for a run that didn't end). flags:
    review.flags(); bumps: bumps.patch()'s; steps: next_steps(). Every lineup is a key: the verdict reads the run's own
    numbers."""
    if steps:
        return NEXT
    if flags or any(b["action"] == "kept" for b in bumps):
        return LOOK
    return DONE
