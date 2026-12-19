"""
qt_make_mov -- re-lay Nuke's DNx QuickTime so QuickTime Player can play it.

THE PROBLEM (found 2026-12-18 on 301_042_1000_INH_temp_v001, by elimination)
QuickTime Player shows Nuke 17.1's DNxHR .mov as black; Preview, Nuke and
ffmpeg play it. Short test clips, all holding identical frames (framemd5),
each changing one thing (probe folder config/flow/current/logs/
dnx_probe_2026-12-18):

  1  Nuke's frames, ffmpeg's container                     plays
  2,3  + ffmpeg's DNx frame-header bytes                   play
  4  ffmpeg container, vendor 'appl' (Nuke's)              plays
  7  Nuke's own file, vendor changed to ffmpeg's           BLACK
  8  moov first, frames aligned                            plays
  9  moov first, first frame at byte 2395 (Nuke's offset)  BLACK
  10 moov first, 6 frames per chunk, aligned               plays
  11 moov first, 6 frames per chunk, at byte 2395          BLACK

So it is ALIGNMENT: Nuke writes the frames at odd byte offsets (2395 +
n * 606208), and QuickTime's DNx decoder will not read them there. Nuke's
ProRes is laid out the same way and plays, because Apple's own ProRes
decoder does not care.

THE FIX
realign(path) rewrites the file with every sample on its own 16-byte
boundary, one sample per chunk (as ffmpeg does), moov first (as Nuke does).
The sample bytes are copied untouched -- no re-encode -- and every other box
(sample descriptions, timecode, edit lists, metadata) is kept as it was; only
each track's stsc and stco/co64 are rewritten. The result is written beside
the file and then swapped in, so a failure leaves the original as it was.

Used by qt_make_job on the DNx only. Pure Python, no Nuke.
"""

from __future__ import annotations

import os
import struct

ALIGN = 16
_CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts", b"dinf"}


class MovError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# A small box tree: parse, edit, write
# ---------------------------------------------------------------------------

class Box(object):
    def __init__(self, typ, payload=None, children=None):
        self.typ, self.payload, self.children = typ, payload, children

    def find(self, typ):
        return [c for c in (self.children or []) if c.typ == typ]

    def one(self, typ):
        found = self.find(typ)
        if len(found) != 1:
            raise MovError("expected one %s box, found %d" % (typ.decode(), len(found)))
        return found[0]

    def to_bytes(self):
        body = (b"".join(c.to_bytes() for c in self.children)
                if self.children is not None else self.payload)
        size = 8 + len(body)
        if size > 0xFFFFFFFF:
            return struct.pack(">I4sQ", 1, self.typ, size + 8) + body
        return struct.pack(">I4s", size, self.typ) + body


def _parse(buf, start, end):
    out, p = [], start
    while p + 8 <= end:
        size, typ = struct.unpack(">I4s", buf[p:p + 8])
        hdr = 8
        if size == 1:
            size = struct.unpack(">Q", buf[p + 8:p + 16])[0]
            hdr = 16
        elif size == 0:
            size = end - p
        if size < hdr or p + size > end:
            raise MovError("bad box %r at %d" % (typ, p))
        if typ in _CONTAINERS:
            out.append(Box(typ, children=_parse(buf, p + hdr, p + size)))
        else:
            out.append(Box(typ, payload=bytes(buf[p + hdr:p + size])))
        p += size
    return out


def _top_level(f):
    """[(type, offset, header_len, size)] for the file's top-level boxes."""
    f.seek(0, 2)
    end = f.tell()
    out, p = [], 0
    while p + 8 <= end:
        f.seek(p)
        size, typ = struct.unpack(">I4s", f.read(8))
        hdr = 8
        if size == 1:
            size = struct.unpack(">Q", f.read(8))[0]
            hdr = 16
        elif size == 0:
            size = end - p
        out.append((typ, p, hdr, size))
        p += size
    return out


def _read_moov(f):
    boxes = _top_level(f)
    mv = [b for b in boxes if b[0] == b"moov"]
    if len(mv) != 1:
        raise MovError("expected one moov, found %d" % len(mv))
    _t, p, hdr, size = mv[0]
    f.seek(p)
    return boxes, Box(b"moov", children=_parse(f.read(size), hdr, size)), size


# ---------------------------------------------------------------------------
# Sample tables
# ---------------------------------------------------------------------------

def _stbl(trak):
    return trak.one(b"mdia").one(b"minf").one(b"stbl")


