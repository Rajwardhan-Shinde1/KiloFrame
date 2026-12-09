"""Signed updates: the Manager from GitHub Releases, workers from their Manager (spec §7).

Each release carries:
  Kiloframe.exe          the build, for people downloading it by hand
  Kiloframe-update.exe   the same bytes, fetched only by updaters, so GitHub's download
                         count for Kiloframe.exe counts people, not updates
  latest.json            {"app","version","tag","sha256","size","asset","notes","published"}
  latest.json.sig        Ed25519 signature of latest.json's exact bytes (base64)

Every copy of Kiloframe trusts only manifests signed with the key whose public half is
bundled in kiloframe/update_pubkey.txt, and installs only an exe whose SHA-256 and size
match the signed manifest. A worker checks the same signature on what its Manager sends,
so a fake Manager on the LAN can't push code.

A *source* is a callable returning (manifest bytes, signature bytes, fetch) where
fetch(manifest) -> exe bytes.

Install: Windows lets a running exe be renamed, so the update renames the current exe to
Kiloframe.old.exe, moves the new one into place, starts it with --wait-for-pid and quits.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable

from . import __version__, config

log = logging.getLogger("kiloframe.updater")
APP = "kiloframe"
CHECK_EVERY_S = 6 * 3600
FIRST_CHECK_S = 120
DEFAULT_ASSET = "Kiloframe.exe"
UPDATE_ASSET = "Kiloframe-update.exe"
MAX_EXE = 400_000_000

Source = Callable[[], tuple[bytes, bytes, Callable[[dict], bytes]]]


def parse_version(v: str) -> tuple[int, ...]:
    v = v.strip().lstrip("vV").split("-")[0]
    return tuple(int(p) for p in v.split(".") if p.isdigit())


def release_info() -> dict:
    """Bundled release.json: {"github_repo": "owner/name"} (optional "base_url" for tests)."""
    f = config.resource_dir() / "release.json"
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except Exception:  # noqa: BLE001
        return {}


def public_key() -> bytes | None:
    f = config.resource_dir() / "update_pubkey.txt"
    if not f.exists():
        return None
    try:
        return base64.b64decode(f.read_text(encoding="ascii").strip())
    except Exception:  # noqa: BLE001
        return None


def base_url() -> str | None:
    if os.environ.get("KILOFRAME_UPDATE_BASE"):  # local testing only
        return os.environ["KILOFRAME_UPDATE_BASE"].rstrip("/")
    info = release_info()
    if info.get("base_url"):
        return info["base_url"].rstrip("/")
    repo = info.get("github_repo")
    return f"https://github.com/{repo}/releases" if repo else None


def verify_manifest(raw: bytes, sig_b64: bytes, pub: bytes) -> dict:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        Ed25519PublicKey.from_public_bytes(pub).verify(base64.b64decode(sig_b64.strip()), raw)
    except (InvalidSignature, ValueError) as e:
        raise ValueError("update signature is not valid") from e
    m = json.loads(raw)
    if m.get("app") != APP or not m.get("version") or len(m.get("sha256", "")) != 64:
        raise ValueError("update manifest is malformed")
    if not re.fullmatch(r"Kiloframe[\w.-]*\.exe", m.get("asset") or DEFAULT_ASSET):
        raise ValueError("update manifest names an unexpected file")
    return m


def _get(url: str, limit: int, timeout: float = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": f"Kiloframe/{__version__}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (https GitHub)
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("download larger than expected")
    return data


def exe_path() -> Path | None:
    return Path(sys.executable).resolve() if getattr(sys, "frozen", False) else None


# ------------------------------------------------------------------ sources
def github_source(base: str | None = None) -> Source:
    def src():
        b = base or base_url()
        if not b:
            raise ValueError("Updates are not set up in this build.")
        raw = _get(f"{b}/latest/download/latest.json", 64_000)
        sig = _get(f"{b}/latest/download/latest.json.sig", 4_000)

        def fetch(m: dict) -> bytes:
            tag = m.get("tag") or f"v{m['version']}"
            return _get(f"{b}/download/{tag}/{m.get('asset') or DEFAULT_ASSET}",
                        int(m.get("size") or MAX_EXE), timeout=300)
        return raw, sig, fetch
    return src


def manager_source(client) -> Source:
    """The Manager's own verified manifest and exe, over the LAN API."""
    def src():
        d = client.update_manifest()
        raw, sig = base64.b64decode(d["manifest"]), d["sig"].encode()

        def fetch(m: dict) -> bytes:
            return client.update_exe(int(m.get("size") or MAX_EXE))
        return raw, sig, fetch
    return src


