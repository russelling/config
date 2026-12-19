#!/usr/bin/env python3
"""Buffalo Farm: a QuickTimes panel above the farm jobs.

    python3 patch_buffalo_farm_qt_panel_2026_12_18.py            # dry run (default)
    python3 patch_buffalo_farm_qt_panel_2026_12_18.py --apply
    python3 patch_buffalo_farm_qt_panel_2026_12_18.py --revert

Shows every review QT being made -- by the QT watcher on M4MM02 and by Make
QT on artists' machines -- with its state (waiting / baking / filing / done /
failed), a frame progress bar, the stage, who it is for and how long ago it
last moved. Refreshes every 3 s while the window is visible. Finished QTs
from the last 24 h stay listed (newest 12). A bake that has gone silent for
15 min is flagged "Stalled?".

Data: the status files in config/flow/current/logs/qt_status/, written by
qt_watcher.py / qt_bake_oiio.py (patch_qt_status_2026_12_18.py) and Make QT.
Read by buffalo_farm/qt_status_reader.py (shipped with this patch) through a
new /api/qt endpoint. Read-only: the panel changes nothing.

Targets: config/deadline/buffalo_farm/server.py and index.html.
Idempotent (marker STUDIO_BUFFALO_FARM_QT_PANEL_2026_12_18). Each anchor must
occur exactly once or nothing is written; server.py is compile()-checked;
numbered .bak.N; --revert applies the inverse edits.
Artists: close and reopen Buffalo Farm.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
# this script lives in config/deadline/patches/
FARM = os.path.normpath(os.path.join(HERE, "..", "buffalo_farm"))
MARKER = "STUDIO_BUFFALO_FARM_QT_PANEL_2026_12_18"

SERVER = [
    ("import farm  # noqa: E402\n",
     "import farm  # noqa: E402\n"
     "import qt_status_reader  # noqa: E402  # " + MARKER + "\n"),
    ('            if method == "GET" and path == "/api/job":',
     '            if method == "GET" and path == "/api/qt":  # ' + MARKER + '\n'
     '                return self._send(200, dict(qt_status_reader.list_qts(), ok=True))\n'
     '\n'
     '            if method == "GET" and path == "/api/job":'),
]

CSS = """  /* ---- QuickTimes panel (""" + MARKER + """) ---- */
  .qts { margin: 6px 0 4px; }
  .qhead { display: flex; align-items: center; gap: 8px; color: var(--muted); font-size: 12px; cursor: pointer;
    padding: 6px 4px; text-transform: uppercase; letter-spacing: .6px; user-select: none; }
  .qhead .code { color: var(--text); font-weight: 600; letter-spacing: .3px; text-transform: none; font-size: 13px; }
  .qhead .tw { font-size: 10px; width: 10px; }
  .qrow { display: grid; grid-template-columns: 92px minmax(200px, 1fr) 130px 240px 80px;
    align-items: center; gap: 12px; padding: 7px 10px; border-radius: var(--radius);
    background: var(--panel); margin-bottom: 4px; }
  .qrow .t { font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .qrow .w { color: var(--muted); font-size: 12px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .q-queued { background: var(--grey); } .q-baking { background: var(--green); }
  .q-packaging { background: var(--violet); } .q-done { background: var(--blue); }
  .q-failed { background: var(--red); } .q-stale { background: var(--amber); }
  .bar .filing { width: 100%; background: repeating-linear-gradient(45deg, var(--violet) 0 6px, #7a62c4 6px 12px); }
  .qempty { color: var(--faint); font-size: 12px; padding: 2px 6px 8px; }
  .sep { border-top: 1px solid var(--line); margin: 10px 0 0; }

"""

MARKUP_OLD = '  <main id="main">\n    <div class="list" id="list"></div>'
MARKUP_NEW = ('  <main id="main">\n    <div class="list" id="scroll"><!-- ' + MARKER + ' -->'
              '<div class="qts" id="qts"></div><div class="sep"></div><div id="list"></div></div>')

JS = """// ---------------------------------------------------- QuickTimes (""" + MARKER + """) --
// Review QTs being made by the QT watcher and by Make QT, from the status
// files on the share (qt_status_reader.py). Read-only.
const QT_MS = 3000;
const QLABEL = {queued: "Waiting", baking: "Baking", packaging: "Filing", done: "Done", failed: "Failed"};
const Q = { rows: [], err: "", open: localGet("qtsOpen", "1") === "1", busy: false };

function qtAgo(s) {
  if (s == null) return "";
  if (s < 60) return s + "s ago";
  if (s < 3600) return Math.floor(s / 60) + "m ago";
  return Math.floor(s / 3600) + "h ago";
}

function qtBar(q) {
  const total = Number(q.total) || 0, done = Math.min(Number(q.done) || 0, total || 0);
  let inner = "", label = "";
  if (q.state === "packaging") { inner = '<span class="filing"></span>'; label = q.stage || "filing"; }
  else if (q.state === "done") { inner = '<span style="width:100%;background:var(--blue)"></span>'; label = q.package || "filed"; }
  else if (q.state === "failed") { inner = '<span style="width:100%;background:var(--red)"></span>'; label = q.stage || "failed"; }
  else if (q.state === "baking" && total) {
    inner = '<span style="width:' + (100 * done / total).toFixed(1) + '%;background:var(--green)"></span>';
    label = done + " / " + total + " frames";
  } else { label = q.stage || ""; }
  const right = q.state === "baking" && q.stage !== "frames" && q.stage !== "rendering" ? (q.stage || "") : "";
  return '<div class="barwrap"><div class="bar">' + inner + '</div><div class="n"><span>' + esc(label) +
    "</span><span>" + esc(right) + "</span></div></div>";
}

function renderQts() {
  const el = $("qts"); if (!el) return;
  const active = Q.rows.filter(q => q.state === "baking" || q.state === "packaging" || q.state === "queued").length;
  let h = '<div class="qhead" id="qtoggle"><span class="tw">' + (Q.open ? "&#9662;" : "&#9656;") + '</span>' +
    '<span class="code">QuickTimes</span>' + (active ? active + " in progress" : "none in progress") +
    (Q.rows.length > active ? " &middot; " + (Q.rows.length - active) + " finished today" : "") + "</div>";
  if (Q.open) {
    if (Q.err) h += '<div class="banner">' + esc(Q.err) + "</div>";
    if (!Q.rows.length && !Q.err) h += '<div class="qempty">No review QTs in the last day.</div>';
    for (const q of Q.rows) {
      const st = q.stale ? "stale" : q.state;
      const label = q.stale ? "Stalled?" : (QLABEL[q.state] || q.state);
      const src = q.source === "make_qt" ? "Make QT \\u00b7 " + (q.host || "") : "QT watcher";
      const sub = src + (q.message && q.state === "failed" ? " \\u00b7 " + q.message : "");
      h += '<div class="qrow" title="' + esc(q.message || "") + '">' +
        '<span class="pill"><span class="dot q-' + esc(st) + '"></span>' + esc(label) + "</span>" +
        '<div class="title"><div class="t">' + esc(q.key) + '</div><div class="w">' + esc(sub) + "</div></div>" +
        '<span class="user">' + esc(q.artist || "") + "</span>" + qtBar(q) +
        '<span class="when">' + esc(qtAgo(q.age_s)) + "</span></div>";
    }
  }
  el.innerHTML = h;
}

async function loadQts() {
  if (Q.busy) return;
  Q.busy = true;
  try { const d = await api("/api/qt"); Q.rows = d.qts || []; Q.err = d.error || ""; }
  catch (e) { Q.err = "Could not read QT status: " + e.message; }
  finally { Q.busy = false; }
  renderQts();
}

$("qts").onclick = e => {
  if (!e.target.closest("#qtoggle")) return;
  Q.open = !Q.open; localSet("qtsOpen", Q.open ? "1" : "0"); renderQts();
};
setInterval(() => { if (document.visibilityState === "visible") loadQts(); }, QT_MS);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") loadQts(); });
loadQts();

"""

HTML = [
    ("  /* ---- detail ---- */", CSS + "  /* ---- detail ---- */"),
    (MARKUP_OLD, MARKUP_NEW),
    ("loadJobs(false);\n</script>", JS + "loadJobs(false);\n</script>"),
]

TARGETS = [("server.py", SERVER, True), ("index.html", HTML, False)]


def apply_edits(text, edits, name):
    for old, new in edits:
        n = text.count(old)
        if n != 1:
            raise SystemExit("%s: anchor found %d times (need 1): %r\nnothing written"
                             % (name, n, old[:60]))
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
    revert = "--revert" in argv
    if not revert and not os.path.isfile(os.path.join(farm, "qt_status_reader.py")):
        raise SystemExit("qt_status_reader.py is not in %s -- copy it there first" % farm)
    plans = []
    for name, edits, is_py in TARGETS:
        path = os.path.join(farm, name)
        with open(path, encoding="utf-8", newline="") as fh:
            text = fh.read()
        if revert:
            if MARKER not in text:
                print("not applied: %s" % path)
                continue
            new = apply_edits(text, [(n, o) for o, n in reversed(edits)], name)
        else:
            if MARKER in text:
                print("already applied: %s" % path)
                continue
            new = apply_edits(text, edits, name)
        if is_py:
            compile(new, path, "exec")
        plans.append((path, text, new))
    if not plans:
        return
    if "--apply" not in argv and not revert:
        for path, text, new in plans:
            print("dry run OK: %s (+%d lines)" % (path, new.count("\n") - text.count("\n")))
        print("Nothing written; pass --apply to write.")
        return
    for path, text, new in plans:
        bak = backup(path, text)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(new)
        print("written %s (backup %s)" % (path, bak))
    print("Artists: close and reopen Buffalo Farm.")


if __name__ == "__main__":
    main(sys.argv[1:])
