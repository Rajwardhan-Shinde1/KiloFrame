"""Blender renderer: find installs, read .blend versions, split frames, build the command,
read progress from Blender's log."""
from __future__ import annotations

import glob
import json
import logging
import os
import re
import subprocess
from pathlib import Path

from .. import config
from ..model import Install, JobSpec, Progress, TaskSpec
from .base import major_minor, split_range

log = logging.getLogger("kiloframe.blender")

CTL = Path(__file__).resolve().parent / "blender_ctl.py"
CACHE = "blender_installs.json"
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW

_FRA = re.compile(r"\bFra:\s*(\d+)")
_SAMPLE = re.compile(r"\bSample (\d+)/(\d+)")
_SAVED = re.compile(r"\bSaved: '(.+)'")
_RENDERING_FRAME = re.compile(r"\bRendering frame (\d+)")
_OOM = re.compile(r"out of (gpu )?memory|cuMemAlloc|CUDA_ERROR_OUT_OF_MEMORY|"
                  r"Failed to allocate .* memory", re.I)


def ctl_path() -> Path:
    if CTL.exists():
        return CTL
    return config.resource_dir() / "renderers" / "blender_ctl.py"


# ---------------------------------------------------------------------- .blend header
def file_version(scene: str) -> str | None:
    """Blender version that saved the file: 'BLENDER17-01v0501' -> '5.1', 'BLENDER-v402' -> '4.2'."""
    try:
        with open(scene, "rb") as f:
            head = f.read(64)
            if head[:4] == b"\x28\xb5\x2f\xfd":  # zstd-compressed .blend (Blender 3.0+)
                import zstandard
                f.seek(0)
                with zstandard.ZstdDecompressor().stream_reader(f) as z:
                    head = z.read(64)
    except OSError:
        return None
    if not head.startswith(b"BLENDER"):
        return None
    m = re.match(rb"BLENDER\d\d-\d\dv(\d\d)(\d\d)", head)  # 5.0+ header
    if m:
        return f"{int(m.group(1))}.{int(m.group(2))}"
    m = re.match(rb"BLENDER[-_][vV](\d)(\d\d)", head)       # classic 12-byte header
    if m:
        return f"{int(m.group(1))}.{int(m.group(2))}"
    return None


# ---------------------------------------------------------------------- finding installs
def _candidate_exes() -> list[Path]:
    pats = [r"C:\Program Files\Blender Foundation\*\blender.exe",
            r"C:\Program Files (x86)\Blender Foundation\*\blender.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\Blender Foundation\*\blender.exe"),
            r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe"]
    for drive in "CDEFGH":
        pats += [rf"{drive}:\SteamLibrary\steamapps\common\Blender\blender.exe",
                 rf"{drive}:\*\Blender*\blender.exe", rf"{drive}:\Blender*\blender.exe"]
    found = {Path(p) for pat in pats for p in glob.glob(pat)}
    found |= _from_uninstall_registry()
    return sorted(p for p in found if p.is_file())


