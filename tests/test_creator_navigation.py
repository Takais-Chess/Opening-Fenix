import sys
from unittest.mock import MagicMock
import pytest
from PyQt6.QtCore import Qt, QEvent
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication, QWidget, QTreeWidget

import opening_fenix.creator.creator_window

@pytest.fixture(scope="session")
def qapp():
    """Fixture for QApplication."""
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    yield app

def test_creator_arrow_navigation(qapp, monkeypatch):
    """Test that arrow keys are correctly handled and filtered in CreatorWindow.
    
    In the real app, pressing Up/Down redirects focus to the tree widget.
    In headless Qt testing, setFocus() on invisible widgets is a no-op and
    hasFocus() always returns False. We mock setFocus() to verify the intent
    without relying on Qt's headless focus state.
    """
    # Mock heavy backend components
    mock_backend_cls = MagicMock()
    mock_backend_cls.return_value.get_hole_exemption_count.return_value = 0
    monkeypatch.setattr("opening_fenix.creator.creator_window.CreatorBackend", mock_backend_cls)
    monkeypatch.setattr("opening_fenix.creator.creator_window.EngineThread", MagicMock())
    # Block dialogs from firing via QTimer
    monkeypatch.setattr(
        "opening_fenix.creator.creator_window.CreatorWindow.new_repertoire_dialog",
        lambda self: None
    )
    monkeypatch.setattr(
        "opening_fenix.creator.creator_window.CreatorWindow.load_repertoire_dialog",
        lambda self: None
    )
    
    from opening_fenix.creator.creator_window import CreatorWindow
    window = CreatorWindow()
    
    # We need a real QTreeWidget; replace after creation so internal refs still work.
    real_tree = QTreeWidget()
    window.tree_widget = real_tree
    
    # Case 1: Press Down when focus is NOT on the tree.
    # eventFilter should call setFocus() on the tree widget and return True.
    # We replace setFocus with a MagicMock to observe the call — patching Qt C++
    # methods with wraps= crashes, so we use a plain mock that replaces the slot.
    event_down = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier)
    
    real_tree.setFocus = MagicMock()
    handled = window.eventFilter(window, event_down)
    assert handled is True
    real_tree.setFocus.assert_called()  # focus was directed to the tree

    # Case 2: Press Down when obj IS the tree_widget.
    # Should return False to avoid recursion.
    handled_recursive = window.eventFilter(window.tree_widget, event_down)
    assert handled_recursive is False

    window.close()
    real_tree.deleteLater()

def test_creator_horizontal_navigation(qapp, monkeypatch):
    """Test Left/Right arrow navigation."""
    mock_backend_cls = MagicMock()
    mock_backend_cls.return_value.get_hole_exemption_count.return_value = 0
    monkeypatch.setattr("opening_fenix.creator.creator_window.CreatorBackend", mock_backend_cls)
    monkeypatch.setattr("opening_fenix.creator.creator_window.EngineThread", MagicMock())
    monkeypatch.setattr(
        "opening_fenix.creator.creator_window.CreatorWindow.new_repertoire_dialog",
        lambda self: None
    )
    monkeypatch.setattr(
        "opening_fenix.creator.creator_window.CreatorWindow.load_repertoire_dialog",
        lambda self: None
    )
    from opening_fenix.creator.creator_window import CreatorWindow
    window = CreatorWindow()
    
    window.go_back = MagicMock()
    window.go_forward = MagicMock()
    
    event_left = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Left, Qt.KeyboardModifier.NoModifier)
    event_right = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier)
    
    assert window.eventFilter(window, event_left) is True
    window.go_back.assert_called_once()
    
    assert window.eventFilter(window, event_right) is True
    window.go_forward.assert_called_once()
    window.close()


def test_toggle_engine_click_toggles_enabled_switch_only(qapp):
    """Shortcut helper toggles btn_engine_toggle when enabled and is a no-op when disabled."""
    from PyQt6.QtWidgets import QPushButton
    from opening_fenix.creator.tabs.editor_panel import EditorPanelMixin

    class _DummyPanel(EditorPanelMixin):
        pass

    panel = _DummyPanel()
    panel.btn_engine_toggle = QPushButton()
    panel.btn_engine_toggle.setCheckable(True)
    events = []
    panel.btn_engine_toggle.toggled.connect(events.append)

    panel.toggle_engine_click()
    assert panel.btn_engine_toggle.isChecked() is True
    assert events == [True]

    panel.toggle_engine_click()
    assert panel.btn_engine_toggle.isChecked() is False
    assert events == [True, False]

    panel.btn_engine_toggle.setEnabled(False)
    panel.toggle_engine_click()
    assert panel.btn_engine_toggle.isChecked() is False
    assert events == [True, False]


