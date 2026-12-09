"""The window's local web UI + JSON API, on 127.0.0.1 only (Kilowatcher's pattern).

Checks on every request: the Host header must be 127.0.0.1:<port> or localhost:<port>
(blocks DNS rebinding); POSTs need application/json and, when sent, a matching Origin.
"""
from __future__ import annotations

import json
import logging
import ntpath
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import __version__, autostart, config, renderers
from .model import JobSpec, WorkerCaps
from .paths import inside_roots, to_unc

log = logging.getLogger("kiloframe.ui")
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/logo.png": ("logo.png", "image/png"),
    "/zenith-logo.png": ("zenith-logo.png", "image/png"),
    "/favicon.ico": ("logo.ico", "image/x-icon"),
}
HIDDEN_SETTINGS = ("worker_secret_enc",)
LOCKED_SETTINGS = ("worker_id", "worker_secret_enc", "manager_host", "manager_port")
ONLINE_S = 60
_THUMB = re.compile(r"^(\d+)_(\d+)\.jpg$")


# ------------------------------------------------------------------ views
def frame_strip(job: dict) -> list[dict]:
    out = []
    for t in job["tasks"]:
        done = set(t.get("frames_done") or [])
        for f in range(t["frames"][0], t["frames"][1] + 1):
            st = t["state"]
            if st == "running":
                st = "done" if f in done else "running"
            out.append({"frame": f, "state": st, "task": t["id"]})
    return out


def eta_s(job: dict, now: float | None = None) -> float | None:
    """Remaining time from the average seconds per frame of finished tasks."""
    if job["state"] not in ("running", "queued"):
        return None
    per_frame = []
    for t in job["tasks"]:
        if t["state"] == "done" and t["started_at"] and t["finished_at"]:
            n = t["frames"][1] - t["frames"][0] + 1
            per_frame.append((t["finished_at"] - t["started_at"]) / n)
    if not per_frame:
        return None
    running = sum(1 for t in job["tasks"] if t["state"] == "running") or 1
    left = job["frames_total"] - job["frames_done"]
    return max(0.0, left * (sum(per_frame) / len(per_frame)) / running)


def job_cost(job: dict) -> dict:
    """Energy and cost for a job. Until Kilowatcher's numbers arrive (Task 9), every task
    counts as 'not measured' — never as 0 kWh."""
    try:
        from . import energy  # Task 9
        return energy.job_totals(job["tasks"])
    except ImportError:
        return {"unmeasured_tasks": sum(1 for t in job["tasks"] if t["state"] == "done"),
                "measured": False}


def worker_view(w: dict, now: float) -> dict:
    caps = w.get("caps") or {}
    hw = caps.get("hw") or {}
    apps = []
    for app, insts in (caps.get("installs") or {}).items():
        vers = sorted({".".join(i["version"].split(".")[:2]) for i in insts}, reverse=True)
        if vers:
            apps.append(f"{renderers_label(app)} {', '.join(vers)}")
    gpus = [f"{g.get('name', 'GPU')}" + (f" {g['vram_gb']:.0f} GB" if g.get("vram_gb") else "")
            for g in hw.get("gpus") or []]
    online = bool(w.get("last_seen")) and now - w["last_seen"] < ONLINE_S
    state = "offline"
    if online:
        state = "rendering" if w.get("task") else ("paused" if not caps.get("render_enabled", True)
                                                   else "idle")
    return {"id": w["id"], "name": w["name"], "state": state, "last_seen": w.get("last_seen"),
            "version": caps.get("version"), "apps": apps, "gpus": gpus,
            "cpu": hw.get("cpu"), "threads": hw.get("threads"), "ram_gb": hw.get("ram_gb"),
            "gpu_busy": caps.get("gpu_busy"), "roots_ok": caps.get("roots_ok") or {},
            "device_override": caps.get("device_override"), "task": w.get("task")}


def renderers_label(name: str) -> str:
    return {"blender": "Blender", "unreal": "Unreal"}.get(name, name.title())


