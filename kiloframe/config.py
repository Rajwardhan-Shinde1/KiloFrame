"""Paths and user settings for Kiloframe."""
from __future__ import annotations

import copy
import json
import os
import sys
import threading
from pathlib import Path

APP_NAME = "Kiloframe"
HOST = "127.0.0.1"
UI_PORT = int(os.environ.get("KILOFRAME_UI_PORT", "8789"))    # local window UI, 127.0.0.1 only
LAN_PORT = int(os.environ.get("KILOFRAME_LAN_PORT", "8790"))  # Manager API (TCP) + discovery (UDP)
LAN_HOST = os.environ.get("KILOFRAME_LAN_HOST", "0.0.0.0")       # 127.0.0.1 for dev runs (no firewall prompt)
KILOWATCHER_PORT = 8787                                       # Kilowatcher's local UI/API


def resource_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS")) / "kiloframe"
    return Path(__file__).resolve().parent


def _default_data_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local) / APP_NAME


DATA_DIR = Path(os.environ.get("KILOFRAME_DATA") or _default_data_dir())
DB_PATH = DATA_DIR / "kiloframe.db"
SETTINGS_PATH = DATA_DIR / "settings.json"
LOG_PATH = DATA_DIR / "kiloframe.log"
LOGS_DIR = DATA_DIR / "logs"
THUMBS_DIR = DATA_DIR / "thumbs"

DEFAULTS: dict = {
    "role": "both",                 # manager | worker | both
    "primary_app": None,            # blender | unreal (first-run choice)
    "onboarded": False,
    "pc_name": os.environ.get("COMPUTERNAME", "This PC"),
    "render_enabled": True,         # this PC takes render tasks
    "device_override": "job",       # job | gpu | cpu
    "gpu_busy_apps": [],            # while one of these runs: no GPU tasks on this PC
    "shared_roots": [],             # set in Settings (Manager) or received when pairing
    "drive_letters": {},            # shared root -> drive letter, the same on every PC
    "manager_host": "",             # worker: the Manager it paired with
    "manager_port": LAN_PORT,
    "worker_id": "",
    "worker_secret_enc": "",        # DPAPI-encrypted pairing secret (base64)
    "allow_scene_scripts_default": True,
    "never_run_scene_scripts": False,
    "auto_update": True,
    "theme": "system",              # system | light | dark
}

_lock = threading.Lock()
_save_lock = threading.Lock()
_settings: dict | None = None


def load() -> dict:
    global _settings
    with _lock:
        if _settings is None:
            s = copy.deepcopy(DEFAULTS)
            if SETTINGS_PATH.exists():
                try:
                    s.update(json.loads(SETTINGS_PATH.read_text(encoding="utf-8")))
                except Exception:  # noqa: BLE001  (corrupt file: keep defaults)
                    pass
            _settings = s
        return copy.deepcopy(_settings)


def save(new: dict) -> dict:
    """Read-modify-write under one lock; only known keys; atomic file replace."""
    global _settings
    with _save_lock:
        cur = load()
        for k, v in new.items():
            if k in DEFAULTS:
                cur[k] = v
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, indent=2), encoding="utf-8")
        os.replace(tmp, SETTINGS_PATH)
        with _lock:
            _settings = cur
        return copy.deepcopy(cur)
