"""Cycles: switch on the passes `passes.CYCLES` describes on the artist's view layers (needs bpy)."""
import json

import bpy

from .. import passes
from . import AO_DISTANCE, set_quality as set_level

# The original AO distance is kept on the world itself, so it survives a rename of the world.
ORIGINAL_KEY = "render_setup_ao_distance"
# On each render layer: JSON {"passes": [pass ids whose flag Apply turned on], "depth": original Cryptomatte
# depth} (Decision 7). Kept on the view layer, so it survives a rename.
RECORD_KEY = "render_setup_saved"
# Quality setting -> scene data paths (Decision 15); `noise_threshold` also switches adaptive sampling on.
QUALITY = {"samples": ("cycles.samples",), "noise_threshold": ("cycles.adaptive_threshold",),
           "denoise": ("cycles.use_denoising",), "resolution_percentage": ("render.resolution_percentage",)}
QUALITY_EXTRAS = {"noise_threshold": {"cycles.use_adaptive_sampling": True}}

ID = "CYCLES"
LABEL = "Cycles"
SAVED_KEY = None          # records nothing in `saved` (the originals live on the world and the view layers)


def available():
    return True


def set_engine(scene):
    scene.render.engine = "CYCLES"


def _flag(view_layer, pass_id):
    """(owner, attribute) of the pass flag."""
    cp = passes.CYCLES[pass_id]
    return (view_layer.cycles if cp.on_cycles else view_layer), cp.attr


def _set_ao_distance(scene):
    """World AO distance for the AO pass; returns the notes Apply shows. The scene has a world (Apply made one)."""
    world = scene.world
    if ORIGINAL_KEY not in world:
        world[ORIGINAL_KEY] = world.light_settings.distance
    world.light_settings.distance = AO_DISTANCE
    notes = [f"World '{world.name}' AO distance set to {AO_DISTANCE:g} m."]
    if world.users > 1:
        notes.append(f"World '{world.name}' is shared with another scene; its AO distance changed too.")
    if scene.cycles.use_fast_gi:
        notes.append("Fast GI is on and uses the same world distance.")
    return notes


def enable_passes(scene, layers, crypto_depth, record):
    """Switch on `layers` ({view layer name: [pass ids]}), recording on each view layer the flags that were off.

    Returns ({view layer: {pass id: [socket names]}}, notes). `record` is not used.
    """
    clear(scene)
    result = {}
    for vl_name, ids in layers.items():
        vl = scene.view_layers[vl_name]
        turned_on = [p for p in ids if not getattr(*_flag(vl, p))]
        vl[RECORD_KEY] = json.dumps({"passes": turned_on, "depth": vl.pass_cryptomatte_depth})
        vl.pass_cryptomatte_depth = crypto_depth
        result[vl_name] = {}
        for pass_id in ids:
            setattr(*_flag(vl, pass_id), True)
            result[vl_name][pass_id] = list(passes.CYCLES[pass_id].sockets or passes.crypto_sockets(
                passes.CRYPTO_PREFIX[pass_id], crypto_depth))
        vl.update_render_passes()
    notes = _set_ao_distance(scene) if any("ao" in ids for ids in layers.values()) else []
    if scene.render.use_motion_blur and any(passes.MOTION in ids for ids in layers.values()):
        notes.append("Motion blur is on, so Cycles writes empty motion vectors: turn motion blur off to get them")
    return result, notes


def _read_record(text):
    """(pass ids, depth) from a record, or None if it cannot be read."""
    try:
        record = json.loads(text)
        ids, depth = record["passes"], record["depth"]
    except (TypeError, ValueError, KeyError):
        return None
    if not isinstance(ids, list) or not all(isinstance(p, str) for p in ids) or type(depth) is not int:
        return None
    return ids, depth


def clear(scene):
    """On every view layer with a record: turn off the flags Apply turned on, put the Cryptomatte depth back and
    delete the record. An unreadable record is deleted without changing a flag; unknown pass ids are skipped.
    The world AO distance goes back too, so a re-apply without `ao` leaves the artist's distance."""
    _restore_ao_distance()
    for vl in scene.view_layers:
        if RECORD_KEY not in vl:
            continue
        found = _read_record(vl[RECORD_KEY])
        del vl[RECORD_KEY]
        if found is None:
            print(f"Render Setup: view layer '{vl.name}': unreadable pass record deleted; no pass changed")
            continue
        ids, depth = found
        for pass_id in ids:
            if pass_id in passes.CYCLES:
                setattr(*_flag(vl, pass_id), False)
        vl.pass_cryptomatte_depth = depth
        vl.update_render_passes()


def _restore_ao_distance():
    """Put back the AO distance of every world `enable_passes` changed (found by the key stored on the world)."""
    for world in bpy.data.worlds:
        if ORIGINAL_KEY in world and not world.library:
            world.light_settings.distance = world[ORIGINAL_KEY]
            del world[ORIGINAL_KEY]


def restore(scene, saved):
    """Put back the AO distance (`clear` normally has already)."""
    _restore_ao_distance()
    return []


def check(scene):
    return []


def set_quality(scene, settings, record):
    """Set the quality settings ({setting: value}, Decision 15); each original is recorded first."""
    return set_level(scene, LABEL, QUALITY, settings, record, QUALITY_EXTRAS)
