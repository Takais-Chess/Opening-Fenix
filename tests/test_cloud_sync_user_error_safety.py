import json
import os
import sqlite3
from unittest.mock import patch

import pytest

from opening_fenix.core.services import cloud_sync_safety as safety
from opening_fenix.core.services.cloud_sync_manager import CloudSyncManager
from opening_fenix.core.services.cloud_sync_service import CloudSyncService
from opening_fenix.core.threads import AutoBackupThread
from opening_fenix.core.utils import get_user_dir, set_custom_data_dir


def _switch_device(monkeypatch, default_dir: str, device_name: str):
    monkeypatch.setattr("opening_fenix.core.utils.get_default_user_dir", lambda: default_dir)
    monkeypatch.setattr("opening_fenix.core.services.cloud_sync_service.get_default_user_dir", lambda: default_dir)
    monkeypatch.setattr("opening_fenix.core.services.cloud_sync_service.get_device_name", lambda: device_name)
    import opening_fenix.core.utils as u
    u._CUSTOM_DATA_DIR_CACHE["key"] = None
    u._CUSTOM_DATA_DIR_CACHE["value"] = None
    u._CUSTOM_DATA_DIR_CACHE["configured_value"] = None


def _create_repo_db(db_path: str, comment_text: str = "V1") -> None:
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS positions (id TEXT PRIMARY KEY, fen TEXT, comment TEXT, level INT, priority REAL)")
    conn.execute("INSERT OR REPLACE INTO metadata VALUES ('name', 'TestRepo')")
    conn.execute(
        "INSERT OR REPLACE INTO positions (id, fen, comment, level, priority) VALUES (?, ?, ?, 1, 1.0)",
        ("pos1", "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", json.dumps({"en": comment_text})),
    )
    conn.commit()
    conn.close()


