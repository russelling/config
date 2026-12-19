"""Apply, re-apply and remove a render setup on a scene (needs bpy). Design: docs/designs/render-setup.md.

All Render Setup state lives behind the accessors in the first section, which keep it in `scene.render_setup`
(`props.RenderSetupState`), so the add-on (or at least `props.register()`) must be registered.
"""
import json
import os
import traceback
from dataclasses import dataclass, field
from pathlib import Path

import bpy

from . import config, custom, engines, paths, plan as plan_mod, presets
from .engines import NODE_PREFIX
from .passes import ALWAYS, CRYPTO, CRYPTO_PREFIX, MOTION, crypto_sockets

ENV_DATA_DIR = "RENDER_SETUP_DATA"
DATA_FOLDER = "render_setup_data"
POINTER_FILE = "render_setup.json"         # inside the add-on folder: {"data_dir": "<folder>"}
DEFAULT_QUALITY = "Final"
RL_SUFFIX = " RL"                          # `RS <view layer> RL`: the Render Layers node of a render layer
FILE_KINDS = ("beauty", "utility")         # `RS <view layer> <kind>`: its File Output nodes
ALWAYS_SOCKETS = dict(ALWAYS.values())     # rgba -> Image, alpha -> Alpha: not engine passes
ITEM_TYPES = {"RGBA": "RGBA", "VECTOR": "VECTOR", "VALUE": "FLOAT"}


class ApplyError(Exception):
    """Apply or Remove cannot proceed; the message is shown to the artist."""


@dataclass
class Report:
    rendered: list = field(default_factory=list)    # render layers Apply built outputs for, in plan order
    notes: list = field(default_factory=list)       # lines for the artist from the engine


# --- state accessors: scene.render_setup (props.RenderSetupState), registered by the add-on -------------------

def state_get(scene, key, default=None):
    return getattr(scene.render_setup, key, default)


def state_set(scene, key, value):
    setattr(scene.render_setup, key, value)


def get_engine(scene):
    return str(state_get(scene, "engine", ""))


def set_engine(scene, engine_id):
    state_set(scene, "engine", engine_id)


def get_layers(scene):
    """The render layers: the names of the view layers with `use` on, in scene order (Decision 6)."""
    return [vl.name for vl in scene.view_layers if vl.use]


def get_utility(scene):
    """The ticked utility pass ids, or None when nothing is stored (then the facility's list applies)."""
    text = str(state_get(scene, "utility", ""))
    return json.loads(text) if text else None


def set_utility(scene, ids):
    state_set(scene, "utility", json.dumps(list(ids)))


def get_quality(scene):
    return str(state_get(scene, "quality", "")) or DEFAULT_QUALITY


def set_quality(scene, name):
    if name not in config.QUALITY_NAMES:
        raise ValueError(f"unknown quality '{name}'")
    state_set(scene, "quality", name)


def get_resolution(scene):
    """The resolution choice, a key of `config.RESOLUTIONS`; quality never changes it (Decision 21)."""
    return str(state_get(scene, "resolution", "Full"))


def get_output_dir(scene):
    """The output folder the artist set by hand (a Blender path), or "" when it is guessed (Decision 5)."""
    return str(state_get(scene, "output_dir", ""))


def set_output_dir(scene, folder):
    state_set(scene, "output_dir", folder or "")


def output_root(scene):
    """Where this scene's render layer folders go (paths.OutputRoot). Raises PathError."""
    return paths.output_root(bpy.data.filepath, get_output_dir(scene))


def load_preset(scene, preset):
    """Load `preset` into the scene (Decision 8): its engine; `use` on for the view layers it names and off for
    every other; its utility ticks and, if it has one, its quality. Returns (the names the scene lacks, the
    view layers it switched off), in preset and scene order."""
    set_engine(scene, preset.engine)
    on, missing = presets.match(preset, [vl.name for vl in scene.view_layers])
    switched_off = [vl.name for vl in scene.view_layers if vl.use and vl.name not in on]
    for vl in scene.view_layers:
        vl.use = vl.name in on
    set_utility(scene, preset.utility)
    if preset.quality:
        set_quality(scene, preset.quality)
    return missing, switched_off


def get_deep(scene):
    """The Deep tick (V-Ray only; other engines ignore it)."""
    return bool(state_get(scene, "deep", False))


def get_outputs_on(scene):
    return bool(state_get(scene, "outputs_on", True))


def get_saved(scene):
    text = state_get(scene, "saved", "")
    return json.loads(text) if text else {}


