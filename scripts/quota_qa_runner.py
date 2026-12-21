"""
Quota-gated automated QA runner for Opening Fenix.

Checks `agy usage --json` (0 tokens). Only when a configured weekly bucket is
close to resetting AND still has unused quota above threshold, kicks off the
next unrun report-only QA job via `agy -p "..."` and writes a markdown report
to `qa_reports/`. Never modifies source code or pushes to git.

Usage:
    py scripts/quota_qa_runner.py --dry-run
    py scripts/quota_qa_runner.py
    py scripts/quota_qa_runner.py --print-task-command
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPORTS_DIR = REPO_ROOT / "qa_reports"
STATE_FILENAME = ".runner_state.json"
SUMMARY_FILENAME = "summary.md"

DEFAULT_MAX_HOURS_TO_RESET = 24.0
DEFAULT_MIN_WEEKLY_REMAINING = 0.50
DEFAULT_MIN_5H_REMAINING = 0.25
DEFAULT_TIMEOUT_SECONDS = 900
DEFAULT_BUCKETS = ("gemini-weekly", "3p-weekly")

# Maps weekly bucket id -> its matching 5-hour smoothing bucket id
_FIVE_HOUR_PAIR = {
    "gemini-weekly": "gemini-5h",
    "3p-weekly": "3p-5h",
}

QA_JOBS: Dict[str, Dict[str, str]] = {
    "perf-qa": {
        "title": "Performance QA Benchmark & Regression Audit",
        "prompt": (
            "Run a report-only performance QA audit for Opening Fenix. "
            "Execute `py .agent/skills/perf-qa/scripts/run_perf_qa.py --mode standard` from the workspace root. "
            "Analyze any UI freezes, SQLite/SQLAlchemy bottlenecks, memory growth, or scaling regressions. "
            "DO NOT edit any source files, DO NOT commit, and DO NOT push. "
            "Output a concise, prioritized markdown report with concrete file paths and recommended fixes."
        ),
    },
    "visual-qa": {
        "title": "Visual QA Screenshot Audit (DE/EN & HiDPI)",
        "prompt": (
            "Run a report-only visual QA audit for Opening Fenix. "
            "Execute `py .agent/skills/visual-qa/scripts/run_visual_qa.py` and inspect captured screenshots "
            "for clipping, overflow, missing & escapes, unscoped QFrame borders, HiDPI scaling issues, or DE/EN parity glitches. "
            "DO NOT edit any source files, DO NOT commit, and DO NOT push. "
            "Output a concise markdown report grouped by severity with file paths and screenshot references."
        ),
    },
    "maintainability": {
        "title": "Maintainability, Dead-Code & Architecture Boundary Audit",
        "prompt": (
            "Run a focused, report-only maintainability audit of Opening Fenix (aim to finish in 2-4 tool calls). "
            "1) Run `py -m pytest tests/test_architecture_boundaries.py -q` and `py -m ruff check opening_fenix`. "
            "2) List the top 10 largest Python files in `opening_fenix/` by line count and inspect the top 2-3 for obvious dead code, duplicated logic, or refactor opportunities. "
            "DO NOT edit any source files, DO NOT commit, and DO NOT push. "
            "Output a concise, prioritized markdown report with exact file paths, findings, and recommended next steps."
        ),
    },
    "test-gaps": {
        "title": "Test-Gap Analysis on Recent Changes & Critical Paths",
        "prompt": (
            "Run a report-only test-gap analysis for Opening Fenix. "
            "Inspect recent git commits (`git log -n 15 --stat`) and map critical paths in `opening_fenix/core/services/` "
            "against existing tests in `tests/`. "
            "DO NOT edit any source files, DO NOT commit, and DO NOT push. "
            "Output a concise markdown report listing the highest-value missing unit tests with proposed test names and assertions."
        ),
    },
}

DEFAULT_JOB_ORDER = ("perf-qa", "visual-qa", "maintainability", "test-gaps")


@dataclass
class BucketStatus:
    bucket_id: str
    group_name: str
    remaining_fraction: float
    reset_time_raw: Optional[str]
    hours_to_reset: Optional[float]
    five_hour_remaining: Optional[float]
    five_hour_disabled: bool
    eligible: bool
    reason: str


def _parse_iso_utc(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_usage_payload(payload: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """
    Extracts {bucket_id: {group_name, window, remaining_fraction, reset_time, disabled}}
    from `agy usage --json` output.
    """
    groups = (
        payload.get("command", {})
        .get("data", {})
        .get("groups", [])
    )
    buckets: Dict[str, Dict[str, Any]] = {}
    for group in groups or []:
        group_name = str(group.get("name") or "")
        for b in group.get("buckets") or []:
            bid = b.get("id")
            if not bid:
                continue
            buckets[str(bid)] = {
                "id": str(bid),
                "group_name": group_name,
                "window": b.get("window"),
                "remaining_fraction": float(b.get("remaining_fraction", 0.0) or 0.0),
                "reset_time": b.get("reset_time"),
                "disabled": bool(b.get("disabled", False)),
            }
    return buckets


def evaluate_buckets(
    buckets: Dict[str, Dict[str, Any]],
    now_utc: Optional[datetime] = None,
    target_buckets: Tuple[str, ...] = DEFAULT_BUCKETS,
    max_hours_to_reset: float = DEFAULT_MAX_HOURS_TO_RESET,
    min_weekly_remaining: float = DEFAULT_MIN_WEEKLY_REMAINING,
    min_5h_remaining: float = DEFAULT_MIN_5H_REMAINING,
    force: bool = False,
) -> List[BucketStatus]:
    """Evaluates whether each target weekly bucket passes the trigger gate."""
    now = now_utc or datetime.now(timezone.utc)
    statuses: List[BucketStatus] = []

    for bid in target_buckets:
        info = buckets.get(bid)
        if not info:
            statuses.append(
                BucketStatus(
                    bucket_id=bid,
                    group_name="?",
                    remaining_fraction=0.0,
                    reset_time_raw=None,
                    hours_to_reset=None,
                    five_hour_remaining=None,
                    five_hour_disabled=True,
                    eligible=False,
                    reason="bucket_not_found",
                )
            )
            continue

        rem = float(info["remaining_fraction"])
        reset_raw = info.get("reset_time")
        reset_dt = _parse_iso_utc(reset_raw)
        hours_left = (reset_dt - now).total_seconds() / 3600.0 if reset_dt else None

        pair_id = _FIVE_HOUR_PAIR.get(bid)
        pair_info = buckets.get(pair_id) if pair_id else None
        fh_disabled = bool(pair_info.get("disabled", False)) if pair_info else False
        fh_rem = float(pair_info.get("remaining_fraction", 1.0)) if pair_info else None

        if force:
            if rem <= 0.0:
                eligible, reason = False, "weekly_quota_exhausted"
            else:
                eligible, reason = True, "forced"
        elif rem <= 0.0:
            eligible, reason = False, "weekly_quota_exhausted"
        elif rem < min_weekly_remaining:
            eligible, reason = False, f"remaining_below_threshold ({rem:.0%} < {min_weekly_remaining:.0%})"
        elif hours_left is None:
            eligible, reason = False, "missing_reset_time"
        elif hours_left > max_hours_to_reset:
            eligible, reason = False, f"reset_too_far ({hours_left:.1f}h > {max_hours_to_reset:.1f}h)"
        elif hours_left < 0:
            eligible, reason = False, "reset_time_in_past"
        elif pair_info and not fh_disabled and fh_rem is not None and fh_rem < min_5h_remaining:
            eligible, reason = False, f"5h_quota_low ({fh_rem:.0%} < {min_5h_remaining:.0%})"
        else:
            eligible, reason = True, "ready"

        statuses.append(
            BucketStatus(
                bucket_id=bid,
                group_name=info["group_name"],
                remaining_fraction=rem,
                reset_time_raw=reset_raw,
                hours_to_reset=hours_left,
                five_hour_remaining=fh_rem,
                five_hour_disabled=fh_disabled,
                eligible=eligible,
                reason=reason,
            )
        )
    return statuses


def load_state(reports_dir: Path) -> Dict[str, Any]:
    path = reports_dir / STATE_FILENAME
    if not path.is_file():
        return {"completed_by_window": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("completed_by_window"), dict):
            return data
    except Exception:
        pass
    return {"completed_by_window": {}}


def save_state(reports_dir: Path, state: Dict[str, Any]) -> None:
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / STATE_FILENAME
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def window_key(bucket_id: str, reset_time_raw: Optional[str]) -> str:
    return f"{bucket_id}:{reset_time_raw or 'unknown'}"


def select_next_jobs(
    state: Dict[str, Any],
    bucket_id: str,
    reset_time_raw: Optional[str],
    job_order: Tuple[str, ...] = DEFAULT_JOB_ORDER,
    only_job: Optional[str] = None,
    max_jobs: int = 1,
) -> List[str]:
    """Selects up to `max_jobs` QA jobs that have not yet run in this reset window."""
    if only_job:
        return [only_job] if only_job in QA_JOBS else []
    wkey = window_key(bucket_id, reset_time_raw)
    already_done = set(state.get("completed_by_window", {}).get(wkey, []))
    pending = [j for j in job_order if j in QA_JOBS and j not in already_done]
    return pending[: max(1, int(max_jobs))]


def _resolve_agy_exe(agy_cmd: str = "agy") -> str:
    return shutil.which(agy_cmd) or agy_cmd


def fetch_agy_usage(agy_cmd: str = "agy", timeout: int = 30) -> Dict[str, Any]:
    exe = _resolve_agy_exe(agy_cmd)
    proc = subprocess.run(
        [exe, "usage", "--json"],
        cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"`agy usage --json` failed (rc={proc.returncode}): {proc.stderr.strip()}")
    return json.loads(proc.stdout)


def run_qa_job(
    job_id: str,
    reports_dir: Path,
    agy_cmd: str = "agy",
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
) -> Tuple[bool, Path, str]:
    """Executes a single report-only `agy -p` QA job and saves markdown output."""
    job = QA_JOBS[job_id]
    reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    out_path = reports_dir / f"{stamp}_{job_id}.md"
    exe = _resolve_agy_exe(agy_cmd)

    cmd = [
        exe,
        "-p",
        job["prompt"],
        "--mode",
        "auto",
        "--output-format",
        "json",
        "--print-timeout",
        f"{int(timeout_seconds)}s",
        "--disable-slash-commands",
    ]
    proc = subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_seconds + 30,
    )
    meta_lines: List[str] = []
    parsed_response: Optional[str] = None
    if proc.stdout and proc.stdout.strip().startswith("{"):
        try:
            data = json.loads(proc.stdout)
            parsed_response = str(data.get("response") or "").strip()
            dur = data.get("duration_seconds")
            turns = data.get("num_turns")
            tot_tok = (data.get("usage") or {}).get("total_tokens")
            conv_id = data.get("conversation_id")
            if dur is not None:
                meta_lines.append(f"- **Duration:** {float(dur):.1f}s")
            if turns is not None:
                meta_lines.append(f"- **Turns:** {turns}")
            if tot_tok is not None:
                meta_lines.append(f"- **Total Tokens:** {int(tot_tok):,}")
            if conv_id:
                meta_lines.append(f"- **Conversation ID:** `{conv_id}`")
        except Exception:
            parsed_response = None

    ok = proc.returncode == 0 and bool(parsed_response or (proc.stdout or "").strip())
    body = (
        (parsed_response or (proc.stdout or "").strip())
        if ok
        else f"FAILED (rc={proc.returncode})\n\n```\n{(proc.stderr or proc.stdout or '').strip()}\n```"
    )
    meta_block = ("\n".join(meta_lines) + "\n") if meta_lines else ""
    header = (
        f"# {job['title']}\n\n"
        f"- **Job:** `{job_id}`\n"
        f"- **Generated:** {datetime.now().isoformat(timespec='seconds')}\n"
        f"- **Status:** {'OK' if ok else 'FAILED'}\n"
        f"{meta_block}\n---\n\n"
    )
    out_path.write_text(header + body + "\n", encoding="utf-8")
    _append_summary(reports_dir, job_id, ok, out_path)
    return ok, out_path, body


def _append_summary(reports_dir: Path, job_id: str, ok: bool, report_path: Path) -> None:
    summary_path = reports_dir / SUMMARY_FILENAME
    if not summary_path.exists():
        summary_path.write_text("# Automated QA Reports\n\n| Timestamp | Job | Status | Report |\n| :--- | :--- | :--- | :--- |\n", encoding="utf-8")
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    status = "OK" if ok else "FAILED"
    line = f"| {ts} | `{job_id}` | {status} | `{report_path.name}` |\n"
    with summary_path.open("a", encoding="utf-8") as fh:
        fh.write(line)


def build_task_scheduler_command() -> str:
    script = str(Path(__file__).resolve())
    return (
        f'schtasks /Create /SC HOURLY /MO 6 /TN "OpeningFenixQuotaQA" '
        f'/TR "py \\"{script}\\"" /F'
    )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Quota-gated automated QA runner using `agy usage --json`.")
    parser.add_argument("--dry-run", action="store_true", help="Check quota and show planned action without spending tokens.")
    parser.add_argument("--force", action="store_true", help="Bypass reset-time and remaining-fraction gates.")
    parser.add_argument("--job", choices=sorted(QA_JOBS.keys()), help="Run a specific QA job.")
    parser.add_argument("--max-jobs", type=int, default=1, help="Max QA jobs to run per invocation (default: 1).")
    parser.add_argument("--max-hours-to-reset", type=float, default=DEFAULT_MAX_HOURS_TO_RESET)
    parser.add_argument("--min-weekly-remaining", type=float, default=DEFAULT_MIN_WEEKLY_REMAINING)
    parser.add_argument("--min-5h-remaining", type=float, default=DEFAULT_MIN_5H_REMAINING)
    parser.add_argument("--timeout-seconds", type=int, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--reports-dir", type=Path, default=DEFAULT_REPORTS_DIR)
    parser.add_argument("--print-task-command", action="store_true", help="Print Windows Task Scheduler setup command and exit.")
    args = parser.parse_args(argv)

    if args.print_task_command:
        print(build_task_scheduler_command())
        return 0

    payload = fetch_agy_usage()
    buckets = parse_usage_payload(payload)
    statuses = evaluate_buckets(
        buckets,
        max_hours_to_reset=args.max_hours_to_reset,
        min_weekly_remaining=args.min_weekly_remaining,
        min_5h_remaining=args.min_5h_remaining,
        force=args.force,
    )

    print("=== agy Weekly Quota Gate ===")
    for s in statuses:
        hrs = f"{s.hours_to_reset:.1f}h" if s.hours_to_reset is not None else "?"
        fh = "disabled" if s.five_hour_disabled else (f"{s.five_hour_remaining:.0%}" if s.five_hour_remaining is not None else "n/a")
        mark = "ELIGIBLE" if s.eligible else "SKIP"
        print(f"  [{mark}] {s.bucket_id} ({s.group_name}): weekly={s.remaining_fraction:.0%}, reset_in={hrs}, 5h={fh} -> {s.reason}")

    chosen = next((s for s in statuses if s.eligible), None)
    if chosen is None:
        print("No bucket eligible. Exiting (0 tokens spent).")
        return 0

    state = load_state(args.reports_dir)
    jobs = select_next_jobs(
        state,
        chosen.bucket_id,
        chosen.reset_time_raw,
        only_job=args.job,
        max_jobs=args.max_jobs,
    )
    if not jobs:
        print(f"All QA jobs already completed for window {window_key(chosen.bucket_id, chosen.reset_time_raw)}. Exiting (0 tokens spent).")
        return 0

    print(f"Selected bucket: {chosen.bucket_id} | Planned job(s): {', '.join(jobs)}")
    if args.dry_run:
        print("[DRY RUN] Would run the job(s) above and save reports under:", args.reports_dir)
        return 0

    wkey = window_key(chosen.bucket_id, chosen.reset_time_raw)
    done_list = state.setdefault("completed_by_window", {}).setdefault(wkey, [])
    rc = 0
    for job_id in jobs:
        print(f"Running report-only QA job: {job_id} ...")
        ok, out_path, _ = run_qa_job(job_id, args.reports_dir, timeout_seconds=args.timeout_seconds)
        print(f"  -> {'OK' if ok else 'FAILED'}: {out_path}")
        if ok:
            if job_id not in done_list:
                done_list.append(job_id)
            save_state(args.reports_dir, state)
        else:
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
