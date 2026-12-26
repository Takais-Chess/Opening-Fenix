import pytest
from PyQt6.QtCore import Qt
from opening_fenix.creator.creator_window import CreatorWindow

@pytest.fixture
def creator_window(qapp, mock_user_dir, sample_repertoire):
    """Fixture for CreatorWindow."""
    win = CreatorWindow(sample_repertoire)
    win.show()
    yield win
    win.close()

def test_overhaul_session_ui_flow(creator_window, qapp, monkeypatch):
    """Test the UI flow for starting and running an overhaul session."""
    # 1. Ensure Rep. Kontrolle tab is visible
    # By default, only DETAILS and ANALYSIS might be active
    if not any("KONTROLLE" in creator_window.tabs.tabText(i).upper() for i in range(creator_window.tabs.count())):
        widget, title = creator_window._all_tabs["KONTROLLE"]
        creator_window.tabs.addTab(widget, title)
    
    idx = -1
    for i in range(creator_window.tabs.count()):
        if "KONTROLLE" in creator_window.tabs.tabText(i).upper():
            idx = i
            break
    assert idx != -1
    creator_window.tabs.setCurrentIndex(idx)
    qapp.processEvents()
    
    # Fix: select a level first, otherwise toggle_overhaul_session returns early
    if creator_window.combo_overhaul_level.count() > 0:
        creator_window.combo_overhaul_level.setCurrentIndex(0)
    else:
        # Fallback if not populated for some reason
        creator_window.combo_overhaul_level.addItem("Test Level", userData=1)
        creator_window.combo_overhaul_level.setCurrentIndex(0)
    
    # 2. Start session
    # Initial state should be "Starten"
    assert "Starten" in creator_window.btn_overhaul_start.text()
    
    # Trigger start
    creator_window.toggle_overhaul_session()
    qapp.processEvents()
    
    # After start, overhaul_start should be set in the window
    assert creator_window.overhaul_start is not None
    
    # 3. Test progress bar (should be 0% initially)
    assert creator_window.pb_overhaul.value() >= 0
    
    # 4. Jump to next unchecked
    # We monkeypatch find_nearest_unreviewed to return a specific FEN
    test_fen = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq -"
    monkeypatch.setattr(creator_window.backend, "find_nearest_unreviewed", lambda *args, **kwargs: test_fen)
    
    creator_window.jump_to_next_unchecked()
    qapp.processEvents()
    
    # Current board should be at test_fen
    assert creator_window.board_widget.board.fen().startswith(test_fen)
    
    # 5. Mark reviewed
    # In the UI, mark_position_reviewed is a method of CreatorBackend
    creator_window.backend.mark_position_reviewed(test_fen)
    qapp.processEvents()
    
    # 6. Reset session
    # Mock confirmation box
    monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox.question", lambda *args, **kwargs: 16384) # Yes/Okay
    creator_window.reset_overhaul_session()
    qapp.processEvents()

def test_overhaul_filters(creator_window, qapp):
    """Test filtering in the overhaul tab."""
    # Ensure Rep. Kontrolle tab is visible
    if not any("KONTROLLE" in creator_window.tabs.tabText(i).upper() for i in range(creator_window.tabs.count())):
        widget, title = creator_window._all_tabs["KONTROLLE"]
        creator_window.tabs.addTab(widget, title)

    idx = -1
    for i in range(creator_window.tabs.count()):
        if "KONTROLLE" in creator_window.tabs.tabText(i).upper():
            idx = i
            break
    creator_window.tabs.setCurrentIndex(idx)
    qapp.processEvents()
    
    # Change level filter
    creator_window.combo_overhaul_level.setCurrentIndex(1)
    qapp.processEvents()
    
    # Change variation filter
    if creator_window.combo_overhaul_variation.count() > 1:
        creator_window.combo_overhaul_variation.setCurrentIndex(1)
        qapp.processEvents()
    
    # Verify UI reflects change
    assert creator_window.combo_overhaul_level.currentIndex() == 1


