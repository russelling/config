"""server.py -- the Buffalo farm viewer.

Starts a tiny web server on this machine only (127.0.0.1, random port),
then opens index.html in an Edge app window (no tabs, no address bar).
All farm access goes through farm.py, i.e. deadlinecommand.

    "Buffalo Farm.bat"  -> Deadline's own pythonw.exe -> this file

Exits on its own a few seconds after the window closes, or after 10
minutes with no word from any window.

Safety:
  * listens on 127.0.0.1 only, and refuses requests whose Host header is
    not this server (blocks DNS-rebinding from a web page);
  * every /api call needs this run's random token, which only the window
    it opened knows;
  * actions are allowed on your own jobs only, unless
    BUF_FARM_ANY_JOB=1 is set (for wranglers).

Environment (all optional):
  BUF_FARM_DEADLINECOMMAND  path to deadlinecommand (normally found)
  BUF_FARM_ANY_JOB=1        allow actions on other people's jobs, priority up to 100
  BUF_FARM_ARTIST_MAX_PRIORITY  highest priority an artist may set (default 75)
  BUF_FARM_NO_BROWSER=1     print the URL instead of opening a window
  BUF_FARM_PORT             fixed port instead of a random one
"""

import json
import os
import secrets
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import farm  # noqa: E402
import qt_status_reader  # noqa: E402  # STUDIO_BUFFALO_FARM_QT_PANEL_2026_12_18

APP = "Buffalo Farm"
TOKEN = secrets.token_urlsafe(24)
IDLE_EXIT_S = 600
BYE_EXIT_S = 8
ANY_JOB = os.environ.get("BUF_FARM_ANY_JOB") == "1"

_state = {"last_seen": time.time(), "bye_at": None}


def _local_dir():
    base = (os.environ.get("LOCALAPPDATA")
            or os.path.join(os.path.expanduser("~"), ".local", "share"))
    d = os.path.join(base, "BuffaloFarm")
    os.makedirs(d, exist_ok=True)
    return d


