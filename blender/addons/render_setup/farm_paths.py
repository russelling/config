"""Which of a file's textures, plates, caches and linked libraries the farm can reach, and making the ones on the
shared drive relative (design Decision 22). No bpy import: works on the `bpy.data` it is given.

The farm's machines mount the shared drive somewhere else than the artists' (`/mnt/lucid` against
`C:/Volumes/...`), so a full path means nothing to them. A path relative to the .blend (`//...`) follows the file.
"""
import posixpath

# The `bpy.data` collections whose blocks have a `filepath` the render reads.
COLLECTIONS = ("images", "libraries", "movieclips", "cache_files", "volumes", "sounds", "fonts")
NOT_FILES = ("GENERATED", "VIEWER")         # image sources that read no file


def clean(path):
    return posixpath.normpath(path.replace("\\", "/"))


def absolute(path, base_file):
    """`path` as a full path; a Blender-relative one (`//...`) counts from the folder of `base_file`."""
    if path.startswith("//"):
        path = posixpath.join(posixpath.dirname(clean(base_file)), path[2:])
    return clean(path)


def split(path, roots):
    """(shared folder, the rest of the path) for a full path under one of `roots`, ignoring case; else None."""
    path = clean(path)
    for root in map(clean, roots):
        if path.lower() == root.lower() or path.lower().startswith(root.lower() + "/"):
            return root, path[len(root):].lstrip("/")
    return None


def relative(target, blend_file):
    return "//" + posixpath.relpath(clean(target), posixpath.dirname(clean(blend_file)))


def _blocks(data):
    for name in COLLECTIONS:
        for block in getattr(data, name, ()):
            path = block.filepath
            if (path and not path.startswith("<") and not getattr(block, "packed_file", None)
                    and getattr(block, "source", "") not in NOT_FILES and getattr(block, "users", 1)):
                yield block


def scan(data, blend_file, roots):
    """(fix, lost), or None if the .blend itself is not under one of the shared folders `roots`.

    `fix`: (block, relative path) for each full path on the shared drive. The relative path is worked out from
    the .blend's own shared folder, so a path saved on Windows is right on a Mac too. `lost`: the paths the farm
    cannot reach: outside the shared folders, or a full path inside a linked library, which can only be changed
    in that library's file.
    """
    home = split(blend_file, roots)
    if home is None:
        return None
    fix, lost = [], []
    for block in _blocks(data):
        library = getattr(block, "library", None)
        base = absolute(library.filepath, blend_file) if library else blend_file
        found = split(absolute(block.filepath, base), roots)
        is_relative = block.filepath.startswith("//")
        if found is None or (library and not is_relative):
            lost.append(block.filepath)
        elif not is_relative:
            fix.append((block, relative(posixpath.join(home[0], found[1]), blend_file)))
    return fix, list(dict.fromkeys(lost))


def make_relative(fix):
    """Set the relative paths `scan` worked out. Returns how many."""
    for block, path in fix:
        block.filepath = path
    return len(fix)