def test_overhaul_session_level_persistence(creator_window):
    """Test saving and loading overhaul session level in backend."""
    backend = creator_window.backend
    assert backend.get_overhaul_session_level() is None
    
    backend.save_overhaul_session_level(2)
    assert backend.get_overhaul_session_level() == 2
    
    backend.save_overhaul_session_level(None)
    assert backend.get_overhaul_session_level() is None


def test_repertoire_switch_isolates_sessions_and_levels(qapp, mock_user_dir):
    """Test that switching repertoires unloads session and preserves level settings per repertoire."""
    from opening_fenix.core.utils import get_repertoire_db_path
    from opening_fenix.core.db.database import DatabaseManager
    from opening_fenix.core.models import Base, RepertoireLevel, Position, Move, RepertoireMove
    import chess

    # 1. Setup RepoA and RepoB
    for r_name in ["RepoA", "RepoB"]:
        db_path = get_repertoire_db_path(r_name)
        db = DatabaseManager(db_path, base=Base)
        s = db.get_session()
        lvl1 = RepertoireLevel(name="Basics", order=1)
        lvl2 = RepertoireLevel(name="Deep Theory", order=2)
        s.add_all([lvl1, lvl2])
        p1 = Position(fen="rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR")
        p2 = Position(fen="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR")
        s.add_all([p1, p2])
        s.flush()
        m = Move(from_position_id=p1.id, to_position_id=p2.id, uci="e2e4", san="e4")
        s.add(m)
        s.flush()
        rm = RepertoireMove(move_id=m.id, level=1, is_active=True)
        s.add(rm)
        s.commit()
        db.close()

    # 2. Open Creator with RepoA
    win = CreatorWindow("RepoA")
    win.show()
    qapp.processEvents()

    # Ensure tab is active
    if not any("KONTROLLE" in win.tabs.tabText(i).upper() for i in range(win.tabs.count())):
        widget, title = win._all_tabs["KONTROLLE"]
        win.tabs.addTab(widget, title)
    for i in range(win.tabs.count()):
        if "KONTROLLE" in win.tabs.tabText(i).upper():
            win.tabs.setCurrentIndex(i)
            break
    qapp.processEvents()

    # In RepoA, select Level 1 (order 1)
    idx_lvl1 = -1
    for i in range(win.combo_overhaul_level.count()):
        if win.combo_overhaul_level.itemData(i) == 1:
            idx_lvl1 = i
            break
    assert idx_lvl1 != -1
    win.combo_overhaul_level.setCurrentIndex(idx_lvl1)
    qapp.processEvents()

    # Start session in RepoA with Level 1
    win.toggle_overhaul_session()
    qapp.processEvents()
    assert win.overhaul_active is True
    assert win.backend.get_overhaul_session_level() == 1
    assert win.combo_overhaul_level.isEnabled() is False

    # 3. Switch to RepoB (RepoB has NO active session)
    win.load_repertoire("RepoB")
    qapp.processEvents()

    # Verify session is NOT leaked into RepoB
    assert win.overhaul_active is False
    assert win.overhaul_start is None
    assert win.combo_overhaul_level.isEnabled() is True
    assert "Starten" in win.btn_overhaul_start.text()

    # In RepoB, user sets filter to Level 2 (Deep Theory)
    idx_lvl2 = -1
    for i in range(win.combo_overhaul_level.count()):
        if win.combo_overhaul_level.itemData(i) == 2:
            idx_lvl2 = i
            break
    assert idx_lvl2 != -1
    win.combo_overhaul_level.setCurrentIndex(idx_lvl2)
    qapp.processEvents()
    assert win.backend.get_meta("overhaul_selected_level") == "2"

    # 4. Switch back to RepoA
    win.load_repertoire("RepoA")
    qapp.processEvents()

    # Verify RepoA's session is restored and locked to Level 1
    assert win.overhaul_active is True
    assert win.overhaul_start is not None
    assert win.combo_overhaul_level.currentData() == 1
    assert win.combo_overhaul_level.isEnabled() is False
    assert "Fortsetzen" in win.btn_overhaul_start.text()

    win.close()


