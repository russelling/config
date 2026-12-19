"""
qt_make_plan -- every decision for one Make QT bake, with no Nuke in it.

Make QT (the button on the Flow Write node's Render tab) bakes a review QT in
Nuke instead of handing a flag to qt_watcher. It must deliver the SAME QT the
watcher would: same colour, same framing, same slate and burn-ins, same
package and CSV. So this module does not re-decide anything. It loads a
private copy of the live bake, qt_bake_oiio.py, and asks it -- the same way
qt_bake_bridge does for QT Frame Preview -- then turns the answers into plain
numbers a Nuke graph can be built from (see qt_make_graph).

Two things have to change in that private copy, and nothing else does:

1. PATHS. The bake hard-codes the Mac mount (/Volumes/atv-post-lucid3/...).
   Every module-level string starting with the Mac root is rewritten to this
   machine's root, so SHOTS_ROOT, the show LUT folder and the logo resolve on
   a Windows VM.
2. METADATA READS. The bake reads resolution, pixel aspect, lens squeeze and
   timecode by running oiiotool, which the artist VMs do not have. Those four
   readers are replaced with a reader passed in by the caller (Nuke's Read
   node, in practice). OIIOTOOL and FFMPEG are pointed at a name that cannot
   exist, so anything else that tries to run them fails loudly instead of
   quietly doing something different.

COLOUR is applied with file transforms only (qt_make_ocio/). The bake's two
named-colourspace steps -- source -> camera log, and the no-LUT display
fallback -- were written out once, with OCIO 2.5.2 (the watcher's version)
and ocio://studio-config-latest (the config the bake names), by
qt_make_ocio/gen_ocio.py. Measured: identical to oiiotool's --colorconvert
(oiiotool --diff PASS), and identical when read back by OCIO 2.4.2 (Nuke
17.1's). This keeps the artist's own OCIO config, which their comp depends
on, out of it entirely. The CDL and the LUT are the same files the bake uses.

Nothing here imports nuke. Tests: tools/tests/test_qt_make.py.
2026-12-18.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OCIO_DIR = os.path.join(HERE, "qt_make_ocio")
MAC_PRIMARY_DEFAULT = "/Volumes/atv-post-lucid3/atv-buffalo-s03"
NO_TOOL = "make-qt-does-not-run-external-tools"


class PlanError(RuntimeError):
    """This QT cannot be planned; the message is shown to the artist."""


def _sibling(name):
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    return __import__(name)


# ---------------------------------------------------------------------------
# The bake, loaded privately
# ---------------------------------------------------------------------------

def find_bake():
    """Path of qt_bake_oiio.py: BUF_QT_BAKE, else where qt_bake_bridge looks."""
    bridge = _sibling("qt_bake_bridge")
    for candidate in bridge.default_search_paths():
        if candidate and os.path.isfile(candidate):
            return candidate
    raise PlanError("Could not find qt_bake_oiio.py. Set BUF_QT_BAKE to its "
                    "full path, or check the share is mounted.")


def native_path(path, mac_root, native_root):
    """A Mac-mount path on this machine. Forward slashes throughout: Nuke and
    Python both accept them on Windows."""
    mac = mac_root.replace("\\", "/").rstrip("/")
    p = (path or "").replace("\\", "/")
    if p == mac or p.startswith(mac + "/"):
        return native_root.replace("\\", "/").rstrip("/") + p[len(mac):]
    return path


def load_bake(meta_reader, mac_root=MAC_PRIMARY_DEFAULT, native_root=None,
              path=None):
    """A private copy of qt_bake_oiio with paths and metadata readers swapped.

    meta_reader(path) -> {"width", "height", "par", "lens_squeeze",
    "timecode"}; any value may be None. Called at most once per file.
    """
    path = path or find_bake()
    spec = importlib.util.spec_from_file_location("_buf_qt_make_bake", path)
    m = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(m)
    except Exception as exc:
        raise PlanError("Found %s but it would not import: %s" % (path, exc))
    m.__buf_path__ = path

    swapped = []
    if native_root:
        for name, value in list(vars(m).items()):
            if isinstance(value, str) and not name.startswith("__"):
                new = native_path(value, mac_root, native_root)
                if new != value:
                    setattr(m, name, new)
                    swapped.append(name)
    m.__buf_swapped__ = swapped

    cache = {}

    def meta(p):
        if p not in cache:
            try:
                cache[p] = dict(meta_reader(p) or {})
            except Exception as exc:          # a bad plate must not kill the QT
                print("[qt_make] could not read %s: %s" % (p, exc))
                cache[p] = {}
        return cache[p]

    def read_resolution(p):
        d = meta(p)
        return (d.get("width"), d.get("height"))

    def read_pixel_aspect(p):
        par = meta(p).get("par")
        return par if par and par > 0 else 1.0

    def read_squeeze_metadata(p):
        d = meta(p)
        return {"width": d.get("width"), "height": d.get("height"),
                "par": d.get("par"), "lens_squeeze": d.get("lens_squeeze")}

    def extract_exr_timecode(p):
        return meta(p).get("timecode")

    m.read_resolution = read_resolution
    m.read_pixel_aspect = read_pixel_aspect
    m.read_squeeze_metadata = read_squeeze_metadata
    m.extract_exr_timecode = extract_exr_timecode
    m.OIIOTOOL = NO_TOOL
    m.FFMPEG = NO_TOOL
    return m


# ---------------------------------------------------------------------------
# Colour files
# ---------------------------------------------------------------------------

def ocio_index(ocio_dir=OCIO_DIR):
    path = os.path.join(ocio_dir, "index.json")
    try:
        with open(path) as fh:
            return json.load(fh)
    except Exception as exc:
        raise PlanError("Make QT's colour files are missing (%s): %s" % (path, exc))


def convert_file(src_space, log_space, tmpdir, ocio_dir=OCIO_DIR):
    """The source -> camera-log transform as a file.

    Shipped files first. A pair nobody shipped (a flag naming its own
    source_colorspace) is written now with this Python's PyOpenColorIO, and
    the result says so, because that OCIO may not be the watcher's.
    """
    index = ocio_index(ocio_dir)
    name = index["convert"].get("%s|%s" % (src_space, log_space))
    if name:
        return os.path.join(ocio_dir, name), "shipped (OCIO %s)" % index["ocio_version"]
    try:
        import PyOpenColorIO as OCIO
        cfg = OCIO.Config.CreateFromBuiltinConfig("studio-config-latest")
        dst = os.path.join(tmpdir, "convert__%s__%s.ctf" % (
            re.sub(r"\W+", "_", src_space), re.sub(r"\W+", "_", log_space)))
        cfg.getProcessor(src_space, log_space).createGroupTransform().write(
            formatName="Color Transform Format", fileName=dst, config=cfg)
        return dst, "WRITTEN NOW with OCIO %s / %s, not the watcher's" % (
            OCIO.__version__, cfg.getName())
    except Exception as exc:
        raise PlanError("No colour transform for %s -> %s, and this machine "
                        "could not make one: %s" % (src_space, log_space, exc))


def display_file(log_space, ocio_dir=OCIO_DIR):
    index = ocio_index(ocio_dir)
    name = index["display"].get(log_space)
    if not name:
        raise PlanError("No LUT was found and there is no display fallback "
                        "for %s." % log_space)
    return os.path.join(ocio_dir, name)


# ---------------------------------------------------------------------------
# Small conversions, all pure
# ---------------------------------------------------------------------------

_NAMED = {
    # ffmpeg's names are the HTML ones: "green" is #008000, not #00FF00.
    "black": (0, 0, 0), "white": (255, 255, 255), "yellow": (255, 255, 0),
    "cyan": (0, 255, 255), "green": (0, 128, 0), "magenta": (255, 0, 255),
    "red": (255, 0, 0), "blue": (0, 0, 255),
}


def parse_color(text):
    """'black@0.4' / '0x33CC33' / 'green' -> ((r, g, b) 0-1, opacity)."""
    text = (text or "white").strip()
    alpha = 1.0
    if "@" in text:
        text, a = text.split("@", 1)
        alpha = float(a)
    t = text.lower()
    if t.startswith("0x") or t.startswith("#"):
        h = t[2:] if t.startswith("0x") else t[1:]
        rgb = tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    elif t in _NAMED:
        rgb = _NAMED[t]
    else:
        raise PlanError("unknown colour %r in the bake's burn-ins" % text)
    return tuple(c / 255.0 for c in rgb), alpha


def top_rect(x, y, w, h, frame_h):
    """A top-left-origin rect (ffmpeg/oiiotool) as Nuke (x, y, r, t)."""
    return (x, frame_h - y - h, x + w, frame_h - y)


def tcl_text(text):
    """Literal text for a Text2 message, which evaluates TCL."""
    return re.sub(r"([\[\]\\$])", r"\\\1", str(text))


def parse_framing(args):
    """The bake's oiiotool framing args -> plain geometry.

    {"scaled": (w, h), "cut": (w, h, x, y) or None, "origin_y": int or None}
    A shape this does not recognise is refused: guessing here is how a QT
    comes out framed differently from the watcher's.
    """
    out = {"scaled": None, "cut": None, "origin_y": None}
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("--resize"):
            w, h = args[i + 1].split("x")
            out["scaled"] = (int(w), int(h))
            i += 2
        elif a == "--cut":
            m = re.match(r"^(\d+)x(\d+)\+(-?\d+)\+(-?\d+)$", args[i + 1])
            if not m:
                raise PlanError("unrecognised framing cut %r" % args[i + 1])
            out["cut"] = tuple(int(v) for v in m.groups())
            i += 2
        elif a == "--origin":
            m = re.match(r"^\+(-?\d+)\+(-?\d+)$", args[i + 1])
            if not m or int(m.group(1)) != 0:
                raise PlanError("unrecognised framing origin %r" % args[i + 1])
            out["origin_y"] = int(m.group(2))
            i += 2
        elif a == "--fullsize":
            i += 2
        elif a == "--croptofull":
            i += 1
        else:
            raise PlanError("unrecognised framing step %r in %r" % (a, args))
    if not out["scaled"]:
        raise PlanError("the bake's framing has no resize: %r" % (args,))
    return out


def framing_ops(fr, out_w, out_h):
    """Geometry -> what the Nuke graph does after the scale.

    Returns (tx, ty): an integer translate of the scaled image (Nuke's
    bottom-left origin) before it is cut to out_w x out_h at the origin.
    """
    sw, sh = fr["scaled"]
    if fr["cut"]:
        cw, ch, cx, cy = fr["cut"]
        if fr["origin_y"] is not None:
            # blow-up past the sides, still letterboxed: cut the sides, then
            # place the cut strip `origin_y` rows down from the top.
            if ch != sh:
                raise PlanError("unrecognised framing: cut %r on %r" % (fr["cut"], fr["scaled"]))
            return (-cx, out_h - fr["origin_y"] - sh)
        if (cw, ch) != (out_w, out_h):
            raise PlanError("unrecognised framing cut %r" % (fr["cut"],))
        # keep rows cy .. cy+out_h counted from the top
        return (-cx, -(sh - cy - out_h))
    if fr["origin_y"] is not None:
        return (0, out_h - fr["origin_y"] - sh)
    if (sw, sh) != (out_w, out_h):
        raise PlanError("unrecognised framing: scaled %r with no cut" % (fr["scaled"],))
    return (0, 0)


_COUNTER = re.compile(r"^%\{eif:n\+(-?\d+):d:(\d+)\}$")


def text_layout(item, W, H):
    """One bridge text item -> where Text2 puts it, or PlanError."""
    xa, xv, ya, yv = item["x_anchor"], item["x_value"], item["y_anchor"], item["y_value"]
    if xa == "fixed":
        x0, x1, xj = xv, W, "left"
    elif xa == "from_right":
        x0, x1, xj = 0, W - xv, "right"
    elif xa == "centre":
        x0, x1, xj = 0, W, "center"
    else:
        raise PlanError("burn-in x position %r is not one Make QT knows" % (xv,))
    if ya == "fixed":
        y0, y1, yj = 0, H - yv, "top"
    elif ya == "from_bottom":
        y0, y1, yj = yv, H, "bottom"
    else:
        raise PlanError("burn-in y position %r is not one Make QT knows" % (yv,))
    return {"box": (x0, y0, x1, y1), "xjustify": xj, "yjustify": yj}


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------

def make_plan(data, m, tmpdir, ocio_dir=OCIO_DIR):
    """Everything the Nuke graph needs, decided by the bake. Pure data.

    `data` is the same payload Send to Review writes as a flag, with
    exr_path_pattern already resolved for THIS machine.
    """
    notes = []
    log = notes.append
    bridge = _sibling("qt_bake_bridge")

    if data.get("skip_color") or data.get("movie_path"):
        raise PlanError("Make QT bakes EXR renders only.")

    W, H = m.DELIVERY_WIDTH, m.DELIVERY_HEIGHT
    pattern = data.get("exr_path") or data.get("exr_path_pattern") or ""
    first, last = m.get_frame_range(data)
    include_slate = data.get("include_slate", True)
    apply_log, apply_cdl_stage, apply_lut_stage = m.color_pipe_stages(data, False)

    start_tc, tc_source = m.resolve_start_timecode(data, pattern, first)
    log("Start TC: %s (source: %s)" % (start_tc, tc_source))

    present = [f for f in range(first, last + 1)
               if os.path.exists(m.frame_path(pattern, f))]
    missing = sorted(set(range(first, last + 1)) - set(present))
    if not present:
        raise PlanError("No rendered frames found: %s" % pattern)
    if missing:
        log("WARNING: %d frame(s) missing (%s%s). The watcher drops them; "
            "Make QT holds the nearest frame so the timecode stays continuous."
            % (len(missing), ", ".join(map(str, missing[:8])),
               "..." if len(missing) > 8 else ""))

    src_space, src_why = m.source_colorspace(data)
    log_space, log_why = m.resolve_log_space(data)
    log("Source colourspace: %s (%s) -> %s (%s)" % (src_space, src_why, log_space, log_why))

    # --- CDL (as bake_sequence) --------------------------------------------
    cdl_path = None
    if m.is_shot_context(data) and apply_cdl_stage:
        plates_dir = m.shot_plates_dir(data)
        cdl_path = m.find_shot_cdl(plates_dir, data.get("shot_code", ""))
        if cdl_path:
            log("CDL: applying %s" % cdl_path)
            cdl_path = m.cdl_as_cc(cdl_path, tmpdir)
            if not cdl_path:
                log("CDL: conversion failed -- baking UNGRADED")
        else:
            log("CDL: none found under %s -- baking UNGRADED" % plates_dir)
    elif not apply_cdl_stage:
        log("CDL: skipped (color_pipe.cdl=false)")
    else:
        log("CDL: skipped (asset turntable)")

    # --- LUT (as bake_sequence) --------------------------------------------
    lut_path = m.resolve_lut_path(data)
    if lut_path is None:
        show_lut, why = m.resolve_show_lut(data)
        if os.path.exists(show_lut):
            lut_path = show_lut
            log("LUT: falling back to show LUT %s (%s)" % (show_lut, why))
        else:
            log("LUT: no per-shot LUT and show LUT NOT FOUND at %s (%s) -- "
                "display transform instead. Not the show look." % (show_lut, why))
    else:
        log("LUT: %s" % lut_path)

    # --- the same stage logic as bake_frame ---------------------------------
    want_cdl = bool(apply_cdl_stage and cdl_path and os.path.exists(cdl_path))
    lut_exists = bool(lut_path and os.path.exists(lut_path))
    apply_lut = bool(apply_lut_stage and lut_exists)
    use_display = bool(apply_lut_stage and not apply_lut and apply_log)
    stages = []
    if apply_log:
        f, why = convert_file(src_space, log_space, tmpdir, ocio_dir)
        stages.append(("convert", f))
        log("Colour: %s -> %s from %s (%s)" % (src_space, log_space, os.path.basename(f), why))
    if want_cdl:
        stages.append(("cdl", cdl_path))
    if apply_lut:
        stages.append(("lut", lut_path))
    elif use_display:
        stages.append(("display", display_file(log_space, ocio_dir)))

    cdl_status, lut_status = m.compute_indicator_statuses(
        data, False, cdl_path, apply_cdl_stage, apply_lut_stage, lut_path)

    # --- geometry (as bake_sequence) ---------------------------------------
    first_exr = m.frame_path(pattern, present[0])
    src_w, src_h = m.read_resolution(first_exr)
    if not (src_w and src_h):
        raise PlanError("Could not read the frame size of %s" % first_exr)
    par = m.read_pixel_aspect(first_exr)
    try:
        ana = m.resolve_anamorphic(data, src_w, src_h, par)
    except Exception as exc:
        log("Anamorphic: ERROR deciding (%s) - using the render PAR %.4f" % (exc, par))
        ana = {"squeeze": par, "anamorphic": abs(par - 1.0) > 1e-3, "notes": []}
    for line in ana["notes"]:
        log("Anamorphic: %s" % line)
    squeeze = ana["squeeze"]
    desqueeze_to = None
    if squeeze and abs(squeeze - 1.0) > 1e-3:
        desqueeze_to = (src_w, int(round(src_h / squeeze)))
    fw, fh = desqueeze_to or (src_w, src_h)
    blowup = m.ANAMORPHIC_BLOWUP if ana["anamorphic"] else 1.0
    args, note = m.framing_plan(fw, fh, W, H, blowup=blowup)
    log("Delivery: %s" % note)
    fr = parse_framing(args)
    tx, ty = framing_ops(fr, W, H)
    thumb_crop = m.delivery_source_crop(fw, fh, W, H, blowup)

    # --- burn-ins, from the bake's own filter chain ------------------------
    slate_frame = first - 1 if include_slate else None
    start_frame = slate_frame if include_slate else first
    if include_slate:
        frame_offset = first - 1
        tcf = m.tc_to_frames(start_tc)
        burnin_tc = m.frames_to_tc(tcf - 1) if tcf is not None else start_tc
    else:
        frame_offset = first
        burnin_tc = start_tc

    overlays = []          # in the bake's draw order: mask, text, status dots
    cut = None
    try:
        ci, co = int(data.get("cut_in")), int(data.get("cut_out"))
        if m.is_shot_context(data) and co >= ci:
            cut = (ci, co)
    except (TypeError, ValueError):
        pass
    for item in bridge.overlay_items(
            data, frame_offset, burnin_tc, cdl_status=cdl_status,
            lut_status=lut_status, burnin_first_frame=1 if include_slate else 0,
            module=m):
        if item["kind"] == "box":
            rgb, alpha = parse_color(item["color"])
            if item["is_mask"]:
                mr = re.search(r"iw/([0-9.]+)", item["h"] or "")
                if not mr:
                    raise PlanError("unrecognised mask bar %r" % (item,))
                # ffmpeg evaluates the bar as a float and truncates y and h
                # separately: (1080 - 1920/2.39)/2 = 138.33 -> h 138, and the
                # lower bar's y = int(1080 - 138.33) = 941.
                bar_f = (H - W / float(mr.group(1))) / 2.0
                bar = int(bar_f)
                y = 0 if item["y"] == "0" else int(H - bar_f)
                overlays.append({"type": "rect", "rect": top_rect(0, y, W, bar, H),
                                 "rgb": rgb, "opacity": alpha})
            else:
                overlays.append({"type": "rect",
                              "rect": top_rect(int(item["x"]), int(item["y"]),
                                               int(item["w"]), int(item["h"]), H),
                              "rgb": rgb, "opacity": alpha})
            continue
        layout = text_layout(item, W, H)
        text = item.get("text") or ""
        if item.get("timecode"):
            message, kind = "[metadata input/timecode]", "timecode"
        else:
            mc = _COUNTER.match(text.strip())
            if mc:
                d = int(mc.group(1)) - start_frame
                fexpr = "[frame]" if d == 0 else "[expr {[frame] + %d}]" % d
                message, kind = "[format %%0%sd %s]" % (mc.group(2), fexpr), "frame"
            else:
                message, kind = tcl_text(text), "text"
        rgb, _ = parse_color(item.get("color") or "white")
        box_rgb, box_a = parse_color(item["box_color"]) if item.get("box") else ((0, 0, 0), 0.0)
        entry = dict(layout, type="text", message=message, kind=kind, size=item["font_size"],
                     rgb=rgb, background=bool(item.get("box")), bg_rgb=box_rgb,
                     bg_opacity=box_a, bg_border=item.get("box_border") or 0)
        if kind == "frame" and cut:
            entry["blue_expr"] = "(frame >= %d && frame <= %d) ? 1 : 0" % cut
        overlays.append(entry)

    # --- slate (the layout of build_slate_png) ----------------------------
    slate = None
    if include_slate:
        slate = _slate_plan(data, m, first, last, start_tc, W, H, pattern,
                            thumb_crop, fw, fh)

    return {
        "W": W, "H": H, "first": first, "last": last, "missing": missing,
        "pattern": pattern, "slate_frame": slate_frame,
        "start_frame": start_frame,
        "burnin_tc": burnin_tc, "tc_fps": m.FPS,
        "playback_fps": _fps(m.PLAYBACK_FPS),
        "stages": stages, "cdl_status": cdl_status, "lut_status": lut_status,
        "src": (src_w, src_h, par), "desqueeze_to": desqueeze_to,
        "scaled": fr["scaled"], "translate": (tx, ty),
        "overlays": overlays, "slate": slate,
        "review_proxy": data.get("review_proxy", m.REVIEW_PROXY_ENABLED_DEFAULT),
        "bake": m.__buf_path__, "notes": notes,
    }


def _fps(value):
    if isinstance(value, str) and "/" in value:
        a, b = value.split("/")
        return float(a) / float(b)
    return float(value)


def _slate_plan(data, m, first, last, start_tc, W, H, pattern, thumb_crop, fw, fh):
    """build_slate_png's layout. The LINES are a copy of that function's text
    block -- it builds them inline, so they cannot be asked for -- and are
    the one part of Make QT that can drift from the bake. Keep in step."""
    if m.is_shot_context(data):
        context_line = "%s / %s / %s" % (
            data.get("episode", ""), data.get("sequence") or data.get("scene", ""),
            data.get("shot_code", ""))
    else:
        context_line = "%s / %s" % (data.get("asset_type", "Asset"), data.get("entity_name", ""))
    lines = [
        context_line,
        "Step: %s   Version: v%03d" % (data.get("step", ""), data.get("version", 1)),
        "Artist: %s" % data.get("artist", ""),
        "Date: %s" % str(data.get("date", ""))[:10],
        "Frame Range: %s - %s" % (first, last),
        "Start TC: %s" % (start_tc if start_tc else "n/a"),
        "Submitted For: %s" % data.get("submitted_for", ""),
        "Description: %s" % data.get("description", ""),
    ]
    texts = [{"message": tcl_text(m.SLATE_TITLE), "size": m.TITLE_FONT_SIZE,
              "box": (m.TITLE_X, 0, W, H - m.TITLE_Y), "xjustify": "left",
              "yjustify": "top", "role": "title"}]
    start_y = m.TITLE_Y + m.TITLE_FONT_SIZE + 60
    for i, line in enumerate(lines):
        y = start_y + i * m.SLATE_LINE_HEIGHT
        texts.append({"message": tcl_text(line), "size": m.SLATE_FONT_SIZE,
                      "box": (80, 0, W, H - y), "xjustify": "left",
                      "yjustify": "top", "role": "body"})

    def nearest(f):
        if os.path.exists(m.frame_path(pattern, f)):
            return f
        for d in range(1, last - first + 1):
            for c in (f - d, f + d):
                if first <= c <= last and os.path.exists(m.frame_path(pattern, c)):
                    return c
        return None

    picks = [nearest(first), nearest((first + last) // 2), nearest(last)]
    thumbs = []
    if all(p is not None for p in picks):
        crop = None
        if thumb_crop:
            x, y, w, h = thumb_crop
            crop = top_rect(x, y, w, h, fh)
        for i, f in enumerate(picks):
            x = m.SBS_MARGIN_X + i * (m.SBS_WIDTH + m.SBS_GAP)
            thumbs.append({"frame": f, "crop": crop, "size": m.SBS_SIZE,
                           "at": (x, H - m.SBS_Y - m.SBS_HEIGHT)})

    strip = []
    top, row = H - m.STRIP_HEIGHT, m.STRIP_ROW_HEIGHT
    step = W / float(m.GRAYSCALE_STEPS)
    for i in range(m.GRAYSCALE_STEPS):
        level = int(round(255 * i / (m.GRAYSCALE_STEPS - 1))) / 255.0
        x0 = int(round(i * step)); x1 = int(round((i + 1) * step))
        strip.append({"rect": top_rect(x0, top, x1 - x0, row, H), "rgb": (level,) * 3})
    step = W / float(len(m.COLOR_BARS))
    for i, name in enumerate(m.COLOR_BARS):
        x0 = int(round(i * step)); x1 = int(round((i + 1) * step))
        strip.append({"rect": top_rect(x0, H - row, x1 - x0, row, H),
                      "rgb": parse_color(name)[0]})

    logo = m.LOGO_PATH if os.path.exists(m.LOGO_PATH) else None
    return {"texts": texts, "thumbs": thumbs, "strip": strip, "logo": logo,
            "logo_margin": m.LOGO_MARGIN}
