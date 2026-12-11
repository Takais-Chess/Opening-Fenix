import pytest
from unittest.mock import MagicMock, patch, ANY
import chess
import chess.engine
import time
from opening_fenix.core.engine import EngineThread

@pytest.fixture
def mock_engine_thread():
    # We patch QThread and pyqtSignal to avoid needing a full Qt environment for most tests
    with patch('opening_fenix.core.engine.QThread'), \
         patch('opening_fenix.core.engine.pyqtSignal'):
        thread = EngineThread(engine_path="fake/path", threads=2, depth=10, multipv=2)
        # Manually mock the signals since we patched pyqtSignal
        thread.info_signal = MagicMock()
        thread.db_update_signal = MagicMock()
        return thread

def test_engine_init(mock_engine_thread):
    assert mock_engine_thread.engine_path == "fake/path"
    assert mock_engine_thread.threads == 2
    assert mock_engine_thread.target_depth == 10
    assert mock_engine_thread.multipv == 2
    assert mock_engine_thread.running is False

def test_start_engine_success(mock_engine_thread):
    with patch('chess.engine.SimpleEngine.popen_uci') as mock_popen:
        mock_engine = MagicMock()
        mock_engine.options = {"Threads": True}
        mock_popen.return_value = mock_engine
        
        mock_engine_thread.start_engine()
        
        mock_popen.assert_called_once()
        mock_engine.configure.assert_called_with({"Threads": 2})
        assert mock_engine_thread.running is True
        mock_engine_thread.info_signal.emit.assert_any_call(["Engine bereit."])

def test_start_engine_failure(mock_engine_thread):
    with patch('chess.engine.SimpleEngine.popen_uci', side_effect=Exception("Failed to load")):
        mock_engine_thread.start_engine()
        mock_engine_thread.info_signal.emit.assert_called_with(["Engine Fehler: Failed to load"])
        assert mock_engine_thread.running is False

def test_stop_engine(mock_engine_thread):
    mock_engine = MagicMock()
    mock_engine_thread.engine = mock_engine
    mock_engine_thread.running = True
    
    mock_engine_thread.stop_engine()
    
    mock_engine.quit.assert_called_once()
    assert mock_engine_thread.engine is None
    assert mock_engine_thread.running is False
    assert mock_engine_thread.is_active is False

def test_set_position(mock_engine_thread):
    fen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
    mock_engine_thread.set_position(fen)
    assert mock_engine_thread._target_fen == fen
    assert isinstance(mock_engine_thread.board, chess.Board)
    
    # Test deduplication
    mock_engine_thread.board = "marker"
    mock_engine_thread.set_position(fen)
    assert mock_engine_thread.board == "marker" # Should not have changed

def test_toggle_analysis(mock_engine_thread):
    mock_engine_thread._target_fen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
    
    # Toggle on
    mock_engine_thread.toggle_analysis(True)
    assert mock_engine_thread.is_active is True
    assert isinstance(mock_engine_thread.board, chess.Board)
    
    # Toggle off
    mock_engine_thread.toggle_analysis(False)
    assert mock_engine_thread.is_active is False
    
    # Toggle off again (no change)
    mock_engine_thread.toggle_analysis(False)
    assert mock_engine_thread.is_active is False

def test_update_config(mock_engine_thread):
    mock_engine = MagicMock()
    mock_engine.options = {"Threads": True}
    mock_engine_thread.engine = mock_engine
    
    # Update without engine change (only depth/limit)
    mock_engine_thread.update_config(threads=2, depth=20, use_depth_limit=True, multipv=2)
    assert mock_engine_thread.target_depth == 20
    mock_engine.configure.assert_not_called()
    
    # Update with engine change (threads/multipv)
    mock_engine_thread.update_config(threads=4, depth=20, use_depth_limit=True, multipv=3)
    assert mock_engine_thread.threads == 4
    assert mock_engine_thread.multipv == 3
    mock_engine.configure.assert_called_with({"Threads": 4})

def test_process_info_throttling(mock_engine_thread):
    mock_engine_thread._emit_interval = 100 # ms
    mock_engine_thread._throttle_timer = MagicMock()
    board = chess.Board()
    
    info = {"multipv": 1, "score": chess.engine.PovScore(chess.engine.Cp(100), chess.WHITE)}
    
    with patch.object(mock_engine_thread, '_emit_current_cache') as mock_emit:
        # Before interval
        mock_engine_thread._throttle_timer.hasExpired.return_value = False
        mock_engine_thread.process_info(info, board)
        mock_emit.assert_not_called()
        assert mock_engine_thread.lines_cache[1] == info
            
        # After interval
        mock_engine_thread._throttle_timer.hasExpired.return_value = True
        mock_engine_thread.process_info(info, board)
        mock_emit.assert_called_once_with(board)
        mock_engine_thread._throttle_timer.restart.assert_called_once()

