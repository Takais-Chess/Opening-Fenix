import json
import chess
import pytest

from opening_fenix.core.db.database import DatabaseManager
from opening_fenix.core.db.meta_utils import set_meta
from opening_fenix.core.db.models import (
    Position,
    Move,
    RepertoireMove,
    RepertoireLevel,
    LichessData,
    MovePriority,
    Metadata,
)
from opening_fenix.core.services.priority_service import (
    calculate_priority_scores,
    calculate_local_priority_scores,
    detect_islands,
)
from opening_fenix.core.services.repair_service import zero_unreachable_active_priorities
from opening_fenix.core.services.creator.creator_backend import CreatorBackend
from opening_fenix.core.utils import get_repertoire_db_path


def _fen4(board: chess.Board) -> str:
    return " ".join(board.fen().split(" ")[:4])


def _make_pos(session, cache, board: chess.Board) -> Position:
    f = _fen4(board)
    if f in cache:
        return cache[f]
    pos = Position(fen=f)
    session.add(pos)
    session.flush()
    cache[f] = pos
    return pos


def _add_line(session, pos_cache, moves_san, active_map=None, level=1):
    """Plays moves_san from starting position, creating Positions, Moves, and RepertoireMoves.
    Returns list of Move objects.
    """
    active_map = active_map or {}
    b = chess.Board()
    prev_pos = _make_pos(session, pos_cache, b)
    created = []
    for idx, san in enumerate(moves_san):
        mv = b.parse_san(san)
        uci = mv.uci()
        b.push(mv)
        next_pos = _make_pos(session, pos_cache, b)
        db_m = (
            session.query(Move)
            .filter_by(from_position_id=prev_pos.id, uci=uci)
            .first()
        )
        if not db_m:
            db_m = Move(
                from_position_id=prev_pos.id,
                to_position_id=next_pos.id,
                uci=uci,
                san=san,
            )
            session.add(db_m)
            session.flush()
            is_act = active_map.get(idx, True)
            session.add(RepertoireMove(move_id=db_m.id, level=level, is_active=is_act))
            session.flush()
        created.append(db_m)
        prev_pos = next_pos
    return created


def test_global_priority_ignores_inactive_opponent_transposition(mock_user_dir):
    """
    Black repertoire where White has two move orders reaching the same position:
      - Path A (high Lichess prob 0.8): 1.d4 Nf6 2.c4 g6 3.Nc3 (inactive opponent move) -> P_target
      - Path B (low Lichess prob 0.1):  1.c4 Nf6 2.Nc3 g6 3.d4 (active opponent move)  -> P_target
    After P_target: Black plays 3...Bg7.
    Global calculate_priority_scores must NOT let inactive 3.Nc3 inflate 3...Bg7.
    """
    repo_name = "test_global_inactive_opp"
    db = DatabaseManager(get_repertoire_db_path(repo_name))
    session = db.get_session()
    session.add(Metadata(key="color", value="b"))
    session.add(Metadata(key="lichess_elo", value="high"))
    pos_cache = {}

    # Path A: 1.d4 Nf6 2.c4 g6 3.Nc3 Bg7
    line_a = _add_line(session, pos_cache, ["d4", "Nf6", "c4", "g6", "Nc3", "Bg7"])
    # Path B: 1.c4 Nf6 2.Nc3 g6 3.d4 Bg7  (transposes into exact same position before Bg7)
    line_b = _add_line(session, pos_cache, ["c4", "Nf6", "Nc3", "g6", "d4", "Bg7"])

    assert line_a[4].to_position_id == line_b[4].to_position_id
    assert line_a[5].id == line_b[5].id  # shared 3...Bg7

    # Mark opponent move 3.Nc3 (line_a[4]) as INACTIVE
    rm_nc3 = session.query(RepertoireMove).filter_by(move_id=line_a[4].id).first()
    rm_nc3.is_active = False

    # Lichess data at root (White turn): d4=800, c4=100, e4=100 (total 1000)
    root_fen = _fen4(chess.Board())
    session.add(LichessData(
        fen=root_fen,
        elo_range="high",
        moves_json=json.dumps({"d2d4": {"total": 800}, "c2c4": {"total": 100}, "e2e4": {"total": 100}}),
    ))
    session.commit()
    ids = {
        "d4": line_a[0].id,
        "a_nc3": line_a[4].id,
        "b_d4": line_b[4].id,
        "bg7": line_a[5].id,
    }
    session.close()

    ok, msg = calculate_priority_scores(repo_name, "high")
    assert ok, msg

    session = db.get_session()
    # Inactive opponent move 3.Nc3 must be 0.0
    assert session.get(Move, ids["a_nc3"]).priority_score == pytest.approx(0.0)
    # Active opponent move 3.d4 on Path B has reach prob 0.1
    assert session.get(Move, ids["b_d4"]).priority_score == pytest.approx(0.1)
    # Shared 3...Bg7 must get ONLY Path B's active prob (0.1), NOT Path A's 0.8!
    assert session.get(Move, ids["bg7"]).priority_score == pytest.approx(0.1)

    mp = {r.move_id: r.priority_score for r in session.query(MovePriority).filter_by(elo_range="high").all()}
    assert mp[ids["a_nc3"]] == pytest.approx(0.0)
    assert mp[ids["bg7"]] == pytest.approx(0.1)

    session.close()
    db.close()