# ------------------------------------------------------------------ install helpers
def cleanup_old(wait_pid: int | None = None) -> None:
    """Called at start-up: wait for the previous version to exit, then delete it."""
    if wait_pid:
        try:
            import psutil
            psutil.Process(wait_pid).wait(timeout=30)
        except Exception:  # noqa: BLE001
            pass
    exe = exe_path()
    if exe:
        old = exe.with_name(exe.stem + ".old.exe")
        for _ in range(10):
            try:
                old.unlink(missing_ok=True)
                break
            except OSError:
                time.sleep(1)


def swap_in(new_file: Path, target: Path) -> Path:
    """Put new_file at target; the current target becomes <name>.old.exe. Returns old path."""
    old = target.with_name(target.stem + ".old.exe")
    old.unlink(missing_ok=True)
    os.replace(target, old)          # allowed for a running exe
    try:
        os.replace(new_file, target)
    except OSError:
        os.replace(old, target)      # roll back
        raise
    return old


_sha_cache: dict = {}


def file_sha256(p: Path) -> str:
    st = p.stat()
    key = (str(p), st.st_size, st.st_mtime_ns)
    if key not in _sha_cache:
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        _sha_cache.clear()
        _sha_cache[key] = h.hexdigest()
    return _sha_cache[key]


def own_dir() -> Path:
    return config.DATA_DIR / "updates"


def own_release() -> tuple[bytes, bytes, dict] | None:
    """The signed manifest of the version running here, if this exe matches it: kept after
    an update, or found next to the exe (latest.json + .sig copied with a release)."""
    exe, pub = exe_path(), public_key()
    if not (exe and pub):
        return None
    for folder in (own_dir(), exe.parent):
        raw_f, sig_f = folder / "current.json", folder / "current.json.sig"
        if folder == exe.parent:
            raw_f, sig_f = folder / "latest.json", folder / "latest.json.sig"
        try:
            raw, sig = raw_f.read_bytes(), sig_f.read_bytes()
            m = verify_manifest(raw, sig, pub)
        except (OSError, ValueError):
            continue
        if parse_version(m["version"]) == parse_version(__version__) \
                and file_sha256(exe) == m["sha256"]:
            return raw, sig, m
    return None


def keep_own(raw: bytes, sig: bytes) -> None:
    own_dir().mkdir(parents=True, exist_ok=True)
    (own_dir() / "current.json").write_bytes(raw)
    (own_dir() / "current.json.sig").write_bytes(sig)


