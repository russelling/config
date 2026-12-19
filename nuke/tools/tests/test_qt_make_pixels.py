"""Colour + framing: the plan, emulated with oiiotool, against the watcher's own
bake_frame(), on seven framing cases. Needs oiiotool, OpenImageIO, numpy.
    BUF_QT_BAKE=<qt_bake_oiio.py> python3 test_qt_make_pixels.py <fixture dir>
"""
import json, os, sys, subprocess, tempfile, copy
import numpy as np, OpenImageIO as oiio
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BAKE = os.environ["BUF_QT_BAKE"]

import qt_make_plan as P, importlib.util
spec = importlib.util.spec_from_file_location("realbake", BAKE); R = importlib.util.module_from_spec(spec); spec.loader.exec_module(R)
R.OIIOTOOL = os.environ.get("OIIOTOOL", "oiiotool")
TOP = os.path.abspath(sys.argv[1]); ROOT = os.path.join(TOP, "proj", "buffalo_vfx")
base = json.load(open(os.path.join(TOP, "payload.json")))
def meta(p):
    i = oiio.ImageInput.open(p); s = i.spec(); i.close()
    return {"width": s.full_width, "height": s.full_height, "par": s.get_float_attribute("PixelAspectRatio", 1.0)}
def mkexr(path, W, H, par):
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    px = np.zeros((H, W, 4), np.float32)
    px[..., 0] = xx / W; px[..., 1] = yy / H; px[..., 2] = ((xx * 3 + yy * 2) % 97) / 97.0; px[..., 3] = 1
    px[H//3:H//3+20, :, :3] = 4.0     # bright band: shows vertical placement
    px[:, W//5:W//5+11, 0] = 2.0      # red stripe: shows horizontal placement
    s = oiio.ImageSpec(W, H, 4, "half"); s.channelnames = ["R","G","B","A"]; s.attribute("PixelAspectRatio", float(par))
    o = oiio.ImageOutput.create(path); o.open(path, s); o.write_image(px); o.close()
cases = [("letterbox 2.39", 2048, 858, 1.0, {}), ("exact 16:9", 1920, 1080, 1.0, {}),
         ("tall 4:3 crop", 1440, 1080, 1.0, {}), ("anamorphic PAR2 squeezed", 2880, 2160, 2.0, {}),
         ("anamorphic blow-up, letterboxed", 2048, 858, 1.0, {"anamorphic": True}),
         ("anamorphic blow-up, crop both", 1920, 1080, 1.0, {"anamorphic": True}),
         ("odd size", 1999, 1001, 1.0, {})]
m = P.load_bake(meta, native_root=os.path.join(TOP, "proj"))
allok = True
for name, W, H, par, extra in cases:
    tmp = tempfile.mkdtemp()
    src = os.path.join(tmp, "f.1001.exr"); mkexr(src, W, H, par)
    d = dict(base, exr_path_pattern=os.path.join(tmp, "f.%04d.exr"), frame_first=1001, frame_last=1001, **extra)
    plan = P.make_plan(d, m, tmp)
    # reference: the watcher's own per-frame bake, same decisions
    fargs, _ = R.framing_plan(*(plan["desqueeze_to"] or (W, H)), R.DELIVERY_WIDTH, R.DELIVERY_HEIGHT,
                              blowup=R.ANAMORPHIC_BLOWUP if (extra.get("anamorphic") or par != 1.0) else 1.0)
    cdl = [p for k, p in plan["stages"] if k == "cdl"][0]; lut = [p for k, p in plan["stages"] if k == "lut"][0]
    ref = os.path.join(tmp, "ref.png")
    R.bake_frame(src, ref, cdl_path=cdl, lut_path=lut, desqueeze_to=plan["desqueeze_to"], frame_args=fargs, source_space="aces_interchange", log_space="arri_logc4")
    # Make QT emulation: the plan's file transforms, resizes, then Nuke-style translate + cut
    cmd = ["oiiotool", src, "--ch", "R,G,B"]
    for k, p in plan["stages"]: cmd += ["--ociofiletransform", p]
    cmd += ["--croptofull"]
    if plan["desqueeze_to"]: cmd += ["--resize:filter=lanczos3", "%dx%d" % plan["desqueeze_to"]]
    cmd += ["--resize:filter=lanczos3", "%dx%d" % plan["scaled"], "-d", "float", "-o", os.path.join(tmp, "s.exr")]
    subprocess.run(cmd, check=True, capture_output=True)
    _b = oiio.ImageBuf(os.path.join(tmp, "s.exr")); _b = oiio.ImageBufAlgo.crop(_b, _b.roi_full)   # the Crop after each Reformat
    sc = _b.get_pixels(oiio.FLOAT)
    sh, sw = sc.shape[:2]; tx, ty = plan["translate"]; OH, OW = plan["H"], plan["W"]
    canvas = np.zeros((OH, OW, 3), np.float32)
    for r in range(sh):
        row = OH - sh + r - ty
        if 0 <= row < OH:
            c0, c1 = max(0, tx), min(OW, sw + tx)
            canvas[row, c0:c1] = sc[r, c0 - tx:c1 - tx, :3]
    mine = np.round(np.clip(canvas, 0, 1) * 255).astype(int)
    refpx = oiio.ImageBuf(ref).get_pixels(oiio.UINT8).astype(int)[..., :3]
    diff = np.abs(mine - refpx).max()
    if diff > 1:
        bad = np.argwhere(np.abs(mine - refpx).max(axis=2) > 1); print("   bad rows", bad[:,0].min(), bad[:,0].max(), "cols", bad[:,1].min(), bad[:,1].max(), len(bad))
    ok = diff <= 1
    allok &= ok
    print("%-34s %4dx%-4d PAR %.0f  scaled %-9s translate %-12s max diff %d  %s" % (name, W, H, par, "%dx%d" % plan["scaled"], plan["translate"], diff, "OK" if ok else "MISMATCH"))
print("ALL OK" if allok else "FAILURES")
