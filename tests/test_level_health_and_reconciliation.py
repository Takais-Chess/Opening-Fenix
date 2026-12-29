import chess
import pytest
from PyQt6.QtWidgets import QPushButton

from opening_fenix.core.models import Position, Move, RepertoireMove, RepertoireLevel, Metadata
from opening_fenix.core.services.hole_finder_service import find_level_mismatches
from opening_fenix.core.services.repair_service import (
    repair_repertoire_health,
    reconcile_repertoire_levels,
    repair_single_level_issue,
    preview_level_health_repair,
    apply_level_health_repair,
)
from opening_fenix.core.services.statistics_service import _get_stats_graph_snapshot
from opening_fenix.core.utils import get_repertoire_db_path
from opening_fenix.core.training import TrainingManager
from opening_fenix.creator.creator_window import CreatorBackend, CreatorWindow


def _clean(fen: str) -> str:
    return " ".join(fen.strip().split()[:4])


def _play_line(backend: CreatorBackend, ucis, level_order=1, prios=None):
    """Adds a sequence of moves from the starting position and returns their Move objects."""
    board = chess.Board()
    moves = []
    for idx, uci in enumerate(ucis):
        from_fen = board.fen()
        m_obj = chess.Move.from_uci(uci)
        san = board.san(m_obj)
        backend.add_move(from_fen, uci, san, level_order=level_order)
        from_pos = backend.session.query(Position).filter_by(fen=_clean(from_fen)).first()
        db_m = backend.session.query(Move).filter_by(from_position_id=from_pos.id, uci=uci).first()
        if prios and idx < len(prios) and prios[idx] is not None:
            db_m.priority_score = prios[idx]
        moves.append(db_m)
        board.push(m_obj)
    backend.session.commit()
    return moves, _clean(board.fen())


@pytest.fixture
def kid_backend(mock_user_dir):
    b = CreatorBackend(is_test=True)
    b.load_repertoire("LevelHealthTestRepo")
    b.session.query(Metadata).filter_by(key="color").delete()
    b.session.add(Metadata(key="color", value="b"))
    b.session.commit()
    return b


def test_toggle_move_active_reconciles_zombie_transposition(kid_backend):
    """
    Reproduces the KID 6...e5 deactivation + 7.Be3[L1] zombie transposition into 7...Ng4:
    Deactivating 6...e5 must zero stale zombie priorities and clamp 7...Ng4 to L3
    when the only remaining active path to 7...Ng4 is L3.
    """
    # Active L1 path: 1.d4 Nf6 2.c4 g6 3.Nc3 Bg7 4.e4 d6 5.Be2 O-O 6.Nf3
    prefix = ["d2d4", "g8f6", "c2c4", "g7g6", "b1c3", "f8g7", "e2e4", "d7d6", "f1e2", "e8g8", "g1f3"]
    _play_line(kid_backend, prefix, level_order=1)

    # Branch 1 (initially L1): 6...e5 7.Be3 Ng4 8.Bg5 f6
    m_e5_line, ng4_after_fen = _play_line(
        kid_backend,
        prefix + ["e7e5", "c1e3", "f6g4", "e3g5", "f7f6"],
        level_order=1,
        prios=[None] * len(prefix) + [0.005, 0.003, 0.001, 0.001, 0.001],
    )
    m_e5 = m_e5_line[len(prefix)]
    m_be3_zombie = m_e5_line[len(prefix) + 1]
    m_ng4 = m_e5_line[len(prefix) + 2]
    m_bg5 = m_e5_line[len(prefix) + 3]
    m_f6 = m_e5_line[len(prefix) + 4]

    # Branch 2 (L3): 6.Be3 e5 7.Nf3 -> transposes to the exact position before 7...Ng4
    m_gligoric, _ = _play_line(
        kid_backend,
        ["d2d4", "g8f6", "c2c4", "g7g6", "b1c3", "f8g7", "e2e4", "d7d6", "f1e2", "e8g8", "c1e3", "e7e5", "g1f3"],
        level_order=3,
        prios=[None] * 10 + [0.0004, 0.0004, 0.0003],
    )

    # Deactivate 6...e5
    is_act = kid_backend.toggle_move_active(m_e5.id)
    assert is_act is False

    # 7...Ng4, 8.Bg5, 8...f6 should now be reconciled to L3 with 0 level mismatches
    assert find_level_mismatches(kid_backend.session) == []
    assert kid_backend.session.query(RepertoireMove).filter_by(move_id=m_ng4.id).first().level == 3
    assert kid_backend.session.query(RepertoireMove).filter_by(move_id=m_bg5.id).first().level == 3
    assert kid_backend.session.query(RepertoireMove).filter_by(move_id=m_f6.id).first().level == 3

    # Stale zombie priority on 7.Be3 must be zeroed
    kid_backend.session.refresh(m_be3_zombie)
    assert (m_be3_zombie.priority_score or 0.0) == 0.0

    # get_path_to_fen to the position before 7...Ng4 must use the active L3 6.Be3 e5 7.Nf3 path
    pos_before_ng4 = kid_backend.session.get(Position, m_ng4.from_position_id)
    _, path = kid_backend.get_path_to_fen(pos_before_ng4.fen)
    assert path == ["d2d4", "g8f6", "c2c4", "g7g6", "b1c3", "f8g7", "e2e4", "d7d6", "f1e2", "e8g8", "c1e3", "e7e5", "g1f3"]


