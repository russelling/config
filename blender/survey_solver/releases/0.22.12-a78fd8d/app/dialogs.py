"""The app's two dialogs: Settings (where Blender and the add-on are) and Create Lineups."""
import os

from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QGridLayout, QLabel, QLineEdit,
                               QPushButton)

from . import blender, settings, views

class SettingsDialog(QDialog):
    def __init__(self, parent, problem=None):
        super().__init__(parent)
        self.setWindowTitle("Survey Solver settings")
        lay = QGridLayout(self)
        exe = settings.blender_path()
        self.blender = QLineEdit(exe)
        self.addon = QLineEdit(settings.addon_folder(exe))
        self.own = blender.beside_app() is not None            # the add-on beside the app is the one used: not a choice
        for row, (label, edit, pick) in enumerate((("Blender", self.blender, self._pick_blender),
                                                   ("Add-on folder", self.addon, self._pick_addon))):
            lay.addWidget(QLabel(label), row, 0)
            lay.addWidget(edit, row, 1)
            b = QPushButton("Browse…")
            b.clicked.connect(pick)
            lay.addWidget(b, row, 2)
            if edit is self.addon and self.own:
                edit.setReadOnly(True)
                b.setEnabled(False)
        note = QLabel(problem or ("The add-on beside the app is used: they are one version." if self.own else
                                  "The add-on folder is the survey_solver folder (a link to the repo is fine)."))
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {views.AMBER if problem else views.DIM}")
        lay.addWidget(note, 2, 0, 1, 3)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons, 3, 0, 1, 3)
        self.resize(720, 0)

    def _pick_blender(self):
        path, _ = QFileDialog.getOpenFileName(self, "Blender", os.path.dirname(self.blender.text()))
        if path:
            self.blender.setText(path)

    def _pick_addon(self):
        path = QFileDialog.getExistingDirectory(self, "The survey_solver folder", self.addon.text())
        if path:
            self.addon.setText(path)

    def accept(self):
        settings.put("blender", self.blender.text().strip())
        if not self.own:
            settings.put("addon", self.addon.text().strip())
        super().accept()


class CreateDialog(QDialog):
    """Create Lineups' inputs: the plate (one frame of it), the survey geo, the sensor width, the focal if known, the
    fps."""

    PLATES = "Plates (*.exr *.png *.jpg *.jpeg *.tif *.tiff *.dpx)"
    GEO = "Survey geo (*.ply *.obj *.usd *.usda *.usdc *.usdz *.abc *.stl *.fbx)"

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Create Lineups")
        lay = QGridLayout(self)
        self.plate, self.lidar = QLineEdit(), QLineEdit()
        self.sensor, self.focal, self.fps = QLineEdit(settings.get("sensor") or "36"), QLineEdit(), QLineEdit("24")
        self.focal.setPlaceholderText("if known (else 35; the first lineup replaces it)")
        rows = (("Plate (one frame)", self.plate, lambda: self._pick(self.plate, self.PLATES)),
                ("Survey geo (lidar mesh)", self.lidar, lambda: self._pick(self.lidar, self.GEO)),
                ("Sensor width, mm", self.sensor, None), ("Focal, mm", self.focal, None), ("fps", self.fps, None))
        for row, (label, edit, pick) in enumerate(rows):
            lay.addWidget(QLabel(label), row, 0)
            lay.addWidget(edit, row, 1)
            if pick:
                b = QPushButton("Browse…")
                b.clicked.connect(pick)
                lay.addWidget(b, row, 2)
        self.why = QLabel()
        self.why.setStyleSheet(f"color: {views.AMBER}")
        lay.addWidget(self.why, len(rows), 0, 1, 3)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Next: where to save…")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons, len(rows) + 1, 0, 1, 3)
        self.resize(760, 0)

    def _pick(self, edit, kinds):
        start = edit.text() or self.plate.text() or settings.get("last_folder")
        path, _ = QFileDialog.getOpenFileName(self, "Choose", os.path.dirname(start) if start else "", kinds)
        if path:
            edit.setText(path)
            settings.put("last_folder", path)

    def accept(self):
        why = None
        if not os.path.isfile(self.plate.text().strip()):
            why = "choose a frame of the plate"
        elif not os.path.isfile(self.lidar.text().strip()):
            why = "choose the survey geo"
        else:
            try:
                ok = (float(self.sensor.text()) > 0 and float(self.fps.text()) > 0
                      and (not self.focal.text().strip() or float(self.focal.text()) > 0))
            except ValueError:
                ok = False
            why = None if ok else "the sensor, focal and fps are numbers above 0"
        if why:
            self.why.setText(why)
            return
        super().accept()
