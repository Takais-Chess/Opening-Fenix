import json

import chess
import pytest

from opening_fenix.core.db.database import DatabaseManager
from opening_fenix.core.db.meta_utils import get_meta, set_meta
from opening_fenix.core.db.models import (
    Position, Move, RepertoireMove, LichessData, MovePriority, Metadata
)
from opening_fenix.core.services.priority_service import (
    calculate_priority_scores, calculate_local_priority_scores,
    sync_move_priorities_to_default_elo,
)
from opening_fenix.core.services.lichess_service import delete_lichess_data
from opening_fenix.core.utils import get_repertoire_db_path, parse_elo_list, serialize_elo_list


def _fen4(board):
    return " ".join(board.fen().split(" ")[:4])


def _build_repo(repo_name):
    """Start -e4(user)-> e4 position; opponent replies e5 / c5. Two Elos disagree on popularity."""
    db = DatabaseManager(get_repertoire_db_path(repo_name))
    session = db.get_session()
    session.add(Metadata(key="color", value="w"))

    b0 = chess.Board()
    b1 = chess.Board(); b1.push_san("e4")
    b2 = b1.copy(); b2.push_san("e5")
    b3 = b1.copy(); b3.push_san("c5")
    pos = [Position(fen=_fen4(b)) for b in (b0, b1, b2, b3)]
    session.add_all(pos)
    session.flush()

    m_e4 = Move(from_position_id=pos[0].id, to_position_id=pos[1].id, uci="e2e4", san="e4")
    m_e5 = Move(from_position_id=pos[1].id, to_position_id=pos[2].id, uci="e7e5", san="e5")
    m_c5 = Move(from_position_id=pos[1].id, to_position_id=pos[3].id, uci="c7c5", san="c5")
    session.add_all([m_e4, m_e5, m_c5])
    session.flush()
    session.add(RepertoireMove(move_id=m_e4.id, is_active=True))

    # "mid": e5 dominates. "high": c5 dominates.
    session.add(LichessData(fen=pos[1].fen, elo_range="mid", moves_json=json.dumps(
        {"e7e5": {"total": 900}, "c7c5": {"total": 100}})))
    session.add(LichessData(fen=pos[1].fen, elo_range="high", moves_json=json.dumps(
        {"e7e5": {"total": 200}, "c7c5": {"total": 800}})))
    session.commit()
    ids = {"e5": m_e5.id, "c5": m_c5.id, "e4": m_e4.id}
    return db, session, ids


def test_elo_list_helpers_canonicalize_and_dedupe():
    assert parse_elo_list("high, mid,mid,bogus") == ["mid", "high"]
    assert parse_elo_list(["MASTERS", "low"]) == ["low", "masters"]
    assert parse_elo_list(None) == []
    assert serialize_elo_list(["high", "low"]) == "low,high"


def test_priorities_are_stored_per_elo(mock_user_dir):
    repo = "multi_elo_prio"
    db, session, ids = _build_repo(repo)
    session.close()

    ok, _ = calculate_priority_scores(repo, "mid")
    assert ok
    ok, _ = calculate_priority_scores(repo, "high")
    assert ok

    session = db.get_session()
    mp = {(r.move_id, r.elo_range): r.priority_score for r in session.query(MovePriority).all()}
    assert mp[(ids["e5"], "mid")] == pytest.approx(0.9)
    assert mp[(ids["c5"], "mid")] == pytest.approx(0.1)
    assert mp[(ids["e5"], "high")] == pytest.approx(0.2)
    assert mp[(ids["c5"], "high")] == pytest.approx(0.8)
    session.close()
    db.close()


def test_move_column_follows_only_the_primary_elo(mock_user_dir):
    repo = "multi_elo_primary"
    db, session, ids = _build_repo(repo)
    set_meta(session, "lichess_elo", "mid")
    session.commit()
    session.close()

    calculate_priority_scores(repo, "mid")
    calculate_priority_scores(repo, "high")  # must NOT overwrite Move.priority_score

    session = db.get_session()
    assert session.get(Move, ids["e5"]).priority_score == pytest.approx(0.9)

    # Instant switch of the default: pure copy from move_priorities, no recalculation
    assert sync_move_priorities_to_default_elo(session, "high") is True
    session.commit()
    session.expire_all()
    assert session.get(Move, ids["e5"]).priority_score == pytest.approx(0.2)
    assert session.get(Move, ids["c5"]).priority_score == pytest.approx(0.8)

    # Nothing stored for this Elo -> untouched
    assert sync_move_priorities_to_default_elo(session, "low") is False
    session.close()
    db.close()


