"""Reading EXR parts and rewriting an EXR with changed header entries and windows (OpenImageIO only; no bpy).
Used after each frame for V-Ray's Cryptomatte entries (`crypto_meta`) and overscan's display window
(docs/designs/render-setup-overscan.md, Decision 5).
"""
import os
from pathlib import Path


def part_specs(path):
    """ImageSpec of every part (subimage) of an EXR."""
    import OpenImageIO as oiio

    inp = oiio.ImageInput.open(str(path))
    if inp is None:
        raise OSError(f"{path}: cannot open ({oiio.geterror()})")
    specs = []
    try:
        while inp.seek_subimage(len(specs), 0):
            specs.append(inp.spec().copy())
    finally:
        inp.close()
    return specs


def picture_size(path):
    """(width, height) of the first part's data window."""
    spec = part_specs(path)[0]
    return spec.width, spec.height


def rewrite(path, attributes=None, erase_prefix=None, windows=None):
    """Rewrite the EXR `path`: in every part, erase the header entries whose name starts with `erase_prefix`, set
    `attributes` ({name: value}) and, if given, `windows` ((x, y), (full_x, full_y, full_width, full_height)): the
    data window origin and the display window. Pixels, channel types, compression, part names and the other
    entries are kept.

    Writes `<file>.tmp` beside the file, one part at a time (each part's pixels are read, written and released
    before the next), then replaces the file. On any error the tmp file is removed and the error raised.
    """
    import OpenImageIO as oiio

    path = Path(path)
    specs = part_specs(path)
    for spec in specs:
        name = spec.get_string_attribute("name")
        if erase_prefix:
            for attr in [a.name for a in spec.extra_attribs if a.name.startswith(erase_prefix)]:
                spec.erase_attribute(attr)
        spec.attribute("name", name)
        spec.attribute("oiio:subimagename", name)
        for key, value in (attributes or {}).items():
            spec.attribute(key, value)
        if windows is not None:
            (spec.x, spec.y), (spec.full_x, spec.full_y, spec.full_width, spec.full_height) = windows

    tmp = path.with_name(path.name + ".tmp")
    inp = oiio.ImageInput.open(str(path))
    if inp is None:
        raise OSError(f"{path}: cannot open ({oiio.geterror()})")
    out = oiio.ImageOutput.create("openexr")
    try:
        if not out.open(str(tmp), specs):
            raise OSError(f"{tmp}: {out.geterror()}")
        for i, spec in enumerate(specs):
            if i and not out.open(str(tmp), spec, "AppendSubimage"):
                raise OSError(f"{tmp}: {out.geterror()}")
            pixels = inp.read_image(i, 0, 0, spec.nchannels, spec.format)
            if pixels is None:
                raise OSError(f"{path} part {i}: {inp.geterror()}")
            if not out.write_image(pixels):
                raise OSError(f"{tmp}: {out.geterror()}")
            del pixels
        if not out.close():             # OpenEXR finishes the file here: a failed close is a broken file
            raise OSError(f"{tmp}: {out.geterror()}")
        inp.close()
        os.replace(tmp, path)
    except BaseException:
        out.close()
        inp.close()
        tmp.unlink(missing_ok=True)
        raise
