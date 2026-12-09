from kiloframe import __version__
from kiloframe.manager import match
from kiloframe.manager.queue import Queue
from kiloframe.model import Install, JobSpec, Progress, TaskSpec, WorkerCaps

ROOT = r"\\192.168.1.240\e"


def task(device="cpu", needs=None, renderer="blender"):
    return TaskSpec(task_id=1, job_id=1, renderer=renderer, scene=ROOT + r"\p\a.blend",
                    frames=(1, 2), output=ROOT + r"\p\out\f_####", device=device, options={},
                    needs={"version": "5.1"} if needs is None else needs)


def caps(wid="A", versions=("5.1.1",), devices=("OPTIX", "CUDA", "CPU"), vram=32.0, ram=64.0,
         gpu_busy=False, enabled=True, roots=None, override="job"):
    return WorkerCaps(
        worker_id=wid, name=wid, version=__version__,
        installs={"blender": [Install("blender", v, f"C:/b{v}/blender.exe", list(devices))
                              for v in versions]},
        hw={"cpu": "x", "cores": 8, "threads": 16, "ram_gb": ram,
            "gpus": [{"name": "GPU", "vram_gb": vram, "driver": "1", "vendor": "nvidia"}]
            if vram else []},
        gpu_busy=gpu_busy, render_enabled=enabled,
        roots_ok={ROOT: True} if roots is None else roots, device_override=override)


def test_version_must_match_major_minor():
    assert match.eligible(task(), caps(versions=("5.1.2",)))
    assert not match.eligible(task(), caps(versions=("4.2.0",)))
    assert match.pick_install(task(), caps(versions=("4.2.0", "5.1.1"))).version == "5.1.1"


def test_no_version_need_picks_newest():
    assert match.pick_install(task(needs={}), caps(versions=("4.2.0", "5.1.1"))).version == "5.1.1"


def test_suggest_nearest_newer():
    assert match.suggest_version("4.2", {"4.1", "4.5", "5.1"}) == "4.5"
    assert match.suggest_version("5.2", {"4.1", "5.1"}) is None
    assert match.suggest_version("4.10", {"4.9", "4.11"}) == "4.11"  # numeric, not text order


def test_farm_versions():
    assert match.farm_versions([caps(versions=("5.1.1", "4.2.3")), caps(versions=("5.1.0",))],
                               "blender") == {"5.1", "4.2"}


def test_gpu_busy_blocks_new_gpu_tasks_only(tmp_path):
    busy = caps(gpu_busy=True)
    assert not match.eligible(task("gpu"), busy)
    assert match.eligible(task("cpu"), busy)
    assert match.eligible(task("auto"), busy)  # the worker runs it on the CPU
    # a task already running keeps running when the training app starts
    q = Queue(tmp_path / "q.db", eligible=match.eligible)
    spec = JobSpec("blender", ROOT + r"\p\a.blend", 1, 2, 2, ROOT + r"\p\o_####", device="gpu")
    q.submit(spec, [task("gpu")], now=0)
    t = q.next_task(caps("A"), now=0)
    assert t is not None
    assert q.heartbeat(t.task_id, "A", Progress(), [], now=5) == "run"
    q.update_worker(busy, now=6)
    assert q.heartbeat(t.task_id, "A", Progress(), [], now=7) == "run"


def test_gpu_task_needs_a_gpu_device():
    assert not match.eligible(task("gpu"), caps(devices=("CPU",), vram=0))
    assert not match.eligible(task("gpu"), caps(override="cpu"))
    assert match.eligible(task("gpu"), caps())


def test_oom_retry_needs_more_vram(tmp_path):
    q = Queue(tmp_path / "q.db", eligible=match.eligible, on_fail=match.on_fail)
    spec = JobSpec("blender", ROOT + r"\p\a.blend", 1, 2, 2, ROOT + r"\p\o_####", device="gpu")
    q.submit(spec, [task("gpu")], now=0)
    small = caps("small", vram=24.0)
    q.update_worker(small, now=0)
    t = q.next_task(small, now=0)
    q.fail(t.task_id, "small", "CUDA error: Out of memory", oom=True, now=1)
    assert q.job(1)["tasks"][0]["needs"]["min_vram_gb"] == 24.0
    assert q.next_task(caps("other24", vram=24.0), now=100) is None
    assert q.next_task(caps("big", vram=32.0), now=100).task_id == t.task_id


