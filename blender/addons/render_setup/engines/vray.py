"""V-Ray: switch on the passes `passes.VRAY` describes as V-Ray render channels (needs bpy and, except for
`available`, `clear`, `restore` and `check`, the V-Ray for Blender add-on). Design: section 7 and Appendix A3.

Channels are nodes in the world's V-Ray node tree, linked into the `VRayNodeRenderChannels` container the way
V-Ray's own Render Elements panel adds them (plugins/channel/RenderChannelsPanel.py, _createRenderChannel). With
`scene.vray.Exporter.image_to_blender` on, V-Ray registers one Blender render pass per channel, named after the
channel's `name` (engine/render_engine.py, update_render_passes): channel `RS_gi` -> Render Layers socket `RS_gi`.
V-Ray channels are scene-wide, so the union of all render layers' passes is switched on once.
"""
import sys

import bpy

from .. import passes
from . import NODE_PREFIX, OWNED_KEY, WORLD_NAME, Issue, set_paths, set_quality as set_level

ID = "VRAY"
LABEL = "V-Ray"
SAVED_KEY = "vray"                # saved["vray"] = {"exporter": {attr: original}}
CHANNEL_SUFFIX = " channel"       # `RS <pass id> channel` nodes: the ones linked into the channels container
# On the V-Ray copy of a world: an ID pointer to the artist's world it replaces. It is the only record of the
# copy (no names are stored, so renames do not matter) and keeps the original saved while it has no scene.
ORIGINAL_KEY = "render_setup_original"
# Exporter settings Apply overrides (Decision 7): passes into Blender, no V-Ray file writes, one frame per
# Blender render call so the compositor's File Outputs run for every frame (Appendix A3).
EXPORTER = {"image_to_blender": True, "auto_save_render": False, "animation_mode": "FRAME"}
ANIM_ARGS = ("-a", "--render-anim")
# While gate item 4 is open (design, Open Questions).
SAVE_REOPEN_NOTE = ("Save and reopen the file before the first V-Ray render (otherwise the first render can write "
                    "empty passes)")
# Quality setting -> scene data paths (Decision 15; V-Ray for Blender 7.40 source, evidence A2). V-Ray's image
# sampler is Bucket (`type` '1', the dmc_* properties) or Progressive ('3', the progressive_* properties); both
# are set, so the level holds whichever the artist uses, as V-Ray's own sampling presets do.
_SAMPLER = "vray.SettingsImageSampler."
QUALITY = {"noise_threshold": (_SAMPLER + "dmc_threshold", _SAMPLER + "progressive_threshold"),
           "max_subdivs": (_SAMPLER + "dmc_maxSubdivs", _SAMPLER + "progressive_maxSubdivs"),
           "resolution_percentage": ("render.resolution_percentage",)}


def available():
    return hasattr(bpy.types.Material, "vray")


def engine_id():
    """The V-Ray engine id. RenderSettings.engine's enum lists only built-in engines (A3), so it is found from
    the registered RenderEngine subclass whose label contains "V-Ray" (today `VRAY_RENDER_RT`)."""
    for cls in bpy.types.RenderEngine.__subclasses__():
        if LABEL in (getattr(cls, "bl_label", "") or ""):
            return cls.bl_idname
    raise RuntimeError("The V-Ray render engine is not registered.")


def set_engine(scene):
    scene.render.engine = engine_id()


# --- nodes ---------------------------------------------------------------------------------------------------

def _set_exporter(exporter, attr, value):
    """Set an Exporter setting if it differs. Setting `image_to_blender` runs V-Ray's forceCompositorRefresh(),
    which flips `use_pass_normal` on the context's view layer (engine/__init__.py); the flag is put back, so the
    artist's view layer keeps its passes."""
    if getattr(exporter, attr) == value:
        return
    view_layer = getattr(bpy.context, "view_layer", None)
    normal = view_layer.use_pass_normal if view_layer is not None else None
    setattr(exporter, attr, value)
    if view_layer is not None and view_layer.use_pass_normal != normal:
        view_layer.use_pass_normal = normal


