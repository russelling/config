"""A new lineup file's scene, made in the session it is called in (the create engine's): a camera with the plate as its
background, the survey geo imported as the lidar."""
import os

import bpy
import numpy as np

from . import lineup
from .solve_track import workspace

IMPORTERS = {".ply": "ply_import", ".obj": "obj_import", ".stl": "stl_import", ".usd": "usd_import",
             ".usda": "usd_import", ".usdc": "usd_import", ".usdz": "usd_import", ".abc": "alembic_import",
             ".fbx": None}


def import_lidar(scene, path):
    """The survey geo imported into a Lidar collection (Blender's own importers, their default axes and units), set
    as scene.survey.lidar. Returns its mesh objects."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in IMPORTERS:
        raise ValueError(f"can't import {os.path.basename(path)}: use {', '.join(sorted(IMPORTERS))}")
    coll = bpy.data.collections.new(workspace.LIDAR_COLLECTION)
    scene.collection.children.link(coll)
    layer = bpy.context.view_layer.layer_collection.children[coll.name]
    bpy.context.view_layer.active_layer_collection = layer
    before = set(bpy.data.objects)
    if ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    else:
        getattr(bpy.ops.wm, IMPORTERS[ext])(filepath=path)
    new = [o for o in bpy.data.objects if o not in before]
    for o in new:                                              # wherever the importer put them: into Lidar only
        if coll not in o.users_collection:
            coll.objects.link(o)
        for c in list(o.users_collection):
            if c != coll:
                c.objects.unlink(o)
    scene.survey.lidar = coll
    return [o for o in new if o.type == "MESH"]


def size(meshes):
    """(faces, [x, y, z] metres) of the meshes' world bounds."""
    corners = [np.array(o.matrix_world) @ np.r_[c[:], 1.0] for o in meshes for c in o.bound_box]
    if not corners:
        return 0, [0.0, 0.0, 0.0]
    P = np.array(corners)[:, :3]
    return sum(len(o.data.polygons) for o in meshes), (P.max(0) - P.min(0)).round(3).tolist()


def build(scene, name, plate, lidar, sensor, focal, fps):
    """(camera, the plate's frame range or None, the lidar's mesh objects, their faces, their size [x, y, z] m): scene
    emptied (the factory cube, light and camera) and made a lineup file's. A camera called name, sensor mm wide and
    focal mm long, with plate (one frame of the sequence) as its background by Load Plate's own function, which sets
    the resolution and frame range; the lidar imported with Blender's own importer into a Lidar collection set as the
    survey lidar; the fps; scene.survey.from_app, so the file shows its first-run message when opened. Raises
    ValueError with what to tell the user."""
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    for store in (bpy.data.meshes, bpy.data.cameras, bpy.data.lights, bpy.data.materials):
        for block in list(store):
            if not block.users:
                store.remove(block)
    data = bpy.data.cameras.new(name)
    data.sensor_fit = "HORIZONTAL"
    data.sensor_width = sensor
    data.lens = focal
    camera = bpy.data.objects.new(name, data)
    scene.collection.objects.link(camera)
    scene.camera = camera
    _image, seq = lineup.load_plate(scene, camera, plate)
    scene.render.fps, scene.render.fps_base = round(fps), round(fps) / fps
    meshes = import_lidar(scene, lidar)
    faces, extent = size(meshes)
    if not faces:
        raise ValueError(f"the lidar has no faces ({os.path.basename(lidar)}): mesh the point cloud first")
    scene.survey.from_app = True
    return camera, seq, meshes, faces, extent
