import io
import json
import os
import urllib.error
import zipfile
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication, QWidget

from opening_fenix.core.services import stockfish_update_service as sf_us
from opening_fenix.core.services.engine_downloader_service import StockfishDownloaderWorker
from opening_fenix.core.services.update_service import get_config_dict, save_config_dict
from opening_fenix.core.translation import translator
from opening_fenix.gui.dialogs.stockfish_update_dialog import StockfishUpdateDialog


def test_parse_and_compare_stockfish_version():
    assert sf_us.parse_stockfish_version("sf_19") == (19, 0, 0)
    assert sf_us.parse_stockfish_version("sf_17.1") == (17, 1, 0)
    assert sf_us.parse_stockfish_version("Stockfish 18") == (18, 0, 0)
    assert sf_us.parse_stockfish_version("19") == (19, 0, 0)
    assert sf_us.parse_stockfish_version("stockfish-dev-20261208-feb944e2") is None
    assert sf_us.parse_stockfish_version("Stockfish dev-20261208-feb944e2") is None
    assert sf_us.parse_stockfish_version("CorChess 4.5") is None
    assert sf_us.parse_stockfish_version("") is None
    assert sf_us.parse_stockfish_version(None) is None

    assert sf_us.is_newer_stockfish_version("sf_19", "18") is True
    assert sf_us.is_newer_stockfish_version("sf_17.1", "17") is True
    assert sf_us.is_newer_stockfish_version("sf_19", "19") is False
    assert sf_us.is_newer_stockfish_version("sf_18", "19") is False
    assert sf_us.is_newer_stockfish_version("stockfish-dev-20261208-feb944e2", "18") is False

    assert sf_us.format_stockfish_version("sf_19") == "Stockfish 19"
    assert sf_us.format_stockfish_version("sf_17.1") == "Stockfish 17.1"
    assert sf_us.format_stockfish_version("18") == "Stockfish 18"


def test_detect_local_stockfish_variants(tmp_path):
    sf_us.invalidate_stockfish_detection_cache()

    assert sf_us.detect_local_stockfish(None) is None
    assert sf_us.detect_local_stockfish(str(tmp_path / "missing.exe")) is None

    exe = tmp_path / "engine.exe"
    exe.write_bytes(b"MZmock")

    def _run_with_stdout(stdout_text):
        mock_proc = MagicMock()
        mock_proc.stdout = stdout_text
        return patch("opening_fenix.core.services.stockfish_update_service.subprocess.run", return_value=mock_proc)

    # Official Stockfish 18
    sf_us.invalidate_stockfish_detection_cache()
    with _run_with_stdout("id name Stockfish 18\nid author the Stockfish developers (see AUTHORS file)\nuciok\n"):
        info = sf_us.detect_local_stockfish(str(exe))
    assert info is not None
    assert info["is_stockfish"] is True
    assert info["id_name"] == "Stockfish 18"
    assert info["version_str"] == "18"
    assert info["version_tuple"] == (18, 0, 0)

    # Point release Stockfish 17.1
    sf_us.invalidate_stockfish_detection_cache()
    with _run_with_stdout("id name Stockfish 17.1\nid author the Stockfish developers\nuciok\n"):
        info = sf_us.detect_local_stockfish(str(exe))
    assert info is not None
    assert info["version_tuple"] == (17, 1, 0)

    # Stockfish dev build -> rejected
    sf_us.invalidate_stockfish_detection_cache()
    with _run_with_stdout("id name Stockfish dev-20261208-feb944e2\nid author the Stockfish developers\nuciok\n"):
        assert sf_us.detect_local_stockfish(str(exe)) is None

    # Custom / third-party engines -> rejected
    for custom_out in (
        "id name Lc0 v0.31.2\nid author The LCZero Authors\nuciok\n",
        "id name Dragon 3.3 by Komodo Chess 64-bit\nid author Komodo\nuciok\n",
        "id name CorChess 4.5\nid author Ivan Ivec\nuciok\n",
    ):
        sf_us.invalidate_stockfish_detection_cache()
        with _run_with_stdout(custom_out):
            assert sf_us.detect_local_stockfish(str(exe)) is None


