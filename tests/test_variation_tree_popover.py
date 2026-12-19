import chess
import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtWidgets import QLabel

from opening_fenix.core.db.database import DatabaseManager
from opening_fenix.core.db.models import Base, Move, Position, RepertoireLevel, RepertoireMove
from opening_fenix.core.repertoire import RepertoireManager
from opening_fenix.core.services.tree_navigation_service import TreeNavigationService
from opening_fenix.core.services.variation_tree_builder import (
    build_variation_tree_data,
    format_level_counts,
    format_prio_pct,
)
from opening_fenix.core.translation import translator
from opening_fenix.core.utils import get_repertoire_db_path
from opening_fenix.gui.widgets.variation_tree_popover import (
    MiniChessBoardWidget,
    VariationTreePopover,
    _is_node_disabled,
)


def _norm(fen: str) -> str:
    return " ".join(fen.split()[:4])


def _play(board: chess.Board, *sans: str) -> str:
    b = board.copy()
    for s in sans:
        b.push_san(s)
    return _norm(b.fen())


def _build_3level_session(session):
    """Populates a rich 3-level + 2-level + 1-level repertoire in the given SQLAlchemy session."""
    for name, order, elo in (("Basis", 1, 1200), ("Haupt", 2, 1600), ("Profi", 3, 2000)):
        if not session.query(RepertoireLevel).filter_by(order=order).first():
            session.add(RepertoireLevel(name=name, order=order, target_elo=elo))

    # Reuse any already-existing positions in the session so fixture repos merge cleanly
    p_cache = {_norm(p.fen): p for p in session.query(Position).all()}

    b_start = chess.Board()

    def get_or_create_pos(board_obj: chess.Board, v1=None, v2=None, v3=None):
        nf = _norm(board_obj.fen())
        if nf not in p_cache:
            pos = Position(fen=nf, variation_1=v1, variation_2=v2, variation_3=v3)
            session.add(pos)
            session.flush()
            p_cache[nf] = pos
        else:
            pos = p_cache[nf]
            if v1 is not None:
                pos.variation_1 = v1
            if v2 is not None:
                pos.variation_2 = v2
            if v3 is not None:
                pos.variation_3 = v3
        return pos

    def add_line(moves_sans, prios, levels, active_flags=None, tags_at_idx=None):
        tags_at_idx = tags_at_idx or {}
        active_flags = active_flags or [True] * len(moves_sans)
        b = b_start.copy()
        curr = get_or_create_pos(b)
        for idx, san in enumerate(moves_sans):
            mv = b.parse_san(san)
            uci = mv.uci()
            b.push(mv)
            t = tags_at_idx.get(idx, {})
            nxt = get_or_create_pos(b, v1=t.get("v1"), v2=t.get("v2"), v3=t.get("v3"))
            existing = (
                session.query(Move)
                .filter_by(from_position_id=curr.id, uci=uci)
                .first()
            )
            if not existing:
                existing = Move(
                    from_position_id=curr.id,
                    to_position_id=nxt.id,
                    uci=uci,
                    san=san,
                    priority_score=prios[idx],
                )
                session.add(existing)
                session.flush()
                session.add(
                    RepertoireMove(
                        move_id=existing.id,
                        level=levels[idx],
                        is_active=active_flags[idx],
                    )
                )
            curr = nxt
        return p_cache

    # Branch 1 (3 levels): Sicilian -> Najdorf -> 6... e5 -> 7. Nb3 (plus 6... e6 and Dragon at v2)
    add_line(
        ["e4", "c5", "Nf3", "d6", "d4", "cxd4", "Nxd4", "Nf6", "Nc3", "a6", "Bg5", "e5", "Nb3"],
        [0.50, 0.25, 0.20, 0.16, 0.14, 0.14, 0.14, 0.12, 0.12, 0.08, 0.05, 0.048, 0.03],
        [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 2, 2, 3],
        tags_at_idx={
            1: {"v1": "Sicilian"},
            9: {"v2": "Najdorf"},
            11: {"v3": "6... e5"},
        },
    )
    add_line(
        ["e4", "c5", "Nf3", "d6", "d4", "cxd4", "Nxd4", "Nf6", "Nc3", "a6", "Be2", "e6"],
        [0.50, 0.25, 0.20, 0.16, 0.14, 0.14, 0.14, 0.12, 0.12, 0.08, 0.03, 0.025],
        [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 2],
        tags_at_idx={
            11: {"v3": "6... e6"},
        },
    )
    add_line(
        ["e4", "c5", "Nf3", "d6", "d4", "cxd4", "Nxd4", "Nf6", "Nc3", "g6"],
        [0.50, 0.25, 0.20, 0.16, 0.14, 0.14, 0.14, 0.12, 0.12, 0.04],
        [1, 1, 1, 1, 1, 1, 1, 1, 1, 2],
        tags_at_idx={9: {"v2": "Dragon"}},
    )

    # Branch 2 (2 levels): Italienisch -> 4.Le7
    add_line(
        ["e4", "e5", "Nf3", "Nc6", "Bc4", "Be7"],
        [0.50, 0.30, 0.25, 0.20, 0.15, 0.114],
        [1, 1, 1, 1, 1, 2],
        tags_at_idx={
            4: {"v1": "Italienisch"},
            5: {"v2": "4.Le7"},
        },
    )

    # Branch 3 (1 level leaf): Russisch
    add_line(
        ["e4", "e5", "Nf3", "Nf6"],
        [0.50, 0.30, 0.25, 0.062],
        [1, 1, 1, 1],
        tags_at_idx={3: {"v1": "Russisch"}},
    )

    # Branch 4 (inactive parent blocking descendant active move): Deactivated -> Sub
    add_line(
        ["d4", "d5"],
        [0.20, 0.05],
        [1, 1],
        active_flags=[False, True],
        tags_at_idx={1: {"v1": "Damengambit"}},
    )

    session.commit()
    return p_cache


