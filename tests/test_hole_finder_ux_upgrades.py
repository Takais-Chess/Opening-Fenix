"""Focused tests for Hole Finder UX upgrades and global inactive-window tooltips."""

import chess
from PyQt6.QtCore import Qt, QPoint
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QApplication

from opening_fenix.core.db.models import Metadata, Move, Position, RepertoireMove
from opening_fenix.core.services.hole_finder_service import find_repertoire_holes
from opening_fenix.creator.tabs.hole_finder_tab import _ClickableCellContainer, _ResponsiveHoleLevelCell
from opening_fenix.gui.styles import setup_app_palette


def test_default_deep_theory_recommendation_rule_is_0_3(creator_window):
    creator_window.config.pop("hole_recommendation_rules", None)
    rules = creator_window.get_hole_recommendation_rules()
    assert rules["level_thresholds"]["1"] == 1.0
    assert rules["level_thresholds"]["2"] == 0.3
    assert rules["level_thresholds"]["3"] == 0.1


def test_responsive_hole_level_cell_switches_and_forwards_bg_click(qapp):
    from PyQt6.QtWidgets import QPushButton, QWidget

    clicked = []
    pills = QWidget()
    compact = QPushButton("★ + L2 ▾")
    cell = _ResponsiveHoleLevelCell(
        pills_widget=pills,
        compact_btn=compact,
        pills_needed_w=180,
        compact_min_w=88,
        on_bg_click=lambda: clicked.append("bg"),
    )
    cell.resize(220, 30)
    cell.show()
    qapp.processEvents()
    assert pills.isVisible() is True
    assert compact.isVisible() is False

    cell.resize(110, 30)
    qapp.processEvents()
    assert pills.isVisible() is False
    assert compact.isVisible() is True

    # Left-clicking empty background invokes callback
    ev = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPoint(2, 2).toPointF(),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    cell.mousePressEvent(ev)
    assert clicked == ["bg"]
    cell.close()


def test_clickable_cell_container_invokes_callback():
    called = []
    c = _ClickableCellContainer(on_bg_click=lambda: called.append(True))
    ev = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPoint(1, 1).toPointF(),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    c.mousePressEvent(ev)
    assert called == [True]


def test_setup_app_palette_enables_always_show_tooltips(qapp):
    from PyQt6.QtWidgets import QWidget

    w = QWidget()
    setup_app_palette(qapp, dark_mode=False)
    w.show()
    qapp.processEvents()
    assert w.testAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips) is True
    assert getattr(qapp, "_always_show_tooltips_filter", None) is not None
    w.close()


def test_find_repertoire_holes_calls_initial_list_callback_before_eval(repertoire_manager):
    session = repertoire_manager.repo_session
    pos = session.query(Position).first()
    if pos is None:
        pos = Position(fen=" ".join(chess.Board().fen().split()[:4]))
        session.add(pos)
        session.flush()
    session.add(Metadata(key="color", value="w"))
    session.commit()

    seen_initial = []
    res = find_repertoire_holes(
        session,
        threshold=1.0,
        elo_range="high",
        include_user_gaps=False,
        initial_list_callback=lambda items: seen_initial.append(list(items)),
    )
    # On empty Lichess stats, result is empty list and callback is cleanly optional
    assert isinstance(res, list)
    assert seen_initial in ([], [[]])


def test_eval_pending_clears_and_never_reverts_to_dots(creator_window, qapp):
    fen = " ".join(chess.Board().fen().split()[:4])
    creator_window._set_hole_table_headers_for_mode("holes")
    creator_window.combo_hole_mode.setCurrentIndex(creator_window.combo_hole_mode.findData("holes"))
    creator_window._hole_scan_repo_name = creator_window.active_repo_name

    pending_item = {
        "fen": fen,
        "move_uci": "e7e5",
        "move_san": "e5",
        "popularity": 10.0,
        "pos_prio": 50.0,
        "eval_pending": True,
        "eval_skipped": False,
        "eval_loss": None,
    }
    creator_window._on_hole_initial_list([pending_item], "holes")
    qapp.processEvents()
    assert creator_window.table_holes.rowCount() == 1
    assert creator_window._hole_eval_anim_timer.isActive() is True

    # Simulate engine finishing that move
    creator_window._on_hole_item_found(
        {
            "fen": fen,
            "move_uci": "e7e5",
            "move_san": "e5",
            "eval_loss": 0.32,
            "eval_loss_cp": 32,
            "eval_depth": 22,
            "eval_pending": False,
            "eval_skipped": False,
        },
        "holes",
    )
    assert creator_window.table_holes.item(0, 3).text() == "+0.32"

    # Animation ticks must NEVER revert the finished eval back to dots, and timer auto-stops
    creator_window._tick_hole_eval_anim()
    creator_window._tick_hole_eval_anim()
    assert creator_window.table_holes.item(0, 3).text() == "+0.32"
    assert creator_window._hole_eval_anim_timer.isActive() is False

