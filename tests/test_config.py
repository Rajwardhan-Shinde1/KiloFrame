from kiloframe import config

def test_new_install_has_no_one_elses_setup():
    """Public builds start empty: shared drives come from Settings or from pairing."""
    d = config.DEFAULTS
    assert d["shared_roots"] == [] and d["drive_letters"] == {} and d["gpu_busy_apps"] == []


def test_save_ignores_unknown_keys():
    config.save({"nope": 1, "pc_name": "Render-1"})
    s = config.load()
    assert "nope" not in s and s["pc_name"] == "Render-1"


def test_ports():
    assert config.UI_PORT == 8789 and config.LAN_PORT == 8790


def test_data_dir_is_isolated_in_tests():
    assert "kiloframe-test-" in str(config.DATA_DIR)
