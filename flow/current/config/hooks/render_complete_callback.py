"""
render_complete_callback.py

Implements the "Send to Review" submission step for the QT review pipeline.

A "Send to Review" button knob is added to each WriteTank node (wired in
scene_operation_tk-nuke.py). The artist renders EXRs, reviews them, and
clicks the button on the node that produced them, which:

  1. Prompts the artist with a small dialog:
       - "Submitted For" dropdown (populated from the SG Version
         .sg_submitted_for list field's valid values)
       - "Description" text box (free text)

  2. Gathers metadata, resolving everything from the node's ACTUAL render
     output rather than guessing:
       - fields parsed from the resolved render path (so the output token,
         version, etc. exactly match what was rendered)
       - frame range derived from the rendered EXR files on disk (NOT the
         project's global Root range, which reflects the edit conform)
       - embedded source timecode read from the first EXR's header (the
         render frame numbers are offset, but the burn-in TC must reflect
         the source TC); may be None if the render carries no embedded TC

  3. Writes a JSON "render complete" flag file next to the EXR output, using
     the `ep_nuke_shot_render_flag` template. The EXR path pattern inside
     the flag is resolved for macOS ('darwin'), since the watcher runs on
     the Mac Studio regardless of which OS submitted.

  4. The Mac Studio watcher (BUF_Mac_watcher) polls for these flag files and
     does the actual bake/slate/burn-in/upload to ShotGrid.

HISTORY: An earlier version tried to fire automatically via Nuke's
afterRender / the tk-nuke-writenode tk_after_render knob; that proved
unreliable and was replaced by the explicit button (see PIPELINE_REFERENCE.md
/ 2026-06-17 session notes).

SG FIELD REQUIREMENT:
  Version entity needs a list field `sg_submitted_for` with valid values
  configured by the admin (e.g. "Supervisor", "Client", "Editorial",
  "Internal Review"). This script reads those valid values to populate
  the dropdown - if the field doesn't exist yet, a fallback static list
  is used instead.
"""

import os
import re
import glob
import json
import getpass
import datetime

import nuke
import sgtk

# Use the engine's Qt binding rather than importing PySide* directly. The
# QtImporter returns whatever binding the running engine loaded (PySide6 on
# Nuke 16+, PySide2 on Nuke 11-15) and folds all QtWidgets classes into the
# QtGui shim, so QtGui.QDialog etc. resolve on every supported Nuke version.
from sgtk.platform.qt import QtGui


FALLBACK_SUBMITTED_FOR = ["Internal Review", "Supervisor", "Editorial", "Client"]


# ---------------------------------------------------------------------------
# Dialog
# ---------------------------------------------------------------------------

class RenderCompleteDialog(QtGui.QDialog):
    def __init__(self, submitted_for_options, parent=None):
        super(RenderCompleteDialog, self).__init__(parent)
        self.setWindowTitle("Render Complete")

        layout = QtGui.QVBoxLayout(self)

        layout.addWidget(QtGui.QLabel("Submitted For:"))
        self.submitted_for = QtGui.QComboBox()
        self.submitted_for.addItems(submitted_for_options)
        layout.addWidget(self.submitted_for)

        layout.addWidget(QtGui.QLabel("Description:"))
        self.description = QtGui.QTextEdit()
        self.description.setFixedHeight(80)
        layout.addWidget(self.description)

        btn_row = QtGui.QHBoxLayout()
        ok_btn = QtGui.QPushButton("Submit")
        cancel_btn = QtGui.QPushButton("Cancel")
        ok_btn.clicked.connect(self.accept)
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(cancel_btn)
        layout.addLayout(btn_row)

    def values(self):
        return {
            "submitted_for": self.submitted_for.currentText(),
            "description": self.description.toPlainText().strip(),
        }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_submitted_for_options(sg):
    """Read valid values for Version.sg_submitted_for from SG schema."""
    try:
        schema = sg.schema_field_read("Version", "sg_submitted_for")
        props = schema.get("sg_submitted_for", {}).get("properties", {})
        valid_values = props.get("valid_values", {}).get("value", [])
        if valid_values:
            return valid_values
    except Exception as exc:
        nuke.warning("[render_complete] Could not read sg_submitted_for valid values: %s" % exc)
    return FALLBACK_SUBMITTED_FOR


