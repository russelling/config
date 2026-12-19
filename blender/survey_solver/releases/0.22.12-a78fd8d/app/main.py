"""Survey Solver, the app's window (docs/designs/solve-split.md, The app): one window per shot, its Shot, Solve and
Runs parts. The engines do the work (engine.py); this only shows it.

    .venv/Scripts/python -m app [lineup.blend]          (Windows; .venv/bin/python elsewhere)
"""
import concurrent.futures
import datetime
import os
import subprocess
import sys
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPushButton,
                               QScrollArea, QSplitter, QTabWidget, QVBoxLayout, QWidget)

from . import blender, dialogs, engine, report_text, settings, views

TICK_MS = 250              # a run's files are read this often
PROBE_EVERY_S = 2.0        # the lineup file's modified time checked this often (a save in Blender: probed again)
NO_BLENDER = "SURVEY_APP_NO_OPEN"   # set: nothing is opened in the user's Blender (tests)


def reveal(path):
    """path opened with the system's own app (a log, a report)."""
    if sys.platform == "win32":
        os.startfile(path)                                    # noqa: S606
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])


def panel(title=None):
    frame = QFrame()
    frame.setObjectName("panel")
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(10, 8, 10, 8)
    if title:
        head = QLabel(f"## {title}")
        head.setObjectName("head")
        lay.addWidget(head)
    return frame, lay


