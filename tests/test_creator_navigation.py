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



