"""The Render Setup dialog's layout, the preset menus and the Render menu entry (needs bpy; design *UI*).

`draw_setup` draws the whole dialog from the scene and from `CACHE`, which `refresh` fills when the dialog opens
(facility config, preset tree, which render layers already have frames on disk), so drawing reads no files
except one `exists()` for the Overwrite tick. Every edit in the dialog goes straight to the scene (Decision 8).
The layout follows the requester's mockup (design *UI*), within what Blender's widgets can draw.
"""
import os
import textwrap
from pathlib import Path

import bpy

from . import apply, config, engines, overscan, overscan_apply, paths, plan, presets

# Utility pass id -> (label, note under it), in the order the dialog lists them.
UTILITY_LABELS = {"crypto_object": ("Cryptomatte: object", "mattes by object name"),
                  "crypto_material": ("Cryptomatte: material", "mattes by material name"),
                  "p_world": ("Position: world", "world-space position"),
                  "p_object": ("Position: object", "object-space position"),
                  "depth": ("Depth", "distance from camera (Z)"),
                  "ao": ("Ambient occlusion", f"radius {engines.AO_DISTANCE:g} m"),
                  "motion": ("Motion vectors", "pixels moved to the next frame, for motion blur in comp")}
# Quality setting -> its text in the line beside Draft / Preview / Final.
SETTING_TEXT = {"samples": "{} samples", "noise_threshold": "noise {}", "max_subdivs": "max subdivs {}",
                "denoise": "{}"}
# File Output kind -> its heading in the list of passes.
FILE_TITLES = {"beauty": "Image file", "utility": "_UTIL file"}
PASSES_WIDTH = 560         # of the list of passes, in pixels; its notes wrap at NOTE_CHARS
NOTE_CHARS = 85
LOST_SHOWN = 8             # paths the farm cannot reach, listed in the Send to farm dialog
CLOSE_HINT = "Closing keeps the settings and sets the scene up"
DEFAULT, BY_HAND = "(default, from the file's location)", "(user override)"
# Filled by `refresh`; `switched_off`: the view layers the last loaded preset switched off.
CACHE = {"error": "", "facility": None, "tree": {}, "skipped": [], "frames": set(), "switched_off": []}


def engine_label(engine_id):
    try:
        return engines.get(engine_id).LABEL
    except engines.EngineError:
        return engine_id


def user_label(user):
    return f"{user} (you)" if user == presets.slug(presets.current_user()) else user


def _output_root(scene):
    """(OutputRoot, None), or (an OutputRoot holding only the file's stem, the PathError)."""
    try:
        return apply.output_root(scene), None
    except paths.PathError as e:
        stem = Path(bpy.data.filepath).stem or "untitled"
        return paths.OutputRoot("", "", "", stem, bool(apply.get_output_dir(scene))), e


def output_folder(scene):
    """The absolute output folder in use, ending in a separator; "" if there is none (a path error)."""
    root, error = _output_root(scene)
    return "" if error else os.path.normpath(bpy.path.abspath(root.folder)) + os.sep


def refresh(scene):
    """Fill CACHE: called when the dialog opens and after a preset is saved."""
    CACHE.update(error="", facility=None, tree={}, skipped=[], frames=set(), switched_off=[])
    try:
        data = apply.data_dir()
        CACHE["facility"] = config.load(data / "facility.json")
        CACHE["tree"], CACHE["skipped"] = presets.tree(data)
    except (apply.ApplyError, config.ConfigError) as e:
        CACHE["error"] = str(e)
        return
    root, error = _output_root(scene)
    if error is None:
        for vl in scene.view_layers:
            folder, _name = paths.layer_output(root, CACHE["facility"].file_name, vl.name, False)
            if paths.has_frames(bpy.path.abspath(paths.expand(folder, root.stem))):
                CACHE["frames"].add(vl.name)


def find_preset(engine, user, name):
    return next((p for p in CACHE["tree"].get(engine, {}).get(user, []) if p.name == name), None)


def quality_line(facility, engine, level):
    settings = facility.quality[engine][level]
    parts = [SETTING_TEXT[k].format(("denoise" if v else "no denoise") if isinstance(v, bool) else v)
             for k, v in settings.items()]
    return " · ".join(parts) if parts else "the artist's own settings"


