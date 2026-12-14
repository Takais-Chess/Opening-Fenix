import pytest
import chess
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QSplitter
)
from PyQt6.QtGui import QPainter, QPixmap
from PyQt6.QtCore import Qt, QPointF

from opening_fenix.gui.widgets.board_widget import ChessBoardWidget
from opening_fenix.gui.widgets.common import AspectRatioFrame, BoardCornerResizeController
from opening_fenix.gui.scaling import scale


class _MockCornerMouseEvent:
    def __init__(self, pos, button, global_pos=None, modifiers=Qt.KeyboardModifier.NoModifier):
        self._pos = QPointF(pos)
        self._global_pos = QPointF(global_pos) if global_pos is not None else QPointF(pos)
        self._button = button
        self._modifiers = modifiers
        self._accepted = False

    def position(self):
        return self._pos

    def globalPosition(self):
        return self._global_pos

    def button(self):
        return self._button

    def modifiers(self):
        return self._modifiers

    def accept(self):
        self._accepted = True


@pytest.fixture
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


def _build_harness(win_w=1000, win_h=650):
    win = QMainWindow()
    win.resize(win_w, win_h)
    central = QWidget()
    root_layout = QVBoxLayout(central)
    root_layout.setContentsMargins(0, 0, 0, 0)
    win.setCentralWidget(central)

    splitter = QSplitter(Qt.Orientation.Horizontal)
    root_layout.addWidget(splitter)

    board_container = QWidget()
    bc_layout = QVBoxLayout(board_container)
    bc_layout.setContentsMargins(0, 0, scale(10), 0)

    board_panel = AspectRatioFrame()
    bp_layout = QVBoxLayout(board_panel)
    bp_layout.setContentsMargins(0, 0, 0, 0)
    board_widget = ChessBoardWidget(win)
    bp_layout.addWidget(board_widget)
    bc_layout.addWidget(board_panel)

    side_panel = QWidget()
    side_panel.setMinimumWidth(scale(250))

    splitter.addWidget(board_container)
    splitter.addWidget(side_panel)

    win._auto_size_board = True

    def adjust():
        if getattr(win, '_auto_size_board', True):
            h = splitter.height()
            tw = splitter.width()
            if h > 50 and tw > h + scale(250):
                splitter.blockSignals(True)
                splitter.setSizes([h, tw - h])
                splitter.blockSignals(False)

    ctrl = BoardCornerResizeController(
        win,
        board_container,
        board_panel,
        board_widget,
        splitter,
        adjust_callback=adjust,
        min_panel_width=scale(280),
    )

    win.show()
    QApplication.processEvents()
    adjust()
    QApplication.processEvents()
    return win, splitter, board_container, board_panel, board_widget, ctrl


def test_corner_grip_rect_and_hover_cursor(qapp):
    board = ChessBoardWidget()
    board.resize(600, 600)
    board.corner_resize_enabled = True
    board.show()
    QApplication.processEvents()

    grip = board._get_corner_grip_rect()
    assert not grip.isEmpty()

    # Clicking inside the corner grip must NOT resolve to a board square
    center = grip.center()
    # Slightly outward from grid corner is outside playing squares
    outer_pt = QPointF(grip.right() - 2, grip.bottom() - 2)
    assert board.get_square_from_pos(outer_pt) is None
    assert board._is_in_corner_grip(outer_pt)

    # Hovering over grip switches cursor to SizeFDiagCursor; leaving restores default
    board.mouseMoveEvent(_MockCornerMouseEvent(center, Qt.MouseButton.NoButton))
    assert board._corner_resize_hovered is True
    assert board.cursor().shape() == Qt.CursorShape.SizeFDiagCursor

    board.mouseMoveEvent(_MockCornerMouseEvent(QPointF(100, 100), Qt.MouseButton.NoButton))
    assert board._corner_resize_hovered is False
    assert board.cursor().shape() != Qt.CursorShape.SizeFDiagCursor

    # Verify painting with active/idle grip succeeds cleanly
    pixmap = QPixmap(board.size())
    painter = QPainter(pixmap)
    board.render(painter)
    painter.end()
    board.close()


