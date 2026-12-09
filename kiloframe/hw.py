"""This PC's hardware (CPU, RAM, GPUs) and whether a 'keep the GPU free' app is running."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess

import psutil

log = logging.getLogger("kiloframe.hw")
NO_WINDOW = 0x08000000


def parse_nvidia_smi(text: str) -> list[dict]:
    """Rows of 'name, memory.total MiB, driver_version' (csv, noheader, nounits)."""
    gpus = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) != 3 or not parts[1].replace(".", "").isdigit():
            continue
        gpus.append({"name": parts[0], "vram_gb": round(float(parts[1]) / 1024, 1),
                     "driver": parts[2], "vendor": "nvidia"})
    return gpus


def _nvidia() -> list[dict] | None:
    exe = shutil.which("nvidia-smi") or r"C:\Windows\System32\nvidia-smi.exe"
    if not os.path.exists(exe):
        return None
    try:
        out = subprocess.run([exe, "--query-gpu=name,memory.total,driver_version",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True,
                             timeout=15, creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_nvidia_smi(out)


def _wmi_gpus() -> list[dict]:
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM,"
             "DriverVersion,AdapterCompatibility | ConvertTo-Json"],
            capture_output=True, text=True, timeout=30, creationflags=NO_WINDOW).stdout
        rows = json.loads(out or "[]")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return []
    rows = rows if isinstance(rows, list) else [rows]
    gpus = []
    for r in rows:
        name = r.get("Name") or ""
        if "basic display" in name.lower() or "remote" in name.lower():
            continue
        vendor = (r.get("AdapterCompatibility") or "").lower()
        gpus.append({"name": name, "vram_gb": round((r.get("AdapterRAM") or 0) / 2**30, 1),
                     "driver": r.get("DriverVersion") or "",
                     "vendor": "amd" if "advanced micro" in vendor or "amd" in vendor else
                               "intel" if "intel" in vendor else vendor or "unknown"})
    return gpus


def _cpu_name() -> str:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            return re.sub(r"\s+", " ", winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
    except OSError:
        import platform
        return platform.processor()


def hardware() -> dict:
    nv = _nvidia() or []
    wmi = _wmi_gpus()
    # nvidia-smi has exact VRAM for NVIDIA cards; WMI adds the other vendors' cards
    gpus = nv + [g for g in wmi if not (nv and g["vendor"] == "nvidia")]
    return {"cpu": _cpu_name(), "cores": psutil.cpu_count(logical=False) or 1,
            "threads": psutil.cpu_count(logical=True) or 1,
            "ram_gb": round(psutil.virtual_memory().total / 2**30, 1), "gpus": gpus}


def _label_matches(label: str, name: str, cmdline: list[str] | None) -> bool:
    m = re.fullmatch(r"\s*(\S+?)\s*(?:\((.+)\))?\s*", label)
    if not m:
        return False
    exe, script = m.group(1).lower(), m.group(2)
    if (name or "").lower() != exe:
        return False
    if not script:
        return True
    want = script.strip().lower()
    for a in (cmdline or [])[1:]:
        if re.split(r"[\\/]", a)[-1].lower() == want:
            return True
    return False


def busy_apps_running(labels: list[str], procs=None) -> list[str]:
    """Which of these app labels ('python.exe (train_bpt.py)', 'Game.exe') are running now."""
    if not labels:
        return []
    if procs is None:
        procs = psutil.process_iter(["name", "cmdline"])
    found = []
    for p in procs:
        try:
            name, cmd = p.info.get("name"), p.info.get("cmdline")
        except Exception:  # noqa: BLE001
            continue
        for lab in labels:
            if lab not in found and _label_matches(lab, name, cmd):
                found.append(lab)
    return found
