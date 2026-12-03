"""What every engine does first (docs/designs/solve-split.md, The pieces): the add-on imported from the folder this
file is in, registered, its arguments read. An engine runs as

    <blender> -b --factory-startup --python-exit-code 1 [<file.blend>] --python <add-on>/engines/<name>.py -- <args>

so it works however the add-on is installed, enabled or not, without the user's preferences."""
import os
import sys

ADDON = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


def boot():
    """The add-on package, imported from beside this file and registered."""
    parent = os.path.dirname(ADDON)
    if parent not in sys.path:
        sys.path.insert(0, parent)
    import survey_solver
    survey_solver.register()
    return survey_solver


def argv():
    """The engine's own arguments: everything after Blender's `--`."""
    return sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
