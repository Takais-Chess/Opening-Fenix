import os
import time
from typing import Any, Dict, List, Optional, Tuple

import chess
from PyQt6 import sip
from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from opening_fenix.core.data_tools import get_base_path
from opening_fenix.core.services.update_service import get_config_dict
from opening_fenix.core.services.variation_tree_builder import (
    format_level_counts,
    format_prio_pct,
)
from opening_fenix.core.translation import tr_ui
from opening_fenix.core.utils import matches_variation_name
from opening_fenix.gui.piece_set_manager import (
    DEFAULT_PIECE_SET,
    bake_piece_pixmaps,
    clamp_piece_scale,
)
from opening_fenix.gui.scaling import scale
from opening_fenix.gui.styles import COLORS
from opening_fenix.gui.widgets.board_widget import (
    PIECE_KEY_MAP,
    THEMES,
    resolve_board_theme_colors,
)

_MINI_SVG_RENDERERS: Optional[Dict[str, QSvgRenderer]] = None
_MINI_PIECE_PIXMAPS: Dict[Tuple[str, int, float, int], Dict[str, QPixmap]] = {}

_UNICODE_PIECES = {
    "wK": "♔",
    "wQ": "♕",
    "wR": "♖",
    "wB": "♗",
    "wN": "♘",
    "wP": "♙",
    "bK": "♚",
    "bQ": "♛",
    "bR": "♜",
    "bB": "♝",
    "bN": "♞",
    "bP": "♟",
}

_ROLE_NODE = Qt.ItemDataRole.UserRole
_ROLE_TRAIL = Qt.ItemDataRole.UserRole + 1
_ROLE_ACTIVE = Qt.ItemDataRole.UserRole + 2
_ROLE_SHOW_FOLDER = Qt.ItemDataRole.UserRole + 3


def _get_mini_svg_renderers() -> Dict[str, QSvgRenderer]:
    global _MINI_SVG_RENDERERS
    if _MINI_SVG_RENDERERS is not None:
        return _MINI_SVG_RENDERERS
    renderers: Dict[str, QSvgRenderer] = {}
    assets_path = os.path.join(get_base_path(), "assets", "pieces")
    for color in ("w", "b"):
        for piece in ("P", "N", "B", "R", "Q", "K"):
            key = f"{color}{piece}"
            svg_path = os.path.join(assets_path, f"{key}.svg")
            if os.path.exists(svg_path):
                renderer = QSvgRenderer(svg_path)
                if renderer.isValid():
                    renderers[key] = renderer
    _MINI_SVG_RENDERERS = renderers
    return _MINI_SVG_RENDERERS


def _get_mini_piece_pixmaps(
    dpr: float,
    sq_size: float,
    piece_set: str = DEFAULT_PIECE_SET,
    piece_scale: int = 100,
) -> Dict[str, QPixmap]:
    sq_px = max(1, int(round(sq_size)))
    eff_set = piece_set or DEFAULT_PIECE_SET
    eff_scale = clamp_piece_scale(piece_scale)
    cache_key = (eff_set, eff_scale, round(float(dpr), 2), sq_px)
    cached = _MINI_PIECE_PIXMAPS.get(cache_key)
    if cached is not None:
        return cached

    pixmaps = bake_piece_pixmaps(eff_set, float(sq_px), float(dpr), piece_scale=eff_scale)

    if len(_MINI_PIECE_PIXMAPS) > 16:
        _MINI_PIECE_PIXMAPS.clear()
    _MINI_PIECE_PIXMAPS[cache_key] = pixmaps
    return pixmaps


def _is_node_disabled(node: Optional[Dict[str, Any]]) -> bool:
    """Returns True if a variation node has zero active repertoire moves across all levels."""
    if not isinstance(node, dict):
        return False
    level_counts = node.get("level_counts")
    if not level_counts:
        return True
    return not any(int(c) > 0 for c in level_counts)


def _draw_folder_icon(
    painter: QPainter, rect: QRectF, active: bool, disabled: bool = False
) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    w = rect.width()
    h = rect.height()
    x = rect.left()
    y = rect.top()

    if active:
        body_color = QColor(255, 255, 255, 210 if disabled else 235)
        tab_color = QColor(255, 255, 255, 175 if disabled else 195)
    elif disabled:
        body_color = QColor("#bfb5ad")
        tab_color = QColor("#a99e95")
    else:
        body_color = QColor("#f0b429")
        tab_color = QColor("#d99b16")

    # Back folder tab
    tab_path = QPainterPath()
    tab_path.addRoundedRect(QRectF(x, y, w * 0.48, h * 0.45), 1.5, 1.5)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(tab_color)
    painter.drawPath(tab_path)

    # Main folder body
    body_path = QPainterPath()
    body_path.addRoundedRect(QRectF(x, y + h * 0.22, w, h * 0.78), 2.0, 2.0)
    painter.setBrush(body_color)
    painter.drawPath(body_path)
    painter.restore()


def _draw_pawn_icon(painter: QPainter, rect: QRectF, color: QColor) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    cx = rect.center().x()
    top = rect.top()
    w = rect.width()
    h = rect.height()

    # Head
    head_r = w * 0.19
    painter.drawEllipse(QPointF(cx, top + head_r + h * 0.06), head_r, head_r)

    # Collar + body
    body = QPolygonF(
        [
            QPointF(cx - w * 0.14, top + h * 0.42),
            QPointF(cx + w * 0.14, top + h * 0.42),
            QPointF(cx + w * 0.26, top + h * 0.78),
            QPointF(cx - w * 0.26, top + h * 0.78),
        ]
    )
    painter.drawPolygon(body)

    # Base
    base_path = QPainterPath()
    base_path.addRoundedRect(
        QRectF(cx - w * 0.34, top + h * 0.76, w * 0.68, h * 0.18),
        1.5,
        1.5,
    )
    painter.drawPath(base_path)
    painter.restore()


