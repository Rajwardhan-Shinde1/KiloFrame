"""Everything a running Kiloframe owns: Manager, Worker, local UI, updater, window state.

app.py builds one Runtime and hands it the window and tray; tests use it headless.
"""
from __future__ import annotations

import logging
import threading

from . import config

log = logging.getLogger("kiloframe.runtime")


class Runtime:
    def __init__(self, role: str | None = None, hidden: bool = False,
                 wait_for_pid: int | None = None):
        self.role = role or config.load()["role"]
        self.visible = not hidden
        self.wait_for_pid = wait_for_pid
        self.done = threading.Event()
        self.window = None
        self.tray = None
        self._stoppers: list = []

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        log.info("role: %s", self.role)

    def shutdown(self) -> None:
        if self.done.is_set():
            return
        self.done.set()
        for stop in reversed(self._stoppers):
            try:
                stop()
            except Exception:  # noqa: BLE001
                log.exception("stopping %s failed", stop)
        if self.tray is not None:
            self.tray.stop()
        if self.window is not None:
            self.window.destroy()

    # ------------------------------------------------------------------ window
    def attach_window(self, win) -> None:
        self.window = win

    def show_window(self) -> None:
        if self.window is not None:
            self.window.show()
            self.window.restore()
            self.visible = True

    def hide_window(self) -> None:
        if self.window is not None:
            self.window.hide()
            self.visible = False

    # ------------------------------------------------------------------ tray actions
    def toggle_pause(self) -> None:
        config.save({"render_enabled": not config.load()["render_enabled"]})

    def is_paused(self) -> bool:
        return not config.load()["render_enabled"]

    def check_updates(self) -> None:
        pass  # wired to the updater in Task 12
