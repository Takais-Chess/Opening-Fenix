import pytest
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox
from PyQt6.QtCore import Qt
from opening_fenix.gui.main_window import MainWindow
from opening_fenix.gui.dialogs.settings_dialog import SettingsDialog
from opening_fenix.gui.widgets.board_widget import THEMES, HIGHLIGHT_COLORS

@pytest.fixture
def qapp():
    """Fixture for QApplication."""
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app

@pytest.fixture
def main_window(qapp, mock_user_dir, sample_repertoire):
    """Fixture for MainWindow with visible repertoire."""
    profile_name = "test"
    from opening_fenix.core.training import TrainingManager
    from opening_fenix.core.repertoire import RepertoireManager
    rm = RepertoireManager(profile_name=profile_name)
    tm = TrainingManager(profile_name=profile_name, repertoire_manager=rm)
    tm.set_repo_visibility(sample_repertoire, True)
    tm.close()
    rm.close()
    
    win = MainWindow(profile_name)
    win.show()
    yield win
    win.close()

def test_theme_propagation(main_window):
    """Test that changing the theme in SettingsDialog updates the board."""
    dialog = SettingsDialog(main_window)
    
    # Target theme
    target_theme = "Grün"
    dialog.combo_theme.setCurrentText(target_theme)
    
    # Verify MainWindow and BoardWidget updated
    assert main_window.training_manager.get_setting("theme") == target_theme
    assert main_window.board_widget.light_color.name() == THEMES[target_theme][0].name()
    dialog.close()

def test_highlight_color_propagation(main_window):
    """Test that changing the highlight color in SettingsDialog updates the board."""
    dialog = SettingsDialog(main_window)
    
    # Target highlight color
    target_color = "Blau"
    dialog.combo_highlight.setCurrentText(target_color)
    
    # Verify MainWindow and BoardWidget updated
    assert main_window.training_manager.get_setting("highlight_color") == target_color
    assert main_window.board_widget.highlight_color == HIGHLIGHT_COLORS[target_color]
    dialog.close()

def test_animation_speed_propagation(main_window):
    """Test that changing animation speed updates the setting."""
    dialog = SettingsDialog(main_window)
    
    target_speed = 500
    dialog.spin_anim.setValue(target_speed)
    
    assert main_window.training_manager.get_setting("anim_speed") == target_speed
    dialog.close()

def test_volume_propagation(main_window, monkeypatch):
    """Test that changing volume updates the main window."""
    # Mock set_master_volume to verify it's called
    volume_set = -1
    def mock_set_volume(val):
        nonlocal volume_set
        volume_set = val
        
    monkeypatch.setattr(main_window, "set_master_volume", mock_set_volume)
    
    dialog = SettingsDialog(main_window)
    dialog.volume_slider.setValue(75)
    
    assert volume_set == 75
    assert main_window.training_manager.get_setting("master_volume") == 75
    dialog.close()

def test_repertoire_visibility_toggle(main_window, qapp, monkeypatch):
    """Test toggling repertoire visibility."""
    # Mock refresh_repertoire_buttons (legacy) or tabs_widget.refresh_tabs
    monkeypatch.setattr(main_window, "refresh_repertoire_buttons", lambda: None, raising=False)
    
    dialog = SettingsDialog(main_window)
    # Switch to Repo page
    dialog.sidebar.setCurrentRow(2)
    
    # Find the card for TestRepo
    target_card = None
    for i in range(dialog.card_layout.count()):
        item = dialog.card_layout.itemAt(i)
        if item.widget() and hasattr(item.widget(), "repo_name") and item.widget().repo_name == "TestRepo":
            target_card = item.widget()
            break
    
    assert target_card is not None
    assert target_card.is_active is True
    
    # Toggle off
    target_card.toggle_active()
    
    assert main_window.training_manager.is_repo_visible("TestRepo") is False
    dialog.close()

def test_reset_progress_dialog(main_window, monkeypatch, qapp):
    """Test triggering the reset progress dialog."""
    dialog = SettingsDialog(main_window)
    dialog.sidebar.setCurrentRow(2)
    
    # Mock QMessageBox.warning to return Yes (for reset confirmation)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: QMessageBox.StandardButton.Yes)
    # Mock information box
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    
    # Select repo
    dialog.on_repo_selected("TestRepo")
    
    # Trigger reset
    dialog.reset_repo_progress()
    
    # Verify
    assert dialog.selected_repo == "TestRepo"
    dialog.close()


def test_auto_continue_toggle_invalidates_preload(main_window):
    """Test that toggling auto-continue invalidates any preloaded challenges."""
    main_window.repertoire_manager.set_active_repertoire("TestRepo")
    
    main_window.btn_auto_continue.setChecked(True)
    main_window.toggle_auto_continue_btn()
    assert main_window.training_manager.get_setting("stop_at_variation_end") is False
    
    class MockMove:
        def __init__(self, move_id):
            self.id = move_id
            
    mock_move = MockMove(42)
    main_window._preloaded_challenge = {
        'type': 'auto_continue',
        'next_move': MockMove(100),
        'path': [],
        'source_move_id': 42
    }
    
    main_window.btn_auto_continue.setChecked(False)
    main_window.toggle_auto_continue_btn()
    
    assert main_window.training_manager.get_setting("stop_at_variation_end") is True
    assert main_window._preloaded_challenge is None