def test_cpu_oom_needs_more_ram():
    needs = match.on_fail({"version": "5.1"}, caps(vram=0, ram=32.0, devices=("CPU",)), True)
    assert needs["min_ram_gb"] == 32.0
    assert not match.eligible(task("cpu", needs), caps(ram=32.0))
    assert match.eligible(task("cpu", needs), caps(ram=64.0))


def test_render_disabled_and_root_missing():
    assert not match.eligible(task(), caps(enabled=False))
    assert not match.eligible(task(), caps(roots={ROOT: False}))
    assert not match.eligible(task(), caps(roots={}))


def test_unknown_renderer_not_eligible():
    assert not match.eligible(task(renderer="unreal"), caps())


# ---------------------------------------------------------------- GPU first, CPU fallback
def test_auto_uses_gpu_when_free_cpu_when_busy():
    assert match.effective_device(task("auto"), caps()) == "gpu"
    assert match.effective_device(task("auto"), caps(gpu_busy=True)) == "cpu"   # training runs
    assert match.effective_device(task("auto"), caps(devices=("CPU",))) == "cpu"
    assert match.effective_device(task("auto"), caps(override="cpu")) == "cpu"
    assert match.effective_device(task("cpu"), caps()) == "cpu"


def test_auto_task_failed_on_gpu_falls_back_to_cpu():
    needs = match.on_fail({"version": "5.1"}, caps(), oom=True, on_gpu=True, device="auto")
    assert needs == {"version": "5.1", "device": "cpu"}
    t = task("auto", needs=needs)
    assert match.effective_device(t, caps()) == "cpu"           # same PC, now on CPU
    assert match.eligible(t, caps(gpu_busy=True, devices=("CPU",)))


def test_gpu_only_job_does_not_fall_back():
    needs = match.on_fail({"version": "5.1"}, caps(), oom=True, on_gpu=True, device="gpu")
    assert needs.get("device") is None and needs["min_vram_gb"] == 32.0


def test_queue_records_gpu_failure_as_cpu_retry(tmp_path):
    q = Queue(tmp_path / "q.db", eligible=match.eligible, on_fail=match.on_fail)
    spec = JobSpec("blender", ROOT + r"\p\a.blend", 1, 2, 2, ROOT + r"\p\out\f_####",
                   device="auto", options={"version": "5.1"})
    from kiloframe.renderers import get
    q.submit(spec, get("blender").split(spec))
    c = caps()
    q.update_worker(c)
    t = q.next_task(c)
    q.fail(t.task_id, "A", "CUDA error: Out of memory", oom=True, on_gpu=True)
    assert q.job(t.job_id)["tasks"][0]["needs"]["device"] == "cpu"


def test_why_not_says_why_in_plain_words():
    assert match.why_not(task(), caps()) is None
    assert "Blender 5.1" in match.why_not(task(), caps(versions=("5.0.1",)))
    assert "has Blender 5.0" in match.why_not(task(), caps(versions=("5.0.1",)))
    assert "paused" in match.why_not(task(), caps(enabled=False))
    other = {r"\\TZ_Server\Shared": True}
    assert "192.168.1.240" in match.why_not(task(), caps(roots=other))
    assert "GPU" in match.why_not(task(device="gpu"), caps(gpu_busy=True))


def test_eligible_agrees_with_why_not():
    cases = [caps(), caps(versions=("4.2.0",)), caps(enabled=False), caps(roots={}),
             caps(gpu_busy=True), caps(vram=0, devices=("CPU",))]
    for t in (task(), task(device="gpu"), task(needs={"version": "5.1", "min_ram_gb": 100})):
        for c in cases:
            assert match.eligible(t, c) == (match.why_not(t, c) is None)
