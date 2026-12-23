#!/usr/bin/env python3
"""Per-machine release timing, progress, and ETA tracker for /release-version.

Stores local-only timing history in `timings.local.json` keyed by hostname so
different PCs (e.g., fast desktop vs. medium laptop) keep independent baselines
without mixing speeds or causing git conflicts.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import socket
import statistics
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

SKILL_DIR = Path(__file__).resolve().parent.parent
DEFAULT_HISTORY_FILE = "timings.local.json"
DEFAULT_ACTIVE_FILE = "active_run.local.json"

ROLLING_WINDOW = 5
MAX_STORED_RUNS = 20

PARALLEL_STEPS = ("build", "quality_gate")
SEQUENTIAL_PHASES = (
    "version_bump",
    "cloud_sync",
    "parallel_gate",
    "git_commit_push",
    "publish_github",
    "publish_msstore",
)
ALL_STEPS = (
    "version_bump",
    "cloud_sync",
    "build",
    "quality_gate",
    "git_commit_push",
    "publish_github",
    "publish_msstore",
)


def fmt_duration(seconds: float) -> str:
    """Format seconds into a compact human-readable string like '2m 15s' or '42s'."""
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes}m {secs}s"
    if minutes > 0:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def get_machine_info() -> tuple[str, int]:
    """Return (hostname, cpu_count) for the current machine."""
    hostname = os.environ.get("COMPUTERNAME") or socket.gethostname() or "unknown-pc"
    cpu_count = os.cpu_count() or 1
    return hostname, cpu_count


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(f"{path.suffix}.{os.getpid()}.tmp")
    tmp_path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp_path, path)


@contextlib.contextmanager
def _data_lock(data_dir: Path, timeout: float = 5.0) -> Iterator[None]:
    """Cross-process lockfile so parallel Step 2 jobs never clobber active_run.local.json."""
    data_dir.mkdir(parents=True, exist_ok=True)
    lock_path = data_dir / ".release_timer.lock"
    deadline = time.monotonic() + timeout
    fd: int | None = None
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode("ascii"))
            os.close(fd)
            fd = None
            break
        except FileExistsError:
            try:
                if time.time() - lock_path.stat().st_mtime > 10.0:
                    lock_path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
    try:
        yield
    finally:
        if fd is not None:
            os.close(fd)
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass


def compute_estimates(runs: list[dict[str, Any]]) -> dict[str, float]:
    """Compute per-step and total median estimates from the last ROLLING_WINDOW runs."""
    if not runs:
        return {}
    recent = runs[-ROLLING_WINDOW:]
    estimates: dict[str, float] = {}

    for step in ALL_STEPS:
        vals = [
            float(r["steps"][step])
            for r in recent
            if isinstance(r.get("steps"), dict) and step in r["steps"]
        ]
        if vals:
            estimates[step] = round(statistics.median(vals), 2)

    if "build" in estimates or "quality_gate" in estimates:
        estimates["parallel_gate"] = round(
            max(estimates.get("build", 0.0), estimates.get("quality_gate", 0.0)),
            2,
        )

    totals = [float(r["total"]) for r in recent if "total" in r]
    if totals:
        estimates["total"] = round(statistics.median(totals), 2)
    elif estimates:
        estimates["total"] = round(
            sum(estimates.get(p, 0.0) for p in SEQUENTIAL_PHASES),
            2,
        )

    return estimates


def _parallel_scale_factor(active: dict[str, Any]) -> float:
    """Compute a clamped speed-scaling factor if one parallel job already finished."""
    estimates: dict[str, float] = active.get("estimates") or {}
    steps: dict[str, dict[str, Any]] = active.get("steps") or {}

    ratios: list[float] = []
    for name in PARALLEL_STEPS:
        info = steps.get(name) or {}
        est = estimates.get(name, 0.0)
        if "duration" in info and est >= 5.0:
            ratios.append(float(info["duration"]) / est)

    if not ratios:
        return 1.0
    avg_ratio = sum(ratios) / len(ratios)
    return max(0.6, min(1.8, avg_ratio))


def compute_progress(active: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    """Compute elapsed time, remaining ETA, and weighted progress percentage."""
    now = time.time() if now is None else now
    started_at = float(active.get("started_at", now))
    elapsed = max(0.0, now - started_at)
    estimates: dict[str, float] = active.get("estimates") or {}
    steps: dict[str, dict[str, Any]] = active.get("steps") or {}

    if not estimates:
        return {
            "has_history": False,
            "elapsed": elapsed,
            "remaining": None,
            "progress_pct": None,
            "scale": 1.0,
        }

    scale = _parallel_scale_factor(active)
    remaining = 0.0

    for phase in SEQUENTIAL_PHASES:
        if phase == "parallel_gate":
            rem_parallel = 0.0
            for sub in PARALLEL_STEPS:
                sub_info = steps.get(sub) or {}
                sub_est = estimates.get(sub, 0.0)
                if "duration" in sub_info:
                    sub_rem = 0.0
                elif "started_at" in sub_info:
                    sub_elapsed = max(0.0, now - float(sub_info["started_at"]))
                    sub_rem = max(0.0, sub_est * scale - sub_elapsed)
                else:
                    sub_rem = sub_est * scale
                rem_parallel = max(rem_parallel, sub_rem)
            remaining += rem_parallel
        else:
            info = steps.get(phase) or {}
            est = estimates.get(phase, 0.0)
            if "duration" in info:
                continue
            if "started_at" in info:
                step_elapsed = max(0.0, now - float(info["started_at"]))
                remaining += max(0.0, est - step_elapsed)
            else:
                remaining += est

    est_total_now = elapsed + remaining
    if est_total_now <= 0.0:
        progress_pct = 99
    elif remaining <= 0.5 and all("duration" in (steps.get(s) or {}) for s in ALL_STEPS):
        progress_pct = 100
    else:
        progress_pct = max(1, min(99, int(round(100.0 * elapsed / est_total_now))))

    return {
        "has_history": True,
        "elapsed": elapsed,
        "remaining": remaining,
        "progress_pct": progress_pct,
        "scale": scale,
    }


def cmd_start(args: argparse.Namespace, data_dir: Path) -> int:
    machine, cpu_count = get_machine_info()
    history_path = data_dir / DEFAULT_HISTORY_FILE
    active_path = data_dir / DEFAULT_ACTIVE_FILE

    history = _read_json(history_path)
    machine_runs = (history.get("machines") or {}).get(machine, {}).get("runs", [])
    estimates = compute_estimates(machine_runs)
    run_count = min(len(machine_runs), ROLLING_WINDOW)

    now = time.time()
    active = {
        "version": args.version,
        "machine": machine,
        "cpu_count": cpu_count,
        "started_at": now,
        "history_count": run_count,
        "estimates": estimates,
        "steps": {},
    }
    _write_json(active_path, active)

    if estimates and "total" in estimates:
        print(
            f"Release v{args.version} started on {machine} ({cpu_count} cores) | "
            f"Estimated total: ~{fmt_duration(estimates['total'])} "
            f"(based on last {run_count} release(s) on this PC)"
        )
        parts: list[str] = []
        if "cloud_sync" in estimates:
            parts.append(f"Cloud sync ~{fmt_duration(estimates['cloud_sync'])}")
        if "parallel_gate" in estimates:
            b_est = estimates.get("build", 0.0)
            q_est = estimates.get("quality_gate", 0.0)
            parts.append(
                f"Build & Tests ~{fmt_duration(estimates['parallel_gate'])} "
                f"(build ~{fmt_duration(b_est)}, tests ~{fmt_duration(q_est)})"
            )
        publish_est = sum(
            estimates.get(s, 0.0)
            for s in ("git_commit_push", "publish_github", "publish_msstore")
        )
        if publish_est > 0:
            parts.append(f"Commit & Publish ~{fmt_duration(publish_est)}")
        if parts:
            print("Breakdown: " + " | ".join(parts))
    else:
        print(
            f"Release v{args.version} started on {machine} ({cpu_count} cores) | "
            f"No previous timing history on this PC yet — recording baseline for future ETAs."
        )
    return 0


def cmd_step_start(args: argparse.Namespace, data_dir: Path) -> int:
    active_path = data_dir / DEFAULT_ACTIVE_FILE
    active = _read_json(active_path)
    if not active:
        print(f"No active release run found; skipping step-start for '{args.step}'.")
        return 0

    now = time.time()
    steps = active.setdefault("steps", {})
    steps[args.step] = {"started_at": now}
    _write_json(active_path, active)

    est = (active.get("estimates") or {}).get(args.step)
    prog = compute_progress(active, now)
    if est is not None:
        print(
            f"[{args.step}] started (est. ~{fmt_duration(est)}) | "
            f"Progress: ~{prog['progress_pct']}% | Est. remaining: ~{fmt_duration(prog['remaining'])}"
        )
    else:
        print(f"[{args.step}] started | Elapsed: {fmt_duration(prog['elapsed'])}")
    return 0


def cmd_step_end(args: argparse.Namespace, data_dir: Path) -> int:
    active_path = data_dir / DEFAULT_ACTIVE_FILE
    active = _read_json(active_path)
    if not active:
        print(f"No active release run found; skipping step-end for '{args.step}'.")
        return 0

    now = time.time()
    steps = active.setdefault("steps", {})
    entry = steps.setdefault(args.step, {"started_at": now})
    duration = max(0.0, now - float(entry.get("started_at", now)))
    entry["ended_at"] = now
    entry["duration"] = round(duration, 2)
    _write_json(active_path, active)

    est = (active.get("estimates") or {}).get(args.step)
    prog = compute_progress(active, now)
    est_note = f" (est. ~{fmt_duration(est)})" if est is not None else ""

    if prog["has_history"]:
        scale_note = ""
        if args.step in PARALLEL_STEPS and abs(prog["scale"] - 1.0) >= 0.15:
            scale_note = f" [pace {prog['scale']:.2f}x]"
        print(
            f"[{args.step}] done in {fmt_duration(duration)}{est_note} | "
            f"Progress: ~{prog['progress_pct']}% | Elapsed: {fmt_duration(prog['elapsed'])} | "
            f"Est. remaining: ~{fmt_duration(prog['remaining'])}{scale_note}"
        )
    else:
        print(
            f"[{args.step}] done in {fmt_duration(duration)} | "
            f"Elapsed: {fmt_duration(prog['elapsed'])} (recording baseline)"
        )
    return 0


def cmd_status(args: argparse.Namespace, data_dir: Path) -> int:
    active_path = data_dir / DEFAULT_ACTIVE_FILE
    active = _read_json(active_path)
    if not active:
        print("No active release run.")
        return 0

    now = time.time()
    prog = compute_progress(active, now)
    steps = active.get("steps") or {}
    running = [
        name for name, info in steps.items() if "started_at" in info and "duration" not in info
    ]
    running_str = ", ".join(running) if running else "none"

    if prog["has_history"]:
        print(
            f"Release v{active.get('version', '?')} on {active.get('machine', '?')} | "
            f"Active: {running_str} | Progress: ~{prog['progress_pct']}% | "
            f"Elapsed: {fmt_duration(prog['elapsed'])} | Est. remaining: ~{fmt_duration(prog['remaining'])}"
        )
    else:
        print(
            f"Release v{active.get('version', '?')} on {active.get('machine', '?')} | "
            f"Active: {running_str} | Elapsed: {fmt_duration(prog['elapsed'])} (recording baseline)"
        )
    return 0


def cmd_finish(args: argparse.Namespace, data_dir: Path) -> int:
    history_path = data_dir / DEFAULT_HISTORY_FILE
    active_path = data_dir / DEFAULT_ACTIVE_FILE
    active = _read_json(active_path)
    if not active:
        print("No active release run to finish.")
        return 0

    now = time.time()
    total = round(max(0.0, now - float(active.get("started_at", now))), 2)
    machine = active.get("machine") or get_machine_info()[0]
    cpu_count = active.get("cpu_count") or get_machine_info()[1]
    step_durations = {
        name: round(float(info["duration"]), 2)
        for name, info in (active.get("steps") or {}).items()
        if "duration" in info
    }

    if not args.aborted:
        history = _read_json(history_path)
        machines = history.setdefault("machines", {})
        m_entry = machines.setdefault(machine, {"cpu_count": cpu_count, "runs": []})
        m_entry["cpu_count"] = cpu_count
        m_entry.setdefault("runs", []).append(
            {
                "version": active.get("version", "unknown"),
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "total": total,
                "steps": step_durations,
            }
        )
        m_entry["runs"] = m_entry["runs"][-MAX_STORED_RUNS:]
        _write_json(history_path, history)

    try:
        active_path.unlink(missing_ok=True)
    except OSError:
        pass

    est_total = (active.get("estimates") or {}).get("total")
    est_note = f" (est. ~{fmt_duration(est_total)})" if est_total is not None else ""
    status_word = "aborted" if args.aborted else "completed"
    print(
        f"Release v{active.get('version', '?')} {status_word} in {fmt_duration(total)}{est_note} "
        f"on {machine}."
    )
    if step_durations:
        summary = " | ".join(
            f"{k}: {fmt_duration(v)}" for k, v in step_durations.items()
        )
        print(f"Timings: {summary}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Per-machine release timing and ETA helper for /release-version."
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=SKILL_DIR,
        help="Directory for timings.local.json and active_run.local.json.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_start = sub.add_parser("start", help="Start a new release run and print initial ETA.")
    p_start.add_argument("--version", required=True, help="Target version (e.g. 1.3.2).")

    p_sstart = sub.add_parser("step-start", help="Mark a release step as started.")
    p_sstart.add_argument("step", choices=ALL_STEPS)

    p_send = sub.add_parser("step-end", help="Mark a release step as finished and print ETA.")
    p_send.add_argument("step", choices=ALL_STEPS)

    sub.add_parser("status", help="Print current progress and ETA for an active run.")

    p_fin = sub.add_parser("finish", help="Finish the active run and save timings (unless aborted).")
    p_fin.add_argument(
        "--aborted",
        action="store_true",
        help="Clean up active run without recording it to history.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    data_dir: Path = args.data_dir

    dispatch = {
        "start": cmd_start,
        "step-start": cmd_step_start,
        "step-end": cmd_step_end,
        "status": cmd_status,
        "finish": cmd_finish,
    }
    with _data_lock(data_dir):
        return dispatch[args.command](args, data_dir)


if __name__ == "__main__":
    sys.exit(main())