def test_global_priority_inactive_opponent_no_lichess_fallback(mock_user_dir):
    """When no Lichess data exists, inactive opponent move gets 0.0 and does not steal fallback split."""
    repo_name = "test_global_inactive_fallback"
    db = DatabaseManager(get_repertoire_db_path(repo_name))
    session = db.get_session()
    session.add(Metadata(key="color", value="w"))
    pos_cache = {}

    l1 = _add_line(session, pos_cache, ["e4", "e5"])
    l2 = _add_line(session, pos_cache, ["e4", "c5"])
    rm_c5 = session.query(RepertoireMove).filter_by(move_id=l2[1].id).first()
    rm_c5.is_active = False
    session.commit()
    m_e5_id, m_c5_id = l1[1].id, l2[1].id
    session.close()

    ok, msg = calculate_priority_scores(repo_name, "high")
    assert ok, msg

    session = db.get_session()
    assert session.get(Move, m_c5_id).priority_score == pytest.approx(0.0)
    assert session.get(Move, m_e5_id).priority_score == pytest.approx(1.0)
    session.close()
    db.close()


def test_local_priority_deactivating_user_move_zeros_subtree_and_lowers_transposition(mock_user_dir):
    """
    Reproduces the exact KID 6...e5 / 7...Ng4 bug:
      - Path A (high prob 0.8): 1.d4 Nf6 2.c4 g6 3.Nc3 (user plays d6 -> 4.e4 -> target)
      - Path B (low prob 0.1):  1.c4 Nf6 2.Nc3 g6 3.d4 (user plays d6 -> 4.e4 -> target)
    Actually let's branch on a USER move with two transposing paths:
      - High-prio branch (0.8): 1.d4 Nf6 2.c4 g6 3.Nc3 Bg7 4.e4 d6  -> target
      - Low-prio branch (0.1):  1.c4 Nf6 2.Nc3 g6 3.d4 Bg7 4.e4 d6  -> target
    Target continues: 5.Nf3 O-O.
    When user deactivates 1...Nf6? Wait: let's deactivate user move 2...g6 on Path A ONLY
    (by making Path A diverge at move 1: 1.d4 d6 2.c4 Nf6 3.Nc3 g6 vs 1.c4 Nf6 2.Nc3 g6 3.d4 d6).
    Then deactivating 1...d6 (user move on high-prob 1.d4) must:
      1. Zero 1...d6 AND every move solely behind 1...d6 (2.c4, 2...Nf6, 3.Nc3, 3...g6)
         in BOTH Move.priority_score AND MovePriority across all Elos!
      2. Lower the shared transposition continuation (4.e4, 4...Bg7) from 0.8 down to 0.1!
    """
    repo_name = "test_local_user_deactivate_transpos"
    db = DatabaseManager(get_repertoire_db_path(repo_name))
    session = db.get_session()
    session.add(Metadata(key="color", value="b"))
    set_meta(session, "lichess_elo", "mid")
    set_meta(session, "lichess_elos", "mid,high")
    pos_cache = {}

    # High-prob path via 1.d4 (0.8 in mid, 0.7 in high)
    line_a = _add_line(session, pos_cache, ["d4", "d6", "c4", "Nf6", "Nc3", "g6", "e4", "Bg7"])
    # Low-prob path via 1.c4 (0.1 in mid, 0.2 in high)
    line_b = _add_line(session, pos_cache, ["c4", "Nf6", "Nc3", "g6", "d4", "d6", "e4", "Bg7"])

    assert line_a[5].to_position_id == line_b[5].to_position_id
    assert line_a[6].id == line_b[6].id  # shared 4.e4
    assert line_a[7].id == line_b[7].id  # shared 4...Bg7

    root_fen = _fen4(chess.Board())
    session.add(LichessData(
        fen=root_fen,
        elo_range="mid",
        moves_json=json.dumps({"d2d4": {"total": 800}, "c2c4": {"total": 100}, "e2e4": {"total": 100}}),
    ))
    session.add(LichessData(
        fen=root_fen,
        elo_range="high",
        moves_json=json.dumps({"d2d4": {"total": 700}, "c2c4": {"total": 200}, "e2e4": {"total": 100}}),
    ))
    session.commit()
    a_d6_id = line_a[1].id
    a_d6_from = line_a[1].from_position_id
    a_dead_ids = [m.id for m in line_a[1:6]]  # 1...d6, 2.c4, 2...Nf6, 3.Nc3, 3...g6
    shared_e4_id = line_a[6].id
    shared_bg7_id = line_a[7].id
    session.close()

    # Initial global calculation for both Elos
    assert calculate_priority_scores(repo_name, "mid")[0]
    assert calculate_priority_scores(repo_name, "high")[0]

    session = db.get_session()
    # Before deactivation, shared 4.e4 and 4...Bg7 have Path A's 0.8 (mid) / 0.7 (high)
    assert session.get(Move, shared_e4_id).priority_score == pytest.approx(0.8)
    assert session.get(Move, shared_bg7_id).priority_score == pytest.approx(0.8)

    # Deactivate user move 1...d6 on Path A and run LOCAL recalculation
    rm_d6 = session.query(RepertoireMove).filter_by(move_id=a_d6_id).first()
    rm_d6.is_active = False
    session.flush()

    ok, msg = calculate_local_priority_scores(session, a_d6_from, "mid")
    assert ok, msg
    session.commit()
    session.expire_all()

    # Every move in the deactivated subtree must be 0.0 in Move.priority_score
    for mid in a_dead_ids:
        assert session.get(Move, mid).priority_score == pytest.approx(0.0), f"Move {mid} was not zeroed!"

    # Shared transposition target must drop from 0.8 -> 0.1 (Path B's active prob)
    assert session.get(Move, shared_e4_id).priority_score == pytest.approx(0.1)
    assert session.get(Move, shared_bg7_id).priority_score == pytest.approx(0.1)

    # Multi-Elo MovePriority table must ALSO be updated for BOTH mid and high!
    mp = {(r.move_id, r.elo_range): r.priority_score for r in session.query(MovePriority).all()}
    for mid in a_dead_ids:
        assert mp[(mid, "mid")] == pytest.approx(0.0)
        assert mp[(mid, "high")] == pytest.approx(0.0)
    assert mp[(shared_e4_id, "mid")] == pytest.approx(0.1)
    assert mp[(shared_bg7_id, "mid")] == pytest.approx(0.1)
    assert mp[(shared_e4_id, "high")] == pytest.approx(0.2)
    assert mp[(shared_bg7_id, "high")] == pytest.approx(0.2)

    # Re-activating 1...d6 must restore the full 0.8 (mid) / 0.7 (high)
    rm_d6 = session.query(RepertoireMove).filter_by(move_id=a_d6_id).first()
    rm_d6.is_active = True
    session.flush()
    ok, msg = calculate_local_priority_scores(session, a_d6_from, "mid")
    assert ok, msg
    session.commit()
    session.expire_all()

    assert session.get(Move, shared_bg7_id).priority_score == pytest.approx(0.8)
    mp2 = {(r.move_id, r.elo_range): r.priority_score for r in session.query(MovePriority).all()}
    assert mp2[(shared_bg7_id, "high")] == pytest.approx(0.7)

    session.close()
    db.close()