def set_saved(scene, saved):
    state_set(scene, "saved", json.dumps(saved) if saved else "")


def get_applied(scene):
    """(engine, shot, task) recorded by the last Apply; empty strings if none."""
    return tuple(str(state_get(scene, k, "")) for k in ("applied_engine", "applied_shot", "applied_task"))


def set_applied(scene, engine, shot, task):
    for key, value in (("applied_engine", engine), ("applied_shot", shot), ("applied_task", task)):
        state_set(scene, key, value)


def get_render_errors(scene):
    """What went wrong in the render handlers of the last render job (one line each); empty if nothing."""
    return str(state_get(scene, "render_errors", ""))


def set_render_errors(scene, text):
    state_set(scene, "render_errors", text)


# --- data folder and scene checks ----------------------------------------------------------------------------

def data_dir():
    """The data folder, from the first of these that is set: the `RENDER_SETUP_DATA` environment variable, the
    add-on preference `data_dir`, the file `render_setup.json` inside the add-on's folder (`{"data_dir": "..."}`,
    a relative path counts from that file), a `render_setup_data` folder beside the add-on's folder."""
    value = os.environ.get(ENV_DATA_DIR, "")
    if not value:
        addon = bpy.context.preferences.addons.get(__package__)
        value = bpy.path.abspath(getattr(addon.preferences, "data_dir", "")) if addon else ""
    if value:
        return Path(value)
    addon_dir = Path(__file__).resolve().parent
    beside = addon_dir.parent
    pointer = addon_dir / POINTER_FILE
    if pointer.is_file():
        try:
            value = json.loads(pointer.read_text(encoding="utf-8"))["data_dir"]
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ApplyError(f"{pointer}: expected {{\"data_dir\": \"<folder>\"}} ({error})") from error
        return (addon_dir / value).resolve()
    if (beside / DATA_FOLDER).is_dir():
        return beside / DATA_FOLDER
    raise ApplyError(f"Set the Render Setup data folder in Preferences, or in '{POINTER_FILE}' in the add-on's folder")


def _refuse_if_linked(scene, worlds, edits_tree=True):
    """Refuse if a world about to be edited, or (if `edits_tree`) the compositor tree, is linked."""
    for world in worlds:
        if world is not None and world.library is not None:
            raise ApplyError(f"The world '{world.name}' is linked from a library and cannot be edited.")
    group = scene.compositing_node_group
    if edits_tree and group is not None and group.library is not None:
        raise ApplyError(f"The compositor node group '{group.name}' is linked from a library and cannot be edited.")


def _refuse_if_rendering(scene):
    """Refuse while a render job has the scene widened for overscan: Apply would record the widened values.
    A record left by a job that never ended is restored first, for the same reason."""
    from . import overscan_apply
    if not state_get(scene, "overscan_saved", ""):
        return
    if overscan_apply.render_running():
        raise ApplyError("A render is running: try again when it has finished")
    overscan_apply.end(scene)


def _engine(engine_id):
    try:
        return engines.get(engine_id)
    except engines.EngineError as e:
        raise ApplyError(str(e)) from e


def _engine_modules():
    for engine_id in engines.ids():
        try:
            yield engines.get(engine_id)
        except engines.EngineError:
            continue


def _restore_engines(scene, saved, skip=None):
    """Every engine but `skip` restores what it recorded; each pops from `saved` what it put back.
    Returns the engines' notes."""
    notes = []
    for module in _engine_modules():
        if module.ID != skip:
            notes += module.restore(scene, saved)
    return notes


# --- recording and restoring overridden settings -------------------------------------------------------------

def _recorder(scene):
    """record(path, value): store an original value under the key path in `saved`, the first time only."""
    def record(path, value):
        saved = get_saved(scene)
        node = saved
        for key in path[:-1]:
            node = node.setdefault(key, {})
        node.setdefault(path[-1], value)
        set_saved(scene, saved)
    return record


def _record_scene_settings(scene, record):
    r = scene.render
    img = r.image_settings
    for key, value in (("engine", r.engine), ("use_compositing", r.use_compositing),
                       ("use_single_layer", r.use_single_layer), ("filepath", r.filepath),
                       ("media_type", img.media_type), ("file_format", img.file_format),
                       ("color_mode", img.color_mode),
                       ("color_depth", img.color_depth)):
        record((key,), value)


