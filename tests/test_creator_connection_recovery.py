import pytest
from unittest.mock import MagicMock
from PyQt6 import sip
from PyQt6.QtCore import QUrl
import sys
sys.modules["sip"] = sip # Add compatibility for code doing 'import sip'


def test_open_creator_reconnects_on_none_session(monkeypatch):
    """
    Test that open_creator_at_current_position triggers load_repertoire
    if the backend session is None, even if the repertoire name is the same.
    """
    # 1. Setup Mocks
    mock_repo_manager = MagicMock()
    mock_repo_manager.active_repertoire_name = "TestRepo"
    mock_repo_manager.is_active_test = False
    
    mock_training_manager = MagicMock()
    
    # Mock CreatorWindow instance
    mock_creator = MagicMock()
    mock_creator.backend.active_repo_name = "TestRepo"
    mock_creator.is_test = False
    mock_creator.backend.session = None # SIMULATE CLOSED SESSION
    mock_creator.isMinimized.return_value = False
    
    # Mock sip.isdeleted to return False for our mock
    monkeypatch.setattr(sip, "isdeleted", lambda x: False)
    
    # Mock CreatorWindow class (for the 'else' branch, though we'll test the 'if' branch)
    monkeypatch.setattr("opening_fenix.gui.main_window.CreatorWindow", MagicMock())
    
    # 2. Initialize MainWindow (minimally)
    from opening_fenix.gui.main_window import MainWindow
    # We use __new__ to avoid full __init__ which starts UI/Threads
    main_window = MainWindow.__new__(MainWindow)
    main_window.repertoire_manager = mock_repo_manager
    main_window.training_manager = mock_training_manager
    main_window.creator_window = mock_creator
    main_window.board_widget = MagicMock()
    main_window.board_widget.board.fen.return_value = "startfen"
    
    # 3. Execute
    main_window.open_creator_at_current_position("targetfen")
    
    # 4. Verify
    # Because session was None, load_repertoire SHOULD have been called
    mock_creator.load_repertoire.assert_called_with("TestRepo", mock_training_manager, False)
    mock_creator.set_board_to_fen.assert_called_with("targetfen")

def test_open_creator_skips_reload_if_session_active(monkeypatch):
    """
    Test that open_creator_at_current_position does NOT trigger load_repertoire
    if the session is already healthy and repertoire matches.
    """
    # 1. Setup Mocks
    mock_repo_manager = MagicMock()
    mock_repo_manager.active_repertoire_name = "TestRepo"
    mock_repo_manager.is_active_test = False
    
    mock_training_manager = MagicMock()
    
    mock_creator = MagicMock()
    mock_creator.backend.active_repo_name = "TestRepo"
    mock_creator.is_test = False
    mock_creator.backend.session = MagicMock() # SESSION IS ACTIVE
    mock_creator.isMinimized.return_value = False
    
    monkeypatch.setattr(sip, "isdeleted", lambda x: False)
    
    from opening_fenix.gui.main_window import MainWindow
    main_window = MainWindow.__new__(MainWindow)
    main_window.repertoire_manager = mock_repo_manager
    main_window.training_manager = mock_training_manager
    main_window.creator_window = mock_creator
    main_window.board_widget = MagicMock()
    
    # 2. Execute
    main_window.open_creator_at_current_position("targetfen")
    
    # 3. Verify
    # load_repertoire should NOT be called
    mock_creator.load_repertoire.assert_not_called()
    mock_creator.set_board_to_fen.assert_called_with("targetfen")

def test_show_debug_info_handles_none_session(monkeypatch):
    """
    Test that CreatorWindow.show_debug_position_info doesn't crash if session is None.
    """
    # Mock QApplication for QMessageBox
    monkeypatch.setattr("opening_fenix.creator.creator_window.QMessageBox.warning", MagicMock())
    
    from opening_fenix.creator.creator_window import CreatorWindow
    # Minimize init
    monkeypatch.setattr("opening_fenix.creator.creator_window.CreatorBackend", MagicMock())
    monkeypatch.setattr("opening_fenix.creator.creator_window.CreatorWindow.init_ui", lambda x: None)
    monkeypatch.setattr("opening_fenix.creator.creator_window.CreatorWindow.init_engine", lambda x: None)
    monkeypatch.setattr("opening_fenix.creator.creator_window.CreatorWindow.init_icons", lambda x: None)
    
    window = CreatorWindow.__new__(CreatorWindow)
    window.backend = MagicMock()
    window.backend.session = None # SESSION IS NONE
    window.board_widget = MagicMock()
    window.board_widget.board.fen.return_value = "fen"
    
    # This should not raise AttributeError
    window.show_debug_position_info()
    
    from opening_fenix.creator.creator_window import QMessageBox
    QMessageBox.warning.assert_called()