def test_is_editable_text_widget(qapp):
    """Only non-read-only text editors should count as editable text widgets."""
    from PyQt6.QtWidgets import (
        QComboBox,
        QLineEdit,
        QPlainTextEdit,
        QPushButton,
        QTabBar,
        QTextEdit,
    )
    from opening_fenix.gui.widgets.common import ZoomableTextBrowser, is_editable_text_widget

    le = QLineEdit()
    le_ro = QLineEdit()
    le_ro.setReadOnly(True)
    pte = QPlainTextEdit()
    pte_ro = QPlainTextEdit()
    pte_ro.setReadOnly(True)
    te = QTextEdit()
    te_ro = QTextEdit()
    te_ro.setReadOnly(True)
    browser = ZoomableTextBrowser()
    btn = QPushButton("Btn")
    tab = QTabBar()
    combo = QComboBox()

    try:
        assert is_editable_text_widget(le) is True
        assert is_editable_text_widget(pte) is True
        assert is_editable_text_widget(te) is True

        assert is_editable_text_widget(le_ro) is False
        assert is_editable_text_widget(pte_ro) is False
        assert is_editable_text_widget(te_ro) is False
        assert is_editable_text_widget(browser) is False
        assert is_editable_text_widget(btn) is False
        assert is_editable_text_widget(tab) is False
        assert is_editable_text_widget(combo) is False
        assert is_editable_text_widget(None) is False
    finally:
        for w in (le, le_ro, pte, pte_ro, te, te_ro, browser, btn, tab, combo):
            w.deleteLater()


def test_chess_board_widget_click_focus(qapp):
    """Clicking ChessBoardWidget (left or right click) should take focus out of text inputs."""
    from PyQt6.QtCore import QPointF
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtWidgets import QLineEdit, QVBoxLayout
    from opening_fenix.gui.widgets.board_widget import ChessBoardWidget

    container = QWidget()
    layout = QVBoxLayout(container)
    line_edit = QLineEdit()
    board = ChessBoardWidget()
    layout.addWidget(line_edit)
    layout.addWidget(board)
    container.resize(500, 600)
    container.show()
    qapp.processEvents()

    try:
        assert board.focusPolicy() == Qt.FocusPolicy.ClickFocus

        line_edit.setFocus()
        qapp.processEvents()
        assert line_edit.hasFocus() is True

        center = QPointF(board.width() / 2.0, board.height() / 2.0)
        left_press = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            center,
            center,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(board, left_press)
        qapp.processEvents()
        assert board.hasFocus() is True

        # Return focus to text input and verify right-click (drawing) also moves focus to board
        line_edit.setFocus()
        qapp.processEvents()
        assert line_edit.hasFocus() is True

        right_press = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            center,
            center,
            Qt.MouseButton.RightButton,
            Qt.MouseButton.RightButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(board, right_press)
        qapp.processEvents()
        assert board.hasFocus() is True
    finally:
        container.close()
        container.deleteLater()


