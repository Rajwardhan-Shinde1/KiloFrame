from kiloframe import app
from kiloframe.runtime import Runtime


def test_runtime_starts_and_stops_headless():
    rt = Runtime(role="both", hidden=True)
    rt.start()
    assert not rt.done.is_set()
    rt.shutdown()
    assert rt.done.is_set()
    rt.shutdown()  # twice is harmless


def test_cli_parses_role_and_hidden():
    a = app.parse_args(["--hidden", "--role", "worker"])
    assert a.hidden and a.role == "worker"
