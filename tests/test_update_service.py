import pytest
import os
import json
import datetime

from opening_fenix.core.services.update_service import (
    parse_version, is_newer_version, should_check_for_updates,
    is_version_ignored, set_snooze_period, get_config_dict, save_config_dict
)

def test_parse_version():
    assert parse_version("v1.0.0") == (1, 0, 0)
    assert parse_version("2.3.1") == (2, 3, 1)
    assert parse_version("v2.2.0-beta") == (2, 2, 0)
    assert parse_version("") == (0, 0, 0)
    assert parse_version(None) == (0, 0, 0)

def test_is_newer_version():
    assert is_newer_version("v1.1.0", "1.0.0") is True
    assert is_newer_version("v2.0.0", "1.9.9") is True
    assert is_newer_version("1.0.1", "1.0.0") is True
    assert is_newer_version("1.0.0", "1.0.0") is False
    assert is_newer_version("v0.9.0", "1.0.0") is False

def test_snooze_and_ignore_logic(tmp_path, monkeypatch):
    # Mock user_dir to tmp_path
    monkeypatch.setattr("opening_fenix.core.services.update_service.get_user_dir", lambda: str(tmp_path))

    # Initial state
    assert should_check_for_updates(manual=False) is True
    assert is_version_ignored("v1.5.0") is False

    # Test ignore
    set_snooze_period("ignore", "v1.5.0")
    assert is_version_ignored("v1.5.0") is True
    assert is_version_ignored("1.5.0") is True
    assert is_version_ignored("v1.6.0") is False

    # Test snooze 1 week
    set_snooze_period("1_week", "v1.6.0")
    assert should_check_for_updates(manual=False) is False
    assert should_check_for_updates(manual=True) is True

    # Test reset next start
    set_snooze_period("next_start", "v1.6.0")
    assert should_check_for_updates(manual=False) is True

    # Test auto check disabled
    cfg = get_config_dict()
    cfg["auto_check_updates"] = False
    save_config_dict(cfg)
    assert should_check_for_updates(manual=False) is False
    assert should_check_for_updates(manual=True) is True

def test_config_preservation_on_update(tmp_path, monkeypatch):
    monkeypatch.setattr("opening_fenix.core.services.update_service.get_user_dir", lambda: str(tmp_path))
    
    initial_cfg = {
        "engine_path": "C:\\old\\path.exe",
        "lichess_token": "my_saved_token",
        "ui_language": "de",
        "master_volume": 45,
        "engine_threads": "8"
    }
    save_config_dict(initial_cfg)
    
    # Simulate reading existing config during update check
    cfg = get_config_dict()
    assert cfg.get("lichess_token") == "my_saved_token"
    assert cfg.get("ui_language") == "de"
    assert cfg.get("master_volume") == 45
    
    # Update snooze / settings without destroying existing keys
    set_snooze_period("1_week", "v2.0.0")
    
    updated_cfg = get_config_dict()
    assert updated_cfg.get("lichess_token") == "my_saved_token"
    assert updated_cfg.get("ui_language") == "de"
    assert updated_cfg.get("master_volume") == 45
    assert updated_cfg.get("update_snooze_until") is not None

def test_record_update_check_emits_signal(tmp_path, monkeypatch):
    monkeypatch.setattr("opening_fenix.core.services.update_service.get_user_dir", lambda: str(tmp_path))
    from opening_fenix.core.services.update_service import record_update_check_time, update_signals

    received = []
    update_signals.check_completed.connect(lambda ts: received.append(ts))

    ts = record_update_check_time()
    assert len(received) == 1
    assert received[0] == ts
    assert get_config_dict().get("last_update_check") == ts




def test_update_worker_403_rate_limit_fallback(tmp_path, monkeypatch):
    from unittest.mock import MagicMock, patch
    import urllib.error
    from opening_fenix.core.services.update_service import UpdateCheckWorker

    monkeypatch.setattr("opening_fenix.core.services.update_service.get_user_dir", lambda: str(tmp_path))

    worker = UpdateCheckWorker(manual=True)
    results = {}

    worker.update_found.connect(lambda info: results.setdefault("found", info))
    worker.no_update_found.connect(lambda: results.setdefault("none", True))
    worker.check_error.connect(lambda err: results.setdefault("error", err))

    # Simulate: 1st call to api.github.com raises 403 HTTPError,
    # 2nd call to web url returns redirect to tag v2.0.0
    mock_web_resp = MagicMock()
    mock_web_resp.geturl.return_value = "https://github.com/Takais-Chess/Opening-Fenix/releases/tag/v2.0.0"

    def fake_safe_urlopen(req, timeout=10):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "api.github.com" in url:
            raise urllib.error.HTTPError(url, 403, "rate limit exceeded", {}, None)
        ctx = MagicMock()
        ctx.__enter__.return_value = mock_web_resp
        return ctx

    with patch("opening_fenix.core.services.update_service.safe_urlopen", side_effect=fake_safe_urlopen):
        worker.run()

    assert "found" in results
    assert results["found"]["version"] == "v2.0.0"
    assert "OpeningFenix_Setup_v2.0.0_Public.exe" in results["found"]["download_url"]
    assert "error" not in results


