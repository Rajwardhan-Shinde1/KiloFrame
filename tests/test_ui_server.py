import http.client
import json

import pytest

from kiloframe import config
from kiloframe.model import Install, WorkerCaps
from kiloframe.runtime import Runtime


@pytest.fixture
def rt(tmp_path):
    root = tmp_path / "share"
    root.mkdir()
    config.save({"shared_roots": [str(root)], "drive_letters": {}, "worker_id": "",
                 "onboarded": True})
    r = Runtime(role="manager", hidden=True, ui_port=0, lan_port=0, lan_host="127.0.0.1")
    r.start()
    r.root = root
    yield r
    r.shutdown()


def call(rt, method, path, body=None, host=None):
    c = http.client.HTTPConnection("127.0.0.1", rt.ui.port, timeout=10)
    headers = {"Host": host or f"127.0.0.1:{rt.ui.port}"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    c.request(method, path, body=data, headers=headers)
    r = c.getresponse()
    raw = r.read()
    c.close()
    try:
        return r.status, json.loads(raw)
    except ValueError:
        return r.status, raw


def blend(path, header=b"BLENDER-v402"):
    path.write_bytes(header + b"\0" * 64)
    return str(path)


def add_worker(rt, version="5.1.1"):
    rt.queue.update_worker(WorkerCaps(
        worker_id="w1", name="PC-2", version="0.1.0",
        installs={"blender": [Install("blender", version, "C:/b/blender.exe", ["CPU"])]},
        hw={"ram_gb": 64, "gpus": []}, gpu_busy=False, render_enabled=True,
        roots_ok={str(rt.root): True}))


def job(rt, scene, **kw):
    d = {"renderer": "blender", "scene": scene, "output": str(rt.root / "out" / "f_####"),
         "frame_start": 1, "frame_end": 10, "chunk": 5, "device": "cpu"}
    d.update(kw)
    return d


def test_host_check(rt):
    assert call(rt, "GET", "/api/state", host="evil.example:8789")[0] == 403
    assert call(rt, "POST", "/api/settings", {"pc_name": "x"}, host="evil.example")[0] == 403
    st, d = call(rt, "GET", "/api/state")
    assert st == 200 and d["role"] == "manager" and d["manager"]["running"]


def test_submit_job_validation(rt, tmp_path):
    outside = blend(tmp_path / "elsewhere.blend")
    add_worker(rt)
    st, d = call(rt, "POST", "/api/jobs", job(rt, outside))
    assert st == 200 and d["problems"] and "shared folder" in d["problems"][0]
    assert call(rt, "GET", "/api/jobs")[1]["jobs"] == []


def test_submit_job_suggests_version(rt):
    scene = blend(rt.root / "old.blend")  # saved by Blender 4.2
    add_worker(rt, "5.1.1")
    st, d = call(rt, "POST", "/api/jobs", job(rt, scene))
    assert d["suggest_version"] == "5.1" and "job_id" not in d
    st, d = call(rt, "POST", "/api/jobs", job(rt, scene, version="5.1"))
    assert d["job_id"]
    st, d = call(rt, "GET", f"/api/jobs/{d['job_id']}")
    assert d["job"]["version"] == "5.1" and len(d["strip"]) == 10
    assert all(t["needs"]["version"] == "5.1" for t in d["job"]["tasks"])


def test_settings_hide_secret_and_lock_pairing(rt):
    config.save({"worker_secret_enc": "SECRET", "worker_id": "w"})
    st, d = call(rt, "GET", "/api/settings")
    assert "worker_secret_enc" not in d["settings"]
    call(rt, "POST", "/api/settings", {"worker_id": "evil", "pc_name": "Boss"})
    assert config.load()["worker_id"] == "w" and config.load()["pc_name"] == "Boss"


def test_post_needs_json(rt):
    c = http.client.HTTPConnection("127.0.0.1", rt.ui.port, timeout=10)
    c.request("POST", "/api/quit", body=b"{}", headers={"Content-Type": "text/plain"})
    assert c.getresponse().status == 415


def test_thumb_path_refused(rt):
    assert call(rt, "GET", "/api/thumbs/1/..%5C..%5Csettings.json")[0] == 404
    assert call(rt, "GET", "/api/thumbs/1/1_1.jpg")[0] == 404


def test_pair_code_and_join_local(rt):
    st, d = call(rt, "POST", "/api/pair/code", {})
    assert len(d["code"]) == 8
    st, d = call(rt, "POST", "/api/pair/join", {"host": "127.0.0.1", "port": rt.service.port,
                                                 "code": d["code"]})
    assert st == 200 and d["ok"] and config.load()["worker_id"]
    st, d = call(rt, "POST", "/api/pair/join", {"host": "127.0.0.1", "port": rt.service.port,
                                                 "code": "WRONG234"})
    assert st == 400 and "wrong" in d["error"]


def test_index_served(rt):
    st, raw = call(rt, "GET", "/")
    assert st == 200 and b"Kiloframe" in raw
