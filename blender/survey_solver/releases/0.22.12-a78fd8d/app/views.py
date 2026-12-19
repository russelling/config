"""The Solve view's drawn parts (docs/designs/solve-split.md, The app; the frame matrix mockup): the look, the frame
matrix and the camera path from above. They draw an engine.View; they don't read files."""
import math
import textwrap

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QTextCursor
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QStyle, QToolTip, QWidget

# The look: black, monospace, muted greens in lightness steps (readable in greyscale), amber and red only where they
# mean something.
BLACK, PANEL, RULE = "#000000", "#010401", "#1c2b1f"
GREENS = ["#17231a", "#1d3324", "#2b4a33", "#3e6647", "#557a5b", "#65866a", "#7c9e82", "#8db795", "#a8c2ac",
          "#cddccf"]
TEXT, DIM, ACCENT = "#cddccf", "#7c9e82", "#8db795"
AMBER, RED = "#ffc46b", "#ff8a7f"
EMPTY = "#0b120c"          # no value yet
HEAD = "#e4e7de"           # a run's head: the frame it is tracking now
BLINK_MS = 550             # the log's cursor, on and off
MONO = "Consolas, Menlo, DejaVu Sans Mono, monospace"

STYLE = f"""
* {{ font-family: {MONO}; font-size: 12px; color: {TEXT}; }}
QMainWindow, QWidget {{ background: {BLACK}; }}
QFrame#panel {{ background: {PANEL}; border: 1px solid {RULE}; }}
QLabel#head {{ color: {DIM}; }}
QLabel#title {{ color: {ACCENT}; font-size: 14px; }}
QPushButton {{ background: {BLACK}; border: 1px solid {GREENS[3]}; padding: 4px 10px; color: {ACCENT}; }}
QPushButton:hover {{ border-color: {ACCENT}; color: {TEXT}; }}
QPushButton:disabled {{ color: {GREENS[3]}; border-color: {RULE}; }}
QPushButton#primary {{ background: {GREENS[2]}; border-color: {ACCENT}; color: {TEXT}; padding: 5px 16px; }}
QPushButton#primary:hover {{ background: {GREENS[3]}; }}
QPushButton#primary:disabled {{ background: {BLACK}; color: {GREENS[3]}; border-color: {RULE}; }}
QLabel#dim {{ color: {DIM}; }}
QComboBox, QLineEdit {{ background: {PANEL}; border: 1px solid {GREENS[2]}; padding: 2px 4px; }}
QComboBox QAbstractItemView {{ background: {PANEL}; selection-background-color: {GREENS[2]}; }}
QPlainTextEdit, QListWidget {{ background: {PANEL}; border: 1px solid {RULE}; }}
QListWidget::item:selected {{ background: {GREENS[1]}; color: {TEXT}; }}
QTabWidget::pane {{ border: 1px solid {RULE}; }}
QTabBar::tab {{ background: {BLACK}; color: {DIM}; padding: 3px 12px; border: 1px solid {RULE}; }}
QTabBar::tab:selected {{ color: {TEXT}; border-color: {GREENS[3]}; }}
QScrollBar {{ background: {BLACK}; width: 10px; height: 10px; }}
QScrollBar::handle {{ background: {GREENS[2]}; }}
QMenuBar, QMenu {{ background: {BLACK}; }}
QToolTip {{ background: {PANEL}; color: {TEXT}; border: 1px solid {GREENS[3]}; padding: 4px; }}
QMenu::item:selected, QMenuBar::item:selected {{ background: {GREENS[2]}; }}
"""

STATE_COLOUR = {"tracked": GREENS[4], "adjusted": GREENS[6], "refined": GREENS[8], "patched": GREENS[9],
                "flagged": AMBER, "bad": RED}   # the add-on's workspace.FRAME_STATES, in their order
