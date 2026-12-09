import os

import pytest

from kiloframe import shares

E = r"\\192.168.1.240\e"


class WinErr(Exception):
    def __init__(self, code):
        super().__init__(code, "fn", "msg")
        self.winerror = code


@pytest.mark.skipif(not os.path.isdir(E), reason="file server not reachable from here")
def test_status_reports_reachable_root():
    s = shares.status([E], {E: "Z:"})[0]
    assert s["connected"] and s["read"]


def test_letter_taken_falls_back_to_unc(monkeypatch):
    calls = []
    monkeypatch.setattr(shares, "_letter_target", lambda letter: r"\other\x")
    monkeypatch.setattr(shares, "_add", lambda root, letter, flags: calls.append((root, letter)))
    r = shares.connect(E, "Z:", prompt=False)
    assert calls == [(E, None)] and r["ok"] and r["letter"] is None


def test_letter_already_ours_is_not_remapped(monkeypatch, tmp_path):
    monkeypatch.setattr(shares, "_letter_target", lambda letter: str(tmp_path))
    monkeypatch.setattr(shares, "_add", lambda *a: pytest.fail("should not connect"))
    r = shares.connect(str(tmp_path), "Q:", prompt=False)
    assert r["ok"] and r["letter"] == "Q:"


def test_access_denied_prompts_once(monkeypatch):
    prompts = []
    monkeypatch.setattr(shares, "_letter_target", lambda letter: None)

    def add(root, letter, flags):
        raise WinErr(5)
    monkeypatch.setattr(shares, "_add", add)
    monkeypatch.setattr(shares, "_prompt_connect", lambda root, letter: prompts.append(root))
    r = shares.connect(E, "Z:", prompt=True)
    assert prompts == [E] and r["ok"] and r["letter"] == "Z:"


def test_access_denied_without_prompt_explains(monkeypatch):
    monkeypatch.setattr(shares, "_letter_target", lambda letter: None)
    monkeypatch.setattr(shares, "_add", lambda *a: (_ for _ in ()).throw(WinErr(1326)))
    monkeypatch.setattr(shares, "_prompt_connect", lambda *a: pytest.fail("no dialog allowed"))
    r = shares.connect(E, "Z:", prompt=False)
    assert not r["ok"] and "password" in r["problem"] and "Fix" in r["problem"]


def test_ensure_roots_connects_only_missing(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(shares, "_letter_target", lambda letter: None)
    monkeypatch.setattr(shares, "connect",
                        lambda root, letter, prompt=True: seen.append((root, letter, prompt))
                        or {"root": root, "letter": letter, "ok": True, "problem": None})
    missing = r"\\nowhere-kf-test\share"
    out = shares.ensure_roots([str(tmp_path), missing], {missing: "Y:"})
    assert seen == [(missing, "Y:", False)] and all(o["ok"] for o in out)


def test_share_folder_command():
    cmd = shares.share_command(r"D:\My Renders\shot 01", "Renders", user=r"ZENITH\raj")
    assert r"-Path 'D:\My Renders\shot 01'" in cmd
    assert r"-FullAccess 'ZENITH\raj'" in cmd and "Everyone" not in cmd
    assert "-Name 'Renders'" in cmd
    with pytest.raises(ValueError):
        shares.share_command(r"D:\x", "bad'; Remove-Item")
    assert "''" in shares.share_command(r"D:\it's", "R")  # quotes doubled, not broken out


def test_share_folder_refuses_missing_folder(tmp_path):
    assert not shares.share_folder(str(tmp_path / "nope"), "R")["ok"]
