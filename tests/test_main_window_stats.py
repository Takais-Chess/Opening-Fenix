import pytest
import os
import json
from unittest.mock import MagicMock, patch
from PyQt6.QtCore import QTimer
from opening_fenix.gui.main_window import MainWindow

@pytest.fixture
def main_window(qapp, mock_user_dir, sample_repertoire, monkeypatch):
    """Fixture for MainWindow with sample repertoire and necessary mocks."""
    # Mock sounds to avoid ALSA/DirectShow errors in CI
    monkeypatch.setattr("opening_fenix.gui.main_window.MainWindow.play_sound", lambda *args: None)
    
    # Mock config
    config_path = os.path.join(mock_user_dir, "config.json")
    with open(config_path, "w") as f:
        json.dump({"lichess_token": "mock_token", "theme": "dark"}, f)
    
    win = MainWindow(profile_name="TestProfile")
    win.repertoire_manager.set_active_repertoire(sample_repertoire)
    win.show()
    yield win
    win.close()

def test_elo_display_updates(main_window, qapp):
    """Test that the Elo display updates correctly."""
    # Set a mock Elo
    main_window.training_manager.get_current_elo = MagicMock(return_value=1234)
    
    # Trigger update
    main_window._do_update_stats_display()
    qapp.processEvents()
    
    # Check label
    assert "1234" in main_window.lbl_elo.text()

def test_stats_update_debounce(main_window, qapp):
    """Test that stats updates are debounced via timer."""
    # Start timer
    main_window.update_stats_display()
    assert main_window.stats_update_timer.isActive()
    
    # Wait for timer (manually trigger for speed)
    main_window.stats_update_timer.stop()
    main_window._do_update_stats_display()
    
    assert main_window.progress_bar is not None

def test_repo_tab_loading(main_window, qapp, sample_repertoire):
    """Test that repository tabs are loaded and updated."""
    # Mock return of visible repos to ensure buttons are created
    with patch.object(main_window.training_manager, 'get_visible_repos', return_value=[sample_repertoire]):
        main_window.refresh_repertoire_buttons()
        qapp.processEvents()
        
        # Check that we have buttons in the group
        assert len(main_window.repo_button_group.buttons()) > 0

def test_smart_button_states(main_window):
    """Test the smart action button text transitions."""
    main_window.set_button_state('start')
    assert "STARTEN" in main_window.btn_smart.text()
    
    main_window.set_button_state('waiting_for_move')
    assert "ZUG" in main_window.btn_smart.text()
    
    main_window.set_button_state('correct')
    assert "KORREKT" in main_window.btn_smart.text()

def test_repertoire_tabs_sorting_order(main_window, qapp):
    """Test that repertoire tabs sort by due moves descending, then Elo descending, then name ascending."""
    repos = ["Repo_D", "Repo_B", "Repo_E", "Repo_A", "Repo_C"]
    stats_mock = {
        "Repo_A": (0, 10, {}),
        "Repo_B": (0, 0, {}),
        "Repo_C": (0, 0, {}),
        "Repo_D": (0, 0, {}),
        "Repo_E": (0, 0, {}),
    }
    ratings_mock = {
        "Repo_A": 900.0,
        "Repo_B": 1400.0,
        "Repo_C": 1100.0,
        "Repo_D": 800.0,
        "Repo_E": 800.0,
    }
    with patch.object(main_window.training_manager, 'get_visible_repos', return_value=repos), \
         patch.object(main_window.training_manager, 'get_stats_for_repertoire', side_effect=lambda r: stats_mock[r]), \
         patch.object(main_window.training_manager, 'get_ratings_for_all_repertoires', return_value=ratings_mock):
        
        main_window.sorted_repo_names = None
        main_window.refresh_repertoire_buttons()
        qapp.processEvents()

        # Expected order:
        # 1. Repo_A (10 due moves)
        # 2. Repo_B (0 due, 1400 Elo)
        # 3. Repo_C (0 due, 1100 Elo)
        # 4. Repo_D (0 due, 800 Elo)
        # 5. Repo_E (0 due, 800 Elo)
        assert main_window.sorted_repo_names == ["Repo_A", "Repo_B", "Repo_C", "Repo_D", "Repo_E"]
        assert all(donut.show_due_dot for donut in main_window.repo_mini_donuts.values())


def test_pie_chart_due_dot_rendering(qapp):
    """Mini-donut shows an amber center dot iff show_due_dot=True and due > 0."""
    from PyQt6.QtGui import QColor
    from opening_fenix.gui.widgets.charts import PieChartWidget, _COL_DUE

    def render_center_color(widget: PieChartWidget) -> QColor:
        widget.grab()
        assert widget._cached_pixmap is not None
        img = widget._cached_pixmap.toImage()
        return img.pixelColor(img.width() // 2, img.height() // 2)

    mini = PieChartWidget(show_text=False, show_due_dot=True)
    mini.setFixedSize(24, 24)

    # Even with tiny due ratio (2 due vs 500 learned), center dot is visible in due color
    mini.update_stats(0, 2, {1: 500})
    assert render_center_color(mini) == _COL_DUE

    # When due drops to 0, center dot disappears (transparent center)
    mini.update_stats(0, 0, {1: 500})
    assert render_center_color(mini).alpha() == 0

    # Without show_due_dot, center remains transparent even when due > 0
    plain = PieChartWidget(show_text=False, show_due_dot=False)
    plain.setFixedSize(24, 24)
    plain.update_stats(0, 2, {1: 500})
    assert render_center_color(plain).alpha() == 0


def test_stats_update_timer_has_parent(main_window):
    """stats_update_timer is parented to MainWindow for clean lifecycle teardown."""
    assert main_window.stats_update_timer.parent() is main_window


def test_get_stats_allow_stale_cache_applies_due_catchup(main_window, sample_repertoire):
    """get_stats(allow_stale_cache=True) applies due catch-up so startup stats don't flicker."""
    import datetime
    from opening_fenix.core.db.models import TrainingData, UserRepertoireSettings

    tm = main_window.training_manager
    # Ensure persistent settings row exists and is committed
    tm.get_stats(variation_filter=None, use_cache=False, auto_commit=True)
    tm._last_stats_cache = None

    yesterday = datetime.datetime.now() - datetime.timedelta(days=1)
    settings = (
        tm.user_session.query(UserRepertoireSettings)
        .filter_by(repertoire_name=sample_repertoire)
        .first()
    )
    assert settings is not None
    settings.last_new_count = 0
    settings.last_due_count = 0
    settings.last_dist_json = json.dumps({"2": 5})
    settings.stats_updated_at = yesterday

    td = TrainingData(
        repertoire_name=sample_repertoire,
        fen="rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
        move_uci="e2e4",
        box=2,
        next_due=datetime.datetime.now() - datetime.timedelta(minutes=10),
    )
    tm.user_session.add(td)
    tm.user_session.commit()

    new_c, due_c, dist = tm.get_stats(variation_filter=None, use_cache=True, allow_stale_cache=True)
    assert new_c == 0
    assert due_c == 1
    assert dist[2] == 4



