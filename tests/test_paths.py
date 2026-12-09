import os

import pytest

from kiloframe import paths

ROOTS = [r"\\192.168.1.240\e", r"\\192.168.1.240\f"]


def test_inside_roots():
    assert paths.inside_roots(r"\\192.168.1.240\e\WORK\a.blend", ROOTS)
    assert paths.inside_roots(r"\\192.168.1.240\E\work\A.blend", ROOTS)  # case-insensitive
    assert paths.inside_roots(r"\\192.168.1.240\f\x\out\####.png", ROOTS)
    assert not paths.inside_roots(r"\\192.168.1.240\e\..\x", ROOTS)
    assert not paths.inside_roots(r"\\192.168.1.240\e\WORK\..\..\c$\x", ROOTS)
    assert not paths.inside_roots(r"\\other\e\a.blend", ROOTS)
    assert not paths.inside_roots(r"\\192.168.1.240\ee\a.blend", ROOTS)  # not a prefix trick
    assert not paths.inside_roots(r"C:\Windows\a.blend", ROOTS)
    assert not paths.inside_roots("", ROOTS)


def test_inside_roots_root_itself():
    assert paths.inside_roots("\\\\192.168.1.240\\e\\", ROOTS)


@pytest.mark.skipif(not os.path.exists("Z:\\"), reason="Z: not mapped on this PC")
def test_to_unc_mapped_drive():
    assert paths.to_unc("Z:\\WORK").lower() == r"\\192.168.1.240\e\work"


def test_to_unc_leaves_unc_and_local_alone(tmp_path):
    assert paths.to_unc(r"\\srv\share\a b.blend") == r"\\srv\share\a b.blend"
    assert paths.to_unc(str(tmp_path)) == str(tmp_path)


def test_check_access_tmp(tmp_path):
    r = paths.check_access(str(tmp_path))
    assert r == {"read": True, "write": True, "error": None}
    assert list(tmp_path.iterdir()) == []  # probe file removed


def test_check_access_missing(tmp_path):
    r = paths.check_access(str(tmp_path / "nope"))
    assert not r["read"] and not r["write"] and r["error"]