def test_corner_drag_emits_signals_without_clearing_drawings_or_selecting(qapp):
    board = ChessBoardWidget()
    board.resize(600, 600)
    board.corner_resize_enabled = True
    board.clear_drawings_on_left_click = True
    board.add_user_arrow(chess.E2, chess.E4)
    board.show()
    QApplication.processEvents()

    started = []
    deltas = []
    resets = []
    board.corner_resize_started.connect(lambda: started.append(True))
    board.corner_resize_delta.connect(deltas.append)
    board.corner_resize_reset.connect(lambda: resets.append(True))

    grip_pt = board._get_corner_grip_rect().center()
    start_global = QPointF(500, 500)

    board.mousePressEvent(_MockCornerMouseEvent(grip_pt, Qt.MouseButton.LeftButton, global_pos=start_global))
    assert len(started) == 1
    assert board._is_corner_resizing is True
    assert board.dragging_piece is None
    assert len(board.user_arrows) == 1  # Not wiped

    board.mouseMoveEvent(
        _MockCornerMouseEvent(grip_pt, Qt.MouseButton.LeftButton, global_pos=QPointF(560, 580))
    )
    assert deltas == [70]

    board.mouseReleaseEvent(
        _MockCornerMouseEvent(grip_pt, Qt.MouseButton.LeftButton, global_pos=QPointF(560, 580))
    )
    assert board._is_corner_resizing is False

    board.mouseDoubleClickEvent(_MockCornerMouseEvent(grip_pt, Qt.MouseButton.LeftButton))
    assert len(resets) == 1
    board.close()


def test_controller_preserves_square_aspect_and_resets(qapp):
    win, splitter, _, board_panel, board_widget, ctrl = _build_harness(win_w=1050, win_h=620)
    try:
        assert board_widget.corner_resize_enabled is True
        initial_h = board_panel.height()

        grip_pt = board_widget._get_corner_grip_rect().center()
        start_g = QPointF(board_widget.mapToGlobal(grip_pt.toPoint()))

        # Drag smaller by -160px along diagonal
        board_widget.mousePressEvent(_MockCornerMouseEvent(grip_pt, Qt.MouseButton.LeftButton, global_pos=start_g))
        board_widget.mouseMoveEvent(
            _MockCornerMouseEvent(grip_pt, Qt.MouseButton.LeftButton, global_pos=QPointF(start_g.x() - 160, start_g.y() - 160))
        )
        board_widget.mouseReleaseEvent(
            _MockCornerMouseEvent(grip_pt, Qt.MouseButton.LeftButton, global_pos=QPointF(start_g.x() - 160, start_g.y() - 160))
        )
        QApplication.processEvents()

        assert win._auto_size_board is False
        assert ctrl.custom_size is not None
        assert board_panel.width() == board_panel.height()
        assert board_panel.height() < initial_h
        assert board_widget.width() == board_widget.height()

        # Now drag bigger by +220px from new starting size (even growing unmaximized window if room)
        grip_pt2 = board_widget._get_corner_grip_rect().center()
        start_g2 = QPointF(board_widget.mapToGlobal(grip_pt2.toPoint()))
        shrunk_side = board_panel.height()

        board_widget.mousePressEvent(_MockCornerMouseEvent(grip_pt2, Qt.MouseButton.LeftButton, global_pos=start_g2))
        board_widget.mouseMoveEvent(
            _MockCornerMouseEvent(grip_pt2, Qt.MouseButton.LeftButton, global_pos=QPointF(start_g2.x() + 220, start_g2.y() + 220))
        )
        board_widget.mouseReleaseEvent(
            _MockCornerMouseEvent(grip_pt2, Qt.MouseButton.LeftButton, global_pos=QPointF(start_g2.x() + 220, start_g2.y() + 220))
        )
        QApplication.processEvents()

        assert board_panel.width() == board_panel.height()
        assert board_panel.height() > shrunk_side

        # Double-clicking corner grip resets to auto-size and clears fixed size
        grip_pt3 = board_widget._get_corner_grip_rect().center()
        board_widget.mouseDoubleClickEvent(_MockCornerMouseEvent(grip_pt3, Qt.MouseButton.LeftButton))
        QApplication.processEvents()

        assert win._auto_size_board is True
        assert ctrl.custom_size is None
        assert board_panel.maximumWidth() == 16777215
    finally:
        win.close()


