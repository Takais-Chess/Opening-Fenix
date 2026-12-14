import hashlib
import json
import os
import sqlite3
import pytest

from opening_fenix.core.db.database import DatabaseManager
from opening_fenix.core.db.models import Base, Position, RepertoireLevel, LichessData, Metadata
from opening_fenix.core.services.repertoire_core_service import (
    get_repertoire_card_meta_fast,
    get_repertoire_comment_languages_fast,
    get_repertoire_comment_language_stats_fast,
    get_repertoire_coverage_fast,
    get_repertoire_meta_fast,
    get_repertoire_levels_fast,
    fetch_repertoire_info,
    invalidate_repertoire_levels_cache,
)
from opening_fenix.core.services.analysis_service import get_repertoire_analysis_status
from opening_fenix.core.services.local_ui_cache import invalidate_local_ui_cache
from opening_fenix.core.services import cloud_sync_service as css


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


def _build_sample_repo_db(db_path: str) -> None:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    db = DatabaseManager(db_path, base=Base)
    s = db.get_session()
    s.add(RepertoireLevel(name="Basics", order=1, target_elo=1500))
    fen = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1"
    s.add(Position(fen=fen, comment=json.dumps({"de": "Hallo", "en": "Hello"}), analysis_depth=18))
    s.add(LichessData(fen=fen, elo_range="high", moves_json="{}"))
    s.add(Metadata(key="color", value="w"))
    s.add(Metadata(key="lichess_elo", value="high"))
    s.commit()
    s.close()
    db.close()

    # Normalize to DELETE mode (like a freshly pulled cloud snapshot)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=DELETE;")
    conn.commit()
    conn.close()
    for sc in (db_path + "-wal", db_path + "-shm", db_path + "-journal"):
        if os.path.exists(sc):
            os.remove(sc)


def test_readonly_ui_inspectors_never_mutate_repertoire_db(tmp_path, monkeypatch):
    """
    Viewing repertoire cards, comment languages, coverage, analysis status, or full
    repertoire info via read_only DatabaseManager must NEVER modify the .db file
    (same bytes, same SHA256, same mtime_ns, no -wal sidecar created).
    """
    user_dir = str(tmp_path / "user")
    repo_name = "UntouchedRepo"
    db_path = os.path.join(user_dir, "repertoires", repo_name, f"{repo_name}.db")
    _build_sample_repo_db(db_path)

    monkeypatch.setattr("opening_fenix.core.utils.get_user_dir", lambda: user_dir)
    monkeypatch.setattr("opening_fenix.core.services.local_ui_cache.get_user_dir", lambda: user_dir)
    monkeypatch.setattr("opening_fenix.core.services.repertoire_core_service.get_repertoire_db_path", lambda n: db_path)
    monkeypatch.setattr("opening_fenix.core.services.analysis_service.get_repertoire_db_path", lambda n: db_path)

    invalidate_repertoire_levels_cache(repo_name, clear_comment_languages=True)
    invalidate_local_ui_cache()

    sha_before = _sha256(db_path)
    mtime_before = os.stat(db_path).st_mtime_ns

    # 1. Run all fast readers & UI stats queries
    levels, langs = get_repertoire_card_meta_fast(repo_name)
    assert len(levels) == 1
    assert sorted(langs) == ["de", "en"]

    assert sorted(get_repertoire_comment_languages_fast(repo_name)) == ["de", "en"]
    stats = get_repertoire_comment_language_stats_fast(repo_name)
    assert stats["overall"]["total"] == 1

    meta = get_repertoire_meta_fast(repo_name)
    assert meta.get("color") == "w"
    assert len(get_repertoire_levels_fast(repo_name)) == 1

    cov = get_repertoire_coverage_fast(repo_name)
    assert cov == 100.0

    ana = get_repertoire_analysis_status(repo_name)
    assert ana

    ro_db = DatabaseManager(db_path, read_only=True)
    ro_sess = ro_db.get_session()
    try:
        info = fetch_repertoire_info(ro_sess, repo_name, fast_only=False)
        assert info["coverage_pct"] == 100.0
    finally:
        ro_sess.close()
        ro_db.close()

    # 2. Verify DB file is 100% untouched on disk
    assert _sha256(db_path) == sha_before
    assert os.stat(db_path).st_mtime_ns == mtime_before
    assert not os.path.exists(db_path + "-wal")
    assert not os.path.exists(db_path + "-shm")

    # 3. Verify local-only UI cache file was populated instead
    cache_file = os.path.join(user_dir, "cache", "repertoire_ui_cache.json")
    assert os.path.isfile(cache_file)


def test_cloud_sync_pull_skips_quick_check_for_unchanged_local_dbs(tmp_path, monkeypatch):
    """
    When cloud_sha == local synced_snapshot_sha256 and the local fingerprint matches,
    sync_now(direction='both') skips full PRAGMA quick_check verification on unchanged DBs.
    """
    default_dir = str(tmp_path / "default_app")
    local_dir = str(tmp_path / "local_ws")
    cloud_dir = str(tmp_path / "cloud_drive")
    os.makedirs(default_dir, exist_ok=True)
    os.makedirs(local_dir, exist_ok=True)
    os.makedirs(cloud_dir, exist_ok=True)

    monkeypatch.setattr(css, "get_default_user_dir", lambda: default_dir)
    monkeypatch.setattr(css, "get_local_workspace_dir", lambda: local_dir)
    monkeypatch.setattr(css, "get_custom_data_dir", lambda: cloud_dir)
    monkeypatch.setattr(css, "get_configured_custom_data_dir", lambda: cloud_dir)
    monkeypatch.setattr(css, "is_cloud_sync_configured", lambda: True)
    monkeypatch.setattr(css, "is_cloud_dir_offline", lambda: False)

    repo_name = "FastStartupRepo"
    db_path = os.path.join(local_dir, "repertoires", repo_name, f"{repo_name}.db")
    _build_sample_repo_db(db_path)

    # Initial push so cloud and local_state are in sync
    s1 = css.CloudSyncService.sync_now(direction="both")
    assert repo_name in s1["pushed_repertoires"]

    # Spy on verify_sqlite_db during a second sync where nothing changed
    calls = []
    orig_verify = css.verify_sqlite_db

    def _spy_verify(p):
        calls.append(p)
        return orig_verify(p)

    monkeypatch.setattr(css, "verify_sqlite_db", _spy_verify)

    s2 = css.CloudSyncService.sync_now(direction="both")
    assert s2["pulled_repertoires"] == []
    assert s2["pushed_repertoires"] == []
    assert calls == []
