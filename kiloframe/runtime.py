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
                 wait_for_pid: int | None = None, ui_port: int | None = None,
                 lan_port: int | None = None, lan_host: str | None = None,
                 start_worker: bool = True):
        self.role = role or config.load()["role"]
        self.visible = not hidden
        self.wait_for_pid = wait_for_pid
        self.ui_port = config.UI_PORT if ui_port is None else ui_port
        self.lan_port = config.LAN_PORT if lan_port is None else lan_port
        self.lan_host = lan_host or config.LAN_HOST
        self.start_worker = start_worker
        self.done = threading.Event()
        self.window = None
        self.tray = None
        self.queue = None
        self.service = None
        self.agent = None
        self.ui = None
        self.manager_error: str | None = None
        self.updater = None
        self._client = None
        self._client_key = None
        self._stoppers: list = []

    @property
    def is_manager(self) -> bool:
        return self.role in ("manager", "both")

    @property
    def is_worker(self) -> bool:
        return self.role in ("worker", "both")

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        log.info("role: %s", self.role)
        from . import updater
        threading.Thread(target=updater.cleanup_old, args=(self.wait_for_pid,),
                         name="kf-cleanup", daemon=True).start()
        s = config.load()
        if self.is_manager:
            self._start_manager(s)
            # the Manager updates itself from GitHub; workers follow the Manager
            self.updater = updater.Updater(updater.github_source(), on_restart=self.quit_soon,
                                           window_visible=lambda: self.visible, loop=True)
            self._stoppers.append(self.updater.stop)
        if self.is_worker and self.start_worker:
            self._start_worker()
        from .ui_server import UIServer
        self.ui = UIServer(self, port=self.ui_port)
        self.ui.start()
        self._stoppers.append(self.ui.stop)

    def _start_manager(self, s: dict) -> None:
        from .manager import match
        from .manager.api import ManagerService
        from .manager.queue import Queue
        self.queue = Queue(config.DB_PATH, eligible=match.eligible, on_fail=match.on_fail)
        svc = ManagerService(self.queue, port=self.lan_port, host=self.lan_host,
                             data_dir=config.DATA_DIR, roots=s["shared_roots"],
                             drive_letters=s["drive_letters"], name=s["pc_name"])
        try:
            svc.start()
            self.service = svc
            self._stoppers.append(svc.stop)
        except OSError as e:
            self.manager_error = f"Could not listen on port {self.lan_port}: {e.strerror or e}"
            log.warning(self.manager_error)

    def _start_worker(self) -> None:
        from .worker.agent import WorkerAgent
        if self.role == "both" and self.service and not config.load().get("worker_id"):
            self.pair_with_self()
        self.agent = WorkerAgent(self.client, config.load, on_restart=self.quit_soon)
        self.agent.start()
        self._stoppers.append(self.agent.stop)

    def pair_with_self(self) -> None:
        """Manager + Worker on one PC: the local worker pairs with its own Manager."""
        from .worker import client
        try:
            p = client.pair("127.0.0.1", self.service.port, self.service.pairing.new_code(),
                            config.load()["pc_name"])
            client.save_pairing("127.0.0.1", self.service.port, p)
        except Exception:  # noqa: BLE001
            log.exception("pairing with this PC's own Manager failed")

    def client(self):
        """The ManagerClient for the current pairing (rebuilt when the pairing changes)."""
        from .worker.client import ManagerClient
        s = config.load()
        key = (s.get("manager_host"), s.get("manager_port"), s.get("worker_id"),
               s.get("worker_secret_enc"))
        if key != self._client_key:
            self._client_key = key
            try:
                self._client = ManagerClient.from_settings()
            except Exception:  # noqa: BLE001  (secret from another Windows account)
                log.exception("can't read the pairing")
                self._client = None
        return self._client

    def settings_changed(self, s: dict) -> None:
        if self.service:
            self.service.roots = list(s["shared_roots"])
            self.service.drive_letters = dict(s["drive_letters"])
            self.service.name = s["pc_name"]

    def quit_soon(self) -> None:
        """For the updater: quit from another thread (shutdown joins worker threads)."""
        threading.Thread(target=self.shutdown, name="kf-quit", daemon=True).start()

    def update_all(self) -> int:
        """Manager: look for a newer release now, and tell every PC to follow."""
        n = self.service.request_update_all() if self.service else 0
        if self.updater:
            self.updater.poke()
        if self.agent and not self.service:
            self.agent.request_update()  # with a Manager here, its flag tells this worker
        return n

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
        if self.updater:
            self.updater.poke()
        elif self.agent:
            self.agent.request_update()