def test_overhaul_variation_persists_across_restart_and_localizes_json(qapp, mock_user_dir):
    """Variation dropdown must display localized names (not raw JSON) and remember selection after restart."""
    import json
    import chess
    from opening_fenix.core.utils import get_repertoire_db_path
    from opening_fenix.core.db.database import DatabaseManager
    from opening_fenix.core.models import RepertoireLevel, Position, Move, RepertoireMove

    repo_name = "VarPersistRepo"
    db_path = get_repertoire_db_path(repo_name)
    db = DatabaseManager(db_path)
    sess = db.get_session()
    sess.add(RepertoireLevel(order=1, name="Basics", target_elo=1600))
    b0 = chess.Board()
    b1 = chess.Board()
    b1.push_san("e4")
    p0 = Position(fen=" ".join(b0.fen().split()[:4]))
    p1 = Position(
        fen=" ".join(b1.fen().split()[:4]),
        variation_1=json.dumps({"en": "Owen Defence", "de": "Owen-Verteidigung"}),
        cached_v1=json.dumps({"en": "Owen Defence", "de": "Owen-Verteidigung"}),
    )
    sess.add_all([p0, p1])
    sess.flush()
    m1 = Move(from_position_id=p0.id, to_position_id=p1.id, uci="e2e4", san="e4")
    sess.add(m1)
    sess.flush()
    sess.add(RepertoireMove(move_id=m1.id, level=1, is_active=True))
    sess.commit()
    sess.close()
    db.close()

    # 1. Open window, verify clean localized variation name (not raw JSON), select it & start session
    win1 = CreatorWindow(repo_name)
    win1.show()
    qapp.processEvents()

    var_texts = [win1.combo_overhaul_variation.itemText(i) for i in range(win1.combo_overhaul_variation.count())]
    assert not any("{" in t for t in var_texts), f"Raw JSON leaked into dropdown: {var_texts}"
    assert len(var_texts) >= 2

    win1.combo_overhaul_variation.setCurrentIndex(1)
    qapp.processEvents()
    chosen_var = win1.combo_overhaul_variation.currentData()
    assert chosen_var is not None

    win1.toggle_overhaul_session()
    qapp.processEvents()
    assert win1.overhaul_active is True
    win1.close()

    # 2. Simulate program restart with a brand new CreatorWindow instance
    win2 = CreatorWindow(repo_name)
    win2.show()
    qapp.processEvents()

    assert win2.overhaul_active is True
    assert win2.overhaul_paused is True
    assert win2.combo_overhaul_variation.currentData() == chosen_var
    assert win2.combo_overhaul_variation.currentIndex() == 1
    win2.close()


