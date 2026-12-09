"""Automatic shared-drive setup (spec §5.4).

* status(): can this PC read and write each shared root, and is the drive letter mapped?
* connect(): maps the same drive letter the Manager uses, persistently, through the
  Windows networking API. If the server wants a user name and password, Windows' own
  password box is shown (interactive connect) and Windows stores the password in
  Credential Manager. Kiloframe never sees, stores, logs or sends a password.
* share_folder(): Manager only, on the user's click: shares a folder from this PC with
  the user's own Windows account (not Everyone), through one UAC prompt.
"""
from __future__ import annotations

import base64
import logging
import ntpath
import os
import re
import socket

from .paths import check_access

log = logging.getLogger("kiloframe.shares")

RESOURCETYPE_DISK = 1
CONNECT_UPDATE_PROFILE = 0x1
CONNECT_INTERACTIVE = 0x8
CONNECT_PROMPT = 0x10
ERROR_ACCESS_DENIED = 5
ERROR_ALREADY_ASSIGNED = 85
ERROR_INVALID_PASSWORD = 86
ERROR_BAD_NET_NAME = 67
ERROR_BAD_NETPATH = 53
ERROR_LOGON_FAILURE = 1326
ERROR_CANCELLED = 1223
ERROR_DEVICE_ALREADY_REMEMBERED = 1202
ERROR_SESSION_CREDENTIAL_CONFLICT = 1219
ERROR_NOT_CONNECTED = 2250
NEEDS_PASSWORD = {ERROR_ACCESS_DENIED, ERROR_LOGON_FAILURE, ERROR_INVALID_PASSWORD}
LETTER_TAKEN = {ERROR_ALREADY_ASSIGNED, ERROR_DEVICE_ALREADY_REMEMBERED}
SHARE_NAME = re.compile(r"^[A-Za-z0-9 _.-]{1,80}$")

PLAIN = {
    ERROR_BAD_NETPATH: "The file server can't be found on the network. Is it switched on?",
    ERROR_BAD_NET_NAME: "The server is there, but that shared folder doesn't exist.",
    ERROR_SESSION_CREDENTIAL_CONFLICT: "This PC is already connected to that server with a "
                                       "different user. Disconnect the other drive first.",
    ERROR_CANCELLED: "The password box was closed.",
}


def _norm(p: str | None) -> str:
    return ntpath.normcase((p or "").rstrip("\\/"))


def _code(e: Exception) -> int:
    return int(getattr(e, "winerror", None) or (e.args[0] if e.args and
                                                   isinstance(e.args[0], int) else 0))


def _plain(e: Exception) -> str:
    code = _code(e)
    if code in NEEDS_PASSWORD:
        return "The server wants a user name and password. Click Fix to enter them."
    return PLAIN.get(code) or (getattr(e, "strerror", None) or str(e))


# ------------------------------------------------------------------ Windows calls (patched in tests)
def _letter_target(letter: str) -> str | None:
    """What a drive letter points at now: a UNC path, 'local' for a disk, or None if free."""
    import win32wnet
    try:
        return win32wnet.WNetGetConnection(letter)
    except Exception:  # noqa: BLE001  (not a network drive)
        pass
    return "local" if os.path.exists(letter + "\\") else None


def _add(root: str, letter: str | None, flags: int) -> None:
    import win32wnet
    nr = win32wnet.NETRESOURCE()
    nr.dwType = RESOURCETYPE_DISK
    nr.lpRemoteName = root
    nr.lpLocalName = letter or None
    win32wnet.WNetAddConnection2(nr, None, None, flags)


def _prompt_connect(root: str, letter: str | None) -> None:
    """Connect again, letting Windows show its own password box and store the password."""
    import win32gui
    import win32wnet
    nr = win32wnet.NETRESOURCE()
    nr.dwType = RESOURCETYPE_DISK
    nr.lpRemoteName = root
    nr.lpLocalName = letter or None
    hwnd = win32gui.GetForegroundWindow() or None
    win32wnet.WNetAddConnection3(hwnd, nr, None, None,
                                 CONNECT_UPDATE_PROFILE | CONNECT_INTERACTIVE | CONNECT_PROMPT)


