import os
from typing import Optional
from PyQt6 import sip
from PyQt6.QtWidgets import QWidget, QFrame, QBoxLayout, QGroupBox
from PyQt6.QtCore import Qt, QPointF, QRectF, QSize
from PyQt6.QtGui import QPainter, QColor, QPen, QPainterPath, QMouseEvent, QPixmap
from PyQt6.QtSvg import QSvgRenderer

from opening_fenix.core.utils import get_base_path
from opening_fenix.gui.scaling import scale
from opening_fenix.gui.styles import is_dark_mode
from opening_fenix.gui.piece_set_manager import (
    DEFAULT_PIECE_SET,
    load_piece_set_assets,
    clamp_piece_scale,
)
from opening_fenix.gui.widgets.board_widget import (
    DRAWING_PALETTES, resolve_drawing_palette_color,
    resolve_board_theme_colors, resolve_highlight_qcolor,
    drawing_thickness_to_scale, normalize_drawing_thickness_slider,
    ARROW_STYLE_CHOICES, paint_styled_arrow,
    CREATOR_MOVE_ARROW_PRIO_MODES, compute_creator_move_arrow_visuals,
)
from opening_fenix.gui.widgets.common import paint_corner_resize_grip

_PREVIEW_SVG_RENDERERS = {}


def _get_preview_piece_renderer(piece_key: str) -> Optional[QSvgRenderer]:
    """Loads and caches Opening Fenix's SVG chess piece renderers for settings preview boards."""
    cached = _PREVIEW_SVG_RENDERERS.get(piece_key)
    if cached is not None and not sip.isdeleted(cached):
        return cached
    path = os.path.join(get_base_path(), "assets", "pieces", f"{piece_key}.svg")
    if os.path.exists(path):
        renderer = QSvgRenderer(path)
        _PREVIEW_SVG_RENDERERS[piece_key] = renderer if renderer.isValid() else None
    else:
        _PREVIEW_SVG_RENDERERS[piece_key] = None
    return _PREVIEW_SVG_RENDERERS[piece_key]