def _make_minimal_main_window_for_creator_close(monkeypatch, active_repo="TestRepo", creator_repo="TestRepo"):
    import threading
    from opening_fenix.gui.main_window import MainWindow

    monkeypatch.setattr(sip, "isdeleted", lambda x: False)

    mw = MainWindow.__new__(MainWindow)
    mw.repertoire_manager = MagicMock()
    mw.repertoire_manager.active_repertoire_name = active_repo
    mw.repertoire_manager.get_repertoire_color.return_value = "w"
    mw.repertoire_manager.repo_session = MagicMock()

    mw.training_manager = MagicMock()
    mw.creator_window = MagicMock()
    mw.creator_window.backend.active_repo_name = creator_repo

    mw.board_widget = MagicMock()
    mw.board_widget.is_animating = False
    mw.board_widget.board = MagicMock()
    mw.board_widget.board.fen.return_value = "rnbqkbnr/pp1ppppp/8/2p5/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
    mw.board_widget.solution_arrow = None

    mw.txt_notation = MagicMock()
    mw.btn_filter = MagicMock()
    mw.btn_smart = MagicMock()
    mw.btn_smart.isEnabled.return_value = True
    mw.btn_mouse_slip = MagicMock()

    mw.sorted_repo_names = ["TestRepo"]
    mw.active_variation_filter = "Najdorf"
    mw.active_variation_entry_fen = "entry_fen"
    mw.current_move_obj = None
    mw.button_state = "start"
    mw.training_mode = "due"
    mw.animation_moves = []
    mw._turbo_leadup_remaining = 0
    mw._preloaded_challenge = None
    mw._preloaded_start_challenge = None
    mw._cached_anim_history = None
    mw._repo_preload_gen = 0
    mw._challenge_preload_gen = 0
    mw._preload_lock = threading.Lock()
    mw._checked_integrity_repos = {"TestRepo"}
    mw._filter_popover = None
    mw._last_variation_end_move_id = None

    mw._cancel_auto_continue = MagicMock()
    mw._flush_pending_stats = MagicMock()
    mw._flush_db_commits = MagicMock()
    mw.update_settings_from_manager = MagicMock()
    mw.update_notation_display = MagicMock()
    mw._do_update_stats_display = MagicMock()
    mw.refresh_repertoire_buttons = MagicMock()
    mw._schedule_repertoire_preload = MagicMock()
    mw._sync_board_click_to_start = MagicMock()
    mw.change_repertoire = MagicMock()

    return mw


def test_on_creator_closed_preserves_filter_and_active_challenge(monkeypatch):
    mw = _make_minimal_main_window_for_creator_close(monkeypatch)
    old_move = MagicMock(id=42, uci="g1f3")
    fresh_move = MagicMock(id=42, uci="g1f3")
    fresh_move.from_position = MagicMock(fen="rnbqkbnr/pp1ppppp/8/2p5/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2")
    fresh_move.to_position = MagicMock(fen="rnbqkbnr/pp1ppppp/8/2p5/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2")

    mw.current_move_obj = old_move
    mw.button_state = "waiting_for_move"
    mw.repertoire_manager.get_variation_entry_point_fen.return_value = "entry_fen_najdorf"
    mw.repertoire_manager.repo_session.query.return_value.filter_by.return_value.first.return_value = fresh_move

    mw.on_creator_closed()

    mw.change_repertoire.assert_not_called()
    mw.repertoire_manager.set_active_repertoire.assert_called_once_with("TestRepo")
    mw.training_manager.on_repertoire_changed.assert_called_once_with(clear_persistent_stats=True)
    assert mw.active_variation_filter == "Najdorf"
    assert mw.active_variation_entry_fen == "entry_fen_najdorf"
    assert mw.current_move_obj is fresh_move
    assert mw.button_state == "waiting_for_move"
    mw.board_widget.set_fen.assert_not_called()
    mw.update_notation_display.assert_called_once_with(reveal_move=False, highlight_last=True)
    mw._do_update_stats_display.assert_called_once_with(allow_stale_cache=False)
    mw.refresh_repertoire_buttons.assert_called_once()


def test_on_creator_closed_keeps_filter_when_active_move_deleted(monkeypatch):
    mw = _make_minimal_main_window_for_creator_close(monkeypatch)
    mw.current_move_obj = MagicMock(id=99, uci="g1f3")
    mw.button_state = "waiting_for_move"
    mw.repertoire_manager.get_variation_entry_point_fen.return_value = "entry_fen_najdorf"
    mw.repertoire_manager.repo_session.query.return_value.filter_by.return_value.first.return_value = None
    mw.repertoire_manager.get_history_for_fen.return_value = [{"san": "e4", "fen": "entry_fen_najdorf"}]

    mw.on_creator_closed()

    assert mw.active_variation_filter == "Najdorf"
    assert mw.current_move_obj is None
    assert mw.button_state == "start"
    mw.board_widget.set_fen.assert_called_once_with("entry_fen_najdorf")


def test_on_creator_closed_resets_filter_if_variation_deleted(monkeypatch):
    import chess
    mw = _make_minimal_main_window_for_creator_close(monkeypatch)
    mw.current_move_obj = MagicMock(id=42, uci="g1f3")
    mw.button_state = "waiting_for_move"
    mw.repertoire_manager.get_variation_entry_point_fen.return_value = None

    mw.on_creator_closed()

    assert mw.active_variation_filter is None
    assert mw.current_move_obj is None
    assert mw.button_state == "start"
    mw.board_widget.set_fen.assert_called_once_with(chess.STARTING_FEN)
    mw.txt_notation.clear.assert_called_once()


def test_on_creator_closed_switches_repertoire_if_changed_in_creator(monkeypatch):
    mw = _make_minimal_main_window_for_creator_close(
        monkeypatch, active_repo="TestRepo", creator_repo="OtherRepo"
    )

    mw.on_creator_closed()

    mw.change_repertoire.assert_called_once_with("OtherRepo", clear_persistent_stats=True)


def test_on_creator_closed_preserves_board_at_variation_end(monkeypatch):
    mw = _make_minimal_main_window_for_creator_close(monkeypatch)
    mw.current_move_obj = None
    mw.button_state = "start"
    mw.repertoire_manager.get_variation_entry_point_fen.return_value = "entry_fen_najdorf"

    mw.on_creator_closed()

    assert mw.active_variation_filter == "Najdorf"
    assert mw.button_state == "start"
    mw.board_widget.set_fen.assert_not_called()