def test_repair_repertoire_health_preserves_l3_transposition_into_l1(kid_backend):
    """
    Reproduces the Reti 4.c4[L3] O-O[L3] 5.O-O 5...c5 transposition into L1:
    repair_repertoire_health(fast=True) must NOT pull 5.O-O / 5...c5 up to L1.
    """
    # L1 main line: 1.Nf3 Nf6 2.g3 g6 3.Bg2 Bg7 4.O-O c5 5.c4 O-O
    _play_line(kid_backend, ["g1f3", "g8f6", "g2g3", "g7g6", "f1g2", "f8g7", "e1g1", "c7c5", "c2c4", "e8g8"], level_order=1)
    # L3 transposition: 1.Nf3 Nf6 2.g3 g6 3.Bg2 Bg7 4.c4 O-O 5.O-O c5
    m_l3, _ = _play_line(
        kid_backend,
        ["g1f3", "g8f6", "g2g3", "g7g6", "f1g2", "f8g7", "c2c4", "e8g8", "e1g1", "c7c5"],
        level_order=3,
    )
    m_5oo = m_l3[8]
    m_5c5 = m_l3[9]

    repair_repertoire_health(kid_backend.session, fast=True)

    assert find_level_mismatches(kid_backend.session) == []
    assert kid_backend.session.query(RepertoireMove).filter_by(move_id=m_5oo.id).first().level == 3
    assert kid_backend.session.query(RepertoireMove).filter_by(move_id=m_5c5.id).first().level == 3


def test_deep_promotion_promotes_ancestors_and_eliminates_isolated_moves(kid_backend):
    """Promoting a deep L3 move to L1 must promote its active ancestor path so 0 isolated moves exist."""
    moves, _ = _play_line(kid_backend, ["d2d4", "g8f6", "c2c4", "g7g6", "b1c3", "f8g7"], level_order=3)
    kid_backend.update_move_level(moves[-1].id, 1)

    assert find_level_mismatches(kid_backend.session) == []
    for m in moves:
        assert kid_backend.session.query(RepertoireMove).filter_by(move_id=m.id).first().level == 1


def test_demotion_ignores_zombie_l1_bridge(kid_backend):
    """Demoting a move when an inactive branch has an L1 bridge must still demote cleanly."""
    # Active L1: 1.d4 Nf6 2.c4 g6
    m_l1, _ = _play_line(kid_backend, ["d2d4", "g8f6", "c2c4", "g7g6"], level_order=1)
    # Inactive L1 branch: 1.d4 d5 2.c4 g6 (transposes to same pos after 2...g6? No, use 1.c4 Nf6 2.d4 g6)
    m_zombie, _ = _play_line(kid_backend, ["c2c4", "g8f6", "d2d4", "g7g6"], level_order=1)
    # Deactivate 1.c4 directly in DB (simulating legacy zombie without prior reconciliation)
    rm_c4 = kid_backend.session.query(RepertoireMove).filter_by(move_id=m_zombie[0].id).first()
    rm_c4.is_active = False
    kid_backend.session.commit()

    # Demote 1.d4 to L2
    kid_backend.update_move_level(m_l1[0].id, 2)
    assert find_level_mismatches(kid_backend.session) == []
    assert kid_backend.session.query(RepertoireMove).filter_by(move_id=m_l1[3].id).first().level == 2