class ResizablePreviewBoardFrame(QFrame):
    """
    Base class for live preview chessboards that supports dragging the
    bottom-right corner to resize proportionally while keeping grid aspect ratio.
    """

    def __init__(
        self,
        grid_cols: int,
        grid_rows: int,
        default_board_w: int,
        theme_key: str = "Braun (Klassisch)",
        min_board_w: Optional[int] = None,
        max_board_w: Optional[int] = None,
        custom_light: Optional[str] = None,
        custom_dark: Optional[str] = None,
        custom_themes: Optional[dict] = None,
        piece_set: str = DEFAULT_PIECE_SET,
        piece_scale: int = 100,
        parent=None,
    ):
        super().__init__(parent)
        self._grid_cols = max(1, int(grid_cols))
        self._grid_rows = max(1, int(grid_rows))
        self._default_bw = max(scale(64), int(default_board_w))
        self._min_bw = int(min_board_w) if min_board_w is not None else max(scale(72), int(round(self._default_bw * 0.7)))
        self._max_bw_cap = int(max_board_w) if max_board_w is not None else max(self._default_bw * 3, scale(520))
        self._pad_tl = scale(4)
        self._pad_br = scale(13)
        self._current_bw = self._default_bw
        self.theme_key = theme_key
        self.custom_light = custom_light
        self.custom_dark = custom_dark
        self.custom_themes = dict(custom_themes) if isinstance(custom_themes, dict) else {}
        self.piece_set = piece_set or DEFAULT_PIECE_SET
        self.piece_scale = clamp_piece_scale(piece_scale)

        self._is_corner_resizing = False
        self._corner_resize_hovered = False
        self._corner_drag_start_global = None
        self._corner_drag_start_bw = self._default_bw

        self.setMouseTracking(True)
        self.setStyleSheet("background: transparent; border: none;")
        self.set_board_width(self._default_bw)

    def _board_height_for_width(self, bw: float) -> int:
        return int(round(float(bw) * self._grid_rows / self._grid_cols))

    def _max_board_width(self) -> int:
        max_by_height = int(round(scale(380) * self._grid_cols / self._grid_rows))
        max_bw = min(self._max_bw_cap, max(self._default_bw, max_by_height))
        w = self.parentWidget()
        while w is not None:
            if isinstance(w, (ResponsiveSplitCardBody, QGroupBox)):
                if w.width() > 200:
                    max_bw = min(max_bw, max(self._default_bw, int(w.width() - scale(56))))
                break
            w = w.parentWidget()
        return max(self._min_bw, max_bw)

    def set_board_width(self, board_w: int):
        clamped = max(self._min_bw, min(int(board_w), self._max_board_width()))
        self._current_bw = clamped
        bh = self._board_height_for_width(clamped)
        self.setFixedSize(
            clamped + self._pad_tl + self._pad_br,
            bh + self._pad_tl + self._pad_br,
        )
        self.updateGeometry()
        w = self.parentWidget()
        while w is not None:
            if isinstance(w, ResponsiveSplitCardBody):
                w._update_layout_direction()
                break
            w = w.parentWidget()
        self.update()

    def reset_board_size(self):
        self.set_board_width(self._default_bw)

    def _preview_board_metrics(self) -> tuple[float, float, float, float, float]:
        ox = float(self._pad_tl)
        oy = float(self._pad_tl)
        avail_w = max(1.0, float(self.width() - self._pad_tl - self._pad_br))
        avail_h = max(1.0, float(self.height() - self._pad_tl - self._pad_br))
        sq = min(avail_w / self._grid_cols, avail_h / self._grid_rows)
        bw = sq * self._grid_cols
        bh = sq * self._grid_rows
        return ox, oy, bw, bh, sq

    def _get_corner_grip_rect(self) -> QRectF:
        ox, oy, bw, bh, _ = self._preview_board_metrics()
        rx = ox + bw
        by = oy + bh
        return QRectF(
            rx - scale(5),
            by - scale(5),
            self._pad_br + scale(5),
            self._pad_br + scale(5),
        )

    def _is_in_corner_grip(self, pos: QPointF) -> bool:
        return self._get_corner_grip_rect().contains(pos)

    def _resolve_theme_colors(self) -> tuple[QColor, QColor]:
        return resolve_board_theme_colors(
            self.theme_key,
            custom_light=self.custom_light,
            custom_dark=self.custom_dark,
            custom_themes=self.custom_themes,
        )

    def _draw_preview_piece(self, painter: QPainter, cell_rect: QRectF, piece_key: str, extra_inset_ratio: float = 0.0) -> None:
        dpr = max(1.0, float(self.devicePixelRatioF()))
        scale_pct = clamp_piece_scale(self.piece_scale)
        phys_w = max(2, int(round(cell_rect.width() * dpr)))
        phys_h = max(2, int(round(cell_rect.height() * dpr)))
        cache = getattr(self, "_preview_piece_pix_cache", None)
        if cache is None:
            cache = {}
            self._preview_piece_pix_cache = cache
        key = (self.piece_set, piece_key, phys_w, phys_h, round(dpr, 2), scale_pct, round(extra_inset_ratio, 4))
        pm = cache.get(key)
        if pm is None:
            assets = load_piece_set_assets(self.piece_set)
            asset = assets.get(piece_key)
            if asset is None:
                return
            pm = QPixmap(phys_w, phys_h)
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            log_w = phys_w / dpr
            log_h = phys_h / dpr
            inset = log_w * ((1.0 - scale_pct / 100.0) / 2.0 + extra_inset_ratio)
            asset.render(p, QRectF(inset, inset, max(1.0, log_w - 2.0 * inset), max(1.0, log_h - 2.0 * inset)))
            p.end()
            if len(cache) > 48:
                cache.clear()
            cache[key] = pm
        painter.drawPixmap(cell_rect.topLeft(), pm)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._is_in_corner_grip(event.position()):
            self._is_corner_resizing = True
            self._corner_resize_hovered = True
            gpos = event.globalPosition() if hasattr(event, "globalPosition") else QPointF(self.mapToGlobal(event.position().toPoint()))
            self._corner_drag_start_global = QPointF(gpos)
            self._corner_drag_start_bw = self._current_bw
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            self.update()
            event.accept()
            return
        if isinstance(event, QMouseEvent):
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._is_corner_resizing and self._corner_drag_start_global is not None:
            gpos = event.globalPosition() if hasattr(event, "globalPosition") else QPointF(self.mapToGlobal(event.position().toPoint()))
            dx = gpos.x() - self._corner_drag_start_global.x()
            dy = gpos.y() - self._corner_drag_start_global.y()
            # Map diagonal drag onto board width proportionally to board aspect
            aspect = self._grid_rows / float(self._grid_cols)
            denom = 1.0 + aspect * aspect
            delta_bw = (dx + dy * aspect) / denom
            self.set_board_width(int(round(self._corner_drag_start_bw + delta_bw)))
            event.accept()
            return

        in_grip = self._is_in_corner_grip(event.position())
        if in_grip != self._corner_resize_hovered:
            self._corner_resize_hovered = in_grip
            if in_grip:
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            else:
                self.unsetCursor()
            self.update()
        if isinstance(event, QMouseEvent):
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._is_corner_resizing:
            self._is_corner_resizing = False
            self._corner_drag_start_global = None
            in_grip = self._is_in_corner_grip(event.position())
            self._corner_resize_hovered = in_grip
            if in_grip:
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            else:
                self.unsetCursor()
            self.update()
            event.accept()
            return
        if isinstance(event, QMouseEvent):
            super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._is_in_corner_grip(event.position()):
            self._is_corner_resizing = False
            self._corner_drag_start_global = None
            self.reset_board_size()
            event.accept()
            return
        if isinstance(event, QMouseEvent):
            super().mouseDoubleClickEvent(event)

    def leaveEvent(self, event):
        if self._corner_resize_hovered and not self._is_corner_resizing:
            self._corner_resize_hovered = False
            self.unsetCursor()
            self.update()
        super().leaveEvent(event)

    def _paint_preview_board(self, painter: QPainter, ox: float, oy: float, bw: float, bh: float, sq: float, light_col: QColor, dark_col: QColor):
        raise NotImplementedError

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        light_col, dark_col = self._resolve_theme_colors()
        ox, oy, bw, bh, sq = self._preview_board_metrics()

        clip = QPainterPath()
        clip.addRoundedRect(QRectF(ox, oy, bw, bh), scale(8), scale(8))
        painter.save()
        painter.setClipPath(clip)
        self._paint_preview_board(painter, ox, oy, bw, bh, sq, light_col, dark_col)
        painter.restore()

        painter.setPen(QColor("#353b48") if is_dark_mode() else QColor("#cbd5e1"))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(ox, oy, bw, bh), scale(8), scale(8))

        active = bool(self._is_corner_resizing or self._corner_resize_hovered)
        paint_corner_resize_grip(painter, ox + bw, oy + bh, float(max(scale(8), self._pad_br - scale(2))), active=active)
        painter.end()