def test_local_priority_deactivating_opponent_move_zeros_subtree_and_lowers_transposition(mock_user_dir):
    """Deactivating an OPPONENT move via local recalc must zero it, zero its subtree, and lower transpositions."""
    repo_name = "test_local_opp_deactivate"
    db = DatabaseManager(get_repertoire_db_path(repo_name))
    session = db.get_session()
    session.add(Metadata(key="color", value="b"))
    set_meta(session, "lichess_elo", "high")
    pos_cache = {}

    # High-prob opponent move 1.d4 (0.8) -> 1...Nf6 -> 2.c4 -> 2...g6 -> 3.Nc3 -> 3...Bg7
    line_a = _add_line(session, pos_cache, ["d4", "Nf6", "c4", "g6", "Nc3", "Bg7"])
    # Low-prob opponent move 1.c4 (0.1) -> 1...Nf6 -> 2.Nc3 -> 2...g6 -> 3.d4 -> 3...Bg7
    line_b = _add_line(session, pos_cache, ["c4", "Nf6", "Nc3", "g6", "d4", "Bg7"])

    root_fen = _fen4(chess.Board())
    session.add(LichessData(
        fen=root_fen,
        elo_range="high",
        moves_json=json.dumps({"d2d4": {"total": 800}, "c2c4": {"total": 100}, "e2e4": {"total": 100}}),
    ))
    session.commit()
    d4_id = line_a[0].id
    root_id = line_a[0].from_position_id
    a_private_ids = [m.id for m in line_a[:5]]
    shared_bg7_id = line_a[5].id
    session.close()

    assert calculate_priority_scores(repo_name, "high")[0]

    session = db.get_session()
    assert session.get(Move, shared_bg7_id).priority_score == pytest.approx(0.8)

    # Mark opponent move 1.d4 inactive
    rm_d4 = session.query(RepertoireMove).filter_by(move_id=d4_id).first()
    rm_d4.is_active = False
    session.flush()

    ok, msg = calculate_local_priority_scores(session, root_id, "high")
    assert ok, msg
    session.commit()
    session.expire_all()

    for mid in a_private_ids:
        assert session.get(Move, mid).priority_score == pytest.approx(0.0)
    assert session.get(Move, shared_bg7_id).priority_score == pytest.approx(0.1)

    session.close()
    db.close()


