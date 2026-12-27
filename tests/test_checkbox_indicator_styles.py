import os
import re
from types import SimpleNamespace
import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QBrush, QColor, QFont
from PyQt6.QtWidgets import QHeaderView, QMainWindow, QPushButton, QTreeWidget, QTreeWidgetItem

from opening_fenix.gui.styles import (
    COLORS,
    get_checkmark_icon_path,
    get_indicator_style,
    get_creator_window_style,
    get_main_window_style,
    get_repo_settings_style,
    get_export_dialog_style,
    get_bw_glass_style,
    get_login_dialog_style,
)

def test_checkmark_svg_asset_exists():
    path = get_checkmark_icon_path()
    assert os.path.exists(path), f"Checkmark SVG does not exist at {path}"
    with open(path, "r", encoding="utf-8") as f:
        content = f.read()
    assert "<svg" in content
    assert "polyline" in content or "path" in content

def test_indicator_style_generator():
    style = get_indicator_style()
    assert "QCheckBox::indicator" in style
    assert "QTreeWidget::indicator" in style
    assert "QTreeWidget::indicator:checked" in style
    assert "checkmark.svg" in style
    assert "border-radius" in style

def test_styles_include_indicators():
    creator_style = get_creator_window_style()
    assert "QTreeWidget::indicator" in creator_style
    assert "checkmark.svg" in creator_style

    main_style = get_main_window_style()
    assert "QCheckBox::indicator" in main_style
    assert "checkmark.svg" in main_style

    bw_style = get_bw_glass_style()
    assert "QCheckBox::indicator" in bw_style
    assert "checkmark.svg" in bw_style

    repo_style = get_repo_settings_style()
    assert "QCheckBox::indicator" in repo_style

    export_style = get_export_dialog_style()
    assert "QCheckBox::indicator" in export_style

    login_style = get_login_dialog_style()
    assert "QCheckBox::indicator" in login_style


def test_creator_tree_soft_selection_stylesheet():
    style = get_creator_window_style()
    assert COLORS["selection_soft_bg"] in style
    assert COLORS["selection_soft_hover_bg"] in style
    assert COLORS["selection_soft_text"] in style
    assert "QTreeWidget#CandidateMovesTree::item:selected" in style

    tree_sel_blocks = re.findall(
        r"QTreeWidget(?:#CandidateMovesTree)?::item:selected(?![^{]*::indicator)[^{]*\{([^}]*)\}",
        style,
    )
    assert len(tree_sel_blocks) >= 3
    for block in tree_sel_blocks:
        assert f"background-color: {COLORS['burnt_orange']}" not in block
        assert not re.search(r"(?<![-\w])color:\s*(?:white|#ffffff)\b", block, re.IGNORECASE)

    assert f"border: 1.5px solid {COLORS['burnt_orange']};" in style
    assert "border: 1.5px solid rgba(211, 84, 0, 0.55);" in style


