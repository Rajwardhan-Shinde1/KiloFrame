import json
import subprocess
from pathlib import Path

import pytest

from kiloframe import renderers
from kiloframe.model import Install, JobSpec, TaskSpec
from kiloframe.renderers import blender as bl

FIX = Path(__file__).parent / "fixtures"
BLENDER = Path(r"C:\Program Files\Blender Foundation\Blender 5.1\blender.exe")
need_blender = pytest.mark.skipif(not BLENDER.exists(), reason="Blender 5.1 not installed here")


def spec(**kw):
    d = dict(renderer="blender", scene=r"\\192.168.1.240\e\Kiloframe\test\a.blend",
             frame_start=1, frame_end=10, chunk=4,
             output=r"\\192.168.1.240\e\Kiloframe\test\out\frame_####", device="cpu")
    d.update(kw)
    return JobSpec(**d)


def task(**kw):
    d = dict(task_id=42, job_id=7, renderer="blender",
             scene=r"\\192.168.1.240\e\Kiloframe\test\shot 01 é.blend", frames=(5, 8),
             output=r"\\192.168.1.240\e\Kiloframe\test\out\frame_####", device="cpu",
             options={}, needs={"version": "5.1"})
    d.update(kw)
    return TaskSpec(**d)


INSTALL = Install(app="blender", version="5.1.1", exe=str(BLENDER), devices=["CPU"])


def test_registry_has_blender():
    assert renderers.get("blender").name == "blender"


def test_split_chunks():
    ts = bl.BlenderRenderer().split(spec())
    assert [t.frames for t in ts] == [(1, 4), (5, 8), (9, 10)]


def test_split_chunk_bigger_than_range():
    ts = bl.BlenderRenderer().split(spec(frame_start=3, frame_end=3, chunk=10))
    assert [t.frames for t in ts] == [(3, 3)]


def test_command_is_argv_with_unicode_space_path():
    argv = bl.BlenderRenderer().command(task(), INSTALL, "42")
    assert argv[0] == str(BLENDER)
    assert r"\\192.168.1.240\e\Kiloframe\test\shot 01 é.blend" in argv  # one unchanged item
    sep = argv.index("--")
    assert argv[sep + 2] == "--kiloframe-task=42"
    assert argv[argv.index("-s") + 1] == "5" and argv[argv.index("-e") + 1] == "8"
    assert argv.index("-a") < sep
    args = json.loads(argv[sep + 1])
    assert args["device"] == "cpu" and args["output"].endswith("frame_####")


def test_scripts_allowed_by_default_disabled_when_asked():
    r = bl.BlenderRenderer()
    assert "--enable-autoexec" in r.command(task(), INSTALL, "1")
    off = r.command(task(options={"allow_scripts": False}), INSTALL, "1")
    assert "--disable-autoexec" in off and "--enable-autoexec" not in off
    forced = r.command(task(), INSTALL, "1", never_run_scripts=True)
    assert "--disable-autoexec" in forced


def test_parse_fixture_log():
    r = bl.BlenderRenderer()
    frames, saved, fracs = set(), [], []
    for line in (FIX / "blender_log.txt").read_text(encoding="utf-8").splitlines():
        p = r.parse_line(line)
        if p is None:
            continue
        if p.frame is not None:
            frames.add(p.frame)
        if p.saved:
            saved.append(p.saved)
        if p.frac is not None:
            fracs.append(p.frac)
    assert frames == {1, 2, 3, 4}
    assert len(saved) == 4 and saved[0].endswith("f_0001.png")
    assert 1.0 in fracs and 0.125 in fracs


def test_parse_old_style_line():
    p = bl.BlenderRenderer().parse_line("Fra:12 Mem:120.5M (Peak 130M) | Time:00:01.20 | Sample 32/128")
    assert p.frame == 12 and p.frac == 0.25


def test_oom_lines():
    r = bl.BlenderRenderer()
    assert r.is_oom("CUDA error: Out of memory in cuMemAlloc")
    assert r.is_oom("System is out of GPU memory")
    assert not r.is_oom("Fra: 1 | Mem: 2M | Sample 8/8")


def test_header_versions(tmp_path):
    f = tmp_path / "new.blend"
    f.write_bytes(b"BLENDER17-01v0501REND" + b"\0" * 20)
    assert bl.file_version(str(f)) == "5.1"
    f.write_bytes(b"BLENDER-v402REND" + b"\0" * 20)
    assert bl.file_version(str(f)) == "4.2"
    f.write_bytes(b"BLENDER_v279REND")
    assert bl.file_version(str(f)) == "2.79"
    f.write_bytes(b"not a blend file")
    assert bl.file_version(str(f)) is None


def test_header_zstd(tmp_path):
    import zstandard
    f = tmp_path / "z.blend"
    f.write_bytes(zstandard.ZstdCompressor().compress(b"BLENDER17-01v0500REND" + b"\0" * 100))
    assert bl.file_version(str(f)) == "5.0"


def test_validate_problems():
    r = bl.BlenderRenderer()
    assert any("frame" in p for p in r.validate(spec(frame_start=5, frame_end=1)))
    assert any(".blend" in p for p in r.validate(spec(scene=r"\\s\e\a.txt")))
    assert r.validate(spec(chunk=0))


@need_blender
def test_file_version_of_generated_blend(tmp_path):
    out = tmp_path / "t.blend"
    subprocess.run([str(BLENDER), "-b", "--factory-startup", "--python",
                    str(Path(__file__).parent.parent / "tools" / "make_test_blend.py"), "--",
                    str(out)], check=True, capture_output=True, timeout=180)
    assert bl.file_version(str(out)) == "5.1"


@need_blender
def test_detect_finds_local_blender():
    found = bl.BlenderRenderer().detect()
    mine = [i for i in found if Path(i.exe) == BLENDER]
    assert mine and mine[0].version.startswith("5.1") and "CPU" in mine[0].devices