def _frame_range_from_files(render_files, render_template):
    """
    Derive the actual rendered frame range from the list of EXR files on
    disk, using the render template's SEQ key to extract each frame number.

    This is the range of frames that were ACTUALLY rendered - not the
    project's global range on the Root node (nuke.root()['first_frame'] /
    ['last_frame']), which reflects the timeline/edit conform and can be
    wildly different from what a given Write node produced.

    Returns (first, last) ints, or (None, None) if it can't be determined.
    """
    if not render_files or render_template is None:
        return (None, None)
    frames = []
    for f in render_files:
        try:
            flds = render_template.get_fields(f)
            seq = flds.get("SEQ")
            if seq is not None:
                frames.append(int(seq))
        except Exception:
            # Skip any file that doesn't parse cleanly rather than failing
            # the whole submission.
            continue
    if not frames:
        return (None, None)
    return (min(frames), max(frames))


def _frame_range_root():
    """
    Fallback: the project's global render range on the Root node. Only used
    when the rendered frames can't be enumerated. Note this is the
    timeline/handle range, which may not match a specific Write node's
    actual output.
    """
    try:
        root = nuke.root()
        return int(root["first_frame"].value()), int(root["last_frame"].value())
    except Exception:
        return (None, None)


def _read_embedded_start_tc(exr_files, first_frame, render_template):
    """
    Read the embedded source timecode from the FIRST rendered EXR's header
    and return it as a string (HH:MM:SS:FF), or None if no timecode is
    embedded (some renders legitimately lack it).

    The artist's render numbers are offset (e.g. 1001+), but the EXRs carry
    the original source timecode in their headers. The burn-in TC must
    reflect that embedded source TC, not the offset frame numbers - so we
    capture the start TC here, at submission, and store it in the flag. The
    Mac Studio watcher then increments from this start TC per frame.

    Reads via a temporary, throwaway Read node so the artist's open script
    is never modified. EXR timecode surfaces under different metadata keys
    depending on the writer, so we try the common ones in order.
    """
    if not exr_files or first_frame is None:
        return None

    # Find the file matching first_frame (don't assume list order).
    target = None
    for f in exr_files:
        try:
            seq = render_template.get_fields(f).get("SEQ")
            if seq is not None and int(seq) == int(first_frame):
                target = f
                break
        except Exception:
            continue
    if target is None:
        # Fall back to the first file we can parse.
        target = exr_files[0]

    read = None
    try:
        # forward slashes for Nuke regardless of OS
        read = nuke.createNode("Read", inpanel=False)
        read["file"].fromUserText(target.replace("\\", "/"))
        # Metadata is frame-dependent; read at the first rendered frame.
        meta_keys = ("input/timecode", "exr/timeCode", "exr/timecode")
        tc = None
        for key in meta_keys:
            try:
                val = read.metadata(key, int(first_frame))
            except Exception:
                val = None
            if val:
                tc = str(val).strip()
                break
        return tc or None
    except Exception as exc:
        nuke.warning("[render_complete] Could not read embedded timecode: %s" % exc)
        return None
    finally:
        if read is not None:
            try:
                nuke.delete(read)
            except Exception:
                pass



# STUDIO_FLAG_CUT_MINUS_HANDLES_2026_10_28
# CORRECTED 2026-12-01: sg_cut_in/out on Lucid S3 do NOT include the handles -
# they are already the EDIT range (cut in 1009 = 1001 + 8). The 2026-10-28
# version subtracted "Handles Head" / "Handles Tail" again, so the QT counter
# showed 16 yellow frames each end instead of 8. The flag's cut_in/cut_out is
# the EDIT range - white inside it, yellow on handles - taken as-is from Flow.
# The handle fields are still found by DISPLAY NAME in the Shot schema (once
# per process; they resolve to sg_handles_head / sg_handles_tail), but only
# to report them in the log. No cut on the Shot -> (None, None): a plain
# white counter, never a wrong one.
HANDLES_HEAD_NAMES = ("Handles Head", "Head Handles")
HANDLES_TAIL_NAMES = ("Handles Tail", "Tail Handles")
_HANDLE_FIELD_CODES = {}