def test_detect_local_stockfish_stat_cache(tmp_path):
    sf_us.invalidate_stockfish_detection_cache()
    exe = tmp_path / "sf18.exe"
    exe.write_bytes(b"MZmock")

    mock_proc = MagicMock()
    mock_proc.stdout = "id name Stockfish 18\nid author the Stockfish developers\nuciok\n"

    with patch("opening_fenix.core.services.stockfish_update_service.subprocess.run", return_value=mock_proc) as mock_run:
        res1 = sf_us.detect_local_stockfish(str(exe))
        res2 = sf_us.detect_local_stockfish(str(exe))
        assert res1 == res2
        assert mock_run.call_count == 1

        sf_us.invalidate_stockfish_detection_cache()
        sf_us.detect_local_stockfish(str(exe))
        assert mock_run.call_count == 2


def test_should_check_and_snooze_never_logic(tmp_path, monkeypatch):
    monkeypatch.setattr("opening_fenix.core.services.update_service.get_user_dir", lambda: str(tmp_path))

    # No engine configured -> False even if manual=True
    save_config_dict({"engine_path": ""})
    assert sf_us.should_check_stockfish_updates(manual=False) is False
    assert sf_us.should_check_stockfish_updates(manual=True) is False

    # Valid engine configured -> True even on Microsoft Store builds
    exe = tmp_path / "stockfish.exe"
    exe.write_bytes(b"MZmock")
    save_config_dict({"engine_path": str(exe)})
    with patch("opening_fenix.core.utils.is_store_version", return_value=True):
        assert sf_us.should_check_stockfish_updates(manual=False) is True

    # Snooze 1 week
    sf_us.set_stockfish_snooze_period("1_week", "sf_19")
    assert sf_us.should_check_stockfish_updates(manual=False) is False
    assert sf_us.should_check_stockfish_updates(manual=True) is True

    # Next start resets snooze
    sf_us.set_stockfish_snooze_period("next_start", "sf_19")
    assert sf_us.should_check_stockfish_updates(manual=False) is True

    # Ignore version
    sf_us.set_stockfish_snooze_period("ignore", "sf_19")
    assert sf_us.is_stockfish_version_ignored("sf_19") is True
    assert sf_us.is_stockfish_version_ignored("Stockfish 19") is True
    assert sf_us.is_stockfish_version_ignored("sf_20") is False

    # Never remind again -> permanently disables auto check, manual=True still allowed
    sf_us.set_stockfish_snooze_period("never", "sf_19")
    cfg = get_config_dict()
    assert cfg.get("stockfish_auto_check_updates") is False
    assert cfg.get("stockfish_update_snooze_until") is None
    assert sf_us.should_check_stockfish_updates(manual=False) is False
    assert sf_us.should_check_stockfish_updates(manual=True) is True

    # Re-enabling via Settings
    sf_us.set_stockfish_auto_check(True)
    assert sf_us.should_check_stockfish_updates(manual=False) is True


def test_worker_skips_network_for_non_stockfish(tmp_path, monkeypatch):
    monkeypatch.setattr("opening_fenix.core.services.update_service.get_user_dir", lambda: str(tmp_path))
    exe = tmp_path / "lc0.exe"
    exe.write_bytes(b"MZmock")
    save_config_dict({"engine_path": str(exe)})

    worker = sf_us.StockfishUpdateCheckWorker(manual=False)
    results = {}
    worker.update_found.connect(lambda d: results.setdefault("found", d))
    worker.no_update_found.connect(lambda d: results.setdefault("none", d))
    worker.check_error.connect(lambda e: results.setdefault("error", e))

    with patch("opening_fenix.core.services.stockfish_update_service.detect_local_stockfish", return_value=None), \
         patch("opening_fenix.core.services.stockfish_update_service.safe_urlopen") as mock_net:
        worker.run()

    mock_net.assert_not_called()
    assert results["none"]["reason"] == "not_stockfish"
    assert "found" not in results