def _setup_logging():
    """pythonw has no console: send output to a log file people can find."""
    if sys.stdout is None or sys.stderr is None or os.environ.get("BUF_FARM_LOG_TO_FILE") == "1":
        f = open(os.path.join(_local_dir(), "buffalo_farm.log"), "a",
                 encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = f


def log(msg):
    print("%s  %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


class Handler(BaseHTTPRequestHandler):
    server_version = "BuffaloFarm/1"

    def log_message(self, fmt, *args):  # quiet; errors are logged explicitly
        pass

    # -- plumbing ----------------------------------------------------------
    def _host_ok(self):
        port = self.server.server_address[1]
        return self.headers.get("Host", "") in ("127.0.0.1:%d" % port,
                                                "localhost:%d" % port)

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body)
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _query(self):
        return urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)

    def _path(self):
        return urllib.parse.urlparse(self.path).path

    def _seen(self):
        _state["last_seen"] = time.time()
        _state["bye_at"] = None

    # -- GET ---------------------------------------------------------------
    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "bad host"})
        path, q = self._path(), self._query()
        if path in ("/", "/index.html"):
            if q.get("t", [""])[0] != TOKEN:
                return self._send(403, "Open Buffalo Farm from its launcher.",
                                  "text/plain; charset=utf-8")
            with open(os.path.join(HERE, "index.html"), encoding="utf-8") as f:
                html = f.read().replace("__BUF_TOKEN__", TOKEN)
            self._seen()
            return self._send(200, html, "text/html; charset=utf-8")
        if path.startswith("/api/"):
            return self._api("GET", path, q, None)
        return self._send(404, {"error": "not found"})

    # -- POST --------------------------------------------------------------
    def do_POST(self):
        if not self._host_ok():
            return self._send(403, {"error": "bad host"})
        path, q = self._path(), self._query()
        if path == "/api/bye":  # sendBeacon cannot set headers: token in URL
            if q.get("t", [""])[0] == TOKEN:
                _state["bye_at"] = time.time()
            return self._send(204, b"")
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            return self._send(400, {"error": "bad json"})
        return self._api("POST", path, q, body)

    # -- API ---------------------------------------------------------------
    def _api(self, method, path, q, body):
        if self.headers.get("X-Buf-Token") != TOKEN:
            return self._send(403, {"error": "bad token"})
        self._seen()
        one = lambda k, d="": q.get(k, [d])[0]  # noqa: E731
        try:
            if method == "GET" and path == "/api/ping":
                return self._send(200, {"ok": True})

            if method == "GET" and path == "/api/jobs":
                t0 = time.time()
                if one("fresh") == "1":
                    farm.forget_jobs()
                jobs = farm.list_jobs()
                return self._send(200, {
                    "ok": True, "user": farm.current_user(), "any_job": ANY_JOB,
                    "max_priority": farm.TOP_PRIORITY if ANY_JOB else farm.ARTIST_MAX_PRIORITY,
                    "jobs": jobs, "ms": int((time.time() - t0) * 1000)})

            if method == "GET" and path == "/api/qt":  # STUDIO_BUFFALO_FARM_QT_PANEL_2026_12_18
                return self._send(200, dict(qt_status_reader.list_qts(), ok=True))

            if method == "GET" and path == "/api/job":
                job_id = one("id")
                return self._send(200, {"ok": True, "job": farm.get_job(job_id),
                                        "tasks": farm.job_tasks(job_id)})

            if method == "GET" and path == "/api/reports":
                return self._send(200, dict(farm.reports(
                    one("id"), one("task") or None, one("kind", "error"),
                    int(one("limit", "5"))), ok=True))

            if method == "POST" and path == "/api/action":
                job_id, action = body.get("id", ""), body.get("action", "")
                job = farm.get_job(job_id)
                if not ANY_JOB and job["user"].lower() != farm.current_user().lower():
                    raise farm.FarmError(
                        "That is %s's job. Ask them, or a wrangler, to change it."
                        % job["user"])
                if action == "requeue_task":
                    msg = farm.requeue_task(job_id, body.get("task"))
                elif action == "priority":
                    msg = farm.set_priority(
                        job_id, body.get("value"),
                        farm.TOP_PRIORITY if ANY_JOB else farm.ARTIST_MAX_PRIORITY)
                elif action in farm.ACTIONS:
                    msg = farm.ACTIONS[action](job_id)
                else:
                    raise farm.FarmError("Unknown action %r" % action)
                farm.forget_jobs()
                log("action %s on %s (%s) by %s: %s" % (
                    action, job_id, job["title"], farm.current_user(), msg))
                return self._send(200, {"ok": True, "message": msg or "done"})

            if method == "POST" and path == "/api/open":
                return self._send(200, {"ok": True,
                                        "opened": farm.open_folder(body.get("path", ""))})

            return self._send(404, {"ok": False, "error": "unknown endpoint"})
        except farm.FarmError as e:
            return self._send(200, {"ok": False, "error": str(e)})
        except Exception as e:  # keep the window alive; record the cause
            log("ERROR %s %s\n%s" % (method, path, traceback.format_exc()))
            return self._send(500, {"ok": False,
                                    "error": "%s: %s" % (type(e).__name__, e)})


# ------------------------------------------------------------------ window --

def _find_edge():
    for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.isfile(p):
            return p
    return None


def open_window(url):
    if os.environ.get("BUF_FARM_NO_BROWSER") == "1":
        print("Buffalo Farm: %s" % url, flush=True)
        return
    edge = _find_edge()
    if edge:
        profile = os.path.join(_local_dir(), "edge_profile")
        subprocess.Popen([edge, "--app=" + url, "--window-size=1500,950",
                          "--user-data-dir=" + profile, "--no-first-run",
                          "--no-default-browser-check"])
    else:
        import webbrowser
        webbrowser.open(url)


def _watchdog(server):
    while True:
        time.sleep(2)
        now = time.time()
        bye = _state["bye_at"]
        if bye and now - bye > BYE_EXIT_S:
            log("window closed, exiting")
            break
        if now - _state["last_seen"] > IDLE_EXIT_S:
            log("idle for %ds, exiting" % IDLE_EXIT_S)
            break
    server.shutdown()


def main():
    _setup_logging()
    try:
        farm.dc()
    except farm.FarmError as e:
        log(str(e))
        raise SystemExit(str(e))
    port = int(os.environ.get("BUF_FARM_PORT") or 0)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    port = server.server_address[1]
    url = "http://127.0.0.1:%d/?t=%s" % (port, TOKEN)
    log("%s on port %d, deadlinecommand %s" % (APP, port, farm.dc()))
    threading.Thread(target=_watchdog, args=(server,), daemon=True).start()
    open_window(url)
    server.serve_forever()


if __name__ == "__main__":
    main()
