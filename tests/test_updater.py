import base64
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from kiloframe import updater
from kiloframe.manager import api
from kiloframe.manager.queue import Queue
from kiloframe.model import WorkerCaps
from kiloframe.worker import client


def keypair():
    k = Ed25519PrivateKey.generate()
    pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return k, pub


def manifest(k, version="9.9.9", exe=b"MZ new build", asset=None):
    m = {"app": "kiloframe", "version": version, "tag": f"v{version}",
         "sha256": hashlib.sha256(exe).hexdigest(), "size": len(exe), "notes": "faster"}
    if asset:
        m["asset"] = asset
    raw = json.dumps(m).encode()
    return raw, base64.b64encode(k.sign(raw)), m


def release(k, version="9.9.9", exe=b"MZ new build", tamper_exe=False, asset=None):
    raw, sig, _ = manifest(k, version, exe, asset)
    return {"/latest/download/latest.json": raw,
            "/latest/download/latest.json.sig": sig,
            f"/download/v{version}/{asset or 'Kiloframe.exe'}":
                exe + (b"!" if tamper_exe else b"")}


class Feed:
    def __init__(self, files):
        self.files = files
        feed = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                body = feed.files.get(self.path)
                self.send_response(200 if body is not None else 404)
                self.end_headers()
                if body is not None:
                    self.wfile.write(body)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


@pytest.fixture
def setup(monkeypatch, tmp_path):
    k, pub = keypair()
    fake_exe = tmp_path / "app" / "Kiloframe.exe"
    fake_exe.parent.mkdir()
    fake_exe.write_bytes(b"MZ old build")
    monkeypatch.setattr(updater, "public_key", lambda: pub)
    monkeypatch.setattr(updater, "exe_path", lambda: fake_exe)
    monkeypatch.setattr(updater.config, "load", lambda: {"auto_update": False})

    def make(files):
        return updater.Updater(updater.github_source(Feed(files).url))
    return k, fake_exe, make


def test_version_compare():
    p = updater.parse_version
    assert p("v1.10.0") > p("1.9.9") > p("1.0.0") and p("1.0.0") == p("1.0.0-beta")


def test_good_update_downloads_and_installs(setup, monkeypatch):
    k, exe, make = setup
    u = make(release(k))
    u.check()
    assert u.state == "ready" and u.latest["version"] == "9.9.9"
    spawned, restarted = [], []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda args, **kw: spawned.append(args))
    u.on_restart = lambda: restarted.append(True)
    assert u.install()
    assert exe.read_bytes() == b"MZ new build"
    assert exe.with_name("Kiloframe.old.exe").read_bytes() == b"MZ old build"
    assert "--wait-for-pid" in spawned[0] and restarted
    # the installed version's manifest is kept, so this PC can serve it to workers
    assert (updater.own_dir() / "current.json").exists()


def test_tampered_manifest_rejected(setup):
    k, exe, make = setup
    files = release(k)
    files["/latest/download/latest.json"] = files["/latest/download/latest.json"].replace(
        b"faster", b"evil!!")
    u = make(files)
    u.check()
    assert u.state == "error" and "signature" in u.error
    assert exe.read_bytes() == b"MZ old build"


def test_swapped_exe_rejected(setup):
    k, exe, make = setup
    u = make(release(k, tamper_exe=True))
    u.check()
    assert u.state == "error" and ("size" in u.error or "larger" in u.error)
    assert exe.read_bytes() == b"MZ old build"


def test_same_size_swapped_exe_rejected(setup):
    k, exe, make = setup
    files = release(k)
    files["/download/v9.9.9/Kiloframe.exe"] = b"MZ bad build"  # same length, other bytes
    u = make(files)
    u.check()
    assert u.state == "error" and "checksum" in u.error
    assert exe.read_bytes() == b"MZ old build"


def test_wrong_key_rejected(setup):
    _, exe, make = setup
    other, _ = keypair()
    u = make(release(other))
    u.check()
    assert u.state == "error" and "signature" in u.error


def test_same_version_is_up_to_date(setup):
    k, exe, make = setup
    u = make(release(k, version=updater.__version__))
    u.check()
    assert u.state == "uptodate"


def test_no_release_yet(setup):
    _, exe, make = setup
    u = make({})
    u.check()
    assert u.state == "error" and "No release" in u.error


def test_updater_uses_its_own_release_file(setup):
    k, exe, make = setup
    files = release(k, asset="Kiloframe-update.exe")
    assert "/download/v9.9.9/Kiloframe.exe" not in files
    u = make(files)
    u.check()
    assert u.state == "ready"


def test_unexpected_release_file_rejected(setup):
    k, exe, make = setup
    for bad in ("../evil.exe", "other.exe", "Kiloframe.exe/../x.exe", "Kiloframe.msi",
                "Kilowatcher.exe"):
        u = make(release(k, asset=bad))
        u.check()
        assert u.state == "error" and "unexpected" in u.error, bad
    assert exe.read_bytes() == b"MZ old build"


def test_from_source_is_off(monkeypatch):
    monkeypatch.setattr(updater, "exe_path", lambda: None)
    u = updater.Updater(lambda: pytest.fail("must not fetch"))
    assert u.check() == "off" and "source" in u.configured()