def waiting_reason(queue, job: dict, now: float | None = None) -> str | None:
    """Why a waiting job isn't rendering, in plain words; None when a PC can take it."""
    from .manager import match
    if job.get("state") != "queued" or any(t["state"] == "running" for t in job["tasks"]):
        return None
    task = queue.waiting_task(job["id"])
    if task is None:
        return None
    now = time.time() if now is None else now
    online = [w for w in queue.workers()
              if w["caps"] and w.get("last_seen") and now - w["last_seen"] < ONLINE_S]
    if not online:
        return "No PC is online. Start Kiloframe on a PC that renders."
    reasons = []
    for w in online:
        why = match.why_not(task, WorkerCaps.from_dict(w["caps"]))
        if why is None:
            return None  # this PC takes it at its next check (every few seconds)
        reasons.append(f"{w['name']} {why}")
    return "No PC can take it: " + "; ".join(reasons) + "."


# ------------------------------------------------------------------ job form
def this_pc_names() -> set[str]:
    import socket
    return {n.lower() for n in (socket.gethostname(), os.environ.get("COMPUTERNAME", ""),
                                "localhost", "127.0.0.1") if n}


def share_offer(scene: str, output: str) -> dict | None:
    """What one click could fix when the scene isn't in the farm's shared folders.

    A file on this PC's own drive -> share its project folder (never a whole drive).
    A file on a network share (a NAS, another PC, this PC's own share) -> add that share."""
    if scene.startswith("\\\\"):
        parts = scene.split("\\")
        if len(parts) > 4 and parts[2] and parts[3]:
            return {"kind": "add", "root": "\\\\" + parts[2] + "\\" + parts[3]}
        return None
    if not re.match(r"^[A-Za-z]:\\", scene):
        return None
    sdir = ntpath.dirname(ntpath.normpath(scene))
    folder = sdir
    odir = ntpath.dirname(ntpath.normpath(output)) if output else ""
    if odir and ntpath.splitdrive(odir)[0].lower() == ntpath.splitdrive(sdir)[0].lower():
        common = ntpath.commonpath([sdir, odir])
        if len(common.rstrip("\\")) > 2:  # not "D:" itself
            folder = common
    if len(folder.rstrip("\\")) <= 2:
        return None  # the file sits at the top of a drive: don't offer to share the drive
    name = re.sub(r"[^A-Za-z0-9 _.-]", "", ntpath.basename(folder)).strip()[:60] or "Kiloframe"
    return {"kind": "share", "folder": folder, "name": name}