def _handle_field_codes(sg):
    """(head_code, tail_code) by display name; a failed read is not cached."""
    if "codes" in _HANDLE_FIELD_CODES:
        return _HANDLE_FIELD_CODES["codes"]
    schema = sg.schema_field_read("Shot")
    want_head = set(n.lower() for n in HANDLES_HEAD_NAMES)
    want_tail = set(n.lower() for n in HANDLES_TAIL_NAMES)
    head = tail = None
    for code, info in sorted(schema.items()):
        name = ((info.get("name") or {}).get("value") or "").strip().lower()
        if name in want_head and head is None:
            head = code
        elif name in want_tail and tail is None:
            tail = code
    _HANDLE_FIELD_CODES["codes"] = (head, tail)
    return head, tail


def _edit_range(shot, head_f, tail_f, cut_in, cut_out):
    """(edit_in, edit_out, note): the Shot's sg_cut_in/out as-is, or (None, None, why)."""
    if cut_in is None or cut_out is None:
        return None, None, "no cut in/out on the Shot"
    # STUDIO_CUT_IS_EDIT_RANGE_2026_12_01: sg_cut_in/out are already the
    # edit range (e.g. 1009 = 1001 + 8 handles), so nothing is subtracted.
    # Handles are only read to report them in the note.
    edit_in, edit_out = int(cut_in), int(cut_out)
    if edit_out < edit_in:
        return None, None, "cut %s-%s is inverted" % (cut_in, cut_out)
    head = shot.get(head_f) if head_f else None
    tail = shot.get(tail_f) if tail_f else None
    return edit_in, edit_out, "edit %d-%d (sg_cut_in/out as-is, handles %s/%s not subtracted)" % (
        edit_in, edit_out, head, tail)


def _cut_range(sg, shot_entity_id):
    """EDIT range (cut in/out minus handles) for the flag, or (None, None).
    See _edit_range(); the decision is logged to send_to_review_debug.log."""
    try:
        head_f, tail_f = _handle_field_codes(sg)
        shot = sg.find_one(
            "Shot",
            [["id", "is", shot_entity_id]],
            ["sg_cut_in", "sg_cut_out", "cut_in", "cut_out"]
            + [f for f in (head_f, tail_f) if f],
        ) or {}
        cut_in = shot.get("sg_cut_in") or shot.get("cut_in")
        cut_out = shot.get("sg_cut_out") or shot.get("cut_out")
        edit_in, edit_out, note = _edit_range(shot, head_f, tail_f, cut_in, cut_out)
        _debug_log("cut range for Shot %s: %s" % (shot_entity_id, note))
        return edit_in, edit_out
    except Exception as exc:
        nuke.warning("[render_complete] Could not read cut in/out: %s" % exc)
        return None, None


# ---------------------------------------------------------------------------
# Main callback
# ---------------------------------------------------------------------------

def _flow_user(tk, sg):
    """The Flow HumanUser who is submitting, and how it was found.

    Returns (HumanUser dict with id/name/login, how) or (None, why).

    Not sgtk.util.get_current_user(): core/shotgun.yml carries script
    credentials (qt_watcher needs them), so this session is the script
    user, and for a script user get_current_user() falls back to the
    workstation login -- which on this show is not a Flow login (2026-10-29).

      1. The session's authenticated user, when it is a person.
      2. The user signed in to Flow Production Tracking on this machine,
         from Toolkit's session cache for this site.

    The workstation login is never used to find a person. Never raises.
    """
    login, how = None, None
    try:
        auth_user = sgtk.get_authenticated_user()
        login = getattr(auth_user, "login", None) if auth_user else None
    except Exception:
        login = None
    if login:
        how = "Toolkit session user"
    else:
        try:
            from sgtk.authentication import DefaultsManager
            login = DefaultsManager(fixed_host=tk.shotgun_url).get_login()
        except Exception as exc:
            return None, "could not read the Flow sign-in: %s" % exc
        if not login:
            return None, "nobody is signed in to Flow on this machine"
        how = "Flow sign-in"
    try:
        hit = sg.find_one("HumanUser", [["login", "is", login]],
                          ["id", "name", "login"])
    except Exception as exc:
        return None, "HumanUser lookup for %r failed: %s" % (login, exc)
    if not hit or not hit.get("id"):
        return None, "%s %r matches no HumanUser" % (how, login)
    return hit, "%s %r" % (how, login)


