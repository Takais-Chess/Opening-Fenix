import pytest
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import Qt, QTimer
from opening_fenix.gui.main_window import MainWindow

@pytest.fixture
def main_window(qtbot, mock_user_dir, sample_repertoire):
    """Fixture to create a MainWindow instance for testing notation."""
    profile_name = "TestUser"
    win = MainWindow(profile_name)
    qtbot.add_widget(win)
    win.show()
    return win

def test_notation_auto_scrolling_to_bottom(qtbot, main_window):
    """
    Verify that the notation view automatically scrolls to the bottom after an update.
    """
    # 1. Setup a long history to ensure the content exceeds the view height
    # Each entry has a comment to add vertical bulk.
    history = []
    for i in range(100):
        history.append({
            'san': f'm{i}',
            'fen': 'r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3',
            'comment': f'Detailed comment for move {i} to increase height.'
        })
    
    # 2. Trigger the notation display update
    # This calls QTimer.singleShot(50, ...) inside.
    main_window.update_notation_display(temp_hist=history, reveal_move=True)
    
    # 3. Wait for the asynchronous layout and the 50ms timer to fire
    # 200ms should be plenty for any system to reflow the HTML.
    qtbot.wait(200)
    
    # 4. Verify scrolling state
    # moveCursor(End) ensures the cursor is at the document end. 
    # In a QTextBrowser, this usually means the scrollbar is at its maximum.
    sb = main_window.txt_notation.verticalScrollBar()
    
    # We allow a small tolerance (e.g. 5 pixels) in case of rounding errors 
    # between display coordinates and scrollbar units, though it should be exact.
    assert sb.value() >= sb.maximum() - 5, (
        f"Notation scrollbar should be at the bottom. "
        f"Value: {sb.value()}, Maximum: {sb.maximum()}"
    )


def test_notation_first_comment_has_consistent_spacing(qtbot):
    """
    Regression test: Qt's QTextHtmlParser applies <body style='line-height: ...'>
    only to the first block before the first <p>, causing an extra line gap
    between the initial moves and the first comment compared to subsequent ones.
    """
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QTextBrowser

    tb = QTextBrowser()
    qtbot.add_widget(tb)
    tb.resize(600, 400)

    dummy = SimpleNamespace(
        repertoire_manager=SimpleNamespace(
            get_repertoire_start_move=lambda: 1,
            repo_session=None,
        ),
        training_manager=SimpleNamespace(get_setting=lambda _key: "en"),
        get_effective_comment_language=lambda: "de",
        txt_notation=tb,
        _scroll_notation_to_bottom=lambda: None,
    )

    hist = [
        {"san": "e4", "fen": "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1", "comment": ""},
        {"san": "e5", "fen": "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2", "comment": ""},
        {"san": "Bc4", "fen": "r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R b KQkq - 3 3", "comment": "First comment."},
        {"san": "Nf6", "fen": "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4", "comment": "Second comment."},
        {"san": "d3", "fen": "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/3P1N2/PPP2PPP/RNBQK2R b KQkq - 0 4", "comment": "Third comment."},
    ]

    MainWindow.update_notation_display(dummy, temp_hist=hist, reveal_move=True)

    doc = tb.document()
    doc.setTextWidth(580)
    layout = doc.documentLayout()
    layout.documentSize()

    blocks = []
    blk = doc.begin()
    while blk.isValid():
        blocks.append((blk, blk.blockFormat(), layout.blockBoundingRect(blk)))
        blk = blk.next()

    assert len(blocks) == 6  # moves1, comment1, moves2, comment2, moves3, comment3
    gap_first = blocks[1][2].y() - (blocks[0][2].y() + blocks[0][2].height())
    gap_second = blocks[3][2].y() - (blocks[2][2].y() + blocks[2][2].height())
    gap_third = blocks[5][2].y() - (blocks[4][2].y() + blocks[4][2].height())

    assert gap_first == pytest.approx(gap_second, abs=0.5)
    assert gap_first == pytest.approx(gap_third, abs=0.5)
    assert blocks[0][1].lineHeight() == blocks[2][1].lineHeight()