def test_worker_finds_newer_stockfish_via_api_and_403_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr("opening_fenix.core.services.update_service.get_user_dir", lambda: str(tmp_path))
    exe = tmp_path / "stockfish-avx2.exe"
    exe.write_bytes(b"MZmock")
    save_config_dict({"engine_path": str(exe)})

    local_info = {
        "is_stockfish": True,
        "id_name": "Stockfish 18",
        "id_author": "the Stockfish developers",
        "version_str": "18",
        "version_tuple": (18, 0, 0),
        "engine_path": str(exe),
    }

    # 1. API 200 OK
    payload = {
        "tag_name": "sf_19",
        "name": "Stockfish 19",
        "body": "Major NNUE upgrade",
        "html_url": "https://github.com/official-stockfish/Stockfish/releases/tag/sf_19",
        "assets": [
            {
                "name": "stockfish-windows-x86-64-universal.zip",
                "browser_download_url": "https://github.com/official-stockfish/Stockfish/releases/download/sf_19/stockfish-windows-x86-64-universal.zip",
            }
        ],
    }
    mock_api_resp = MagicMock()
    mock_api_resp.status = 200
    mock_api_resp.read.return_value = json.dumps(payload).encode("utf-8")
    mock_api_ctx = MagicMock()
    mock_api_ctx.__enter__.return_value = mock_api_resp

    worker = sf_us.StockfishUpdateCheckWorker(manual=False)
    results = {}
    worker.update_found.connect(lambda d: results.setdefault("found", d))
    worker.no_update_found.connect(lambda d: results.setdefault("none", d))

    with patch("opening_fenix.core.services.stockfish_update_service.detect_local_stockfish", return_value=local_info), \
         patch("opening_fenix.core.services.stockfish_update_service.safe_urlopen", return_value=mock_api_ctx):
        worker.run()

    assert "found" in results
    assert results["found"]["tag_name"] == "sf_19"
    assert results["found"]["local_name"] == "Stockfish 18"
    assert results["found"]["remote_name"] == "Stockfish 19"
    assert results["found"]["local_engine_path"] == str(exe)

    # 2. HTTP 403 rate limit fallback to web redirect
    mock_web_resp = MagicMock()
    mock_web_resp.geturl.return_value = "https://github.com/official-stockfish/Stockfish/releases/tag/sf_19"

    def _fake_urlopen(req, timeout=10):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "api.github.com" in url:
            raise urllib.error.HTTPError(url, 403, "rate limit", {}, None)
        ctx = MagicMock()
        ctx.__enter__.return_value = mock_web_resp
        return ctx

    worker2 = sf_us.StockfishUpdateCheckWorker(manual=True)
    res2 = {}
    worker2.update_found.connect(lambda d: res2.setdefault("found", d))
    with patch("opening_fenix.core.services.stockfish_update_service.detect_local_stockfish", return_value=local_info), \
         patch("opening_fenix.core.services.stockfish_update_service.safe_urlopen", side_effect=_fake_urlopen):
        worker2.run()

    assert res2["found"]["tag_name"] == "sf_19"
    assert "sf_19" in res2["found"]["download_url"]

    # 3. Ignored version skipped on auto check, shown on manual check
    sf_us.set_stockfish_snooze_period("ignore", "sf_19")
    worker3 = sf_us.StockfishUpdateCheckWorker(manual=False)
    res3 = {}
    worker3.update_found.connect(lambda d: res3.setdefault("found", d))
    worker3.no_update_found.connect(lambda d: res3.setdefault("none", d))
    with patch("opening_fenix.core.services.stockfish_update_service.detect_local_stockfish", return_value=local_info), \
         patch("opening_fenix.core.services.stockfish_update_service.safe_urlopen", return_value=mock_api_ctx):
        worker3.run()
    assert res3["none"]["reason"] == "ignored"

    # 4. Up-to-date Stockfish
    local_19 = dict(local_info, id_name="Stockfish 19", version_str="19", version_tuple=(19, 0, 0))
    worker4 = sf_us.StockfishUpdateCheckWorker(manual=True)
    res4 = {}
    worker4.no_update_found.connect(lambda d: res4.setdefault("none", d))
    with patch("opening_fenix.core.services.stockfish_update_service.detect_local_stockfish", return_value=local_19), \
         patch("opening_fenix.core.services.stockfish_update_service.safe_urlopen", return_value=mock_api_ctx):
        worker4.run()
    assert res4["none"]["reason"] == "up_to_date"


def _make_fake_sf_worker_factory(created_workers):
    class FakeSfWorker(QObject):
        update_found = pyqtSignal(dict)
        no_update_found = pyqtSignal(dict)
        check_error = pyqtSignal(str)
        finished = pyqtSignal()

        def __init__(self, manual=False, parent=None):
            super().__init__(parent)
            self.manual = manual
            self._running = False
            created_workers.append(self)

        def isRunning(self):
            return self._running

        def start(self, priority=None):
            self._running = True

        def wait(self, _timeout=None):
            self._running = False
            return True

        def emit_update(self, release_info):
            self._running = False
            self.update_found.emit(release_info)
            self.finished.emit()

    return FakeSfWorker


