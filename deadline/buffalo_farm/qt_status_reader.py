"""qt_status_reader.py -- the QT panel's data for Buffalo Farm.

Reads the status files the QT watcher, its bake and Make QT write to
<repo/pipeline>/config/flow/current/logs/qt_status/ (schema:
config/flow/alts/BUF_Mac_watcher/scripts/qt_status.py). Read-only; never
raises past list_qts().

    BUF_QT_STATUS_DIR   override the folder (same variable the writers use)
"""

import datetime
import json
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
# buffalo_farm -> deadline -> config ; then flow/current/logs/qt_status
DEFAULT_DIR = os.path.normpath(os.path.join(HERE, "..", "..", "flow", "current", "logs", "qt_status"))
ACTIVE = ("baking", "packaging")
STALE_AFTER_S = 15 * 60       # a bake/filing silent this long has probably died
FINISHED_WINDOW_S = 24 * 3600
MAX_FINISHED = 12


def status_dir():
    return os.environ.get("BUF_QT_STATUS_DIR") or DEFAULT_DIR


# A status file is replaced (temp file + rename) on every update, and on the
# share a read can land in the gap: the file is briefly missing or unreadable.
# Skipping it made rows blink out for one refresh, so the last good copy of
# each file is kept and shown for up to KEEP_S after a failed read.
KEEP_S = 120
_last_good = {}     # file name -> (row, time it was last read)


def _parse(iso):
    """Aware datetime. Files written before the offset was added are naive
    local time on the machine that wrote them; read those as local here."""
    t = datetime.datetime.fromisoformat(iso)
    return t if t.tzinfo else t.astimezone()


def _now():
    return datetime.datetime.now().astimezone()


def _age(iso):
    try:
        return (_now() - _parse(iso)).total_seconds()
    except Exception:
        return 1e12


def _elapsed(q):
    """Seconds from start to finish -- or to now, while it is still going."""
    try:
        start = _parse(q["started"])
    except Exception:
        return None
    try:
        end = _parse(q["finished"]) if q.get("state") in ("done", "failed") and q.get("finished") else _now()
    except Exception:
        end = _now()
    return max(0, int((end - start).total_seconds()))


def list_qts():
    """{"dir", "qts": [...], "error"}: active first, then waiting, then the
    most recent finished ones from the last day."""
    d = status_dir()
    out = {"dir": d, "qts": [], "error": ""}
    try:
        names = [n for n in os.listdir(d) if n.endswith(".json")]
    except FileNotFoundError:
        return out                      # nothing has been baked since this was installed
    except Exception as e:
        out["error"] = "cannot read %s: %s" % (d, e)
        return out
    rows = []
    now = time.time()
    for n in set(names) | set(k for k, (_r, t) in _last_good.items() if now - t < KEEP_S):
        try:
            with open(os.path.join(d, n)) as fh:
                q = json.load(fh)
            _last_good[n] = (q, now)
        except Exception:
            if n in _last_good and now - _last_good[n][1] < KEEP_S:
                q = dict(_last_good[n][0])          # mid-replace: show the last copy
            else:
                _last_good.pop(n, None)
                continue
        q = dict(q)
        age = _age(q.get("updated", ""))
        state = q.get("state", "unknown")
        if state in ("done", "failed") and age > FINISHED_WINDOW_S:
            continue
        if state in ACTIVE and age > STALE_AFTER_S:
            q["stale"] = True
        q["age_s"] = int(age)
        q["elapsed_s"] = _elapsed(q)
        rows.append(q)
    # live bakes first, then the queue, then anything that has gone quiet
    rank = {"baking": 0, "packaging": 0, "queued": 1}
    live = sorted((r for r in rows if r.get("state") in rank),
                  key=lambda r: (2 if r.get("stale") else rank[r["state"]], r.get("updated", "")))
    done = sorted((r for r in rows if r.get("state") not in rank),
                  key=lambda r: r.get("updated", ""), reverse=True)[:MAX_FINISHED]
    out["qts"] = live + done
    return out