def layer_problem(name):
    """Why a render layer's name cannot be used, as the dialog says it, or None."""
    try:
        paths.check_layer_name(name)
    except paths.PathError as e:
        reason = str(e).split(": ", 1)[-1]
        return "rename it in Blender: " + ("letters, digits, _ and - only" if reason.startswith("use only") else reason)
    return None


# --- the dialog ----------------------------------------------------------------------------------------------

def _muted(layout, text, icon="NONE"):
    sub = layout.row()
    sub.active = False
    sub.label(text=text, icon=icon)


def _alert(layout, text, icon="ERROR"):
    sub = layout.row()
    sub.alert = True
    sub.label(text=text, icon=icon)


def _note(layout, text, alert=False):
    """A line under a tick box, indented to the box's text."""
    row = layout.row()
    row.scale_y = 0.75
    row.separator(factor=3.2)
    row.alert = alert
    row.active = alert
    row.label(text=text)


def _plural(count, word):
    return f"{count} {word}" + ("" if count == 1 else "s")


def _heading(layout, text):
    layout.separator()
    layout.label(text=text.upper())


def _draw_title(layout):
    split = layout.split(factor=0.4)
    split.label(text="Render Setup")
    right = split.split(factor=0.75)
    row = right.row()
    row.alignment = "RIGHT"
    row.active = False
    row.label(text=CLOSE_HINT)
    right.template_popup_confirm("render.rs_close", text="Close", cancel_text="")


def _draw_preset(layout, scene, rs, engine):
    box = layout.box()
    split = box.split(factor=0.14)
    _muted(split, "Preset")
    row = split.split(factor=0.62)
    name = (f"{engine_label(engine)}  ›  {user_label(rs.preset_user)}  ›  {rs.preset_name}" if rs.preset_name
            else f"{engine_label(engine)}  ›  choose a preset")
    row.menu("RENDER_MT_rs_engines", text=name)
    right = row.row()
    right.alignment = "RIGHT"
    right.prop(rs, "show_save", toggle=True)
    if rs.show_save:
        row = box.row()
        row.prop(rs, "save_name", text="Name")
        if rs.save_name.strip() and presets.preset_path(apply.data_dir(), engine, presets.current_user(),
                                                        rs.save_name).exists():
            row.prop(rs, "overwrite")
        row.operator("render.rs_save_preset", text="Save")

    loaded = find_preset(engine, rs.preset_user, rs.preset_name)
    missing = presets.match(loaded, [vl.name for vl in scene.view_layers])[1] if loaded else []
    messages = []
    if CACHE["switched_off"]:
        messages.append((f"{rs.preset_name} switched off {', '.join(CACHE['switched_off'])}.", "INFO"))
    if missing:
        messages.append((f"{loaded.name} also names {', '.join(missing)}, which this scene does not have. Make or "
                         f"rename a view layer in Blender to match.", "INFO"))
    if CACHE["skipped"]:
        messages.append((f"{len(CACHE['skipped'])} old preset file(s) skipped: save them again", "INFO"))
    messages += [(m, "ERROR") for m in apply.stale(scene)]
    messages += [(f"Last render: {m}", "ERROR") for m in apply.get_render_errors(scene).splitlines() if m]
    if messages:
        box = layout.box()
        for text, icon in messages:
            box.label(text=text, icon=icon)


def _list_header(box, title, subtitle):
    col = box.column()
    col.label(text=title)
    _muted(col, subtitle)
    box.separator(type="LINE")


def _draw_render_layers(box, scene, facility, root, utility_on):
    _list_header(box, "Render layers", "View layers to render. Each writes its image and lighting passes.")
    col = box.column()
    for vl in scene.view_layers:
        col.prop(vl, "use", text=vl.name)
        if not vl.use:
            continue
        problem = layer_problem(vl.name)
        if problem:
            _note(col, problem, alert=True)
            continue
        for util in (False, True) if utility_on else (False,):
            name = paths.expand(paths.layer_output(root, facility.file_name, vl.name, util)[1], root.stem)
            _note(col, ("+ " if util else "") + name + ".exr")
        if vl.name in CACHE["frames"]:
            _note(col, "frames exist: rendering replaces them", alert=True)