def check_job(body: dict, roots: list[str], all_caps: list[WorkerCaps]) -> dict:
    """Validate the New job form. -> {"problems", "suggest_version", "spec"}."""
    from .manager import match
    problems: list[str] = []
    name = str(body.get("renderer") or "blender")
    try:
        r = renderers.get(name)
    except KeyError:
        return {"problems": [f"{renderers_label(name)} jobs come in a later version."],
                "suggest_version": None, "spec": None}
    try:
        spec = JobSpec(renderer=name, scene=to_unc(str(body.get("scene") or "").strip()),
                       frame_start=int(body.get("frame_start", 1)),
                       frame_end=int(body.get("frame_end", 1)),
                       chunk=int(body.get("chunk", 1)),
                       output=to_unc(str(body.get("output") or "").strip()),
                       device=str(body.get("device") or "auto"),
                       priority=max(0, min(100, int(body.get("priority", 50)))),
                       options=dict(body.get("options") or {}),
                       name=str(body.get("name") or "")[:120])
    except (TypeError, ValueError):
        return {"problems": ["Frames, frames per task and priority must be whole numbers."],
                "suggest_version": None, "spec": None}
    problems += r.validate(spec)
    offer = None
    out_dir = ntpath.dirname(spec.output)
    scene_ok = not spec.scene or inside_roots(spec.scene, roots)
    out_ok = not spec.output or inside_roots(out_dir, roots)
    if not scene_ok:
        offer = share_offer(spec.scene, spec.output)
    if offer and offer["kind"] == "share":
        problems.append(f"{offer['folder']} is only on this PC, so the other PCs can't open "
                        f"it. Make it a shared folder (button below) so every PC can.")
        out_ok = out_ok or inside_roots(out_dir, [offer["folder"]])
    elif offer:
        problems.append(f"{offer['root']} isn't one of the farm's shared folders yet.")
        out_ok = out_ok or inside_roots(out_dir, [offer["root"]])
    elif not scene_ok and roots:
        problems.append("The scene must be inside a shared folder (" + ", ".join(roots) +
                        ") so every PC can open it.")
    elif not scene_ok:
        problems.append("No shared folder is set up yet. Put the scene on a network drive "
                        "every PC can open, or add one in Settings → Shared drives.")
    elif spec.scene and not os.path.isfile(spec.scene):
        problems.append("The scene file can't be found.")
    if not out_ok:
        problems.append("The output folder must be inside a shared folder too, so every PC "
                        "can save frames there.")
    suggest = None
    if not problems:
        file_v = r.file_version(spec.scene)
        farm = match.farm_versions(all_caps, name)
        want = str(body.get("version") or "") or file_v
        if want and want not in farm:
            suggest = match.suggest_version(want, farm)
            label = renderers_label(name)
            if suggest:
                problems.append(f"No PC has {label} {want}. {label} {suggest} can open this "
                                f"file — use it?")
            elif farm:
                problems.append(f"No PC has {label} {want} or newer "
                                f"(the farm has {', '.join(sorted(farm))}).")
            else:
                problems.append(f"No PC with {label} has joined the farm yet.")
        if want:
            spec.options["version"] = want
    return {"problems": problems, "suggest_version": suggest, "spec": spec, "share_offer": offer}