def test_candidate_move_delegate_renders_soft_pill_and_keeps_height(qtbot):
    from opening_fenix.creator.creator_window import CandidateMoveItemDelegate

    win = QMainWindow()
    win.setStyleSheet(get_creator_window_style())
    qtbot.addWidget(win)

    tree = QTreeWidget(win)
    tree.setObjectName("CandidateMovesTree")
    tree.setItemDelegate(CandidateMoveItemDelegate(tree))
    tree.setStyleSheet("border: none;")
    tree.setColumnCount(6)
    tree.setRootIsDecorated(False)
    tree.setIndentation(0)
    header = tree.header()
    header.setStretchLastSection(False)
    for col in range(6):
        mode = QHeaderView.ResizeMode.Stretch if col == 3 else QHeaderView.ResizeMode.ResizeToContents
        header.setSectionResizeMode(col, mode)

    font = QFont("Segoe UI")
    font.setPixelSize(16)
    font.setBold(True)

    it_unselected = QTreeWidgetItem(["1... c6", "12%", "12%", "Caro-Kann", "Basics", ""])
    it_selected = QTreeWidgetItem(["1... e6", "12%", "12%", "French Defense", "Basics", ""])
    it_selected.setCheckState(5, Qt.CheckState.Checked)
    it_selected.setFlags(it_selected.flags() | Qt.ItemFlag.ItemIsUserCheckable)

    it_unchecked = QTreeWidgetItem(["1... d5", "4.8%", "4.8%", "Scandinavian", "Basics", ""])
    it_unchecked.setCheckState(5, Qt.CheckState.Unchecked)
    it_unchecked.setFlags(it_unchecked.flags() | Qt.ItemFlag.ItemIsUserCheckable)

    it_inactive = QTreeWidgetItem(["1... d6", "4.0%", "4.0%", "Pirc Defense", "Basics", ""])
    for col in range(6):
        it_inactive.setForeground(col, QBrush(QColor("gray")))

    for it in (it_unselected, it_selected, it_unchecked, it_inactive):
        for col in (0, 1, 2, 4):
            it.setFont(col, font)
        tree.addTopLevelItem(it)

    win.setCentralWidget(tree)
    win.resize(700, 260)
    win.show()
    qtbot.waitExposed(win)

    unselected_h = tree.visualItemRect(it_selected).height()
    tree.setCurrentItem(it_selected)
    it_selected.setSelected(True)
    qtbot.waitUntil(lambda: it_selected.isSelected())
    selected_h = tree.visualItemRect(it_selected).height()
    assert selected_h == unselected_h

    img = tree.grab().toImage()
    r = tree.visualItemRect(it_selected)
    hdr_h = tree.header().height()
    col0_right = header.sectionSize(0)
    mid_y = hdr_h + r.y() + r.height() // 2

    # Seamless soft-tint fill across column 0 -> column 1 boundary
    for dx in (-2, -1, 0, 1, 2):
        assert img.pixelColor(col0_right + dx, mid_y).name() == COLORS["selection_soft_bg"]

    # Outer top and bottom accent borders remain crisp burnt orange across column seams
    assert img.pixelColor(col0_right, hdr_h + r.y()).name() == COLORS["burnt_orange"]
    assert img.pixelColor(col0_right, hdr_h + r.y() + r.height() - 1).name() == COLORS["burnt_orange"]

    # Selected row text uses warm dark burnt brown (#9a3412)
    col0_colors = {
        img.pixelColor(x, y).name()
        for x in range(4, max(8, col0_right - 4))
        for y in range(hdr_h + r.y() + 2, hdr_h + r.y() + r.height() - 2)
    }
    assert COLORS["selection_soft_text"] in col0_colors

    # Render cleanly across unchecked, column-5-hidden, and inactive-foreground selections
    tree.clearSelection()
    tree.setCurrentItem(it_unchecked)
    it_unchecked.setSelected(True)
    tree.grab()

    tree.hideColumn(5)
    tree.clearSelection()
    tree.setCurrentItem(it_inactive)
    it_inactive.setSelected(True)
    inactive_img = tree.grab().toImage()
    r_inact = tree.visualItemRect(it_inactive)
    assert (
        inactive_img.pixelColor(col0_right, hdr_h + r_inact.y() + r_inact.height() // 2).name()
        == COLORS["selection_soft_bg"]
    )


def test_login_lang_buttons_soft_selection_stylesheet():
    style = get_login_dialog_style()
    m_checked = re.search(r"#LangBtn_DE:checked,\s*#LangBtn_EN:checked\s*\{([^}]*)\}", style)
    assert m_checked is not None
    block = m_checked.group(1)
    assert COLORS["selection_soft_bg"] in block
    assert COLORS["selection_soft_text"] in block
    assert f"1.5px solid {COLORS['burnt_orange']}" in block
    assert f"background-color: {COLORS['burnt_orange']}" not in block
    assert "color: white" not in block

    m_hover = re.search(r"#LangBtn_DE:checked:hover,\s*#LangBtn_EN:checked:hover\s*\{([^}]*)\}", style)
    assert m_hover is not None
    assert COLORS["selection_soft_hover_bg"] in m_hover.group(1)

    m_primary = re.search(r"QPushButton#PrimaryAction\s*\{([^}]*)\}", style)
    assert m_primary is not None
    assert f"background-color: {COLORS['burnt_orange']}" in m_primary.group(1)


def test_main_window_action_buttons_soft_selection_stylesheet():
    style = get_main_window_style()
    m_checked = re.search(r"QPushButton#ActionButton:checked\s*\{([^}]*)\}", style)
    assert m_checked is not None
    block = m_checked.group(1)
    assert COLORS["selection_soft_bg"] in block
    assert COLORS["selection_soft_text"] in block
    assert f"2px solid {COLORS['burnt_orange']}" in block
    assert f"background-color: {COLORS['burnt_orange']}" not in block
    assert "color: white" not in block

    m_hover = re.search(r"QPushButton#ActionButton:checked:hover\s*\{([^}]*)\}", style)
    assert m_hover is not None
    assert COLORS["selection_soft_hover_bg"] in m_hover.group(1)

    m_start = re.search(r"QPushButton#StartButton\s*\{([^}]*)\}", style)
    assert m_start is not None
    assert f"background-color: {COLORS['burnt_orange']}" in m_start.group(1)


def test_creator_glass_pill_checked_stylesheet():
    style = get_creator_window_style()
    m_checked = re.search(r'QPushButton\[class="GlassPill"\]:checked\s*\{([^}]*)\}', style)
    assert m_checked is not None
    block = m_checked.group(1)
    assert COLORS["selection_soft_bg"] in block
    assert COLORS["selection_soft_text"] in block
    assert f"1.5px solid {COLORS['burnt_orange']}" in block
    assert "font-weight: bold" not in block

    m_hover = re.search(r'QPushButton\[class="GlassPill"\]:checked:hover\s*\{([^}]*)\}', style)
    assert m_hover is not None
    assert COLORS["selection_soft_hover_bg"] in m_hover.group(1)


def test_creator_symbol_buttons_soft_selection_style(qtbot):
    from opening_fenix.creator.creator_window import CreatorWindow

    btn_plus = QPushButton("+-")
    btn_eq = QPushButton("=")
    qtbot.addWidget(btn_plus)
    qtbot.addWidget(btn_eq)

    dummy = SimpleNamespace(symbol_buttons={"+-": btn_plus, "=": btn_eq})
    CreatorWindow.update_symbol_buttons_style(dummy, "=")

    eq_ss = btn_eq.styleSheet()
    assert COLORS["selection_soft_bg"] in eq_ss
    assert COLORS["selection_soft_text"] in eq_ss
    assert f"1.5px solid {COLORS['burnt_orange']}" in eq_ss
    assert COLORS["selection_soft_hover_bg"] in eq_ss
    assert f"background-color: {COLORS['burnt_orange']}" not in eq_ss
    assert "color: white" not in eq_ss
    assert btn_plus.styleSheet() == ""

    CreatorWindow.update_symbol_buttons_style(dummy, None)
    assert btn_eq.styleSheet() == ""


def test_main_window_notation_never_highlights_last_move():
    from opening_fenix.gui.main_window import MainWindow

    captured = {}
    dummy = SimpleNamespace(
        repertoire_manager=SimpleNamespace(
            get_repertoire_start_move=lambda: 1,
            repo_session=None,
        ),
        training_manager=SimpleNamespace(get_setting=lambda _key: "en"),
        get_effective_comment_language=lambda: "en",
        txt_notation=SimpleNamespace(
            clear=lambda: None,
            setHtml=lambda html: captured.setdefault("html", html),
        ),
        _scroll_notation_to_bottom=lambda: None,
    )
    hist = [
        {"san": "e4", "fen": "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"},
        {"san": "e5", "fen": "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"},
    ]

    MainWindow.update_notation_display(dummy, temp_hist=hist, reveal_move=True, highlight_last=True)

    html = captured["html"]
    assert ">e5<" in html
    assert f"background-color: {COLORS['selection_soft_hover_bg']}" not in html
    assert f"color: {COLORS['selection_soft_text']}" not in html
    assert f"color:{COLORS['brown_text']}" in html
    assert f"background-color: {COLORS['burnt_orange']}" not in html
    assert "color: white" not in html


def test_main_window_notation_reveal_move_without_highlight_in_learn_mode():
    from opening_fenix.gui.main_window import MainWindow

    captured = {}
    dummy = SimpleNamespace(
        repertoire_manager=SimpleNamespace(
            get_repertoire_start_move=lambda: 1,
            repo_session=None,
        ),
        training_manager=SimpleNamespace(get_setting=lambda _key: "en"),
        get_effective_comment_language=lambda: "en",
        txt_notation=SimpleNamespace(
            clear=lambda: None,
            setHtml=lambda html: captured.setdefault("html", html),
        ),
        _scroll_notation_to_bottom=lambda: None,
    )
    hist = [
        {"san": "e4", "fen": "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"},
        {"san": "h5", "fen": "rnbqkbnr/ppppppp1/8/7p/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"},
    ]

    MainWindow.update_notation_display(dummy, temp_hist=hist, reveal_move=True, highlight_last=False)

    html = captured["html"]
    assert ">h5<" in html
    assert f"background-color: {COLORS['selection_soft_hover_bg']}" not in html
    assert f"color: {COLORS['selection_soft_text']}" not in html
    assert f"color:{COLORS['brown_text']}" in html