def test_creator_arrow_lock_on_non_text_controls_and_text_fields(creator_window, qapp, monkeypatch):
    """In CreatorWindow, arrows only move board/candidates unless in editable text or open popups."""
    from PyQt6.QtCore import QPointF
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtWidgets import QTreeWidgetItem

    win = creator_window
    win.resize(1200, 800)
    win.show()
    qapp.processEvents()

    # Populate two candidate moves so Up/Down tree navigation can visibly move selection
    win.tree_widget.clear()
    it1 = QTreeWidgetItem(["e4"])
    it2 = QTreeWidgetItem(["d4"])
    win.tree_widget.addTopLevelItem(it1)
    win.tree_widget.addTopLevelItem(it2)
    win.tree_widget.setCurrentItem(it1)

    back_calls = []
    forward_calls = []
    monkeypatch.setattr(win, "go_back", lambda: back_calls.append(1))
    monkeypatch.setattr(win, "go_forward", lambda: forward_calls.append(1))

    def send_key(key):
        target = win.focusWidget() or win
        ev = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(target, ev)
        qapp.processEvents()
        return ev

    # 1. Focused QTabBar: Left/Right navigate board instead of switching tabs; Down moves to tree
    win.tabs.setCurrentIndex(0)
    tab_bar = win.tabs.tabBar()
    tab_bar.setFocus()
    qapp.processEvents()
    assert win.focusWidget() is tab_bar

    send_key(Qt.Key.Key_Right)
    assert len(forward_calls) == 1
    assert win.tabs.currentIndex() == 0

    send_key(Qt.Key.Key_Left)
    assert len(back_calls) == 1
    assert win.tabs.currentIndex() == 0

    send_key(Qt.Key.Key_Down)
    assert win.focusWidget() is win.tree_widget
    assert win.tree_widget.currentItem() is it2

    send_key(Qt.Key.Key_Up)
    assert win.tree_widget.currentItem() is it1

    # Left while tree_widget has focus still goes back rather than scrolling tree
    send_key(Qt.Key.Key_Left)
    assert len(back_calls) == 2

    # 2a. Focused Variantenbaum QPushButton (closed): Down navigates candidates without opening popover
    win.btn_structure.setFocus()
    qapp.processEvents()
    assert win.focusWidget() is win.btn_structure

    send_key(Qt.Key.Key_Down)
    assert win.focusWidget() is win.tree_widget
    assert getattr(win, "_structure_popover", None) is None or not win._structure_popover.isVisible()

    # 2b. Focused regular QComboBox (closed): Up/Down/Left/Right navigate candidates/board
    from PyQt6.QtWidgets import QComboBox
    reg_combo = QComboBox(win)
    reg_combo.addItems(["Default Structure", "Alt Structure"])
    reg_combo.setCurrentIndex(0)
    reg_combo.show()
    try:
        reg_combo.setFocus()
        qapp.processEvents()
        assert win.focusWidget() is reg_combo

        send_key(Qt.Key.Key_Down)
        assert reg_combo.currentIndex() == 0
        assert win.focusWidget() is win.tree_widget

        reg_combo.setFocus()
        qapp.processEvents()
        send_key(Qt.Key.Key_Right)
        assert len(forward_calls) == 2
        assert reg_combo.currentIndex() == 0
    finally:
        reg_combo.close()
        reg_combo.deleteLater()

    # 3. Focused read-only QComboBox lineEdit (closed) on Analysis tab: arrows still navigate candidates/board
    win.tabs.setCurrentWidget(win.tab_analysis)
    if hasattr(win, "btn_engine_settings"):
        win.btn_engine_settings.setChecked(True)
    qapp.processEvents()
    win.combo_depth.setCurrentIndex(0)
    win.combo_depth.lineEdit().setFocus()
    qapp.processEvents()
    assert win.focusWidget() in (win.combo_depth, win.combo_depth.lineEdit())

    send_key(Qt.Key.Key_Down)
    assert win.combo_depth.currentIndex() == 0
    assert win.focusWidget() is win.tree_widget

    win.combo_depth.lineEdit().setFocus()
    qapp.processEvents()
    send_key(Qt.Key.Key_Left)
    assert len(back_calls) == 3

    # 4. Focused QPushButton: arrows navigate board/candidates
    win.chk_a.setFocus()
    qapp.processEvents()
    assert win.focusWidget() is win.chk_a

    send_key(Qt.Key.Key_Right)
    assert len(forward_calls) == 3
    send_key(Qt.Key.Key_Down)
    assert win.focusWidget() is win.tree_widget

    # 5. Editable text fields on Details tab: arrows move text cursor and never trigger board navigation
    win.tabs.setCurrentWidget(win.tab_details)
    win.txt_c_dual.setVisible(True)
    win.i_v1.setText("Var1")
    win.i_v2.setText("Var2")
    qapp.processEvents()

    for field in (win.txt_c, win.txt_c_dual, win.i_v1, win.i_v2, win.i_v3):
        prev_back = len(back_calls)
        prev_fwd = len(forward_calls)
        field.setPlainText("hello") if hasattr(field, "setPlainText") else field.setText("hello")
        if hasattr(field, "moveCursor"):
            from PyQt6.QtGui import QTextCursor
            field.moveCursor(QTextCursor.MoveOperation.End)
        else:
            field.setCursorPosition(5)
        field.setFocus()
        qapp.processEvents()
        assert win.focusWidget() is field

        send_key(Qt.Key.Key_Left)
        pos_after = field.textCursor().position() if hasattr(field, "textCursor") else field.cursorPosition()
        assert pos_after == 4
        assert len(back_calls) == prev_back
        assert len(forward_calls) == prev_fwd

        send_key(Qt.Key.Key_Down)
        assert win.focusWidget() is field

    # 6. Clicking board pulls focus out of text box back to board so arrows work again
    center = QPointF(win.board_widget.width() / 2.0, win.board_widget.height() / 2.0)
    QApplication.sendEvent(
        win.board_widget,
        QMouseEvent(
            QEvent.Type.MouseButtonPress,
            center,
            center,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        ),
    )
    qapp.processEvents()
    assert win.focusWidget() is win.board_widget
    send_key(Qt.Key.Key_Left)
    assert len(back_calls) == 4

    # 7. Open popup menu / dropdown list: arrow filter yields (does not call go_back)
    dummy_popup = QWidget()
    try:
        with monkeypatch.context() as m:
            m.setattr(QApplication, "activePopupWidget", staticmethod(lambda: dummy_popup))
            prev_back = len(back_calls)
            ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Left, Qt.KeyboardModifier.NoModifier)
            assert win._arrow_key_filter.handle_key_event(win.board_widget, ev) is False
            assert len(back_calls) == prev_back
    finally:
        dummy_popup.deleteLater()

    # 8. Visible blocking overlay (e.g., Lichess lockout): arrow keys are swallowed without moving board
    win.lockout_overlay.show()
    qapp.processEvents()
    prev_back = len(back_calls)
    ev_blocked = send_key(Qt.Key.Key_Left)
    assert ev_blocked.isAccepted() is True
    assert len(back_calls) == prev_back
    win.lockout_overlay.hide()


