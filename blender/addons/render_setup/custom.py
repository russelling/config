"""Custom passes: the ones the artist switched on or added themselves (V-Ray render elements such as ExtraTex,
Cycles AOVs, light groups and extra passes), which Apply writes too (design Decision 19). No bpy import: works on
the Render Layers node it is given.

Both engines show every pass they will render as an enabled output of the Render Layers node. Once Apply has
connected the passes it knows, the enabled outputs still unconnected are the artist's. So no list of pass types is
kept here, and one that a later V-Ray or Blender adds is found too.
"""
import re

# Outputs that are there without the artist adding anything.
AUTOMATIC = {"Image", "Alpha", "Noisy Image", "Effects Result"}


def sockets(rl, engine):
    """The custom pass outputs of the Render Layers node `rl` that nothing is connected to yet. V-Ray's
    Cryptomatte outputs are left out: the first of each is a preview and the others need the file's metadata,
    which the Cryptomatte ticks take care of. One output per name: V-Ray's passes can be on the node twice, and
    the name is what identifies a pass."""
    done = AUTOMATIC | {s.name for s in rl.outputs if s.is_linked}
    found = {}
    for s in rl.outputs:
        if s.enabled and s.name not in done and not (engine == "VRAY" and s.name.startswith("Crypto")):
            found.setdefault(s.name, s)
    return list(found.values())


def item_name(socket_name, taken):
    """The EXR layer name: the pass's own name with anything but letters, digits and `_` as `_` (a `.` would split
    the layer name in Nuke), and a number added if a layer in `taken` has that name already (ignoring case)."""
    base = re.sub(r"[^A-Za-z0-9_]", "_", socket_name) or "custom"
    used = {t.lower() for t in taken}
    name, count = base, 2
    while name.lower() in used:
        name, count = f"{base}_{count}", count + 1
    return name