def test_preview_boards_corner_resize_proportions_and_reset(qapp):
    from PyQt6.QtWidgets import QHBoxLayout
    from opening_fenix.gui.dialogs.unified_settings_dialog import (
        LiveBoardPreviewWidget,
        SolutionArrowPreviewWidget,
        CreatorDrawingsPreviewWidget,
    )

    cases = [
        (LiveBoardPreviewWidget(), 4, 4),
        (SolutionArrowPreviewWidget(), 4, 2),
        (CreatorDrawingsPreviewWidget(), 5, 3),
    ]
    for widget, cols, rows in cases:
        banner = QWidget()
        banner.resize(900, 500)
        layout = QHBoxLayout(banner)
        layout.addWidget(widget, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        info = QWidget()
        layout.addWidget(info, 1)
        banner.show()
        QApplication.processEvents()

        try:
            _, _, init_bw, init_bh, _ = widget._preview_board_metrics()
            assert abs((init_bw / init_bh) - (cols / rows)) < 0.02

            grip = widget._get_corner_grip_rect()
            assert not grip.isEmpty()

            # Hover shows diagonal resize cursor
            widget.mouseMoveEvent(_MockCornerMouseEvent(grip.center(), Qt.MouseButton.NoButton))
            assert widget._corner_resize_hovered is True
            assert widget.cursor().shape() == Qt.CursorShape.SizeFDiagCursor

            # Drag bigger by +140px horizontally & vertically
            start_g = QPointF(400, 400)
            widget.mousePressEvent(
                _MockCornerMouseEvent(grip.center(), Qt.MouseButton.LeftButton, global_pos=start_g)
            )
            assert widget._is_corner_resizing is True

            widget.mouseMoveEvent(
                _MockCornerMouseEvent(grip.center(), Qt.MouseButton.LeftButton, global_pos=QPointF(540, 540))
            )
            widget.mouseReleaseEvent(
                _MockCornerMouseEvent(grip.center(), Qt.MouseButton.LeftButton, global_pos=QPointF(540, 540))
            )
            QApplication.processEvents()

            assert widget._is_corner_resizing is False
            _, _, grown_bw, grown_bh, _ = widget._preview_board_metrics()
            assert grown_bw > init_bw
            assert grown_bh > init_bh
            assert abs((grown_bw / grown_bh) - (cols / rows)) < 0.02

            # Render enlarged preview board without errors
            pixmap = QPixmap(widget.size())
            painter = QPainter(pixmap)
            widget.render(painter)
            painter.end()

            # Double-click corner grip resets back to default size
            grip2 = widget._get_corner_grip_rect()
            widget.mouseDoubleClickEvent(_MockCornerMouseEvent(grip2.center(), Qt.MouseButton.LeftButton))
            QApplication.processEvents()
            _, _, reset_bw, reset_bh, _ = widget._preview_board_metrics()
            assert abs(reset_bw - init_bw) < 1.0
            assert abs(reset_bh - init_bh) < 1.0
        finally:
            banner.close()


def test_responsive_split_card_switches_direction_on_width_and_preview_growth(qapp):
    from PyQt6.QtWidgets import QBoxLayout, QVBoxLayout, QLabel
    from opening_fenix.gui.dialogs.unified_settings_dialog import (
        LiveBoardPreviewWidget,
        ResponsiveSplitCardBody,
    )

    preview_pane = QWidget()
    vp = QVBoxLayout(preview_pane)
    preview = LiveBoardPreviewWidget()
    vp.addWidget(preview)

    controls_pane = QWidget()
    vc = QVBoxLayout(controls_pane)
    vc.addWidget(QLabel("Setting 1"))

    body = ResponsiveSplitCardBody(preview_pane, controls_pane)
    host = QWidget()
    hl = QVBoxLayout(host)
    hl.setContentsMargins(0, 0, 0, 0)
    hl.addWidget(body)
    host.resize(scale(920), scale(420))
    host.show()
    QApplication.sendPostedEvents()
    QApplication.processEvents()
    assert body._box.direction() == QBoxLayout.Direction.LeftToRight

    # Narrow window stacks vertically
    host.resize(scale(420), scale(520))
    QApplication.sendPostedEvents()
    QApplication.processEvents()
    assert body._box.direction() == QBoxLayout.Direction.TopToBottom

    # Wide again restores side-by-side
    host.resize(scale(680), scale(420))
    QApplication.sendPostedEvents()
    QApplication.processEvents()
    assert body._box.direction() == QBoxLayout.Direction.LeftToRight

    # Growing preview extra large flips back to stacked so controls aren't squished
    preview.set_board_width(scale(500))
    QApplication.sendPostedEvents()
    QApplication.processEvents()
    assert body._box.direction() == QBoxLayout.Direction.TopToBottom

    # Resetting preview returns to side-by-side
    preview.reset_board_size()
    QApplication.sendPostedEvents()
    QApplication.processEvents()
    assert body._box.direction() == QBoxLayout.Direction.LeftToRight
    host.close()