def test_trainer_main_window_blocks_arrow_keys_and_allows_dialog(qapp, mock_user_dir, sample_repertoire, monkeypatch):
    """MainWindow blocks arrow keys on repo buttons/buttons/notation while dialogs remain unaffected."""
    from PyQt6.QtWidgets import QDialog, QLineEdit, QPushButton, QTabBar, QVBoxLayout
    from opening_fenix.gui.main_window import MainWindow

    monkeypatch.setattr("opening_fenix.gui.main_window.MainWindow.play_sound", lambda *args: None)
    win = MainWindow(profile_name="TestUser")
    win.resize(1100, 750)
    win.show()
    qapp.processEvents()

    try:
        # Add two checkable buttons to repo_button_group to mimic multiple repertoires
        btn1 = QPushButton("Repo1")
        btn2 = QPushButton("Repo2")
        for b in (btn1, btn2):
            b.setCheckable(True)
            win.repo_tabs_layout.addWidget(b)
            win.repo_button_group.addButton(b)
        btn1.setChecked(True)
        qapp.processEvents()

        # Focus first repo button -> Right/Down must NOT switch focus or selection across group
        btn1.setFocus()
        qapp.processEvents()
        assert win.focusWidget() is btn1

        for key in (Qt.Key.Key_Right, Qt.Key.Key_Down):
            ev = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
            QApplication.sendEvent(btn1, ev)
            qapp.processEvents()
            assert ev.isAccepted() is True
            assert win.focusWidget() is btn1
            assert btn1.isChecked() is True
            assert btn2.isChecked() is False

        # Focus notation browser -> Up/Down/Left/Right must NOT scroll it
        win.txt_notation.setPlainText("\n".join(f"{i}. e4 e5" for i in range(1, 120)))
        qapp.processEvents()
        sb = win.txt_notation.verticalScrollBar()
        assert sb.maximum() > 0
        sb.setValue(min(40, sb.maximum()))
        start_val = sb.value()

        win.txt_notation.setFocus()
        qapp.processEvents()
        assert win.focusWidget() is win.txt_notation

        for key in (Qt.Key.Key_Down, Qt.Key.Key_Up, Qt.Key.Key_Left, Qt.Key.Key_Right):
            ev = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
            QApplication.sendEvent(win.txt_notation, ev)
            qapp.processEvents()
            assert ev.isAccepted() is True
            assert sb.value() == start_val

        # Child QDialog owned by MainWindow keeps normal arrow-key behavior
        dlg = QDialog(win)
        dlg_layout = QVBoxLayout(dlg)
        dlg_edit = QLineEdit("abc")
        dlg_tabs = QTabBar()
        dlg_tabs.addTab("One")
        dlg_tabs.addTab("Two")
        dlg_layout.addWidget(dlg_edit)
        dlg_layout.addWidget(dlg_tabs)
        dlg.show()
        qapp.processEvents()

        try:
            dlg_edit.setCursorPosition(3)
            dlg_edit.setFocus()
            qapp.processEvents()
            ev_edit = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Left, Qt.KeyboardModifier.NoModifier)
            QApplication.sendEvent(dlg_edit, ev_edit)
            qapp.processEvents()
            assert dlg_edit.cursorPosition() == 2

            dlg_tabs.setCurrentIndex(0)
            dlg_tabs.setFocus()
            qapp.processEvents()
            ev_tab = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier)
            QApplication.sendEvent(dlg_tabs, ev_tab)
            qapp.processEvents()
            assert dlg_tabs.currentIndex() == 1
        finally:
            dlg.close()
            dlg.deleteLater()

        assert win._arrow_key_filter._active is True
    finally:
        win.close()
        qapp.processEvents()

    assert win._arrow_key_filter._active is False


