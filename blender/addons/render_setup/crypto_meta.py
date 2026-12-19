"""V-Ray's Cryptomatte metadata for utility EXRs, and empty passes (needs bpy and OpenImageIO; Decision 14).

V-Ray for Blender passes Cryptomatte pixels into Blender but no `cryptomatte/<key>/...` header entries, so Nuke
cannot make mattes. After the compositor has written a frame, each render layer's utility EXR is rewritten with
the entries for `CryptoObject` (object names) and `CryptoMaterial` (material names) on every part header
(`frame_files.finish` finds the files this frame wrote and rewrites them). The names are collected once per
render job (`handlers.py`), not per frame.
"""
import bpy

from . import apply, cryptomatte, exr
from .exr import part_specs  # also importable from here
from .passes import CRYPTO_PREFIX

OBJECT, MATERIAL = CRYPTO_PREFIX["crypto_object"], CRYPTO_PREFIX["crypto_material"]
CRYPTO_ITEM = "Crypto"                  # File Output items and EXR parts `CryptoObject00`, `CryptoMaterial01`, ...
FIRST_RANK_LAYER = "00"                 # the only Cryptomatte parts `empty_passes` examines (Decision 14e)
# V-Ray's names that are not Blender datablock names (V-Ray for Blender 7.40 source):
DEFAULT_MATERIAL = "DEFAULT_MATERIAL"   # scene_name of the material of objects without one (mtl_export.py:285)
GEOMETRY_TYPES = {"MESH", "CURVE", "SURFACE", "META", "FONT", "CURVES", "POINTCLOUD", "VOLUME"}


def has_crypto(scene):
    """True if a utility File Output Apply made writes Cryptomatte (an item named `Crypto...`)."""
    return any(item.name.startswith(CRYPTO_ITEM) for node in apply.file_outputs(scene, ("utility",))
               for item in node.file_output_items)


# --- which names -----------------------------------------------------------------------------------------------

def _vray_instancer_name(parent):
    """V-Ray's Node name for an instancer (`instancer@<unique id>`, lib/names.py Names.instancer), if known."""
    uid = getattr(getattr(parent.original, "vray", None), "unique_id", "")
    return f"instancer@{uid}" if uid else None


def layer_depsgraphs(scene):
    """The depsgraphs to read evaluated instances from. None is ever updated here: in an interactive render the
    handlers run on the render thread, and a view layer's depsgraph may be the one the UI is using.

    Depsgraphs Blender already has are read as they are (interactive: at least the one of the view layer a
    window shows). Only in background mode, where there is no UI, a rendering view layer without a depsgraph
    gets one (new and evaluated).
    """
    found = []
    for vl in scene.view_layers:
        dg = vl.depsgraph
        if dg is None and vl.use and bpy.app.background:
            with bpy.context.temp_override(scene=scene, view_layer=vl):
                dg = bpy.context.evaluated_depsgraph_get()
        if dg is not None:
            found.append(dg)
    return found


def missing_depsgraphs(scene):
    """Render layers without a depsgraph, whose instances `scene_names` cannot see; [] in background mode,
    where `layer_depsgraphs` makes them."""
    if bpy.app.background:
        return []
    return [vl.name for vl in scene.view_layers if vl.use and vl.depsgraph is None]


def scene_names(scene, depsgraphs=None):
    """{layer name: names} for the manifests. A superset is harmless; a missing name cannot be picked in Nuke.

    Objects: every object in the scene and every evaluated instance in `depsgraphs` (default:
    `layer_depsgraphs`): the instanced object, its instancer and V-Ray's instancer Node name. Materials: those
    on the objects' and instances' material slots, plus V-Ray's `DEFAULT_MATERIAL` if geometry has none.
    Walks every instance, so call it once per render job, not per frame.
    """
    objects = {o.name for o in scene.objects}
    materials = set()

    def add_slots(obj):
        mats = [s.material.name for s in obj.material_slots if s.material is not None]
        materials.update(mats)
        if obj.type in GEOMETRY_TYPES and not mats:
            materials.add(DEFAULT_MATERIAL)

    for obj in scene.objects:
        add_slots(obj)
    for dg in layer_depsgraphs(scene) if depsgraphs is None else depsgraphs:
        for inst in dg.object_instances:
            obj = inst.object
            objects.add(obj.name)
            add_slots(obj)
            if inst.is_instance and inst.parent is not None:
                objects.add(inst.parent.name)
                if (name := _vray_instancer_name(inst.parent)) is not None:
                    objects.add(name)
    return {OBJECT: sorted(objects), MATERIAL: sorted(materials)}


# --- the entries -----------------------------------------------------------------------------------------------

def attributes(path, names):
    """(layers, entries): the layers of `names` ({`CryptoObject`: [names]}) that the EXR `path` has parts for,
    and their Cryptomatte header entries; ([], {}) if none."""
    part_names = [s.get_string_attribute("name") for s in part_specs(path)]
    layers = [layer for layer in names if any(p.startswith(layer) for p in part_names)]
    entries = {}
    for layer in layers:
        entries.update(cryptomatte.metadata(layer, names[layer]))
    return layers, entries


def add_metadata(path, names):
    """Rewrite the EXR `path` with Cryptomatte entries for each layer in `names` that the file has parts for.
    Existing `cryptomatte/` entries are replaced; pixels and parts are unchanged. A file without Cryptomatte
    parts is left alone. Returns the layer names added."""
    layers, entries = attributes(path, names)
    if entries:
        exr.rewrite(path, entries, erase_prefix="cryptomatte/")
    return layers


# --- empty passes (Decision 14e) -------------------------------------------------------------------------------

def empty_passes(path):
    """Names of the parts of the EXR `path` whose pixels are all zero. Alpha is not counted in a four-channel
    part; Cryptomatte parts other than `...00` are not examined (higher ranks are empty wherever fewer objects
    overlap)."""
    import OpenImageIO as oiio

    empty = []
    for i, spec in enumerate(part_specs(path)):
        name = spec.get_string_attribute("name")
        if name.startswith(CRYPTO_ITEM) and not name.endswith(FIRST_RANK_LAYER):
            continue
        pixels = oiio.ImageBuf(str(path), i, 0).get_pixels(oiio.FLOAT)
        if pixels is None:
            raise OSError(f"{path} part {name}: cannot read pixels")
        if not (pixels[..., :3] if spec.nchannels == 4 else pixels).any():
            empty.append(name)
    return empty
