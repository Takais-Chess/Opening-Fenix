import time
import chess
import pytest
from unittest.mock import patch
from PyQt6.QtCore import Qt, QPointF, QRect
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QApplication

from opening_fenix.gui.widgets.board_widget import ChessBoardWidget


@pytest.fixture
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


def _square_center(widget: ChessBoardWidget, sq: int) -> QPointF:
    _, sq_size, x_off, y_off = widget.get_metrics()
    f = chess.square_file(sq)
    r = chess.square_rank(sq)
    col = 7 - f if widget.flipped else f
    row = r if widget.flipped else 7 - r
    return QPointF(x_off + (col + 0.5) * sq_size, y_off + (row + 0.5) * sq_size)


def _mouse_event(event_type, pos: QPointF):
    return QMouseEvent(
        event_type,
        pos,
        pos,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton if event_type == QMouseEvent.Type.MouseButtonPress else Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )


def test_drag_move_triggering_opponent_slide_preserves_origin_dirty_rect(qapp):
    """
    Regression test: When a user completes a drag-and-drop move and the move_executed
    handler synchronously starts an opponent piece slide (e.g. Qd1-h5 on a flipped board),
    mouseReleaseEvent must NOT wipe _last_anim_dirty_rect or _board_snapshot.
    Otherwise, the first animation tick only repaints the shifted destination rect and
    leaves a clipped slice of the piece frozen on its origin square.
    """
    board = ChessBoardWidget()
    board.resize(600, 600)
    board.flipped = True
    # Position where Black plays ...Nc6 and White immediately replies Qh5 (d1 -> h5)
    board.set_fen("rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 2")
    board.repaint()

    def on_user_move(move: chess.Move):
        board.board.push(move)
        board.last_move = move
        opp_move = chess.Move.from_uci("d1h5")
        queen = board.board.piece_at(opp_move.from_square)
        board.start_piece_slide(queen, opp_move.from_square, opp_move.to_square, opp_move, duration_override=200.0)

    board.move_executed.connect(on_user_move)

    # Simulate drag-and-drop of Black's b8 knight to c6
    press_pos = _square_center(board, chess.B8)
    release_pos = _square_center(board, chess.C6)
    board.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, press_pos))
    board.mouseReleaseEvent(_mouse_event(QMouseEvent.Type.MouseButtonRelease, release_pos))

    assert board.is_animating is True
    assert board._board_snapshot is not None
    assert board._last_anim_dirty_rect is not None
    assert not board._last_anim_dirty_rect.isEmpty()

    origin_rect = board._square_widget_rect(chess.D1, pad=0)
    assert board._last_anim_dirty_rect.contains(origin_rect)

    # Simulate frame 0 paint at progress=0.0, then first animation tick at ~25% elapsed
    board.repaint()
    board._anim_start_time = time.perf_counter() - 0.05  # 50ms of 200ms

    captured_updates = []
    orig_update = board.update

    def spy_update(*args):
        if args and isinstance(args[0], QRect):
            captured_updates.append(QRect(args[0]))
        return orig_update(*args)

    with patch.object(board, "update", side_effect=spy_update):
        board._on_precise_anim_tick()

    assert captured_updates, "Expected a dirty-rect update on animation tick"
    assert captured_updates[0].contains(origin_rect), (
        f"First tick dirty rect {captured_updates[0]} failed to cover origin square d1 {origin_rect}"
    )

    board.abort_piece_slide()
    board.close()


def test_invalidate_snapshot_during_animation_preserves_dirty_rect(qapp):
    """
    Calling _invalidate_snapshot() while an animation is active (e.g. from a drawing
    clear or theme/resize update) must not clear _last_anim_dirty_rect.
    """
    board = ChessBoardWidget()
    board.resize(600, 600)
    board.set_fen(chess.STARTING_FEN)
    board.repaint()

    move = chess.Move.from_uci("e2e4")
    piece = board.board.piece_at(move.from_square)
    board.start_piece_slide(piece, move.from_square, move.to_square, move, duration_override=200.0)

    saved_rect = QRect(board._last_anim_dirty_rect)
    assert not saved_rect.isEmpty()

    board._invalidate_snapshot()
    assert board._board_snapshot is None
    assert board._last_anim_dirty_rect == saved_rect

    board.abort_piece_slide()
    assert board._last_anim_dirty_rect is None
    board.close()


def test_chained_animation_erases_previous_midflight_dirty_rect(qapp):
    """
    When a slide finishes and piece_slide_finished immediately starts the next slide,
    the next slide's initial update rect must include the previous slide's last painted
    mid-flight dirty rect so no ghost pixels remain on intermediate squares.
    """
    board = ChessBoardWidget()
    board.resize(600, 600)
    board.set_fen("rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2")
    board.repaint()

    # Slide 1: Qd1 -> h5
    move1 = chess.Move.from_uci("d1h5")
    board.start_piece_slide(board.board.piece_at(chess.D1), chess.D1, chess.H5, move1, duration_override=200.0)

    # Simulate last painted frame of Slide 1 being mid-flight (around f3, progress=0.5)
    board.animating_piece_data["progress"] = 0.5
    midflight_rect = board._get_anim_dirty_rect()
    board._last_anim_dirty_rect = QRect(midflight_rect)
    board._needs_full_board_paint = False
    board._last_painted_flipped = board.flipped

    captured_start_rects = []
    orig_update = board.update

    def spy_update(*args):
        if args and isinstance(args[0], QRect):
            captured_start_rects.append(QRect(args[0]))
        return orig_update(*args)

    def on_slide_finished():
        # Immediately chain Slide 2: Nb8 -> c6 (far from f3!)
        move2 = chess.Move.from_uci("b8c6")
        with patch.object(board, "update", side_effect=spy_update):
            board.start_piece_slide(board.board.piece_at(chess.B8), chess.B8, chess.C6, move2, duration_override=200.0)

    board.piece_slide_finished.connect(on_slide_finished)
    board._on_animation_finished()

    assert captured_start_rects, "Expected start_piece_slide to issue a partial update rect"
    assert captured_start_rects[0].contains(midflight_rect), (
        f"Chained slide start_rect {captured_start_rects[0]} failed to cover previous mid-flight rect {midflight_rect}"
    )

    board.abort_piece_slide()
    board.close()
