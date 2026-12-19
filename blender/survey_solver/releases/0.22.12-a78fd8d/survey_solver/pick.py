"""Picking and camera maths shared by the operators and the overlay: plate positions in a camera view, points on
the lidar, and conversion between Blender cameras and the solver's (R, C, f)."""
import bpy
import numpy as np
from bpy_extras import anim_utils, view3d_utils
from mathutils import Euler, Matrix, Quaternion, Vector
from mathutils.bvhtree import BVHTree

from .solve_track import workspace

POINT_RADIUS = 12          # px: how close the mouse must be to a lidar point (point clouds only)

# The pin / line tools are toggles: tool is the one that should be running ("PINS", "LINES" or None) and session
# counts starts, so a tool still running from before stops on its next event. undo_generation counts undos / redos.
tool = None
session = 0
undo_generation = 0
# While a point is held on the plate: {"region": region, "at": region position, "uv": plate position} for the loupe.
loupe = None
lines_hidden = False                                          # Lines tool, H held: no 2D lines drawn
pins_hidden = False                                           # Pins tool, H held: no pins drawn
# (camera name, frame) of an auto-solve not keyed yet: keyed when the tool stops, on Solve, a frame change or a save.
unkeyed = None
# Pins / Lines tools picking on the lidar: the world point a click would take (the snapped vertex), for the cube cursor.
hover = None
# Plate pixels across the loupe (Ctrl+wheel while holding); kept for the rest of the session.
LOUPE_PIXELS = 36
LOUPE_ZOOM = (8, 400)
loupe_pixels = LOUPE_PIXELS


# Cameras ------------------------------------------------------------------------------------------------------------

def intrinsics(scene, camera):
    """(focal px, principal point px) of camera on the render resolution, from its view frame (so sensor fit and
    lens shift are Blender's own). Assumes square pixels."""
    w, h = scene.render.resolution_x, scene.render.resolution_y
    frame = camera.data.view_frame(scene=scene)
    xs = [v.x for v in frame]
    ys = [v.y for v in frame]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    focal = w * abs(frame[0].z) / (x1 - x0)
    return focal, np.array([-x0 / (x1 - x0) * w, -y0 / (y1 - y0) * h])


def pose(camera):
    """(R, C) of a camera object: R world -> camera, C its centre."""
    m = camera.matrix_world
    return np.array(m.to_3x3().normalized()).T, np.array(m.translation)


def set_pose(camera, R, C):
    """Place camera at (R, C), keeping its Euler rotation continuous with what it was (no flips between keys)."""
    m = Matrix(np.asarray(R).T.tolist()).to_4x4()
    m.translation = Vector(C)
    before = camera.rotation_euler.copy()
    camera.matrix_world = m
    if camera.rotation_mode not in {"QUATERNION", "AXIS_ANGLE"}:
        camera.rotation_euler.make_compatible(before)


# Keying solves --------------------------------------------------------------------------------------------------------

ROTATION_PATHS = {"QUATERNION": "rotation_quaternion", "AXIS_ANGLE": "rotation_axis_angle"}


def camera_keys(camera):
    """(owner, data path) of everything a solve keys."""
    return ((camera, "location"), (camera, ROTATION_PATHS.get(camera.rotation_mode, "rotation_euler")),
            (camera.data, "lens"))


def key_camera(camera, frame):
    global unkeyed
    for owner, path in camera_keys(camera):
        owner.keyframe_insert(path, frame=frame)
    smooth_rotation_keys(camera)
    if unkeyed == (camera.name, frame):
        unkeyed = None


def _rotation_curves(camera):
    """The camera's Euler (3) or quaternion (4) rotation F-curves, or None (axis-angle, or not all keyed)."""
    ad = camera.animation_data
    path = ROTATION_PATHS.get(camera.rotation_mode, "rotation_euler")
    if ad is None or ad.action is None or path == "rotation_axis_angle":
        return None
    bag = anim_utils.action_get_channelbag_for_slot(ad.action, ad.action_slot)
    curves = [bag.fcurves.find(path, index=i) for i in range(4 if path == "rotation_quaternion" else 3)] if bag else []
    return curves if curves and all(curves) else None


