import json
import chess
import pytest

from opening_fenix.core.models import Metadata, Position, Move, RepertoireMove, LichessData
from opening_fenix.core.services.creator.creator_backend import CreatorBackend
from opening_fenix.core.services.hole_finder_service import find_repertoire_holes
from opening_fenix.gui.dialogs.unified_settings_dialog import UnifiedSettingsDialog


def _seed_repertoire_with_many_rare_moves(backend: CreatorBackend, num_rare_moves: int = 65):
    """Creates a White repertoire with 1.d4 and many rare Black replies (< 0.1% popularity)."""
    sess = backend.session
    m_color = sess.query(Metadata).filter_by(key="color").first()
    if m_color:
        m_color.value = "w"
    else:
        sess.add(Metadata(key="color", value="w"))

    start_board = chess.Board()
    start_fen = start_board.fen()
    p_start = sess.query(Position).filter_by(fen=start_fen).first()
    if not p_start:
        p_start = Position(fen=start_fen)
        sess.add(p_start)
        sess.flush()

    b_after_d4 = chess.Board()
    b_after_d4.push_san("d4")
    p_d4 = Position(fen=b_after_d4.fen())
    sess.add(p_d4)
    sess.flush()

    m_d4 = Move(from_position_id=p_start.id, to_position_id=p_d4.id, san="d4", uci="d2d4")
    sess.add(m_d4)
    sess.flush()
    sess.add(RepertoireMove(move_id=m_d4.id, is_active=True))

    # Build a fan of 4 covered Black replies, each with White's reply, then many rare Black replies
    # so we can produce `num_rare_moves` distinct uncovered Black moves all below 0.1% reach*move_prob.
    covered_black_moves = [("d5", "d7d5", "c4", "c2c4"), ("Nf6", "g8f6", "c4", "c2c4"),
                           ("e6", "e7e6", "c4", "c2c4"), ("f5", "f7f5", "g3", "g2g3")]
    d4_lichess = {}
    for b_san, b_uci, w_san, w_uci in covered_black_moves:
        b1 = b_after_d4.copy()
        b1.push_uci(b_uci)
        p_b1 = Position(fen=b1.fen())
        sess.add(p_b1)
        sess.flush()

        mb = Move(from_position_id=p_d4.id, to_position_id=p_b1.id, san=b_san, uci=b_uci)
        sess.add(mb)
        sess.flush()
        sess.add(RepertoireMove(move_id=mb.id, is_active=True))
        d4_lichess[b_uci] = {"san": b_san, "total": 250000}

        b2 = b1.copy()
        b2.push_uci(w_uci)
        p_w2 = Position(fen=b2.fen())
        sess.add(p_w2)
        sess.flush()

        mw = Move(from_position_id=p_b1.id, to_position_id=p_w2.id, san=w_san, uci=w_uci)
        sess.add(mw)
        sess.flush()
        sess.add(RepertoireMove(move_id=mw.id, is_active=True))

        # Populate LichessData for p_w2 with 1 dominant covered move + all other legal moves as rare (<0.1%)
        legal = list(b2.legal_moves)
        rare_dict = {}
        # First legal move is dominant (covered) so other moves have < 0.08% reach*move_prob
        dom_move = legal[0]
        b3 = b2.copy()
        b3.push(dom_move)
        p_dom = Position(fen=b3.fen())
        sess.add(p_dom)
        sess.flush()
        m_dom = Move(from_position_id=p_w2.id, to_position_id=p_dom.id, san=b2.san(dom_move), uci=dom_move.uci())
        sess.add(m_dom)
        sess.flush()
        sess.add(RepertoireMove(move_id=m_dom.id, is_active=True))
        rare_dict[dom_move.uci()] = {"san": b2.san(dom_move), "total": 1_000_000}

        for idx, lm in enumerate(legal[1:]):
            # Reach to p_w2 is 0.25; with total ~1,000,000, counts 10..2000 give 0.00025%..0.05% (< 0.1%)
            rare_dict[lm.uci()] = {"san": b2.san(lm), "total": (idx + 1) * 50}

        sess.add(LichessData(
            fen=" ".join(b2.fen().split()[:4]),
            elo_range="mid",
            moves_json=json.dumps(rare_dict),
        ))

    sess.add(LichessData(
        fen=" ".join(b_after_d4.fen().split()[:4]),
        elo_range="mid",
        moves_json=json.dumps(d4_lichess),
    ))
    sess.commit()


