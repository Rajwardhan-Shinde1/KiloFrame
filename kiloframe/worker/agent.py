"""The worker: asks the Manager for a task, checks it, runs the renderer, reports back.

Rules (spec §5.2, §5.3, §5.7):
  * the Manager sends a TaskSpec, never a command line; the worker validates it (paths
    inside the shared roots, renderer known, a matching install here) and builds argv
  * the render runs at below-normal priority inside a Windows Job object, so a cancel
    kills the whole process tree
  * heartbeat every 10 s with progress and new log lines (at most 500 per beat); a
    "cancel" answer stops the render
  * every saved frame gets a 320 px JPEG thumbnail
"""
from __future__ import annotations

import dataclasses
import io
import logging
import ntpath
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from .. import __version__, renderers
from ..manager import match
from ..model import Progress, TaskSpec, WorkerCaps
from ..paths import check_access, inside_roots, roots_key

log = logging.getLogger("kiloframe.worker")

BELOW_NORMAL = 0x00004000   # BELOW_NORMAL_PRIORITY_CLASS
NO_WINDOW = 0x08000000      # CREATE_NO_WINDOW
THUMB_PX = 320
THUMB_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"}
MAX_LINES_PER_BEAT = 500
ERROR_WORDS = ("error", "exception", "failed", "traceback", "can't", "cannot")


def default_caps(settings: dict, installs: dict | None = None, hw: dict | None = None) -> WorkerCaps:
    """What this PC can do, for `hello`."""
    from ..hw import busy_apps_running, hardware
    if installs is None:
        installs = {r.name: r.detect() for r in renderers.all()}
    roots_ok = {}
    for root in settings.get("shared_roots") or []:
        a = check_access(root)
        roots_ok[root] = bool(a["read"] and a["write"])
    return WorkerCaps(worker_id=settings.get("worker_id") or "", name=settings.get("pc_name") or "",
                      version=__version__, installs=installs, hw=hw or hardware(),
                      gpu_busy=bool(busy_apps_running(settings.get("gpu_busy_apps") or [])),
                      render_enabled=bool(settings.get("render_enabled", True)),
                      roots_ok=roots_ok,
                      device_override=settings.get("device_override") or "job")


def make_thumb(path: str) -> bytes | None:
    """320 px JPEG of a frame file (under 200 KB), or None for formats we skip (EXR...)."""
    if Path(path).suffix.lower() not in THUMB_EXT:
        return None
    from PIL import Image
    try:
        with Image.open(path) as im:
            im.thumbnail((THUMB_PX, THUMB_PX))
            im = im.convert("RGB")
            for q in (82, 65, 45):
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=q)
                if buf.tell() < 190_000:
                    return buf.getvalue()
    except Exception:  # noqa: BLE001  (half-written or odd file: no thumbnail)
        log.debug("thumbnail failed for %s", path, exc_info=True)
    return None


def task_tag(t: TaskSpec) -> str:
    """Tag Kilowatcher books this render's watts under ([A-Za-z0-9_-]{1,64})."""
    return str(int(t.task_id))


class _Job:
    """A Windows Job object with kill-on-close: killing it ends the whole process tree."""

    def __init__(self):
        self.h = None
        try:
            import win32job
            self.h = win32job.CreateJobObject(None, "")
            info = win32job.QueryInformationJobObject(
                self.h, win32job.JobObjectExtendedLimitInformation)
            info["BasicLimitInformation"]["LimitFlags"] |= \
                win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(
                self.h, win32job.JobObjectExtendedLimitInformation, info)
        except Exception:  # noqa: BLE001
            log.warning("no Job object; cancel falls back to killing the process tree")
            self.h = None

    def add(self, proc: subprocess.Popen) -> None:
        if self.h is None:
            return
        try:
            import win32api
            import win32con
            import win32job
            ph = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE,
                                      False, proc.pid)
            win32job.AssignProcessToJobObject(self.h, ph)
            win32api.CloseHandle(ph)
        except Exception:  # noqa: BLE001
            log.warning("could not put pid %s in the Job object", proc.pid, exc_info=True)

    def kill(self, proc: subprocess.Popen | None) -> None:
        # first the tree by hand (covers children started before the Job assignment)
        if proc is not None:
            try:
                import psutil
                p = psutil.Process(proc.pid)
                kids = p.children(recursive=True)
                for k in kids:
                    k.kill()
                p.kill()
            except Exception:  # noqa: BLE001
                pass
        if self.h is not None:
            try:
                import win32job
                win32job.TerminateJobObject(self.h, 1)
            except Exception:  # noqa: BLE001
                pass

    def close(self) -> None:
        if self.h is not None:
            try:
                self.h.Close()
            except Exception:  # noqa: BLE001
                pass
            self.h = None


