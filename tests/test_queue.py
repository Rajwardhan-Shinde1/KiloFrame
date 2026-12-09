from kiloframe import __version__
import pytest

from kiloframe.manager.queue import Queue
from kiloframe.model import JobSpec, Progress, TaskSpec, WorkerCaps


def caps(wid):
    return WorkerCaps(worker_id=wid, name=wid, version=__version__, installs={}, hw={},
                      gpu_busy=False, render_enabled=True, roots_ok={})


def tasks_for(spec, ranges):
    return [TaskSpec(task_id=0, job_id=0, renderer=spec.renderer, scene=spec.scene, frames=r,
                     output=spec.output, device=spec.device, options={}, needs={})
            for r in ranges]


def submit(q, name="job", priority=50, ranges=((1, 2),), now=0.0):
    spec = JobSpec(renderer="blender", scene=r"\\s\e\a.blend", frame_start=ranges[0][0],
                   frame_end=ranges[-1][1], chunk=2, output=r"\\s\e\out\####.png",
                   priority=priority, name=name)
    return q.submit(spec, tasks_for(spec, ranges), now=now)


@pytest.fixture
def q(tmp_path):
    return Queue(tmp_path / "q.db")


def test_priority_then_age(q):
    low = submit(q, "low", priority=10, now=0)
    high = submit(q, "high", priority=90, now=1)
    assert q.next_task(caps("A"), now=2).job_id == high
    q2_old = submit(q, "old", priority=50, now=3)
    submit(q, "new", priority=50, now=4)
    assert q.next_task(caps("B"), now=5).job_id == q2_old
    assert low  # still queued behind the others


def test_heartbeat_timeout_requeues_and_counts_attempt(q):
    jid = submit(q)
    t = q.next_task(caps("A"), now=0)
    assert q.heartbeat(t.task_id, "A", Progress(1, 0.5, None), ["Fra:1"], now=10) == "run"
    assert q.sweep(now=129) == 0          # 119 s since the last heartbeat
    assert q.sweep(now=131) == 1          # 121 s: back in the queue
    t2 = q.next_task(caps("B"), now=132)
    assert t2.task_id == t.task_id
    assert q.job(jid)["tasks"][0]["attempts"] == 1


def test_three_failures_then_failed(q):
    jid = submit(q)
    for i, w in enumerate(["A", "B", "C"]):
        t = q.next_task(caps(w), now=i * 100)
        q.fail(t.task_id, w, "boom", oom=False, now=i * 100 + 1)
    task = q.job(jid)["tasks"][0]
    assert task["state"] == "failed" and task["attempts"] == 3
    assert q.job(jid)["state"] == "failed"
    q.requeue_task(task["id"])
    task = q.job(jid)["tasks"][0]
    assert task["state"] == "queued" and task["attempts"] == 0


def test_retry_prefers_other_worker(q):
    submit(q)
    t = q.next_task(caps("A"), now=0)
    q.fail(t.task_id, "A", "boom", oom=False, now=1)
    assert q.next_task(caps("A"), now=2) is None          # A waits so another PC can try
    assert q.next_task(caps("B"), now=3).task_id == t.task_id
    q.fail(t.task_id, "B", "boom", oom=False, now=4)
    assert q.next_task(caps("A"), now=40).task_id == t.task_id  # nobody else came for 30 s


def test_pause_stops_handout_cancel_signals(q):
    a = submit(q, "a", ranges=((1, 2), (3, 4)))
    t = q.next_task(caps("A"), now=0)
    q.pause_job(a)
    assert q.next_task(caps("B"), now=1) is None
    assert q.heartbeat(t.task_id, "A", Progress(None, None, None), [], now=2) == "run"
    q.resume_job(a)
    assert q.next_task(caps("B"), now=3) is not None
    q.cancel_job(a)
    assert q.heartbeat(t.task_id, "A", Progress(None, None, None), [], now=4) == "cancel"
    assert q.job(a)["state"] == "cancelled"


def test_finish_stores_energy_and_completes_job(q):
    jid = submit(q)
    t = q.next_task(caps("A"), now=0)
    q.finish(t.task_id, "A", {"cpu_wh": 2.0, "gpu_wh": 0, "base_share_wh": 0.5}, now=5)
    j = q.job(jid)
    assert j["tasks"][0]["energy"]["cpu_wh"] == 2.0 and j["tasks"][0]["worker"] == "A"
    assert j["state"] == "done"


def test_heartbeat_from_wrong_worker_is_cancel(q):
    submit(q)
    t = q.next_task(caps("A"), now=0)
    assert q.heartbeat(t.task_id, "B", Progress(None, None, None), [], now=1) == "cancel"


def test_logs_are_appended(q):
    jid = submit(q)
    t = q.next_task(caps("A"), now=0)
    q.heartbeat(t.task_id, "A", Progress(1, 0.1, None), ["line 1", "line 2"], now=1)
    q.heartbeat(t.task_id, "A", Progress(1, 0.2, None), ["line 3"], now=2)
    assert q.log_tail(t.task_id, 10) == ["line 1", "line 2", "line 3"]
    assert jid


def test_set_priority(q):
    a = submit(q, "a", priority=10, now=0)
    submit(q, "b", priority=50, now=1)
    q.set_priority(a, 99)
    assert q.next_task(caps("A"), now=2).job_id == a
