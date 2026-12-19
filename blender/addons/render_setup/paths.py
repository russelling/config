"""Shot folder parsing and render output paths (pure, no bpy)."""
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

# work folder -> blender -> task -> shot, then render/elements/<task>/.
RENDER_DIR = "//../../../render/elements/{task}/"
BLEND_NAME = "{blend_name}"
LAYER = "{layer}"            # the view layer name in the facility's `file_name`, filled in by the add-on
MAX_LAYER_NAME = 48          # node names `RS <name> utility` stay under Blender's 63 characters
PREVIEW_SUFFIX = "_preview"   # the folder and file of the scene's own output (Decision 9)
RESERVED_LAYER_NAMES = ("preview",)      # the preview folder (Decision 9)
UTIL_SUFFIX = "_UTIL"         # the utility file and folder of a render layer
DEEP_SUFFIX = "_DEEP"         # the deep file and folder of a render layer (V-Ray writes it itself, Decision 17)


class PathError(Exception):
    """The .blend is unsaved or not under <shot>/<task>/blender/work/; the message is shown to the artist."""


@dataclass(frozen=True)
class ShotPath:
    shot: str
    task: str
    stem: str
    version: str | None    # "v004", or None if the stem has no trailing _v<digits>


@dataclass(frozen=True)
class OutputRoot:
    folder: str            # holds the render layers' folders: a Blender path ending in a separator
    shot: str              # "" when the folder was set by hand
    task: str
    stem: str              # the .blend's name without `.blend`
    by_hand: bool          # True: the artist's folder; False: the default, from the file's location


def _pure_path(blend_path):
    """The path as a PureWindowsPath if it looks like a Windows path (drive letter or UNC), else PurePosixPath."""
    windows = blend_path.startswith("\\\\") or re.match(r"[A-Za-z]:", blend_path)
    return (PureWindowsPath if windows else PurePosixPath)(blend_path)


def parse(blend_path):
    """Split `<shows root>/<show>/<shot>/<task>/blender/work/<stem>.blend` (POSIX or Windows) -> ShotPath."""
    blend_path = str(blend_path or "")
    if not blend_path:
        raise PathError("The .blend is not saved. Save it inside <shot>/<task>/blender/work/ first.")
    path = _pure_path(blend_path)
    parts = path.parts
    if (path.suffix.lower() != ".blend" or len(parts) < 5 or parts[-5] == path.anchor
            or parts[-2] != "work" or parts[-3] != "blender"):
        raise PathError(f"{blend_path} is not under <shot>/<task>/blender/work/ as a .blend file.")
    for name in (parts[-5], parts[-4]):
        if "{" in name or "}" in name:
            raise PathError(f"Shot or task folder '{name}' contains braces, which Blender reads as path templates.")
    match = re.search(r"_(v\d+)$", path.stem)
    return ShotPath(shot=parts[-5], task=parts[-4], stem=path.stem, version=match.group(1) if match else None)


def output_root(blend_path, output_dir=""):
    """Where the render layers' folders go (Decision 5) -> OutputRoot. Raises PathError.

    `output_dir` (the folder the artist set by hand, a Blender path: absolute or `//`-relative) is used as given,
    with a trailing separator ensured; then the file only has to be saved. Empty: the folder is guessed from the
    file's location, `//../../../render/elements/<task>/`, which needs the file in a shot folder (`parse`).
    """
    blend_path = str(blend_path or "")
    if not output_dir:
        shot_path = parse(blend_path)
        return OutputRoot(RENDER_DIR.replace("{task}", shot_path.task), shot_path.shot, shot_path.task,
                          shot_path.stem, False)
    if not blend_path:
        raise PathError("The .blend is not saved. Save it first.")
    if "{" in output_dir or "}" in output_dir:
        raise PathError(f"Output folder '{output_dir}' contains braces, which Blender reads as path templates.")
    if not output_dir.endswith(("/", "\\")):
        output_dir += "\\" if "\\" in output_dir and "/" not in output_dir else "/"
    return OutputRoot(output_dir, "", "", _pure_path(blend_path).stem, True)


def check_layer_name(name):
    """PathError, saying why, unless the view layer name can be used in file, folder and node names (Decision 6):
    ASCII letters, digits, `_` and `-` only, at most MAX_LAYER_NAME characters, not reserved (ignoring case)."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name or ""):
        raise PathError(f"View layer '{name}': use only letters A-Z, digits, '_' and '-' (no spaces or other "
                        f"characters).")
    if len(name) > MAX_LAYER_NAME:
        raise PathError(f"View layer '{name}': at most {MAX_LAYER_NAME} characters ({len(name)}).")
    if name.lower() in RESERVED_LAYER_NAMES:
        raise PathError(f"View layer '{name}': the name is reserved for the preview folder.")


def layer_output(root, file_name, layer, utility):
    """(directory, file_name) templates for one render layer's beauty or utility file, under the OutputRoot `root`.

    `file_name` is the facility template; `{layer}` becomes the view layer name, `{blend_name}` is kept for
    Blender to fill in.
    """
    base = file_name.replace(LAYER, layer) + (UTIL_SUFFIX if utility else "")
    return root.folder + base + "/", base + ".####"


def vray_deep_output(root, file_name):
    """(directory, file name) for V-Ray's own output settings: one deep file per render layer and frame, named
    like the layer's other files with `_DEEP`. V-Ray fills in `$file` (the .blend's name), `$viewlayer` and
    `$frame` (4 digits) and adds `.exr`."""
    base = file_name.replace(LAYER, "$viewlayer").replace(BLEND_NAME, "$file") + DEEP_SUFFIX
    return root.folder + base + "/", base + ".$frame"


def preview(root):
    """The scene's own output path: a placeholder next to the layer folders. Blender always writes this file in
    an animation render; the render handlers delete it again (Decision 9)."""
    base = f"{BLEND_NAME}{PREVIEW_SUFFIX}"
    return root.folder + f"{base}/{base}.####"


def expand(template, stem):
    """Fill in Blender's `{blend_name}` for display and frame checks."""
    return template.replace(BLEND_NAME, stem)


def frame_file(file_name, frame):
    """Blender's frame substitution in a File Output `file_name`: the last run of `#` becomes the zero-padded
    frame (`x.####`, 7 -> `x.0007`); the EXR extension is added. Without `#`, the frame is appended as 4 digits."""
    match = list(re.finditer(r"#+", file_name))
    if not match:
        return f"{file_name}{frame:04d}.exr"
    m = match[-1]
    return f"{file_name[:m.start()]}{frame:0{len(m.group())}d}{file_name[m.end():]}.exr"


def has_frames(abs_dir):
    """True if the folder already holds numbered EXR frames."""
    folder = Path(abs_dir)
    return folder.is_dir() and any(re.search(r"\.\d+\.exr$", f.name) for f in folder.iterdir())