def test_release_tool_writes_both_files(tmp_path, monkeypatch):
    import importlib.util
    import sys
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "release_tool", Path(__file__).resolve().parent.parent / "tools" / "release.py")
    rel = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rel)
    k, pub = keypair()
    key = tmp_path / "key.pem"
    key.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()))
    monkeypatch.setattr(rel, "KEY_FILE", key)
    monkeypatch.setattr(rel, "exe_version", lambda exe: "9.9.9")
    exe = tmp_path / "Kiloframe.exe"
    exe.write_bytes(b"MZ build")
    out = tmp_path / "out"
    monkeypatch.setattr(sys, "argv", ["release.py", "sign", "--exe", str(exe), "--version",
                                      "9.9.9", "--out", str(out)])
    rel.main()
    assert (out / "Kiloframe.exe").read_bytes() == (out / "Kiloframe-update.exe").read_bytes()
    m = updater.verify_manifest((out / "latest.json").read_bytes(),
                                (out / "latest.json.sig").read_bytes(), pub)
    assert m["asset"] == "Kiloframe-update.exe" and m["app"] == "kiloframe"


# ------------------------------------------------------------------ LAN: worker <- Manager
@pytest.fixture
def lan(setup, tmp_path):
    """A Manager serving a release, and a paired worker client."""
    k, exe, _ = setup
    q = Queue(tmp_path / "m" / "q.db")
    svc = api.ManagerService(q, port=0, host="127.0.0.1", data_dir=tmp_path / "m", roots=[],
                             name="Boss")
    served = tmp_path / "served.exe"
    svc.exe_fn = lambda: served
    svc.start()
    p = client.pair("127.0.0.1", svc.port, svc.pairing.new_code(), "PC-2")
    c = client.ManagerClient("127.0.0.1", svc.port, p["worker_id"], p["secret"])

    def serve(key, exe_bytes=b"MZ new build", version="9.9.9"):
        raw, sig, m = manifest(key, version, exe_bytes)
        served.write_bytes(exe_bytes)
        svc.release_fn = lambda: (raw, sig, m)
    yield k, exe, svc, c, serve
    svc.stop()


def test_worker_updates_from_manager(lan):
    k, exe, svc, c, serve = lan
    serve(k)
    u = updater.Updater(updater.manager_source(c), newer_only=False)
    assert u.check(auto_install=False) == "ready" and u.latest["version"] == "9.9.9"


def test_worker_follows_older_manager(lan):
    """A worker newer than its Manager goes back to the Manager's version."""
    k, exe, svc, c, serve = lan
    serve(k, version="0.0.9")
    u = updater.Updater(updater.manager_source(c), newer_only=False)
    assert u.check(auto_install=False) == "ready"


def test_fake_manager_cannot_push(lan):
    k, exe, svc, c, serve = lan
    other, _ = keypair()
    serve(other, exe_bytes=b"MZ evil!!!!!")
    u = updater.Updater(updater.manager_source(c), newer_only=False)
    assert u.check() == "error" and "signature" in u.error
    assert exe.read_bytes() == b"MZ old build"


def test_manager_without_release_falls_back_to_github(lan, monkeypatch):
    k, exe, svc, c, serve = lan
    svc.release_fn = lambda: None
    feed = Feed(release(k, version="9.9.8"))
    monkeypatch.setattr(updater, "base_url", lambda: feed.url)
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *a, **kw: None)
    res = updater.update_worker(c)
    assert res["restarting"] and exe.read_bytes() == b"MZ new build"


def test_manager_api_needs_pairing_for_updates(lan):
    k, exe, svc, c, serve = lan
    serve(k)
    bad = client.ManagerClient("127.0.0.1", svc.port, c.worker_id, "wrong")
    import urllib.error
    with pytest.raises(urllib.error.HTTPError) as e:
        bad.update_manifest()
    assert e.value.code == 401


def caps(wid, version):
    return WorkerCaps(worker_id=wid, name="PC-2", version=version, installs={}, hw={},
                      gpu_busy=False, render_enabled=True, roots_ok={})


def test_other_version_gets_no_task_and_is_told_to_update(lan):
    k, exe, svc, c, serve = lan
    c.hello(caps(c.worker_id, "0.0.1"))
    assert c.next_task() is None and c.update_requested
    c.hello(caps(c.worker_id, updater.__version__))
    assert c.next_task() is None and not c.update_requested


def test_update_all_tells_each_pc_once(lan):
    k, exe, svc, c, serve = lan
    c.hello(caps(c.worker_id, updater.__version__))
    assert svc.request_update_all() == 1
    c.next_task()
    assert c.update_requested
    c.next_task()
    assert not c.update_requested


def test_release_tool_refuses_stale_exe(tmp_path, monkeypatch):
    import importlib.util
    import sys
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "release_tool", Path(__file__).resolve().parent.parent / "tools" / "release.py")
    rel = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rel)
    key = tmp_path / "key.pem"
    key.write_bytes(b"x")
    monkeypatch.setattr(rel, "KEY_FILE", key)
    monkeypatch.setattr(rel, "exe_version", lambda exe: "0.1.0")
    exe = tmp_path / "Kiloframe.exe"
    exe.write_bytes(b"MZ old build")
    monkeypatch.setattr(sys, "argv", ["release.py", "sign", "--exe", str(exe), "--version",
                                      "0.1.2", "--out", str(tmp_path / "out")])
    with pytest.raises(SystemExit) as e:
        rel.main()
    assert "0.1.0" in str(e.value) and not (tmp_path / "out").exists()