def _set_file_format(img, file_format, media_type=None):
    """Set an image format. Blender offers only the formats of the current media type (a scene set to multilayer
    EXR accepts nothing else), so the media type is set first: `media_type`, or, when it is not known (a record
    from before it was kept), the first one that has the format."""
    known = [i.identifier for i in img.bl_rna.properties["media_type"].enum_items]
    for candidate in ([media_type] if media_type in known else [img.media_type] + known):
        try:
            img.media_type = candidate
            img.file_format = file_format
            return
        except TypeError:
            continue
    raise TypeError(f"image format '{file_format}' is not available")


def _ensure_world(scene, record):
    """Every engine needs a world: if the scene has none, make and assign `RS_World` (recorded)."""
    if scene.world is None:
        world = bpy.data.worlds.new(engines.WORLD_NAME)
        world[engines.OWNED_KEY] = True
        record(("created_world",), world.name)
        scene.world = world


def _restore_scene_settings(scene, saved):
    """Put back the scene settings Apply recorded, popping each from `saved`. An engine that is not registered
    (V-Ray's while its add-on is disabled) stays in `saved` for a later Remove. Returns notes."""
    r = scene.render
    notes = []
    if "engine" in saved:
        try:
            r.engine = saved["engine"]
            del saved["engine"]
        except TypeError:
            notes.append(f"The render engine is still {r.engine}: the original engine {saved['engine']} is not "
                         f"available (its add-on is disabled). Remove again once it is enabled.")
    for key in ("use_compositing", "use_single_layer", "filepath"):
        if key in saved:
            setattr(r, key, saved.pop(key))
    if "file_format" in saved:
        _set_file_format(r.image_settings, saved.pop("file_format"), saved.pop("media_type", None))
    for key in ("color_mode", "color_depth"):     # after the format, which limits them
        if key in saved:
            setattr(r.image_settings, key, saved.pop(key))
    name = saved.pop("created_world", None)
    created = bpy.data.worlds.get(name) if name else None
    if created is not None:
        if scene.world == created:
            scene.world = None
        bpy.data.worlds.remove(created)
    return notes


def _restore_quality(scene, saved):
    """Put back the quality originals in `saved["quality"]` and drop them; a path that does not resolve (a V-Ray
    setting while V-Ray is disabled) stays for a later Remove."""
    quality = saved.get("quality", {})
    for path in list(quality):
        target = engines.path_target(scene, path)
        if target is not None:
            setattr(*target, quality.pop(path))
    if not quality:
        saved.pop("quality", None)


# --- compositor ----------------------------------------------------------------------------------------------

def _delete_rs_nodes(scene):
    group = scene.compositing_node_group
    if group is not None:
        for node in [n for n in group.nodes if n.name.startswith(NODE_PREFIX)]:
            group.nodes.remove(node)
    return group


def _item_sockets(pass_id, engine_sockets, layer_name, crypto_depth):
    """(item name, Render Layers socket) pairs for one pass id.

    Item name = pass id, except Cryptomatte: `CryptoObject00`, ... for both engines, mapped to the engine's
    sockets in rank order (Decisions 3 and 14).
    """
    sockets = ([ALWAYS_SOCKETS[pass_id]] if pass_id in ALWAYS_SOCKETS else engine_sockets[layer_name][pass_id])
    if pass_id in CRYPTO:
        names = crypto_sockets(CRYPTO_PREFIX[pass_id], crypto_depth)
        if len(names) != len(sockets):
            raise ApplyError(f"Pass '{pass_id}' reports sockets {sockets}; expected {len(names)} for depth "
                             f"{crypto_depth}.")
        return list(zip(names, sockets))
    if len(sockets) != 1:
        raise ApplyError(f"Pass '{pass_id}' reports {len(sockets)} sockets {sockets}; expected exactly one.")
    return [(pass_id, sockets[0])]


def _add_file_output(tree, rl, layer_name, kind, row, out, muted):
    node = tree.nodes.new("CompositorNodeOutputFile")
    node.name = node.label = f"{NODE_PREFIX}{layer_name} {kind}"
    node.location = (rl.location.x, -400 * row)
    node.directory, node.file_name = out
    fmt = node.format
    fmt.file_format = "OPEN_EXR_MULTILAYER"
    fmt.color_mode = "RGBA"
    fmt.color_depth = "32" if kind == "utility" else "16"
    fmt.exr_codec = "ZIPS"
    node.mute = muted
    return node


