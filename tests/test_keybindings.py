import pytest
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QLineEdit, QMessageBox, QPushButton, QVBoxLayout, QWidget

from opening_fenix.core.keybindings import (
    DEFAULT_DRAWING_KEYBINDINGS,
    DEFAULT_KEYBINDINGS,
    DRAWING_KEYBINDING_PRESETS,
    detect_drawing_binding_conflicts,
    detect_drawing_preset,
    detect_keybinding_conflicts,
    format_drawing_shortcut,
    format_key_sequence_display,
    get_drawing_keybindings,
    get_keybindings,
    normalize_key_sequence_str,
    normalize_modifier_list,
    resolve_drawing_color_for_modifiers,
)
from opening_fenix.gui.dialogs.settings.page_keybindings import ShortcutCaptureButton
from opening_fenix.gui.dialogs.unified_settings_dialog import UnifiedSettingsDialog
from opening_fenix.gui.widgets.board_widget import ChessBoardWidget
from opening_fenix.gui.widgets.common import WindowArrowKeyFilter, key_event_to_sequence_str


# ---------------------------------------------------------------------------
# Pure-Python core/keybindings.py tests
# ---------------------------------------------------------------------------


def test_normalize_modifier_list_orders_and_deduplicates():
    assert normalize_modifier_list(["shift", "STRG", "alt", "Ctrl"]) == ["Ctrl", "Alt", "Shift"]
    assert normalize_modifier_list([]) == []
    assert normalize_modifier_list(["unknown"]) == []


def test_get_drawing_keybindings_and_preset_detection():
    defaults = get_drawing_keybindings()
    assert defaults == DEFAULT_DRAWING_KEYBINDINGS
    assert detect_drawing_preset(defaults) == "chessbase"

    lichess = get_drawing_keybindings(DRAWING_KEYBINDING_PRESETS["lichess"])
    assert detect_drawing_preset(lichess) == "lichess"

    custom = get_drawing_keybindings({"red": ["Ctrl", "Shift"]})
    assert custom["red"] == ["Ctrl", "Shift"]
    assert custom["green"] == []
    assert detect_drawing_preset(custom) == "custom"


def test_resolve_drawing_color_for_modifiers():
    # Default ChessBase mapping
    assert resolve_drawing_color_for_modifiers([]) == "green"
    assert resolve_drawing_color_for_modifiers(["Alt"]) == "red"
    assert resolve_drawing_color_for_modifiers(["Ctrl"]) == "yellow"
    assert resolve_drawing_color_for_modifiers(["Shift"]) == "blue"
    assert resolve_drawing_color_for_modifiers(["Ctrl", "Alt"]) == "orange"
    # Legacy Shift+Alt alias for orange in ChessBase default
    assert resolve_drawing_color_for_modifiers(["Shift", "Alt"]) == "orange"

    # Lichess preset
    lichess = DRAWING_KEYBINDING_PRESETS["lichess"]
    assert resolve_drawing_color_for_modifiers(["Shift"], lichess) == "red"
    assert resolve_drawing_color_for_modifiers(["Alt"], lichess) == "blue"
    assert resolve_drawing_color_for_modifiers(["Shift", "Alt"], lichess) == "yellow"


def test_detect_drawing_binding_conflicts():
    assert detect_drawing_binding_conflicts(DEFAULT_DRAWING_KEYBINDINGS) == {}
    dup = {"green": ["Alt"], "red": ["Alt"]}
    conflicts = detect_drawing_binding_conflicts(dup)
    assert ("Alt",) in conflicts
    assert set(conflicts[("Alt",)]) == {"green", "red"}


def test_format_drawing_shortcut_localized():
    assert format_drawing_shortcut(["Ctrl", "Alt"], lang="de") == "Strg + Alt + Rechtsklick"
    assert format_drawing_shortcut(["Ctrl", "Alt"], lang="en") == "Ctrl + Alt + Right-Click"
    assert format_drawing_shortcut([], lang="de") == "Rechtsklick"
    assert format_drawing_shortcut([], lang="en") == "Right-Click"


def test_normalize_and_format_key_sequence():
    assert normalize_key_sequence_str("strg+shift+z") == "Ctrl+Shift+Z"
    assert normalize_key_sequence_str("Escape") == "Esc"
    assert normalize_key_sequence_str("Return") == "Enter"
    assert normalize_key_sequence_str("Leertaste") == "Space"
    assert normalize_key_sequence_str("Ctrl") == ""  # bare modifier rejected
    assert normalize_key_sequence_str("") == ""

    assert format_key_sequence_display("Ctrl+Z", lang="de") == "Strg + Z"
    assert format_key_sequence_display("Space", lang="de") == "Leertaste"
    assert format_key_sequence_display("Space", lang="en") == "Space"
    assert format_key_sequence_display("Left", lang="en") == "←"


def test_get_keybindings_preserves_explicit_unbound():
    assert DEFAULT_KEYBINDINGS["creator.clear_drawings"] == ""
    kb = get_keybindings({"trainer.flip_board": "", "creator.toggle_engine": "f9"})
    assert kb["trainer.flip_board"] == ""
    assert kb["creator.clear_drawings"] == ""
    assert kb["creator.toggle_engine"] == "F9"
    assert kb["trainer.primary_action"] == DEFAULT_KEYBINDINGS["trainer.primary_action"]