def run_render_complete(write_node):
    engine = sgtk.platform.current_engine()
    if engine is None:
        nuke.warning("[render_complete] No SGTK engine running, skipping flag write.")
        return

    ctx = engine.context
    tk = engine.sgtk
    sg = engine.shotgun

    # --- Resolve the render output path ---
    # Prefer the supported tk-nuke-writenode handler API, which computes the
    # path correctly for the WriteTank gizmo. Only fall back to the raw
    # `file` knob if the handler is unavailable, since on the WriteTank
    # group node that knob is unreliable.
    out_path = None
    wn_app = _get_writenode_app(engine)
    if wn_app is not None:
        try:
            out_path = wn_app.get_node_render_path(write_node)
        except Exception as exc:
            nuke.warning(
                "[render_complete] get_node_render_path failed, falling back "
                "to file knob: %s" % exc
            )
    if not out_path:
        try:
            out_path = write_node["file"].value()
        except Exception:
            out_path = None
    if not out_path:
        _debug_log("run_render_complete: EXIT - no render path")
        nuke.warning("[render_complete] Could not resolve render path; aborting.")
        nuke.message("Send to Review: could not resolve the render path for this node.")
        return

    flag_template = tk.templates["ep_nuke_shot_render_flag"]
    render_work_template = tk.templates["ep_nuke_shot_render_work"]

    # Derive the template fields from the ACTUAL resolved render path the
    # node renders to, rather than rebuilding them from context and guessing
    # the output token. out_path came from the writenode app's
    # get_node_render_path(), so it already carries the correct values
    # (including whatever the 'output' token resolves to - or none, when the
    # optional [_{nuke.output}] segment is empty). Skip SEQ so a concrete
    # frame number in the path doesn't prevent the parse.
    try:
        fields = render_work_template.get_fields(out_path, skip_keys=["SEQ"])
    except Exception as exc:
        _debug_log("run_render_complete: EXIT - get_fields raised: %r" % exc)
        nuke.warning("[render_complete] Could not parse render path fields: %s" % exc)
        nuke.message(
            "Send to Review: could not parse fields from the render path:\n%s" % exc
        )
        return

    # The output token (if any) is whatever the path resolved to - we do NOT
    # override it with the node name. It may legitimately be absent when the
    # optional {nuke.output} template segment is empty.
    output_name = fields.get("output")

    # Build the EXR pattern from the template/fields rather than trusting the
    # raw Write node file knob, which can be stale or hand-edited and drift
    # from the actual version/output values used elsewhere in this flag.
    render_work_fields = dict(fields)
    render_work_fields["SEQ"] = "%04d"
    # The watcher daemon that consumes this flag always runs on the Mac
    # Studio, regardless of which OS this hook fires from. Always resolve
    # the Mac-style path here so the flag is portable across platforms.
    # NOTE: Toolkit uses Python sys.platform names for the platform arg -
    # 'darwin' for macOS (NOT 'mac'), 'win32' for Windows, 'linux' for Linux.
    try:
        resolved_exr_pattern = render_work_template.apply_fields(
            render_work_fields, platform="darwin"
        )
    except Exception as exc:
        _debug_log("run_render_complete: EXIT - render_work apply_fields raised: %r" % exc)
        nuke.warning("[render_complete] EXR pattern resolution failed: %s" % exc)
        nuke.message("Send to Review: could not resolve render path template:\n%s" % exc)
        return

    # --- Prompt artist ---
    submitted_for_options = _get_submitted_for_options(sg)
    dialog = RenderCompleteDialog(submitted_for_options)
    if not dialog.exec_():
        # Artist cancelled - do not write flag
        _debug_log("run_render_complete: EXIT - dialog cancelled/closed")
        return
    values = dialog.values()

    # --- Gather metadata ---
    # Prefer the ACTUAL rendered frame range (parsed from the EXR files on
    # disk) over the project's global Root range, which reflects the
    # timeline/edit conform and can differ wildly from a given Write node's
    # real output.
    render_files = []
    if wn_app is not None:
        try:
            render_files = wn_app.get_node_render_files(write_node) or []
        except Exception as exc:
            nuke.warning("[render_complete] get_node_render_files failed: %s" % exc)
            render_files = []
    first_frame, last_frame = _frame_range_from_files(render_files, render_work_template)
    if first_frame is None:
        # Fall back to the Root range only if we couldn't enumerate frames.
        first_frame, last_frame = _frame_range_root()
    cut_in, cut_out = _cut_range(sg, ctx.entity["id"]) if ctx.entity else (None, None)

    # Embedded source timecode at the first rendered frame. The render frame
    # numbers are offset (clean 1001+), but the QT burn-in TC must reflect
    # the EXR's embedded source TC. Captured here at submission; the watcher
    # increments from this start TC. May be None if the render carries no
    # embedded timecode (handled gracefully downstream).
    start_tc = _read_embedded_start_tc(render_files, first_frame, render_work_template)

    # The artist is the Flow user signed in on this machine, NOT the
    # workstation login: on this show the two differ (2026-10-15).
    # user_id is what qt_watcher resolves for the manifest and Version.user.
    sg_user, artist_source = _flow_user(tk, sg)
    if sg_user:
        artist = sg_user.get("name") or sg_user.get("login") or ""
        artist_user_id = sg_user["id"]
    else:
        artist = getpass.getuser()
        artist_user_id = None
        nuke.warning("[render_complete] No Flow user (%s); flag carries "
                     "workstation login %r and no user_id"
                     % (artist_source, artist))

    flag_data = {
        "project_id": ctx.project["id"] if ctx.project else None,
        "project_name": ctx.project["name"] if ctx.project else None,
        "entity_type": ctx.entity["type"] if ctx.entity else None,
        "entity_id": ctx.entity["id"] if ctx.entity else None,
        "shot_code": fields.get("Shot"),
        "episode": fields.get("Episode"),
        "scene": fields.get("Scene"),
        "step": fields.get("Step"),
        # Parsed from the actual render path via ep_nuke_shot_render_work,
        # which now carries {vendor_code} between {Shot} and {Step}. Falls
        # back to the template's own "INH" default if somehow absent (e.g.
        # a render path from before this key existed).
        "vendor_code": fields.get("vendor_code") or "INH",
        "version": fields.get("version"),
        "output": output_name,
        "artist": artist,
        "user_id": artist_user_id,
        "user_source": artist_source,
        "date": datetime.datetime.now().strftime("%Y-%m-%d"),
        "frame_first": first_frame,
        "frame_last": last_frame,
        "start_timecode": start_tc,
        "cut_in": cut_in,
        "cut_out": cut_out,
        "exr_path_pattern": resolved_exr_pattern,
        "submitted_for": values["submitted_for"],
        "description": values["description"],
        "task_id": ctx.task["id"] if ctx.task else None,
    }

    # --- Write flag file ---
    try:
        flag_fields = dict(fields)
        flag_path = flag_template.apply_fields(flag_fields)
    except Exception as exc:
        _debug_log("run_render_complete: EXIT - flag_template apply_fields raised: %r" % exc)
        nuke.warning("[render_complete] Could not resolve flag path: %s" % exc)
        nuke.message("Send to Review: could not resolve flag path:\n%s" % exc)
        return

    flag_dir = os.path.dirname(flag_path)
    if not os.path.exists(flag_dir):
        os.makedirs(flag_dir)

    with open(flag_path, "w") as f:
        json.dump(flag_data, f, indent=2)

    nuke.tprint("[render_complete] Flag written: %s" % flag_path)
    return flag_path  # STUDIO_REVIEW_VERSION_UP_2026_12_04: caller reports, then versions up


