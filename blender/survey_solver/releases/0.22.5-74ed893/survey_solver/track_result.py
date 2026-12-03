"""The solve file (docs/designs/solve-split.md, The solve file): a run's result, written from the solve engine's own
session (a copy of the lineup file, never saved over it) to its own .blend beside the lineup file, to play and hand
on: the solved camera named as the lineup camera, keyed, the plate in front at half opacity, its per-frame curves, the
spots, the lidar collection's meshes and point clouds, a grid of small markers through the lidar's bounding box, and
the lineups as markers on the lidar: a cone on each pin's point.
"""
import math
import os

import bpy
import numpy as np
from mathutils import Vector

from . import lineup, pick, track_scene
from .solve_track import measures, plates, review, workspace

SPOT_RED_GENERATION = 6    # the spots cloud: generation 0 (cast from a key) green, this many re-seeds on red
SPOT_RADIUS = 0.0125       # metres: each spot's, in the spots cloud
GRID_SPACING = 2.0         # metres between the grid's markers, to start with, unless that would make more than GRID_MAX
GRID_MAX = 20000
GRID_LIMIT = 500000        # the grid's Spacing can't be set finer than makes this many markers...
GRID_FINEST = 0.125        # ...nor finer than this, metres
GRID_SIZE = 0.025          # metres: each marker, across
PIN_CONE = 0.015           # a lineup pin's cone: this tall as a share of the pins' distance from their cameras (the
PIN_CONE_SIDES = 8         # median), half as wide, so they read the same size in frame whatever the shot's scale
MARKER_COLOUR = (0.02, 0.69, 1.0, 1.0)     # the grid's cubes and the lineups' cones glow this, on black: the cyan the
                                           # lineup's overlay draws a lidar point in (draw.GEO, in linear light)


def diagnostics(cam, camera_name, per_frame, runs):
    """What the run did, to scrub: curves keyed per frame on the solved camera (Graph Editor: solve_spots, solve_px,
    solve_gap_cm, solve_generation, solve_focal, solve_patched), and the spots as a point cloud on the lidar, green
    where cast from a key, redder with each re-seed. per_frame: the report's (measures.frame_measures')."""
    for measure in workspace.MEASURES:
        prop = workspace.name(workspace.MEASURE_PROP, measure=measure)
        cam[prop] = 0.0
        pick.key_curves(cam, f'["{prop}"]', per_frame["frames"], [(float(v),) for v in per_frame[measure]],
                        interpolation=1)
    points, gens = measures.spot_points(runs)
    ok = np.all(np.isfinite(points), axis=1)
    t = np.clip(gens[ok] / SPOT_RED_GENERATION, 0, 1)[:, None]
    colours = (1 - t) * np.array([40, 220, 60]) + t * np.array([240, 50, 40])
    track_scene.point_cloud(bpy.context, camera_name, workspace.name(workspace.SPOTS, camera=camera_name),
                            points[ok], colours, SPOT_RADIUS, np.eye(4))


