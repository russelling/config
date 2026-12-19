"""Build the scratch shot the Make QT tests run on (needs OpenImageIO, numpy).
    python3 make_fixture.py <scratch dir>   -> <dir>/proj/... and <dir>/payload.json
"""
import json, os, sys, numpy as np, OpenImageIO as oiio
top = os.path.abspath(sys.argv[1]); root = os.path.join(top, "proj", "buffalo_vfx")
shot = os.path.join(root, "shots", "301", "001", "301_001_0010")
pl = os.path.join(shot, "plates"); os.makedirs(pl, exist_ok=True)
os.makedirs(os.path.join(root, "shots", "_globals", "logo"), exist_ok=True)
n = 17
with open(os.path.join(pl, "301_001_0010_bg01.cube"), "w") as f:
    f.write("LUT_3D_SIZE %d\n" % n)
    for b in range(n):
        for g in range(n):
            for r in range(n):
                R, G, B = r / (n - 1.0), g / (n - 1.0), b / (n - 1.0)
                f.write("%.6f %.6f %.6f\n" % (R ** 0.8, G * 0.9 + 0.05, B ** 1.2))
open(os.path.join(pl, "301_001_0010_bg01.cdl"), "w").write('''<?xml version="1.0" encoding="UTF-8"?>
<ColorDecisionList xmlns="urn:ASC:CDL:v1.01"><ColorDecision><ColorCorrection id="bg01">
<SOPNode><Slope>1.1 1.0 0.9</Slope><Offset>0.01 0 -0.01</Offset><Power>1.0 1.05 1.0</Power></SOPNode>
<SatNode><Saturation>0.9</Saturation></SatNode></ColorCorrection></ColorDecision></ColorDecisionList>''')
logo = np.zeros((60, 160, 4), np.float32); logo[10:50, 10:150] = 1
s = oiio.ImageSpec(160, 60, 4, "uint8"); p = os.path.join(root, "shots/_globals/logo/teardrop_blk1.png")
o = oiio.ImageOutput.create(p); o.open(p, s); o.write_image(logo); o.close()
rd = os.path.join(shot, "render", "work", "v003"); os.makedirs(rd, exist_ok=True)
W, H = 2048, 858
for fr in range(1001, 1013):
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    px = np.zeros((H, W, 4), np.float32); px[..., 0] = xx / W; px[..., 1] = yy / H
    px[..., 2] = ((xx + fr * 30) % 400) / 400; px[..., 3] = 1
    s = oiio.ImageSpec(W, H, 4, "half"); s.channelnames = ["R", "G", "B", "A"]
    p = os.path.join(rd, "301_001_0010_INH_comp_v003.%04d.exr" % fr)
    o = oiio.ImageOutput.create(p); o.open(p, s); o.write_image(px); o.close()
d = dict(project_id=1343, project_name="Buffalo S3", entity_type="Shot", entity_id=1, shot_code="301_001_0010",
         episode="301", scene="001", step="comp", vendor_code="INH", version=3, output=None, artist="Test Artist",
         user_id=5, date="2026-12-18", frame_first=1001, frame_last=1012, start_timecode=None, cut_in=1003,
         cut_out=1010, exr_path_pattern=os.path.join(rd, "301_001_0010_INH_comp_v003.%04d.exr"),
         submitted_for="Internal Review", description="Make QT test [x] $y", task_id=9)
json.dump(d, open(os.path.join(top, "payload.json"), "w"), indent=1)
print("fixture in", top)
