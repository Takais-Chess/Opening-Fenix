import pytest
import chess
from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QColor
from opening_fenix.core.utils import (
    parse_chessbase_annotations, clean_chessbase_annotations,
    serialize_chessbase_annotations, update_comment_with_annotations,
    CHESSBASE_COLOR_MAP, COLOR_TO_CHESSBASE_CODE
)
from opening_fenix.gui.widgets.board_widget import (
    ChessBoardWidget, USER_ARROW_COLORS, USER_HIGHLIGHT_COLORS
)


@pytest.fixture
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


@pytest.fixture
def board_widget(qapp):
    widget = ChessBoardWidget()
    widget.resize(600, 600)
    yield widget
    widget.close()


def test_parse_user_screenshot_csl():
    """Test the exact case from the user's screenshot: [%csl Re5]."""
    comment = "[%csl Re5]"
    parsed = parse_chessbase_annotations(comment)
    assert parsed["clean_text"] == ""
    assert len(parsed["highlights"]) == 1
    sq, color = parsed["highlights"][0]
    assert sq == chess.E5
    assert color == "red"
    assert len(parsed["arrows"]) == 0


def test_parse_multiple_csl_and_cal():
    """Test parsing multiple squares and arrows with different colors."""
    comment = "[%csl Re5,Gd4,Yf3,Bc6] [%cal Ge2e4,Re7e5,Yg1f3,Bb1c3] Strong central control."
    parsed = parse_chessbase_annotations(comment)
    
    assert parsed["clean_text"] == "Strong central control."
    
    # Check highlights
    hl_dict = {sq: col for sq, col in parsed["highlights"]}
    assert hl_dict[chess.E5] == "red"
    assert hl_dict[chess.D4] == "green"
    assert hl_dict[chess.F3] == "yellow"
    assert hl_dict[chess.C6] == "blue"
    
    # Check arrows
    arr_dict = {(f, t): col for f, t, col in parsed["arrows"]}
    assert arr_dict[(chess.E2, chess.E4)] == "green"
    assert arr_dict[(chess.E7, chess.E5)] == "red"
    assert arr_dict[(chess.G1, chess.F3)] == "yellow"
    assert arr_dict[(chess.B1, chess.C3)] == "blue"


def test_clean_chessbase_annotations():
    """Test that [%csl ...] and [%cal ...] tags are cleanly stripped from user text."""
    raw = "[%csl Re5] [%cal Ge2e4]\nImportant position!\n[%csl Gd5] Watch out for d5."
    clean = clean_chessbase_annotations(raw)
    assert "[%csl" not in clean
    assert "[%cal" not in clean
    assert "Important position!\nWatch out for d5." in clean


def test_clean_drawing_annotations_user_screenshot():
    """Test the exact case from the user's screenshot with multiple drawing tags and [%alt ...]."""
    raw_only_drawings = "[%cal Rh4h5,Ge7g6,Ge4e5][%csl Rd6,Rf6,Gh5][%alt Na3]"
    clean_empty = clean_chessbase_annotations(raw_only_drawings)
    assert clean_empty == ""

    raw_with_text = "[%cal Rh4h5,Ge7g6,Ge4e5][%csl Rd6,Rf6,Gh5][%alt Na3] Attacking the king."
    clean_text = clean_chessbase_annotations(raw_with_text)
    assert clean_text == "Attacking the king."
    assert "[%cal" not in clean_text
    assert "[%csl" not in clean_text
    assert "[%alt" not in clean_text


def test_serialize_annotations():
    """Test serializing highlights and arrows into standard ChessBase PGN format."""
    highlights = {chess.E5: "red", chess.D4: "green"}
    arrows = {(chess.E2, chess.E4): "green", (chess.G1, chess.F3): "yellow"}
    
    tag_str = serialize_chessbase_annotations(arrows, highlights, clean_text="White has an advantage.")
    assert "[%csl Gd4,Re5]" in tag_str
    assert "[%cal Ge2e4,Yg1f3]" in tag_str
    assert "White has an advantage." in tag_str


