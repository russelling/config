"""Following one point on the plate from frame to frame (no bpy): Track on a pin (docs/designs/tracked-pins.md).

Each frame: Lucas-Kanade from the last frame (survey_core.track), kept only if tracking back lands within
track.FB_PX of where it started; then refined against the patch round the point on the frame it started from
(survey_core.warp_refine with no warp: a shift, with gain and bias), kept only if the patches still correlate
(warp.MIN_ZNCC) and the refine moved it less than warp.MAX_MOVE_PX. So it can't creep: every frame is matched to the
start, not only to the frame before. It stops at the first frame that fails, and says why. The patch's size, the least
correlation and what it's matched to can be set (Track Settings); those are the defaults.
"""
import numpy as np

from . import track, warp

START, PREVIOUS = "START", "PREVIOUS"                   # what each frame's patch is matched to


def steps(core, frame_of, frames, xy, radius=warp.RADIUS, min_match=warp.MIN_ZNCC, match=START):
    """A generator of (frame, image xy) for each frame after frames[0] the point at image xy (x right, y down,
    pixels) on frames[0] is followed to, in order (going back in time if they run backwards); its return value is
    why it stopped. frame_of(frame): the plate as a survey_core.Frame. radius: the patch is (2 radius + 1) px
    across; min_match: the least correlation with the patch to keep a frame; match: START, the patch from frames[0]
    (it can't creep), or PREVIOUS, the patch from the frame before (it goes further, and can slide unseen)."""
    xy = np.asarray(xy, float).reshape(1, 2)
    f0 = frame_of(frames[0])
    side = np.arange(-radius, radius + 1)
    shift = np.stack(np.meshgrid(side, side), -1).reshape(1, -1, 2).astype(float)   # a warp that only shifts
    reference = core.patches(f0, np.ascontiguousarray(xy), radius)
    if not np.all(np.isfinite(reference)):
        return "too near the edge of the plate to follow"
    for fr in frames[1:]:
        f1 = frame_of(fr)
        p1, ok = track.there_and_back(core, f0, f1, xy, xy)
        if not ok[0]:
            return f"lost on {fr}: tracking back didn't return within {track.FB_PX} px"
        p2, ok2, zncc = core.warp_refine(reference, f1, shift, np.ascontiguousarray(p1), radius,
                                         warp.ITERATIONS, min_match, warp.MAX_MOVE_PX)
        if not ok2[0]:
            was = "where it started" if match == START else "the frame before"
            return f"lost on {fr}: no longer looks like {was} (match {float(zncc[0]):.2f})"
        xy, f0 = p2, f1
        if match == PREVIOUS:
            reference = core.patches(f1, np.ascontiguousarray(xy), radius)
            if not np.all(np.isfinite(reference)):
                yield fr, xy[0]
                return f"too near the edge of the plate after {fr}"
        yield fr, xy[0]
    return "the end of the range"