def test_local_recalc_refreshes_every_elo_and_keeps_primary_column(mock_user_dir):
    repo = "multi_elo_local"
    db, session, ids = _build_repo(repo)
    set_meta(session, "lichess_elo", "mid")
    set_meta(session, "lichess_elos", "mid,high")
    session.commit()
    session.close()
    calculate_priority_scores(repo, "mid")
    calculate_priority_scores(repo, "high")

    session = db.get_session()
    # Corrupt both Elos' stored values, then recalc locally below the root
    session.query(MovePriority).filter(MovePriority.move_id.in_([ids["e5"], ids["c5"]])).update(
        {MovePriority.priority_score: 0.0}, synchronize_session=False)
    session.query(Move).filter(Move.id.in_([ids["e5"], ids["c5"]])).update(
        {Move.priority_score: 0.0}, synchronize_session=False)
    session.commit()

    e4_pos = session.get(Move, ids["e4"]).to_position_id
    ok, _ = calculate_local_priority_scores(session, e4_pos, "mid")
    assert ok
    session.commit()
    session.expire_all()

    mp = {(r.move_id, r.elo_range): r.priority_score for r in session.query(MovePriority).all()}
    assert mp[(ids["e5"], "mid")] == pytest.approx(0.9)
    assert mp[(ids["e5"], "high")] == pytest.approx(0.2)
    assert mp[(ids["c5"], "high")] == pytest.approx(0.8)
    # Move column restored to primary (mid)
    assert session.get(Move, ids["e5"]).priority_score == pytest.approx(0.9)
    session.close()
    db.close()


def test_delete_one_elo_removes_its_priorities_and_falls_back_primary(mock_user_dir):
    repo = "multi_elo_delete"
    db, session, ids = _build_repo(repo)
    set_meta(session, "lichess_elo", "mid")
    set_meta(session, "lichess_elos", "mid,high")
    session.commit()
    session.close()
    calculate_priority_scores(repo, "mid")
    calculate_priority_scores(repo, "high")

    ok, _ = delete_lichess_data(repo, "mid")
    assert ok

    session = db.get_session()
    assert session.query(MovePriority).filter_by(elo_range="mid").count() == 0
    assert session.query(MovePriority).filter_by(elo_range="high").count() > 0
    assert get_meta(session, "lichess_elos") == "high"
    assert get_meta(session, "lichess_elo") == "high"
    # Move column now mirrors the new primary
    assert session.get(Move, ids["c5"]).priority_score == pytest.approx(0.8)
    session.close()
    db.close()


def test_trainer_switches_elo_instantly_without_graph_rebuild(mock_user_dir, repertoire_manager):
    from opening_fenix.core.services.training_service import TrainingManager

    repo_name = repertoire_manager.active_repertoire_name
    sess = repertoire_manager.repo_session
    moves = sess.query(Move).all()
    assert moves, "sample repertoire should contain moves"
    mv = moves[0]

    # Two Elos with opposite scores for this move; mid is the course default.
    sess.add(MovePriority(move_id=mv.id, elo_range="mid", priority_score=0.25))
    sess.add(MovePriority(move_id=mv.id, elo_range="high", priority_score=0.75))
    set_meta(sess, "lichess_elo", "mid")
    set_meta(sess, "lichess_elos", "mid,high")
    sess.commit()

    tm = TrainingManager(profile_name="TestUser", repertoire_manager=repertoire_manager)
    try:
        assert tm.get_course_lichess_elos(repo_name) == ("mid", ["mid", "high"])
        assert tm.get_active_lichess_elo(repo_name) == "mid"

        tm._ensure_forward_cache()
        assert tm._move_by_id_cache[mv.id].priority_score == pytest.approx(0.25)
        graph_obj = tm._forward_moves_cache  # must survive the switch (no rebuild)

        tm.set_active_lichess_elo("high", repo_name)
        assert tm.get_active_lichess_elo(repo_name) == "high"
        assert tm._move_by_id_cache[mv.id].priority_score == pytest.approx(0.75)
        assert tm._forward_moves_cache is graph_obj

        tm.set_active_lichess_elo("mid", repo_name)
        assert tm._move_by_id_cache[mv.id].priority_score == pytest.approx(0.25)
    finally:
        tm.close()