def _plugin_set(node, plugin, attr, value):
    """Set a V-Ray plugin parameter on the node's property group, and on its input socket if it has one
    (the exporter reads the socket value for some parameter types)."""
    group = getattr(node, plugin)
    if group.bl_rna.properties[attr].type == "ENUM":
        value = str(value)
    setattr(group, attr, value)
    sock = next((s for s in node.inputs if getattr(s, "vray_attr", None) == attr), None)
    if sock is not None and hasattr(sock, "value"):
        try:
            sock.value = value
        except (TypeError, ValueError, AttributeError):
            pass


def _original(world):
    """The artist's world that `world` is Render Setup's V-Ray copy of, else None."""
    return world.get(ORIGINAL_KEY) if world.get(OWNED_KEY) else None


def _sweep_copies():
    """Delete every V-Ray world copy no scene uses (the artist assigned another world, or Remove just put the
    original back). Returns notes.

    A copy's ID pointer may be its original's last user; that original then gets a fake user, so it is still
    saved with the file.
    """
    used = {s.world for s in bpy.data.scenes}
    notes = []
    for copy in [w for w in bpy.data.worlds if w not in used and w.library is None and _original(w) is not None]:
        original = _original(copy)
        if original.users <= 1:             # only the copy's pointer
            original.use_fake_user = True
            notes.append(f"World '{original.name}' is not used by any scene now; it is kept in the file "
                         f"(fake user).")
        bpy.data.worlds.remove(copy)
    return notes


def _world_tree(scene):
    """The scene world's V-Ray node tree. Returns (tree, notes).

    Apply has already made sure there is a world. A V-Ray world only gets `RS` nodes. V-Ray's addWorldNodeTree
    deletes a world's non-V-Ray nodes, so it never runs on the artist's world: a non-V-Ray world is copied to
    `RS_World`, which gets the V-Ray tree and is assigned (`restore` puts the original back). Copies left
    behind (the artist assigned another world after an earlier Apply) are deleted first. A world Render Setup
    made (no world before Apply) gets the tree directly.
    """
    from vray_blender.nodes import tree_defaults

    world = scene.world
    notes = _sweep_copies()
    if not world.vray.is_vray_class:
        if not world.get(OWNED_KEY):
            copy = world.copy()
            copy.name = WORLD_NAME
            copy[OWNED_KEY] = True
            copy[ORIGINAL_KEY] = world
            scene.world = copy
            notes.append(f"World '{world.name}' is not a V-Ray world: V-Ray renders the copy {copy.name}, without "
                         f"that world's nodes; edits to the copy are lost on Remove")
            world = copy
        tree_defaults.addWorldNodeTree(world)
    return world.node_tree, notes


def _new_node(tree, bl_idname, name):
    """A node this add-on owns: `clear` deletes nodes by the `RS ` name prefix."""
    node = tree.nodes.new(bl_idname)
    node.name = node.label = NODE_PREFIX + name
    return node


def _channels_container(tree):
    """The VRayNodeRenderChannels node linked into the world output's Channels input. A V-Ray world without
    one (or without a world output) gets `RS channels` (`RS world output`), which `clear` deletes again."""
    out = next((n for n in tree.nodes if n.bl_idname == "VRayNodeWorldOutput"), None) \
        or _new_node(tree, "VRayNodeWorldOutput", "world output")
    sock = out.inputs["Channels"]
    if sock.is_linked and sock.links[0].from_node.bl_idname == "VRayNodeRenderChannels":
        return sock.links[0].from_node
    container = _new_node(tree, "VRayNodeRenderChannels", "channels")
    container.location = (out.location.x - 200, out.location.y - 150)
    tree.links.new(container.outputs["Channels"], sock)
    return container


