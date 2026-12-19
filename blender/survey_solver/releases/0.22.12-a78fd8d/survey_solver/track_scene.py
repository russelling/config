"""The engines' Blender side, as plain helpers: reading the lineups, plates and lidar (and what the app shows of them),
and making the solved camera and the spots cloud. The stages themselves (solve_track/) have no bpy."""
import os

import bpy
import numpy as np
from mathutils import Matrix

from . import lineup, pick
from .solve_track import plates, track, workspace


def is_solve_camera(camera):
    return camera is not None and camera.type == "CAMERA" and camera.data.survey.source is not None


def plate_pattern(image):
    """The plate sequence as a path with # for the frame number (the last run of digits in the file name)."""
    path = bpy.path.abspath(image.filepath)
    folder, name = os.path.split(path)
    parts = plates.numbered(name)
    return os.path.join(folder, parts[0] + "#" * len(parts[1]) + parts[2]) if parts else path


def plate_frames(scene, image):
    """The plate sequence's frames within the scene's frame range."""
    seq = lineup.sequence_range(image.filepath)
    first, last = (seq[0], seq[1]) if seq else (scene.frame_start, scene.frame_end)
    return list(range(max(first, scene.frame_start), min(last, scene.frame_end) + 1))


def keyed(camera, frame):
    """Whether the camera has a location key on frame (a lineup whose key was deleted no longer counts)."""
    ad = camera.animation_data
    if ad is None or ad.action is None:
        return False
    from bpy_extras import anim_utils
    bag = anim_utils.action_get_channelbag_for_slot(ad.action, ad.action_slot)
    curve = bag.fcurves.find("location", index=0) if bag else None
    return curve is not None and any(abs(k.co[0] - frame) < 0.5 for k in curve.keyframe_points)


def lineups(scene, camera):
    """The camera's lineups (its SurveyKeys still keyed), each with its camera and pins in use, read once."""
    survey = camera.data.survey
    keep = scene.frame_current
    out = []
    try:
        for key in survey.keys:
            if not keyed(camera, key.frame):
                continue
            scene.frame_set(key.frame)
            R, C = pick.pose(camera)
            pins, _axis, _edges, points, pixels, axis_lines, edge_lines, principal, _prior = lineup.frame_inputs(
                scene, camera, key.frame)
            kept = [i for i, p in enumerate(pins) if not getattr(pick.pin_frame(p, key.frame), "left_out", False)]
            points, pixels = points[kept], pixels[kept]
            by_eye = np.array([pick.pin_frame(pins[i], key.frame).by_eye for i in kept], bool)
            f, _principal = pick.intrinsics(scene, camera)
            out.append(track.Lineup(key.frame, R, C, f, principal, points, pixels, axis_lines, edge_lines, by_eye))
    finally:
        scene.frame_set(keep)
    return out


def pin_tracks(scene, camera, lineup_frames):
    """{pin number: (lidar point, {frame: plate pixels})}: each pin in use with a lidar point, on the frames it's placed
    (tracked or by hand) that aren't lineups (docs/designs/tracked-pins.md). Numbered as the Pins list shows them."""
    keys = set(lineup_frames)
    out = {}
    for i, pin in enumerate(camera.data.survey.pins):
        if not pin.use or not pick.has_3d(pin):
            continue
        seen = {f.frame: pick.plate_pixels(scene, f.uv) for f in pin.frames if f.frame not in keys}
        if seen:
            out[i + 1] = (np.asarray(pick.pin_world(pin), float), seen)
    return out


def lidar_mesh(scene, depsgraph):
    """(vertices (N, 3) float64 world space, triangles (M, 3) int64, [(name, vertex count, matrix)]) of the meshes
    with faces in the survey lidar collection: what Lidar Track casts onto."""
    coll = scene.survey.lidar
    verts, tris, info, offset = [], [], [], 0
    for o in (coll.all_objects if coll else ()):
        if o.type != "MESH" or workspace.SOLVE_TAG in o:
            continue
        me = o.evaluated_get(depsgraph).data
        if not len(me.polygons):
            continue
        me.calc_loop_triangles()
        n, m = len(me.vertices), len(me.loop_triangles)
        co, tri = np.empty(3 * n, np.float32), np.empty(3 * m, np.int32)
        me.vertices.foreach_get("co", co)
        me.loop_triangles.foreach_get("vertices", tri)
        M = np.array(o.matrix_world, float)
        verts.append(co.reshape(-1, 3).astype(float) @ M[:3, :3].T + M[:3, 3])
        tris.append(tri.reshape(-1, 3).astype(np.int64) + offset)
        offset += n
        info.append((o.name, n, M.round(9).tolist()))
    if not verts:
        return np.zeros((0, 3)), np.zeros((0, 3), np.int64), []
    return np.concatenate(verts), np.concatenate(tris), info


def ensure_solve_camera(source, name=None):
    """{camera}_solve (or name), made or reused: its camera data rebuilt as a copy of source's (sensor, shift,
    clipping, the plate background and its frame settings), with no animation, pins, lines or lineups, pointing back
    to source."""
    name = name or workspace.name(workspace.SOLVE, camera=source.name)
    data = source.data.copy()
    data.name = name
    data.animation_data_clear()                                # the copy shares source's lens action otherwise
    data.survey.pins.clear()
    data.survey.lines.clear()
    data.survey.keys.clear()
    data.survey.source = source
    obj = bpy.data.objects.get(name)
    if obj is None or obj.type != "CAMERA":
        obj = bpy.data.objects.new(name, data)
        for coll in source.users_collection:
            coll.objects.link(obj)
    else:
        old = obj.data
        obj.data = data
        if old.users == 0:
            bpy.data.cameras.remove(old)
    obj.animation_data_clear()
    obj.rotation_mode = source.rotation_mode if source.rotation_mode != "AXIS_ANGLE" else "XYZ"
    obj[workspace.SOLVE_TAG] = True
    return obj