# ------------------------------------------------------------------ updater
class Updater:
    def __init__(self, source: Source, on_restart=None, window_visible=None,
                 loop: bool = False, newer_only: bool = True):
        self.source = source
        self.on_restart = on_restart          # quit this process (after the new one starts)
        self.window_visible = window_visible or (lambda: False)
        self.newer_only = newer_only          # False: match the Manager, even if older
        self.state = "idle"   # idle|checking|uptodate|downloading|ready|installing|error|off
        self.error: str | None = None
        self.latest: dict | None = None
        self._raw = self._sig = None
        self.ready_file: Path | None = None
        self.last_check: float | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        if loop:
            threading.Thread(target=self._loop, name="kf-updater", daemon=True).start()

    def configured(self) -> str | None:
        """None if updates can work here, else the reason they can't."""
        if not exe_path():
            return "Running from source: update with git instead."
        if not public_key():
            return "This build has no update signing key."
        return None

    def status(self) -> dict:
        return {"current": __version__, "state": self.state, "error": self.error,
                "latest": (self.latest or {}).get("version"),
                "notes": (self.latest or {}).get("notes"),
                "last_check": self.last_check, "unavailable": self.configured(),
                "auto": bool(config.load().get("auto_update", True))}

    def check(self, auto_install: bool = True) -> str:
        with self._lock:
            if self.configured():
                self.state, self.error = "off", None
                return self.state
            self.state, self.error = "checking", None
            try:
                raw, sig, fetch = self.source()
                m = verify_manifest(raw, sig, public_key())
                self.last_check = time.time()
                self.latest, self._raw, self._sig = m, raw, sig
                cur, new = parse_version(__version__), parse_version(m["version"])
                if new == cur or (self.newer_only and new < cur):
                    self.state = "uptodate"
                    if new == cur and file_sha256(exe_path()) == m["sha256"]:
                        keep_own(raw, sig)  # lets this PC serve its own exe to workers
                    return self.state
                self.ready_file = self._download(m, fetch)
                self.state = "ready"
                log.info("update %s downloaded and verified", m["version"])
            except Exception as e:  # noqa: BLE001
                self.state = "error"
                msg = str(getattr(e, "reason", "") or e)
                if getattr(e, "code", None) == 404:
                    msg = "No release published yet."
                self.error = msg
                log.warning("update check failed: %s", e)
                return self.state
        if auto_install and config.load().get("auto_update", True) and not self.window_visible():
            self.install()
        return self.state

    def _download(self, m: dict, fetch) -> Path:
        folder = own_dir()
        folder.mkdir(parents=True, exist_ok=True)
        final = folder / f"Kiloframe-{m['version']}.exe"
        if final.exists() and file_sha256(final) == m["sha256"]:
            return final
        self.state = "downloading"
        data = fetch(m)
        if m.get("size") and len(data) != int(m["size"]):
            raise ValueError("downloaded update has the wrong size")
        if hashlib.sha256(data).hexdigest() != m["sha256"]:
            raise ValueError("downloaded update failed its checksum")
        part = final.with_suffix(".part")
        part.write_bytes(data)
        os.replace(part, final)
        for f in folder.glob("Kiloframe-*.exe"):  # keep only the newest
            if f != final:
                f.unlink(missing_ok=True)
        return final

    def install(self) -> bool:
        exe = exe_path()
        if not (exe and self.ready_file and self.ready_file.exists() and self.latest):
            return False
        if hashlib.sha256(self.ready_file.read_bytes()).hexdigest() != self.latest["sha256"]:
            self.state, self.error = "error", "downloaded update was modified"
            return False
        self.state = "installing"
        try:
            swap_in(self.ready_file, exe)
        except OSError as e:
            self.state = "error"
            self.error = (f"Can't replace {exe.name} ({e.strerror}). Move Kiloframe to a "
                          f"folder you can write to, or download the update by hand.")
            return False
        keep_own(self._raw, self._sig)
        log.info("installed %s, restarting", self.latest["version"])
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        args = [str(exe), "--wait-for-pid", str(os.getpid())]
        if not self.window_visible():
            args.append("--hidden")
        env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")  # fresh onefile unpack
        subprocess.Popen(args, creationflags=flags, close_fds=True, cwd=str(exe.parent), env=env)
        if self.on_restart:
            self.on_restart()
        return True

    def poke(self):
        self._wake.set()

    def _loop(self):
        self._wake.wait(FIRST_CHECK_S)
        self._wake.clear()
        while not self._stop.is_set():
            self.check()
            self._wake.wait(CHECK_EVERY_S)
            self._wake.clear()

    def stop(self):
        self._stop.set()
        self._wake.set()


def update_worker(client, on_restart=None) -> dict:
    """Worker: follow the Manager's version (LAN first, GitHub if the Manager can't serve).
    -> {"state", "error", "restarting"}."""
    u = Updater(manager_source(client), on_restart=on_restart, newer_only=False)
    state = u.check(auto_install=False)
    if state == "error":
        log.info("update from the Manager failed (%s); trying GitHub", u.error)
        u = Updater(github_source(), on_restart=on_restart)
        state = u.check(auto_install=False)
    restarting = state == "ready" and u.install()
    return {"state": u.state, "error": u.error, "restarting": restarting}
