"""Render engines: each module applies `passes.py` to Blender for one engine. Imported only when used."""
import importlib
from dataclasses import dataclass

from ..passes import ENGINE_PASSES


WORLD_NAME = "RS_World"     # the world Apply makes if the scene has none (and V-Ray's copy of an artist's world)
OWNED_KEY = "render_setup_owned"    # custom property on a world Render Setup made; such a world may be edited
NODE_PREFIX = "RS "         # nodes this add-on owns: compositor nodes and V-Ray channel / source nodes
AO_DISTANCE = 1.0           # metres: the AO pass radius both engines use

# Engine module contract: ID, LABEL, SAVED_KEY, available(), set_engine(scene), enable_passes(scene, layers,
# crypto_depth, record) -> (sockets, notes), clear(scene), restore(scene, saved) -> notes, check(scene) -> [Issue],
# set_quality(scene, settings, record) -> notes.
# `restore` pops from `saved` what it put back and leaves what it could not (e.g. V-Ray settings while the V-Ray
# add-on is disabled), so a later Remove can still restore them. `set_quality` sets the settings of one quality
# level ({setting: value}, Decision 15) through the module's `QUALITY` table with the shared `set_quality` below,
# which records each original under ("quality", path).


class EngineError(Exception):
    """Unknown engine id, or an engine module that cannot be loaded."""


@dataclass(frozen=True)
class Issue:
    """A scene problem for an engine: `group` is "converted"; `objects` are datablock names."""
    group: str
    message: str
    objects: tuple = ()


def ids():
    """Engine ids the facility config knows (not all need be implemented yet)."""
    return tuple(sorted(ENGINE_PASSES))


def get(engine_id):
    """The engine module for `engine_id` ("CYCLES", "VRAY"), imported on first use. Raises EngineError."""
    if engine_id not in ENGINE_PASSES:
        raise EngineError(f"unknown engine '{engine_id}' (known: {', '.join(ids())})")
    name = f"{__name__}.{engine_id.lower()}"
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as e:
        if e.name != name:
            raise
        raise EngineError(f"engine '{engine_id}' is not available: {name.replace('.', '/')}.py is not built yet") from e


def path_target(scene, path):
    """(owner, attribute) of a data path relative to the scene ("cycles.samples"), or None if it does not resolve
    (e.g. a V-Ray setting while the V-Ray add-on is disabled)."""
    *parts, attr = path.split(".")
    owner = scene
    for part in parts:
        owner = getattr(owner, part, None)
        if owner is None:
            return None
    return (owner, attr) if hasattr(owner, attr) else None


def set_paths(scene, values, record):
    """Set {scene data path: value}, recording each original with `record(("quality", path), original)` first.
    Raises EngineError for a path that does not resolve."""
    for path, value in values.items():
        target = path_target(scene, path)
        if target is None:
            raise EngineError(f"setting '{path}' not found on the scene")
        record(("quality", path), getattr(*target))
        setattr(*target, value)


def set_quality(scene, label, table, settings, record, extras=None):
    """Set one quality level's settings ({setting: value}, Decision 15) through `table` (setting -> scene data
    paths); `extras` ({setting: {path: value}}) are set too when their setting is. Each original is recorded
    first (`set_paths`). Returns a note for each setting the table lacks, which is not applied."""
    values = {}
    for name, value in settings.items():
        if name in table:
            values.update(dict.fromkeys(table[name], value))
            values.update((extras or {}).get(name, {}))
    set_paths(scene, values, record)
    return [f"{label} quality setting '{name}' not applied" for name in settings if name not in table]