def test_single_elo_course_is_untouched_by_overlay(mock_user_dir, repertoire_manager):
    from opening_fenix.core.services.training_service import TrainingManager

    sess = repertoire_manager.repo_session
    mv = sess.query(Move).first()
    mv.priority_score = 0.42
    set_meta(sess, "lichess_elo", "high")
    sess.commit()

    tm = TrainingManager(profile_name="TestUser", repertoire_manager=repertoire_manager)
    try:
        repo_name = repertoire_manager.active_repertoire_name
        _default, available = tm.get_course_lichess_elos(repo_name)
        assert len(available) <= 1
        tm._ensure_forward_cache()
        assert tm._move_by_id_cache[mv.id].priority_score == pytest.approx(0.42)
    finally:
        tm.close()


def test_schema_migration_adds_multi_elo_columns(tmp_path):
    import sqlite3
    from opening_fenix.core.db.models import Base, UserBase

    # Legacy repertoire DB: no move_priorities table, old user_version
    legacy = tmp_path / "legacy_repo.db"
    con = sqlite3.connect(legacy)
    con.executescript(
        "CREATE TABLE moves (id INTEGER PRIMARY KEY, from_position_id INT, to_position_id INT, uci TEXT, san TEXT,"
        " priority_score FLOAT, nag INT);"
        "PRAGMA user_version = 2;"
    )
    con.commit(); con.close()
    mgr = DatabaseManager(str(legacy))
    mgr.close()
    con = sqlite3.connect(legacy)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    con.close()
    assert "move_priorities" in tables

    # Legacy user DB: user_repertoire_settings without active_lichess_elo
    user = tmp_path / "legacy_user.db"
    con = sqlite3.connect(user)
    con.executescript(
        "CREATE TABLE user_repertoire_settings (repertoire_name VARCHAR PRIMARY KEY, active_level INT);"
        "PRAGMA user_version = 2;"
    )
    con.commit(); con.close()
    umgr = DatabaseManager(str(user), base=UserBase)
    umgr.close()
    con = sqlite3.connect(user)
    cols = [r[1] for r in con.execute("PRAGMA table_info(user_repertoire_settings)")]
    con.close()
    assert "active_lichess_elo" in cols


def test_get_repertoire_lichess_elos_fast_discovers_partial_or_legacy_data(mock_user_dir):
    from opening_fenix.core.services.repertoire_core_service import get_repertoire_lichess_elos_fast

    repo = "partial_multi_elo"
    db, session, _ids = _build_repo(repo)
    # Simulate a course where metadata only lists one Elo (e.g. partial/cancelled 2nd import)
    # while lichess_data already has rows for both 'mid' and 'high'.
    set_meta(session, "lichess_elo", "mid")
    session.commit()
    session.close()
    db.close()

    default_elo, available = get_repertoire_lichess_elos_fast(repo)
    assert default_elo == "mid"
    assert available == ["mid", "high"]


def test_batch_maintenance_updates_all_elos_for_course(mock_user_dir, monkeypatch):
    from opening_fenix.core.services import maintenance_service

    repo = "batch_multi_elo"
    db, session, ids = _build_repo(repo)
    set_meta(session, "lichess_elo", "mid")
    set_meta(session, "lichess_elos", "mid,high")
    session.commit()
    session.close()
    db.close()

    imported = []

    def fake_run_lichess_import(r_name, elo_cat, **_kwargs):
        imported.append((r_name, elo_cat))
        return True, "ok"

    monkeypatch.setattr(maintenance_service, "run_lichess_import", fake_run_lichess_import)

    orch = maintenance_service.MaintenanceOrchestrator(
        repo_configs=[{"name": repo, "elo": "mid"}],
        tasks={"lichess": True, "stats": True},
        engine_settings={},
        overall_progress_callback=None,
        repo_status_callback=None,
        check_cancel=None,
    )
    ok, _msg = orch.run()
    assert ok
    assert imported == [(repo, "mid"), (repo, "high")]

    db = DatabaseManager(get_repertoire_db_path(repo))
    session = db.get_session()
    mp = {(r.move_id, r.elo_range): r.priority_score for r in session.query(MovePriority).all()}
    assert mp[(ids["e5"], "mid")] == pytest.approx(0.9)
    assert mp[(ids["c5"], "high")] == pytest.approx(0.8)
    assert session.get(Move, ids["e5"]).priority_score == pytest.approx(0.9)
    session.close()
    db.close()


