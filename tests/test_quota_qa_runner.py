import importlib.util
import sys
from datetime import datetime, timezone
from pathlib import Path

_SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "quota_qa_runner.py"
_SPEC = importlib.util.spec_from_file_location("quota_qa_runner", _SCRIPT_PATH)
runner = importlib.util.module_from_spec(_SPEC)
assert _SPEC and _SPEC.loader
sys.modules["quota_qa_runner"] = runner
_SPEC.loader.exec_module(runner)


SAMPLE_PAYLOAD = {
    "command": {
        "name": "usage",
        "data": {
            "groups": [
                {
                    "name": "Gemini Models",
                    "buckets": [
                        {
                            "id": "gemini-weekly",
                            "window": "weekly",
                            "remaining_fraction": 0.72,
                            "reset_time": "2026-12-22T06:00:00Z",
                        },
                        {
                            "id": "gemini-5h",
                            "window": "5h",
                            "remaining_fraction": 0.80,
                            "reset_time": "2026-12-21T16:00:00Z",
                        },
                    ],
                },
                {
                    "name": "Claude and GPT models",
                    "buckets": [
                        {
                            "id": "3p-weekly",
                            "window": "weekly",
                            "remaining_fraction": 0.0,
                            "reset_time": "2026-12-22T05:00:00Z",
                        },
                        {
                            "id": "3p-5h",
                            "window": "5h",
                            "disabled": True,
                            "remaining_fraction": 1.0,
                        },
                    ],
                },
            ]
        },
    }
}


def test_parse_and_evaluate_gate_eligible():
    buckets = runner.parse_usage_payload(SAMPLE_PAYLOAD)
    now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)  # 18h before reset
    statuses = runner.evaluate_buckets(buckets, now_utc=now)
    by_id = {s.bucket_id: s for s in statuses}

    assert by_id["gemini-weekly"].eligible is True
    assert by_id["gemini-weekly"].reason == "ready"
    assert round(by_id["gemini-weekly"].hours_to_reset, 1) == 18.0

    assert by_id["3p-weekly"].eligible is False
    assert by_id["3p-weekly"].reason == "weekly_quota_exhausted"


def test_evaluate_gate_blocks_far_reset_and_low_5h():
    buckets = runner.parse_usage_payload(SAMPLE_PAYLOAD)
    now_far = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)  # 90h before reset
    statuses = runner.evaluate_buckets(buckets, now_utc=now_far)
    by_id = {s.bucket_id: s for s in statuses}
    assert by_id["gemini-weekly"].eligible is False
    assert "reset_too_far" in by_id["gemini-weekly"].reason

    # Low 5h bucket blocks execution even near reset
    buckets["gemini-5h"]["remaining_fraction"] = 0.10
    now_near = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
    statuses_5h = runner.evaluate_buckets(buckets, now_utc=now_near)
    by_id_5h = {s.bucket_id: s for s in statuses_5h}
    assert by_id_5h["gemini-weekly"].eligible is False
    assert "5h_quota_low" in by_id_5h["gemini-weekly"].reason


def test_select_next_jobs_deduplicates_per_window():
    state = {"completed_by_window": {}}
    first = runner.select_next_jobs(state, "gemini-weekly", "2026-12-22T06:00:00Z")
    assert first == ["perf-qa"]

    wkey = runner.window_key("gemini-weekly", "2026-12-22T06:00:00Z")
    state["completed_by_window"][wkey] = ["perf-qa", "visual-qa"]
    nxt = runner.select_next_jobs(state, "gemini-weekly", "2026-12-22T06:00:00Z", max_jobs=2)
    assert nxt == ["maintainability", "test-gaps"]

    state["completed_by_window"][wkey] = ["perf-qa", "visual-qa", "maintainability", "test-gaps"]
    assert "docs-audit" in runner.QA_JOBS
    assert runner.select_next_jobs(state, "gemini-weekly", "2026-12-22T06:00:00Z") == ["docs-audit"]

    # New reset window starts fresh
    fresh = runner.select_next_jobs(state, "gemini-weekly", "2026-12-29T06:00:00Z")
    assert fresh == ["perf-qa"]


def test_state_persistence_roundtrip(tmp_path):
    state = {"completed_by_window": {"gemini-weekly:2026-12-22T06:00:00Z": ["perf-qa"]}}
    runner.save_state(tmp_path, state)
    loaded = runner.load_state(tmp_path)
    assert loaded == state


def test_resolve_agy_exe_falls_back_to_gemini_bin(tmp_path, monkeypatch):
    fake_bin = tmp_path / ".gemini" / "bin"
    fake_bin.mkdir(parents=True)
    fake_exe = fake_bin / "agy.exe"
    fake_exe.write_text("", encoding="utf-8")

    monkeypatch.setattr(runner.shutil, "which", lambda _cmd: None)
    monkeypatch.setattr(runner.Path, "home", classmethod(lambda cls: tmp_path))
    assert runner._resolve_agy_exe("agy") == str(fake_exe)


def test_parse_agy_json_output_flags_denied_actions_and_empty_response():
    payload = (
        '{"status":"SUCCESS","response":"","duration_seconds":12.3,"num_turns":1,'
        '"usage":{"total_tokens":5000},"denied_actions":[{"action":"command","display_name":"Bash"}]}'
    )
    is_json, response_text, denied, meta = runner._parse_agy_json_output(payload)
    assert is_json is True
    assert response_text == ""
    assert denied == ["Bash"]
    assert any("Denied Actions" in line for line in meta)