def test_roundtrip_annotations():
    """Test round-trip fidelity: parse -> serialize -> parse."""
    original = "[%csl Gd4,Re5] [%cal Ge2e4,Yg1f3] Good square for the knight."
    p1 = parse_chessbase_annotations(original)
    serialized = serialize_chessbase_annotations(
        arrows={(f, t): col for f, t, col in p1["arrows"]},
        highlights={sq: col for sq, col in p1["highlights"]},
        clean_text=p1["clean_text"]
    )
    p2 = parse_chessbase_annotations(serialized)
    
    assert p1["highlights"] == p2["highlights"]
    assert p1["arrows"] == p2["arrows"]
    assert p1["clean_text"] == p2["clean_text"]


def test_board_widget_load_user_drawings_from_comment(board_widget):
    """Test that board_widget retroactively loads [%csl ...] and [%cal ...] tags."""
    comment = "[%csl Re5] [%cal Ge2e4] Critical juncture."
    board_widget.load_user_drawings_from_comment(comment)
    
    assert chess.E5 in board_widget.user_highlights
    assert board_widget.user_highlights[chess.E5] == USER_HIGHLIGHT_COLORS["red"]
    
    assert (chess.E2, chess.E4) in board_widget.user_arrows
    assert board_widget.user_arrows[(chess.E2, chess.E4)] == USER_ARROW_COLORS["green"]
    
    # Check serialization from board
    tags = board_widget.get_chessbase_annotation_tags()
    assert "[%csl Re5]" in tags
    assert "[%cal Ge2e4]" in tags


def test_board_widget_drawings_changed_signal(board_widget):
    """Test that board_widget emits drawings_changed when annotations change."""
    signal_fired = []
    board_widget.drawings_changed.connect(lambda: signal_fired.append(True))
    
    board_widget.add_user_arrow(chess.E2, chess.E4, "green")
    assert len(signal_fired) == 1
    
    board_widget.add_user_highlight(chess.E5, "red")
    assert len(signal_fired) == 2
    
    board_widget.remove_user_arrow(chess.E2, chess.E4)
    assert len(signal_fired) == 3
    
    board_widget.clear_user_drawings()
    assert len(signal_fired) == 4


def test_update_comment_with_annotations_multilingual():
    """Test updating multilingual JSON comments with new board drawings."""
    multilingual_json = '{"de": "[%csl Re5] Alter Text", "en": "[%csl Re5] Old text"}'
    new_arrows = {(chess.D2, chess.D4): "green"}
    new_highlights = {chess.D5: "yellow"}
    
    updated = update_comment_with_annotations(multilingual_json, new_arrows, new_highlights)
    assert "[%csl Yd5]" in updated
    assert "[%cal Gd2d4]" in updated
    assert "Alter Text" in updated
    assert "Old text" in updated


def test_trainer_variation_end_drawings_reveal(board_widget):
    """Test that Trainer reveals drawings from concluding position at variation end."""
    from unittest.mock import MagicMock
    from opening_fenix.gui.main_window import MainWindow
    
    # Create mock MainWindow instance
    main_win = MagicMock(spec=MainWindow)
    main_win.board_widget = board_widget
    main_win.training_manager = None
    
    # Bind the actual methods to mock instance
    main_win._get_move_position_comment = MainWindow._get_move_position_comment.__get__(main_win, MainWindow)
    main_win._reveal_variation_end_drawings = MainWindow._reveal_variation_end_drawings.__get__(main_win, MainWindow)
    
    # Mock last move with concluding position comment
    mock_move = MagicMock()
    mock_move.to_position = MagicMock()
    mock_move.to_position.comment = "[%csl Gc4][%cal Ge2e4] End of line conclusion"
    mock_move.comment = None
    
    # Ensure board starts clean
    board_widget.clear_user_drawings()
    assert len(board_widget.user_arrows) == 0
    assert len(board_widget.user_highlights) == 0
    
    # Trigger variation end drawings reveal
    main_win._reveal_variation_end_drawings(mock_move)
    
    assert (chess.E2, chess.E4) in board_widget.user_arrows
    assert chess.C4 in board_widget.user_highlights