def test_multi_elo_lichess_import_combined_counts_and_progress(monkeypatch):
    from opening_fenix.core.services import lichess_service, priority_service

    # Pre-count: low=0 (already cached), mid=10, high=30 -> combined total = 40
    monkeypatch.setattr(
        lichess_service,
        "_count_missing_positions_by_elo",
        lambda _repo, _elos: {"low": 0, "mid": 10, "high": 30},
    )

    def fake_run_import(_repo, elo, progress_callback=None, **_kwargs):
        if elo == "low":
            # 0 missing positions: returns early without emitting (cur, tot)
            return True, "cached"
        if elo == "mid" and progress_callback:
            progress_callback(50, 5, 10)
            progress_callback(100, 10, 10)
        if elo == "high" and progress_callback:
            progress_callback(50, 15, 30)
            progress_callback(100, 30, 30)
        return True, "ok"

    def fake_prio(_repo, _elo, progress_callback=None, **_kwargs):
        if progress_callback:
            progress_callback(100)
        return True, "ok"

    monkeypatch.setattr(lichess_service, "run_lichess_import", fake_run_import)
    monkeypatch.setattr(lichess_service, "_finalize_multi_elo_primary", lambda *_a, **_k: None)
    monkeypatch.setattr(priority_service, "calculate_priority_scores", fake_prio)

    events = []

    def cb(pct, *args):
        events.append((pct, args))

    ok, _msg = lichess_service.run_lichess_import_and_calculate_scores(
        "combined_repo", "low,mid,high", progress_callback=cb
    )
    assert ok

    count_events = [(p, a[0], a[1]) for p, a in events if len(a) == 2 and isinstance(a[0], int)]
    assert count_events == [
        (13, 5, 40),
        (25, 10, 40),
        (62, 25, 40),
        (98, 40, 40),
    ]
    # After low (0 missing) finishes priority calc, progress must NOT jump to 33%
    prio_events = [(p, a[0]) for p, a in events if len(a) == 1 and isinstance(a[0], str) and "Prioritäten" in a[0]]
    assert prio_events[0][0] < 10
    assert prio_events[-1][0] == 100


def test_batch_maintenance_multi_elo_combined_progress(monkeypatch):
    from opening_fenix.core.services import maintenance_service

    monkeypatch.setattr(
        maintenance_service,
        "_count_missing_positions_by_elo",
        lambda _repo, _elos: {"low": 0, "mid": 10, "high": 30},
    )

    def fake_run_import(_repo, elo, progress_callback=None, **_kwargs):
        if elo == "low":
            return True, "cached"
        if elo == "mid" and progress_callback:
            progress_callback(50, 5, 10)
            progress_callback(100, 10, 10)
        if elo == "high" and progress_callback:
            progress_callback(50, 15, 30)
            progress_callback(100, 30, 30)
        return True, "ok"

    monkeypatch.setattr(maintenance_service, "run_lichess_import", fake_run_import)

    events = []
    ok, _msg = maintenance_service.run_group_maintenance(
        repo_configs=[{"name": "BatchRepo", "elo": "low", "elos": ["low", "mid", "high"]}],
        tasks={"lichess": True},
        engine_settings={},
        overall_progress_callback=None,
        repo_status_callback=lambda name, task, pct, txt: events.append((name, task, pct, txt)),
        check_cancel=None,
    )
    assert ok

    count_events = [(pct, txt) for _n, task, pct, txt in events if task == "lichess" and "/" in txt]
    assert count_events == [
        (12, "5/40"),
        (25, "10/40"),
        (62, "25/40"),
        (100, "40/40"),
    ]


