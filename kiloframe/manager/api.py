"""The Manager's LAN API (TCP 8790) and UDP discovery responder (UDP 8790).

Safety (spec §5.3):
  * private / loopback / link-local client addresses only, everything else gets 403
  * every call except `pair` needs X-Kiloframe-Worker + X-Kiloframe-Secret; the Manager
    stores only a SHA-256 of each secret and compares in constant time
  * bad codes and bad secrets wait 0.5 s before the answer (slows guessing)
  * the Manager never sends a command line: tasks/next returns a TaskSpec only
"""
from __future__ import annotations

import base64
import ipaddress
import json
import logging
import re
import socket
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .. import __version__
from ..paths import roots_key
from ..model import Progress, WorkerCaps
from .pairing import PairingCodes, hash_secret, new_secret, secret_ok
from .queue import Queue

__all__ = ["ManagerService", "PairingCodes", "private_ip", "DISCOVER_MSG", "API_PREFIX"]

log = logging.getLogger("kiloframe.api")
DISCOVER_MSG = b"KILOFRAME_DISCOVER_V1"
API_PREFIX = "/api/v1/"
MAX_JSON = 1_000_000
MAX_THUMB = 200 * 1024
MAX_BODY = 5 * MAX_JSON
MAX_LOG_LINES = 500
BAD_AUTH_SLEEP_S = 0.5
SWEEP_EVERY_S = 15
_TASK_PATH = re.compile(r"^tasks/(\d+)/(heartbeat|finish|fail|thumb)$")


