"""Kiloframe entry point: Manager and/or Worker, local UI, tray icon and native window."""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys
import threading

from . import __version__, autostart, config

URL = f"http://{config.HOST}:{config.UI_PORT}/"
TITLE = "Kiloframe – by Zenith Avgcxr LLP"


def setup_logging():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(config.LOG_PATH, maxBytes=1_000_000,
                                             backupCount=2, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[h])


def single_instance() -> object | None:
    import win32api
    import win32event
    import winerror
    m = win32event.CreateMutex(None, False, f"Local\\Kiloframe_single_instance_{config.UI_PORT}")
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        return None
    return m


def windows_dark_mode() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion"
                            r"\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def start_tray(show, on_quit, toggle_pause=None, is_paused=None, check_updates=None):
    import pystray
    from PIL import Image

    img = Image.open(config.resource_dir() / "static" / "logo.png")

    def toggle_autostart(icon, item):
        autostart.uninstall() if autostart.is_installed() else autostart.install()

    menu = pystray.Menu(
        pystray.MenuItem("Open Kiloframe", lambda icon, item: show(), default=True),
        pystray.MenuItem("Pause rendering on this PC",
                         lambda icon, item: toggle_pause and toggle_pause(),
                         checked=lambda item: bool(is_paused and is_paused()),
                         visible=toggle_pause is not None),
        pystray.MenuItem("Start at login", toggle_autostart,
                         checked=lambda item: autostart.is_installed()),
        pystray.MenuItem("Check for updates", lambda icon, item: check_updates and check_updates(),
                         visible=check_updates is not None),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit", lambda icon, item: on_quit()),
    )
    icon = pystray.Icon("Kiloframe", img, TITLE, menu)
    icon.run_detached()
    return icon


def ask_running_instance_to_show():
    import urllib.request
    try:
        req = urllib.request.Request(URL + "api/show", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=3).read()
    except Exception:  # noqa: BLE001
        pass


def parse_args(argv=None):
    ap = argparse.ArgumentParser(prog="Kiloframe", description="LAN render farm")
    ap.add_argument("--install-autostart", action="store_true")
    ap.add_argument("--uninstall-autostart", action="store_true")
    ap.add_argument("--hidden", action="store_true", help="start in the tray (used at login)")
    ap.add_argument("--headless", action="store_true", help="no window or tray (testing)")
    ap.add_argument("--role", choices=["manager", "worker", "both"], help="override the setting")
    ap.add_argument("--wait-for-pid", type=int, help=argparse.SUPPRESS)  # used by updates
    ap.add_argument("--version", action="version", version=__version__)
    return ap.parse_args(argv)


def main(argv=None) -> int:
    a = parse_args(argv)
    if a.install_autostart:
        print("Autostart installed:", autostart.install())
        return 0
    if a.uninstall_autostart:
        print("Autostart removed" if autostart.uninstall() else "Autostart was not installed")
        return 0
    setup_logging()
    log = logging.getLogger("kiloframe")
    mutex = single_instance()
    if mutex is None:
        ask_running_instance_to_show()
        return 0
    from .runtime import Runtime  # roles, servers, updater (wired in runtime.py)
    rt = Runtime(role=a.role, hidden=a.hidden or a.headless, wait_for_pid=a.wait_for_pid)
    log.info("Kiloframe %s starting (data: %s)", __version__, config.DATA_DIR)
    rt.start()
    try:
        if a.headless:
            rt.done.wait()
            return 0
        import webview
        win = webview.create_window(TITLE, URL, width=1320, height=880, min_size=(960, 620),
                                    hidden=a.hidden, text_select=True,
                                    background_color="#0b0b0d" if windows_dark_mode() else "#f4f5f7")
        rt.attach_window(win)

        def on_closing():
            if rt.done.is_set():
                return True
            rt.hide_window()  # close button sends it to the tray; Quit is in the tray menu
            return False

        win.events.closing += on_closing
        rt.tray = start_tray(rt.show_window, rt.shutdown,
                             toggle_pause=rt.toggle_pause, is_paused=rt.is_paused,
                             check_updates=rt.check_updates)
        webview.start(private_mode=False, storage_path=str(config.DATA_DIR / "webview"))
    except KeyboardInterrupt:
        pass
    finally:
        rt.shutdown()
    del mutex
    return 0


if __name__ == "__main__":
    threading.current_thread().name = "main"
    sys.exit(main())
