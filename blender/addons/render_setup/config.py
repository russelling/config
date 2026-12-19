"""Load and validate `facility.json` (pure, no bpy)."""
import json
from dataclasses import dataclass
from pathlib import Path

from . import deadline
from .passes import ENGINE_PASSES
from .paths import BLEND_NAME, LAYER

PASS_KINDS = ("beauty", "utility")
QUALITY_NAMES = ("Draft", "Preview", "Final")
# The resolution choices and the percentage each renders at (Decision 21).
RESOLUTIONS = {"Full": 100, "Half": 50, "Qtr": 25}
# The quality settings each engine module can apply (Decision 15).
QUALITY_SETTINGS = {"CYCLES": ("samples", "noise_threshold", "denoise"),
                    "VRAY": ("noise_threshold", "max_subdivs")}
_BOOL_SETTINGS = ("denoise",)
_INT_SETTINGS = ("samples", "max_subdivs")
# Allowed (minimum, maximum) of the number settings; None: no maximum.
_RANGES = {"samples": (1, None), "max_subdivs": (1, None), "noise_threshold": (0, None)}


class ConfigError(Exception):
    """`facility.json` is missing, unreadable or invalid; the message names the key."""


@dataclass(frozen=True)
class Facility:
    file_name: str
    crypto_depth: int
    passes: dict           # engine -> {"beauty": tuple, "utility": tuple}
    quality: dict          # engine -> {level: {setting: value}}
    shared: tuple = ()         # the shared drive as artists' machines see it (`farm_paths`, Decision 22)
    farm: dict | None = None   # Deadline settings (`deadline.DEFAULTS` with the file's `farm` section over them)


def _get(obj, key, where, kind=None):
    """obj[key], or ConfigError naming `where.key` if absent or not of type `kind`."""
    if not isinstance(obj, dict) or key not in obj:
        raise ConfigError(f"missing key '{where}{key}'")
    value = obj[key]
    if kind is not None and (not isinstance(value, kind) or (kind is int and isinstance(value, bool))):
        raise ConfigError(f"'{where}{key}' must be {kind.__name__}")
    return value


def _str_list(obj, key, where):
    value = _get(obj, key, where, list)
    if not all(isinstance(v, str) for v in value):
        raise ConfigError(f"'{where}{key}' must be a list of strings")
    return value


def _passes(data):
    passes = {}
    for engine, kinds in _get(data, "passes", "", dict).items():
        if engine not in ENGINE_PASSES:
            raise ConfigError(f"'passes.{engine}': unknown engine (known: {sorted(ENGINE_PASSES)})")
        passes[engine] = {}
        for kind in PASS_KINDS:
            ids = _str_list(kinds, kind, f"passes.{engine}.")
            for pass_id in ids:
                if pass_id not in ENGINE_PASSES[engine]:
                    raise ConfigError(f"'passes.{engine}.{kind}': unknown pass id '{pass_id}'")
            if len(set(ids)) != len(ids):
                raise ConfigError(f"'passes.{engine}.{kind}' lists a pass id twice")
            passes[engine][kind] = tuple(ids)
        both = set(passes[engine]["beauty"]) & set(passes[engine]["utility"])
        if both:
            raise ConfigError(f"'passes.{engine}' lists {sorted(both)} in both beauty and utility")
    return passes


def _setting(engine, level, name, value):
    where = f"'quality.{engine}.{level}.{name}'"
    if name not in QUALITY_SETTINGS[engine]:
        raise ConfigError(f"{where}: unknown setting (known: {', '.join(QUALITY_SETTINGS[engine])})")
    if name in _BOOL_SETTINGS:
        if not isinstance(value, bool):
            raise ConfigError(f"{where} must be true or false")
    elif isinstance(value, bool) or not isinstance(value, int if name in _INT_SETTINGS else (int, float)):
        raise ConfigError(f"{where} must be {'an integer' if name in _INT_SETTINGS else 'a number'}")
    else:
        low, high = _RANGES[name]
        if value < low or (high is not None and value > high):
            raise ConfigError(f"{where} must be at least {low}" + (f" and at most {high}" if high else ""))
    return value


def _quality(data, engines):
    quality = {}
    given = _get(data, "quality", "", dict)
    for engine in given:
        if engine not in engines:
            raise ConfigError(f"'quality.{engine}': engine not in 'passes'")
    for engine in engines:
        levels = _get(given, engine, "quality.", dict)
        if sorted(levels) != sorted(QUALITY_NAMES):
            raise ConfigError(f"'quality.{engine}' must have exactly the levels {', '.join(QUALITY_NAMES)}")
        quality[engine] = {level: {name: _setting(engine, level, name, value)
                                   for name, value in _get(levels, level, f"quality.{engine}.", dict).items()}
                           for level in QUALITY_NAMES}
    return quality


def _farm(data):
    """The `farm` section over `deadline.DEFAULTS`; every key is optional."""
    given = data.get("farm", {})
    if not isinstance(given, dict):
        raise ConfigError("'farm' must be an object")
    farm = {key: deadline.DEFAULTS[key] for key in ("priority", "pool", "blender_scripts")}
    for key, kind in (("priority", int), ("pool", str), ("blender_scripts", str)):
        if key in given:
            farm[key] = _get(given, key, "farm.", kind)
    for engine in ENGINE_PASSES:
        farm[engine] = dict(deadline.DEFAULTS[engine])
        mine = given.get(engine, {})
        if not isinstance(mine, dict):
            raise ConfigError(f"'farm.{engine}' must be an object")
        for key in mine:
            if key not in deadline.ENGINE_KEYS:
                raise ConfigError(f"'farm.{engine}.{key}': unknown key (known: {', '.join(deadline.ENGINE_KEYS)})")
            farm[engine][key] = _str_list(mine, key, f"farm.{engine}.") if key == "limits" \
                else _get(mine, key, f"farm.{engine}.", deadline.ENGINE_KEYS[key])
        for key in ("machines", "chunk"):
            if farm[engine][key] < (0 if key == "machines" else 1):
                raise ConfigError(f"'farm.{engine}.{key}' is too small")
    unknown = set(given) - set(farm)
    if unknown:
        raise ConfigError(f"'farm.{sorted(unknown)[0]}': unknown key")
    return farm


def load(path):
    """Read and validate `facility.json` -> Facility. Raises ConfigError."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ConfigError(f"cannot read {path}: {e}") from e
    if isinstance(data, dict) and "layer_types" in data:
        raise ConfigError(f"'layer_types': {path} is from an earlier Render Setup; copy the data folder again "
                          f"from render_setup_data/")
    file_name = _get(data, "file_name", "", str)
    for token in (BLEND_NAME, LAYER):
        if token not in file_name:
            raise ConfigError(f"'file_name' must contain {token}")
    if "/" in file_name or "\\" in file_name:
        raise ConfigError("'file_name' must not contain '/' or '\\'")
    depth = _get(data, "crypto_depth", "", int)
    if not 1 <= depth <= 8:
        raise ConfigError("'crypto_depth' must be 1-8")
    passes = _passes(data)
    shared = tuple(_str_list(data, "shared_folders", "")) if "shared_folders" in data else ()
    return Facility(file_name, depth, passes, _quality(data, passes), shared, _farm(data))
