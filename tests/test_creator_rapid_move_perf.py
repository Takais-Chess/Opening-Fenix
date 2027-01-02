import chess
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtTest import QTest

import opening_fenix.creator.creator_window as cw_mod


def test_board_widget_emits_drag_finished_on_release(creator_window, qtbot):
    board_widget = creator_window.board_widget
    board_widget.resize(480, 480)
    board_widget.show()
    qtbot.waitExposed(board_widget)

    emitted = []
    board_widget.drag_finished.connect(lambda: emitted.append(True))

    _, sq_size, x_off, y_off = board_widget.get_metrics()
    # White pawn on e2 (file 4, rank 1 -> row 6 unflipped)
    col, row = 4, 6
    start_pos = QPointF(x_off + (col + 0.5) * sq_size, y_off + (row + 0.5) * sq_size).toPoint()
    # Target e4 (file 4, rank 3 -> row 4 unflipped)
    end_pos = QPointF(x_off + (col + 0.5) * sq_size, y_off + (4 + 0.5) * sq_size).toPoint()

    QTest.mousePress(board_widget, Qt.MouseButton.LeftButton, pos=start_pos)
    assert board_widget.dragging_piece is not None
    QTest.mouseMove(board_widget, end_pos)
    QTest.mouseRelease(board_widget, Qt.MouseButton.LeftButton, pos=end_pos)

    assert len(emitted) == 1
    assert board_widget.dragging_piece is None


def test_engine_and_cloud_callbacks_defer_while_dragging(creator_window, monkeypatch):
    board_widget = creator_window.board_widget
    cur_fen = board_widget.board.fen()

    rendered = []
    finished = []
    cloud = []

    monkeypatch.setattr(creator_window, "_render_engine_lines", lambda d: rendered.append(d))
    monkeypatch.setattr(
        creator_window.backend,
        "handle_engine_analysis_finished",
        lambda f, d, l: finished.append((f, d)) or False,
    )

    # Start dragging a piece
    board_widget.dragging_piece = chess.Piece(chess.PAWN, chess.WHITE)

    sample_lines = [{"score": "+0.20", "depth": 12, "pv": "e4 e5", "first_uci": "e2e4"}]
    creator_window.update_engine_output(sample_lines)
    creator_window.on_engine_analysis_finished(cur_fen, 12, [])
    creator_window._engine_cloud_req_id = 1
    creator_window._engine_active_fen = cur_fen
    creator_window.btn_engine_toggle.blockSignals(True)
    creator_window.btn_engine_toggle.setChecked(True)
    creator_window.btn_engine_toggle.blockSignals(False)
    creator_window._on_cloud_eval_ready(cur_fen, 1, {"depth": 30, "multipv_count": 3, "lines": []})

    assert rendered == []
    assert finished == []
    assert creator_window._deferred_engine_output == sample_lines
    assert creator_window._deferred_engine_finished == (cur_fen, 12, [])
    assert creator_window._deferred_cloud_eval == (cur_fen, 1, {"depth": 30, "multipv_count": 3, "lines": []})

    # Re-enter finished handler cleanly without recursion when drag ends
    monkeypatch.setattr(
        creator_window,
        "_on_cloud_eval_ready",
        lambda fen, req_id, res: cloud.append((fen, req_id)),
    )
    board_widget.dragging_piece = None
    creator_window._on_board_drag_finished()

    assert rendered == [sample_lines]
    assert finished == [(cur_fen, 12)]
    assert cloud == [(cur_fen, 1)]
    assert creator_window._deferred_engine_output is None
    assert creator_window._deferred_engine_finished is None
    assert creator_window._deferred_cloud_eval is None


def test_rapid_on_board_move_debounces_engine_analysis(creator_window, monkeypatch):
    calls = []

    class DummyEngine:
        def set_position(self, fen, **kwargs):
            calls.append(fen)

        def set_background_mode(self, *args, **kwargs):
            pass

    creator_window.engine_thread = DummyEngine()
    creator_window.btn_engine_toggle.blockSignals(True)
    creator_window.btn_engine_toggle.setChecked(True)
    creator_window.btn_engine_toggle.blockSignals(False)
    monkeypatch.setattr(creator_window, "_request_engine_analysis", lambda fen: calls.append(fen))

    # Play two moves rapidly
    m1 = chess.Move.from_uci("e2e4")
    creator_window.on_board_move(m1)
    m2 = chess.Move.from_uci("e7e5")
    creator_window.on_board_move(m2)
    final_fen = creator_window.board_widget.board.fen()

    # Engine should NOT have been restarted synchronously during on_board_move
    assert calls == []
    assert creator_window._engine_analysis_debounce_timer.isActive()
    assert creator_window._pending_engine_analysis_fen == final_fen

    # Trigger debounce timeout manually
    creator_window._run_debounced_engine_analysis()
    assert calls == [final_fen]