# ---------------------------------------------------------------------------
# Manual "Send to Review" button entry point
#
# This is the PRIMARY trigger (the afterRender knob approach proved
# unreliable - see PIPELINE_REFERENCE.md / 2026-06-17 session notes). A
# PyScript button knob is added to each WriteTank node by the wiring in
# scene_operation_tk-nuke.py; the button calls:
#
#   __import__('render_complete_callback').send_to_review()
#
# The artist renders EXRs, reviews them, then clicks the button ON the
# WriteTank node that produced them. Because the button lives on that node,
# nuke.thisNode() resolves to it directly - no scanning or guessing which
# render to flag.
#
# Unlike the afterRender path, this resolves the render path via the
# supported tk-nuke-writenode handler API (compute_render_path /
# get_files_on_disk) rather than reading the WriteTank group's `file`
# knob (which is unreliable on the gizmo wrapper), and it verifies frames
# actually exist on disk before writing a flag.
# ---------------------------------------------------------------------------

def _get_writenode_app(engine):
    """Return the tk-nuke-writenode app instance, or None."""
    try:
        return engine.apps.get("tk-nuke-writenode")
    except Exception as exc:
        nuke.warning("[render_complete] Could not get writenode app: %s" % exc)
        return None


def _debug_log(message):
    """
    Append a line to a plain text log on disk, bypassing Nuke's logging
    APIs entirely. For diagnosing button-click behavior that doesn't surface
    in the Script Editor. Safe to leave in place - cheap and self-contained.
    """
    try:
        log_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "logs")  # <config>/flow/current/logs
        if not os.path.exists(log_dir):
            os.makedirs(log_dir)
        with open(os.path.join(log_dir, "send_to_review_debug.log"), "a") as f:
            stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            f.write("[%s] %s\n" % (stamp, message))
    except Exception:
        pass


