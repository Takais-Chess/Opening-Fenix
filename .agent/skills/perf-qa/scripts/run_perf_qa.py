#!/usr/bin/env python3
"""
Training Mode Performance QA & Slow-PC Simulation Runner for Opening Fenix.

Measures Training Mode responsiveness, SQLite/SQLAlchemy query load, UI event-loop
freezes, memory footprint, and algorithmic scaling (Small vs. Large repertoire) across:
  1. Baseline (uncapped host + calibrated slow-PC projections)
  2. Simulated Slow Disk (SQLite query/commit latency injection to expose N+1 & unbatched I/O)
  3. OS-Throttled Budget Laptop (Windows Job Object core-normalized CPU cap + 2-core affinity)

Outputs:
  Opening-Fenix/Output/perf_qa/
    report.json        — Full structured metrics, projections, hotspots, regression diff, findings
    baseline.json      — Saved reference baseline (when --save-baseline is passed)
    sandbox_data/      — Isolated synthetic test profile & repertoires (never touches user data)
"""

import os
import sys
import json
import time
import math
import shutil
import ctypes
import pstats
import random
import cProfile
import datetime
import argparse
import platform
import statistics
import subprocess
from ctypes import wintypes
from typing import Dict, List, Any, Optional, Tuple

# Ensure UTF-8 output on Windows
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if sys.stderr and hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

# Resolve workspace -> Opening-Fenix/ project root
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
WORKSPACE_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, "..", "..", "..", ".."))
PROJECT_ROOT = os.path.join(WORKSPACE_ROOT, "Opening-Fenix")
if not os.path.isdir(os.path.join(PROJECT_ROOT, "opening_fenix")):
    PROJECT_ROOT = WORKSPACE_ROOT

OUTPUT_ROOT = os.path.join(PROJECT_ROOT, "Output", "perf_qa")
SANDBOX_ROOT = os.path.join(OUTPUT_ROOT, "sandbox_data")
REPORT_PATH = os.path.join(OUTPUT_ROOT, "report.json")
BASELINE_PATH = os.path.join(OUTPUT_ROOT, "baseline.json")

PROFILE_NAME = "PerfQA_Profile"
SMALL_REPO_NAME = "PerfSmall"
LARGE_REPO_NAME = "PerfLarge"
DATASET_SCHEMA_TAG = "v2_small160_large4500"

# Reference single-core calibration time (ms) for 350k iterations of the pure-Python
# FEN-parsing microbenchmark (~100ms on a high-end desktop, ~250ms midrange laptop, ~600ms budget laptop).
REF_MIDRANGE_LAPTOP_CALIB_MS = 260.0
REF_BUDGET_LAPTOP_CALIB_MS = 620.0

# UX feel thresholds (milliseconds)
UX_THRESHOLDS = {
    "SMOOTH": 50.0,
    "NOTICEABLE": 150.0,
    "LAGGY": 400.0,
}

# Performance budgets
BUDGETS = {
    "cold_startup_ms_budget_laptop": 6000.0,
    "repo_switch_large_ms_budget_laptop": 2500.0,
    "move_p95_ms_budget_laptop": 150.0,
    "max_ui_freeze_ms_budget_laptop": 200.0,
    "sql_queries_per_move_warn": 10.0,
    "sql_queries_per_move_crit": 25.0,
    "sql_commits_per_move_warn": 1.0,
    "sql_commits_per_move_crit": 3.0,
    "peak_ram_mb_warn": 450.0,
    "peak_ram_mb_crit": 800.0,
    "scaling_ratio_warn": 8.0,
    "scaling_ratio_crit": 20.0,
    "regression_pct_warn": 20.0,
    "regression_pct_crit": 40.0,
    "anim_fps_warn": 45.0,
    "anim_fps_crit": 30.0,
    "anim_max_gap_ms_warn": 50.0,
    "anim_max_gap_ms_crit": 100.0,
    "anim_drop_pct_warn": 10.0,
    "anim_drop_pct_crit": 25.0,
}


# ---------------------------------------------------------------------------
# Windows Memory & Job Object Helpers (Zero External Dependencies)
# ---------------------------------------------------------------------------

def get_process_memory_mb() -> Tuple[float, float]:
    """Returns (current_rss_mb, peak_rss_mb) for the current process."""
    if sys.platform == "win32":
        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]
        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        h_proc = kernel32.GetCurrentProcess()
        if psapi.GetProcessMemoryInfo(h_proc, ctypes.byref(counters), counters.cb):
            return (
                round(counters.WorkingSetSize / (1024 * 1024), 2),
                round(counters.PeakWorkingSetSize / (1024 * 1024), 2),
            )
    return (0.0, 0.0)