def test_overhaul_breakdown_remaining_and_pos_badge(qapp, mock_user_dir):
    """Breakdown card, remaining count, and current-position reviewed pill update accurately."""
    import json
    import chess
    from opening_fenix.core.utils import get_repertoire_db_path
    from opening_fenix.core.db.database import DatabaseManager
    from opening_fenix.core.models import RepertoireLevel, Position, Move, RepertoireMove

    repo_name = "BreakdownRepo"
    db_path = get_repertoire_db_path(repo_name)
    db = DatabaseManager(db_path)
    sess = db.get_session()
    sess.add(RepertoireLevel(order=1, name="Basics", target_elo=1600))
    b0 = chess.Board()
    b1 = chess.Board()
    b1.push_san("e4")
    b2a = b1.copy(); b2a.push_san("c5")
    b2b = b1.copy(); b2b.push_san("e6")

    p0 = Position(fen=" ".join(b0.fen().split()[:4]))
    p1 = Position(fen=" ".join(b1.fen().split()[:4]))
    p2a = Position(
        fen=" ".join(b2a.fen().split()[:4]),
        variation_1=json.dumps({"en": "Sicilian", "de": "Sizilianisch"}),
        cached_v1=json.dumps({"en": "Sicilian", "de": "Sizilianisch"}),
    )
    p2b = Position(
        fen=" ".join(b2b.fen().split()[:4]),
        variation_1=json.dumps({"en": "French", "de": "Französisch"}),
        cached_v1=json.dumps({"en": "French", "de": "Französisch"}),
    )
    sess.add_all([p0, p1, p2a, p2b])
    sess.flush()

    m1 = Move(from_position_id=p0.id, to_position_id=p1.id, uci="e2e4", san="e4")
    m2a = Move(from_position_id=p1.id, to_position_id=p2a.id, uci="c7c5", san="c5")
    m2b = Move(from_position_id=p1.id, to_position_id=p2b.id, uci="e7e6", san="e6")
    sess.add_all([m1, m2a, m2b])
    sess.flush()
    sess.add_all([
        RepertoireMove(move_id=m1.id, level=1, is_active=True),
        RepertoireMove(move_id=m2a.id, level=1, is_active=True),
        RepertoireMove(move_id=m2b.id, level=1, is_active=True),
    ])
    sess.commit()
    sess.close()
    db.close()

    win = CreatorWindow(repo_name)
    win.show()
    qapp.processEvents()

    # Backend breakdown returns localized variation names (no raw JSON)
    bd = win.backend.get_overhaul_variation_breakdown(level=1, variation_filter=None, session_start=None, lang="en")
    names = [entry["name"] for entry in bd]
    assert "Sicilian" in names and "French" in names
    assert not any("{" in n for n in names)

    # Idle: breakdown card is visible and clicking a row filters the variation combo
    assert win.overhaul_breakdown_card.isVisibleTo(win.tab_kontrolle) is True
    sicilian_filter = next(e["filter"] for e in bd if e["name"] == "Sicilian")
    win._on_overhaul_breakdown_row_clicked(sicilian_filter)
    qapp.processEvents()
    assert win.combo_overhaul_variation.currentData() == sicilian_filter

    # Selecting a localized multilingual JSON variation must return > 0 positions (not 0)
    checked_v, total_v = win.backend.get_overhaul_stats(level=1, variation_filter=sicilian_filter)
    assert total_v >= 1, f"Expected >= 1 position for localized variation {sicilian_filter}, got {total_v}"
    assert "0 / 0" not in win.lbl_overhaul_count.text()

    # Reset to All Variations and start session -> remaining count & pos status badge appear
    win.combo_overhaul_variation.setCurrentIndex(0)
    qapp.processEvents()
    win.toggle_overhaul_session()
    qapp.processEvents()

    assert win.lbl_overhaul_left.isVisibleTo(win.overhaul_status_card) is True
    assert win.lbl_overhaul_pos_status.isVisibleTo(win.overhaul_status_card) is True
    assert win.combo_overhaul_level.isEnabled() is False
    assert win.combo_overhaul_variation.isEnabled() is False
    win.close()


def test_overhaul_combos_ignore_wheel_events(creator_window, qapp):
    """Prüf-Level and Variante combos in Rep. Kontrolle must ignore mouse-wheel events."""
    from PyQt6.QtCore import QPoint, QPointF
    from PyQt6.QtGui import QWheelEvent
    from opening_fenix.gui.widgets.controls import NoWheelComboBox

    for combo in (creator_window.combo_overhaul_level, creator_window.combo_overhaul_variation):
        assert isinstance(combo, NoWheelComboBox)
        while combo.count() < 2:
            combo.addItem(f"Extra {combo.count()}", userData=f"extra_{combo.count()}")
        combo.setCurrentIndex(0)
        qapp.processEvents()

        event = QWheelEvent(
            QPointF(5, 5),
            QPointF(5, 5),
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        combo.wheelEvent(event)
        qapp.processEvents()
        assert event.isAccepted() is False
        assert combo.currentIndex() == 0