def test_formatters():
    assert format_prio_pct(None) == "—"
    assert format_prio_pct(0.0) == "—"
    assert format_prio_pct(1.0) == "100%"
    assert format_prio_pct(0.048) == "4.8%"
    assert format_prio_pct(0.0045) == "0.45%"
    assert format_prio_pct(0.00001) == "<0.01%"
    assert format_level_counts([12, 16, 149]) == "12 / 16 / 149"
    assert format_level_counts([]) == "0"


def test_mini_chess_board_widget(qtbot):
    board_w = MiniChessBoardWidget()
    qtbot.addWidget(board_w)
    fixed_sz = board_w.size()
    assert fixed_sz.width() == fixed_sz.height()
    board_w.set_theme("Grün")
    board_w.set_flipped(True)
    assert board_w._flipped is True
    e4_fen = _play(chess.Board(), "e4")
    board_w.set_fen(e4_fen)
    assert board_w._fen == e4_fen
    board_w.set_fen("not-a-valid-fen")
    assert board_w.size() == fixed_sz
    board_w.show()
    qtbot.waitExposed(board_w)
    board_w.repaint()


def test_build_variation_tree_data_depths_and_counts():
    db = DatabaseManager(":memory:", base=Base)
    session = db.get_session()
    try:
        # 1-level repertoire
        b = chess.Board()
        p0 = Position(fen=_norm(b.fen()))
        b.push_san("e4")
        p1 = Position(fen=_norm(b.fen()), variation_1="King Pawn")
        session.add_all([p0, p1])
        session.flush()
        m1 = Move(from_position_id=p0.id, to_position_id=p1.id, uci="e2e4", san="e4", priority_score=0.5)
        session.add(m1)
        session.flush()
        session.add(RepertoireMove(move_id=m1.id, level=1, is_active=True))
        session.commit()

        d1 = build_variation_tree_data(session)
        assert d1["max_depth"] == 1
        assert d1["levels"] == [1]
        assert d1["nodes"][0]["name"] == "King Pawn"
        assert d1["nodes"][0]["level_counts"] == [1]

        # Add a level-2 v2 child -> max_depth == 2
        b.push_san("e5")
        p2 = Position(fen=_norm(b.fen()), variation_2="Open")
        session.add(p2)
        session.flush()
        m2 = Move(from_position_id=p1.id, to_position_id=p2.id, uci="e7e5", san="e5", priority_score=0.3)
        session.add(m2)
        session.flush()
        session.add(RepertoireMove(move_id=m2.id, level=1, is_active=True))
        session.commit()

        d2 = build_variation_tree_data(session)
        assert d2["max_depth"] == 2
        assert d2["nodes"][0]["level_counts"] == [2]
        assert d2["nodes"][0]["children"][0]["level_counts"] == [1]
    finally:
        session.close()
        db.close()


