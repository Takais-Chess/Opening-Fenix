import io
import json
import os
import zipfile
from unittest.mock import patch

from opening_fenix.core import config_service
from opening_fenix.core.services import crash_report_service as crs
from opening_fenix.gui.dialogs.bug_report_dialog import build_diagnostics_zip_bytes


def test_no_crash_evidence_returns_none_and_initializes_baseline(mock_user_dir):
    # Power loss / normal exit leaves no crash.log and no new Event Viewer entry -> None
    assert crs.detect_unreported_crash(check_windows_events=False) is None
    cfg = config_service.load_config()
    assert cfg.get(crs.CFG_LAST_EVENT_TS)


def test_crash_log_detected_once_then_marked_seen(mock_user_dir):
    crash_log = crs.get_crash_log_path()
    os.makedirs(os.path.dirname(crash_log), exist_ok=True)
    with open(crash_log, "w", encoding="utf-8") as f:
        f.write("Fatal Python error: Segmentation fault\n")

    info = crs.detect_unreported_crash(check_windows_events=False)
    assert info is not None
    assert info["has_crash_log"] is True
    assert info["crash_log_size"] > 0

    crs.mark_crash_as_seen(info)
    assert crs.detect_unreported_crash(check_windows_events=False) is None

    # Appending a new crash triggers again
    with open(crash_log, "a", encoding="utf-8") as f:
        f.write("Second crash traceback\n")
    info2 = crs.detect_unreported_crash(check_windows_events=False)
    assert info2 is not None and info2["has_crash_log"] is True


def test_windows_event_triggers_only_after_baseline(mock_user_dir):
    fake_ev = {"timestamp": "2026-12-21T12:00:00+00:00", "message": "Faulting module: sip.pyd"}
    # First run initializes baseline -> must NOT prompt on historical events
    with patch.object(crs, "query_latest_windows_crash_event", return_value=fake_ev):
        assert crs.detect_unreported_crash(check_windows_events=True) is None

    # Subsequent run with a new Event Viewer crash -> prompts once
    with patch.object(crs, "query_latest_windows_crash_event", return_value=fake_ev):
        info = crs.detect_unreported_crash(check_windows_events=True)
    assert info is not None
    assert info["windows_event"] == fake_ev

    crs.mark_crash_as_seen(info)
    with patch.object(crs, "query_latest_windows_crash_event", return_value=None):
        assert crs.detect_unreported_crash(check_windows_events=True) is None


def test_dont_ask_again_suppresses_all_prompts(mock_user_dir):
    crash_log = crs.get_crash_log_path()
    os.makedirs(os.path.dirname(crash_log), exist_ok=True)
    with open(crash_log, "w", encoding="utf-8") as f:
        f.write("Fatal Python error\n")

    crs.set_crash_prompt_enabled(False)
    assert crs.is_crash_prompt_enabled() is False
    assert crs.detect_unreported_crash(check_windows_events=True) is None


def test_diagnostics_zip_includes_sanitized_crash_log_and_event(mock_user_dir):
    crash_log = crs.get_crash_log_path()
    os.makedirs(os.path.dirname(crash_log), exist_ok=True)
    with open(crash_log, "w", encoding="utf-8") as f:
        f.write("Segfault with token lip_secret123456789\n")

    win_ev = {"timestamp": "2026-12-21T12:00:00+00:00", "message": "Qt6Core.dll 0xc0000409"}
    zip_bytes, sys_info = build_diagnostics_zip_bytes(
        user_description="Crashed on close",
        windows_crash_event=win_ev,
    )
    assert sys_info["windows_crash_event"] == win_ev

    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = set(zf.namelist())
        assert "crash_log_tail.txt" in names
        crash_txt = zf.read("crash_log_tail.txt").decode("utf-8")
        assert "lip_secret123456789" not in crash_txt
        assert "lip_[REDACTED]" in crash_txt
        parsed_sys = json.loads(zf.read("system_info.json").decode("utf-8"))
        assert parsed_sys["windows_crash_event"]["message"] == "Qt6Core.dll 0xc0000409"
        assert isinstance(parsed_sys["is_store_version"], bool)
        assert parsed_sys["distribution"] in ("msstore", "standalone")
