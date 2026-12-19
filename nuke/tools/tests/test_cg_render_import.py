#!/usr/bin/env python3
"""
Test cg_render_import WITHOUT Nuke: paths, facility lookup, the plan, and the
generated expressions -- evaluated numerically against hand-written maths.

    python3 test_cg_render_import.py
"""
import os
import random
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import cg_render_import as cri

FAILS = []


def check(label, cond, detail=""):
    print("%s %s%s" % ("  ok  " if cond else " FAIL ", label, ("  -- %s" % detail) if detail and not cond else ""))
    if not cond:
        FAILS.append(label)


# --- paths ----------------------------------------------------------------
E = "/show/301_017_0020/light/render/elements/light"
b, u, stem = cri.render_paths(E + "/sh_v004_char/sh_v004_char.1001.exr")
check("beauty pattern", b == E + "/sh_v004_char/sh_v004_char.####.exr", b)
check("util pattern", u == E + "/sh_v004_char_UTIL/sh_v004_char_UTIL.####.exr", u)
check("stem", stem == "sh_v004_char")
b2, u2, _ = cri.render_paths(E + "/sh_v004_char_UTIL/sh_v004_char_UTIL.1050.exr 1001-1100")
check("picking the UTIL file finds the beauty", (b2, u2) == (b, u), b2)
b3, _, _ = cri.render_paths(E + "/sh_v004_char/sh_v004_char.%04d.exr")
check("%04d accepted", b3 == b)
try:
    cri.render_paths("/x/y.mov")
    check("non-EXR refused", False)
except cri.LoadError:
    check("non-EXR refused", True)

listing = ["sh_v004_char.%04d.exr" % f for f in (1001, 1002, 1004)] + ["sh_v004_char.1001.exr.tmp", "other.1000.exr"]
check("frame range with gap", cri.frame_range(b, lambda d: listing) == (1001, 1004, 3))

# --- start folder for the file dialog ------------------------------------
S = "/Volumes/x/buffalo_vfx/shots/301/301_017/301_017_0020"
check("shot from script path", cri.shot_dir_from_path(S + "/comp/nuke/work/a_v001.nk") == S)
check("shot from the shot folder itself", cri.shot_dir_from_path(S) == S)
check("shot from a Windows path", cri.shot_dir_from_path("Z:\\bv\\shots\\301\\301_017\\301_017_0020\\comp")
      == "Z:/bv/shots/301/301_017/301_017_0020")
check("no shot outside shots/", cri.shot_dir_from_path("/Users/mark/Desktop/a.nk") is None)
check("no shot from an unsaved script", cri.shot_dir_from_path("Root") is None)
check("starts in render/elements", cri.start_dir([S], lambda d: True) == S + "/render/elements/")
check("falls back to the shot", cri.start_dir([S], lambda d: d == S) == S + "/")
check("nothing when neither exists", cri.start_dir([S, None], lambda d: False) is None)

# --- facility -------------------------------------------------------------
config = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))   # tests -> tools -> nuke -> config
fpath = cri.facility_path(config, environ={})
check("facility.json found via the add-on pointer", os.path.isfile(fpath), fpath)
fac, note = cri.facility_beauty(fpath)
check("facility read", note == "" and set(fac) == {"VRAY", "CYCLES"}, note)
check("fallback matches facility", {k: tuple(v) for k, v in fac.items()} == cri.FALLBACK_BEAUTY)
_, note = cri.facility_beauty("/nope/facility.json")
check("unreadable facility is reported", "not read" in note)

# --- plan -----------------------------------------------------------------
eng, present, missing = cri.detect_engine(fac, set(fac["CYCLES"]) | {"rgba"})
check("cycles detected", eng == "CYCLES" and not missing)
terms = cri.plan_terms(present)
groups = [t for t in terms if t[0] == "group"]
check("cycles: 3 colour groups", [g[1] for g in groups] == ["diffuse_color", "glossy_color", "transmission_color"],
      groups)