def _draw_utility_layers(box, facility, engine, ticked):
    _list_header(box, "Utility layers", "Written for every render layer, in its _UTIL file.")
    col = box.column()
    offered = facility.passes[engine]["utility"]
    for pass_id, (label, note) in UTILITY_LABELS.items():
        if pass_id not in offered:
            sub = col.column()
            sub.enabled = False
            sub.label(text=label, icon="CHECKBOX_DEHLT")
            others = [e for e in facility.passes if pass_id in facility.passes[e]["utility"]]
            _note(sub, " / ".join(engine_label(e) for e in others) + " only")
            continue
        row = col.row()
        row.alignment = "LEFT"
        op = row.operator("render.rs_toggle_utility", text=label, emboss=False,
                          icon="CHECKBOX_HLT" if pass_id in ticked else "CHECKBOX_DEHLT")
        op.pass_id = pass_id
        _note(col, note)


def _draw_deep(box, rs):
    """The Deep tick, under the utility layers: V-Ray writes these files itself (Decision 17)."""
    col = box.column()
    col.separator()
    col.prop(rs, "deep", text="Deep")
    _note(col, "a deep EXR for every render layer, in its _DEEP folder")


def _draw_quality(layout, rs, facility, engine):
    row = layout.box().row()
    buttons = row.row(align=True)
    buttons.ui_units_x = 13
    buttons.prop(rs, "quality", expand=True)
    row.label(text=quality_line(facility, engine, rs.quality))


def _labelled(box, label):
    """A row with `label` in the first column; returns the rest of the row."""
    split = box.split(factor=0.14)
    _muted(split, label)
    return split.row()


def overscan_line(scene):
    """The last line of the resolution and overscan section (overscan design, Decision 7): what the job will render."""
    try:
        why = overscan_apply.reason(scene)
        W, H, W2, H2 = overscan_apply.preview(scene)
    except Exception as e:              # a draw error would take the rest of the dialog with it
        return f"No overscan: {type(e).__name__}: {e}"
    if why == "":
        return f"Renders {W2} × {H2}; the frame stays {W} × {H} (the EXR display window)"
    return f"No overscan: {f'renders {W} × {H}' if why == overscan_apply.OFF else why}"


def resolution_text(scene):
    """", half resolution" for the summaries, so a render below full size is not sent by mistake; "" at Full."""
    name = apply.get_resolution(scene)
    return "" if name == "Full" else f", {name.lower()} resolution"


def _draw_resolution(layout, scene, rs):
    """The resolution, then overscan: all sides, then each side with its own tick and value, and what the render will be."""
    box = layout.box()
    row = _labelled(box, "Resolution")
    choice = row.row()
    choice.ui_units_x = 6
    choice.prop(rs, "resolution", text="")
    _muted(row, "of the scene's size")
    row = _labelled(box, "Overscan")
    row.prop(rs, "overscan", text="")
    _muted(row, "of the frame, on all sides")
    col = _labelled(box, "Per side").column()
    for pair in (overscan.SIDES[:2], overscan.SIDES[2:]):
        split = col.split(factor=0.5)
        for side in pair:
            row = split.row()
            row.prop(rs, f"overscan_use_{side}", text=side.capitalize())
            value = row.row()
            value.active = getattr(rs, f"overscan_use_{side}")
            value.prop(rs, f"overscan_{side}", text="")
    box.label(text=overscan_line(scene))


def _folder_buttons(row, by_hand):
    buttons = row.row(align=True)
    buttons.alignment = "RIGHT"
    if by_hand:
        op = buttons.operator("wm.context_set_string", text="Use default location")
        op.data_path, op.value = "scene.render_setup.output_dir", ""
    buttons.operator("render.rs_output_folder", text="", icon="FILEBROWSER")


def _draw_output(layout, scene, root, error):
    """The file, the folder in use with the folder button, and how the folder was found (Decision 5)."""
    box = layout.box()
    if error is not None:
        _alert(box, str(error))
        if not root.by_hand:
            row = _labelled(box, "")
            row.label(text="or choose an output folder")
            _folder_buttons(row, False)
            return
    _labelled(box, "File").label(text=bpy.data.filepath)
    row = _labelled(box, "Renders to")
    row.label(text=output_folder(scene) or apply.get_output_dir(scene))
    _folder_buttons(row, root.by_hand)
    _muted(_labelled(box, ""), BY_HAND if root.by_hand else DEFAULT)


