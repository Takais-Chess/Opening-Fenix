from PyQt6.QtWidgets import QTextBrowser, QFrame, QSizePolicy, QPushButton, QStyleOptionButton
from PyQt6.QtCore import Qt, QSize, QRectF, QPointF
from PyQt6.QtGui import QPainter, QFontMetrics, QFont, QPalette, QColor, QPen
from opening_fenix.gui.scaling import scale
import os


def extract_dropped_files(mime_data, extensions=(".pgn", ".zip")) -> list[str]:
    """Extracts existing local file paths matching `extensions` from a Qt drag/drop QMimeData."""
    if not mime_data or not mime_data.hasUrls():
        return []
    paths = []
    exts = tuple(e.lower() for e in extensions)
    for url in mime_data.urls():
        if url.isLocalFile():
            lp = os.path.normpath(url.toLocalFile())
            if os.path.isfile(lp) and lp.lower().endswith(exts):
                paths.append(lp)
    return paths

class ZoomableTextBrowser(QTextBrowser):
    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if event.angleDelta().y() > 0:
                self.zoomIn()
            else:
                self.zoomOut()
            event.accept()
        else:
            super().wheelEvent(event)

class AspectRatioFrame(QFrame):
    """
    A frame that maintains a square aspect ratio based on its height.
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameStyle(QFrame.Shape.NoFrame)
        # Allow expanding in both directions
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.adjust_size()

    def adjust_size(self):
        # We no longer force a fixed width here. 
        # The ChessBoardWidget inside already handles its own square aspect ratio
        # during painting, and forcing a fixed width on the container breaks 
        # responsiveness in splitters (causing the right panel to be cut off).
        pass
            
    def sizeHint(self):
        # Default size hint
        return QSize(600, 600)


class BoardCornerResizeController:
    """
    Coordinates bottom-right corner drag resizing for ChessBoardWidget inside
    a horizontal QSplitter while keeping 1:1 square board proportions.
    """

    def __init__(
        self,
        window,
        board_container,
        board_panel,
        board_widget,
        main_splitter,
        adjust_callback=None,
        min_side: int | None = None,
        min_panel_width: int | None = None,
    ):
        self.window = window
        self.board_container = board_container
        self.board_panel = board_panel
        self.board_widget = board_widget
        self.main_splitter = main_splitter
        self.adjust_callback = adjust_callback
        self.min_side = int(min_side) if min_side is not None else scale(320)
        self.min_panel_width = int(min_panel_width) if min_panel_width is not None else scale(280)
        self.custom_size: int | None = None
        self._drag_start_side: int | None = None

        if self.board_widget is not None:
            self.board_widget.corner_resize_enabled = True
            self.board_widget.corner_resize_started.connect(self.on_drag_started)
            self.board_widget.corner_resize_delta.connect(self.on_drag_delta)
            self.board_widget.corner_resize_reset.connect(self.reset)

    def _container_margins(self) -> tuple[int, int]:
        layout = self.board_container.layout() if self.board_container is not None else None
        if layout is None:
            return 0, 0
        m = layout.contentsMargins()
        return m.left() + m.right(), m.top() + m.bottom()

    def _splitter_handle_width(self) -> int:
        if self.main_splitter is not None and self.main_splitter.count() > 1:
            handle = self.main_splitter.handle(1)
            if handle is not None:
                return max(0, handle.width())
        return scale(5)

    def on_drag_started(self):
        if self.custom_size is not None:
            self._drag_start_side = int(self.custom_size)
            return
        w = self.board_panel.width() if self.board_panel is not None else 0
        h = self.board_panel.height() if self.board_panel is not None else 0
        measured = min(w, h) if (w > 0 and h > 0) else max(w, h)
        self._drag_start_side = max(self.min_side, int(measured or self.min_side))

    def on_drag_delta(self, delta: int):
        if self._drag_start_side is None:
            self.on_drag_started()
        target_side = max(self.min_side, int(self._drag_start_side + delta))
        self._grow_unmaximized_window_if_needed(target_side)
        self.apply_custom_size(target_side)

    def _grow_unmaximized_window_if_needed(self, target_side: int):
        win = self.window
        if win is None or self.main_splitter is None:
            return
        if win.isMaximized() or win.isFullScreen():
            return
        splitter_w = self.main_splitter.width()
        splitter_h = self.main_splitter.height()
        if splitter_w <= 50 or splitter_h <= 50:
            return

        margin_x, margin_y = self._container_margins()
        handle_w = self._splitter_handle_width()
        extra_h = max(0, (target_side + margin_y) - splitter_h)
        extra_w = max(0, (target_side + margin_x + self.min_panel_width) - (splitter_w - handle_w))
        if extra_w <= 0 and extra_h <= 0:
            return

        avail = None
        if hasattr(win, 'screen') and win.screen() is not None:
            avail = win.screen().availableGeometry()
        new_w = win.width() + extra_w
        new_h = win.height() + extra_h
        if avail is not None:
            max_win_w = max(win.width(), avail.right() - win.x() + 1)
            max_win_h = max(win.height(), avail.bottom() - win.y() + 1)
            new_w = min(new_w, max_win_w)
            new_h = min(new_h, max_win_h)
        if new_w > win.width() or new_h > win.height():
            win.resize(int(new_w), int(new_h))
            if win.layout() is not None:
                win.layout().activate()

    def apply_custom_size(self, target_side: int):
        if self.board_panel is None or self.main_splitter is None:
            return
        margin_x, margin_y = self._container_margins()
        handle_w = self._splitter_handle_width()
        splitter_w = self.main_splitter.width()
        splitter_h = self.main_splitter.height()

        if splitter_w > 50 and splitter_h > 50:
            max_by_h = max(self.min_side, splitter_h - margin_y)
            max_by_w = max(self.min_side, splitter_w - handle_w - margin_x - self.min_panel_width)
            clamped = max(self.min_side, min(int(target_side), max_by_h, max_by_w))
        else:
            clamped = max(self.min_side, int(target_side))

        self.custom_size = clamped
        if self.window is not None:
            setattr(self.window, '_auto_size_board', False)

        self.board_panel.setFixedSize(clamped, clamped)
        layout = self.board_container.layout() if self.board_container is not None else None
        if layout is not None:
            layout.setAlignment(self.board_panel, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        if splitter_w > 50 and self.main_splitter.count() >= 2:
            board_col_w = clamped + margin_x
            avail_w = max(0, splitter_w - handle_w)
            side_col_w = max(self.min_panel_width, avail_w - board_col_w)
            self.main_splitter.setStretchFactor(0, 0)
            self.main_splitter.setStretchFactor(1, 1)
            self.main_splitter.blockSignals(True)
            self.main_splitter.setSizes([int(board_col_w), int(side_col_w)])
            self.main_splitter.blockSignals(False)

        self.board_panel.adjust_size()
        if self.board_widget is not None:
            self.board_widget.update()

    def apply_clamped_if_active(self) -> bool:
        if self.custom_size is None:
            return False
        self.apply_custom_size(self.custom_size)
        return True

    def clear_custom_size(self, restore_auto: bool = False):
        self.custom_size = None
        self._drag_start_side = None
        if self.board_panel is not None:
            self.board_panel.setMinimumSize(0, 0)
            self.board_panel.setMaximumSize(16777215, 16777215)
        layout = self.board_container.layout() if self.board_container is not None else None
        if layout is not None and self.board_panel is not None:
            layout.setAlignment(self.board_panel, Qt.AlignmentFlag(0))
        if restore_auto:
            if self.window is not None:
                setattr(self.window, '_auto_size_board', True)
            if self.main_splitter is not None and self.main_splitter.count() >= 2:
                self.main_splitter.setStretchFactor(0, 1)
                self.main_splitter.setStretchFactor(1, 1)
            if callable(self.adjust_callback):
                self.adjust_callback()

    def reset(self):
        self.clear_custom_size(restore_auto=True)


def paint_corner_resize_grip(painter: QPainter, rx: float, by: float, pad: float, active: bool = False):
    """Paints a crisp 3-stripe diagonal resize indicator near the bottom-right corner (rx, by)."""
    if pad <= 0:
        return
    corner_x = rx + pad
    corner_y = by + pad

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    if active:
        bg_rect = QRectF(rx + scale(1), by + scale(1), pad + scale(2), pad + scale(2))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(59, 130, 246, 36))
        painter.drawRoundedRect(bg_rect, scale(4), scale(4))

    line_color = QColor(37, 99, 235, 235) if active else QColor(125, 120, 112, 185)
    hi_color = QColor(255, 255, 255, 140 if active else 95)
    stroke_w = max(1.3, float(scale(1.8 if active else 1.5)))
    step = max(3.0, pad * 0.28)

    for mult in (1.0, 2.0, 3.0):
        d = mult * step
        if d > pad + scale(1):
            break
        p1 = QPointF(corner_x - d, corner_y)
        p2 = QPointF(corner_x, corner_y - d)
        painter.setPen(QPen(hi_color, stroke_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(p1.x() + 0.8, p1.y() + 0.8), QPointF(p2.x() + 0.8, p2.y() + 0.8))
        painter.setPen(QPen(line_color, stroke_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(p1, p2)
    painter.restore()


class AutoAdjustButton(QPushButton):
    """
    A QPushButton subclass that automatically wraps text into multiple rows
    and dynamically resizes font size based on available button space.
    """
    def __init__(self, text="", parent=None):
        super().__init__("", parent)
        self._full_text = ""
        self._cached_font_key = None
        self._cached_font = None
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        if text:
            self.setText(text)

    def setText(self, text: str):
        text_str = str(text) if text is not None else ""
        self._full_text = text_str
        self._cached_font_key = None
        super().setText("")  # Keep standard text empty so paintEvent paints background without single-line clipped text
        self.setToolTip(text_str)
        self.updateGeometry()
        self.update()

    def text(self) -> str:
        return self._full_text

    def sizeHint(self) -> QSize:
        sh = super().sizeHint()
        if self._full_text:
            fm = QFontMetrics(self.font())
            text_size = fm.size(0, self._full_text)
            sh.setWidth(max(sh.width(), text_size.width() + scale(24)))
            sh.setHeight(max(sh.height(), text_size.height() + scale(16), scale(38)))
        return sh

    def minimumSizeHint(self) -> QSize:
        sh = super().minimumSizeHint()
        sh.setHeight(max(sh.height(), scale(36)))
        return sh

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update()

    def paintEvent(self, event):
        # 1. Paint button background, border, hover states, focus rectangle via QSS / QStyle
        super().paintEvent(event)

        if not self._full_text:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        avail_rect = self.rect().adjusted(scale(10), scale(4), -scale(10), -scale(4))
        if avail_rect.width() <= 0 or avail_rect.height() <= 0:
            return

        base_font = self.font()
        text_flags = Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignCenter
        cache_key = (self._full_text, avail_rect.width(), avail_rect.height(), base_font.key())

        if self._cached_font_key == cache_key and self._cached_font is not None:
            chosen_font = self._cached_font
        else:
            font_size = base_font.pointSize()
            is_pixel = False
            if font_size <= 0:
                font_size = base_font.pixelSize()
                is_pixel = True

            if font_size <= 0:
                font_size = 11

            max_size = font_size
            min_size = 6
            current_size = max_size

            while current_size >= min_size:
                test_font = QFont(base_font)
                if is_pixel:
                    test_font.setPixelSize(current_size)
                else:
                    test_font.setPointSize(current_size)

                fm = QFontMetrics(test_font)
                bound_rect = fm.boundingRect(
                    0, 0, avail_rect.width(), 10000,
                    int(text_flags), self._full_text
                )

                if bound_rect.height() <= avail_rect.height() and bound_rect.width() <= avail_rect.width():
                    break

                current_size -= 1

            chosen_font = QFont(base_font)
            if is_pixel:
                chosen_font.setPixelSize(max(current_size, min_size))
            else:
                chosen_font.setPointSize(max(current_size, min_size))
            self._cached_font_key = cache_key
            self._cached_font = chosen_font

        painter.setFont(chosen_font)

        # Get current text color based on button state (disabled, hovered, normal)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        color = option.palette.buttonText().color()
        if not self.isEnabled():
            color = option.palette.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText)
        painter.setPen(color)

        painter.drawText(avail_rect, int(text_flags), self._full_text)


def clear_table_safely(table, widget_cols=None) -> None:
    """
    Clears all rows and synchronously detaches/hides any QTableWidget cell widgets
    before scheduling deleteLater().

    Pass ``widget_cols`` (e.g. ``(3,)``) when only specific columns hold cell widgets
    to avoid scanning empty text-only columns.
    """
    rows = table.rowCount()
    cols = table.columnCount()
    if rows > 0 and cols > 0:
        target_cols = tuple(c for c in widget_cols if 0 <= c < cols) if widget_cols is not None else range(cols)
        for r in range(rows):
            for c in target_cols:
                w = table.cellWidget(r, c)
                if w is not None:
                    table.removeCellWidget(r, c)
                    w.hide()
                    w.setParent(None)
                    w.deleteLater()
    table.clearContents()
    table.setRowCount(0)

import math

from PyQt6.QtWidgets import QScrollArea, QWidget, QGraphicsEffect
from PyQt6.QtGui import QColor, QLinearGradient, QImage, QTransform
from PyQt6.QtCore import QRectF


def _smootherstep(s: float) -> float:
    """C2-continuous Ken Perlin smootherstep clamped to [0.0, 1.0]."""
    s = max(0.0, min(1.0, float(s)))
    return s * s * s * (s * (s * 6.0 - 15.0) + 10.0)


def _build_edge_fade_gradient(start_x: float, end_x: float, reverse: bool) -> QLinearGradient:
    """Build a 16-stop smootherstep alpha mask gradient with an 8% transparent outer buffer."""
    grad = QLinearGradient(start_x, 0.0, end_x, 0.0)
    steps = 16
    edge_pad = 0.08
    span = 1.0 - edge_pad
    for i in range(steps + 1):
        u = i / float(steps)
        s = max(0.0, ((span - u) if reverse else (u - edge_pad)) / span)
        alpha = _smootherstep(s)
        grad.setColorAt(u, QColor(0, 0, 0, int(round(255 * alpha))))
    return grad


class _HorizontalEdgeFadeEffect(QGraphicsEffect):
    """True alpha-mask edge fade applied to a QScrollArea viewport when horizontal overflow exists."""

    def __init__(self, scroll_area: QScrollArea, fade_width: int, parent=None):
        super().__init__(parent)
        self._scroll_area = scroll_area
        self._fade_width = max(0, int(fade_width))

    def draw(self, painter: QPainter):
        if not _is_qt_alive(self._scroll_area):
            self.drawSource(painter)
            return
        sb = self._scroll_area.horizontalScrollBar()
        if sb is None or sb.maximum() <= 0 or self._fade_width <= 0:
            self.drawSource(painter)
            return
        vp = self._scroll_area.viewport()
        if vp is None or vp.width() <= 0 or vp.height() <= 0:
            self.drawSource(painter)
            return

        w, h = vp.width(), vp.height()
        fw = min(self._fade_width, w // 3)
        if fw <= 0:
            self.drawSource(painter)
            return

        val = sb.value()
        mx = sb.maximum()
        left_t = math.sqrt(min(1.0, max(0.0, val / float(fw)))) if val > 0 else 0.0
        right_t = math.sqrt(min(1.0, max(0.0, (mx - val) / float(fw)))) if val < mx else 0.0
        if left_t <= 0.0 and right_t <= 0.0:
            self.drawSource(painter)
            return

        pixmap, offset = self.sourcePixmap(
            Qt.CoordinateSystem.DeviceCoordinates,
            QGraphicsEffect.PixmapPadMode.NoPad,
        )
        if pixmap.isNull() or pixmap.width() <= 0 or pixmap.height() <= 0:
            return

        dpr = pixmap.devicePixelRatio() or 1.0
        img = pixmap.toImage().convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        iw, ih = img.width(), img.height()
        img.setDevicePixelRatio(1.0)

        p = QPainter(img)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        scale_x = iw / float(w)

        if left_t > 0.0:
            lfw = fw * left_t * scale_x
            grad_l = _build_edge_fade_gradient(0.0, lfw, reverse=False)
            p.fillRect(QRectF(0.0, 0.0, lfw, float(ih)), grad_l)

        if right_t > 0.0:
            rfw = fw * right_t * scale_x
            x0 = float(iw) - rfw
            grad_r = _build_edge_fade_gradient(x0, float(iw), reverse=True)
            p.fillRect(QRectF(x0, 0.0, rfw, float(ih)), grad_r)

        p.end()
        img.setDevicePixelRatio(dpr)

        painter.save()
        painter.setWorldTransform(QTransform())
        painter.drawImage(offset, img)
        painter.restore()


class FadingScrollArea(QScrollArea):
    """QScrollArea with soft left/right alpha-mask fade whenever horizontal tabs overflow."""

    def __init__(self, parent=None, fade_color: QColor = None, fade_width: int = None):
        super().__init__(parent)
        # fade_color is accepted for backward compatibility; true alpha masking needs no color.
        _ = fade_color
        fw = fade_width if fade_width is not None else scale(64)
        vp = self.viewport()
        vp.setAutoFillBackground(False)
        self._fade_effect = _HorizontalEdgeFadeEffect(self, fw, vp)
        vp.setGraphicsEffect(self._fade_effect)
        sb = self.horizontalScrollBar()
        sb.valueChanged.connect(self._update_fade_effect)
        sb.rangeChanged.connect(self._update_fade_effect)

    def setWidget(self, widget):
        super().setWidget(widget)
        self._update_fade_effect()

    def showEvent(self, event):
        super().showEvent(event)
        self._update_fade_effect()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_fade_effect()

    def _update_fade_effect(self):
        if _is_qt_alive(self._fade_effect):
            self._fade_effect.update()


from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject
from PyQt6.QtGui import QKeySequence
from PyQt6.QtWidgets import QApplication, QLineEdit, QPlainTextEdit, QTextEdit

from opening_fenix.core.keybindings import normalize_key_sequence_str

_BARE_MODIFIER_KEYS = frozenset((
    Qt.Key.Key_Control,
    Qt.Key.Key_Shift,
    Qt.Key.Key_Alt,
    Qt.Key.Key_Meta,
    Qt.Key.Key_AltGr,
))

_SPECIAL_KEY_NAMES = {
    Qt.Key.Key_Left: "Left",
    Qt.Key.Key_Right: "Right",
    Qt.Key.Key_Up: "Up",
    Qt.Key.Key_Down: "Down",
    Qt.Key.Key_Space: "Space",
    Qt.Key.Key_Escape: "Esc",
    Qt.Key.Key_Return: "Enter",
    Qt.Key.Key_Enter: "Enter",
    Qt.Key.Key_Backspace: "Backspace",
    Qt.Key.Key_Delete: "Delete",
    Qt.Key.Key_Tab: "Tab",
    Qt.Key.Key_Home: "Home",
    Qt.Key.Key_End: "End",
    Qt.Key.Key_PageUp: "PageUp",
    Qt.Key.Key_PageDown: "PageDown",
    Qt.Key.Key_Comma: ",",
    Qt.Key.Key_Period: ".",
    Qt.Key.Key_Plus: "+",
    Qt.Key.Key_Minus: "-",
    Qt.Key.Key_Slash: "/",
    Qt.Key.Key_Semicolon: ";",
    Qt.Key.Key_F1: "F1",
    Qt.Key.Key_F2: "F2",
    Qt.Key.Key_F3: "F3",
    Qt.Key.Key_F4: "F4",
    Qt.Key.Key_F5: "F5",
    Qt.Key.Key_F6: "F6",
    Qt.Key.Key_F7: "F7",
    Qt.Key.Key_F8: "F8",
    Qt.Key.Key_F9: "F9",
    Qt.Key.Key_F10: "F10",
    Qt.Key.Key_F11: "F11",
    Qt.Key.Key_F12: "F12",
}


def key_event_to_sequence_str(event) -> str:
    """Converts a Qt KeyEvent into a normalized portable shortcut string (e.g. 'Ctrl+Z', 'Space').

    Returns '' for bare modifier keys or unrecognized keys.
    """
    if event is None:
        return ""
    key = event.key()
    if key in _BARE_MODIFIER_KEYS or key == Qt.Key.Key_unknown or key == 0:
        return ""

    key_name = _SPECIAL_KEY_NAMES.get(key)
    if key_name is None:
        key_name = QKeySequence(key).toString(QKeySequence.SequenceFormat.PortableText)
    if not key_name:
        return ""

    mods = event.modifiers() if hasattr(event, "modifiers") else Qt.KeyboardModifier.NoModifier
    parts = []
    if mods & Qt.KeyboardModifier.ControlModifier:
        parts.append("Ctrl")
    if mods & Qt.KeyboardModifier.AltModifier:
        parts.append("Alt")
    if mods & Qt.KeyboardModifier.ShiftModifier:
        parts.append("Shift")
    parts.append(key_name)
    return normalize_key_sequence_str("+".join(parts))


def _is_qt_alive(obj) -> bool:
    """Return True if a Qt object reference is non-null and not C++-deleted."""
    return obj is not None and not (isinstance(obj, sip.simplewrapper) and sip.isdeleted(obj))


def is_editable_text_widget(widget) -> bool:
    """Return True when `widget` is an editable text input (excluding read-only views)."""
    if not _is_qt_alive(widget):
        return False
    if isinstance(widget, (QLineEdit, QPlainTextEdit, QTextEdit)):
        try:
            return not widget.isReadOnly()
        except RuntimeError:
            return False
    return False


class WindowArrowKeyFilter(QObject):
    """Focus-tracked arrow-key interceptor scoped to a single top-level window.

    Tracks `QApplication.focusChanged` so whichever non-text child widget inside
    `target_window` currently holds focus has its arrow keys intercepted without
    installing a global application event filter or altering `Tab`/`Space` focus.
    """

    ARROW_KEYS = frozenset((Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down))

    def __init__(
        self,
        target_window: QWidget,
        on_arrow_key,
        watch_window: bool = True,
        intercept_all_keys: bool = False,
    ):
        super().__init__(target_window)
        self._window = target_window
        self._on_arrow_key = on_arrow_key
        self._watch_window = watch_window
        self._intercept_all_keys = bool(intercept_all_keys)
        self._watched_widget = None
        self._active = False
        self._dispatching = False

        target_window.destroyed.connect(self.detach)
        self.attach()

    def attach(self):
        """Attach (or reattach after detach()) focus tracking and event filters."""
        if not _is_qt_alive(self._window):
            return
        if not self._active:
            self._active = True
            if self._watch_window:
                self._window.installEventFilter(self)
            app = QApplication.instance()
            if app is not None:
                app.focusChanged.connect(self._on_focus_changed)
        app = QApplication.instance()
        focus_w = self._window.focusWidget()
        if focus_w is None and app is not None:
            focus_w = app.focusWidget()
        self._sync_watched_widget(focus_w)

    def _on_focus_changed(self, _old, new):
        if self._active:
            self._sync_watched_widget(new)

    def _sync_watched_widget(self, widget):
        prev = self._watched_widget
        self._watched_widget = None
        if _is_qt_alive(prev):
            try:
                prev.removeEventFilter(self)
            except RuntimeError:
                pass

        if not self._active or not _is_qt_alive(self._window) or not _is_qt_alive(widget):
            return
        if widget is self._window:
            return

        try:
            same_window = widget.window() is self._window
        except RuntimeError:
            same_window = False

        if same_window:
            widget.installEventFilter(self)
            self._watched_widget = widget

    def handle_key_event(self, obj, event) -> bool:
        if not self._active or self._dispatching or not _is_qt_alive(self._window):
            return False
        if event.type() != QEvent.Type.KeyPress:
            return False
        if not self._intercept_all_keys and event.key() not in self.ARROW_KEYS:
            return False

        app = QApplication.instance()
        if app is not None and app.activePopupWidget() is not None:
            return False

        focus_w = self._window.focusWidget()
        target_w = focus_w if focus_w is not None else obj
        if is_editable_text_widget(target_w):
            return False

        return bool(self._on_arrow_key(obj, event))

    def eventFilter(self, obj, event):
        if event.type() != QEvent.Type.KeyPress:
            return False
        return self.handle_key_event(obj, event)

    def detach(self, *_args):
        if not self._active:
            return
        self._active = False

        app = QApplication.instance()
        if app is not None:
            try:
                app.focusChanged.disconnect(self._on_focus_changed)
            except Exception:
                pass

        prev = self._watched_widget
        self._watched_widget = None
        if _is_qt_alive(prev):
            try:
                prev.removeEventFilter(self)
            except RuntimeError:
                pass

        if self._watch_window and _is_qt_alive(self._window):
            try:
                self._window.removeEventFilter(self)
            except RuntimeError:
                pass