def run_with_windows_throttle(
    cmd: List[str],
    num_cores: int,
    target_single_core_pct: float,
    timeout_s: int = 300,
) -> Tuple[int, str, str, Dict[str, Any]]:
    """
    Launches a subprocess inside a Windows Job Object with:
      - Core-normalized CPU hard cap (so even a single-threaded Python process is throttled)
      - Process CPU affinity mask pinned to `num_cores` logical processors.
    """
    logical_cores = os.cpu_count() or 4
    # JobObjectCpuRateControlInformation uses 1/100th of 1% of TOTAL system CPU (100..10000).
    # One full core = (10000 / logical_cores). To cap 1 core to `target_single_core_pct`:
    desired_total_rate = int(round((target_single_core_pct / 100.0) * (10000.0 / logical_cores)))
    # Windows requires CpuRate in [100, 10000] (minimum 1% of total system CPU).
    actual_cpu_rate = max(100, min(10000, desired_total_rate))
    effective_single_core_pct = round((actual_cpu_rate / 10000.0) * logical_cores * 100.0, 1)

    throttle_meta = {
        "host_logical_cores": logical_cores,
        "pinned_cores": min(num_cores, logical_cores),
        "requested_single_core_pct": target_single_core_pct,
        "job_cpu_rate_bp": actual_cpu_rate,
        "effective_single_core_pct": effective_single_core_pct,
        "applied": False,
    }

    if sys.platform != "win32":
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, encoding="utf-8", errors="replace")
        return proc.returncode, proc.stdout, proc.stderr, throttle_meta

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.SetProcessAffinityMask.restype = wintypes.BOOL
    kernel32.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    class JOBOBJECT_CPU_RATE_CONTROL_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("ControlFlags", wintypes.DWORD),
            ("CpuRate", wintypes.DWORD),
        ]

    JOB_OBJECT_CPU_RATE_CONTROL_ENABLE = 0x1
    JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP = 0x4
    JobObjectCpuRateControlInformation = 15

    h_job = kernel32.CreateJobObjectW(None, None)
    try:
        if h_job:
            info = JOBOBJECT_CPU_RATE_CONTROL_INFORMATION()
            info.ControlFlags = JOB_OBJECT_CPU_RATE_CONTROL_ENABLE | JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP
            info.CpuRate = actual_cpu_rate
            ok_rate = kernel32.SetInformationJobObject(
                h_job,
                JobObjectCpuRateControlInformation,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            throttle_meta["rate_set"] = bool(ok_rate)

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        try:
            h_proc = int(proc._handle)
            if h_job:
                ok_assign = kernel32.AssignProcessToJobObject(h_job, wintypes.HANDLE(h_proc))
                throttle_meta["assigned"] = bool(ok_assign)
            affinity_mask = (1 << min(num_cores, logical_cores)) - 1
            ok_aff = kernel32.SetProcessAffinityMask(wintypes.HANDLE(h_proc), ctypes.c_size_t(affinity_mask))
            throttle_meta["affinity_set"] = bool(ok_aff)
            throttle_meta["applied"] = bool(throttle_meta.get("assigned") and throttle_meta.get("rate_set"))
        except Exception as e:
            throttle_meta["error"] = str(e)

        try:
            stdout, stderr = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, stderr = proc.communicate()
            throttle_meta["timed_out"] = True
            return -1, stdout, stderr, throttle_meta
        return proc.returncode, stdout, stderr, throttle_meta
    finally:
        if h_job:
            kernel32.CloseHandle(h_job)


# ---------------------------------------------------------------------------
# CPU Single-Core Calibration
# ---------------------------------------------------------------------------

def calibrate_single_core_cpu() -> Dict[str, Any]:
    """
    Runs a deterministic ~0.2-0.5s pure-Python single-core microbenchmark
    (dict lookups, string splitting/FEN-like parsing, list sorting) to calibrate
    host single-core speed against reference laptop tiers.
    """
    sample_fens = [
        "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
        "rnbqkbnr/pp1ppppp/8/2p5/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2",
        "r1bqkbnr/pp1ppppp/2n5/2p5/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3",
        "r1bqk2r/pppp1ppp/2n2n2/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQ1RK1 b kq - 5 4",
    ]
    t0 = time.perf_counter()
    acc = 0
    for r in range(350000):
        fen = sample_fens[r & 3]
        parts = fen.split(" ")
        norm = " ".join(parts[:4])
        h = hash(norm) ^ (r * 2654435761)
        acc = (acc + (h & 0xFFFF)) & 0xFFFFFFFF
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    # Derive realistic multipliers (bounded so calibration noise never produces silly values)
    midrange_mult = max(1.5, min(3.5, round(REF_MIDRANGE_LAPTOP_CALIB_MS / max(elapsed_ms, 1.0), 2)))
    budget_mult = max(3.5, min(8.5, round(REF_BUDGET_LAPTOP_CALIB_MS / max(elapsed_ms, 1.0), 2)))
    worst_mult = round(max(budget_mult * 1.6, 9.0), 2)

    return {
        "calib_ms": round(elapsed_ms, 2),
        "checksum": acc,
        "logical_cores": os.cpu_count() or 1,
        "processor": platform.processor() or "unknown",
        "python_version": platform.python_version(),
        "multipliers": {
            "host": 1.0,
            "midrange_laptop": midrange_mult,
            "budget_laptop": budget_mult,
            "worst_case_throttled": worst_mult,
        },
    }


def classify_ux_feel(ms: float) -> str:
    if ms < UX_THRESHOLDS["SMOOTH"]:
        return "SMOOTH"
    if ms < UX_THRESHOLDS["NOTICEABLE"]:
        return "NOTICEABLE"
    if ms < UX_THRESHOLDS["LAGGY"]:
        return "LAGGY"
    return "FROZEN"


def project_latency(host_ms: float, multipliers: Dict[str, float]) -> Dict[str, Any]:
    out = {}
    for tier, mult in multipliers.items():
        est = round(host_ms * mult, 1)
        out[tier] = {"ms": est, "feel": classify_ux_feel(est)}
    return out


# ---------------------------------------------------------------------------
# Sandbox Isolation & Synthetic Repertoire Builder
# ---------------------------------------------------------------------------

def _install_sandbox_user_dir(sandbox_dir: str) -> None:
    """
    Redirects Opening Fenix's user data directory to `sandbox_dir` BEFORE
    MainWindow/RepertoireManager/TrainingManager are imported.
    """
    os.makedirs(os.path.join(sandbox_dir, "repertoires"), exist_ok=True)
    os.makedirs(os.path.join(sandbox_dir, "profiles"), exist_ok=True)
    os.makedirs(os.path.join(sandbox_dir, "backups"), exist_ok=True)

    import opening_fenix.core.utils as of_utils
    of_utils.get_default_user_dir = lambda: sandbox_dir
    of_utils.get_local_workspace_dir = lambda: sandbox_dir
    of_utils.get_user_dir = lambda: sandbox_dir
    of_utils.get_configured_custom_data_dir = lambda: None
    of_utils.get_custom_data_dir = lambda: None
    of_utils.is_cloud_sync_configured = lambda: False

    try:
        import opening_fenix.core.data_tools as of_dt
        if hasattr(of_dt, "get_user_dir"):
            of_dt.get_user_dir = lambda: sandbox_dir
    except Exception:
        pass


def _generate_synthetic_repertoire(
    db_path: str,
    repo_name: str,
    target_positions: int,
    num_variations: int,
    seed: int,
    user_session,
) -> Dict[str, int]:
    """
    Generates a valid Opening Fenix SQLite repertoire database with legal chess
    positions, variations, comments, levels, and realistic SRS TrainingData.
    """
    import chess
    from opening_fenix.core.db.database import DatabaseManager
    from opening_fenix.core.db.models import (
        Base, Metadata, Position, Move, RepertoireMove, RepertoireLevel,
        TrainingData, UserRepertoireSettings
    )

    if os.path.exists(db_path):
        os.remove(db_path)

    rng = random.Random(seed)
    dbm = DatabaseManager(db_path, base=Base)
    sess = dbm.get_session()
    try:
        # Metadata & Levels
        sess.add_all([
            Metadata(key="color", value="w"),
            Metadata(key="repertoire_name", value=repo_name),
            Metadata(key="author", value="PerfQA"),
            RepertoireLevel(name="Basic", order=1, target_elo=1400),
            RepertoireLevel(name="Intermediate", order=2, target_elo=1800),
            RepertoireLevel(name="Advanced", order=3, target_elo=2200),
        ])
        sess.flush()

        start_board = chess.Board()
        start_fen = start_board.fen()
        pos_by_fen: Dict[str, Position] = {}
        root_pos = Position(fen=start_fen, variation_1="Main", cached_v1="Main", popularity=100000)
        sess.add(root_pos)
        sess.flush()
        pos_by_fen[start_fen] = root_pos

        # BFS-like tree expansion with legal chess moves
        # Each frontier item: (fen, depth, var1, var2)
        frontier: List[Tuple[str, int, str, Optional[str]]] = [(start_fen, 0, "Main", None)]
        edges_seen: set[Tuple[int, str]] = set()
        created_moves: List[Tuple[Move, str, bool]] = []  # (Move, from_fen, is_white_turn)

        var_names = [f"Variation_{i + 1:02d}" for i in range(num_variations)]
        max_depth = 14 if target_positions > 500 else 10

        while len(pos_by_fen) < target_positions and frontier:
            cur_fen, depth, v1, v2 = frontier.pop(0)
            if depth >= max_depth:
                continue

            board = chess.Board(cur_fen)
            legal = list(board.legal_moves)
            if not legal:
                continue

            # White (user) plays 1 main move per position; Black (opponent) branches
            if board.turn == chess.WHITE:
                branch_count = 1 if depth > 0 else min(3, len(legal))
            else:
                branch_count = 3 if depth < 5 else 2
                branch_count = min(branch_count, len(legal))

            # Deterministic preference for natural central/developing moves first
            rng.shuffle(legal)
            chosen = legal[:branch_count]

            from_pos = pos_by_fen[cur_fen]
            for idx, mv in enumerate(chosen):
                if len(pos_by_fen) >= target_positions:
                    break
                uci = mv.uci()
                if (from_pos.id, uci) in edges_seen:
                    continue
                san = board.san(mv)
                board.push(mv)
                next_fen = board.fen()
                board.pop()

                next_v1 = v1
                next_v2 = v2
                if depth == 1:
                    next_v1 = var_names[(len(pos_by_fen) + idx) % len(var_names)]
                elif depth == 3 and next_v2 is None:
                    next_v2 = f"Sub_{idx + 1}"

                to_pos = pos_by_fen.get(next_fen)
                is_new_pos = False
                if to_pos is None:
                    comment = (
                        f"Key thematic idea in {next_v1} at ply {depth + 1}. Watch tactical motifs."
                        if (len(pos_by_fen) % 5 == 0)
                        else None
                    )
                    to_pos = Position(
                        fen=next_fen,
                        comment=comment,
                        variation_1=next_v1 if depth <= 2 else None,
                        variation_2=next_v2 if depth == 3 else None,
                        cached_v1=next_v1,
                        cached_v2=next_v2,
                        popularity=max(10, 50000 // (depth + 1)),
                    )
                    sess.add(to_pos)
                    sess.flush()
                    pos_by_fen[next_fen] = to_pos
                    is_new_pos = True

                move_obj = Move(
                    from_position_id=from_pos.id,
                    to_position_id=to_pos.id,
                    uci=uci,
                    san=san,
                    priority_score=round(max(1.0, 100.0 - depth * 6.0 - idx * 10.0), 2),
                    nag=1 if (depth % 4 == 0 and idx == 0) else 0,
                )
                sess.add(move_obj)
                sess.flush()
                edges_seen.add((from_pos.id, uci))

                lvl = 1 if depth <= 5 else (2 if depth <= 9 else 3)
                sess.add(RepertoireMove(move_id=move_obj.id, level=lvl, is_active=True))
                created_moves.append((move_obj, cur_fen, board.turn == chess.WHITE))

                if is_new_pos:
                    frontier.append((next_fen, depth + 1, next_v1, next_v2))

        sess.commit()

        # Populate realistic SRS TrainingData for white moves (mix of due, new, mastered)
        now = datetime.datetime.now()
        white_moves = [(m, f) for (m, f, is_w) in created_moves if is_w]
        td_rows = []
        for i, (m, from_fen) in enumerate(white_moves):
            bucket = i % 10
            if bucket < 5:
                # Due now (boxes 1-3)
                box = (i % 3) + 1
                next_due = now - datetime.timedelta(hours=(i % 72) + 1)
                td_rows.append(TrainingData(
                    repertoire_name=repo_name,
                    fen=from_fen,
                    move_uci=m.uci,
                    box=box,
                    next_due=next_due,
                    streak=box,
                    last_review=now - datetime.timedelta(days=2),
                ))
            elif bucket < 8:
                # Future mastered (boxes 4-6)
                box = 4 + (i % 3)
                next_due = now + datetime.timedelta(days=10 + (i % 30))
                td_rows.append(TrainingData(
                    repertoire_name=repo_name,
                    fen=from_fen,
                    move_uci=m.uci,
                    box=box,
                    next_due=next_due,
                    streak=box,
                    last_review=now - datetime.timedelta(days=1),
                ))
            # else: bucket 8-9 -> brand new (no TrainingData row yet)

        user_session.bulk_save_objects(td_rows)
        user_session.merge(UserRepertoireSettings(
            repertoire_name=repo_name,
            active_level=3,
            comment_language="en",
            rating=1500.0,
        ))
        user_session.commit()

        return {
            "positions": len(pos_by_fen),
            "moves": len(created_moves),
            "white_moves": len(white_moves),
            "training_rows": len(td_rows),
        }
    finally:
        sess.close()
        dbm.engine.dispose()


def ensure_synthetic_datasets(sandbox_dir: str, rebuild: bool = False) -> Dict[str, Any]:
    """Ensures PerfSmall and PerfLarge exist in `sandbox_dir`."""
    _install_sandbox_user_dir(sandbox_dir)
    from opening_fenix.core.utils import get_repertoire_db_path

    small_db = get_repertoire_db_path(SMALL_REPO_NAME)
    large_db = get_repertoire_db_path(LARGE_REPO_NAME)
    user_db = os.path.join(sandbox_dir, "profiles", f"{PROFILE_NAME}.db")

    marker_path = os.path.join(sandbox_dir, "dataset_meta.json")
    if not rebuild and os.path.exists(marker_path):
        try:
            with open(marker_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
            if meta.get("schema_tag") == DATASET_SCHEMA_TAG:
                if all(os.path.exists(p) for p in (small_db, large_db, user_db)):
                    return meta
        except Exception:
            pass

    if os.path.exists(sandbox_dir):
        shutil.rmtree(sandbox_dir, ignore_errors=True)
    os.makedirs(os.path.join(sandbox_dir, "repertoires"), exist_ok=True)
    os.makedirs(os.path.join(sandbox_dir, "profiles"), exist_ok=True)
    os.makedirs(os.path.dirname(small_db), exist_ok=True)
    os.makedirs(os.path.dirname(large_db), exist_ok=True)

    # Write minimal profile settings so onboarding/tour/update popups never block automation
    settings_path = os.path.join(sandbox_dir, "profiles", f"{PROFILE_NAME}_settings.json")
    with open(settings_path, "w", encoding="utf-8") as f:
        json.dump({
            "ui_language": "en",
            "onboarding_completed": True,
            "tour_completed": True,
            "sound_enabled": False,
            "master_volume": 0,
            "animation_speed": "instant",
            "stop_at_variation_end": False,
            "daily_review_limit": 0,
            "daily_new_limit": 0,
        }, f, indent=2)

    from opening_fenix.core.db.database import DatabaseManager
    from opening_fenix.core.db.models import UserBase

    user_dbm = DatabaseManager(user_db, base=UserBase)
    user_sess = user_dbm.get_session()
    try:
        t0 = time.perf_counter()
        small_stats = _generate_synthetic_repertoire(
            small_db,
            SMALL_REPO_NAME,
            target_positions=160,
            num_variations=5,
            seed=42,
            user_session=user_sess,
        )
        large_stats = _generate_synthetic_repertoire(
            large_db,
            LARGE_REPO_NAME,
            target_positions=4500,
            num_variations=20,
            seed=1337,
            user_session=user_sess,
        )
        build_s = round(time.perf_counter() - t0, 2)
    finally:
        user_sess.close()
        user_dbm.engine.dispose()

    # Keep a clean template copy of the profile DB so every pass starts with identical SRS due cards
    shutil.copy2(user_db, user_db + ".template")

    meta = {
        "schema_tag": DATASET_SCHEMA_TAG,
        "build_seconds": build_s,
        "small": small_stats,
        "large": large_stats,
    }
    with open(marker_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
    return meta


# ---------------------------------------------------------------------------
# SQLite / SQLAlchemy Auditor & Slow-Disk Injector
# ---------------------------------------------------------------------------

class SQLAuditor:
    """Hooks all SQLAlchemy Engines to count queries/commits and optionally inject disk latency."""

    def __init__(self, inject_query_ms: float = 0.0, inject_commit_ms: float = 0.0):
        self.inject_query_ms = inject_query_ms
        self.inject_commit_ms = inject_commit_ms
        self.enabled = False
        self.query_count = 0
        self.commit_count = 0
        self.total_sql_ms = 0.0
        self.sql_samples: Dict[str, List[float]] = {}
        self._installed = False

    def install(self):
        if self._installed:
            return
        from sqlalchemy import event
        from sqlalchemy.engine import Engine

        @event.listens_for(Engine, "before_cursor_execute")
        def _before_exec(conn, cursor, statement, parameters, context, executemany):
            if not self.enabled:
                return
            context._perf_t0 = time.perf_counter()

        @event.listens_for(Engine, "after_cursor_execute")
        def _after_exec(conn, cursor, statement, parameters, context, executemany):
            if not self.enabled:
                return
            if self.inject_query_ms > 0:
                time.sleep(self.inject_query_ms / 1000.0)
            t0 = getattr(context, "_perf_t0", None)
            dt_ms = (time.perf_counter() - t0) * 1000.0 if t0 is not None else 0.0
            self.query_count += 1
            self.total_sql_ms += dt_ms
            norm = " ".join(statement.strip().split())[:120]
            self.sql_samples.setdefault(norm, []).append(dt_ms)

        @event.listens_for(Engine, "commit")
        def _on_commit(conn):
            if not self.enabled:
                return
            self.commit_count += 1
            if self.inject_commit_ms > 0:
                time.sleep(self.inject_commit_ms / 1000.0)

        self._installed = True

    def reset(self):
        self.query_count = 0
        self.commit_count = 0
        self.total_sql_ms = 0.0
        self.sql_samples = {}

    def snapshot(self) -> Dict[str, Any]:
        top_queries = []
        for stmt, times in self.sql_samples.items():
            top_queries.append({
                "statement": stmt,
                "count": len(times),
                "total_ms": round(sum(times), 2),
                "max_ms": round(max(times), 2),
            })
        top_queries.sort(key=lambda x: x["total_ms"], reverse=True)
        return {
            "query_count": self.query_count,
            "commit_count": self.commit_count,
            "total_sql_ms": round(self.total_sql_ms, 2),
            "top_queries": top_queries[:8],
        }


# ---------------------------------------------------------------------------
# Qt Main-Thread Freeze Heartbeat
# ---------------------------------------------------------------------------

class UIFreezeMonitor:
    """Measures main-thread event-loop stalls using a 16ms QTimer."""

    def __init__(self, interval_ms: int = 16):
        from PyQt6.QtCore import QTimer
        self.interval_ms = interval_ms
        self.lags_ms: List[float] = []
        self._last_t: Optional[float] = None
        self._timer = QTimer()
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self._tick)

    def start(self):
        self.lags_ms = []
        self._last_t = time.perf_counter()
        self._timer.start()

    def stop(self) -> Dict[str, Any]:
        self._timer.stop()
        if not self.lags_ms:
            return {"ticks": 0, "max_freeze_ms": 0.0, "p95_lag_ms": 0.0, "stutters_over_33ms": 0, "freezes_over_100ms": 0}
        sorted_lags = sorted(self.lags_ms)
        p95_idx = min(len(sorted_lags) - 1, int(len(sorted_lags) * 0.95))
        return {
            "ticks": len(self.lags_ms),
            "max_freeze_ms": round(max(self.lags_ms), 2),
            "p95_lag_ms": round(sorted_lags[p95_idx], 2),
            "stutters_over_33ms": sum(1 for x in self.lags_ms if x > 33.0),
            "freezes_over_100ms": sum(1 for x in self.lags_ms if x > 100.0),
        }

    def _tick(self):
        now = time.perf_counter()
        if self._last_t is not None:
            delta_ms = (now - self._last_t) * 1000.0
            lag = max(0.0, delta_ms - self.interval_ms)
            self.lags_ms.append(lag)
        self._last_t = now


def _extract_profile_hotspots(profiler: cProfile.Profile, top_n: int = 10) -> List[Dict[str, Any]]:
    stats = pstats.Stats(profiler)
    rows = []
    for (filename, lineno, funcname), (cc, nc, tt, ct, _callers) in stats.stats.items():
        norm_file = filename.replace("\\", "/")
        is_app = "opening_fenix" in norm_file
        if not is_app and ct < 0.02:
            continue
        short_file = norm_file.split("opening_fenix/")[-1] if is_app else os.path.basename(norm_file)
        rows.append({
            "file": ("opening_fenix/" + short_file) if is_app else short_file,
            "line": lineno,
            "function": funcname,
            "calls": nc,
            "own_ms": round(tt * 1000.0, 2),
            "cum_ms": round(ct * 1000.0, 2),
            "is_app_code": is_app,
        })
    # Prioritize app code hotspots by cumulative time
    app_rows = [r for r in rows if r["is_app_code"]]
    app_rows.sort(key=lambda r: r["cum_ms"], reverse=True)
    return app_rows[:top_n]


def _percentile(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, int(math.ceil((pct / 100.0) * len(s))) - 1)
    return s[max(0, idx)]


# ---------------------------------------------------------------------------
# Worker: Runs the Real PyQt6 Training Mode Suite
# ---------------------------------------------------------------------------

def _run_worker(
    pass_name: str,
    moves_per_repo: int,
    inject_query_ms: float,
    inject_commit_ms: float,
    capture_profile: bool,
    out_json_path: str,
) -> int:
    sys.path.insert(0, PROJECT_ROOT)
    _install_sandbox_user_dir(SANDBOX_ROOT)

    # Use native Qt with WA_DontShowOnScreen (matching visual-qa)
    os.environ.pop("QT_QPA_PLATFORM", None)
    os.environ["OPENING_FENIX_EMULATE_SCREEN"] = "1080p_laptop"

    # Install SQL auditor before engines are created
    sql_auditor = SQLAuditor(inject_query_ms=inject_query_ms, inject_commit_ms=inject_commit_ms)
    sql_auditor.install()

    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtCore import Qt
    import chess

    from opening_fenix.gui.scaling import set_emulation_profile, get_available_geometry
    from opening_fenix.gui.styles import setup_light_palette
    import opening_fenix.gui.main_window as mw_mod
    from opening_fenix.gui.main_window import MainWindow

    # Disable network update checks & tour popups during perf benchmarking
    MainWindow.check_for_updates = lambda self: None
    MainWindow.check_for_onboarding = lambda self: None
    MainWindow._start_background_workers = lambda self: None
    MainWindow.play_sound = lambda self, name: None

    set_emulation_profile("1080p_laptop")
    avail_w, avail_h = get_available_geometry()

    app = QApplication.instance() or QApplication(sys.argv)
    setup_light_palette(app)

    def pump_events(duration_ms: float = 30.0):
        t_end = time.perf_counter() + (duration_ms / 1000.0)
        while time.perf_counter() < t_end:
            app.processEvents()
            time.sleep(0.004)

    def wait_until_ready(win: MainWindow, timeout_ms: float = 2000.0):
        t_end = time.perf_counter() + (timeout_ms / 1000.0)
        while time.perf_counter() < t_end:
            app.processEvents()
            if getattr(win.board_widget, "is_animating", False):
                win.skip_all_animations()
            if win.button_state in ("waiting_for_move", "show_solution_prompt") and win.current_move_obj is not None:
                return True
            time.sleep(0.005)
        return False

    results: Dict[str, Any] = {
        "pass_name": pass_name,
        "inject_query_ms": inject_query_ms,
        "inject_commit_ms": inject_commit_ms,
        "scenarios": {},
        "hotspots": {},
        "memory": {},
    }

    # --- 1. Cold Startup ---
    sql_auditor.reset()
    sql_auditor.enabled = True
    t0 = time.perf_counter()
    win = MainWindow(PROFILE_NAME)
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    win.resize(avail_w, avail_h)
    win.show()
    app.processEvents()
    startup_ms = (time.perf_counter() - t0) * 1000.0
    sql_auditor.enabled = False
    rss_start, peak_start = get_process_memory_mb()
    results["scenarios"]["cold_startup"] = {
        "duration_ms": round(startup_ms, 2),
        "sql": sql_auditor.snapshot(),
        "rss_mb": rss_start,
    }

    # Ensure instant animations & auto-continue for deterministic move timing
    if hasattr(win.training_manager, "set_setting"):
        win.training_manager.set_setting("animation_speed", "instant")
        win.training_manager.set_setting("stop_at_variation_end", False)
    elif hasattr(win.training_manager, "settings") and isinstance(win.training_manager.settings, dict):
        win.training_manager.settings["animation_speed"] = "instant"
        win.training_manager.settings["stop_at_variation_end"] = False
        if hasattr(win.training_manager, "save_settings"):
            win.training_manager.save_settings()
    pump_events(60)

    def run_repo_suite(repo_name: str, label: str, do_profile: bool):
        freeze_mon = UIFreezeMonitor(interval_ms=16)

        # --- Repertoire Switch & First Challenge ---
        sql_auditor.reset()
        sql_auditor.enabled = True
        prof_switch = cProfile.Profile() if do_profile else None
        freeze_mon.start()
        if prof_switch:
            prof_switch.enable()
        t_sw0 = time.perf_counter()
        win.change_repertoire(repo_name, reset_filter=True, refresh_buttons=True, clear_persistent_stats=True)
        app.processEvents()
        win.training_mode = "due"
        win.load_next_challenge()
        wait_until_ready(win, timeout_ms=2500.0)
        switch_ms = (time.perf_counter() - t_sw0) * 1000.0
        if prof_switch:
            prof_switch.disable()
        switch_freeze = freeze_mon.stop()
        sql_auditor.enabled = False

        results["scenarios"][f"repo_switch_{label}"] = {
            "duration_ms": round(switch_ms, 2),
            "ui_freeze": switch_freeze,
            "sql": sql_auditor.snapshot(),
        }
        if prof_switch:
            results["hotspots"][f"repo_switch_{label}"] = _extract_profile_hotspots(prof_switch)

        # --- Rapid Training Move Loop ---
        move_latencies: List[float] = []
        moves_completed = 0
        wrong_moves_tested = 0

        sql_auditor.reset()
        sql_auditor.enabled = True
        prof_moves = cProfile.Profile() if do_profile else None
        freeze_mon.start()
        if prof_moves:
            prof_moves.enable()

        for step in range(moves_per_repo):
            if win.current_move_obj is None or win.button_state == "start":
                # Switch to 'new' mode if 'due' ran out
                if win.training_mode == "due":
                    win.training_mode = "new"
                win.load_next_challenge()
                if not wait_until_ready(win, timeout_ms=1500.0):
                    break

            cur_mv = win.current_move_obj
            if cur_mv is None:
                break

            t_m0 = time.perf_counter()
            # Every 7th move, simulate a wrong move + solution reveal + correct move
            if step % 7 == 6:
                board = win.board_widget.board
                wrong_mv = None
                for cand in board.legal_moves:
                    if cand.uci() != cur_mv.uci:
                        wrong_mv = cand
                        break
                if wrong_mv is not None:
                    win.check_user_move(wrong_mv)
                    app.processEvents()
                    if win.button_state == "show_solution_prompt":
                        win.on_smart_click()  # Reveal solution arrow
                        app.processEvents()
                    wrong_moves_tested += 1

            correct_mv = chess.Move.from_uci(cur_mv.uci)
            win.check_user_move(correct_mv)
            app.processEvents()

            # Flush deferred stats & skip animation to measure actual synchronous + immediate work
            if getattr(win.board_widget, "is_animating", False):
                win.skip_all_animations()
            win._flush_pending_stats()
            app.processEvents()

            # If auto-continue timer was scheduled, trigger it immediately for continuous throughput
            if win._auto_continue_timer.isActive():
                win._auto_continue_timer.stop()
                win._on_auto_continue_timeout()
                if getattr(win.board_widget, "is_animating", False):
                    win.skip_all_animations()
                app.processEvents()

            dt_ms = (time.perf_counter() - t_m0) * 1000.0
            move_latencies.append(dt_ms)
            moves_completed += 1

        # Trigger deferred DB commit flush at end of burst
        win._flush_db_commits()
        app.processEvents()

        if prof_moves:
            prof_moves.disable()
        moves_freeze = freeze_mon.stop()
        sql_auditor.enabled = False
        sql_snap = sql_auditor.snapshot()

        denom = max(1, moves_completed)
        results["scenarios"][f"training_moves_{label}"] = {
            "moves_completed": moves_completed,
            "wrong_moves_tested": wrong_moves_tested,
            "mean_ms": round(statistics.mean(move_latencies), 2) if move_latencies else 0.0,
            "p95_ms": round(_percentile(move_latencies, 95), 2) if move_latencies else 0.0,
            "max_ms": round(max(move_latencies), 2) if move_latencies else 0.0,
            "ui_freeze": moves_freeze,
            "sql": sql_snap,
            "sql_queries_per_move": round(sql_snap["query_count"] / denom, 2),
            "sql_commits_per_move": round(sql_snap["commit_count"] / denom, 2),
        }
        if prof_moves:
            results["hotspots"][f"training_moves_{label}"] = _extract_profile_hotspots(prof_moves)

    # Run Small then Large repertoire
    run_repo_suite(SMALL_REPO_NAME, "small", do_profile=False)
    run_repo_suite(LARGE_REPO_NAME, "large", do_profile=capture_profile)

    # --- Stats Recalculation & Mode Toggle Stress on Large Repertoire ---
    freeze_mon = UIFreezeMonitor(interval_ms=16)
    sql_auditor.reset()
    sql_auditor.enabled = True
    freeze_mon.start()
    t_st0 = time.perf_counter()
    win._do_update_stats_display(allow_stale_cache=False)
    app.processEvents()
    win.toggle_learning_mode()
    app.processEvents()
    win.toggle_learning_mode()
    app.processEvents()
    stats_ms = (time.perf_counter() - t_st0) * 1000.0
    stats_freeze = freeze_mon.stop()
    sql_auditor.enabled = False

    results["scenarios"]["stats_and_toggle_large"] = {
        "duration_ms": round(stats_ms, 2),
        "ui_freeze": stats_freeze,
        "sql": sql_auditor.snapshot(),
    }

    # --- Piece Animation Smoothness & FPS Benchmark (Large Repertoire) ---
    # Re-enable real piece animations and measure actual paintEvent + frame intervals.
    if hasattr(win.training_manager, "set_setting"):
        win.training_manager.set_setting("animation_speed", "normal")
    elif hasattr(win.training_manager, "settings") and isinstance(win.training_manager.settings, dict):
        win.training_manager.settings["animation_speed"] = "normal"

    bw = win.board_widget
    orig_paint = bw.paintEvent
    orig_tick = bw._on_precise_anim_tick
    anim_paint_ms: List[float] = []
    anim_frame_gaps_ms: List[float] = []
    anim_slide_fps: List[float] = []
    _cur_slide_ticks: List[float] = []
    _was_animating = [False]

    def _instrumented_paint(event):
        t_p0 = time.perf_counter()
        res = orig_paint(event)
        dt_p = (time.perf_counter() - t_p0) * 1000.0
        if getattr(bw, "is_animating", False):
            anim_paint_ms.append(dt_p)
        return res

    def _instrumented_tick():
        was_anim = bool(getattr(bw, "is_animating", False))
        t_now = time.perf_counter()
        if was_anim:
            if not _was_animating[0]:
                _cur_slide_ticks.clear()
                _was_animating[0] = True
            _cur_slide_ticks.append(t_now)
        orig_tick()
        # Under WA_DontShowOnScreen, Qt may skip coalesced update() repaints; force a real
        # paint via grab() on the animating dirty rect so QPainter/snapshot cost is genuinely measured.
        if getattr(bw, "is_animating", False):
            bw.grab()
        elif _was_animating[0]:
            _was_animating[0] = False
            if len(_cur_slide_ticks) >= 2:
                gaps = [(_cur_slide_ticks[i] - _cur_slide_ticks[i - 1]) * 1000.0 for i in range(1, len(_cur_slide_ticks))]
                anim_frame_gaps_ms.extend(gaps)
                span_s = _cur_slide_ticks[-1] - _cur_slide_ticks[0]
                if span_s > 0.01:
                    anim_slide_fps.append(len(gaps) / span_s)
            _cur_slide_ticks.clear()

    bw.paintEvent = _instrumented_paint
    bw._on_precise_anim_tick = _instrumented_tick
    try:
        # Disconnect/reconnect timer to instrumented tick
        try:
            bw.precise_anim_timer.timeout.disconnect()
        except Exception:
            pass
        bw.precise_anim_timer.timeout.connect(_instrumented_tick)

        anim_moves_target = 8
        anim_moves_done = 0
        for _ in range(anim_moves_target):
            if win.current_move_obj is None or win.button_state == "start":
                win.load_next_challenge()
            # Wait for any lead-in animation to finish naturally (no skip!)
            t_lim = time.perf_counter() + 3.0
            while time.perf_counter() < t_lim:
                app.processEvents()
                if not getattr(bw, "is_animating", False) and win.button_state in ("waiting_for_move", "show_solution_prompt") and win.current_move_obj is not None:
                    break
                time.sleep(0.002)

            if win.current_move_obj is None:
                break
            mv = chess.Move.from_uci(win.current_move_obj.uci)
            win.check_user_move(mv)
            app.processEvents()

            # Let the response / next-challenge animation play out naturally
            t_lim = time.perf_counter() + 3.0
            while time.perf_counter() < t_lim:
                app.processEvents()
                if win._auto_continue_timer.isActive():
                    win._auto_continue_timer.stop()
                    win._on_auto_continue_timeout()
                if not getattr(bw, "is_animating", False) and win.button_state in ("waiting_for_move", "start"):
                    break
                time.sleep(0.002)
            anim_moves_done += 1
    finally:
        bw.paintEvent = orig_paint
        bw._on_precise_anim_tick = orig_tick
        try:
            bw.precise_anim_timer.timeout.disconnect()
            bw.precise_anim_timer.timeout.connect(orig_tick)
        except Exception:
            pass

    dropped_33 = sum(1 for g in anim_frame_gaps_ms if g > 33.3)
    total_gaps = len(anim_frame_gaps_ms)
    results["scenarios"]["animation_smoothness_large"] = {
        "moves_animated": anim_moves_done,
        "slides_measured": len(anim_slide_fps),
        "total_frames": total_gaps,
        "avg_fps": round(statistics.mean(anim_slide_fps), 1) if anim_slide_fps else 0.0,
        "mean_frame_gap_ms": round(statistics.mean(anim_frame_gaps_ms), 2) if anim_frame_gaps_ms else 0.0,
        "p95_frame_gap_ms": round(_percentile(anim_frame_gaps_ms, 95), 2) if anim_frame_gaps_ms else 0.0,
        "max_frame_gap_ms": round(max(anim_frame_gaps_ms), 2) if anim_frame_gaps_ms else 0.0,
        "dropped_frames_over_33ms": dropped_33,
        "frame_drop_pct": round((dropped_33 / total_gaps) * 100.0, 1) if total_gaps else 0.0,
        "mean_paint_ms": round(statistics.mean(anim_paint_ms), 2) if anim_paint_ms else 0.0,
        "max_paint_ms": round(max(anim_paint_ms), 2) if anim_paint_ms else 0.0,
    }

    rss_end, peak_end = get_process_memory_mb()
    results["memory"] = {
        "after_startup_rss_mb": rss_start,
        "after_suite_rss_mb": rss_end,
        "peak_rss_mb": peak_end,
        "rss_delta_mb": round(rss_end - rss_start, 2),
    }

    # Clean shutdown
    try:
        win._flush_db_commits()
        win.close()
        app.processEvents()
    except Exception:
        pass

    os.makedirs(os.path.dirname(out_json_path), exist_ok=True)
    with open(out_json_path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    return 0


# ---------------------------------------------------------------------------
# Orchestrator: Multi-Pass Execution, Analysis, Regression Diff & Report
# ---------------------------------------------------------------------------

def _run_subprocess_pass(
    pass_name: str,
    moves_per_repo: int,
    inject_query_ms: float = 0.0,
    inject_commit_ms: float = 0.0,
    capture_profile: bool = False,
    throttle_cores: Optional[int] = None,
    throttle_single_core_pct: Optional[float] = None,
) -> Dict[str, Any]:
    out_path = os.path.join(OUTPUT_ROOT, f"_pass_{pass_name}.json")
    if os.path.exists(out_path):
        os.remove(out_path)

    # Restore fresh profile DB from template before each pass so SRS due counts are 100% deterministic
    user_db = os.path.join(SANDBOX_ROOT, "profiles", f"{PROFILE_NAME}.db")
    tpl_db = user_db + ".template"
    if os.path.exists(tpl_db):
        for suffix in ("", "-wal", "-shm"):
            p = user_db + suffix
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        shutil.copy2(tpl_db, user_db)

    cmd = [
        sys.executable,
        os.path.abspath(__file__),
        "--worker",
        "--pass-name", pass_name,
        "--moves-per-repo", str(moves_per_repo),
        "--inject-query-ms", str(inject_query_ms),
        "--inject-commit-ms", str(inject_commit_ms),
        "--worker-out", out_path,
    ]
    if capture_profile:
        cmd.append("--capture-profile")

    t0 = time.perf_counter()
    throttle_meta = None
    if throttle_cores is not None and throttle_single_core_pct is not None:
        rc, stdout, stderr, throttle_meta = run_with_windows_throttle(
            cmd,
            num_cores=throttle_cores,
            target_single_core_pct=throttle_single_core_pct,
            timeout_s=360,
        )
    else:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240, encoding="utf-8", errors="replace")
        rc, stdout, stderr = proc.returncode, proc.stdout, proc.stderr

    wall_s = round(time.perf_counter() - t0, 2)
    if rc != 0 or not os.path.exists(out_path):
        return {
            "pass_name": pass_name,
            "error": f"Worker exited with code {rc}",
            "stderr_tail": (stderr or "")[-1200:],
            "wall_seconds": wall_s,
            "throttle": throttle_meta,
        }

    with open(out_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    data["wall_seconds"] = wall_s
    if throttle_meta is not None:
        data["throttle"] = throttle_meta
    try:
        os.remove(out_path)
    except OSError:
        pass
    return data


def _extract_summary_metrics(passes: Dict[str, Any]) -> Dict[str, float]:
    """Extracts flat key metrics for baseline comparison."""
    base = passes.get("baseline", {}).get("scenarios", {})
    sd = passes.get("slow_disk", {}).get("scenarios", {})
    th = passes.get("throttled_budget_2core", {}).get("scenarios", {})
    mem = passes.get("baseline", {}).get("memory", {})

    metrics = {
        "cold_startup_ms": base.get("cold_startup", {}).get("duration_ms", 0.0),
        "repo_switch_small_ms": base.get("repo_switch_small", {}).get("duration_ms", 0.0),
        "repo_switch_large_ms": base.get("repo_switch_large", {}).get("duration_ms", 0.0),
        "move_p95_small_ms": base.get("training_moves_small", {}).get("p95_ms", 0.0),
        "move_p95_large_ms": base.get("training_moves_large", {}).get("p95_ms", 0.0),
        "move_max_freeze_large_ms": base.get("training_moves_large", {}).get("ui_freeze", {}).get("max_freeze_ms", 0.0),
        "sql_queries_per_move_large": base.get("training_moves_large", {}).get("sql_queries_per_move", 0.0),
        "sql_commits_per_move_large": base.get("training_moves_large", {}).get("sql_commits_per_move", 0.0),
        "stats_toggle_large_ms": base.get("stats_and_toggle_large", {}).get("duration_ms", 0.0),
        "anim_avg_fps": base.get("animation_smoothness_large", {}).get("avg_fps", 0.0),
        "anim_max_frame_gap_ms": base.get("animation_smoothness_large", {}).get("max_frame_gap_ms", 0.0),
        "anim_mean_paint_ms": base.get("animation_smoothness_large", {}).get("mean_paint_ms", 0.0),
        "anim_frame_drop_pct": base.get("animation_smoothness_large", {}).get("frame_drop_pct", 0.0),
        "peak_ram_mb": mem.get("peak_rss_mb", 0.0),
    }
    if sd:
        metrics["slow_disk_move_p95_large_ms"] = sd.get("training_moves_large", {}).get("p95_ms", 0.0)
        metrics["slow_disk_repo_switch_large_ms"] = sd.get("repo_switch_large", {}).get("duration_ms", 0.0)
    if th:
        metrics["throttled_move_p95_large_ms"] = th.get("training_moves_large", {}).get("p95_ms", 0.0)
        metrics["throttled_max_freeze_large_ms"] = th.get("training_moves_large", {}).get("ui_freeze", {}).get("max_freeze_ms", 0.0)
        metrics["throttled_anim_avg_fps"] = th.get("animation_smoothness_large", {}).get("avg_fps", 0.0)
        metrics["throttled_anim_max_gap_ms"] = th.get("animation_smoothness_large", {}).get("max_frame_gap_ms", 0.0)
        metrics["throttled_anim_drop_pct"] = th.get("animation_smoothness_large", {}).get("frame_drop_pct", 0.0)
    return metrics


def _evaluate_findings(
    summary: Dict[str, float],
    calibration: Dict[str, Any],
    passes: Dict[str, Any],
    regression_diff: Optional[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    mults = calibration["multipliers"]
    budget_mult = mults["budget_laptop"]

    def add(severity: str, category: str, title: str, detail: str):
        findings.append({"severity": severity, "category": category, "title": title, "detail": detail})

    # 1. Cold Startup
    est_startup = summary["cold_startup_ms"] * budget_mult
    if est_startup > BUDGETS["cold_startup_ms_budget_laptop"]:
        add("WARNING", "startup", "Slow projected startup on budget laptop",
            f"Host: {summary['cold_startup_ms']} ms -> Budget laptop est: {est_startup:.0f} ms (budget: {BUDGETS['cold_startup_ms_budget_laptop']:.0f} ms).")

    # 2. Large Repertoire Switch
    est_switch = summary["repo_switch_large_ms"] * budget_mult
    if est_switch > BUDGETS["repo_switch_large_ms_budget_laptop"] * 2:
        add("CRITICAL", "repertoire_load", "Large repertoire load will freeze budget laptops",
            f"Host: {summary['repo_switch_large_ms']} ms -> Budget laptop est: {est_switch:.0f} ms.")
    elif est_switch > BUDGETS["repo_switch_large_ms_budget_laptop"]:
        add("WARNING", "repertoire_load", "Large repertoire load is slow on budget laptops",
            f"Host: {summary['repo_switch_large_ms']} ms -> Budget laptop est: {est_switch:.0f} ms.")

    # 3. Move p95 Latency (Projected Budget Laptop)
    est_move = summary["move_p95_large_ms"] * budget_mult
    if est_move >= UX_THRESHOLDS["LAGGY"]:
        add("CRITICAL", "training_moves", "Training moves will feel frozen/laggy on budget laptops",
            f"Large repo move p95 = {summary['move_p95_large_ms']} ms on host -> ~{est_move:.0f} ms ({classify_ux_feel(est_move)}) on budget laptop.")
    elif est_move >= BUDGETS["move_p95_ms_budget_laptop"]:
        add("WARNING", "training_moves", "Training moves may feel sluggish on budget laptops",
            f"Large repo move p95 = {summary['move_p95_large_ms']} ms on host -> ~{est_move:.0f} ms ({classify_ux_feel(est_move)}) on budget laptop.")

    # 4. Main-Thread UI Freeze
    est_freeze = summary["move_max_freeze_large_ms"] * budget_mult
    if est_freeze >= UX_THRESHOLDS["LAGGY"]:
        add("CRITICAL", "ui_freeze", "Severe UI main-thread freeze during training",
            f"Max event-loop stall = {summary['move_max_freeze_large_ms']} ms on host -> ~{est_freeze:.0f} ms on budget laptop.")
    elif est_freeze >= BUDGETS["max_ui_freeze_ms_budget_laptop"]:
        add("WARNING", "ui_freeze", "Noticeable UI stutter during training on slower PCs",
            f"Max event-loop stall = {summary['move_max_freeze_large_ms']} ms on host -> ~{est_freeze:.0f} ms on budget laptop.")

    # 5. SQLite Query & Commit Density
    qpm = summary["sql_queries_per_move_large"]
    if qpm >= BUDGETS["sql_queries_per_move_crit"]:
        add("CRITICAL", "sqlite_io", "Excessive SQL queries per training move (N+1 risk)",
            f"{qpm} SQL queries/move on Large repertoire (budget < {BUDGETS['sql_queries_per_move_warn']}). Slow disks will crawl.")
    elif qpm >= BUDGETS["sql_queries_per_move_warn"]:
        add("WARNING", "sqlite_io", "Elevated SQL queries per training move",
            f"{qpm} SQL queries/move on Large repertoire (budget < {BUDGETS['sql_queries_per_move_warn']}).")

    cpm = summary["sql_commits_per_move_large"]
    if cpm >= BUDGETS["sql_commits_per_move_crit"]:
        add("CRITICAL", "sqlite_io", "Unbatched SQLite commits per move",
            f"{cpm} commits/move (slow SSD/HDD fsync penalty will be 20x-50x worse than NVMe).")
    elif cpm > BUDGETS["sql_commits_per_move_warn"]:
        add("WARNING", "sqlite_io", "Multiple SQLite commits per move",
            f"{cpm} commits/move (consider deferring/batching writes).")

    # 6. Slow-Disk Pass Check
    sd_move = summary.get("slow_disk_move_p95_large_ms", 0.0)
    if sd_move >= UX_THRESHOLDS["LAGGY"]:
        add("CRITICAL", "slow_disk", "Slow-disk simulation caused severe move lag",
            f"With simulated slow-disk latency, Large repo move p95 jumped to {sd_move} ms (vs {summary['move_p95_large_ms']} ms baseline).")
    elif sd_move >= UX_THRESHOLDS["NOTICEABLE"] and sd_move > summary["move_p95_large_ms"] * 2.0:
        add("WARNING", "slow_disk", "Noticeable slow-disk sensitivity during training moves",
            f"With simulated slow-disk latency, Large repo move p95 jumped to {sd_move} ms (vs {summary['move_p95_large_ms']} ms baseline).")

    # 7. Real OS-Throttled Pass Check
    th_freeze = summary.get("throttled_max_freeze_large_ms", 0.0)
    if th_freeze >= UX_THRESHOLDS["LAGGY"]:
        add("CRITICAL", "throttled_cpu", "Real 2-core CPU throttling caused UI freeze",
            f"Under Windows Job Object 2-core throttle, max UI freeze hit {th_freeze} ms.")
    elif th_freeze >= UX_THRESHOLDS["NOTICEABLE"]:
        add("WARNING", "throttled_cpu", "Real 2-core CPU throttling caused noticeable UI stutter",
            f"Under Windows Job Object 2-core throttle, max UI freeze hit {th_freeze} ms.")

    # 8. Algorithmic Scaling (Small vs Large)
    if summary["move_p95_small_ms"] > 1.0:
        ratio = summary["move_p95_large_ms"] / summary["move_p95_small_ms"]
        if ratio >= BUDGETS["scaling_ratio_crit"]:
            add("CRITICAL", "scaling", "Poor algorithmic scaling between Small and Large repertoires",
                f"Move p95 jumped {ratio:.1f}x ({summary['move_p95_small_ms']} ms -> {summary['move_p95_large_ms']} ms).")
        elif ratio >= BUDGETS["scaling_ratio_warn"]:
            add("WARNING", "scaling", "Sub-optimal scaling between Small and Large repertoires",
                f"Move p95 jumped {ratio:.1f}x ({summary['move_p95_small_ms']} ms -> {summary['move_p95_large_ms']} ms).")

    # 9. RAM Budget (8 GB laptop ceiling)
    ram = summary["peak_ram_mb"]
    if ram >= BUDGETS["peak_ram_mb_crit"]:
        add("CRITICAL", "memory", "High peak RAM usage (swap risk on 8 GB laptops)",
            f"Peak working set: {ram} MB (budget < {BUDGETS['peak_ram_mb_warn']} MB).")
    elif ram >= BUDGETS["peak_ram_mb_warn"]:
        add("WARNING", "memory", "Elevated peak RAM usage",
            f"Peak working set: {ram} MB (budget < {BUDGETS['peak_ram_mb_warn']} MB).")

    # 9b. Animation Smoothness (Host + Throttled 2-core)
    th_fps = summary.get("throttled_anim_avg_fps", 0.0)
    th_gap = summary.get("throttled_anim_max_gap_ms", 0.0)
    th_drop = summary.get("throttled_anim_drop_pct", 0.0)
    if th_fps > 0:
        if th_fps < BUDGETS["anim_fps_crit"] or th_gap >= BUDGETS["anim_max_gap_ms_crit"] or th_drop >= BUDGETS["anim_drop_pct_crit"]:
            add("CRITICAL", "animation", "Piece animations are choppy under 2-core budget laptop throttling",
                f"Throttled animation: {th_fps} FPS, max frame gap {th_gap} ms, {th_drop}% dropped frames (>33ms).")
        elif th_fps < BUDGETS["anim_fps_warn"] or th_gap >= BUDGETS["anim_max_gap_ms_warn"] or th_drop >= BUDGETS["anim_drop_pct_warn"]:
            add("WARNING", "animation", "Piece animations show minor stutter under 2-core throttling",
                f"Throttled animation: {th_fps} FPS, max frame gap {th_gap} ms, {th_drop}% dropped frames (>33ms).")

    # 10. Regression Diff
    if regression_diff:
        for metric, info in regression_diff.items():
            pct = info["delta_pct"]
            if pct >= BUDGETS["regression_pct_crit"]:
                add("CRITICAL", "regression", f"Major regression in {metric}",
                    f"{info['baseline']} -> {info['current']} (+{pct:.1f}%).")
            elif pct >= BUDGETS["regression_pct_warn"]:
                add("WARNING", "regression", f"Performance regression in {metric}",
                    f"{info['baseline']} -> {info['current']} (+{pct:.1f}%).")

    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description="Opening Fenix Training Mode Performance QA Runner")
    parser.add_argument("--mode", choices=["quick", "standard", "deep"], default="standard")
    parser.add_argument("--save-baseline", action="store_true", help="Save this run as baseline.json for future regression checks")
    parser.add_argument("--no-baseline-compare", action="store_true", help="Skip comparing against baseline.json")
    parser.add_argument("--rebuild-datasets", action="store_true", help="Force regenerate synthetic Small/Large repertoires")

    # Internal worker arguments
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--pass-name", default="baseline", help=argparse.SUPPRESS)
    parser.add_argument("--moves-per-repo", type=int, default=30, help=argparse.SUPPRESS)
    parser.add_argument("--inject-query-ms", type=float, default=0.0, help=argparse.SUPPRESS)
    parser.add_argument("--inject-commit-ms", type=float, default=0.0, help=argparse.SUPPRESS)
    parser.add_argument("--capture-profile", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--worker-out", default="", help=argparse.SUPPRESS)

    args = parser.parse_args()

    if args.worker:
        return _run_worker(
            pass_name=args.pass_name,
            moves_per_repo=args.moves_per_repo,
            inject_query_ms=args.inject_query_ms,
            inject_commit_ms=args.inject_commit_ms,
            capture_profile=args.capture_profile,
            out_json_path=args.worker_out,
        )

    os.makedirs(OUTPUT_ROOT, exist_ok=True)
    t_total0 = time.perf_counter()

    print(f"=== Opening Fenix Performance QA (mode={args.mode}) ===")
    print("[1/4] Calibrating host single-core CPU...")
    calibration = calibrate_single_core_cpu()
    mults = calibration["multipliers"]
    print(f"      Host calib={calibration['calib_ms']} ms | cores={calibration['logical_cores']} | "
          f"multipliers: midrange={mults['midrange_laptop']}x, budget={mults['budget_laptop']}x, worst={mults['worst_case_throttled']}x")

    print("[2/4] Preparing isolated synthetic repertoires (PerfSmall & PerfLarge)...")
    sys.path.insert(0, PROJECT_ROOT)
    dataset_meta = ensure_synthetic_datasets(SANDBOX_ROOT, rebuild=args.rebuild_datasets)
    print(f"      PerfSmall: {dataset_meta['small']['positions']} pos / {dataset_meta['small']['moves']} moves | "
          f"PerfLarge: {dataset_meta['large']['positions']} pos / {dataset_meta['large']['moves']} moves")

    moves_map = {"quick": 20, "standard": 30, "deep": 50}
    moves_per_repo = moves_map[args.mode]

    passes: Dict[str, Any] = {}
    print(f"[3/4] Running Training Mode benchmark passes ({moves_per_repo} moves/repo)...")

    print("      -> Pass 1: baseline (uncapped host + cProfile hotspots)...")
    passes["baseline"] = _run_subprocess_pass(
        "baseline", moves_per_repo=moves_per_repo, capture_profile=True
    )

    print("      -> Pass 2: slow_disk (+1.5ms/query, +8ms/commit latency injection)...")
    passes["slow_disk"] = _run_subprocess_pass(
        "slow_disk", moves_per_repo=min(moves_per_repo, 25),
        inject_query_ms=1.5, inject_commit_ms=8.0,
    )

    if args.mode in ("standard", "deep"):
        print("      -> Pass 3: throttled_budget_2core (Windows Job Object: 2 cores, ~25% of 1 core)...")
        passes["throttled_budget_2core"] = _run_subprocess_pass(
            "throttled_budget_2core",
            moves_per_repo=min(moves_per_repo, 25),
            throttle_cores=2,
            throttle_single_core_pct=25.0,
        )

    if args.mode == "deep":
        print("      -> Pass 4: throttled_severe_1core (Windows Job Object: 1 core, ~15% of 1 core)...")
        passes["throttled_severe_1core"] = _run_subprocess_pass(
            "throttled_severe_1core",
            moves_per_repo=20,
            throttle_cores=1,
            throttle_single_core_pct=15.0,
        )

    print("[4/4] Analyzing metrics, Slow-PC projections, and regressions...")
    summary = _extract_summary_metrics(passes)

    # Projections for key interactive metrics
    projections = {
        "cold_startup": project_latency(summary["cold_startup_ms"], mults),
        "repo_switch_large": project_latency(summary["repo_switch_large_ms"], mults),
        "move_p95_small": project_latency(summary["move_p95_small_ms"], mults),
        "move_p95_large": project_latency(summary["move_p95_large_ms"], mults),
        "move_max_freeze_large": project_latency(summary["move_max_freeze_large_ms"], mults),
        "stats_toggle_large": project_latency(summary["stats_toggle_large_ms"], mults),
    }

    # Regression diff against baseline.json
    regression_diff: Optional[Dict[str, Any]] = None
    if not args.no_baseline_compare and os.path.exists(BASELINE_PATH):
        try:
            with open(BASELINE_PATH, "r", encoding="utf-8") as f:
                base_data = json.load(f)
            base_summary = base_data.get("summary_metrics", {})
            regression_diff = {}
            for k, cur_val in summary.items():
                prev_val = base_summary.get(k)
                if prev_val is not None and prev_val > 0.5:
                    delta_pct = round(((cur_val - prev_val) / prev_val) * 100.0, 1)
                    regression_diff[k] = {
                        "baseline": prev_val,
                        "current": cur_val,
                        "delta_pct": delta_pct,
                    }
        except Exception:
            regression_diff = None

    findings = _evaluate_findings(summary, calibration, passes, regression_diff)
    total_wall_s = round(time.perf_counter() - t_total0, 2)

    report = {
        "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
        "mode": args.mode,
        "total_wall_seconds": total_wall_s,
        "calibration": calibration,
        "datasets": dataset_meta,
        "summary_metrics": summary,
        "slow_pc_projections": projections,
        "regression_diff": regression_diff,
        "findings": findings,
        "passes": passes,
    }

    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    if args.save_baseline:
        with open(BASELINE_PATH, "w", encoding="utf-8") as f:
            json.dump({
                "saved_at": report["timestamp"],
                "calibration": calibration,
                "summary_metrics": summary,
            }, f, indent=2)
        print(f"      Saved baseline -> {BASELINE_PATH}")

    # Concise summary to stdout
    failed_passes = [name for name, p in passes.items() if "error" in p]
    if failed_passes:
        print(f"\n[ERROR] Worker passes failed: {', '.join(failed_passes)}", file=sys.stderr)
        for name in failed_passes:
            print(f"  --- {name}: {passes[name].get('error')} ---\n{passes[name].get('stderr_tail', '')}", file=sys.stderr)
        return 1

    crit_n = sum(1 for f in findings if f["severity"] == "CRITICAL")
    warn_n = sum(1 for f in findings if f["severity"] == "WARNING")
    print(f"\n=== Perf QA Complete in {total_wall_s}s | CRITICAL: {crit_n} | WARNING: {warn_n} ===")
    print(f"Report written to: {REPORT_PATH}")
    print(f"  Cold startup:         {summary['cold_startup_ms']} ms (budget laptop est: {projections['cold_startup']['budget_laptop']['ms']} ms)")
    print(f"  Large repo switch:    {summary['repo_switch_large_ms']} ms (budget laptop est: {projections['repo_switch_large']['budget_laptop']['ms']} ms)")
    print(f"  Move p95 (Small/Lrg): {summary['move_p95_small_ms']} ms / {summary['move_p95_large_ms']} ms "
          f"(budget laptop est: {projections['move_p95_large']['budget_laptop']['ms']} ms [{projections['move_p95_large']['budget_laptop']['feel']}])")
    print(f"  Max UI freeze (Lrg):  {summary['move_max_freeze_large_ms']} ms "
          f"(budget laptop est: {projections['move_max_freeze_large']['budget_laptop']['ms']} ms [{projections['move_max_freeze_large']['budget_laptop']['feel']}])")
    print(f"  SQL per move (Lrg):   {summary['sql_queries_per_move_large']} queries / {summary['sql_commits_per_move_large']} commits")
    if "slow_disk_move_p95_large_ms" in summary:
        print(f"  Slow-disk move p95:   {summary['slow_disk_move_p95_large_ms']} ms")
    if "throttled_max_freeze_large_ms" in summary:
        print(f"  Throttled max freeze: {summary['throttled_max_freeze_large_ms']} ms")
    print(f"  Animation (Host):     {summary['anim_avg_fps']} FPS | max gap {summary['anim_max_frame_gap_ms']} ms | "
          f"paint {summary['anim_mean_paint_ms']} ms | drops {summary['anim_frame_drop_pct']}%")
    if "throttled_anim_avg_fps" in summary:
        print(f"  Animation (2-core):   {summary['throttled_anim_avg_fps']} FPS | max gap {summary['throttled_anim_max_gap_ms']} ms | "
              f"drops {summary['throttled_anim_drop_pct']}%")
    print(f"  Peak RAM:             {summary['peak_ram_mb']} MB")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
