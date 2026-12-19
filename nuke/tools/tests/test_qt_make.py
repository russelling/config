"""Make QT tests that run without Nuke.

    BUF_QT_BAKE=<qt_bake_oiio.py> BUF_PIPELINE_PATH=<buffalo-pipeline> \
        python3 test_qt_make.py <scratch project root>

1. plan: real bake, real decisions, on a synthetic shot.
2. job end to end with fake_nuke: graph built, writers configured, files
   filed into a submission package with a CSV by the real buf code.
3. two bakes filing at the same moment: one package, both CSV rows.
4. the lock: a stale lock is broken; a live one makes the other wait.
"""
import csv, glob, json, multiprocessing, os, shutil, sys, tempfile, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.dirname(HERE))
import fake_nuke
sys.modules["nuke"] = fake_nuke
import qt_make_plan as P, qt_make_job as J, qt_make_package as K, qt_make_graph as G

TOP = os.path.abspath(sys.argv[1]); ROOT = os.path.join(TOP, "proj")
PROJECT = os.path.join(ROOT, "buffalo_vfx")
PAYLOAD = json.load(open(os.path.join(TOP, "payload.json")))
STAGING = os.path.join(PROJECT, "io", "vendors", "inh", "_staging")
fails = []
def check(cond, what):
    print(("  ok    " if cond else "  FAIL  ") + what)
    if not cond: fails.append(what)

def job_for(payload, name):
    base = tempfile.mkdtemp()
    return {"version_name": name, "payload": payload, "artist": "Test Artist",
            "project_root": PROJECT, "native_root": ROOT,
            "mac_root": P.MAC_PRIMARY_DEFAULT, "workdir": os.path.join(base, "work"),
            "status_path": os.path.join(base, "status.json")}

os.environ["BUF_QT_STATUS_DIR"] = tempfile.mkdtemp()
print("2. job end to end (fake Nuke)")
shutil.rmtree(os.path.join(PROJECT, "io"), ignore_errors=True)
res = J.run_job(job_for(PAYLOAD, "301_001_0010_INH_comp_v003"), log=lambda m: None)
check(res["state"] == "done", "job finished: %s %s" % (res["state"], res.get("message")))
if res["state"] != "done": print(res.get("traceback"))
pkgs = glob.glob(os.path.join(STAGING, "*_INH_001"))
check(len(pkgs) == 1, "one package in _staging: %s" % [os.path.basename(p) for p in pkgs])
if pkgs:
    pk = pkgs[0]
    for sub, ext in (("prores", ".mov"), ("h264", ".mp4"), ("dnx", ".mov")):
        check(os.path.isfile(os.path.join(pk, sub, "301_001_0010_INH_comp_v003" + ext)), "%s/%s%s" % (sub, "301_001_0010_INH_comp_v003", ext))
    rows = list(csv.DictReader(open(os.path.join(pk, os.path.basename(pk) + ".csv"))))
    check(len(rows) == 1 and rows[0]["Version Name"] == "301_001_0010_INH_comp_v003", "CSV row %s" % rows)
    check(rows and rows[0]["Resolution"] == "1920x1080" and rows[0]["Vendor Code"] == "Test Artist", "CSV resolution + artist")
# the graph that was built
cls = [n.cls for n in fake_nuke.CREATED]
check(cls.count("OCIOFileTransform") == 3, "3 colour stages (convert, CDL, LUT)")
check(cls.count("Write") == 3 and cls.count("Text2") >= 5 + 9, "3 Writes, burn-in + slate text")
writes = [n for n in fake_nuke.CREATED if n.cls == "Write"]
codecs = sorted(w["mov64_codec"].value() for w in writes)
check(codecs == ["AVdh", "appr", "h264"], "codecs %s" % codecs)
prof = [w["mov_prores_codec_profile"].value() for w in writes if w["mov64_codec"].value() == "appr"]
check(prof == ["ProRes 4:2:2 HQ 10-bit"], "ProRes profile %s" % prof)
dn = [w["mov64_dnxhr_codec_profile"].value() for w in writes if w["mov64_codec"].value() == "AVdh"]
check(dn == ["SQ 4:2:2 8-bit"], "DNxHR profile %s" % dn)
check([w["mov64_quality"].value() for w in writes if w["mov64_codec"].value() == "h264"] == ["High"], "H.264 quality High")
check(all(w["file_type"].value() in ("mov\t\t\tffmpeg", "mov") for w in writes), "file type mov ffmpeg")
check(all(w["raw"].value() is True for w in writes), "Writes are raw")
rng = fake_nuke.EXECUTED[-1][1]
check(rng == ((1000, 1012, 1),), "rendered 1000 (slate) to 1012: %s" % (rng,))
sw = [n for n in fake_nuke.CREATED if n.cls == "Switch"][0]
check(sw["which"].expr.get(-1) == "frame <= 1000 ? 1 : 0", "slate switch on frame 1000")
tc = [n for n in fake_nuke.CREATED if n.cls == "AddTimeCode"]
check(all(t["startcode"].value() == "00:00:41:16" and t["frame"].value() == 1000 for t in tc), "timecode 00:00:41:16 at the slate frame")
t2 = [n for n in fake_nuke.CREATED if n.cls == "Text2"]
burn = [n for n in t2 if n["message"].value() == "[metadata input/timecode]"][0]
check(burn["font_size"].value() == 100.0 and abs(burn["global_font_scale"].value() - 0.20) < 1e-9,
      "burn-in text: base 100 x scale 0.20 = 20px")