def test_session_stockfish_coordinator_shows_once():
    app = QApplication.instance() or QApplication([])
    sf_us.reset_session_stockfish_update_state()
    created_workers = []
    fake_cls = _make_fake_sf_worker_factory(created_workers)
    shown = []

    w1 = QWidget()
    w2 = QWidget()
    try:
        with patch.object(sf_us, "should_check_stockfish_updates", return_value=True), \
             patch.object(sf_us, "StockfishUpdateCheckWorker", fake_cls):
            sf_us.start_session_stockfish_update_check(
                w1,
                lambda info: shown.append(("w1", info["tag_name"])) if sf_us.consume_session_stockfish_update_prompt() else None,
            )
            assert len(created_workers) == 1
            created_workers[0].emit_update({"tag_name": "sf_19"})
            app.processEvents()

            assert shown == [("w1", "sf_19")]
            assert sf_us.has_session_stockfish_update_prompt_been_shown() is True

            sf_us.start_session_stockfish_update_check(
                w2,
                lambda info: shown.append(("w2", info["tag_name"])) if sf_us.consume_session_stockfish_update_prompt() else None,
            )
            app.processEvents()
            assert len(created_workers) == 1
            assert shown == [("w1", "sf_19")]
    finally:
        w1.deleteLater()
        w2.deleteLater()
        app.processEvents()
        sf_us.reset_session_stockfish_update_state()


def _build_mock_zip_response(exe_name: str, exe_bytes: bytes):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"stockfish/{exe_name}", exe_bytes)
        zf.writestr("stockfish/Copying.txt", b"GPLv3")
    raw = buf.getvalue()
    resp = MagicMock()
    resp.status = 200
    resp.headers = {"Content-Length": str(len(raw))}
    resp.read.side_effect = [raw[:40], raw[40:], b""]
    resp.__enter__.return_value = resp
    return resp


def test_downloader_replaces_and_deletes_old_engine_different_and_same_name(tmp_path, monkeypatch, qapp):
    monkeypatch.setattr("opening_fenix.core.services.update_service.get_user_dir", lambda: str(tmp_path))
    target_dir = str(tmp_path / "engines")
    os.makedirs(target_dir, exist_ok=True)

    # Case 1: Different filename -> old binary deleted, new binary kept
    old_avx2 = tmp_path / "engines" / "stockfish-windows-x86-64-avx2.exe"
    old_avx2.write_bytes(b"MZold_sf18")
    save_config_dict({"engine_path": str(old_avx2)})

    resp1 = _build_mock_zip_response("stockfish-windows-x86-64-universal.exe", b"MZnew_sf19")
    w1 = StockfishDownloaderWorker(
        target_dir=target_dir,
        download_url="https://github.com/official-stockfish/Stockfish/releases/download/sf_19/sf19.zip",
        asset_name="sf19.zip",
        old_engine_path=str(old_avx2),
        delete_old_engine=True,
    )
    finished1 = []
    errors1 = []
    w1.finished.connect(finished1.append)
    w1.error.connect(errors1.append)
    with patch("urllib.request.urlopen", return_value=resp1):
        w1.run()

    assert not errors1
    assert len(finished1) == 1
    new_univ = finished1[0]
    assert os.path.basename(new_univ) == "stockfish-windows-x86-64-universal.exe"
    assert os.path.isfile(new_univ)
    assert not old_avx2.exists()
    assert w1.old_engine_deleted is True
    assert get_config_dict()["engine_path"] == new_univ

    # Case 2: Identical filename -> atomic replace, must NOT delete newly installed binary!
    resp2 = _build_mock_zip_response("stockfish-windows-x86-64-universal.exe", b"MZnew_sf20")
    w2 = StockfishDownloaderWorker(
        target_dir=target_dir,
        download_url="https://github.com/official-stockfish/Stockfish/releases/download/sf_20/sf20.zip",
        asset_name="sf20.zip",
        old_engine_path=new_univ,
        delete_old_engine=True,
    )
    finished2 = []
    w2.finished.connect(finished2.append)
    with patch("urllib.request.urlopen", return_value=resp2):
        w2.run()

    assert len(finished2) == 1
    assert os.path.isfile(new_univ)
    assert open(new_univ, "rb").read() == b"MZnew_sf20"
    assert w2.old_engine_deleted is True

    # Case 3: Read-only / PermissionError when deleting old file -> update still succeeds
    locked_old = tmp_path / "protected" / "stockfish-old.exe"
    locked_old.parent.mkdir(parents=True, exist_ok=True)
    locked_old.write_bytes(b"MZlocked")
    save_config_dict({"engine_path": str(locked_old)})

    resp3 = _build_mock_zip_response("stockfish-windows-x86-64-universal.exe", b"MZnew_sf21")
    w3 = StockfishDownloaderWorker(
        target_dir=target_dir,
        download_url="https://github.com/official-stockfish/Stockfish/releases/download/sf_21/sf21.zip",
        asset_name="sf21.zip",
        old_engine_path=str(locked_old),
        delete_old_engine=True,
    )
    real_remove = os.remove

    def _deny_locked_old(p):
        if os.path.normcase(os.path.abspath(p)) == os.path.normcase(os.path.abspath(str(locked_old))):
            raise PermissionError("Access denied")
        return real_remove(p)

    finished3 = []
    w3.finished.connect(finished3.append)
    with patch("urllib.request.urlopen", return_value=resp3), \
         patch("opening_fenix.core.services.engine_downloader_service.os.remove", side_effect=_deny_locked_old), \
         patch("opening_fenix.core.services.engine_downloader_service.time.sleep"):
        w3.run()

    assert len(finished3) == 1
    assert w3.old_engine_deleted is False
    assert w3.old_engine_delete_error is not None
    assert get_config_dict()["engine_path"] == finished3[0]


