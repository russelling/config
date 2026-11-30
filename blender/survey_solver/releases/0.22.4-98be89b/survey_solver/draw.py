"""Viewport overlay. In camera view through the survey camera: a yellow cross where each pin is on the plate this
frame, a cyan square where its lidar point lands, and a red line between them (the error). Pins not placed on this
frame show only their lidar point, greyed (not at all with This Frame Only, unless selected); pins and lines the solve
left out (too far off) are red. The active pin's path over the plate is a line, red before this frame and blue
after, with a small square where it was placed by hand. Lines are drawn in their axis colour (X red, Y green, Z blue, lidar edge orange) with a
white guide along where the camera says they should run. In other views: the lidar points. While a point is held on
the plate, a loupe in the top-left corner of the viewport (top-right while the point is under it) shows the plate
magnified; Ctrl+wheel zooms it."""
import math

import blf
import bpy
import gpu
import numpy as np
from bpy_extras import view3d_utils
from gpu_extras.batch import batch_for_shader

from . import camera_math, pick

PLATE = (1.0, 0.8, 0.1, 1.0)
GEO = (0.15, 0.85, 1.0, 1.0)
ERROR = (1.0, 0.3, 0.3, 1.0)
UNUSED = (0.6, 0.6, 0.6, 0.8)
ACTIVE = (1.0, 1.0, 1.0, 1.0)
TRAIL_BEFORE = (1.0, 0.45, 0.35, 0.9)   # the active pin's path before this frame, and after it: as Blender draws a
TRAIL_AFTER = (0.4, 0.7, 1.0, 0.9)      # track's path in the Clip Editor
OUTLINE = (0.0, 0.0, 0.0, 0.7)
GUIDE = (1.0, 1.0, 1.0, 0.75)
SNAP = (1.0, 0.6, 0.15, 1.0)        # the cube cursor on the lidar vertex a click would take
HOVER_CUBE = 14            # px: the cube cursor's radius
LOUPE_SIZE = 180           # px on screen
LOUPE_MARGIN = 16          # px between the loupe and the edge of the viewport's visible part
LOUPE_CLEAR = 24           # px the held point must keep clear of the loupe
AXIS_COLOURS = {"X": (1.0, 0.35, 0.35, 1.0), "Y": (0.45, 0.9, 0.3, 1.0), "Z": (0.4, 0.6, 1.0, 1.0),
                "EDGE": (1.0, 0.55, 0.1, 1.0)}

_handle = None


def _cross(p, s):
    return [(p.x - s, p.y), (p.x + s, p.y), (p.x, p.y - s), (p.x, p.y + s)]


def _diamond(p, s):
    """A pin pulled into place by eye: no feature was clicked under it."""
    return [(p[0] - s, p[1]), (p[0], p[1] + s), (p[0], p[1] + s), (p[0] + s, p[1]),
            (p[0] + s, p[1]), (p[0], p[1] - s), (p[0], p[1] - s), (p[0] - s, p[1])]


def _square(p, s):
    a, b, c, d = (p.x - s, p.y - s), (p.x + s, p.y - s), (p.x + s, p.y + s), (p.x - s, p.y + s)
    return [a, b, b, c, c, d, d, a]


def _lines(shader, viewport, segments, color, width):
    if not segments:
        return
    batch = batch_for_shader(shader, "LINES", {"pos": [(x, y, 0.0) for x, y in segments]})
    shader.uniform_float("viewportSize", viewport)
    shader.uniform_float("lineWidth", width)
    shader.uniform_float("color", color)
    batch.draw(shader)


def _draw():
    context = bpy.context
    _draw_pins(context)
    _draw_hover(context)
    _draw_loupe(context)


def _cube(p, s):
    """A cube's outline seen from a corner (a hexagon and its three inner edges), centred at p, radius s."""
    ring = [(p.x + s * math.cos(math.radians(90 + 60 * k)), p.y + s * math.sin(math.radians(90 + 60 * k))) for k in range(6)]
    out = [pt for k in range(6) for pt in (ring[k], ring[(k + 1) % 6])]
    return out + [pt for k in (1, 3, 5) for pt in ((p.x, p.y), ring[k])]


