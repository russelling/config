"""
qt_make_graph -- build and render the Make QT node graph from a plan.

The plan (qt_make_plan.make_plan) holds every decision as plain numbers.
This module only turns them into nodes, in the same order the watcher's bake
applies them:

    Read (raw) -> AddTimeCode
      -> source->log CTF -> CDL -> LUT (or display fallback)   OCIOFileTransform x3
      -> de-squeeze (Reformat, distort)                         anamorphic only
      -> scale to fill the width (Reformat, distort)
      -> place + cut to 1920x1080 (Position/Transform + Crop)
      -> clamp 0-1
      -> mask bars, burn-ins, status dots                       Rectangle / Text2
    Switch: the slate on the frame before `first`
      -> AddTimeCode (the slate gets the frame-before timecode, as the bake does)
      -> Write x3: ProRes 422 HQ .mov, DNxHR SQ .mov, H.264 .mp4

Reads and Writes are RAW: the picture leaving the LUT is already Rec.709
display-referred, exactly what the bake hands ffmpeg, so Nuke must not
convert it again. That also keeps the artist's OCIO config out of it.

WHAT IS NOT IDENTICAL TO THE WATCHER'S QT, AND WHY
--------------------------------------------------
- Text is drawn by Nuke's Text2, not ffmpeg's drawtext: glyphs, and the exact
  position of centred / right-aligned text, differ slightly (see
  qt_bake_bridge). Content and layout rules are the bake's own.
- Resampling: Nuke's Lanczos4 against oiiotool's lanczos3.
- The encoders are Nuke's, not ffmpeg's prores_ks / dnxhd / libx264.
- A missing frame is held from the nearest frame, where the watcher drops it.

Knob names that vary between Nuke versions are set through _set(), which
records anything it could not set; the job reports those, and
describe_writers() prints what this Nuke offers.
"""

from __future__ import annotations

import nuke

FORMAT_NAME = "BUF_QT_DELIVERY"
FONT_FAMILY = "Archivo"
FONT_STYLES = {"title": "SemiBold", "body": "Regular", "burnin": "Regular"}


class GraphError(RuntimeError):
    """The graph could not be built; the message is shown to the artist."""


class Graph(object):
    def __init__(self):
        self.nodes = []
        self.problems = []       # knobs that could not be set, for the report
        self.probes = []         # (label, node, x, y): sampled by debug_report()

    def add(self, cls, **knobs):
        node = getattr(nuke.nodes, cls)()
        self.nodes.append(node)
        for name, value in knobs.items():
            self.set(node, name, value)
        return node

    def set(self, node, name, value, required=False):
        knob = node.knob(name)
        if knob is None:
            msg = "%s has no knob %r" % (node.Class(), name)
            if required:
                raise GraphError(msg)
            self.problems.append(msg)
            return False
        try:
            if isinstance(value, (list, tuple)) and hasattr(knob, "setValue"):
                try:
                    knob.setValue(list(value))
                except Exception:
                    for i, v in enumerate(value):
                        knob.setValue(v, i)
            else:
                knob.setValue(value)
            return True
        except Exception as exc:
            msg = "%s.%s = %r failed: %s" % (node.Class(), name, value, exc)
            if required:
                raise GraphError(msg)
            self.problems.append(msg)
            return False

    def chain(self, node, upstream):
        node.setInput(0, upstream)
        return node


def _format():
    for f in nuke.formats():
        if f.name() == FORMAT_NAME:
            return f
    nuke.addFormat("1920 1080 1 %s" % FORMAT_NAME)
    return [f for f in nuke.formats() if f.name() == FORMAT_NAME][0]


def _reformat_to(g, up, w, h, label):
    r = g.add("Reformat", type="to box", box_width=w, box_height=h,
              box_fixed=True, box_pixel_aspect=1, resize="distort",
              filter="Lanczos4", center=True, black_outside=False, pbb=False,
              label=label)
    # A resize leaves a bounding box a row or so past the format (filter
    # support). oiiotool's --croptofull / --cut drop it, so drop it here too:
    # measured, it is a stray row of ringing at the edge of a letterbox.
    return _crop(g, g.chain(r, up), (0, 0, w, h), False, label + " bbox")


def _place(g, up, tx, ty, label):
    if tx == 0 and ty == 0:
        return up
    if hasattr(nuke.nodes, "Position"):
        n = g.add("Position", translate=(tx, ty), label=label)
    else:
        n = g.add("Transform", translate=(tx, ty), filter="Impulse", label=label)
    return g.chain(n, up)


def _crop(g, up, box, reformat, label):
    c = g.add("Crop", box=box, reformat=reformat, crop=True, label=label)
    return g.chain(c, up)