def test_extract_line_data_mate(mock_engine_thread):
    board = chess.Board()
    info = {
        "score": chess.engine.PovScore(chess.engine.Mate(1), chess.WHITE),
        "pv": [chess.Move.from_uci("e2e4")],
        "depth": 10
    }
    extracted = mock_engine_thread._extract_line_data(info, board)
    assert extracted["score"] == "M+1"
    assert extracted["cp_val"] == 10000
    assert extracted["pv"] == "e4"
    assert extracted["depth"] == 10

def test_extract_line_data_cp(mock_engine_thread):
    board = chess.Board()
    info = {
        "score": chess.engine.PovScore(chess.engine.Cp(-50), chess.WHITE),
        "pv": [chess.Move.from_uci("g1f3")],
        "depth": 15
    }
    extracted = mock_engine_thread._extract_line_data(info, board)
    assert extracted["score"] == "-0.50"
    assert extracted["cp_val"] == -50
    assert extracted["pv"] == "Nf3"

def test_emit_current_cache(mock_engine_thread):
    board = chess.Board()
    mock_engine_thread.multipv = 2
    mock_engine_thread.lines_cache = {
        1: {"score": chess.engine.PovScore(chess.engine.Cp(10), chess.WHITE), "depth": 10, "pv": []},
        2: {"score": chess.engine.PovScore(chess.engine.Cp(20), chess.WHITE), "depth": 11, "pv": []},
        3: {"score": chess.engine.PovScore(chess.engine.Cp(30), chess.WHITE), "depth": 12, "pv": []}
    }
    
    mock_engine_thread._emit_current_cache(board)
    
    # Should only emit first 2 lines
    assert mock_engine_thread.info_signal.emit.called
    emitted_lines = mock_engine_thread.info_signal.emit.call_args[0][0]
    assert len(emitted_lines) == 2
    
    # Should emit db update for best line
    mock_engine_thread.db_update_signal.emit.assert_called_with(board.fen(), 10, 10)

def test_run_loop_basic(mock_engine_thread):
    # This is a bit tricky to test because it's a loop.
    # We can use a side effect to set running=False after one iteration.
    
    mock_engine_thread.running = True
    mock_engine_thread.is_active = True
    mock_engine_thread.board = chess.Board()
    mock_engine_thread._target_fen = mock_engine_thread.board.fen()
    
    mock_engine = MagicMock()
    mock_engine_thread.engine = mock_engine
    
    # Mock the analysis context manager
    analysis_mock = MagicMock()
    analysis_mock.__enter__.return_value = [{"multipv": 1, "score": chess.engine.PovScore(chess.engine.Cp(0), chess.WHITE)}]
    mock_engine.analysis.return_value = analysis_mock
    
    # Patch start_engine to not do anything (already mocked what we need)
    # and msleep to be fast
    with patch.object(mock_engine_thread, 'start_engine'), \
         patch.object(mock_engine_thread, 'stop_engine'), \
         patch.object(mock_engine_thread, 'msleep'):
         
        # Make the loop run only once
        def stop_after_once(*args, **kwargs):
            mock_engine_thread.running = False
            return analysis_mock
            
        mock_engine.analysis.side_effect = stop_after_once
        
        mock_engine_thread.run()
        
        mock_engine.analysis.assert_called()
        mock_engine_thread.info_signal.emit.assert_any_call(["Engine-Thread gestartet."])


def test_emit_synchronized_depth(mock_engine_thread):
    board = chess.Board()
    mock_engine_thread.multipv = 3
    # Simulating line 1 reached depth 20 while line 2 and 3 are still at 19
    mock_engine_thread.lines_cache = {
        1: {"score": chess.engine.PovScore(chess.engine.Cp(30), chess.WHITE), "depth": 20, "pv": [chess.Move.from_uci("e2e4")]},
        2: {"score": chess.engine.PovScore(chess.engine.Cp(20), chess.WHITE), "depth": 19, "pv": [chess.Move.from_uci("d2d4")]},
        3: {"score": chess.engine.PovScore(chess.engine.Cp(10), chess.WHITE), "depth": 19, "pv": [chess.Move.from_uci("c2c4")]}
    }
    
    mock_engine_thread._emit_current_cache(board)
    
    assert mock_engine_thread.info_signal.emit.called
    emitted = mock_engine_thread.info_signal.emit.call_args[0][0]
    assert len(emitted) == 3
    # All lines must display the same synchronized depth (min depth = 19)
    assert emitted[0]['depth'] == 19
    assert emitted[1]['depth'] == 19
    assert emitted[2]['depth'] == 19
    assert emitted[0]['first_uci'] == "e2e4"

