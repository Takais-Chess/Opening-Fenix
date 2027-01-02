import time
import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QPushButton

from opening_fenix.core.models import Position, RepertoireLevel


def _ensure_holes_tab(creator_window, qapp):
    active_tabs = list(creator_window.config.get("creator_active_tabs", ["DETAILS", "ANALYSIS"]))
    if "HOLES" not in active_tabs:
        active_tabs.append("HOLES")
        creator_window.config["creator_active_tabs"] = active_tabs
        creator_window.apply_tab_visibility()
        qapp.processEvents()
    creator_window.tabs.setCurrentWidget(creator_window.tab_holes)
    qapp.processEvents()


def test_hub_default_page_and_decent_button_styling(creator_window, qapp):
    """Tab starts on Page 0 (Hub) without top title/gear clutter and with restrained button styling."""
    _ensure_holes_tab(creator_window, qapp)

    assert creator_window.hole_stack.currentIndex() == 0
    assert not hasattr(creator_window, "btn_hub_settings")
    assert not hasattr(creator_window, "lbl_hole_hub_title")
    assert creator_window.hub_card_holes.isVisible()
    assert creator_window.hub_card_unanswered.isVisible()
    assert creator_window.hub_row_priority.isVisible()
    assert creator_window.hub_row_level_down.isVisible()
    assert creator_window.hub_row_level_check.isVisible()

    # Rules button has clean label without "Depth 18"
    rules_txt = creator_window.btn_hub_holes_meta.text()
    assert rules_txt in ("Regeln", "Rules")
    assert "18" not in rules_txt

    # Decent, restrained primary button styling (no loud solid #d35400 background)
    scan_css = creator_window.btn_hole_scan.styleSheet()
    assert "rgba(211, 84, 0, 0.12)" in scan_css
    assert "background-color: #d35400" not in scan_css


def test_hub_bidirectional_filter_sync(creator_window, qapp):
    """Changing filters on Hub syncs to Page 1 and vice versa."""
    _ensure_holes_tab(creator_window, qapp)

    # Sync max_ply Hub -> Page 1
    assert creator_window.combo_hub_max_ply.count() > 2
    creator_window.combo_hub_max_ply.setCurrentIndex(2)
    qapp.processEvents()
    assert creator_window.combo_hole_max_ply.currentData() == creator_window.combo_hub_max_ply.currentData()

    # Sync max_ply Page 1 -> Hub
    creator_window.combo_hole_max_ply.setCurrentIndex(0)
    qapp.processEvents()
    assert creator_window.combo_hub_max_ply.currentIndex() == 0

    # Sync threshold Hub -> Page 1 -> Hub
    idx_5 = creator_window.combo_hub_threshold.findData(5.0)
    assert idx_5 >= 0
    creator_window.combo_hub_threshold.setCurrentIndex(idx_5)  # 5.0%
    qapp.processEvents()
    assert creator_window.combo_hole_threshold.currentData() == 5.0

    idx_05 = creator_window.combo_hole_threshold.findData(0.5)
    assert idx_05 >= 0
    creator_window.combo_hole_threshold.setCurrentIndex(idx_05)  # 0.5%
    qapp.processEvents()
    assert creator_window.combo_hub_threshold.currentData() == 0.5

    # Sync "All (Top 50)" (0.0%) Hub -> Page 1
    idx_top50 = creator_window.combo_hub_threshold.findData(0.0)
    assert idx_top50 == 0
    creator_window.combo_hub_threshold.setCurrentIndex(idx_top50)
    qapp.processEvents()
    assert creator_window.combo_hole_threshold.currentData() == 0.0