def vray_check_lines(issues):
    """The V-Ray check (CUJ 3): what V-Ray converts, and the world it does not render."""
    def count(issue):
        noun = issue.message.split(" (")[0].replace("Non-", "non-")
        return f"{len(issue.objects)} {noun[:-1] if len(issue.objects) == 1 else noun}"
    converted = [count(i) for i in issues if not i.message.startswith("World")]
    lines = [f"V-Ray check: {' and '.join(converted)}. V-Ray converts them, approximately."] if converted else []
    lines += [f"{'V-Ray check: w' if not lines else 'W'}orld {i.objects[0]} is not rendered: V-Ray renders a copy "
              f"named {engines.WORLD_NAME} without this world's nodes." for i in issues if i.message.startswith("World")]
    return lines


def _draw_vray_check(layout, scene):
    vray = engines.get("VRAY")
    if not vray.available():
        _alert(layout.box(), "V-Ray for Blender is not enabled: closing cannot set up V-Ray.")
        return
    issues = vray.check(scene)
    if issues:
        split = layout.box().split(factor=0.86)
        col = split.column()
        for index, line in enumerate(vray_check_lines(issues)):
            col.label(text=line, icon="ERROR" if index == 0 else "BLANK1")
        split.operator("render.rs_select", text="Select")


def _draw_render(layout, scene, rs, layers, ticked, path_ok):
    def fixed(units):
        sub = row.row()
        sub.ui_units_x = units
        return sub

    box = layout.box()
    split = box.split(factor=0.8)
    row = split.row()
    row.alignment = "LEFT"
    fixed(9.5).prop(rs, "render_mode", text="")
    if rs.render_mode == "FRAME":
        row.label(text="Frame")
        fixed(4.5).prop(scene, "frame_current", text="")
    else:
        row.label(text="Frames")
        fixed(4.5).prop(scene, "frame_start", text="")
        row.label(text="to")
        fixed(4.5).prop(scene, "frame_end", text="")
        count = scene.frame_end - scene.frame_start + 1
        _muted(row, f"{count} frames" if count > 0 else "end is before start")
    button = split.row()
    button.enabled = path_ok and bool(layers) and not any(layer_problem(n) for n in layers)
    buttons = button.column()
    op = buttons.operator("render.rs_render", text="Render", icon="RENDER_STILL", depress=button.enabled)
    op.mode, op.frame = rs.render_mode, scene.frame_current
    op = buttons.operator("render.rs_farm", text="Send to farm", icon="NETWORK_DRIVE")
    op.mode, op.frame = rs.render_mode, scene.frame_current
    split = box.split(factor=0.8)
    _muted(split, f"{_plural(len(layers), 'render layer')}, {_plural(len(ticked), 'utility layer')}"
                  f"{resolution_text(scene)}"
                  f"{', deep' if apply.get_deep(scene) and apply.get_engine(scene) == plan.DEEP_ENGINE else ''}"
                  f"{', overscan' if overscan_apply.reason(scene) == '' else ''}")
    button = split.row()
    button.enabled = path_ok and bool(layers) and not any(layer_problem(n) for n in layers)
    button.operator("render.rs_passes", text="Show passes", icon="PRESET")


def draw_farm_paths(layout, op, found):
    """Send to farm's path check (Decision 22). `found`: None (no shared folders in facility.json), False (the
    .blend is not on the shared drive), or (how many full paths can be made relative, the paths out of reach)."""
    if found is None:
        return
    if found is False:
        _alert(layout, "This file is not on the shared drive: the farm cannot open it.")
        return
    count, lost = found
    if count:
        layout.prop(op, "relative", text=f"Make {_plural(count, 'full path')} relative")
        _note(layout, "full paths are not found on the farm; the files are on the shared drive")
    if lost:
        _alert(layout, f"The farm cannot reach {_plural(len(lost), 'file')}: missing or purple in the render.")
        for path in lost[:LOST_SHOWN]:
            _note(layout, path if len(path) <= NOTE_CHARS else "…" + path[-NOTE_CHARS:], alert=True)
        if len(lost) > LOST_SHOWN:
            _note(layout, f"and {len(lost) - LOST_SHOWN} more", alert=True)
        _note(layout, "Copy them to the shared drive and relink them.")