def test_creator_down_arrow_starts_on_second_candidate_move(creator_window, qapp):
    """Pressing Down with no selected candidate starts on the 2nd move when >= 2 moves exist."""
    from PyQt6.QtWidgets import QTreeWidgetItem

    win = creator_window
    win.resize(1200, 800)
    win.show()
    qapp.processEvents()

    def send_key(key):
        target = win.focusWidget() or win
        ev = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(target, ev)
        qapp.processEvents()
        return ev

    # 1. Fresh position with 3 candidate moves and no selection, focus on board_widget
    win.tree_widget.clear()
    it1 = QTreeWidgetItem(["e4"])
    it2 = QTreeWidgetItem(["d4"])
    it3 = QTreeWidgetItem(["c4"])
    for item in (it1, it2, it3):
        win.tree_widget.addTopLevelItem(item)
    win.tree_widget.clearSelection()
    win.tree_widget.setCurrentItem(None)
    win.board_widget.setFocus()
    qapp.processEvents()
    assert win.focusWidget() is win.board_widget
    assert win.tree_widget.selectedItems() == []

    send_key(Qt.Key.Key_Down)
    assert win.focusWidget() is win.tree_widget
    assert win.tree_widget.currentItem() is it2
    assert it2.isSelected() is True
    assert win.tree_widget.selectedItems() == [it2]

    send_key(Qt.Key.Key_Down)
    assert win.tree_widget.currentItem() is it3

    send_key(Qt.Key.Key_Up)
    assert win.tree_widget.currentItem() is it2

    send_key(Qt.Key.Key_Up)
    assert win.tree_widget.currentItem() is it1

    # 2. Fresh position with 3 moves and no selection while focus is ALREADY on tree_widget
    win.tree_widget.clear()
    it1 = QTreeWidgetItem(["e4"])
    it2 = QTreeWidgetItem(["d4"])
    it3 = QTreeWidgetItem(["c4"])
    for item in (it1, it2, it3):
        win.tree_widget.addTopLevelItem(item)
    win.tree_widget.clearSelection()
    win.tree_widget.setCurrentItem(None)
    win.tree_widget.setFocus()
    qapp.processEvents()
    assert win.focusWidget() is win.tree_widget
    assert win.tree_widget.selectedItems() == []

    send_key(Qt.Key.Key_Down)
    assert win.tree_widget.currentItem() is it2
    assert it2.isSelected() is True
    assert win.tree_widget.selectedItems() == [it2]

    # 3. Position with only 1 candidate move and no selection -> selects index 0
    win.tree_widget.clear()
    only_item = QTreeWidgetItem(["e4"])
    win.tree_widget.addTopLevelItem(only_item)
    win.tree_widget.clearSelection()
    win.tree_widget.setCurrentItem(None)
    win.board_widget.setFocus()
    qapp.processEvents()

    send_key(Qt.Key.Key_Down)
    assert win.focusWidget() is win.tree_widget
    assert win.tree_widget.currentItem() is only_item

    # 4. Position where an item is already selected (e.g. after go_back() selects row 1) -> advances to row 2
    win.tree_widget.clear()
    it1 = QTreeWidgetItem(["e4"])
    it2 = QTreeWidgetItem(["d4"])
    it3 = QTreeWidgetItem(["c4"])
    for item in (it1, it2, it3):
        win.tree_widget.addTopLevelItem(item)
    win.tree_widget.setCurrentItem(it2)
    it2.setSelected(True)
    win.board_widget.setFocus()
    qapp.processEvents()

    send_key(Qt.Key.Key_Down)
    assert win.focusWidget() is win.tree_widget
    assert win.tree_widget.currentItem() is it3


def _send_arrow_key(win, qapp, key):
    """Send a real KeyPress event to the currently focused widget in `win`."""
    target = win.focusWidget() or win
    ev = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(target, ev)
    qapp.processEvents()
    return ev


def _move_stack_ucis(win):
    return [m.uci() for m in win.board_widget.board.move_stack]


def test_window_arrow_key_filter_attach_is_idempotent(qapp):
    """WindowArrowKeyFilter.attach() can be called repeatedly and after detach() without double-firing."""
    from PyQt6.QtWidgets import QPushButton, QVBoxLayout
    from opening_fenix.gui.widgets.common import WindowArrowKeyFilter

    win = QWidget()
    layout = QVBoxLayout(win)
    btn = QPushButton("FocusMe")
    layout.addWidget(btn)
    win.show()
    qapp.processEvents()

    hits = []
    flt = WindowArrowKeyFilter(win, lambda _obj, ev: hits.append(ev.key()) or True)

    try:
        btn.setFocus()
        qapp.processEvents()

        # Calling attach() repeatedly while already active must NOT duplicate handlers
        flt.attach()
        flt.attach()
        _send_arrow_key(win, qapp, Qt.Key.Key_Right)
        assert hits == [Qt.Key.Key_Right]

        # detach() stops interception
        flt.detach()
        assert flt._active is False
        _send_arrow_key(win, qapp, Qt.Key.Key_Left)
        assert hits == [Qt.Key.Key_Right]

        # attach() after detach() cleanly restores single-fire interception
        flt.attach()
        assert flt._active is True
        _send_arrow_key(win, qapp, Qt.Key.Key_Left)
        assert hits == [Qt.Key.Key_Right, Qt.Key.Key_Left]
    finally:
        flt.detach()
        win.close()
        win.deleteLater()