def _draw_hover(context):
    """The cube cursor where a lidar click would land (pick.hover), while picking on the lidar."""
    if pick.hover is None or context.region_data is None:
        return
    at = view3d_utils.location_3d_to_region_2d(context.region, context.region_data, pick.hover)
    if at is None:
        return
    scale = context.preferences.system.ui_scale
    shader = gpu.shader.from_builtin("POLYLINE_UNIFORM_COLOR")
    shader.bind()
    gpu.state.blend_set("ALPHA")
    segments = _cube(at, HOVER_CUBE * scale)
    _lines(shader, (context.region.width, context.region.height), segments, OUTLINE, 3.5 * scale)
    _lines(shader, (context.region.width, context.region.height), segments, SNAP, 1.5 * scale)
    gpu.state.blend_set("NONE")


def _plate_shader():
    try:                                                      # linear texture -> display (sRGB), close enough here
        return gpu.shader.from_builtin("IMAGE_SCENE_LINEAR_TO_REC709_SRGB")
    except ValueError:
        return gpu.shader.from_builtin("IMAGE")


def _visible(area, region):
    """(left, bottom, right, top) of the part of region not under the area's other regions (the toolbar, sidebar and
    headers overlap the viewport with Region Overlap on), in region coordinates."""
    left, bottom, right, top = 0, 0, region.width, region.height
    for r in area.regions if area is not None else ():
        if r == region or r.width <= 1 or r.height <= 1:
            continue
        x0, y0 = r.x - region.x, r.y - region.y
        x1, y1 = x0 + r.width, y0 + r.height
        if x1 <= 0 or y1 <= 0 or x0 >= region.width or y0 >= region.height:
            continue                                          # beside the viewport, not over it
        if r.height >= region.height / 2:                     # a side panel
            if x0 + x1 < region.width:
                left = max(left, x1)
            else:
                right = min(right, x0)
        elif y0 + y1 < region.height:                         # a bar along the bottom or top
            bottom = max(bottom, y1)
        else:
            top = min(top, y0)
    return left, bottom, right, top


def loupe_corner(area, region, at, size, margin, clear):
    """Bottom-left of the loupe: the visible top-left corner, or the top-right while at is under (or near) it."""
    left, _bottom, right, top = _visible(area, region)
    y0 = top - margin - size
    x0 = left + margin
    if x0 - clear <= at.x <= x0 + size + clear and y0 - clear <= at.y:
        x0 = right - margin - size
    return x0, y0


def _draw_loupe(context):
    """The plate magnified around a point being placed, beside it, with a crosshair on the point."""
    loupe = pick.loupe
    region = context.region
    if loupe is None or region is None or loupe["region"] != region:
        return
    camera = context.scene.camera
    image = camera.data.survey.plate if camera is not None and camera.type == "CAMERA" else None
    if image is None or not image.size[0]:
        return
    try:
        texture = gpu.texture.from_image(image)
    except Exception:                                         # image not loadable right now
        return
    scale = context.preferences.system.ui_scale
    size = LOUPE_SIZE * scale
    x0, y0 = loupe_corner(context.area, region, loupe["at"], size, LOUPE_MARGIN * scale, LOUPE_CLEAR * scale)
    u, v = loupe["uv"]
    hu, hv = pick.loupe_pixels / 2 / image.size[0], pick.loupe_pixels / 2 / image.size[1]
    corners = [(x0, y0), (x0 + size, y0), (x0 + size, y0 + size), (x0, y0 + size)]
    shader = _plate_shader()
    batch = batch_for_shader(shader, "TRI_FAN", {
        "pos": corners,
        "texCoord": [(u - hu, v - hv), (u + hu, v - hv), (u + hu, v + hv), (u - hu, v + hv)]})
    shader.bind()
    shader.uniform_sampler("image", texture)
    batch.draw(shader)

    cx, cy, r = x0 + size / 2, y0 + size / 2, 6 * scale
    lines = gpu.shader.from_builtin("POLYLINE_UNIFORM_COLOR")
    lines.bind()
    gpu.state.blend_set("ALPHA")
    border = [corners[0], corners[1], corners[1], corners[2], corners[2], corners[3], corners[3], corners[0]]
    cross = [(x0, cy), (cx - r, cy), (cx + r, cy), (x0 + size, cy),
             (cx, y0), (cx, cy - r), (cx, cy + r), (cx, y0 + size)]
    viewport = (region.width, region.height)
    _lines(lines, viewport, border + cross, OUTLINE, 3.0 * scale)
    _lines(lines, viewport, border, ACTIVE, 1.0 * scale)
    _lines(lines, viewport, cross, PLATE, 1.0 * scale)
    gpu.state.blend_set("NONE")

    font = 0
    blf.size(font, 11 * scale)
    blf.enable(font, blf.SHADOW)
    blf.shadow(font, 3, 0.0, 0.0, 0.0, 1.0)
    blf.color(font, *ACTIVE)
    blf.position(font, x0 + 5 * scale, y0 + 5 * scale, 0)
    blf.draw(font, f"{size / pick.loupe_pixels:.1f}x  Ctrl+wheel")
    blf.disable(font, blf.SHADOW)


