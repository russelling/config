"""
CG Render Import
================

One node in the DAG that imports a Render Setup render (the Blender add-on in
config/blender/addons/render_setup) and gives the compositor a slider per
beauty pass.

What it reads
-------------
Render Setup writes two multilayer EXRs per render layer and frame:

    <elements>/<blend>_<layer>/<blend>_<layer>.####.exr            beauty
    <elements>/<blend>_<layer>_UTIL/<blend>_<layer>_UTIL.####.exr  utility

The beauty file holds `rgba` plus the facility's beauty passes, each as an
EXR layer named by its pass id (`lighting`, `gi`, ... for V-Ray;
`diffuse_direct`, `diffuse_color`, ... for Cycles). The utility file holds
Cryptomatte, `p_world` / `p_object`, `depth`, `ao` and `motion`.

Which passes are beauty passes, and in what order, comes from
render_setup_data/facility.json -- the same file the add-on uses -- found
the way the add-on finds it (RENDER_SETUP_DATA, then the add-on's
render_setup.json pointer, then render_setup_data beside the add-ons).

The node (a Group) holds exactly five nodes:

    Read beauty --B--> Merge (plus, also merge: all) --> Expression --> Output
    Read util ----A--/

* Merge brings every utility layer into the stream (A and B have no layers
  in common apart from rgba, which comes from B only), with metadata from
  both so Cryptomatte downstream finds its manifest.
* Expression does all the comp maths in one node, from expressions written
  at load time against the channel names actually in the files.

Controls
--------
view      Comp      beauty + (passes with gains - passes at 1). At every
                    gain = 1 this IS the rendered beauty, bit for bit, even
                    where the passes do not sum to it (denoising, film
                    transparency, atmosphere).
          Rebuild   the sum of the passes, with gains.
          Residual  beauty - sum of passes: what the passes do not explain.
          Solo pass one pass (with its gain; Cycles light passes times
                    their colour pass).
gains     one colour knob per pass (slider = overall, swatch = tint).
          Cycles colour passes scale their whole lighting group.
grade     exposure (stops), saturation, gain, and AO amount when the
          utility file has `ao`. Applied in Comp and Rebuild only.
depth     the utility `depth` layer is also written to depth.Z, so ZDefocus
          etc. work unchanged. Motion is left in the `motion` layer (pixels
          to the next frame, +y up): pick it as VectorBlur's uv layer.

Nothing here is needed at render time: the expressions are stored in the
script. The Load / Reload button and loading on a file change need this
module (it is on NUKE_PATH via config/nuke).

The pure part (paths, facility, plan, expressions) imports nothing from
Nuke and is tested by tests/test_cg_render_import.py.
"""

import json
import os
import re

TOOL = "CG Render Import"
UTIL_SUFFIX = "_UTIL"
DEEP_SUFFIX = "_DEEP"

# Used only when facility.json cannot be read -- and the status says so.
FALLBACK_BEAUTY = {
    "VRAY": ("lighting", "gi", "reflection", "refraction", "specular", "sss",
             "self_illumination", "caustics", "atmosphere", "background"),
    "CYCLES": ("diffuse_direct", "diffuse_indirect", "diffuse_color", "glossy_direct",
               "glossy_indirect", "glossy_color", "transmission_direct",
               "transmission_indirect", "transmission_color", "volume_direct",
               "volume_indirect", "emission", "environment"),
}

READ_BEAUTY = "BUF_beauty"
READ_UTIL = "BUF_util"
MERGE = "BUF_util_merge"
EXPR = "BUF_comp"
DYNAMIC = "buf_dynamic"          # hidden: names of the knobs load() rebuilds


# --------------------------------------------------------------------------
# paths
# --------------------------------------------------------------------------

_FRAME = re.compile(r"^(?P<stem>.*?)\.(?P<frame>\d+|#+|%0?\d*d)\.exr$", re.IGNORECASE)


class LoadError(Exception):
    """Shown to the artist on the node."""


def clean_user_path(path):
    """Strip a trailing ' 1001-1100' range and surrounding space/quotes."""
    path = (path or "").strip().strip('"').strip()
    return re.sub(r"\s+-?\d+-\d+$", "", path).replace("\\", "/")