check("cycles: volume passes are singles", ("single", "volume_direct") in terms)
check("cycles: every pass used once", sorted(cri.solo_ids(terms)) == sorted(fac["CYCLES"]))
eng, present, missing = cri.detect_engine(fac, set(fac["VRAY"]) - {"caustics"} | {"rgba"})
check("vray detected, missing reported", eng == "VRAY" and missing == ("caustics",))
check("vray: all singles", all(t[0] == "single" for t in cri.plan_terms(present)))
try:
    cri.detect_engine(fac, {"rgba", "foo"})
    check("unknown file refused", False)
except cri.LoadError:
    check("unknown file refused", True)
check("rgb from R/G/B", cri.rgb_of(["x.B", "x.R", "x.G"]) == ("x.R", "x.G", "x.B"))
check("rgb from red/green/blue", cri.rgb_of(["x.blue", "x.red", "x.green", "x.alpha"]) == ("x.red", "x.green", "x.blue"))
check("depth single", cri.single_of(["depth.V"]) == "depth.V")


# --- expressions, evaluated -----------------------------------------------
def evaluate(expr, env):
    """Evaluate the ternary-free parts: names (a.b.c) looked up in env."""
    py = re.sub(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)*", lambda m: "env[%r]" % m.group(0), expr)
    return eval(py, {"env": env})


def scene(engine):
    ids = fac[engine]
    rnd = random.Random(7)
    env = {}
    chmap = {}
    for pid in ids:
        chmap[pid] = tuple("%s.%s" % (pid, c) for c in ("red", "green", "blue"))
        for c, ch in enumerate(chmap[pid]):
            env[ch] = rnd.uniform(0, 1)
        for c in "rgb":
            env["parent.g_%s.%s" % (pid, c)] = rnd.uniform(0, 3)
    return ids, chmap, env


for engine in ("VRAY", "CYCLES"):
    ids, chmap, env = scene(engine)
    terms = cri.plan_terms(ids)
    for c in range(3):
        g = lambda p: env["parent.g_%s.%s" % (p, "rgb"[c])]
        P = lambda p: env[chmap[p][c]]
        if engine == "VRAY":
            graded = sum(P(p) * g(p) for p in ids)
            unity = sum(P(p) for p in ids)
        else:
            graded = unity = 0.0
            for grp in ("diffuse", "glossy", "transmission"):
                col = P(grp + "_color")
                graded += (P(grp + "_direct") * g(grp + "_direct") + P(grp + "_indirect") * g(grp + "_indirect")) \
                    * col * g(grp + "_color")
                unity += (P(grp + "_direct") + P(grp + "_indirect")) * col
            for p in ("volume_direct", "volume_indirect", "emission", "environment"):
                graded += P(p) * g(p)
                unity += P(p)
        env["rgb"[c]] = beauty = 0.37 + c
        parts = cri.mode_parts(terms, chmap, c)
        tag = "%s %s" % (engine.lower(), "rgb"[c])
        check(tag + " comp", abs(evaluate(parts["comp"], env) - (beauty + graded - unity)) < 1e-9)
        check(tag + " rebuild", abs(evaluate(parts["rebuild"], env) - graded) < 1e-9)
        check(tag + " residual", abs(evaluate(parts["residual"], env) - (beauty - unity)) < 1e-9)
        # at gain 1 the comp view is the beauty, exactly
        ones = dict(env, **{k: 1.0 for k in env if k.startswith("parent.g_")})
        check(tag + " comp at unity == beauty", evaluate(parts["comp"], ones) == beauty)
        check(tag + " solo count", len(parts["solo"]) == len(ids))

ex = cri.expressions(terms, chmap, "ao.red")
whole = " ".join([e for _, e in ex["temps"]] + ex["exprs"])
check("parentheses balance", whole.count("(") == whole.count(")"))
check("ternaries balance", whole.count("?") == whole.count(":"))
check("ao used", "ao.red" in ex["exprs"][0])
check("no ao when absent", "ao_amount" not in " ".join(cri.expressions(terms, chmap)["exprs"]))

print("\n%s" % ("ALL PASSED" if not FAILS else "%d FAILED: %s" % (len(FAILS), ", ".join(FAILS))))
sys.exit(1 if FAILS else 0)
