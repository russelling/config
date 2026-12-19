"""Smoothing by hand in the solve file (docs/designs/solve-split.md, Smoothing by hand): right-click a marker on the
timeline, Smooth, and the scene camera's keys over its frames are replaced by the Patch stage's bridge (bumps.bridge)
from the good frames each side, lineups in them too (a lineup is a rough start, and the kink can be on it). Also in
the Marker menus, for the selected markers."""
import bpy
import numpy as np
from bl_ui.space_time import marker_menu_generic
from bpy.props import IntProperty
from bpy.types import Menu, Operator

from . import pick
from .solve_track import bumps, review

CLICK_RADIUS = 12          # px: how near a right-click must be to a marker
MARKER_STRIP = 42          # px: the strip along the editor's bottom where the markers are drawn (Blender's own)


def marker_range(marker):
    """(first, last) frames a marker stands for: a bump's range or a flag's frame from its name, else its frame."""
    return review.marker_span(marker.name) or (marker.frame, marker.frame)


def selected_range(scene):
    """(first, last) of the selected markers: one marker's own range, or from the first to the last of several. None
    if none are selected."""
    chosen = [marker_range(m) for m in scene.timeline_markers if m.select]
    if not chosen:
        return None
    if len(chosen) == 1:
        return chosen[0]
    return min(a for a, _b in chosen), max(b for _a, b in chosen)


def smooth(scene, camera, first, last):
    """Replace camera's keys on first..last, lineups too, by the bridge from the good frames each side (not the other
    bumps' frames); the lens kept. Returns (ok, message)."""
    keys = pick.read_keys(camera)
    if keys is None:
        return False, f"{camera.name} has no solved keys to smooth"
    frames, rotations, centres, lens = keys
    inside = [i for i, f in enumerate(frames) if first <= f <= last]
    if not inside:
        return False, f"{camera.name} isn't keyed on {first}-{last}"
    s, e = inside[0], inside[-1]
    bad = np.zeros(len(frames), bool)
    for k in scene.timeline_markers:                       # other bumps' frames make poor anchors
        if review.BUMP in k.name:
            a, b = marker_range(k)
            bad[[i for i, f in enumerate(frames) if a <= f <= b]] = True
    bad[s:e + 1] = True
    bridged = bumps.bridge(rotations, centres, s, e, bad, [])
    span = f"{frames[s]}-{frames[e]}" if s != e else f"{frames[s]}"
    if bridged is None:
        return False, f"{span} is too near the end of the shot to smooth (under {bumps.ANCHOR // 2} good frames a side)"
    Rs, Cs = bridged
    moved = 0.0
    for k, i in enumerate(range(s, e + 1)):
        moved = max(moved, float(np.linalg.norm(Cs[k] - centres[i])))
        rotations[i], centres[i] = Rs[k], Cs[k]
    pick.write_keys(camera, frames, rotations, centres, lens)
    scene.frame_set(scene.frame_current)
    return True, f"Smoothed {span}: moved up to {moved * 100:.1f} cm"


class SURVEY_OT_smooth(Operator):
    """Smooth the scene camera over these frames, lineups too: the solve's bridge from the good frames each side"""
    bl_idname = "survey.smooth"
    bl_label = "Smooth"
    bl_options = {"REGISTER", "UNDO"}

    first: IntProperty(default=-1, description="First frame (-1: the selected markers')")
    last: IntProperty(default=-1, description="Last frame")

    @classmethod
    def poll(cls, context):
        camera = context.scene.camera
        return camera is not None and camera.animation_data is not None and len(context.scene.timeline_markers) > 0

    def execute(self, context):
        scene = context.scene
        span = (self.first, self.last) if self.first >= 0 else selected_range(scene)
        if span is None:
            self.report({"WARNING"}, "Select a marker, or two round the frames to smooth")
            return {"CANCELLED"}
        ok, message = smooth(scene, scene.camera, min(span), max(span))
        self.report({"INFO"} if ok else {"WARNING"}, message)
        return {"FINISHED"} if ok else {"CANCELLED"}


def smooth_item(layout, context):
    """The Smooth item for the selected markers, with the frames it would smooth."""
    span = selected_range(context.scene)
    if span is None:
        return
    text = f"Smooth {span[0]}-{span[1]}" if span[0] != span[1] else f"Smooth {span[0]}"
    op = layout.operator(SURVEY_OT_smooth.bl_idname, text=text, icon="SMOOTHCURVE")
    op.first, op.last = span


class SURVEY_MT_marker(Menu):
    bl_label = "Marker"

    def draw(self, context):
        layout = self.layout
        layout.operator_context = "INVOKE_REGION_WIN"     # Blender's items (Move) need invoking
        smooth_item(layout, context)
        layout.separator()
        marker_menu_generic(layout, context)


class SURVEY_OT_marker_menu(Operator):
    """Right-click a marker: select it (or keep the selection it's part of) and open its menu, Smooth first. Anywhere
    else, Blender's own right-click"""
    bl_idname = "survey.marker_menu"
    bl_label = "Marker Menu"
    bl_options = {"INTERNAL"}

    def invoke(self, context, event):
        region, scene = context.region, context.scene
        scale = context.preferences.system.ui_scale
        if region is None or region.type != "WINDOW" or event.mouse_region_y > MARKER_STRIP * scale:
            return {"PASS_THROUGH"}
        view = region.view2d
        near = [(abs(view.view_to_region(m.frame, 0, clip=False)[0] - event.mouse_region_x), i)
                for i, m in enumerate(scene.timeline_markers)]
        near = [n for n in near if n[0] <= CLICK_RADIUS * scale]
        if not near:
            return {"PASS_THROUGH"}
        clicked = scene.timeline_markers[min(near)[1]]
        if not clicked.select:
            for m in scene.timeline_markers:
                m.select = m == clicked
        for area in context.screen.areas:
            area.tag_redraw()
        bpy.ops.wm.call_menu(name=SURVEY_MT_marker.__name__)
        return {"FINISHED"}


def _menu_item(self, context):
    self.layout.separator()
    smooth_item(self.layout, context)


CLASSES = (SURVEY_OT_smooth, SURVEY_MT_marker, SURVEY_OT_marker_menu)
MENUS = ("DOPESHEET_MT_marker", "GRAPH_MT_marker", "NLA_MT_marker")
_keymaps = []


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    for name in MENUS:
        getattr(bpy.types, name).append(_menu_item)
    kc = bpy.context.window_manager.keyconfigs.addon
    if kc:                                                   # None in background mode
        km = kc.keymaps.new(name="Markers", space_type="EMPTY", region_type="WINDOW")
        _keymaps.append((km, km.keymap_items.new(SURVEY_OT_marker_menu.bl_idname, "RIGHTMOUSE", "PRESS")))


def unregister():
    for km, kmi in _keymaps:
        km.keymap_items.remove(kmi)
    _keymaps.clear()
    for name in MENUS:
        getattr(bpy.types, name).remove(_menu_item)
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