def write_solve_file(scene, source, solved, runs, report, pattern, path, lineups=()):
    """The solve file (docs/designs/solve-split.md, The solve file), written from the solve engine's own session (a
    copy of the lineup file, never saved over it): the solved camera, named as source, keyed, the plate in front at
    half opacity from where the plates were found; its per-frame curves; the spots; the lidar collection's meshes and
    point clouds; the marker grid; the lineups (track.Lineup) as markers on the lidar (lineup_markers); timeline
    markers on the keys, the flagged stretches, the kept bumps and the next steps. Everything else
    is removed and the session saved as path. Returns the grid's (spacing, count), or None."""
    if os.path.abspath(path) == os.path.abspath(bpy.data.filepath):
        raise RuntimeError(f"won't write the solve file over the lineup file ({path})")
    frames = sorted(solved)
    track_scene.clear_run_objects(source.name)                 # an old in-session run's clouds
    cam = track_scene.ensure_solve_camera(source)
    cams = [solved[f][0] for f in frames]
    pick.write_keys(cam, frames, [c.R for c in cams], [c.C for c in cams], [pick.lens_mm(scene, cam, c.f) for c in cams])
    diagnostics(cam, source.name, report["per_frame"], runs)
    spots = bpy.data.objects.get(workspace.name(workspace.SPOTS, camera=source.name))
    image = cam.data.survey.plate
    if image is not None:                                     # the plate where it was found, in front at half
        image.filepath = os.path.join(os.path.dirname(plates.path(pattern, frames[0])), os.path.basename(image.filepath))
        bg = lineup.show_plate(cam, image, lineup.sequence_range(image.filepath))
        bg.show_background_image = True
        bg.display_depth = "FRONT"
        bg.alpha = lineup.PLATE_OPACITY
    # The lineup camera out, the solved one takes its name; nothing but the solve left
    name, data = source.name, source.data
    bpy.data.objects.remove(source)
    if data.users == 0:
        bpy.data.cameras.remove(data)
    cam.name = cam.data.name = name
    cam.data.survey.source = None
    scene.camera = cam
    lidar = scene.survey.lidar
    keep = {cam, spots} | {o for o in (lidar.all_objects if lidar else ()) if o.type in ("MESH", "POINTCLOUD")}
    for obj in list(bpy.data.objects):
        if obj not in keep:
            bpy.data.objects.remove(obj)
    if lidar is not None and lidar not in scene.collection.children_recursive:
        scene.collection.children.link(lidar)
    grid = marker_grid(scene, name, [o for o in keep if o not in (cam, spots)])
    lineup_markers(scene, name, lineups)
    if spots is not None:                                     # there to look at, not in the way: the eye in the Outliner
        for layer in scene.view_layers:
            spots.hide_set(True, view_layer=layer)
    for m in list(scene.timeline_markers):
        scene.timeline_markers.remove(m)
    marks = [(k["frame"], f"lineup {k['frame']}") for k in report["keys"]]
    marks += [(a, review.marker_label(a, b, label)) for a, b, label in review.flag_ranges(
        [f["frame"] for f in report["flags"]], {f: (n, px) for f, (_c, n, px) in solved.items()})]
    marks += [(b["from"], review.marker_label(b["from"], b["to"], f"{review.BUMP}, spots at {b['where'][0]:.0%}, "
                                                                 f"{b['where'][1]:.0%}"))
              for b in report["bumps"] if b["action"] == "kept" and b["where"]]
    marks += [(s["frame"], s["text"]) for s in report["next_steps"]]
    for frame, label in marks:
        scene.timeline_markers.new(label, frame=frame)
    scene.name = workspace.name(workspace.SOLVE_SCENE, label=workspace.shot_label(bpy.data.filepath, name))
    bpy.data.orphans_purge(do_local_ids=True, do_linked_ids=True, do_recursive=True)
    look_through_camera()
    bpy.ops.wm.save_as_mainfile(filepath=path, relative_remap=True)
    return grid


def grid_count(lo, hi, ground, spacing):
    """How many markers a grid spacing apart has through the box lo-hi, none below ground: on whole multiples of the
    spacing in x, y and z. The node tree (marker_grid) counts the same way."""
    n = [math.ceil(hi[i] / spacing) - math.floor(lo[i] / spacing) + 1 for i in range(2)]
    return math.prod(n + [math.ceil(hi[2] / spacing) - math.ceil(ground / spacing) + 1])


def marker_grid(scene, camera_name, lidar):
    """Small markers through the lidar's bounding box, on whole multiples of the spacing in x, y and z (so the same
    place every run), none below the ground (z = 0, or the lidar's bottom): fixed points to judge the track against.
    One object with a geometry-nodes modifier, named as the object, whose panel has Spacing and Marker Size: change
    them in the solve file and the grid follows, with no new solve. Each marker is an instanced cube (thousands of
    empties made the Outliner and the viewport slow) with one material, named as the object: a Principled BSDF,
    black, that emits MARKER_COLOUR (so the markers read the same whatever lights the scene); the solid view shows
    them that colour too. The spacing starts at GRID_SPACING, doubled until there are at most GRID_MAX, and can't be
    set finer than makes GRID_LIMIT. (spacing, count), or None without lidar."""
    corners = [o.matrix_world @ Vector(c) for o in lidar for c in o.bound_box]
    if not corners:
        return None
    lo = [min(c[i] for c in corners) for i in range(3)]
    hi = [max(c[i] for c in corners) for i in range(3)]
    ground = max(lo[2], 0.0) if hi[2] > 0 else lo[2]          # z = 0, or the lidar's bottom if it's all above
    spacing = GRID_SPACING
    while grid_count(lo, hi, ground, spacing) > GRID_MAX:
        spacing *= 2
    finest = spacing
    while grid_count(lo, hi, ground, finest / 2) <= GRID_LIMIT and finest > GRID_FINEST:
        finest /= 2
    name = workspace.name(workspace.GRID, camera=camera_name)
    material = _glow(name, MARKER_COLOUR)
    obj = bpy.data.objects.new(name, bpy.data.meshes.new(name))
    obj.data.materials.append(material)
    scene.collection.objects.link(obj)
    obj.modifiers.new(name, "NODES").node_group = _grid_nodes(name, lo, hi, ground, spacing, finest, material)
    return spacing, grid_count(lo, hi, ground, spacing)