def test_trainer_variation_end_drawings_with_cached_move(board_widget):
    """Regression test: _CachedMove carries to_position so variation-end arrows work in real training."""
    from unittest.mock import MagicMock
    from opening_fenix.core.services.training_service import _CachedMove, _CachedPosition
    from opening_fenix.gui.main_window import MainWindow

    from_pos = _CachedPosition(1, chess.STARTING_FEN, None, None, None, None, None, None, None, None)
    to_pos = _CachedPosition(
        2,
        "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
        '{"de": "Endkommentar", "en": "[%cal Ge4d5,Re4f5][%csl Yd5] Final idea"}',
        None, None, None, None, None, None, None,
    )
    cached_move = _CachedMove(
        id=10,
        from_position_id=1,
        to_position_id=2,
        uci="e2e4",
        san="e4",
        priority_score=1.0,
        nag=None,
        from_position=from_pos,
        to_position=to_pos,
    )

    main_win = MagicMock(spec=MainWindow)
    main_win.board_widget = board_widget
    main_win.training_manager = None
    main_win._get_move_position_comment = MainWindow._get_move_position_comment.__get__(main_win, MainWindow)
    main_win._reveal_variation_end_drawings = MainWindow._reveal_variation_end_drawings.__get__(main_win, MainWindow)

    board_widget.clear_user_drawings()
    main_win._reveal_variation_end_drawings(cached_move)

    assert (chess.E4, chess.D5) in board_widget.user_arrows
    assert (chess.E4, chess.F5) in board_widget.user_arrows
    assert chess.D5 in board_widget.user_highlights


def test_trainer_learning_mode_shows_current_board_drawings_and_due_mode_hides_them(board_widget):
    """Learning new moves ('new') shows drawings for the current board position (from_position) only;
    training learned moves ('due') hides them mid-line."""
    from unittest.mock import MagicMock
    from opening_fenix.core.services.training_service import _CachedMove, _CachedPosition
    from opening_fenix.gui.main_window import MainWindow

    from_pos_with_drawings = _CachedPosition(
        1,
        "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3",
        "[%cal Rc6e5][%csl Ye5] Black defends e5",
        None, None, None, None, None, None, None,
    )
    from_pos_no_drawings = _CachedPosition(
        4,
        "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3",
        "Plain comment without arrows",
        None, None, None, None, None, None, None,
    )
    to_pos_with_drawings = _CachedPosition(
        2,
        "r1bqkbnr/pppp1ppp/2n5/1B2p3/4P3/5N2/PPPP1PPP/RNBQK2R b KQkq - 3 3",
        "[%cal Gb5c6][%csl Gd4] Pinning the knight",
        None, None, None, None, None, None, None,
    )
    move_both_have_drawings = _CachedMove(
        id=20, from_position_id=1, to_position_id=2,
        uci="f1b5", san="Bb5", priority_score=1.0, nag=None,
        from_position=from_pos_with_drawings, to_position=to_pos_with_drawings,
    )
    move_only_to_has_drawings = _CachedMove(
        id=21, from_position_id=4, to_position_id=2,
        uci="f1b5", san="Bb5", priority_score=1.0, nag=None,
        from_position=from_pos_no_drawings, to_position=to_pos_with_drawings,
    )

    main_win = MagicMock(spec=MainWindow)
    main_win.board_widget = board_widget
    main_win.training_manager = None
    main_win.active_variation_filter = None
    main_win._cached_anim_history = None
    main_win._get_move_position_comment = MainWindow._get_move_position_comment.__get__(main_win, MainWindow)
    main_win._reveal_learning_move_drawings = MainWindow._reveal_learning_move_drawings.__get__(main_win, MainWindow)
    main_win.finalize_animation_state = MainWindow.finalize_animation_state.__get__(main_win, MainWindow)

    # 1. Learning new moves ('new'): shows current on-the-board position (from_position) drawings ONLY, not to_position
    board_widget.set_fen(from_pos_with_drawings.fen)
    main_win.training_mode = 'new'
    main_win.current_move_obj = move_both_have_drawings
    main_win.finalize_animation_state()

    assert board_widget.solution_arrow == chess.Move.from_uci("f1b5")
    assert (chess.C6, chess.E5) in board_widget.user_arrows
    assert chess.E5 in board_widget.user_highlights
    assert (chess.B5, chess.C6) not in board_widget.user_arrows
    assert chess.D4 not in board_widget.user_highlights

    # Smoke-test rendering with solution square highlight, ghost piece, white-haloed arrow, and dimmed Creator arrows
    pixmap = board_widget.grab()
    assert not pixmap.isNull()

    # 2. Learning new moves ('new'): if current on-the-board position has no drawings, do NOT show to_position's drawings
    main_win.current_move_obj = move_only_to_has_drawings
    main_win.finalize_animation_state()

    assert board_widget.solution_arrow == chess.Move.from_uci("f1b5")
    assert len(board_widget.user_arrows) == 0
    assert len(board_widget.user_highlights) == 0

    # 3. Training learned moves ('due'): hides Creator drawings mid-line so answers are not spoiled
    main_win.training_mode = 'due'
    main_win.current_move_obj = move_both_have_drawings
    main_win.finalize_animation_state()

    assert board_widget.solution_arrow is None
    assert len(board_widget.user_arrows) == 0
    assert len(board_widget.user_highlights) == 0


