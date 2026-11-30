"""The app's settings, per user (QSettings): Blender's executable, the add-on folder, recent shots."""
import os

from PySide6.QtCore import QSettings

from . import blender

RECENT = 12


def _store():
    return QSettings("AuraFX", "Survey Solver")


def get(key, default=""):
    value = _store().value(key, default)
    return value if value is not None else default


def put(key, value):
    _store().setValue(key, value)


def blender_path():
    """The Blender set in Settings, else the newest found in the usual places."""
    found = blender.candidates()
    return get("blender") or (found[0] if found else "")


def addon_folder(blender_exe):
    """The add-on folder set in Settings, else the one beside the app (its own release's), else the one in that
    Blender's user add-ons."""
    set_ = get("addon") or blender.beside_app()
    if set_:
        return set_
    v = blender.version(blender_exe) if blender_exe else None
    return (blender.default_addon(v) if v else None) or ""


def recent():
    value = get("recent", [])
    if isinstance(value, str):
        value = [value]
    return [p for p in value if os.path.exists(p)]


def add_recent(blend):
    blend = os.path.abspath(blend)
    put("recent", ([blend] + [p for p in recent() if os.path.normcase(p) != os.path.normcase(blend)])[:RECENT])