def test_extract_line_data_first_uci(mock_engine_thread):
    board = chess.Board()
    info = {
        "score": chess.engine.PovScore(chess.engine.Cp(15), chess.WHITE),
        "pv": [chess.Move.from_uci("e2e4"), chess.Move.from_uci("c7c5")],
        "depth": 15
    }
    extracted = mock_engine_thread._extract_line_data(info, board)
    assert extracted["first_uci"] == "e2e4"
    assert extracted["depth"] == 15

def test_toggle_analysis_false_stops_active_analysis(mock_engine_thread):
    mock_analysis = MagicMock()
    mock_engine_thread.is_active = True
    mock_engine_thread._active_analysis = mock_analysis

    mock_engine_thread.toggle_analysis(False)

    assert mock_engine_thread.is_active is False
    mock_analysis.stop.assert_called_once()


def test_set_position_interrupts_active_analysis(mock_engine_thread):
    mock_analysis = MagicMock()
    mock_engine_thread._active_analysis = mock_analysis

    mock_engine_thread.set_position("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1")

    mock_analysis.stop.assert_called_once()


def test_disable_windows_power_throttling_guards_and_calls():
    import sys
    from opening_fenix.core.engine import disable_windows_power_throttling

    # Invalid PIDs must return False safely without crashing
    assert disable_windows_power_throttling(None) is False
    assert disable_windows_power_throttling(0) is False
    assert disable_windows_power_throttling(-42) is False
    assert disable_windows_power_throttling("123") is False

    if sys.platform == "win32":
        mock_kernel32 = MagicMock()
        mock_kernel32.OpenProcess.return_value = 999
        mock_kernel32.SetProcessInformation.return_value = 1
        with patch("ctypes.windll", create=True) as mock_windll:
            mock_windll.kernel32 = mock_kernel32
            assert disable_windows_power_throttling(12345) is True
        mock_kernel32.OpenProcess.assert_called_once_with(0x0200, False, 12345)
        assert mock_kernel32.SetProcessInformation.call_count == 1
        assert mock_kernel32.SetProcessInformation.call_args[0][0] == 999
        assert mock_kernel32.SetProcessInformation.call_args[0][1] == 4
        mock_kernel32.CloseHandle.assert_called_once_with(999)


def test_start_engine_disables_power_throttling_for_int_pid(mock_engine_thread):
    with patch('chess.engine.SimpleEngine.popen_uci') as mock_popen, \
         patch('opening_fenix.core.engine.disable_windows_power_throttling') as mock_eco:
        mock_engine = MagicMock()
        mock_engine.options = {"Threads": True, "Hash": True}
        mock_engine.transport.get_pid.return_value = 4242
        mock_popen.return_value = mock_engine

        mock_engine_thread.start_engine()

        mock_eco.assert_called_once_with(4242)


