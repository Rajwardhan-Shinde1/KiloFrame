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
        pass
    try:
        return via_local_share(path, local_shares()) or path
    except Exception:  # noqa: BLE001
        return path


def roots_key(roots: list[str], letters: dict) -> str:
    """Short fingerprint of a farm's shared folders, so PCs can tell when theirs is stale."""
    import hashlib
    import json
    raw = json.dumps([list(roots or []), sorted((letters or {}).items())])
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def local_shares() -> list[tuple[str, str]]:
    """Folders this PC shares on the network: [(local folder, \\\\THIS-PC\\name)].
    Hidden admin shares (C$, ADMIN$) and printers are left out."""
    import socket

    import win32net
    host = socket.gethostname()
    out, resume = [], 0
    while True:
        rows, _total, resume = win32net.NetShareEnum(None, 2, resume)
        for r in rows:
            name, local = r.get("netname", ""), r.get("path", "")
            if r.get("type", 1) == 0 and local and not name.endswith("$"):
                out.append((local, f"\\\\{host}\\{name}"))
        if not resume:
            return out


def mapped_drives() -> dict[str, str]:
    """This PC's mapped network drives: {"Z:": "\\\\server\\share"}."""
    import string

    import win32wnet
    out = {}
    for c in string.ascii_uppercase:
        try:
            out[c + ":"] = win32wnet.WNetGetConnection(c + ":")
        except Exception:  # noqa: BLE001  (not a mapped drive)
            pass
    return out


def mapped_letter(root: str, conns: dict[str, str]) -> str | None:
    r = _norm(root)
    for letter, unc in sorted(conns.items()):
        if _norm(unc) == r:
            return letter
    return None


def via_local_share(path: str, shares: list[tuple[str, str]]) -> str | None:
    """D:\\Proj\\a.blend -> \\\\THIS-PC\\Proj\\a.blend when D:\\Proj is shared (longest match)."""
    if not path or path.startswith("\\\\"):
        return None
    p = _norm(path)
    for local, unc in sorted(shares, key=lambda s: len(s[0]), reverse=True):
        lo = _norm(local)
        if lo and (p == lo or p.startswith(lo + "\\")):
            rest = ntpath.normpath(path)[len(lo):].lstrip("\\")
            return unc + ("\\" + rest if rest else "")
    return None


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