def test_build_variation_tree_data_cumulative_inactive_and_anchor_fens():
    db = DatabaseManager(":memory:", base=Base)
    session = db.get_session()
    try:
        _build_3level_session(session)
        data = build_variation_tree_data(session)

        assert data["max_depth"] == 3
        assert data["levels"] == [1, 2, 3]

        nodes_by_name = {n["name"]: n for n in data["nodes"]}
        assert set(nodes_by_name.keys()) == {"Sicilian", "Italienisch", "Russisch", "Damengambit"}

        # Exact anchor FENs: Sicilian -> 1.e4 c5, Najdorf -> 5... a6, 6... e5 -> 6... e5
        sicilian = nodes_by_name["Sicilian"]
        assert sicilian["fen"] == _play(chess.Board(), "e4", "c5")

        sic_children = {c["name"]: c for c in sicilian["children"]}
        najdorf = sic_children["Najdorf"]
        assert najdorf["fen"] == _play(
            chess.Board(), "e4", "c5", "Nf3", "d6", "d4", "cxd4", "Nxd4", "Nf6", "Nc3", "a6"
        )
        naj_children = {c["name"]: c for c in najdorf["children"]}
        assert naj_children["6... e5"]["fen"] == _play(
            chess.Board(), "e4", "c5", "Nf3", "d6", "d4", "cxd4", "Nxd4", "Nf6", "Nc3", "a6", "Bg5", "e5"
        )

        # Cumulative active move counts across White + Black moves:
        # Sicilian:
        # - L1 moves in Sicilian (c5..a6 = 9 moves, plus Be2 = 1 -> 10 moves)
        # - L2 adds Bg5 + e5 (in 6... e5) + e6 (in 6... e6) + g6 (in Dragon) = 14 moves
        # - L3 adds Nb3 (inherited into 6... e5) = 15 moves
        assert sicilian["level_counts"] == [10, 14, 15]
        assert najdorf["level_counts"] == [2, 5, 6]
        assert naj_children["6... e5"]["level_counts"] == [0, 1, 2]
        assert naj_children["6... e6"]["level_counts"] == [0, 1, 1]

        # Monotonicity on root & Damengambit blocked by inactive parent d4
        r_counts = data["root"]["level_counts"]
        assert r_counts[0] <= r_counts[1] <= r_counts[2]
        assert nodes_by_name["Damengambit"]["level_counts"] == [0, 0, 0]
    finally:
        session.close()
        db.close()