def send_to_review():
    """
    Invoked from the 'Send to Review' button on a WriteTank node.
    Validates the node's frames exist, prompts the artist, and writes the
    review flag JSON for the Mac Studio watcher to pick up.
    """
    try:
        node = nuke.thisNode()
        if node is None:
            nuke.message("Send to Review: could not determine the node.")
            return

        engine = sgtk.platform.current_engine()
        if engine is None:
            nuke.message("Send to Review: no Flow (SGTK) engine running.")
            return

        wn_app = _get_writenode_app(engine)

        # Verify frames actually exist on disk before flagging. If we can't
        # get the app for some reason, fall back to a soft check so the
        # artist isn't hard-blocked, but warn.
        files_on_disk = []
        if wn_app is not None:
            try:
                files_on_disk = wn_app.get_node_render_files(node) or []
            except Exception as exc:
                nuke.warning(
                    "[render_complete] get_node_render_files failed, proceeding "
                    "without disk check: %s" % exc
                )
                files_on_disk = None  # unknown, not "empty"
        else:
            files_on_disk = None  # unknown

        if files_on_disk == [] and _is_repeat_after_version_up():
            # STUDIO_REVIEW_REPEAT_GUARD_2026_12_04: the click/keypress that closed the
            # "Sent to Review" message re-fired the button on the new,
            # still-empty version (log, 2026-12-04 14:39:16 -> :22).
            _debug_log("send_to_review: IGNORED - repeat trigger %.1fs after "
                       "version up to %s" % (_since_version_up(), _LAST_VERSION_UP[0]))
            return

        if files_on_disk == []:
            _debug_log("send_to_review: EXIT - no frames on disk")
            nuke.message(
                "Send to Review: no rendered frames found for this Write "
                "node yet.\n\nRender the node first, then click Send to "
                "Review."
            )
            return

        # Hand off to the shared flag-writing routine (prompts the artist
        # and writes the JSON). run_render_complete reads the node's render
        # path; pass the WriteTank node directly.
        flag_path = run_render_complete(node)
        if not flag_path:
            return  # cancelled or failed - script left as it is

        # STUDIO_REVIEW_VERSION_UP_2026_12_04: the submitted script is saved as it stands,
        # then the artist carries on in the next version, so the next
        # render cannot land on top of the frames just sent to review.
        version_note = _save_and_version_up(engine)
        nuke.message("Sent to Review.\n\nFlag written:\n%s\n\n%s"
                      % (flag_path, version_note))

    except Exception as exc:
        _debug_log("send_to_review: EXCEPTION %r" % exc)
        nuke.warning("[render_complete] send_to_review failed: %s" % exc)
        try:
            nuke.message("Send to Review failed: %s" % exc)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# STUDIO_REVIEW_VERSION_UP_2026_12_04