def _closest_euler(v, before, order):
    """Of the two Euler angle sets for one rotation (v, and the first and last axes turned by pi with the middle axis
    pi - itself), each shifted by whole turns per axis towards before: the one nearest before."""
    alt = np.asarray(v, float) + np.pi
    middle = "XYZ".index(order[1])
    alt[middle] = np.pi - v[middle]
    shifted = [c + 2 * np.pi * np.round((before - c) / (2 * np.pi)) for c in (np.asarray(v, float), alt)]
    return min(shifted, key=lambda c: float(np.sum((c - before) ** 2)))


def smooth_rotation_keys(camera):
    """Make each rotation key the form of its rotation nearest the key before it, so Blender interpolates the short
    way: Euler keys a whole turn apart, or in Euler's other form of the same rotation, spin the camera between keys;
    quaternion keys q and -q do too. Rotations stay the same; re-keying any frame repairs a curve keyed badly before."""
    curves = _rotation_curves(camera)
    if curves is None:
        return
    points = [{round(k.co[0], 3): k for k in c.keyframe_points} for c in curves]
    before = None
    for frame in sorted(set.intersection(*(set(p) for p in points))):
        keys = [p[frame] for p in points]
        value = np.array([k.co[1] for k in keys])
        if before is not None:
            best = ((-value if value @ before < 0 else value) if len(keys) == 4
                    else _closest_euler(value, before, camera.rotation_mode))
            for k, old, new in zip(keys, value, best):
                if new != old:
                    k.co[1] += new - old
                    k.handle_left[1] += new - old
                    k.handle_right[1] += new - old
            value = best
        before = value
    for c in curves:
        c.update()


def lens_mm(scene, camera, focal_px):
    """The camera's lens (mm) giving focal_px: the inverse of intrinsics() at the camera's sensor and fit."""
    return camera.data.lens * focal_px / intrinsics(scene, camera)[0]


def write_keys(camera, frames, rotations, centres, lens):
    """Key camera on every frame at once: (R, C) per frame (camera_math.py's: R world -> camera) and lens (mm) per frame,
    straight into the F-curves, CONSTANT interpolation (a gap holds the last solved camera rather than inventing a
    path), the rotation then smoothed once. Replaces any keys the camera had on those curves."""
    world = [Matrix(np.asarray(R, float).T.tolist()) for R in rotations]
    path = ROTATION_PATHS.get(camera.rotation_mode, "rotation_euler")
    if path == "rotation_quaternion":
        rot = [m.to_quaternion() for m in world]
        for a, b in zip(rot, rot[1:]):
            b.make_compatible(a)
    elif path == "rotation_euler":
        rot, before = [], None
        for m in world:
            e = m.to_euler(camera.rotation_mode, before) if before is not None else m.to_euler(camera.rotation_mode)
            rot.append(e)
            before = e
    else:
        raise ValueError("Solve Track can't key an axis-angle camera; set its rotation mode to Euler or quaternion")
    values = {(camera, "location"): [tuple(c) for c in centres], (camera, path): [tuple(r) for r in rot],
              (camera.data, "lens"): [(float(x),) for x in lens]}
    for (owner, data_path), per_frame in values.items():
        key_curves(owner, data_path, frames, per_frame)
    smooth_rotation_keys(camera)


