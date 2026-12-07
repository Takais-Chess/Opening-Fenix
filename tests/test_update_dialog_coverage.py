import pytest
import os
import json
from unittest.mock import MagicMock, patch
from PyQt6.QtWidgets import QDialog, QMessageBox
from PyQt6.QtCore import Qt

from opening_fenix.gui.dialogs.update_dialog import UpdateDialog
from opening_fenix.core.services.update_service import DownloaderWorker, get_config_dict, save_config_dict

@pytest.fixture
def sample_release_info():
    return {
        "version": "1.2.0",
        "tag_name": "v1.2.0",
        "title": "Opening Fenix v1.2.0 Release",
        "body": "## What's New\n- Faster Priority Calculation\n- New dark theme",
        "download_url": "https://github.com/Takais-Chess/Opening-Fenix/releases/download/v1.2.0/OpeningFenix_Setup.exe",
        "html_url": "https://github.com/Takais-Chess/Opening-Fenix/releases/tag/v1.2.0"
    }

def test_update_dialog_init(qtbot, sample_release_info):
    dialog = UpdateDialog(sample_release_info)
    qtbot.addWidget(dialog)
    dialog.show()
    
    assert "1.2.0" in dialog.windowTitle() or "Update" in dialog.windowTitle()
    assert "What's New" in dialog.txt_notes.toPlainText()
    assert "Faster Priority Calculation" in dialog.txt_notes.toPlainText()
    assert not dialog.btn_download.isHidden()
    assert not dialog.btn_snooze.isHidden()
    assert dialog.progress_container.isHidden()

def test_update_dialog_snooze_selection(qtbot, sample_release_info, tmp_path, monkeypatch):
    monkeypatch.setattr("opening_fenix.core.services.update_service.get_user_dir", lambda: str(tmp_path))
    
    dialog = UpdateDialog(sample_release_info)
    qtbot.addWidget(dialog)
    
    # Test snooze 1 week
    dialog.apply_snooze("1_week")
    cfg = get_config_dict()
    assert cfg.get("update_snooze_until") is not None

    # Test ignore version
    dialog.apply_snooze("ignore")
    cfg = get_config_dict()
    assert "1.2.0" in cfg.get("ignored_versions", []) or "v1.2.0" in cfg.get("ignored_versions", [])

def test_update_dialog_download_progress_and_finish(qtbot, sample_release_info):
    dialog = UpdateDialog(sample_release_info)
    qtbot.addWidget(dialog)
    
    # Simulate download start
    dialog.progress_container.show()
    dialog.on_download_progress(50, 100)
    assert dialog.progress_bar.value() == 50
    
    # Simulate download finished
    dialog.on_download_finished("C:/fake/path/setup.exe")
    assert dialog.downloaded_installer_path == "C:/fake/path/setup.exe"
    assert "installieren" in dialog.btn_download.text().lower()

def test_update_dialog_download_error(qtbot, sample_release_info, monkeypatch):
    dialog = UpdateDialog(sample_release_info)
    qtbot.addWidget(dialog)
    
    dialog.on_download_error("Connection timed out")
    assert dialog.btn_download.isEnabled()
    assert "Browser" in dialog.btn_download.text()

def test_downloader_worker_run(tmp_path, monkeypatch):
    worker = DownloaderWorker("https://github.com/OpeningFenix/Opening-Fenix/releases/download/v1.0.0/fake.exe", "test_setup.exe")
    
    # Mock urllib context manager response
    mock_resp = MagicMock()
    mock_resp.headers = {'Content-Length': '100'}
    mock_resp.read.side_effect = [b"X" * 50, b"Y" * 50, b""]
    
    progress_updates = []
    worker.progress.connect(lambda cur, tot: progress_updates.append((cur, tot)))
    
    with patch("opening_fenix.core.services.update_service.safe_urlopen") as mock_urlopen:
        mock_urlopen.return_value.__enter__.return_value = mock_resp
        worker.run()
        
    assert len(progress_updates) > 0
    assert progress_updates[-1] == (100, 100)

def test_update_dialog_translations_and_no_double_arrows(qtbot, sample_release_info):
    from opening_fenix.core.translation import translator

    # Test German
    translator.load_language("de")
    dialog_de = UpdateDialog(sample_release_info)
    qtbot.addWidget(dialog_de)
    assert "▼" not in dialog_de.btn_snooze.text()
    assert "Später erinnern" in dialog_de.btn_snooze.text()
    assert "Jetzt herunterladen" in dialog_de.btn_download.text()

    # Test English
    translator.load_language("en")
    dialog_en = UpdateDialog(sample_release_info)
    qtbot.addWidget(dialog_en)
    assert "▼" not in dialog_en.btn_snooze.text()
    assert "Remind Later" in dialog_en.btn_snooze.text()
    assert "Download && Install Now" in dialog_en.btn_download.text()
    assert any("What's New" in w.text() for w in dialog_en.findChildren(object) if hasattr(w, "text"))

    # Reset to default
    translator.load_language("de")


def test_launch_installer_closes_nested_modal_login_dialog(qtbot, sample_release_info, tmp_path):
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QApplication
    from opening_fenix.core.utils import (
        get_pending_update_installer,
        is_app_exit_requested,
        request_app_exit,
        request_app_restart,
        request_app_update_install,
    )

    dummy_installer = tmp_path / "OpeningFenix_Setup_v1.2.0_Public.exe"
    dummy_installer.write_bytes(b"stub")

    parent_dlg = QDialog()
    child_results = []
    btn_enabled_states = []
    timed_out = [False]

    def _on_timeout():
        timed_out[0] = True
        for w in list(QApplication.topLevelWidgets()):
            if isinstance(w, QDialog):
                w.reject()

    watchdog = QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(_on_timeout)
    watchdog.start(2000)

    def _open_update_dialog():
        dlg = UpdateDialog(sample_release_info, parent_dlg)
        dlg.downloaded_installer_path = str(dummy_installer)

        def _trigger_install():
            dlg.launch_installer_and_exit()
            dlg.launch_installer_and_exit()
            btn_enabled_states.append(dlg.btn_download.isEnabled())

        QTimer.singleShot(30, _trigger_install)
        child_results.append(dlg.exec())

    try:
        request_app_update_install(None)
        request_app_exit(False)
        request_app_restart(False)

        QTimer.singleShot(30, _open_update_dialog)
        parent_result = parent_dlg.exec()
        watchdog.stop()

        assert not timed_out[0], "Nested modal dialogs failed to close on launch_installer_and_exit()"
        assert len(child_results) == 1
        assert parent_result == QDialog.DialogCode.Rejected
        assert get_pending_update_installer() == str(dummy_installer)
        assert is_app_exit_requested() is True
        assert btn_enabled_states == [False]
    finally:
        watchdog.stop()
        parent_dlg.close()
        parent_dlg.deleteLater()
        request_app_update_install(None)
        request_app_exit(False)
        request_app_restart(False)

