"""Running the slow work without blocking Blender (no bpy).

Job runs an executable as a child process (cargo, for Build Libraries), its output going to a log file. Task runs a Python function on a worker
thread. Both are polled the same way, from a timer: poll() never blocks. Sequence runs jobs and tasks one after
another.
"""
import concurrent.futures
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

KILL_DEADLINE_S = 2.0      # after a cancel, what's left of the child's process group is killed outright

RUNNING, OK, FAILED, CANCELLED = "running", "ok", "failed", "cancelled"
WINDOWS = sys.platform == "win32"


@dataclass
class Progress:
    state: str = RUNNING
    count: int = 0
    total: int = 0
    message: str = ""


class Job:
    """An executable run as a child process. parse(line) -> (count, total, message) or None reads its progress."""

    def __init__(self, args, cwd, log_path, parse=None, label=""):
        self.args, self.cwd, self.log_path, self.parse = [str(a) for a in args], cwd, log_path, parse
        self.label = label or os.path.basename(self.args[0])
        self.progress = Progress(message=self.label)
        self._proc = self._log = None
        self._read = 0
        self._partial = ""
        self._group = None

    def start(self):
        os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
        self._log = open(self.log_path, "ab")
        self._read = self._log.tell()
        self._proc = subprocess.Popen(self.args, cwd=self.cwd, stdout=self._log, stderr=subprocess.STDOUT,
                                      stdin=subprocess.DEVNULL, **new_group())
        self._group = self._proc.pid                           # its own process group (POSIX) / tree root (Windows)
        return self

    @property
    def returncode(self):
        """The process's exit code, or None while it runs or before it starts."""
        return self._proc.returncode if self._proc else None

    def poll(self):
        if self._proc is None:
            self.start()
        self._read_log()
        code = self._proc.poll()
        if code is None:
            return self.progress
        self._close()
        if self.progress.state == RUNNING:
            self.progress.state = OK if code == 0 else FAILED
            if code != 0:
                self.progress.message = f"{self.label} exited with code {code}; see {self.log_path}"
        return self.progress

    def cancel(self):
        """Stop the child and everything it started: SIGTERM to its process group now, SIGKILL to whatever is left
        of the group after KILL_DEADLINE_S (on a timer, so it happens even if nothing polls). Windows: taskkill /T /F."""
        self.progress.state = CANCELLED
        if self._proc is None:
            return
        if WINDOWS:
            self._kill(None)
            return
        self._kill(signal.SIGTERM)
        timer = threading.Timer(KILL_DEADLINE_S, self._kill, (signal.SIGKILL,))
        timer.daemon = True
        timer.start()

    def wait(self, timeout=None):
        """Block until the child exits (tests and the headless run only)."""
        if self._proc is not None:
            self._proc.wait(timeout)
        return self.poll()

    def tail(self, lines=12):
        """The last lines of the log, for a failure message."""
        try:
            with open(self.log_path, "rb") as f:
                f.seek(max(0, os.path.getsize(self.log_path) - 8192))
                text = f.read().decode(errors="replace")
        except OSError:
            return ""
        return "\n".join(text.replace("\r", "\n").splitlines()[-lines:])

    def _kill(self, sig):
        if WINDOWS:
            subprocess.run(["taskkill", "/PID", str(self._proc.pid), "/T", "/F"], capture_output=True)
            return
        try:
            os.killpg(self._group, sig)                        # the group outlives its first process
        except (ProcessLookupError, PermissionError):
            pass

    def _read_log(self):
        try:
            with open(self.log_path, "rb") as f:
                f.seek(self._read)
                chunk = f.read()
        except OSError:
            return
        self._read += len(chunk)
        text = self._partial + chunk.decode(errors="replace")
        parts = text.replace("\r", "\n").split("\n")
        self._partial = parts.pop()
        if self.parse is None:
            return
        for line in parts:
            got = self.parse(line)
            if got:
                self.progress.count, self.progress.total, self.progress.message = got

    def _close(self):
        if self._log is not None:
            self._log.close()
            self._log = None


class Task:
    """fn(task, *args) run on a worker thread. fn may report with task.report(count, total, message), put entries on
    task.queue, and should check task.cancelled between steps. Its return value is task.result."""

    def __init__(self, fn, *args, label=""):
        self.fn, self.args = fn, args
        self.label = label or getattr(fn, "__name__", "task")
        self.progress = Progress(message=self.label)
        self.queue = queue.Queue()
        self.result = None
        self.cancelled = False
        self._future = None
        self._lock = threading.Lock()

    def start(self):
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="survey_solver")
        try:
            self._future = executor.submit(self.fn, self, *self.args)
        finally:
            executor.shutdown(wait=False)
        return self

    def report(self, count, total, message=None):
        with self._lock:
            self.progress.count, self.progress.total = count, total
            if message is not None:
                self.progress.message = message

    def poll(self):
        if self._future is None:
            self.start()
        if not self._future.done() or self.progress.state != RUNNING:
            return self.progress
        error = self._future.exception()
        if error is not None:
            self.progress.state = FAILED
            self.progress.message = f"{self.label}: {type(error).__name__}: {error}"
        else:
            self.result = self._future.result()
            self.progress.state = CANCELLED if self.cancelled else OK
        return self.progress

    def cancel(self):
        self.cancelled = True
        if self._future is None or self._future.done():
            self.progress.state = CANCELLED

    def wait(self, timeout=None):
        if self._future is None:
            self.start()
        concurrent.futures.wait([self._future], timeout)
        return self.poll()


class Sequence:
    """Jobs and tasks run one after another. A step may also be a function of the results so far that returns the
    next steps (a list), for steps known only once an earlier one has run."""

    def __init__(self, steps, label=""):
        self.steps = list(steps)
        self.label = label
        self.results = []
        self.done_labels = []
        self.current = None
        self.progress = Progress(message=label)

    def poll(self):
        while self.progress.state == RUNNING:
            if self.current is None:
                if not self.steps:
                    self.progress.state = OK
                    break
                step = self.steps.pop(0)
                if not isinstance(step, (Job, Task, Sequence)):
                    self.steps[:0] = list(step(self.results))
                    continue
                self.current = step
            p = self.current.poll()
            self.progress.count, self.progress.total, self.progress.message = p.count, p.total, p.message
            if p.state == RUNNING:
                break
            if p.state != OK:
                self.progress.state = p.state
                break
            self.results.append(getattr(self.current, "result", None))
            self.done_labels.append(getattr(self.current, "label", ""))
            self.current = None
        return self.progress

    def cancel(self):
        self.progress.state = CANCELLED
        if self.current is not None:
            self.current.cancel()

    def wait(self, poll_s=0.05):
        while self.poll().state == RUNNING:
            time.sleep(poll_s)
        if self.current is not None:
            self.current.poll()
        return self.progress


def new_group():
    """Popen's keywords for a child in its own process group (so it can be killed with all it starts), with no console
    window of its own on Windows (a GUI app starting a console program gets one otherwise)."""
    if WINDOWS:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def kill_tree(pid):
    """Kill pid and everything it started: taskkill /T on Windows, its process group elsewhere (a child started with
    start_new_session leads its own)."""
    if not pid:
        return
    if WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        return
    try:
        os.killpg(int(pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def alive(pid):
    """Whether a process with this id is running."""
    if not pid:
        return False
    if WINDOWS:
        import ctypes
        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel.CloseHandle(handle)
        return bool(ok) and code.value == 259                  # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
