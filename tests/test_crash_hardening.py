import gc
import sys
import threading
from unittest.mock import patch

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QThread
from PyQt6.QtWidgets import QApplication, QDialog, QMainWindow

from opening_fenix.core.threads import AutoBackupThread
import opening_fenix.gui.dialogs.unified_settings_dialog as usd_mod
from opening_fenix.gui.dialogs.unified_settings_dialog import UnifiedSettingsDialog
from opening_fenix.gui.main_window import MainWindow


class _BlockingWorker(QThread):
    def __init__(self, parent=None, short_wait_ms=None):
        super().__init__(parent)
        self.started_evt = threading.Event()
        self.release_evt = threading.Event()
        self._short_wait_ms = short_wait_ms

    def run(self):
        self.started_evt.set()
        self.release_evt.wait(5.0)

    def wait(self, msecs=0):
        if self._short_wait_ms is not None:
            return super().wait(self._short_wait_ms)
        return super().wait(msecs)


def test_main_window_close_detaches_slow_backup_worker():
    app = QApplication.instance() or QApplication([])

    class _DummyMainWindow(MainWindow):
        def __init__(self):
            QMainWindow.__init__(self)
            self._repo_preload_gen = 0
            self._challenge_preload_gen = 0
            self.creator_window = None
            self._bg_cloud_sync_worker = None
            self.update_checker = None
            self._challenge_preload_thread = None
            self._preload_lock = threading.Lock()
            self.training_manager = None
            self.repertoire_manager = None
            self.backup_worker = None

        def _cancel_auto_continue(self):
            pass

        def _flush_pending_stats(self):
            pass

        def _flush_db_commits(self):
            pass

    win = _DummyMainWindow()
    worker = _BlockingWorker(parent=win, short_wait_ms=20)
    win.backup_worker = worker
    worker.start()
    assert worker.started_evt.wait(2.0)
    assert worker.parent() is win

    try:
        win.close()
        assert worker.isInterruptionRequested() is True
        assert worker.parent() is None
        assert worker in MainWindow._detached_threads

        # Deleting the closed parent window must not trigger QThread destruction crash.
        win.deleteLater()
        del win
        app.processEvents()
        gc.collect()
    finally:
        worker.release_evt.set()
        if not QThread.wait(worker, 2000):
            raise RuntimeError("Worker did not stop in time")
        for _ in range(3):
            app.processEvents()

    assert worker not in MainWindow._detached_threads


def test_unified_settings_stop_all_workers_detaches_parent():
    app = QApplication.instance() or QApplication([])
    dlg = QDialog()
    worker = _BlockingWorker(parent=dlg, short_wait_ms=20)
    dlg.stats_worker = worker
    dlg.loading_timer = None

    worker.start()
    assert worker.started_evt.wait(2.0)
    assert worker.parent() is dlg

    try:
        UnifiedSettingsDialog.stop_all_workers(dlg)
        assert worker.isInterruptionRequested() is True
        assert worker.parent() is None
        assert worker in usd_mod._detached_threads_keepalive

        dlg.deleteLater()
        del dlg
        app.processEvents()
        gc.collect()
    finally:
        worker.release_evt.set()
        assert QThread.wait(worker, 2000)
        for _ in range(3):
            app.processEvents()

    assert worker not in usd_mod._detached_threads_keepalive


def test_auto_backup_thread_stops_on_interruption():
    worker = AutoBackupThread()
    backed_up = []

    def fake_backup(repo_name, trigger_type="auto"):
        backed_up.append((repo_name, trigger_type))
        if repo_name == "RepoA":
            worker.requestInterruption()

    with patch("opening_fenix.core.services.maintenance_service.list_all_repertoires", return_value=[
        {"name": "RepoA"},
        {"name": "RepoB"},
        {"name": "RepoC"},
    ]), patch("opening_fenix.core.services.backup_service.create_repertoire_backup", side_effect=fake_backup), \
         patch("opening_fenix.core.services.cloud_sync_service.CloudSyncService.is_enabled", return_value=False):
        worker.start()
        assert worker.wait(3000)

    assert backed_up == [("RepoA", "auto")]


def test_native_close_filter_never_raises_on_invalid_input_or_deleted_dialog():
    if sys.platform != "win32":
        pytest.skip("Windows-only native event filter")

    from opening_fenix.gui.native_close_filter import ModalTaskbarCloseFilter

    app = QApplication.instance() or QApplication([])
    dlg = QDialog()
    flt = ModalTaskbarCloseFilter(dlg)

    assert flt.nativeEventFilter("windows_generic_MSG", "not-an-int") == (False, 0)
    assert flt.nativeEventFilter(None, None) == (False, 0)

    sip.delete(dlg)
    assert flt.nativeEventFilter("windows_generic_MSG", 12345) == (False, 0)