FLAG_PX, BAD_PX = 2.0, 4.0  # a frame's error over these is amber, red: the add-on's workspace.FLAG_PX, BAD_PX
_STATE_RANK = {None: 0, **{state: n + 1 for n, state in enumerate(STATE_COLOUR)}}
# The matrix's measure rows: (the report's key, label, how a column of several frames reads, which way is better).
# Lighter is always better; a row with no better way is shaded by value. The matrix reads top to bottom as the solve
# runs: the rough pass (its runs, then ROUGH), the Refine rounds, then the result (RESULT, and the frames' state last).
ROUGH = (("generation", "rough gen", max, "low"), ("gap_cm", "rough gap cm", max, "low"))
RESULT = (("spots", "spots", min, "high"), ("focal", "focal px", None, None), ("px", "error px", max, "low"))
MEASURES = ROUGH + RESULT
FLAT = 1e-3                # a row whose values differ by less than this share is drawn flat (a fixed focal)
LEGEND = (f"lighter is better  \u00b7  amber: check (over {FLAG_PX:g} px, or few spots)"
          f"  \u00b7  red: bad (over {BAD_PX:g} px)"
          "  \u00b7  x: a run not used  \u00b7  back: a one-way run tracked home, a check"
          "  \u00b7  thin line: nothing to measure  \u00b7  white: a run tracking")
UNUSED = GREENS[1]         # a run the section's adjustment left out: no fault of the result
FEW_SPOTS = 200            # a frame resting on fewer spots is flagged: the add-on's review.FLAG_MIN_OBSERVATIONS
# What each row of the matrix means, for its tooltip: by the report's key, or the kind of row.
MEANING = {
    "run": "A run of the rough pass, tracked from the first lineup towards the second: the spots it followed on each "
           "frame. More is better.",
    "unused": "A run of the rough pass that lost its way before it reached the far lineup, so it was left out. The "
              "run from the other lineup carries this stretch: no fault of the result.",
    "back": "A check, not part of the solve: a stretch with a lineup at one end only was tracked back to that "
            "lineup. Its spots on each frame; how near it came home is in the log and the report.",
    "generation": "How many times the rough pass had run short of spots and placed new ones by this frame (0: still "
                  "the spots placed on the lineup). Lower is better: each new set rests on a camera that was itself "
                  "tracked.",
    "gap_cm": "How far apart the forward and the backward run put the camera on this frame, in cm, before they were "
              "adjusted together. Lower is better. A thin line: one run only, so no gap to measure.",
    "refine": "A round of Refine: each spot is looked for up to this many frames from the frame it was placed on. "
              "The spots found on each frame. More is better.",
    "spots": f"The spots the result's camera rests on, on this frame. More is better; under {FEW_SPOTS} the frame "
             "is flagged.",
    "focal": "The focal length on this frame, in pixels. Neither way is better: it is shaded by value, and flat "
             "when the lens doesn't change.",
    "px": f"The error: how far, in pixels, the spots sit from where the result's camera puts their lidar points "
          f"(the median). Lower is better; over {FLAG_PX:g} px is amber, over {BAD_PX:g} px red.",
    "state": "The last thing the solve did to this frame: tracked, adjusted, refined or patched. Amber is flagged "
             "(look at it), red is bad.",
}


def verdict(key, value):
    """A word on a matrix value where the app can judge it ("" where it can't)."""
    if key == "px":
        return "bad" if value > BAD_PX else "check it" if value > FLAG_PX else "fine"
    if key == "spots":
        return "few, so flagged" if value < FEW_SPOTS else "plenty"
    if key == "state":
        return {"flagged": "check it", "bad": "bad"}.get(value, "fine")
    return ""


def font(size=11):
    f = QFont()
    f.setFamilies(["Consolas", "Menlo", "DejaVu Sans Mono", "monospace"])
    f.setPointSizeF(size * 0.75)
    return f


def moves(widget):
    """Whether widget may animate: not where the system's style says animations are off."""
    return widget.style().styleHint(QStyle.SH_Widget_Animation_Duration) > 0


def shade(t):
    """A green for t in 0..1 (dark to light)."""
    t = 0.0 if t is None or math.isnan(t) else min(1.0, max(0.0, t))
    return GREENS[1 + round(t * (len(GREENS) - 2))]


def run_rows(view, keys=()):
    """[(name, label, forward, dropped, back)] of the view's runs, by their start key, forward first. back: a run that
    begins on none of keys (the lineups' frames), a one-way run's way home: it follows the run it checks."""
    dropped = set()
    for s in view.sections:
        a, b = s["section"].split("-")
        if s.get("dropped") == "forward":
            dropped.add(f"{a}->{b}")
        elif s.get("dropped") == "backward":
            dropped.add(f"{b}->{a}")
    rows = []
    for name in view.runs:
        a, b = (int(x) for x in name.split("->"))
        back = bool(keys) and a not in keys
        rows.append((min(a, b), back, a > b, name, f"{a}{' >' if b > a else ' <'} {b}", b > a, name in dropped, back))
    return [r[3:] for r in sorted(rows)]


