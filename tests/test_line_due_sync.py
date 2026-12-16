import datetime
from unittest.mock import MagicMock

import pytest

from opening_fenix.core.db.models import Move, Position, TrainingData
from opening_fenix.core.services.training_service import TrainingManager


class _MockRepoMgr:
    def __init__(self, name="test_sync_repo", color="w"):
        self.active_repertoire_name = name
        self.repo_session = MagicMock()
        self._color = color

    def get_repertoire_color(self):
        return self._color


def _setup_linear_line(tm: TrainingManager, length: int = 4):
    """Create a linear chain of positions 1->2->...->(length+1) and moves 10..10+length-1."""
    positions = {}
    moves = {}
    parent_cache = {}
    forward_cache = {}

    for i in range(1, length + 2):
        turn = "w" if i % 2 == 1 else "b"
        fen = f"rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR {turn} KQkq - 0 {i}"
        positions[i] = Position(id=i, fen=fen)

    for idx in range(length):
        mid = 10 + idx
        from_id = idx + 1
        to_id = idx + 2
        uci = f"a{idx + 1}a{idx + 2}"
        m = Move(id=mid, from_position_id=from_id, to_position_id=to_id, uci=uci, san=uci, priority_score=1.0)
        moves[mid] = m
        forward_cache[from_id] = [m]
        parent_cache[to_id] = [m]

    tm._pos_cache = positions
    tm._move_by_id_cache = moves
    tm._move_by_fen_uci_cache = {(positions[m.from_position_id].fen, m.uci): m for m in moves.values()}
    tm._forward_moves_cache = forward_cache
    tm._move_parent_cache = parent_cache
    tm._rep_move_cache = {mid: MagicMock(level=1) for mid in moves}
    tm._moves_by_level = {1: list(moves.values())}
    tm._td_cache = {}
    tm._norm_td_cache = {}
    return positions, moves


def _seed_td(tm: TrainingManager, pos: Position, move: Move, box: int, next_due: datetime.datetime) -> TrainingData:
    td = TrainingData(
        repertoire_name=tm.repertoire_manager.active_repertoire_name,
        fen=pos.fen,
        move_uci=move.uci,
        box=box,
        streak=box,
        next_due=next_due,
    )
    tm.user_session.add(td)
    tm.user_session.commit()
    tm._td_cache[(pos.fen, move.uci)] = td
    return td


def test_day_boundary_alignment():
    # Normal afternoon time: Box 2 (1 day) -> tomorrow at 04:00 AM
    now = datetime.datetime(2026, 12, 16, 14, 30, 0)
    assert TrainingManager._compute_aligned_next_due(now, datetime.timedelta(minutes=5)) == now + datetime.timedelta(minutes=5)
    assert TrainingManager._compute_aligned_next_due(now, datetime.timedelta(days=1)) == datetime.datetime(2026, 12, 17, 4, 0, 0)
    assert TrainingManager._compute_aligned_next_due(now, datetime.timedelta(days=3)) == datetime.datetime(2026, 12, 19, 4, 0, 0)

    # Late night (01:30 AM) belongs to logical previous day, so +1 day -> 04:00 AM of same calendar day
    late_now = datetime.datetime(2026, 12, 16, 1, 30, 0)
    assert TrainingManager._compute_aligned_next_due(late_now, datetime.timedelta(days=1)) == datetime.datetime(2026, 12, 16, 4, 0, 0)