def test_local_priority_ignores_stale_inactive_incoming_in_start_prob(mock_user_dir):
    """If an inactive incoming move still has a stale high priority_score, local recalc must ignore it."""
    repo_name = "test_local_stale_incoming"
    db = DatabaseManager(get_repertoire_db_path(repo_name))
    session = db.get_session()
    session.add(Metadata(key="color", value="b"))
    pos_cache = {}

    line_a = _add_line(session, pos_cache, ["d4", "Nf6", "c4", "g6", "Nc3", "Bg7"])
    line_b = _add_line(session, pos_cache, ["c4", "Nf6", "Nc3", "g6", "d4", "Bg7"])

    # Simulate legacy DB state: 3.Nc3 is inactive, yet still has stale priority_score=0.8!
    session.query(RepertoireMove).filter_by(move_id=line_a[4].id).update({"is_active": False})
    line_a[4].priority_score = 0.8
    line_b[4].priority_score = 0.1
    line_a[5].priority_score = 0.8  # stale inflated Bg7
    session.commit()

    target_pos_id = line_a[5].from_position_id
    ok, msg = calculate_local_priority_scores(session, target_pos_id, "high")
    assert ok, msg
    session.commit()
    session.expire_all()

    assert session.get(Move, line_a[5].id).priority_score == pytest.approx(0.1)
    session.close()
    db.close()