def test_solution_arrow_custom_style_and_preview_widget(board_widget):
    """Test custom color, thickness, opacity (0-100), white outline toggle, and synced Creator arrow in SolutionArrowPreviewWidget."""
    from opening_fenix.gui.dialogs.unified_settings_dialog import SolutionArrowPreviewWidget
    from opening_fenix.gui.widgets.board_widget import drawing_thickness_to_scale, ARROW_STYLE_CHOICES

    # Verify fresh board defaults match user-chosen standard preset
    assert board_widget.solution_arrow_color.name().upper() == "#81CDFF"
    assert board_widget.solution_arrow_thickness == 50
    assert board_widget.solution_arrow_opacity == 90
    assert board_widget.solution_arrow_outline is True
    assert board_widget.solution_arrow_style == "lichess"
    assert board_widget.drawing_palette == "modern"
    assert board_widget.drawing_highlight_style == "frame"
    assert board_widget.drawing_frame_fill_enabled is False
    assert board_widget.drawing_frame_fill_opacity == 15
    assert board_widget.drawing_arrow_thickness == 7
    assert board_widget.drawing_arrow_style == "lichess"
    assert round(drawing_thickness_to_scale(board_widget.drawing_arrow_thickness) * 100) == 70
    assert board_widget.drawing_arrow_opacity == 100
    assert board_widget.drawing_highlight_opacity == 100

    board_widget.set_fen(chess.STARTING_FEN)
    board_widget.solution_arrow = chess.Move.from_uci("e2e4")

    # Apply custom style including thickness and all arrow shape styles
    for st in ARROW_STYLE_CHOICES:
        board_widget.set_solution_arrow_style(color="#FF00AA", opacity=45, outline=False, thickness=75, style=st)
        assert board_widget.solution_arrow_style == st
        assert not board_widget.grab().isNull()
    assert board_widget.solution_arrow_color.name().upper() == "#FF00AA"
    assert board_widget.solution_arrow_opacity == 45
    assert board_widget.solution_arrow_outline is False
    assert board_widget.solution_arrow_thickness == 75
    assert not board_widget.grab().isNull()

    # Opacity clamping & 0% (hidden arrow, ghost piece only)
    board_widget.set_solution_arrow_style(opacity=-10)
    assert board_widget.solution_arrow_opacity == 0
    assert not board_widget.grab().isNull()

    board_widget.set_solution_arrow_style(opacity=150, outline=True, color="not-a-color", thickness="bold")
    assert board_widget.solution_arrow_opacity == 100
    assert board_widget.solution_arrow_outline is True
    assert board_widget.solution_arrow_color.name().upper() == "#81CDFF"
    assert board_widget.solution_arrow_thickness == 75

    # Live preview widget renders cleanly across state & synced Creator arrow updates
    preview = SolutionArrowPreviewWidget(
        theme_key="Grün (Turnier)",
        arrow_color="#9333EA",
        arrow_opacity=75,
        arrow_outline=True,
        arrow_thickness=65,
        creator_palette="lichess",
        creator_arrow_opacity=70,
        creator_arrow_thickness=35,
    )
    assert preview.arrow_thickness == 65
    assert preview.creator_palette == "lichess"
    assert preview.creator_arrow_opacity == 70
    assert preview.creator_arrow_thickness == 35
    assert not preview.grab().isNull()

    preview.set_preview_state(
        arrow_color="#E11D48",
        arrow_opacity=0,
        arrow_outline=False,
        arrow_thickness=85,
        creator_palette="custom",
        creator_custom_colors={"green": "#10B981"},
        creator_arrow_opacity=95,
        creator_arrow_thickness=80,
    )
    assert preview.creator_palette == "custom"
    assert preview.creator_custom_colors["green"] == "#10B981"
    assert preview.creator_arrow_opacity == 95
    assert preview.creator_arrow_thickness == 80
    assert not preview.grab().isNull()
    preview.close()