class MatrixView(QWidget):
    """Frames across (several per column when the shot is long), a row per run (its spots) and per measure, shaded by
    value and filling in live; key columns marked; a hover readout (the column's values, along the top) and a tooltip
    (what the row under the mouse means, and its value there). While the run tracks (live), each run's head is
    white."""

    LABEL_W, ROW_H, GAP, HEAD_H, FOOT_H = 112, 13, 2, 20, 18

    def __init__(self, parent=None):
        super().__init__(parent)
        self.view, self.keys, self.hover, self.live = None, [], None, False
        self.setMouseTracking(True)
        self.setMinimumHeight(160)

    def show_view(self, view, keys, live=False):
        """live: the run is going now (its runs' heads are drawn while it tracks)."""
        self.view, self.keys, self.live = view, sorted(keys or []), live
        self.setMinimumHeight(self._height())
        self.update()

    def heads(self):
        """{row: frame}: the frame each run is tracking now, by its row in the matrix. Only while a live run's Track
        stage goes, and for a run short of its far end."""
        v = self.view
        if not self.live or v is None or v.end is not None or v.stages.get("Track", {}).get("state") != "running":
            return {}
        heads = {}
        for n, (name, *_rest) in enumerate(run_rows(v, self.keys)):
            if v.runs[name]:
                at = next(reversed(v.runs[name]))              # the frame it reported last
                if at != int(name.split("->")[1]):
                    heads[n] = at
        return heads

    def _frames(self):
        v = self.view
        if v is None or not v.frames:
            return None
        return v.frames[0], v.frames[1]

    def _rows(self):
        """[(label, kind, values {frame: value}, colour(value, scale) -> str, readout(value) -> str, agg, scale,
        key into MEANING)]."""
        v = self.view
        if v is None:
            return []
        rows = []
        top = max((n or 0 for r in v.runs.values() for n in r.values()), default=1) or 1
        for name, label, _fwd, dropped, back in run_rows(v, self.keys):
            colour = (lambda n, _m: UNUSED) if dropped else (lambda n, m: shade((n or 0) / m))
            rows.append((label + (" x" if dropped else " back" if back else ""), "run", v.runs[name], colour,
                         lambda n: f"{n} spots", min, top, "unused" if dropped else "back" if back else "run"))
        rows += self._measures(ROUGH)
        top = max((n or 0 for r in v.refine.values() for n in r.values()), default=1) or 1
        for reach in sorted(v.refine):                         # the Refine stage's rounds, each filling as it matches
            rows.append((f"refine \u00b1{reach}", "run", v.refine[reach], lambda n, m: shade((n or 0) / m),
                         lambda n: f"{n} spots", min, top, "refine"))
        rows += self._measures(RESULT)
        rows.append(("state", "state", v.frame_state, lambda s, _m: STATE_COLOUR.get(s, EMPTY), str, None, 1, "state"))
        return rows

    def _measures(self, which):
        """The rows of the measures which (ROUGH or RESULT), once the run has reported them."""
        v, rows = self.view, []
        if v.per_frame:
            frames = v.per_frame["frames"]
            for key, label, agg, better in which:
                if key not in v.per_frame:
                    continue
                vals = {f: x for f, x in zip(frames, v.per_frame[key]) if x is not None and x >= 0}
                if key == "px":
                    def colour(x, _m):
                        return RED if x > BAD_PX else AMBER if x > FLAG_PX else shade(1.0 - x / FLAG_PX)
                else:
                    lo, hi = (min(vals.values()), max(vals.values())) if vals else (0, 1)

                    def colour(x, _m, lo=lo, hi=hi, better=better):
                        if hi - lo <= FLAT * max(abs(hi), 1e-9):
                            return shade(0.5)
                        t = (x - lo) / (hi - lo)
                        return shade(1.0 - t if better == "low" else t)
                rows.append((label, "measure", vals, colour, lambda x: f"{x:.2f}" if isinstance(x, float) else str(x),
                             agg, 1, key))
        return rows

    def _height(self):
        return self.HEAD_H + self.FOOT_H + len(self._rows()) * (self.ROW_H + self.GAP) + 8

    def _layout(self):
        fr = self._frames()
        if fr is None:
            return None
        n = fr[1] - fr[0] + 1
        width = max(1, self.width() - self.LABEL_W - 8)
        per = max(1, math.ceil(n / max(1, width // 2)))          # frames per column, columns at least 2 px
        cols = math.ceil(n / per)
        return fr, per, cols, width / cols

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(BLACK))
        p.setFont(font(11))
        lay = self._layout()
        if lay is None:
            p.setPen(QColor(DIM))
            p.drawText(8, 16, "no run yet")
            return
        (first, last), per, cols, cw = lay
        rows, heads = self._rows(), self.heads()
        x0 = self.LABEL_W
        p.setPen(QColor(DIM))
        title = f"frame matrix  {per} frame{'s' if per > 1 else ''} per column"
        p.drawText(8, 14, title)
        if self.hover is not None:
            p.setPen(QColor(TEXT))
        left = 8 + p.fontMetrics().horizontalAdvance(title) + 16    # the readout or legend after the title, cut to fit
        room = max(0, self.width() - left - 8)
        top = p.fontMetrics().elidedText(LEGEND if self.hover is None else self._readout(rows, *lay), Qt.ElideRight, room)
        p.drawText(QRectF(left, 2, room, 16), Qt.AlignRight, top)
        y = self.HEAD_H
        for n, row in enumerate(rows):
            label, kind, _values, colour, _fmt, _agg, scale, _key = row
            p.setPen(QColor(DIM))
            p.drawText(QRectF(4, y - 1, self.LABEL_W - 8, self.ROW_H + 2), Qt.AlignRight | Qt.AlignVCenter, label)
            for c in range(cols):
                fs, v = self._cell(row, c, lay)
                col = colour(v, scale) if fs else EMPTY
                p.fillRect(QRectF(x0 + c * cw, y, max(1.0, cw - (0.5 if cw > 3 else 0)), self.ROW_H), QColor(col))
                if not fs and kind == "measure":               # reported, with no value here (one run: no gap)
                    p.fillRect(QRectF(x0 + c * cw, y + self.ROW_H // 2, cw, 1), QColor(GREENS[4]))
            if n in heads:
                p.fillRect(QRectF(x0 + (heads[n] - first) // per * cw, y, max(2.0, cw), self.ROW_H), QColor(HEAD))
            y += self.ROW_H + self.GAP
        p.setPen(QPen(QColor(TEXT), 1))
        for k in self.keys:                                    # key columns
            if first <= k <= last:
                x = x0 + ((k - first) // per + 0.5) * cw
                p.drawLine(QPointF(x, self.HEAD_H - 3), QPointF(x, y))
        p.setPen(QColor(DIM))
        marks = [first, *[k for k in self.keys if first < k < last], last]
        drawn = -1e9
        for f in marks:
            x = x0 + ((f - first) // per) * cw
            if x - drawn > 34:
                p.drawText(QPointF(x, y + 12), str(f))
                drawn = x
        if self.hover is not None:
            p.setPen(QPen(QColor(ACCENT), 1))
            p.drawRect(QRectF(x0 + self.hover * cw, self.HEAD_H - 1, cw, y - self.HEAD_H))

    @staticmethod
    def _cell(row, c, lay):
        """(the frames of column c that have a value on row, the column's value: the worst of them, or their mean
        where neither way is worse; None with no frames)."""
        (first, last), per = lay[0], lay[1]
        values, agg = row[2], row[5]
        fs = [f for f in range(first + c * per, min(last, first + (c + 1) * per - 1) + 1) if f in values]
        if not fs:
            return fs, None
        vs = [values[f] for f in fs]
        if agg is None and isinstance(vs[0], str):
            return fs, max(vs, key=lambda s: _STATE_RANK.get(s, 0))
        return fs, sum(vs) / len(vs) if agg is None else agg(vs)

    def explain(self, pos):
        """(the tooltip at pos, the rect it holds for), or None off the rows: over a row's label what the row means;
        over a cell its frames, its value and a word on it, then what the row means."""
        lay, rows = self._layout(), self._rows()
        n = int((pos.y() - self.HEAD_H) // (self.ROW_H + self.GAP))
        if lay is None or pos.y() < self.HEAD_H or not 0 <= n < len(rows):
            return None
        row = rows[n]
        label, _kind, _values, _colour, fmt, agg, _scale, key = row
        top = self.HEAD_H + n * (self.ROW_H + self.GAP)
        meaning = textwrap.fill(MEANING[key], 64)              # a plain tooltip doesn't wrap itself
        c = int((pos.x() - self.LABEL_W) // lay[3])
        if pos.x() < self.LABEL_W or not 0 <= c < lay[2]:
            return f"{label}\n\n{meaning}", QRect(0, top, self.LABEL_W, self.ROW_H + self.GAP)
        first, per = lay[0][0], lay[1]
        a, b = first + c * per, min(lay[0][1], first + (c + 1) * per - 1)
        fs, value = self._cell(row, c, lay)
        head = f"frame {a}" if a == b else f"frames {a}-{b}"
        if not fs:
            what = f"{label}: no value here"
        else:
            word = verdict(key, value)
            many = "" if a == b else " (their mean)" if agg is None and not isinstance(value, str) else " (the worst of them)"
            what = f"{label}: {fmt(value)}{many}" + (f", {word}" if word else "")
        return (f"{head}\n{what}\n\n{meaning}",
                QRect(int(self.LABEL_W + c * lay[3]), top, max(1, int(lay[3])), self.ROW_H + self.GAP))

    def event(self, e):
        if e.type() == QEvent.ToolTip:
            found = self.explain(e.pos())
            if found:
                QToolTip.showText(e.globalPos(), found[0], self, found[1])
            else:
                QToolTip.hideText()
            return True
        return super().event(e)

    def _readout(self, rows, fr, per, cols, cw):
        a = fr[0] + self.hover * per
        b = min(fr[1], a + per - 1)
        parts = [f"{a}" if a == b else f"{a}-{b}"]
        for label, _kind, values, _c, fmt, _agg, _s, _key in reversed(rows):    # the result first: the line is cut at 8
            if a in values:
                parts.append(f"{label}: {fmt(values[a])}")
        return "  ".join(parts[:8])

    def mouseMoveEvent(self, e):
        lay = self._layout()
        col = None
        if lay is not None:
            c = int((e.position().x() - self.LABEL_W) // lay[3])
            col = c if 0 <= c < lay[2] else None
        if col != self.hover:
            self.hover = col
            self.update()

    def leaveEvent(self, _e):
        self.hover = None
        self.update()


class LogView(QPlainTextEdit):
    """A run's log. While the run goes, a last line of a prompt and a blinking block (the mockup's cursor)."""

    ON, OFF = "$ \u2588", "$"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self._going = False
        self._blink = QTimer(self)
        self._blink.setInterval(BLINK_MS)
        self._blink.timeout.connect(self._flip)

    def add(self, text):
        """text at the log's end, above the cursor's line."""
        self._cursor(False)
        self.appendPlainText(text)
        self._cursor(self._going)

    def going(self, on):
        """Whether the run whose log this is goes now: the cursor's line is there, and blinks, only then."""
        self._going = on
        self._cursor(on)
        if on and moves(self):
            if not self._blink.isActive():
                self._blink.start()
        else:
            self._blink.stop()

    def _last(self):
        """(a text cursor selecting the last line's text, whether it is the cursor's line)."""
        c = QTextCursor(self.document())
        c.movePosition(QTextCursor.End)
        c.movePosition(QTextCursor.StartOfBlock, QTextCursor.KeepAnchor)
        return c, c.selectedText() in (self.ON, self.OFF)

    def _cursor(self, show):
        c, there = self._last()
        if show and not there:
            self.appendPlainText(self.ON)
        elif there and not show:
            c.removeSelectedText()
            c.deletePreviousChar()                             # the line itself

    def _flip(self):
        c, there = self._last()
        if there:
            c.insertText(self.OFF if c.selectedText() == self.ON else self.ON)


class ElidedLabel(QLabel):
    """One line of text, cut in the middle to fit (a long path); the whole of it in the tooltip."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.full = ""

    def set_full(self, text):
        self.full = text
        self.setToolTip(text)
        self._fit()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()

    def minimumSizeHint(self):
        return QSize(40, super().minimumSizeHint().height())

    def _fit(self):
        self.setText(self.fontMetrics().elidedText(self.full, Qt.ElideMiddle, max(40, self.width())))


class PathView(QWidget):
    """The camera path from above, as Blender's Top view (world X right, Y up, marked): the runs as they track; then
    the whole path over them as each stage and Refine round mends it; once the run ends, only the solved path, lineups
    boxed with a tick the way the camera faces."""
    MIN_SPAN = 1.0         # metres: the least the view shows across (a camera that barely moves isn't blown up)
    PAD = 1.15             # the path's span this much wider, a margin round it
    TICK = 14              # px: a lineup's facing tick

    def __init__(self, parent=None):
        super().__init__(parent)
        self.view, self.keys = None, []
        self.setMinimumSize(220, 180)

    def show_view(self, view, keys):
        self.view, self.keys = view, sorted(keys or [])
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(BLACK))
        p.setFont(font(11))
        p.setPen(QColor(DIM))
        p.drawText(8, 14, "path, from above (Top view)")
        v = self.view
        if v is None:
            return
        dropped = {name for name, _l, _f, d, _b in run_rows(v) if d}
        lines = [(name, [c for _f, c in pts], RED if name in dropped else (ACCENT if _forward(name) else GREENS[5]))
                 for name, pts in v.path.items()]
        adjusted, mended = [], None
        if v.cameras:                                          # the end: the one path, alone (the runs were drafts)
            adjusted = [v.cameras[f][1] for f in sorted(v.cameras, key=int)]
            lines = []
        elif v.mended:                                         # the stages after Track: the path as they mend it,
            mended, adjusted = v.mended                        # over the runs gone dim
            lines = [(name, cs, GREENS[2]) for name, cs, _col in lines]
        pts = [c for _n, cs, _col in lines for c in cs] + adjusted
        if not pts:
            return
        xs, ys = [c[0] for c in pts], [c[1] for c in pts]
        span = max(max(xs) - min(xs), max(ys) - min(ys)) * self.PAD
        span = max(span, self.MIN_SPAN)
        cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
        box = QRectF(12, 24, self.width() - 24, self.height() - 52)
        scale = min(box.width(), box.height()) / span

        def at(c):
            return QPointF(box.center().x() + (c[0] - cx) * scale, box.center().y() - (c[1] - cy) * scale)

        p.save()
        p.setClipRect(box)
        for _name, cs, col in lines:
            p.setPen(QPen(QColor(col), 1.6))
            for a, b in zip(cs, cs[1:]):
                p.drawLine(at(a), at(b))
        if adjusted:
            p.setPen(QPen(QColor(TEXT), 1.6))
            for a, b in zip(adjusted, adjusted[1:]):
                p.drawLine(at(a), at(b))
            p.setPen(QPen(QColor(AMBER), 1.4))
            for k in self.keys if v.cameras else ():
                if str(k) in v.cameras:
                    R, C = v.cameras[str(k)][0], v.cameras[str(k)][1]
                    q = at(C)
                    p.drawRect(QRectF(q.x() - 3, q.y() - 3, 6, 6))
                    fx, fy = -R[2][0], -R[2][1]                # the way it looks (-Z), from above
                    n = math.hypot(fx, fy)
                    if n > 1e-6:
                        p.drawLine(q, QPointF(q.x() + fx / n * self.TICK, q.y() - fy / n * self.TICK))
        p.restore()
        self._axes(p, QPointF(box.right() - 30, box.bottom() - 6))
        p.setPen(QColor(DIM))
        note = (f"  ({mended}, over the runs)" if mended else "  (solved; lineups boxed, ticked the way they face)"
                if adjusted else "  (runs as they track)")
        p.drawText(8, self.height() - 8, f"{span:.1f} m across{note}")

    def _axes(self, p, o):
        """World X (right) and Y (up), as in Blender's Top view."""
        p.setPen(QPen(QColor(DIM), 1.2))
        p.drawLine(o, QPointF(o.x() + 18, o.y()))
        p.drawLine(o, QPointF(o.x(), o.y() - 18))
        p.setFont(font(9))
        p.drawText(QPointF(o.x() + 21, o.y() + 4), "X")
        p.drawText(QPointF(o.x() - 3, o.y() - 21), "Y")


def _forward(name):
    a, b = (int(x) for x in name.split("->"))
    return b > a
