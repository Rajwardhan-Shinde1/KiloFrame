"""Plain data passed between the Manager, the Worker and the renderers."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class Install:
    app: str              # "blender" | "unreal"
    version: str          # "5.1.0" (full) – matching uses major.minor
    exe: str
    devices: list[str] = field(default_factory=list)  # e.g. ["OPTIX", "CUDA", "CPU"]


@dataclass
class JobSpec:
    renderer: str
    scene: str
    frame_start: int
    frame_end: int
    chunk: int
    output: str
    device: str = "auto"  # auto | gpu | cpu
    priority: int = 50    # 0..100, higher first
    options: dict = field(default_factory=dict)
    name: str = ""


@dataclass
class TaskSpec:
    task_id: int
    job_id: int
    renderer: str
    scene: str
    frames: tuple[int, int]
    output: str
    device: str
    options: dict = field(default_factory=dict)
    needs: dict = field(default_factory=dict)  # version, min_vram_gb, min_ram_gb

    def to_dict(self) -> dict:
        d = asdict(self)
        d["frames"] = list(self.frames)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "TaskSpec":
        d = dict(d)
        d["frames"] = tuple(d["frames"])
        return cls(**d)


@dataclass
class WorkerCaps:
    worker_id: str
    name: str
    version: str                                   # Kiloframe version
    installs: dict[str, list[Install]]             # app -> installs
    hw: dict
    gpu_busy: bool
    render_enabled: bool
    roots_ok: dict[str, bool]                      # shared root -> read+write ok
    device_override: str = "job"                   # job | gpu | cpu

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "WorkerCaps":
        d = dict(d)
        d["installs"] = {k: [Install(**i) for i in v] for k, v in (d.get("installs") or {}).items()}
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


@dataclass
class Progress:
    frame: int | None = None
    frac: float | None = None    # 0..1 within the frame
    saved: str | None = None     # path of a frame file just written