def _from_uninstall_registry() -> set[Path]:
    out: set[Path] = set()
    try:
        import winreg
    except ImportError:
        return out
    for hive, key in ((winreg.HKEY_LOCAL_MACHINE,
                       r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
                      (winreg.HKEY_CURRENT_USER,
                       r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall")):
        try:
            with winreg.OpenKey(hive, key) as k:
                for i in range(winreg.QueryInfoKey(k)[0]):
                    try:
                        with winreg.OpenKey(k, winreg.EnumKey(k, i)) as sub:
                            name = winreg.QueryValueEx(sub, "DisplayName")[0]
                            if not str(name).lower().startswith("blender"):
                                continue
                            loc = winreg.QueryValueEx(sub, "InstallLocation")[0]
                            if loc:
                                out.add(Path(loc) / "blender.exe")
                    except OSError:
                        continue
        except OSError:
            continue
    return out


def probe(exe: Path, timeout: float = 120) -> Install | None:
    """Ask this Blender its version and which Cycles devices it can use."""
    try:
        r = subprocess.run([str(exe), "-b", "--factory-startup", "--python", str(ctl_path()),
                            "--", "--list-devices"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout,
                           creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("probing %s failed: %s", exe, e)
        return None
    for line in r.stdout.splitlines():
        if line.startswith("KILOFRAME_DEVICES "):
            d = json.loads(line.split(" ", 1)[1])
            return Install(app="blender", version=d["version"], exe=str(exe),
                           devices=d["devices"])
    log.warning("probing %s: no device line (exit %s)", exe, r.returncode)
    return None


class BlenderRenderer:
    name = "blender"
    label = "Blender"

    def detect(self) -> list[Install]:
        cache_file = config.DATA_DIR / CACHE
        try:
            cache = json.loads(cache_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cache = {}
        out, new_cache = [], {}
        for exe in _candidate_exes():
            key = f"{exe}|{exe.stat().st_mtime_ns}"
            if key in cache:
                inst = Install(**cache[key])
            else:
                inst = probe(exe)
            if inst:
                new_cache[key] = inst.__dict__
                out.append(inst)
        if new_cache != cache:
            config.DATA_DIR.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(new_cache, indent=1), encoding="utf-8")
        return out

    def file_version(self, scene: str) -> str | None:
        return file_version(scene)

    def validate(self, spec: JobSpec) -> list[str]:
        problems = []
        if not spec.scene.lower().endswith(".blend"):
            problems.append("Pick a .blend file.")
        if spec.frame_end < spec.frame_start:
            problems.append("The last frame comes before the first frame.")
        if spec.chunk < 1:
            problems.append("Frames per task must be 1 or more.")
        if not spec.output:
            problems.append("Choose where the frames are saved.")
        if spec.device not in ("auto", "gpu", "cpu"):
            problems.append("Device must be Auto, GPU or CPU.")
        return problems

    def split(self, spec: JobSpec) -> list[TaskSpec]:
        needs = {}
        if spec.options.get("version"):
            needs["version"] = major_minor(spec.options["version"])
        return [TaskSpec(task_id=0, job_id=0, renderer=self.name, scene=spec.scene, frames=r,
                         output=spec.output, device=spec.device, options=dict(spec.options),
                         needs=dict(needs))
                for r in split_range(spec.frame_start, spec.frame_end, spec.chunk)]

    def command(self, task: TaskSpec, install: Install, task_tag: str,
                never_run_scripts: bool = False) -> list[str]:
        o = task.options or {}
        allow = o.get("allow_scripts", True) and not never_run_scripts
        cfg = {"output": task.output, "device": task.device,
               "samples": o.get("samples"), "camera": o.get("camera"),
               "resolution_percent": o.get("resolution_percent")}
        argv = [install.exe, "-b", task.scene,
                "--enable-autoexec" if allow else "--disable-autoexec"]
        if o.get("scene"):
            argv += ["-S", str(o["scene"])]
        argv += ["--python-exit-code", "1", "--python", str(ctl_path()),
                 "-s", str(task.frames[0]), "-e", str(task.frames[1]), "-a",
                 "--", json.dumps({k: v for k, v in cfg.items() if v is not None}),
                 f"--kiloframe-task={task_tag}"]
        return argv

    def parse_line(self, line: str) -> Progress | None:
        m = _SAVED.search(line)
        if m:
            return Progress(saved=m.group(1))
        frame = None
        m = _FRA.search(line) or _RENDERING_FRAME.search(line)
        if m:
            frame = int(m.group(1))
        frac = None
        m = _SAMPLE.search(line)
        if m and int(m.group(2)) > 0:
            frac = int(m.group(1)) / int(m.group(2))
        if frame is None and frac is None:
            return None
        return Progress(frame=frame, frac=frac)

    def is_oom(self, line: str) -> bool:
        return bool(_OOM.search(line))