def _make_fake_worker_factory(created_workers):
    from PyQt6.QtCore import QObject, pyqtSignal

    class FakeUpdateWorker(QObject):
        update_found = pyqtSignal(dict)
        no_update_found = pyqtSignal()
        check_error = pyqtSignal(str)
        finished = pyqtSignal()

        def __init__(self, manual=False, parent=None):
            super().__init__(parent)
            self.manual = manual
            self.started_priorities = []
            self._running = False
            created_workers.append(self)

        def isRunning(self):
            return self._running

        def start(self, priority=None):
            self._running = True
            self.started_priorities.append(priority)

        def wait(self, _timeout=None):
            self._running = False
            return True

        def emit_update(self, release_info):
            self._running = False
            self.update_found.emit(release_info)
            self.finished.emit()

    return FakeUpdateWorker


def test_session_update_coordinator_shows_once_across_windows():
    from unittest.mock import patch
    from PyQt6.QtWidgets import QApplication, QWidget
    import opening_fenix.core.services.update_service as us

    app = QApplication.instance() or QApplication([])
    us.reset_session_update_state()
    created_workers = []
    fake_worker_cls = _make_fake_worker_factory(created_workers)
    shown_prompts = []

    trainer = QWidget()
    creator = QWidget()
    try:
        def on_trainer_update(info):
            if us.consume_session_update_prompt():
                shown_prompts.append(("trainer", info["version"]))

        def on_creator_update(info):
            if us.consume_session_update_prompt():
                shown_prompts.append(("creator", info["version"]))

        with patch.object(us, "should_check_for_updates", return_value=True), \
             patch.object(us, "UpdateCheckWorker", fake_worker_cls):
            us.start_session_update_check(trainer, on_trainer_update)
            assert len(created_workers) == 1
            assert len(created_workers[0].started_priorities) == 1

            created_workers[0].emit_update({"version": "v2.0.0", "download_url": "https://example.com/a.exe", "notes": ""})
            app.processEvents()

            assert shown_prompts == [("trainer", "v2.0.0")]
            assert us.has_session_update_prompt_been_shown() is True

            # Opening Creator later in the same session must not re-check or prompt again.
            us.start_session_update_check(creator, on_creator_update)
            app.processEvents()

            assert len(created_workers) == 1
            assert shown_prompts == [("trainer", "v2.0.0")]
    finally:
        trainer.deleteLater()
        creator.deleteLater()
        app.processEvents()
        us.reset_session_update_state()


def test_session_update_coordinator_hands_off_when_login_busy():
    from unittest.mock import patch
    from PyQt6.QtWidgets import QApplication, QWidget
    import opening_fenix.core.services.update_service as us

    app = QApplication.instance() or QApplication([])
    us.reset_session_update_state()
    created_workers = []
    fake_worker_cls = _make_fake_worker_factory(created_workers)
    login_callbacks = []
    trainer_prompts = []
    creator_prompts = []

    login_owner = QWidget()
    trainer_owner = QWidget()
    creator_owner = QWidget()
    try:
        def on_login_update(info):
            # Simulate LoginDialog being busy transitioning and intentionally NOT consuming the prompt.
            login_callbacks.append(info["version"])

        def on_trainer_update(info):
            if us.consume_session_update_prompt():
                trainer_prompts.append(info["version"])

        def on_creator_update(info):
            if us.consume_session_update_prompt():
                creator_prompts.append(info["version"])

        with patch.object(us, "should_check_for_updates", return_value=True), \
             patch.object(us, "UpdateCheckWorker", fake_worker_cls):
            us.start_session_update_check(login_owner, on_login_update)
            assert len(created_workers) == 1

            created_workers[0].emit_update({"version": "v3.1.0", "download_url": "https://example.com/b.exe", "notes": ""})
            app.processEvents()

            assert login_callbacks == ["v3.1.0"]
            assert us.has_session_update_prompt_been_shown() is False
            assert us.get_session_update_coordinator().pending_release["version"] == "v3.1.0"

            # MainWindow attaches later and receives the pending release once.
            us.start_session_update_check(trainer_owner, on_trainer_update)
            app.processEvents()
            app.processEvents()

            assert trainer_prompts == ["v3.1.0"]
            assert us.has_session_update_prompt_been_shown() is True

            # CreatorWindow attaches afterwards and receives no second prompt.
            us.start_session_update_check(creator_owner, on_creator_update)
            app.processEvents()

            assert creator_prompts == []
            assert len(created_workers) == 1
    finally:
        login_owner.deleteLater()
        trainer_owner.deleteLater()
        creator_owner.deleteLater()
        app.processEvents()
        us.reset_session_update_state()