def test_box4_can_pull_1_day_forward_and_respects_10_percent_cap(monkeypatch, tmp_path):
    monkeypatch.setattr("opening_fenix.core.services.training_service.get_user_dir", lambda: str(tmp_path))
    tm = TrainingManager("prof_sync_1", _MockRepoMgr())
    positions, moves = _setup_linear_line(tm, length=4)

    now = datetime.datetime.now()
    day_4 = TrainingManager._compute_aligned_next_due(now, datetime.timedelta(days=4))
    day_6 = TrainingManager._compute_aligned_next_due(now, datetime.timedelta(days=6))

    # Move 10 (A): Box 4 (9d -> max_pull 1d), due in 4 days -> should pull to Day 3
    td_a = _seed_td(tm, positions[1], moves[10], box=4, next_due=day_4)
    # Move 11 (B): Box 5 (21d -> max_pull 2.1d), due in 6 days (3d away from Day 3) -> should NOT pull
    td_b = _seed_td(tm, positions[2], moves[11], box=5, next_due=day_6)
    # Move 12 (C): Box 2 -> passes to Box 3 (3 days)
    _seed_td(tm, positions[3], moves[12], box=2, next_due=now - datetime.timedelta(minutes=1))
    # Move 13 (D): Box 5 (21d -> max_pull 2.1d), due in 4 days (1d away from Day 3) -> should pull to Day 3
    td_d = _seed_td(tm, positions[4], moves[13], box=5, next_due=day_4)

    tm.register_success(12, True)
    td_c = tm._td_cache[(positions[3].fen, moves[12].uci)]
    expected_day_3 = TrainingManager._compute_aligned_next_due(td_c.last_review, datetime.timedelta(days=3))

    assert td_c.box == 3
    assert td_c.next_due == expected_day_3
    assert td_a.next_due == expected_day_3  # Box 4 pulled 1 day forward
    assert td_d.next_due == expected_day_3  # Box 5 pulled 1 day forward
    assert td_b.next_due == day_6           # Box 5 NOT pulled 3 days forward (> 10%)


def test_box3_is_not_pulled_across_day_boundary(monkeypatch, tmp_path):
    monkeypatch.setattr("opening_fenix.core.services.training_service.get_user_dir", lambda: str(tmp_path))
    tm = TrainingManager("prof_sync_2", _MockRepoMgr())
    positions, moves = _setup_linear_line(tm, length=2)

    now = datetime.datetime.now()
    day_2 = TrainingManager._compute_aligned_next_due(now, datetime.timedelta(days=2))

    # Move 10 (A): Box 3 (3d -> max_pull 0.3d < 1d), due in 2 days -> should NOT pull to Day 1
    td_a = _seed_td(tm, positions[1], moves[10], box=3, next_due=day_2)
    # Move 11 (B): Box 1 -> passes to Box 2 (1 day)
    _seed_td(tm, positions[2], moves[11], box=1, next_due=now - datetime.timedelta(minutes=1))

    tm.register_success(11, True)
    assert td_a.next_due == day_2


def test_reverse_pull_pulls_reviewed_move_to_earlier_neighbor(monkeypatch, tmp_path):
    monkeypatch.setattr("opening_fenix.core.services.training_service.get_user_dir", lambda: str(tmp_path))
    tm = TrainingManager("prof_sync_3", _MockRepoMgr())
    positions, moves = _setup_linear_line(tm, length=2)

    now = datetime.datetime.now()
    day_19 = TrainingManager._compute_aligned_next_due(now, datetime.timedelta(days=19))

    # Move 10 (A) is due in 19 days
    _seed_td(tm, positions[1], moves[10], box=5, next_due=day_19)
    # Move 11 (B) is Box 4 -> passes to Box 5 (21d, max_pull 2.1d), gap is 2 days <= 2.1d
    _seed_td(tm, positions[2], moves[11], box=4, next_due=now - datetime.timedelta(minutes=1))

    tm.register_success(11, True)
    td_b = tm._td_cache[(positions[2].fen, moves[11].uci)]
    assert td_b.box == 5
    assert td_b.next_due == day_19


def test_mistake_does_not_pull_neighbors_to_5_minutes(monkeypatch, tmp_path):
    monkeypatch.setattr("opening_fenix.core.services.training_service.get_user_dir", lambda: str(tmp_path))
    tm = TrainingManager("prof_sync_4", _MockRepoMgr())
    positions, moves = _setup_linear_line(tm, length=2)

    now = datetime.datetime.now()
    day_4 = TrainingManager._compute_aligned_next_due(now, datetime.timedelta(days=4))
    td_a = _seed_td(tm, positions[1], moves[10], box=4, next_due=day_4)
    _seed_td(tm, positions[2], moves[11], box=3, next_due=now - datetime.timedelta(minutes=1))

    tm.register_success(11, False)
    td_b = tm._td_cache[(positions[2].fen, moves[11].uci)]
    assert td_b.box == 1
    assert td_a.next_due == day_4