def test_get_pos_prio_excludes_inactive_incoming_moves(mock_user_dir):
    """CreatorBackend._get_pos_prio must not sum inactive incoming moves."""
    repo_name = "test_pos_prio_inactive"
    db = DatabaseManager(get_repertoire_db_path(repo_name))
    session = db.get_session()
    session.add(Metadata(key="color", value="b"))
    session.add(RepertoireLevel(name="Basics", order=1))
    pos_cache = {}

    line_a = _add_line(session, pos_cache, ["d4", "Nf6", "c4", "g6", "Nc3", "Bg7"])
    line_b = _add_line(session, pos_cache, ["c4", "Nf6", "Nc3", "g6", "d4", "Bg7"])

    # Mark 3.Nc3 inactive with stale high priority_score
    session.query(RepertoireMove).filter_by(move_id=line_a[4].id).update({"is_active": False})
    line_a[4].priority_score = 0.5
    line_b[4].priority_score = 0.05
    target_pid = line_a[4].to_position_id
    session.commit()
    session.close()
    db.close()

    backend = CreatorBackend()
    backend.load_repertoire(repo_name)
    try:
        assert backend._get_pos_prio(target_pid) == pytest.approx(0.05)
    finally:
        backend.close()


def test_zero_unreachable_active_priorities_clears_move_priority_table(mock_user_dir):
    """zero_unreachable_active_priorities must zero both Move.priority_score and MovePriority across Elos."""
    repo_name = "test_zero_unreach_mp"
    db = DatabaseManager(get_repertoire_db_path(repo_name))
    session = db.get_session()
    session.add(Metadata(key="color", value="w"))
    pos_cache = {}

    line = _add_line(session, pos_cache, ["e4", "e5", "Nf3", "Nc6"])
    # Make 2.Nf3 inactive so 2.Nf3 and 2...Nc6 are unreachable
    session.query(RepertoireMove).filter_by(move_id=line[2].id).update({"is_active": False})
    for m in line:
        m.priority_score = 0.5
        session.add(MovePriority(move_id=m.id, elo_range="mid", priority_score=0.5))
        session.add(MovePriority(move_id=m.id, elo_range="high", priority_score=0.4))
    session.commit()

    changed = zero_unreachable_active_priorities(session)
    assert changed == 2  # Nf3 and Nc6
    session.commit()
    session.expire_all()

    # Active reachable e4, e5 stay 0.5; unreachable Nf3, Nc6 become 0.0 in BOTH tables
    assert session.get(Move, line[0].id).priority_score == pytest.approx(0.5)
    assert session.get(Move, line[1].id).priority_score == pytest.approx(0.5)
    assert session.get(Move, line[2].id).priority_score == pytest.approx(0.0)
    assert session.get(Move, line[3].id).priority_score == pytest.approx(0.0)

    mp = {(r.move_id, r.elo_range): r.priority_score for r in session.query(MovePriority).all()}
    assert mp[(line[0].id, "mid")] == pytest.approx(0.5)
    assert mp[(line[0].id, "high")] == pytest.approx(0.4)
    assert mp[(line[2].id, "mid")] == pytest.approx(0.0)
    assert mp[(line[2].id, "high")] == pytest.approx(0.0)
    assert mp[(line[3].id, "mid")] == pytest.approx(0.0)
    assert mp[(line[3].id, "high")] == pytest.approx(0.0)

    session.close()
    db.close()