def test_hub_card_launch_auto_selects_level_and_returns_with_badge(creator_window, qapp, monkeypatch):
    """Clicking Hub entries launches Page 1, auto-selects valid level, and keeps session count badge on return."""
    _ensure_holes_tab(creator_window, qapp)

    # Ensure 2 levels exist so priority & level_down are enabled
    sess = creator_window.backend.session
    if sess.query(RepertoireLevel).count() < 2:
        sess.add(RepertoireLevel(name="Level 2", order=2, target_elo=1800))
        sess.commit()
    creator_window._refresh_hole_hub_level_availability()
    assert creator_window.hub_row_priority.isEnabled()
    assert creator_window.hub_row_level_down.isEnabled()

    def fast_empty_task(*args, **kwargs):
        return []

    monkeypatch.setattr("opening_fenix.core.threads.run_hole_finder_task", fast_empty_task)

    # Launch Level Promotion from Hub
    creator_window.btn_hub_run_priority.click()
    qapp.processEvents()
    time.sleep(0.05)
    qapp.processEvents()

    assert creator_window.hole_stack.currentIndex() == 1
    assert creator_window.combo_hole_mode.currentData() == "priority"
    assert creator_window.combo_hole_level.currentData() == 2
    assert creator_window.hole_table_stack.currentWidget() == creator_window.hole_empty_state

    # Return to Hub -> session badge should show ✓ 0
    creator_window.btn_hole_back.click()
    qapp.processEvents()
    assert creator_window.hole_stack.currentIndex() == 0
    assert creator_window.lbl_hub_badge_priority.isVisible()
    assert "0" in creator_window.lbl_hub_badge_priority.text()


def test_single_level_disables_priority_and_demotion_rows(creator_window, qapp):
    """When repertoire has only 1 level, Aufstieg and Abstieg Hub rows are cleanly disabled."""
    _ensure_holes_tab(creator_window, qapp)
    sess = creator_window.backend.session
    sess.query(RepertoireLevel).filter(RepertoireLevel.order > 1).delete()
    sess.commit()

    creator_window._refresh_hole_hub_level_availability()
    assert not creator_window.hub_row_priority.isEnabled()
    assert not creator_window.hub_row_level_down.isEnabled()
    assert creator_window.hub_row_level_check.isEnabled()


def test_settings_popover_updates_engine_depth_and_hub_meta(creator_window, qapp):
    """Opening settings popover via Rules button uses NoDropShadowWindowHint and explicit light tooltip CSS."""
    _ensure_holes_tab(creator_window, qapp)

    creator_window.btn_hub_holes_meta.click()
    qapp.processEvents()
    assert creator_window.hole_settings_popover.isVisible()
    assert bool(creator_window.hole_settings_popover.windowFlags() & Qt.WindowType.NoDropShadowWindowHint)
    assert "background-color: #ffffff" in creator_window.btn_hole_settings.styleSheet()

    assert creator_window.combo_hole_engine_depth.currentText() == "22"
    assert creator_window.combo_hole_engine_depth.findText("30") != -1
    creator_window.combo_hole_engine_depth.setCurrentText("30")
    qapp.processEvents()
    assert creator_window.config.get("hole_engine_depth") == "30"

    assert creator_window.combo_hole_eval_top_n.currentData() == 5
    idx_10 = creator_window.combo_hole_eval_top_n.findData(10)
    assert idx_10 >= 0
    creator_window.combo_hole_eval_top_n.setCurrentIndex(idx_10)
    qapp.processEvents()
    assert creator_window.config.get("hole_eval_top_n") == 10
    assert creator_window.btn_hub_holes_meta.text() in ("Regeln", "Rules")
    creator_window.hole_settings_popover.hide()