def _seed_moves(win, lines):
    """Add UCI move sequences (each a list of UCI strings from startpos) to win.backend and reset to startpos."""
    import chess

    for seq in lines:
        board = chess.Board()
        for uci in seq:
            from_fen = board.fen()
            move = chess.Move.from_uci(uci)
            san = board.san(move)
            win.backend.add_move(from_fen, uci, san)
            board.push(move)
    win.set_board_to_fen(chess.STARTING_FEN)


def test_creator_arrow_keys_work_after_close_and_reopen(creator_window, qapp, monkeypatch):
    """Regression test: closing and reopening CreatorWindow must keep arrow navigation working."""
    import chess

    win = creator_window
    monkeypatch.setattr(win, "play_sound", lambda *args, **kwargs: None)
    _seed_moves(win, [["e2e4", "e7e5"]])
    win.resize(1200, 800)
    win.show()
    qapp.processEvents()

    # Initial open: Right plays e4, Left goes back
    win.board_widget.setFocus()
    qapp.processEvents()
    assert win._arrow_key_filter._active is True

    _send_arrow_key(win, qapp, Qt.Key.Key_Right)
    assert _move_stack_ucis(win) == ["e2e4"]
    _send_arrow_key(win, qapp, Qt.Key.Key_Left)
    assert _move_stack_ucis(win) == []

    # Repeat two close -> reopen cycles (simulating MainWindow reusing CreatorWindow)
    for _cycle in range(2):
        win.close()
        qapp.processEvents()
        assert win._arrow_key_filter._active is False
        assert getattr(win, "_is_closing", False) is True

        # Reopen and reload repertoire as MainWindow.open_creator_at_current_position does
        win.load_repertoire("TestRepo", win.training_manager, win.is_test)
        win.set_board_to_fen(chess.STARTING_FEN)
        win.show()
        win.raise_()
        win.activateWindow()
        qapp.processEvents()

        assert win._arrow_key_filter._active is True
        assert getattr(win, "_is_closing", True) is False

        # Must advance by exactly 1 move per Key_Right (no dead filter, no double-trigger)
        _send_arrow_key(win, qapp, Qt.Key.Key_Right)
        assert _move_stack_ucis(win) == ["e2e4"]

        _send_arrow_key(win, qapp, Qt.Key.Key_Right)
        assert _move_stack_ucis(win) == ["e2e4", "e7e5"]

        _send_arrow_key(win, qapp, Qt.Key.Key_Left)
        assert _move_stack_ucis(win) == ["e2e4"]

        _send_arrow_key(win, qapp, Qt.Key.Key_Left)
        assert _move_stack_ucis(win) == []


def test_main_window_reopen_creator_preserves_arrow_navigation(qapp, mock_user_dir, monkeypatch):
    """Opening Creator from MainWindow, closing it, and reopening it preserves arrow-key navigation."""
    import chess
    from opening_fenix.creator.creator_window import CreatorBackend
    from opening_fenix.gui.main_window import MainWindow

    monkeypatch.setattr("opening_fenix.gui.main_window.MainWindow.play_sound", lambda *args, **kwargs: None)
    monkeypatch.setattr("opening_fenix.creator.creator_window.CreatorWindow.play_sound", lambda *args, **kwargs: None)

    # Create a regular (non-test) repertoire with 1. e4 e5, matching production layout
    repo_name = "ReopenNavRepo"
    backend = CreatorBackend(is_test=False)
    backend.load_repertoire(repo_name)
    b = chess.Board()
    backend.add_move(b.fen(), "e2e4", "e4")
    b.push_uci("e2e4")
    backend.add_move(b.fen(), "e7e5", "e5")
    backend.close()

    main_win = MainWindow(profile_name="TestUser")
    main_win.repertoire_manager.set_active_repertoire(repo_name, is_test=False)
    main_win.show()
    qapp.processEvents()

    try:
        # 1st open via MainWindow
        main_win.open_creator_at_current_position()
        qapp.processEvents()
        cw = main_win.creator_window
        assert cw is not None
        assert cw._arrow_key_filter._active is True

        _send_arrow_key(cw, qapp, Qt.Key.Key_Right)
        assert _move_stack_ucis(cw) == ["e2e4"]
        _send_arrow_key(cw, qapp, Qt.Key.Key_Left)
        assert _move_stack_ucis(cw) == []

        # Close Creator
        cw.close()
        qapp.processEvents()
        assert cw._arrow_key_filter._active is False

        # 2nd open via MainWindow (reuses same CreatorWindow instance)
        main_win.open_creator_at_current_position()
        qapp.processEvents()
        assert main_win.creator_window is cw
        assert cw._arrow_key_filter._active is True
        assert getattr(cw, "_is_closing", True) is False

        _send_arrow_key(cw, qapp, Qt.Key.Key_Right)
        assert _move_stack_ucis(cw) == ["e2e4"]
        _send_arrow_key(cw, qapp, Qt.Key.Key_Right)
        assert _move_stack_ucis(cw) == ["e2e4", "e7e5"]
        _send_arrow_key(cw, qapp, Qt.Key.Key_Left)
        assert _move_stack_ucis(cw) == ["e2e4"]
        _send_arrow_key(cw, qapp, Qt.Key.Key_Left)
        assert _move_stack_ucis(cw) == []
    finally:
        if main_win.creator_window is not None:
            main_win.creator_window.close()
        main_win.close()
        qapp.processEvents()