def _cycles_motion(tree, rl, layer_name, vector):
    """Cycles' Vector socket (X, Y to the previous frame; Z, W from the next) as the facility's motion vector:
    (-Z, -W, 0), the pixels moved to the next frame (`passes.MOTION`). Vector nodes drop W; Separate Color
    keeps all four values. Returns the output socket to write."""
    def new(bl_idname, name, column):
        n = tree.nodes.new(bl_idname)
        n.name = n.label = f"{NODE_PREFIX}{layer_name} motion {name}"
        n.location = (rl.location.x + 150 * column, rl.location.y - 300)
        n.hide = True
        return n
    split = new("CompositorNodeSeparateColor", "split", 0)
    join = new("ShaderNodeCombineXYZ", "join", 1)
    flip = new("ShaderNodeVectorMath", "flip", 2)
    flip.operation = "SCALE"
    flip.inputs["Scale"].default_value = -1.0
    tree.links.new(vector, split.inputs[0])
    tree.links.new(split.outputs["Blue"], join.inputs["X"])
    tree.links.new(split.outputs["Alpha"], join.inputs["Y"])
    tree.links.new(join.outputs[0], flip.inputs[0])
    return flip.outputs["Vector"]


def _link_items(tree, node, rl, layer_name, pass_ids, engine_sockets, crypto_depth, engine):
    for pass_id in pass_ids:
        for item_name, sock in _item_sockets(pass_id, engine_sockets, layer_name, crypto_depth):
            out_sock = rl.outputs.get(sock)
            if out_sock is None or not out_sock.enabled:
                raise ApplyError(f"Render layer {layer_name} has no '{sock}' socket (pass '{pass_id}'); "
                                 f"the engine did not register it.")
            if out_sock.type not in ITEM_TYPES:
                raise ApplyError(f"Socket '{sock}' has unsupported type {out_sock.type}.")
            item = node.file_output_items.new(ITEM_TYPES[out_sock.type], item_name)
            if pass_id == MOTION and engine == "CYCLES":
                out_sock = _cycles_motion(tree, rl, layer_name, out_sock)
            tree.links.new(out_sock, node.inputs[item.name])


def _link_custom(tree, rl, lp, node, row, muted, engine):
    """Write the artist's own passes too (Decision 19), into the utility file: 32-bit, so a data pass keeps its
    values. `node` is its File Output, or None if no utility layer is ticked; one is then made. Returns the names
    written."""
    # Names, not sockets: adding items and links can rebuild the node's outputs, which leaves a held socket dangling.
    found = [(s.name, ITEM_TYPES[s.type]) for s in custom.sockets(rl, engine) if s.type in ITEM_TYPES]
    if not found:
        return []
    if node is None:
        node = _add_file_output(tree, rl, lp.view_layer, "utility", row, lp.custom_out, muted)
        _link_items(tree, node, rl, lp.view_layer, (ALWAYS["utility"][0],), {}, 0, engine)
    for sock_name, kind in found:
        item = node.file_output_items.new(kind, custom.item_name(sock_name, [i.name for i in node.file_output_items]))
        if sock_name == "Vector" and engine == "CYCLES":
            item.vector_socket_dimensions = 4       # Cycles' own Vector pass has four values
        tree.links.new(rl.outputs[sock_name], node.inputs[item.name])
    return [name for name, _kind in found]


def _build_compositor(scene, plan, engine_sockets, record):
    """Make the Render Layers and File Output nodes. Returns the names of the custom passes written."""
    tree = _delete_rs_nodes(scene)
    if tree is None:
        record(("compositor",), None)       # Apply made the tree: Remove deletes it again
        tree = bpy.data.node_groups.new("Compositor", "CompositorNodeTree")
        scene.compositing_node_group = tree
    muted = not get_outputs_on(scene)
    written = []
    for index, lp in enumerate(plan.layers):
        rl = tree.nodes.new("CompositorNodeRLayers")
        rl.name = rl.label = f"{NODE_PREFIX}{lp.view_layer}{RL_SUFFIX}"
        rl.scene, rl.layer = scene, lp.view_layer
        rl.location = (600 * index, 0)
        row, node = 1, None
        for kind, ids, out in (("beauty", lp.beauty_passes, lp.beauty_out),
                               ("utility", lp.utility_passes, lp.utility_out)):
            if out is not None:
                node = _add_file_output(tree, rl, lp.view_layer, kind, row, out, muted)
                _link_items(tree, node, rl, lp.view_layer, ids, engine_sockets, plan.crypto_depth, plan.engine)
                row += 1
        written += _link_custom(tree, rl, lp, node if lp.utility_out else None, row, muted, plan.engine)
    return list(dict.fromkeys(written))