def test_creator_drawing_style_options_and_dynamic_keybindings(board_widget):
    """Test palette, custom colors, highlight styles, separate opacities, non-linear thickness slider, and preview."""
    from opening_fenix.gui.widgets.board_widget import (
        get_drawing_keybindings, format_drawing_shortcut, DRAWING_PALETTES,
        drawing_thickness_to_scale,
    )
    from opening_fenix.gui.dialogs.unified_settings_dialog import CreatorDrawingsPreviewWidget

    board_widget.set_fen(chess.STARTING_FEN)
    board_widget.load_user_drawings_from_comment("[%csl Re5,Yd4] [%cal Ge2e4,Bb1c3]")

    for pal in list(DRAWING_PALETTES.keys()) + ["custom"]:
        for hl_style in ("circle", "fill", "frame"):
            arr_st = ("lichess", "chessbase", "chevron", "hollow")[hash(pal + hl_style) % 4]
            board_widget.set_drawing_style(
                palette=pal,
                custom_colors={"green": "#10B981", "red": "#E11D48", "yellow": "#FACC15", "blue": "#0EA5E9", "orange": "#FB923C"},
                highlight_style=hl_style,
                frame_fill_enabled=(hl_style == "frame"),
                frame_fill_opacity=35,
                arrow_opacity=70,
                highlight_opacity=55,
                arrow_thickness="bold",  # Legacy string -> 75
                arrow_style=arr_st,
            )
            assert board_widget.drawing_arrow_style == arr_st
            assert board_widget.drawing_palette == pal
            assert board_widget.drawing_highlight_style == hl_style
            assert board_widget.drawing_frame_fill_enabled is (hl_style == "frame")
            assert board_widget.drawing_frame_fill_opacity == 35
            assert board_widget.drawing_arrow_opacity == 70
            assert board_widget.drawing_highlight_opacity == 55
            assert board_widget.drawing_arrow_thickness == 75
            assert not board_widget.grab().isNull()

    # Non-linear thickness curve: center=1.0, finer near 50 than at extremes
    s0 = drawing_thickness_to_scale(0)
    s25 = drawing_thickness_to_scale(25)
    s50 = drawing_thickness_to_scale(50)
    s75 = drawing_thickness_to_scale(75)
    s100 = drawing_thickness_to_scale(100)
    assert abs(s50 - 1.0) < 1e-6
    assert s0 < s25 < s50 < s75 < s100
    assert (s100 - s75) > (s75 - s50)  # Faster acceleration toward extremes

    # Dynamic keybinding formatting (ready for future Keybindings Settings menu)
    default_kb = get_drawing_keybindings()
    assert format_drawing_shortcut(default_kb["green"], lang="en") == "Right-Click"
    assert format_drawing_shortcut(default_kb["yellow"], lang="de") == "Strg + Rechtsklick"
    custom_kb = get_drawing_keybindings({"red": ["Shift", "Ctrl"]})
    assert format_drawing_shortcut(custom_kb["red"], lang="en") == "Shift + Ctrl + Right-Click"

    # 5x3 preview widget renders all 5 colors (arrows + square highlights) cleanly
    preview = CreatorDrawingsPreviewWidget(
        theme_key="Braun (Klassisch)",
        palette="custom",
        custom_colors={"green": "#00FFAA", "red": "#FF0055", "yellow": "#FFEE00", "blue": "#0088FF", "orange": "#FF8800"},
        highlight_style="fill",
        arrow_opacity=75,
        highlight_opacity=60,
        arrow_thickness=65,
    )
    assert not preview.grab().isNull()
    preview.set_preview_state(palette="colorblind", highlight_style="frame", arrow_thickness=90)
    assert not preview.grab().isNull()
    preview.close()


