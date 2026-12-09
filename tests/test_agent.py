from kiloframe import __version__
import sys
import time
from pathlib import Path

import psutil
import pytest

from kiloframe.manager import api, match
from kiloframe.manager.queue import Queue
from kiloframe.model import Install, JobSpec, WorkerCaps
from kiloframe.renderers import get
from kiloframe.renderers.blender import BlenderRenderer
from kiloframe.worker import client
from kiloframe.worker.agent import WorkerAgent

FAKE = Path(__file__).parent / "fixtures" / "fake_renderer.py"


class FakeRenderer(BlenderRenderer):
    """Blender's log parsing, but runs fake_renderer.py; job option 'fake' adds its flags."""
    started = 0

    def command(self, task, install, task_tag, never_run_scripts=False):
        FakeRenderer.started += 1
        return [sys.executable, str(FAKE), str(task.frames[0]), str(task.frames[1]),
                task.output, *task.options.get("fake", [])]


@pytest.fixture
def farm(tmp_path):
    root = tmp_path / "share"
    other = tmp_path / "elsewhere"
    root.mkdir()
    other.mkdir()
    q = Queue(tmp_path / "m" / "q.db", eligible=match.eligible, on_fail=match.on_fail)
    svc = api.ManagerService(q, port=0, host="127.0.0.1", data_dir=tmp_path / "m",
                             roots=[str(root)], drive_letters={}, name="Boss")
    svc.start()
    p = client.pair("127.0.0.1", svc.port, svc.pairing.new_code(), "PC-2")
    c = client.ManagerClient("127.0.0.1", svc.port, p["worker_id"], p["secret"])
    settings = {"shared_roots": [str(root)], "render_enabled": True, "gpu_busy_apps": [],
                "never_run_scene_scripts": False, "pc_name": "PC-2",
                "worker_id": p["worker_id"]}

    def caps_fn(s):
        return WorkerCaps(worker_id=p["worker_id"], name="PC-2", version=__version__,
                          installs={"blender": [Install("blender", "5.1.1", sys.executable,
                                                        ["CPU"])]},
                          hw={"ram_gb": 64, "gpus": []}, gpu_busy=False, render_enabled=True,
                          roots_ok={str(root): True, str(other): True})

    agent = WorkerAgent(lambda: c, lambda: dict(settings), caps_fn=caps_fn,
                        renderer_override=lambda name: FakeRenderer(), save_fn=settings.update)
    agent.POLL_EVERY_S, agent.HEARTBEAT_EVERY_S, agent.RETRY_EVERY_S = 0.2, 0.3, 0.5
    FakeRenderer.started = 0

    class F:
        pass
    f = F()
    f.root, f.other, f.svc, f.client, f.agent, f.settings, f.caps = \
        root, other, svc, c, agent, settings, caps_fn
    yield f
    agent.stop()
    svc.stop()


def submit(f, first, last, chunk, scene=None, output=None, **options):
    spec = JobSpec("blender", scene or str(f.root / "shot 01 é.blend"), first, last, chunk,
                   output or str(f.root / "out" / "f_####"), device="cpu", options=options)
    return f.svc.queue.submit(spec, get("blender").split(spec))