def draw_passes(layout, groups, notes):
    """The list of passes (`pass_list.groups`), a box per set of render layers, then Apply's notes."""
    layout.label(text="Passes that will be written")
    for names, files in groups:
        box = layout.box()
        box.label(text=", ".join(names), icon="RENDERLAYERS")
        row = box.row()
        for kind, found in files.items():
            col = row.column()
            _muted(col, f"{FILE_TITLES[kind]}: {len(found)}")
            for name in found:
                col.label(text=name)
    for note in notes:
        for index, line in enumerate(textwrap.wrap(note, NOTE_CHARS)):
            layout.label(text=line, icon="BLANK1" if index else "INFO")


def draw_setup(layout, context):
    """The whole dialog, top to bottom (design *UI*, the requester's mockup)."""
    scene = context.scene
    rs = scene.render_setup
    engine = apply.get_engine(scene) or "CYCLES"
    col = layout.column()
    _draw_title(col)
    col.separator(type="LINE")
    facility = CACHE["facility"]
    if facility is None:
        _alert(col.box(), CACHE["error"] or "Render Setup is not loaded: close and open the dialog again.")
        return
    if engine not in facility.passes:
        _alert(col.box(), f"facility.json has no passes for engine {engine}.")
        return
    _draw_preset(col, scene, rs, engine)

    root, error = _output_root(scene)
    ticked = plan.utility_passes(facility, engine, apply.get_utility(scene))
    layers = apply.get_layers(scene)
    _heading(col, "Layers")
    split = col.split(factor=0.5)
    _draw_render_layers(split.box(), scene, facility, root, bool(ticked))
    utility_box = split.box()
    _draw_utility_layers(utility_box, facility, engine, ticked)
    if engine == plan.DEEP_ENGINE:
        _draw_deep(utility_box, rs)
    _heading(col, "Quality")
    _draw_quality(col, rs, facility, engine)
    _heading(col, "Resolution and overscan")
    _draw_resolution(col, scene, rs)
    _heading(col, "Output location")
    _draw_output(col, scene, root, error)
    if engine == "VRAY":
        col.separator()
        _draw_vray_check(col, scene)
    _heading(col, "Render")
    _draw_render(col, scene, rs, layers, ticked, error is None)


# --- preset menus: engine › user › preset -------------------------------------------------------------------

class RENDER_MT_rs_engines(bpy.types.Menu):
    bl_label = "Render Setup presets"

    def draw(self, context):
        if not CACHE["tree"]:
            self.layout.label(text="No presets in the data folder")
        for engine in CACHE["tree"]:
            self.layout.context_string_set("rs_engine", engine)
            self.layout.menu("RENDER_MT_rs_users", text=engine_label(engine))


class RENDER_MT_rs_users(bpy.types.Menu):
    bl_label = "User"

    def draw(self, context):
        engine = getattr(context, "rs_engine", "")
        for user in CACHE["tree"].get(engine, {}):
            self.layout.context_string_set("rs_engine", engine)
            self.layout.context_string_set("rs_user", user)
            self.layout.menu("RENDER_MT_rs_presets", text=user_label(user))


class RENDER_MT_rs_presets(bpy.types.Menu):
    bl_label = "Preset"

    def draw(self, context):
        engine, user = getattr(context, "rs_engine", ""), getattr(context, "rs_user", "")
        for preset in CACHE["tree"].get(engine, {}).get(user, []):
            op = self.layout.operator("render.rs_load_preset", text=preset.name)
            op.engine, op.user, op.name = engine, user, preset.name


def menu_entry(self, context):
    self.layout.separator()
    self.layout.operator("render.render_setup", text="Render Setup…", icon="PREFERENCES")


CLASSES = (RENDER_MT_rs_engines, RENDER_MT_rs_users, RENDER_MT_rs_presets)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.TOPBAR_MT_render.append(menu_entry)


def unregister():
    bpy.types.TOPBAR_MT_render.remove(menu_entry)
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
