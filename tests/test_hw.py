from kiloframe import hw


def test_parse_nvidia_smi():
    assert hw.parse_nvidia_smi("NVIDIA GeForce RTX 5090, 32607, 591.44\n") == [
        {"name": "NVIDIA GeForce RTX 5090", "vram_gb": 31.8, "driver": "591.44",
         "vendor": "nvidia"}]


def test_parse_nvidia_smi_two_gpus_and_junk():
    out = hw.parse_nvidia_smi("RTX A, 24564, 1.0\r\nRTX B, 8192, 1.0\n\ngarbage line\n")
    assert [g["name"] for g in out] == ["RTX A", "RTX B"] and out[1]["vram_gb"] == 8.0


class P:
    def __init__(self, name, cmdline):
        self.info = {"name": name, "cmdline": cmdline}


def test_busy_apps_matches_script_label():
    procs = [P("python.exe", ["python", "D:\\ai\\train_bpt.py", "--x"]), P("chrome.exe", [])]
    assert hw.busy_apps_running(["python.exe (train_bpt.py)"], procs) == \
        ["python.exe (train_bpt.py)"]
    assert hw.busy_apps_running(["python.exe (train_bpt.py)"],
                                [P("python.exe", ["python", "other.py"])]) == []


def test_busy_apps_plain_exe_label():
    assert hw.busy_apps_running(["Game.exe"], [P("game.exe", None)]) == ["Game.exe"]
    assert hw.busy_apps_running([], [P("game.exe", None)]) == []


def test_hardware_shape():
    h = hw.hardware()
    assert set(h) >= {"cpu", "cores", "threads", "ram_gb", "gpus"}
    assert h["threads"] >= h["cores"] >= 1 and h["ram_gb"] > 1
    assert isinstance(h["gpus"], list)