def _free_channel_input(container):
    from vray_blender.nodes.sockets import addInput, moveExtendSocketToBottom

    sock = next((s for s in container.inputs if s.bl_idname == "VRaySocketRenderChannel" and not s.is_linked), None)
    if sock is None:
        count = sum(1 for s in container.inputs if s.bl_idname == "VRaySocketRenderChannel")
        sock = addInput(container, "VRaySocketRenderChannel", f"Channel {count + 1}")
        moveExtendSocketToBottom(container)
    return sock


def _add_channel(tree, container, pass_id, crypto_depth, row):
    vp = passes.VRAY[pass_id]
    channel = _new_node(tree, vp.node, pass_id + CHANNEL_SUFFIX)
    channel.location = (container.location.x - 450, container.location.y - 120 * row)
    nodes = [channel]
    _plugin_set(channel, channel.vray_plugin, "name", passes.VRAY_CHANNEL_PREFIX + pass_id)
    if pass_id in passes.CRYPTO:
        _plugin_set(channel, channel.vray_plugin, "num_level", passes.vray_crypto_levels(crypto_depth))

    if vp.source:
        source = _new_node(tree, vp.source, f"{pass_id} source")
        source.location = (channel.location.x - 300, channel.location.y)
        nodes.append(source)
        # TexSampler outputs are hidden and disabled until used; match by vray_attr, else by name.
        out = next((s for s in source.outputs if getattr(s, "vray_attr", None) == vp.source_output), None) \
            or source.outputs[vp.source_output]
        out.enabled = True
        out.hide = False
        texmap = next(s for s in channel.inputs if getattr(s, "vray_attr", None) == "texmap")
        tree.links.new(out, texmap)

    for key, value in vp.settings.items():
        plugin, attr = key.split(".")
        node = next(n for n in nodes if n.vray_plugin == plugin)
        _plugin_set(node, plugin, attr, value)

    channel_out = next(s for s in channel.outputs if s.bl_idname == "VRaySocketRenderChannelOutput")
    tree.links.new(channel_out, _free_channel_input(container))


def _sockets(pass_id, crypto_depth):
    if pass_id in passes.CRYPTO:
        return list(passes.vray_crypto_sockets(pass_id, crypto_depth))
    return [passes.VRAY_CHANNEL_PREFIX + pass_id]


def enable_passes(scene, layers, crypto_depth, record):
    """Create one `RS` channel per pass id used by any layer in `layers` ({view layer: [pass ids]}).

    Returns ({view layer: {pass id: [socket names]}}, notes). Apply creates the Render Layers nodes after this,
    which registers the V-Ray sockets (forceCompositorRefresh() is not used: it flips `use_pass_normal`, A3).
    """
    from vray_blender.nodes import utils as NodesUtils

    exporter = scene.vray.Exporter
    for attr, value in EXPORTER.items():
        record((SAVED_KEY, "exporter", attr), getattr(exporter, attr))
        _set_exporter(exporter, attr, value)
    tree, notes = _world_tree(scene)
    union = list(dict.fromkeys(p for ids in layers.values() for p in ids))
    with NodesUtils.DisableAutoConnect():
        container = _channels_container(tree)
        for row, pass_id in enumerate(union):
            _add_channel(tree, container, pass_id, crypto_depth, row)
    for name in layers:
        scene.view_layers[name].update_render_passes()
    result = {name: {p: _sockets(p, crypto_depth) for p in ids} for name, ids in layers.items()}
    if passes.MOTION in union and exporter.device_type == "GPU":
        # lib/common_settings.py: without motion blur, V-Ray for Blender exports motion only on the CPU.
        notes.append("V-Ray GPU writes motion vectors only while motion blur is on; on the CPU they need no blur")
    return result, notes + _not_in_blender(scene.world) + [SAVE_REOPEN_NOTE]