def _rect(g, up, rect, rgb, opacity=1.0):
    r = g.add("Rectangle", area=list(rect), color=list(rgb) + [1.0],
              opacity=opacity, softness=0)
    return g.chain(r, up)


# Text2 keeps the size each character was created at: setting font_size
# after the message left every line at Nuke's default 100px (first real run,
# 2026-12-18 -- burn-ins and slate all ~100px). So the base size is fixed at
# TEXT_BASE before the message goes in, and the real size comes from
# global_font_scale, which scales whatever the characters hold.
TEXT_BASE = 100.0


def _text(g, up, t, role):
    n = g.add("Text2")
    g.set(n, "font_size", TEXT_BASE)
    g.set(n, "message", t["message"], required=True)
    g.set(n, "box", list(t["box"]))
    g.set(n, "xjustify", t["xjustify"])
    g.set(n, "yjustify", t["yjustify"])
    if not g.set(n, "global_font_scale", t["size"] / TEXT_BASE):
        g.set(n, "font_size", t["size"])
    rgb = list(t.get("rgb", (1.0, 1.0, 1.0)))
    g.set(n, "color", rgb + [1.0])
    if t.get("blue_expr"):
        try:
            n["color"].setExpression(t["blue_expr"], 2)
        except Exception as exc:
            g.problems.append("frame counter handle colour not set: %s" % exc)
    if t.get("background"):
        g.set(n, "enable_background", True)
        g.set(n, "background_color", list(t["bg_rgb"]) + [1.0])
        g.set(n, "background_opacity", t["bg_opacity"])
        g.set(n, "background_border_x", t["bg_border"])
        g.set(n, "background_border_y", t["bg_border"])
    try:
        n["font"].setValue(FONT_FAMILY, FONT_STYLES[role])
    except Exception:
        g.problems.append("font %s %s not available; Nuke's default used"
                          % (FONT_FAMILY, FONT_STYLES[role]))
    return g.chain(n, up)


def _colour(g, up, stages):
    for kind, path in stages:
        n = g.add("OCIOFileTransform", label=kind)
        g.set(n, "file", path.replace("\\", "/"), required=True)
        g.set(n, "direction", "forward")
        g.set(n, "interpolation", "linear")
        up = g.chain(n, up)
    return up


def _timecode(g, up, tc, fps, frame):
    n = g.add("AddTimeCode", startcode=tc, fps=fps, useFrame=True, frame=frame)
    return g.chain(n, up)


def build(plan):
    """Build the graph in the current group. Returns (graph, final node)."""
    g = Graph()
    W, H = plan["W"], plan["H"]
    fmt = _format()
    src_w, src_h, _par = plan["src"]

    read = g.add("Read", file=plan["pattern"].replace("\\", "/"),
                 first=plan["first"], last=plan["last"],
                 origfirst=plan["first"], origlast=plan["last"],
                 on_error="nearest frame")
    g.set(read, "raw", True, required=True)
    pic = _timecode(g, read, plan["burnin_tc"], plan["tc_fps"], plan["start_frame"])
    pic = _crop(g, pic, (0, 0, src_w, src_h), False, "croptofull")
    pic = _colour(g, pic, plan["stages"])
    if plan["desqueeze_to"]:
        pic = _reformat_to(g, pic, plan["desqueeze_to"][0], plan["desqueeze_to"][1], "de-squeeze")
    desq = pic                                   # the slate thumbnails start here
    pic = _reformat_to(g, pic, plan["scaled"][0], plan["scaled"][1], "fill width")
    pic = _place(g, pic, plan["translate"][0], plan["translate"][1], "frame")
    pic = _crop(g, pic, (0, 0, W, H), True, "delivery 1920x1080")
    pic = g.chain(g.add("Clamp", minimum=0, maximum=1), pic)

    for o in plan["overlays"]:
        if o["type"] == "rect":
            pic = _rect(g, pic, o["rect"], o["rgb"], o["opacity"])
        else:
            pic = _text(g, pic, o, "burnin")

    out = pic
    if plan["slate"]:
        slate = _slate(g, plan, desq, fmt)
        sw = g.add("Switch")
        sw.setInput(0, pic)
        sw.setInput(1, slate)
        sw["which"].setExpression("frame <= %d ? 1 : 0" % plan["slate_frame"])
        out = _timecode(g, sw, plan["burnin_tc"], plan["tc_fps"], plan["start_frame"])
    return g, out


