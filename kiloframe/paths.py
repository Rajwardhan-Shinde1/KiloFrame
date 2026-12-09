"""Shared-folder paths: mapped drive -> UNC, 'is this inside the farm's shared roots?',
and a read/write check."""
from __future__ import annotations

import ntpath
import os


def to_unc(path: str) -> str:
    """Z:\\WORK -> \\\\192.168.1.240\\e\\WORK for mapped network drives; others unchanged."""
    if not path or path.startswith("\\\\"):
        return path
    try:
        import win32wnet
        return win32wnet.WNetGetUniversalName(path, 1)  # UNIVERSAL_NAME_INFO_LEVEL
    except Exception:  # noqa: BLE001  (local drive, or not connected)
        return path


def _norm(p: str) -> str:
    return ntpath.normcase(ntpath.normpath(p)).rstrip("\\")


def inside_roots(path: str, roots: list[str]) -> bool:
    """True if path is one of the roots or below one, after resolving '..'."""
    if not path or ".." in path.replace("/", "\\").split("\\"):
        return False  # never accept '..' at all, even where Windows would clamp it to the share
    p = _norm(path)
    for root in roots:
        r = _norm(root)
        if r and (p == r or p.startswith(r + "\\")):
            return True
    return False


def check_access(folder: str) -> dict:
    """Can this PC list and write to folder? Writes and removes a small probe file."""
    out = {"read": False, "write": False, "error": None}
    try:
        os.listdir(folder)
        out["read"] = True
    except OSError as e:
        out["error"] = e.strerror or str(e)
        return out
    probe = os.path.join(folder, f".kiloframe-probe-{os.getpid()}")
    try:
        with open(probe, "wb") as f:
            f.write(b"ok")
        out["write"] = True
    except OSError as e:
        out["error"] = e.strerror or str(e)
    finally:
        try:
            os.remove(probe)
        except OSError:
            pass
    return out
