"""The interface every renderer plugin implements (spec §5.5)."""
from __future__ import annotations

from typing import Protocol

from ..model import Install, JobSpec, Progress, TaskSpec


class Renderer(Protocol):
    name: str          # "blender" | "unreal"
    label: str         # shown in the UI

    def detect(self) -> list[Install]: ...

    def file_version(self, scene: str) -> str | None: ...

    def validate(self, spec: JobSpec) -> list[str]: ...

    def split(self, spec: JobSpec) -> list[TaskSpec]: ...

    def command(self, task: TaskSpec, install: Install, task_tag: str,
                never_run_scripts: bool = False) -> list[str]: ...

    def parse_line(self, line: str) -> Progress | None: ...

    def is_oom(self, line: str) -> bool: ...


def major_minor(version: str) -> str:
    """'5.1.1' -> '5.1'."""
    parts = (version or "").split(".")
    return ".".join(parts[:2])


def split_range(first: int, last: int, chunk: int) -> list[tuple[int, int]]:
    chunk = max(1, int(chunk))
    return [(s, min(s + chunk - 1, last)) for s in range(first, last + 1, chunk)]
