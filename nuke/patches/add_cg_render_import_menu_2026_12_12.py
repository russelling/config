#!/usr/bin/env python3
"""Add 'CG Render Import' to the Buffalo VFX menus in config/nuke/menu.py.

    python3 add_cg_render_import_menu_2026_12_12.py            # dry run
    python3 add_cg_render_import_menu_2026_12_12.py --apply    # write (numbered .bak first)

Idempotent (marker STUDIO_CG_RENDER_IMPORT_2026_12_12). The anchor must occur exactly once.
"""
import os
import sys

MENU = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "menu.py")
MARKER = "STUDIO_CG_RENDER_IMPORT_2026_12_12"
ANCHOR = "\n\ndef _register(parent_menu, icon):\n"
BLOCK = '''

# %s -- one node that imports a Render Setup render (beauty +
# _UTIL EXRs) with a slider per beauty pass. See tools/cg_render_import.py.
try:
    from tools import cg_render_import
    _TOOLS.append((cg_render_import.TOOL, cg_render_import.build_cg_render_import))
except Exception:
    print("[Buffalo VFX] CG Render Import not loaded:\\n%%s" %% traceback.format_exc())
''' % MARKER

text = open(MENU).read()
if MARKER in text:
    sys.exit("already applied: %s" % MENU)
n = text.count(ANCHOR)
if n != 1:
    sys.exit("anchor found %d times (need 1); nothing written" % n)
new = text.replace(ANCHOR, BLOCK + ANCHOR)
compile(new, MENU, "exec")
if "--apply" not in sys.argv:
    print("dry run OK: would insert %d lines before _register() in %s" % (BLOCK.count("\n"), MENU))
    sys.exit(0)
i = 1
while os.path.exists("%s.bak.%d" % (MENU, i)):
    i += 1
open("%s.bak.%d" % (MENU, i), "w").write(text)
open(MENU, "w").write(new)
print("written %s (backup %s.bak.%d)" % (MENU, MENU, i))
