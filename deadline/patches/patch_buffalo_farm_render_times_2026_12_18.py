#!/usr/bin/env python3
"""Buffalo Farm: render time on every row -- farm jobs and QuickTimes.

    python3 patch_buffalo_farm_render_times_2026_12_18.py            # dry run (default)
    python3 patch_buffalo_farm_render_times_2026_12_18.py --apply
    python3 patch_buffalo_farm_render_times_2026_12_18.py --revert

Under the "ago" in each row's right-hand column:
  * finished      "took 6m 12s"   (start to finish)
  * still going   "2m 10s so far"
Farm jobs use Deadline's own DateStart / DateComp (already read by farm.py;
the detail pane showed them, the list did not). A farm job shows "so far"
only while it is rendering. QuickTimes use the status files' started /
finished, which qt_status_reader.py turns into `elapsed_s` (needs the
qt_status_reader.py shipped with this patch).

Needs STUDIO_BUFFALO_FARM_QT_PANEL_2026_12_18 applied first.
Target: config/deadline/buffalo_farm/index.html. Idempotent (marker
STUDIO_BUFFALO_FARM_RENDER_TIMES_2026_12_18), exact anchors, numbered .bak.N,
--revert. Artists: close and reopen Buffalo Farm.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
FARM = os.path.normpath(os.path.join(HERE, "..", "buffalo_farm"))   # config/deadline/patches/
MARKER = "STUDIO_BUFFALO_FARM_RENDER_TIMES_2026_12_18"
NEEDS = "STUDIO_BUFFALO_FARM_QT_PANEL_2026_12_18"

EDITS = [
    # a little more room for two lines in the right-hand column
    ("  .job { display: grid; grid-template-columns: 92px minmax(200px, 1fr) 100px 110px 200px 70px 80px;",
     "  .job { display: grid; grid-template-columns: 92px minmax(200px, 1fr) 100px 110px 200px 70px 100px;"),
    ("  .qrow { display: grid; grid-template-columns: 92px minmax(200px, 1fr) 130px 240px 80px;",
     "  .qrow { display: grid; grid-template-columns: 92px minmax(200px, 1fr) 130px 240px 100px;"),
    ("  /* ---- detail ---- */",
     "  .took { color: var(--faint); font-size: 11px; white-space: nowrap; }  /* " + MARKER + " */\n"
     "  /* ---- detail ---- */"),
    # helpers, next to dur()
    ("function when(iso) {",
     "// " + MARKER + ": render time under the 'ago' on each row\n"
     "function fmtS(s) {\n"
     "  if (s == null) return \"\";\n"
     "  const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), sec = Math.floor(s % 60);\n"
     "  return h ? h + \"h \" + m + \"m\" : m ? m + \"m \" + sec + \"s\" : sec + \"s\";\n"
     "}\n"
     "function jobTime(j) {\n"
     "  if (j.state === \"completed\" && j.started && j.finished) return '<div class=\"took\">took ' + dur(j.started, j.finished) + \"</div>\";\n"
     "  if (j.state === \"rendering\" && j.started) return '<div class=\"took\">' + dur(j.started) + \" so far</div>\";\n"
     "  return \"\";\n"
     "}\n"
     "function qtTime(q) {\n"
     "  if (q.elapsed_s == null || q.state === \"queued\") return \"\";\n"
     "  return '<div class=\"took\">' + (q.state === \"done\" || q.state === \"failed\" ? \"took \" + fmtS(q.elapsed_s)\n"
     "    : fmtS(q.elapsed_s) + \" so far\") + \"</div>\";\n"
     "}\n"
     "function when(iso) {"),
    # farm job rows
    ("'<span class=\"when\" title=\"' + esc(when(j.submitted)) + '\">' + ago(j.submitted) + \"</span></div>\";",
     "'<span class=\"when\" title=\"' + esc(when(j.submitted)) + '\">' + ago(j.submitted) + jobTime(j) + \"</span></div>\";"),
    # QuickTime rows
    ("'<span class=\"when\">' + esc(qtAgo(q.age_s)) + \"</span></div>\";",
     "'<span class=\"when\">' + esc(qtAgo(q.age_s)) + qtTime(q) + \"</span></div>\";"),
]


def apply_edits(text, edits):
    for old, new in edits:
        n = text.count(old)
        if n != 1:
            raise SystemExit("anchor found %d times (need 1): %r\nnothing written" % (n, old[:60]))
        text = text.replace(old, new)
    return text


def backup(path, text):
    i = 1
    while os.path.exists("%s.bak.%d" % (path, i)):
        i += 1
    with open("%s.bak.%d" % (path, i), "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    return "%s.bak.%d" % (path, i)


def main(argv):
    farm = FARM
    if "--farm" in argv:
        farm = argv[argv.index("--farm") + 1]
    path = os.path.join(farm, "index.html")
    with open(path, encoding="utf-8", newline="") as fh:
        text = fh.read()
    if "--revert" in argv:
        if MARKER not in text:
            raise SystemExit("not applied: %s" % path)
        new = apply_edits(text, [(n, o) for o, n in reversed(EDITS)])
    else:
        if MARKER in text:
            raise SystemExit("already applied: %s" % path)
        if NEEDS not in text:
            raise SystemExit("apply patch_buffalo_farm_qt_panel_2026_12_18.py first")
        new = apply_edits(text, EDITS)
        if "--apply" not in argv:
            print("dry run OK: %s (+%d lines). Nothing written; pass --apply to write."
                  % (path, new.count("\n") - text.count("\n")))
            return
    bak = backup(path, text)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(new)
    print("written %s (backup %s)\nArtists: close and reopen Buffalo Farm." % (path, bak))


if __name__ == "__main__":
    main(sys.argv[1:])