# --- public entry points -------------------------------------------------------------------------------------

def _engine_pass_ids(lp):
    return [p for p in lp.beauty_passes + lp.utility_passes if p not in ALWAYS_SOCKETS]


def apply(scene, plan):
    """Build `plan` on `scene`, replacing what a previous Apply made. Raises ApplyError.

    If building fails, Remove runs, so the scene is back to how it was before the first Apply.
    """
    _refuse_if_rendering(scene)
    _refuse_if_linked(scene, [scene.world])
    engine = _engine(plan.engine)
    if not engine.available():
        raise ApplyError(f"The {engine.LABEL} add-on is not enabled, so nothing can be set up for it.")
    previous = get_applied(scene)[0]
    saved = get_saved(scene)
    restore_notes = []
    if previous:
        _engine(previous).clear(scene)
        _restore_quality(scene, saved)
    if previous and previous != plan.engine:     # e.g. V-Ray -> Cycles: V-Ray's world copy and settings go back
        restore_notes = _restore_engines(scene, saved, skip=plan.engine)
    set_saved(scene, saved)
    record = _recorder(scene)
    _record_scene_settings(scene, record)
    set_applied(scene, plan.engine, plan.shot, plan.task)

    try:
        notes = _build(scene, plan, engine, record)
    except Exception as e:
        try:
            remove(scene)
        except Exception:       # keep the original error; the failed Remove is printed
            print("Render Setup: Remove after a failed Apply failed too:")
            traceback.print_exc()
        if isinstance(e, (engines.EngineError, ValueError, TypeError)):
            raise ApplyError(f"{type(e).__name__}: {e}") from e
        raise
    return Report(rendered=[lp.view_layer for lp in plan.layers], notes=restore_notes + notes)


def _build(scene, plan, engine, record):
    """Apply's building steps, after the records are set up (`apply` runs Remove if one fails). Returns notes."""
    engine.set_engine(scene)
    notes = engine.set_quality(scene, plan.quality, record)
    _ensure_world(scene, record)
    sockets, pass_notes = engine.enable_passes(
        scene, {lp.view_layer: _engine_pass_ids(lp) for lp in plan.layers}, plan.crypto_depth, record)
    if plan.deep_out is not None:
        pass_notes = pass_notes + engine.set_deep(scene, plan.deep_out, record)
    written = _build_compositor(scene, plan, sockets, record)
    if written:
        pass_notes = pass_notes + [f"Your own passes are written to the _UTIL files too: {', '.join(written)}"]
    scene.render.use_compositing = True
    scene.render.use_single_layer = False
    scene.render.filepath = plan.preview
    _set_file_format(scene.render.image_settings, "JPEG", "IMAGE")
    return notes + pass_notes


def run(scene):
    """Load the config, find the output folder, build the plan from the scene's render layers, utility ticks and
    quality and resolution, and apply it. ConfigError, PathError and PlanError come before the scene is touched."""
    facility = config.load(data_dir() / "facility.json")
    root = output_root(scene)
    engine_id = get_engine(scene)
    if not engine_id:
        raise ApplyError("No engine chosen: pick a preset first.")
    plan = plan_mod.build(facility, engine_id, get_layers(scene), get_utility(scene), get_quality(scene), root,
                          get_deep(scene), get_resolution(scene))
    return apply(scene, plan)


def remove(scene):
    """Delete everything Apply owns and restore every recorded setting. Returns notes for the artist.

    View layers, their `use`, the utility ticks, the quality choice and the overscan settings are not touched.
    """
    _refuse_if_rendering(scene)
    saved = get_saved(scene)
    # Engines restore their own per-world values and skip library worlds; Apply only owns the world it created.
    edited = [bpy.data.worlds.get(saved["created_world"])] if saved.get("created_world") else []
    group = scene.compositing_node_group
    _refuse_if_linked(scene, edited, edits_tree=group is not None
                      and any(n.name.startswith(NODE_PREFIX) for n in group.nodes))
    applied = get_applied(scene)[0]
    if applied:
        _engine(applied).clear(scene)
    notes = _restore_engines(scene, saved)
    group = _delete_rs_nodes(scene)
    made_tree = "compositor" in saved
    saved.pop("compositor", None)
    if made_tree and group is not None and not group.nodes:
        scene.compositing_node_group = None
        bpy.data.node_groups.remove(group)
    notes += _restore_scene_settings(scene, saved)
    _restore_quality(scene, saved)
    set_saved(scene, saved)         # what could not be restored yet, for a later Remove
    set_applied(scene, "", "", "")
    return notes


