"""Which PC may take which task: version, device, memory, busy GPU, shared drives (§5.6)."""
from __future__ import annotations

import ntpath

from ..model import Install, TaskSpec, WorkerCaps
from ..paths import inside_roots
from ..renderers.base import major_minor

GPU_DEVICES = {"OPTIX", "CUDA", "HIP", "ONEAPI", "METAL", "GPU"}


def _vkey(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in v.split(".") if p.isdigit())


def pick_install(task: TaskSpec, caps: WorkerCaps) -> Install | None:
    """The install that should run this task: same major.minor as needed, newest first."""
    installs = sorted(caps.installs.get(task.renderer, []), key=lambda i: _vkey(i.version),
                      reverse=True)
    want = task.needs.get("version")
    for inst in installs:
        if not want or major_minor(inst.version) == want:
            return inst
    return None


def _has_gpu(inst: Install) -> bool:
    return any(d.upper() in GPU_DEVICES for d in inst.devices)


def _max_vram(caps: WorkerCaps) -> float:
    return max((g.get("vram_gb") or 0 for g in caps.hw.get("gpus", [])), default=0.0)


def _roots_ok(path: str, caps: WorkerCaps) -> bool:
    return any(ok and inside_roots(path, [root]) for root, ok in caps.roots_ok.items())


def _share_of(path: str) -> str:
    """\\\\server\\share\\a\\b -> \\\\server\\share (else the folder itself)."""
    parts = path.split("\\")
    return "\\".join(parts[:4]) if path.startswith("\\\\") and len(parts) > 3 else path


def why_not(task: TaskSpec, caps: WorkerCaps) -> str | None:
    """None if this PC may take the task, else the reason in plain words."""
    if not caps.render_enabled:
        return "is paused"
    if not _roots_ok(task.scene, caps):
        return f"can't open {_share_of(task.scene)}"
    if not _roots_ok(ntpath.dirname(task.output), caps):
        return f"can't save to {_share_of(task.output)}"
    inst = pick_install(task, caps)
    if inst is None:
        label = "Unreal Engine" if task.renderer == "unreal" else task.renderer.capitalize()
        has = sorted({major_minor(i.version) for i in caps.installs.get(task.renderer, [])})
        want = task.needs.get("version")
        if not has:
            return f"has no {label}"
        return f"has {label} {', '.join(has)}, the job needs {label} {want}"
    gpu_free = _has_gpu(inst) and not caps.gpu_busy and caps.device_override != "cpu"
    needs_gpu = (task.device == "gpu" or task.needs.get("gpu")) and \
        task.needs.get("device") != "cpu"
    if needs_gpu and not gpu_free:
        return "has no free GPU (busy, set to CPU, or none)"
    if task.needs.get("min_vram_gb") and not (gpu_free and _max_vram(caps) > task.needs["min_vram_gb"]):
        return "doesn't have enough GPU memory (the task ran out of memory before)"
    if task.needs.get("min_ram_gb") and not caps.hw.get("ram_gb", 0) > task.needs["min_ram_gb"]:
        return "doesn't have enough memory (the task ran out of memory before)"
    return None


def eligible(task: TaskSpec, caps: WorkerCaps) -> bool:
    return why_not(task, caps) is None


def effective_device(task: TaskSpec, caps: WorkerCaps) -> str:
    """The device this PC should really use for the task: 'gpu' or 'cpu'.

    Auto = GPU when this PC has a free one, else CPU; CPU after the task failed on a GPU.
    A busy GPU (training app running) or a PC set to CPU always means CPU for Auto jobs."""
    if task.needs.get("device") == "cpu" or task.device == "cpu" or caps.device_override == "cpu":
        return "cpu"
    if task.device == "gpu" or caps.device_override == "gpu":
        return "gpu"
    inst = pick_install(task, caps)
    gpu_free = bool(inst and _has_gpu(inst)) and not caps.gpu_busy
    return "gpu" if gpu_free else "cpu"


def on_fail(needs: dict, caps: WorkerCaps | None, oom: bool, on_gpu: bool = False,
            device: str = "auto") -> dict:
    """Auto jobs: a task that failed on a GPU is retried on CPU (the user's rule: GPU first,
    CPU as the fallback). Otherwise after out-of-memory the retry needs more memory."""
    needs = dict(needs)
    if on_gpu and device == "auto":
        needs["device"] = "cpu"
        needs.pop("min_vram_gb", None)
        return needs
    if not (oom and caps):
        return needs
    vram = _max_vram(caps)
    if vram and not caps.gpu_busy and caps.device_override != "cpu":
        needs["min_vram_gb"] = max(needs.get("min_vram_gb", 0), vram)
    else:
        needs["min_ram_gb"] = max(needs.get("min_ram_gb", 0), caps.hw.get("ram_gb", 0))
    return needs


def farm_versions(all_caps: list[WorkerCaps], app: str) -> set[str]:
    return {major_minor(i.version) for c in all_caps for i in c.installs.get(app, [])}


def suggest_version(file_version: str, available: set[str]) -> str | None:
    """Nearest version on the farm that is newer than the file's (newer Blender opens it)."""
    newer = sorted((v for v in available if _vkey(v) > _vkey(file_version)), key=_vkey)
    return newer[0] if newer else None
