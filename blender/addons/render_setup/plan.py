"""Turn the facility config, the render layers, the utility ticks, the quality and the output folder into a plan
of what Apply builds (pure, no bpy)."""
from dataclasses import dataclass

from . import paths
from .config import QUALITY_NAMES, RESOLUTIONS
from .passes import ALWAYS

DEEP_ENGINE = "VRAY"       # the only engine that writes deep files


class PlanError(Exception):
    """A render layer name that cannot be used, no render layers, an unknown quality, or an engine the facility
    has no passes for; the message is shown to the artist."""


@dataclass(frozen=True)
class LayerPlan:
    view_layer: str
    beauty_passes: tuple       # pass ids, `rgba` first
    utility_passes: tuple      # `alpha` first; empty if no utility layer is ticked
    beauty_out: tuple          # (directory, file_name) templates
    utility_out: tuple | None  # None if no utility layer is ticked
    custom_out: tuple = ()     # the utility file again: also made for custom passes alone (Decision 19)


@dataclass(frozen=True)
class Plan:
    engine: str
    crypto_depth: int
    shot: str                  # shot and task of a guessed output folder; "" when it was set by hand
    task: str
    layers: tuple
    preview: str
    quality: dict              # setting -> value: the chosen level's (Decision 15) and the resolution (Decision 21)
    deep_out: tuple | None = None   # V-Ray's (directory, file name) for the deep files; None: no deep


def utility_passes(facility, engine, ticked):
    """The utility pass ids to write: the engine's `utility` list in facility order, restricted to `ticked`;
    all of it when `ticked` is None (nothing stored). Ids the engine lacks are ignored (Decision 4)."""
    offered = facility.passes[engine]["utility"]
    return offered if ticked is None else tuple(p for p in offered if p in ticked)


def _check_names(layers):
    if not layers:
        raise PlanError("No view layer is switched on for rendering.")
    for name in layers:
        try:
            paths.check_layer_name(name)
        except paths.PathError as e:
            raise PlanError(f"{e} Rename it in Blender.") from e
    lower = {}
    for name in layers:
        other = lower.setdefault(name.lower(), name)
        if other != name:
            raise PlanError(f"View layers '{other}' and '{name}' differ only in case, so their folders would be "
                            f"the same on macOS and Windows. Rename one in Blender.")
    for suffix, kind in ((paths.UTIL_SUFFIX.lower(), "utility"), (paths.DEEP_SUFFIX.lower(), "deep")):
        for name in layers:
            low = name.lower()
            if low.endswith(suffix) and low[:-len(suffix)] in lower:
                raise PlanError(f"View layer '{name}' has the name of the {kind} folder of view layer "
                                f"'{lower[low[:-len(suffix)]]}'. Rename it in Blender.")


def build(facility, engine, layers, utility, quality, root, deep=False, resolution="Full"):
    """Plan for the render layers `layers` (view layer names), the utility ticks `utility` (pass ids, or None
    for nothing stored) and the quality level `quality`, writing under `root` (paths.OutputRoot). `deep`: also
    deep files, which only V-Ray can write (ignored for other engines, Decision 17). `resolution`: one of
    `config.RESOLUTIONS`. Raises PlanError."""
    if engine not in facility.passes:
        raise PlanError(f"facility.json has no passes for engine '{engine}'")
    if quality not in QUALITY_NAMES:
        raise PlanError(f"Unknown quality '{quality}' (known: {', '.join(QUALITY_NAMES)}).")
    if resolution not in RESOLUTIONS:
        raise PlanError(f"Unknown resolution '{resolution}' (known: {', '.join(RESOLUTIONS)}).")
    _check_names(layers)

    beauty_ids = (ALWAYS["beauty"][0],) + facility.passes[engine]["beauty"]
    ticked = utility_passes(facility, engine, utility)
    utility_ids = (ALWAYS["utility"][0],) + ticked if ticked else ()
    plans = tuple(
        LayerPlan(name, beauty_ids, utility_ids, paths.layer_output(root, facility.file_name, name, False),
                  paths.layer_output(root, facility.file_name, name, True) if utility_ids else None,
                  paths.layer_output(root, facility.file_name, name, True))
        for name in layers)
    return Plan(engine, facility.crypto_depth, root.shot, root.task, plans, paths.preview(root),
                {**facility.quality[engine][quality], "resolution_percentage": RESOLUTIONS[resolution]},
                paths.vray_deep_output(root, facility.file_name) if deep and engine == DEEP_ENGINE else None)