def private_ip(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(str(ip).split("%")[0])
        if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
            a = a.ipv4_mapped
        return a.is_private or a.is_loopback or a.is_link_local
    except ValueError:
        return False


class _Handler(BaseHTTPRequestHandler):
    server_version = "Kiloframe-Manager"
    svc: "ManagerService" = None  # set on the subclass

    def log_message(self, *a):
        pass

    # ------------------------------------------------------------- plumbing
    def _send(self, code: int, obj) -> None:
        body = json.dumps(obj, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path) -> None:
        size = path.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.end_headers()
        with path.open("rb") as f:
            while chunk := f.read(1 << 20):
                self.wfile.write(chunk)

    def _length(self) -> int:
        try:
            return max(0, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            return -1

    def _read_body(self) -> bool:
        """Read the whole request body before answering anything. Answering with unread
        bytes left makes Windows reset the connection, and the client then sees
        WinError 10053 instead of the answer."""
        n = self._length()
        if n < 0 or n > MAX_BODY:
            self._raw = None
            self.close_connection = True
            return False
        self._raw = self.rfile.read(n) if n else b""
        return True

    def _json(self) -> dict | None:
        raw = getattr(self, "_raw", None)
        if raw is None or len(raw) > MAX_JSON:
            return None
        if not raw:
            return {}
        try:
            d = json.loads(raw)
        except ValueError:
            return None
        return d if isinstance(d, dict) else None

    def _route(self) -> tuple[str, dict]:
        path, _, query = self.path.partition("?")
        if not path.startswith(API_PREFIX):
            return "", {}
        q = {}
        for part in query.split("&"):
            if "=" in part:
                k, v = part.split("=", 1)
                q[k] = v
        return path[len(API_PREFIX):].strip("/"), q

    def _worker(self) -> str | None:
        wid = self.headers.get("X-Kiloframe-Worker", "")
        sec = self.headers.get("X-Kiloframe-Secret", "")
        stored = self.svc.secret_hash(wid) if wid else None
        # compare even with no stored hash so timing doesn't reveal valid ids
        ok = secret_ok(sec, stored or hash_secret("x" * 32))
        return wid if ok and stored else None

    def _refuse_auth(self):
        time.sleep(BAD_AUTH_SLEEP_S)
        return self._send(401, {"error": "not paired or wrong secret"})

    # ------------------------------------------------------------- verbs
    def do_GET(self):
        if not private_ip(self.client_address[0]):
            return self._send(403, {"error": "LAN only"})
        route, _ = self._route()
        if not route:
            return self._send(404, {"error": "not found"})
        if not self._worker():
            return self._refuse_auth()
        if route == "update/manifest":
            rel = self.svc.release_fn()
            if not rel:
                return self._send(404, {"error": "This Manager has no verified release to share."})
            raw, sig, m = rel
            return self._send(200, {"manifest": base64.b64encode(raw).decode(),
                                    "sig": sig.decode().strip(), "version": m["version"]})
        if route == "update/exe":
            rel, exe = self.svc.release_fn(), self.svc.exe_fn()
            if not (rel and exe):
                return self._send(404, {"error": "This Manager has no verified release to share."})
            return self._send_file(exe)
        if route == "jobs":  # read-only queue view for worker-only PCs
            return self._send(200, {"jobs": self.svc.queue.jobs(), "manager": self.svc.name})
        m = re.match(r"^jobs/(\d+)$", route)
        if m:
            j = self.svc.queue.job(int(m.group(1)))
            return self._send(200, {"job": j}) if j else self._send(404, {"error": "no such job"})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        if not private_ip(self.client_address[0]):
            return self._send(403, {"error": "LAN only"})
        if not self._read_body():
            return self._send(413, {"error": "request too large"})
        route, query = self._route()
        if not route:
            return self._send(404, {"error": "not found"})
        try:
            if route == "pair":
                return self._pair()
            m = _TASK_PATH.match(route)
            if m and m.group(2) == "thumb" and len(self._raw) > MAX_THUMB:
                return self._send(413, {"error": "thumbnail over 200 KB"})
            wid = self._worker()
            if not wid:
                return self._refuse_auth()
            self.svc.touch(wid)
            if route == "hello":
                return self._hello(wid)
            if route == "tasks/next":
                return self._next(wid)
            if m:
                return getattr(self, "_" + m.group(2))(wid, int(m.group(1)), query)
            return self._send(404, {"error": "not found"})
        except Exception as e:  # noqa: BLE001
            log.exception("API %s failed", route)
            return self._send(500, {"error": str(e)})

    # ------------------------------------------------------------- endpoints
    def _pair(self):
        d = self._json()
        if d is None:
            return self._send(400, {"error": "bad request"})
        if not self.svc.pairing.use(str(d.get("code") or "")):
            return self._refuse_auth()
        name = str(d.get("name") or self.client_address[0])[:64]
        wid, secret = self.svc.add_worker(name)
        return self._send(200, {"worker_id": wid, "secret": secret, "roots": self.svc.roots,
                                "drive_letters": self.svc.drive_letters,
                                "manager": self.svc.name})

    def _hello(self, wid):
        d = self._json()
        if d is None or not isinstance(d.get("caps"), dict):
            return self._send(400, {"error": "caps missing"})
        caps = dict(d["caps"])
        caps["worker_id"] = wid  # a worker can only describe itself
        try:
            c = WorkerCaps.from_dict(caps)
        except TypeError as e:
            return self._send(400, {"error": f"bad caps: {e}"})
        self.svc.queue.update_worker(c)
        return self._send(200, {"ok": True, "manager": self.svc.name, "roots": self.svc.roots,
                                "drive_letters": self.svc.drive_letters,
                                "version": __version__})

    def _next(self, wid):
        caps = self.svc.queue.worker_caps(wid)
        if caps is None:
            return self._send(409, {"error": "send hello first"})
        # a PC on another version takes no tasks until it has updated (spec §7)
        if self.svc.take_update_request(wid) or caps.version != __version__:
            return self._send(200, {"task": None, "update": True, "version": __version__})
        t = self.svc.queue.next_task(caps)
        return self._send(200, {"task": t.to_dict() if t else None,
                                "roots_key": roots_key(self.svc.roots, self.svc.drive_letters)})

    def _heartbeat(self, wid, tid, _q):
        d = self._json()
        if d is None:
            return self._send(400, {"error": "bad request"})
        p = d.get("progress") or {}
        prog = Progress(frame=p.get("frame"), frac=p.get("frac"), saved=p.get("saved"))
        lines = [str(x) for x in (d.get("log") or [])][-MAX_LOG_LINES:]
        return self._send(200, {"action": self.svc.queue.heartbeat(tid, wid, prog, lines)})

    def _finish(self, wid, tid, _q):
        d = self._json()
        if d is None:
            return self._send(400, {"error": "bad request"})
        energy = d.get("energy") if isinstance(d.get("energy"), dict) else None
        self.svc.queue.finish(tid, wid, energy)
        return self._send(200, {"ok": True})

    def _fail(self, wid, tid, _q):
        d = self._json()
        if d is None:
            return self._send(400, {"error": "bad request"})
        self.svc.queue.fail(tid, wid, str(d.get("reason") or "unknown error"),
                            bool(d.get("oom")), on_gpu=bool(d.get("gpu")))
        return self._send(200, {"ok": True})

    def _thumb(self, wid, tid, q):
        data = self._raw or b""
        if not data:
            return self._send(400, {"error": "empty"})
        if not data.startswith(b"\xff\xd8"):
            return self._send(415, {"error": "JPEG only"})
        try:
            frame = int(q.get("frame", ""))
        except ValueError:
            return self._send(400, {"error": "frame missing"})
        if not self.svc.task_of(tid, wid):
            return self._send(409, {"error": "not your task"})
        name = f"{tid}_{frame}.jpg"
        self.svc.thumbs_dir.mkdir(parents=True, exist_ok=True)
        (self.svc.thumbs_dir / name).write_bytes(data)
        self.svc.queue.add_thumb(tid, frame, name)
        return self._send(200, {"ok": True})


class ManagerService:
    """LAN API + discovery + the heartbeat sweeper, for one Queue."""

    def __init__(self, queue: Queue, port: int = 8790, host: str = "0.0.0.0",
                 data_dir: Path | None = None, roots: list[str] | None = None,
                 drive_letters: dict | None = None, name: str = "Kiloframe"):
        from .. import config
        self.queue = queue
        self.host = host
        self.port = port
        self.udp_port = port
        self.data_dir = Path(data_dir) if data_dir else config.DATA_DIR
        self.thumbs_dir = self.data_dir / "thumbs"
        self.roots = list(roots or [])
        self.drive_letters = dict(drive_letters or {})
        self.name = name
        self.pairing = PairingCodes()
        from .. import updater
        self.release_fn = updater.own_release   # (manifest, sig, m) this PC can serve, or None
        self.exe_fn = updater.exe_path
        self.httpd: ThreadingHTTPServer | None = None
        self.udp: socket.socket | None = None
        self._stop = threading.Event()

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}{API_PREFIX}"

    # ------------------------------------------------------------- workers
    def add_worker(self, name: str) -> tuple[str, str]:
        wid, secret = uuid.uuid4().hex, new_secret()
        self.queue.db.x("INSERT INTO workers(id, name, secret_hash, paired_at, last_seen) "
                        "VALUES(?,?,?,?,?)", (wid, name, hash_secret(secret), time.time(),
                                              time.time()))
        return wid, secret

    def secret_hash(self, wid: str) -> str | None:
        r = self.queue.db.one("SELECT secret_hash FROM workers WHERE id=?", (wid,))
        return r["secret_hash"] if r else None

    def touch(self, wid: str) -> None:
        self.queue.db.x("UPDATE workers SET last_seen=? WHERE id=?", (time.time(), wid))

    def task_of(self, tid: int, wid: str) -> bool:
        r = self.queue.db.one("SELECT worker, last_failed_worker FROM tasks WHERE id=?", (tid,))
        return bool(r) and wid in (r["worker"], r["last_failed_worker"])

    def take_update_request(self, wid: str) -> bool:
        """'Update all PCs' was clicked: tell this worker once."""
        r = self.queue.db.one("SELECT update_requested FROM workers WHERE id=?", (wid,))
        if r and r["update_requested"]:
            self.queue.db.x("UPDATE workers SET update_requested=0 WHERE id=?", (wid,))
            return True
        return False

    def request_update_all(self) -> int:
        self.queue.db.x("UPDATE workers SET update_requested=1")
        return self.queue.db.one("SELECT COUNT(*) AS n FROM workers")["n"]

    def unpair(self, wid: str) -> None:
        self.queue.db.x("DELETE FROM workers WHERE id=?", (wid,))

    # ------------------------------------------------------------- life cycle
    def start(self) -> None:
        self._stop.clear()
        handler = type("H", (_Handler,), {"svc": self})
        self.httpd = ThreadingHTTPServer((self.host, self.port), handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, name="kf-api", daemon=True).start()
        u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            u.bind((self.host, self.port))
        except OSError:
            u.bind((self.host, 0))
        self.udp_port = u.getsockname()[1]
        self.udp = u
        threading.Thread(target=self._udp_loop, args=(u,), name="kf-discover",
                         daemon=True).start()
        threading.Thread(target=self._sweep_loop, name="kf-sweep", daemon=True).start()
        log.info("Manager API on %s:%s (discovery UDP %s)", self.host, self.port, self.udp_port)

    def _udp_loop(self, u: socket.socket) -> None:
        while self.udp is u:
            try:
                data, addr = u.recvfrom(256)
            except OSError:
                return
            if data.strip() == DISCOVER_MSG and private_ip(addr[0]):
                reply = json.dumps({"app": "kiloframe", "name": self.name, "port": self.port,
                                    "version": __version__}).encode()
                try:
                    u.sendto(reply, addr)
                except OSError:
                    pass

    def _sweep_loop(self) -> None:
        while not self._stop.wait(SWEEP_EVERY_S):
            try:
                n = self.queue.sweep()
                if n:
                    log.info("requeued %d task(s) from silent PCs", n)
            except Exception:  # noqa: BLE001
                log.exception("sweep failed")

    def stop(self) -> None:
        self._stop.set()
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None
        if self.udp:
            u, self.udp = self.udp, None
            u.close()