def _not_in_blender(world):
    """Notes on the artist's own render elements that cannot be written as custom passes (Decision 19): the ones
    V-Ray for Blender does not hand to Blender (Extra Tex Float, Material Select, ...), and Cryptomatte."""
    from vray_blender.engine import render_elements as elements

    hidden, notes = [], []
    for _sock, node in elements.iterChannelLinks(world):
        if node.name.startswith(NODE_PREFIX):
            continue
        label = elements.NODE_LABEL_TO_PASS_NAME.get(node.bl_label, node.bl_label)
        if node.bl_idname == passes.VRAY["crypto_object"].node:
            group = node.RenderChannelCryptomatte
            ticks = str(group.id_type) in ("0", "1")        # by object, by material: what the ticks write
            notes.append(f"Your own Cryptomatte '{group.name or node.name}' is not written: " + (
                "use the Cryptomatte ticks" if ticks else "only Cryptomatte by object and by material can be"))
        elif node.bl_idname not in elements._SPECIAL_CHANNEL_IDNAMES and label not in elements.RE:
            hidden.append(node.bl_label)
    if hidden:
        notes.append(f"V-Ray does not pass these render elements to Blender, so they are not written: "
                     f"{', '.join(dict.fromkeys(hidden))}")
    return list(dict.fromkeys(notes))       # V-Ray can list an element twice


def set_deep(scene, out, record):
    """Make V-Ray write its own deep EXR per render layer and frame to `out` ((directory, file name) with V-Ray's
    placeholders, `paths.vray_deep_output`), beside the files the compositor writes (Decision 17). Returns notes.

    Called after `enable_passes`, which switched V-Ray's file saving off and recorded the artist's value; the
    output settings' originals are recorded here, with the quality settings, so every Apply and Remove puts them
    back first. Format '5' is OpenEXR (lib/path_utils.py, PathExpander._EXTENSIONS)."""
    directory, file_name = out
    _output = "vray.SettingsOutput."
    set_paths(scene, {_output + "img_dir": directory, _output + "img_file": file_name, _output + "img_format": "5",
                      _output + "img_deepFile": True, _output + "relements_separateFiles": False}, record)
    _set_exporter(scene.vray.Exporter, "auto_save_render", True)
    return ["Deep: V-Ray writes the deep files itself, without overscan's display window"]


def clear(scene):
    """Remove the `RS` nodes and the container inputs the `RS` channels used. Does not import vray_blender and
    does not rely on node or socket types, which are undefined while V-Ray is not enabled."""
    tree = scene.world.node_tree if scene.world is not None else None
    if tree is None or scene.world.library is not None:
        return
    ours = {n for n in tree.nodes if n.name.startswith(NODE_PREFIX)}
    used = [(lk.to_node, lk.to_socket) for lk in tree.links
            if lk.from_node in ours and lk.from_node.name.endswith(CHANNEL_SUFFIX) and lk.to_node not in ours]
    for container, sock in used:
        container.inputs.remove(sock)
    for container in {c for c, _sock in used if c.bl_idname == "VRayNodeRenderChannels"}:
        channels = [s for s in container.inputs if s.bl_idname == "VRaySocketRenderChannel"]
        for count, sock in enumerate(channels, start=1):
            sock.name = f"Channel {count}"
    for node in ours:
        tree.nodes.remove(node)


def restore(scene, saved):
    """Put back the artist's world and what `enable_passes` recorded (popped from `saved`). Returns notes.

    The world needs no V-Ray and no record: if the scene still renders with a V-Ray copy, the copy's original
    is reassigned; a world the artist assigned meanwhile stays. Copies no scene uses are then deleted. The
    exporter settings need the V-Ray add-on; while it is disabled they stay in `saved` for a later Remove.
    """
    if scene.world is not None and _original(scene.world) is not None:
        scene.world = _original(scene.world)
    notes = _sweep_copies()
    mine = saved.get(SAVED_KEY)
    exporter = getattr(getattr(scene, "vray", None), "Exporter", None)
    if mine and exporter is not None:
        for attr, value in mine.pop("exporter", {}).items():
            _set_exporter(exporter, attr, value)
    if mine is not None and not mine:
        del saved[SAVED_KEY]
    return notes


