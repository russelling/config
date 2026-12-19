#!/usr/bin/env python3
"""Add a "Make QT" button to the Render tab of every Flow Write node.

    python3 patch_farm_render_make_qt_2026_12_18.py            # dry run (default)
    python3 patch_farm_render_make_qt_2026_12_18.py --apply
    python3 patch_farm_render_make_qt_2026_12_18.py --revert
    python3 patch_farm_render_make_qt_2026_12_18.py --target /path/to/farm_render.py

The button runs config/nuke/tools/qt_make.py: the review QT is baked on the
artist's machine (a background Nuke on a render licence, or this session if
none is free) and filed into today's submission package, as qt_watcher does.
Send to Review and qt_watcher are untouched.

The button is added on node creation and on script load, like the rest of the
Render tab (farm_render.add_controls), so existing scripts get it on open.
Artists must restart Nuke after --apply.

Idempotent (marker STUDIO_MAKE_QT_2026_12_18). Each anchor must occur exactly
once or nothing is written. compile() check before writing, numbered .bak.N.
--revert applies the inverse edits.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
# this script lives in config/nuke/patches/
DEFAULT_TARGET = os.path.normpath(os.path.join(
    HERE, "..", "..", "flow", "current", "config", "hooks", "farm_render.py"))
MARKER = "STUDIO_MAKE_QT_2026_12_18"

EDITS = [
    (
        '''def _drop_trailing_empty_tab(node):
''',
        '''# %(m)s -- Make QT: bake the review QT on this machine
# (config/nuke/tools/qt_make.py). Placed after Send to Review on the Render tab.
MAKE_QT_KNOB = "buf_make_qt"
MAKE_QT_CMD = "__import__('tools.qt_make', fromlist=['make_qt']).make_qt()"


def _add_make_qt(node):
    """Idempotently add the Make QT button, at the end of the Render tab."""
    knob = node.knob(MAKE_QT_KNOB)
    if knob is None:
        knob = nuke.PyScript_Knob(MAKE_QT_KNOB, "Make QT", MAKE_QT_CMD)
        knob.setTooltip(
            "Bake the review QT on THIS machine instead of the watcher: a "
            "background Nuke on a render licence, or this session if the farm "
            "is using both. Files it into today's submission package with the "
            "CSV, exactly as the watcher does. Use this OR Send to Review for a "
            "version, not both.")
        node.addKnob(knob)
    else:
        knob.setCommand(MAKE_QT_CMD)


def _drop_trailing_empty_tab(node):
''' % {"m": MARKER},
    ),
    (
        '''    stock = node.knob(STOCK_RENDER_KNOB)
''',
        '''    _add_make_qt(node)  # %s
    stock = node.knob(STOCK_RENDER_KNOB)
''' % MARKER,
    ),
]


def apply_edits(text, edits):
    for old, new in edits:
        n = text.count(old)
        if n != 1:
            raise SystemExit("anchor found %d times (need 1): %r\nnothing written"
                             % (n, old[:70]))
        text = text.replace(old, new)
    return text


def backup(path, text):
    i = 1
    while os.path.exists("%s.bak.%d" % (path, i)):
        i += 1
    with open("%s.bak.%d" % (path, i), "w") as fh:
        fh.write(text)
    return "%s.bak.%d" % (path, i)


def main(argv):
    target = DEFAULT_TARGET
    if "--target" in argv:
        target = argv[argv.index("--target") + 1]
    with open(target) as fh:
        text = fh.read()
    if "--revert" in argv:
        if MARKER not in text:
            raise SystemExit("not applied, nothing to revert: %s" % target)
        new = apply_edits(text, [(n, o) for o, n in reversed(EDITS)])
        compile(new, target, "exec")
        bak = backup(target, text)
        with open(target, "w") as fh:
            fh.write(new)
        print("reverted %s (previous file kept as %s)" % (target, bak))
        return
    if MARKER in text:
        raise SystemExit("already applied: %s" % target)
    new = apply_edits(text, EDITS)
    compile(new, target, "exec")
    if "--apply" not in argv:
        print("dry run OK: %s\n  %d edits, +%d lines. Nothing written; pass "
              "--apply to write." % (target, len(EDITS), new.count("\n") - text.count("\n")))
        return
    bak = backup(target, text)
    with open(target, "w") as fh:
        fh.write(new)
    print("written %s (backup %s)\nArtists: restart Nuke." % (target, bak))


if __name__ == "__main__":
    main(sys.argv[1:])
