"""A recording stand-in for the `nuke` module, enough to run Make QT's graph
build, writer setup and job flow without Nuke. It does NOT render pixels:
executeMultiple() writes a placeholder file per Write. Pixel behaviour is
checked separately (test_qt_make.py emulates the plan with oiiotool)."""
import os, types

MISSING = set()          # "Class.knob" names to pretend do not exist
CREATED = []
ENUMS = {
    # Nuke 17.1's own lists, from describe_writers() on an artist VM, 2026-12-18.
    "file_type": [" ", "cin", "dpx", "exr", "gif", "hdr", "jpeg", "mov\t\t\tffmpeg", "mxf",
                  "null", "pic", "png", "sgi", "targa", "tiff", "xpm", "yuv"],
    "mov64_codec": ["", "", "ap4x\t\x07", "ap4h\t\x07", "apch\t\x07", "apcn\t\x07", "apcs\t\x07",
                    "apco\t\x07", "mp1v\t\x07", "rle \tAnimation", "appr\tApple ProRes",
                    "AVdn\tAvid DNxHD", "AVdh\tAvid DNxHR", "h264\tH.264", "mjpa\tMotion JPEG A",
                    "mjpb\tMotion JPEG B", "mp4v\tMPEG-4", "nclc\tNotchLC", "jpeg\tPhoto - JPEG",
                    "png \tPNG", "v210\tUncompressed"],
    "mov64_dnxhd_codec_profile": ["DNxHD 444 10-bit 440Mbit", "DNxHD 422 10-bit 220Mbit",
                                  "DNxHD 422 8-bit 220Mbit", "DNxHD 422 8-bit 145Mbit", "DNxHD 422 8-bit 36Mbit"],
    "mov64_dnxhr_codec_profile": ["4:4:4 12-bit", "HQX 4:2:2 12-bit", "HQ 4:2:2 8-bit", "SQ 4:2:2 8-bit", "LB 4:2:2 8-bit"],
    "mov_prores_codec_profile": ["ProRes 4:4:4:4 XQ 12-bit", "ProRes 4:4:4:4 12-bit", "ProRes 4:2:2 HQ 10-bit",
                                 "ProRes 4:2:2 10-bit", "ProRes 4:2:2 LT 10-bit", "ProRes 4:2:2 Proxy 10-bit"],
    "mov_h264_codec_profile": ["Main 4:2:0 8-bit", "High 4:2:0 8-bit"],
    "mov64_quality": ["Best", "High", "Medium", "Low", "Least", "Custom"],
}

class Knob(object):
    def __init__(self, node, name):
        self.node, self._name, self._v, self.expr = node, name, None, {}
    def name(self): return self._name
    def setValue(self, v, i=None):
        if self._name in ENUMS and isinstance(v, str):
            names = [e.split("\t")[0] for e in ENUMS[self._name]]
            if v not in names and v not in ENUMS[self._name]:
                raise ValueError("bad enum %r for %s" % (v, self._name))
        self._v = v
    def value(self): return self._v
    def values(self): return list(ENUMS.get(self._name, []))
    def setExpression(self, e, ch=-1): self.expr[ch] = e

class Format(object):
    def __init__(self, w, h, pa=1.0, name=""): self._w, self._h, self._pa, self._n = w, h, pa, name
    def width(self): return self._w
    def height(self): return self._h
    def pixelAspect(self): return self._pa
    def name(self): return self._n

class Node(object):
    def __init__(self, cls):
        self.cls, self._knobs, self.inputs = cls, {}, {}
        CREATED.append(self)
    def Class(self): return self.cls
    def name(self): return "%s%d" % (self.cls, id(self) % 100000)
    def knob(self, name):
        if "%s.%s" % (self.cls, name) in MISSING:
            return None
        if name not in self._knobs:
            self._knobs[name] = Knob(self, name)
        return self._knobs[name]
    def __getitem__(self, name): return self.knob(name)
    def knobs(self):
        if self.cls == "Write":
            for n in ENUMS:
                self.knob(n)
        return dict(self._knobs)
    def setInput(self, i, n): self.inputs[i] = n
    def format(self):
        if self.cls == "Read":
            import OpenImageIO as oiio
            i = oiio.ImageInput.open(self._knobs["file"].value()); s = i.spec(); i.close()
            return Format(s.full_width, s.full_height, s.get_float_attribute("PixelAspectRatio", 1.0))
        return Format(1920, 1080)
    def metadata(self): return {"input/timecode": "01:00:00:00"}
    def begin(self): pass
    def end(self): pass

class _Nodes(object):
    def __getattr__(self, cls):
        def make(**kw):
            n = Node(cls)
            for k, v in kw.items(): n.knob(k).setValue(v)
            return n
        return make

nodes = _Nodes()
_formats = []
def formats(): return list(_formats)
def addFormat(s):
    w, h, pa, name = s.split(); _formats.append(Format(int(w), int(h), float(pa), name))
EXECUTED = []
_AFTER_FRAME = []
_THIS = [None]
def addAfterFrameRender(cb, nodeClass=None): _AFTER_FRAME.append(cb)
def removeAfterFrameRender(cb, nodeClass=None): _AFTER_FRAME.remove(cb)
def thisNode(): return _THIS[0]
def executeMultiple(writes, ranges):
    EXECUTED.append((writes, ranges))
    first, last, step = ranges[0]
    for f in range(first, last + 1, step):
        for w in writes:
            _THIS[0] = w
            for cb in list(_AFTER_FRAME): cb()
    for w in writes:
        p = w["file"].value(); os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "wb").write(b"fake movie " + w["mov64_codec"].value().encode())
class _BBox(object):
    def x(self): return 0
    def y(self): return 0
    def r(self): return 1920
    def t(self): return 1080
Node.bbox = lambda self: _BBox()
def sample(node, ch, x, y, dx=1, dy=1): return 0.5
_FRAME = [1]
def frame(f=None):
    if f is not None: _FRAME[0] = f
    return _FRAME[0]
SAVED = []
def scriptSaveAs(path, overwrite=0): SAVED.append(path); open(path, "w").write("# fake nk\n")
def delete(n): pass
def tprint(*a): print(*a)