def wait_for(cond, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


def run_once(f):
    f.client.hello(f.caps(f.settings))
    t = f.client.next_task()
    assert t is not None
    return t, f.agent.run_task(f.client, t, f.caps(f.settings), f.settings)


def test_task_runs_to_done_with_thumbs(farm):
    jid = submit(farm, 1, 4, 2)
    farm.agent.start()
    assert wait_for(lambda: farm.svc.queue.job(jid)["state"] == "done")
    j = farm.svc.queue.job(jid)
    thumbs = [th for t in j["tasks"] for th in t["thumbs"]]
    assert sorted(th["frame"] for th in thumbs) == [1, 2, 3, 4]
    assert all((farm.svc.thumbs_dir / th["file"]).read_bytes()[:2] == b"\xff\xd8" for th in thumbs)
    assert all(sorted(t["frames_done"]) == list(range(t["frames"][0], t["frames"][1] + 1))
               for t in j["tasks"])
    assert any("Saved:" in line for line in farm.svc.queue.log_tail(j["tasks"][0]["id"]))
    assert len(list((farm.root / "out").glob("f_*.png"))) == 4


def test_cancel_kills_process_tree(farm, tmp_path):
    pids_file = tmp_path / "pids.txt"
    jid = submit(farm, 1, 2, 2, fake=["--sleep", "60", "--child", "--pids", str(pids_file)])
    farm.agent.start()
    assert wait_for(lambda: pids_file.exists() and pids_file.read_text().count(" ") == 1)
    pids = [int(x) for x in pids_file.read_text().split()]
    assert all(psutil.pid_exists(p) for p in pids)
    farm.svc.queue.cancel_job(jid)
    assert wait_for(lambda: not any(psutil.pid_exists(p) for p in pids), timeout=15)
    assert wait_for(lambda: farm.agent.status()["state"] != "rendering", timeout=15)


def test_unwritable_output_fails_clearly(farm):
    (farm.root / "file.txt").write_text("not a folder")
    jid = submit(farm, 1, 1, 1, output=str(farm.root / "file.txt" / "out" / "f_####"))
    t, result = run_once(farm)
    assert result == "failed" and FakeRenderer.started == 0
    err = farm.svc.queue.job(jid)["tasks"][0]["last_error"]
    assert err.startswith("Can't write to") and "file.txt" in err


def test_scene_outside_roots_refused(farm):
    jid = submit(farm, 1, 1, 1, scene=str(farm.other / "a.blend"))
    t, result = run_once(farm)
    assert result == "failed" and FakeRenderer.started == 0
    assert "outside the shared folders" in farm.svc.queue.job(jid)["tasks"][0]["last_error"]


def test_oom_reported(farm):
    jid = submit(farm, 1, 1, 1, fake=["--oom"])
    t, result = run_once(farm)
    assert result == "failed"
    task = farm.svc.queue.job(jid)["tasks"][0]
    assert task["oom"] is True and "Out of memory" in task["last_error"]
    assert task["needs"].get("min_ram_gb") == 64  # the retry needs a PC with more memory


def test_missing_frames_fail(farm):
    jid = submit(farm, 1, 2, 2, fake=["--oom"])  # exits before saving anything
    t, result = run_once(farm)
    assert result == "failed" and farm.svc.queue.job(jid)["tasks"][0]["attempts"] == 1


def test_paused_takes_no_task(farm):
    submit(farm, 1, 1, 1)
    farm.agent.pause(True)
    farm.agent.start()
    assert wait_for(lambda: farm.agent.status()["state"] == "paused", timeout=5)
    time.sleep(0.6)
    assert FakeRenderer.started == 0
    farm.agent.pause(False)
    assert wait_for(lambda: FakeRenderer.started == 1, timeout=10)


def test_no_manager_state(tmp_path):
    a = WorkerAgent(lambda: None, lambda: {})
    a.RETRY_EVERY_S = 0.2
    a.start()
    try:
        assert wait_for(lambda: a.status()["state"] == "no-manager", timeout=5)
    finally:
        a.stop()


def test_task_tag_and_energy_hook(farm):
    from kiloframe.worker.agent import task_tag
    seen = []
    farm.agent.energy_fn = lambda tag, since: seen.append((tag, since)) or {"cpu_wh": 1.0}
    jid = submit(farm, 1, 1, 1)
    t, result = run_once(farm)
    assert result == "done" and seen[0][0] == task_tag(t) == str(t.task_id)
    assert farm.svc.queue.job(jid)["tasks"][0]["energy"] == {"cpu_wh": 1.0}


def test_worker_waits_for_task_end(farm):
    """An update asked for mid-render waits until that task has finished."""
    calls = []
    farm.agent.update_fn = lambda c: calls.append(farm.agent.status()["state"]) or \
        {"state": "uptodate"}
    jid = submit(farm, 1, 1, 1, fake=["--sleep", "1.5"])
    farm.agent.start()
    assert wait_for(lambda: farm.agent.status()["state"] == "rendering", timeout=10)
    farm.agent.request_update()
    time.sleep(0.8)
    assert calls == [] and farm.agent.status()["state"] == "rendering"
    assert wait_for(lambda: calls, timeout=15)
    assert farm.svc.queue.job(jid)["tasks"][0]["state"] == "done"
    assert calls == ["updating"] and not farm.agent.update_pending


def test_failed_update_takes_no_tasks(farm):
    farm.agent.update_fn = lambda c: {"state": "error", "error": "no route"}
    farm.agent.UPDATE_RETRY_S = 0.3
    farm.agent.request_update()
    submit(farm, 1, 1, 1)
    farm.agent.start()
    assert wait_for(lambda: farm.agent.status()["error"] == "no route", timeout=5)
    time.sleep(0.8)
    assert FakeRenderer.started == 0 and farm.agent.status()["state"] == "updating"


def test_busy_gpu_renders_on_cpu(farm, monkeypatch):
    """An Auto job never reaches Blender as 'auto': with the GPU busy it is 'cpu'."""
    seen = []

    class Spy(FakeRenderer):
        def command(self, task, install, task_tag, never_run_scripts=False):
            seen.append(task.device)
            return super().command(task, install, task_tag, never_run_scripts)
    farm.agent.renderer_for = lambda name: Spy()
    gpu_caps = farm.caps

    def caps_gpu(s):
        c = gpu_caps(s)
        c.installs["blender"][0].devices = ["OPTIX", "CPU"]
        return c
    farm.caps = caps_gpu
    import kiloframe.hw as hw
    monkeypatch.setattr(hw, "busy_apps_running", lambda labels, procs=None: [])
    spec = JobSpec("blender", str(farm.root / "a.blend"), 1, 1, 1,
                   str(farm.root / "o" / "f_####"), device="auto")
    spec_jid = farm.svc.queue.submit(spec, get("blender").split(spec))
    run_once(farm)
    monkeypatch.setattr(hw, "busy_apps_running", lambda labels, procs=None: ["python.exe (train_bpt.py)"])
    farm.svc.queue.requeue_task(farm.svc.queue.job(spec_jid)["tasks"][0]["id"])
    run_once(farm)
    assert seen == ["gpu", "cpu"]


def test_worker_follows_managers_shared_folders(farm):
    """The Manager's list of shared folders is the farm's: a PC that joined before a folder
    was added learns it within a poll, not only at pairing."""
    farm.agent.ensure_fn = lambda roots, letters, prompt=False: []
    farm.agent.start()
    wid = farm.settings["worker_id"]
    assert wait_for(lambda: farm.svc.queue.worker_caps(wid) is not None)
    new = [str(farm.root), str(farm.other)]
    farm.svc.roots, farm.svc.drive_letters = list(new), {str(farm.other): "Q:"}
    assert wait_for(lambda: farm.settings["shared_roots"] == new, timeout=10)
    assert farm.settings["drive_letters"] == {str(farm.other): "Q:"}
    farm.svc.roots, farm.svc.drive_letters = [], {}  # a Manager with none never wipes a PC's list
    time.sleep(1.5)
    assert farm.settings["shared_roots"] == new