# Save, then version up, after a successful Send to Review.
# ---------------------------------------------------------------------------

_VERSION_RE = re.compile(r"_v(\d{3,})")

# STUDIO_REVIEW_REPEAT_GUARD_2026_12_04: (new script path, time) of the last version-up done here.
_LAST_VERSION_UP = [None, 0.0]
_REPEAT_WINDOW_S = 30.0


def _since_version_up():
    import time
    return time.time() - _LAST_VERSION_UP[1]


def _is_repeat_after_version_up():
    path = _LAST_VERSION_UP[0]
    if not path or _since_version_up() > _REPEAT_WINDOW_S:
        return False
    norm = lambda p: os.path.normcase(os.path.normpath(p or ""))
    return norm(nuke.root().name()) == norm(path)


def _next_free_version(tk, fields):
    """One past the highest v### among this Shot/vendor/Step's work
    scripts AND render folders (any output token), so the new version
    neither overwrites a script nor renders into an existing folder."""
    highest = fields["version"]
    probe = dict(fields)
    probe["version"] = 0
    globs = []
    try:
        globs.append(re.sub(r"_v0+(?=\.)", "_v*",
                            tk.templates["ep_nuke_shot_work"].apply_fields(probe)))
    except Exception as exc:
        nuke.warning("[render_complete] work-file glob failed: %s" % exc)
    try:
        rprobe = dict(probe)
        rprobe["SEQ"] = 1
        rprobe.pop("output", None)
        render_dir = os.path.dirname(os.path.dirname(
            tk.templates["ep_nuke_shot_render_work"].apply_fields(rprobe)))
        globs.append(os.path.join(render_dir, "%s_%s_%s*_v*" % (
            fields["Shot"], fields["vendor_code"], fields["Step"])))
    except Exception as exc:
        nuke.warning("[render_complete] render-folder glob failed: %s" % exc)
    for pattern in globs:
        for path in glob.glob(pattern):
            m = _VERSION_RE.search(os.path.basename(path))
            if m:
                highest = max(highest, int(m.group(1)))
    return highest + 1


def _save_and_version_up(engine):
    """Save the current script, then save it as the next free version.
    Returns a line for the artist; never raises."""
    current = nuke.root().name()
    if not current or current == "Root":
        return "Script is untitled - not saved or versioned up."
    try:
        nuke.scriptSave()
    except Exception as exc:
        _debug_log("version_up: save FAILED %r" % exc)
        return "Could not save the script (%s) - not versioned up." % exc

    tk = engine.sgtk
    template = tk.templates["ep_nuke_shot_work"]
    fields = template.get_fields(current) if template.validate(current) else None
    if not fields:
        _debug_log("version_up: %s is not an ep_nuke_shot_work path" % current)
        return ("Saved %s.\nNot a shot work file, so not versioned up."
                % os.path.basename(current))
    try:
        fields["version"] = _next_free_version(tk, fields)
        new_path = template.apply_fields(fields)
        if os.path.exists(new_path):
            raise RuntimeError("%s already exists" % new_path)
        nuke.scriptSaveAs(new_path, overwrite=0)
        if hasattr(engine, "save_context_to_script"):
            engine.save_context_to_script()
    except Exception as exc:
        _debug_log("version_up: FAILED %r" % exc)
        return ("Saved %s, but version up failed:\n%s"
                % (os.path.basename(current), exc))
    import time
    _LAST_VERSION_UP[:] = [new_path, time.time()]  # STUDIO_REVIEW_REPEAT_GUARD_2026_12_04
    _debug_log("version_up: %s -> %s" % (current, new_path))
    nuke.tprint("[render_complete] Versioned up: %s" % new_path)
    return ("Saved %s.\nNow working in %s."
            % (os.path.basename(current), os.path.basename(new_path)))

