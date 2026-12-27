from unittest.mock import MagicMock, patch

import chess

from opening_fenix.core.db.database import DatabaseManager
from opening_fenix.core.db.models import Base, Metadata, Move, Position, RepertoireMove
from opening_fenix.core.services.hole_finder_service import find_repertoire_transpositions


def _make_pos(session, fen):
    clean = " ".join(fen.strip().split()[:4])
    p = session.query(Position).filter_by(fen=clean).first()
    if p is None:
        p = Position(fen=clean)
        session.add(p)
        session.flush()
    return p


def _add_rep_move(session, board_fen, uci, level=1, is_active=True):
    b = chess.Board(board_fen)
    m = chess.Move.from_uci(uci)
    san = b.san(m)
    p_from = _make_pos(session, b.fen())
    b.push(m)
    p_to = _make_pos(session, b.fen())
    mv = Move(from_position_id=p_from.id, to_position_id=p_to.id, uci=uci, san=san, priority_score=0.5)
    session.add(mv)
    session.flush()
    session.add(RepertoireMove(move_id=mv.id, level=level, is_active=is_active))
    session.flush()
    return p_from, p_to, mv


def test_find_repertoire_transpositions_2move_and_inactive_filter(tmp_path):
    """Verify lazy inter_fen and inactive_adj_key preserve exact 2-move detection and filtering."""
    db = DatabaseManager(str(tmp_path / "repo.db"), base=Base)
    sess = db.get_session()
    sess.add(Metadata(key="color", value="w"))

    # White repertoire: 1. e4 e5 2. Nf3 Nc6
    b = chess.Board()
    start_fen = b.fen()
    _add_rep_move(sess, start_fen, "e2e4")
    b.push_uci("e2e4")
    after_e4 = b.fen()
    _add_rep_move(sess, after_e4, "e7e5")
    b.push_uci("e7e5")
    after_e5 = b.fen()
    _add_rep_move(sess, after_e5, "g1f3")
    b.push_uci("g1f3")
    after_nf3 = b.fen()
    _add_rep_move(sess, after_nf3, "b8c6")
    b.push_uci("b8c6")
    target_fen = " ".join(b.fen().split()[:4])

    # Mark 1... Nc6 -> 2. Nf3 (g1f3) as inactive so the 2-move path e4 Nc6 Nf3 e5 is blocked?
    # Better: mark intermediate 1. e4 Nc6 2. Nf3 (g1f3) inactive so only 1. e4 d6 2. Nf3 etc. aren't tested,
    # and check that with NO inactive move, 1... Nc6 + 2. Nf3 IS found when e5 follows?
    # Wait: target is after 1. e4 e5 2. Nf3 Nc6; from after_e4 (Black to move):
    #   m1 = b8c6 -> inter (after 1. e4 Nc6) -> m2 = g1f3 -> after 1. e4 Nc6 2. Nf3 (not target yet)
    # Instead add 1. d4 d5 2. c4 (Black to move after 1. d4 d5 2. c4? No, White to move):
    # Simplest 2-move transposition:
    # From after_e4 (Black to move): if target is after 1. e4 e5 2. Nf3,
    # add 2. Nf3 on a separate branch? No, from after_e4: m1 = g8f6 -> m2 = g1f3 doesn't match e5.
    # For a real 2-move transposition: from after_e4 (Black to move),
    # let's add a position reachable by White playing d2d4 after e7e6:
    #   Main line: 1. e4 e5 2. Nf3 -> add 1. e4 d5 2. Nf3? No, d5 != e5.
    # Real chess 2-move transposition into after 1. e4 e5 2. Nf3:
    #   From root (White plays 1. Nf3) -> after_1_Nf3 (Black to move):
    #   If m1 = e7e5, m2 = e2e4 lands on after 1. e4 e5 2. Nf3 (same board!).
    b2 = chess.Board()
    _add_rep_move(sess, b2.fen(), "g1f3")  # White has 1. Nf3 in repertoire too
    sess.commit()

    hits = find_repertoire_transpositions(sess, elo_range="high", only_1move=False, depth=12)
    two_move_hits = [h for h in hits if h.get("depth") == 2 and h.get("path_ucis") == ["e7e5", "e2e4"]]
    assert len(two_move_hits) >= 1

    # Now mark 1. Nf3 e5 2. e4 as inactive; the exact same 2-move transposition must be excluded
    b_inter = chess.Board()
    b_inter.push_uci("g1f3")
    b_inter.push_uci("e7e5")
    _add_rep_move(sess, b_inter.fen(), "e2e4", is_active=False)
    sess.commit()

    hits_after = find_repertoire_transpositions(sess, elo_range="high", only_1move=False, depth=12)
    two_move_after = [h for h in hits_after if h.get("depth") == 2 and h.get("path_ucis") == ["e7e5", "e2e4"]]
    assert two_move_after == []
    assert target_fen  # sanity

    sess.close()
    db.close()


def test_flush_pending_global_transpositions_chunks_and_preloads(creator_window, qapp):
    """_flush_pending_global_transpositions processes max 15 items per tick and preloads target levels."""
    creator_window._global_transpos_results = []
    creator_window._pending_global_transpos = [
        {
            "fen": "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq -",
            "target_fen": f"rnbqkbnr/pp1ppppp/8/2p5/4P3/8/PPPP1PPP/RNBQKBNR w KQkq -",
            "move_san": f"c5_{i}",
            "path_sans": ["c5"],
            "path_ucis": ["c7c5"],
            "depth": 1,
            "type": "transposition_1",
            "turn": "opponent",
            "quality": "",
            "quality_label": "—",
            "ply_depth": 1,
        }
        for i in range(22)
    ]
    creator_window._global_transpos_results = list(creator_window._pending_global_transpos)
    creator_window.table_transpositions.clearSpans()
    creator_window.table_transpositions.setRowCount(0)

    timer = MagicMock()
    creator_window._global_transpos_batch_timer = timer

    with patch.object(creator_window, "_preload_target_level_cache") as mock_preload:
        creator_window._flush_pending_global_transpositions(flush_all=False)
        assert mock_preload.call_count == 1
        assert len(mock_preload.call_args[0][0]) == 15
        assert len(creator_window._pending_global_transpos) == 7
        timer.start.assert_called_once_with(16)

        creator_window._flush_pending_global_transpositions(flush_all=True)
        assert len(creator_window._pending_global_transpos) == 0


def test_run_global_transpos_scan_preserves_min_reachable_cache(creator_window):
    """Starting a read-only global transposition scan must not wipe _min_reachable_level_cache."""
    sentinel = {"dummy_fen": 2}
    creator_window.backend._min_reachable_level_cache = sentinel
    creator_window.backend.active_repo_name = "DummyRepo"

    with patch("opening_fenix.creator.tabs.transpositions_tab.HoleFinderThread") as mock_cls:
        mock_thread = MagicMock()
        mock_thread.isRunning.return_value = False
        mock_cls.return_value = mock_thread
        creator_window.run_global_transpos_scan()

    assert creator_window.backend._min_reachable_level_cache is sentinel