def test_process_info_no_stale_emit_or_depth_suppression(mock_engine_thread):
    mock_engine_thread._emit_interval = 40
    mock_engine_thread._throttle_timer = MagicMock()
    mock_engine_thread._last_emit_time = MagicMock()
    board = chess.Board()

    with patch.object(mock_engine_thread, '_emit_current_cache') as mock_emit:
        # Depth 24 completes and emits (even with throttle timer not expired, depth >= 18 emits)
        mock_engine_thread._throttle_timer.hasExpired.return_value = False
        d24_1 = {"multipv": 1, "depth": 24, "score": chess.engine.PovScore(chess.engine.Cp(25), chess.WHITE), "pv": [chess.Move.from_uci("e2e4")]}
        d24_2 = {"multipv": 2, "depth": 24, "score": chess.engine.PovScore(chess.engine.Cp(20), chess.WHITE), "pv": [chess.Move.from_uci("d2d4")]}
        mock_engine_thread.process_info(d24_1, board, actual_multipv=2)
        mock_engine_thread.process_info(d24_2, board, actual_multipv=2)
        assert mock_emit.call_count == 1
        assert mock_engine_thread._last_emitted_depth == 24

        # Long pause before depth 25 multipv=1 arrives (>40ms and >1000ms):
        # Must NOT re-emit stale depth 24 and must NOT reset throttle timer.
        mock_engine_thread._throttle_timer.reset_mock()
        mock_engine_thread._throttle_timer.hasExpired.return_value = True
        mock_engine_thread._last_emit_time.hasExpired.return_value = True
        d25_1 = {"multipv": 1, "depth": 25, "score": chess.engine.PovScore(chess.engine.Cp(30), chess.WHITE), "pv": [chess.Move.from_uci("e2e4")]}
        mock_engine_thread.process_info(d25_1, board, actual_multipv=2)
        assert mock_emit.call_count == 1
        mock_engine_thread._throttle_timer.restart.assert_not_called()

        # Depth 25 multipv=2 arrives immediately after (even if throttle timer hasn't expired):
        # Depth >= 18 must emit immediately!
        mock_engine_thread._throttle_timer.hasExpired.return_value = False
        d25_2 = {"multipv": 2, "depth": 25, "score": chess.engine.PovScore(chess.engine.Cp(18), chess.WHITE), "pv": [chess.Move.from_uci("d2d4")]}
        mock_engine_thread.process_info(d25_2, board, actual_multipv=2)
        assert mock_emit.call_count == 2
        assert mock_engine_thread._last_emitted_depth == 25


def test_process_info_ignores_bound_packets_after_completed_lines(mock_engine_thread):
    mock_engine_thread._throttle_timer = MagicMock()
    mock_engine_thread._throttle_timer.hasExpired.return_value = True
    board = chess.Board()

    with patch.object(mock_engine_thread, '_emit_current_cache'):
        d20_1 = {"multipv": 1, "depth": 20, "score": chess.engine.PovScore(chess.engine.Cp(20), chess.WHITE), "pv": [chess.Move.from_uci("e2e4")]}
        d20_2 = {"multipv": 2, "depth": 20, "score": chess.engine.PovScore(chess.engine.Cp(10), chess.WHITE), "pv": [chess.Move.from_uci("d2d4")]}
        mock_engine_thread.process_info(d20_1, board, actual_multipv=2)
        mock_engine_thread.process_info(d20_2, board, actual_multipv=2)

        # Bound packet for depth 21 must be ignored
        bound_pkt = {"multipv": 1, "depth": 21, "upperbound": True, "score": chess.engine.PovScore(chess.engine.Cp(-50), chess.WHITE), "pv": [chess.Move.from_uci("c2c4")]}
        mock_engine_thread.process_info(bound_pkt, board, actual_multipv=2)
        assert mock_engine_thread.current_iter_depth == 20
        assert mock_engine_thread.lines_cache[1]["depth"] == 20


def test_update_config_during_active_analysis_defers_configure(mock_engine_thread):
    mock_engine = MagicMock()
    mock_engine.options = {"Threads": True, "Hash": True}
    mock_analysis = MagicMock()
    mock_engine_thread.engine = mock_engine
    mock_engine_thread._active_analysis = mock_analysis

    mock_engine_thread.update_config(threads=8, depth=24, use_depth_limit=True, multipv=2, hash_size=1024)

    assert mock_engine_thread._config_dirty is True
    assert mock_engine_thread.threads == 8
    assert mock_engine_thread.hash_size == 1024
    mock_analysis.stop.assert_called_once()
    mock_engine.configure.assert_not_called()


def test_release_engine_interrupts_and_closes(mock_engine_thread):
    mock_engine = MagicMock()
    mock_analysis = MagicMock()
    mock_engine_thread.engine = mock_engine
    mock_engine_thread.is_active = True
    mock_engine_thread._active_analysis = mock_analysis

    mock_engine_thread.release_engine()

    assert mock_engine_thread.is_active is False
    assert mock_engine_thread.engine is None
    mock_analysis.stop.assert_called_once()
    mock_engine.quit.assert_called_once()