def test_build_variation_tree_data_multilingual_and_sonstiges():
    db = DatabaseManager(":memory:", base=Base)
    session = db.get_session()
    try:
        b = chess.Board()
        p0 = Position(fen=_norm(b.fen()))
        b.push_san("e4")
        p1 = Position(
            fen=_norm(b.fen()),
            variation_1='{"de": "Königsbauernspiel", "en": "King Pawn Game"}',
        )
        b.push_san("e5")
        p2 = Position(
            fen=_norm(b.fen()),
            variation_2='{"de": "Offen", "en": "Open"}',
        )
        b_misc = chess.Board()
        b_misc.push_san("c4")
        p_misc = Position(fen=_norm(b_misc.fen()), variation_2="Unclassified Sub")

        session.add_all([p0, p1, p2, p_misc])
        session.flush()
        m1 = Move(from_position_id=p0.id, to_position_id=p1.id, uci="e2e4", san="e4", priority_score=0.4)
        m2 = Move(from_position_id=p1.id, to_position_id=p2.id, uci="e7e5", san="e5", priority_score=0.3)
        m3 = Move(from_position_id=p0.id, to_position_id=p_misc.id, uci="c2c4", san="c4", priority_score=0.9)
        session.add_all([m1, m2, m3])
        session.commit()

        de_data = build_variation_tree_data(session, lang="de")
        assert de_data["nodes"][0]["name"] == "Königsbauernspiel"
        assert de_data["nodes"][0]["children"][0]["name"] == "Offen"
        assert de_data["nodes"][-1]["name"] == "Sonstiges"

        en_data = build_variation_tree_data(session, lang="en")
        assert en_data["nodes"][0]["name"] == "King Pawn Game"
        assert en_data["nodes"][0]["filter_name"] == "King Pawn Game"

        all_data = build_variation_tree_data(session, lang="all")
        assert "[DE] Königsbauernspiel" in all_data["nodes"][0]["name"]
        assert all_data["nodes"][0]["filter_name"] == '{"de": "Königsbauernspiel", "en": "King Pawn Game"}'
    finally:
        session.close()
        db.close()


def test_popover_fixed_geometry_adaptive_columns_and_interactions(qtbot):
    db = DatabaseManager(":memory:", base=Base)
    session = db.get_session()
    try:
        _build_3level_session(session)
        data_3 = build_variation_tree_data(session, lang="de")
    finally:
        session.close()
        db.close()

    pop = VariationTreePopover()
    qtbot.addWidget(pop)
    pop.set_board_appearance("Grün", True)
    pop.set_data(
        data_3,
        root_label="Start Position",
        active_path=("Sicilian", "Najdorf", "6... e5"),
    )
    pop.show()
    qtbot.waitExposed(pop)

    # Pre-selected 3-level path
    assert pop._num_cols == 3
    assert pop._col1_container.isVisible()
    assert pop._col2_container.isVisible()
    assert pop._lbl_prio_val.text() == "4.8%"
    assert pop._lbl_moves_val.text() == "0 / 1 / 2"

    # Zero-flash invariant: popover and mini-board sizes stay IDENTICAL across Root, v1, v2, v3
    locked_pop_size = pop.size()
    locked_board_size = pop.mini_board.size()

    # Hover Root
    pop._on_root_hovered()
    assert pop.size() == locked_pop_size
    assert pop.mini_board.size() == locked_board_size
    assert pop._lbl_prio_val.text() == "100%"

    # Hover 1-level leaf ("Russisch")
    russisch_row = next(i for i, n in enumerate(data_3["nodes"]) if n["name"] == "Russisch")
    pop._on_col_row_hovered(0, russisch_row, QPoint(0, 0))
    assert pop.size() == locked_pop_size
    assert pop.mini_board.size() == locked_board_size
    assert pop._col1.count() == 0
    assert pop._col2.count() == 0
    assert pop._lbl_prio_val.text() == "6.2%"

    # Hover 2-level branch ("Italienisch" -> "4.Le7")
    ital_row = next(i for i, n in enumerate(data_3["nodes"]) if n["name"] == "Italienisch")
    pop._on_col_row_hovered(0, ital_row, QPoint(0, 0))
    pop._on_col_row_hovered(1, 0, QPoint(0, 0))
    assert pop.size() == locked_pop_size
    assert pop.mini_board.size() == locked_board_size
    assert pop._lbl_prio_val.text() == "11.4%"

    # Ensure NO variation name label exists inside the preview pane
    preview_labels = pop._preview_pane.findChildren(QLabel)
    assert len(preview_labels) == 5  # Prio title/val + Moves title/val + status badge
    assert not any(
        "Sicilian" in lbl.text() or "Italienisch" in lbl.text() or "Russisch" in lbl.text()
        for lbl in preview_labels
    )

    # Keyboard navigation & Enter emission
    pop._apply_selection(0, 0)
    qtbot.keyClick(pop, Qt.Key.Key_Right)
    assert pop._active_col == 1
    qtbot.keyClick(pop, Qt.Key.Key_Left)
    assert pop._active_col == 0

    emitted = []
    pop.item_selected.connect(emitted.append)
    qtbot.keyClick(pop, Qt.Key.Key_Return)
    assert len(emitted) == 1
    assert emitted[0]["is_root"] is False
    assert not pop.isVisible()

    # Clicking Root emits is_root=True
    pop.set_data(data_3, root_label="Alle TestRepo")
    pop.show()
    qtbot.waitExposed(pop)
    pop._on_root_clicked()
    assert len(emitted) == 2
    assert emitted[1]["is_root"] is True

    # Adaptive 1-level & 2-level column counts
    pop.set_data({"max_depth": 1, "levels": [1], "root": {"fen": chess.STARTING_FEN, "priority": 1.0, "level_counts": [1]}, "nodes": [{"name": "OnlyV1", "raw_name": "OnlyV1", "filter_name": "OnlyV1", "level": 1, "fen": chess.STARTING_FEN, "priority": 0.5, "level_counts": [1], "children": []}]})
    pop.show()
    qtbot.waitExposed(pop)
    assert not pop._col1_container.isVisible()
    assert not pop._col2_container.isVisible()

    pop.set_data({"max_depth": 2, "levels": [1], "root": {"fen": chess.STARTING_FEN, "priority": 1.0, "level_counts": [2]}, "nodes": [{"name": "V1", "raw_name": "V1", "filter_name": "V1", "level": 1, "fen": chess.STARTING_FEN, "priority": 0.5, "level_counts": [2], "children": [{"name": "V2", "raw_name": "V2", "filter_name": "V2", "level": 2, "fen": chess.STARTING_FEN, "priority": 0.2, "level_counts": [1], "children": []}]}]})
    assert pop._col1_container.isVisible()
    assert not pop._col2_container.isVisible()
    pop.hide()