# ------------------------------------------------------------------ server
def make_handler(rt, port: int):
    allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class H(BaseHTTPRequestHandler):
        server_version = "Kiloframe"

        def log_message(self, *a):
            pass

        def _send(self, code, body: bytes, ctype="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, default=str).encode())

        def _host_ok(self) -> bool:
            return self.headers.get("Host", "") in allowed

        # ------------------------------------------------------ GET
        def do_GET(self):
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            u = urlparse(self.path)
            q = parse_qs(u.query)
            try:
                if u.path in STATIC:
                    name, ctype = STATIC[u.path]
                    return self._send(200, (config.resource_dir() / "static" / name).read_bytes(),
                                      ctype)
                if u.path == "/api/state":
                    return self._json(self._state())
                if u.path == "/api/settings":
                    s = config.load()
                    for k in HIDDEN_SETTINGS:
                        s.pop(k, None)
                    return self._json({"settings": s, "version": __version__,
                                       "data_dir": str(config.DATA_DIR),
                                       "autostart": autostart.is_installed()})
                if u.path == "/api/jobs":
                    return self._json({"jobs": [self._job_row(j) for j in self._jobs()]})
                m = re.match(r"^/api/jobs/(\d+)$", u.path)
                if m:
                    return self._job_detail(int(m.group(1)), q.get("task", [None])[0])
                m = re.match(r"^/api/thumbs/(\d+)/([^/]+)$", u.path)
                if m:
                    return self._thumb(int(m.group(1)), m.group(2))
                if u.path == "/api/update":
                    a = rt.agent
                    st = rt.updater.status() if rt.updater else {
                        "current": __version__, "state": "follows-manager", "error": None,
                        "unavailable": None, "auto": config.load()["auto_update"]}
                    st["worker_error"] = a.update_error if a else None
                    st["worker_pending"] = a.update_pending if a else False
                    return self._json(st)
                if u.path == "/api/shares":
                    from . import shares
                    st = config.load()
                    return self._json({"shares": shares.status(st["shared_roots"],
                                                               st["drive_letters"]),
                                       "manager": rt.is_manager})
                if u.path == "/api/workers":
                    now = time.time()
                    ws = rt.queue.workers() if rt.queue else []
                    return self._json({"workers": [worker_view(w, now) for w in ws],
                                       "manager": rt.queue is not None})
                return self._send(404, b"not found", "text/plain")
            except Exception as e:  # noqa: BLE001
                log.exception("GET %s", u.path)
                return self._json({"error": str(e)}, 500)

        def _state(self) -> dict:
            s = config.load()
            svc = rt.service
            from .worker.client import _local_ips
            return {
                "version": __version__, "role": rt.role, "onboarded": s["onboarded"],
                "pc_name": s["pc_name"], "primary_app": s["primary_app"],
                "render_enabled": s["render_enabled"],
                "worker": rt.agent.status() if rt.agent else None,
                "paired": bool(s.get("worker_id")), "manager_host": s.get("manager_host"),
                "manager": {"running": svc is not None, "port": svc.port if svc else None,
                            "name": svc.name if svc else None, "ips": _local_ips(),
                            "error": rt.manager_error} if rt.is_manager else None,
            }

        def _jobs(self) -> list[dict]:
            if rt.queue:
                return rt.queue.jobs()
            c = rt.client()
            return c.jobs() if c else []

        def _job_row(self, j: dict) -> dict:
            return {k: j.get(k) for k in ("id", "name", "renderer", "scene", "output", "state",
                                          "priority", "progress", "frames_total", "frames_done",
                                          "frame_start", "frame_end", "created_at",
                                          "finished_at", "device")} | {
                "eta_s": eta_s(j), "cost": job_cost(j),
                "version": (j.get("options") or {}).get("version"),
                "running": sum(1 for t in j["tasks"] if t["state"] == "running"),
                "failed": sum(1 for t in j["tasks"] if t["state"] == "failed"),
                "waiting_reason": waiting_reason(rt.queue, j) if rt.queue else None}

        def _job_detail(self, jid: int, task: str | None):
            if rt.queue:
                j = rt.queue.job(jid)
            else:
                c = rt.client()
                j = c.job(jid) if c else None
            if not j:
                return self._json({"error": "no such job"}, 404)
            thumbs = []
            for t in j["tasks"]:
                for th in t.pop("thumbs", None) or []:
                    thumbs.append({"frame": th["frame"],
                                   "url": f"/api/thumbs/{jid}/{th['file']}" if rt.queue else None})
            tid = int(task) if task and task.isdigit() else None
            if tid is None:
                running = [t["id"] for t in j["tasks"] if t["state"] == "running"]
                tid = running[0] if running else (j["tasks"][0]["id"] if j["tasks"] else None)
            log_lines = rt.queue.log_tail(tid, 300) if (rt.queue and tid) else []
            return self._json({"job": self._job_row(j) | {"tasks": j["tasks"],
                                                          "options": j.get("options")},
                               "strip": frame_strip(j), "thumbs": sorted(
                                   thumbs, key=lambda x: x["frame"]),
                               "log_task": tid, "log": log_lines})

        def _thumb(self, jid: int, name: str):
            m = _THUMB.match(name)
            if not (m and rt.queue and rt.service):
                return self._send(404, b"not found", "text/plain")
            r = rt.queue.db.one("SELECT job_id FROM tasks WHERE id=?", (int(m.group(1)),))
            f = rt.service.thumbs_dir / name
            if not r or r["job_id"] != jid or not f.is_file():
                return self._send(404, b"not found", "text/plain")
            return self._send(200, f.read_bytes(), "image/jpeg")

        # ------------------------------------------------------ POST
        def do_POST(self):
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            origin = self.headers.get("Origin")
            if origin and origin.split("//")[-1] not in allowed:
                return self._send(403, b"bad origin", "text/plain")
            if "application/json" not in self.headers.get("Content-Type", ""):
                return self._send(415, b"json only", "text/plain")
            try:
                n = min(int(self.headers.get("Content-Length", 0)), 1_000_000)
                body = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(body, dict):
                    return self._json({"error": "bad request"}, 400)
                return self._post(urlparse(self.path).path, body)
            except Exception as e:  # noqa: BLE001
                log.exception("POST %s", self.path)
                return self._json({"error": str(e)}, 400)

        def _need_manager(self):
            if not rt.queue:
                self._json({"error": "Only the Manager PC can do this."}, 409)
                return False
            return True

        def _post(self, p: str, body: dict):
            if p == "/api/jobs":
                if not self._need_manager():
                    return
                caps = [WorkerCaps.from_dict(w["caps"]) for w in rt.queue.workers() if w["caps"]]
                res = check_job(body, config.load()["shared_roots"], caps)
                if res["problems"]:
                    return self._json({"problems": res["problems"],
                                       "suggest_version": res["suggest_version"],
                                       "share_offer": res["share_offer"]})
                spec = res["spec"]
                jid = rt.queue.submit(spec, renderers.get(spec.renderer).split(spec))
                return self._json({"job_id": jid})
            m = re.match(r"^/api/jobs/(\d+)/(pause|resume|cancel|priority|delete)$", p)
            if m:
                if not self._need_manager():
                    return
                jid, act = int(m.group(1)), m.group(2)
                if act == "priority":
                    rt.queue.set_priority(jid, int(body.get("priority", 50)))
                else:
                    getattr(rt.queue, f"{act}_job")(jid)
                return self._json({"ok": True})
            m = re.match(r"^/api/tasks/(\d+)/requeue$", p)
            if m:
                if not self._need_manager():
                    return
                rt.queue.requeue_task(int(m.group(1)))
                return self._json({"ok": True})
            if p == "/api/settings":
                for k in LOCKED_SETTINGS:
                    body.pop(k, None)
                old_role = config.load()["role"]
                s = config.save(body)
                rt.settings_changed(s)
                for k in HIDDEN_SETTINGS:
                    s.pop(k, None)
                return self._json({"settings": s, "restart": s["role"] != old_role})
            if p == "/api/onboard":
                s = config.save({"role": body.get("role") or "both",
                                 "primary_app": body.get("primary_app") or "blender",
                                 "auto_update": bool(body.get("auto_update", True)),
                                 "onboarded": True})
                if "autostart" in body:
                    autostart.install() if body["autostart"] else autostart.uninstall()
                return self._json({"ok": True, "restart": s["role"] != rt.role})
            if p == "/api/autostart":
                autostart.install() if body.get("on") else autostart.uninstall()
                return self._json({"autostart": autostart.is_installed()})
            if p == "/api/worker/pause":
                config.save({"render_enabled": not bool(body.get("on"))})
                if rt.agent:
                    rt.agent.pause(bool(body.get("on")))
                return self._json({"ok": True})
            if p == "/api/pair/code":
                if not rt.service:
                    return self._json({"error": "This PC isn't running the Manager."}, 409)
                from .worker.client import _local_ips
                return self._json({"code": rt.service.pairing.new_code(), "valid_s": 600,
                                   "ips": _local_ips(), "port": rt.service.port,
                                   "name": rt.service.name})
            if p == "/api/pair/discover":
                from .worker import client
                return self._json({"found": client.discover()})
            if p == "/api/pair/join":
                from .worker import client
                host = str(body.get("host") or "").strip()
                port = int(body.get("port") or config.LAN_PORT)
                try:
                    res = client.pair(host, port, str(body.get("code") or ""),
                                      config.load()["pc_name"])
                except Exception as e:  # noqa: BLE001
                    if getattr(e, "code", None) == 401:
                        return self._json({"error": "That code is wrong or has expired."}, 400)
                    return self._json({"error": f"Could not reach {host}:{port} – "
                                       f"{getattr(e, 'reason', None) or e}"}, 400)
                client.save_pairing(host, port, res)
                return self._json({"ok": True, "manager": res.get("manager")})
            if p == "/api/update/check":
                rt.check_updates()
                return self._json({"ok": True})
            if p == "/api/update/install":
                if not rt.updater:
                    return self._json({"error": "This PC updates from its Manager."}, 409)
                threading.Thread(target=rt.updater.install, daemon=True).start()
                return self._json({"ok": True})
            if p == "/api/workers/update-all":
                if not self._need_manager():
                    return
                return self._json({"ok": True, "pcs": rt.update_all()})
            if p == "/api/shares/fix":
                from . import shares
                st = config.load()
                root = str(body.get("root") or "")
                if root not in st["shared_roots"]:
                    return self._json({"error": "Not one of the shared folders."}, 400)
                res = shares.connect(root, st["drive_letters"].get(root), prompt=True)
                if rt.agent:
                    rt.agent.recheck_shares()
                return self._json(res)
            if p == "/api/shares/share":
                if not rt.is_manager:
                    return self._json({"error": "Only the Manager PC shares folders."}, 409)
                from . import shares
                folder = str(body.get("folder") or "").strip()
                name = str(body.get("name") or "").strip()
                res = shares.share_folder(folder, name)
                if res.get("ok"):
                    st = config.load()
                    if res["root"] not in st["shared_roots"]:
                        st = config.save({"shared_roots": st["shared_roots"] + [res["root"]]})
                        rt.settings_changed(st)
                return self._json(res)
            if p == "/api/shares/add":
                # a network share the user picked a file from: make it a farm shared folder
                if not rt.is_manager:
                    return self._json({"error": "Only the Manager PC changes shared folders."}, 409)
                from .paths import check_access, mapped_drives, mapped_letter
                root = str(body.get("root") or "").strip().rstrip("\\")
                parts = root.split("\\")
                if not (root.startswith("\\\\") and len(parts) == 4 and parts[2] and parts[3]):
                    return self._json({"error": "Use a network folder like \\\\server\\share."}, 400)
                a = check_access(root)
                if not (a["read"] and a["write"]):
                    return self._json({"ok": False, "problem": f"This PC can't save files in {root}."})
                st = config.load()
                if root not in st["shared_roots"]:
                    letters = dict(st["drive_letters"])
                    letter = mapped_letter(root, mapped_drives())  # keep this PC's letter, e.g. Z:
                    if letter and letter not in letters.values():
                        letters[root] = letter
                    st = config.save({"shared_roots": st["shared_roots"] + [root],
                                      "drive_letters": letters})
                    rt.settings_changed(st)
                return self._json({"ok": True, "root": root})
            if p == "/api/pick-file":
                return self._pick(body)
            if p == "/api/show":
                rt.show_window()
                return self._json({"ok": True})
            if p == "/api/quit":
                threading.Timer(0.3, rt.shutdown).start()
                return self._json({"ok": True})
            return self._send(404, b"not found", "text/plain")

        def _pick(self, body: dict):
            try:
                import webview
                win = webview.windows[0]
            except (ImportError, IndexError):
                return self._json({"error": "No window to open the file picker in."}, 409)
            if body.get("kind") == "folder":
                res = win.create_file_dialog(webview.FileDialog.FOLDER)
            else:
                res = win.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=False,
                                             file_types=("Blender files (*.blend)",
                                                         "All files (*.*)"))
            if not res:
                return self._json({"path": None})
            return self._json({"path": to_unc(res[0] if isinstance(res, (list, tuple)) else res)})

    return H


class UIServer:
    def __init__(self, rt, port: int | None = None, host: str | None = None):
        self.rt = rt
        self.host = host or config.HOST
        self.port = config.UI_PORT if port is None else port
        self.httpd: ThreadingHTTPServer | None = None

    def start(self) -> None:
        # bind first so an ephemeral port is known before the handler is built
        self.httpd = ThreadingHTTPServer((self.host, self.port), BaseHTTPRequestHandler,
                                         bind_and_activate=True)
        self.port = self.httpd.server_address[1]
        self.httpd.RequestHandlerClass = make_handler(self.rt, self.port)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.2},
                         name="kf-ui", daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/"

    def stop(self) -> None:
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None