def _create_profile_db(db_path: str, training_rows=None, settings_rows=None) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS training_data (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            repertoire_name TEXT NOT NULL,
            fen TEXT NOT NULL,
            move_uci TEXT NOT NULL,
            box INTEGER DEFAULT 0,
            next_due TEXT,
            streak INTEGER DEFAULT 0,
            last_review TEXT,
            UNIQUE(repertoire_name, fen, move_uci)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS user_repertoire_settings (
            repertoire_name TEXT PRIMARY KEY,
            active_level INTEGER DEFAULT 1,
            comment_language TEXT DEFAULT 'auto',
            rating REAL DEFAULT 800.0,
            last_rating_update TEXT,
            last_new_count INTEGER DEFAULT 0,
            last_due_count INTEGER DEFAULT 0,
            last_dist_json TEXT,
            stats_updated_at TEXT
        )
        """
    )
    for row in (training_rows or []):
        conn.execute(
            "INSERT OR REPLACE INTO training_data "
            "(repertoire_name, fen, move_uci, box, next_due, streak, last_review) VALUES (?, ?, ?, ?, ?, ?, ?)",
            row,
        )
    for srow in (settings_rows or []):
        conn.execute(
            "INSERT OR REPLACE INTO user_repertoire_settings "
            "(repertoire_name, active_level, comment_language, rating, last_rating_update, "
            "last_new_count, last_due_count, last_dist_json, stats_updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            srow,
        )
    conn.commit()
    conn.close()


def test_cas_blocks_stale_laptop_push_untouched_and_diverged(temp_dir, monkeypatch):
    """Exact user bug: Laptop sleeps with old state, PC trains & pushes, Laptop push MUST NOT overwrite PC."""
    cloud_dir = os.path.join(temp_dir, "Cloud")
    pc_dir = os.path.join(temp_dir, "PC")
    lap_dir = os.path.join(temp_dir, "Laptop")

    # 1. PC seeds profile & repo
    _switch_device(monkeypatch, pc_dir, "DESKTOP-PC")
    set_custom_data_dir(cloud_dir)
    pc_prof = os.path.join(get_user_dir(), "profiles", "Felix.db")
    _create_profile_db(
        pc_prof,
        training_rows=[("1.e4", "fen1", "e2e4", 1, "2026-11-20", 1, "2026-11-18 10:00:00")],
    )
    CloudSyncService.sync_now(direction="push")

    # 2. Laptop pulls V1
    _switch_device(monkeypatch, lap_dir, "LAPTOP")
    set_custom_data_dir(cloud_dir)
    CloudSyncService.sync_now(direction="both")
    lap_prof = os.path.join(get_user_dir(), "profiles", "Felix.db")

    # 3. PC trains a newer move and pushes to cloud
    _switch_device(monkeypatch, pc_dir, "DESKTOP-PC")
    conn = sqlite3.connect(pc_prof)
    conn.execute(
        "INSERT INTO training_data (repertoire_name, fen, move_uci, box, next_due, streak, last_review) "
        "VALUES ('1.e4', 'fen_pc_new', 'g1f3', 3, '2026-12-01', 3, '2026-11-25 20:00:00')"
    )
    conn.commit()
    conn.close()
    res_pc = CloudSyncService.sync_now(direction="push")
    assert "Felix" in res_pc["pushed_profiles"]
    pc_cloud_sha = CloudSyncService.load_manifest(cloud_dir)["profiles"]["Felix"]["sha256"]

    # 4. Laptop wakes up (untouched local) and tries push-only sync -> MUST be blocked & classified remote_newer!
    _switch_device(monkeypatch, lap_dir, "LAPTOP")
    res_lap_push = CloudSyncService.sync_now(direction="push")
    assert "Felix" not in res_lap_push["pushed_profiles"]
    assert any(it["name"] == "Felix" for it in res_lap_push["remote_newer_items"])
    assert CloudSyncService.load_manifest(cloud_dir)["profiles"]["Felix"]["sha256"] == pc_cloud_sha

    # 5. Now Laptop ALSO trains a move locally -> push-only MUST be blocked & classified diverged!
    conn = sqlite3.connect(lap_prof)
    conn.execute(
        "INSERT INTO training_data (repertoire_name, fen, move_uci, box, next_due, streak, last_review) "
        "VALUES ('1.e4', 'fen_lap_new', 'd2d4', 2, '2026-11-28', 2, '2026-11-26 09:00:00')"
    )
    conn.commit()
    conn.close()
    res_lap_div = CloudSyncService.sync_now(direction="push")
    assert "Felix" not in res_lap_div["pushed_profiles"]
    assert any(it["name"] == "Felix" for it in res_lap_div["diverged_items"])
    assert CloudSyncService.load_manifest(cloud_dir)["profiles"]["Felix"]["sha256"] == pc_cloud_sha


def test_file_locked_pull_never_falls_through_to_push(temp_dir, monkeypatch):
    """If pulling a newer cloud item fails with file_locked, Phase 2 must NOT overwrite it in the cloud."""
    cloud_dir = os.path.join(temp_dir, "Cloud")
    pc_dir = os.path.join(temp_dir, "PC")
    lap_dir = os.path.join(temp_dir, "Laptop")

    _switch_device(monkeypatch, pc_dir, "PC")
    set_custom_data_dir(cloud_dir)
    _create_repo_db(os.path.join(get_user_dir(), "repertoires", "Ruy", "Ruy.db"), "V1")
    CloudSyncService.sync_now(direction="push")

    _switch_device(monkeypatch, lap_dir, "LAPTOP")
    set_custom_data_dir(cloud_dir)
    CloudSyncService.sync_now(direction="both")

    # PC updates Ruy to V2
    _switch_device(monkeypatch, pc_dir, "PC")
    _create_repo_db(os.path.join(get_user_dir(), "repertoires", "Ruy", "Ruy.db"), "V2-PC")
    CloudSyncService.sync_now(direction="push")
    v2_sha = CloudSyncService.load_manifest(cloud_dir)["repertoires"]["Ruy"]["sha256"]

    # Laptop fails pull with file_locked -> must NOT push V1 over V2
    _switch_device(monkeypatch, lap_dir, "LAPTOP")
    with patch.object(CloudSyncService, "_extract_repertoire_from_cloud", return_value=(False, "file_locked")):
        res = CloudSyncService.sync_now(direction="both")
    assert "Ruy" not in res["pushed_repertoires"]
    assert CloudSyncService.load_manifest(cloud_dir)["repertoires"]["Ruy"]["sha256"] == v2_sha


def test_auto_backup_thread_does_not_push_to_cloud():
    """AutoBackupThread must only create backups and never perform blind direction='push'."""
    worker = AutoBackupThread()
    with patch("opening_fenix.core.services.maintenance_service.list_all_repertoires", return_value=[{"name": "R1"}]), \
         patch("opening_fenix.core.services.backup_service.create_repertoire_backup"), \
         patch("opening_fenix.core.services.cloud_sync_service.CloudSyncService.sync_now") as mock_sync:
        worker.start()
        assert worker.wait(3000)
    mock_sync.assert_not_called()


def test_auto_clean_active_session_conflict_copies(temp_dir):
    """Harmless active_session (1).json duplicates are auto-removed; real manifest conflicts remain."""
    sync_root = os.path.join(temp_dir, "cloud_sync")
    os.makedirs(sync_root, exist_ok=True)
    for fname in ("active_session.json", "active_session (1).json", "active_session (2).json", "sync_manifest (1).json"):
        with open(os.path.join(sync_root, fname), "w", encoding="utf-8") as f:
            f.write("{}")

    conflicts = CloudSyncService.detect_provider_conflict_files(temp_dir)
    assert "sync_manifest (1).json" in conflicts
    assert "active_session (1).json" not in conflicts
    assert "active_session (2).json" not in conflicts
    assert os.path.isfile(os.path.join(sync_root, "active_session.json"))
    assert not os.path.exists(os.path.join(sync_root, "active_session (1).json"))
    assert not os.path.exists(os.path.join(sync_root, "active_session (2).json"))


def test_profile_cache_only_update_is_not_meaningful_change(temp_dir, monkeypatch):
    """Updating only stats cache columns (last_new_count / last_due_count / stats_updated_at) is ignored."""
    cloud_dir = os.path.join(temp_dir, "Cloud")
    pc_dir = os.path.join(temp_dir, "PC")
    _switch_device(monkeypatch, pc_dir, "PC")
    set_custom_data_dir(cloud_dir)

    prof_db = os.path.join(get_user_dir(), "profiles", "Felix.db")
    _create_profile_db(
        prof_db,
        training_rows=[("1.e4", "fen1", "e2e4", 1, "2026-11-20", 1, "2026-11-18 10:00:00")],
        settings_rows=[("1.e4", 1, "auto", 1200.0, "2026-11-18 10:00:00", 5, 2, "{}", "2026-11-18 10:00:00")],
    )
    CloudSyncService.sync_now(direction="push")
    l_info = CloudSyncService.load_local_state()["profiles"]["Felix"]

    conn = sqlite3.connect(prof_db)
    conn.execute("UPDATE user_repertoire_settings SET last_new_count=99, last_due_count=42, stats_updated_at='2026-12-20'")
    conn.commit()
    conn.close()
    assert safety.has_meaningful_local_changes("profile", "Felix", l_info) is False

    conn = sqlite3.connect(prof_db)
    conn.execute("UPDATE training_data SET box=4 WHERE fen='fen1'")
    conn.commit()
    conn.close()
    assert safety.has_meaningful_local_changes("profile", "Felix", l_info) is True


def test_cloud_history_archive_and_restore(temp_dir, monkeypatch):
    """force_push_item archives the previous cloud snapshot and restore_cloud_history brings it back."""
    cloud_dir = os.path.join(temp_dir, "Cloud")
    pc_dir = os.path.join(temp_dir, "PC")
    lap_dir = os.path.join(temp_dir, "Laptop")

    _switch_device(monkeypatch, pc_dir, "DESKTOP-PC")
    set_custom_data_dir(cloud_dir)
    pc_repo = os.path.join(get_user_dir(), "repertoires", "Caro", "Caro.db")
    _create_repo_db(pc_repo, "PC-ORIGINAL")
    CloudSyncService.sync_now(direction="push")

    _switch_device(monkeypatch, lap_dir, "LAPTOP")
    set_custom_data_dir(cloud_dir)
    lap_repo = os.path.join(get_user_dir(), "repertoires", "Caro", "Caro.db")
    _create_repo_db(lap_repo, "LAPTOP-OVERWRITE")
    ok, _ = CloudSyncService.force_push_item("repertoire", "Caro")
    assert ok is True

    hist = safety.list_cloud_history("repertoire", "Caro", cloud_dir)
    assert len(hist) >= 1
    assert hist[0]["updated_by"] == "DESKTOP-PC"

    ok_r, _ = safety.restore_cloud_history("repertoire", "Caro", hist[0]["path"])
    assert ok_r is True
    ok_pull, _ = CloudSyncService.force_pull_item("repertoire", "Caro")
    assert ok_pull is True

    conn = sqlite3.connect(lap_repo)
    comment = conn.execute("SELECT comment FROM positions WHERE id='pos1'").fetchone()[0]
    conn.close()
    assert "PC-ORIGINAL" in comment


def test_pending_resolution_queue_and_heartbeat_respects_other_lock(temp_dir, monkeypatch):
    """Pending resolutions apply cleanly; heartbeat refuses to overwrite another device's fresh lock."""
    cloud_dir = os.path.join(temp_dir, "Cloud")
    pc_dir = os.path.join(temp_dir, "PC")
    lap_dir = os.path.join(temp_dir, "Laptop")

    _switch_device(monkeypatch, pc_dir, "DESKTOP-PC")
    set_custom_data_dir(cloud_dir)
    CloudSyncService.acquire_session_lock(cloud_dir)
    _create_profile_db(
        os.path.join(get_user_dir(), "profiles", "Felix.db"),
        training_rows=[("1.e4", "fen_pc", "e2e4", 2, "2026-12-01", 2, "2026-11-25 10:00:00")],
    )
    CloudSyncService.sync_now(direction="push")
    pc_sha = CloudSyncService.load_manifest(cloud_dir)["profiles"]["Felix"]["sha256"]

    # Laptop heartbeat MUST NOT overwrite PC's active session lock
    _switch_device(monkeypatch, lap_dir, "LAPTOP")
    set_custom_data_dir(cloud_dir)
    assert CloudSyncService.update_session_heartbeat(cloud_dir) is False
    assert CloudSyncService.check_other_active_session(cloud_dir)["device_name"] == "DESKTOP-PC"

    # Laptop queues merge resolution and applies it cleanly
    _create_profile_db(
        os.path.join(get_user_dir(), "profiles", "Felix.db"),
        training_rows=[("1.e4", "fen_lap", "d2d4", 3, "2026-12-02", 3, "2026-11-26 10:00:00")],
    )
    safety.queue_pending_resolution("profile", "Felix", safety.RESOLUTION_MERGE, cloud_sha=pc_sha)
    assert "profile:Felix" in safety.get_pending_resolutions()

    results = safety.apply_pending_resolutions()
    assert len(results) == 1 and results[0]["ok"] is True
    assert not safety.get_pending_resolutions()

    conn = sqlite3.connect(os.path.join(get_user_dir(), "profiles", "Felix.db"))
    fens = {r[0] for r in conn.execute("SELECT fen FROM training_data").fetchall()}
    conn.close()
    assert {"fen_pc", "fen_lap"}.issubset(fens)


def test_safety_dialogs_and_manager_fencing(qapp):
    """Smoke-test CloudSyncRemoteReloadDialog, CloudSyncDecisionDialog, CloudHistoryDialog & fencing."""
    from opening_fenix.gui.widgets.cloud_sync_widgets import (
        CloudHistoryDialog,
        CloudSyncDecisionDialog,
        CloudSyncRemoteReloadDialog,
    )

    sample_item = {
        "kind": "profile",
        "name": "Felix",
        "key": "profile:Felix",
        "cloud_sha": "abc",
        "cloud_updated_by": "DESKTOP-PC",
        "cloud_updated_at": "2026-12-20T10:00:00",
        "local_device": "LAPTOP",
        "local_modified_at": "2026-12-18T10:00:00",
        "cloud_stats": {"reviews": 50, "last_review": "2026-12-20 09:50:00"},
        "local_stats": {"reviews": 40, "last_review": "2026-12-18 09:50:00"},
    }

    dlg_reload = CloudSyncRemoteReloadDialog([sample_item], context="live")
    assert dlg_reload.reload_accepted is False

    dlg_dec = CloudSyncDecisionDialog([sample_item], context="live")
    assert dlg_dec.choices["profile:Felix"] == safety.RESOLUTION_MERGE

    dlg_hist = CloudHistoryDialog("profile", "Felix")
    assert dlg_hist.restored is False

    mgr = CloudSyncManager.instance()
    mgr.set_fenced(True)
    assert mgr.is_fenced() is True
    mgr.set_fenced(False)
    assert mgr.is_fenced() is False


def test_compute_profile_diff_summary(temp_dir):
    local_db = os.path.join(temp_dir, "local_prof.db")
    cloud_db = os.path.join(temp_dir, "cloud_prof.db")
    _create_profile_db(
        local_db,
        training_rows=[
            ("1.e4", "fen_shared_local_newer", "e2e4", 2, "2026-12-10", 2, "2026-12-21 12:00:00"),
            ("1.e4", "fen_shared_cloud_newer", "g1f3", 1, "2026-12-10", 1, "2026-12-19 08:00:00"),
            ("1.e4", "fen_local_only", "f1c4", 1, "2026-12-10", 1, "2026-12-20 10:00:00"),
        ],
    )
    _create_profile_db(
        cloud_db,
        training_rows=[
            ("1.e4", "fen_shared_local_newer", "e2e4", 1, "2026-12-10", 1, "2026-12-18 09:00:00"),
            ("1.e4", "fen_shared_cloud_newer", "g1f3", 3, "2026-12-15", 3, "2026-12-21 14:00:00"),
            ("1.e4", "fen_cloud_only_1", "d2d4", 1, "2026-12-12", 1, "2026-12-21 13:00:00"),
            ("1.e4", "fen_cloud_only_2", "b1c3", 1, "2026-12-12", 1, "2026-12-21 13:05:00"),
        ],
    )
    diff = safety.compute_profile_diff_summary(local_db, cloud_db)
    assert diff is not None
    assert diff["kind"] == "profile"
    assert diff["local_reviews"] == 3
    assert diff["cloud_reviews"] == 4
    assert diff["only_in_cloud"] == 2
    assert diff["only_in_local"] == 1
    assert diff["newer_in_cloud"] == 1
    assert diff["newer_in_local"] == 1


def _create_full_repo_db(db_path: str, moves_spec, comments_spec) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE positions (id INTEGER PRIMARY KEY, fen TEXT UNIQUE, comment TEXT)")
    conn.execute("CREATE TABLE moves (id INTEGER PRIMARY KEY, from_position_id INTEGER, to_position_id INTEGER, uci TEXT, san TEXT)")
    conn.execute("CREATE TABLE repertoire_moves (id INTEGER PRIMARY KEY, move_id INTEGER, level INTEGER, is_active INTEGER)")
    pos_ids = {}
    for fen, comment in comments_spec.items():
        cur = conn.execute("INSERT INTO positions (fen, comment) VALUES (?, ?)", (fen, comment))
        pos_ids[fen] = cur.lastrowid
    for from_fen, to_fen, uci, level in moves_spec:
        for f in (from_fen, to_fen):
            if f not in pos_ids:
                cur = conn.execute("INSERT INTO positions (fen, comment) VALUES (?, '')", (f,))
                pos_ids[f] = cur.lastrowid
        cur = conn.execute(
            "INSERT INTO moves (from_position_id, to_position_id, uci, san) VALUES (?, ?, ?, ?)",
            (pos_ids[from_fen], pos_ids[to_fen], uci, uci),
        )
        conn.execute(
            "INSERT INTO repertoire_moves (move_id, level, is_active) VALUES (?, ?, 1)",
            (cur.lastrowid, level),
        )
    conn.commit()
    conn.close()


def test_compute_repertoire_diff_summary_moves_and_fallback(temp_dir):
    # Full schema (moves + repertoire_moves)
    local_db = os.path.join(temp_dir, "local_repo.db")
    cloud_db = os.path.join(temp_dir, "cloud_repo.db")
    _create_full_repo_db(
        local_db,
        moves_spec=[
            ("fen0", "fen1", "e2e4", 1),
            ("fen1", "fen2", "e7e5", 1),
            ("fen1", "fen3", "c7c5", 2),  # local only
        ],
        comments_spec={"fen0": "Start", "fen1": "Old comment"},
    )
    _create_full_repo_db(
        cloud_db,
        moves_spec=[
            ("fen0", "fen1", "e2e4", 1),
            ("fen1", "fen2", "e7e5", 2),  # level differs
            ("fen1", "fen4", "e7e6", 1),  # cloud only 1
            ("fen1", "fen5", "c7c6", 3),  # cloud only 2
        ],
        comments_spec={"fen0": "Start", "fen1": "Updated comment"},
    )
    diff = safety.compute_repertoire_diff_summary(local_db, cloud_db)
    assert diff is not None
    assert diff["mode"] == "moves"
    assert diff["local_moves"] == 3
    assert diff["cloud_moves"] == 4
    assert diff["only_in_cloud"] == 2
    assert diff["only_in_local"] == 1
    assert diff["level_diffs"] == 1
    assert diff["comment_diffs"] == 1

    # Minimal positions-only fallback
    min_local = os.path.join(temp_dir, "min_local.db")
    min_cloud = os.path.join(temp_dir, "min_cloud.db")
    _create_repo_db(min_local, comment_text="V1")
    _create_repo_db(min_cloud, comment_text="V2")
    diff_min = safety.compute_repertoire_diff_summary(min_local, min_cloud)
    assert diff_min is not None
    assert diff_min["mode"] == "positions"
    assert diff_min["comment_diffs"] == 1


def test_cloud_sync_manager_wake_jump_reconnect_fencing_and_coalescing(qapp, monkeypatch):
    import time
    from opening_fenix.core.services import cloud_sync_manager as csm_mod
    from opening_fenix.core.services.cloud_sync_manager import CloudSyncManager

    CloudSyncManager.reset_instance()
    mgr = CloudSyncManager.instance()
    try:
        resume_calls = []
        monkeypatch.setattr(mgr, "on_system_resume", lambda settle_ms=3000: resume_calls.append(settle_ms))
        monkeypatch.setattr(csm_mod.CloudSyncService, "is_offline", classmethod(lambda cls: False))
        monkeypatch.setattr(csm_mod.CloudSyncService, "is_configured", classmethod(lambda cls: True))

        # 1. Wall-clock sleep/wake jump (> 300s) triggers on_system_resume, not blind push
        mgr._last_tick_wall = time.time() - 400.0
        mgr._on_heartbeat_tick()
        assert len(resume_calls) == 1

        # 2. Offline -> online transition triggers on_system_resume
        mgr._last_tick_wall = time.time()
        mgr._was_offline = True
        mgr._on_heartbeat_tick()
        assert len(resume_calls) == 2

        # 3. Remote newer fences session and dismissal suppresses duplicates unless force_notify=True
        emitted = []
        mgr.remote_newer_detected.connect(lambda items: emitted.append(items))
        items = [{"key": "repertoire:Italian", "type": "repertoire", "name": "Italian", "cloud_sha": "sha123"}]
        mgr._on_remote_check_result({"remote_newer": items, "conflicts": []})
        assert mgr.is_fenced() is True
        assert len(emitted) == 1

        mgr.dismiss_items(items)
        mgr._on_remote_check_result({"remote_newer": items, "conflicts": []})
        assert len(emitted) == 1  # suppressed

        mgr._on_remote_check_result({"remote_newer": items, "conflicts": [], "force_notify": True})
        assert len(emitted) == 2  # forced

        # 4. Suspend runs flush hooks and stops timers
        flushed = []
        mgr.register_flush_hook(lambda: flushed.append(True))
        mgr._debounce_timer.start(5000)
        mgr._max_wait_timer.start(5000)
        mgr.on_system_suspend()
        assert flushed == [True]
        assert mgr._debounce_timer.isActive() is False
        assert mgr._max_wait_timer.isActive() is False

        # 5. Debounce timeout defers when animation_guard() returns True
        mgr._suspended = False
        mgr.set_fenced(False)
        triggered = []
        monkeypatch.setattr(mgr, "trigger_sync", lambda *a, **k: triggered.append(True))
        mgr.set_animation_guard(lambda: True)
        mgr._on_debounce_timeout()
        assert triggered == []
        assert mgr._debounce_timer.isActive() is True
    finally:
        CloudSyncManager.reset_instance()