def read_keys(camera):
    """(frames, rotations, centres (F, 3), lens): the camera's keys, as write_keys takes them, on every frame its
    location is keyed (a camera with no parent or constraints, as the solve file's). None if it has no location
    keys, or its rotation isn't Euler or quaternion keys."""
    ad = camera.animation_data
    bag = anim_utils.action_get_channelbag_for_slot(ad.action, ad.action_slot) if ad and ad.action else None
    curves = _rotation_curves(camera)
    location = [bag.fcurves.find("location", index=i) for i in range(3)] if bag else []
    if curves is None or not location or not all(location):
        return None
    frames = sorted({round(k.co[0]) for k in location[0].keyframe_points})
    lad = camera.data.animation_data
    lbag = anim_utils.action_get_channelbag_for_slot(lad.action, lad.action_slot) if lad and lad.action else None
    lens_curve = lbag.fcurves.find("lens") if lbag else None
    quaternion = len(curves) == 4
    rotations, centres, lens = [], [], []
    for f in frames:
        v = [c.evaluate(f) for c in curves]
        m = (Quaternion(v).normalized() if quaternion else Euler(v, camera.rotation_mode)).to_matrix()
        rotations.append(np.array(m).T)
        centres.append([c.evaluate(f) for c in location])
        lens.append(lens_curve.evaluate(f) if lens_curve else camera.data.lens)
    return frames, rotations, np.array(centres), lens


def key_curves(owner, data_path, frames, per_frame, interpolation=0):
    """Key owner's data_path on every frame at once, straight into its F-curves (replacing their keys): per_frame a
    tuple per frame, one value per curve index. interpolation: 0 CONSTANT, 1 LINEAR."""
    frames = [float(f) for f in frames]
    owner.keyframe_insert(data_path, frame=frames[0])              # makes the action, its slot and the curves
    ad = owner.animation_data
    bag = anim_utils.action_ensure_channelbag_for_slot(ad.action, ad.action_slot)
    for index in range(len(per_frame[0])):
        curve = bag.fcurves.find(data_path, index=index)
        curve.keyframe_points.clear()
        curve.keyframe_points.add(len(frames))
        co = np.empty(2 * len(frames))
        co[0::2] = frames
        co[1::2] = [v[index] for v in per_frame]
        curve.keyframe_points.foreach_set("co", co)
        curve.keyframe_points.foreach_set("interpolation", [interpolation] * len(frames))
        curve.update()


def plate_background(camera, image=None, tidy=False):
    """The camera background image showing the plate (image, or the camera's Survey plate), or None. tidy (not from
    a draw: it edits the camera) removes others showing the same image: a second copy (from Camera Lineup before the
    rename, or added by hand) draws the plate at its own opacity, whatever the Survey panel's Opacity says."""
    image = image or camera.data.survey.plate
    if image is None:
        return None
    showing = [bg for bg in camera.data.background_images if bg.source == "IMAGE" and bg.image == image]
    if tidy:
        for extra in showing[1:]:
            camera.data.background_images.remove(extra)
    return showing[0] if showing else None


def plate_pixels(scene, uv):
    return np.array([uv[0] * scene.render.resolution_x, uv[1] * scene.render.resolution_y])


AXES = {"X": Vector((1, 0, 0)), "Y": Vector((0, 1, 0)), "Z": Vector((0, 0, 1))}


def has_3d(pin):
    """The pin has its point on the lidar."""
    return pin.has_co and pin.target is not None


def pin_world(pin):
    return pin.target.matrix_world @ Vector(pin.co)


def edge_world(line):
    """(p1, p2): the lidar edge's two points in world space."""
    return line.target_a.matrix_world @ Vector(line.co_a), line.target_b.matrix_world @ Vector(line.co_b)


# Pins per frame -----------------------------------------------------------------------------------------------------

def pin_frame(pin, frame):
    """The pin's entry for frame, or None."""
    for f in pin.frames:
        if f.frame == frame:
            return f
    return None


def plate_uv(pin, frame):
    """The pin's plate position on frame, or None if it is not placed there."""
    f = pin_frame(pin, frame)
    if f is not None:
        return tuple(f.uv)
    if pin.has_uv and not len(pin.frames):                    # older pin: one position for every frame
        return tuple(pin.uv)
    return None