def test_native_close_filter_handles_endsession_and_modal_blocked_wm_close():
    if sys.platform != "win32":
        pytest.skip("Windows-only native event filter")

    app = QApplication.instance() or QApplication([])
    if app.platformName() != "windows":
        pytest.skip(f"Requires Windows QPA platform, got {app.platformName()}")

    import ctypes
    from PyQt6.QtCore import QEventLoop, QTimer
    from opening_fenix.core.utils import (
        is_app_exit_requested,
        request_app_exit,
        request_app_restart,
        request_app_update_install,
    )
    from opening_fenix.gui.native_close_filter import (
        install_taskbar_close_filter,
        uninstall_taskbar_close_filter,
    )

    WM_CLOSE = 0x0010
    WM_ENDSESSION = 0x0016
    ENDSESSION_CLOSEAPP = 0x00000001
    user32 = ctypes.windll.user32

    def _reset_flags():
        request_app_update_install(None)
        request_app_exit(False)
        request_app_restart(False)

    def _drain_pending_timers(ms=30):
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def _run_with_watchdog(fn):
        timed_out = [False]

        def _timeout():
            timed_out[0] = True
            for w in list(QApplication.topLevelWidgets()):
                if isinstance(w, QDialog):
                    w.reject()

        watchdog = QTimer()
        watchdog.setSingleShot(True)
        watchdog.timeout.connect(_timeout)
        watchdog.start(2500)
        try:
            fn()
        finally:
            watchdog.stop()
        assert not timed_out[0], "Dialog failed to close before watchdog expired"

    try:
        # (a) WM_ENDSESSION closes a standalone QDialog.exec() loop cleanly
        _reset_flags()
        dlg_a = QDialog()
        flt_a = install_taskbar_close_filter(dlg_a)
        try:
            def _send_endsession():
                hwnd = int(dlg_a.winId())
                user32.SendMessageW(hwnd, WM_ENDSESSION, 1, ENDSESSION_CLOSEAPP)

            QTimer.singleShot(50, _send_endsession)
            _run_with_watchdog(dlg_a.exec)
            assert is_app_exit_requested() is True
        finally:
            uninstall_taskbar_close_filter(flt_a)
            dlg_a.close()
            dlg_a.deleteLater()
            _drain_pending_timers()

        # (b) WM_CLOSE sent to parent while child modal QDialog is open closes BOTH dialogs
        _reset_flags()
        parent_b = QDialog()
        flt_parent_b = install_taskbar_close_filter(parent_b)
        child_b = QDialog(parent_b)
        flt_child_b = install_taskbar_close_filter(child_b)
        child_b_results = []
        try:
            def _open_child_b():
                def _send_parent_close():
                    user32.PostMessageW(int(parent_b.winId()), WM_CLOSE, 0, 0)

                QTimer.singleShot(50, _send_parent_close)
                child_b_results.append(child_b.exec())

            QTimer.singleShot(50, _open_child_b)
            _run_with_watchdog(parent_b.exec)
            assert len(child_b_results) == 1
            assert is_app_exit_requested() is True
        finally:
            uninstall_taskbar_close_filter(flt_child_b)
            uninstall_taskbar_close_filter(flt_parent_b)
            child_b.close()
            parent_b.close()
            child_b.deleteLater()
            parent_b.deleteLater()
            _drain_pending_timers()

        # (c) WM_CLOSE sent directly to active child QDialog only closes child, keeping parent open
        _reset_flags()
        parent_c = QDialog()
        flt_parent_c = install_taskbar_close_filter(parent_c)
        child_c = QDialog(parent_c)
        flt_child_c = install_taskbar_close_filter(child_c)
        parent_remained_open = []
        try:
            def _open_child_c():
                def _send_child_close():
                    user32.PostMessageW(int(child_c.winId()), WM_CLOSE, 0, 0)

                QTimer.singleShot(50, _send_child_close)
                child_c.exec()

                def _check_parent():
                    parent_remained_open.append(parent_c.isVisible() and not is_app_exit_requested())
                    parent_c.reject()

                QTimer.singleShot(150, _check_parent)

            QTimer.singleShot(50, _open_child_c)
            _run_with_watchdog(parent_c.exec)
            assert parent_remained_open == [True]
        finally:
            uninstall_taskbar_close_filter(flt_child_c)
            uninstall_taskbar_close_filter(flt_parent_c)
            child_c.close()
            parent_c.close()
            child_c.deleteLater()
            parent_c.deleteLater()
            app.processEvents()
    finally:
        _reset_flags()