def test_delete_move_reconciles_transposed_subtree(kid_backend):
    """Deleting the last L1 path to a shared subtree reconciles the subtree to L3."""
    m_l1, _ = _play_line(kid_backend, ["d2d4", "g8f6", "c2c4", "g7g6"], level_order=1)
    m_l3, _ = _play_line(kid_backend, ["c2c4", "g8f6", "d2d4", "g7g6", "b1c3", "f8g7"], level_order=3)
    # Also add L1 continuation after 2...g6 via L1 path
    m_cont, _ = _play_line(kid_backend, ["d2d4", "g8f6", "c2c4", "g7g6", "b1c3", "f8g7"], level_order=1)

    # Delete 1.d4 (from starting position)
    kid_backend.delete_move("d2d4", chess.STARTING_FEN)
    assert find_level_mismatches(kid_backend.session) == []
    assert kid_backend.session.query(RepertoireMove).filter_by(move_id=m_cont[4].id).first().level == 3
    assert kid_backend.session.query(RepertoireMove).filter_by(move_id=m_cont[5].id).first().level == 3


def test_add_move_clamps_explicit_level_to_parent_path_level(kid_backend):
    """Adding a move with explicit level_order=1 at an L3 position must clamp to L3."""
    _, pos_fen = _play_line(kid_backend, ["d2d4", "g8f6", "c2c4", "g7g6"], level_order=3)
    kid_backend.add_move(pos_fen, "b1c3", "Nc3", level_order=1)

    pos = kid_backend.session.query(Position).filter_by(fen=pos_fen).first()
    m_nc3 = kid_backend.session.query(Move).filter_by(from_position_id=pos.id, uci="b1c3").first()
    assert kid_backend.session.query(RepertoireMove).filter_by(move_id=m_nc3.id).first().level == 3
    assert find_level_mismatches(kid_backend.session) == []


def test_delete_repertoire_level_reconciles(kid_backend):
    """Deleting a level with delete_moves=False reconciles any resulting mismatches."""
    m_line, _ = _play_line(kid_backend, ["d2d4", "g8f6", "c2c4", "g7g6"], level_order=1)
    # 1.d4[L1] 1...Nf6[L1] 2.c4[L2] 2...g6[L3] -> valid; delete L2 -> 2.c4 becomes L2 (was L3) and 2...g6 becomes L2
    kid_backend.session.query(RepertoireMove).filter_by(move_id=m_line[2].id).first().level = 2
    kid_backend.session.query(RepertoireMove).filter_by(move_id=m_line[3].id).first().level = 3
    kid_backend.session.commit()

    ok, _ = kid_backend.delete_repertoire_level(2, target_level_order=3, delete_moves=False)
    assert ok is True
    assert find_level_mismatches(kid_backend.session) == []


def test_diagnostic_and_incoming_moves_report_level_health(kid_backend):
    """run_diagnostic reports level health; get_incoming_moves reports is_active/is_reachable."""
    m_act, target_fen = _play_line(kid_backend, ["d2d4", "g8f6", "c2c4", "g7g6"], level_order=3)
    m_inact, _ = _play_line(kid_backend, ["c2c4", "g8f6", "d2d4", "g7g6"], level_order=1)

    # Force an isolated move + inactive zombie directly in DB
    kid_backend.session.query(RepertoireMove).filter_by(move_id=m_inact[0].id).first().is_active = False
    kid_backend.session.query(RepertoireMove).filter_by(move_id=m_act[3].id).first().level = 1
    kid_backend.session.commit()
    kid_backend.clear_cache()

    inc = kid_backend.get_incoming_moves(target_fen)
    by_uci = {x["uci"]: x for x in inc}
    assert by_uci["g7g6"]["is_active"] is True
    assert by_uci["g7g6"]["is_reachable"] is True

    report = kid_backend.run_diagnostic()
    assert report["level_inconsistencies"] == 1
    assert report["level_isolated"] == 1
    assert report["level_gaps"] == 0

    kid_backend.repair_diagnostic_issues()
    report2 = kid_backend.run_diagnostic()
    assert report2["level_inconsistencies"] == 0


