from kiloframe import __version__
import json
import urllib.error

import pytest

from kiloframe.manager import api, match
from kiloframe.manager.queue import Queue
from kiloframe.model import Install, JobSpec, Progress, WorkerCaps
from kiloframe.renderers import get
from kiloframe.worker import client

ROOT = r"\\192.168.1.240\e"


@pytest.fixture
def svc(tmp_path):
    q = Queue(tmp_path / "q.db", eligible=match.eligible, on_fail=match.on_fail)
    s = api.ManagerService(q, port=0, host="127.0.0.1", data_dir=tmp_path,
                           roots=[ROOT], drive_letters={ROOT: "Z:"}, name="Boss")
    s.start()
    yield s
    s.stop()


def caps(wid):
    return WorkerCaps(worker_id=wid, name="PC-2", version=__version__,
                      installs={"blender": [Install("blender", "5.1.1", "C:/b/blender.exe",
                                                    ["CPU"])]},
                      hw={"ram_gb": 64, "gpus": []}, gpu_busy=False, render_enabled=True,
                      roots_ok={ROOT: True})


def pair(svc, name="PC-2"):
    code = svc.pairing.new_code()
    return client.pair("127.0.0.1", svc.port, code, name)


def test_pair_then_authenticated_calls(svc):
    p = pair(svc)
    assert p["roots"] == [ROOT] and p["drive_letters"] == {ROOT: "Z:"} and p["manager"] == "Boss"
    c = client.ManagerClient("127.0.0.1", svc.port, p["worker_id"], p["secret"])
    assert c.hello(caps(p["worker_id"]))["ok"]
    with pytest.raises(urllib.error.HTTPError) as e:
        client.ManagerClient("127.0.0.1", svc.port, p["worker_id"], "wrong").hello(caps("x"))
    assert e.value.code == 401
    with pytest.raises(urllib.error.HTTPError) as e:
        client.ManagerClient("127.0.0.1", svc.port, "", "").hello(caps("x"))
    assert e.value.code == 401


def test_pair_code_single_use_and_expires(svc):
    code = svc.pairing.new_code()
    client.pair("127.0.0.1", svc.port, code, "a")
    with pytest.raises(urllib.error.HTTPError) as e:
        client.pair("127.0.0.1", svc.port, code, "b")
    assert e.value.code == 401
    code2 = svc.pairing.new_code(now=1000.0)
    assert not svc.pairing.use(code2, now=1601.0)


def test_pair_code_alphabet():
    codes = {api.PairingCodes().new_code() for _ in range(50)}
    assert all(len(c) == 8 and set(c) <= set("ABCDEFGHJKMNPQRSTUVWXYZ23456789") for c in codes)


def test_public_ip_refused():
    assert not api.private_ip("8.8.8.8")
    assert api.private_ip("192.168.1.20") and api.private_ip("127.0.0.1")
    assert api.private_ip("10.0.0.5") and not api.private_ip("not an ip")


def test_full_task_cycle_over_http(svc):
    p = pair(svc)
    c = client.ManagerClient("127.0.0.1", svc.port, p["worker_id"], p["secret"])
    c.hello(caps(p["worker_id"]))
    spec = JobSpec("blender", ROOT + r"\a.blend", 1, 4, 2, ROOT + r"\out\f_####", device="cpu")
    jid = svc.queue.submit(spec, get("blender").split(spec))
    t = c.next_task()
    assert t is not None and t.frames == (1, 2)
    assert c.heartbeat(t.task_id, Progress(1, 0.5, None), ["Fra: 1"]) == "run"
    c.thumb(t.task_id, 1, b"\xff\xd8fakejpeg")
    c.finish(t.task_id, {"cpu_wh": 1.0})
    j = svc.queue.job(jid)
    assert j["tasks"][0]["state"] == "done" and j["tasks"][0]["thumbs"][0]["frame"] == 1
    assert (svc.thumbs_dir / j["tasks"][0]["thumbs"][0]["file"]).read_bytes().startswith(b"\xff\xd8")


def test_thumb_too_big_refused(svc):
    p = pair(svc)
    c = client.ManagerClient("127.0.0.1", svc.port, p["worker_id"], p["secret"])
    with pytest.raises(urllib.error.HTTPError) as e:
        c.thumb(1, 1, b"x" * 300_000)
    assert e.value.code == 413


def test_discovery_lists_all_managers(tmp_path):
    services = []
    for i in range(2):
        q = Queue(tmp_path / f"q{i}.db")
        s = api.ManagerService(q, port=0, host="127.0.0.1", data_dir=tmp_path / str(i),
                               roots=[ROOT], drive_letters={}, name=f"M{i}")
        s.start()
        services.append(s)
    try:
        found = client.discover(ports=[s.udp_port for s in services], timeout=1.0,
                                targets=["127.0.0.1"])
        assert {f["name"] for f in found} == {"M0", "M1"}
        assert all(f["host"] == "127.0.0.1" for f in found)
    finally:
        for s in services:
            s.stop()


def test_no_command_line_in_task(svc):
    p = pair(svc)
    c = client.ManagerClient("127.0.0.1", svc.port, p["worker_id"], p["secret"])
    c.hello(caps(p["worker_id"]))
    spec = JobSpec("blender", ROOT + r"\a.blend", 1, 2, 2, ROOT + r"\out\f_####", device="cpu")
    svc.queue.submit(spec, get("blender").split(spec))
    raw = c._call("POST", "/api/v1/tasks/next", {})
    assert not {"argv", "cmd", "command"} & set(json.dumps(raw).replace('"', " ").split())


def test_many_calls_no_connection_reset(svc):
    """Every answer comes after the body is read (else Windows resets: WinError 10053)."""
    p = pair(svc)
    c = client.ManagerClient("127.0.0.1", svc.port, p["worker_id"], p["secret"])
    c.hello(caps(p["worker_id"]))
    for _ in range(300):
        assert c.next_task() is None