def _draw_chevron(painter: QPainter, rect: QRectF, color: QColor) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    cx = rect.center().x()
    cy = rect.center().y()
    hw = rect.width() * 0.24
    hh = rect.height() * 0.34
    tri = QPolygonF(
        [
            QPointF(cx - hw, cy - hh),
            QPointF(cx + hw * 1.15, cy),
            QPointF(cx - hw, cy + hh),
        ]
    )
    painter.drawPolygon(tri)
    painter.restore()


class MiniChessBoardWidget(QWidget):
    """Lightweight read-only mini chessboard painted cleanly at a fixed square size."""

    def __init__(self, size_px: Optional[int] = None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        s = int(size_px if size_px is not None else scale(200))
        self.setFixedSize(s, s)
        self._light_color, self._dark_color = THEMES["Braun (Klassisch)"]
        self._piece_set = DEFAULT_PIECE_SET
        self._piece_scale = 100
        self._flipped = False
        self._fen = chess.STARTING_FEN
        self._board = chess.Board()

    def set_theme(
        self,
        theme_name: Optional[str],
        custom_light: Optional[str] = None,
        custom_dark: Optional[str] = None,
        custom_themes: Optional[dict] = None,
        piece_set: Optional[str] = None,
        piece_scale: Optional[int] = None,
    ) -> None:
        cfg = None
        if custom_light is None or custom_dark is None or custom_themes is None or piece_set is None or piece_scale is None:
            try:
                cfg = get_config_dict()
            except Exception:
                cfg = {}
        eff_light = custom_light if custom_light is not None else (cfg or {}).get("custom_board_light")
        eff_dark = custom_dark if custom_dark is not None else (cfg or {}).get("custom_board_dark")
        eff_themes = custom_themes if custom_themes is not None else (cfg or {}).get("custom_board_themes")
        eff_set = piece_set if piece_set is not None else ((cfg or {}).get("piece_set") or DEFAULT_PIECE_SET)
        eff_scale = clamp_piece_scale(
            piece_scale if piece_scale is not None else ((cfg or {}).get("piece_scale") if (cfg or {}).get("piece_scale") is not None else 100)
        )

        light, dark = resolve_board_theme_colors(
            theme_name,
            custom_light=eff_light,
            custom_dark=eff_dark,
            custom_themes=eff_themes,
        )

        if (
            light != self._light_color
            or dark != self._dark_color
            or eff_set != self._piece_set
            or eff_scale != self._piece_scale
        ):
            self._light_color = light
            self._dark_color = dark
            self._piece_set = eff_set
            self._piece_scale = eff_scale
            self.update()

    def set_flipped(self, flipped: bool) -> None:
        new_flipped = bool(flipped)
        if new_flipped != self._flipped:
            self._flipped = new_flipped
            self.update()

    def set_fen(self, fen: Optional[str]) -> None:
        target = fen.strip() if isinstance(fen, str) and fen.strip() else chess.STARTING_FEN
        if target == self._fen:
            return
        try:
            board = chess.Board(target)
        except Exception:
            board = chess.Board()
        self._fen = target
        self._board = board
        self.update()

    def paintEvent(self, event) -> None:
        w = float(self.width())
        h = float(self.height())
        if w <= 0 or h <= 0:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        radius = float(scale(8))
        clip_path = QPainterPath()
        clip_path.addRoundedRect(QRectF(0.0, 0.0, w, h), radius, radius)
        painter.setClipPath(clip_path)

        # Paint light base then dark squares so there are zero fractional-DPI seams
        painter.fillRect(QRectF(0.0, 0.0, w, h), self._light_color)

        sq = w / 8.0
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        for vis_row in range(8):
            y0 = vis_row * sq
            y1 = (vis_row + 1) * sq
            for vis_col in range(8):
                if (vis_row + vis_col) % 2 == 1:
                    x0 = vis_col * sq
                    x1 = (vis_col + 1) * sq
                    painter.fillRect(QRectF(x0, y0, x1 - x0, y1 - y0), self._dark_color)

        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        dpr = self.devicePixelRatioF() or 1.0
        pixmaps = _get_mini_piece_pixmaps(dpr, sq, piece_set=self._piece_set, piece_scale=self._piece_scale)
        fallback_font = QFont("Segoe UI Symbol", max(8, int(sq * 0.65)))

        for sq_idx, piece in self._board.piece_map().items():
            file_idx = chess.square_file(sq_idx)
            rank_idx = chess.square_rank(sq_idx)
            if self._flipped:
                vis_col = 7 - file_idx
                vis_row = rank_idx
            else:
                vis_col = file_idx
                vis_row = 7 - rank_idx

            cell_rect = QRectF(vis_col * sq, vis_row * sq, sq, sq)
            key = PIECE_KEY_MAP.get((piece.piece_type, piece.color))
            pm = pixmaps.get(key) if key else None
            if pm is not None and not pm.isNull():
                inset = max(0.5, sq * 0.04)
                target_rect = cell_rect.adjusted(inset, inset, -inset, -inset)
                painter.drawPixmap(target_rect, pm, QRectF(pm.rect()))
            elif key and key in _UNICODE_PIECES:
                painter.setFont(fallback_font)
                painter.setPen(QColor("#1e1b18"))
                painter.drawText(cell_rect, Qt.AlignmentFlag.AlignCenter, _UNICODE_PIECES[key])

        # Subtle inner border around the mini-board
        painter.setClipping(False)
        painter.setPen(QPen(QColor(62, 39, 35, 45), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), radius, radius)
        painter.end()


class _ColumnRowDelegate(QStyledItemDelegate):
    """Paints compact Miller column rows with active, parent-trail, folder, and chevron cues."""

    def sizeHint(self, option, index):
        return QSize(max(1, option.rect.width()), scale(32))

    def paint(self, painter: QPainter, option, index) -> None:
        node = index.data(_ROLE_NODE) or {}
        is_trail = bool(index.data(_ROLE_TRAIL))
        is_active = bool(index.data(_ROLE_ACTIVE))
        show_folder = bool(index.data(_ROLE_SHOW_FOLDER))
        is_disabled = _is_node_disabled(node)
        has_children = bool(node.get("children"))
        name = str(node.get("name") or "")

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        pill_rect = QRectF(option.rect).adjusted(
            float(scale(4)), float(scale(1)), -float(scale(4)), -float(scale(1))
        )
        radius = float(scale(7))

        if is_active:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(
                QColor("#9e9087") if is_disabled else QColor(COLORS["burnt_orange"])
            )
            painter.drawRoundedRect(pill_rect, radius, radius)
        elif is_trail:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(
                QColor(121, 85, 72, 26) if is_disabled else QColor(211, 84, 0, 42)
            )
            painter.drawRoundedRect(pill_rect, radius, radius)

        left_x = pill_rect.left() + float(scale(9))
        right_x = pill_rect.right() - float(scale(8))

        if show_folder:
            fw = float(scale(14))
            fh = float(scale(11))
            f_rect = QRectF(left_x, pill_rect.center().y() - fh / 2.0, fw, fh)
            _draw_folder_icon(painter, f_rect, active=is_active, disabled=is_disabled)
            left_x += fw + float(scale(7))

        if has_children:
            cw = float(scale(10))
            ch = float(scale(10))
            c_rect = QRectF(right_x - cw, pill_rect.center().y() - ch / 2.0, cw, ch)
            if is_active:
                c_color = QColor("#ffffff")
            elif is_disabled:
                c_color = QColor("#bdb0a8")
            elif is_trail:
                c_color = QColor(COLORS["burnt_orange"])
            else:
                c_color = QColor("#8d6e63")
            _draw_chevron(painter, c_rect, c_color)
            right_x -= cw + float(scale(5))

        font = QFont(option.font)
        font.setWeight(
            QFont.Weight.DemiBold if (is_active or is_trail) else QFont.Weight.Normal
        )
        painter.setFont(font)
        if is_active:
            text_color = QColor("#ffffff")
        elif is_disabled:
            text_color = QColor("#a6968c")
        else:
            text_color = QColor(COLORS["brown_text"])
        painter.setPen(text_color)

        text_rect = QRectF(left_x, pill_rect.top(), max(4.0, right_x - left_x), pill_rect.height())
        fm = QFontMetrics(font)
        elided = fm.elidedText(name, Qt.TextElideMode.ElideRight, int(text_rect.width()))
        painter.drawText(
            text_rect,
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            elided,
        )
        painter.restore()


class _MillerColumnList(QListWidget):
    """Frameless mouse-tracked list widget for one Miller column."""

    row_hovered = pyqtSignal(int, QPoint)
    row_clicked = pyqtSignal(int)
    entered = pyqtSignal()

    def __init__(self, col_index: int, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.col_index = col_index
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setItemDelegate(_ColumnRowDelegate(self))
        self.setStyleSheet("QListWidget { background: transparent; border: none; outline: none; }")

    def enterEvent(self, event) -> None:
        self.entered.emit()
        super().enterEvent(event)

    def mouseMoveEvent(self, event) -> None:
        row = self.indexAt(event.position().toPoint()).row()
        if row >= 0:
            self.row_hovered.emit(row, event.globalPosition().toPoint())
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            row = self.indexAt(event.position().toPoint()).row()
            if row >= 0:
                self.row_clicked.emit(row)
                event.accept()
                return
        super().mouseReleaseEvent(event)


class _RootRowButton(QWidget):
    """Pinned top row inside Column 0 (Start Position / Alle <Repo>)."""

    hovered = pyqtSignal()
    clicked = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setFixedHeight(scale(34))
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._text = tr_ui("variation_popover.start_position", "Start Position")
        self._is_active = False

    def set_text(self, text: str) -> None:
        if text != self._text:
            self._text = text
            self.setToolTip("")
            self.update()

    def set_active(self, active: bool) -> None:
        active = bool(active)
        if active != self._is_active:
            self._is_active = active
            self.update()

    def enterEvent(self, event) -> None:
        super().enterEvent(event)

    def mouseMoveEvent(self, event) -> None:
        self.hovered.emit()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        if sip.isdeleted(self):
            return
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            pill_rect = QRectF(self.rect()).adjusted(
                float(scale(4)), float(scale(1)), -float(scale(4)), -float(scale(1))
            )
            radius = float(scale(7))

            if self._is_active:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(COLORS["burnt_orange"]))
                painter.drawRoundedRect(pill_rect, radius, radius)

            icon_s = float(scale(14))
            left_x = pill_rect.left() + float(scale(9))
            icon_rect = QRectF(left_x, pill_rect.center().y() - icon_s / 2.0, icon_s, icon_s)
            icon_color = QColor("#ffffff") if self._is_active else QColor(COLORS["light_text"])
            _draw_pawn_icon(painter, icon_rect, icon_color)

            font = QFont(self.font())
            font.setWeight(QFont.Weight.DemiBold if self._is_active else QFont.Weight.Medium)
            painter.setFont(font)
            painter.setPen(
                QColor("#ffffff") if self._is_active else QColor(COLORS["brown_text"])
            )

            text_left = left_x + icon_s + float(scale(7))
            text_rect = QRectF(
                text_left,
                pill_rect.top(),
                max(4.0, pill_rect.right() - float(scale(8)) - text_left),
                pill_rect.height(),
            )
            fm = QFontMetrics(font)
            elided = fm.elidedText(self._text, Qt.TextElideMode.ElideRight, int(text_rect.width()))
            if elided != self._text and self.toolTip() != self._text:
                self.setToolTip(self._text)
            elif elided == self._text and self.toolTip():
                self.setToolTip("")
            painter.drawText(
                text_rect,
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                elided,
            )
        finally:
            painter.end()


def _make_v_divider(parent: QWidget) -> QFrame:
    div = QFrame(parent)
    div.setFixedWidth(1)
    div.setStyleSheet("background-color: rgba(62, 39, 35, 0.12); border: none;")
    return div


class VariationTreePopover(QFrame):
    """Fixed-geometry Miller-columns popover with a live mini chessboard preview."""

    item_selected = pyqtSignal(dict)

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        # NoDropShadowWindowHint: Windows adds a native CS_DROPSHADOW to Qt::Popup windows, which is drawn
        # around the full (transparent) window rect and shows up as a hard dark line on the right/bottom edges.
        self.setWindowFlags(
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setStyleSheet("VariationTreePopover { background: transparent; border: none; }")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._tree_data: Dict[str, Any] = {
            "max_depth": 1,
            "levels": [1],
            "root": {"fen": chess.STARTING_FEN, "priority": 1.0, "level_counts": [0]},
            "nodes": [],
        }
        self._num_cols = 1
        self._col_width = scale(192)
        self._trail_rows: List[Optional[int]] = [None, None, None]
        self._active_col = -1
        self._previewed_key: Any = None
        self._closed_at = 0.0
        self._last_hover_global_pos: Optional[QPoint] = None
        self._pending_hover: Optional[Tuple[int, int]] = None

        self._hover_intent_timer = QTimer(self)
        self._hover_intent_timer.setSingleShot(True)
        self._hover_intent_timer.setInterval(110)
        self._hover_intent_timer.timeout.connect(self._flush_pending_hover)

        self._shadow_margin = scale(10)
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(
            self._shadow_margin,
            self._shadow_margin,
            self._shadow_margin,
            self._shadow_margin,
        )
        outer_layout.setSpacing(0)

        self._card = QFrame(self)
        self._card.setObjectName("VariationPopoverCard")
        self._card.setStyleSheet(
            f"""
            QFrame#VariationPopoverCard {{
                background-color: {COLORS['beige']};
                border: 1px solid {COLORS['border']};
                border-radius: {scale(14)}px;
            }}
            """
        )
        shadow = QGraphicsDropShadowEffect(self._card)
        shadow.setBlurRadius(scale(20))
        shadow.setOffset(0, scale(6))
        shadow.setColor(QColor(62, 39, 35, 48))
        self._card.setGraphicsEffect(shadow)
        outer_layout.addWidget(self._card)

        card_layout = QHBoxLayout(self._card)
        card_layout.setContentsMargins(scale(10), scale(10), scale(10), scale(10))
        card_layout.setSpacing(0)

        # Column 0 (pinned root row + v1 list)
        self._col0_container = QWidget(self._card)
        col0_layout = QVBoxLayout(self._col0_container)
        col0_layout.setContentsMargins(0, 0, scale(4), 0)
        col0_layout.setSpacing(scale(4))

        self._root_row = _RootRowButton(self._col0_container)
        self._root_row.hovered.connect(self._on_root_hovered)
        self._root_row.clicked.connect(self._on_root_clicked)
        col0_layout.addWidget(self._root_row)

        root_h_div = QFrame(self._col0_container)
        root_h_div.setFixedHeight(1)
        root_h_div.setStyleSheet("background-color: rgba(62, 39, 35, 0.12); border: none;")
        col0_layout.addWidget(root_h_div)

        self._col0 = _MillerColumnList(0, self._col0_container)
        col0_layout.addWidget(self._col0, 1)
        card_layout.addWidget(self._col0_container)

        self._div_01 = _make_v_divider(self._card)
        card_layout.addWidget(self._div_01)

        # Column 1 (v2 list)
        self._col1_container = QWidget(self._card)
        col1_layout = QVBoxLayout(self._col1_container)
        col1_layout.setContentsMargins(scale(4), 0, scale(4), 0)
        col1_layout.setSpacing(0)
        self._col1 = _MillerColumnList(1, self._col1_container)
        col1_layout.addWidget(self._col1, 1)
        card_layout.addWidget(self._col1_container)

        self._div_12 = _make_v_divider(self._card)
        card_layout.addWidget(self._div_12)

        # Column 2 (v3 list)
        self._col2_container = QWidget(self._card)
        col2_layout = QVBoxLayout(self._col2_container)
        col2_layout.setContentsMargins(scale(4), 0, scale(4), 0)
        col2_layout.setSpacing(0)
        self._col2 = _MillerColumnList(2, self._col2_container)
        col2_layout.addWidget(self._col2, 1)
        card_layout.addWidget(self._col2_container)

        self._div_preview = _make_v_divider(self._card)
        card_layout.addWidget(self._div_preview)

        # Fixed Right Preview Pane
        self._preview_pane = QWidget(self._card)
        self._preview_width = scale(224)
        self._preview_pane.setFixedWidth(self._preview_width)
        pv_layout = QVBoxLayout(self._preview_pane)
        pv_layout.setContentsMargins(scale(12), scale(2), scale(12), scale(4))
        pv_layout.setSpacing(0)

        self.mini_board = MiniChessBoardWidget(scale(200), self._preview_pane)
        pv_layout.addWidget(self.mini_board, 0, Qt.AlignmentFlag.AlignHCenter)
        pv_layout.addSpacing(scale(10))

        meta_label_style = f"color: #795548; font-size: {scale(12)}px; font-weight: normal; border: none;"
        meta_val_style = f"color: {COLORS['brown_text']}; font-size: {scale(12)}px; font-weight: 600; border: none;"

        prio_row = QHBoxLayout()
        prio_row.setContentsMargins(0, 0, 0, scale(3))
        self._lbl_prio_title = QLabel(tr_ui("variation_popover.prio_label", "Prio"), self._preview_pane)
        self._lbl_prio_title.setStyleSheet(meta_label_style)
        self._lbl_prio_val = QLabel("—", self._preview_pane)
        self._lbl_prio_val.setStyleSheet(meta_val_style)
        prio_row.addWidget(self._lbl_prio_title)
        prio_row.addStretch(1)
        prio_row.addWidget(self._lbl_prio_val)
        pv_layout.addLayout(prio_row)

        moves_row = QHBoxLayout()
        moves_row.setContentsMargins(0, 0, 0, 0)
        self._lbl_moves_title = QLabel(tr_ui("variation_popover.moves_label", "Züge"), self._preview_pane)
        self._lbl_moves_title.setStyleSheet(meta_label_style)
        self._lbl_moves_val = QLabel("0", self._preview_pane)
        self._lbl_moves_val.setStyleSheet(meta_val_style)
        moves_row.addWidget(self._lbl_moves_title)
        moves_row.addStretch(1)
        moves_row.addWidget(self._lbl_moves_val)
        pv_layout.addLayout(moves_row)

        pv_layout.addSpacing(scale(8))
        badge_row = QHBoxLayout()
        badge_row.setContentsMargins(0, 0, 0, 0)
        self._lbl_status_badge = QLabel(
            tr_ui("variation_popover.disabled_badge", "Inaktiv"),
            self._preview_pane,
        )
        self._lbl_status_badge.setStyleSheet(
            f"""
            QLabel {{
                background-color: rgba(121, 85, 72, 0.12);
                color: #8d6e63;
                border: 1px solid rgba(121, 85, 72, 0.22);
                border-radius: {scale(9)}px;
                padding: {scale(2)}px {scale(8)}px;
                font-size: {scale(11)}px;
                font-weight: 600;
            }}
            """
        )
        self._lbl_status_badge.setVisible(False)
        badge_row.addWidget(self._lbl_status_badge)
        badge_row.addStretch(1)
        pv_layout.addLayout(badge_row)
        pv_layout.addStretch(1)

        card_layout.addWidget(self._preview_pane)

        self._columns = [self._col0, self._col1, self._col2]
        for col in self._columns:
            col.row_hovered.connect(lambda r, gp, c=col.col_index: self._on_col_row_hovered(c, r, gp))
            col.row_clicked.connect(lambda r, c=col.col_index: self._on_col_row_clicked(c, r))
            col.entered.connect(lambda c=col.col_index: self._on_col_entered(c))

    def set_board_appearance(
        self,
        theme_name: Optional[str],
        flipped: bool,
        custom_light: Optional[str] = None,
        custom_dark: Optional[str] = None,
        custom_themes: Optional[dict] = None,
        piece_set: Optional[str] = None,
        piece_scale: Optional[int] = None,
    ) -> None:
        self.mini_board.set_theme(
            theme_name,
            custom_light=custom_light,
            custom_dark=custom_dark,
            custom_themes=custom_themes,
            piece_set=piece_set,
            piece_scale=piece_scale,
        )
        self.mini_board.set_flipped(flipped)

    def set_data(
        self,
        tree_data: Optional[Dict[str, Any]],
        root_label: Optional[str] = None,
        active_path: Optional[Tuple[Optional[str], Optional[str], Optional[str]]] = None,
        active_filter_name: Optional[str] = None,
    ) -> None:
        self._hover_intent_timer.stop()
        self._pending_hover = None
        self._last_hover_global_pos = None
        self._previewed_key = None

        self._tree_data = tree_data or {
            "max_depth": 1,
            "levels": [1],
            "root": {"fen": chess.STARTING_FEN, "priority": 1.0, "level_counts": [0]},
            "nodes": [],
        }

        self._lbl_prio_title.setText(tr_ui("variation_popover.prio_label", "Prio"))
        self._lbl_moves_title.setText(tr_ui("variation_popover.moves_label", "Züge"))
        self._lbl_status_badge.setText(tr_ui("variation_popover.disabled_badge", "Inaktiv"))
        self._root_row.set_text(
            root_label or tr_ui("variation_popover.start_position", "Start Position")
        )

        nodes: List[Dict[str, Any]] = self._tree_data.get("nodes") or []
        self._num_cols = max(1, min(3, int(self._tree_data.get("max_depth", 1))))

        # Lock column visibility strictly for the repertoire's max depth (never changes on hover)
        self._div_01.setVisible(self._num_cols >= 2)
        self._col1_container.setVisible(self._num_cols >= 2)
        self._div_12.setVisible(self._num_cols >= 3)
        self._col2_container.setVisible(self._num_cols >= 3)

        # Compute fixed geometry sized once for the active screen and max depth
        anchor_w = self.parentWidget()
        screen = (
            (anchor_w.screen() if anchor_w is not None else None)
            or QApplication.screenAt(QCursor.pos())
            or QApplication.primaryScreen()
        )
        avail = screen.availableGeometry() if screen else QRect(0, 0, 1280, 720)
        avail_w = max(scale(500), avail.width() - scale(32))
        avail_h = max(scale(320), avail.height() - scale(80))

        card_pad_h = scale(20)
        dividers_w = self._num_cols + 1
        max_total_col_w = avail_w - 2 * self._shadow_margin - card_pad_h - dividers_w - self._preview_width
        col_w = min(scale(192), max(scale(130), max_total_col_w // self._num_cols))
        self._col_width = col_w

        self._col0_container.setFixedWidth(col_w)
        self._col1_container.setFixedWidth(col_w)
        self._col2_container.setFixedWidth(col_w)

        row_h = scale(32)
        col0_need = scale(34) + scale(5) + scale(20) + len(nodes) * row_h + scale(12)
        max_v2 = max((len(n.get("children") or ()) for n in nodes), default=0)
        col1_need = max_v2 * row_h + scale(24)
        preview_need = scale(200) + scale(104)
        card_h = max(scale(290), min(scale(420), avail_h - 2 * self._shadow_margin, max(col0_need, col1_need, preview_need)))
        card_w = card_pad_h + dividers_w + self._num_cols * col_w + self._preview_width

        self.setFixedSize(card_w + 2 * self._shadow_margin, card_h + 2 * self._shadow_margin)

        # Populate Column 0
        self._populate_list(self._col0, nodes, show_folder=True, col_w=col_w)
        self._populate_list(self._col1, [], show_folder=False, col_w=col_w)
        self._populate_list(self._col2, [], show_folder=False, col_w=col_w)

        # Initial pre-selection
        init_col, init_rows = self._resolve_initial_selection(nodes, active_path, active_filter_name)
        if init_col == -1:
            self._apply_selection(-1, 0)
        elif init_col == 0:
            self._apply_selection(0, init_rows[0])
            self._scroll_to_row(0, init_rows[0])
        elif init_col == 1:
            self._apply_selection(0, init_rows[0])
            self._apply_selection(1, init_rows[1])
            self._scroll_to_row(0, init_rows[0])
            self._scroll_to_row(1, init_rows[1])
        elif init_col == 2:
            self._apply_selection(0, init_rows[0])
            self._apply_selection(1, init_rows[1])
            self._apply_selection(2, init_rows[2])
            self._scroll_to_row(0, init_rows[0])
            self._scroll_to_row(1, init_rows[1])
            self._scroll_to_row(2, init_rows[2])

    def _populate_list(
        self,
        list_widget: _MillerColumnList,
        nodes: List[Dict[str, Any]],
        show_folder: bool,
        col_w: int,
    ) -> None:
        list_widget.setUpdatesEnabled(False)
        try:
            list_widget.clear()
            fm = QFontMetrics(list_widget.font())
            reserved = scale(32) + (scale(21) if show_folder else 0)
            avail_text_w = max(40, col_w - reserved)
            for node in nodes:
                item = QListWidgetItem(list_widget)
                item.setData(_ROLE_NODE, node)
                item.setData(_ROLE_TRAIL, False)
                item.setData(_ROLE_ACTIVE, False)
                item.setData(_ROLE_SHOW_FOLDER, show_folder)
                name = str(node.get("name") or "")
                if fm.horizontalAdvance(name) > avail_text_w:
                    item.setToolTip(name)
        finally:
            list_widget.setUpdatesEnabled(True)

    @staticmethod
    def _node_matches(node: Dict[str, Any], target: Optional[str]) -> bool:
        if not target:
            return False
        t = str(target).strip()
        if not t:
            return False
        if node.get("name") == t or node.get("filter_name") == t:
            return True
        raw_name = node.get("raw_name")
        if raw_name and matches_variation_name(raw_name, t):
            return True
        return matches_variation_name(node.get("name"), t)

    def _resolve_initial_selection(
        self,
        nodes: List[Dict[str, Any]],
        active_path: Optional[Tuple[Optional[str], Optional[str], Optional[str]]],
        active_filter_name: Optional[str],
    ) -> Tuple[int, List[int]]:
        if active_path and any(active_path):
            v1, v2, v3 = active_path
            for r0, n1 in enumerate(nodes):
                if self._node_matches(n1, v1):
                    if v2:
                        for r1, n2 in enumerate(n1.get("children") or ()):
                            if self._node_matches(n2, v2):
                                if v3:
                                    for r2, n3 in enumerate(n2.get("children") or ()):
                                        if self._node_matches(n3, v3):
                                            return 2, [r0, r1, r2]
                                return 1, [r0, r1]
                    return 0, [r0]

        if active_filter_name:
            for r0, n1 in enumerate(nodes):
                if self._node_matches(n1, active_filter_name):
                    return 0, [r0]
                for r1, n2 in enumerate(n1.get("children") or ()):
                    if self._node_matches(n2, active_filter_name):
                        return 1, [r0, r1]
                    for r2, n3 in enumerate(n2.get("children") or ()):
                        if self._node_matches(n3, active_filter_name):
                            return 2, [r0, r1, r2]

        return -1, []

    def _scroll_to_row(self, col_idx: int, row: int) -> None:
        lst = self._columns[col_idx]
        item = lst.item(row)
        if item is not None:
            lst.scrollToItem(item, QAbstractItemView.ScrollHint.PositionAtCenter)

    def _set_col_highlights(
        self,
        col_idx: int,
        trail_row: Optional[int],
        active_row: Optional[int],
    ) -> None:
        lst = self._columns[col_idx]
        lst.setUpdatesEnabled(False)
        try:
            for i in range(lst.count()):
                it = lst.item(i)
                it.setData(_ROLE_TRAIL, trail_row is not None and i == trail_row)
                it.setData(_ROLE_ACTIVE, active_row is not None and i == active_row)
        finally:
            lst.setUpdatesEnabled(True)
            lst.viewport().update()

    def _apply_selection(self, col_idx: int, row: int) -> None:
        nodes = self._tree_data.get("nodes") or []

        if col_idx == -1:
            self._active_col = -1
            self._trail_rows = [None, None, None]
            self._root_row.set_active(True)
            self._set_col_highlights(0, None, None)
            self._populate_list(self._col1, [], show_folder=False, col_w=self._col_width)
            self._populate_list(self._col2, [], show_folder=False, col_w=self._col_width)
            self._update_preview_pane(("ROOT",), self._tree_data.get("root") or {})
            return

        if col_idx == 0:
            if not (0 <= row < len(nodes)):
                return
            n1 = nodes[row]
            self._active_col = 0
            self._trail_rows = [row, None, None]
            self._root_row.set_active(False)
            self._set_col_highlights(0, None, row)
            if self._num_cols >= 2:
                self._populate_list(
                    self._col1, n1.get("children") or [], show_folder=False, col_w=self._col_width
                )
            if self._num_cols >= 3:
                self._populate_list(self._col2, [], show_folder=False, col_w=self._col_width)
            self._update_preview_pane((0, row), n1)
            return

        if col_idx == 1:
            r0 = self._trail_rows[0]
            if r0 is None or not (0 <= r0 < len(nodes)):
                return
            n1 = nodes[r0]
            c1 = n1.get("children") or []
            if not (0 <= row < len(c1)):
                return
            n2 = c1[row]
            self._active_col = 1
            self._trail_rows = [r0, row, None]
            self._root_row.set_active(False)
            self._set_col_highlights(0, r0, None)
            self._set_col_highlights(1, None, row)
            if self._num_cols >= 3:
                self._populate_list(
                    self._col2, n2.get("children") or [], show_folder=False, col_w=self._col_width
                )
            self._update_preview_pane((0, r0, 1, row), n2)
            return

        if col_idx == 2:
            r0, r1 = self._trail_rows[0], self._trail_rows[1]
            if r0 is None or r1 is None or not (0 <= r0 < len(nodes)):
                return
            c1 = nodes[r0].get("children") or []
            if not (0 <= r1 < len(c1)):
                return
            c2 = c1[r1].get("children") or []
            if not (0 <= row < len(c2)):
                return
            n3 = c2[row]
            self._active_col = 2
            self._trail_rows = [r0, r1, row]
            self._root_row.set_active(False)
            self._set_col_highlights(0, r0, None)
            self._set_col_highlights(1, r1, None)
            self._set_col_highlights(2, None, row)
            self._update_preview_pane((0, r0, 1, r1, 2, row), n3)

    def _update_preview_pane(self, key: Any, node: Dict[str, Any]) -> None:
        if key == self._previewed_key:
            return
        self._previewed_key = key
        self.mini_board.set_fen(node.get("fen") or chess.STARTING_FEN)
        self._lbl_prio_val.setText(format_prio_pct(node.get("priority")))
        self._lbl_moves_val.setText(format_level_counts(node.get("level_counts")))
        is_disabled = (key != ("ROOT",)) and _is_node_disabled(node)
        self._lbl_status_badge.setVisible(is_disabled)

    def _is_aiming_right_toward_next_col(self, col_idx: int, global_pos: QPoint) -> bool:
        if col_idx >= self._num_cols - 1:
            return False
        next_col = self._columns[col_idx + 1]
        if next_col.count() == 0 or self._trail_rows[col_idx] is None:
            return False
        prev = self._last_hover_global_pos
        if prev is None:
            return False
        dx = global_pos.x() - prev.x()
        if dx <= 0:
            return False
        dy = global_pos.y() - prev.y()
        next_top_left = next_col.mapToGlobal(QPoint(0, 0))
        next_bot_left = next_col.mapToGlobal(QPoint(0, next_col.height()))
        target_dx = max(1, next_top_left.x() - prev.x())
        slope = dy / float(dx)
        slope_top = (next_top_left.y() - prev.y()) / float(target_dx)
        slope_bot = (next_bot_left.y() - prev.y()) / float(target_dx)
        return (slope_top - 0.15) <= slope <= (slope_bot + 0.15)

    def _on_root_hovered(self) -> None:
        self._hover_intent_timer.stop()
        self._pending_hover = None
        if self._active_col != -1:
            self._apply_selection(-1, 0)

    def _on_root_clicked(self) -> None:
        self._hover_intent_timer.stop()
        self._pending_hover = None
        root_info = self._tree_data.get("root") or {}
        payload = {
            "is_root": True,
            "fen": root_info.get("fen") or chess.STARTING_FEN,
            "name": self._root_row._text,
            "raw_name": "",
            "filter_name": "",
            "level": 0,
        }
        self.hide()
        self.item_selected.emit(payload)

    def _on_col_entered(self, col_idx: int) -> None:
        # Entering a deeper column cancels any pending switch in its parent column
        if self._pending_hover is not None and self._pending_hover[0] < col_idx:
            self._hover_intent_timer.stop()
            self._pending_hover = None

    def _on_col_row_hovered(self, col_idx: int, row: int, global_pos: QPoint) -> None:
        if self._trail_rows[col_idx] == row and self._active_col == col_idx:
            self._last_hover_global_pos = global_pos
            self._hover_intent_timer.stop()
            self._pending_hover = None
            return

        aiming_right = (
            self._trail_rows[col_idx] != row
            and self._is_aiming_right_toward_next_col(col_idx, global_pos)
        )
        self._last_hover_global_pos = global_pos

        if aiming_right:
            self._pending_hover = (col_idx, row)
            self._hover_intent_timer.start()
        else:
            self._hover_intent_timer.stop()
            self._pending_hover = None
            self._apply_selection(col_idx, row)

    def _flush_pending_hover(self) -> None:
        pending = self._pending_hover
        self._pending_hover = None
        if pending is not None:
            col_idx, row = pending
            self._apply_selection(col_idx, row)

    def _emit_selected_row(self, col_idx: int, row: int) -> None:
        lst = self._columns[col_idx]
        item = lst.item(row)
        if item is None:
            return
        node = item.data(_ROLE_NODE) or {}
        payload = {
            "is_root": False,
            "fen": node.get("fen") or chess.STARTING_FEN,
            "name": node.get("name") or "",
            "raw_name": node.get("raw_name") or "",
            "filter_name": node.get("filter_name") or node.get("name") or "",
            "level": int(node.get("level") or (col_idx + 1)),
        }
        self.hide()
        self.item_selected.emit(payload)

    def _on_col_row_clicked(self, col_idx: int, row: int) -> None:
        self._hover_intent_timer.stop()
        self._pending_hover = None
        self._apply_selection(col_idx, row)
        self._emit_selected_row(col_idx, row)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.hide()
            event.accept()
            return

        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._active_col == -1:
                self._on_root_clicked()
            else:
                row = self._trail_rows[self._active_col]
                if row is not None:
                    self._emit_selected_row(self._active_col, row)
            event.accept()
            return

        if key == Qt.Key.Key_Down:
            if self._active_col == -1:
                if self._col0.count() > 0:
                    self._apply_selection(0, 0)
                    self._scroll_to_row(0, 0)
            else:
                lst = self._columns[self._active_col]
                cur = self._trail_rows[self._active_col]
                if cur is not None and cur + 1 < lst.count():
                    self._apply_selection(self._active_col, cur + 1)
                    self._scroll_to_row(self._active_col, cur + 1)
            event.accept()
            return

        if key == Qt.Key.Key_Up:
            if self._active_col == 0:
                cur = self._trail_rows[0]
                if cur is None or cur <= 0:
                    self._apply_selection(-1, 0)
                else:
                    self._apply_selection(0, cur - 1)
                    self._scroll_to_row(0, cur - 1)
            elif self._active_col > 0:
                cur = self._trail_rows[self._active_col]
                if cur is not None and cur > 0:
                    self._apply_selection(self._active_col, cur - 1)
                    self._scroll_to_row(self._active_col, cur - 1)
            event.accept()
            return

        if key == Qt.Key.Key_Right:
            if 0 <= self._active_col < self._num_cols - 1:
                nxt_col = self._active_col + 1
                if self._columns[nxt_col].count() > 0:
                    self._apply_selection(nxt_col, 0)
                    self._scroll_to_row(nxt_col, 0)
            event.accept()
            return

        if key == Qt.Key.Key_Left:
            if self._active_col > 0:
                parent_col = self._active_col - 1
                parent_row = self._trail_rows[parent_col]
                if parent_row is not None:
                    self._apply_selection(parent_col, parent_row)
                    self._scroll_to_row(parent_col, parent_row)
            event.accept()
            return

        super().keyPressEvent(event)

    def hideEvent(self, event) -> None:
        self._hover_intent_timer.stop()
        self._pending_hover = None
        self._closed_at = time.monotonic()
        super().hideEvent(event)

    def toggle_below(self, anchor_widget: QWidget, align_right: bool = False) -> None:
        if self.isVisible():
            self.hide()
            return
        if (time.monotonic() - self._closed_at) < 0.25:
            return

        anchor_tl = anchor_widget.mapToGlobal(QPoint(0, 0))
        anchor_br = anchor_widget.mapToGlobal(
            QPoint(anchor_widget.width(), anchor_widget.height())
        )

        screen = QApplication.screenAt(anchor_tl) or QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else QRect(0, 0, 1280, 720)

        w = self.width()
        h = self.height()
        m = self._shadow_margin

        if align_right:
            x = anchor_br.x() - w + m
        else:
            x = anchor_tl.x() - m

        y = anchor_br.y() + scale(4) - m
        if y + h > avail.bottom() + 1:
            above_y = anchor_tl.y() - h - scale(4) + m
            if above_y >= avail.top():
                y = above_y

        x = max(avail.left(), min(x, avail.right() - w + 1))
        y = max(avail.top(), min(y, avail.bottom() - h + 1))

        self.move(x, y)
        self.show()
        self.setFocus()
