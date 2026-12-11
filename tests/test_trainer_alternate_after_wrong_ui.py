import json
import os
from unittest.mock import MagicMock

import chess
import pytest

from opening_fenix.gui.main_window import MainWindow


@pytest.fixture
def trainer_win(qapp, mock_user_dir, sample_repertoire, monkeypatch):
    monkeypatch.setattr("opening_fenix.gui.main_window.MainWindow.play_sound", lambda *args: None)
    config_path = os.path.join(mock_user_dir, "config.json")
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump({"lichess_token": "mock_token"}, f)

    win = MainWindow(profile_name="TestProfile")
    win.repertoire_manager.set_active_repertoire(sample_repertoire)
    win.show()
    yield win
    win.close()


def test_alternate_move_after_wrong_move_matches_alternate_button_style(trainer_win, qapp, monkeypatch):
    """After a wrong move turns btn_smart orange (enabled), playing an alternate move must disable it (grey)."""
    captured_timers = []
    monkeypatch.setattr(
        "opening_fenix.gui.main_window.QTimer.singleShot",
        lambda ms, cb: captured_timers.append((ms, cb)),
    )

    mock_move = MagicMock()
    mock_move.id = 999
    mock_move.uci = "e2e4"
    trainer_win.current_move_obj = mock_move
    trainer_win.board_widget.board = chess.Board()
    trainer_win.training_manager.capture_move_snapshot = MagicMock(return_value={"id": 999})
    trainer_win.training_manager.register_success = MagicMock()
    trainer_win.training_manager.get_setting = MagicMock(return_value="no_penalty")

    # 1. Start in waiting_for_move (disabled grey)
    trainer_win.set_button_state("waiting_for_move")
    assert trainer_win.btn_smart.isEnabled() is False

    # 2. Play an incorrect move -> orange enabled 'show_solution_prompt'
    trainer_win.repertoire_manager.get_alternative_move_type = MagicMock(return_value=None)
    trainer_win.check_user_move(chess.Move.from_uci("a2a3"))
    assert trainer_win.button_state == "show_solution_prompt"
    assert trainer_win.btn_smart.isEnabled() is True

    # 3. Now play an alternate move -> must immediately look like an alternate move (disabled grey + alt text)
    captured_timers.clear()
    trainer_win.repertoire_manager.get_alternative_move_type = MagicMock(return_value="engine")
    trainer_win.check_user_move(chess.Move.from_uci("d2d4"))

    assert trainer_win.btn_smart.isEnabled() is False
    assert "GUTER ZUG" in trainer_win.btn_smart.text() or "GOOD MOVE" in trainer_win.btn_smart.text()

    # 4. After 1500ms restore timer fires, button restores to 'show_solution_prompt' (enabled orange)
    restore_callbacks = [cb for ms, cb in captured_timers if ms == 1500]
    assert len(restore_callbacks) == 1
    restore_callbacks[0]()
    assert trainer_win.button_state == "show_solution_prompt"
    assert trainer_win.btn_smart.isEnabled() is True
