"""Preset tree on disk: presets/<engine>/<slug(login)>/<slug(name)>.json (pure, no bpy).

The user folder is the login run through `slug()` (lower case, `_` for other characters).
"""
import getpass
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .config import QUALITY_NAMES
from .passes import ENGINE_PASSES

FACILITY_USER = "facility"


class PresetError(Exception):
    """A preset cannot be read or saved (reserved user, empty name, bad file)."""


class PresetExists(PresetError):
    """The preset file exists and overwrite was not allowed."""


@dataclass(frozen=True)
class Preset:
    engine: str      # "VRAY" or "CYCLES"
    user: str
    name: str
    layers: tuple    # view layer names to switch on
    utility: tuple   # utility pass ids to tick
    quality: str | None
    path: Path


def current_user():
    return getpass.getuser().lower()


def slug(name):
    """Lower case, runs of other characters -> `_`, trimmed of `_`."""
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def _str_list(value):
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _read(path, engine, user):
    """Preset from a file: `{"name", "layers": [str, ...] (not empty), "utility": [str, ...], "quality"
    (optional)}`. PresetError for an unreadable file and for any other content (every earlier format)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise PresetError(f"cannot read preset {path}: {e}") from e
    name = data.get("name", path.stem) if isinstance(data, dict) else None
    if (not isinstance(name, str) or not _str_list(data.get("layers")) or not data["layers"]
            or not _str_list(data.get("utility")) or data.get("quality", QUALITY_NAMES[0]) not in QUALITY_NAMES):
        raise PresetError(f"{path}: old preset format, save it again")
    return Preset(engine, user, name, tuple(data["layers"]), tuple(data["utility"]), data.get("quality"), path)


def tree(data_dir):
    """({ENGINE: {user: [Preset]}}, skipped): `facility` first, then users alphabetically. Files that cannot be
    read (old formats included) are left out; `skipped` has the PresetError message of each."""
    result, skipped = {}, []
    for engine in sorted(ENGINE_PASSES):
        users = {}
        engine_dir = Path(data_dir) / "presets" / engine.lower()
        for user_dir in sorted(p for p in engine_dir.glob("*") if p.is_dir() and not p.name.startswith(".")):
            found = []
            for file in sorted(user_dir.glob("*.json")):
                try:
                    found.append(_read(file, engine, user_dir.name))
                except PresetError as e:
                    skipped.append(str(e))
            if found:
                users[user_dir.name] = sorted(found, key=lambda p: p.name.lower())
        if users:
            result[engine] = dict(sorted(users.items(), key=lambda kv: (kv[0] != FACILITY_USER, kv[0])))
    return result, skipped


def load(path):
    """The preset in `path` (presets/<engine>/<user>/<slug>.json). Raises PresetError."""
    path = Path(path)
    engine = path.parent.parent.name.upper()
    if engine not in ENGINE_PASSES:
        raise PresetError(f"{path} is not under a known engine folder")
    return _read(path, engine, path.parent.name)


def match(preset, view_layer_names):
    """(on, missing): the preset's view layers the scene has and those it lacks, in preset order. Names match
    exactly, case included."""
    names = set(view_layer_names)
    return [n for n in preset.layers if n in names], [n for n in preset.layers if n not in names]


def preset_path(data_dir, engine, user, name):
    """Where `save` writes the preset `name` of `user` for `engine` (no checks)."""
    return Path(data_dir) / "presets" / engine.lower() / slug(user) / f"{slug(name)}.json"


def save(data_dir, engine, user, name, layers, utility, quality, overwrite):
    """Write presets/<engine>/<user>/<slug>.json and return its path. Raises PresetError / PresetExists."""
    engine = engine.upper()
    user_dir = slug(user)
    if engine not in ENGINE_PASSES:
        raise PresetError(f"unknown engine '{engine}'")
    if not user_dir or user_dir == FACILITY_USER:
        raise PresetError("presets cannot be saved under the reserved user 'facility'" if user_dir
                          else "no user name")
    for key, value in (("layers", layers), ("utility", utility)):
        if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) for v in value):
            raise PresetError(f"'{key}' must be a list of strings")
    if not layers:
        raise PresetError("no view layer is switched on for rendering")
    if quality not in QUALITY_NAMES:
        raise PresetError(f"unknown quality '{quality}' (known: {', '.join(QUALITY_NAMES)})")
    file_stem = slug(name)
    if not file_stem:
        raise PresetError("the preset name needs letters or digits")
    path = preset_path(data_dir, engine, user, name)
    if path.exists() and not overwrite:
        raise PresetExists(f"{path} exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    text = json.dumps({"name": name.strip(), "layers": list(layers), "utility": list(utility), "quality": quality},
                      indent=2)
    tmp.write_text(text + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path
