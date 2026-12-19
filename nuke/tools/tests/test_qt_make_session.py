"""The Make QT button's flow, with Toolkit and Nuke mocked.

  a. payload: the Send to Review fields, EXR pattern for THIS machine
  b. background start succeeds        -> versions up, watches, no session bake
  c. no render licence (child exits)  -> asks, bakes in the session, files it
  d. no render licence, artist says no -> nothing baked, no version up
"""
import json, os, sys, tempfile, types, glob, shutil, csv
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.dirname(HERE))
import fake_nuke as nk
TOP = os.path.abspath(sys.argv[1]); ROOT = os.path.join(TOP, "proj"); PROJECT = os.path.join(ROOT, "buffalo_vfx")
BASE = json.load(open(os.path.join(TOP, "payload.json")))
fails = []
def check(c, w):
    print(("  ok    " if c else "  FAIL  ") + w); c or fails.append(w)

# --- nuke extras the button uses
MSG, ASK = [], [True]
class PT:
    def __init__(s, t): pass
    def setMessage(s, m): pass
    def setProgress(s, p): pass
    def isCancelled(s): return False
nk.ProgressTask = PT
nk.message = lambda m: MSG.append(m)
nk.ask = lambda m: (MSG.append(m), ASK[0])[1]
class _Root:
    def __enter__(s): return s
    def __exit__(s, *a): return False
nk.root = lambda: _Root()
nk.thisNode = lambda: NODE
sys.modules["nuke"] = nk

# --- Toolkit mocks
class Tmpl:
    def get_fields(self, path, skip_keys=None):
        return {"Shot": "301_001_0010", "Episode": "301", "Scene": "001", "Step": "comp",
                "vendor_code": "INH", "version": 3, "SEQ": 1001}
    def apply_fields(self, f, platform=None):
        assert platform is None, "Make QT must resolve for THIS machine"
        return BASE["exr_path_pattern"]
class TK:
    templates = {"ep_nuke_shot_render_work": Tmpl()}
    project_path = PROJECT
    roots = {"primary": ROOT}
    class pipeline_configuration:
        @staticmethod
        def get_all_platform_data_roots(): return {"primary": {"darwin": "/Volumes/atv-post-lucid3/atv-buffalo-s03"}}
class WN:
    def get_node_render_path(self, n): return "/x/301_001_0010_INH_comp_v003.1001.exr"
    def get_node_render_files(self, n): return ["f1001"]
class Eng:
    sgtk = TK(); shotgun = object()
    class context:
        project = {"id": 1343, "name": "Buffalo S3"}; entity = {"type": "Shot", "id": 1}; task = {"id": 9}
VERSIONED = []
rcc = types.ModuleType("render_complete_callback")
rcc._get_writenode_app = lambda e: WN()
rcc._frame_range_from_files = lambda f, t: (1001, 1012)
rcc._frame_range_root = lambda: (1001, 1012)
rcc._cut_range = lambda sg, i: (1003, 1010)
rcc._read_embedded_start_tc = lambda f, a, t: None
rcc._flow_user = lambda tk, sg: ({"id": 5, "name": "Test Artist"}, "flow")
rcc._get_submitted_for_options = lambda sg: ["Internal Review"]
rcc._is_repeat_after_version_up = lambda: False
rcc._save_and_version_up = lambda e: VERSIONED.append(1) or "Now working in v004."
class Dlg:
    def __init__(s, o): pass
    def setWindowTitle(s, t): pass
    def exec_(s): return True
    def values(s): return {"submitted_for": "Internal Review", "description": "from the button"}
rcc.RenderCompleteDialog = Dlg
sys.modules["render_complete_callback"] = rcc
sgtk = types.ModuleType("sgtk"); sgtk.platform = types.SimpleNamespace(current_engine=lambda: Eng())
sys.modules["sgtk"] = sgtk
class _N:
    def Class(s): return "WriteTank"
NODE = _N()

import qt_make as Q
Q.WORK_ROOT = tempfile.mkdtemp()
Q.START_WAIT_S = 8

print("a. payload")
p, artist = Q.build_payload(NODE, Eng(), rcc)
check(p["exr_path_pattern"] == BASE["exr_path_pattern"] and p["source"] == "make_qt", "native EXR pattern, source=make_qt")
check(artist == "Test Artist" and p["user_id"] == 5 and (p["cut_in"], p["cut_out"]) == (1003, 1010), "artist, user id, cut")
send_to_review_keys = set(json.load(open(os.path.join(TOP, "payload.json"))).keys())
check(send_to_review_keys - set(p) <= {"submitted_for", "description"}, "carries every Send to Review field (bar the two the dialog adds)")

def fake_exe(body):
    d = tempfile.mkdtemp(); path = os.path.join(d, "nuke_fake.sh")
    open(path, "w").write("#!/bin/sh\n" + body + "\n"); os.chmod(path, 0o755); return path

print("b. background starts")
nk.EXE_PATH = fake_exe('python3 -c "import json,sys; json.dump({\'state\':\'running\'}, open(json.load(open(sys.argv[1]))[\'status_path\'],\'w\'))" "$3"; sleep 1')
MSG.clear(); VERSIONED.clear()
Q._make_qt(NODE)
check(VERSIONED == [1], "versioned up once")
check(MSG and "in the background" in MSG[-1], "told the artist: %s" % (MSG[-1][:60] if MSG else None))
jobs = glob.glob(os.path.join(Q.WORK_ROOT, "*", "job.json"))
check(len(jobs) == 1, "job file written")
j = json.load(open(jobs[0]))
check(j["payload"]["description"] == "from the button" and j["native_root"] == ROOT, "job carries the dialog + roots")

print("c. no render licence -> bake in this session")
shutil.rmtree(os.path.join(PROJECT, "io"), ignore_errors=True)
nk.EXE_PATH = fake_exe('echo "Foundry Licensing: no licence available for nuke_r"; exit 3')
MSG.clear(); VERSIONED.clear(); ASK[0] = True
Q._make_qt(NODE)
check(any("No Nuke render licence is free" in m for m in MSG), "asked, naming the licence")
check(any(m.startswith("QT made") for m in MSG), "baked in session and reported: %s" % [m[:40] for m in MSG])
check(VERSIONED == [1], "versioned up after the session bake")
pk = glob.glob(os.path.join(PROJECT, "io/vendors/inh/_staging/*_INH_001"))
check(len(pk) == 1 and os.path.isfile(os.path.join(pk[0], "prores", "301_001_0010_INH_comp_v003.mov")), "filed into the package")

print("d. no licence, artist declines")
MSG.clear(); VERSIONED.clear(); ASK[0] = False
before = len(glob.glob(os.path.join(Q.WORK_ROOT, "*")))
Q._make_qt(NODE)
check(VERSIONED == [] and not any(m.startswith("QT made") for m in MSG), "nothing baked, not versioned up: %s %s" % (VERSIONED, [m[:50] for m in MSG]))

print("\n%s" % ("ALL PASSED" if not fails else "%d FAILED" % len(fails)))
sys.exit(1 if fails else 0)