def test_single_issue_and_bulk_level_health_repairs(kid_backend):
    """Tests all 4 single-issue repair strategies + entry-point grouping + bulk repair."""
    # Setup isolated subtree (entry 2.c4 L3->L1 + child 2...g6 L3->L1)
    m_iso, _ = _play_line(kid_backend, ["d2d4", "g8f6", "c2c4", "g7g6"], level_order=3)
    kid_backend.session.query(RepertoireMove).filter_by(move_id=m_iso[2].id).first().level = 1
    kid_backend.session.query(RepertoireMove).filter_by(move_id=m_iso[3].id).first().level = 1

    # Setup gap (user turn for Black after 1.e4 [L1], reply 1...e5 [L2])
    m_gap, _ = _play_line(kid_backend, ["e2e4", "e7e5"], level_order=1)
    kid_backend.session.query(RepertoireMove).filter_by(move_id=m_gap[1].id).first().level = 2
    kid_backend.session.commit()

    mm = find_level_mismatches(kid_backend.session)
    entries = [x for x in mm if x["is_entry_point"]]
    iso_entry = next(x for x in entries if x["type"] == "orphaned_move")
    gap_entry = next(x for x in entries if x["type"] == "level_mismatch")
    assert iso_entry["move_san"] == "c4"
    assert iso_entry["subtree_count"] == 2
    assert gap_entry["move_san"] == "e5"

    # Preview bulk repair
    prev = preview_level_health_repair(kid_backend.session, gap_strategy="none")
    assert prev["isolated_moves"] == 2
    assert prev["isolated_entries"] == 1
    assert prev["gap_positions"] == 1

    # Test single promote_reply on gap
    res_gap = repair_single_level_issue(kid_backend.session, "level_mismatch", gap_entry["move_id"], "promote_reply", auto_commit=True)
    assert res_gap["success"] is True
    assert kid_backend.session.query(RepertoireMove).filter_by(move_id=m_gap[1].id).first().level == 1

    # Test single clamp_to_path on isolated entry
    res_iso = repair_single_level_issue(kid_backend.session, "orphaned_move", iso_entry["move_id"], "clamp_to_path", auto_commit=True)
    assert res_iso["success"] is True
    assert res_iso["moves_changed"] == 2
    assert find_level_mismatches(kid_backend.session) == []

    # Now test promote_path and demote_opponent strategies
    kid_backend.session.query(RepertoireMove).filter_by(move_id=m_iso[2].id).first().level = 1
    kid_backend.session.query(RepertoireMove).filter_by(move_id=m_iso[3].id).first().level = 1
    kid_backend.session.query(RepertoireMove).filter_by(move_id=m_gap[1].id).first().level = 2
    kid_backend.session.commit()

    repair_single_level_issue(kid_backend.session, "orphaned_move", m_iso[2].id, "promote_path", auto_commit=True)
    assert kid_backend.session.query(RepertoireMove).filter_by(move_id=m_iso[0].id).first().level == 1

    repair_single_level_issue(kid_backend.session, "level_mismatch", m_gap[1].id, "demote_opponent", auto_commit=True)
    assert kid_backend.session.query(RepertoireMove).filter_by(move_id=m_gap[0].id).first().level == 2
    assert find_level_mismatches(kid_backend.session) == []

    # Bulk apply_level_health_repair
    kid_backend.update_move_level(m_iso[0].id, 3)
    kid_backend.session.query(RepertoireMove).filter_by(move_id=m_iso[2].id).first().level = 1
    kid_backend.session.commit()
    res_bulk = apply_level_health_repair(kid_backend.session, gap_strategy="none", auto_commit=True)
    assert res_bulk["moves_changed"] >= 1
    assert find_level_mismatches(kid_backend.session) == []