def test_load_next_challenge_reverifies_auto_continue(main_window):
    """Test that load_next_challenge dynamically re-verifies stop_at_variation_end setting even for preloaded challenges."""
    main_window.repertoire_manager.set_active_repertoire("TestRepo")
    
    class MockMove:
        def __init__(self, move_id):
            self.id = move_id
            
    mock_move = MockMove(42)
    
    main_window.training_manager.set_setting("stop_at_variation_end", True)
    main_window._preloaded_challenge = {
        'type': 'auto_continue',
        'next_move': MockMove(100),
        'path': [],
        'source_move_id': 42
    }
    
    main_window.update_notation_display = lambda reveal_move, highlight_last=True: setattr(main_window, "_called_update_notation", True)
    main_window.set_button_state = lambda state: setattr(main_window, "_called_set_button", state)
    
    main_window.load_next_challenge(last_success=True, last_move=mock_move)
    
    assert getattr(main_window, "_called_update_notation", False) is True
    assert getattr(main_window, "_called_set_button", "") == 'start'
    assert main_window.current_move_obj is None


def test_variation_end_does_not_highlight_last_move(main_window):
    """When a line finishes in either learning ('new') or review ('due') mode, highlight_last must be False."""
    captured = {}
    main_window.update_notation_display = lambda reveal_move=False, highlight_last=True: captured.update(
        reveal_move=reveal_move, highlight_last=highlight_last
    )
    main_window.set_button_state = lambda state: None
    main_window._schedule_repertoire_preload = lambda exclude_move_ids=None: None

    class MockMove:
        id = 7

    main_window.training_mode = 'new'
    main_window._handle_variation_end_stop(MockMove())
    assert captured == {"reveal_move": True, "highlight_last": False}

    captured.clear()
    main_window.training_mode = 'due'
    main_window._handle_variation_end_stop(MockMove())
    assert captured == {"reveal_move": True, "highlight_last": False}

    # Verify limit_reached variation-end in load_next_challenge (preloaded path)
    captured.clear()
    main_window.repertoire_manager.set_active_repertoire("TestRepo")
    main_window._is_training_limit_reached = lambda: True
    main_window.training_manager.set_setting("enforce_limit_after_variation", True)
    main_window._reveal_variation_end_drawings = lambda last_move: None
    main_window._sync_board_click_to_start = lambda: None
    main_window._preloaded_challenge = {
        'type': 'stop_at_end',
        'source_move_id': 7,
    }
    main_window.load_next_challenge(last_success=True, last_move=MockMove())
    assert captured == {"reveal_move": True, "highlight_last": False}

    # Verify limit_reached variation-end in load_next_challenge (non-preloaded path)
    captured.clear()
    main_window._preloaded_challenge = None
    main_window.training_manager.get_next_move = lambda **kwargs: (None, [])
    main_window.load_next_challenge(last_success=True, last_move=MockMove())
    assert captured == {"reveal_move": True, "highlight_last": False}


def test_preload_next_challenge_excludes_current_move(main_window):
    """Test that preload_next_challenge excludes the current move from being preloaded."""
    main_window.repertoire_manager.set_active_repertoire("TestRepo")
    main_window.training_mode = 'due'
    
    class MockMove:
        def __init__(self, move_id):
            self.id = move_id
            self.to_position_id = 1
            
    mock_move = MockMove(42)
    main_window.current_move_obj = mock_move
    
    main_window.training_manager.set_setting("stop_at_variation_end", False)
    
    original_get_next_move = main_window.training_manager.get_next_move
    called_with_exclude = None
    
    def mock_get_next_move(mode='due', last_move_obj=None, last_was_success=False, only_continuation=False, variation_filter=None, exclude_move_ids=None):
        nonlocal called_with_exclude
        if not only_continuation:
            called_with_exclude = exclude_move_ids
        return original_get_next_move(mode, last_move_obj, last_was_success, only_continuation, variation_filter, exclude_move_ids)
        
    main_window.training_manager.get_next_move = mock_get_next_move
    
    main_window.preload_next_challenge()
    if getattr(main_window, '_challenge_preload_thread', None):
        main_window._challenge_preload_thread.join(timeout=2.0)
    
    assert called_with_exclude == {42}


def test_auto_continue_precomputes_anim_ctx_and_cancels_cleanly(main_window):
    """Verify auto_continue precomputes animation context and cancels pending delay timer on context change."""
    from unittest.mock import patch
    main_window.repertoire_manager.set_active_repertoire("TestRepo")
    main_window.training_mode = 'due'
    main_window.training_manager.set_setting("stop_at_variation_end", False)
    main_window.training_manager.set_setting("auto_delay", 500)

    class MockMove:
        def __init__(self, move_id):
            self.id = move_id
            self.to_position_id = 1

    mock_src = MockMove(10)
    mock_next = MockMove(20)
    sample_hist = [{'san': 'e4', 'uci': 'e2e4', 'fen': 'rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq -'}]

    main_window.current_move_obj = mock_src
    with patch.object(main_window.training_manager, "get_next_move", side_effect=[
        (None, []),       # continuation lookup
        (mock_next, []),  # next variation lookup
    ]), patch.object(main_window.repertoire_manager, "get_history_for_move", return_value=sample_hist):
        main_window.preload_next_challenge()
        if getattr(main_window, '_challenge_preload_thread', None):
            main_window._challenge_preload_thread.join(timeout=2.0)

    pre = main_window._preloaded_challenge
    assert pre is not None
    assert pre['type'] == 'auto_continue'
    assert pre['anim_ctx'] is not None
    assert pre['anim_ctx']['move_id'] == 20
    assert pre['anim_ctx']['history'] == sample_hist

    # Trigger auto_continue with delay > 0 -> timer becomes active; toggling auto-continue cancels it
    main_window.load_next_challenge(last_success=True, last_move=mock_src)
    assert main_window._auto_continue_timer.isActive() is True
    assert main_window._pending_auto_continue is not None

    main_window.btn_auto_continue.setChecked(False)
    main_window.toggle_auto_continue_btn()
    assert main_window._auto_continue_timer.isActive() is False
    assert main_window._pending_auto_continue is None