class Shared:
    """What the windows share: the engine (Blender and the add-on from Settings) and the open windows."""

    def __init__(self):
        self.windows = {}
        self.engine, self.problem = None, None
        self.reload()

    def reload(self):
        exe = settings.blender_path()
        why = blender.check_blender(exe)
        if why:
            self.engine, self.problem = None, why
            return
        try:
            self.engine, self.problem = engine.Engine(exe, settings.addon_folder(exe)), None
        except ValueError as e:
            self.engine, self.problem = None, str(e)

    def serve(self):
        """Says the app is running, and takes the add-on's Solve Shot requests (workspace.request_solve) as they
        come: the shot's window brought up, the solve started once the file as just saved is read."""
        ws = self.engine.workspace if self.engine is not None else None
        if ws is None:
            return
        if time.time() - getattr(self, "_beat", 0.0) >= ws.APP_BEAT_S:
            self._beat = time.time()
            ws.app_beat(sys.executable, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        for req in ws.take_requests():
            self.open(req["blend"]).solve_when_read(req["scene"], req["camera"])

    def open(self, blend=None):
        """The window of blend, brought up if it's open, else a new one."""
        key = os.path.normcase(os.path.abspath(blend)) if blend else None
        if key and key in self.windows:
            w = self.windows[key]
            w.showNormal()
            w.raise_()
            w.activateWindow()
            return w
        w = ShotWindow(self, blend)
        w.show()
        return w


class ShotWindow(QMainWindow):
    def __init__(self, shared, blend=None):
        super().__init__()
        self.shared, self.blend = shared, None
        self.probe, self.probe_error, self.probe_mtime, self._probing = None, None, None, None
        self.plates = None                                     # a plates pattern the user gave
        self.run, self.shown = None, None                      # the live run; the run the Solve view shows
        self._creating = None                                  # (out, future) while Create Lineups runs
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        self._last_check = 0.0
        self._asked = None                                     # (scene, camera) Blender's Solve Shot asked for
        self.resize(1500, 940)
        self._build()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(TICK_MS)
        if blend:
            self.load(blend)
        self._update()

    # Building

    def _build(self):
        menu = self.menuBar().addMenu("&File")
        for text, fn in (("&New: Create Lineups…", self.new_shot), ("&Open lineup file…", self.choose),
                         ("&Settings…", self.edit_settings),
                         ("&Close", self.close)):
            a = QAction(text, self)
            a.triggered.connect(fn)
            menu.addAction(a)
        root = QWidget()
        outer = QVBoxLayout(root)
        outer.setContentsMargins(12, 10, 12, 10)
        top = QHBoxLayout()
        title = QLabel("survey_solver ://solve")
        title.setObjectName("title")
        self.shot_line = QLabel()
        self.shot_line.setMinimumWidth(1)
        self.clock = QLabel()
        self.solve_btn, self.cancel_btn = QPushButton("Solve Frames"), QPushButton("Cancel")
        self.solve_btn.setObjectName("primary")
        self.solve_btn.clicked.connect(self.solve)
        self.cancel_btn.clicked.connect(self.cancel)
        top.addWidget(title)
        top.addSpacing(16)
        top.addWidget(self.shot_line, 1)
        top.addWidget(self.clock)
        top.addWidget(self.cancel_btn)
        top.addWidget(self.solve_btn)
        outer.addLayout(top)
        split = QSplitter(Qt.Horizontal)
        split.addWidget(self._left())
        split.addWidget(self._right())
        split.setSizes([330, 1170])
        outer.addWidget(split, 1)
        self.setCentralWidget(root)

    def _left(self):
        side = QWidget()
        lay = QVBoxLayout(side)
        lay.setContentsMargins(0, 0, 0, 0)
        shot, s = panel("shot")
        row = QHBoxLayout()
        self.open_btn, self.new_btn = QPushButton("Open…"), QPushButton("New: Create Lineups…")
        self.open_btn.clicked.connect(self.choose)
        self.new_btn.clicked.connect(self.new_shot)
        row.addWidget(self.open_btn)
        row.addWidget(self.new_btn)
        s.addLayout(row)
        self.file_label = views.ElidedLabel()
        self.file_label.setObjectName("dim")
        s.addWidget(self.file_label)
        grid = QGridLayout()
        self.scene_box, self.camera_box = QComboBox(), QComboBox()
        self.scene_box.currentTextChanged.connect(self._scene_changed)
        self.camera_box.currentTextChanged.connect(self._camera_changed)
        self.facts = QLabel()
        self.facts.setTextFormat(Qt.PlainText)
        grid.addWidget(QLabel("scene"), 0, 0)
        grid.addWidget(self.scene_box, 0, 1)
        grid.addWidget(QLabel("camera"), 1, 0)
        grid.addWidget(self.camera_box, 1, 1)
        s.addLayout(grid)
        s.addWidget(self.facts)
        self.refusal = QLabel()
        self.refusal.setWordWrap(True)
        self.refusal.setStyleSheet(f"color: {views.AMBER}")
        s.addWidget(self.refusal)
        row = QHBoxLayout()
        self.open_blender_btn, self.plates_btn = QPushButton("Open Lineups in Blender"), QPushButton("Plates folder…")
        self.open_blender_btn.clicked.connect(lambda: self._blender(self.blend))
        self.plates_btn.clicked.connect(self.choose_plates)
        row.addWidget(self.open_blender_btn)
        row.addWidget(self.plates_btn)
        s.addLayout(row)
        lay.addWidget(shot)
        self.tabs = QTabWidget()
        runs = QWidget()
        r = QVBoxLayout(runs)
        r.setContentsMargins(6, 6, 6, 6)
        hint = QLabel("pick one to look at it again")
        hint.setObjectName("dim")
        r.addWidget(hint)
        self.runs_list = QListWidget()
        self.runs_list.currentItemChanged.connect(self._run_picked)
        r.addWidget(self.runs_list, 1)
        self.log = views.LogView()
        self.tabs.addTab(runs, "runs")
        self.tabs.addTab(self.log, "log")
        lay.addWidget(self.tabs, 1)
        return side

    def _right(self):
        main = QWidget()
        lay = QVBoxLayout(main)
        lay.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        path, p = panel()
        self.path = views.PathView()
        p.addWidget(self.path, 1)
        row.addWidget(path, 3)
        stages, s = panel()
        self.stages = QLabel()
        self.stages.setTextFormat(Qt.PlainText)
        self.stages.setMinimumWidth(1)                       # the Write line's file name: cut, not widening the window
        s.addWidget(self.stages)
        s.addStretch(1)
        row.addWidget(stages, 3)
        verdict, v = panel()
        self.verdict = QLabel()
        self.verdict.setObjectName("title")
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.PlainText)
        self.summary.setWordWrap(True)
        v.addWidget(self.verdict)
        v.addWidget(self.summary, 1)
        buttons = QHBoxLayout()
        self.solve_file_btn, self.log_btn = QPushButton("Open Result in Blender"), QPushButton("Open Log File")
        self.solve_file_btn.clicked.connect(lambda: self._open_shown("solve_file"))
        self.log_btn.clicked.connect(lambda: self._open_shown("log"))
        buttons.addWidget(self.solve_file_btn)
        buttons.addWidget(self.log_btn)
        buttons.addStretch(1)
        v.addLayout(buttons)
        row.addWidget(verdict, 4)
        top = QWidget()
        top.setLayout(row)
        top.setMinimumHeight(260)
        lay.addWidget(top)
        self.matrix = views.MatrixView()
        scroll = QScrollArea()                                 # a shot with many sections has many run rows
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(self.matrix)
        lay.addWidget(scroll, 1)
        return main

    # The shot

    def choose(self):
        start = os.path.dirname(self.blend) if self.blend else (settings.recent() or [""])[0]
        path, _ = QFileDialog.getOpenFileName(self, "Lineup file", start, "Blender files (*.blend)")
        if path:
            if self.blend is None:
                self.load(path)
            else:
                self.shared.open(path)

    def load(self, blend):
        blend = os.path.abspath(blend)
        old = os.path.normcase(self.blend) if self.blend else None
        if old:
            self.shared.windows.pop(old, None)
        self.blend = blend
        self.shared.windows[os.path.normcase(blend)] = self
        settings.add_recent(blend)
        self.setWindowTitle(f"Survey Solver: {os.path.basename(blend)}")
        self.probe = self.probe_error = None
        self.start_probe()

    def start_probe(self):
        if self.shared.engine is None or self.blend is None or self._probing is not None:
            return
        try:
            self.probe_mtime = os.path.getmtime(self.blend)
        except OSError as e:
            self.probe_error = str(e)
            return
        self._probing = self._executor.submit(self.shared.engine.probe, self.blend)
        self._update()

    def new_shot(self):
        """Create Lineups: the plate, the survey geo and the camera asked for, then where to save the lineup file
        (opened in the plate's folder, named from the shot); the create engine makes it, then it opens in Blender."""
        if self.shared.engine is None:
            self.edit_settings()
            return
        if self.blend is not None or self._creating is not None:
            ShotWindow(self.shared).show_and_create()
            return
        ask = dialogs.CreateDialog(self)
        if not ask.exec():
            return
        plate, lidar = ask.plate.text().strip(), ask.lidar.text().strip()
        ws = self.shared.engine.workspace
        suggested = os.path.join(os.path.dirname(plate), ws.name(ws.LINEUP_FILE, shot=ws.shot_name(plate)))
        out, _ = QFileDialog.getSaveFileName(self, "Save the lineup file", suggested, "Blender files (*.blend)")
        if not out:
            return
        if not out.lower().endswith(".blend"):
            out += ".blend"
        settings.put("sensor", ask.sensor.text())
        focal = float(ask.focal.text()) if ask.focal.text().strip() else None
        self._creating = (out, self._executor.submit(self.shared.engine.create, plate, lidar, out,
                                                     float(ask.sensor.text()), focal, float(ask.fps.text())))
        self.shot_line.setText(f"creating {os.path.basename(out)}…")

    def _message(self, text):
        if not os.environ.get(NO_BLENDER):                    # tests: no dialog to wait on
            QMessageBox.information(self, "Survey Solver", text)
        self.created_message = text

    def show_and_create(self):
        self.show()
        self.new_shot()
        if self.blend is None and self._creating is None:
            self.close()

    def _created(self):
        out, fut = self._creating
        self._creating = None
        try:
            info = fut.result()
        except Exception as e:                                 # noqa: BLE001 - shown, not raised
            QMessageBox.warning(self, "Survey Solver", str(e))
            self._update()
            return
        self.load(out)
        self._blender(out)
        sx, sy, sz = info.get("lidar_size_m") or [0, 0, 0]
        self._message(f"Made {os.path.basename(out)}: frames {info['frames'][0]}–"
                                f"{info['frames'][1]}, lidar {sx:.1f} x {sy:.1f} x {sz:.1f} m, "
                                f"{info['lidar_faces']:,} faces.\n\nIt's opening in Blender: line up two or more "
                                "frames there, then press Solve Shot in its Survey tab (or save, and Solve Frames here).")

    def _probed(self):
        fut, self._probing = self._probing, None
        try:
            self.probe, self.probe_error = fut.result(), None
        except Exception as e:                                 # noqa: BLE001 - shown, not raised
            self.probe, self.probe_error = None, str(e)
        scene, camera = self.scene_box.currentText(), self.camera_box.currentText()
        self.scene_box.blockSignals(True)
        self.scene_box.clear()
        for s in (self.probe or {}).get("scenes", []):
            if s["cameras"]:
                self.scene_box.addItem(s["name"])
        if scene and self.scene_box.findText(scene) >= 0:
            self.scene_box.setCurrentText(scene)
        self.scene_box.blockSignals(False)
        self._scene_changed(self.scene_box.currentText(), camera)

    def _scene(self):
        return next((s for s in (self.probe or {}).get("scenes", []) if s["name"] == self.scene_box.currentText()),
                    None)

    def _camera(self):
        sc = self._scene()
        return next((c for c in sc["cameras"] if c["name"] == self.camera_box.currentText()), None) if sc else None

    def _scene_changed(self, _name, keep=None):
        sc = self._scene()
        self.camera_box.blockSignals(True)
        self.camera_box.clear()
        for c in (sc or {}).get("cameras", []):
            self.camera_box.addItem(c["name"])
        if keep and self.camera_box.findText(keep) >= 0:
            self.camera_box.setCurrentText(keep)
        self.camera_box.blockSignals(False)
        self._camera_changed(self.camera_box.currentText())

    def _camera_changed(self, _name):
        if self.run is None and self._camera() is not None and self.shared.engine is not None:
            live = self.shared.engine.live(self.blend, self._camera()["name"])
            if live is not None:                               # a run going on this camera: picked up
                self._follow(live)
        self.refresh_runs()
        self._update()

    def choose_plates(self):
        cam = self._camera()
        if cam is None or not cam.get("plate"):
            return
        folder = QFileDialog.getExistingDirectory(self, "The plates' folder", os.path.dirname(self.blend))
        if folder:
            self.plates = os.path.join(folder, os.path.basename(cam["plate"]))
            self._update()

    def edit_settings(self):
        if dialogs.SettingsDialog(self, self.shared.problem).exec():
            self.shared.reload()
            self.start_probe()
            self._update()

    # Solving

    def solve(self):
        cam, sc = self._camera(), self._scene()
        if self.shared.engine is None or cam is None or self.refusals():
            return
        try:
            run = self.shared.engine.start(self.blend, sc["name"], cam["name"], self.plates)
        except engine.Busy as e:
            run = e.run
        except RuntimeError as e:
            QMessageBox.warning(self, "Survey Solver", str(e))
            return
        self._follow(run)

    def solve_when_read(self, scene, camera):
        """Solve scene's camera once the lineup file, as it is on disk now, has been read (Blender saved it a moment
        ago): asked for from Blender (Solve Shot). Nothing if a run is going."""
        if self.run is None:
            self._asked = (scene, camera)
            self._last_check = 0.0                             # look at the file now

    def _solve_asked(self):
        """The solve Blender asked for, when the file read is the file on disk; what stops it is in the window."""
        try:
            current = os.path.getmtime(self.blend) == self.probe_mtime
        except OSError:
            current = True
        if self._probing is not None or not current or (self.probe is None and not self.probe_error):
            return
        (scene, camera), self._asked = self._asked, None
        if self.scene_box.findText(scene) >= 0:
            self.scene_box.setCurrentText(scene)
            if self.camera_box.findText(camera) >= 0:
                self.camera_box.setCurrentText(camera)
        if self.run is None and self._camera() is not None and self._camera()["name"] == camera:
            self.solve()

    def cancel(self):
        if self.run is not None:
            self.run.cancel()
            self._update()

    def _follow(self, run):
        self.run = self.shown = run
        self.log.clear()
        self.tabs.setCurrentWidget(self.log)                   # a run going: its log in view
        self.runs_list.clearSelection()
        self._update()

    def tick(self):
        if self._probing is not None and self._probing.done():
            self._probed()
        if self._creating is not None and self._creating[1].done():
            self._created()
        if time.time() - self._last_check > PROBE_EVERY_S:
            self._last_check = time.time()
            try:
                changed = self.blend and os.path.getmtime(self.blend) != self.probe_mtime
            except OSError:
                changed = False
            if changed:
                self.start_probe()
        if self._asked is not None:
            self._solve_asked()
        run = self.run
        if run is None:
            return
        lines = run.poll()
        text = run.new_log()
        if text:
            self.log.add(text.rstrip("\n"))
        if run.state != "running":
            self.run = None
            self._show_end(run)
            self.refresh_runs()
            solve_file = (run.report or {}).get("solve_file")
            if solve_file and os.path.exists(solve_file):
                self._blender(solve_file)
        if lines or run.state != "running":
            self._update()
        else:
            self.clock.setText(self._clock_text())

    # Runs

    def refresh_runs(self):
        cam = self._camera()
        self.runs_list.blockSignals(True)
        self.runs_list.clear()
        if cam is not None and self.shared.engine is not None:
            for r in self.shared.engine.runs(self.blend, cam["name"]):
                when = datetime.datetime.fromtimestamp(r["started"]).strftime("%m-%d %H:%M")
                what = "old run" if r["old"] else (r["verdict"] if r["state"] == "done" else r["state"])
                item = QListWidgetItem(f"{when}  {what:<8} {report_text.clock(r['seconds'])}" + ("  (stale)" if r["stale"] else ""))
                item.setData(Qt.UserRole, r)
                self.runs_list.addItem(item)
        self.runs_list.blockSignals(False)

    def _run_picked(self, item, _previous=None):
        if item is None or self.run is not None or self.shared.engine is None:
            return
        r = item.data(Qt.UserRole)
        ws = self.shared.engine.workspace_of(self.blend, self._camera()["name"])
        past = engine.Run(self.shared.engine, ws, r["token"], r["report"])
        past.poll()                                            # its progress file and report, read whole
        self.shown = past
        self.log.setPlainText(past.new_log())
        self._show_end(past)
        self._update()

    def _show_end(self, run):
        """A run that didn't finish: why, and the end of Blender's output, under its log (the verdict panel shows the
        rest of the report)."""
        rep = run.report or {}
        if run.state != "done":
            self.log.add(f"\n{run.state}: {rep.get('reason') or ''}")
            if rep.get("stdout_tail"):
                self.log.add(f"\nBlender's output, the end:\n{rep['stdout_tail']}")

    def _open_shown(self, what):
        run = self.shown
        if run is None:
            return
        if what == "solve_file":
            path = (run.report or {}).get("solve_file")
            if path and os.path.exists(path):
                self._blender(path)
        elif os.path.exists(run.paths["log"]):
            reveal(run.paths["log"])

    def _blender(self, path):
        if self.shared.engine is not None and path and not os.environ.get(NO_BLENDER):
            blender.open_in_blender(self.shared.engine.blender, path)

    def refusals(self):
        if self.shared.problem:
            return [self.shared.problem]
        if self.probe_error:
            return [self.probe_error.splitlines()[0]]
        if self.probe is None:
            return ["reading the lineup file…" if self._probing else "open a lineup file"]
        sc, cam = self._scene(), self._camera()
        if sc is None or cam is None:
            return ["no camera with lineups in the lineup file: line up two or more frames in Blender"]
        return engine.solve_refusals(self.probe, sc["name"], cam["name"], self.plates)

    # Showing

    def _clock_text(self):
        run = self.shown
        if run is None:
            return ""
        t = run.view.t if run.state == "running" else (run.report or {}).get("seconds") or run.view.t
        return report_text.clock(t)

    def _update(self):
        sc, cam = self._scene(), self._camera()
        saved = (datetime.datetime.fromtimestamp(self.probe_mtime).strftime("%H:%M")
                 if self.probe_mtime else "?")
        if self.blend:
            what = f"{cam['name']} @ {os.path.basename(self.blend)}" if cam else os.path.basename(self.blend)
            frames = sc["frames"] if sc else None
            self.shot_line.setText(f"{what}   saved {saved}"
                                   + (f" · frames {frames[0]}–{frames[1]}" if frames else "")
                                   + (f" · {cam['keys']} lineups" if cam else ""))
            self.file_label.set_full(os.path.dirname(self.blend))
        else:
            self.shot_line.setText("File › Open a lineup file")
            self.file_label.set_full("no lineup file: Open… or New: Create Lineups…")
        facts = []
        if sc:
            facts.append(f"size     {sc['resolution'][0]}×{sc['resolution'][1]}")
            n = sc.get("lidar_faces") or 0
            facts.append("lidar    " + (f"{n / 1e6:.1f} M tris" if n >= 1e6 else f"{n:,} tris" if n else "none"))
        if cam:
            plate = cam.get("plates_found") or self.plates or cam.get("plate") or "none"
            facts.append(f"plate    {os.path.basename(plate)}" + ("" if cam.get("plates_found") or self.plates
                                                                   else " (not found)"))
            facts.append(f"lineups  {cam['keys']}")
        if self.probe:
            facts.append(f"core     survey_core {self.probe.get('survey_core') or 'missing'}")
        self.facts.setText("\n".join(facts))
        why = self.refusals()
        running = self.run is not None
        self.refusal.setText("" if running else "\n".join(why))
        self.solve_btn.setEnabled(not running and not why)
        self.solve_btn.setToolTip(f"solves {os.path.basename(self.blend or '')} as saved at {saved}; save in Blender "
                                  "first")
        self.cancel_btn.setVisible(running)
        self.cancel_btn.setEnabled(running and self.run.cancel_at is None)
        self.plates_btn.setVisible(bool(cam and not cam.get("plates_found")))
        self.open_blender_btn.setEnabled(bool(self.blend and self.shared.engine))
        run = self.shown
        keys = [k["frame"] for k in ((run.report or {}).get("keys") or [])] if run and run.report else []
        keys = keys or (cam or {}).get("key_frames") or []
        self.stages.setText(report_text.stage_lines(run))
        self.verdict.setText(report_text.verdict_text(run))
        self.summary.setText("\n".join(report_text.summary_lines(run)))
        has_file = bool(run and (run.report or {}).get("solve_file"))
        self.solve_file_btn.setVisible(has_file)
        self.log_btn.setVisible(run is not None)
        live = run is not None and run is self.run             # the run shown is the one going
        self.log.going(live)
        self.matrix.show_view(run.view if run else None, keys, live)
        self.path.show_view(run.view if run else None, keys)
        self.clock.setText(self._clock_text())

    def closeEvent(self, e):
        if self.run is not None:
            QMessageBox.information(self, "Survey Solver", "The solve goes on in the background; open this lineup "
                                    "file again to follow it.")
        self.timer.stop()
        self._executor.shutdown(wait=False, cancel_futures=True)
        if self.blend:
            self.shared.windows.pop(os.path.normcase(self.blend), None)
        super().closeEvent(e)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    os.environ.pop("SURVEY_CORE_PATH", None)                   # the tests' override: the engines use what's installed
    if sys.platform == "win32":                                # the taskbar shows our icon, not python.exe's
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AuraFX.SurveySolver")
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Survey Solver")
    app.setWindowIcon(QIcon(os.path.join(os.path.dirname(__file__), "icon.svg")))   # also the Dock icon on macOS
    app.setStyleSheet(views.STYLE)
    shared = Shared()
    first = shared.open(argv[0] if argv else None)
    if shared.problem:
        first.edit_settings()
    serving = QTimer()                                         # Blender's Solve Shot, and that the app is here
    serving.timeout.connect(shared.serve)
    serving.start(1000)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