def test_login_dialog_skips_update_popup_while_loading(mock_user_dir, monkeypatch):
    import os
    from unittest.mock import patch
    from PyQt6.QtWidgets import QApplication
    import opening_fenix.core.services.update_service as us
    from opening_fenix.gui.dialogs.login_dialog import LoginDialog

    app = QApplication.instance() or QApplication([])
    us.reset_session_update_state()
    monkeypatch.setattr("opening_fenix.gui.dialogs.login_dialog.get_user_dir", lambda: mock_user_dir)

    profile_path = os.path.join(mock_user_dir, "profiles", "TestUser.db")
    with open(profile_path, "w", encoding="utf-8") as f:
        f.write("")

    fake_dialog_calls = []

    class FakeUpdateDialog:
        def __init__(self, release_info, parent=None):
            fake_dialog_calls.append((release_info["version"], parent))

        def exec(self):
            return 0

    login = LoginDialog()
    try:
        login.show()
        app.processEvents()
        release = {"version": "v4.0.0", "download_url": "https://example.com/c.exe", "notes": "notes"}

        with patch("opening_fenix.gui.dialogs.update_dialog.UpdateDialog", FakeUpdateDialog):
            # Busy logging in -> skip without consuming session prompt
            login.login_in_progress = True
            login._on_update_found(release)
            assert fake_dialog_calls == []
            assert us.has_session_update_prompt_been_shown() is False

            # Busy launching Creator -> skip without consuming session prompt
            login.login_in_progress = False
            login.open_creator_requested = True
            login._on_update_found(release)
            assert fake_dialog_calls == []
            assert us.has_session_update_prompt_been_shown() is False

            # Idle visible LoginDialog -> shows once and marks session prompt shown
            login.open_creator_requested = False
            login._on_update_found(release)
            assert fake_dialog_calls == [("v4.0.0", login)]
            assert us.has_session_update_prompt_been_shown() is True

            # Subsequent attempt in the same session -> no second popup
            login._on_update_found(release)
            assert fake_dialog_calls == [("v4.0.0", login)]
    finally:
        login.close()
        login.deleteLater()
        app.processEvents()
        us.reset_session_update_state()


def test_cleanup_old_installers(tmp_path, monkeypatch):
    import os
    from opening_fenix.core.services.update_service import cleanup_old_installers

    filenames = [
        "OpeningFenix_Setup_v0.9.11_Public.exe",
        "OpeningFenix_Setup_v1.4.2_Public.exe",
        "OpeningFenix_Setup_v1.4.3_Public.exe",
        "OpeningFenix_Setup_v1.4.3_Private.exe",
        "OpeningFenix_Setup_1.4.0.exe",
        "OpeningFenix_Setup_v1.4.4_Public.exe",
        "unrelated.exe",
    ]
    for name in filenames:
        (tmp_path / name).write_bytes(b"installer")

    removed = cleanup_old_installers(
        temp_dir=str(tmp_path),
        current_version="1.4.3",
        keep_filename="OpeningFenix_Setup_v1.4.3_Private.exe",
    )

    assert removed == 4
    assert not (tmp_path / "OpeningFenix_Setup_v0.9.11_Public.exe").exists()
    assert not (tmp_path / "OpeningFenix_Setup_v1.4.2_Public.exe").exists()
    assert not (tmp_path / "OpeningFenix_Setup_v1.4.3_Public.exe").exists()
    assert not (tmp_path / "OpeningFenix_Setup_1.4.0.exe").exists()
    assert (tmp_path / "OpeningFenix_Setup_v1.4.3_Private.exe").exists()
    assert (tmp_path / "OpeningFenix_Setup_v1.4.4_Public.exe").exists()
    assert (tmp_path / "unrelated.exe").exists()

    # Locked / PermissionError resilience
    locked_file = tmp_path / "OpeningFenix_Setup_v1.4.1_Public.exe"
    deletable_file = tmp_path / "OpeningFenix_Setup_v1.4.2_Public.exe"
    locked_file.write_bytes(b"locked")
    deletable_file.write_bytes(b"deletable")

    real_remove = os.remove

    def _fake_remove(path):
        if os.path.basename(path) == "OpeningFenix_Setup_v1.4.1_Public.exe":
            raise PermissionError("file in use")
        return real_remove(path)

    monkeypatch.setattr(os, "remove", _fake_remove)

    removed_retry = cleanup_old_installers(
        temp_dir=str(tmp_path),
        current_version="1.4.3",
        keep_filename="OpeningFenix_Setup_v1.4.3_Private.exe",
    )
    assert removed_retry == 1
    assert locked_file.exists()
    assert not deletable_file.exists()