def split_sequence(path):
    """(folder, stem) for `<folder>/<stem>.<frame>.exr` (frame may be digits, #### or %04d)."""
    folder, name = os.path.split(clean_user_path(path))
    m = _FRAME.match(name)
    if not m:
        raise LoadError("not a frame of an EXR sequence: %s" % path)
    return folder, m.group("stem")


def render_paths(path):
    """(beauty_pattern, util_pattern, stem) for any frame of the beauty OR utility file."""
    folder, stem = split_sequence(path)
    for suffix in (UTIL_SUFFIX, DEEP_SUFFIX):
        if stem.endswith(suffix):
            stem = stem[:-len(suffix)]
            if os.path.basename(folder) == stem + suffix:
                folder = os.path.join(os.path.dirname(folder), stem)
    root = os.path.dirname(folder)
    beauty = "%s/%s.####.exr" % (folder, stem)
    util = "%s/%s%s/%s%s.####.exr" % (root, stem, UTIL_SUFFIX, stem, UTIL_SUFFIX)
    return beauty.replace("\\", "/"), util.replace("\\", "/"), stem


def frame_range(pattern, listdir=os.listdir):
    """(first, last, count) of the frames on disk for `<folder>/<stem>.####.exr`, or None."""
    folder, name = os.path.split(pattern)
    stem = name[:-len(".####.exr")]
    try:
        names = listdir(folder)
    except OSError:
        return None
    rx = re.compile(r"^%s\.(\d+)\.exr$" % re.escape(stem), re.IGNORECASE)
    frames = sorted(int(m.group(1)) for m in (rx.match(n) for n in names) if m)
    return (frames[0], frames[-1], len(frames)) if frames else None


# STUDIO_CGRI_START_DIR_2026_12_12 -- where the file dialog opens.
ELEMENTS = "render/elements"


def shot_dir_from_path(path):
    """`.../shots/<episode>/<scene>/<shot>` from any path inside a shot, else None."""
    parts = (path or "").replace("\\", "/").split("/")
    for i in range(len(parts) - 4, -1, -1):
        if parts[i] == "shots" and all(parts[i + 1:i + 4]):
            return "/".join(parts[:i + 4])
    return None


def start_dir(shot_dirs, isdir=os.path.isdir):
    """First existing `<shot>/render/elements/`, else the first existing shot folder, else None."""
    shots = [d.rstrip("/") for d in shot_dirs if d]
    for d in shots:
        if isdir(d + "/" + ELEMENTS):
            return d + "/" + ELEMENTS + "/"
    for d in shots:
        if isdir(d):
            return d + "/"
    return None


# --------------------------------------------------------------------------
# facility.json
# --------------------------------------------------------------------------

def _config_dir():
    """config/ -- this file is config/nuke/tools/cg_render_import.py."""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def facility_path(config_dir=None, environ=os.environ):
    """facility.json, found as render_setup's apply.data_dir() finds the data folder."""
    if environ.get("RENDER_SETUP_DATA"):
        return os.path.join(environ["RENDER_SETUP_DATA"], "facility.json")
    addon = os.path.join(config_dir or _config_dir(), "blender", "addons", "render_setup")
    pointer = os.path.join(addon, "render_setup.json")
    if os.path.isfile(pointer):
        with open(pointer) as f:
            data_dir = json.load(f)["data_dir"]
        return os.path.normpath(os.path.join(addon, data_dir, "facility.json"))
    return os.path.join(os.path.dirname(addon), "render_setup_data", "facility.json")


def facility_beauty(path=None):
    """({ENGINE: beauty pass ids}, note). note is "" when facility.json was read."""
    try:
        path = path or facility_path()
        with open(path) as f:
            passes = json.load(f)["passes"]
        return {e: tuple(k["beauty"]) for e, k in passes.items()}, ""
    except Exception as e:             # reported on the node, never silent
        return dict(FALLBACK_BEAUTY), "facility.json not read (%s: %s); built-in pass lists used" % (
            type(e).__name__, e)


# --------------------------------------------------------------------------
# channels -> plan
# --------------------------------------------------------------------------

def layers_of(channels):
    """{layer: [full channel names]} in the order given."""
    out = {}
    for ch in channels:
        layer, _, _ = ch.partition(".")
        out.setdefault(layer, []).append(ch)
    return out