def set_plate_uv(pin, frame, uv, tracked=False, by_eye=None):
    """Place pin on the plate on frame (by hand, unless tracked: by Track); returns its frame entry. by_eye: whether
    it was pulled there by eye, not clicked on its feature (None: as it was)."""
    if pin.has_uv and not len(pin.frames):
        old = pin.frames.add()
        old.frame, old.uv = frame, pin.uv
    pin.has_uv = False
    f = pin_frame(pin, frame)
    if f is None:
        f = pin.frames.add()
        f.frame = frame
    f.uv = uv
    f.error = -1.0
    f.tracked = tracked                                        # by hand, a Track stops here
    if by_eye is not None:
        f.by_eye = by_eye
    return f


def unset_plate_uv(pin, frame):
    if pin.has_uv and not len(pin.frames):
        pin.has_uv = False
    for i, f in enumerate(pin.frames):
        if f.frame == frame:
            pin.frames.remove(i)
            return


def ready(pin, frame):
    """The pin has both its world point and a plate position on frame."""
    return has_3d(pin) and plate_uv(pin, frame) is not None


# Lines per frame ----------------------------------------------------------------------------------------------------

def line_frame(line, frame):
    """The line's entry (its ends on the plate) for frame, or None."""
    for f in line.frames:
        if f.frame == frame:
            return f
    return None


def set_line_ends(line, frame, a, b):
    """Place line on the plate on frame (ends a, b as 0-1 plate positions); returns its frame entry."""
    f = line_frame(line, frame)
    if f is None:
        f = line.frames.add()
        f.frame = frame
    f.a, f.b = a, b
    f.error = -1.0
    return f


def unset_line(line, frame):
    for i, f in enumerate(line.frames):
        if f.frame == frame:
            line.frames.remove(i)
            return


def line_has_3d(line):
    """An axis line knows its direction; an edge line needs both its lidar points."""
    return line.axis != "EDGE" or (line.has_edge and line.target_a is not None and line.target_b is not None)


def line_ready(line, frame):
    return line_has_3d(line) and line_frame(line, frame) is not None


# Camera view <-> plate ----------------------------------------------------------------------------------------------

def view_camera(context):
    """The camera a 3D view looks through in camera view (its local camera, else the scene's)."""
    space = context.space_data
    if space is not None and getattr(space, "use_local_camera", False) and space.camera:
        return space.camera
    return context.scene.camera