def test_transposition_and_branch_points_isolate_other_lines(monkeypatch, tmp_path):
    monkeypatch.setattr("opening_fenix.core.services.training_service.get_user_dir", lambda: str(tmp_path))
    tm = TrainingManager("prof_sync_5", _MockRepoMgr())

    # Graph:
    #   pos1 -m10-> pos3 (transposition: also pos2 -m11-> pos3)
    #   pos3 -m12-> pos4
    #   pos4 -m13-> pos5  AND  pos4 -m14-> pos6 (branch at pos4)
    p1 = Position(id=1, fen="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1")
    p2 = Position(id=2, fen="rnbqkbnr/pppppppp/8/8/3P4/8/PPP1PPPP/RNBQKBNR b KQkq - 0 1")
    p3 = Position(id=3, fen="rnbqkbnr/pppppppp/8/8/3PP3/8/PPP2PPP/RNBQKBNR b KQkq - 0 2")
    p4 = Position(id=4, fen="rnbqkbnr/ppp1pppp/8/3p4/3PP3/8/PPP2PPP/RNBQKBNR w KQkq - 0 3")
    p5 = Position(id=5, fen="rnbqkbnr/ppp1pppp/8/3P4/3P4/8/PPP2PPP/RNBQKBNR b KQkq - 0 3")
    p6 = Position(id=6, fen="rnbqkbnr/ppp1pppp/8/3p4/3PP3/2N5/PPP2PPP/R1BQKBNR b KQkq - 1 3")

    m10 = Move(id=10, from_position_id=1, to_position_id=3, uci="d2d4", san="d4", priority_score=1.0)
    m11 = Move(id=11, from_position_id=2, to_position_id=3, uci="e2e4", san="e4", priority_score=1.0)
    m12 = Move(id=12, from_position_id=3, to_position_id=4, uci="d7d5", san="d5", priority_score=1.0)
    m13 = Move(id=13, from_position_id=4, to_position_id=5, uci="e4d5", san="exd5", priority_score=1.0)
    m14 = Move(id=14, from_position_id=4, to_position_id=6, uci="b1c3", san="Nc3", priority_score=1.0)

    tm._pos_cache = {1: p1, 2: p2, 3: p3, 4: p4, 5: p5, 6: p6}
    tm._move_by_id_cache = {10: m10, 11: m11, 12: m12, 13: m13, 14: m14}
    tm._move_by_fen_uci_cache = {(tm._pos_cache[m.from_position_id].fen, m.uci): m for m in tm._move_by_id_cache.values()}
    tm._forward_moves_cache = {1: [m10], 2: [m11], 3: [m12], 4: [m13, m14]}
    tm._move_parent_cache = {3: [m10, m11], 4: [m12], 5: [m13], 6: [m14]}
    tm._rep_move_cache = {mid: MagicMock(level=1) for mid in tm._move_by_id_cache}
    tm._moves_by_level = {1: list(tm._move_by_id_cache.values())}
    tm._td_cache = {}
    tm._norm_td_cache = {}

    now = datetime.datetime.now()
    day_4 = TrainingManager._compute_aligned_next_due(now, datetime.timedelta(days=4))

    td_m10 = _seed_td(tm, p1, m10, box=4, next_due=day_4)
    td_m11 = _seed_td(tm, p2, m11, box=4, next_due=day_4)
    _seed_td(tm, p3, m12, box=2, next_due=now - datetime.timedelta(minutes=1))
    td_m13 = _seed_td(tm, p4, m13, box=4, next_due=day_4)
    td_m14 = _seed_td(tm, p4, m14, box=4, next_due=day_4)

    # Review m12 (post-transposition, pre-branch) -> Box 3 (3 days)
    tm.register_success(12, True)

    # Should NOT cross transposition (m10, m11) or branch (m13, m14)
    assert td_m10.next_due == day_4
    assert td_m11.next_due == day_4
    assert td_m13.next_due == day_4
    assert td_m14.next_due == day_4
