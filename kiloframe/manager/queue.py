"""The Manager's job queue: jobs split into tasks, handed to workers that ask for work.

Task states: queued -> running -> done | failed, or cancelled.
Rules (spec §5.2): highest priority first, then oldest job; 3 attempts per task; a task
whose worker sends no heartbeat for 120 s goes back in the queue (counts as an attempt);
after a failure the same PC waits 30 s so another PC can try first.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

from ..model import JobSpec, Progress, TaskSpec, WorkerCaps
from .db import DB

MAX_ATTEMPTS = 3
HEARTBEAT_TIMEOUT_S = 120
SAME_WORKER_RETRY_WAIT_S = 30
LOG_LINE_MAX = 2000

Eligible = Callable[[TaskSpec, WorkerCaps], bool]
OnFail = Callable[[dict, WorkerCaps | None, bool], dict]   # (needs, caps, oom) -> new needs


class Queue:
    def __init__(self, db_path: Path, eligible: Eligible | None = None,
                 on_fail: OnFail | None = None):
        self.db = DB(db_path)
        self.logs_dir = Path(db_path).parent / "logs"
        self.eligible: Eligible = eligible or (lambda t, c: True)
        self.on_fail: OnFail = on_fail or (lambda needs, caps, oom, **kw: needs)

    # ------------------------------------------------------------------ submit
    def submit(self, spec: JobSpec, tasks: list[TaskSpec], now: float | None = None) -> int:
        now = time.time() if now is None else now
        with self.db.lock:
            jid = self.db.x(
                "INSERT INTO jobs(name,renderer,scene,output,device,frame_start,frame_end,chunk,"
                "priority,options_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (spec.name or Path(spec.scene).stem, spec.renderer, spec.scene, spec.output,
                 spec.device, spec.frame_start, spec.frame_end, spec.chunk,
                 int(spec.priority), json.dumps(spec.options), now))
            for t in tasks:
                self.db.x("INSERT INTO tasks(job_id,frame_start,frame_end,needs_json) "
                          "VALUES(?,?,?,?)", (jid, t.frames[0], t.frames[1], json.dumps(t.needs)))
        return jid

    # ------------------------------------------------------------------ hand out
    def _spec(self, row) -> TaskSpec:
        return TaskSpec(task_id=row["tid"], job_id=row["job_id"], renderer=row["renderer"],
                        scene=row["scene"], frames=(row["frame_start"], row["frame_end"]),
                        output=row["output"], device=row["device"],
                        options=json.loads(row["options_json"] or "{}"),
                        needs=json.loads(row["needs_json"] or "{}"))

    def next_task(self, caps: WorkerCaps, now: float | None = None) -> TaskSpec | None:
        now = time.time() if now is None else now
        with self.db.lock:
            rows = self.db.q(
                "SELECT t.id AS tid, t.job_id, t.frame_start, t.frame_end, t.needs_json, "
                "t.last_failed_worker, t.failed_at, j.renderer, j.scene, j.output, j.device, "
                "j.options_json FROM tasks t JOIN jobs j ON j.id = t.job_id "
                "WHERE t.state = 'queued' AND j.paused = 0 AND j.cancelled = 0 "
                "ORDER BY j.priority DESC, j.created_at, j.id, t.frame_start")
            for r in rows:
                if r["last_failed_worker"] == caps.worker_id and r["failed_at"] is not None \
                        and now - r["failed_at"] < SAME_WORKER_RETRY_WAIT_S:
                    continue
                spec = self._spec(r)
                if not self.eligible(spec, caps):
                    continue
                self.db.x("UPDATE tasks SET state='running', worker=?, started_at=?, "
                          "heartbeat_at=?, progress_json='{}' WHERE id=? AND state='queued'",
                          (caps.worker_id, now, now, spec.task_id))
                return spec
        return None

    # ------------------------------------------------------------------ worker reports
    def heartbeat(self, task_id: int, worker_id: str, progress: Progress,
                  log_lines: list[str], now: float | None = None) -> str:
        now = time.time() if now is None else now
        with self.db.lock:
            r = self.db.one("SELECT t.state, t.worker, t.job_id, t.frames_done, j.cancelled "
                            "FROM tasks t JOIN jobs j ON j.id=t.job_id WHERE t.id=?", (task_id,))
            if not r or r["state"] != "running" or r["worker"] != worker_id or r["cancelled"]:
                return "cancel"
            done = json.loads(r["frames_done"] or "[]")
            if progress.saved and progress.frame is not None and progress.frame not in done:
                done.append(progress.frame)
            self.db.x("UPDATE tasks SET heartbeat_at=?, progress_json=?, frames_done=? WHERE id=?",
                      (now, json.dumps(progress.__dict__), json.dumps(done), task_id))
            self._append_log(r["job_id"], task_id, log_lines)
        return "run"

    def finish(self, task_id: int, worker_id: str, energy: dict | None,
               now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self.db.lock:
            self.db.x("UPDATE tasks SET state='done', finished_at=?, energy_json=? "
                      "WHERE id=? AND worker=? AND state='running'",
                      (now, json.dumps(energy) if energy else None, task_id, worker_id))
            self._maybe_finish_job(task_id, now)

    def set_energy(self, task_id: int, energy: dict) -> None:
        """Energy can arrive after the task (Kilowatcher flushes once a minute)."""
        self.db.x("UPDATE tasks SET energy_json=? WHERE id=?", (json.dumps(energy), task_id))

    def fail(self, task_id: int, worker_id: str, reason: str, oom: bool = False,
             now: float | None = None, caps: WorkerCaps | None = None,
             on_gpu: bool = False) -> None:
        now = time.time() if now is None else now
        with self.db.lock:
            r = self.db.one("SELECT attempts, needs_json, state, worker FROM tasks WHERE id=?",
                            (task_id,))
            if not r or r["state"] != "running" or r["worker"] != worker_id:
                return
            self._fail_row(task_id, r, worker_id, reason, oom, now, caps, on_gpu)

    def _fail_row(self, task_id, r, worker_id, reason, oom, now, caps, on_gpu=False):
        attempts = r["attempts"] + 1
        if caps is None and worker_id:
            caps = self.worker_caps(worker_id)
        needs = json.loads(r["needs_json"] or "{}")
        if on_gpu:
            j = self.db.one("SELECT j.device FROM tasks t JOIN jobs j ON j.id=t.job_id "
                            "WHERE t.id=?", (task_id,))
            needs = self.on_fail(needs, caps, oom, on_gpu=True,
                                 device=j["device"] if j else "auto")
        else:
            needs = self.on_fail(needs, caps, oom)
        state = "failed" if attempts >= MAX_ATTEMPTS else "queued"
        self.db.x("UPDATE tasks SET state=?, attempts=?, worker=NULL, last_failed_worker=?, "
                  "failed_at=?, last_error=?, last_oom=?, needs_json=? WHERE id=?",
                  (state, attempts, worker_id, now, (reason or "")[:500], int(oom),
                   json.dumps(needs), task_id))
        self._maybe_finish_job(task_id, now)

    def _maybe_finish_job(self, task_id: int, now: float) -> None:
        r = self.db.one("SELECT job_id FROM tasks WHERE id=?", (task_id,))
        if not r:
            return
        left = self.db.one("SELECT COUNT(*) AS n FROM tasks WHERE job_id=? AND state IN "
                           "('queued','running')", (r["job_id"],))["n"]
        if left == 0:
            self.db.x("UPDATE jobs SET finished_at=? WHERE id=? AND finished_at IS NULL",
                      (now, r["job_id"]))

    def sweep(self, now: float | None = None) -> int:
        """Requeue running tasks whose PC stopped sending heartbeats."""
        now = time.time() if now is None else now
        n = 0
        with self.db.lock:
            for r in self.db.q("SELECT id, attempts, needs_json, state, worker FROM tasks "
                               "WHERE state='running' AND heartbeat_at < ?",
                               (now - HEARTBEAT_TIMEOUT_S,)):
                self._fail_row(r["id"], r, r["worker"], "The PC stopped responding", False, now,
                               None)
                n += 1
        return n

    # ------------------------------------------------------------------ user actions
    def pause_job(self, job_id: int) -> None:
        self.db.x("UPDATE jobs SET paused=1 WHERE id=?", (job_id,))

    def resume_job(self, job_id: int) -> None:
        self.db.x("UPDATE jobs SET paused=0 WHERE id=?", (job_id,))

    def cancel_job(self, job_id: int) -> None:
        with self.db.lock:
            self.db.x("UPDATE jobs SET cancelled=1, finished_at=? WHERE id=?",
                      (time.time(), job_id))
            self.db.x("UPDATE tasks SET state='cancelled' WHERE job_id=? AND state IN "
                      "('queued','running')", (job_id,))

    def requeue_task(self, task_id: int) -> None:
        self.db.x("UPDATE tasks SET state='queued', attempts=0, worker=NULL, "
                  "last_failed_worker=NULL, failed_at=NULL WHERE id=? AND state IN "
                  "('failed','cancelled','done')", (task_id,))
        r = self.db.one("SELECT job_id FROM tasks WHERE id=?", (task_id,))
        if r:
            self.db.x("UPDATE jobs SET cancelled=0, finished_at=NULL WHERE id=?", (r["job_id"],))

    def set_priority(self, job_id: int, priority: int) -> None:
        self.db.x("UPDATE jobs SET priority=? WHERE id=?", (max(0, min(100, int(priority))),
                                                          job_id))

    def delete_job(self, job_id: int) -> None:
        with self.db.lock:
            self.db.x("DELETE FROM thumbs WHERE task_id IN (SELECT id FROM tasks WHERE job_id=?)",
                      (job_id,))
            self.db.x("DELETE FROM tasks WHERE job_id=?", (job_id,))
            self.db.x("DELETE FROM jobs WHERE id=?", (job_id,))

    # ------------------------------------------------------------------ thumbnails
    def add_thumb(self, task_id: int, frame: int, file: str) -> None:
        self.db.x("INSERT OR REPLACE INTO thumbs(task_id, frame, file) VALUES(?,?,?)",
                  (task_id, frame, file))

    # ------------------------------------------------------------------ workers
    def update_worker(self, caps: WorkerCaps, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self.db.x("INSERT INTO workers(id, name, caps_json, last_seen) VALUES(?,?,?,?) "
                  "ON CONFLICT(id) DO UPDATE SET name=excluded.name, caps_json=excluded.caps_json,"
                  " last_seen=excluded.last_seen",
                  (caps.worker_id, caps.name, json.dumps(caps.to_dict()), now))

    def workers(self) -> list[dict]:
        out = []
        for r in self.db.q("SELECT id, name, caps_json, last_seen, update_requested FROM workers "
                           "ORDER BY name"):
            running = self.db.one("SELECT id, job_id, progress_json FROM tasks "
                                  "WHERE worker=? AND state='running'", (r["id"],))
            out.append({"id": r["id"], "name": r["name"], "last_seen": r["last_seen"],
                        "caps": json.loads(r["caps_json"] or "{}"),
                        "update_requested": bool(r["update_requested"]),
                        "task": dict(running) if running else None})
        return out

    def worker_caps(self, worker_id: str) -> WorkerCaps | None:
        r = self.db.one("SELECT caps_json FROM workers WHERE id=?", (worker_id,))
        return WorkerCaps.from_dict(json.loads(r["caps_json"])) if r and r["caps_json"] else None

    # ------------------------------------------------------------------ views
    @staticmethod
    def _job_state(j, states: list[str]) -> str:
        if j["cancelled"]:
            return "cancelled"
        if states and all(s == "done" for s in states):
            return "done"
        if "failed" in states and not any(s in ("queued", "running") for s in states):
            return "failed"
        if j["paused"]:
            return "paused"
        if "running" in states:
            return "running"
        return "queued"

    def job(self, job_id: int) -> dict | None:
        j = self.db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
        if not j:
            return None
        tasks = []
        for t in self.db.q("SELECT * FROM tasks WHERE job_id=? ORDER BY frame_start", (job_id,)):
            tasks.append({
                "id": t["id"], "frames": [t["frame_start"], t["frame_end"]], "state": t["state"],
                "attempts": t["attempts"], "worker": t["worker"] or t["last_failed_worker"],
                "last_error": t["last_error"], "oom": bool(t["last_oom"]),
                "progress": json.loads(t["progress_json"] or "{}"),
                "frames_done": json.loads(t["frames_done"] or "[]"),
                "energy": json.loads(t["energy_json"]) if t["energy_json"] else None,
                "needs": json.loads(t["needs_json"] or "{}"),
                "started_at": t["started_at"], "finished_at": t["finished_at"],
                "thumbs": [dict(x) for x in self.db.q(
                    "SELECT frame, file FROM thumbs WHERE task_id=? ORDER BY frame", (t["id"],))],
            })
        d = dict(j)
        d["options"] = json.loads(d.pop("options_json") or "{}")
        d["tasks"] = tasks
        d["state"] = self._job_state(j, [t["state"] for t in tasks])
        total = sum(t["frames"][1] - t["frames"][0] + 1 for t in tasks) or 1
        done = sum(t["frames"][1] - t["frames"][0] + 1 for t in tasks if t["state"] == "done")
        running = sum(len(t["frames_done"]) for t in tasks if t["state"] == "running")
        d["frames_total"], d["frames_done"] = total, done + running
        d["progress"] = (done + running) / total
        return d

    def waiting_task(self, job_id: int) -> TaskSpec | None:
        """The job's first task still waiting for a PC (for "why is it waiting?")."""
        r = self.db.one(
            "SELECT t.id AS tid, t.job_id, t.frame_start, t.frame_end, t.needs_json, "
            "j.renderer, j.scene, j.output, j.device, j.options_json FROM tasks t "
            "JOIN jobs j ON j.id = t.job_id WHERE t.job_id = ? AND t.state = 'queued' "
            "ORDER BY t.frame_start LIMIT 1", (job_id,))
        return self._spec(r) if r else None

    def jobs(self, limit: int = 200) -> list[dict]:
        ids = [r["id"] for r in self.db.q("SELECT id FROM jobs ORDER BY id DESC LIMIT ?", (limit,))]
        out = []
        for i in ids:
            j = self.job(i)
            for t in j["tasks"]:
                t.pop("thumbs", None)
            out.append(j)
        return out

    # ------------------------------------------------------------------ logs
    def _log_path(self, job_id: int, task_id: int) -> Path:
        return self.logs_dir / str(job_id) / f"{task_id}.log"

    def _append_log(self, job_id: int, task_id: int, lines: list[str]) -> None:
        if not lines:
            return
        p = self._log_path(job_id, task_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8", errors="replace") as f:
            for line in lines:
                f.write(str(line)[:LOG_LINE_MAX].rstrip("\r\n") + "\n")

    def log_tail(self, task_id: int, n: int = 200) -> list[str]:
        r = self.db.one("SELECT job_id FROM tasks WHERE id=?", (task_id,))
        if not r:
            return []
        p = self._log_path(r["job_id"], task_id)
        if not p.exists():
            return []
        return p.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