def test_creator_window_uses_variantenbaum_button_and_popover(creator_window, qapp, monkeypatch):
    win = creator_window
    assert not hasattr(win, "combo_structure")
    assert hasattr(win, "btn_structure")
    assert "Variantenbaum" in win.btn_structure.text() or "Opening Tree" in win.btn_structure.text()

    _build_3level_session(win.backend.session)
    win.backend.clear_cache()

    win.open_structure_popover()
    qapp.processEvents()
    pop = win._structure_popover
    assert pop.isVisible()
    assert pop._num_cols == 3

    jumped = []
    monkeypatch.setattr(win, "set_board_to_fen", lambda fen: jumped.append(fen))

    # Select Sicilian -> Najdorf -> 6... e5 (col 0 row 0, col 1 row 0, col 2 row 0)
    pop._apply_selection(0, 0)
    pop._apply_selection(1, 0)
    pop._on_col_row_clicked(2, 0)
    qapp.processEvents()

    assert len(jumped) == 1
    assert jumped[0] == _play(
        chess.Board(), "e4", "c5", "Nf3", "d6", "d4", "cxd4", "Nxd4", "Nf6", "Nc3", "a6", "Bg5", "e5"
    )
    # Button label stays Variantenbaum (never overwritten by breadcrumb)
    assert "Variantenbaum" in win.btn_structure.text() or "Opening Tree" in win.btn_structure.text()