logo = [n for n in fake_nuke.CREATED if n.cls == "Read" and n["file"].value().endswith(".png")]
check(logo and logo[-1]["auto_alpha"].value() is True, "logo Read gets alpha 1 (auto_alpha)")
lc = [n for n in fake_nuke.CREATED if n.cls == "Crop" and n["label"].value() == "logo black outside"]
check(lc and lc[-1]["crop"].value() is True and lc[-1]["box"].value()[:2] == [0, 0],
      "logo cropped black-outside before it is placed (edge pixels must not cover the slate)")
mg = [n for n in fake_nuke.CREATED if n.cls == "Merge2"]
check(not [n for n in fake_nuke.CREATED if n.cls == "Expression"] and
      [m["operation"].value() for m in mg].count("plus") == 3,
      "slate thumbnails merged with plus (alpha ignored), no Expression")
print("   knob problems reported:", res.get("problems"))

sp = os.path.join(os.environ["BUF_QT_STATUS_DIR"], "make_qt__301_001_0010_INH_comp_v003.json")
st = json.load(open(sp)) if os.path.exists(sp) else {}
check(st.get("state") == "done" and st.get("done") == st.get("total") == 13 and st.get("source") == "make_qt"
      and st.get("artist") == "Test Artist" and st.get("package", "").endswith("_INH_001"),
      "share status for Buffalo Farm: %s" % {k: st.get(k) for k in ("state", "stage", "done", "total", "package")})
shared = glob.glob(os.path.join(os.path.dirname(os.environ["BUF_QT_STATUS_DIR"]), "make_qt", "301_001_0010_INH_comp_v003_*"))
check(any(f.endswith(".status.json") for f in shared), "bake's files copied to the share's make_qt log folder: %s" % [os.path.basename(f) for f in shared])
print("3. two bakes filing at once")
def file_one(code):
    sys.modules["nuke"] = fake_nuke
    d = tempfile.mkdtemp(); f = {"prores": os.path.join(d, "a.mov"), "dnx": os.path.join(d, "b.mov")}
    for p in f.values(): open(p, "w").write(code)
    pl = dict(PAYLOAD, version=int(code))
    return K.deliver(pl, f, artist="Artist %s" % code, root=PROJECT, log=lambda m: None)["package"]
with multiprocessing.Pool(2) as pool:
    got = pool.map(file_one, ["4", "5"])
check(len(set(got)) == 1, "same package for both: %s" % set(os.path.basename(g) for g in got))
rows = list(csv.DictReader(open(os.path.join(got[0], os.path.basename(got[0]) + ".csv"))))
names = sorted(r["Version Name"] for r in rows)
check(names == ["301_001_0010_INH_comp_v003", "301_001_0010_INH_comp_v004", "301_001_0010_INH_comp_v005"], "all three rows kept: %s" % names)
check(not os.path.exists(os.path.join(STAGING, K.LOCK_NAME)), "lock released")

print("4. the lock")
lock = os.path.join(STAGING, K.LOCK_NAME)
open(lock, "w").write("crashed bake"); old = time.time() - 3600; os.utime(lock, (old, old))
msgs = []
with K.staging_lock(STAGING, log=msgs.append):
    pass
check(any("stale" in m for m in msgs), "stale lock broken")
open(lock, "w").write("live")
t0 = time.time()
try:
    with K.staging_lock(STAGING, wait_s=2, log=lambda m: None):
        pass
    check(False, "live lock should block")
except K.PackageError:
    check(time.time() - t0 >= 2, "live lock: waited, then refused")
os.remove(lock)

print("6. DNx realign (Nuke writes frames at odd offsets; QuickTime shows them black)")
import qt_make_mov, subprocess, shutil as _sh
if _sh.which("ffmpeg"):
    d = tempfile.mkdtemp(); mv = os.path.join(d, "dnx.mov")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=24",
                    "-frames:v", "5", "-c:v", "dnxhd", "-profile:v", "dnxhr_sq", "-pix_fmt", "yuv422p",
                    "-timecode", "01:00:00:00", mv], check=True)
    def md5s(p):
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", p, "-map", "0:v", "-f", "framemd5", "-"],
                           capture_output=True, text=True)
        return [l.split(",")[-1] for l in r.stdout.splitlines() if not l.startswith("#")]
    ref = md5s(mv)
    check(qt_make_mov.misaligned(mv) > 0, "ffmpeg's file has samples off 16-byte boundaries (it aligns to 8)")
    n = qt_make_mov.realign(mv, log=lambda m: None)
    check(n > 0 and qt_make_mov.misaligned(mv) == 0, "realigned: %d samples, none left" % n)
    check(md5s(mv) == ref, "same frames after")
    tc = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                         "stream_tags=timecode", "-of", "csv=p=0", mv], capture_output=True, text=True).stdout.strip()
    check(tc == "01:00:00:00", "timecode track kept: %s" % tc)
    check(qt_make_mov.realign(mv, log=lambda m: None) == 0, "second pass leaves it alone")
    check(not os.path.exists(mv + ".aligning"), "no temp file left")
else:
    print("  (skipped: no ffmpeg)")

print("5. a writer that is not there")
fake_nuke.ENUMS["mov64_codec"] = ["appr\tApple ProRes", "AVdh\tAvid DNxHR"]   # no H.264
res = J.run_job(job_for(PAYLOAD, "301_001_0010_INH_comp_v003"), log=lambda m: None)
check(res["state"] == "done" and any("h264 skipped" in p for p in res["problems"]), "no H.264: still filed, and said so")
fake_nuke.ENUMS["mov64_codec"] = ["AVdh\tAvid DNxHR"]
res = J.run_job(job_for(PAYLOAD, "301_001_0010_INH_comp_v003"), log=lambda m: None)
check(res["state"] == "failed" and "prores" in res["message"].lower(), "no ProRes: refused: %s" % res["message"])

print("\n%s" % ("ALL PASSED" if not fails else "%d FAILED" % len(fails)))
sys.exit(1 if fails else 0)