def test_get_repertoire_lichess_elos_fast_enforces_10_percent_threshold(mock_user_dir):
    from opening_fenix.core.services.repertoire_core_service import (
        get_repertoire_elo_coverages_fast,
        get_repertoire_lichess_elos_fast,
        invalidate_repertoire_meta_cache,
    )

    repo = "threshold_multi_elo"
    db = DatabaseManager(get_repertoire_db_path(repo))
    session = db.get_session()
    set_meta(session, "lichess_elo", "high")

    positions = [Position(fen=f"pos_{i} w - -") for i in range(20)]
    session.add_all(positions)
    session.flush()

    moves = [
        Move(
            from_position_id=positions[i].id,
            to_position_id=positions[(i + 1) % 20].id,
            uci=f"a{i % 8}b{i % 8}",
            san=f"m{i}",
        )
        for i in range(20)
    ]
    session.add_all(moves)
    session.flush()

    # Primary 'high': 20/20 = 100%
    for p in positions:
        session.add(LichessData(fen=p.fen, elo_range="high", moves_json="{}"))
    # 'low': 1/20 = 5% (below threshold)
    session.add(LichessData(fen=positions[0].fen, elo_range="low", moves_json="{}"))
    # 'mid': 2/20 = 10% (exact boundary -> NOT > 10%)
    for p in positions[:2]:
        session.add(LichessData(fen=p.fen, elo_range="mid", moves_json="{}"))
    # 'masters': 3/20 = 15% (strictly > 10%)
    for p in positions[:3]:
        session.add(LichessData(fen=p.fen, elo_range="masters", moves_json="{}"))

    # move_priorities: 'low' at 2/20 = 10% (ignored), 'mid' at 3/20 = 15% (discovered)
    for m in moves[:2]:
        session.add(MovePriority(move_id=m.id, elo_range="low", priority_score=0.5))
    session.commit()
    session.close()
    db.close()

    cov = get_repertoire_elo_coverages_fast(repo)
    assert cov["high"] == pytest.approx(1.0)
    assert cov["low"] == pytest.approx(0.05)
    assert cov["mid"] == pytest.approx(0.10)
    assert cov["masters"] == pytest.approx(0.15)

    default_elo, available = get_repertoire_lichess_elos_fast(repo)
    assert default_elo == "high"
    assert available == ["high", "masters"]

    # Add a 3rd move_priority for 'mid' (3/20 = 15%) and verify cache invalidation picks it up
    db = DatabaseManager(get_repertoire_db_path(repo))
    session = db.get_session()
    for m in moves[:3]:
        session.add(MovePriority(move_id=m.id, elo_range="mid", priority_score=0.5))
    session.commit()
    session.close()
    db.close()
    invalidate_repertoire_meta_cache(repo)

    default_elo, available = get_repertoire_lichess_elos_fast(repo)
    assert default_elo == "high"
    assert available == ["mid", "high", "masters"]


def test_get_repertoire_elo_coverages_fast_caches_until_invalidated(mock_user_dir, monkeypatch):
    from opening_fenix.core.services import repertoire_core_service as rcs

    repo = "cov_cache_repo"
    db = DatabaseManager(get_repertoire_db_path(repo))
    session = db.get_session()
    positions = [Position(fen=f"cpos_{i} w - -") for i in range(4)]
    session.add_all(positions)
    session.flush()
    session.add(LichessData(fen=positions[0].fen, elo_range="mid", moves_json="{}"))
    session.commit()
    session.close()
    db.close()

    calls = 0
    orig_connect = rcs.connect_sqlite_readonly

    def counting_connect(*args, **kwargs):
        nonlocal calls
        calls += 1
        return orig_connect(*args, **kwargs)

    monkeypatch.setattr(rcs, "connect_sqlite_readonly", counting_connect)

    assert rcs.get_repertoire_elo_coverages_fast(repo) == {"mid": pytest.approx(0.25)}
    assert rcs.get_repertoire_elo_coverages_fast(repo) == {"mid": pytest.approx(0.25)}
    assert calls == 1

    rcs.invalidate_repertoire_meta_cache(repo)
    assert rcs.get_repertoire_elo_coverages_fast(repo) == {"mid": pytest.approx(0.25)}
    assert calls == 2