def test_downloader_sha256_verification_modes(tmp_path, monkeypatch):
    """Verifies SHA-256 pass, mismatch rejection + deletion, and older-release fallback when checksum is absent."""
    import hashlib
    from unittest.mock import MagicMock, patch
    from opening_fenix.core.services.update_service import DownloaderWorker, parse_sha256_sums

    payload = b"MZfake-installer-binary-content"
    good_hex = hashlib.sha256(payload).hexdigest()
    bad_hex = "0" * 64

    assert parse_sha256_sums(f"{good_hex}  OpeningFenix_Setup_v2.0.0_Public.exe\n", "OpeningFenix_Setup_v2.0.0_Public.exe") == good_hex
    assert parse_sha256_sums(f"{good_hex} *OpeningFenix_Setup_v2.0.0_Public.exe\n", "OpeningFenix_Setup_v2.0.0_Public.exe") == good_hex

    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))

    def _mock_resp(data: bytes):
        resp = MagicMock()
        resp.headers = {"Content-Length": str(len(data))}
        resp.read.side_effect = [data, b""]
        resp.__enter__.return_value = resp
        return resp

    # 1. Valid SHA-256 via checksum_url succeeds
    sums_bytes = f"{good_hex}  OpeningFenix_Setup_v2.0.0_Public.exe\n".encode("utf-8")
    def _fake_urlopen_ok(req, timeout=30):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        return _mock_resp(sums_bytes if "SHA256SUMS" in url else payload)

    w_ok = DownloaderWorker(
        "https://github.com/Takais-Chess/Opening-Fenix/releases/download/v2.0.0/OpeningFenix_Setup_v2.0.0_Public.exe",
        "OpeningFenix_Setup_v2.0.0_Public.exe",
        checksum_url="https://github.com/Takais-Chess/Opening-Fenix/releases/download/v2.0.0/SHA256SUMS.txt",
    )
    ok_paths, ok_errs = [], []
    w_ok.finished.connect(ok_paths.append)
    w_ok.error.connect(ok_errs.append)
    with patch("opening_fenix.core.services.update_service.safe_urlopen", side_effect=_fake_urlopen_ok):
        w_ok.run()
    assert len(ok_paths) == 1 and os.path.isfile(ok_paths[0]) and not ok_errs

    # 2. Mismatched SHA-256 deletes file and emits error
    w_bad = DownloaderWorker(
        "https://github.com/Takais-Chess/Opening-Fenix/releases/download/v2.0.0/OpeningFenix_Setup_v2.0.0_Public.exe",
        "OpeningFenix_Setup_v2.0.0_Bad.exe",
        expected_sha256=bad_hex,
    )
    bad_paths, bad_errs = [], []
    w_bad.finished.connect(bad_paths.append)
    w_bad.error.connect(bad_errs.append)
    with patch("opening_fenix.core.services.update_service.safe_urlopen", return_value=_mock_resp(payload)):
        w_bad.run()
    assert not bad_paths
    assert len(bad_errs) == 1 and "SHA-256" in bad_errs[0]
    assert not (tmp_path / "OpeningFenix_Setup_v2.0.0_Bad.exe").exists()

    # 3. Missing checksum_url (older release compatibility) succeeds
    w_legacy = DownloaderWorker(
        "https://github.com/Takais-Chess/Opening-Fenix/releases/download/v1.4.0/OpeningFenix_Setup_v1.4.0_Public.exe",
        "OpeningFenix_Setup_v1.4.0_Public.exe",
    )
    leg_paths, leg_errs = [], []
    w_legacy.finished.connect(leg_paths.append)
    w_legacy.error.connect(leg_errs.append)
    with patch("opening_fenix.core.services.update_service.safe_urlopen", return_value=_mock_resp(payload)):
        w_legacy.run()
    assert len(leg_paths) == 1 and not leg_errs