def test_creator_real_board_forward_back_and_boundary_noops(creator_window, qapp, monkeypatch):
    """End-to-end Right/Left arrow navigation walks a multi-ply line and handles start/leaf boundaries safely."""
    win = creator_window
    monkeypatch.setattr(win, "play_sound", lambda *args, **kwargs: None)
    _seed_moves(win, [["e2e4", "e7e5", "g1f3"]])
    win.resize(1200, 800)
    win.show()
    win.board_widget.setFocus()
    qapp.processEvents()

    # Left at starting position is a safe no-op
    _send_arrow_key(win, qapp, Qt.Key.Key_Left)
    assert _move_stack_ucis(win) == []

    # Step forward through the entire 3-ply line
    _send_arrow_key(win, qapp, Qt.Key.Key_Right)
    assert _move_stack_ucis(win) == ["e2e4"]

    _send_arrow_key(win, qapp, Qt.Key.Key_Right)
    assert _move_stack_ucis(win) == ["e2e4", "e7e5"]

    _send_arrow_key(win, qapp, Qt.Key.Key_Right)
    assert _move_stack_ucis(win) == ["e2e4", "e7e5", "g1f3"]

    # Right at leaf position (no candidate moves) is a safe no-op
    assert win.tree_widget.topLevelItemCount() == 0
    _send_arrow_key(win, qapp, Qt.Key.Key_Right)
    assert _move_stack_ucis(win) == ["e2e4", "e7e5", "g1f3"]

    # Step back ply-by-ply and verify no candidate move is auto-selected (matches Key_Right)
    _send_arrow_key(win, qapp, Qt.Key.Key_Left)
    assert _move_stack_ucis(win) == ["e2e4", "e7e5"]
    assert win.tree_widget.currentItem() is None
    assert win.tree_widget.selectedItems() == []

    _send_arrow_key(win, qapp, Qt.Key.Key_Left)
    assert _move_stack_ucis(win) == ["e2e4"]
    assert win.tree_widget.currentItem() is None
    assert win.tree_widget.selectedItems() == []

    _send_arrow_key(win, qapp, Qt.Key.Key_Left)
    assert _move_stack_ucis(win) == []
    assert win.tree_widget.currentItem() is None
    assert win.tree_widget.selectedItems() == []

    # Another Left at starting position remains a safe no-op
    _send_arrow_key(win, qapp, Qt.Key.Key_Left)
    assert _move_stack_ucis(win) == []


def test_creator_branching_navigation_with_up_down_left_right(creator_window, qapp, monkeypatch):
    """Up/Down selects among sibling candidate moves and Right enters the selected branch."""
    win = creator_window
    monkeypatch.setattr(win, "play_sound", lambda *args, **kwargs: None)
    _seed_moves(win, [["e2e4", "e7e5"], ["d2d4", "d7d5"], ["c2c4"]])
    win.resize(1200, 800)
    win.show()
    win.tree_widget.clearSelection()
    win.tree_widget.setCurrentItem(None)
    win.board_widget.setFocus()
    qapp.processEvents()

    assert win.tree_widget.topLevelItemCount() == 3
    ucis_in_order = [
        win.tree_widget.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)
        for i in range(3)
    ]
    first_uci, second_uci, third_uci = ucis_in_order

    # Down with no selection picks 2nd move; Right enters 2nd move
    _send_arrow_key(win, qapp, Qt.Key.Key_Down)
    assert win.tree_widget.currentItem().data(0, Qt.ItemDataRole.UserRole) == second_uci
    _send_arrow_key(win, qapp, Qt.Key.Key_Right)
    assert _move_stack_ucis(win) == [second_uci]

    # Left returns to root with no move auto-selected (matches Key_Right)
    _send_arrow_key(win, qapp, Qt.Key.Key_Left)
    assert _move_stack_ucis(win) == []
    assert win.tree_widget.currentItem() is None
    assert win.tree_widget.selectedItems() == []

    # Down picks 2nd move, Up moves selection back to 1st move; Right enters 1st move
    _send_arrow_key(win, qapp, Qt.Key.Key_Down)
    assert win.tree_widget.currentItem().data(0, Qt.ItemDataRole.UserRole) == second_uci
    _send_arrow_key(win, qapp, Qt.Key.Key_Up)
    assert win.tree_widget.currentItem().data(0, Qt.ItemDataRole.UserRole) == first_uci
    _send_arrow_key(win, qapp, Qt.Key.Key_Right)
    assert _move_stack_ucis(win) == [first_uci]

    # Left back to root (no selection), Down picks 2nd move, Down again picks 3rd move, Right enters 3rd move
    _send_arrow_key(win, qapp, Qt.Key.Key_Left)
    assert _move_stack_ucis(win) == []
    assert win.tree_widget.currentItem() is None
    _send_arrow_key(win, qapp, Qt.Key.Key_Down)
    _send_arrow_key(win, qapp, Qt.Key.Key_Down)
    assert win.tree_widget.currentItem().data(0, Qt.ItemDataRole.UserRole) == third_uci
    _send_arrow_key(win, qapp, Qt.Key.Key_Right)
    assert _move_stack_ucis(win) == [third_uci]