def test_training_and_statistics_ignore_l3_opponent_and_inactive_zombies(mock_user_dir, kid_backend):
    """
    Training Mode must not traverse inactive or L3 opponent moves when training L1,
    and statistics_service must not count unreachable zombie moves behind inactive branches.
    """
    # L1 line: 1.d4 Nf6
    _play_line(kid_backend, ["d2d4", "g8f6"], level_order=1)
    # L3 opponent move 1.e4 followed by a forced L1 move (artificially isolated in DB)
    m_l3, _ = _play_line(kid_backend, ["e2e4", "e7e5"], level_order=3)
    kid_backend.session.query(RepertoireMove).filter_by(move_id=m_l3[1].id).first().level = 1

    # Inactive branch: 1.c4[inactive] c5[active zombie L1]
    m_z, _ = _play_line(kid_backend, ["c2c4", "c7c5"], level_order=1)
    kid_backend.session.query(RepertoireMove).filter_by(move_id=m_z[0].id).first().is_active = False
    kid_backend.session.commit()

    repo_name = kid_backend.active_repo_name
    kid_backend.close()

    # Statistics must count reachable active Black moves (1...Nf6 and 1...e5 = 2), NOT unreachable zombie 1...c5
    snap = _get_stats_graph_snapshot(get_repertoire_db_path(repo_name, is_test=True))
    assert snap["moves_by_level"].get(1, 0) == 2

    # TrainingManager at active_level=1 must only see 1...Nf6, NOT 1...e5 (behind L3 1.e4) or 1...c5 (behind inactive 1.c4)
    from opening_fenix.core.repertoire import RepertoireManager
    rmgr = RepertoireManager(profile_name="TestUser")
    rmgr.set_active_repertoire(repo_name, is_test=True)
    tm = TrainingManager(profile_name="TestUser", repertoire_manager=rmgr)
    tm.set_active_level(1)
    reachable = tm._ensure_reachable_moves_cache()
    ucis = {u for _, u in reachable}
    assert "g8f6" in ucis
    assert "e7e5" not in ucis
    assert "c7c5" not in ucis
    tm.close()
    if rmgr.repo_session:
        rmgr.repo_session.close()
    if rmgr.repo_db:
        rmgr.repo_db.close()


def test_level_health_ui_grouped_and_fix_actions(qapp, mock_user_dir, kid_backend):
    """Tests the Level-Gesundheit tab UI: grouped display, per-row fix button, and bulk fix button."""
    m_iso, _ = _play_line(kid_backend, ["d2d4", "g8f6", "c2c4", "g7g6"], level_order=3)
    kid_backend.session.query(RepertoireMove).filter_by(move_id=m_iso[2].id).first().level = 1
    kid_backend.session.query(RepertoireMove).filter_by(move_id=m_iso[3].id).first().level = 1
    kid_backend.session.commit()
    repo_name = kid_backend.active_repo_name
    kid_backend.close()

    win = CreatorWindow(repo_name, is_test=True)
    active_tabs = list(win.config.get("creator_active_tabs", ["DETAILS", "ANALYSIS"]))
    if "HOLES" not in active_tabs:
        active_tabs.append("HOLES")
        win.config["creator_active_tabs"] = active_tabs
        win.apply_tab_visibility()
    win.show()
    win.tabs.setCurrentWidget(win.tab_holes)
    win._open_hole_mode_from_hub("level_check", auto_scan=False)
    qapp.processEvents()

    # Feed scan results directly (grouped by default -> 1 entry row, 2 affected moves)
    mm = find_level_mismatches(win.backend.session)
    win._on_hole_scan_finished(mm, mode="level_check")

    assert win.table_holes.columnCount() == 4
    assert win.table_holes.rowCount() == 1
    assert win.chk_level_health_group_entries.isVisible()
    assert win.btn_level_health_fix_all.isVisible()

    # Toggling grouping off shows all 2 rows without duplicating "(L3→L1)"
    win.chk_level_health_group_entries.setChecked(False)
    assert win.table_holes.rowCount() == 2
    assert win.table_holes.item(0, 2).text().count("L3→L1") == 1

    # Toggle back to grouped and click primary fix button
    win.chk_level_health_group_entries.setChecked(True)
    assert win.table_holes.rowCount() == 1
    cell = win.table_holes.cellWidget(0, 3)
    btns = cell.findChildren(QPushButton)
    # 2 fix buttons + inline per-mode ignore button
    assert len(btns) == 3
    btns[0].click()
    qapp.processEvents()

    assert find_level_mismatches(win.backend.session) == []
    win.close()