_TRIOS = (("red", "green", "blue"), ("R", "G", "B"), ("r", "g", "b"), ("X", "Y", "Z"), ("x", "y", "z"))
_SINGLE = ("Z", "V", "red", "R", "X", "x", "r")


def rgb_of(chs):
    """The 3 channels to use as r, g, b of a layer (a 1-channel layer is used for all three)."""
    names = dict((c.partition(".")[2], c) for c in chs)
    for trio in _TRIOS:
        if all(t in names for t in trio):
            return tuple(names[t] for t in trio)
    if len(chs) >= 3:
        return tuple(chs[:3])
    if len(chs) == 1:
        return (chs[0],) * 3
    return None


def single_of(chs):
    names = dict((c.partition(".")[2], c) for c in chs)
    for n in _SINGLE:
        if n in names:
            return names[n]
    return chs[0] if chs else None


def detect_engine(beauty_by_engine, layer_names):
    """(engine, present ids in facility order, missing ids). LoadError if no engine matches."""
    scores = sorted(((sum(p in layer_names for p in ids), e) for e, ids in beauty_by_engine.items()),
                    reverse=True)
    if not scores or scores[0][0] == 0 or (len(scores) > 1 and scores[0][0] == scores[1][0]):
        raise LoadError("no Render Setup beauty passes in this file (layers: %s)"
                        % ", ".join(sorted(layer_names)))
    engine = scores[0][1]
    ids = beauty_by_engine[engine]
    return engine, tuple(p for p in ids if p in layer_names), tuple(p for p in ids if p not in layer_names)


def plan_terms(present):
    """Terms of the beauty, in facility order:
    ("group", color_id, (light ids...))  -- Cycles: (sum of lights) * colour
    ("single", id)
    """
    present = list(present)
    used, terms = set(), []
    for pid in present:
        if pid in used:
            continue
        if pid.endswith("_color"):
            prefix = pid[:-len("_color")]
            lights = tuple(p for p in present if p in (prefix + "_direct", prefix + "_indirect"))
            if lights:
                terms.append(("group", pid, lights))
                used.update(lights + (pid,))
                continue
        prefix = pid.rsplit("_", 1)[0]
        colour = prefix + "_color"
        if pid.endswith(("_direct", "_indirect")) and colour in present:
            continue                         # picked up with its colour pass
        terms.append(("single", pid))
        used.add(pid)
    return terms


def solo_ids(terms):
    out = []
    for t in terms:
        out.extend(t[2] + (t[1],) if t[0] == "group" else (t[1],))
    return out


# --------------------------------------------------------------------------
# expressions
# --------------------------------------------------------------------------

_C = "rgb"
BEAUTY = ("r", "g", "b")


def gain_knob(pid):
    return "g_" + pid


def _g(pid, c):
    return "parent.%s.%s" % (gain_knob(pid), _C[c])


def _sum(parts):
    return "(" + " + ".join(parts) + ")" if parts else "0"


def contrib(term, chmap, c, graded):
    """One term of the beauty in channel c, with gains (graded) or at 1."""
    if term[0] == "single":
        p = chmap[term[1]][c]
        return "%s*%s" % (p, _g(term[1], c)) if graded else p
    _, colour, lights = term
    if graded:
        light = _sum(["%s*%s" % (chmap[l][c], _g(l, c)) for l in lights])
        return "%s*%s*%s" % (light, chmap[colour][c], _g(colour, c))
    return "%s*%s" % (_sum([chmap[l][c] for l in lights]), chmap[colour][c])


def solo_value(pid, terms, chmap, c):
    for t in terms:
        if t[0] == "single" and t[1] == pid:
            return contrib(t, chmap, c, True)
        if t[0] == "group" and pid == t[1]:
            return "%s*%s" % (chmap[pid][c], _g(pid, c))
        if t[0] == "group" and pid in t[2]:
            return "%s*%s*%s*%s" % (chmap[pid][c], _g(pid, c), chmap[t[1]][c], _g(t[1], c))
    raise KeyError(pid)


def mode_parts(terms, chmap, c):
    """{"comp", "rebuild", "residual", "solo": [one per solo id]} for channel c (no ternaries)."""
    graded = _sum([contrib(t, chmap, c, True) for t in terms])
    unity = _sum([contrib(t, chmap, c, False) for t in terms])
    # beauty + (graded - unity), in that order: at gain 1 the bracket is exactly 0,
    # so Comp returns the beauty untouched rather than (b + S) - S.
    return {"comp": "(%s + (%s - %s))" % (BEAUTY[c], graded, unity),
            "rebuild": graded,
            "residual": "(%s - %s)" % (BEAUTY[c], unity),
            "solo": [solo_value(p, terms, chmap, c) for p in solo_ids(terms)]}


