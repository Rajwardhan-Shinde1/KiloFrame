from kiloframe import __version__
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
        worker_id="w1", name="PC-2", version=__version__,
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


def test_local_file_gets_share_offer(rt, tmp_path):
    from kiloframe import ui_server
    proj = tmp_path / "Panthera Onca!"
    (proj / "render").mkdir(parents=True)
    scene = blend(proj / "run.blend")
    res = ui_server.check_job({"scene": str(scene), "output": str(proj / "render" / "f_####"),
                               "frame_start": 1, "frame_end": 2, "chunk": 1}, [], [])
    assert res["share_offer"] == {"kind": "share", "folder": str(proj), "name": "Panthera Onca"}
    assert len(res["problems"]) == 1 and "only on this PC" in res["problems"][0]
    assert "()" not in " ".join(res["problems"])


def test_share_offer_never_a_whole_drive(tmp_path):
    from kiloframe import ui_server
    offer = ui_server.share_offer(r"C:\a\x.blend", r"D:\out\f_####")
    assert offer == {"kind": "share", "folder": r"C:\a", "name": "a"}
    assert ui_server.share_offer(r"C:\x.blend", r"C:\f_####") is None


def test_network_file_not_in_farm_offers_add():
    from kiloframe import ui_server
    assert ui_server.share_offer(r"\\PC1\Proj\x.blend", r"\\PC1\Proj\out\f") == \
        {"kind": "add", "root": r"\\PC1\Proj"}
    assert ui_server.share_offer(r"\\192.168.1.240\e\Shared\x.blend", "") == \
        {"kind": "add", "root": r"\\192.168.1.240\e"}
    assert ui_server.share_offer(r"\\NAS", "") is None


def test_network_file_problem_is_plain(rt):
    from kiloframe import ui_server
    res = ui_server.check_job({"scene": r"\\NAS\e\Shared\x.blend",
                               "output": r"\\NAS\e\Shared\x_####",
                               "frame_start": 1, "frame_end": 2, "chunk": 1}, [], [])
    assert res["share_offer"] == {"kind": "add", "root": r"\\NAS\e"}
    assert len(res["problems"]) == 1 and r"\\NAS\e" in res["problems"][0]


def test_add_share_endpoint_checks_the_folder(rt):
    assert call(rt, "POST", "/api/shares/add", {"root": r"C:\Windows"})[0] == 400
    st, d = call(rt, "POST", "/api/shares/add", {"root": r"\\127.0.0.1\kiloframe-no-such-share"})
    assert st == 200 and not d["ok"] and d["problem"]
    assert config.load()["shared_roots"] == [str(rt.root)]


def test_waiting_job_says_why(rt):
    scene = blend(rt.root / "w.blend")
    add_worker(rt, "5.0.1")
    st, d = call(rt, "POST", "/api/jobs", job(rt, scene, version="5.0"))
    jid = d["job_id"]
    rows = call(rt, "GET", "/api/jobs")[1]["jobs"]
    assert rows[0]["waiting_reason"] is None  # PC-2 can take it
    rt.queue.update_worker(WorkerCaps.from_dict(
        rt.queue.worker_caps("w1").to_dict() | {"render_enabled": False}))
    rows = call(rt, "GET", "/api/jobs")[1]["jobs"]
    assert "paused" in rows[0]["waiting_reason"] and "PC-2" in rows[0]["waiting_reason"]
    assert call(rt, "GET", f"/api/jobs/{jid}")[1]["job"]["waiting_reason"]