class WorkerAgent:
    HELLO_EVERY_S = 600
    POLL_EVERY_S = 5
    HEARTBEAT_EVERY_S = 10
    RETRY_EVERY_S = 10

    def __init__(self, client_factory: Callable, settings_fn: Callable[[], dict],
                 caps_fn: Callable[[dict], WorkerCaps] | None = None,
                 renderer_override: Callable[[str], object] | None = None,
                 energy_fn: Callable[[str, float], dict | None] | None = None,
                 ensure_fn: Callable[..., list] | None = None,
                 update_fn: Callable[[object], dict] | None = None,
                 on_restart: Callable[[], None] | None = None,
                 save_fn: Callable[[dict], object] | None = None):
        self.client_factory = client_factory
        if save_fn is None:
            from ..config import save as save_fn
        self.save_fn = save_fn
        self.settings_fn = settings_fn
        self.caps_fn = caps_fn or default_caps
        self.renderer_for = renderer_override or renderers.get
        self.energy_fn = energy_fn or (lambda tag, since: None)  # Task 9: energy.collect
        if ensure_fn is None:
            from ..shares import ensure_roots as ensure_fn
        self.ensure_fn = ensure_fn
        self._roots_key = None
        self.shares: list[dict] = []
        if update_fn is None:
            from ..updater import update_worker
            update_fn = lambda client: update_worker(client, on_restart=on_restart)  # noqa: E731
        self.update_fn = update_fn
        self._update_pending = False
        self.update_error: str | None = None
        self._paused = False
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._state = "idle"
        self._task: TaskSpec | None = None
        self._progress = Progress()
        self._proc: subprocess.Popen | None = None
        self._job: _Job | None = None
        self._caps: WorkerCaps | None = None
        self._caps_at = 0.0
        self._error: str | None = None

    # ------------------------------------------------------------- control
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="kf-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 15) -> None:
        self._stop.set()
        self._wake.set()
        self._kill()
        if self._thread:
            self._thread.join(timeout)

    def pause(self, on: bool) -> None:
        """Paused: the running task finishes, no new task is taken."""
        self._paused = bool(on)
        self._caps_at = 0.0  # tell the Manager at the next poll
        self._wake.set()

    def request_update(self) -> None:
        """Update when the current task (if any) has finished."""
        self._update_pending = True
        self._wake.set()

    @property
    def update_pending(self) -> bool:
        return self._update_pending

    def recheck_shares(self) -> None:
        """After a Fix: check the shared folders again and tell the Manager."""
        self._roots_key = None
        self._wake.set()

    def status(self) -> dict:
        with self._lock:
            t = self._task
            return {"state": self._state, "error": self._error,
                    "task": {"id": t.task_id, "job_id": t.job_id, "frames": list(t.frames),
                             "scene": t.scene} if t else None,
                    "progress": dict(self._progress.__dict__)}

    def _set(self, state: str, error: str | None = None) -> None:
        with self._lock:
            self._state, self._error = state, error

    # ------------------------------------------------------------- main loop
    def _loop(self) -> None:
        while not self._stop.is_set():
            wait = self.POLL_EVERY_S
            try:
                wait = self._tick()
            except Exception as e:  # noqa: BLE001  (Manager off, network down...)
                log.info("worker: %s", e)
                self._set("no-manager", str(getattr(e, "reason", None) or e))
                self._caps_at = 0.0
                wait = self.RETRY_EVERY_S
            self._wake.wait(wait)
            self._wake.clear()

    def _tick(self) -> float:
        client = self.client_factory()
        if client is None:
            self._set("no-manager", "Not paired with a Manager")
            return self.RETRY_EVERY_S
        s = self.settings_fn()
        self._ensure_shares(s)
        paused = self._paused or not s.get("render_enabled", True)
        caps = self._refresh_caps(client, s, paused)
        if self._update_pending:  # only reached between tasks
            return self._update(client)
        if paused:
            self._set("paused")
            return self.POLL_EVERY_S
        self._set("idle")
        task = client.next_task()
        key = getattr(client, "roots_key", None)
        if key and key != roots_key(s.get("shared_roots") or [], s.get("drive_letters") or {}):
            self._caps_at = 0.0  # say hello again now: its answer has the new list
        if getattr(client, "update_requested", False):
            self._update_pending = True
            return 0.0
        if task is None:
            return self.POLL_EVERY_S
        self.run_task(client, task, caps, s)
        return 0.0  # ask again right away

    def _ensure_shares(self, s: dict) -> None:
        """On start and whenever the roots change (e.g. after pairing): connect any shared
        folder this PC can't reach. Never shows a dialog; the Fix button in Settings does."""
        roots, letters = list(s.get("shared_roots") or []), dict(s.get("drive_letters") or {})
        key = (tuple(roots), tuple(sorted(letters.items())))
        if key == self._roots_key:
            return
        self._roots_key = key
        try:
            self.shares = self.ensure_fn(roots, letters, prompt=False)
        except Exception:  # noqa: BLE001
            log.exception("shared-folder check failed")
        self._caps = None  # report the new roots_ok with the next hello

    def _follow_roots(self, reply: dict, s: dict) -> None:
        """The Manager's shared folders are the farm's: take them (never an empty list)."""
        roots = [str(r) for r in (reply.get("roots") or []) if r]
        letters = {str(k): str(v) for k, v in (reply.get("drive_letters") or {}).items()}
        if not roots:
            return
        if roots != list(s.get("shared_roots") or []) or letters != dict(s.get("drive_letters") or {}):
            log.info("shared folders from the Manager: %s", roots)
            self.save_fn({"shared_roots": roots, "drive_letters": letters})
            self._caps_at = 0.0  # next tick: connect them, check them, report roots_ok

    UPDATE_RETRY_S = 60

    def _update(self, client) -> float:
        self._set("updating")
        try:
            res = self.update_fn(client) or {}
        except Exception as e:  # noqa: BLE001
            res = {"state": "error", "error": str(e)}
        state = res.get("state")
        if res.get("restarting"):
            return self.UPDATE_RETRY_S  # this process is about to quit
        if state == "uptodate":
            self._update_pending = False
            self.update_error = None
            return 0.0
        if state == "off":  # can't update here; ask again in a minute, never spin
            self._update_pending = False
            self.update_error = "This PC can't update itself (running from source)."
            self._set("updating", self.update_error)
            return self.UPDATE_RETRY_S
        self.update_error = res.get("error") or "Update failed"
        log.warning("update failed: %s", self.update_error)
        self._set("updating", self.update_error)
        return self.UPDATE_RETRY_S

    def _refresh_caps(self, client, s: dict, paused: bool) -> WorkerCaps:
        """hello on start, every 10 minutes, and when pause or the busy GPU flips."""
        now = time.time()
        caps = self._caps
        if caps is None or now - self._caps_at > self.HELLO_EVERY_S:
            caps = self.caps_fn(s)
        else:
            from ..hw import busy_apps_running
            caps.gpu_busy = bool(busy_apps_running(s.get("gpu_busy_apps") or []))
        flags = (caps.gpu_busy, not paused)
        old = (self._caps.gpu_busy, self._caps.render_enabled) if self._caps else None
        caps.render_enabled = not paused
        if old != flags or now - self._caps_at > self.HELLO_EVERY_S:
            reply = client.hello(caps) or {}
            self._caps_at = now
            if reply.get("version") and reply["version"] != __version__:
                self._update_pending = True  # follow the Manager's version
            self._follow_roots(reply, s)
        self._caps = caps
        return caps

    # ------------------------------------------------------------- one task
    def run_task(self, client, t: TaskSpec, caps: WorkerCaps, s: dict) -> str:
        """Run one task to the end. Returns done | failed | cancelled."""
        with self._lock:
            self._task, self._progress = t, Progress()
            self._state, self._error = "rendering", None
        try:
            return self._run(client, t, caps, s)
        finally:
            with self._lock:
                self._task, self._proc = None, None
                self._state = "idle"

    @staticmethod
    def _live_caps(caps: WorkerCaps, s: dict) -> WorkerCaps:
        """caps with the busy-GPU flag as it is right now (training may have just started)."""
        from ..hw import busy_apps_running
        busy = bool(busy_apps_running(s.get("gpu_busy_apps") or []))
        return dataclasses.replace(caps, gpu_busy=caps.gpu_busy or busy)

    def _refuse(self, client, t: TaskSpec, reason: str) -> str:
        log.warning("task %s refused: %s", t.task_id, reason)
        client.fail(t.task_id, reason, False)
        return "failed"

    def _run(self, client, t: TaskSpec, caps: WorkerCaps, s: dict) -> str:
        roots = s.get("shared_roots") or []
        try:
            renderer = self.renderer_for(t.renderer)
        except KeyError:
            return self._refuse(client, t, f"This PC has no {t.renderer} renderer")
        if not inside_roots(t.scene, roots):
            return self._refuse(client, t, f"The scene {t.scene} is outside the shared folders")
        folder = ntpath.dirname(t.output)
        if not inside_roots(folder, roots):
            return self._refuse(client, t, f"The output {folder} is outside the shared folders")
        install = match.pick_install(t, caps)
        if install is None:
            want = t.needs.get("version") or ""
            return self._refuse(client, t, f"No {t.renderer} {want} on this PC".replace("  ", " "))
        try:
            os.makedirs(folder, exist_ok=True)
            if not os.path.isdir(folder):
                raise OSError
        except OSError:
            return self._refuse(client, t, f"Can't write to {folder}")
        # the real device for this PC: CPU while the GPU is busy (training), after a GPU
        # failure, or when this PC is set to CPU; the Manager's "auto" never reaches Blender
        t = dataclasses.replace(t, device=match.effective_device(t, self._live_caps(caps, s)))
        argv = renderer.command(t, install, task_tag(t),
                                never_run_scripts=bool(s.get("never_run_scene_scripts")))
        return self._execute(client, t, renderer, argv)

    def _execute(self, client, t: TaskSpec, renderer, argv: list[str]) -> str:
        started = time.time()
        job = _Job()
        try:
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, creationflags=BELOW_NORMAL | NO_WINDOW,
                                    encoding="utf-8", errors="replace", bufsize=1)
        except OSError as e:
            job.close()
            return self._refuse(client, t, f"Could not start {t.renderer}: {e.strerror or e}")
        job.add(proc)
        with self._lock:
            self._proc, self._job = proc, job

        pending: list[str] = []
        saved: list[tuple[int | None, str]] = []
        last = {"frame": None, "frac": None, "error": None, "tail": None, "oom": False,
                "gpu": t.device == "gpu"}
        got = threading.Event()

        def reader():
            for line in proc.stdout:
                line = line.rstrip("\r\n")
                with self._lock:
                    pending.append(line)
                    if line.strip():
                        last["tail"] = line.strip()
                    if any(w in line.lower() for w in ERROR_WORDS):
                        last["error"] = line.strip()
                    if renderer.is_oom(line):
                        last["oom"] = True
                    if line.startswith("KILOFRAME_DEVICE "):
                        last["gpu"] = line.split()[1].upper() not in ("CPU", "ENGINE")
                    p = renderer.parse_line(line)
                    if p is not None:
                        if p.saved:
                            saved.append((last["frame"], p.saved))
                            got.set()
                        else:
                            if p.frame is not None:
                                last["frame"] = p.frame
                            if p.frac is not None:
                                last["frac"] = p.frac
                            self._progress = Progress(last["frame"], last["frac"], None)

        rt = threading.Thread(target=reader, name="kf-render-log", daemon=True)
        rt.start()
        n_saved = 0
        cancelled = False
        try:
            while True:
                exited = proc.poll() is not None
                if exited:
                    rt.join(10)
                with self._lock:
                    lines, pending[:] = pending[:MAX_LINES_PER_BEAT], pending[MAX_LINES_PER_BEAT:]
                    new_saved, saved[:] = list(saved), []
                    more = bool(pending)
                beats = [(fr, path) for fr, path in new_saved] or [None]
                for i, item in enumerate(beats):
                    if item is None:
                        prog = Progress(last["frame"], last["frac"], None)
                    else:
                        prog = Progress(item[0], 1.0, item[1])
                        n_saved += 1
                    try:
                        action = client.heartbeat(t.task_id, prog, lines if i == 0 else [])
                    except Exception as e:  # noqa: BLE001  (keep rendering; the Manager may be back soon)
                        log.info("heartbeat failed: %s", e)
                        action = "run"
                    if item is not None and item[0] is not None:
                        thumb = make_thumb(item[1])
                        if thumb:
                            try:
                                client.thumb(t.task_id, item[0], thumb)
                            except Exception:  # noqa: BLE001
                                log.info("thumbnail upload failed", exc_info=True)
                    if action == "cancel":
                        cancelled = True
                        break
                if cancelled or self._stop.is_set():
                    job.kill(proc)
                    cancelled = True
                    break
                if exited and not more:
                    break
                if not exited:
                    got.wait(self.HEARTBEAT_EVERY_S)
                    got.clear()
        finally:
            if proc.poll() is None:
                job.kill(proc)
            try:
                proc.wait(15)
            except subprocess.TimeoutExpired:
                pass
            job.close()

        if cancelled:
            log.info("task %s cancelled", t.task_id)
            return "cancelled"
        rc = proc.returncode
        expected = t.frames[1] - t.frames[0] + 1
        if rc == 0 and n_saved >= expected:
            energy = None
            try:
                energy = self.energy_fn(task_tag(t), started)
            except Exception:  # noqa: BLE001  (cost is optional; never fail a render for it)
                log.info("energy lookup failed", exc_info=True)
            client.finish(t.task_id, energy)
            return "done"
        if rc == 0:
            reason = f"Only {n_saved} of {expected} frames were saved"
        else:
            reason = last["error"] or last["tail"] or f"{t.renderer} stopped with code {rc}"
        client.fail(t.task_id, reason[:500], bool(last["oom"]), gpu=bool(last["gpu"]))
        return "failed"

    def _kill(self) -> None:
        with self._lock:
            proc, job = self._proc, self._job
        if proc is not None and job is not None:
            job.kill(proc)