def _chain(knob, values):
    expr = values[-1]
    for i in range(len(values) - 2, -1, -1):
        expr = "(parent.%s==%d ? %s : %s)" % (knob, i, values[i], expr)
    return expr


VIEWS = ("Comp", "Rebuild", "Residual", "Solo pass")
TEMPS = ("t_r", "t_g", "t_b")


def expressions(terms, chmap, ao_channel=None):
    """{"temps": [(name, expr) x3], "exprs": [r, g, b]} for the Expression node."""
    temps = []
    for c in range(3):
        p = mode_parts(terms, chmap, c)
        temps.append((TEMPS[c], _chain("view", [p["comp"], p["rebuild"], p["residual"],
                                                _chain("solo", p["solo"])])))
    luma = "(0.2126*t_r + 0.7152*t_g + 0.0722*t_b)"
    aof = "(1 + parent.ao_amount*(%s - 1))" % ao_channel if ao_channel else "1"
    exprs = ["(parent.view<2 ? (%s + parent.cg_saturation*(%s - %s))*parent.cg_gain.%s"
             "*pow(2, parent.cg_exposure)*%s : %s)" % (luma, TEMPS[c], luma, _C[c], aof, TEMPS[c])
             for c in range(3)]
    return {"temps": temps, "exprs": exprs}


def label_for(pid):
    return pid.replace("_", " ").title()


# --------------------------------------------------------------------------
# Nuke
# --------------------------------------------------------------------------

_KNOB_CHANGED = """
if nuke.thisKnob().name() == "beauty_file":
    try:
        from tools import cg_render_import
        cg_render_import.load(nuke.thisNode())
    except Exception:
        import traceback
        nuke.tprint(traceback.format_exc())
"""

_LOADING = []


def _quiet_autolabel(node):
    # See cg_element_relight._quiet_autolabel: blank autolabel falls through to
    # a global script that errors on these classes.
    try:
        node["autolabel"].setValue("nuke.thisNode()['label'].value()")
    except Exception:
        pass


def _new_group():
    import nuke
    sel = nuke.selectedNodes()
    g = nuke.nodes.Group()
    g.setName("BUF_CGRender1", uncollide=True)
    g["tile_color"].setValue(0x7A4FA0FF)
    if sel:
        g.setXYpos(sel[0].xpos() + 120, sel[0].ypos())
    with g:
        rb = nuke.nodes.Read(name=READ_BEAUTY, xpos=0, ypos=0)
        ru = nuke.nodes.Read(name=READ_UTIL, xpos=150, ypos=0)
        ru["raw"].setValue(True)                      # data, never colour converted
        m = nuke.nodes.Merge2(name=MERGE, xpos=0, ypos=150)
        m.setInput(0, rb)                             # B
        m.setInput(1, ru)                             # A
        m["operation"].setValue("plus")
        m["Achannels"].setValue("none")
        m["Bchannels"].setValue("rgba")
        m["output"].setValue("rgba")
        m["also_merge"].setValue("all")
        for meta in ("All", "A"):
            try:
                m["metainput"].setValue(meta)
                break
            except Exception:
                pass
        e = nuke.nodes.Expression(name=EXPR, xpos=0, ypos=250)
        e.setInput(0, m)
        o = nuke.nodes.Output(xpos=0, ypos=350)
        o.setInput(0, e)
        for n in (rb, ru, m, e):
            _quiet_autolabel(n)

    g.addKnob(nuke.Tab_Knob("buf_cg", TOOL))
    g.addKnob(nuke.File_Knob("beauty_file", "beauty"))
    g["beauty_file"].setTooltip("Any frame of the beauty (or _UTIL) EXR. The _UTIL file is found beside it.")
    g.addKnob(nuke.PyScript_Knob("buf_reload", "Load / Reload",
                                 "from tools import cg_render_import; cg_render_import.load(nuke.thisNode())"))
    g.addKnob(nuke.Text_Knob("status", "", "Pick a beauty EXR."))
    cs = nuke.Link_Knob("colorspace", "colorspace")
    cs.makeLink(READ_BEAUTY, "colorspace")
    g.addKnob(cs)
    g.addKnob(nuke.Text_Knob("div_view", ""))
    g.addKnob(nuke.Enumeration_Knob("view", "view", list(VIEWS)))
    hidden = nuke.String_Knob(DYNAMIC, DYNAMIC)
    hidden.setFlag(nuke.INVISIBLE)
    g.addKnob(hidden)
    g["knobChanged"].setValue(_KNOB_CHANGED)
    _quiet_autolabel(g)
    return g