def test_detect_islands_respects_inactive_moves(mock_user_dir):
    """detect_islands must treat positions behind an inactive move as unreachable islands."""
    repo_name = "test_islands_inactive"
    db = DatabaseManager(get_repertoire_db_path(repo_name))
    session = db.get_session()
    session.add(Metadata(key="color", value="w"))
    pos_cache = {}

    line = _add_line(session, pos_cache, ["e4", "e5", "Nf3"])
    # Mark 1...e5 (opponent move) inactive -> position after e5 and Nf3 become unreachable
    session.query(RepertoireMove).filter_by(move_id=line[1].id).update({"is_active": False})
    session.commit()
    session.close()
    db.close()

    ok, report = detect_islands(repo_name)
    assert ok
    assert "unreachable 'island' positions" in report


def test_creator_toggle_and_delete_move_clear_transposition_inflation(mock_user_dir):
    """End-to-end CreatorBackend.toggle_move_active and delete_move must never leave inflated transpositions."""
    repo_name = "test_creator_e2e_prio"
    db = DatabaseManager(get_repertoire_db_path(repo_name))
    session = db.get_session()
    session.add(Metadata(key="color", value="b"))
    session.add(Metadata(key="lichess_elo", value="high"))
    session.add(RepertoireLevel(name="Basics", order=1))
    pos_cache = {}

    line_a = _add_line(session, pos_cache, ["d4", "d6", "c4", "Nf6", "Nc3", "g6", "e4", "Bg7"])
    line_b = _add_line(session, pos_cache, ["c4", "Nf6", "Nc3", "g6", "d4", "d6", "e4", "Bg7"])

    root_fen = _fen4(chess.Board())
    session.add(LichessData(
        fen=root_fen,
        elo_range="high",
        moves_json=json.dumps({"d2d4": {"total": 800}, "c2c4": {"total": 100}, "e2e4": {"total": 100}}),
    ))
    session.commit()
    d6_a_id = line_a[1].id
    a_mid_id = line_a[4].id  # 3.Nc3 on Path A
    shared_bg7_id = line_a[7].id
    d4_pos_fen = session.get(Position, line_a[1].from_position_id).fen
    session.close()
    db.close()

    assert calculate_priority_scores(repo_name, "high")[0]

    backend = CreatorBackend()
    backend.load_repertoire(repo_name)
    try:
        assert backend.session.get(Move, shared_bg7_id).priority_score == pytest.approx(0.8)

        # Toggle 1...d6 OFF -> Path A dead, Bg7 must drop to 0.1
        new_state = backend.toggle_move_active(d6_a_id)
        assert new_state is False
        backend.session.expire_all()
        assert backend.session.get(Move, a_mid_id).priority_score == pytest.approx(0.0)
        assert backend.session.get(Move, shared_bg7_id).priority_score == pytest.approx(0.1)

        # Toggle 1...d6 back ON -> Bg7 returns to 0.8
        new_state = backend.toggle_move_active(d6_a_id)
        assert new_state is True
        backend.session.expire_all()
        assert backend.session.get(Move, shared_bg7_id).priority_score == pytest.approx(0.8)

        # Delete 1...d6 on Path A -> surviving transposition target Bg7 must drop to 0.1!
        backend.delete_move("d7d6", d4_pos_fen)
        backend.session.expire_all()
        assert backend.session.get(Move, shared_bg7_id).priority_score == pytest.approx(0.1)
    finally:
        backend.close()
