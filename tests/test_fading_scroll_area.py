import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QFrame, QHBoxLayout, QMainWindow, QPushButton, QWidget

from opening_fenix.gui.scaling import scale
from opening_fenix.gui.styles import get_main_window_style
from opening_fenix.gui.widgets.common import FadingScrollArea


class _SolidBar(QWidget):
    """Dark horizontal test bar spanning the scroll content to probe alpha masking."""

    def __init__(self, width: int, parent=None):
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        self.setMinimumWidth(width)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(0, 6, self.width(), max(4, self.height() - 12), QColor("#3e2723"))
        painter.end()


def _build_window(qtbot, content_width: int = 600, pill_width: int = 280, fade_width: int = 64, fade_color=None, use_repotab: bool = False):
    win = QMainWindow()
    win.setStyleSheet(get_main_window_style())
    qtbot.addWidget(win)

    central = QWidget()
    win.setCentralWidget(central)
    layout = QHBoxLayout(central)
    layout.setContentsMargins(20, 20, 20, 20)

    scroll = FadingScrollArea(fade_color=fade_color, fade_width=fade_width)
    scroll.setProperty("class", "GlassPill")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setFixedSize(pill_width, max(44, scale(52)))

    if use_repotab:
        inner = QWidget()
        inner.setStyleSheet("background: transparent;")
        ilay = QHBoxLayout(inner)
        ilay.setContentsMargins(scale(12), 0, scale(12), 0)
        btn = QPushButton("King's Indian Defense Gambit Repertoire Long Name")
        btn.setObjectName("RepoTab")
        btn.setCheckable(True)
        btn.setChecked(True)
        ilay.addWidget(btn)
    else:
        inner = _SolidBar(content_width)

    scroll.setWidget(inner)
    layout.addWidget(scroll)
    win.resize(pill_width + 80, 120)
    win.show()
    qtbot.waitExposed(win)
    QApplication.processEvents()
    return win, scroll


def _grab_pixel_sampler(win: QMainWindow, scroll: FadingScrollArea):
    grab = win.grab()
    img = grab.toImage()
    dpr = grab.devicePixelRatio() or 1.0
    vp = scroll.viewport()
    vp_pos = vp.mapTo(win, vp.rect().topLeft())
    y = int(round((vp_pos.y() + vp.height() / 2.0) * dpr))

    def color_at(dx_logical: float) -> QColor:
        x = int(round((vp_pos.x() + dx_logical) * dpr))
        x = max(0, min(img.width() - 1, x))
        return img.pixelColor(x, y)

    return color_at, vp.width()


def _assert_rgb_close(c1: QColor, c2: QColor, tol: int = 2):
    assert abs(c1.red() - c2.red()) <= tol, f"red mismatch: {c1.getRgb()} vs {c2.getRgb()}"
    assert abs(c1.green() - c2.green()) <= tol, f"green mismatch: {c1.getRgb()} vs {c2.getRgb()}"
    assert abs(c1.blue() - c2.blue()) <= tol, f"blue mismatch: {c1.getRgb()} vs {c2.getRgb()}"


def test_right_edge_fade_blends_seamlessly_over_glass_pill(qtbot):
    win, scroll = _build_window(qtbot, content_width=600, pill_width=280, fade_width=64)
    vp = scroll.viewport()
    assert scroll.horizontalScrollBar().maximum() > 0
    assert vp.x() <= 12, f"Expected tightened horizontal pill padding, got {vp.x()}px"

    sample, vp_w = _grab_pixel_sampler(win, scroll)
    edge_in = sample(vp_w - 2)
    pill_pad = sample(vp_w + 2)
    _assert_rgb_close(edge_in, pill_pad, tol=2)

    mid_fade = sample(vp_w - 24)
    center = sample(vp_w / 2.0)
    assert center.red() < 80
    assert center.red() < mid_fade.red() < edge_in.red()