def test_training_mode_variation_tree_and_v3_filter(mock_user_dir, qapp, monkeypatch):
    repo_name = "ThreeLevelRepo"
    db_path = get_repertoire_db_path(repo_name)
    db = DatabaseManager(db_path, base=Base)
    sess = db.get_session()
    _build_3level_session(sess)
    sess.close()
    db.close()

    mgr = RepertoireManager(profile_name="TestUser")
    mgr.set_active_repertoire(repo_name)
    try:
        # Cache invalidates on commit & get_variation_roots includes variation_3
        tree = mgr.get_variation_tree_data(lang="de")
        assert tree["max_depth"] == 3
        roots_v3 = mgr.nav.get_variation_roots("6... e5")
        assert len(roots_v3) == 1

        # Verify after_commit clears TreeNavigationService cache
        assert "de" in mgr.nav._variation_tree_data_cache
        mgr.repo_session.add(Position(fen=_play(chess.Board(), "g3"), variation_1="Benko"))
        mgr.repo_session.commit()
        assert "de" not in mgr.nav._variation_tree_data_cache
        tree_after = mgr.get_variation_tree_data(lang="de")
        assert any(n["name"] == "Benko" for n in tree_after["nodes"])

        # MainWindow integration for show_filter_menu + _on_filter_popover_selected
        from opening_fenix.gui.main_window import MainWindow
        monkeypatch.setattr(MainWindow, "play_sound", lambda *args: None)
        mw = MainWindow(profile_name="TestUser")
        mw.training_manager.set_repo_visibility(repo_name, True)
        mw.change_repertoire(repo_name)
        mw.show()
        qapp.processEvents()

        mw.show_filter_menu()
        qapp.processEvents()
        pop = mw._filter_popover
        assert pop.isVisible()
        assert pop._num_cols == 3

        # Pick 6... e5 (v3)
        pop._apply_selection(0, 0)
        pop._apply_selection(1, 0)
        pop._on_col_row_clicked(2, 0)
        qapp.processEvents()

        assert mw.active_variation_filter == "6... e5"

        # Open again -> pre-highlighted on 6... e5, click root ("Alle ThreeLevelRepo") -> clears filter
        pop._closed_at = 0.0
        mw.show_filter_menu()
        qapp.processEvents()
        assert pop._active_col == 2
        pop._on_root_clicked()
        qapp.processEvents()
        assert mw.active_variation_filter is None
        mw.close()
    finally:
        if mgr.repo_session:
            mgr.repo_session.close()
        if mgr.repo_db:
            mgr.repo_db.close()


def test_popover_disabled_variation_indicator_and_badge(qtbot):
    assert _is_node_disabled({"level_counts": [0, 0, 0]}) is True
    assert _is_node_disabled({"level_counts": []}) is True
    assert _is_node_disabled({"level_counts": [0, 1, 2]}) is False
    assert _is_node_disabled({"level_counts": [3, 3, 3]}) is False

    db = DatabaseManager(":memory:", base=Base)
    session = db.get_session()
    try:
        _build_3level_session(session)
        data_3 = build_variation_tree_data(session, lang="de")
    finally:
        session.close()
        db.close()

    pop = VariationTreePopover()
    qtbot.addWidget(pop)
    pop.set_data(data_3, root_label="Start Position")
    pop.show()
    qtbot.waitExposed(pop)

    locked_size = pop.size()

    # Root should never show the disabled badge
    assert not pop._lbl_status_badge.isVisible()

    # Hover active variation (Sicilian -> Najdorf -> 6... e5 has [0, 1, 2], active globally)
    sic_row = next(i for i, n in enumerate(data_3["nodes"]) if n["name"] == "Sicilian")
    pop._on_col_row_hovered(0, sic_row, QPoint(0, 0))
    assert not pop._lbl_status_badge.isVisible()

    # Hover globally disabled variation (Damengambit has [0, 0, 0])
    dg_row = next(i for i, n in enumerate(data_3["nodes"]) if n["name"] == "Damengambit")
    pop._on_col_row_hovered(0, dg_row, QPoint(0, 0))
    assert pop._lbl_moves_val.text() == "0 / 0 / 0"
    assert pop._lbl_status_badge.isVisible()
    assert pop.size() == locked_size
    pop.repaint()

    # Hovering back to an active variation hides the badge again
    russisch_row = next(i for i, n in enumerate(data_3["nodes"]) if n["name"] == "Russisch")
    pop._on_col_row_hovered(0, russisch_row, QPoint(0, 0))
    assert not pop._lbl_status_badge.isVisible()
    assert pop.size() == locked_size