def camera_frame(scene, camera, region, rv3d):
    """(x0, y0, x1, y1): the camera frame in region pixels, or None if it is off screen."""
    corners = [camera.matrix_world @ v for v in camera.data.view_frame(scene=scene)]
    pts = [view3d_utils.location_3d_to_region_2d(region, rv3d, c) for c in corners]
    if any(p is None for p in pts):
        return None
    xs = [p.x for p in pts]
    ys = [p.y for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def pin_shown(survey, index, pin, frame):
    """Whether the overlay draws pin (and it can be dragged) on frame: always, unless This Frame Only is on; then
    only if placed on frame, or it is the selected pin (so it can still be dragged in). Not while H hides it."""
    if pins_hidden:
        return False
    return not survey.pins_this_frame or index == survey.active_pin or plate_uv(pin, frame) is not None


def _pin_markers(survey, frame, region, rv3d, rect, both):
    """(pin index, region position) of each shown pin's markers on frame: its plate cross if placed there (rect: the
    camera frame, or None when not looking through the pins' camera), and where its world point lands, unless both is
    False and it has a cross."""
    for i, pin in enumerate(survey.pins):
        if not pin_shown(survey, i, pin, frame):
            continue
        uv = plate_uv(pin, frame)
        if uv is not None:
            if rect is not None:
                yield i, uv_to_region(rect, uv)
            if not both:
                continue
        if has_3d(pin):
            p = view3d_utils.location_3d_to_region_2d(region, rv3d, pin_world(pin))
            if p is not None:
                yield i, p


def _nearest(markers, mouse, radius):
    hits = [((p - mouse).length, i, p) for i, p in markers if (p - mouse).length < radius]
    return min(hits, key=lambda h: h[0])[1:] if hits else None


def marker_under(survey, frame, region, rv3d, rect, mouse, radius):
    """(pin index, region position) of the shown pin marker nearest mouse on frame, to drag: its plate cross if
    placed there, else where its world point lands. None if none is within radius."""
    return _nearest(_pin_markers(survey, frame, region, rv3d, rect, both=False), mouse, radius)


def pin_under(survey, frame, region, rv3d, rect, mouse, radius):
    """(pin index, region position) of the shown pin nearest mouse by either marker, its plate cross or its lidar
    point, or None if none is within radius."""
    return _nearest(_pin_markers(survey, frame, region, rv3d, rect, both=True), mouse, radius)


def _to_segment(p, a, b):
    """Distance from p to the segment a-b (2D)."""
    ab = b - a
    t = 0.0 if ab.length_squared < 1e-12 else min(max((p - a).dot(ab) / ab.length_squared, 0.0), 1.0)
    return (p - (a + ab * t)).length


def line_under(survey, frame, region, rv3d, rect, mouse, radius):
    """Index of the shown line nearest mouse, by its stroke on the plate on frame (rect: the camera frame, or None)
    or, for a lidar-edge line, the edge as the view sees it. None if none is within radius."""
    if lines_hidden:
        return None
    best = None
    for i, line in enumerate(survey.lines):
        segments = []
        entry = line_frame(line, frame)
        if entry is not None and rect is not None:
            segments.append((uv_to_region(rect, entry.a), uv_to_region(rect, entry.b)))
        if line.axis == "EDGE" and line_has_3d(line):
            ends = [view3d_utils.location_3d_to_region_2d(region, rv3d, p) for p in edge_world(line)]
            if None not in ends:
                segments.append(ends)
        for a, b in segments:
            d = _to_segment(mouse, a, b)
            if d < radius and (best is None or d < best[0]):
                best = (d, i)
    return best[1] if best else None


def uv_to_region(frame, uv):
    x0, y0, x1, y1 = frame
    return Vector((x0 + uv[0] * (x1 - x0), y0 + uv[1] * (y1 - y0)))


def region_to_uv(frame, p):
    x0, y0, x1, y1 = frame
    return (p[0] - x0) / (x1 - x0), (p[1] - y0) / (y1 - y0)


# Lidar --------------------------------------------------------------------------------------------------------------



def lidar_objects(context):
    """The visible meshes and point clouds in the Lidar collection (step 2). None set: none, so pins can't land on a
    mesh Solve Track won't use."""
    coll = context.scene.survey.lidar
    return [o for o in (coll.all_objects if coll else ()) if o.type in {"MESH", "POINTCLOUD"} and o.visible_get(view_layer=context.view_layer)
            and workspace.SOLVE_TAG not in o]


def no_lidar_reason(context):
    """Why there's nothing to pick on, for the tools' warnings."""
    if context.scene.survey.lidar is None:
        return "Set the Lidar collection (step 2) first"
    return "No visible lidar to pick on in the Lidar collection"


def _positions(obj_eval):
    """Object-space point positions (N, 3) float32 of an evaluated mesh or point cloud."""
    data = obj_eval.data
    if obj_eval.type == "MESH":
        co = np.empty(len(data.vertices) * 3, np.float32)
        data.vertices.foreach_get("co", co)
    else:
        attr = data.attributes.get("position")
        if attr is None:
            return np.empty((0, 3), np.float32)
        co = np.empty(len(attr.data) * 3, np.float32)
        attr.data.foreach_get("vector", co)
    return co.reshape(-1, 3)


class Picker:
    """Snaps to the lidar: ray casts onto meshes with faces, nearest point on screen for points-only meshes and
    point clouds. On a mesh the pick is the hit face's vertex nearest the hit (a scanned point, not wherever on a face
    the click fell), or with snap off the hit itself. Built once per tool session (BVH trees of a big scan take a
    moment), and again after an undo. Objects are kept by name and looked up on a hit, since undo replaces them."""

    def __init__(self, context):
        depsgraph = context.evaluated_depsgraph_get()
        self.surfaces = []      # (object name, BVHTree in object space, matrix_world)
        self.clouds = []        # (object name, positions (N, 3) object space, matrix_world as numpy)
        for o in lidar_objects(context):
            ev = o.evaluated_get(depsgraph)
            if o.type == "MESH" and len(ev.data.polygons):
                self.surfaces.append((o.name, BVHTree.FromObject(o, depsgraph), o.matrix_world.copy()))
            else:
                co = _positions(ev)
                if len(co):
                    self.clouds.append((o.name, co, np.array(o.matrix_world, np.float32)))

    def __bool__(self):
        return bool(self.surfaces or self.clouds)

    def pick_ray(self, origin, direction, snap=True):
        """(distance, object, object-space point) of the nearest surface hit along a world ray, or None. snap: the hit
        face's vertex nearest the hit, in place of the hit."""
        best = None
        for o, bvh, m in self.surfaces:
            inv = m.inverted()
            hit, _normal, face, _d = bvh.ray_cast(inv @ origin, (inv.to_3x3() @ direction).normalized())
            if hit is not None:
                dist = (m @ hit - origin).length
                if best is None or dist < best[0]:
                    best = (dist, o, hit, face)
        if best is None:
            return None
        dist, o, hit, face = best
        if snap:
            hit = self._nearest_vertex(o, face, hit)
        return dist, bpy.data.objects.get(o), hit

    def _nearest_vertex(self, name, face, hit):
        """The vertex of face (a polygon index) on object name nearest hit, all in object space: read from that one
        face of the evaluated mesh (reading the whole of a big scan stalled the UI for seconds)."""
        obj = bpy.data.objects.get(name)
        if obj is None:
            return hit
        data = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
        if not 0 <= face < len(data.polygons):
            return hit
        verts = [data.vertices[i].co for i in data.polygons[face].vertices]
        return min(verts, key=lambda v: (v - hit).length_squared).copy()

    def pick_points(self, perspective, size, mouse, origin):
        """(distance, object, object-space point) of the frontmost point within POINT_RADIUS of mouse, or None.
        perspective is the view's 4x4 perspective matrix, size the region (width, height)."""
        perspective = np.array(perspective, np.float32)
        size = np.asarray(size, np.float32)
        mouse = np.asarray(mouse, np.float32)
        origin = np.asarray(origin, np.float32)
        best = None
        for o, co, m in self.clouds:
            world = co @ m[:3, :3].T + m[:3, 3]
            clip = world @ perspective[:, :3].T + perspective[:, 3]
            w = clip[:, 3]
            with np.errstate(divide="ignore", invalid="ignore"):
                ndc = clip[:, :3] / w[:, None]
            screen = (ndc[:, :2] * 0.5 + 0.5) * size
            near = (w > 0) & (np.sum((screen - mouse) ** 2, axis=1) < POINT_RADIUS ** 2)
            if not near.any():
                continue
            idx = np.flatnonzero(near)
            i = idx[np.argmin(ndc[idx, 2])]
            dist = float(np.linalg.norm(world[i] - origin))
            if best is None or dist < best[0]:
                best = (dist, bpy.data.objects.get(o), Vector(co[i].tolist()))
        return best

    def pick(self, region, rv3d, mouse, snap=True):
        """(object, object-space point) under mouse (region pixels), or None. snap: on a mesh, the hit face's nearest
        vertex (see pick_ray)."""
        origin = view3d_utils.region_2d_to_origin_3d(region, rv3d, mouse)
        direction = view3d_utils.region_2d_to_vector_3d(region, rv3d, mouse)
        hits = [h for h in (self.pick_ray(origin, direction, snap),
                            self.pick_points(rv3d.perspective_matrix, (region.width, region.height), mouse, origin))
                if h is not None]
        if not hits:
            return None
        _dist, obj, co = min(hits, key=lambda h: h[0])
        return (obj, co) if obj is not None else None
