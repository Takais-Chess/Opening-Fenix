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