def test_should_reset_game_smart_heuristics():
    start_board = chess.Board()
    e4_board = chess.Board()
    e4_board.push_san("e4")

    # Same position -> keep warm TT
    assert EngineThread._should_reset_game(e4_board, e4_board.copy(), 0, 0) is False
    # 1-ply forward/back even with high hashfull -> keep warm TT
    assert EngineThread._should_reset_game(start_board, e4_board, 5, 980) is False
    assert EngineThread._should_reset_game(e4_board, start_board, 5, 980) is False

    # Unrelated jump -> reset
    endgame_board = chess.Board("8/5pk1/6p1/8/3R4/8/5PPP/6K1 w - - 0 40")
    assert EngineThread._should_reset_game(start_board, endgame_board, 1, 100) is True

    # >= 24 searches -> reset to avoid 32-search generation8 wraparound
    assert EngineThread._should_reset_game(start_board, e4_board, 24, 100, max_searches=24) is True

    # Non-direct (3-ply) move with saturated TT -> reset
    three_ply = chess.Board()
    for mv in ("e4", "e5", "Nf3"):
        three_ply.push_san(mv)
    assert EngineThread._should_reset_game(start_board, three_ply, 5, 960) is True
    assert EngineThread._should_reset_game(start_board, three_ply, 5, 500) is False


def test_run_passes_new_game_token_on_reset_game_state_and_unrelated_jump(mock_engine_thread):
    b1 = chess.Board()
    b2 = chess.Board()
    b2.push_san("e4")
    b3 = chess.Board("8/5pk1/6p1/8/3R4/8/5PPP/6K1 w - - 0 40")
    b4 = b3.copy()
    b4.push_san("Rd7")

    mock_engine_thread.running = True
    mock_engine_thread.is_active = True
    mock_engine_thread._target_fen = b1.fen()
    mock_engine_thread.board = b1.copy()

    mock_engine = MagicMock()
    mock_engine.options = {"Threads": True, "Hash": True}
    mock_engine_thread.engine = mock_engine
    mock_engine_thread.analysis_finished_signal = MagicMock()

    seen_games = []

    def fake_analysis(board, limit, multipv=1, info=None, game=None):
        seen_games.append(game)
        step = len(seen_games)
        if step == 1:
            mock_engine_thread.set_position(b2.fen())
        elif step == 2:
            mock_engine_thread.set_position(b3.fen())
        elif step == 3:
            mock_engine_thread.reset_game_state()
            mock_engine_thread.set_position(b4.fen())
        elif step == 4:
            mock_engine_thread.running = False
        cm = MagicMock()
        cm.__enter__.return_value = [
            {"multipv": 1, "depth": 10, "score": chess.engine.PovScore(chess.engine.Cp(0), chess.WHITE), "pv": []}
        ]
        return cm

    mock_engine.analysis.side_effect = fake_analysis

    with patch.object(mock_engine_thread, "start_engine"), patch.object(mock_engine_thread, "stop_engine"):
        mock_engine_thread.run()

    assert len(seen_games) == 4
    # b1 -> b2 (1-ply): same game token
    assert seen_games[0] is seen_games[1]
    # b2 -> b3 (unrelated endgame jump): new game token
    assert seen_games[2] is not seen_games[1]
    # b3 -> b4 after reset_game_state(): new game token
    assert seen_games[3] is not seen_games[2]