def srgb_to_linear(c):
    c = np.asarray(c, np.float32) / 255.0
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _collection(context, camera_name):
    """The collection for this camera's spots cloud (made if missing)."""
    coll_name = workspace.name(workspace.CLOUD_COLLECTION, camera=camera_name)
    coll = bpy.data.collections.get(coll_name)
    if coll is None:
        coll = bpy.data.collections.new(coll_name)
        context.scene.collection.children.link(coll)
    return coll


def _replace(name):
    """Remove the object called name (and its data, if nothing else uses it)."""
    old = bpy.data.objects.get(name)
    if old is not None:
        data = old.data
        bpy.data.objects.remove(old)
        if data is not None and data.users == 0:
            store = bpy.data.pointclouds if isinstance(data, bpy.types.PointCloud) else bpy.data.meshes
            store.remove(data)


def point_cloud(context, camera_name, name, points, colours, radius, matrix):
    """A coloured Point Cloud object (made or replaced) in the solve's collection: an Emission material reads its Col
    attribute; left unselected (a selected point cloud draws all orange). radius: each point's, object space."""
    coll = _collection(context, camera_name)
    _replace(name)
    pc = bpy.data.pointclouds.new(name)
    pc.resize(len(points))
    pc.attributes["position"].data.foreach_set("vector", np.asarray(points, np.float32).ravel())
    r = pc.attributes.get("radius") or pc.attributes.new("radius", "FLOAT", "POINT")
    r.data.foreach_set("value", np.full(len(points), radius, np.float32))
    col = pc.attributes.new("Col", "FLOAT_COLOR", "POINT")
    rgba = np.ones((len(points), 4), np.float32)
    rgba[:, :3] = srgb_to_linear(colours)
    col.data.foreach_set("color", rgba.ravel())
    pc.materials.append(_cloud_material(camera_name))
    obj = bpy.data.objects.new(name, pc)
    obj[workspace.SOLVE_TAG] = True
    coll.objects.link(obj)
    obj.select_set(False)
    set_matrix(obj, matrix)
    return obj


def _cloud_material(camera_name):
    name = workspace.name(workspace.SPOTS, camera=camera_name)
    mat = bpy.data.materials.get(name)
    if mat is not None:
        return mat
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    nodes.clear()
    attr = nodes.new("ShaderNodeAttribute")
    attr.attribute_name = "Col"
    emit = nodes.new("ShaderNodeEmission")
    out = nodes.new("ShaderNodeOutputMaterial")
    links.new(attr.outputs["Color"], emit.inputs["Color"])
    links.new(emit.outputs["Emission"], out.inputs["Surface"])
    attr.location, emit.location, out.location = (-400, 0), (-150, 0), (100, 0)
    return mat


def set_matrix(obj, M):
    obj.matrix_world = Matrix(np.asarray(M, float).tolist())


def clear_run_objects(camera_name):
    """Remove the clouds an older run left for this camera in the lineup file (the solve file has none of them)."""
    coll = bpy.data.collections.get(workspace.name(workspace.CLOUD_COLLECTION, camera=camera_name))
    for obj in list(coll.objects) if coll else ():
        _replace(obj.name)


def camera_info(scene, cam):
    """What the app shows of a lineup camera: its lineups' frames, its plate as the file names it and where it was
    found, the frames found there."""
    survey = cam.data.survey
    lined = [k for k in survey.keys if keyed(cam, k.frame)]
    out = {"name": cam.name, "keys": len(lined), "key_frames": sorted(k.frame for k in lined),
           "plate": None, "plates_found": None, "plate_frames": None}
    if survey.plate is not None:
        pattern = plate_pattern(survey.plate)
        first = lineup.sequence_range(survey.plate.filepath)
        found = plates.find_plates(pattern, first[0] if first else scene.frame_start, bpy.data.filepath)
        out["plate"] = pattern
        out["plates_found"] = found
        if found is not None:
            seq = lineup.sequence_range(plates.path(found, first[0] if first else scene.frame_start))
            out["plate_frames"] = [seq[0], seq[1]] if seq else None
    return out


def scene_info(scene):
    """What the app shows of a scene (the probe engine's): its frames and resolution, its lidar, its lineup cameras."""
    lidar = scene.survey.lidar
    meshes = [o for o in (lidar.all_objects if lidar else ()) if o.type == "MESH"]
    return {
        "name": scene.name, "frames": [scene.frame_start, scene.frame_end],
        "resolution": [scene.render.resolution_x, scene.render.resolution_y],
        "lidar": lidar.name if lidar else None,
        "lidar_faces": sum(len(o.data.polygons) for o in meshes),
        "lidar_others": sorted({o.type for o in (lidar.all_objects if lidar else ()) if o.type not in ("MESH",
                                                                                                      "POINTCLOUD")}),
        "lidar_vertices": sum(len(o.data.vertices) for o in meshes),
        "cameras": [camera_info(scene, o) for o in scene.objects
                    if o.type == "CAMERA" and not is_solve_camera(o) and len(o.data.survey.keys)],
    }