def _rebuild_knobs(g, solo, terms, has_ao):
    """Remove and re-add everything after `view`, keeping values of knobs that come back."""
    import nuke
    old = {}
    for name in filter(None, g[DYNAMIC].value().split()):
        k = g.knob(name)
        if k is not None:
            old[name] = k.toScript()
            g.removeKnob(k)
    new = []

    def add(k, default=None):
        g.addKnob(k)
        new.append(k.name())
        if k.name() in old:
            try:
                k.fromScript(old[k.name()])
                return
            except Exception:
                pass
        if default is not None:
            k.setValue(default)

    add(nuke.Enumeration_Knob("solo", "solo pass", [label_for(p) for p in solo]))
    add(nuke.Text_Knob("div_passes", "passes"))
    for t in terms:
        for pid in (t[2] + (t[1],) if t[0] == "group" else (t[1],)):
            k = nuke.Color_Knob(gain_knob(pid), label_for(pid))
            k.setRange(0, 4)
            add(k, [1.0, 1.0, 1.0])
    add(nuke.PyScript_Knob("buf_reset", "Reset Gains",
                           "from tools import cg_render_import; cg_render_import.reset_gains(nuke.thisNode())"))
    add(nuke.Text_Knob("div_grade", "grade"))
    k = nuke.Double_Knob("cg_exposure", "exposure")
    k.setRange(-4, 4)
    add(k, 0.0)
    k = nuke.Double_Knob("cg_saturation", "saturation")
    k.setRange(0, 2)
    add(k, 1.0)
    k = nuke.Color_Knob("cg_gain", "gain")
    k.setRange(0, 4)
    add(k, [1.0, 1.0, 1.0])
    if has_ao:
        k = nuke.Double_Knob("ao_amount", "AO amount")
        k.setRange(0, 1)
        add(k, 0.0)
    g[DYNAMIC].setValue(" ".join(new))


def reset_gains(g):
    for name in g[DYNAMIC].value().split():
        if name.startswith("g_"):
            g[name].clearAnimated()
            g[name].setValue([1.0, 1.0, 1.0])


def _set_read(read, pattern, rng):
    read["file"].fromUserText("%s %d-%d" % (pattern, rng[0], rng[1]))
    for k, v in (("first", rng[0]), ("last", rng[1]), ("origfirst", rng[0]), ("origlast", rng[1])):
        read[k].setValue(v)


def _status(g, lines, error=False):
    colour = "#ff6b6b" if error else "#bbbbbb"
    g["status"].setValue("<font color='%s'>%s</font>" % (colour, "<br>".join(lines)))


def load(g):
    """(Re)point the node at the file in `beauty_file` and rebuild its maths and knobs."""
    if _LOADING:
        return
    _LOADING.append(1)
    try:
        _load(g)
    except LoadError as e:
        g.node(EXPR)["disable"].setValue(True)
        _status(g, ["%s" % e], error=True)
    finally:
        _LOADING.pop()