def check(scene):
    """Scene problems for a V-Ray render (CUJ 3). Empty if V-Ray is not enabled."""
    if not available():
        return []
    issues = []
    lights = sorted(o.name for o in scene.objects if o.type == "LIGHT" and o.data.vray.light_type == "BLENDER")
    if lights:
        issues.append(Issue("converted", "Blender lights (V-Ray converts them)", tuple(lights)))
    mats = sorted({s.material.name for o in scene.objects for s in o.material_slots
                   if s.material is not None and not s.material.vray.is_vray_class})
    if mats:
        issues.append(Issue("converted", "Non-V-Ray materials (V-Ray converts them)", tuple(mats)))
    if scene.world is not None and not scene.world.vray.is_vray_class:
        issues.append(Issue("converted", f"World '{scene.world.name}' is not a V-Ray world (rendered with a "
                                         f"V-Ray copy)", (scene.world.name,)))
    return issues


def set_quality(scene, settings, record):
    """Set the quality settings ({setting: value}, Decision 15); each original is recorded first. Returns notes:
    a setting without a confirmed property path is not applied; on the GPU, V-Ray takes the max subdivs from
    its own Samples limit when it exports (plugins/settings/SettingsImageSampler.py, exportCustom)."""
    notes = set_level(scene, LABEL, QUALITY, settings, record)
    if "max_subdivs" in settings and scene.vray.Exporter.device_type == "GPU":
        notes.append("V-Ray GPU uses its Samples limit, not the quality level's max subdivs")
    return notes


# --- render time ---------------------------------------------------------------------------------------------

_previous_force = None      # VRayRendererProd.forceAnimationMode before prepare_render, as a 1-tuple
_argv_stripped = False      # sys.argv is stripped once per process


def prepare_render(scene, argv=None):
    """Make V-Ray render one frame per Blender render call, so the compositor writes every frame (A3).

    Called by the `render_init` handler; `finish_render` undoes it. Acts only for a normal V-Ray render
    (`VRayRendererProd.renderMode == ProdRenderMode.RENDER`), never for a .vrscene export, Cloud submit or proxy
    export. V-Ray's "Render Animation" menu item and a headless `-a` both switch V-Ray to its ANIMATION mode,
    which renders every frame inside one Blender render call (one compositor run, one frame of files):
    *   `VRayRendererProd.forceAnimationMode` (read when the render job starts) is set to FRAME, and the scene's
        `Exporter.animation_mode` (owned by Apply) to FRAME.
    *   In background mode `-a` / `--render-anim` are removed from `argv` (default sys.argv; Blender itself parsed
        its own copy at startup). V-Ray's command-line parser runs in `RenderEngine.update()`, after this
        handler and before every frame, and would set ANIMATION mode again from `-a`; it then skips every frame
        after the first. It removes `--` and reads the whole list (lib/command_line.py:57-60), so the flags
        are removed after `--` too. sys.argv is stripped once per process.
    Returns True if it changed anything.
    """
    global _previous_force, _argv_stripped
    from vray_blender.engine.renderer_prod import VRayRendererProd
    from vray_blender.lib.defs import ProdRenderMode

    if VRayRendererProd.renderMode != ProdRenderMode.RENDER:
        return False
    if _previous_force is None:
        _previous_force = (VRayRendererProd.forceAnimationMode,)
    VRayRendererProd.forceAnimationMode = "FRAME"
    scene.vray.Exporter.animation_mode = "FRAME"
    if bpy.app.background and (argv is not None or not _argv_stripped):
        target = sys.argv if argv is None else argv
        target[:] = [a for a in target if a not in ANIM_ARGS]
        _argv_stripped = _argv_stripped or argv is None
    return True


def finish_render():
    """Put back `forceAnimationMode` after the render job (`render_complete` / `render_cancel` handlers)."""
    global _previous_force
    if _previous_force is None:
        return
    from vray_blender.engine.renderer_prod import VRayRendererProd

    VRayRendererProd.forceAnimationMode = _previous_force[0]
    _previous_force = None