def _slate(g, plan, desq, fmt):
    W, H = plan["W"], plan["H"]
    s = plan["slate"]
    bg = g.add("Constant", color=[0, 0, 0, 1], channels="rgba")
    g.set(bg, "format", fmt.name())
    out = bg
    for i, th in enumerate(s["thumbs"]):
        hold = g.add("FrameHold")
        if hold.knob("first_frame") is not None:
            g.set(hold, "first_frame", th["frame"], required=True)
        else:
            g.set(hold, "firstFrame", th["frame"], required=True)
        t = g.chain(hold, desq)
        cx, cy = th["size"][0] // 2, th["size"][1] // 2
        if i == 0:
            g.probes.append(("thumb1: source (pre-hold)", desq, None, None))
            g.probes.append(("thumb1: FrameHold %d" % th["frame"], hold, None, None))
        if th["crop"]:
            t = _crop(g, t, th["crop"], True, "thumb crop")
        t = _reformat_to(g, t, th["size"][0], th["size"][1], "thumb")
        if i == 0:
            g.probes.append(("thumb1: resized", t, cx, cy))
        t = g.chain(g.add("Clamp", minimum=0, maximum=1), t)
        t = _place(g, t, th["at"][0], th["at"][1], "thumb")
        if i == 0:
            g.probes.append(("thumb1: placed", t, th["at"][0] + cx, th["at"][1] + cy))
        # PLUS, not over: each thumbnail sits on plain black slate, so black +
        # picture = picture whatever the comp's alpha holds (ffmpeg overlays
        # the watcher's RGB thumbnails as solid). `over` used the comp's
        # alpha; an Expression forcing alpha to 1 blanked them on 2026-12-18.
        m = g.add("Merge2", operation="plus")
        m.setInput(0, out)
        m.setInput(1, t)
        out = m
        if i == 0:
            g.probes.append(("thumb1: merged onto slate", m, th["at"][0] + cx, th["at"][1] + cy))
    if s["logo"]:
        logo = g.add("Read", file=s["logo"].replace("\\", "/"))
        g.set(logo, "raw", True)
        # teardrop_blk1.png has NO alpha (an opaque palette PNG, white on
        # black). ffmpeg treats that as solid; Nuke treats a missing alpha as
        # 0, so `over` drew nothing (2026-12-18). auto_alpha gives such a file
        # alpha 1 and leaves a real alpha channel alone.
        g.set(logo, "auto_alpha", True)
        lw, lh = logo.format().width(), logo.format().height()
        lt = g.chain(g.add("Premult"), logo)
        # Black outside its own box. Nuke repeats an image's edge pixels past
        # its bounding box; with auto_alpha the logo's black edges were opaque,
        # so `over` laid black across the whole slate and hid the thumbnails
        # merged before it (found by Mark in the saved graph, 2026-12-18).
        lt = _crop(g, lt, (0, 0, lw, lh), False, "logo black outside")
        lt = _place(g, lt, W - s["logo_margin"] - lw, H - s["logo_margin"] - lh, "logo")
        m = g.add("Merge2", operation="over")
        m.setInput(0, out)
        m.setInput(1, lt)
        out = m
    for r in s["strip"]:
        out = _rect(g, out, r["rect"], r["rgb"])
    for t in s["texts"]:
        out = _text(g, out, dict(t, rgb=(1.0, 1.0, 1.0)), t["role"])
    if s["thumbs"]:
        th = s["thumbs"][0]
        g.probes.append(("thumb1: finished slate", out, th["at"][0] + th["size"][0] // 2,
                         th["at"][1] + th["size"][1] // 2))
    return out


# ---------------------------------------------------------------------------
# Writers
# ---------------------------------------------------------------------------

CODECS = {
    # codec: (extension, file_type, codec words, profile knob words, profile words)
    "prores": (".mov", ("mov",), (("prores",), ("appr",)), ("prores", "profile"),
               (("4:2:2", "hq"), ("422", "hq"), ("hq",))),
    # Nuke 17.1 lists DNxHR as its own codec (AVdh) with its own profile knob,
    # mov64_dnxhr_codec_profile -- read off an artist VM, 2026-12-18. "dnx"
    # alone would pick AVdn, which is DNxHD.
    "dnx": (".mov", ("mov",), (("dnxhr",), ("avdh",)), ("dnxhr", "profile"),
            (("sq", "4:2:2", "8"), ("sq",))),
    "h264": (".mp4", ("mp4", "mov"), (("h.264",), ("h264",), ("avc1",)),
             ("h264", "profile"), (("high", "4:2:0", "8"), ("high",))),
}


def _values(knob):
    try:
        return list(knob.values())
    except Exception:
        return []


def _pick(knob, wants):
    """Set an enumeration to the first value containing every word of a want."""
    vals = _values(knob)
    for want in wants:
        for v in vals:
            if all(w in v.lower() for w in want):
                name = v.split("\t")[0]
                try:
                    knob.setValue(name)
                except Exception:
                    knob.setValue(v)
                return v
    return None


def _knob_with(node, words):
    for k in node.knobs().values():
        n = k.name().lower()
        if all(w in n for w in words) and _values(k):
            return k
    return None


def set_file_type(w, wanted):
    """Set a Write's file type by its first word: Nuke 17 lists the QuickTime
    writer as "mov ffmpeg" (seen on an artist VM, 2026-12-18), older Nukes as
    "mov". Tries the listed label, then the bare word. Returns the label set,
    or None."""
    ft = w["file_type"]
    vals = _values(ft)
    for t in wanted:
        for v in vals:
            if v == t or v.split(" ")[0] == t or v.split("\t")[0] == t:
                for candidate in (v, t):
                    try:
                        ft.setValue(candidate)
                        return v
                    except Exception:
                        continue
    return None


def make_write(g, up, codec, path, fps):
    """A Write for one deliverable. Raises GraphError naming what is missing."""
    ext, file_types, codec_wants, profile_words, profile_wants = CODECS[codec]
    w = g.add("Write")
    w.setInput(0, up)
    w["file"].setValue(path.replace("\\", "/"))
    chosen = set_file_type(w, file_types)
    if chosen is None:
        raise GraphError("this Nuke's Write has no %s file type (has %s)"
                         % ("/".join(file_types), ", ".join(_values(w["file_type"]))))
    g.set(w, "raw", True, required=True)
    g.set(w, "create_directories", True)
    codec_knob = w.knob("mov64_codec") or _knob_with(w, ("codec",))
    if codec_knob is None or not _pick(codec_knob, codec_wants):
        raise GraphError("this Nuke cannot write %s: codecs offered are %s"
                         % (codec, ", ".join(_values(codec_knob)) if codec_knob else "none"))
    prof = _knob_with(w, profile_words)
    if prof is not None and not _pick(prof, profile_wants):
        g.problems.append("%s: no profile matching %r in %s; Nuke's default used"
                          % (codec, profile_wants, _values(prof)))
    if codec == "h264" and w.knob("mov64_quality") is not None:
        _pick(w["mov64_quality"], (("high",),))   # the watcher uses CRF 18: near-transparent
    for name in ("mov64_fps", "fps"):
        if w.knob(name) is not None:
            g.set(w, name, fps)
            break
    for name in ("mov64_write_timecode", "write_timecode"):
        if w.knob(name) is not None:
            g.set(w, name, True)
            break
    return w


def describe_writers():
    """Print what this Nuke's mov Write offers -- run once in the Script
    Editor if a codec is refused, and send the output to whoever maintains
    Make QT."""
    w = nuke.nodes.Write()
    try:
        print("file_type:", _values(w["file_type"]))
        for t in ("mov", "mp4"):
            label = set_file_type(w, (t,))
            if label is None:
                continue
            print("== %s (%s)" % (t, label))
            for k in w.knobs().values():
                n = k.name().lower()
                if any(s in n for s in ("codec", "profile", "fps", "timecode", "quality", "bitrate")):
                    print("  %-34s %s" % (k.name(), _values(k) or repr(k.value())))
    finally:
        nuke.delete(w)


def debug_report(g, frame):
    """Lines describing each probe at `frame`: format, bbox, and the RGBA at
    its point (the centre of its format when no point was given). Added
    2026-12-18 to find why the slate thumbnails come out empty."""
    lines = []
    try:
        nuke.frame(frame)     # sample() reads the current frame (17.1 takes no frame argument)
    except Exception as exc:
        lines.append("could not set frame %s: %s" % (frame, exc))
    for label, node, x, y in g.probes:
        try:
            f = node.format()
            bb = node.bbox()
            px = f.width() // 2 if x is None else x
            py = f.height() // 2 if y is None else y
            rgba = [nuke.sample(node, c, px, py) for c in
                    ("rgba.red", "rgba.green", "rgba.blue", "rgba.alpha")]
            lines.append("%-30s %s %dx%d  bbox %d,%d,%d,%d  @(%d,%d) rgba %s" % (
                label, node.Class(), f.width(), f.height(), bb.x(), bb.y(), bb.r(), bb.t(),
                px, py, " ".join("%.3f" % v for v in rgba)))
        except Exception as exc:
            lines.append("%-30s %s  could not sample: %s" % (label, node.Class(), exc))
    return lines


def render(writes, start, last, on_frame=None, count_node=None):
    """Render every Write over start..last. on_frame() is called once per frame
    of count_node (progress for Buffalo Farm); a callback problem never stops
    the render."""
    cb = None
    if on_frame is not None and count_node is not None:
        target = count_node.name()

        def cb():
            try:
                if nuke.thisNode().name() == target:
                    on_frame()
            except Exception:
                pass
        try:
            nuke.addAfterFrameRender(cb, nodeClass="Write")
        except Exception:
            cb = None
    try:
        nuke.executeMultiple(tuple(writes), ((start, last, 1),))
    finally:
        if cb is not None:
            try:
                nuke.removeAfterFrameRender(cb, nodeClass="Write")
            except Exception:
                pass