def _glow(name, colour):
    """A material that reads the same whatever lights the scene: a Principled BSDF, black, emitting colour, which is
    its colour in the solid view too."""
    material = bpy.data.materials.new(name)
    material.diffuse_color = colour
    shader = next(n for n in material.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    shader.inputs["Base Color"].default_value = (0.0, 0.0, 0.0, 1.0)
    shader.inputs["Emission Color"].default_value = colour
    shader.inputs["Emission Strength"].default_value = 1.0
    return material


def lineup_markers(scene, camera_name, lineups):
    """The lineups as geometry, to judge the solve against what was lined up without the lineup's pins and lines in
    the way (docs/designs/solve-split.md, The solve file): a collection named as workspace.LINEUPS holding an object
    a lineup (workspace.LINEUP), with a cone standing on each of its pins' lidar points, tip down on the point, and a
    bar along each lidar edge a line was drawn on. Through the solved camera a cone's tip should sit on the feature
    its pin was clicked on, on the lineup's frame and every other. Lines along a world axis have no place on the
    lidar and aren't shown. Every cone is PIN_CONE of the pins' median distance from their cameras tall. Returns the
    number of pins marked, or None with no lineups."""
    depths = [np.linalg.norm(np.asarray(ln.points, float).reshape(-1, 3) - ln.C, axis=1) for ln in lineups]
    depths = np.concatenate(depths) if depths else np.zeros(0)
    if not len(depths) and not any(ln.edge_lines for ln in lineups):
        return None
    tall = PIN_CONE * (float(np.median(depths)) if len(depths) else 5.0)
    turn = np.linspace(0, 2 * np.pi, PIN_CONE_SIDES, endpoint=False)
    ring = np.c_[np.cos(turn), np.sin(turn), np.zeros(PIN_CONE_SIDES)]
    cone = np.r_[np.zeros((1, 3)), ring * tall / 4 + [0.0, 0.0, tall]]           # the tip, then the rim above it
    n = PIN_CONE_SIDES
    cone_faces = [[0, 1 + i, 1 + (i + 1) % n] for i in range(n)] + [list(range(n, 0, -1))]
    collection = bpy.data.collections.new(workspace.name(workspace.LINEUPS, camera=camera_name))
    scene.collection.children.link(collection)
    material = _glow(collection.name, MARKER_COLOUR)
    for ln in lineups:
        verts, faces = [], []
        for point in np.asarray(ln.points, float).reshape(-1, 3):
            faces += [[len(verts) + i for i in face] for face in cone_faces]
            verts += list(cone + point)
        for _a, _b, p1, p2 in ln.edge_lines or ():               # a bar, square in section, from end to end
            p1, p2 = np.asarray(p1, float), np.asarray(p2, float)
            along = (p2 - p1) / max(np.linalg.norm(p2 - p1), 1e-9)
            side = np.cross(along, [0.0, 0.0, 1.0] if abs(along[2]) < 0.9 else [1.0, 0.0, 0.0])
            side /= np.linalg.norm(side)
            up, r, k = np.cross(side, along), tall / 16, len(verts)
            verts += [p + r * (sx * side + sy * up) for p in (p1, p2) for sx, sy in ((1, 1), (-1, 1), (-1, -1), (1, -1))]
            faces += [[k + i, k + (i + 1) % 4, k + 4 + (i + 1) % 4, k + 4 + i] for i in range(4)]
            faces += [[k + 3, k + 2, k + 1, k], [k + 4, k + 5, k + 6, k + 7]]
        if not verts:
            continue
        name = workspace.name(workspace.LINEUP, camera=camera_name, frame=ln.frame)
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata([tuple(v) for v in verts], [], faces)
        mesh.materials.append(material)
        collection.objects.link(bpy.data.objects.new(name, mesh))
    return int(len(depths))


def _grid_nodes(name, lo, hi, ground, spacing, finest, material):
    """The grid's node tree: inputs Spacing (never finer than finest) and Marker Size; the box (lo, hi, ground) is
    held in it. A point per marker, placed from its index, a cube instanced on each."""
    tree = bpy.data.node_groups.new(name, "GeometryNodeTree")
    tree.is_modifier = True
    tree.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    for label, value, least, most in (("Spacing", spacing, finest, 1000.0), ("Marker Size", GRID_SIZE, 0.001, 10.0)):
        sock = tree.interface.new_socket(label, in_out="INPUT", socket_type="NodeSocketFloat")
        sock.subtype = "DISTANCE"
        sock.default_value, sock.min_value, sock.max_value = value, least, most
    made = []

    def node(kind, **props):
        n = tree.nodes.new(kind)
        for key, value in props.items():
            setattr(n, key, value)
        n.location = (200 * (len(made) % 8), -180 * (len(made) // 8))
        made.append(n)
        return n

    def put(socket, value):
        if isinstance(value, bpy.types.NodeSocket):
            tree.links.new(value, socket)
        else:
            socket.default_value = value

    def maths(op, a, b=0.0):
        n = node("ShaderNodeMath", operation=op)
        put(n.inputs[0], a), put(n.inputs[1], b)
        return n.outputs[0]

    def vector(op, a, b=(0.0, 0.0, 0.0)):
        n = node("ShaderNodeVectorMath", operation=op)
        put(n.inputs[0], a), put(n.inputs[1], b)
        return n.outputs[0]

    def scaled(v, by):
        n = node("ShaderNodeVectorMath", operation="SCALE")
        put(n.inputs[0], v), put(n.inputs["Scale"], by)
        return n.outputs[0]

    def parts(v):
        n = node("ShaderNodeSeparateXYZ")
        put(n.inputs[0], v)
        return n.outputs

    given = node("NodeGroupInput")
    step = maths("MAXIMUM", given.outputs["Spacing"], finest)
    per = maths("DIVIDE", 1.0, step)
    # z's first step is the ground rounded up: ceil(g) = -floor(-g), so the box's low corner goes in with -ground
    first = vector("MULTIPLY", vector("FLOOR", scaled((lo[0], lo[1], -ground), per)), (1.0, 1.0, -1.0))
    last = vector("CEIL", scaled(tuple(hi), per))
    count = parts(vector("ADD", vector("SUBTRACT", last, first), (1.0, 1.0, 1.0)))
    index = node("GeometryNodeInputIndex").outputs[0]
    layer = maths("MULTIPLY", count[0], count[1])
    in_layer = maths("FLOORED_MODULO", index, layer)
    at = node("ShaderNodeCombineXYZ")
    put(at.inputs[0], maths("FLOORED_MODULO", in_layer, count[0]))
    put(at.inputs[1], maths("FLOOR", maths("DIVIDE", in_layer, count[0])))
    put(at.inputs[2], maths("FLOOR", maths("DIVIDE", index, layer)))
    points = node("GeometryNodePoints")
    put(points.inputs["Count"], maths("MULTIPLY", layer, count[2]))
    put(points.inputs["Position"], scaled(vector("ADD", at.outputs[0], first), step))
    cube = node("GeometryNodeMeshCube")
    side = node("ShaderNodeCombineXYZ")
    for i in range(3):
        put(side.inputs[i], given.outputs["Marker Size"])
    put(cube.inputs["Size"], side.outputs[0])
    paint = node("GeometryNodeSetMaterial")
    put(paint.inputs["Geometry"], cube.outputs["Mesh"])
    paint.inputs["Material"].default_value = material
    place = node("GeometryNodeInstanceOnPoints")
    put(place.inputs["Points"], points.outputs[0])
    put(place.inputs["Instance"], paint.outputs["Geometry"])
    put(node("NodeGroupOutput").inputs[0], place.outputs["Instances"])
    return tree


def look_through_camera():
    """Every 3D view in the file's screens looks through the scene camera, so the solve file opens on the solved
    camera (from bpy.data.screens: a background run has no windows)."""
    for screen in bpy.data.screens:
        for area in screen.areas:
            for space in area.spaces:
                if space.type == "VIEW_3D" and space.region_3d is not None:
                    space.region_3d.view_perspective = "CAMERA"