def test_combine_comments_drawing_only_no_orphan_pipes():
    """Regression test: merging multiple drawing-only comments must not produce '| | | |'."""
    from opening_fenix.core.utils import combine_comments, get_multilingual_comment_dict

    fragments = [
        "[%cal Rb7d5,Rd5f7,Rf7b7][%csl Rb7,Gc6,Gd5,Ge6,Rf7]",
        "[%cal Gb7d5,Rd5f7,Gf7b7,Gf7d5][%csl Gb7,Gc6,Gd5,Ge6,Gf7]",
        "[%cal Gb7d5,Gf7d5][%csl Gf7,Ge6,Gd5,Gc6,Gb7]",
        "[%cal Gb7d5,Gf7d5][%csl Gc6,Gd5,Ge6,Gb7,Gf7]",
        "[%cal Gb7d5,Gf7d5][%csl Gb7,Gc6,Gd5,Ge6,Gf7]",
    ]
    merged = ""
    for frag in fragments:
        merged = combine_comments(merged, frag, default_lang="en")

    en_val = get_multilingual_comment_dict(merged, default_lang="en")["en"]
    assert "|" not in en_val
    parsed = parse_chessbase_annotations(en_val)
    assert parsed["clean_text"] == ""
    assert (chess.B7, chess.D5) in {(f, t) for f, t, _ in parsed["arrows"]}
    assert (chess.F7, chess.D5) in {(f, t) for f, t, _ in parsed["arrows"]}
    assert chess.D5 in {sq for sq, _ in parsed["highlights"]}


def test_combine_comments_text_plus_drawing_only_and_dedup():
    """Merging text+drawings with drawing-only or identical text+different drawings avoids stray pipes/duplicates."""
    from opening_fenix.core.utils import combine_comments, get_multilingual_comment_dict

    c1 = "[%cal Gb2b4]Restricting the bishop."
    c2 = "[%cal Gb2b4,Ga2a4]"
    merged = combine_comments(c1, c2, default_lang="en")
    en_val = get_multilingual_comment_dict(merged, default_lang="en")["en"]
    assert "|" not in en_val
    parsed = parse_chessbase_annotations(en_val)
    assert parsed["clean_text"] == "Restricting the bishop."
    assert {(f, t) for f, t, _ in parsed["arrows"]} == {(chess.B2, chess.B4), (chess.A2, chess.A4)}

    # Identical text with different arrows must not duplicate prose
    c3 = "[%cal Ge2e4]Good move."
    c4 = "[%cal Gg1f3]Good move."
    merged2 = combine_comments(c3, c4, default_lang="en")
    en_val2 = get_multilingual_comment_dict(merged2, default_lang="en")["en"]
    parsed2 = parse_chessbase_annotations(en_val2)
    assert parsed2["clean_text"] == "Good move."
    assert {(f, t) for f, t, _ in parsed2["arrows"]} == {(chess.E2, chess.E4), (chess.G1, chess.F3)}


def test_clean_chessbase_annotations_strips_legacy_orphan_pipes_preserves_tables():
    """Legacy DB comments with '[%cal ...] | [%cal ...]' clean to '' while Markdown tables stay intact."""
    legacy_only = "[%cal Rb7d5][%csl Rb7] | [%cal Gb7d5] | [%cal Gf7d5] | [%csl Gd5] | [%csl Ge6]"
    assert clean_chessbase_annotations(legacy_only) == ""

    legacy_trailing = "[%cal Gb2b4]Transposed to main line. | [%cal Gb2b4,Ga2a4]"
    assert clean_chessbase_annotations(legacy_trailing) == "Transposed to main line."

    legacy_pipes_only = "| | | |"
    assert clean_chessbase_annotations(legacy_pipes_only) == ""

    md_table = "[%cal Ge2e4]\n| Move | Eval |\n| --- | --- |\n| e4 | +0.3 |"
    assert clean_chessbase_annotations(md_table) == "| Move | Eval |\n| --- | --- |\n| e4 | +0.3 |"