def test_fade_adapts_to_hovered_glass_pill(qtbot):
    win, scroll = _build_window(qtbot, content_width=600, pill_width=280, fade_width=64)
    sample_normal, vp_w = _grab_pixel_sampler(win, scroll)
    normal_pad = sample_normal(vp_w + 2)

    QTest.mouseMove(win, scroll.mapTo(win, scroll.rect().center()))
    QApplication.processEvents()

    sample_hover, vp_w = _grab_pixel_sampler(win, scroll)
    hover_edge_in = sample_hover(vp_w - 2)
    hover_pad = sample_hover(vp_w + 2)

    assert hover_pad.red() > normal_pad.red() + 4, (
        f"Expected GlassPill hover to brighten background: {normal_pad.getRgb()} -> {hover_pad.getRgb()}"
    )
    _assert_rgb_close(hover_edge_in, hover_pad, tol=2)


def test_mid_scroll_fades_both_edges_into_local_diagonal_gradient(qtbot):
    win, scroll = _build_window(qtbot, content_width=600, pill_width=280, fade_width=64)
    sb = scroll.horizontalScrollBar()
    sb.setValue(sb.maximum() // 2)
    QApplication.processEvents()

    sample, vp_w = _grab_pixel_sampler(win, scroll)
    left_pad = sample(-2)
    left_in = sample(1)
    right_in = sample(vp_w - 2)
    right_pad = sample(vp_w + 2)
    center = sample(vp_w / 2.0)

    _assert_rgb_close(left_in, left_pad, tol=2)
    _assert_rgb_close(right_in, right_pad, tol=2)
    assert left_pad.red() > right_pad.red() + 2, (
        f"Expected diagonal window gradient across pill: left={left_pad.getRgb()}, right={right_pad.getRgb()}"
    )
    assert center.red() < 80


def test_end_scroll_fades_left_only_and_keeps_right_crisp(qtbot):
    win, scroll = _build_window(qtbot, content_width=600, pill_width=280, fade_width=64)
    sb = scroll.horizontalScrollBar()
    sb.setValue(sb.maximum())
    QApplication.processEvents()

    sample, vp_w = _grab_pixel_sampler(win, scroll)
    _assert_rgb_close(sample(1), sample(-2), tol=2)
    assert sample(vp_w - 2).red() < 80


def test_no_overflow_applies_no_fade(qtbot):
    win, scroll = _build_window(qtbot, content_width=100, pill_width=280, fade_width=64)
    assert scroll.horizontalScrollBar().maximum() == 0

    sample, vp_w = _grab_pixel_sampler(win, scroll)
    assert sample(2).red() < 80
    assert sample(vp_w - 3).red() < 80


def test_progressive_scroll_ramp_scales_with_scroll_offset(qtbot):
    win, scroll = _build_window(qtbot, content_width=600, pill_width=280, fade_width=64)
    sb = scroll.horizontalScrollBar()

    sb.setValue(6)
    QApplication.processEvents()
    sample_small, _ = _grab_pixel_sampler(win, scroll)
    small_at_24 = sample_small(24)
    small_edge = sample_small(1)

    sb.setValue(min(80, sb.maximum()))
    QApplication.processEvents()
    sample_deep, _ = _grab_pixel_sampler(win, scroll)
    deep_at_24 = sample_deep(24)

    assert small_edge.red() > 180
    assert small_at_24.red() < 80
    assert deep_at_24.red() > small_at_24.red() + 60


def test_backward_compatible_fade_color_ignored_and_real_repotab_renders(qtbot):
    win, scroll = _build_window(
        qtbot,
        pill_width=240,
        fade_width=64,
        fade_color=QColor(255, 0, 0),
        use_repotab=True,
    )
    assert scroll.horizontalScrollBar().maximum() > 0

    sample, vp_w = _grab_pixel_sampler(win, scroll)
    edge_in = sample(vp_w - 2)
    pill_pad = sample(vp_w + 2)
    _assert_rgb_close(edge_in, pill_pad, tol=2)
    assert (edge_in.red() - edge_in.green()) < 30