def _pin_shapes(context, survey, region, rv3d, frame, size, shapes, labels, show_px=False):
    """show_px (a Solve Track camera's review): each hand pixel to projection line labelled with its length in plate
    pixels."""
    current = context.scene.frame_current
    for i, pin in enumerate(survey.pins):
        if not pick.pin_shown(survey, i, pin, current):
            continue
        active = i == survey.active_pin
        uv = pick.plate_uv(pin, current)
        p2 = pick.uv_to_region(frame, uv) if frame and uv is not None else None
        p3 = None
        if pick.has_3d(pin):
            p3 = view3d_utils.location_3d_to_region_2d(region, rv3d, pick.pin_world(pin))
        placed = uv is not None                   # on the plate this frame; else only where its world point lands
        geo = GEO if pin.use and placed else UNUSED
        entry = pick.pin_frame(pin, current)
        left_out = pin.use and entry is not None and entry.left_out           # the solve left it out: too far off
        plate = ACTIVE if active else ERROR if left_out else PLATE if pin.use else UNUSED
        if p2 is not None and p3 is not None:
            shapes.append(([tuple(p2), tuple(p3)], ERROR if pin.use else UNUSED))
            if show_px and frame:
                plate_px = (p3 - p2).length * context.scene.render.resolution_x / (frame[2] - frame[0])
                mid = (p2 + p3) / 2
                labels.append((mid, f"{plate_px:.1f} px", ERROR))
        if p2 is not None:
            shape = _diamond if entry is not None and entry.by_eye else _cross
            shapes.append((shape(p2, size * (1.5 if active else 1)), plate))
        if p3 is not None:
            shapes.append((_square(p3, size * (0.8 if active else 0.6)), ACTIVE if active else geo))
        anchor = p2 if p2 is not None else p3
        if anchor is not None:
            labels.append((anchor, str(i + 1), ACTIVE if active else PLATE if p2 is not None else geo))


def _line_shapes(context, camera, survey, region, rv3d, frame, size, shapes, labels):
    """Lines on this frame in their axis colour; for each, a white guide where the camera as it stands says the line
    should run (through the axis's vanishing point), or for lidar edges the edge itself (cyan)."""
    scene = context.scene
    current = scene.frame_current
    w, h = scene.render.resolution_x, scene.render.resolution_y
    R, C = pick.pose(camera)
    f, principal = pick.intrinsics(scene, camera)

    def to_region(px):
        return pick.uv_to_region(frame, (px[0] / w, px[1] / h))

    for i, line in enumerate(survey.lines):
        if pick.lines_hidden:
            continue
        active = i == survey.active_line
        entry = pick.line_frame(line, current)
        left_out = line.use and entry is not None and entry.left_out
        color = ACTIVE if active else ERROR if left_out else AXIS_COLOURS[line.axis] if line.use else UNUSED
        if line.axis == "EDGE" and pick.line_has_3d(line):
            p1, p2 = (view3d_utils.location_3d_to_region_2d(region, rv3d, p) for p in pick.edge_world(line))
            if p1 is not None and p2 is not None:
                shapes.append(([tuple(p1), tuple(p2)], GEO if line.use and entry is not None else UNUSED))
        if entry is None or frame is None:
            continue
        a, b = pick.uv_to_region(frame, entry.a), pick.uv_to_region(frame, entry.b)
        if line.axis != "EDGE":
            pa, pb = pick.plate_pixels(scene, entry.a), pick.plate_pixels(scene, entry.b)
            v = camera_math.vanishing(R, f, principal, np.array([pick.AXES[line.axis]]))[0]
            m = (pa + pb) / 2
            u = v[:2] - m * v[2]
            if np.linalg.norm(u) > 1e-9:
                u = u / np.linalg.norm(u) * np.linalg.norm(pb - pa) / 2
                shapes.append(([tuple(to_region(m - u)), tuple(to_region(m + u))], GUIDE))
        shapes.append(([tuple(a), tuple(b)], color))
        shapes.append((_square(a, size * 0.4), color))
        shapes.append((_square(b, size * 0.4), color))
        name = "E" if line.axis == "EDGE" else line.axis
        labels.append((a, f"{name}{i + 1}", color))