def test_set_position_force_restart_same_fen(mock_engine_thread):
    fen = chess.Board().fen()
    mock_engine_thread.running = True
    mock_engine_thread.is_active = True
    mock_engine_thread._target_fen = fen
    mock_engine_thread.board = chess.Board(fen)

    mock_engine = MagicMock()
    mock_engine.options = {"Threads": True}
    mock_engine_thread.engine = mock_engine
    mock_engine_thread.analysis_finished_signal = MagicMock()

    calls = 0

    def fake_analysis(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            mock_engine_thread.set_position(fen, force_restart=True)
        elif calls == 2:
            mock_engine_thread.running = False
        cm = MagicMock()
        cm.__enter__.return_value = [
            {"multipv": 1, "depth": 10, "score": chess.engine.PovScore(chess.engine.Cp(10), chess.WHITE), "pv": []}
        ]
        return cm

    mock_engine.analysis.side_effect = fake_analysis

    with patch.object(mock_engine_thread, "start_engine"), patch.object(mock_engine_thread, "stop_engine"):
        mock_engine_thread.run()

    assert calls == 2


def test_idle_ram_release_after_finishing_target_depth_without_reanalyzing(mock_engine_thread):
    b1 = chess.Board()
    b2 = chess.Board()
    b2.push_san("e4")

    mock_engine_thread.running = True
    mock_engine_thread.is_active = True
    mock_engine_thread._target_fen = b1.fen()
    mock_engine_thread.board = b1.copy()
    mock_engine_thread._finished_idle_shutdown_seconds = 0.02
    mock_engine_thread.analysis_finished_signal = MagicMock()

    eng1 = MagicMock()
    eng1.options = {"Threads": True}
    eng2 = MagicMock()
    eng2.options = {"Threads": True}
    mock_engine_thread.engine = eng1

    def make_cm():
        cm = MagicMock()
        cm.__enter__.return_value = [
            {"multipv": 1, "depth": 10, "score": chess.engine.PovScore(chess.engine.Cp(15), chess.WHITE), "pv": []}
        ]
        return cm

    eng1.analysis.side_effect = lambda *a, **kw: make_cm()

    def eng2_analysis(*a, **kw):
        mock_engine_thread.running = False
        return make_cm()

    eng2.analysis.side_effect = eng2_analysis

    def fake_start():
        if mock_engine_thread.engine is None:
            mock_engine_thread.engine = eng2

    import threading

    def driver():
        deadline = time.time() + 2.0
        while eng1.quit.call_count == 0 and time.time() < deadline:
            time.sleep(0.01)
        assert eng1.analysis.call_count == 1
        assert mock_engine_thread.is_active is True
        mock_engine_thread.set_position(b2.fen())

    t = threading.Thread(target=driver, daemon=True)
    t.start()
    with patch.object(mock_engine_thread, "start_engine", side_effect=fake_start), patch.object(mock_engine_thread, "stop_engine"):
        mock_engine_thread.run()
    t.join(timeout=2.0)

    assert eng1.analysis.call_count == 1
    eng1.quit.assert_called_once()
    assert eng2.analysis.call_count == 1


def test_background_mode_releases_idle_engine_quickly(mock_engine_thread):
    b1 = chess.Board()
    mock_engine_thread.running = True
    mock_engine_thread.is_active = True
    mock_engine_thread._target_fen = b1.fen()
    mock_engine_thread.board = b1.copy()
    mock_engine_thread._finished_idle_shutdown_seconds = 999.0
    mock_engine_thread.analysis_finished_signal = MagicMock()

    mock_engine = MagicMock()
    mock_engine.options = {"Threads": True}
    mock_engine_thread.engine = mock_engine

    def fake_analysis(*a, **kw):
        cm = MagicMock()
        cm.__enter__.return_value = [
            {"multipv": 1, "depth": 10, "score": chess.engine.PovScore(chess.engine.Cp(0), chess.WHITE), "pv": []}
        ]
        return cm

    mock_engine.analysis.side_effect = fake_analysis

    import threading

    def driver():
        deadline = time.time() + 2.0
        while mock_engine.analysis.call_count == 0 and time.time() < deadline:
            time.sleep(0.01)
        time.sleep(0.02)
        mock_engine_thread.set_background_mode(True, release_immediately_if_idle=True)
        while mock_engine.quit.call_count == 0 and time.time() < deadline:
            time.sleep(0.01)
        mock_engine_thread.running = False
        with mock_engine_thread._lock:
            mock_engine_thread._wake_cond.notify_all()

    t = threading.Thread(target=driver, daemon=True)
    t.start()
    with patch.object(mock_engine_thread, "start_engine"), patch.object(mock_engine_thread, "stop_engine"):
        mock_engine_thread.run()
    t.join(timeout=2.0)

    mock_engine.quit.assert_called_once()
    assert mock_engine_thread.engine is None


def test_process_info_multipv_depth_jump_does_not_drop_previous_depth(mock_engine_thread):
    mock_engine_thread._throttle_timer = MagicMock()
    mock_engine_thread._throttle_timer.hasExpired.return_value = False
    board = chess.Board()

    with patch.object(mock_engine_thread, "_emit_current_cache") as mock_emit:
        d21_1 = {"multipv": 1, "depth": 21, "score": chess.engine.PovScore(chess.engine.Cp(25), chess.WHITE), "pv": [chess.Move.from_uci("e2e4")]}
        d22_1 = {"multipv": 1, "depth": 22, "score": chess.engine.PovScore(chess.engine.Cp(28), chess.WHITE), "pv": [chess.Move.from_uci("e2e4")]}
        d21_2 = {"multipv": 2, "depth": 21, "score": chess.engine.PovScore(chess.engine.Cp(18), chess.WHITE), "pv": [chess.Move.from_uci("d2d4")]}

        mock_engine_thread.process_info(d21_1, board, actual_multipv=2)
        mock_engine_thread.process_info(d22_1, board, actual_multipv=2)
        mock_engine_thread.process_info(d21_2, board, actual_multipv=2)

        assert mock_engine_thread._completed_depth == 21
        assert len(mock_engine_thread.completed_lines) == 2
        mock_emit.assert_called_once_with(board)