# --- out of date (Decision 6) --------------------------------------------------------------------------------

def applied_layers(scene):
    """{name at Apply: current view layer name or None}, from each `RS <name> RL` node's `layer`, which follows
    a rename (A1). When its view layer is deleted, Blender points the node at the scene's first view layer, so
    None (deleted) when `layer` names no view layer, or names the first view layer while that one has a node of
    its own. A node pointed at the first view layer otherwise may be a rename or a deletion (see `stale`)."""
    group = scene.compositing_node_group
    found = {}
    for node in group.nodes if group is not None else ():
        if (node.bl_idname == "CompositorNodeRLayers" and node.name.startswith(NODE_PREFIX)
                and node.name.endswith(RL_SUFFIX)):
            found[node.name[len(NODE_PREFIX):-len(RL_SUFFIX)]] = node.layer
    first = scene.view_layers[0].name
    return {old: None if current not in scene.view_layers or (current == first != old and first in found)
            else current for old, current in found.items()}


def stale(scene):
    """Why the Render Setup on `scene` is out of date, one message each; [] when it is not, or there is none."""
    engine_id, shot, task = get_applied(scene)
    if not engine_id:
        return []
    messages = []
    try:
        now = paths.parse(bpy.data.filepath)
        if task and not get_output_dir(scene) and (now.shot, now.task) != (shot, task):     # a guessed folder
            messages.append(f"The file is now in shot {now.shot}, task {now.task}, but Render Setup was applied "
                            f"for shot {shot}, task {task}: apply again.")
    except paths.PathError:
        pass
    layers = applied_layers(scene)
    for old, current in layers.items():
        if current is None:
            messages.append(f"View layer '{old}' was deleted after Apply; its outputs are muted when rendering "
                            f"(they would write another view layer's picture): apply again.")
        elif current == scene.view_layers[0].name != old:
            messages.append(f"View layer '{old}' was renamed to '{current}' or deleted after Apply: apply again.")
        elif current != old:
            messages.append(f"View layer '{old}' was renamed to '{current}' after Apply; its files and nodes "
                            f"still use the old name: apply again.")
    for name in get_layers(scene):
        if name not in layers.values():
            messages.append(f"View layer '{name}' was switched on after Apply and has no outputs: apply again.")
    added = _added_passes(scene, engine_id)
    if added:
        messages.append(f"Passes added after Apply are not written ({', '.join(added)}): apply again.")
    return messages


def _added_passes(scene, engine_id):
    """Custom passes no Render Setup output is connected to: added since the last Apply (Decision 19)."""
    group = scene.compositing_node_group
    nodes = [n for n in group.nodes if n.bl_idname == "CompositorNodeRLayers" and n.name.startswith(NODE_PREFIX)
             and n.name.endswith(RL_SUFFIX)] if group else []
    return list(dict.fromkeys(s.name for n in nodes for s in custom.sockets(n, engine_id) if s.type in ITEM_TYPES))


# --- outputs -------------------------------------------------------------------------------------------------

def file_outputs(scene, kinds=FILE_KINDS):
    """The File Output nodes Apply made (`RS <view layer> <kind>`) of the given kinds."""
    group = scene.compositing_node_group
    return [n for n in group.nodes if n.bl_idname == "CompositorNodeOutputFile" and n.name.startswith(NODE_PREFIX)
            and n.name.rsplit(" ", 1)[-1] in kinds] if group is not None else []


def mute_deleted(scene):
    """Mute the File Outputs of render layers deleted after Apply: Blender points their Render Layers node at
    the scene's first view layer (A1), so they would write that layer's picture under the deleted name. Returns
    the deleted names. Apply rebuilds the nodes; called by the `render_init` handler."""
    gone = [old for old, current in applied_layers(scene).items() if current is None]
    for node in file_outputs(scene):
        if node.name[len(NODE_PREFIX):].rsplit(" ", 1)[0] in gone:
            node.mute = True
    return gone


def set_outputs(scene, on):
    """Unmute (`on`) or mute the File Output nodes Apply made, and remember the choice."""
    if get_outputs_on(scene) != bool(on):       # the property's update calls this function again
        state_set(scene, "outputs_on", bool(on))
    for node in file_outputs(scene):
        node.mute = not on
