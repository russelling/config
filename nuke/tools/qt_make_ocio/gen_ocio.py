"""Generate the fixed colour transforms Make QT applies with OCIOFileTransform.
Run with PyOpenColorIO 2.5.2 (the Mac watcher's OCIO), config studio-config-latest."""
import json, os, sys
import PyOpenColorIO as OCIO
out = sys.argv[1]
cfg = OCIO.Config.CreateFromBuiltinConfig("studio-config-latest")
SOURCES = ["aces_interchange", "ACEScg"]
LOGS = ["arri_logc4", "log3g10_redwidegamutrgb", "slog3_sgamut3cine", "dlog_dgamut"]
DISPLAY, VIEW = "Gamma 2.2 Rec.709 - Display", "ACES 2.0 - SDR 100 nits (Rec.709)"
index = {"ocio_version": OCIO.__version__, "config": cfg.getName(),
         "convert": {}, "display": {}, "display_name": DISPLAY, "view_name": VIEW}
for s in SOURCES:
    for l in LOGS:
        name = "convert__%s__%s.ctf" % (s, l)
        cfg.getProcessor(s, l).createGroupTransform().write(
            formatName="Color Transform Format", fileName=os.path.join(out, name), config=cfg)
        index["convert"]["%s|%s" % (s, l)] = name
for l in LOGS:
    name = "display__%s.cube" % l
    b = OCIO.Baker(); b.setConfig(cfg); b.setFormat("resolve_cube")
    b.setInputSpace(l); b.setDisplayView(DISPLAY, VIEW); b.setCubeSize(33)
    b.bake(os.path.join(out, name))
    index["display"][l] = name
json.dump(index, open(os.path.join(out, "index.json"), "w"), indent=2, sort_keys=True)
print(json.dumps(index, indent=1))