def test_creator_arrow_navigation_survives_child_dialog_and_tab_switches(creator_window, qapp, monkeypatch):
    """Arrow keys work inside child dialogs without moving Creator, and resume in Creator once closed."""
    from PyQt6.QtWidgets import QDialog, QLineEdit, QVBoxLayout

    win = creator_window
    monkeypatch.setattr(win, "play_sound", lambda *args, **kwargs: None)
    _seed_moves(win, [["e2e4", "e7e5"]])
    win.resize(1200, 800)
    win.show()
    qapp.processEvents()

    # Switch across tabs and verify Right/Left still navigate board
    for idx in range(min(3, win.tabs.count())):
        win.tabs.setCurrentIndex(idx)
        win.tabs.tabBar().setFocus()
        qapp.processEvents()

        _send_arrow_key(win, qapp, Qt.Key.Key_Right)
        assert _move_stack_ucis(win) == ["e2e4"]
        _send_arrow_key(win, qapp, Qt.Key.Key_Left)
        assert _move_stack_ucis(win) == []

    # Open a child QDialog owned by CreatorWindow
    dlg = QDialog(win)
    dlg_layout = QVBoxLayout(dlg)
    dlg_edit = QLineEdit("chess")
    dlg_layout.addWidget(dlg_edit)
    dlg.show()
    qapp.processEvents()

    try:
        dlg_edit.setCursorPosition(5)
        dlg_edit.setFocus()
        qapp.processEvents()

        ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Left, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(dlg_edit, ev)
        qapp.processEvents()
        assert dlg_edit.cursorPosition() == 4
        assert _move_stack_ucis(win) == []
    finally:
        dlg.close()
        dlg.deleteLater()
        qapp.processEvents()

    # After dialog closes, Creator arrow navigation resumes immediately
    win.activateWindow()
    win.board_widget.setFocus()
    qapp.processEvents()

    _send_arrow_key(win, qapp, Qt.Key.Key_Right)
    assert _move_stack_ucis(win) == ["e2e4"]
    _send_arrow_key(win, qapp, Qt.Key.Key_Left)
    assert _move_stack_ucis(win) == []


def test_creator_arrow_navigation_blocked_by_tour_overlay_and_restored_on_hide(creator_window, qapp, monkeypatch):
    """A visible creator_tour overlay blocks arrow navigation; hiding it restores Right/Left navigation."""
    win = creator_window
    monkeypatch.setattr(win, "play_sound", lambda *args, **kwargs: None)
    _seed_moves(win, [["e2e4", "e7e5"]])
    win.resize(1200, 800)
    win.show()
    win.board_widget.setFocus()
    qapp.processEvents()

    tour_overlay = QWidget(win)
    tour_overlay.setGeometry(0, 0, 200, 200)
    win.creator_tour = tour_overlay
    tour_overlay.show()
    qapp.processEvents()

    try:
        assert win._has_blocking_overlay() is True
        ev_right = _send_arrow_key(win, qapp, Qt.Key.Key_Right)
        assert ev_right.isAccepted() is True
        assert _move_stack_ucis(win) == []

        ev_left = _send_arrow_key(win, qapp, Qt.Key.Key_Left)
        assert ev_left.isAccepted() is True
        assert _move_stack_ucis(win) == []

        # Hiding overlay restores navigation
        tour_overlay.hide()
        qapp.processEvents()
        assert win._has_blocking_overlay() is False

        _send_arrow_key(win, qapp, Qt.Key.Key_Right)
        assert _move_stack_ucis(win) == ["e2e4"]
        _send_arrow_key(win, qapp, Qt.Key.Key_Left)
        assert _move_stack_ucis(win) == []
    finally:
        win.creator_tour = None
        tour_overlay.close()
        tour_overlay.deleteLater()