# ------------------------------------------------------------------ status / connect
def status(roots: list[str], letters: dict) -> list[dict]:
    out = []
    for root in roots:
        letter = (letters or {}).get(root)
        target = _letter_target(letter) if letter else None
        mapped = bool(letter and target and _norm(target) == _norm(root))
        a = check_access(root)
        if a["read"] and a["write"]:
            problem = None
        elif a["read"]:
            problem = "This PC can open the folder but can't save into it (read-only access)."
        else:
            problem = ("Not connected. Click Fix to connect it."
                       if not a["error"] else f"Not connected: {a['error']}")
        out.append({"root": root, "letter": letter if mapped else None,
                    "wanted_letter": letter, "connected": bool(a["read"]),
                    "read": a["read"], "write": a["write"], "problem": problem,
                    "letter_taken": bool(letter and target and not mapped)})
    return out


def connect(root: str, letter: str | None, prompt: bool = True) -> dict:
    """Map root (to letter if it's free). -> {"root", "letter", "ok", "problem"}."""
    if letter:
        target = _letter_target(letter)
        if target and _norm(target) == _norm(root):
            a = check_access(root)
            if a["read"]:
                return {"root": root, "letter": letter, "ok": True, "problem": None}
        elif target:
            log.info("%s is taken by %s; using %s without a letter", letter, target, root)
            letter = None
    flags = CONNECT_UPDATE_PROFILE if letter else 0
    try:
        try:
            _add(root, letter, flags)
        except Exception as e:  # noqa: BLE001
            code = _code(e)
            if code in LETTER_TAKEN and letter:
                letter = None
                _add(root, None, 0)
            elif code in NEEDS_PASSWORD and prompt:
                _prompt_connect(root, letter)
            else:
                raise
    except Exception as e:  # noqa: BLE001
        log.info("connect %s failed: %s", root, _code(e))
        return {"root": root, "letter": letter, "ok": False, "problem": _plain(e)}
    return {"root": root, "letter": letter, "ok": True, "problem": None}


def ensure_roots(roots: list[str], letters: dict, prompt: bool = False) -> list[dict]:
    """Connect every root this PC can't read yet. Without prompt it never shows a dialog."""
    out = []
    for s in status(roots, letters):
        if s["read"]:
            out.append({"root": s["root"], "letter": s["letter"], "ok": True, "problem": None})
        else:
            out.append(connect(s["root"], s["wanted_letter"], prompt=prompt))
    return out


# ------------------------------------------------------------------ share a folder (Manager)
def _ps_quote(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def current_user() -> str:
    dom = os.environ.get("USERDOMAIN") or socket.gethostname()
    return f"{dom}\\{os.environ.get('USERNAME', '')}"


def share_command(folder: str, name: str, user: str | None = None) -> str:
    """The PowerShell that shares folder as name, full access for the user only."""
    if not SHARE_NAME.match(name or ""):
        raise ValueError("Use letters, digits, spaces, '.', '_' or '-' for the share name.")
    user = user or current_user()
    return (f"New-SmbShare -Name {_ps_quote(name)} -Path {_ps_quote(folder)} "
            f"-FullAccess {_ps_quote(user)} -ErrorAction Stop | Out-Null")


def share_folder(folder: str, name: str, timeout_s: int = 120) -> dict:
    """Share folder from this PC (one UAC prompt), then check \\\\<this PC>\\<name>."""
    if not os.path.isdir(folder):
        return {"ok": False, "problem": "That folder doesn't exist."}
    try:
        cmd = share_command(folder, name)
    except ValueError as e:
        return {"ok": False, "problem": str(e)}
    enc = base64.b64encode(cmd.encode("utf-16-le")).decode()
    import win32con
    import win32event
    import win32process
    from win32com.shell import shell, shellcon
    try:
        h = shell.ShellExecuteEx(fMask=shellcon.SEE_MASK_NOCLOSEPROCESS, lpVerb="runas",
                                 lpFile="powershell.exe",
                                 lpParameters=f"-NoProfile -NonInteractive -EncodedCommand {enc}",
                                 nShow=win32con.SW_HIDE)
    except Exception as e:  # noqa: BLE001  (UAC declined)
        return {"ok": False, "problem": "Windows didn't allow it (the permission box was "
                                        "closed)." if _code(e) == ERROR_CANCELLED else _plain(e)}
    proc = h["hProcess"]
    win32event.WaitForSingleObject(proc, timeout_s * 1000)
    rc = win32process.GetExitCodeProcess(proc)
    unc = f"\\\\{socket.gethostname()}\\{name}"
    a = check_access(unc)
    if not (a["read"] and a["write"]):
        return {"ok": False, "problem": f"Sharing didn't work (code {rc}). Is the name "
                                        f"already used by another share?"}
    return {"ok": True, "root": unc, "problem": None}