def test_detect_keybinding_conflicts_respects_scopes():
    # Default Trainer & Creator both use 'F' and 'O' — NOT a conflict
    assert detect_keybinding_conflicts(DEFAULT_KEYBINDINGS) == {}

    # Same-scope collision IS a conflict
    same_scope = {"creator.toggle_engine": "F"}
    c = detect_keybinding_conflicts(same_scope)
    assert "creator.toggle_engine" in c and "creator.flip_board" in c

    # Global collision conflicts with both scopes
    global_col = {"global.open_settings": "F"}
    cg = detect_keybinding_conflicts(global_col)
    assert "global.open_settings" in cg
    assert "trainer.flip_board" in cg["global.open_settings"]
    assert "creator.flip_board" in cg["global.open_settings"]


# ---------------------------------------------------------------------------
# Qt widget integration tests
# ---------------------------------------------------------------------------


def test_board_widget_uses_custom_drawing_keybindings(qapp):
    board = ChessBoardWidget()
    assert board._get_draw_color_name(Qt.KeyboardModifier.AltModifier) == "red"
    assert board._get_draw_color_name(Qt.KeyboardModifier.ShiftModifier) == "blue"

    board.set_drawing_keybindings(DRAWING_KEYBINDING_PRESETS["lichess"])
    assert board._get_draw_color_name(Qt.KeyboardModifier.ShiftModifier) == "red"
    assert board._get_draw_color_name(Qt.KeyboardModifier.AltModifier) == "blue"
    assert (
        board._get_draw_color_name(
            Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.AltModifier
        )
        == "yellow"
    )
    board.deleteLater()


def test_key_event_to_sequence_str(qapp):
    ev_space = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
    assert key_event_to_sequence_str(ev_space) == "Space"

    ev_ctrl_z = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert key_event_to_sequence_str(ev_ctrl_z) == "Ctrl+Z"

    ev_ctrl_comma = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Comma, Qt.KeyboardModifier.ControlModifier)
    assert key_event_to_sequence_str(ev_ctrl_comma) == "Ctrl+,"

    ev_bare_mod = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Control, Qt.KeyboardModifier.ControlModifier)
    assert key_event_to_sequence_str(ev_bare_mod) == ""


def test_window_arrow_key_filter_intercept_all_keys_skips_text_inputs(qapp):
    win = QWidget()
    lay = QVBoxLayout(win)
    line_edit = QLineEdit(win)
    btn = QPushButton("OK", win)
    lay.addWidget(line_edit)
    lay.addWidget(btn)

    handled = []

    def _on_key(_obj, event):
        handled.append(key_event_to_sequence_str(event))
        return True

    flt = WindowArrowKeyFilter(win, _on_key, watch_window=True, intercept_all_keys=True)
    win.show()

    # Editable QLineEdit must NOT trigger window shortcuts
    line_edit.setFocus()
    ev_e = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_E, Qt.KeyboardModifier.NoModifier)
    assert flt.handle_key_event(line_edit, ev_e) is False
    assert handled == []

    # Non-text child DOES trigger window shortcuts
    btn.setFocus()
    assert flt.handle_key_event(btn, ev_e) is True
    assert handled == ["E"]

    flt.detach()
    win.close()
    win.deleteLater()


def test_shortcut_capture_button_records_and_cancels(qapp):
    btn = ShortcutCaptureButton("F")
    emitted = []
    btn.shortcut_changed.connect(emitted.append)

    btn.click()
    assert btn._recording is True

    # Bare modifier keeps recording
    ev_mod = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Shift, Qt.KeyboardModifier.ShiftModifier)
    btn.keyPressEvent(ev_mod)
    assert btn._recording is True
    assert emitted == []

    # Bare Esc cancels without emitting
    ev_esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    btn.keyPressEvent(ev_esc)
    assert btn._recording is False
    assert btn.sequence() == "F"
    assert emitted == []

    # Record Ctrl+K
    btn.click()
    ev_ctrl_k = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
    btn.keyPressEvent(ev_ctrl_k)
    assert btn._recording is False
    assert btn.sequence() == "Ctrl+K"
    assert emitted == ["Ctrl+K"]
    btn.deleteLater()


def test_unified_settings_keybindings_page_saves_conflicts_and_resets(qapp, monkeypatch):
    dlg = UnifiedSettingsDialog(parent=None, initial_section="trainer")
    dlg._ensure_page_built(dlg.page_keybindings)

    # Preset change updates config & clears conflicts
    idx_lichess = dlg.combo_drawing_kb_preset.findData("lichess")
    assert idx_lichess >= 0
    dlg.combo_drawing_kb_preset.setCurrentIndex(idx_lichess)
    assert dlg.get_setting("drawing_keybindings") == DRAWING_KEYBINDING_PRESETS["lichess"]
    assert dlg.lbl_drawing_kb_conflict.isHidden() is True

    # Creating a duplicate drawing modifier shows conflict banner
    dlg._kb_drawing_checks["green"]["Shift"].setChecked(True)
    assert dlg.lbl_drawing_kb_conflict.isHidden() is False

    # Action shortcut conflict detection within same scope
    dlg._on_action_kb_changed("creator.toggle_engine", "F")
    assert dlg.lbl_action_kb_conflict.isHidden() is False
    assert dlg.get_setting("keybindings")["creator.toggle_engine"] == "F"

    # Reset all restores defaults and hides conflict banners
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **kw: QMessageBox.StandardButton.Yes)
    dlg._on_kb_reset_all_clicked()
    assert dlg.get_setting("drawing_keybindings") == DEFAULT_DRAWING_KEYBINDINGS
    assert dlg.get_setting("keybindings") == DEFAULT_KEYBINDINGS
    assert dlg.lbl_drawing_kb_conflict.isHidden() is True
    assert dlg.lbl_action_kb_conflict.isHidden() is True

    dlg.close()
    dlg.deleteLater()