def test_find_repertoire_holes_no_limit_top_50(tmp_path):
    """threshold=0.0 with max_results=50 finds rare moves below 0.1% and caps to top 50 sorted descending."""
    backend = CreatorBackend()
    backend.load_repertoire("RareMovesWhite", is_test=False)
    try:
        _seed_repertoire_with_many_rare_moves(backend)

        # At 0.1% threshold, none of these rare moves should appear
        holes_01 = find_repertoire_holes(
            backend.session, threshold=0.1, elo_range="mid", include_user_gaps=False
        )
        assert holes_01 == []

        # At 0.0% without max_results, we have > 50 rare opponent moves
        holes_all = find_repertoire_holes(
            backend.session, threshold=0.0, elo_range="mid", include_user_gaps=False
        )
        assert len(holes_all) > 50
        # Every hole must be a Black move (opponent of White repertoire)
        assert all(h["fen"].split()[1] == "b" for h in holes_all)

        # At 0.0% with max_results=50, we get exactly the top 50 most popular uncovered moves
        holes_top50 = find_repertoire_holes(
            backend.session, threshold=0.0, elo_range="mid", include_user_gaps=False, max_results=50
        )
        assert len(holes_top50) == 50
        assert [h["popularity"] for h in holes_top50] == [h["popularity"] for h in holes_all[:50]]
        assert holes_top50[0]["popularity"] >= holes_top50[-1]["popularity"] > 0.0
    finally:
        backend.close()


def test_find_repertoire_holes_normalizes_full_color_metadata():
    """Metadata color stored as 'white' instead of 'w' still treats White as user and Black as opponent."""
    backend = CreatorBackend()
    backend.load_repertoire("FullColorWord", is_test=False)
    try:
        _seed_repertoire_with_many_rare_moves(backend)
        m_color = backend.session.query(Metadata).filter_by(key="color").first()
        m_color.value = "white"
        backend.session.commit()

        holes = find_repertoire_holes(
            backend.session, threshold=0.0, elo_range="mid", include_user_gaps=False, max_results=10
        )
        assert len(holes) == 10
        assert all(h["fen"].split()[1] == "b" for h in holes)
    finally:
        backend.close()


def test_settings_course_switch_does_not_mutate_creator_backend(qapp):
    """Switching courses inside non-modal UnifiedSettingsDialog must not mutate CreatorWindow's live backend."""
    # Create two distinct repertoires on disk
    b_setup = CreatorBackend()
    b_setup.load_repertoire("WhiteCourse", is_test=False)
    b_setup.set_meta("color", "w")
    b_setup.close()

    b_setup2 = CreatorBackend()
    b_setup2.load_repertoire("BlackCourse", is_test=False)
    b_setup2.set_meta("color", "b")
    b_setup2.close()

    # CreatorWindow's live backend is loaded with WhiteCourse
    creator_backend = CreatorBackend()
    creator_backend.load_repertoire("WhiteCourse", is_test=False)
    try:
        dlg = UnifiedSettingsDialog(parent=None, backend=creator_backend, initial_section="creator")
        try:
            assert creator_backend.active_repo_name == "WhiteCourse"
            assert creator_backend.get_repertoire_color() == "w"

            # Switch Settings dropdown to BlackCourse
            idx_black = dlg.combo_active_repo.findData("BlackCourse")
            if idx_black == -1:
                idx_black = dlg.combo_active_repo.findText("BlackCourse")
            assert idx_black >= 0
            dlg.combo_active_repo.setCurrentIndex(idx_black)
            qapp.processEvents()

            settings_backend = dlg.ensure_backend_for_active_repo()
            assert settings_backend is not None
            assert settings_backend.active_repo_name == "BlackCourse"
            assert settings_backend is not creator_backend

            # CreatorWindow's live backend MUST remain untouched on WhiteCourse
            assert creator_backend.active_repo_name == "WhiteCourse"
            assert creator_backend.get_repertoire_color() == "w"

            # Switching back to WhiteCourse reuses creator_backend
            idx_white = dlg.combo_active_repo.findData("WhiteCourse")
            if idx_white == -1:
                idx_white = dlg.combo_active_repo.findText("WhiteCourse")
            assert idx_white >= 0
            dlg.combo_active_repo.setCurrentIndex(idx_white)
            qapp.processEvents()
            assert dlg.ensure_backend_for_active_repo() is creator_backend
        finally:
            dlg.close()
            qapp.processEvents()

        assert dlg._owned_backend is None
        assert creator_backend.active_repo_name == "WhiteCourse"
    finally:
        creator_backend.close()