def samples(trak):
    """([(file offset, size)] for every sample of a track, sample description index)."""
    stbl = _stbl(trak)
    stsz = stbl.one(b"stsz").payload
    const, count = struct.unpack(">II", stsz[4:12])
    sizes = ([const] * count if const else
             list(struct.unpack(">%dI" % count, stsz[12:12 + 4 * count])))
    if stbl.find(b"co64"):
        co = stbl.one(b"co64").payload
        n = struct.unpack(">I", co[4:8])[0]
        chunks = list(struct.unpack(">%dQ" % n, co[8:8 + 8 * n]))
    else:
        co = stbl.one(b"stco").payload
        n = struct.unpack(">I", co[4:8])[0]
        chunks = list(struct.unpack(">%dI" % n, co[8:8 + 4 * n]))
    sc = stbl.one(b"stsc").payload
    m = struct.unpack(">I", sc[4:8])[0]
    runs = [struct.unpack(">III", sc[8 + 12 * i:20 + 12 * i]) for i in range(m)]
    if not runs:
        raise MovError("track has no stsc entries")
    sdi = runs[0][2]
    if any(r[2] != sdi for r in runs):
        raise MovError("more than one sample description in a track; not handled")
    out, s = [], 0
    for ci, base in enumerate(chunks, start=1):
        per = None
        for first, spc, _sdi in runs:
            if first <= ci:
                per = spc
        if per is None:
            raise MovError("chunk %d has no stsc entry" % ci)
        off = base
        for _ in range(per):
            if s >= count:
                break
            out.append((off, sizes[s]))
            off += sizes[s]
            s += 1
    if s != count:
        raise MovError("sample tables disagree: %d of %d samples placed" % (s, count))
    return out, sdi


def _set_tables(trak, offsets, sdi, wide):
    stbl = _stbl(trak)
    n = len(offsets)
    stsc = Box(b"stsc", payload=struct.pack(">IIIII", 0, 1, 1, 1, sdi))
    if wide:
        table = Box(b"co64", payload=struct.pack(">II", 0, n) + struct.pack(">%dQ" % n, *offsets))
    else:
        table = Box(b"stco", payload=struct.pack(">II", 0, n) + struct.pack(">%dI" % n, *offsets))
    kids = []
    for c in stbl.children:
        if c.typ == b"stsc":
            kids.append(stsc)
        elif c.typ in (b"stco", b"co64"):
            kids.append(table)
        else:
            kids.append(c)
    stbl.children = kids


def misaligned(path, align=ALIGN):
    """How many samples do not start on an `align`-byte boundary."""
    with open(path, "rb") as f:
        _boxes, moov, _size = _read_moov(f)
    return sum(1 for t in moov.find(b"trak") for off, _s in samples(t)[0] if off % align)


def realign(path, align=ALIGN, log=print):
    """Rewrite `path` with every sample `align`-byte aligned. Returns the
    number of samples that were misaligned (0 = file left untouched)."""
    with open(path, "rb") as f:
        boxes, moov, msize = _read_moov(f)
        ftyp = [b for b in boxes if b[0] == b"ftyp"]
        ftyp_bytes = b""
        if ftyp:
            f.seek(ftyp[0][1])
            ftyp_bytes = f.read(ftyp[0][3])

        traks = moov.find(b"trak")
        tables = [samples(t) for t in traks]
        bad = sum(1 for smp, _ in tables for off, _s in smp if off % align)
        if not bad:
            return 0

        # Every sample keeps its original file order; each starts aligned.
        order = sorted((off, size, ti, si)
                       for ti, (smp, _sdi) in enumerate(tables)
                       for si, (off, size) in enumerate(smp))
        total = len(ftyp_bytes) + msize + sum(s for _o, s, _t, _i in order) \
            + align * len(order) + 65536
        wide = total > 0xFFFFFFFF

        def build(offsets_by_track):
            for t, (_smp, sdi), offs in zip(traks, tables, offsets_by_track):
                _set_tables(t, offs, sdi, wide)
            return moov.to_bytes()

        moov_len = len(build([[0] * len(smp) for smp, _ in tables]))
        mdat_hdr = 16 if wide else 8
        mdat_start = len(ftyp_bytes) + moov_len + 8          # after the 'wide' box
        pos = mdat_start + mdat_hdr
        new_offsets = [[0] * len(smp) for smp, _ in tables]
        layout = []
        for off, size, ti, si in order:
            pad = (-pos) % align
            pos += pad
            new_offsets[ti][si] = pos
            layout.append((pad, off, size))
            pos += size
        moov_bytes = build(new_offsets)
        if len(moov_bytes) != moov_len:
            raise MovError("moov changed size between passes")
        mdat_size = pos - mdat_start

        tmp = path + ".aligning"
        try:
            with open(tmp, "wb") as out:
                out.write(ftyp_bytes)
                out.write(moov_bytes)
                out.write(struct.pack(">I4s", 8, b"wide"))
                if wide:
                    out.write(struct.pack(">I4sQ", 1, b"mdat", mdat_size))
                else:
                    out.write(struct.pack(">I4s", mdat_size, b"mdat"))
                for pad, off, size in layout:
                    if pad:
                        out.write(b"\0" * pad)
                    f.seek(off)
                    left = size
                    while left:
                        chunk = f.read(min(left, 8 << 20))
                        if not chunk:
                            raise MovError("source ended early at %d" % off)
                        out.write(chunk)
                        left -= len(chunk)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
    os.replace(tmp, path)
    log("realigned %d of %d samples to %d-byte boundaries" % (bad, len(order), align))
    return bad