def _load(g):
    import nuke
    raw = g["beauty_file"].value()
    if not raw.strip():
        raise LoadError("Pick a beauty EXR.")
    beauty, util, stem = render_paths(raw)
    if raw != beauty:
        g["beauty_file"].setValue(beauty)
    rng = frame_range(beauty)
    if rng is None:
        raise LoadError("no frames of %s" % beauty)
    lines = []
    rb, ru, m, e = (g.node(n) for n in (READ_BEAUTY, READ_UTIL, MERGE, EXPR))
    _set_read(rb, beauty, rng)
    lines.append("%s &nbsp; %d-%d (%d frames%s)" % (stem, rng[0], rng[1], rng[2],
                 "" if rng[2] == rng[1] - rng[0] + 1 else ", <b>gaps</b>"))

    urng = frame_range(util)
    if urng:
        _set_read(ru, util, urng)
        m["disable"].setValue(False)
        if urng[:2] != rng[:2]:
            lines.append("<b>utility frames %d-%d differ from beauty</b>" % urng[:2])
    else:
        m["disable"].setValue(True)
        lines.append("no utility file (%s)" % os.path.basename(os.path.dirname(util)))

    by_engine, note = facility_beauty()
    if note:
        lines.append("<b>%s</b>" % note)
    blayers = layers_of(rb.channels())
    engine, present, missing = detect_engine(by_engine, set(blayers))
    chmap = {}
    for pid in present:
        trio = rgb_of(blayers[pid])
        if trio is None:
            raise LoadError("pass '%s' has channels %s" % (pid, blayers[pid]))
        chmap[pid] = trio
    terms = plan_terms(present)

    ulayers = layers_of(ru.channels()) if urng else {}
    ao = single_of(ulayers["ao"]) if "ao" in ulayers else None
    depth = single_of(ulayers["depth"]) if "depth" in ulayers else None

    ex = expressions(terms, chmap, ao)
    for i, (name, expr) in enumerate(ex["temps"]):
        e["temp_name%d" % i].setValue(name)
        e["temp_expr%d" % i].setValue(expr)
    e["temp_name3"].setValue("")
    e["temp_expr3"].setValue("")
    for i, ch in enumerate(("rgba.red", "rgba.green", "rgba.blue")):
        e["channel%d" % i].setValue(ch)
        e["expr%d" % i].setValue(ex["exprs"][i])
    if depth and depth != "depth.Z":
        e["channel3"].setValue("depth.Z")
        e["expr3"].setValue(depth)
    else:
        e["channel3"].setValue("none")
        e["expr3"].setValue("")
    e["disable"].setValue(False)

    _rebuild_knobs(g, solo_ids(terms), terms, ao is not None)
    g["label"].setValue(stem)

    lines.append("%s: %d beauty passes%s" % (engine.title(), len(present),
                 "; <b>missing %s</b>" % ", ".join(missing) if missing else ""))
    if ulayers:
        lines.append("utility: " + ", ".join(sorted(ulayers)))
    lines.extend(_verify(g, rb, m, rng[0], bool(urng)))
    _status(g, lines, error=any(l.startswith("<b>") for l in lines))


def _verify(g, rb, m, frame, has_util):
    """Render one pixel and report node errors and a changed beauty alpha."""
    import nuke
    out = []
    fmt = rb.format()
    x, y = fmt.width() // 2, fmt.height() // 2
    try:
        a_in = nuke.sample(rb, "rgba.alpha", x, y, frame=frame)
        if has_util:
            a_m = nuke.sample(m, "rgba.alpha", x, y, frame=frame)
            if abs(a_in - a_m) > 1e-6:
                out.append("<b>utility merge changed alpha (%.4f -> %.4f)</b>" % (a_in, a_m))
        nuke.sample(g, "rgba.red", x, y, frame=frame)
    except Exception as exc:
        out.append("<b>test pixel failed: %s</b>" % exc)
    with g:
        for n in nuke.allNodes():
            if n.hasError():
                out.append("<b>%s has an error</b>" % n.name())
    return out


def _selected_read_path():
    import nuke
    for n in nuke.selectedNodes():
        if n.Class() == "Read":
            return n["file"].value()
    return ""


def _start_dir():
    """The shot's render/elements/: the shot folder from the root's project_directory (set by
    hooks/shot_workdir.py when a shot is opened through Flow), else from the script's path."""
    import nuke
    candidates = []
    try:
        candidates.append(nuke.root()["project_directory"].evaluate())
    except Exception:
        pass
    candidates.append(shot_dir_from_path(nuke.root().name()))
    return start_dir([shot_dir_from_path(c) or c for c in candidates if c])


def build_cg_render_import():
    """Menu entry: pick (or use the selected Read's) beauty EXR and make the node."""
    import nuke
    path = _selected_read_path() or nuke.getFilename("%s: pick a beauty EXR" % TOOL, "*.exr",
                                                     default=_start_dir() or "") or ""
    g = _new_group()
    g["beauty_file"].setValue(clean_user_path(path))
    load(g)
    return g
