"""Per-user autostart via a shortcut in the Startup folder (no admin needed)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from . import config

SHORTCUT = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / \
    "Programs" / "Startup" / f"{config.APP_NAME}.lnk"


def _target() -> tuple[str, str, str]:
    if getattr(sys, "frozen", False):
        exe = sys.executable
        return exe, "--hidden", str(Path(exe).parent)
    root = Path(__file__).resolve().parent.parent
    pyw = Path(sys.executable).with_name("pythonw.exe")
    return str(pyw if pyw.exists() else sys.executable), "-m kiloframe --hidden", str(root)


def is_installed() -> bool:
    return SHORTCUT.exists()


def install() -> Path:
    import win32com.client  # pywin32
    target, args, cwd = _target()
    SHORTCUT.parent.mkdir(parents=True, exist_ok=True)
    lnk = win32com.client.Dispatch("WScript.Shell").CreateShortcut(str(SHORTCUT))
    lnk.TargetPath = target
    lnk.Arguments = args
    lnk.WorkingDirectory = cwd
    lnk.Description = "Kiloframe – render farm by Zenith Avgcxr LLP"
    lnk.IconLocation = target if getattr(sys, "frozen", False) else \
        str(config.resource_dir() / "static" / "logo.ico")
    lnk.WindowStyle = 7  # minimised
    lnk.Save()
    return SHORTCUT


def uninstall() -> bool:
    if SHORTCUT.exists():
        SHORTCUT.unlink()
        return True
    return False
