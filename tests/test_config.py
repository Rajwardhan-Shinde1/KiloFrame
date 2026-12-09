from kiloframe import config

ROOTS = [r"\\192.168.1.240\e", r"\\192.168.1.240\f"]


def test_defaults_have_shared_roots():
    assert config.load()["shared_roots"] == ROOTS
    assert config.load()["drive_letters"] == {ROOTS[0]: "Z:", ROOTS[1]: "S:"}


def test_save_ignores_unknown_keys():
    config.save({"nope": 1, "pc_name": "Render-1"})
    s = config.load()
    assert "nope" not in s and s["pc_name"] == "Render-1"


def test_ports():
    assert config.UI_PORT == 8789 and config.LAN_PORT == 8790


def test_data_dir_is_isolated_in_tests():
    assert "kiloframe-test-" in str(config.DATA_DIR)