def test_stockfish_update_dialog_ui_and_never_remind(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr("opening_fenix.core.services.update_service.get_user_dir", lambda: str(tmp_path))
    save_config_dict({"engine_path": str(tmp_path / "sf18.exe")})

    release = {
        "version": "sf_19",
        "tag_name": "sf_19",
        "title": "Stockfish 19",
        "body": "## Highlights\n- Stronger NNUE",
        "download_url": "https://github.com/official-stockfish/Stockfish/releases/download/sf_19/stockfish-windows-x86-64-universal.zip",
        "asset_name": "stockfish-windows-x86-64-universal.zip",
        "html_url": "https://github.com/official-stockfish/Stockfish/releases/tag/sf_19",
        "local_version": "18",
        "local_name": "Stockfish 18",
        "remote_name": "Stockfish 19",
        "local_engine_path": str(tmp_path / "sf18.exe"),
    }

    translator.load_language("en")
    dlg_en = StockfishUpdateDialog(release)
    qtbot.addWidget(dlg_en)
    assert "▼" not in dlg_en.btn_snooze.text()
    assert "Stockfish 19" in dlg_en.txt_notes.toPlainText() or "Stronger NNUE" in dlg_en.txt_notes.toPlainText()
    assert "Never remind" in dlg_en.chk_never_remind.text()

    # Checkbox toggles stockfish_auto_check_updates
    dlg_en.chk_never_remind.setChecked(True)
    assert get_config_dict().get("stockfish_auto_check_updates") is False
    dlg_en.chk_never_remind.setChecked(False)
    assert get_config_dict().get("stockfish_auto_check_updates") is True

    # Snooze menu 'never' persists auto-check False
    translator.load_language("de")
    dlg_de = StockfishUpdateDialog(release)
    qtbot.addWidget(dlg_de)
    assert "▼" not in dlg_de.btn_snooze.text()
    dlg_de.apply_snooze("never")
    assert get_config_dict().get("stockfish_auto_check_updates") is False

    # Download progress -> finished -> error
    dlg_prog = StockfishUpdateDialog(release)
    qtbot.addWidget(dlg_prog)
    dlg_prog.progress_container.show()
    dlg_prog.on_download_progress(50, 100)
    assert dlg_prog.progress_bar.value() == 50
    dlg_prog.on_download_finished(str(tmp_path / "sf19.exe"))
    assert dlg_prog.updated_engine_path == str(tmp_path / "sf19.exe")
    assert dlg_prog.progress_bar.value() == 100
    dlg_prog.on_download_error("Timeout")
    assert dlg_prog.btn_download.isEnabled()
    assert "Browser" in dlg_prog.btn_download.text()
