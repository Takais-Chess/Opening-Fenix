import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QMenu, QToolTip

from opening_fenix.core.translation import translator


@pytest.fixture(autouse=True)
def restore_default_language():
    """Ensure translation language is reset to German after each test."""
    try:
        yield
    finally:
        translator.load_language("de")


def test_build_nag_menu_german(creator_window):
    """Verify NAG submenu labels and tooltips are localized in German."""
    translator.load_language("de")
    parent_menu = QMenu(creator_window)
    nag_menu = creator_window._build_nag_menu(parent_menu, "e2e4")

    assert nag_menu.toolTipsVisible() is True
    actions = nag_menu.actions()
    assert [a.text() for a in actions] == ["Keine", "!", "?", "!!", "??", "!?", "?!"]

    expected_tips = [
        "Keine Annotation",
        "Guter Zug (!)",
        "Fehler",
        "Brillanter Zug",
        "Grober Patzer",
        "Interessanter Zug",
        "Fragwürdiger Zug",
    ]
    assert [a.toolTip() for a in actions] == expected_tips
    assert [a.statusTip() for a in actions] == expected_tips


def test_build_nag_menu_english(creator_window):
    """Verify NAG submenu labels and tooltips are localized in English."""
    translator.load_language("en")
    parent_menu = QMenu(creator_window)
    nag_menu = creator_window._build_nag_menu(parent_menu, "e2e4")

    assert nag_menu.toolTipsVisible() is True
    actions = nag_menu.actions()
    assert [a.text() for a in actions] == ["None", "!", "?", "!!", "??", "!?", "?!"]

    expected_tips = [
        "No annotation",
        "Good move (!)",
        "Mistake",
        "Brilliant move",
        "Blunder",
        "Interesting move",
        "Dubious move",
    ]
    assert [a.toolTip() for a in actions] == expected_tips
    assert [a.statusTip() for a in actions] == expected_tips


def test_nag_menu_hover_and_hide_behavior(creator_window, monkeypatch):
    """Verify immediate tooltip display on hover and causedStack hide guarding."""
    translator.load_language("en")
    shown_calls = []
    hide_calls = []
    monkeypatch.setattr(QToolTip, "showText", lambda pos, text, widget=None, rect=None: shown_calls.append((pos, text, widget, rect)))
    monkeypatch.setattr(QToolTip, "hideText", lambda: hide_calls.append(True))

    parent_menu = QMenu(creator_window)
    other_action = QAction("Delete", parent_menu)
    parent_menu.addAction(other_action)
    nag_menu = creator_window._build_nag_menu(parent_menu, "e2e4")

    interesting_action = next(a for a in nag_menu.actions() if a.text() == "!?")

    # Hovering an item in the NAG submenu displays its localized tooltip immediately
    nag_menu.hovered.emit(interesting_action)
    assert len(shown_calls) == 1
    assert shown_calls[0][1] == "Interesting move"
    assert shown_calls[0][2] is nag_menu
    assert len(hide_calls) == 0

    # Qt forwards submenu hovered signals to parent_menu; must NOT hide the NAG tooltip
    parent_menu.hovered.emit(interesting_action)
    assert len(hide_calls) == 0

    # Hovering an unrelated parent menu action hides the tooltip
    parent_menu.hovered.emit(other_action)
    assert len(hide_calls) == 1

    # Closing the NAG submenu hides the tooltip
    nag_menu.aboutToHide.emit()
    assert len(hide_calls) == 2


def test_show_tree_context_menu_nag_integration(creator_window, qapp, monkeypatch):
    """Verify show_tree_context_menu wires localized NAG tooltips and triggers set_nag_action."""
    translator.load_language("en")
    start_fen = creator_window.board_widget.board.fen()
    creator_window.backend.add_move(start_fen, "e2e4", "e4", level_order=1)
    creator_window.update_ui_from_fen()
    qapp.processEvents()

    assert creator_window.tree_widget.topLevelItemCount() >= 1
    item = creator_window.tree_widget.topLevelItem(0)
    expected_uci = item.data(0, Qt.ItemDataRole.UserRole)
    item_pos = creator_window.tree_widget.visualItemRect(item).center()

    captured_menus = []

    def fake_exec(self_menu, *args, **kwargs):
        captured_menus.append(self_menu)
        return None

    monkeypatch.setattr(QMenu, "exec", fake_exec)

    nag_calls = []
    monkeypatch.setattr(creator_window, "set_nag_action", lambda uci, val: nag_calls.append((uci, val)))

    creator_window.show_tree_context_menu(item_pos)
    assert len(captured_menus) == 1

    root_menu = captured_menus[0]
    nag_action = next((a for a in root_menu.actions() if a.text() == "Annotation (NAG)"), None)
    assert nag_action is not None
    nag_menu = nag_action.menu()
    assert nag_menu is not None
    assert nag_menu.toolTipsVisible() is True

    interesting_action = next((a for a in nag_menu.actions() if a.text() == "!?"), None)
    assert interesting_action is not None
    assert interesting_action.toolTip() == "Interesting move"

    interesting_action.trigger()
    assert nag_calls == [(expected_uci, 5)]