def test_inline_ignore_and_undo_restores_row_and_db_flag(creator_window, qapp):
    """Inline X ignore marks position exempt, shows Undo bar, and Undo restores both DB flag and row."""
    _ensure_holes_tab(creator_window, qapp)
    creator_window._open_hole_mode_from_hub("unanswered", auto_scan=False)

    start_fen = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq -"
    pos = creator_window.backend.session.query(Position).filter(Position.fen.like(start_fen + "%")).first()
    if not pos:
        pos = Position(fen=start_fen)
        creator_window.backend.session.add(pos)
        creator_window.backend.session.commit()

    row_data = {
        "fen": start_fen,
        "last_move_san": "e4",
        "last_move_uci": "e2e4",
        "status_key": "our_move_missing",
    }
    creator_window._on_hole_scan_finished([row_data], mode="unanswered")
    qapp.processEvents()

    assert creator_window.table_holes.rowCount() == 1
    assert creator_window.hole_table_stack.currentWidget() == creator_window.table_holes

    # Ignore via inline action
    creator_window.exempt_hole_row(row_data)
    qapp.processEvents()

    assert creator_window.table_holes.rowCount() == 0
    assert creator_window.hole_table_stack.currentWidget() == creator_window.hole_empty_state
    assert creator_window.hole_undo_bar.isVisible()
    assert creator_window.backend.get_hole_exemption_count() >= 1

    # Click Undo
    creator_window.btn_hole_undo.click()
    qapp.processEvents()

    assert not creator_window.hole_undo_bar.isVisible()
    assert creator_window.table_holes.rowCount() == 1
    assert creator_window.hole_table_stack.currentWidget() == creator_window.table_holes
    creator_window.backend.session.refresh(pos)
    assert pos.is_hole_exempt is False


def test_tab_switch_from_analysis_preserves_results_page(creator_window, qapp):
    """Switching to Analysis tab and back preserves Page 1 results view."""
    _ensure_holes_tab(creator_window, qapp)
    creator_window._open_hole_mode_from_hub("holes", auto_scan=False)
    assert creator_window.hole_stack.currentIndex() == 1

    creator_window.tabs.setCurrentWidget(creator_window.tab_analysis)
    qapp.processEvents()
    creator_window.tabs.setCurrentWidget(creator_window.tab_holes)
    qapp.processEvents()

    assert creator_window.hole_stack.currentIndex() == 1


def test_level_up_and_down_filter_changes_do_not_auto_scan(creator_window, qapp, monkeypatch):
    """Changing stats/filters in Level-Aufstieg and Level-Abstieg must not auto-start scanning."""
    _ensure_holes_tab(creator_window, qapp)

    sess = creator_window.backend.session
    if sess.query(RepertoireLevel).count() < 2:
        sess.add(RepertoireLevel(name="Level 2", order=2, target_elo=1800))
        sess.commit()

    scan_calls = []

    def fake_task(*args, **kwargs):
        # mode is the 5th positional arg of run_hole_finder_task
        mode_arg = kwargs.get("mode", args[4] if len(args) > 4 else None)
        scan_calls.append(mode_arg)
        return []

    monkeypatch.setattr("opening_fenix.core.threads.run_hole_finder_task", fake_task)

    for mode in ("priority", "level_down"):
        creator_window._open_hole_mode_from_hub(mode, auto_scan=False)
        scan_calls.clear()

        # Simulate user changing stats/filters via dropdown activation
        creator_window._on_user_hole_filter_activated(0)
        qapp.processEvents()
        time.sleep(0.03)
        qapp.processEvents()

        assert scan_calls == [], f"Mode '{mode}' must not auto-scan when changing filters"
        assert creator_window._hole_filters_dirty is True
        assert creator_window.hole_table_stack.currentWidget() == creator_window.hole_empty_state

        # Clicking the Search button starts the scan
        creator_window.btn_hole_scan.click()
        qapp.processEvents()
        time.sleep(0.06)
        qapp.processEvents()
        assert scan_calls == [mode]