def test_dispatch_live_db_fetches_drops_stale_and_defers_while_dragging(creator_window, monkeypatch):
    started = []

    class FakeFetchThread:
        def __init__(self, repo_name, fen, elo_cat, token=None):
            self.repo_name = repo_name
            self.fen = fen
            self.elo_cat = elo_cat
            self.finished_signal = type("_Sig", (), {"connect": lambda _self, _fn: None})()
            self._running = True

        def isRunning(self):
            return self._running

        def start(self, priority=None):
            started.append((self.fen, self.elo_cat))

    monkeypatch.setattr(cw_mod, "LichessPositionFetchThread", FakeFetchThread)

    cur_fen_4 = " ".join(creator_window.board_widget.board.fen().strip().split()[:4])
    stale_fen_4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq -"
    creator_window._lichess_live_pending.clear()
    creator_window._lichess_live_pending.add((stale_fen_4, "high"))
    creator_window._lichess_live_pending.add((cur_fen_4, "high"))

    # While dragging, nothing should be spawned and pending stays intact
    creator_window.board_widget.dragging_piece = chess.Piece(chess.PAWN, chess.WHITE)
    creator_window._dispatch_live_db_fetches()
    assert started == []
    assert len(creator_window._lichess_live_pending) == 2

    # Once drag ends, stale FEN is dropped and only current FEN is dispatched
    creator_window.board_widget.dragging_piece = None
    creator_window._dispatch_live_db_fetches()
    assert started == [(cur_fen_4, "high")]
    assert len(creator_window._lichess_live_pending) == 0


def test_add_move_targeted_cache_invalidation(creator_window):
    backend = creator_window.backend
    start_fen = chess.STARTING_FEN
    clean_start = " ".join(start_fen.split(" ")[:4])

    # Warm caches including unrelated entries
    _ = backend.get_repertoire_levels()
    _ = backend.get_repertoire_color()
    _ = backend.get_candidate_moves(start_fen)
    backend._ui_cache["lichess_dummy_high"] = [{"uci": "e2e4", "total": 100}]
    backend._ui_cache["cand_moves_unrelated fen w - -"] = [{"uci": "a2a3"}]

    # Add move e2e4
    backend.add_move(start_fen, "e2e4", "e4", level_order=1)

    b = chess.Board(start_fen)
    b.push(chess.Move.from_uci("e2e4"))
    clean_to = " ".join(b.fen().split(" ")[:4])

    # Unrelated caches must survive targeted invalidation
    assert "__repo_levels__" in backend._ui_cache
    assert "__repo_color__" in backend._ui_cache
    assert "lichess_dummy_high" in backend._ui_cache
    assert "cand_moves_unrelated fen w - -" in backend._ui_cache

    # Target position cache and pos_id caches are pre-warmed
    assert clean_start in backend._pos_id_cache
    assert clean_to in backend._pos_id_cache
    assert f"pos_data_{clean_to}" in backend._ui_cache

    # Candidate moves for start position were invalidated so e2e4 is immediately visible
    cands = backend.get_candidate_moves(start_fen)
    assert any(c["uci"] == "e2e4" for c in cands)


def test_engine_table_kept_on_off_and_cleared_on_position_change(creator_window, monkeypatch):
    monkeypatch.setattr(creator_window, "toggle_engine", lambda active: None)

    creator_window.btn_engine_toggle.blockSignals(True)
    creator_window.btn_engine_toggle.setChecked(True)
    creator_window.btn_engine_toggle.blockSignals(False)
    creator_window._engine_active_fen = creator_window.board_widget.board.fen()
    creator_window._render_engine_lines([
        {"score": "+0.25", "depth": 18, "pv": "e4 e5 Nf3", "first_uci": "e2e4"}
    ])
    assert creator_window.table_engine.rowCount() == 1

    # Turning the engine off keeps the table visible on the same position
    creator_window.btn_engine_toggle.blockSignals(True)
    creator_window.btn_engine_toggle.setChecked(False)
    creator_window.btn_engine_toggle.blockSignals(False)
    creator_window._on_engine_toggle_toggled(False)
    assert creator_window.table_engine.rowCount() == 1

    # Refreshing UI on the same position keeps the table visible
    creator_window.update_ui_from_fen()
    assert creator_window.table_engine.rowCount() == 1

    # Changing position while engine is off clears the table back to its initial idle look
    creator_window.board_widget.board.push(chess.Move.from_uci("e2e4"))
    creator_window.update_ui_from_fen()
    assert creator_window.table_engine.rowCount() == 0
    assert creator_window.lbl_engine_big_score.isHidden() is True
    assert creator_window._engine_displayed_fen is None

