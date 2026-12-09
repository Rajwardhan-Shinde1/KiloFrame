"""The worker's side of the LAN API: find Managers, pair once, then one method per call."""
from __future__ import annotations

import json
import socket
import time
import urllib.request

from ..manager.api import API_PREFIX, DISCOVER_MSG, private_ip
from ..model import Progress, TaskSpec, WorkerCaps

TIMEOUT_S = 10
MAX_READ = 400_000_000  # the update exe; JSON answers are far smaller
# LAN only: never route Manager traffic through a system proxy
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _check_host(host: str) -> None:
    if private_ip(host):
        return
    try:
        ip = socket.gethostbyname(host)
    except OSError as e:
        raise ValueError(f"cannot resolve {host}") from e
    if not private_ip(ip):
        raise ValueError("only LAN addresses are allowed")


def _local_ips() -> list[str]:
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # no packet is sent for a UDP connect
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return sorted(i for i in ips if not i.startswith("127.") and private_ip(i))


def discover(timeout: float = 1.5, ports: list[int] | None = None,
             targets: list[str] | None = None) -> list[dict]:
    """Broadcast KILOFRAME_DISCOVER_V1 and collect every Manager that answers."""
    from .. import config
    ports = ports or [config.LAN_PORT]
    if targets is None:
        targets = ["255.255.255.255", "127.0.0.1"]
        for ip in _local_ips():  # directed /24 broadcasts get through more routers
            targets.append(".".join(ip.split(".")[:3]) + ".255")
    found: dict[str, dict] = {}
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    u.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    u.settimeout(0.2)
    for t in dict.fromkeys(targets):
        for p in ports:
            try:
                u.sendto(DISCOVER_MSG, (t, p))
            except OSError:
                pass
    end = time.time() + timeout
    while time.time() < end:
        try:
            data, addr = u.recvfrom(1024)
        except socket.timeout:
            continue
        except OSError:  # Windows reports ICMP "port unreachable" as a reset
            continue
        try:
            d = json.loads(data)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("app") == "kiloframe" and private_ip(addr[0]):
            port = int(d.get("port") or 0)
            found[f"{addr[0]}:{port}"] = {"host": addr[0], "port": port,
                                          "name": str(d.get("name") or addr[0])[:64],
                                          "version": d.get("version")}
    u.close()
    return sorted(found.values(), key=lambda f: (f["name"], f["host"], f["port"]))


def _request(host: str, port: int, method: str, path: str, body: bytes | None,
             headers: dict, timeout: float = TIMEOUT_S):
    _check_host(host)
    req = urllib.request.Request(f"http://{host}:{int(port)}{path}", data=body,
                                 method=method, headers=headers)
    with _opener.open(req, timeout=timeout) as r:  # noqa: S310 (LAN only)
        return r.read(MAX_READ), r.headers.get("Content-Type", "")


def pair(host: str, port: int, code: str, name: str) -> dict:
    """Send the code shown on the Manager -> {worker_id, secret, roots, drive_letters, manager}.
    Raises urllib.error.HTTPError 401 for a wrong, used or expired code."""
    raw, _ = _request(host, port, "POST", API_PREFIX + "pair",
                      json.dumps({"code": code, "name": name}).encode(),
                      {"Content-Type": "application/json"})
    return json.loads(raw)


def save_pairing(host: str, port: int, result: dict) -> dict:
    """Store the pairing in settings; the secret only DPAPI-encrypted."""
    from .. import config
    from ..manager.pairing import protect
    return config.save({"manager_host": host, "manager_port": int(port),
                        "worker_id": result["worker_id"],
                        "worker_secret_enc": protect(result["secret"]),
                        "shared_roots": result.get("roots") or config.load()["shared_roots"],
                        "drive_letters": result.get("drive_letters")
                        or config.load()["drive_letters"]})


class ManagerClient:
    def __init__(self, host: str, port: int, worker_id: str, secret: str):
        self.host, self.port = host, int(port)
        self.worker_id, self.secret = worker_id, secret

    @classmethod
    def from_settings(cls) -> "ManagerClient | None":
        from .. import config
        from ..manager.pairing import unprotect
        s = config.load()
        if not (s.get("manager_host") and s.get("worker_id") and s.get("worker_secret_enc")):
            return None
        return cls(s["manager_host"], s["manager_port"], s["worker_id"],
                   unprotect(s["worker_secret_enc"]))

    def _headers(self, ctype: str) -> dict:
        return {"Content-Type": ctype, "X-Kiloframe-Worker": self.worker_id,
                "X-Kiloframe-Secret": self.secret}

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        raw, _ = _request(self.host, self.port, method, path, data,
                          self._headers("application/json"))
        return json.loads(raw) if raw else {}

    # ------------------------------------------------------------- endpoints
    def hello(self, caps: WorkerCaps) -> dict:
        return self._call("POST", API_PREFIX + "hello", {"caps": caps.to_dict()})

    update_requested = False   # set by next_task: the Manager wants this PC to update
    roots_key = None           # set by next_task: fingerprint of the farm's shared folders

    def next_task(self) -> TaskSpec | None:
        d = self._call("POST", API_PREFIX + "tasks/next", {})
        self.update_requested = bool(d.get("update"))
        self.roots_key = d.get("roots_key")  # the Manager's shared folders changed?
        t = d.get("task")
        return TaskSpec.from_dict(t) if t else None

    def heartbeat(self, task_id: int, progress: Progress, log: list[str]) -> str:
        return self._call("POST", f"{API_PREFIX}tasks/{int(task_id)}/heartbeat",
                          {"progress": progress.__dict__, "log": list(log)}).get("action", "run")

    def finish(self, task_id: int, energy: dict | None) -> dict:
        return self._call("POST", f"{API_PREFIX}tasks/{int(task_id)}/finish", {"energy": energy})

    def fail(self, task_id: int, reason: str, oom: bool = False, gpu: bool = False) -> dict:
        return self._call("POST", f"{API_PREFIX}tasks/{int(task_id)}/fail",
                          {"reason": reason, "oom": bool(oom), "gpu": bool(gpu)})

    def thumb(self, task_id: int, frame: int, jpeg: bytes) -> dict:
        raw, _ = _request(self.host, self.port, "POST",
                          f"{API_PREFIX}tasks/{int(task_id)}/thumb?frame={int(frame)}", jpeg,
                          self._headers("image/jpeg"))
        return json.loads(raw) if raw else {}

    def jobs(self) -> list[dict]:
        return self._call("GET", API_PREFIX + "jobs").get("jobs", [])

    def job(self, job_id: int) -> dict | None:
        return self._call("GET", f"{API_PREFIX}jobs/{int(job_id)}").get("job")

    def update_manifest(self) -> dict:
        return self._call("GET", API_PREFIX + "update/manifest")

    def update_exe(self, limit: int) -> bytes:
        raw, _ = _request(self.host, self.port, "GET", API_PREFIX + "update/exe", None,
                          self._headers("application/octet-stream"), timeout=300)
        if len(raw) > limit:
            raise ValueError("download larger than expected")
        return raw
