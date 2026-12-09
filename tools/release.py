"""Kiloframe release tool (publisher only).

  python tools/release.py keygen
      One time. Creates the Ed25519 update-signing key in %USERPROFILE%\\.kiloframe-release\\
      (KEEP IT SECRET, BACK IT UP – without it you can never ship another update to
      existing installs) and writes the public half to kiloframe/update_pubkey.txt.

  python tools/release.py repo owner/name
      Sets the GitHub repository the app checks for updates (kiloframe/release.json).

  python tools/release.py bump 1.0.1
      Sets the version in kiloframe/__init__.py and version_info.txt.

  python tools/release.py sign --notes "What changed"
      After build.ps1: hashes dist/Kiloframe.exe, writes and signs latest.json into
      release/v<version>/ and prints how to publish the GitHub release. The exe is
      written twice: Kiloframe.exe for people and Kiloframe-update.exe for the app's
      updater, so the download count of Kiloframe.exe counts people only.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "kiloframe"
KEY_DIR = Path(os.environ.get("KILOFRAME_RELEASE_KEYS",
                              Path.home() / ".kiloframe-release"))
KEY_FILE = KEY_DIR / "update_signing_key.pem"
UPDATE_ASSET = "Kiloframe-update.exe"  # what the updater downloads (see updater.py)


def version() -> str:
    return re.search(r'__version__ = "([^"]+)"', (PKG / "__init__.py").read_text()).group(1)


def cmd_keygen(_):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    if KEY_FILE.exists():
        sys.exit(f"Key already exists: {KEY_FILE}\nRefusing to overwrite (existing installs "
                 f"trust it). Delete it yourself only if you really mean to.")
    KEY_DIR.mkdir(parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    KEY_FILE.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                           serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    pub = key.public_key().public_bytes(serialization.Encoding.Raw,
                                        serialization.PublicFormat.Raw)
    (PKG / "update_pubkey.txt").write_text(base64.b64encode(pub).decode() + "\n")
    print(f"Private signing key: {KEY_FILE}\n  -> back this file up somewhere safe and never "
          f"commit or share it.\nPublic key written to kiloframe/update_pubkey.txt "
          f"(safe to commit; bundled into builds).")


def cmd_repo(a):
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", a.repo):
        sys.exit("Use the form owner/name")
    (PKG / "release.json").write_text(json.dumps({"github_repo": a.repo}, indent=2) + "\n")
    print(f"Updates will be checked at https://github.com/{a.repo}/releases")


def cmd_bump(a):
    v = a.version.lstrip("v")
    if not re.fullmatch(r"\d+\.\d+\.\d+", v):
        sys.exit("Version must look like 1.2.3")
    init = PKG / "__init__.py"
    init.write_text(re.sub(r'__version__ = "[^"]+"', f'__version__ = "{v}"', init.read_text()))
    vi = ROOT / "version_info.txt"
    if not vi.exists():  # comes with build.ps1 (Task 13)
        print(f"Version set to {v} (no version_info.txt yet).")
        return
    t = vi.read_text()
    tup = ", ".join(v.split(".")) + ", 0"
    t = re.sub(r"filevers=\([^)]*\)", f"filevers=({tup})", t)
    t = re.sub(r"prodvers=\([^)]*\)", f"prodvers=({tup})", t)
    t = re.sub(r"StringStruct\('(FileVersion|ProductVersion)', '[^']*'\)",
               lambda m: f"StringStruct('{m.group(1)}', '{v}')", t)
    vi.write_text(t)
    print(f"Version set to {v}. Now run build.ps1, then: python tools/release.py sign")


def sign_manifest(raw: bytes) -> bytes:
    from cryptography.hazmat.primitives import serialization
    key = serialization.load_pem_private_key(KEY_FILE.read_bytes(), password=None)
    return base64.b64encode(key.sign(raw)) + b"\n"


def exe_version(exe: Path) -> str:
    """ProductVersion stamped into the exe by version_info.txt."""
    import win32api
    try:
        lang, cp = win32api.GetFileVersionInfo(str(exe), "\\VarFileInfo\\Translation")[0]
        return win32api.GetFileVersionInfo(
            str(exe), f"\\StringFileInfo\\{lang:04X}{cp:04X}\\ProductVersion")
    except Exception:  # noqa: BLE001
        return "unknown"


def cmd_sign(a):
    if not KEY_FILE.exists():
        sys.exit("No signing key. Run: python tools/release.py keygen")
    exe = Path(a.exe)
    data = exe.read_bytes()
    v = a.version or version()
    built = exe_version(exe)
    if built != v:  # a failed build leaves the previous exe behind: never sign that one
        sys.exit(f"{exe} is version {built}, not {v}. Run build.ps1 again and check it passed.")
    manifest = {
        "app": "kiloframe", "version": v, "tag": f"v{v}",
        "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
        "asset": UPDATE_ASSET, "notes": a.notes or "",
        "published": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    raw = json.dumps(manifest, indent=2).encode()
    out = Path(a.out) if a.out else ROOT / "release" / f"v{v}"
    out.mkdir(parents=True, exist_ok=True)
    shutil.copy(exe, out / "Kiloframe.exe")
    shutil.copy(exe, out / UPDATE_ASSET)
    (out / "latest.json").write_bytes(raw)
    (out / "latest.json.sig").write_bytes(sign_manifest(raw))
    # a copied release folder lets a Manager serve workers before anything is on GitHub
    print(f"Release files in {out}:\n  Kiloframe.exe  {UPDATE_ASSET}  latest.json  "
          f"latest.json.sig\n")
    repo = json.loads((PKG / "release.json").read_text()).get("github_repo") \
        if (PKG / "release.json").exists() else "OWNER/NAME"
    print("Publish (GitHub CLI):\n"
          f'  gh release create v{v} "{out / "Kiloframe.exe"}" "{out / UPDATE_ASSET}" '
          f'"{out / "latest.json"}" '
          f'"{out / "latest.json.sig"}" --repo {repo} --title "Kiloframe {v}" '
          f'--notes "{(a.notes or "").replace(chr(34), chr(39))}"\n'
          f"Or on github.com/{repo}/releases/new: tag v{v}, upload the four files, "
          f"publish (not as pre-release).")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("keygen")
    r = sub.add_parser("repo")
    r.add_argument("repo")
    b = sub.add_parser("bump")
    b.add_argument("version")
    s = sub.add_parser("sign")
    s.add_argument("--exe", default=str(ROOT / "dist" / "Kiloframe.exe"))
    s.add_argument("--version")
    s.add_argument("--notes", default="")
    s.add_argument("--out")
    a = ap.parse_args()
    {"keygen": cmd_keygen, "repo": cmd_repo, "bump": cmd_bump, "sign": cmd_sign}[a.cmd](a)


if __name__ == "__main__":
    main()
