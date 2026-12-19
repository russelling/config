"""Reading the plate sequence (no bpy), with OpenImageIO, which Blender's Python ships, so the add-on needs no
OpenCV."""
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np

try:
    import OpenImageIO as oiio
except ImportError:                                            # outside Blender, without the OpenImageIO wheel
    oiio = None


_NUMBERED = re.compile(r"^(.*?)(\d+)(\.[^.]+)$")


def numbered(name):
    """(head, digits, tail) of a sequence file's name, plate.1001.exr or plate_0042.png (the last run of digits), or
    None for a name with no number."""
    m = _NUMBERED.match(name)
    return m.groups() if m else None


def path(pattern, frame):
    """The file of frame: pattern has a run of # for the frame number (plate.####.exr)."""
    run = pattern.count("#")
    if not run:
        return pattern
    return pattern.replace("#" * run, f"{frame:0{run}d}", 1)


def find_plates(pattern, frame, blend):
    """pattern, or where its plates are on this machine, or None: a .blend saved on a Mac holds /Volumes/<share>/...,
    the same share mounted here as a drive. Tries the pattern's tail (BUF/SHOTS/...) under each folder above the
    .blend, checking for frame's file."""
    if os.path.exists(path(pattern, frame)):
        return pattern
    parts = [p for p in pattern.replace("\\", "/").split("/") if p]
    folder = os.path.dirname(os.path.abspath(blend))
    while True:
        for i in range(1, len(parts)):
            candidate = os.path.join(folder, *parts[i:])
            if os.path.exists(path(candidate, frame)):
                return candidate
        up = os.path.dirname(folder)
        if up == folder:
            return None
        folder = up


def to_rgb8(pixels):
    """8-bit RGB from any plate: float (linear EXR) clipped to 0-1 through a 2.2 gamma, 16-bit scaled down, grey
    repeated, alpha dropped."""
    a = np.asarray(pixels)
    if a.ndim == 2:
        a = a[:, :, None]
    if a.shape[2] == 1:
        a = np.repeat(a, 3, axis=2)
    a = a[:, :, :3]
    if a.dtype == np.uint8:
        return np.ascontiguousarray(a)
    if a.dtype == np.uint16:
        return (a >> 8).astype(np.uint8)
    return (np.clip(a.astype(np.float32), 0.0, 1.0) ** (1 / 2.2) * 255 + 0.5).astype(np.uint8)


def grey8(rgb8):
    """8-bit grey (contiguous) from to_rgb8's RGB: what survey_core tracks on."""
    grey = rgb8[..., :3].astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32)
    return np.ascontiguousarray(grey.clip(0, 255).astype(np.uint8))


def size(file):
    """(width, height) of a plate, from its header."""
    if oiio is None:
        raise RuntimeError("OpenImageIO is not available (it ships with Blender's Python)")
    image = oiio.ImageInput.open(file)
    if image is None:
        raise FileNotFoundError(f"plate frame not found or unreadable: {file} ({oiio.geterror()})")
    try:
        return image.spec().width, image.spec().height
    finally:
        image.close()


def read(file):
    """A plate's pixels, in the file's own type (uint8, uint16 or float)."""
    if oiio is None:
        raise RuntimeError("OpenImageIO is not available (it ships with Blender's Python)")
    image = oiio.ImageInput.open(file)
    if image is None:
        raise FileNotFoundError(f"plate frame not found or unreadable: {file} ({oiio.geterror()})")
    try:
        pixels = image.read_image(image.spec().format)       # native type: 8-bit stays 8-bit, not 0-1 float
    finally:
        image.close()
    if pixels is None:
        raise OSError(f"could not read {file}: {oiio.geterror()}")
    return pixels


def write_png(file, rgb8):
    out = oiio.ImageOutput.create(file)
    if out is None:
        raise OSError(f"cannot write {file}: {oiio.geterror()}")
    h, w = rgb8.shape[:2]
    try:
        if not out.open(file, oiio.ImageSpec(w, h, 3, "uint8")) or not out.write_image(rgb8):
            raise OSError(f"cannot write {file}: {out.geterror()}")
    finally:
        out.close()



class Reader:
    """frame -> load(frame), read on worker threads: prefetch(frames) starts frames before they're needed, and the
    last `keep` frames asked for stay ready. Safe to use from several threads at once (sections tracked side by
    side). close() when done."""

    def __init__(self, load, keep=32, workers=4):
        self._load, self._keep = load, keep
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="plates")
        self._cache, self._lock = {}, threading.Lock()

    def _future(self, frame):
        with self._lock:
            fut = self._cache.pop(frame, None) or self._pool.submit(self._load, frame)
            self._cache[frame] = fut                               # newest last
            while len(self._cache) > self._keep:
                self._cache.pop(next(iter(self._cache)))
            return fut

    def __call__(self, frame):
        return self._future(frame).result()

    def prefetch(self, frames):
        for frame in frames:
            self._future(frame)

    def close(self):
        self._pool.shutdown(wait=False, cancel_futures=True)