class ResponsiveSplitCardBody(QWidget):
    """
    Responsive 2-pane card body: places preview_pane on the left and controls_pane
    on the right when horizontal space allows, and automatically stacks vertically
    on narrower windows, high DPI scaling, or when the preview is dragged very large.
    """

    def __init__(
        self,
        preview_pane: QWidget,
        controls_pane: QWidget,
        min_controls_w: Optional[int] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.preview_pane = preview_pane
        self.controls_pane = controls_pane
        self._min_controls_w = int(min_controls_w) if min_controls_w is not None else scale(350)
        self._spacing = scale(18)

        self._box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._box.setContentsMargins(0, 0, 0, 0)
        self._box.setSpacing(self._spacing)
        self._box.addWidget(self.preview_pane, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._box.addWidget(self.controls_pane, 1, Qt.AlignmentFlag.AlignTop)

    def _update_layout_direction(self):
        avail_w = self.width()
        if avail_w <= 0:
            return
        preview_w = max(self.preview_pane.sizeHint().width(), self.preview_pane.minimumSizeHint().width())
        want_horizontal = avail_w >= (preview_w + self._spacing + self._min_controls_w)
        target_dir = QBoxLayout.Direction.LeftToRight if want_horizontal else QBoxLayout.Direction.TopToBottom
        if self._box.direction() != target_dir:
            self._box.setDirection(target_dir)
            if want_horizontal:
                self._box.setAlignment(self.preview_pane, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            else:
                self._box.setAlignment(self.preview_pane, Qt.AlignmentFlag.AlignTop)

    def minimumSizeHint(self) -> QSize:
        sh = super().minimumSizeHint()
        p_min = self.preview_pane.minimumSizeHint().width()
        c_min = self.controls_pane.minimumSizeHint().width()
        return QSize(max(p_min, c_min, scale(260)), sh.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_layout_direction()

    def showEvent(self, event):
        super().showEvent(event)
        self._update_layout_direction()


class LiveBoardPreviewWidget(ResizablePreviewBoardFrame):
    """Compact 4x4 live chessboard preview widget reflecting the selected board theme, highlight color, and piece set."""
    def __init__(
        self,
        theme_key: str = "Braun (Klassisch)",
        hl_key: str = "Gelb (Standard)",
        custom_light: Optional[str] = None,
        custom_dark: Optional[str] = None,
        custom_themes: Optional[dict] = None,
        custom_hl_hex: Optional[str] = None,
        custom_hl_opacity: Optional[int] = None,
        piece_set: str = DEFAULT_PIECE_SET,
        piece_scale: int = 100,
        parent=None,
    ):
        self.hl_key = hl_key
        self.custom_hl_hex = custom_hl_hex
        self.custom_hl_opacity = custom_hl_opacity
        super().__init__(
            4, 4, scale(108),
            theme_key=theme_key,
            custom_light=custom_light,
            custom_dark=custom_dark,
            custom_themes=custom_themes,
            piece_set=piece_set,
            piece_scale=piece_scale,
            parent=parent,
        )

    def set_preview_state(
        self,
        theme_key: Optional[str] = None,
        hl_key: Optional[str] = None,
        custom_light: Optional[str] = None,
        custom_dark: Optional[str] = None,
        custom_themes: Optional[dict] = None,
        custom_hl_hex: Optional[str] = None,
        custom_hl_opacity: Optional[int] = None,
        piece_set: Optional[str] = None,
        piece_scale: Optional[int] = None,
    ):
        if theme_key is not None:
            self.theme_key = theme_key
        if hl_key is not None:
            self.hl_key = hl_key
        if custom_light is not None:
            self.custom_light = custom_light
        if custom_dark is not None:
            self.custom_dark = custom_dark
        if isinstance(custom_themes, dict):
            self.custom_themes = dict(custom_themes)
        if custom_hl_hex is not None:
            self.custom_hl_hex = custom_hl_hex
        if custom_hl_opacity is not None:
            self.custom_hl_opacity = custom_hl_opacity
        if piece_set is not None:
            self.piece_set = piece_set or DEFAULT_PIECE_SET
        if piece_scale is not None:
            self.piece_scale = clamp_piece_scale(piece_scale)
        self.update()

    def _paint_preview_board(self, painter: QPainter, ox: float, oy: float, bw: float, bh: float, sq: float, light_col: QColor, dark_col: QColor):
        hl_col = resolve_highlight_qcolor(
            self.hl_key,
            custom_hex=self.custom_hl_hex,
            custom_opacity_pct=self.custom_hl_opacity,
        )

        pieces = {
            (0, 0): "bR", (0, 2): "bB", (0, 3): "bK",
            (1, 1): "bP", (1, 2): "bN",
            (2, 1): "wN", (2, 2): "wB",
            (3, 0): "wP", (3, 2): "wQ", (3, 3): "wK",
        }
        highlighted = {(3, 1), (2, 1)}

        for r in range(4):
            for c in range(4):
                rect = QRectF(ox + c * sq, oy + r * sq, sq, sq)
                is_light = (r + c) % 2 == 0
                painter.fillRect(rect, light_col if is_light else dark_col)
                if (r, c) in highlighted:
                    painter.fillRect(rect, hl_col)
                if (r, c) in pieces:
                    self._draw_preview_piece(painter, rect, pieces[(r, c)], extra_inset_ratio=0.04)


class SolutionArrowPreviewWidget(ResizablePreviewBoardFrame):
    """Compact 4x2 live chessboard preview showing the customizable move-hint arrow,
    ghost piece preview, and a sample Creator comment arrow using the active Creator style."""

    def __init__(
        self,
        theme_key: str = "Braun (Klassisch)",
        arrow_color: str = "#81CDFF",
        arrow_opacity: int = 90,
        arrow_outline: bool = True,
        arrow_outline_width: int = 100,
        arrow_thickness=50,
        arrow_style: str = "lichess",
        creator_palette: str = "modern",
        creator_custom_colors=None,
        creator_arrow_opacity: int = 100,
        creator_arrow_thickness=7,
        creator_arrow_style: str = "lichess",
        custom_light: Optional[str] = None,
        custom_dark: Optional[str] = None,
        custom_themes: Optional[dict] = None,
        piece_set: str = DEFAULT_PIECE_SET,
        piece_scale: int = 100,
        parent=None,
    ):
        self.arrow_color = QColor(arrow_color) if QColor(arrow_color).isValid() else QColor("#81CDFF")
        self.arrow_opacity = max(0, min(100, int(arrow_opacity)))
        self.arrow_outline = bool(arrow_outline)
        self.arrow_outline_width = max(20, min(250, int(arrow_outline_width)))
        self.arrow_thickness = normalize_drawing_thickness_slider(arrow_thickness)
        self.arrow_style = arrow_style if arrow_style in ARROW_STYLE_CHOICES else "lichess"
        self.creator_palette = creator_palette if (creator_palette in DRAWING_PALETTES or creator_palette == "custom") else "modern"
        self.creator_custom_colors = dict(creator_custom_colors) if isinstance(creator_custom_colors, dict) else dict(DRAWING_PALETTES["modern"])
        self.creator_arrow_opacity = max(0, min(100, int(creator_arrow_opacity)))
        self.creator_arrow_thickness = normalize_drawing_thickness_slider(creator_arrow_thickness)
        self.creator_arrow_style = creator_arrow_style if creator_arrow_style in ARROW_STYLE_CHOICES else "lichess"
        super().__init__(
            4, 2, scale(176),
            theme_key=theme_key,
            custom_light=custom_light,
            custom_dark=custom_dark,
            custom_themes=custom_themes,
            piece_set=piece_set,
            piece_scale=piece_scale,
            parent=parent,
        )

    def set_preview_state(
        self,
        theme_key=None,
        arrow_color=None,
        arrow_opacity=None,
        arrow_outline=None,
        arrow_outline_width=None,
        arrow_thickness=None,
        arrow_style=None,
        creator_palette=None,
        creator_custom_colors=None,
        creator_arrow_opacity=None,
        creator_arrow_thickness=None,
        creator_arrow_style=None,
        custom_light=None,
        custom_dark=None,
        custom_themes=None,
        piece_set=None,
        piece_scale=None,
    ):
        if theme_key is not None:
            self.theme_key = theme_key
        if custom_light is not None:
            self.custom_light = custom_light
        if custom_dark is not None:
            self.custom_dark = custom_dark
        if isinstance(custom_themes, dict):
            self.custom_themes = dict(custom_themes)
        if piece_set is not None:
            self.piece_set = piece_set or DEFAULT_PIECE_SET
        if piece_scale is not None:
            self.piece_scale = clamp_piece_scale(piece_scale)
        if arrow_color is not None:
            c = arrow_color if isinstance(arrow_color, QColor) else QColor(str(arrow_color))
            self.arrow_color = c if c.isValid() else QColor("#81CDFF")
        if arrow_opacity is not None:
            try:
                self.arrow_opacity = max(0, min(100, int(arrow_opacity)))
            except (TypeError, ValueError):
                self.arrow_opacity = 90
        if arrow_outline is not None:
            self.arrow_outline = bool(arrow_outline)
        if arrow_outline_width is not None:
            try:
                self.arrow_outline_width = max(20, min(250, int(arrow_outline_width)))
            except (TypeError, ValueError):
                self.arrow_outline_width = 100
        if arrow_thickness is not None:
            self.arrow_thickness = normalize_drawing_thickness_slider(arrow_thickness)
        if arrow_style is not None:
            self.arrow_style = arrow_style if arrow_style in ARROW_STYLE_CHOICES else "lichess"
        if creator_palette is not None:
            self.creator_palette = creator_palette if (creator_palette in DRAWING_PALETTES or creator_palette == "custom") else "modern"
        if creator_custom_colors is not None and isinstance(creator_custom_colors, dict):
            self.creator_custom_colors = dict(creator_custom_colors)
        if creator_arrow_opacity is not None:
            try:
                self.creator_arrow_opacity = max(0, min(100, int(creator_arrow_opacity)))
            except (TypeError, ValueError):
                self.creator_arrow_opacity = 100
        if creator_arrow_thickness is not None:
            self.creator_arrow_thickness = normalize_drawing_thickness_slider(creator_arrow_thickness)
        if creator_arrow_style is not None:
            self.creator_arrow_style = creator_arrow_style if creator_arrow_style in ARROW_STYLE_CHOICES else "lichess"
        self.update()

    def _paint_preview_board(self, painter: QPainter, ox: float, oy: float, bw: float, bh: float, sq: float, light_col: QColor, dark_col: QColor):
        # 1. 4x2 checkerboard
        for r in range(2):
            for c in range(4):
                rect = QRectF(ox + c * sq, oy + r * sq, sq, sq)
                painter.fillRect(rect, light_col if (r + c) % 2 == 0 else dark_col)

        # 2. Sample pieces using Opening Fenix's active piece set
        def _draw_piece(r, c, piece_key, opacity=1.0):
            painter.save()
            painter.setOpacity(opacity)
            rect = QRectF(ox + c * sq, oy + r * sq, sq, sq)
            self._draw_preview_piece(painter, rect, piece_key, extra_inset_ratio=0.04)
            painter.restore()

        _draw_piece(0, 0, "bK", 1.0)
        _draw_piece(0, 2, "bK", 0.45)  # Ghost piece preview (top row)
        _draw_piece(1, 3, "bR", 1.0)

        # 3. Sample Creator comment arrow (bottom row: Rook along rank) using active Creator settings
        if self.creator_arrow_opacity > 0:
            creator_t_scale = drawing_thickness_to_scale(self.creator_arrow_thickness)
            creator_col = resolve_drawing_palette_color(
                "green",
                self.creator_palette,
                self.creator_arrow_opacity,
                custom_colors=self.creator_custom_colors,
            )
            paint_styled_arrow(
                painter,
                ox + 3.5 * sq, oy + 1.5 * sq,
                ox + 1.5 * sq, oy + 1.5 * sq,
                creator_col,
                sq,
                thickness_scale=creator_t_scale,
                style=self.creator_arrow_style,
                white_outline=False,
            )

        # 4. Live customizable move-hint arrow (top row: King castling preview)
        if self.arrow_opacity > 0:
            sol_t_scale = drawing_thickness_to_scale(self.arrow_thickness)
            alpha = int(round(255 * (self.arrow_opacity / 100.0)))
            base = self.arrow_color
            fill_col = QColor(base.red(), base.green(), base.blue(), alpha)
            paint_styled_arrow(
                painter,
                ox + 0.5 * sq, oy + 0.5 * sq,
                ox + 2.5 * sq, oy + 0.5 * sq,
                fill_col,
                sq,
                thickness_scale=sol_t_scale,
                style=self.arrow_style,
                white_outline=bool(self.arrow_outline),
                white_outline_width=self.arrow_outline_width,
            )


class CreatorMoveArrowPreviewWidget(ResizablePreviewBoardFrame):
    """Compact 4x2 live chessboard preview showing two Creator move arrows (high vs. low pos. prio)
    with live color, style, thickness, opacity, priority-emphasis mode, and white outline width."""

    def __init__(
        self,
        theme_key: str = "Braun (Klassisch)",
        arrow_color: str = "#143C96",
        arrow_opacity: int = 87,
        arrow_thickness=50,
        arrow_style: str = "lichess",
        arrow_outline: bool = True,
        arrow_outline_width: int = 40,
        prio_mode: str = "opacity",
        prio_opacity_strength: int = 80,
        prio_thickness_strength: int = 55,
        custom_light: Optional[str] = None,
        custom_dark: Optional[str] = None,
        custom_themes: Optional[dict] = None,
        piece_set: str = DEFAULT_PIECE_SET,
        piece_scale: int = 100,
        parent=None,
    ):
        self.arrow_color = QColor(arrow_color) if QColor(arrow_color).isValid() else QColor("#143C96")
        self.arrow_opacity = max(10, min(100, int(arrow_opacity)))
        self.arrow_thickness = normalize_drawing_thickness_slider(arrow_thickness)
        self.arrow_style = arrow_style if arrow_style in ARROW_STYLE_CHOICES else "lichess"
        self.arrow_outline = bool(arrow_outline)
        self.arrow_outline_width = max(20, min(250, int(arrow_outline_width)))
        self.prio_mode = prio_mode if prio_mode in CREATOR_MOVE_ARROW_PRIO_MODES else "opacity"
        self.prio_opacity_strength = max(10, min(100, int(prio_opacity_strength)))
        self.prio_thickness_strength = max(10, min(100, int(prio_thickness_strength)))
        super().__init__(
            4, 2, scale(176),
            theme_key=theme_key,
            custom_light=custom_light,
            custom_dark=custom_dark,
            custom_themes=custom_themes,
            piece_set=piece_set,
            piece_scale=piece_scale,
            parent=parent,
        )

    def set_preview_state(
        self,
        theme_key=None,
        arrow_color=None,
        arrow_opacity=None,
        arrow_thickness=None,
        arrow_style=None,
        arrow_outline=None,
        arrow_outline_width=None,
        prio_mode=None,
        prio_opacity_strength=None,
        prio_thickness_strength=None,
        custom_light=None,
        custom_dark=None,
        custom_themes=None,
        piece_set=None,
        piece_scale=None,
    ):
        if theme_key is not None:
            self.theme_key = theme_key
        if custom_light is not None:
            self.custom_light = custom_light
        if custom_dark is not None:
            self.custom_dark = custom_dark
        if isinstance(custom_themes, dict):
            self.custom_themes = dict(custom_themes)
        if piece_set is not None:
            self.piece_set = piece_set or DEFAULT_PIECE_SET
        if piece_scale is not None:
            self.piece_scale = clamp_piece_scale(piece_scale)
        if arrow_color is not None:
            c = arrow_color if isinstance(arrow_color, QColor) else QColor(str(arrow_color))
            self.arrow_color = c if c.isValid() else QColor("#143C96")
        if arrow_opacity is not None:
            try:
                self.arrow_opacity = max(10, min(100, int(arrow_opacity)))
            except (TypeError, ValueError):
                self.arrow_opacity = 75
        if arrow_thickness is not None:
            self.arrow_thickness = normalize_drawing_thickness_slider(arrow_thickness)
        if arrow_style is not None:
            self.arrow_style = arrow_style if arrow_style in ARROW_STYLE_CHOICES else "lichess"
        if arrow_outline is not None:
            self.arrow_outline = bool(arrow_outline)
        if arrow_outline_width is not None:
            try:
                self.arrow_outline_width = max(20, min(250, int(arrow_outline_width)))
            except (TypeError, ValueError):
                self.arrow_outline_width = 40
        if prio_mode is not None:
            self.prio_mode = prio_mode if prio_mode in CREATOR_MOVE_ARROW_PRIO_MODES else "opacity"
        if prio_opacity_strength is not None:
            try:
                self.prio_opacity_strength = max(10, min(100, int(prio_opacity_strength)))
            except (TypeError, ValueError):
                self.prio_opacity_strength = 80
        if prio_thickness_strength is not None:
            try:
                self.prio_thickness_strength = max(10, min(100, int(prio_thickness_strength)))
            except (TypeError, ValueError):
                self.prio_thickness_strength = 55
        self.update()

    def _paint_preview_board(self, painter: QPainter, ox: float, oy: float, bw: float, bh: float, sq: float, light_col: QColor, dark_col: QColor):
        for r in range(2):
            for c in range(4):
                rect = QRectF(ox + c * sq, oy + r * sq, sq, sq)
                painter.fillRect(rect, light_col if (r + c) % 2 == 0 else dark_col)

        # Sample pieces for realistic contrast
        self._draw_preview_piece(painter, QRectF(ox + 0 * sq, oy + 0 * sq, sq, sq), "wN", extra_inset_ratio=0.04)
        self._draw_preview_piece(painter, QRectF(ox + 0 * sq, oy + 1 * sq, sq, sq), "wB", extra_inset_ratio=0.04)

        base = self.arrow_color
        # Bottom row: Low pos. prio move (ratio ~ 0.15)
        low_op, low_t = compute_creator_move_arrow_visuals(
            0.15,
            base_opacity=self.arrow_opacity,
            base_thickness=self.arrow_thickness,
            prio_mode=self.prio_mode,
            opacity_strength=self.prio_opacity_strength,
            thickness_strength=self.prio_thickness_strength,
        )
        low_col = QColor(base.red(), base.green(), base.blue(), int(round(255 * (low_op / 100.0))))
        paint_styled_arrow(
            painter,
            ox + 0.5 * sq, oy + 1.5 * sq,
            ox + 2.5 * sq, oy + 1.5 * sq,
            low_col,
            sq,
            thickness_scale=low_t,
            style=self.arrow_style,
            white_outline=bool(self.arrow_outline),
            white_outline_width=self.arrow_outline_width,
        )

        # Top row: High pos. prio move (ratio = 1.0)
        high_op, high_t = compute_creator_move_arrow_visuals(
            1.0,
            base_opacity=self.arrow_opacity,
            base_thickness=self.arrow_thickness,
            prio_mode=self.prio_mode,
            opacity_strength=self.prio_opacity_strength,
            thickness_strength=self.prio_thickness_strength,
        )
        high_col = QColor(base.red(), base.green(), base.blue(), int(round(255 * (high_op / 100.0))))
        paint_styled_arrow(
            painter,
            ox + 0.5 * sq, oy + 0.5 * sq,
            ox + 2.5 * sq, oy + 0.5 * sq,
            high_col,
            sq,
            thickness_scale=high_t,
            style=self.arrow_style,
            white_outline=bool(self.arrow_outline),
            white_outline_width=self.arrow_outline_width,
        )


class CreatorDrawingsPreviewWidget(ResizablePreviewBoardFrame):
    """Compact 5x3 live chessboard preview showcasing ALL 5 Creator colors (green, red, yellow,
    blue, orange) — each with BOTH a square highlight and an arrow — over the active board theme."""

    def __init__(
        self,
        theme_key: str = "Braun (Klassisch)",
        palette: str = "modern",
        highlight_style: str = "frame",
        arrow_opacity: int = 100,
        highlight_opacity: int = 100,
        arrow_thickness=7,
        arrow_style: str = "lichess",
        custom_colors=None,
        frame_fill_enabled: bool = False,
        frame_fill_opacity: int = 15,
        custom_light: Optional[str] = None,
        custom_dark: Optional[str] = None,
        custom_themes: Optional[dict] = None,
        piece_set: str = DEFAULT_PIECE_SET,
        piece_scale: int = 100,
        parent=None,
    ):
        self.palette = palette if (palette in DRAWING_PALETTES or palette == "custom") else "modern"
        self.custom_colors = dict(custom_colors) if isinstance(custom_colors, dict) else dict(DRAWING_PALETTES["modern"])
        self.highlight_style = highlight_style if highlight_style in ("circle", "fill", "frame") else "frame"
        self.frame_fill_enabled = bool(frame_fill_enabled)
        self.frame_fill_opacity = max(0, min(100, int(frame_fill_opacity)))
        self.arrow_opacity = max(0, min(100, int(arrow_opacity)))
        self.highlight_opacity = max(0, min(100, int(highlight_opacity)))
        self.arrow_thickness = normalize_drawing_thickness_slider(arrow_thickness)
        self.arrow_style = arrow_style if arrow_style in ARROW_STYLE_CHOICES else "lichess"
        super().__init__(
            5, 3, scale(220),
            theme_key=theme_key,
            custom_light=custom_light,
            custom_dark=custom_dark,
            custom_themes=custom_themes,
            piece_set=piece_set,
            piece_scale=piece_scale,
            parent=parent,
        )

    def set_preview_state(
        self,
        theme_key=None,
        palette=None,
        highlight_style=None,
        arrow_opacity=None,
        highlight_opacity=None,
        arrow_thickness=None,
        arrow_style=None,
        custom_colors=None,
        frame_fill_enabled=None,
        frame_fill_opacity=None,
        custom_light=None,
        custom_dark=None,
        custom_themes=None,
        piece_set=None,
        piece_scale=None,
    ):
        if theme_key is not None:
            self.theme_key = theme_key
        if custom_light is not None:
            self.custom_light = custom_light
        if custom_dark is not None:
            self.custom_dark = custom_dark
        if isinstance(custom_themes, dict):
            self.custom_themes = dict(custom_themes)
        if piece_set is not None:
            self.piece_set = piece_set or DEFAULT_PIECE_SET
        if piece_scale is not None:
            self.piece_scale = clamp_piece_scale(piece_scale)
        if palette is not None:
            self.palette = palette if (palette in DRAWING_PALETTES or palette == "custom") else "modern"
        if custom_colors is not None and isinstance(custom_colors, dict):
            self.custom_colors = dict(custom_colors)
        if highlight_style is not None:
            self.highlight_style = highlight_style if highlight_style in ("circle", "fill", "frame") else "frame"
        if frame_fill_enabled is not None:
            self.frame_fill_enabled = bool(frame_fill_enabled)
        if frame_fill_opacity is not None:
            self.frame_fill_opacity = max(0, min(100, int(frame_fill_opacity)))
        if arrow_opacity is not None:
            self.arrow_opacity = max(0, min(100, int(arrow_opacity)))
        if highlight_opacity is not None:
            self.highlight_opacity = max(0, min(100, int(highlight_opacity)))
        if arrow_thickness is not None:
            self.arrow_thickness = normalize_drawing_thickness_slider(arrow_thickness)
        if arrow_style is not None:
            self.arrow_style = arrow_style if arrow_style in ARROW_STYLE_CHOICES else "lichess"
        self.update()

    def _paint_preview_board(self, painter: QPainter, ox: float, oy: float, bw: float, bh: float, sq: float, light_col: QColor, dark_col: QColor):
        # 1. 5x3 checkerboard
        for r in range(3):
            for c in range(5):
                rect = QRectF(ox + c * sq, oy + r * sq, sq, sq)
                painter.fillRect(rect, light_col if (r + c) % 2 == 0 else dark_col)

        # 2. Sample SVG chess pieces (mix of occupied & empty squares on row 0, origin pieces on row 2)
        sample_pieces = {
            (0, 0): "bP",
            (0, 2): "bN",
            (0, 4): "bB",
            (2, 0): "wR",
            (2, 1): "wQ",
            (2, 2): "wK",
            (2, 3): "wR",
            (2, 4): "wQ",
        }
        for (r, c), pk in sample_pieces.items():
            self._draw_preview_piece(painter, QRectF(ox + c * sq, oy + r * sq, sq, sq), pk, extra_inset_ratio=0.04)

        color_order = ["green", "red", "yellow", "blue", "orange"]

        # 3. ALL 5 square highlights on top row (row 0, columns 0..4)
        if self.highlight_opacity > 0:
            for c, col_key in enumerate(color_order):
                hcol = resolve_drawing_palette_color(col_key, self.palette, self.highlight_opacity, custom_colors=self.custom_colors)
                if self.highlight_style == "fill":
                    fill_col = QColor(hcol.red(), hcol.green(), hcol.blue(), max(15, int(round(hcol.alpha() * 0.55))))
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(fill_col)
                    painter.drawRect(QRectF(ox + c * sq, oy, sq, sq))
                elif self.highlight_style == "frame":
                    fpad = max(1.6, sq * 0.06)
                    frect = QRectF(ox + c * sq + fpad, oy + fpad, sq - 2 * fpad, sq - 2 * fpad)
                    if self.frame_fill_enabled and self.frame_fill_opacity > 0:
                        inner_alpha = int(round(255 * (self.frame_fill_opacity / 100.0)))
                        painter.setBrush(QColor(hcol.red(), hcol.green(), hcol.blue(), inner_alpha))
                    else:
                        painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.setPen(QPen(hcol, max(2.0, sq * 0.07)))
                    painter.drawRoundedRect(frect, sq * 0.10, sq * 0.10)
                else:
                    cx = ox + (c + 0.5) * sq
                    cy = oy + 0.5 * sq
                    rad = sq * 0.41
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.setPen(QPen(hcol, max(2.0, sq * 0.065)))
                    painter.drawEllipse(QPointF(cx, cy), rad, rad)

        # 4. ALL 5 arrows from row 2 -> row 1 (columns 0..4, active arrow style, zero overlap)
        if self.arrow_opacity > 0:
            t_scale = drawing_thickness_to_scale(self.arrow_thickness)
            for c, col_key in enumerate(color_order):
                acol = resolve_drawing_palette_color(col_key, self.palette, self.arrow_opacity, custom_colors=self.custom_colors)
                x1, y1 = ox + (c + 0.5) * sq, oy + 2.5 * sq
                x2, y2 = ox + (c + 0.5) * sq, oy + 1.5 * sq
                paint_styled_arrow(
                    painter, x1, y1, x2, y2, acol, sq,
                    thickness_scale=t_scale, style=self.arrow_style, white_outline=False,
                )
