"""
qt_make_package -- put a Make QT bake into today's submission package.

Same place, same names, same CSV as qt_watcher: this calls the watcher's own
buf code (buf.submission, buf.sg.version_code, buf.manifest), so a QT made
here and one made by the watcher are filed identically:

    io/vendors/inh/_staging/<yymmdd>_INH_<nnn>/
        <yymmdd>_INH_<nnn>.csv
        prores/<version>.mov
        h264/<version>.mp4
        dnx/<version>.mov

WHY A LOCK
----------
Until now one machine (the watcher) chose the package and rewrote its CSV.
With artists baking on their own machines, two can finish at once: both
would pick the same package, and the second CSV write would drop the first
row. So the choose-copy-record step runs under a lock file in _staging
(created with O_EXCL, which is atomic on the share). The bake itself runs
outside the lock, into a local temp folder, so the lock is held for seconds.

The watcher does NOT take this lock (it is unchanged). A watcher bake and a
Make QT finishing in the same second could still collide on the CSV; the
window is the few milliseconds of the CSV rewrite.

buf is imported from the buffalo-pipeline checkout beside config/
(override: BUF_PIPELINE_PATH). BUF_ROOT_PROJECT is set for the call so buf
needs no show config (and so no PyYAML, which Nuke's Python may not have).
"""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import shutil
import socket
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LOCK_NAME = ".buf_package.lock"
LOCK_WAIT_S = 180
LOCK_STALE_S = 600


class PackageError(RuntimeError):
    """The QT was baked but could not be filed; the message says where it is."""


def pipeline_path():
    env = os.environ.get("BUF_PIPELINE_PATH")
    if env:
        return env
    # tools -> nuke -> config -> repo/pipeline
    return os.path.normpath(os.path.join(HERE, "..", "..", "..", "buffalo-pipeline"))


def import_buf():
    path = pipeline_path()
    if not os.path.isdir(os.path.join(path, "buf")):
        raise PackageError("buf package not found at %s (set BUF_PIPELINE_PATH)" % path)
    if path not in sys.path:
        sys.path.insert(0, path)
    from buf import flags, manifest, sg, submission, settings  # noqa: F401
    return flags, manifest, sg, submission, settings


@contextlib.contextmanager
def project_root(root):
    """BUF_ROOT_PROJECT for the duration, restored after (in-session runs
    share the artist's environment)."""
    key = "BUF_ROOT_PROJECT"
    old = os.environ.get(key)
    os.environ[key] = root
    try:
        yield
    finally:
        if old is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = old


@contextlib.contextmanager
def staging_lock(staging, wait_s=LOCK_WAIT_S, stale_s=LOCK_STALE_S, log=print):
    """Hold <staging>/.buf_package.lock. A lock older than stale_s is broken
    (a crashed bake); waiting longer than wait_s raises."""
    os.makedirs(staging, exist_ok=True)
    path = os.path.join(staging, LOCK_NAME)
    me = "%s pid %d %s" % (socket.gethostname(), os.getpid(),
                           datetime.datetime.now().isoformat(timespec="seconds"))
    deadline = time.time() + wait_s
    while True:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w") as fh:
                fh.write(me)
            break
        except FileExistsError:
            try:
                age = time.time() - os.path.getmtime(path)
            except OSError:
                continue                      # released between the two calls
            if age > stale_s:
                try:
                    holder = open(path).read()
                except OSError:
                    holder = "?"
                log("breaking a stale package lock (%ds old, held by %s)" % (age, holder))
                try:
                    os.replace(path, path + ".stale")
                except OSError:
                    pass
                continue
            if time.time() > deadline:
                raise PackageError("another bake has held the package lock for "
                                   "%ds: %s" % (age, path))
            time.sleep(1.0)
    try:
        yield
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _copy_into(src, dst):
    """Copy beside the target, then rename over it: a reader never sees half
    a file, and a re-bake of the same version replaces the old one."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".partial"
    shutil.copyfile(src, tmp)
    os.replace(tmp, dst)


def deliver(payload, files, *, artist, root, log=print, resolution="1920x1080"):
    """File the baked movies. files: {"prores": path, "dnx": path, "h264": path}
    (h264 may be absent). Returns {"package", "csv", "paths"}."""
    flags, manifest, sg, submission, settings = import_buf()
    with project_root(root):
        # Validated once the destination is known: buf requires output_paths,
        # and here that is the package path, chosen under the lock.
        p = flags.parse(payload, validate_now=False)
        code = sg.version_code(p)
        staging = str(settings.root("vendor_staging"))
        with staging_lock(staging, log=log):
            package = submission.current_package(create=True)
            dests = submission.delivery_paths(package, code)
            p.output_paths = [str(dests["prores"])]
            flags.validate(p)
            written = {}
            for codec, src in files.items():
                if src:
                    _copy_into(src, str(dests[codec]))
                    written[codec] = str(dests[codec])
            # The manifest reads the master's resolution with ffprobe, which
            # an artist VM does not have. This process wrote the file and
            # knows its size, so say it rather than leave the cell blank.
            probe = manifest._probe_resolution
            manifest._probe_resolution = lambda _path: resolution
            try:
                csv_path = manifest.record(p, written["prores"], artist=artist)
            finally:
                manifest._probe_resolution = probe
    return {"package": str(package), "csv": str(csv_path), "paths": written,
            "version_code": code}