def test_top50_option_mode_scoping_and_stale_repo_guard(creator_window, qapp):
    """'All (Top 50)' (0.0%) appears only in 'holes' mode, formats rare pop cleanly, and stale repo items are ignored."""
    _ensure_holes_tab(creator_window, qapp)

    # In 'holes' mode, 0.0 is available
    creator_window._open_hole_mode_from_hub("holes", auto_scan=False)
    qapp.processEvents()
    assert creator_window.combo_hole_threshold.findData(0.0) == 0

    # In 'priority' and 'level_down' modes, 0.0 is removed
    for mode in ("priority", "level_down"):
        creator_window._open_hole_mode_from_hub(mode, auto_scan=False)
        qapp.processEvents()
        assert creator_window.combo_hole_threshold.findData(0.0) == -1

    # Back to 'holes' mode: 0.0 is restored
    creator_window._open_hole_mode_from_hub("holes", auto_scan=False)
    qapp.processEvents()
    assert creator_window.combo_hole_threshold.findData(0.0) == 0

    # Stale repo guard: items from a different repo are ignored
    creator_window.table_holes.setRowCount(0)
    creator_window._hole_scan_repo_name = "OtherBlackRepo"
    creator_window._on_hole_item_found(
        {"fen": "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR w KQkq -", "move_san": "Nge2", "popularity": 0.4, "ply_depth": 8},
        "holes",
    )
    assert creator_window.table_holes.rowCount() == 0

    # Matching repo adds row and formats rare popularity (<0.1%) with 2-3 decimals
    creator_window._hole_scan_repo_name = creator_window.active_repo_name
    creator_window._on_hole_item_found(
        {"fen": "rnbqkbnr/pppppppp/8/8/3P4/8/PPP1PPPP/RNBQKBNR b KQkq -", "move_san": "a6", "popularity": 0.042, "ply_depth": 1},
        "holes",
    )
    assert creator_window.table_holes.rowCount() == 1
    assert creator_window.table_holes.item(0, 0).text() == "0.04%"


def test_holes_mode_7_columns_row_click_inspect_and_auto_remove(creator_window, qapp):
    """Holes mode shows 7 columns with dynamic depth header, row click stays on Search Mode,
    Inspect button opens Analysis tab, and manual move addition removes the row."""
    from PyQt6.QtWidgets import QPushButton

    _ensure_holes_tab(creator_window, qapp)
    creator_window._open_hole_mode_from_hub("holes", auto_scan=False)
    qapp.processEvents()

    assert creator_window.table_holes.columnCount() == 7
    hdr_loss = creator_window.table_holes.horizontalHeaderItem(3).text()
    assert "22" in hdr_loss

    # Changing depth updates header immediately
    creator_window.combo_hole_engine_depth.setCurrentText("30")
    qapp.processEvents()
    assert "30" in creator_window.table_holes.horizontalHeaderItem(3).text()

    creator_window.combo_hole_engine_depth.setCurrentText("22")
    qapp.processEvents()

    fen_e4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq -"
    creator_window._add_hole_row(
        {
            "fen": fen_e4,
            "move_san": "c5",
            "move_uci": "c7c5",
            "popularity": 1.2,
            "pos_prio": 42.5,
            "ply_depth": 1,
            "eval_loss": 0.0,
            "eval_depth": 22,
            "eval_skipped": False,
            "best_move_uci": "c7c5",
        },
        "holes",
    )
    assert creator_window.table_holes.rowCount() == 1
    assert creator_window.table_holes.item(0, 1).text() == "42.5%"
    assert creator_window.table_holes.item(0, 3).text() == "0.00"

    # Row click stays on Search Mode tab (does NOT switch to Analysis)
    idx_holes = creator_window.tabs.indexOf(creator_window.tab_holes)
    creator_window.tabs.setCurrentIndex(idx_holes)
    creator_window.on_hole_click(creator_window.table_holes.item(0, 0))
    qapp.processEvents()
    assert creator_window.tabs.currentIndex() == idx_holes

    # Dedicated Inspect button (col 5) switches to Analysis tab
    inspect_container = creator_window.table_holes.cellWidget(0, 5)
    assert inspect_container is not None
    btn_inspect = inspect_container.findChild(QPushButton)
    assert btn_inspect is not None
    btn_inspect.click()
    qapp.processEvents()
    assert creator_window.tabs.currentWidget() == creator_window.tab_analysis

    # Dedicated Ignore column (col 6) has a button
    ignore_container = creator_window.table_holes.cellWidget(0, 6)
    assert ignore_container is not None
    assert ignore_container.findChild(QPushButton) is not None

    # Manually resolving the move removes the row from Search Mode table
    creator_window.remove_resolved_hole_move(fen_e4, "c7c5", "c5")
    qapp.processEvents()
    assert creator_window.table_holes.rowCount() == 0