def _trail_shapes(context, survey, frame, size, shapes):
    """The active pin's path over the plate (docs/designs/tracked-pins.md): a line through its positions on the
    frames next to each other, before this frame in TRAIL_BEFORE and after it in TRAIL_AFTER, with a small square
    where it was placed by hand. A track that slipped shows as a kink in it."""
    if frame is None or not 0 <= survey.active_pin < len(survey.pins):
        return
    here = context.scene.frame_current
    path = sorted((f.frame, pick.uv_to_region(frame, f.uv), f.tracked) for f in survey.pins[survey.active_pin].frames)
    if len(path) < 2:
        return
    before, after = [], []
    for (fa, pa, _ta), (fb, pb, _tb) in zip(path[:-1], path[1:]):
        if fb - fa == 1:                                       # a gap in the track is a gap in the line
            (before if fb <= here else after).extend([(pa.x, pa.y), (pb.x, pb.y)])
    shapes.append((before, TRAIL_BEFORE))
    shapes.append((after, TRAIL_AFTER))
    by_hand = [seg for fr, p, tracked in path if not tracked and fr != here for seg in _square(p, size * 0.4)]
    shapes.append((by_hand, ACTIVE))


def _draw_pins(context):
    camera = context.scene.camera
    region, rv3d = context.region, context.region_data
    if camera is None or camera.type != "CAMERA" or rv3d is None or rv3d.view_perspective != "CAMERA":
        return                                    # lineup pins are drawn only when looking through a camera
    survey = camera.data.survey
    if survey.source is not None:                 # a Solve Track camera: its source's pins, through the solve
        survey = survey.source.data.survey
    if not survey.show_overlay or not (survey.pins or survey.lines):
        return
    frame = None
    if rv3d.view_perspective == "CAMERA" and pick.view_camera(context) == camera:
        frame = pick.camera_frame(context.scene, camera, region, rv3d)

    scale = context.preferences.system.ui_scale
    size = 6 * scale
    shapes = []                                   # (segments, colour)
    labels = []                                   # (position, text, colour)
    _trail_shapes(context, survey, frame, size, shapes)        # under the pins
    _line_shapes(context, camera, survey, region, rv3d, frame, size, shapes, labels)
    _pin_shapes(context, survey, region, rv3d, frame, size, shapes, labels, show_px=camera.data.survey.source is not None)

    viewport = (region.width, region.height)
    shader = gpu.shader.from_builtin("POLYLINE_UNIFORM_COLOR")
    shader.bind()
    gpu.state.blend_set("ALPHA")
    for segments, _color in shapes:
        _lines(shader, viewport, segments, OUTLINE, 3.5 * scale)
    for segments, color in shapes:
        _lines(shader, viewport, segments, color, 1.5 * scale)
    gpu.state.blend_set("NONE")

    font = 0
    blf.size(font, 12 * scale)
    blf.enable(font, blf.SHADOW)
    blf.shadow(font, 3, 0.0, 0.0, 0.0, 1.0)
    for p, text, color in labels:
        blf.color(font, *color)
        blf.position(font, p.x + size + 3, p.y + size + 1, 0)
        blf.draw(font, text)
    blf.disable(font, blf.SHADOW)


def register():
    global _handle
    _handle = bpy.types.SpaceView3D.draw_handler_add(_draw, (), "WINDOW", "POST_PIXEL")


def unregister():
    global _handle
    if _handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_handle, "WINDOW")
        _handle = None
