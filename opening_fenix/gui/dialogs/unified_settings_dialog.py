_detached_threads_keepalive = []
import os
import math
import sqlite3
import re
import json
import datetime
import multiprocessing
import threading
from collections import OrderedDict
from typing import Optional, Dict, Any, Tuple

from PyQt6 import sip
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QBoxLayout, QWidget, QFormLayout, QComboBox, 
    QLabel, QScrollArea, QFrame, QGroupBox, QSpinBox, QDoubleSpinBox, 
    QPushButton, QCheckBox, QProgressBar, QSlider, QLineEdit, QFileDialog, 
    QMessageBox, QStackedWidget, QTextEdit, QPlainTextEdit, QGridLayout, 
    QApplication, QAbstractButton, QSizePolicy, QTreeWidget, QTreeWidgetItem,
    QHeaderView, QTableWidget, QTableWidgetItem, QProgressDialog, QRadioButton,
    QInputDialog, QAbstractItemView, QLayout, QColorDialog, QStyle, QStyleOptionSlider
)
from PyQt6.QtCore import Qt, QSize, pyqtSignal, QTimer, QThread, QEvent, QPointF
from PyQt6.QtGui import QIcon, QFont, QFontMetrics, QPixmap, QPainter, QPainterPath, QColor, QBrush, QPen, QPolygonF, QImageReader, QMouseEvent
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtCore import QRectF

from opening_fenix.core.version import APP_VERSION
from opening_fenix.core.data_tools import (
    get_base_path, get_user_dir, get_default_user_dir, get_custom_data_dir,
    get_local_workspace_dir, set_custom_data_dir, migrate_user_data, get_meta, set_meta,
    copy_repertoire_comments, copy_repertoire_variations
)
from opening_fenix.core.utils import (
    get_repertoire_db_path, get_repertoire_dir, get_elo_display, get_elo_internal,
    get_repertoire_comment_stats, ELO_DISPLAY_MAP,
    get_last_active_profile_name, is_free_training_profile, volume_percent_to_gain,
    ENGINE_HASH_OPTIONS, get_default_engine_hash, migrate_legacy_engine_hash
)
from opening_fenix.core.translation import tr_ui, tr_widget, translator, escape_mnemonic
from opening_fenix.core.services.repertoire_core_service import (
    RepertoireService, fetch_repertoire_info, fetch_repertoire_levels,
    get_repertoire_levels_fast, get_repertoire_meta_fast, invalidate_repertoire_levels_cache
)
from opening_fenix.core.services.backup_service import (
    create_repertoire_backup, list_repertoire_backups, restore_repertoire_from_backup,
    export_portable_backup_zip, import_repertoire_from_external_zip, validate_backup_zip,
)
from opening_fenix.core.services.maintenance_service import list_all_repertoires
from opening_fenix.core.services.update_service import (
    UpdateCheckWorker, get_config_dict, save_config_dict,
    get_last_update_check_time, update_signals
)
from opening_fenix.core.threads import (
    AnalysisThread, LichessImportThread, MaintenanceThread, RepertoireStatsWorker
)
from opening_fenix.gui.widgets.board_widget import (
    THEMES, THEME_FALLBACKS, HIGHLIGHT_COLORS, HIGHLIGHT_COLOR_FALLBACKS, normalize_text_encoding,
    DRAWING_PALETTES, DRAWING_THICKNESS_FACTORS, get_drawing_keybindings,
    format_drawing_shortcut, resolve_drawing_palette_color,
    drawing_thickness_to_scale, normalize_drawing_thickness_slider,
    ARROW_STYLE_CHOICES, paint_styled_arrow,
)
from opening_fenix.gui.widgets.common import AutoAdjustButton, clear_table_safely, paint_corner_resize_grip
from opening_fenix.gui.dialogs.export_dialog import ExportDialog
from opening_fenix.gui.dialogs.update_dialog import UpdateDialog
from opening_fenix.gui.styles import COLORS, get_bw_glass_style, set_consistent_icon, bring_window_to_front
from opening_fenix.gui.scaling import scale


def _fmt_int(value: int) -> str:
    """Formats an integer with locale-appropriate thousands separators."""
    s = f"{int(value):,}"
    return s.replace(",", ".") if translator.current_lang == "de" else s


def _fmt_float(value: float, decimals: int = 1) -> str:
    """Formats a float with locale-appropriate decimal separator."""
    s = f"{float(value):.{decimals}f}"
    return s.replace(".", ",") if translator.current_lang == "de" else s


# ─── Common Helper Widgets ──────────────────────────────────────────────────

class NoWheelComboBox(QComboBox):
    def wheelEvent(self, event):
        event.ignore()

class NoWheelSpinBox(QSpinBox):
    def wheelEvent(self, event):
        event.ignore()

class CenteredSpinBoxCell(QWidget):
    """Container widget that centers a spinbox in a table cell with padding, delegating value methods."""
    def __init__(self, spin: QSpinBox, parent=None):
        super().__init__(parent)
        self.spin = spin
        self.setStyleSheet("background: transparent;")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(scale(8), scale(4), scale(8), scale(4))
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(spin)

    def value(self):
        return self.spin.value()

    def setValue(self, v):
        self.spin.setValue(v)

    def __getattr__(self, name):
        return getattr(self.spin, name)


class NoWheelDoubleSpinBox(QDoubleSpinBox):
    def wheelEvent(self, event):
        event.ignore()

    def valueFromText(self, text: str) -> float:
        clean = text.replace('%', '').strip().replace(',', '.')
        try:
            return float(clean)
        except ValueError:
            return self.minimum()

    def textFromValue(self, value: float) -> str:
        if value == int(value):
            return str(int(value))
        return f"{value:.2f}".rstrip('0').rstrip('.')

class NoWheelSlider(QSlider):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._click_dragging = False

    def wheelEvent(self, event):
        event.ignore()

    def _value_from_mouse_pos(self, pos) -> int:
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderGroove, self
        )
        handle = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderHandle, self
        )
        if self.orientation() == Qt.Orientation.Horizontal:
            slider_length = handle.width()
            slider_min = groove.x()
            slider_max = groove.right() - slider_length + 1
            p = int(round(pos.x())) - slider_length // 2
        else:
            slider_length = handle.height()
            slider_min = groove.y()
            slider_max = groove.bottom() - slider_length + 1
            p = int(round(pos.y())) - slider_length // 2
        span = max(1, slider_max - slider_min)
        return QStyle.sliderValueFromPosition(
            self.minimum(), self.maximum(), p - slider_min, span, opt.upsideDown
        )

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            opt = QStyleOptionSlider()
            self.initStyleOption(opt)
            handle = self.style().subControlRect(
                QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderHandle, self
            )
            if not handle.contains(event.position().toPoint()):
                self._click_dragging = True
                self.setSliderDown(True)
                val = self._value_from_mouse_pos(event.position())
                self.setSliderPosition(val)
                self.setValue(val)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._click_dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            val = self._value_from_mouse_pos(event.position())
            self.setSliderPosition(val)
            self.setValue(val)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._click_dragging and event.button() == Qt.MouseButton.LeftButton:
            self._click_dragging = False
            self.setSliderDown(False)
            event.accept()
            return
        super().mouseReleaseEvent(event)

class ToggleSwitch(QAbstractButton):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(scale(44), scale(24))
        
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        
        brush_color = QColor("#d35400") if self.isChecked() else QColor("#cbd5e1")
        painter.setBrush(QBrush(brush_color))
        painter.setPen(Qt.PenStyle.NoPen)
        
        rect = QRectF(0, 0, self.width(), self.height())
        radius = self.height() / 2.0
        painter.drawRoundedRect(rect, radius, radius)
        
        knob_color = QColor("#ffffff")
        painter.setBrush(QBrush(knob_color))
        
        margin = scale(3)
        knob_size = self.height() - (margin * 2)
        x = self.width() - knob_size - margin if self.isChecked() else margin
        knob_rect = QRectF(x, margin, knob_size, knob_size)
        painter.drawEllipse(knob_rect)


_PREVIEW_SVG_RENDERERS: Dict[str, Optional[QSvgRenderer]] = {}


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
        theme_data = THEMES.get(self.theme_key)
        if not theme_data and self.theme_key in THEME_FALLBACKS:
            theme_data = THEMES.get(THEME_FALLBACKS[self.theme_key])
        if isinstance(theme_data, (tuple, list)) and len(theme_data) >= 2:
            return QColor(theme_data[0]), QColor(theme_data[1])
        if isinstance(theme_data, dict):
            return (
                QColor(theme_data.get("light", "#f0d9b5")),
                QColor(theme_data.get("dark", "#b58863")),
            )
        return QColor("#f0d9b5"), QColor("#b58863")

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

        painter.setPen(QColor("#cbd5e1"))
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
    """Compact 4x4 live chessboard preview widget reflecting the selected board theme and highlight color."""
    def __init__(self, theme_key: str = "Braun (Klassisch)", hl_key: str = "Gelb (Standard)", parent=None):
        self.hl_key = hl_key
        super().__init__(4, 4, scale(108), theme_key=theme_key, parent=parent)

    def set_preview_state(self, theme_key: str, hl_key: str):
        self.theme_key = theme_key
        self.hl_key = hl_key
        self.update()

    def _paint_preview_board(self, painter: QPainter, ox: float, oy: float, bw: float, bh: float, sq: float, light_col: QColor, dark_col: QColor):
        hl_val = HIGHLIGHT_COLORS.get(self.hl_key)
        if not hl_val and self.hl_key in HIGHLIGHT_COLOR_FALLBACKS:
            hl_val = HIGHLIGHT_COLORS.get(HIGHLIGHT_COLOR_FALLBACKS[self.hl_key])
        if isinstance(hl_val, QColor):
            hl_col = QColor(hl_val)
        elif isinstance(hl_val, (tuple, list)) and len(hl_val) >= 3:
            hl_col = QColor(*hl_val)
        else:
            hl_col = QColor(str(hl_val) if hl_val else "#f1c40f")
            hl_col.setAlpha(155)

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
                    piece_key = pieces[(r, c)]
                    renderer = _get_preview_piece_renderer(piece_key)
                    if renderer is not None:
                        inset = sq * 0.05
                        renderer.render(painter, rect.adjusted(inset, inset, -inset, -inset))


class SolutionArrowPreviewWidget(ResizablePreviewBoardFrame):
    """Compact 4x2 live chessboard preview showing the customizable move-hint arrow,
    ghost piece preview, and a sample Creator comment arrow using the active Creator style."""

    def __init__(
        self,
        theme_key: str = "Braun (Klassisch)",
        arrow_color: str = "#81CDFF",
        arrow_opacity: int = 90,
        arrow_outline: bool = True,
        arrow_thickness=50,
        arrow_style: str = "lichess",
        creator_palette: str = "modern",
        creator_custom_colors=None,
        creator_arrow_opacity: int = 100,
        creator_arrow_thickness=7,
        creator_arrow_style: str = "lichess",
        parent=None,
    ):
        self.arrow_color = QColor(arrow_color) if QColor(arrow_color).isValid() else QColor("#81CDFF")
        self.arrow_opacity = max(0, min(100, int(arrow_opacity)))
        self.arrow_outline = bool(arrow_outline)
        self.arrow_thickness = normalize_drawing_thickness_slider(arrow_thickness)
        self.arrow_style = arrow_style if arrow_style in ARROW_STYLE_CHOICES else "lichess"
        self.creator_palette = creator_palette if (creator_palette in DRAWING_PALETTES or creator_palette == "custom") else "modern"
        self.creator_custom_colors = dict(creator_custom_colors) if isinstance(creator_custom_colors, dict) else dict(DRAWING_PALETTES["modern"])
        self.creator_arrow_opacity = max(0, min(100, int(creator_arrow_opacity)))
        self.creator_arrow_thickness = normalize_drawing_thickness_slider(creator_arrow_thickness)
        self.creator_arrow_style = creator_arrow_style if creator_arrow_style in ARROW_STYLE_CHOICES else "lichess"
        super().__init__(4, 2, scale(176), theme_key=theme_key, parent=parent)

    def set_preview_state(
        self,
        theme_key=None,
        arrow_color=None,
        arrow_opacity=None,
        arrow_outline=None,
        arrow_thickness=None,
        arrow_style=None,
        creator_palette=None,
        creator_custom_colors=None,
        creator_arrow_opacity=None,
        creator_arrow_thickness=None,
        creator_arrow_style=None,
    ):
        if theme_key is not None:
            self.theme_key = theme_key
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

        # 2. Sample pieces using Opening Fenix's actual SVG piece set
        def _draw_piece(r, c, piece_key, opacity=1.0):
            renderer = _get_preview_piece_renderer(piece_key)
            if renderer is None:
                return
            painter.save()
            painter.setOpacity(opacity)
            inset = sq * 0.04
            rect = QRectF(ox + c * sq + inset, oy + r * sq + inset, sq - 2 * inset, sq - 2 * inset)
            renderer.render(painter, rect)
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
        super().__init__(5, 3, scale(220), theme_key=theme_key, parent=parent)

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
    ):
        if theme_key is not None:
            self.theme_key = theme_key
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
            renderer = _get_preview_piece_renderer(pk)
            if renderer is not None:
                inset = sq * 0.05
                renderer.render(painter, QRectF(ox + c * sq + inset, oy + r * sq + inset, sq - 2 * inset, sq - 2 * inset))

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


class DualModeCell(QWidget):
    """
    A table cell widget that can display either a text label or a progress bar.
    Used for the Analyse and Coverage columns during batch maintenance.
    """
    def __init__(self, initial_text: str = "-", parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(scale(6), scale(3), scale(6), scale(3))
        layout.setSpacing(0)

        self.label = QLabel(initial_text)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['bw_text']}; font-weight: 500;")

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.progress_bar.setFixedHeight(scale(20))
        self.progress_bar.hide()

        self._base_format = ""

        layout.addWidget(self.label)
        layout.addWidget(self.progress_bar)

    def show_text(self, text: str, tooltip: Optional[str] = None):
        self.progress_bar.hide()
        self._base_format = ""
        self.label.setText(text)
        self.label.show()
        if tooltip is not None:
            self.setToolTip(tooltip)
            self.label.setToolTip(tooltip)

    def show_progress(self, pct: int, tooltip: Optional[str] = None, format_str: Optional[str] = None):
        self.label.hide()
        self.progress_bar.setValue(max(0, min(100, pct)))
        self._base_format = format_str if format_str is not None else f"{pct}%"
        self.progress_bar.setFormat(self._base_format)
        self.progress_bar.show()
        if tooltip is not None:
            self.setToolTip(tooltip)
            self.progress_bar.setToolTip(tooltip)

    def update_heartbeat(self, dots_str: str):
        if not self.progress_bar.isHidden() and self._base_format:
            self.progress_bar.setFormat(f"{self._base_format} {dots_str}".strip())

    def update_loading_text(self, text: str):
        if not self.label.isHidden() and "Laden" in self.label.text():
            self.label.setText(text)

    def text(self) -> str:
        return self.label.text()


_scaled_pixmap_cache: "OrderedDict[Tuple[str, int, int], QPixmap]" = OrderedDict()
_predecoded_qimage_cache: "OrderedDict[Tuple[str, int, int], QImage]" = OrderedDict()
_MAX_PIXMAP_CACHE = 96


def invalidate_scaled_pixmap_cache(path: Optional[str] = None) -> None:
    try:
        from opening_fenix.creator.repo_selection_dialog import invalidate_cover_path_cache
        invalidate_cover_path_cache()
    except Exception:
        pass
    if path is None:
        _scaled_pixmap_cache.clear()
        _predecoded_qimage_cache.clear()
    else:
        for k in [k for k in _scaled_pixmap_cache if k[0] == path]:
            _scaled_pixmap_cache.pop(k, None)
        for k in [k for k in _predecoded_qimage_cache if k[0] == path]:
            _predecoded_qimage_cache.pop(k, None)


def predecode_scaled_qimage(path_or_default: Optional[str], width: int, height: int) -> None:
    """Thread-safe background pre-decoder that loads and scales a QImage into _predecoded_qimage_cache."""
    key = (path_or_default or "__default_logo__", width, height)
    if key in _scaled_pixmap_cache or key in _predecoded_qimage_cache:
        return
    target_size = QSize(width, height)
    target_path = path_or_default if (path_or_default and path_or_default != "__default_logo__") else os.path.join(get_base_path(), "assets", "Logo", "Logo.png")
    if not target_path or not os.path.exists(target_path):
        return
    try:
        reader = QImageReader(target_path)
        reader.setAutoTransform(True)
        orig_size = reader.size()
        if orig_size.isValid() and not orig_size.isEmpty():
            scaled_size = orig_size.scaled(target_size, Qt.AspectRatioMode.KeepAspectRatioByExpanding)
            reader.setScaledSize(scaled_size)
            img = reader.read()
            if not img.isNull():
                _predecoded_qimage_cache[key] = img
                while len(_predecoded_qimage_cache) > _MAX_PIXMAP_CACHE:
                    _predecoded_qimage_cache.popitem(last=False)
    except Exception:
        pass


_PREWARM_ASSETS_LOCK = threading.Lock()


def get_priority_prewarm_repertoires(profile_name: Optional[str] = None, explicit_active: Optional[list] = None) -> list:
    """
    Returns an ordered, deduplicated list of priority repertoires to prewarm:
    1) Active/visible repertoires of the specified or last-used profile (ordered by due count / rating)
    2) Creator favorite repertoires from config.json
    """
    from opening_fenix.core.services.repertoire_core_service import RepertoireService
    from opening_fenix.creator.repo_selection_dialog import _load_favorite_repertoires
    from opening_fenix.core.utils import get_last_active_profile_name, is_free_training_profile

    try:
        all_existing = set(RepertoireService().get_all_repertoires())
    except Exception:
        all_existing = set()
    if not all_existing:
        return []

    active_repos = []
    if explicit_active is not None:
        active_repos = [r for r in explicit_active if r in all_existing]
    else:
        target_profile = profile_name or get_last_active_profile_name()
        if target_profile and not is_free_training_profile(target_profile):
            prof_db = os.path.join(get_user_dir(), "profiles", f"{target_profile}.db")
            if os.path.exists(prof_db):
                conn = None
                try:
                    conn = sqlite3.connect(prof_db, timeout=2.0)
                    rows = conn.execute(
                        "SELECT repertoire_name FROM user_repertoire_settings "
                        "ORDER BY COALESCE(last_due_count, 0) DESC, COALESCE(rating, 800.0) DESC, repertoire_name ASC"
                    ).fetchall()
                    active_repos = [r[0] for r in rows if r and r[0] in all_existing]
                except Exception:
                    pass
                finally:
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass

    favorites = sorted([r for r in _load_favorite_repertoires() if r in all_existing], key=str.lower)

    seen = set()
    ordered = []
    for r in active_repos:
        if r not in seen:
            seen.add(r)
            ordered.append(r)
    for r in favorites:
        if r not in seen:
            seen.add(r)
            ordered.append(r)
    return ordered


def prewarm_priority_repertoire_assets(
    profile_name: Optional[str] = None,
    explicit_active: Optional[list] = None,
    first_stat_repo: Optional[str] = None,
) -> list:
    """
    Thread-safe background prewarmer for targeted priority repertoires (active profile + Creator favorites):
    - Loads assets/openings.json (~1.5 MB) for instant Creator opening detection
    - Warms fast card metadata (levels + comment languages)
    - Pre-decodes cover QImages once at 140px and derives 48px in memory
    - Optionally warms full stats for `first_stat_repo`
    """
    with _PREWARM_ASSETS_LOCK:
        try:
            from opening_fenix.core.services.opening_name_service import load_openings_database
            load_openings_database()
        except Exception:
            pass

        priority_repos = get_priority_prewarm_repertoires(
            profile_name=profile_name,
            explicit_active=explicit_active,
        )
        try:
            from opening_fenix.core.services.repertoire_core_service import get_repertoire_card_meta_fast
            from opening_fenix.creator.repo_selection_dialog import (
                get_repertoire_cover_path, predecode_repo_thumb_qimage, _REPO_THUMB_QIMAGE_CACHE
            )
            sz_card = scale(48)
            sz_thumb = scale(140)
            predecode_scaled_qimage(None, sz_card, sz_card)
            for repo_name in priority_repos:
                get_repertoire_card_meta_fast(repo_name)
                cov = get_repertoire_cover_path(repo_name)
                if cov:
                    predecode_repo_thumb_qimage(cov, sz_thumb, sz_thumb)
                    card_key = (cov, sz_card, sz_card)
                    if card_key not in _predecoded_qimage_cache:
                        thumb_img = _REPO_THUMB_QIMAGE_CACHE.get((cov, sz_thumb, sz_thumb))
                        if thumb_img is not None and not thumb_img.isNull():
                            _predecoded_qimage_cache[card_key] = thumb_img.scaled(
                                sz_card, sz_card,
                                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                Qt.TransformationMode.SmoothTransformation
                            )
                            while len(_predecoded_qimage_cache) > _MAX_PIXMAP_CACHE:
                                _predecoded_qimage_cache.popitem(last=False)
                        else:
                            predecode_scaled_qimage(cov, sz_card, sz_card)

            if first_stat_repo:
                TrainerRepoStatsWorker(None, first_stat_repo).run()
        except Exception:
            pass
        return priority_repos


def get_cached_scaled_pixmap(path_or_default: Optional[str], width: int, height: int) -> QPixmap:
    """Returns a cached QPixmap scaled to width x height, avoiding repeated disk reads and bilinear scaling."""
    key = (path_or_default or "__default_logo__", width, height)
    cached = _scaled_pixmap_cache.get(key)
    if cached is not None and not cached.isNull():
        _scaled_pixmap_cache.move_to_end(key)
        return cached

    pre_img = _predecoded_qimage_cache.get(key)
    if pre_img is not None and not pre_img.isNull():
        pix = QPixmap.fromImage(pre_img)
        _scaled_pixmap_cache[key] = pix
        _scaled_pixmap_cache.move_to_end(key)
        while len(_scaled_pixmap_cache) > _MAX_PIXMAP_CACHE:
            _scaled_pixmap_cache.popitem(last=False)
        return pix

    target_size = QSize(width, height)
    if path_or_default and path_or_default != "__default_logo__" and os.path.exists(path_or_default):
        reader = QImageReader(path_or_default)
        reader.setAutoTransform(True)
        orig_size = reader.size()
        if orig_size.isValid() and not orig_size.isEmpty():
            scaled_size = orig_size.scaled(target_size, Qt.AspectRatioMode.KeepAspectRatioByExpanding)
            reader.setScaledSize(scaled_size)
            img = reader.read()
            if not img.isNull():
                pix = QPixmap.fromImage(img)
            else:
                pix = QPixmap(path_or_default).scaled(
                    width, height,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation
                )
        else:
            pix = QPixmap(path_or_default).scaled(
                width, height,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation
            )
    else:
        logo_path = os.path.join(get_base_path(), "assets", "Logo", "Logo.png")
        if os.path.exists(logo_path):
            reader = QImageReader(logo_path)
            reader.setAutoTransform(True)
            orig_size = reader.size()
            if orig_size.isValid() and not orig_size.isEmpty():
                scaled_size = orig_size.scaled(target_size, Qt.AspectRatioMode.KeepAspectRatioByExpanding)
                reader.setScaledSize(scaled_size)
                img = reader.read()
                pix = QPixmap.fromImage(img) if not img.isNull() else QPixmap(logo_path)
            else:
                pix = QPixmap(logo_path)
        else:
            pix = QPixmap()

    _scaled_pixmap_cache[key] = pix
    _scaled_pixmap_cache.move_to_end(key)
    while len(_scaled_pixmap_cache) > _MAX_PIXMAP_CACHE:
        _scaled_pixmap_cache.popitem(last=False)
    return pix


_trainer_repo_stats_cache: "OrderedDict[Tuple[str, str], Tuple[Tuple[int, int, int, int], str, dict]]" = OrderedDict()


class TrainerRepoStatsWorker(QThread):
    stats_ready = pyqtSignal(dict)

    def __init__(self, main_window, repo_name):
        super().__init__()
        self.repo_name = repo_name

    def run(self):
        from opening_fenix.core.db.database import DatabaseManager
        from opening_fenix.core.utils import get_repertoire_db_path, get_repertoire_comment_stats
        from opening_fenix.core.services.repertoire_core_service import fetch_repertoire_info, _get_db_file_sig
        from opening_fenix.core.translation import translator
        
        if self.isInterruptionRequested():
            return

        db_path = get_repertoire_db_path(self.repo_name)
        abs_db_path = os.path.abspath(db_path) if db_path else ""
        sig = _get_db_file_sig(abs_db_path) if abs_db_path else (0, 0, 0, 0)
        cur_lang = getattr(translator, "current_lang", "de")
        cache_key = (self.repo_name, abs_db_path)
        if sig != (0, 0, 0, 0):
            cached = _trainer_repo_stats_cache.get(cache_key)
            if cached is not None and cached[0] == sig and cached[1] == cur_lang:
                if not self.isInterruptionRequested():
                    self.stats_ready.emit(dict(cached[2]))
                return

        db_manager = DatabaseManager(db_path, read_only=True)
        session = db_manager.get_session()
        
        try:
            if self.isInterruptionRequested():
                return
            try:
                info = fetch_repertoire_info(session, self.repo_name, fast_only=False)
            except Exception as ro_err:
                if "no such column" in str(ro_err).lower() or "no such table" in str(ro_err).lower():
                    session.close()
                    db_manager.close()
                    db_manager = DatabaseManager(db_path, read_only=False)
                    session = db_manager.get_session()
                    info = fetch_repertoire_info(session, self.repo_name, fast_only=False)
                else:
                    raise
            if self.isInterruptionRequested():
                return
            info["comment_stats"] = get_repertoire_comment_stats(session)
            if self.isInterruptionRequested():
                return
            if sig != (0, 0, 0, 0):
                _trainer_repo_stats_cache[cache_key] = (sig, cur_lang, dict(info))
                while len(_trainer_repo_stats_cache) > 64:
                    _trainer_repo_stats_cache.popitem(last=False)
            self.stats_ready.emit(info)
        except Exception as e:
            from opening_fenix.core.logger import logger
            logger.error(f"TrainerRepoStatsWorker error for {self.repo_name}: {e}")
            if not self.isInterruptionRequested():
                self.stats_ready.emit({"name": self.repo_name, "levels": [], "moves": "Fehler", "level_details": []})
        finally:
            try: session.close()
            except Exception: pass
            try: db_manager.close()
            except Exception: pass


_TITLE_FONTS_CACHE: Dict[int, QFontMetrics] = {}


def _get_title_font_metrics(px_size: int) -> QFontMetrics:
    fm = _TITLE_FONTS_CACHE.get(px_size)
    if fm is None:
        f = QFont("Segoe UI")
        f.setBold(True)
        f.setPixelSize(px_size)
        fm = QFontMetrics(f)
        _TITLE_FONTS_CACHE[px_size] = fm
    return fm


class RepertoireConfigCard(QFrame):
    clicked = pyqtSignal()
    
    def __init__(self, repo_name, is_active, parent_dlg):
        super().__init__()
        self.repo_name = repo_name
        self.is_active = is_active
        self.parent_dlg = parent_dlg
        self.main_window = parent_dlg.main_window
        self._last_title_best_pt = 15
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.init_ui()
        self.update_style()
        
    def init_ui(self):
        from opening_fenix.creator.repo_selection_dialog import get_repertoire_cover_path
        
        self.layout = QHBoxLayout(self)
        self.layout.setContentsMargins(scale(14), scale(10), scale(14), scale(10))
        self.layout.setSpacing(scale(14))
        
        # 1. Cover Image
        self.lbl_cover = QLabel()
        self.lbl_cover.setObjectName("RepoCover")
        self.lbl_cover.setFixedSize(scale(48), scale(48))
        cover_path = get_repertoire_cover_path(self.repo_name)
        pix = get_cached_scaled_pixmap(cover_path, scale(48), scale(48))
        self.lbl_cover.setPixmap(pix)
        self.layout.addWidget(self.lbl_cover)
        
        # 2. Info Container (direct layout to avoid 2 extra QWidgets per card)
        self.info_widget = self
        self.info_layout = QVBoxLayout()
        self.info_layout.setContentsMargins(0, 0, 0, 0)
        self.info_layout.setSpacing(scale(4))
        
        self.lbl_name = QLabel(self.repo_name)
        self.lbl_name.setObjectName("RepoName")
        self.lbl_name.setWordWrap(True)
        self.lbl_name.setMinimumWidth(0)
        self.lbl_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.info_layout.addWidget(self.lbl_name)
        
        self.levels_elo_map = {}

        self.elo_layout = QHBoxLayout()
        self.elo_layout.setContentsMargins(0, 0, 0, 0)
        self.elo_layout.setSpacing(scale(8))
        
        self.lbl_elo = QLabel("🎓 1500 Elo")
        self.lbl_elo.setObjectName("RepoElo")
        self.elo_layout.addWidget(self.lbl_elo)
        
        self.btn_toggle = ToggleSwitch()
        self.btn_toggle.setChecked(self.is_active)
        self.btn_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle.clicked.connect(self.toggle_active)
        self.elo_layout.addWidget(self.btn_toggle)
        self.elo_layout.addStretch()
        self.info_layout.addLayout(self.elo_layout)
        
        self.combo_level = NoWheelComboBox()
        self.combo_level.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_level.setMinimumWidth(scale(120))
        self.combo_level.setFixedHeight(scale(32))
        from opening_fenix.core.services.repertoire_core_service import get_repertoire_card_meta_fast
        prefetched_levels, prefetched_langs = get_repertoire_card_meta_fast(self.repo_name)
        self.populate_levels(prefetched_levels=prefetched_levels)
        self.lbl_elo.setText(f"🎓 {self.get_selected_level_elo()} Elo")
        self.combo_level.currentIndexChanged.connect(self.on_level_changed)
        self.info_layout.addWidget(self.combo_level)

        self.combo_lang = NoWheelComboBox()
        self.combo_lang.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_lang.setMinimumWidth(scale(120))
        self.combo_lang.setFixedHeight(scale(32))
        self.populate_comment_languages(prefetched_langs=prefetched_langs)
        self.combo_lang.currentIndexChanged.connect(self.on_lang_changed)
        self.info_layout.addWidget(self.combo_lang)

        # Opponent-Elo switch: only exists for multi-Elo courses, single-Elo cards look unchanged
        self.combo_prio_elo = NoWheelComboBox()
        self.combo_prio_elo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_prio_elo.setMinimumWidth(scale(120))
        self.combo_prio_elo.setFixedHeight(scale(32))
        self.combo_prio_elo.setToolTip(tr_ui(
            "open_training.card_prio_elo_tooltip",
            "Gegner-Stärke, nach der die Zugreihenfolge gewichtet wird."
        ))
        self.populate_priority_elos()
        self.combo_prio_elo.currentIndexChanged.connect(self.on_prio_elo_changed)
        self.info_layout.addWidget(self.combo_prio_elo)
        
        self.layout.addLayout(self.info_layout, 1)
        
        self.lbl_elo.setVisible(self.is_active)
        self.combo_level.setVisible(self.is_active)
        self.combo_lang.setVisible(self.is_active)
        self._apply_prio_elo_visibility()
        
        self._apply_active_card_height()
        self.adjust_title_font()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not getattr(self, "_title_font_pending", False):
            self._title_font_pending = True
            QTimer.singleShot(0, self._run_deferred_adjust_title_font)

    def _run_deferred_adjust_title_font(self):
        self._title_font_pending = False
        if not sip.isdeleted(self):
            self.adjust_title_font()

    def adjust_title_font(self):
        if not hasattr(self, 'lbl_name'):
            return
        w = self.width()
        if not self.isVisible() and w >= 500:
            avail_w = scale(185)
        else:
            avail_w = max(50, w - scale(48) - scale(42))
        cache_key = (avail_w, self.is_active)
        if getattr(self, '_last_title_font_key', None) == cache_key:
            return
        self._last_title_font_key = cache_key
        if not self.is_active:
            avail_h = self.height() - scale(16) - scale(22) - scale(4)
            if avail_h <= 10 or (not self.isVisible() and self.height() >= 200):
                avail_h = scale(34)
            max_pt = 15
            min_pt = 9
        else:
            avail_h = scale(44)
            max_pt = 15
            min_pt = 11

        text = self.repo_name
        best_pt = min_pt
        for pt in range(max_pt, min_pt - 1, -1):
            fm = _get_title_font_metrics(scale(pt))
            rect = fm.boundingRect(0, 0, avail_w, 1000, Qt.TextFlag.TextWordWrap, text)
            if rect.height() <= avail_h and rect.width() <= avail_w:
                best_pt = pt
                break
        if getattr(self, '_last_title_best_pt', None) != best_pt:
            self._last_title_best_pt = best_pt
            if best_pt == 15:
                self.lbl_name.setStyleSheet("")
            else:
                self.lbl_name.setStyleSheet(f"font-weight: 700; font-size: {scale(best_pt)}px;")

    def get_selected_level_elo(self):
        level = self.combo_level.currentData() if hasattr(self, 'combo_level') else None
        tm = getattr(self.main_window, 'training_manager', None)
        if level is None and tm and hasattr(tm, 'get_active_level'):
            level = tm.get_active_level(self.repo_name)
        if hasattr(self, 'levels_elo_map') and level in self.levels_elo_map:
            return self.levels_elo_map[level]
        return 1500

    def populate_levels(self, prefetched_levels=None):
        self.levels_elo_map = {}
        levels = prefetched_levels if prefetched_levels is not None else get_repertoire_levels_fast(self.repo_name)
        active_lvl = 1
        tm = getattr(self.main_window, 'training_manager', None)
        if tm and hasattr(tm, 'get_active_level'):
            active_lvl = tm.get_active_level(self.repo_name)

        self.combo_level.blockSignals(True)
        self.combo_level.clear()
        for lvl in levels:
            lvl_order = lvl['order']
            self.levels_elo_map[lvl_order] = int(lvl.get('target_elo') or 1500)
            self.combo_level.addItem(f"Lvl {lvl_order}: {lvl['name']}", lvl_order)
        
        idx = self.combo_level.findData(active_lvl)
        if idx != -1: self.combo_level.setCurrentIndex(idx)
        self.combo_level.blockSignals(False)

    def toggle_active(self):
        self.is_active = not self.is_active
        self.btn_toggle.blockSignals(True)
        self.btn_toggle.setChecked(self.is_active)
        self.btn_toggle.blockSignals(False)
        
        self.lbl_elo.setVisible(self.is_active)
        self.combo_level.setVisible(self.is_active)
        self.combo_lang.setVisible(self.is_active)
        self._apply_prio_elo_visibility()
        
        self._apply_active_card_height()
        self.adjust_title_font()
        
        if self.main_window and hasattr(self.main_window, 'training_manager'):
            self.main_window.training_manager.set_repo_visibility(self.repo_name, self.is_active)
            if hasattr(self.main_window, 'refresh_repertoire_buttons'):
                self.main_window.refresh_repertoire_buttons()
        self.update_style()
        self.clicked.emit()
        self.parent_dlg.refresh_trainer_repertoire_cards()

    def _has_multiple_prio_elos(self) -> bool:
        return hasattr(self, 'combo_prio_elo') and self.combo_prio_elo.count() > 1

    def _apply_prio_elo_visibility(self):
        if hasattr(self, 'combo_prio_elo'):
            self.combo_prio_elo.setVisible(self.is_active and self._has_multiple_prio_elos())

    def _apply_active_card_height(self):
        extra = scale(40) if (self.is_active and self._has_multiple_prio_elos()) else 0
        if self.is_active:
            self.setMinimumHeight(scale(168) + extra)
            self.setMaximumHeight(scale(198) + extra)
        else:
            self.setMinimumHeight(scale(78))
            self.setMaximumHeight(scale(78))

    def populate_priority_elos(self):
        from opening_fenix.core.services.repertoire_core_service import get_repertoire_lichess_elos_fast
        from opening_fenix.core.utils import get_elo_display
        default_elo, available = get_repertoire_lichess_elos_fast(self.repo_name)
        tm = getattr(self.main_window, 'training_manager', None)
        current = default_elo
        if tm and hasattr(tm, 'get_active_lichess_elo') and len(available) > 1:
            try:
                current = tm.get_active_lichess_elo(self.repo_name) or default_elo
            except Exception:
                current = default_elo
        self.combo_prio_elo.blockSignals(True)
        self.combo_prio_elo.clear()
        if len(available) > 1:
            for k in available:
                self.combo_prio_elo.addItem(f"🎯 {get_elo_display(k)}", k)
            idx = self.combo_prio_elo.findData(current)
            self.combo_prio_elo.setCurrentIndex(idx if idx >= 0 else 0)
        self.combo_prio_elo.blockSignals(False)

    def on_prio_elo_changed(self):
        elo = self.combo_prio_elo.currentData()
        tm = getattr(self.main_window, 'training_manager', None)
        if elo and tm and hasattr(tm, 'set_active_lichess_elo'):
            tm.set_active_lichess_elo(elo, self.repo_name)
            if hasattr(self.main_window, 'repertoire_manager') and getattr(self.main_window.repertoire_manager, 'active_repertoire_name', None) == self.repo_name:
                if hasattr(self.main_window, 'update_notation_display'):
                    self.main_window.update_notation_display()

    def on_level_changed(self):
        level = self.combo_level.currentData()
        if level is not None and self.main_window and hasattr(self.main_window, 'training_manager'):
            self.main_window.training_manager.set_active_level(level, self.repo_name)
            self.lbl_elo.setText(f"🎓 {self.get_selected_level_elo()} Elo")
            self.populate_comment_languages()
            if hasattr(self.main_window, 'repertoire_manager') and getattr(self.main_window.repertoire_manager, 'active_repertoire_name', None) == self.repo_name:
                if hasattr(self.main_window, 'update_notation_display'):
                    self.main_window.update_notation_display()

    def populate_comment_languages(self, prefetched_langs=None, prefetched_stats=None):
        from opening_fenix.core.services.repertoire_core_service import (
            get_repertoire_comment_languages_fast,
            get_repertoire_comment_language_stats_fast,
            get_cached_repertoire_comment_language_stats,
        )
        from opening_fenix.core.translation import tr_ui, translator
        from opening_fenix.core.utils import (
            resolve_auto_comment_language,
            get_comment_lang_counts_for_level,
        )

        if prefetched_langs is None:
            available = get_repertoire_comment_languages_fast(self.repo_name)
            comment_stats = (
                prefetched_stats
                if prefetched_stats is not None
                else get_repertoire_comment_language_stats_fast(self.repo_name)
            )
        else:
            available = prefetched_langs
            if prefetched_stats is not None:
                comment_stats = prefetched_stats
            else:
                cached_stats = get_cached_repertoire_comment_language_stats(self.repo_name)
                if isinstance(cached_stats, dict):
                    overall_langs = (cached_stats.get("overall") or {}).get("langs") or {}
                    if {str(k).lower() for k in overall_langs.keys()} == {str(l).lower() for l in available}:
                        comment_stats = cached_stats
                    else:
                        comment_stats = None
                else:
                    comment_stats = None

        curr_lang = "auto"
        tm = getattr(self.main_window, 'training_manager', None)
        if tm and hasattr(tm, 'get_comment_language'):
            curr_lang = tm.get_comment_language(self.repo_name) or "auto"

        selected_level = self.combo_level.currentData() if hasattr(self, 'combo_level') else None
        if selected_level is None and tm and hasattr(tm, 'get_active_level'):
            try:
                selected_level = tm.get_active_level(self.repo_name)
            except Exception:
                selected_level = None

        raw_app_lang = (getattr(translator, "current_lang", None) or "de").lower()
        app_lang_upper = raw_app_lang.upper()
        resolved_lang = resolve_auto_comment_language(
            app_lang=raw_app_lang,
            available_langs=available,
            comment_stats=comment_stats,
            active_level=selected_level,
        ).upper()
        if available and resolved_lang != app_lang_upper:
            total_in_scope, counts_in_scope = get_comment_lang_counts_for_level(comment_stats, selected_level)
            app_count = counts_in_scope.get(raw_app_lang, 0)
            if total_in_scope > 0 and app_count > 0:
                pct = int(round((app_count / total_in_scope) * 100))
                self.combo_lang.setToolTip(
                    tr_ui(
                        "open_training.card_comment_lang_tooltip_low_coverage",
                        "Sprache der Zugkommentare für dieses Repertoire.\nAuto folgt der Programmsprache ({app_lang}), nutzt aber {resolved_lang}, da in diesem Level nur {pct}% der Kommentare auf {app_lang} vorliegen.",
                    ).format(app_lang=app_lang_upper, resolved_lang=resolved_lang, pct=pct)
                )
            else:
                self.combo_lang.setToolTip(
                    tr_ui(
                        "open_training.card_comment_lang_tooltip_fallback",
                        "Sprache der Zugkommentare für dieses Repertoire.\nAuto folgt der Programmsprache ({app_lang}), nutzt aber {resolved_lang}, da keine {app_lang}-Kommentare vorhanden sind.",
                    ).format(app_lang=app_lang_upper, resolved_lang=resolved_lang)
                )
        else:
            self.combo_lang.setToolTip(
                tr_ui(
                    "open_training.card_comment_lang_tooltip",
                    "Sprache der Zugkommentare für dieses Repertoire.\nAuto folgt der Programmsprache (aktuell: {lang}).",
                ).format(lang=resolved_lang)
            )

        self.combo_lang.blockSignals(True)
        self.combo_lang.clear()

        if not available:
            self.combo_lang.addItem(tr_ui("open_training.card_no_comments", "💬 Keine Kommentare"), "auto")
            self.combo_lang.setEnabled(False)
        else:
            self.combo_lang.setEnabled(True)
            auto_label = tr_ui("open_training.card_comment_lang_auto", "💬 Kommentare: Auto ({lang})").format(lang=resolved_lang)
            self.combo_lang.addItem(auto_label, "auto")
            if len(available) > 1 or curr_lang == "all":
                self.combo_lang.addItem(tr_ui("open_training.card_comment_lang_all", "💬 Kommentare: Alle"), "all")
            for lang_code in available:
                code_lower = lang_code.lower()
                if code_lower == "de":
                    label = tr_ui("open_training.card_comment_lang_de", "💬 Kommentare: Deutsch")
                elif code_lower == "en":
                    label = tr_ui("open_training.card_comment_lang_en", "💬 Kommentare: Englisch")
                else:
                    label = tr_ui("open_training.card_comment_lang_other", "💬 Kommentare: {lang}").format(lang=code_lower.upper())
                self.combo_lang.addItem(label, code_lower)

        idx = self.combo_lang.findData(curr_lang)
        if idx != -1:
            self.combo_lang.setCurrentIndex(idx)
        else:
            self.combo_lang.setCurrentIndex(0)
        self.combo_lang.blockSignals(False)

    def on_lang_changed(self):
        lang = self.combo_lang.currentData()
        if lang is not None and self.main_window and hasattr(self.main_window, 'training_manager'):
            self.main_window.training_manager.set_comment_language(lang, self.repo_name)
            if hasattr(self.main_window, 'repertoire_manager') and getattr(self.main_window.repertoire_manager, 'active_repertoire_name', None) == self.repo_name:
                if hasattr(self.main_window, 'update_notation_display'):
                    self.main_window.update_notation_display()

    def update_style(self):
        is_selected = (hasattr(self.parent_dlg, "selected_trainer_repo") and self.parent_dlg.selected_trainer_repo == self.repo_name)
        state = (is_selected, self.is_active)
        if getattr(self, '_current_style_state', None) == state:
            return
        prev_state = getattr(self, '_current_style_state', None)
        self._current_style_state = state

        active_str = "true" if self.is_active else "false"
        selected_str = "true" if is_selected else "false"
        self.setProperty("active", active_str)
        self.setProperty("selected", selected_str)
        if hasattr(self, 'lbl_name'):
            self.lbl_name.setProperty("active", active_str)
        if hasattr(self, 'lbl_cover'):
            self.lbl_cover.setProperty("active", active_str)

        if prev_state is not None:
            if hasattr(self, 'lbl_name') and prev_state[1] != self.is_active:
                self.lbl_name.style().unpolish(self.lbl_name)
                self.lbl_name.style().polish(self.lbl_name)
            if hasattr(self, 'lbl_cover') and prev_state[1] != self.is_active:
                self.lbl_cover.style().unpolish(self.lbl_cover)
                self.lbl_cover.style().polish(self.lbl_cover)
            self.style().unpolish(self)
            self.style().polish(self)

    def mousePressEvent(self, event):
        child = self.childAt(event.position().toPoint())
        if child and (child == self.combo_level or self.combo_level.isAncestorOf(child) or child == self.btn_toggle):
            super().mousePressEvent(event)
            return
        
        self.parent_dlg.selected_trainer_repo = self.repo_name
        self.parent_dlg.on_trainer_repo_selected(self.repo_name)
        self.parent_dlg.update_trainer_card_selection_highlights()
        self.clicked.emit()
        super().mousePressEvent(event)


# ─── Diagnostic & Delete Level Dialogs (Preserved from RepoSettingsDialog) ─

class DiagnosticDialog(QDialog):
    def __init__(self, backend, parent=None):
        super().__init__(parent)
        set_consistent_icon(self)
        self.setWindowTitle(tr_ui("repo_settings.diag_title", "Datenbank-Diagnose"))
        self.setMinimumSize(scale(540), scale(420))
        self.backend = backend
        self.setStyleSheet(get_bw_glass_style())
        self.init_ui()
        self.run_diagnostic()

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(scale(15))
        layout.setContentsMargins(scale(20), scale(20), scale(20), scale(20))

        self.lbl_info = QLabel(tr_ui("repo_settings.diag_checking", "Überprüfe Repertoire-Struktur..."))
        self.lbl_info.setStyleSheet(f"font-weight: bold; font-size: {scale(16)}px;")
        layout.addWidget(self.lbl_info)
        
        self.txt_results = QTextEdit()
        self.txt_results.setReadOnly(True)
        self.txt_results.setMinimumHeight(scale(290))
        self.txt_results.setStyleSheet(
            f"QTextEdit {{ background-color: white; border-radius: {scale(8)}px; border: 1px solid rgba(0,0,0,0.1); padding: {scale(10)}px; }}"
        )
        layout.addWidget(self.txt_results)
        
        h_btn = QHBoxLayout()
        self.btn_repair = QPushButton(tr_widget("repo_settings.btn_repair_issues", "🔧 Probleme beheben"))
        self.btn_repair.setProperty("class", "Primary")
        self.btn_repair.clicked.connect(self.repair)
        self.btn_repair.setEnabled(False)
        self.btn_repair.setVisible(False)
        
        btn_close = QPushButton(tr_widget("repo_settings.btn_close", "Schließen"))
        btn_close.clicked.connect(self.accept)
        
        h_btn.addStretch()
        h_btn.addWidget(btn_close)
        h_btn.addWidget(self.btn_repair)
        layout.addLayout(h_btn)

    def run_diagnostic(self):
        self.issues = self.backend.run_diagnostic()
        msg = tr_ui("repo_settings.diag_result_title", "<h3 style='margin-bottom: 10px;'>Diagnose-Ergebnis:</h3>")
        has_issues = False
        
        if self.issues['schema']:
            msg += tr_ui("repo_settings.diag_schema_outdated", "<p style='color: #e74c3c;'><b>⚠️ Veraltetes Datenbankschema</b><br>Fehlende Spalten: {cols}</p>", cols=', '.join(self.issues['schema']))
            has_issues = True
        else:
            msg += tr_ui("repo_settings.diag_schema_ok", "<p style='color: #27ae60;'><b>✅ Datenbankschema</b><br>Das Schema ist aktuell.</p>")
            
        if self.issues['gaps'] > 0:
            msg += tr_ui("repo_settings.diag_gaps_warn", "<p style='color: #e74c3c;'><b>⚠️ Zug-Lücken</b><br>{count} fehlende Repertoire-Links gefunden.</p>", count=self.issues['gaps'])
            has_issues = True
        else:
            msg += tr_ui("repo_settings.diag_gaps_ok", "<p style='color: #27ae60;'><b>✅ Zug-Kette</b><br>Keine Lücken gefunden.</p>")
            
        if self.issues['duplicates'] > 0:
            msg += tr_ui("repo_settings.diag_dups_warn", "<p style='color: #e74c3c;'><b>⚠️ FEN-Duplikate</b><br>{count} doppelte Stellungen gefunden.</p>", count=self.issues['duplicates'])
            has_issues = True
        else:
            msg += tr_ui("repo_settings.diag_dups_ok", "<p style='color: #27ae60;'><b>✅ Eindeutigkeit</b><br>Keine FEN-Duplikate gefunden.</p>")
            
        orphans = self.issues.get('orphans', 0)
        if orphans == 1:
            msg += tr_ui(
                "repo_settings.diag_orphans_info_single",
                "<p style='color: #f39c12;'><b>ℹ️ Isolierte Stellungen</b><br>1 Stellung ist nicht erreichbar.</p>"
            )
        elif orphans > 1:
            msg += tr_ui(
                "repo_settings.diag_orphans_info",
                "<p style='color: #f39c12;'><b>ℹ️ Isolierte Stellungen</b><br>{count} Stellungen sind nicht erreichbar.</p>",
                count=orphans
            )
        else:
            msg += tr_ui("repo_settings.diag_orphans_ok", "<p style='color: #27ae60;'><b>✅ Erreichbarkeit</b><br>Alle Stellungen sind verknüpft.</p>")

        if self.issues.get('orphaned_lichess', 0) > 0:
            msg += tr_ui("repo_settings.diag_orphaned_lichess_warn", "<p style='color: #e67e22;'><b>⚠️ Verwaiste Lichess-Daten</b><br>{count} Cache-Einträge ohne zugehörige Stellung gefunden.</p>", count=self.issues['orphaned_lichess'])
            has_issues = True
        else:
            msg += tr_ui("repo_settings.diag_orphaned_lichess_ok", "<p style='color: #27ae60;'><b>✅ Lichess-Cache</b><br>Keine verwaisten Daten gefunden.</p>")
            
        self.txt_results.setHtml(msg)
        if has_issues:
            self.lbl_info.setText(tr_ui("repo_settings.diag_issues_found", "Probleme identifiziert! 🛠️"))
            self.btn_repair.setEnabled(True)
            self.btn_repair.setVisible(True)
        else:
            self.lbl_info.setText(tr_ui("repo_settings.diag_all_healthy", "Alles gesund! ✨"))
            self.btn_repair.setVisible(False)

    def repair(self):
        self.btn_repair.setEnabled(False)
        self.lbl_info.setText(tr_ui("repo_settings.diag_repairing", "Repariere Datenbank... ⌛"))
        QApplication.processEvents()
        self.backend.repair_diagnostic_issues()
        self.txt_results.append(tr_ui("repo_settings.diag_repair_done_title", "<br><hr><br><p style='color: #27ae60; font-weight: bold;'>Reparatur erfolgreich abgeschlossen!</p>"))
        self.lbl_info.setText(tr_ui("repo_settings.diag_repair_finished", "Reparatur fertig! ✅"))
        if hasattr(self.parent(), 'refresh_creator_info'):
            self.parent().refresh_creator_info()


class AddLevelDialog(QDialog):
    def __init__(self, levels, default_order=None, parent=None):
        super().__init__(parent)
        set_consistent_icon(self)
        self.setWindowTitle(tr_ui("repo_settings.add_level_dialog_title", "Level hinzufügen"))
        self.setMinimumWidth(scale(560))
        self.setStyleSheet(get_bw_glass_style())
        self.levels = sorted(levels, key=lambda x: x['order'])
        self.default_order = default_order
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(scale(14))
        layout.setContentsMargins(scale(22), scale(20), scale(22), scale(20))

        form = QFormLayout()
        form.setSpacing(scale(10))

        self.txt_name = QLineEdit()
        self.txt_name.setPlaceholderText(tr_ui("repo_settings.add_level_name_placeholder", "z. B. Hauptvarianten"))
        self.txt_name.textChanged.connect(self._on_input_changed)
        form.addRow(tr_ui("repo_settings.add_level_name_label", "Name des Levels:"), self.txt_name)

        self.spin_elo = NoWheelSpinBox()
        self.spin_elo.setRange(500, 3000)
        self.spin_elo.setSingleStep(25)
        self.spin_elo.setValue(1500)
        self.spin_elo.setSuffix(" Elo")
        self.spin_elo.valueChanged.connect(self._on_input_changed)
        form.addRow(tr_ui("repo_settings.add_level_elo_label", "Ziel-Elo (Trainer):"), self.spin_elo)

        self.combo_pos = NoWheelComboBox()
        n = len(self.levels)
        if n > 0:
            first_name = self.levels[0]['name']
            self.combo_pos.addItem(tr_ui("repo_settings.pos_item_start", "Position 1 (Ganz am Anfang, vor '{name}')", name=first_name), 1)
            for i in range(1, n):
                lvl_name = self.levels[i]['name']
                pos = i + 1
                self.combo_pos.addItem(tr_ui("repo_settings.pos_item_before", "Position {pos} (Vor '{name}')", pos=pos, name=lvl_name), pos)
            end_pos = n + 1
            self.combo_pos.addItem(tr_ui("repo_settings.pos_item_end", "Position {pos} (Am Ende – Höchstes Level)", pos=end_pos), end_pos)
        else:
            self.combo_pos.addItem(tr_ui("repo_settings.pos_item_default", "Position 1 (Erstes Level)"), 1)

        if self.default_order is not None:
            idx = self.combo_pos.findData(self.default_order)
            if idx >= 0:
                self.combo_pos.setCurrentIndex(idx)
            else:
                self.combo_pos.setCurrentIndex(self.combo_pos.count() - 1)
        else:
            self.combo_pos.setCurrentIndex(self.combo_pos.count() - 1)

        self.combo_pos.currentIndexChanged.connect(self._on_position_changed)
        form.addRow(tr_ui("repo_settings.add_level_pos_label", "Position / Platzierung:"), self.combo_pos)
        layout.addLayout(form)

        # Move Handling Group
        self.g_moves = QGroupBox(tr_widget("repo_settings.add_level_move_group", "Zuweisung bestehender Züge:"))
        v_moves = QVBoxLayout(self.g_moves)
        v_moves.setSpacing(scale(6))

        self.radio_take_moves = QRadioButton()
        self.radio_take_moves.setChecked(True)
        self.radio_take_moves.toggled.connect(self._on_input_changed)
        v_moves.addWidget(self.radio_take_moves)

        self.lbl_take_moves_desc = QLabel()
        self.lbl_take_moves_desc.setWordWrap(True)
        self.lbl_take_moves_desc.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: {scale(12)}px; margin-left: {scale(22)}px;")
        v_moves.addWidget(self.lbl_take_moves_desc)

        self.radio_keep_moves = QRadioButton()
        self.radio_keep_moves.toggled.connect(self._on_input_changed)
        v_moves.addWidget(self.radio_keep_moves)

        self.lbl_keep_moves_desc = QLabel()
        self.lbl_keep_moves_desc.setWordWrap(True)
        self.lbl_keep_moves_desc.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: {scale(12)}px; margin-left: {scale(22)}px;")
        v_moves.addWidget(self.lbl_keep_moves_desc)

        self.lbl_end_note = QLabel(tr_ui("repo_settings.add_level_at_end_note", "Neues Level wird am Ende angelegt und startet leer."))
        self.lbl_end_note.setStyleSheet(f"color: {COLORS['text_muted']}; font-style: italic;")
        v_moves.addWidget(self.lbl_end_note)

        layout.addWidget(self.g_moves)

        # Live Preview
        lbl_preview = QLabel(tr_ui("repo_settings.add_level_preview_title", "📋 Live-Vorschau der Level-Struktur:"))
        lbl_preview.setStyleSheet("font-weight: 600;")
        layout.addWidget(lbl_preview)

        self.tbl_preview = QTableWidget()
        self.tbl_preview.setColumnCount(4)
        self.tbl_preview.setHorizontalHeaderLabels([
            tr_ui("repo_settings.col_level", "Level"),
            tr_ui("repo_settings.col_name", "Name"),
            tr_ui("repo_settings.col_elo", "Ziel-Elo"),
            tr_ui("repo_settings.col_status", "Status / Züge")
        ])
        header = self.tbl_preview.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_preview.verticalHeader().setVisible(False)
        self.tbl_preview.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.tbl_preview.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tbl_preview.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_preview.setShowGrid(True)
        self.tbl_preview.setMinimumHeight(scale(130))
        self.tbl_preview.setMaximumHeight(scale(240))
        layout.addWidget(self.tbl_preview)

        # Buttons
        h_btn = QHBoxLayout()
        h_btn.addStretch()
        btn_cancel = QPushButton(tr_widget("login.cancel", "Abbrechen"))
        btn_cancel.clicked.connect(self.reject)
        self.btn_ok = QPushButton(tr_widget("repo_settings.btn_create_level", "➕ Level erstellen"))
        self.btn_ok.setProperty("class", "Primary")
        self.btn_ok.clicked.connect(self.accept)
        self.btn_ok.setEnabled(False)
        h_btn.addWidget(btn_cancel)
        h_btn.addWidget(self.btn_ok)
        layout.addLayout(h_btn)

        self._on_position_changed()

    def _on_position_changed(self):
        pos = self.combo_pos.currentData()
        n = len(self.levels)
        is_insert = (pos is not None and pos <= n)

        self.radio_take_moves.setVisible(is_insert)
        self.lbl_take_moves_desc.setVisible(is_insert)
        self.radio_keep_moves.setVisible(is_insert)
        self.lbl_keep_moves_desc.setVisible(is_insert)
        self.lbl_end_note.setVisible(not is_insert)

        if is_insert:
            target_lvl = next((lvl for lvl in self.levels if lvl['order'] == pos), None)
            target_name = target_lvl['name'] if target_lvl else f"Level {pos}"

            take_text = tr_ui(
                "repo_settings.add_level_take_moves",
                "Züge von bisherigem Level {order} ('{name}') übernehmen",
                order=pos,
                name=target_name
            )
            self.radio_take_moves.setText(take_text)

            take_desc = tr_ui(
                "repo_settings.add_level_take_moves_desc",
                "Das neue Level übernimmt alle Züge. Das bisherige Level rückt nach Level {next_order} und startet leer.",
                next_order=pos + 1
            )
            self.lbl_take_moves_desc.setText(take_desc)

            keep_text = tr_ui(
                "repo_settings.add_level_keep_moves",
                "Neues Level leer anlegen"
            )
            self.radio_keep_moves.setText(keep_text)

            keep_desc = tr_ui(
                "repo_settings.add_level_keep_moves_desc",
                "Bisheriges Level rückt nach Level {next_order} und behält seine Züge. Das neue Level startet mit 0 Zügen.",
                next_order=pos + 1
            )
            self.lbl_keep_moves_desc.setText(keep_desc)

        self._on_input_changed()

    def _on_input_changed(self):
        name = self.txt_name.text().strip()
        self.btn_ok.setEnabled(bool(name))
        self._update_preview()

    def _update_preview(self):
        pos = self.combo_pos.currentData()
        if pos is None: pos = len(self.levels) + 1
        name = self.txt_name.text().strip() or tr_ui("repo_settings.preview_new_level_placeholder", "(Neues Level)")
        elo = self.spin_elo.value()
        take_moves = self.radio_take_moves.isChecked() and (pos <= len(self.levels))

        projected = []
        new_entry = {
            "order": pos,
            "name": name,
            "target_elo": elo,
            "is_new": True,
            "status": tr_ui("repo_settings.status_new_takes_moves", "⭐ Neu (übernimmt Züge)") if take_moves
                      else tr_ui("repo_settings.status_new_empty", "⭐ Neu (leer)")
        }

        for lvl in self.levels:
            lvl_ord = lvl['order']
            lvl_name = lvl['name']
            lvl_elo = lvl.get('target_elo', 1500)
            if lvl_ord < pos:
                projected.append({
                    "order": lvl_ord,
                    "name": lvl_name,
                    "target_elo": lvl_elo,
                    "is_new": False,
                    "status": tr_ui("repo_settings.status_unchanged", "Unverändert")
                })
            else:
                new_ord = lvl_ord + 1
                if lvl_ord == pos and take_moves:
                    status = tr_ui("repo_settings.status_shifted_empty", "Verschoben (leer)")
                else:
                    status = tr_ui("repo_settings.status_shifted_keep", "Verschoben (Züge behalten)")
                projected.append({
                    "order": new_ord,
                    "name": lvl_name,
                    "target_elo": lvl_elo,
                    "is_new": False,
                    "status": status
                })

        projected.append(new_entry)
        projected.sort(key=lambda x: x['order'])

        self.tbl_preview.setRowCount(len(projected))
        for row, item in enumerate(projected):
            it_ord = QTableWidgetItem(str(item['order']))
            it_ord.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_nm = QTableWidgetItem(item['name'])
            it_nm.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            it_elo = QTableWidgetItem(f"{item['target_elo']} Elo")
            it_elo.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_status = QTableWidgetItem(item['status'])
            it_status.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            if item['is_new']:
                highlight_bg = QColor(48, 140, 198, 35)
                bold_font = it_nm.font()
                bold_font.setBold(True)
                for cell in (it_ord, it_nm, it_elo, it_status):
                    cell.setBackground(highlight_bg)
                    cell.setFont(bold_font)
            elif "leer" in item['status'] or "empty" in item['status'].lower():
                dim_font = it_status.font()
                dim_font.setItalic(True)
                it_status.setFont(dim_font)
                it_status.setForeground(QColor(COLORS['text_muted']))

            self.tbl_preview.setItem(row, 0, it_ord)
            self.tbl_preview.setItem(row, 1, it_nm)
            self.tbl_preview.setItem(row, 2, it_elo)
            self.tbl_preview.setItem(row, 3, it_status)
            self.tbl_preview.setRowHeight(row, scale(34))

    def get_data(self):
        name = self.txt_name.text().strip() or "Test Level"
        pos = self.combo_pos.currentData()
        elo = self.spin_elo.value()
        take_moves = self.radio_take_moves.isChecked() and (pos <= len(self.levels))
        return name, pos, elo, take_moves


class DeleteLevelDialog(QDialog):
    def __init__(self, levels, default_del_order=None, parent=None):
        super().__init__(parent)
        set_consistent_icon(self)
        self.setWindowTitle(tr_ui("repo_settings.delete_level_dialog_title", "Level löschen"))
        self.setMinimumWidth(scale(460))
        self.setStyleSheet(get_bw_glass_style())
        self.levels = sorted(levels, key=lambda x: x['order'])
        self.default_del_order = default_del_order
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(scale(15))
        layout.setContentsMargins(scale(20), scale(20), scale(20), scale(20))

        lbl_prompt = QLabel(tr_ui("repo_settings.delete_level_prompt", "Wähle das zu löschende Level und die gewünschte Aktion für die enthaltenen Züge:"))
        lbl_prompt.setWordWrap(True)
        layout.addWidget(lbl_prompt)

        form = QFormLayout()
        form.setSpacing(scale(10))
        self.combo_del = NoWheelComboBox()
        for lvl in self.levels:
            self.combo_del.addItem(f"Lvl {lvl['order']}: {lvl['name']}", lvl['order'])

        if self.default_del_order is not None:
            idx = self.combo_del.findData(self.default_del_order)
            if idx >= 0: self.combo_del.setCurrentIndex(idx)

        form.addRow(tr_ui("repo_settings.delete_level_select_del", "Zu löschendes Level:"), self.combo_del)

        self.g_mode = QGroupBox(tr_widget("repo_settings.delete_level_mode_group", "Aktion für enthaltene Züge:"))
        v_mode = QVBoxLayout(self.g_mode)
        self.radio_reassign = QRadioButton(tr_widget("repo_settings.delete_level_mode_reassign", "Züge in ein anderes Level verschieben"))
        self.radio_delete_moves = QRadioButton(tr_widget("repo_settings.delete_level_mode_delete_moves", "Alle Züge in diesem Level unwiderruflich löschen"))
        self.radio_reassign.setChecked(True)
        v_mode.addWidget(self.radio_reassign)
        v_mode.addWidget(self.radio_delete_moves)

        self.combo_target = NoWheelComboBox()
        form.addRow(tr_ui("repo_settings.delete_level_select_target", "Züge neu zuweisen nach:"), self.combo_target)

        layout.addLayout(form)
        layout.addWidget(self.g_mode)

        self.radio_reassign.toggled.connect(self._on_mode_toggled)
        self.radio_delete_moves.toggled.connect(self._on_mode_toggled)
        self.combo_del.currentIndexChanged.connect(self._update_target_combo)
        self._update_target_combo()

        layout.addStretch()

        h_btn = QHBoxLayout()
        h_btn.addStretch()
        btn_cancel = QPushButton(tr_widget("login.cancel", "Abbrechen"))
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton(tr_widget("repo_settings.btn_delete_level", "🗑️ Level löschen"))
        btn_ok.setProperty("class", "Danger")
        btn_ok.clicked.connect(self.accept)
        h_btn.addWidget(btn_cancel)
        h_btn.addWidget(btn_ok)
        layout.addLayout(h_btn)
        self.adjustSize()

    def _on_mode_toggled(self):
        self.combo_target.setEnabled(not self.radio_delete_moves.isChecked())

    def _update_target_combo(self):
        self.combo_target.clear()
        del_order = self.combo_del.currentData()
        max_order = max((lvl['order'] for lvl in self.levels), default=0)
        is_highest = (del_order == max_order)
        if is_highest:
            self.g_mode.setVisible(True)
        else:
            self.radio_reassign.setChecked(True)
            self.g_mode.setVisible(False)

        for lvl in self.levels:
            if lvl['order'] != del_order:
                self.combo_target.addItem(f"Lvl {lvl['order']}: {lvl['name']}", lvl['order'])
        self._on_mode_toggled()
        self.adjustSize()

    def get_selection(self):
        del_order = self.combo_del.currentData()
        target_order = self.combo_target.currentData()
        max_order = max((lvl['order'] for lvl in self.levels), default=0)
        is_highest = (del_order == max_order)
        delete_moves = is_highest and self.radio_delete_moves.isChecked()
        return del_order, target_order, delete_moves


class _SidebarItemCompat:
    def __init__(self, text):
        self._text = text
    def text(self):
        return self._text

class _SidebarCompat(QWidget):
    def __init__(self, dialog, is_creator=False):
        super().__init__(dialog)
        self.setObjectName("Sidebar")
        self.dialog = dialog
        self.is_creator = is_creator
        if is_creator:
            self._items = [
                _SidebarItemCompat("📋 Repertoire Identität"),
                _SidebarItemCompat("🎨 Design & Tabs"),
                _SidebarItemCompat("📥 Import & Export"),
                _SidebarItemCompat("🧠 Analyse & Engine"),
                _SidebarItemCompat("🔧 Tools & Filter"),
                _SidebarItemCompat("🚜 Batch Wartungs-Center"),
                _SidebarItemCompat("🔄 Software-Updates")
            ]
        else:
            self._items = [
                _SidebarItemCompat("🎨 Darstellung & Audio"),
                _SidebarItemCompat("🎯 Trainings-Verhalten"),
                _SidebarItemCompat("📂 Repertoire-Konfiguration"),
                _SidebarItemCompat("🔄 Software-Updates"),
                _SidebarItemCompat("❓ FAQ")
            ]
        self.hide()

    def count(self):
        return len(self._items)

    def item(self, idx):
        if 0 <= idx < len(self._items):
            return self._items[idx]
        return _SidebarItemCompat("")

    def currentRow(self):
        return self.dialog.pages.currentIndex() if hasattr(self.dialog, 'pages') else 0

    def setCurrentRow(self, row):
        if getattr(self.dialog, 'main_scroll', None):
            self.dialog.main_scroll.verticalScrollBar().setValue(0)
        if hasattr(self.dialog, 'pages') and 0 <= row < self.dialog.pages.count():
            self.dialog.pages.setCurrentIndex(row)
        if getattr(self.dialog, 'main_scroll', None):
            self.dialog.main_scroll.verticalScrollBar().setValue(0)


# ─── Unified Settings Dialog ────────────────────────────────────────────────

TRAINER_SETTINGS_KEYS = {
    "interval_preset",
    "custom_intervals",
    "alternate_move_policy",
    "queue_priority_order",
    "max_new_cards_per_day",
    "max_reviews_per_session",
    "enforce_limit_after_variation",
    "auto_delay",
    "theme",
    "highlight_color",
    "show_legal_moves",
    "solution_arrow_color",
    "solution_arrow_opacity",
    "solution_arrow_outline",
    "solution_arrow_thickness",
    "solution_arrow_style",
    "drawing_palette",
    "drawing_custom_colors",
    "drawing_highlight_style",
    "drawing_frame_fill_enabled",
    "drawing_frame_fill_opacity",
    "drawing_arrow_opacity",
    "drawing_highlight_opacity",
    "drawing_arrow_thickness",
    "drawing_arrow_style",
    "show_drawings_learn_new",
    "show_drawings_review_end",
    "anim_speed",
    "master_volume",
    "stop_at_variation_end",
    "leadup_skip_mode",
    "leadup_target_box",
    "leadup_session_limit",
    "leadup_show_once_per_session",
    "leadup_new_moves_mode",
    "leadup_skip_style",
}


class SettingsStackedWidget(QStackedWidget):
    """
    Enhanced QStackedWidget that supports transparently wrapping long pages
    inside QScrollArea while preserving exact indexOf() lookups for unwrapped
    widgets, and triggering on-demand lazy page construction when a page is shown.
    """
    def __init__(self, dialog=None):
        super().__init__(dialog)
        self._dialog = dialog

    def setCurrentIndex(self, index: int) -> None:
        if self._dialog is not None:
            self._dialog._ensure_page_built_by_index(index)
        super().setCurrentIndex(index)

    def setCurrentWidget(self, widget: QWidget) -> None:
        idx = self.indexOf(widget)
        if idx != -1:
            self.setCurrentIndex(idx)
        else:
            if self._dialog is not None:
                self._dialog._ensure_page_built(widget)
            super().setCurrentWidget(widget)

    def currentWidget(self) -> QWidget:
        w = super().currentWidget()
        if w is not None:
            wrapped = getattr(w, '_wrapped_page', None)
            if wrapped is not None:
                return wrapped
            if isinstance(w, QScrollArea) and w.widget() is not None:
                return w.widget()
        return w

    def indexOf(self, widget: QWidget) -> int:
        idx = super().indexOf(widget)
        if idx != -1:
            return idx
        for i in range(self.count()):
            w = self.widget(i)
            if getattr(w, '_wrapped_page', None) == widget:
                return i
            if isinstance(w, QScrollArea) and w.widget() == widget:
                return i
        return -1


_PAGE_ATTR_MAP = {
    # page_appearance
    "board_preview_widget": "page_appearance",
    "chk_analysis": "page_appearance",
    "chk_details": "page_appearance",
    "chk_holes": "page_appearance",
    "chk_kontrolle": "page_appearance",
    "chk_legal_moves": "page_appearance",
    "chk_spellcheck": "page_appearance",
    "chk_transpositions": "page_appearance",
    "combo_highlight": "page_appearance",
    "combo_notation": "page_appearance",
    "combo_not": "page_appearance",
    "combo_theme": "page_appearance",
    "combo_ui_lang": "page_appearance",
    "lbl_lang_hint": "page_appearance",
    "lbl_volume": "page_appearance",
    "spin_anim": "page_appearance",
    "volume_slider": "page_appearance",
    "slider_vol": "page_appearance",
    # page_engine
    "btn_check_stockfish_update": "page_engine",
    "chk_lockout_enabled": "page_engine",
    "chk_lockout_use_token": "page_engine",
    "chk_stockfish_auto_update": "page_engine",
    "combo_engine_hash": "page_engine",
    "combo_engine_threads": "page_engine",
    "lbl_global_token_status": "page_engine",
    "txt_engine_path": "page_engine",
    "txt_lichess_token": "page_engine",
    "txt_lockout_users": "page_engine",
    # page_storage
    "btn_change_storage": "page_storage",
    "btn_open_cloud_folder": "page_storage",
    "btn_refresh_inspector": "page_storage",
    "btn_reset_storage": "page_storage",
    "btn_restart_storage": "page_storage",
    "btn_sync_now": "page_storage",
    "chk_sync_engine_cache": "page_storage",
    "chk_sync_portable_settings": "page_storage",
    "chk_sync_user_dict": "page_storage",
    "lbl_cloud_sync_status": "page_storage",
    "tbl_cloud_inspector": "page_storage",
    "txt_local_workspace_path": "page_storage",
    "txt_storage_path": "page_storage",
    # page_updates
    "btn_manual_update": "page_updates",
    "lbl_current_version": "page_updates",
    "lbl_last_check": "page_updates",
    # page_trainer_repos
    "btn_reset": "page_trainer_repos",
    "btn_reset_trainer_progress": "page_trainer_repos",
    "card_container": "page_trainer_repos",
    "card_layout": "page_trainer_repos",
    "grp_info": "page_trainer_repos",
    "grp_trainer_details": "page_trainer_repos",
    "info_content_widget": "page_trainer_repos",
    "info_empty_widget": "page_trainer_repos",
    "lbl_color": "page_trainer_repos",
    "lbl_comment_stats": "page_trainer_repos",
    "lbl_db_info": "page_trainer_repos",
    "lbl_depth": "page_trainer_repos",
    "lbl_info_cover": "page_trainer_repos",
    "lbl_info_empty": "page_trainer_repos",
    "lbl_levels": "page_trainer_repos",
    "lbl_moves": "page_trainer_repos",
    "lbl_name": "page_trainer_repos",
    "lbl_trainer_repo_name": "page_trainer_repos",
    "levels_container": "page_trainer_repos",
    "levels_layout": "page_trainer_repos",
    "meta_pill": "page_trainer_repos",
    "scroll_cards": "page_trainer_repos",
    "scroll_trainer_cards": "page_trainer_repos",
    "trainer_cards_container": "page_trainer_repos",
    "trainer_cards_layout": "page_trainer_repos",
    "txt_trainer_description": "page_trainer_repos",
    # page_trainer_behavior
    "box_spinboxes": "page_trainer_behavior",
    "box_unit_combos": "page_trainer_behavior",
    "chk_leadup_once_per_session": "page_trainer_behavior",
    "chk_limit_after_var": "page_trainer_behavior",
    "combo_alt_policy": "page_trainer_behavior",
    "combo_interval_preset": "page_trainer_behavior",
    "combo_leadup_mode": "page_trainer_behavior",
    "combo_leadup_new_moves": "page_trainer_behavior",
    "combo_leadup_style": "page_trainer_behavior",
    "combo_prio_order": "page_trainer_behavior",
    "spin_delay": "page_trainer_behavior",
    "spin_leadup_box": "page_trainer_behavior",
    "spin_leadup_session_limit": "page_trainer_behavior",
    "spin_max_new": "page_trainer_behavior",
    "spin_max_reviews": "page_trainer_behavior",
    # page_cr_identity
    "btn_rem_cov": "page_cr_identity",
    "btn_remove_cover": "page_cr_identity",
    "combo_cr_color": "page_cr_identity",
    "combo_repertoire_color": "page_cr_identity",
    "combo_cr_comment_lang": "page_cr_identity",
    "combo_cr_elo": "page_cr_identity",
    "combo_repertoire_elo": "page_cr_identity",
    "g_cr_levels": "page_cr_identity",
    "g_levels": "page_cr_identity",
    "lbl_cr_ana_status": "page_cr_identity",
    "lbl_cr_comment_stats": "page_cr_identity",
    "lbl_cr_cover_preview": "page_cr_identity",
    "lbl_cover_preview": "page_cr_identity",
    "lbl_cr_db_cov": "page_cr_identity",
    "lbl_cr_header_icon": "page_cr_identity",
    "lbl_cr_name": "page_cr_identity",
    "l_n": "page_cr_identity",
    "tbl_cr_levels": "page_cr_identity",
    "tbl_levels": "page_cr_identity",
    "txt_cr_desc": "page_cr_identity",
    "txt_description": "page_cr_identity",
    "txt_cr_desc_highlighter": "page_cr_identity",
    # page_cr_alt_moves
    "btn_del_all_lich": "page_cr_alt_moves",
    "btn_delete_all_lichess": "page_cr_alt_moves",
    "btn_del_lich": "page_cr_alt_moves",
    "btn_delete_lichess": "page_cr_alt_moves",
    "btn_lich_fix_token": "page_cr_alt_moves",
    "btn_open_task_batch": "page_cr_alt_moves",
    "btn_open_task_queue": "page_cr_alt_moves",
    "btn_open_task_single": "page_cr_alt_moves",
    "btn_reset_eng": "page_cr_alt_moves",
    "btn_start_eng_scan": "page_cr_alt_moves",
    "btn_start_eng": "page_cr_alt_moves",
    "btn_start_lich_fetch": "page_cr_alt_moves",
    "btn_fetch": "page_cr_alt_moves",
    "btn_token_edit": "page_cr_alt_moves",
    "btn_token_setup": "page_cr_alt_moves",
    "btn_token_test": "page_cr_alt_moves",
    "chk_eng_reuse_courses": "page_cr_alt_moves",
    "chk_lich_reuse_courses": "page_cr_alt_moves",
    "combo_lich_max_age": "page_cr_alt_moves",
    "combo_scan_threads": "page_cr_alt_moves",
    "c_threads": "page_cr_alt_moves",
    "lbl_hub_live_status": "page_cr_alt_moves",
    "lbl_lich_status": "page_cr_alt_moves",
    "lbl_lich_token_status": "page_cr_alt_moves",
    "lbl_scan_status": "page_cr_alt_moves",
    "l_eng_status": "page_cr_alt_moves",
    "pb_lich": "page_cr_alt_moves",
    "pb_scan": "page_cr_alt_moves",
    "pb_eng": "page_cr_alt_moves",
    "spin_scan_depth": "page_cr_alt_moves",
    "s_d": "page_cr_alt_moves",
    # page_cr_backups
    "tbl_backups": "page_cr_backups",
    # page_cr_tools
    "combo_global_level": "page_cr_tools",
    "combo_prio_target": "page_cr_tools",
    "combo_prune_target_level": "page_cr_tools",
    "spin_prio_threshold": "page_cr_tools",
    "spin_prune_threshold": "page_cr_tools",
    # page_cr_maintenance
    "btn_start_batch": "page_cr_maintenance",
    "chk_batch_reuse_courses": "page_cr_maintenance",
    "chk_m_cleanup": "page_cr_maintenance",
    "chk_m_engine": "page_cr_maintenance",
    "chk_m_lichess": "page_cr_maintenance",
    "chk_m_stats": "page_cr_maintenance",
    "chk_m_transpos": "page_cr_maintenance",
    "combo_batch_max_age": "page_cr_maintenance",
    "combo_m_engine_threads": "page_cr_maintenance",
    "grp_m_engine": "page_cr_maintenance",
    "lbl_m_overall": "page_cr_maintenance",
    "lbl_m_repo_count": "page_cr_maintenance",
    "main_table": "page_cr_maintenance",
    "pb_m_overall": "page_cr_maintenance",
    "spin_m_engine_depth": "page_cr_maintenance",
    "spin_m_transpos_depth": "page_cr_maintenance",
}


def run_external_backup_import_flow(
    parent,
    zip_path: str | None = None,
    active_repo: str | None = None,
    close_sessions_fn=None,
) -> str | None:
    """
    Interactive helper to validate and import/restore an external repertoire `.zip` backup.
    Returns the target repertoire name on success, or None if cancelled/failed.
    """
    if not zip_path:
        zip_path, _ = QFileDialog.getOpenFileName(
            parent,
            tr_ui("repo_settings.dlg_import_backup_title", "Externes Backup importieren (.zip)"),
            "",
            "ZIP Archive (*.zip)",
        )
    if not zip_path:
        return None

    ok_val, err_val, info = validate_backup_zip(zip_path)
    if not ok_val:
        QMessageBox.warning(
            parent,
            tr_ui("repo_settings.dlg_import_backup_invalid_title", "Ungültiges Backup"),
            tr_ui(
                "repo_settings.dlg_import_backup_invalid_msg",
                "Die ausgewählte Datei ist kein gültiges Opening-Fenix-Backup:\n{err}",
                err=err_val,
            ),
        )
        return None

    suggested_name = info.get("repertoire_name") or "ImportedRepertoire"
    summary = tr_ui(
        "repo_settings.dlg_import_backup_summary",
        "Backup-Inhalt: '{name}' ({moves} Züge, {en} EN / {de} DE Kommentare)",
        name=suggested_name,
        moves=info.get("total_moves", 0),
        en=info.get("en_comments", 0),
        de=info.get("de_comments", 0),
    )

    target_repo = None
    overwrite = False
    if active_repo:
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(tr_ui("repo_settings.dlg_import_backup_mode_title", "Backup importieren"))
        box.setText(
            summary
            + "\n\n"
            + tr_ui(
                "repo_settings.dlg_import_backup_mode_msg",
                "Möchtest du das Backup als neues Repertoire importieren oder das aktive Repertoire '{active}' überschreiben?",
                active=active_repo,
            )
        )
        btn_new = box.addButton(
            tr_ui("repo_settings.btn_import_as_new", "Als neues Repertoire"),
            QMessageBox.ButtonRole.AcceptRole,
        )
        btn_overwrite = box.addButton(
            tr_ui("repo_settings.btn_overwrite_active", "Aktives überschreiben"),
            QMessageBox.ButtonRole.DestructiveRole,
        )
        btn_cancel = box.addButton(tr_ui("login.cancel", "Abbrechen"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked == btn_cancel or clicked is None:
            return None
        if clicked == btn_overwrite:
            target_repo = active_repo
            overwrite = True

    if target_repo is None:
        candidate = suggested_name
        suffix_idx = 2
        while os.path.exists(get_repertoire_db_path(candidate)):
            candidate = f"{suggested_name} ({suffix_idx})"
            suffix_idx += 1

        new_name, accepted = QInputDialog.getText(
            parent,
            tr_ui("repo_settings.dlg_import_backup_name_title", "Name für importiertes Repertoire"),
            summary + "\n\n" + tr_ui("repo_settings.dlg_import_backup_name_prompt", "Repertoire-Name:"),
            text=candidate,
        )
        if not accepted or not new_name.strip():
            return None
        target_repo = new_name.strip()
        if os.path.exists(get_repertoire_db_path(target_repo)):
            confirm = QMessageBox.question(
                parent,
                tr_ui("repo_settings.dlg_restore_confirm_title", "Wiederherstellen bestätigen"),
                tr_ui(
                    "repo_settings.dlg_import_backup_overwrite_existing",
                    "Das Repertoire '{repo}' existiert bereits. Möchtest du es mit diesem Backup überschreiben?",
                    repo=target_repo,
                ),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if confirm != QMessageBox.StandardButton.Yes:
                return None
            overwrite = True

    if callable(close_sessions_fn):
        close_sessions_fn(target_repo)

    ok_imp, err_imp = import_repertoire_from_external_zip(zip_path, target_repo, overwrite=overwrite)
    if ok_imp:
        QMessageBox.information(
            parent,
            tr_ui("repo_settings.dlg_import_backup_success_title", "Backup importiert"),
            tr_ui(
                "repo_settings.dlg_import_backup_success_msg",
                "Das Repertoire '{repo}' wurde erfolgreich aus dem Backup importiert.",
                repo=target_repo,
            ),
        )
        return target_repo

    QMessageBox.warning(
        parent,
        tr_ui("repo_settings.dlg_error", "Fehler"),
        tr_ui(
            "repo_settings.dlg_import_backup_error_msg",
            "Import fehlgeschlagen: {err}",
            err=err_imp,
        ),
    )
    return None


class UnifiedSettingsDialog(QDialog):
    """
    Central, consolidated settings dialog with a hierarchical, collapsible sidebar navigation.
    Replaces both SettingsDialog (Trainer) and RepoSettingsDialog (Creator).
    """
    def __init__(self, parent=None, backend=None, initial_section: str = "trainer"):
        super().__init__(parent)
        # Do not set WA_DeleteOnClose so dialog instance can be reused instantly
        set_consistent_icon(self)
        
        self.main_window = parent
        self.backend = backend
        self._owned_backend = None
        self.initial_section = initial_section
        self._built_pages = set()
        self._page_builders = {}
        self._page_scroll_wrappers = {}
        self._in_refresh_creator_info = False
        
        # Determine active profile name
        self.profile_name = "Default"
        if self.main_window:
            if getattr(self.main_window, 'profile_name', None):
                self.profile_name = self.main_window.profile_name
            elif getattr(self.main_window, 'training_manager', None) and getattr(self.main_window.training_manager, 'profile_name', None):
                self.profile_name = self.main_window.training_manager.profile_name
        
        if not self.profile_name or self.profile_name == "Default":
            self.profile_name = get_last_active_profile_name()

        # Load standalone profile settings dictionary if no active training manager is attached
        self.profile_settings = self._load_profile_settings(self.profile_name)

        display_profile = tr_ui("login.free_training", "Freies Training") if is_free_training_profile(self.profile_name) else self.profile_name
        if self.initial_section == "creator":
            repo_name = getattr(self.backend, 'active_repo_name', None) if self.backend else None
            self.setWindowTitle(tr_ui("settings.unified_window_title_creator", "Creator-Einstellungen – Opening Fenix ({repo})", repo=repo_name or "Repertoire"))
        else:
            self.setWindowTitle(tr_ui("settings.unified_window_title_trainer", "Trainer-Einstellungen – Opening Fenix ({profile})", profile=display_profile))
        self.setMinimumSize(scale(960), scale(560))
        from opening_fenix.gui.scaling import get_available_geometry
        avail_w, avail_h = get_available_geometry()
        target_w = min(scale(1380), int(avail_w * 0.92))
        target_h = min(scale(750), int(avail_h * 0.90))
        self.resize(target_w, target_h)
        self.setWindowFlags(
            Qt.WindowType.Window |
            Qt.WindowType.WindowMinMaxButtonsHint |
            Qt.WindowType.WindowCloseButtonHint
        )
        self.setModal(False)
        
        if QApplication.instance():
            QApplication.instance().aboutToQuit.connect(self.reject)
            
        self.maintenance_loaded = False
        self._trainer_cards_dirty = False
        self._backups_dirty = True
        self._desc_save_timer = QTimer(self)
        self._desc_save_timer.setSingleShot(True)
        self._desc_save_timer.setInterval(300)
        self._desc_save_timer.timeout.connect(self.save_creator_description)
        self.stats_loader = None
        self.loading_dots = 0
        self.loading_timer = None
        self.selected_trainer_repo = None
        self.selected_creator_level_order = None
        self._loaded_creator_repo = None
        self._creator_info_dirty = True

        # Compatibility method aliases for legacy code and test suites
        self.on_repo_selected = self.on_trainer_repo_selected
        self.reset_repo_progress = self.reset_trainer_repo_progress
        self.refresh_repertoire_cards = self.refresh_trainer_repertoire_cards
        self.update_card_selection_highlights = self.update_trainer_card_selection_highlights
        self.rearrange_cards_grid = self.rearrange_trainer_cards_grid
        self.refresh_info = self.refresh_creator_info

        # Set consolidated stylesheet upfront on empty dialog to avoid multi-pass cascading across 2000+ child widgets
        self.setStyleSheet(self._get_unified_dialog_stylesheet())
        self.init_ui()
        self.navigate_initial_section(self.initial_section)
        self.sidebar = _SidebarCompat(self, is_creator=(self.initial_section == "creator"))

    def __getattr__(self, name: str):
        page_attr = _PAGE_ATTR_MAP.get(name)
        if page_attr is not None and "_page_builders" in self.__dict__:
            page_widget = self.__dict__.get(page_attr)
            if page_widget is not None and page_widget not in self._built_pages:
                self._ensure_page_built(page_widget)
                if name in self.__dict__:
                    return self.__dict__[name]
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'")

    def _is_page_built(self, page_widget: Optional[QWidget]) -> bool:
        return page_widget is not None and page_widget in getattr(self, "_built_pages", set())

    def _get_unified_dialog_stylesheet(self) -> str:
        return get_bw_glass_style() + f"""
            QFrame#SidebarPanel {{
                background-color: #f1f5f9;
                border-right: 1px solid #e2e8f0;
            }}
            QLineEdit#SidebarSearch {{
                background-color: #ffffff;
                border: 1px solid #cbd5e1;
                border-radius: {scale(8)}px;
                padding: {scale(4)}px {scale(10)}px;
                font-size: {scale(12)}px;
                color: #0f172a;
            }}
            QLineEdit#SidebarSearch:focus {{
                border: 1.5px solid #0f172a;
            }}
            QTreeWidget#SidebarTree {{
                background-color: transparent;
                border: none;
                padding: {scale(2)}px 0px;
                outline: none;
                selection-background-color: transparent;
            }}
            QTreeWidget#SidebarTree::item {{
                height: {scale(34)}px;
                border-radius: {scale(7)}px;
                padding-left: {scale(8)}px;
                padding-right: {scale(8)}px;
                margin-bottom: {scale(2)}px;
                color: #334155;
                font-weight: 500;
                font-size: {scale(13)}px;
            }}
            QTreeWidget#SidebarTree::item:hover {{
                background-color: rgba(15, 23, 42, 0.05);
                color: #0f172a;
            }}
            QTreeWidget#SidebarTree::item:selected {{
                background-color: #ffffff;
                color: #0f172a;
                font-weight: 700;
                border: 1px solid #cbd5e1;
            }}
            QTreeWidget#SidebarTree::branch:selected,
            QTreeWidget#SidebarTree::branch:selected:!active,
            QTreeWidget#SidebarTree::branch:hover {{
                background-color: #f1f5f9;
                border: none;
            }}
            QWidget#ContentContainer {{
                background-color: #f8fafc;
            }}
            QFrame#CreatorHeaderBar {{
                background-color: #f1f5f9;
                border-bottom: 1px solid #e2e8f0;
            }}
            QScrollArea {{
                background: transparent;
                border: none;
            }}
            QScrollArea#TrainerCardsScroll, QScrollArea#TrainerCardsScroll QWidget#qt_scrollarea_viewport {{
                border: none;
                background-color: #ffffff;
            }}
            QTableWidget#BackupsTable::item {{
                padding: {scale(6)}px {scale(8)}px;
            }}
            QTableWidget#BackupsTable QScrollBar:vertical {{
                width: {scale(12)}px;
                background: #f8fafc;
                border-left: 1px solid #e2e8f0;
                margin: 0px;
                padding: {scale(2)}px;
            }}
            QTableWidget#BackupsTable QScrollBar::handle:vertical {{
                background: #94a3b8;
                border-radius: {scale(4)}px;
                min-height: {scale(30)}px;
            }}
            QTableWidget#BackupsTable QScrollBar::handle:vertical:hover {{
                background: #64748b;
            }}
            QLabel#PageHeaderTitle {{
                font-size: {scale(20)}px;
                font-weight: 800;
                color: #0f172a;
                background: transparent;
                border: none;
            }}
            QLabel#PageHeaderSub {{
                font-size: {scale(13)}px;
                color: #64748b;
                background: transparent;
                border: none;
            }}
            QLabel#PageHeaderBadge {{
                background-color: #f1f5f9;
                color: #475569;
                border: 1px solid #e2e8f0;
                border-radius: {scale(12)}px;
                padding: {scale(3)}px {scale(10)}px;
                font-size: {scale(11)}px;
                font-weight: 600;
            }}
            QLabel#HairlineTitle {{
                font-size: {scale(13)}px;
                font-weight: 600;
                color: #0f172a;
                border: none;
                background: transparent;
            }}
            QLabel#HairlineSub {{
                font-size: {scale(12)}px;
                color: #64748b;
                border: none;
                background: transparent;
            }}
            #TrainerCardsContainer {{
                background-color: #ffffff;
            }}
            RepertoireConfigCard[active="true"] {{
                background-color: #ffffff;
                border: 1px solid #e2e8f0;
                border-radius: {scale(10)}px;
            }}
            RepertoireConfigCard[active="true"][selected="true"] {{
                background-color: #fffaf5;
                border: 2px solid #d35400;
            }}
            RepertoireConfigCard[active="false"] {{
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: {scale(10)}px;
            }}
            RepertoireConfigCard[active="false"][selected="true"] {{
                border: 2px dashed #d35400;
            }}
            RepertoireConfigCard QWidget {{
                background: transparent;
            }}
            RepertoireConfigCard QLabel#RepoCover {{
                border: 1px solid #e2e8f0;
                border-radius: {scale(8)}px;
                background: transparent;
            }}
            RepertoireConfigCard QLabel#RepoCover[active="true"] {{
                background: white;
            }}
            RepertoireConfigCard QLabel#RepoName {{
                color: #0f172a;
                font-weight: 700;
                font-size: {scale(15)}px;
                background: transparent;
            }}
            RepertoireConfigCard QLabel#RepoName[active="false"] {{
                color: #64748b;
            }}
            RepertoireConfigCard QLabel#RepoElo {{
                color: #64748b;
                font-weight: 600;
                background: transparent;
            }}
            RepertoireConfigCard QComboBox {{
                background-color: #f8fafc;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: {scale(6)}px;
                padding-left: {scale(7)}px;
                padding-right: {scale(20)}px;
                font-size: {scale(11)}px;
                font-weight: 600;
            }}
        """

    def on_reopen(self):
        """Called when dialog is re-opened from an existing retained instance.
        Reloads all repertoire data, cards, and settings freshly from scratch."""
        # 1. Update active profile name and reload profile settings from disk
        if self.main_window:
            if getattr(self.main_window, 'profile_name', None):
                self.profile_name = self.main_window.profile_name
            elif getattr(self.main_window, 'training_manager', None) and getattr(self.main_window.training_manager, 'profile_name', None):
                self.profile_name = self.main_window.training_manager.profile_name
        self.profile_settings = self._load_profile_settings(self.profile_name)

        display_profile = tr_ui("login.free_training", "Freies Training") if is_free_training_profile(self.profile_name) else self.profile_name

        # Determine currently open/active repertoire
        curr_open = None
        if self.backend and getattr(self.backend, 'active_repo_name', None):
            curr_open = self.backend.active_repo_name
        elif self.main_window and hasattr(self.main_window, 'active_repo_name') and getattr(self.main_window, 'active_repo_name', None):
            curr_open = self.main_window.active_repo_name
        elif self.main_window and hasattr(self.main_window, 'backend') and getattr(self.main_window.backend, 'active_repo_name', None):
            curr_open = self.main_window.backend.active_repo_name
        elif self.main_window and hasattr(self.main_window, 'repertoire_manager'):
            curr_open = getattr(self.main_window.repertoire_manager, 'active_repertoire_name', None)

        # In Creator mode or when an active course is open, ALWAYS auto-select the currently open course.
        # Only fall back to previous dropdown selection if no active repo is open.
        if curr_open:
            self.populate_active_repo_dropdown(target_repo=curr_open)
        else:
            previous_selection = self.combo_active_repo.currentData() if hasattr(self, 'combo_active_repo') else None
            self.populate_active_repo_dropdown()
            if previous_selection:
                idx = self.combo_active_repo.findData(previous_selection)
                if idx >= 0:
                    self.combo_active_repo.blockSignals(True)
                    self.combo_active_repo.setCurrentIndex(idx)
                    self.combo_active_repo.blockSignals(False)

        if self.initial_section == "creator":
            repo_name = self.combo_active_repo.currentData() or (getattr(self.backend, 'active_repo_name', None) if self.backend else None)
            self.setWindowTitle(tr_ui("settings.unified_window_title_creator", "Creator-Einstellungen – Opening Fenix ({repo})", repo=repo_name or "Repertoire"))
            self._creator_info_dirty = True
            self._trainer_cards_dirty = True
            self._backups_dirty = True
            self.ensure_backend_for_active_repo()
            if self._is_page_built(getattr(self, 'page_cr_identity', None)):
                self.refresh_creator_info()
            if self._is_page_built(getattr(self, 'page_cr_backups', None)) and self.pages.currentWidget() == self.page_cr_backups:
                self.refresh_backups_list()
        else:
            self._creator_info_dirty = True
            self.setWindowTitle(tr_ui("settings.unified_window_title_trainer", "Trainer-Einstellungen – Opening Fenix ({profile})", profile=display_profile))
            # Reload / sync trainer repertoire cards and active selection
            if self._is_page_built(getattr(self, 'page_trainer_repos', None)):
                self.refresh_trainer_repertoire_cards()

                active_repo = None
                if self.main_window and hasattr(self.main_window, 'repertoire_manager'):
                    active_repo = getattr(self.main_window.repertoire_manager, 'active_repertoire_name', None)
                target_repo = active_repo or getattr(self, 'selected_trainer_repo', None)
                if target_repo:
                    self.on_trainer_repo_selected(target_repo)
                    self.update_trainer_card_selection_highlights()
            else:
                self._trainer_cards_dirty = True

        # Reset maintenance loaded flag so maintenance center queries latest data when viewed
        self.maintenance_loaded = False

        # Re-synchronize live tab configuration and appearance controls without firing change signals
        self.sync_creator_tab_checkboxes()
        self.sync_appearance_controls()

    def sync_creator_tab_checkboxes(self):
        """Synchronizes tab checkboxes with the live creator_active_tabs config without triggering save signals."""
        if not self._is_page_built(getattr(self, 'page_appearance', None)) or 'chk_details' not in self.__dict__:
            return
        active_tabs = self.get_config().get("creator_active_tabs", ["DETAILS", "ANALYSIS"])
        for chk, key in [(self.chk_details, "DETAILS"), (self.chk_analysis, "ANALYSIS"), 
                         (self.chk_transpositions, "TRANSPOSITIONS"),
                         (self.chk_holes, "HOLES"), (self.chk_kontrolle, "KONTROLLE")]:
            chk.blockSignals(True)
            chk.setChecked(key in active_tabs)
            chk.blockSignals(False)

    def sync_appearance_controls(self):
        """Synchronizes theme, highlight color, volume, etc. with live settings."""
        if not self._is_page_built(getattr(self, 'page_appearance', None)):
            return
        if 'chk_spellcheck' in self.__dict__:
            from opening_fenix.core.spellcheck_service import get_spellcheck_service
            self.chk_spellcheck.blockSignals(True)
            self.chk_spellcheck.setChecked(get_spellcheck_service().is_enabled())
            self.chk_spellcheck.blockSignals(False)

        if 'combo_theme' in self.__dict__:
            current_theme = self.get_setting("theme", "Braun (Klassisch)")
            if isinstance(current_theme, str):
                current_theme = normalize_text_encoding(current_theme)
            idx = self.combo_theme.findData(current_theme)
            if idx < 0: idx = self.combo_theme.findText(current_theme)
            if idx < 0 and current_theme in THEME_FALLBACKS:
                idx = self.combo_theme.findData(THEME_FALLBACKS[current_theme])
            if idx >= 0:
                self.combo_theme.blockSignals(True)
                self.combo_theme.setCurrentIndex(idx)
                self.combo_theme.blockSignals(False)

        if 'chk_legal_moves' in self.__dict__:
            show_legal = self.get_setting("show_legal_moves", True)
            if show_legal is None:
                show_legal = True
            self.chk_legal_moves.blockSignals(True)
            self.chk_legal_moves.setChecked(bool(show_legal))
            self.chk_legal_moves.blockSignals(False)

        if 'slider_sol_arrow_opacity' in self.__dict__:
            sol_color = self.get_setting("solution_arrow_color", "#81CDFF") or "#81CDFF"
            sol_opacity = self.get_setting("solution_arrow_opacity", 90)
            sol_opacity = 90 if sol_opacity is None else max(0, min(100, int(sol_opacity)))
            sol_outline = self.get_setting("solution_arrow_outline", True)
            sol_outline = True if sol_outline is None else bool(sol_outline)
            sol_thk = normalize_drawing_thickness_slider(self.get_setting("solution_arrow_thickness", 50))
            sol_st = self.get_setting("solution_arrow_style", "lichess") or "lichess"
            self._solution_arrow_color = str(sol_color)
            self._update_solution_arrow_color_button()
            if 'combo_sol_arrow_style' in self.__dict__:
                idx_ss = self.combo_sol_arrow_style.findData(sol_st)
                if idx_ss >= 0:
                    self.combo_sol_arrow_style.blockSignals(True)
                    self.combo_sol_arrow_style.setCurrentIndex(idx_ss)
                    self.combo_sol_arrow_style.blockSignals(False)
            self.slider_sol_arrow_opacity.blockSignals(True)
            self.slider_sol_arrow_opacity.setValue(sol_opacity)
            self.slider_sol_arrow_opacity.blockSignals(False)
            if 'lbl_sol_arrow_opacity' in self.__dict__:
                self.lbl_sol_arrow_opacity.setText(f"{sol_opacity}%")
            if 'slider_sol_arrow_thickness' in self.__dict__:
                self.slider_sol_arrow_thickness.blockSignals(True)
                self.slider_sol_arrow_thickness.setValue(sol_thk)
                self.slider_sol_arrow_thickness.blockSignals(False)
                self.lbl_sol_arrow_thickness.setText(f"{round(drawing_thickness_to_scale(sol_thk) * 100)}%")
            if 'chk_sol_arrow_outline' in self.__dict__:
                self.chk_sol_arrow_outline.blockSignals(True)
                self.chk_sol_arrow_outline.setChecked(sol_outline)
                self.chk_sol_arrow_outline.blockSignals(False)
            if 'solution_arrow_preview_widget' in self.__dict__ and self.solution_arrow_preview_widget:
                theme_name = self.combo_theme.currentData() if 'combo_theme' in self.__dict__ else self.get_setting("theme", "Braun (Klassisch)")
                d_pal_now = self.get_setting("drawing_palette", "modern") or "modern"
                d_aop_now = self.get_setting("drawing_arrow_opacity", 100)
                d_aop_now = 100 if d_aop_now is None else max(20, min(100, int(d_aop_now)))
                d_thk_now = normalize_drawing_thickness_slider(self.get_setting("drawing_arrow_thickness", 7))
                d_st_now = self.get_setting("drawing_arrow_style", "lichess") or "lichess"
                d_cust_now = getattr(self, '_drawing_custom_colors', None)
                self.solution_arrow_preview_widget.set_preview_state(
                    theme_key=theme_name,
                    arrow_color=self._solution_arrow_color,
                    arrow_opacity=sol_opacity,
                    arrow_outline=sol_outline,
                    arrow_thickness=sol_thk,
                    arrow_style=sol_st,
                    creator_palette=d_pal_now,
                    creator_custom_colors=d_cust_now,
                    creator_arrow_opacity=d_aop_now,
                    creator_arrow_thickness=d_thk_now,
                    creator_arrow_style=d_st_now,
                )

        if 'combo_drawing_palette' in self.__dict__:
            d_pal = self.get_setting("drawing_palette", "modern") or "modern"
            d_custom = self.get_setting("drawing_custom_colors", None)
            self._drawing_custom_colors = dict(DRAWING_PALETTES["modern"])
            if isinstance(d_custom, dict):
                for ck, cv in d_custom.items():
                    if ck in self._drawing_custom_colors and QColor(str(cv)).isValid():
                        self._drawing_custom_colors[ck] = QColor(str(cv)).name().upper()
            d_hl = self.get_setting("drawing_highlight_style", "frame") or "frame"
            d_ff = self.get_setting("drawing_frame_fill_enabled", False)
            d_ff = False if d_ff is None else bool(d_ff)
            d_ffo = self.get_setting("drawing_frame_fill_opacity", 15)
            d_ffo = 15 if d_ffo is None else max(0, min(100, int(d_ffo)))
            d_thk = normalize_drawing_thickness_slider(self.get_setting("drawing_arrow_thickness", 7))
            d_st = self.get_setting("drawing_arrow_style", "lichess") or "lichess"
            d_aop = self.get_setting("drawing_arrow_opacity", 100)
            d_aop = 100 if d_aop is None else max(20, min(100, int(d_aop)))
            d_hop = self.get_setting("drawing_highlight_opacity", 100)
            d_hop = 100 if d_hop is None else max(20, min(100, int(d_hop)))
            d_learn = self.get_setting("show_drawings_learn_new", True)
            d_learn = True if d_learn is None else bool(d_learn)
            d_end = self.get_setting("show_drawings_review_end", True)
            d_end = True if d_end is None else bool(d_end)

            for combo, val in [
                (self.combo_drawing_palette, d_pal),
                (self.combo_drawing_hl_style, d_hl),
                (self.combo_drawing_arrow_style, d_st),
            ]:
                idx = combo.findData(val)
                if idx >= 0:
                    combo.blockSignals(True)
                    combo.setCurrentIndex(idx)
                    combo.blockSignals(False)
            if 'w_custom_drawing_colors' in self.__dict__:
                self.w_custom_drawing_colors.setVisible(d_pal == "custom")
                self._refresh_custom_drawing_color_buttons()
            if 'row_drawing_frame_fill' in self.__dict__:
                self.row_drawing_frame_fill.setVisible(d_hl == "frame")
                self.chk_drawing_frame_fill.blockSignals(True)
                self.chk_drawing_frame_fill.setChecked(d_ff)
                self.chk_drawing_frame_fill.blockSignals(False)
                self.slider_drawing_frame_fill_op.blockSignals(True)
                self.slider_drawing_frame_fill_op.setValue(d_ffo)
                self.slider_drawing_frame_fill_op.setEnabled(d_ff)
                self.slider_drawing_frame_fill_op.blockSignals(False)
                self.lbl_drawing_frame_fill_op.setText(f"{d_ffo}%")
                self.lbl_drawing_frame_fill_op.setEnabled(d_ff)
            if 'slider_drawing_thickness' in self.__dict__:
                self.slider_drawing_thickness.blockSignals(True)
                self.slider_drawing_thickness.setValue(d_thk)
                self.slider_drawing_thickness.blockSignals(False)
                self.lbl_drawing_thickness.setText(f"{round(drawing_thickness_to_scale(d_thk) * 100)}%")
            self.slider_drawing_arrow_op.blockSignals(True)
            self.slider_drawing_arrow_op.setValue(d_aop)
            self.slider_drawing_arrow_op.blockSignals(False)
            self.lbl_drawing_arrow_op.setText(f"{d_aop}%")
            self.slider_drawing_hl_op.blockSignals(True)
            self.slider_drawing_hl_op.setValue(d_hop)
            self.slider_drawing_hl_op.blockSignals(False)
            self.lbl_drawing_hl_op.setText(f"{d_hop}%")
            self.chk_drawings_learn_new.blockSignals(True)
            self.chk_drawings_learn_new.setChecked(d_learn)
            self.chk_drawings_learn_new.blockSignals(False)
            self.chk_drawings_review_end.blockSignals(True)
            self.chk_drawings_review_end.setChecked(d_end)
            self.chk_drawings_review_end.blockSignals(False)
            self._refresh_drawing_shortcut_legend()
            if 'creator_drawings_preview_widget' in self.__dict__ and self.creator_drawings_preview_widget:
                theme_name = self.combo_theme.currentData() if 'combo_theme' in self.__dict__ else self.get_setting("theme", "Braun (Klassisch)")
                self.creator_drawings_preview_widget.set_preview_state(
                    theme_key=theme_name,
                    palette=d_pal,
                    custom_colors=self._drawing_custom_colors,
                    highlight_style=d_hl,
                    frame_fill_enabled=d_ff,
                    frame_fill_opacity=d_ffo,
                    arrow_opacity=d_aop,
                    highlight_opacity=d_hop,
                    arrow_thickness=d_thk,
                    arrow_style=d_st,
                )
            if 'solution_arrow_preview_widget' in self.__dict__ and self.solution_arrow_preview_widget:
                self.solution_arrow_preview_widget.set_preview_state(
                    creator_palette=d_pal,
                    creator_custom_colors=self._drawing_custom_colors,
                    creator_arrow_opacity=d_aop,
                    creator_arrow_thickness=d_thk,
                    creator_arrow_style=d_st,
                )
            if '_lbl_legend_creator_dot' in self.__dict__ and self._lbl_legend_creator_dot:
                creator_green_hex = (
                    self._drawing_custom_colors.get("green", "#22C55E")
                    if d_pal == "custom"
                    else DRAWING_PALETTES.get(d_pal, DRAWING_PALETTES["modern"]).get("green", "#22C55E")
                )
                self._lbl_legend_creator_dot.setStyleSheet(
                    f"background-color: {creator_green_hex}; border: 1px solid rgba(15, 23, 42, 0.2); border-radius: {scale(3)}px;"
                )

        if 'combo_highlight' in self.__dict__:
            current_hl = self.get_setting("highlight_color", "Gelb (Standard)")
            if isinstance(current_hl, str):
                current_hl = normalize_text_encoding(current_hl)
            idx_hl = self.combo_highlight.findData(current_hl)
            if idx_hl < 0: idx_hl = self.combo_highlight.findText(current_hl)
            if idx_hl < 0 and current_hl in HIGHLIGHT_COLOR_FALLBACKS:
                idx_hl = self.combo_highlight.findData(HIGHLIGHT_COLOR_FALLBACKS[current_hl])
            if idx_hl >= 0:
                self.combo_highlight.blockSignals(True)
                self.combo_highlight.setCurrentIndex(idx_hl)
                self.combo_highlight.blockSignals(False)

    @property
    def selected_repo(self):
        return self.selected_trainer_repo

    @selected_repo.setter
    def selected_repo(self, val):
        self.selected_trainer_repo = val

    def on_auto_check_updates_toggled(self, checked: bool):
        cfg = get_config_dict()
        cfg["auto_check_updates"] = checked
        save_config_dict(cfg)
        self.set_setting("auto_check_updates", checked)

    def save_repertoire_elo(self, val=None):
        backend = getattr(self, 'backend', None)
        if not backend or not getattr(backend, 'session', None):
            return
        if val is None and hasattr(self, 'combo_repertoire_elo'):
            val = self.combo_repertoire_elo.currentText()
        if val:
            internal_elo = get_elo_internal(val)
            backend.set_meta("elo", internal_elo)
            backend.set_meta("lichess_elo", internal_elo)
            try: backend.session.commit()
            except: pass
            if self.main_window and hasattr(self.main_window, 'set_repertoire_elo'):
                mw_backend = getattr(self.main_window, 'backend', None)
                if mw_backend and getattr(mw_backend, 'active_repo_name', None) == getattr(backend, 'active_repo_name', None):
                    self.main_window.set_repertoire_elo(internal_elo)


    def save_description(self):
        backend = getattr(self, 'backend', None)
        if not backend or not getattr(backend, 'session', None):
            return
        desc = self.txt_description.toPlainText() if hasattr(self, 'txt_description') else ""
        backend.set_meta("description", desc)
        try: backend.session.commit()
        except: pass

    def add_level(self):
        self.add_creator_level()

    def edit_level_elo(self, row):
        self.edit_creator_level_elo(row)

    def rename_repertoire(self):
        self.rename_active_repertoire()

    def select_cover_image(self):
        self.select_creator_cover()

    def remove_cover_image(self):
        self.remove_creator_cover()

    def change_board_theme(self, theme_name):
        if isinstance(theme_name, str):
            theme_name = normalize_text_encoding(theme_name)
        if 'combo_theme' in self.__dict__:
            idx = self.combo_theme.findData(theme_name)
            if idx < 0: idx = self.combo_theme.findText(theme_name)
            if idx < 0 and theme_name in THEME_FALLBACKS:
                idx = self.combo_theme.findData(THEME_FALLBACKS[theme_name])
            if idx >= 0:
                self.combo_theme.setCurrentIndex(idx)
        self.set_setting("theme", theme_name)
        if self.main_window and hasattr(self.main_window, 'board_widget') and hasattr(self.main_window.board_widget, 'set_theme'):
            self.main_window.board_widget.set_theme(theme_name)

    def change_highlight_color(self, color_name):
        if isinstance(color_name, str):
            color_name = normalize_text_encoding(color_name)
        if 'combo_highlight' in self.__dict__:
            idx = self.combo_highlight.findData(color_name)
            if idx < 0: idx = self.combo_highlight.findText(color_name)
            if idx < 0 and color_name in HIGHLIGHT_COLOR_FALLBACKS:
                idx = self.combo_highlight.findData(HIGHLIGHT_COLOR_FALLBACKS[color_name])
            if idx >= 0:
                self.combo_highlight.setCurrentIndex(idx)
        self.set_setting("highlight_color", color_name)
        if self.main_window and hasattr(self.main_window, 'board_widget') and hasattr(self.main_window.board_widget, 'set_highlight_color'):
            self.main_window.board_widget.set_highlight_color(color_name)

    def change_volume(self, val):
        if 'volume_slider' in self.__dict__:
            self.volume_slider.setValue(val)
        self.set_setting("master_volume", val)

    def save_tab_settings(self):
        self.save_creator_tab_settings()

    def paste_pgn_dialog(self):
        if self.main_window and hasattr(self.main_window, 'paste_pgn_dialog'):
            self.main_window.paste_pgn_dialog()

    def import_pgn_file_dialog(self):
        if self.main_window and hasattr(self.main_window, 'import_pgn_file_dialog'):
            self.main_window.import_pgn_file_dialog()

    def on_token_changed(self, token):
        if 'txt_lichess_token' in self.__dict__:
            self.txt_lichess_token.setText(token)
        self.set_setting("lichess_token", token)
        if 'lbl_lich_token_status' in self.__dict__:
            self._refresh_token_status_card()

    def _test_global_lichess_token(self):
        """Test the token currently in the global settings text field."""
        from opening_fenix.core.services.lichess_service import is_valid_token_string
        token = self.txt_lichess_token.text().strip() if hasattr(self, 'txt_lichess_token') else ""
        if not hasattr(self, 'lbl_global_token_status'):
            return
        if not is_valid_token_string(token):
            self.lbl_global_token_status.setText("⚠️ " + tr_ui("lichess_token.status_none", "Noch kein Lichess-Token hinterlegt."))
            self.lbl_global_token_status.setStyleSheet(f"color: #e67e22; font-size: {scale(12)}px;")
            return
        self.lbl_global_token_status.setText("⏳ " + tr_ui("lichess_token.checking", "Prüfe Token bei Lichess..."))
        self.lbl_global_token_status.setStyleSheet(f"color: #2980b9; font-size: {scale(12)}px;")
        from PyQt6.QtCore import QThread, pyqtSignal as _pySig

        class _GlobalTestWorker(QThread):
            done = _pySig(bool, str)
            def __init__(self, tok):
                super().__init__()
                self._tok = tok
            def run(self):
                from opening_fenix.core.services.lichess_service import verify_lichess_token as _v
                self.done.emit(*_v(self._tok))

        self._global_token_worker = _GlobalTestWorker(token)

        def on_result(success, msg):
            from PyQt6 import sip
            if sip.isdeleted(self) or not hasattr(self, 'lbl_global_token_status') or sip.isdeleted(self.lbl_global_token_status):
                return
            if success:
                self.lbl_global_token_status.setText("✅ " + msg)
                self.lbl_global_token_status.setStyleSheet(f"color: #27ae60; font-size: {scale(12)}px; font-weight: bold;")
            else:
                self.lbl_global_token_status.setText("❌ " + msg)
                self.lbl_global_token_status.setStyleSheet(f"color: #e74c3c; font-size: {scale(12)}px; font-weight: bold;")

        self._global_token_worker.done.connect(on_result)
        self._global_token_worker.start()

    def run_variation_name_repair(self):
        backend = self.ensure_backend_for_active_repo()
        if backend and hasattr(backend, 'reset_and_repair_variation_names'):
            backend.reset_and_repair_variation_names()

    def start_analysis(self):
        self.open_task_center(initial_tab=0)

    def open_task_center(self, initial_tab=None):
        backend = self.ensure_backend_for_active_repo()
        active_repo = (self.combo_active_repo.currentData() if hasattr(self, 'combo_active_repo') and self.combo_active_repo else None) or (backend.active_repo_name if backend else None)
        if self.main_window and hasattr(self.main_window, 'open_task_center'):
            self.main_window.open_task_center(initial_tab=initial_tab)
            if active_repo and hasattr(self.main_window, 'task_center_dialog') and self.main_window.task_center_dialog:
                if hasattr(self.main_window.task_center_dialog, 'set_active_repertoire'):
                    self.main_window.task_center_dialog.set_active_repertoire(active_repo)
            return
        from opening_fenix.gui.dialogs.task_center_dialog import TaskCenterDialog
        from PyQt6 import sip
        if not hasattr(self, 'task_center_dialog') or not self.task_center_dialog or sip.isdeleted(self.task_center_dialog):
            self.task_center_dialog = TaskCenterDialog(None, active_repo_name=active_repo)
        else:
            if active_repo and hasattr(self.task_center_dialog, 'set_active_repertoire'):
                self.task_center_dialog.set_active_repertoire(active_repo)
        if initial_tab is not None and not isinstance(initial_tab, bool) and hasattr(self.task_center_dialog, 'tabs'):
            self.task_center_dialog.tabs.setCurrentIndex(int(initial_tab))
        bring_window_to_front(self.task_center_dialog)

    def _select_all_maintenance_repos(self, checked):
        self._select_all_maintenance(checked)

    def _load_profile_settings(self, profile_name: str) -> dict:
        if not profile_name:
            return {}
        profiles_dir = os.path.join(get_user_dir(), "profiles")
        settings_path = os.path.join(profiles_dir, f"{profile_name}_settings.json")
        if os.path.exists(settings_path):
            try:
                with open(settings_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {}

    def _save_profile_settings(self, profile_name: str, settings_dict: dict):
        if not profile_name:
            return
        profiles_dir = os.path.join(get_user_dir(), "profiles")
        os.makedirs(profiles_dir, exist_ok=True)
        settings_path = os.path.join(profiles_dir, f"{profile_name}_settings.json")
        try:
            with open(settings_path, "w", encoding="utf-8") as f:
                json.dump(settings_dict, f, indent=4)
        except Exception:
            pass

    def get_config(self) -> Dict[str, Any]:
        """Helper to get global config dict."""
        if self.main_window and hasattr(self.main_window, 'config') and isinstance(self.main_window.config, dict):
            return self.main_window.config
        return get_config_dict()

    def save_config(self):
        """Helper to persist global config dict."""
        if self.main_window and hasattr(self.main_window, 'save_config'):
            self.main_window.save_config()
        elif self.main_window and hasattr(self.main_window, 'config') and isinstance(self.main_window.config, dict):
            save_config_dict(self.main_window.config)

    def get_setting(self, key, default=None):
        """Helper to retrieve profile or config setting."""
        if self.main_window and getattr(self.main_window, 'training_manager', None):
            val = self.main_window.training_manager.get_setting(key)
            if val is not None:
                return val
            if self.initial_section == "trainer":
                return default
        elif hasattr(self, 'profile_settings') and isinstance(self.profile_settings, dict):
            if key in TRAINER_SETTINGS_KEYS:
                if key in self.profile_settings and self.profile_settings[key] is not None:
                    return self.profile_settings[key]
                if self.initial_section == "trainer":
                    return default
        return self.get_config().get(key, default)

    def set_setting(self, key, value):
        """Helper to save setting both globally and in current/last active profile."""
        cfg = self.get_config()
        cfg[key] = value
        save_config_dict(cfg)
        if self.main_window and hasattr(self.main_window, 'config') and isinstance(self.main_window.config, dict):
            self.main_window.config[key] = value
        if self.main_window and hasattr(self.main_window, 'save_config'):
            try: self.main_window.save_config()
            except: pass
        if self.main_window and getattr(self.main_window, 'training_manager', None):
            self.main_window.training_manager.set_setting(key, value)
        elif getattr(self, 'profile_name', None):
            if not hasattr(self, 'profile_settings') or self.profile_settings is None:
                self.profile_settings = {}
            if key in TRAINER_SETTINGS_KEYS or not self.main_window or not hasattr(self.main_window, 'config'):
                self.profile_settings[key] = value
                self._save_profile_settings(self.profile_name, self.profile_settings)

        if self.main_window and hasattr(self.main_window, 'set_setting'):
            try: self.main_window.set_setting(key, value)
            except: pass

        if key == "anim_speed" and self.main_window and hasattr(self.main_window, 'board_widget') and self.main_window.board_widget:
            try: self.main_window.board_widget.update_animation_metrics(value)
            except: pass

    # ─── Concept 2 / Hybrid Scannable UI Helpers ────────────────────────────

    def _make_page_header(self, title: str, subtitle: str = "", badge_text: str = "") -> QWidget:
        """Creates a clean Concept 2 page header with bold title, muted subtitle, and optional right-aligned badge."""
        hdr = QFrame()
        hdr.setObjectName("PageHeader")
        h_lay = QHBoxLayout(hdr)
        h_lay.setContentsMargins(0, 0, 0, scale(4))
        h_lay.setSpacing(scale(16))

        v_txt = QVBoxLayout()
        v_txt.setContentsMargins(0, 0, 0, 0)
        v_txt.setSpacing(scale(3))

        lbl_t = QLabel(title)
        lbl_t.setObjectName("PageHeaderTitle")
        v_txt.addWidget(lbl_t)

        if subtitle:
            lbl_s = QLabel(subtitle)
            lbl_s.setObjectName("PageHeaderSub")
            lbl_s.setWordWrap(True)
            v_txt.addWidget(lbl_s)

        h_lay.addLayout(v_txt, 1)

        if badge_text:
            lbl_b = QLabel(badge_text)
            lbl_b.setObjectName("PageHeaderBadge")
            h_lay.addWidget(lbl_b, 0, Qt.AlignmentFlag.AlignTop)

        return hdr

    def _make_hairline_row(self, title: str, subtitle: str, control: QWidget, is_last: bool = False, control_stretch: int = 0) -> QFrame:
        """Creates a Concept 2 two-column scannable row with title + muted description on left, control on right, and 1px hairline divider."""
        row = QFrame()
        row.setObjectName("HairlineRowLast" if is_last else "HairlineRow")
        h_lay = QHBoxLayout(row)
        h_lay.setContentsMargins(scale(4), scale(10), scale(4), scale(10))
        h_lay.setSpacing(scale(20))

        v_left = QVBoxLayout()
        v_left.setContentsMargins(0, 0, 0, 0)
        v_left.setSpacing(scale(2))

        lbl_t = QLabel(title)
        lbl_t.setObjectName("HairlineTitle")
        lbl_t.setWordWrap(True)
        v_left.addWidget(lbl_t)

        if subtitle:
            lbl_sub = QLabel(subtitle)
            lbl_sub.setObjectName("HairlineSub")
            lbl_sub.setWordWrap(True)
            v_left.addWidget(lbl_sub)

        h_lay.addLayout(v_left, 1)
        if control is not None:
            if control_stretch > 0:
                h_lay.addWidget(control, control_stretch, Qt.AlignmentFlag.AlignVCenter)
            else:
                h_lay.addWidget(control, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return row

    def _make_compact_row(
        self,
        title: str,
        tooltip: str,
        control: QWidget,
        is_last: bool = False,
        inline_hint: Optional[str] = None,
    ) -> QFrame:
        """Creates a compact single-line setting row with hover tooltip and optional subtle '?' badge."""
        row = QFrame()
        row.setObjectName("HairlineRowLast" if is_last else "HairlineRow")
        h_lay = QHBoxLayout(row)
        h_lay.setContentsMargins(scale(2), scale(6), scale(2), scale(6))
        h_lay.setSpacing(scale(12))

        h_lbl = QHBoxLayout()
        h_lbl.setContentsMargins(0, 0, 0, 0)
        h_lbl.setSpacing(scale(6))

        lbl_t = QLabel(title)
        lbl_t.setObjectName("HairlineTitle")
        lbl_t.setWordWrap(True)
        lbl_t.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 600; color: #1e293b; border: none; background: transparent;")
        h_lbl.addWidget(lbl_t)

        if tooltip:
            lbl_q = QLabel("?")
            lbl_q.setAlignment(Qt.AlignmentFlag.AlignCenter)
            q_sz = scale(15)
            lbl_q.setFixedSize(q_sz, q_sz)
            lbl_q.setStyleSheet(f"""
                QLabel {{
                    background-color: #f1f5f9;
                    color: #64748b;
                    border: 1px solid #cbd5e1;
                    border-radius: {q_sz // 2}px;
                    font-size: {scale(10)}px;
                    font-weight: 700;
                }}
            """)
            lbl_q.setToolTip(tooltip)
            lbl_t.setToolTip(tooltip)
            row.setToolTip(tooltip)
            if control is not None and not control.toolTip():
                control.setToolTip(tooltip)
            h_lbl.addWidget(lbl_q)

        h_lbl.addStretch()
        h_lay.addLayout(h_lbl, 1)

        if control is not None:
            if inline_hint:
                w_right = QWidget()
                v_right = QVBoxLayout(w_right)
                v_right.setContentsMargins(0, 0, 0, 0)
                v_right.setSpacing(scale(3))
                v_right.addWidget(control, 0, Qt.AlignmentFlag.AlignRight)
                lbl_hint = QLabel(inline_hint)
                lbl_hint.setWordWrap(True)
                lbl_hint.setStyleSheet(f"color: #64748b; font-size: {scale(10)}px; border: none; background: transparent;")
                v_right.addWidget(lbl_hint, 0, Qt.AlignmentFlag.AlignRight)
                h_lay.addWidget(w_right, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            else:
                h_lay.addWidget(control, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return row

    # ─── UI Architecture ────────────────────────────────────────────────────

    def init_ui(self):
        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 1. Left Sidebar Panel (Search Filter + Hierarchical QTreeWidget)
        self.sidebar_panel = QFrame()
        self.sidebar_panel.setObjectName("SidebarPanel")
        self.sidebar_panel.setFixedWidth(scale(315))
        v_side = QVBoxLayout(self.sidebar_panel)
        v_side.setContentsMargins(scale(12), scale(14), scale(12), scale(12))
        v_side.setSpacing(scale(10))

        # Sidebar Header + Search Filter
        h_brand = QHBoxLayout()
        h_brand.setContentsMargins(scale(4), 0, scale(4), 0)
        lbl_side_brand = QLabel(tr_ui("settings.sidebar_brand", "⚙️ Einstellungen"))
        lbl_side_brand.setStyleSheet(f"font-size: {scale(15)}px; font-weight: 800; color: #0f172a; background: transparent;")
        lbl_ver_pill = QLabel(f"v{APP_VERSION}")
        lbl_ver_pill.setStyleSheet(f"""
            background-color: #e2e8f0;
            color: #475569;
            border-radius: {scale(8)}px;
            padding: {scale(2)}px {scale(8)}px;
            font-size: {scale(11)}px;
            font-weight: 700;
        """)
        h_brand.addWidget(lbl_side_brand)
        h_brand.addStretch()
        h_brand.addWidget(lbl_ver_pill)
        v_side.addLayout(h_brand)

        # Profile Badge (clean, calm badge in sidebar)
        h_prof = QHBoxLayout()
        h_prof.setContentsMargins(scale(4), 0, scale(4), 0)
        display_profile = tr_ui("login.free_training", "Freies Training") if is_free_training_profile(self.profile_name) else self.profile_name
        self.lbl_profile_badge = QLabel(f"👤 {display_profile}")
        self.lbl_profile_badge.setStyleSheet(f"""
            background-color: #ffffff;
            color: #334155;
            border: 1px solid #cbd5e1;
            border-radius: {scale(10)}px;
            padding: {scale(3)}px {scale(10)}px;
            font-size: {scale(11)}px;
            font-weight: 600;
        """)
        h_prof.addWidget(self.lbl_profile_badge)
        h_prof.addStretch()
        v_side.addLayout(h_prof)

        self.txt_sidebar_search = QLineEdit()
        self.txt_sidebar_search.setObjectName("SidebarSearch")
        self.txt_sidebar_search.setPlaceholderText(tr_ui("settings.search_placeholder", "🔍 Einstellungen filtern..."))
        self.txt_sidebar_search.setClearButtonEnabled(True)
        self.txt_sidebar_search.setFixedHeight(scale(34))
        self.txt_sidebar_search.textChanged.connect(self.filter_sidebar_tree)
        v_side.addWidget(self.txt_sidebar_search)

        self.sidebar_tree = QTreeWidget()
        self.sidebar_tree.setHeaderHidden(True)
        self.sidebar_tree.setObjectName("SidebarTree")
        self.sidebar_tree.setIndentation(scale(12))
        self.sidebar_tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.sidebar_tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sidebar_tree.itemClicked.connect(self.on_tree_item_clicked)
        v_side.addWidget(self.sidebar_tree, 1)

        main_layout.addWidget(self.sidebar_panel)

        # 2. Right Content Area (Repertoire Bar + Stacked Pages)
        self.content_container = QWidget()
        self.content_container.setObjectName("ContentContainer")
        v_right = QVBoxLayout(self.content_container)
        v_right.setContentsMargins(0, 0, 0, 0)
        v_right.setSpacing(0)

        self.ctx_buttons = {}

        # Course Selector Bar (Shown only when a Creator tab is selected)
        self.creator_header_bar = QFrame()
        self.creator_header_bar.setObjectName("CreatorHeaderBar")
        h_cr_bar = QHBoxLayout(self.creator_header_bar)
        h_cr_bar.setContentsMargins(scale(28), scale(8), scale(28), scale(8))
        h_cr_bar.setSpacing(scale(12))

        lbl_cr_prompt = QLabel(tr_ui("settings.editing_course_label", "📚 Kurs bearbeiten:"))
        lbl_cr_prompt.setStyleSheet(f"font-weight: 700; font-size: {scale(13)}px; color: #1e293b; border: none; background: transparent;")
        self.combo_active_repo = NoWheelComboBox()
        self.combo_active_repo.setMinimumWidth(scale(260))
        self.combo_active_repo.setFixedHeight(scale(32))
        self.populate_active_repo_dropdown()
        self.combo_active_repo.currentIndexChanged.connect(self.on_creator_repo_switched)

        h_cr_bar.addWidget(lbl_cr_prompt)
        h_cr_bar.addWidget(self.combo_active_repo)
        h_cr_bar.addStretch()
        self.creator_header_bar.hide()
        v_right.addWidget(self.creator_header_bar)

        # Content Pages Stack (single-layer scroll per page, no double-nested QScrollArea)
        self.pages = SettingsStackedWidget(self)
        self.page_item_map = {}

        self.build_all_pages()

        v_right.addWidget(self.pages, 1)

        main_layout.addWidget(self.content_container, 1)

    @property
    def main_scroll(self) -> Optional[QScrollArea]:
        """Returns the active page's QScrollArea (compatibility for scroll-reset callers & tests)."""
        if not hasattr(self, 'pages') or not self.pages:
            return None
        w = QStackedWidget.currentWidget(self.pages)
        if isinstance(w, QScrollArea):
            return w
        if w is not None:
            return w.findChild(QScrollArea)
        return None

    def filter_sidebar_tree(self, query: str):
        """Filters sidebar tree items dynamically based on search text."""
        q = (query or "").strip().lower()
        root = self.sidebar_tree.invisibleRootItem()
        for i in range(root.childCount()):
            sec_item = root.child(i)
            sec_match = q in sec_item.text(0).lower()
            any_child_visible = False
            for j in range(sec_item.childCount()):
                child = sec_item.child(j)
                match = (not q) or sec_match or (q in child.text(0).lower())
                child.setHidden(not match)
                if match:
                    any_child_visible = True
            sec_item.setHidden(bool(q) and not any_child_visible)
            if q and any_child_visible:
                sec_item.setExpanded(True)

    def _update_context_pills(self, active_ctx: str):
        pass

    def on_context_pill_clicked(self, ctx_key: str):
        section_map = {
            "global": getattr(self, "sec_global", None),
            "trainer": getattr(self, "sec_trainer", None),
            "creator": getattr(self, "sec_creator", None),
            "help": getattr(self, "sec_help", None),
        }
        sec_item = section_map.get(ctx_key)
        if sec_item and sec_item.childCount() > 0:
            sec_item.setExpanded(True)
            first_child = sec_item.child(0)
            self.sidebar_tree.setCurrentItem(first_child)
            self.on_tree_item_clicked(first_child, 0)

    def populate_active_repo_dropdown(self, target_repo=None):
        self.combo_active_repo.blockSignals(True)
        self.combo_active_repo.clear()
        try:
            repos = sorted(RepertoireService().get_all_repertoires())
        except OSError:
            repos = []
        if self.backend and getattr(self.backend, 'active_repo_name', None) and isinstance(self.backend.active_repo_name, str):
            if self.backend.active_repo_name not in repos:
                repos.append(self.backend.active_repo_name)
        for r in repos:
            self.combo_active_repo.addItem(r, r)

        curr_active = target_repo
        if not curr_active:
            if self.backend and getattr(self.backend, 'active_repo_name', None) in repos:
                curr_active = self.backend.active_repo_name
            elif self.main_window and hasattr(self.main_window, 'active_repo_name') and getattr(self.main_window, 'active_repo_name', None) in repos:
                curr_active = self.main_window.active_repo_name
            elif self.main_window and hasattr(self.main_window, 'backend') and getattr(self.main_window.backend, 'active_repo_name', None) in repos:
                curr_active = self.main_window.backend.active_repo_name
            elif self.main_window and hasattr(self.main_window, 'repertoire_manager'):
                act = getattr(self.main_window.repertoire_manager, 'active_repertoire_name', None)
                if act in repos:
                    curr_active = act

        if curr_active and curr_active in repos:
            idx = self.combo_active_repo.findData(curr_active)
            if idx >= 0:
                self.combo_active_repo.setCurrentIndex(idx)
        elif repos:
            self.combo_active_repo.setCurrentIndex(0)
        else:
            self.combo_active_repo.setCurrentIndex(-1)
        self.combo_active_repo.blockSignals(False)

    def select_course(self, repo_name: str):
        """Explicitly selects the given course/repertoire in the creator dropdown and refreshes its view."""
        if not repo_name or not hasattr(self, 'combo_active_repo'):
            return
        idx = self.combo_active_repo.findData(repo_name)
        if idx < 0:
            self.combo_active_repo.addItem(repo_name, repo_name)
            idx = self.combo_active_repo.findData(repo_name)
        if idx >= 0:
            self._flush_pending_description()
            changed = (self.combo_active_repo.currentIndex() != idx)
            if changed:
                self.combo_active_repo.blockSignals(True)
                self.combo_active_repo.setCurrentIndex(idx)
                self.combo_active_repo.blockSignals(False)
                self._creator_info_dirty = True
                self._backups_dirty = True
            self.ensure_backend_for_active_repo()
            if changed or getattr(self, '_creator_info_dirty', True) or getattr(self, '_loaded_creator_repo', None) != repo_name:
                if self._is_page_built(getattr(self, 'page_cr_identity', None)) or self.initial_section == "creator":
                    self.refresh_creator_info()
            if self._is_page_built(getattr(self, 'page_cr_backups', None)) and hasattr(self, 'pages') and self.pages.currentIndex() == self.pages.indexOf(self.page_cr_backups):
                if getattr(self, '_backups_dirty', True):
                    self.refresh_backups_list()
            if self.initial_section == "creator":
                self.setWindowTitle(tr_ui("settings.unified_window_title_creator", "Creator-Einstellungen – Opening Fenix ({repo})", repo=repo_name or "Repertoire"))

    def ensure_backend_for_active_repo(self):
        repo_name = None
        if hasattr(self, 'combo_active_repo') and self.combo_active_repo:
            repo_name = self.combo_active_repo.currentData() or self.combo_active_repo.currentText()
        if not repo_name and self.backend:
            repo_name = getattr(self.backend, 'active_repo_name', None)
        if not repo_name and hasattr(self, 'selected_trainer_repo') and self.selected_trainer_repo:
            repo_name = self.selected_trainer_repo
        if not repo_name:
            return None

        # Verify repo actually exists before attempting to load or create backend!
        db_path = get_repertoire_db_path(repo_name)
        if not db_path or not os.path.exists(db_path):
            if self.backend and hasattr(self.backend, '_mock_name') and getattr(self.backend, 'active_repo_name', None) == repo_name:
                return self.backend
            return None

        from opening_fenix.creator.creator_window import CreatorBackend
        if not self.backend:
            if not self._owned_backend:
                self._owned_backend = CreatorBackend()
            self.backend = self._owned_backend
            
        if getattr(self.backend, 'active_repo_name', None) != repo_name:
            try:
                self.backend.load_repertoire(repo_name)
            except Exception as e:
                from opening_fenix.core.logger import logger
                logger.error(f"Error loading repertoire {repo_name} into backend: {e}")
        return self.backend

    def on_creator_repo_switched(self):
        self._flush_pending_description()
        self._creator_info_dirty = True
        self._backups_dirty = True
        self.ensure_backend_for_active_repo()
        if self._is_page_built(getattr(self, 'page_cr_identity', None)):
            self.refresh_creator_info()
        if self._is_page_built(getattr(self, 'page_cr_backups', None)) and hasattr(self, 'pages') and self.pages.currentIndex() == self.pages.indexOf(self.page_cr_backups):
            self.refresh_backups_list()
        if self.initial_section == "creator":
            repo_name = self.combo_active_repo.currentData() or self.combo_active_repo.currentText()
            self.setWindowTitle(tr_ui("settings.unified_window_title_creator", "Creator-Einstellungen – Opening Fenix ({repo})", repo=repo_name or "Repertoire"))

    # ─── Sidebar Tree & Navigation ──────────────────────────────────────────

    def _wrap_page_if_needed(self, page_widget: QWidget) -> QWidget:
        if isinstance(page_widget, QScrollArea):
            return page_widget
        # If the page already has a top-level full-page QScrollArea (e.g. FAQ or Creator Tools):
        if getattr(page_widget, "_no_outer_scroll", False):
            return page_widget
        if page_widget == getattr(self, "page_faq", None) or page_widget == getattr(self, "page_cr_tools", None):
            return page_widget

        existing = getattr(self, "_page_scroll_wrappers", {}).get(page_widget)
        if existing is not None:
            return existing

        scroll = QScrollArea()
        scroll._wrapped_page = page_widget
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        if hasattr(self, "_page_scroll_wrappers"):
            self._page_scroll_wrappers[page_widget] = scroll
        if self._is_page_built(page_widget) and scroll.widget() is None:
            scroll.setWidget(page_widget)
        return scroll

    def _ensure_page_built_by_index(self, index: int) -> None:
        if not hasattr(self, "pages") or not (0 <= index < self.pages.count()):
            return
        slot = QStackedWidget.widget(self.pages, index)
        page_widget = getattr(slot, "_wrapped_page", None) or slot
        self._ensure_page_built(page_widget)

    def _ensure_page_built(self, page_widget: Optional[QWidget]) -> None:
        if page_widget is None or page_widget in self._built_pages:
            return
        builder_name = self._page_builders.get(page_widget)
        if not builder_name:
            return
        self._built_pages.add(page_widget)
        getattr(self, builder_name)(page_widget)
        scroll = self._page_scroll_wrappers.get(page_widget)
        if scroll is not None and scroll.widget() is None:
            scroll.setWidget(page_widget)

        # Post-build synchronization when pages are built lazily on demand
        if page_widget == getattr(self, "page_cr_identity", None):
            if not getattr(self, "_in_refresh_creator_info", False) and getattr(self, "_creator_info_dirty", True):
                if self.backend or (hasattr(self, "combo_active_repo") and self.combo_active_repo.currentData()):
                    self.refresh_creator_info()
        elif page_widget == getattr(self, "page_cr_tools", None):
            self._populate_creator_tool_level_combos()
        elif page_widget == getattr(self, "page_cr_backups", None):
            if getattr(self, "_backups_dirty", True):
                self.refresh_backups_list()

    def build_all_pages(self):
        self.all_registered_pages = []
        self.pages.setUpdatesEnabled(False)
        self.sidebar_tree.setUpdatesEnabled(False)

        # Instantiate lightweight page shells; contents are built lazily on first visit or attribute access
        self.page_appearance = QWidget()
        self.page_engine = QWidget()
        self.page_storage = QWidget()
        self.page_updates = QWidget()
        self.page_faq = QWidget()
        self.page_about = QWidget()
        self.page_trainer_repos = QWidget()
        self.page_trainer_behavior = QWidget()
        self.page_cr_identity = QWidget()
        self.page_cr_alt_moves = QWidget()
        self.page_cr_imex = QWidget()
        self.page_cr_backups = QWidget()
        self.page_cr_tools = QWidget()
        self.page_cr_diag = QWidget()
        self.page_cr_maintenance = QWidget()

        self._page_builders = {
            self.page_appearance: "init_page_appearance",
            self.page_engine: "init_page_engine_apis",
            self.page_storage: "init_page_storage",
            self.page_updates: "init_page_updates",
            self.page_faq: "init_page_faq",
            self.page_about: "init_page_about",
            self.page_trainer_repos: "init_page_trainer_repos",
            self.page_trainer_behavior: "init_page_trainer_behavior",
            self.page_cr_identity: "init_page_creator_identity",
            self.page_cr_alt_moves: "init_page_creator_alt_moves",
            self.page_cr_imex: "init_page_creator_imex",
            self.page_cr_backups: "init_page_creator_backups",
            self.page_cr_tools: "init_page_creator_tools",
            self.page_cr_diag: "init_page_creator_diagnostics",
            self.page_cr_maintenance: "init_page_creator_maintenance",
        }

        # Pre-register primary pages to self.pages so legacy indices 0..N match expectations
        if self.initial_section == "creator":
            ordered_primaries = [
                self.page_cr_identity,      # 0: Identity & Levels
                self.page_appearance,       # 1: Design & Tabs
                self.page_cr_imex,          # 2: Import & Export
                self.page_cr_alt_moves,     # 3: Analysis & Engine
                self.page_cr_tools,         # 4: Tools & Filter
                self.page_cr_maintenance,   # 5: Batch Maintenance Center
                self.page_updates           # 6: Software Updates
            ]
        else:
            ordered_primaries = [
                self.page_appearance,       # 0: Appearance
                self.page_trainer_behavior, # 1: Training Behavior
                self.page_trainer_repos,    # 2: Repertoire Configuration
                self.page_updates,          # 3: Software Updates
                self.page_faq               # 4: FAQ
            ]
        for p in ordered_primaries:
            self.pages.addWidget(self._wrap_page_if_needed(p))
            self.all_registered_pages.append(p)

        # 1. GLOBAL SETTINGS
        self.sec_global = self.add_section_header(tr_ui("settings.sec_global", "🌐 GLOBALE EINSTELLUNGEN"))
        self.add_nav_item(self.sec_global, tr_ui("settings.nav_appearance", "🎨 Darstellung & Audio"), self.page_appearance)
        self.add_nav_item(self.sec_global, tr_ui("settings.nav_engine_apis", "🤖 Schach-Engine, Lichess APIs & Fairplay"), self.page_engine)
        self.item_storage = self.add_nav_item(self.sec_global, tr_ui("settings.nav_storage", "💾 Speicherort & Daten"), self.page_storage)
        self.add_nav_item(self.sec_global, tr_ui("settings.nav_updates", "🔄 Software-Updates"), self.page_updates)

        # 2. HELP & ABOUT (Between Global and Trainer)
        self.sec_help = self.add_section_header(tr_ui("settings.sec_help", "❓ HILFE & ÜBER OPENING-FENIX"))
        self.add_nav_item(self.sec_help, tr_ui("settings.nav_faq", "📖 FAQ"), self.page_faq)
        self.add_nav_item(self.sec_help, tr_ui("settings.nav_about", "ℹ️ Über Opening-Fenix"), self.page_about)

        # 3. TRAINER SETTINGS ("Profile: Felix")
        display_profile = tr_ui("login.free_training", "Freies Training") if is_free_training_profile(self.profile_name) else self.profile_name
        self.sec_trainer = self.add_section_header(tr_ui("settings.sec_trainer", "🎯 TRAINER-EINSTELLUNGEN ({profile})", profile=display_profile))
        self.item_trainer_repos = self.add_nav_item(self.sec_trainer, tr_ui("settings.nav_trainer_repos", "📚 Repertoire-Konfiguration"), self.page_trainer_repos)
        self.add_nav_item(self.sec_trainer, tr_ui("settings.nav_trainer_behavior", "🎯 Trainingsverhalten"), self.page_trainer_behavior)

        # 4. CREATOR (Course Authoring)
        self.sec_creator = self.add_section_header(tr_ui("settings.sec_creator", "🛠️ CREATOR (Kurs-Editor)"))
        self.item_creator_identity = self.add_nav_item(self.sec_creator, tr_ui("settings.nav_creator_identity", "📋 Repertoire-Identität & Level"), self.page_cr_identity, is_creator=True)
        self.item_creator_alt_moves = self.add_nav_item(self.sec_creator, tr_ui("settings.nav_creator_alt_moves", "⚡ Analyse & Wartung (Task-Center)"), self.page_cr_alt_moves, is_creator=True)
        self.add_nav_item(self.sec_creator, tr_ui("settings.nav_creator_imex", "📥 Import & Export"), self.page_cr_imex, is_creator=True)
        self.add_nav_item(self.sec_creator, tr_ui("settings.nav_creator_backups", "⏮️ Backups & Wiederherstellung"), self.page_cr_backups, is_creator=True)
        self.add_nav_item(self.sec_creator, tr_ui("settings.nav_creator_tools", "🔧 Verschiedene Werkzeuge"), self.page_cr_tools, is_creator=True)
        self.add_nav_item(self.sec_creator, tr_ui("settings.nav_creator_diag", "🔍 Datenbank-Diagnose"), self.page_cr_diag, is_creator=True)
        self.pages.setUpdatesEnabled(True)
        self.sidebar_tree.setUpdatesEnabled(True)
        self._fit_sidebar_width()

    def _fit_sidebar_width(self):
        """Sizes the sidebar once from bold nav label metrics so items do not elide across languages/DPIs."""
        if not hasattr(self, "sidebar_panel") or not hasattr(self, "sidebar_tree"):
            return
        bold_font = QFont(self.sidebar_tree.font())
        bold_font.setPixelSize(max(12, scale(13)))
        bold_font.setBold(True)
        fm = QFontMetrics(bold_font)
        max_w = 0
        root = self.sidebar_tree.invisibleRootItem()
        for i in range(root.childCount()):
            sec = root.child(i)
            for j in range(sec.childCount()):
                txt = sec.child(j).text(0)
                w = fm.horizontalAdvance(txt)
                if w > max_w:
                    max_w = w
        # Account for panel margins, tree indentation, item padding, selected border, and scrollbar
        needed_w = max_w + max(84, scale(96))
        target_w = max(scale(315), min(scale(390), needed_w))
        self.sidebar_panel.setFixedWidth(target_w)

    def add_section_header(self, text: str) -> QTreeWidgetItem:
        header = QTreeWidgetItem(self.sidebar_tree)
        header.setText(0, text)
        header.setFlags(Qt.ItemFlag.ItemIsEnabled)
        font = header.font(0)
        font.setBold(True)
        font.setPointSize(scale(9))
        header.setFont(0, font)
        header.setForeground(0, QBrush(QColor("#64748b")))
        header.setSizeHint(0, QSize(0, scale(32)))
        return header

    def add_nav_item(self, parent_header: QTreeWidgetItem, text: str, page_widget: QWidget, is_creator: bool = False) -> QTreeWidgetItem:
        if page_widget not in self.all_registered_pages:
            wrapped = self._wrap_page_if_needed(page_widget)
            idx = self.pages.addWidget(wrapped)
            self.all_registered_pages.append(page_widget)
        else:
            idx = self.pages.indexOf(page_widget)
        item = QTreeWidgetItem(parent_header)
        item.setText(0, text)
        item.setToolTip(0, text)
        item.setData(0, Qt.ItemDataRole.UserRole, idx)
        item.setData(0, Qt.ItemDataRole.UserRole + 1, is_creator)
        return item

    def on_tree_item_clicked(self, item: QTreeWidgetItem, column: int):
        idx = item.data(0, Qt.ItemDataRole.UserRole)
        if idx is not None:
            if self.main_scroll:
                self.main_scroll.verticalScrollBar().setValue(0)
            self.pages.setCurrentIndex(idx)
            is_creator = item.data(0, Qt.ItemDataRole.UserRole + 1)
            is_maintenance = (idx == self.pages.indexOf(self.page_cr_maintenance))
            self.creator_header_bar.setVisible(bool(is_creator) and not is_maintenance)

            if is_maintenance:
                if hasattr(self, 'chk_m_transpos'):
                    self.chk_m_transpos.setChecked(False)
                if not self.maintenance_loaded:
                    self.maintenance_loaded = True
                    self.refresh_maintenance_table(start_stats_worker=True)
            elif is_creator and not is_maintenance:
                backend = self.ensure_backend_for_active_repo()
                active_name = getattr(backend, 'active_repo_name', None) if backend else None
                if getattr(self, '_creator_info_dirty', True) or getattr(self, '_loaded_creator_repo', None) != active_name:
                    self.refresh_creator_info()
                if hasattr(self, 'page_cr_backups') and idx == self.pages.indexOf(self.page_cr_backups):
                    if getattr(self, '_backups_dirty', True):
                        self.refresh_backups_list()
            elif hasattr(self, 'page_trainer_repos') and idx == self.pages.indexOf(self.page_trainer_repos):
                if getattr(self, '_trainer_cards_dirty', False):
                    self._trainer_cards_dirty = False
                    self.refresh_trainer_repertoire_cards()
                    if hasattr(self, 'update_trainer_card_selection_highlights'):
                        self.update_trainer_card_selection_highlights()
            if self.main_scroll:
                self.main_scroll.verticalScrollBar().setValue(0)
        else:
            item.setExpanded(not item.isExpanded())

    def navigate_to_storage(self):
        """Navigates directly to the Storage & Cloud Sync page and refreshes live status."""
        if hasattr(self, "sec_global"):
            self.sec_global.setExpanded(True)
        if hasattr(self, "item_storage") and self.item_storage is not None:
            self.sidebar_tree.setCurrentItem(self.item_storage)
            self.on_tree_item_clicked(self.item_storage, 0)
            if hasattr(self, "_refresh_cloud_storage_ui"):
                self._refresh_cloud_storage_ui()

    def navigate_initial_section(self, section: str):
        self.sec_global.setExpanded(True)
        self.sec_help.setExpanded(False)
        if section == "creator":
            self.sec_trainer.setExpanded(False)
            self.sec_creator.setExpanded(True)
            self.sidebar_tree.setCurrentItem(self.item_creator_identity)
            self.on_tree_item_clicked(self.item_creator_identity, 0)
        else:
            self.sec_creator.setExpanded(False)
            self.sec_trainer.setExpanded(True)
            self.sidebar_tree.setCurrentItem(self.item_trainer_repos)
            self.on_tree_item_clicked(self.item_trainer_repos, 0)

    # ─── PAGE 1.1: Appearance & Sound (Global) ──────────────────────────────

    def init_page_appearance(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(18))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.nav_appearance", "🎨 Darstellung & Audio"),
            tr_ui("settings.appearance_page_sub", "Passe Schachbrett-Design, Zug-Hervorhebung, Animationstempo, Sprache und Soundeffekte an.")
        ))

        # 🎨 Optics Card (Responsive Split Layout: Live Board Preview left + Compact Tooltip Rows right)
        g_design = QGroupBox(tr_widget("settings.optics_title", "🎨 Optik & Schachbrett"))
        v_design = QVBoxLayout(g_design)
        v_design.setContentsMargins(scale(14), scale(14), scale(14), scale(12))
        v_design.setSpacing(0)

        self.combo_theme = NoWheelComboBox()
        self.combo_theme.setMinimumWidth(scale(165))
        for t_key in THEMES.keys():
            self.combo_theme.addItem(tr_ui(f"themes.{t_key}", t_key), t_key)
        current_theme = self.get_setting("theme", "Braun (Klassisch)")
        if isinstance(current_theme, str):
            current_theme = normalize_text_encoding(current_theme)
        idx = self.combo_theme.findData(current_theme)
        if idx < 0: idx = self.combo_theme.findText(current_theme)
        if idx < 0 and current_theme in THEME_FALLBACKS:
            idx = self.combo_theme.findData(THEME_FALLBACKS[current_theme])
        if idx >= 0: self.combo_theme.setCurrentIndex(idx)
        self.combo_theme.currentIndexChanged.connect(self.on_theme_changed)

        self.combo_highlight = NoWheelComboBox()
        self.combo_highlight.setMinimumWidth(scale(165))
        for hl_key in HIGHLIGHT_COLORS.keys():
            self.combo_highlight.addItem(tr_ui(f"highlight_colors.{hl_key}", hl_key), hl_key)
        current_hl = self.get_setting("highlight_color", "Gelb (Standard)")
        if isinstance(current_hl, str):
            current_hl = normalize_text_encoding(current_hl)
        idx_hl = self.combo_highlight.findData(current_hl)
        if idx_hl < 0: idx_hl = self.combo_highlight.findText(current_hl)
        if idx_hl < 0 and current_hl in HIGHLIGHT_COLOR_FALLBACKS:
            idx_hl = self.combo_highlight.findData(HIGHLIGHT_COLOR_FALLBACKS[current_hl])
        if idx_hl >= 0: self.combo_highlight.setCurrentIndex(idx_hl)
        self.combo_highlight.currentIndexChanged.connect(self.on_highlight_color_changed)

        # Left Preview Pane
        preview_banner = QFrame()
        preview_banner.setObjectName("OpticsPreviewPane")
        preview_banner.setStyleSheet(f"""
            QFrame#OpticsPreviewPane {{
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: {scale(10)}px;
            }}
        """)
        v_prev_pane = QVBoxLayout(preview_banner)
        v_prev_pane.setContentsMargins(scale(12), scale(10), scale(12), scale(10))
        v_prev_pane.setSpacing(scale(8))

        lbl_prev_title = QLabel(tr_ui("settings.live_board_preview_title", "♟️ Live Schachbrett-Vorschau"))
        lbl_prev_title.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 700; color: #0f172a; border: none; background: transparent;")
        lbl_prev_title.setToolTip(tr_ui("settings.live_board_preview_desc", "Änderungen am Brett-Design oder der Zug-Hervorhebung werden sofort in Echtzeit dargestellt."))
        v_prev_pane.addWidget(lbl_prev_title)

        self.board_preview_widget = LiveBoardPreviewWidget(
            self.combo_theme.currentData() or "Braun (Klassisch)",
            self.combo_highlight.currentData() or "Gelb (Standard)"
        )
        v_prev_pane.addWidget(self.board_preview_widget, 0, Qt.AlignmentFlag.AlignLeft)

        # Compact 3x2 Quick Theme Swatch Pills below preview
        grid_swatches = QGridLayout()
        grid_swatches.setContentsMargins(0, 0, 0, 0)
        grid_swatches.setHorizontalSpacing(scale(6))
        grid_swatches.setVerticalSpacing(scale(6))
        swatch_px = max(11, scale(11))
        for s_idx, (t_key, t_colors) in enumerate(list(THEMES.items())[:5]):
            swatch_label = tr_ui(f"themes.{t_key}", t_key).split(" ")[0]
            btn_sw = QPushButton(f" {swatch_label}")
            btn_sw.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_sw.setFixedHeight(scale(24))
            if isinstance(t_colors, (tuple, list)) and len(t_colors) >= 2:
                raw_light, raw_dark = t_colors[0], t_colors[1]
            elif isinstance(t_colors, dict):
                raw_light, raw_dark = t_colors.get("light", "#f0d9b5"), t_colors.get("dark", "#b58863")
            else:
                raw_light, raw_dark = "#f0d9b5", "#b58863"
            c_light = raw_light if isinstance(raw_light, QColor) else QColor(str(raw_light))
            c_dark = raw_dark if isinstance(raw_dark, QColor) else QColor(str(raw_dark))

            sw_pix = QPixmap(swatch_px * 2, swatch_px * 2)
            sw_pix.fill(Qt.GlobalColor.transparent)
            sw_pix.setDevicePixelRatio(2)
            painter = QPainter(sw_pix)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            clip_path = QPainterPath()
            clip_path.addRoundedRect(QRectF(0.5, 0.5, swatch_px - 1, swatch_px - 1), 3.0, 3.0)
            painter.setClipPath(clip_path)
            painter.fillRect(QRectF(0, 0, swatch_px / 2.0, swatch_px), c_light)
            painter.fillRect(QRectF(swatch_px / 2.0, 0, swatch_px / 2.0, swatch_px), c_dark)
            painter.setClipping(False)
            painter.setPen(QColor(15, 23, 42, 46))
            painter.drawRoundedRect(QRectF(0.5, 0.5, swatch_px - 1, swatch_px - 1), 3.0, 3.0)
            painter.end()

            btn_sw.setIcon(QIcon(sw_pix))
            btn_sw.setIconSize(QSize(swatch_px, swatch_px))
            btn_sw.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            btn_sw.setStyleSheet(f"""
                QPushButton {{
                    background-color: #ffffff;
                    color: #334155;
                    border: 1px solid #cbd5e1;
                    border-radius: {scale(6)}px;
                    padding: {scale(2)}px {scale(8)}px;
                    font-size: {scale(11)}px;
                    font-weight: 600;
                }}
                QPushButton:hover {{
                    border-color: #0f172a;
                    background-color: #f8fafc;
                }}
            """)
            btn_sw.clicked.connect(lambda _, tk=t_key: self.change_board_theme(tk))
            grid_swatches.addWidget(btn_sw, s_idx // 3, s_idx % 3)
        grid_swatches.setColumnStretch(3, 1)
        v_prev_pane.addLayout(grid_swatches)

        # Right Controls Pane
        w_design_controls = QWidget()
        v_design_controls = QVBoxLayout(w_design_controls)
        v_design_controls.setContentsMargins(0, 0, 0, 0)
        v_design_controls.setSpacing(0)

        v_design_controls.addWidget(self._make_compact_row(
            tr_ui("settings.board_design", "Schachbrett-Design:"),
            tr_ui("settings.board_design_sub", "Farbschema der hellen und dunklen Felder auf dem Trainings- und Analysebrett."),
            self.combo_theme,
        ))
        v_design_controls.addWidget(self._make_compact_row(
            tr_ui("settings.highlight_color", "Farbe Zug-Hervorhebung:"),
            tr_ui("settings.highlight_color_sub", "Markierungsfarbe für den zuletzt gespielten Zug und ausgewählte Felder."),
            self.combo_highlight,
        ))

        self.chk_legal_moves = QCheckBox(tr_ui("settings.show_legal_moves_chk", "Aktiviert"))
        curr_legal = self.get_setting("show_legal_moves", True)
        self.chk_legal_moves.setChecked(True if curr_legal is None else bool(curr_legal))
        self.chk_legal_moves.toggled.connect(self.on_legal_moves_toggled)
        v_design_controls.addWidget(self._make_compact_row(
            tr_ui("settings.show_legal_moves", "Legale Züge anzeigen:"),
            tr_ui("settings.show_legal_moves_sub", "Zeigt dezente Punkte und Ringe für mögliche Zielfelder beim Auswählen oder Ziehen einer Figur."),
            self.chk_legal_moves,
        ))

        self.spin_anim = NoWheelSpinBox()
        self.spin_anim.setRange(50, 1000)
        self.spin_anim.setSingleStep(50)
        self.spin_anim.setSuffix(" ms")
        self.spin_anim.setMinimumWidth(scale(115))
        self.spin_anim.setValue(self.get_setting("anim_speed", 300))
        self.spin_anim.valueChanged.connect(lambda v: self.set_setting("anim_speed", v))
        v_design_controls.addWidget(self._make_compact_row(
            tr_ui("settings.anim_speed", "Animations-Tempo:"),
            tr_ui("settings.anim_speed_sub", "Dauer einer Figurenbewegung in Millisekunden (kleiner = schneller)."),
            self.spin_anim,
        ))

        self.combo_notation = NoWheelComboBox()
        self.combo_notation.setMinimumWidth(scale(165))
        self.combo_notation.addItem(tr_ui("settings.notation_standard", "Standard (English) – K, Q, R, B, N"), "en")
        self.combo_notation.addItem(tr_ui("settings.notation_german", "Deutsch – K, D, T, L, S"), "de")
        curr_not = self.get_setting("notation_language", "en")
        idx_not = self.combo_notation.findData(curr_not)
        if idx_not >= 0: self.combo_notation.setCurrentIndex(idx_not)
        self.combo_notation.currentIndexChanged.connect(self.on_notation_language_changed)
        v_design_controls.addWidget(self._make_compact_row(
            tr_ui("settings.notation_lang_label", "Notation-Sprache:"),
            tr_ui("settings.notation_lang_sub", "Darstellung der Figurenbuchstaben in Variantenbaum und PGN-Ansicht."),
            self.combo_notation,
        ))

        self.combo_ui_lang = NoWheelComboBox()
        self.combo_ui_lang.setMinimumWidth(scale(165))
        self.combo_ui_lang.addItem("Deutsch (DE)", "de")
        self.combo_ui_lang.addItem("English (EN)", "en")
        curr_ui_l = self.get_setting("ui_language", "de")
        idx_ui_l = self.combo_ui_lang.findData(curr_ui_l)
        if idx_ui_l >= 0: self.combo_ui_lang.setCurrentIndex(idx_ui_l)
        self.combo_ui_lang.currentIndexChanged.connect(self.on_ui_language_changed)

        w_lang = QWidget()
        v_lang = QVBoxLayout(w_lang)
        v_lang.setContentsMargins(0, 0, 0, 0)
        v_lang.setSpacing(scale(3))
        v_lang.addWidget(self.combo_ui_lang, 0, Qt.AlignmentFlag.AlignRight)
        self.lbl_lang_hint = QLabel(tr_ui("settings.ui_lang_hint", "⚠️ Änderung erfordert einen Neustart des Programms."))
        self.lbl_lang_hint.setWordWrap(True)
        self.lbl_lang_hint.setStyleSheet(f"color: #64748b; font-size: {scale(10)}px; border: none; background: transparent;")
        v_lang.addWidget(self.lbl_lang_hint, 0, Qt.AlignmentFlag.AlignRight)

        v_design_controls.addWidget(self._make_compact_row(
            tr_ui("settings.ui_lang_label", "Anwendungs-Sprache:"),
            tr_ui("settings.ui_lang_sub", "Sprache aller Menüs, Dialoge und Hinweise in Opening Fenix."),
            w_lang,
            is_last=True,
        ))

        v_design.addWidget(ResponsiveSplitCardBody(preview_banner, w_design_controls))
        layout.addWidget(g_design)

        # ➡️ Move-Hint Arrow (Learning & Solution) Card
        g_sol_arrow = QGroupBox(tr_widget("settings.solution_arrow_title", "➡️ Zug-Hinweis-Pfeil (Neue Züge lernen)"))
        v_sol = QVBoxLayout(g_sol_arrow)
        v_sol.setContentsMargins(scale(14), scale(14), scale(14), scale(12))
        v_sol.setSpacing(0)

        curr_sol_color = self.get_setting("solution_arrow_color", "#81CDFF") or "#81CDFF"
        curr_sol_opacity = self.get_setting("solution_arrow_opacity", 90)
        curr_sol_opacity = 90 if curr_sol_opacity is None else max(0, min(100, int(curr_sol_opacity)))
        curr_sol_outline = self.get_setting("solution_arrow_outline", True)
        curr_sol_outline = True if curr_sol_outline is None else bool(curr_sol_outline)
        curr_sol_thk = normalize_drawing_thickness_slider(self.get_setting("solution_arrow_thickness", 50))
        curr_sol_st = self.get_setting("solution_arrow_style", "lichess") or "lichess"
        self._solution_arrow_color = str(curr_sol_color)

        # Pre-load Creator drawing style so Move-Hint preview immediately reflects active Creator arrows
        curr_d_pal = self.get_setting("drawing_palette", "modern") or "modern"
        curr_d_custom = self.get_setting("drawing_custom_colors", None)
        self._drawing_custom_colors = dict(DRAWING_PALETTES["modern"])
        if isinstance(curr_d_custom, dict):
            for ck, cv in curr_d_custom.items():
                if ck in self._drawing_custom_colors and QColor(str(cv)).isValid():
                    self._drawing_custom_colors[ck] = QColor(str(cv)).name().upper()
        curr_d_thk = normalize_drawing_thickness_slider(self.get_setting("drawing_arrow_thickness", 7))
        curr_d_st = self.get_setting("drawing_arrow_style", "lichess") or "lichess"
        curr_d_aop = self.get_setting("drawing_arrow_opacity", 100)
        curr_d_aop = 100 if curr_d_aop is None else max(20, min(100, int(curr_d_aop)))

        sol_preview_banner = QFrame()
        sol_preview_banner.setObjectName("SolutionArrowPreviewBanner")
        sol_preview_banner.setStyleSheet(f"""
            QFrame#SolutionArrowPreviewBanner {{
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: {scale(10)}px;
            }}
        """)
        v_sol_pane = QVBoxLayout(sol_preview_banner)
        v_sol_pane.setContentsMargins(scale(12), scale(10), scale(12), scale(10))
        v_sol_pane.setSpacing(scale(8))

        h_sol_header = QHBoxLayout()
        h_sol_header.setContentsMargins(0, 0, 0, 0)
        h_sol_header.setSpacing(scale(8))
        lbl_sol_prev_title = QLabel(tr_ui("settings.solution_arrow_preview_title", "Live Pfeil-Vorschau"))
        lbl_sol_prev_title.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 700; color: #0f172a; border: none; background: transparent;")
        h_sol_header.addWidget(lbl_sol_prev_title)
        h_sol_header.addStretch()

        self.btn_sol_arrow_reset = QPushButton(tr_ui("settings.solution_arrow_reset_btn", "Standard wiederherstellen"))
        self.btn_sol_arrow_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sol_arrow_reset.setFixedHeight(scale(24))
        self.btn_sol_arrow_reset.setToolTip(tr_ui("settings.solution_arrow_reset_tooltip", "Setzt Farbe (Himmelblau), Pfeil-Stärke (100%), Deckkraft (90%) und weiße Umrandung auf Standard zurück."))
        self.btn_sol_arrow_reset.setStyleSheet(f"""
            QPushButton {{
                background-color: #ffffff;
                color: #334155;
                border: 1px solid #cbd5e1;
                border-radius: {scale(6)}px;
                padding: {scale(1)}px {scale(8)}px;
                font-size: {scale(10)}px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: #f1f5f9;
                border-color: #64748b;
            }}
        """)
        self.btn_sol_arrow_reset.clicked.connect(self.on_solution_arrow_reset)
        h_sol_header.addWidget(self.btn_sol_arrow_reset)
        v_sol_pane.addLayout(h_sol_header)

        self.solution_arrow_preview_widget = SolutionArrowPreviewWidget(
            theme_key=self.combo_theme.currentData() or "Braun (Klassisch)",
            arrow_color=self._solution_arrow_color,
            arrow_opacity=curr_sol_opacity,
            arrow_outline=curr_sol_outline,
            arrow_thickness=curr_sol_thk,
            arrow_style=curr_sol_st,
            creator_palette=curr_d_pal,
            creator_custom_colors=self._drawing_custom_colors,
            creator_arrow_opacity=curr_d_aop,
            creator_arrow_thickness=curr_d_thk,
            creator_arrow_style=curr_d_st,
        )
        v_sol_pane.addWidget(self.solution_arrow_preview_widget, 0, Qt.AlignmentFlag.AlignLeft)

        # Compact 2-item vertical legend below preview
        v_sol_legend = QVBoxLayout()
        v_sol_legend.setContentsMargins(0, 0, 0, 0)
        v_sol_legend.setSpacing(scale(4))

        self._lbl_legend_hint_dot = QLabel()
        self._lbl_legend_hint_dot.setFixedSize(scale(11), scale(11))
        lbl_legend_hint = QLabel(tr_ui("settings.solution_arrow_legend_hint", "Oben: Dein Zug-Hinweis-Pfeil"))
        lbl_legend_hint.setStyleSheet(f"font-size: {scale(11)}px; font-weight: 600; color: #0f172a; border: none; background: transparent;")
        h_leg_1 = QHBoxLayout()
        h_leg_1.setContentsMargins(0, 0, 0, 0)
        h_leg_1.setSpacing(scale(6))
        h_leg_1.addWidget(self._lbl_legend_hint_dot)
        h_leg_1.addWidget(lbl_legend_hint)
        h_leg_1.addStretch()
        v_sol_legend.addLayout(h_leg_1)

        self._lbl_legend_creator_dot = QLabel()
        self._lbl_legend_creator_dot.setFixedSize(scale(11), scale(11))
        creator_green_hex = (
            self._drawing_custom_colors.get("green", "#22C55E")
            if curr_d_pal == "custom"
            else DRAWING_PALETTES.get(curr_d_pal, DRAWING_PALETTES["modern"]).get("green", "#22C55E")
        )
        self._lbl_legend_creator_dot.setStyleSheet(f"background-color: {creator_green_hex}; border: 1px solid rgba(15, 23, 42, 0.2); border-radius: {scale(3)}px;")
        lbl_legend_creator = QLabel(tr_ui("settings.solution_arrow_legend_creator", "Unten: Kommentar-Pfeil (Creator)"))
        lbl_legend_creator.setStyleSheet(f"font-size: {scale(11)}px; font-weight: 500; color: #475569; border: none; background: transparent;")
        h_leg_2 = QHBoxLayout()
        h_leg_2.setContentsMargins(0, 0, 0, 0)
        h_leg_2.setSpacing(scale(6))
        h_leg_2.addWidget(self._lbl_legend_creator_dot)
        h_leg_2.addWidget(lbl_legend_creator)
        h_leg_2.addStretch()
        v_sol_legend.addLayout(h_leg_2)
        v_sol_pane.addLayout(v_sol_legend)

        # Right Controls Pane
        w_sol_controls = QWidget()
        v_sol_controls = QVBoxLayout(w_sol_controls)
        v_sol_controls.setContentsMargins(0, 0, 0, 0)
        v_sol_controls.setSpacing(0)

        self.btn_sol_arrow_color = QPushButton()
        self.btn_sol_arrow_color.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sol_arrow_color.setFixedHeight(scale(30))
        self.btn_sol_arrow_color.setMinimumWidth(scale(165))
        self.btn_sol_arrow_color.clicked.connect(self.on_solution_arrow_color_clicked)
        self._update_solution_arrow_color_button()

        v_sol_controls.addWidget(self._make_compact_row(
            tr_ui("settings.solution_arrow_color", "Pfeilfarbe:"),
            tr_ui("settings.solution_arrow_color_sub", "Beliebige Farbe für den Zug-Hinweis-Pfeil beim Lernen neuer Züge und bei Lösungen."),
            self.btn_sol_arrow_color,
        ))

        self.combo_sol_arrow_style = self._create_arrow_style_combo(curr_sol_st)
        self.combo_sol_arrow_style.setMinimumWidth(scale(165))
        self.combo_sol_arrow_style.currentIndexChanged.connect(self.on_solution_arrow_style_changed)
        v_sol_controls.addWidget(self._make_compact_row(
            tr_ui("settings.arrow_style", "Pfeil-Stil:"),
            tr_ui("settings.solution_arrow_style_sub", "Form des Zug-Hinweis-Pfeils (Standard = Lichess-Stil)."),
            self.combo_sol_arrow_style,
        ))

        self.slider_sol_arrow_thickness = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_sol_arrow_thickness.setRange(0, 100)
        self.slider_sol_arrow_thickness.setSingleStep(5)
        self.slider_sol_arrow_thickness.setPageStep(10)
        self.slider_sol_arrow_thickness.setFixedWidth(scale(150))
        self.slider_sol_arrow_thickness.setValue(curr_sol_thk)
        self.slider_sol_arrow_thickness.valueChanged.connect(self.on_solution_arrow_thickness_changed)

        self.lbl_sol_arrow_thickness = QLabel(f"{round(drawing_thickness_to_scale(curr_sol_thk) * 100)}%")
        self.lbl_sol_arrow_thickness.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_sol_arrow_thickness.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        self.lbl_sol_arrow_thickness.setFixedWidth(scale(50))

        w_sol_thk = QWidget()
        h_sol_thk = QHBoxLayout(w_sol_thk)
        h_sol_thk.setContentsMargins(0, 0, 0, 0)
        h_sol_thk.setSpacing(scale(8))
        h_sol_thk.addWidget(self.slider_sol_arrow_thickness)
        h_sol_thk.addWidget(self.lbl_sol_arrow_thickness)

        v_sol_controls.addWidget(self._make_compact_row(
            tr_ui("settings.solution_arrow_thickness", "Pfeil-Stärke:"),
            tr_ui("settings.solution_arrow_thickness_sub", "Stufenlose Breite für den Zug-Hinweis-Pfeil (feine Steuerung um 100 %, stärkere Anpassung an den Rändern)."),
            w_sol_thk,
        ))

        self.slider_sol_arrow_opacity = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_sol_arrow_opacity.setRange(0, 100)
        self.slider_sol_arrow_opacity.setSingleStep(5)
        self.slider_sol_arrow_opacity.setPageStep(10)
        self.slider_sol_arrow_opacity.setFixedWidth(scale(150))
        self.slider_sol_arrow_opacity.setValue(curr_sol_opacity)
        self.slider_sol_arrow_opacity.valueChanged.connect(self.on_solution_arrow_opacity_changed)

        self.lbl_sol_arrow_opacity = QLabel(f"{curr_sol_opacity}%")
        self.lbl_sol_arrow_opacity.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_sol_arrow_opacity.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        self.lbl_sol_arrow_opacity.setFixedWidth(scale(50))

        w_sol_op = QWidget()
        h_sol_op = QHBoxLayout(w_sol_op)
        h_sol_op.setContentsMargins(0, 0, 0, 0)
        h_sol_op.setSpacing(scale(8))
        h_sol_op.addWidget(self.slider_sol_arrow_opacity)
        h_sol_op.addWidget(self.lbl_sol_arrow_opacity)

        v_sol_controls.addWidget(self._make_compact_row(
            tr_ui("settings.solution_arrow_opacity", "Deckkraft (Transparenz):"),
            tr_ui("settings.solution_arrow_opacity_sub", "Steuert wie kräftig oder dezent der Pfeil ist (0% = unsichtbar, nur Schattenfigur)."),
            w_sol_op,
        ))

        self.chk_sol_arrow_outline = QCheckBox(tr_ui("settings.solution_arrow_outline_chk", "Aktiviert"))
        self.chk_sol_arrow_outline.setChecked(curr_sol_outline)
        self.chk_sol_arrow_outline.toggled.connect(self.on_solution_arrow_outline_toggled)
        v_sol_controls.addWidget(self._make_compact_row(
            tr_ui("settings.solution_arrow_outline", "Weiße Umrandung:"),
            tr_ui("settings.solution_arrow_outline_sub", "Zeichnet eine helle Kontur um den Pfeil für maximalen Kontrast auf jedem Brett-Design."),
            self.chk_sol_arrow_outline,
            is_last=True,
        ))

        v_sol.addWidget(ResponsiveSplitCardBody(sol_preview_banner, w_sol_controls))
        layout.addWidget(g_sol_arrow)

        # 🎨 Comment Arrows & Square Highlights (Creator Drawings) Card
        g_drawings = QGroupBox(tr_widget("settings.drawings_title", "🎨 Kommentar-Pfeile & Feld-Markierungen"))
        v_draw = QVBoxLayout(g_drawings)
        v_draw.setContentsMargins(scale(14), scale(14), scale(14), scale(12))
        v_draw.setSpacing(0)

        curr_d_hl = self.get_setting("drawing_highlight_style", "frame") or "frame"
        curr_d_ff = self.get_setting("drawing_frame_fill_enabled", False)
        curr_d_ff = False if curr_d_ff is None else bool(curr_d_ff)
        curr_d_ffo = self.get_setting("drawing_frame_fill_opacity", 15)
        curr_d_ffo = 15 if curr_d_ffo is None else max(0, min(100, int(curr_d_ffo)))
        curr_d_hop = self.get_setting("drawing_highlight_opacity", 100)
        curr_d_hop = 100 if curr_d_hop is None else max(20, min(100, int(curr_d_hop)))
        curr_d_learn = self.get_setting("show_drawings_learn_new", True)
        curr_d_learn = True if curr_d_learn is None else bool(curr_d_learn)
        curr_d_end = self.get_setting("show_drawings_review_end", True)
        curr_d_end = True if curr_d_end is None else bool(curr_d_end)

        draw_preview_banner = QFrame()
        draw_preview_banner.setObjectName("CreatorDrawingsPreviewBanner")
        draw_preview_banner.setStyleSheet(f"""
            QFrame#CreatorDrawingsPreviewBanner {{
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: {scale(10)}px;
            }}
        """)
        v_draw_pane = QVBoxLayout(draw_preview_banner)
        v_draw_pane.setContentsMargins(scale(12), scale(10), scale(12), scale(10))
        v_draw_pane.setSpacing(scale(8))

        h_draw_header = QHBoxLayout()
        h_draw_header.setContentsMargins(0, 0, 0, 0)
        h_draw_header.setSpacing(scale(8))
        lbl_draw_prev_title = QLabel(tr_ui("settings.drawings_preview_title", "Live Zeichnungs-Vorschau"))
        lbl_draw_prev_title.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 700; color: #0f172a; border: none; background: transparent;")
        h_draw_header.addWidget(lbl_draw_prev_title)
        h_draw_header.addStretch()

        self.btn_drawings_reset = QPushButton(tr_ui("settings.solution_arrow_reset_btn", "Standard wiederherstellen"))
        self.btn_drawings_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_drawings_reset.setFixedHeight(scale(24))
        self.btn_drawings_reset.setToolTip(tr_ui("settings.drawings_reset_tooltip", "Setzt alle Zeichnungs-Einstellungen auf den Opening-Fenix-Standard zurück."))
        self.btn_drawings_reset.setStyleSheet(f"""
            QPushButton {{
                background-color: #ffffff;
                color: #334155;
                border: 1px solid #cbd5e1;
                border-radius: {scale(6)}px;
                padding: {scale(1)}px {scale(8)}px;
                font-size: {scale(10)}px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: #f1f5f9;
                border-color: #64748b;
            }}
        """)
        self.btn_drawings_reset.clicked.connect(self.on_drawing_style_reset)
        h_draw_header.addWidget(self.btn_drawings_reset)
        v_draw_pane.addLayout(h_draw_header)

        self.creator_drawings_preview_widget = CreatorDrawingsPreviewWidget(
            theme_key=self.combo_theme.currentData() or "Braun (Klassisch)",
            palette=curr_d_pal,
            custom_colors=self._drawing_custom_colors,
            highlight_style=curr_d_hl,
            frame_fill_enabled=curr_d_ff,
            frame_fill_opacity=curr_d_ffo,
            arrow_opacity=curr_d_aop,
            highlight_opacity=curr_d_hop,
            arrow_thickness=curr_d_thk,
            arrow_style=curr_d_st,
        )
        v_draw_pane.addWidget(self.creator_drawings_preview_widget, 0, Qt.AlignmentFlag.AlignLeft)

        lbl_draw_how = QLabel(tr_ui(
            "settings.drawings_controls_hint",
            "Rechtsklick = Feld markieren  ·  Rechtsklick + Ziehen = Pfeil zeichnen"
        ))
        lbl_draw_how.setWordWrap(True)
        lbl_draw_how.setStyleSheet(f"font-size: {scale(11)}px; font-weight: 600; color: #334155; border: none; background: transparent;")
        v_draw_pane.addWidget(lbl_draw_how)

        # Dynamic keybinding color legend below preview
        self._drawing_shortcut_grid = QGridLayout()
        self._drawing_shortcut_grid.setContentsMargins(0, 0, 0, 0)
        self._drawing_shortcut_grid.setHorizontalSpacing(scale(10))
        self._drawing_shortcut_grid.setVerticalSpacing(scale(4))
        self._drawing_shortcut_dots = {}
        self._drawing_shortcut_labels = {}
        for idx_c, col_key in enumerate(["green", "red", "yellow", "blue", "orange"]):
            w_pill = QWidget()
            w_pill.setStyleSheet("background: transparent; border: none;")
            h_pill = QHBoxLayout(w_pill)
            h_pill.setContentsMargins(0, 0, 0, 0)
            h_pill.setSpacing(scale(5))
            dot = QLabel()
            dot.setFixedSize(scale(10), scale(10))
            lbl = QLabel()
            lbl.setStyleSheet(f"font-size: {scale(11)}px; font-weight: 500; color: #475569; border: none; background: transparent;")
            h_pill.addWidget(dot)
            h_pill.addWidget(lbl)
            h_pill.addStretch()
            self._drawing_shortcut_dots[col_key] = dot
            self._drawing_shortcut_labels[col_key] = lbl
            self._drawing_shortcut_grid.addWidget(w_pill, idx_c // 2, idx_c % 2)
        v_draw_pane.addLayout(self._drawing_shortcut_grid)

        # Right Controls Pane
        w_draw_controls = QWidget()
        v_draw_controls = QVBoxLayout(w_draw_controls)
        v_draw_controls.setContentsMargins(0, 0, 0, 0)
        v_draw_controls.setSpacing(0)

        self.combo_drawing_palette = NoWheelComboBox()
        self.combo_drawing_palette.setMinimumWidth(scale(185))
        self.combo_drawing_palette.addItem(tr_ui("settings.drawing_palette_modern", "Opening Fenix (Modern)"), "modern")
        self.combo_drawing_palette.addItem(tr_ui("settings.drawing_palette_lichess", "Lichess Klassisch"), "lichess")
        self.combo_drawing_palette.addItem(tr_ui("settings.drawing_palette_chessbase", "ChessBase Klassisch"), "chessbase")
        self.combo_drawing_palette.addItem(tr_ui("settings.drawing_palette_colorblind", "Farbenblind-freundlich"), "colorblind")
        self.combo_drawing_palette.addItem(tr_ui("settings.drawing_palette_custom", "Benutzerdefiniert…"), "custom")
        idx_dp = self.combo_drawing_palette.findData(curr_d_pal)
        if idx_dp >= 0:
            self.combo_drawing_palette.setCurrentIndex(idx_dp)
        self.combo_drawing_palette.currentIndexChanged.connect(self.on_drawing_style_changed)
        v_draw_controls.addWidget(self._make_compact_row(
            tr_ui("settings.drawing_palette", "Farbpalette:"),
            tr_ui("settings.drawing_palette_sub", "Behält die PGN-Standardfarben (Grün, Rot, Gelb, Blau, Orange) bei und passt den Farbstil an."),
            self.combo_drawing_palette,
        ))

        # Collapsible Custom Colors sub-panel (visible when "custom" palette is selected)
        self.w_custom_drawing_colors = QFrame()
        self.w_custom_drawing_colors.setObjectName("CustomDrawingColorsPanel")
        self.w_custom_drawing_colors.setStyleSheet(f"""
            QFrame#CustomDrawingColorsPanel {{
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: {scale(8)}px;
                margin: {scale(4)}px 0 {scale(6)}px 0;
            }}
        """)
        v_cust = QVBoxLayout(self.w_custom_drawing_colors)
        v_cust.setContentsMargins(scale(10), scale(8), scale(10), scale(8))
        v_cust.setSpacing(scale(6))

        lbl_pgn_info = QLabel(tr_ui(
            "settings.drawing_custom_pgn_info",
            "ℹ️ Schach-Standard (PGN [%cal] / [%csl]): Schachprogramme (ChessBase, Lichess, Chess.com) speichern "
            "Zeichnungen in festen Bedeutungs-Slots (Grün = Hauptidee, Rot = Drohung/Fehler, Gelb = Alternative, "
            "Blau = Nebenplan, Orange = Extra). Deine benutzerdefinierten Farben ändern nur die Darstellung bei dir — "
            "exportierte PGNs bleiben 100 % standardkompatibel."
        ))
        lbl_pgn_info.setWordWrap(True)
        lbl_pgn_info.setStyleSheet(f"font-size: {scale(10)}px; color: #475569; border: none; background: transparent;")
        v_cust.addWidget(lbl_pgn_info)

        h_cust_btns = QHBoxLayout()
        h_cust_btns.setContentsMargins(0, 0, 0, 0)
        h_cust_btns.setSpacing(scale(6))
        self._custom_drawing_color_buttons = {}
        slot_labels = {
            "green": tr_ui("settings.drawing_slot_green", "Grün"),
            "red": tr_ui("settings.drawing_slot_red", "Rot"),
            "yellow": tr_ui("settings.drawing_slot_yellow", "Gelb"),
            "blue": tr_ui("settings.drawing_slot_blue", "Blau"),
            "orange": tr_ui("settings.drawing_slot_orange", "Orange"),
        }
        for col_key, slot_name in slot_labels.items():
            btn = QPushButton()
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(scale(26))
            btn.clicked.connect(lambda _=False, ck=col_key: self.on_custom_drawing_color_clicked(ck))
            self._custom_drawing_color_buttons[col_key] = (btn, slot_name)
            h_cust_btns.addWidget(btn)
        h_cust_btns.addStretch()
        v_cust.addLayout(h_cust_btns)
        self._refresh_custom_drawing_color_buttons()
        self.w_custom_drawing_colors.setVisible(curr_d_pal == "custom")
        v_draw_controls.addWidget(self.w_custom_drawing_colors)

        # 2. Square highlight style
        self.combo_drawing_hl_style = NoWheelComboBox()
        self.combo_drawing_hl_style.setMinimumWidth(scale(185))
        self.combo_drawing_hl_style.addItem(tr_ui("settings.drawing_hl_circle", "Ring / Kreis (Standard)"), "circle")
        self.combo_drawing_hl_style.addItem(tr_ui("settings.drawing_hl_fill", "Gefülltes Feld (Chess.com / ChessBase)"), "fill")
        self.combo_drawing_hl_style.addItem(tr_ui("settings.drawing_hl_frame", "Abgerundeter Rahmen"), "frame")
        idx_dh = self.combo_drawing_hl_style.findData(curr_d_hl)
        if idx_dh >= 0:
            self.combo_drawing_hl_style.setCurrentIndex(idx_dh)
        self.combo_drawing_hl_style.currentIndexChanged.connect(self.on_drawing_style_changed)
        v_draw_controls.addWidget(self._make_compact_row(
            tr_ui("settings.drawing_hl_style", "Feld-Markierungsstil:"),
            tr_ui("settings.drawing_hl_style_sub", "Darstellung von markierten Feldern ([%csl]) im Creator und im Trainer."),
            self.combo_drawing_hl_style,
        ))

        # 2b. Conditional Rounded Frame inner-fill toggle + opacity slider (visible when "frame" is selected)
        self.chk_drawing_frame_fill = QCheckBox(tr_ui("settings.drawing_frame_fill_chk", "Füllung"))
        self.chk_drawing_frame_fill.setChecked(curr_d_ff)
        self.chk_drawing_frame_fill.toggled.connect(self.on_drawing_frame_fill_toggled)

        self.slider_drawing_frame_fill_op = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_drawing_frame_fill_op.setRange(0, 100)
        self.slider_drawing_frame_fill_op.setSingleStep(5)
        self.slider_drawing_frame_fill_op.setPageStep(10)
        self.slider_drawing_frame_fill_op.setFixedWidth(scale(120))
        self.slider_drawing_frame_fill_op.setValue(curr_d_ffo)
        self.slider_drawing_frame_fill_op.setEnabled(curr_d_ff)
        self.slider_drawing_frame_fill_op.valueChanged.connect(self.on_drawing_frame_fill_opacity_changed)

        self.lbl_drawing_frame_fill_op = QLabel(f"{curr_d_ffo}%")
        self.lbl_drawing_frame_fill_op.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_drawing_frame_fill_op.setEnabled(curr_d_ff)
        self.lbl_drawing_frame_fill_op.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        self.lbl_drawing_frame_fill_op.setFixedWidth(scale(50))

        w_frame_fill = QWidget()
        h_frame_fill = QHBoxLayout(w_frame_fill)
        h_frame_fill.setContentsMargins(0, 0, 0, 0)
        h_frame_fill.setSpacing(scale(8))
        h_frame_fill.addWidget(self.chk_drawing_frame_fill)
        h_frame_fill.addWidget(self.slider_drawing_frame_fill_op)
        h_frame_fill.addWidget(self.lbl_drawing_frame_fill_op)

        self.row_drawing_frame_fill = self._make_compact_row(
            tr_ui("settings.drawing_frame_fill", "Innenfüllung im Rahmen:"),
            tr_ui("settings.drawing_frame_fill_sub", "Legt fest, ob das Feld innerhalb des abgerundeten Rahmens farbig getönt wird und wie stark."),
            w_frame_fill,
        )
        self.row_drawing_frame_fill.setVisible(curr_d_hl == "frame")
        v_draw_controls.addWidget(self.row_drawing_frame_fill)

        # 3. Arrow shape style dropdown
        self.combo_drawing_arrow_style = self._create_arrow_style_combo(curr_d_st)
        self.combo_drawing_arrow_style.setMinimumWidth(scale(185))
        self.combo_drawing_arrow_style.currentIndexChanged.connect(self.on_drawing_style_changed)
        v_draw_controls.addWidget(self._make_compact_row(
            tr_ui("settings.arrow_style", "Pfeil-Stil:"),
            tr_ui("settings.drawing_arrow_style_sub", "Form der Kommentar-Pfeile auf dem Brett (Standard = Lichess-Stil)."),
            self.combo_drawing_arrow_style,
        ))

        # 4. Arrow thickness
        self.slider_drawing_thickness = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_drawing_thickness.setRange(0, 100)
        self.slider_drawing_thickness.setSingleStep(5)
        self.slider_drawing_thickness.setPageStep(10)
        self.slider_drawing_thickness.setFixedWidth(scale(150))
        self.slider_drawing_thickness.setValue(curr_d_thk)
        self.slider_drawing_thickness.valueChanged.connect(self.on_drawing_thickness_changed)

        self.lbl_drawing_thickness = QLabel(f"{round(drawing_thickness_to_scale(curr_d_thk) * 100)}%")
        self.lbl_drawing_thickness.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_drawing_thickness.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        self.lbl_drawing_thickness.setFixedWidth(scale(50))

        w_d_thk = QWidget()
        h_d_thk = QHBoxLayout(w_d_thk)
        h_d_thk.setContentsMargins(0, 0, 0, 0)
        h_d_thk.setSpacing(scale(8))
        h_d_thk.addWidget(self.slider_drawing_thickness)
        h_d_thk.addWidget(self.lbl_drawing_thickness)

        v_draw_controls.addWidget(self._make_compact_row(
            tr_ui("settings.drawing_thickness", "Pfeil-Stärke:"),
            tr_ui("settings.drawing_thickness_sub", "Stufenlose Breite für Kommentar-Pfeile (feine Steuerung um 100 %, stärkere Anpassung an den Rändern)."),
            w_d_thk,
        ))

        # 5. Arrow opacity
        self.slider_drawing_arrow_op = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_drawing_arrow_op.setRange(20, 100)
        self.slider_drawing_arrow_op.setSingleStep(5)
        self.slider_drawing_arrow_op.setPageStep(10)
        self.slider_drawing_arrow_op.setFixedWidth(scale(150))
        self.slider_drawing_arrow_op.setValue(curr_d_aop)
        self.slider_drawing_arrow_op.valueChanged.connect(self.on_drawing_arrow_opacity_changed)

        self.lbl_drawing_arrow_op = QLabel(f"{curr_d_aop}%")
        self.lbl_drawing_arrow_op.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_drawing_arrow_op.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        self.lbl_drawing_arrow_op.setFixedWidth(scale(50))

        w_d_aop = QWidget()
        h_d_aop = QHBoxLayout(w_d_aop)
        h_d_aop.setContentsMargins(0, 0, 0, 0)
        h_d_aop.setSpacing(scale(8))
        h_d_aop.addWidget(self.slider_drawing_arrow_op)
        h_d_aop.addWidget(self.lbl_drawing_arrow_op)

        v_draw_controls.addWidget(self._make_compact_row(
            tr_ui("settings.drawing_arrow_opacity", "Deckkraft Pfeile:"),
            tr_ui("settings.drawing_arrow_opacity_sub", "Transparenz für Kommentar-Pfeile ([%cal]) unabhängig von Feld-Markierungen."),
            w_d_aop,
        ))

        # 6. Square highlight opacity
        self.slider_drawing_hl_op = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_drawing_hl_op.setRange(20, 100)
        self.slider_drawing_hl_op.setSingleStep(5)
        self.slider_drawing_hl_op.setPageStep(10)
        self.slider_drawing_hl_op.setFixedWidth(scale(150))
        self.slider_drawing_hl_op.setValue(curr_d_hop)
        self.slider_drawing_hl_op.valueChanged.connect(self.on_drawing_hl_opacity_changed)

        self.lbl_drawing_hl_op = QLabel(f"{curr_d_hop}%")
        self.lbl_drawing_hl_op.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_drawing_hl_op.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        self.lbl_drawing_hl_op.setFixedWidth(scale(50))

        w_d_hop = QWidget()
        h_d_hop = QHBoxLayout(w_d_hop)
        h_d_hop.setContentsMargins(0, 0, 0, 0)
        h_d_hop.setSpacing(scale(8))
        h_d_hop.addWidget(self.slider_drawing_hl_op)
        h_d_hop.addWidget(self.lbl_drawing_hl_op)

        v_draw_controls.addWidget(self._make_compact_row(
            tr_ui("settings.drawing_hl_opacity", "Deckkraft Feld-Markierungen:"),
            tr_ui("settings.drawing_hl_opacity_sub", "Separate Transparenz für Kreise, Rahmen oder gefüllte Felder ([%csl])."),
            w_d_hop,
        ))

        # 7. Trainer visibility checkboxes (tight vertical stack so labels never clip on HiDPI)
        self.chk_drawings_learn_new = QCheckBox(tr_ui("settings.drawings_show_learn_new", "Beim Lernen neuer Züge"))
        self.chk_drawings_learn_new.setChecked(curr_d_learn)
        self.chk_drawings_learn_new.toggled.connect(self.on_drawing_visibility_changed)

        self.chk_drawings_review_end = QCheckBox(tr_ui("settings.drawings_show_review_end", "Am Variantenende (Gelernte Züge)"))
        self.chk_drawings_review_end.setChecked(curr_d_end)
        self.chk_drawings_review_end.toggled.connect(self.on_drawing_visibility_changed)

        w_d_vis = QWidget()
        v_d_vis = QVBoxLayout(w_d_vis)
        v_d_vis.setContentsMargins(0, 0, 0, 0)
        v_d_vis.setSpacing(scale(4))
        v_d_vis.addWidget(self.chk_drawings_learn_new)
        v_d_vis.addWidget(self.chk_drawings_review_end)

        v_draw_controls.addWidget(self._make_compact_row(
            tr_ui("settings.drawings_trainer_visibility", "Im Trainer anzeigen:"),
            tr_ui("settings.drawings_trainer_visibility_sub", "Steuert, wann im Creator eingegebene Pfeile und Feld-Markierungen beim Training eingeblendet werden."),
            w_d_vis,
            is_last=True,
        ))

        self._refresh_drawing_shortcut_legend()
        v_draw.addWidget(ResponsiveSplitCardBody(draw_preview_banner, w_draw_controls))
        layout.addWidget(g_drawings)

        # 🔊 Sound & Volume Card
        g_audio = QGroupBox(tr_widget("settings.audio_title", "🔊 Klang & Lautstärke"))
        v_audio = QVBoxLayout(g_audio)
        v_audio.setSpacing(0)

        self.volume_slider = NoWheelSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setFixedWidth(scale(200))
        self.volume_slider.setValue(int(self.get_setting("master_volume", 100)))
        self.volume_slider.valueChanged.connect(self.on_volume_changed)
        self.volume_slider.sliderReleased.connect(self.on_volume_slider_released)

        self.lbl_volume = QLabel(f"{self.volume_slider.value()}%")
        self.lbl_volume.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_volume.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(8)}px;
            font-weight: 700;
            min-width: {scale(44)}px;
        """)
        w_vol = QWidget()
        h_vol = QHBoxLayout(w_vol)
        h_vol.setContentsMargins(0, 0, 0, 0)
        h_vol.setSpacing(scale(10))
        h_vol.addWidget(self.volume_slider)
        h_vol.addWidget(self.lbl_volume)

        v_audio.addWidget(self._make_hairline_row(
            tr_ui("settings.volume", "Gesamtlautstärke:"),
            tr_ui("settings.volume_sub", "Lautstärke für Zuggeräusche, Schlag-Effekte und Trainings-Feedback."),
            w_vol,
            is_last=True
        ))
        layout.addWidget(g_audio)

        # 🧱 Creator Workspace Tab Visibility Card
        g_tabs = QGroupBox(tr_widget("repo_settings.tab_config_title", "🧱 Creator Tab-Konfiguration"))
        v_tabs = QVBoxLayout(g_tabs)
        v_tabs.setSpacing(scale(8))
        lbl_tab_info = QLabel(tr_ui("repo_settings.tab_info", "Wähle aus, welche Tabs in der Creator-Ansicht (unten rechts) angezeigt werden sollen:"))
        lbl_tab_info.setWordWrap(True)
        lbl_tab_info.setStyleSheet(f"color: #64748b; font-size: {scale(12)}px; margin-bottom: {scale(4)}px;")
        v_tabs.addWidget(lbl_tab_info)

        active_tabs = self.get_config().get("creator_active_tabs", ["DETAILS", "ANALYSIS"])
        self.chk_details = QCheckBox(tr_widget("repo_settings.tab_details", "📋 Details (Position-Infos)"))
        self.chk_analysis = QCheckBox(tr_widget("repo_settings.tab_analysis", "🧠 Analyse (Engine & Lichess)"))
        self.chk_transpositions = QCheckBox(tr_widget("repo_settings.tab_transpositions", "🔄 Transpositionen"))
        self.chk_holes = QCheckBox(tr_widget("repo_settings.tab_search_mode", "🕳️ Suchmodus (Lücken)"))
        self.chk_kontrolle = QCheckBox(tr_widget("repo_settings.tab_control", "✅ Kontrolle (Varianten-Filter)"))

        grid_tabs = QGridLayout()
        grid_tabs.setSpacing(scale(10))
        tab_items = [
            (self.chk_details, "DETAILS"),
            (self.chk_analysis, "ANALYSIS"),
            (self.chk_transpositions, "TRANSPOSITIONS"),
            (self.chk_holes, "HOLES"),
            (self.chk_kontrolle, "KONTROLLE")
        ]
        for idx_t, (chk, key) in enumerate(tab_items):
            chk.setChecked(key in active_tabs)
            chk.toggled.connect(self.save_creator_tab_settings)
            grid_tabs.addWidget(chk, idx_t // 2, idx_t % 2)
        v_tabs.addLayout(grid_tabs)
        layout.addWidget(g_tabs)

        # Editor & Rechtschreibung Group
        g_editor = QGroupBox(tr_widget("repo_settings.group_editor", "✍️ Kommentar-Editor & Rechtschreibung"))
        v_editor = QVBoxLayout(g_editor)
        v_editor.setContentsMargins(scale(16), scale(16), scale(16), scale(16))
        v_editor.setSpacing(scale(8))
        self.chk_spellcheck = QCheckBox(tr_widget("repo_settings.chk_spellcheck", "Automatische Rechtschreibprüfung in Kommentaren aktivieren"))
        from opening_fenix.core.spellcheck_service import get_spellcheck_service
        self.chk_spellcheck.setChecked(get_spellcheck_service().is_enabled())
        self.chk_spellcheck.toggled.connect(self.on_spellcheck_toggled)
        v_editor.addWidget(self.chk_spellcheck)
        layout.addWidget(g_editor)

        self.slider_vol = self.volume_slider
        self.combo_not = self.combo_notation
        layout.addStretch()

    def on_spellcheck_toggled(self, checked):
        from opening_fenix.core.spellcheck_service import get_spellcheck_service
        get_spellcheck_service().set_enabled(checked)
        if self.main_window and hasattr(self.main_window, '_refresh_spell_checkers'):
            self.main_window._refresh_spell_checkers()

    def on_theme_changed(self, *args):
        theme_name = self.combo_theme.currentData() or self.combo_theme.currentText()
        self.set_setting("theme", theme_name)
        if hasattr(self, 'board_preview_widget') and self.board_preview_widget:
            hl_name = self.combo_highlight.currentData() or self.combo_highlight.currentText()
            self.board_preview_widget.set_preview_state(theme_name, hl_name)
        if hasattr(self, 'solution_arrow_preview_widget') and self.solution_arrow_preview_widget:
            self.solution_arrow_preview_widget.set_preview_state(theme_key=theme_name)
        if hasattr(self, 'creator_drawings_preview_widget') and self.creator_drawings_preview_widget:
            self.creator_drawings_preview_widget.set_preview_state(theme_key=theme_name)
        if self.main_window and hasattr(self.main_window, 'apply_theme'):
            self.main_window.apply_theme()
        if self.main_window and hasattr(self.main_window, 'board_widget') and hasattr(self.main_window.board_widget, 'set_theme'):
            self.main_window.board_widget.set_theme(theme_name)

    def on_highlight_color_changed(self, *args):
        color_name = self.combo_highlight.currentData() or self.combo_highlight.currentText()
        self.set_setting("highlight_color", color_name)
        if hasattr(self, 'board_preview_widget') and self.board_preview_widget:
            theme_name = self.combo_theme.currentData() or self.combo_theme.currentText()
            self.board_preview_widget.set_preview_state(theme_name, color_name)
        if self.main_window and hasattr(self.main_window, 'apply_theme'):
            self.main_window.apply_theme()
        if self.main_window and hasattr(self.main_window, 'board_widget') and hasattr(self.main_window.board_widget, 'set_highlight_color'):
            self.main_window.board_widget.set_highlight_color(color_name)

    def on_legal_moves_toggled(self, checked: bool):
        self.set_setting("show_legal_moves", bool(checked))
        if self.main_window and hasattr(self.main_window, 'board_widget') and hasattr(self.main_window.board_widget, 'set_show_legal_moves'):
            self.main_window.board_widget.set_show_legal_moves(bool(checked))
        app = QApplication.instance()
        if app:
            for w in app.topLevelWidgets():
                try:
                    if not sip.isdeleted(w) and hasattr(w, 'board_widget') and hasattr(w.board_widget, 'set_show_legal_moves'):
                        w.board_widget.set_show_legal_moves(bool(checked))
                except Exception:
                    pass

    def _update_solution_arrow_color_button(self):
        if not hasattr(self, 'btn_sol_arrow_color') or not self.btn_sol_arrow_color:
            return
        col_hex = (getattr(self, '_solution_arrow_color', '#81CDFF') or '#81CDFF').upper()
        c = QColor(col_hex)
        if not c.isValid():
            c = QColor('#81CDFF')
            col_hex = '#81CDFF'
        sw_px = max(14, scale(14))
        pix = QPixmap(sw_px * 2, sw_px * 2)
        pix.fill(Qt.GlobalColor.transparent)
        pix.setDevicePixelRatio(2)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(c)
        p.setPen(QPen(QColor(15, 23, 42, 70), 1.0))
        p.drawRoundedRect(QRectF(0.5, 0.5, sw_px - 1, sw_px - 1), 3.5, 3.5)
        p.end()
        self.btn_sol_arrow_color.setIcon(QIcon(pix))
        self.btn_sol_arrow_color.setIconSize(QSize(sw_px, sw_px))
        if col_hex == "#81CDFF":
            label_text = tr_ui("settings.solution_arrow_color_sky_blue", "Himmelblau")
        else:
            label_text = col_hex
        self.btn_sol_arrow_color.setText(f"  {label_text}")
        self.btn_sol_arrow_color.setToolTip(col_hex)
        self.btn_sol_arrow_color.setStyleSheet(f"""
            QPushButton {{
                background-color: #ffffff;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: {scale(6)}px;
                padding: {scale(2)}px {scale(10)}px;
                font-size: {scale(12)}px;
                font-weight: 600;
                text-align: left;
            }}
            QPushButton:hover {{
                background-color: #f8fafc;
                border-color: #64748b;
            }}
        """)
        if hasattr(self, '_lbl_legend_hint_dot') and self._lbl_legend_hint_dot:
            self._lbl_legend_hint_dot.setStyleSheet(
                f"background-color: {col_hex}; border: 1px solid rgba(15, 23, 42, 0.25); border-radius: {scale(3)}px;"
            )

    def _create_arrow_style_combo(self, current_style: str = "lichess") -> NoWheelComboBox:
        """Creates a localized arrow-shape selector defaulting to Lichess style."""
        combo = NoWheelComboBox()
        combo.setMinimumWidth(scale(220))
        combo.addItem(tr_ui("settings.arrow_style_lichess", "Lichess (Standard)"), "lichess")
        combo.addItem(tr_ui("settings.arrow_style_chessbase", "ChessBase (Verjüngt)"), "chessbase")
        combo.addItem(tr_ui("settings.arrow_style_chevron", "Modern / Spitz (Chevron)"), "chevron")
        combo.addItem(tr_ui("settings.arrow_style_hollow", "Hohl / Kontur (Umriss)"), "hollow")
        idx = combo.findData(current_style)
        if idx >= 0:
            combo.setCurrentIndex(idx)
        return combo

    def _apply_solution_arrow_settings(self):
        col = getattr(self, '_solution_arrow_color', '#81CDFF') or '#81CDFF'
        opacity = self.slider_sol_arrow_opacity.value() if hasattr(self, 'slider_sol_arrow_opacity') else 90
        outline = self.chk_sol_arrow_outline.isChecked() if hasattr(self, 'chk_sol_arrow_outline') else True
        thickness = self.slider_sol_arrow_thickness.value() if hasattr(self, 'slider_sol_arrow_thickness') else 50
        style = self.combo_sol_arrow_style.currentData() if hasattr(self, 'combo_sol_arrow_style') else "lichess"

        if hasattr(self, 'solution_arrow_preview_widget') and self.solution_arrow_preview_widget:
            theme_name = self.combo_theme.currentData() if hasattr(self, 'combo_theme') else None
            self.solution_arrow_preview_widget.set_preview_state(
                theme_key=theme_name,
                arrow_color=col,
                arrow_opacity=opacity,
                arrow_outline=outline,
                arrow_thickness=thickness,
                arrow_style=style,
            )
        if self.main_window and hasattr(self.main_window, 'board_widget') and hasattr(self.main_window.board_widget, 'set_solution_arrow_style'):
            self.main_window.board_widget.set_solution_arrow_style(color=col, opacity=opacity, outline=outline, thickness=thickness, style=style)
        app = QApplication.instance()
        if app:
            for w in app.topLevelWidgets():
                try:
                    if not sip.isdeleted(w) and hasattr(w, 'board_widget') and hasattr(w.board_widget, 'set_solution_arrow_style'):
                        w.board_widget.set_solution_arrow_style(color=col, opacity=opacity, outline=outline, thickness=thickness, style=style)
                except Exception:
                    pass

    def on_solution_arrow_color_clicked(self):
        original_hex = getattr(self, '_solution_arrow_color', '#81CDFF') or '#81CDFF'
        current = QColor(original_hex)
        if not current.isValid():
            current = QColor('#81CDFF')
            original_hex = '#81CDFF'

        dlg = QColorDialog(current, self)
        dlg.setWindowTitle(tr_ui("settings.solution_arrow_color_dlg_title", "Pfeilfarbe auswählen"))
        dlg.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog, True)

        def _on_live_color(col: QColor):
            if col.isValid():
                self._solution_arrow_color = col.name().upper()
                self._update_solution_arrow_color_button()
                self._apply_solution_arrow_settings()

        dlg.currentColorChanged.connect(_on_live_color)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selectedColor().isValid():
            self._solution_arrow_color = dlg.selectedColor().name().upper()
            self.set_setting("solution_arrow_color", self._solution_arrow_color)
            self._update_solution_arrow_color_button()
            self._apply_solution_arrow_settings()
        else:
            # Revert live preview back to the original color on Cancel
            self._solution_arrow_color = original_hex
            self._update_solution_arrow_color_button()
            self._apply_solution_arrow_settings()

    def on_solution_arrow_reset(self):
        """Resets all move-hint arrow settings to the Sky Blue (#81CDFF), Lichess style, 100% thickness, 90% opacity, white outline preset."""
        self._solution_arrow_color = "#81CDFF"
        self.set_setting("solution_arrow_color", "#81CDFF")
        self.set_setting("solution_arrow_style", "lichess")
        self.set_setting("solution_arrow_thickness", 50)
        self.set_setting("solution_arrow_opacity", 90)
        self.set_setting("solution_arrow_outline", True)
        self._update_solution_arrow_color_button()
        if hasattr(self, 'combo_sol_arrow_style') and self.combo_sol_arrow_style:
            idx_ss = self.combo_sol_arrow_style.findData("lichess")
            if idx_ss >= 0:
                self.combo_sol_arrow_style.blockSignals(True)
                self.combo_sol_arrow_style.setCurrentIndex(idx_ss)
                self.combo_sol_arrow_style.blockSignals(False)
        if hasattr(self, 'slider_sol_arrow_thickness') and self.slider_sol_arrow_thickness:
            self.slider_sol_arrow_thickness.blockSignals(True)
            self.slider_sol_arrow_thickness.setValue(50)
            self.slider_sol_arrow_thickness.blockSignals(False)
        if hasattr(self, 'lbl_sol_arrow_thickness') and self.lbl_sol_arrow_thickness:
            self.lbl_sol_arrow_thickness.setText("100%")
        if hasattr(self, 'slider_sol_arrow_opacity') and self.slider_sol_arrow_opacity:
            self.slider_sol_arrow_opacity.blockSignals(True)
            self.slider_sol_arrow_opacity.setValue(90)
            self.slider_sol_arrow_opacity.blockSignals(False)
        if hasattr(self, 'lbl_sol_arrow_opacity') and self.lbl_sol_arrow_opacity:
            self.lbl_sol_arrow_opacity.setText("90%")
        if hasattr(self, 'chk_sol_arrow_outline') and self.chk_sol_arrow_outline:
            self.chk_sol_arrow_outline.blockSignals(True)
            self.chk_sol_arrow_outline.setChecked(True)
            self.chk_sol_arrow_outline.blockSignals(False)
        self._apply_solution_arrow_settings()

    def on_solution_arrow_style_changed(self, *args):
        if hasattr(self, 'combo_sol_arrow_style'):
            self.set_setting("solution_arrow_style", self.combo_sol_arrow_style.currentData() or "lichess")
        self._apply_solution_arrow_settings()

    def on_solution_arrow_thickness_changed(self, value: int):
        val = max(0, min(100, int(value)))
        if hasattr(self, 'lbl_sol_arrow_thickness') and self.lbl_sol_arrow_thickness:
            self.lbl_sol_arrow_thickness.setText(f"{round(drawing_thickness_to_scale(val) * 100)}%")
        self.set_setting("solution_arrow_thickness", val)
        self._apply_solution_arrow_settings()

    def on_solution_arrow_opacity_changed(self, value: int):
        val = max(0, min(100, int(value)))
        if hasattr(self, 'lbl_sol_arrow_opacity') and self.lbl_sol_arrow_opacity:
            self.lbl_sol_arrow_opacity.setText(f"{val}%")
        self.set_setting("solution_arrow_opacity", val)
        self._apply_solution_arrow_settings()

    def on_solution_arrow_outline_toggled(self, checked: bool):
        self.set_setting("solution_arrow_outline", bool(checked))
        self._apply_solution_arrow_settings()

    def _refresh_custom_drawing_color_buttons(self):
        if not hasattr(self, '_custom_drawing_color_buttons'):
            return
        custom = getattr(self, '_drawing_custom_colors', None) or dict(DRAWING_PALETTES["modern"])
        sw_px = max(12, scale(12))
        for col_key, (btn, slot_name) in self._custom_drawing_color_buttons.items():
            hex_col = custom.get(col_key, DRAWING_PALETTES["modern"][col_key])
            c = QColor(hex_col)
            if not c.isValid():
                c = QColor(DRAWING_PALETTES["modern"][col_key])
                hex_col = c.name().upper()
            pix = QPixmap(sw_px * 2, sw_px * 2)
            pix.fill(Qt.GlobalColor.transparent)
            pix.setDevicePixelRatio(2)
            p = QPainter(pix)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setBrush(c)
            p.setPen(QPen(QColor(15, 23, 42, 70), 1.0))
            p.drawRoundedRect(QRectF(0.5, 0.5, sw_px - 1, sw_px - 1), 3.0, 3.0)
            p.end()
            btn.setIcon(QIcon(pix))
            btn.setIconSize(QSize(sw_px, sw_px))
            btn.setText(f" {slot_name}")
            btn.setToolTip(hex_col)
            btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: #ffffff;
                    color: #0f172a;
                    border: 1px solid #cbd5e1;
                    border-radius: {scale(6)}px;
                    padding: {scale(2)}px {scale(10)}px;
                    font-size: {scale(11)}px;
                    font-weight: 600;
                }}
                QPushButton:hover {{
                    background-color: #f1f5f9;
                    border-color: #64748b;
                }}
            """)

    def on_custom_drawing_color_clicked(self, col_key: str):
        custom = getattr(self, '_drawing_custom_colors', None)
        if not isinstance(custom, dict):
            custom = dict(DRAWING_PALETTES["modern"])
            self._drawing_custom_colors = custom
        original_hex = custom.get(col_key, DRAWING_PALETTES["modern"][col_key])
        current = QColor(original_hex)
        if not current.isValid():
            current = QColor(DRAWING_PALETTES["modern"][col_key])

        dlg = QColorDialog(current, self)
        dlg.setWindowTitle(tr_ui("settings.solution_arrow_color_dlg_title", "Pfeilfarbe auswählen"))
        dlg.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog, True)

        def _on_live_color(col: QColor):
            if col.isValid():
                self._drawing_custom_colors[col_key] = col.name().upper()
                self._refresh_custom_drawing_color_buttons()
                self._apply_drawing_style_settings()

        dlg.currentColorChanged.connect(_on_live_color)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selectedColor().isValid():
            self._drawing_custom_colors[col_key] = dlg.selectedColor().name().upper()
            self.set_setting("drawing_custom_colors", dict(self._drawing_custom_colors))
            self._refresh_custom_drawing_color_buttons()
            self._apply_drawing_style_settings()
        else:
            self._drawing_custom_colors[col_key] = original_hex
            self._refresh_custom_drawing_color_buttons()
            self._apply_drawing_style_settings()

    def _refresh_drawing_shortcut_legend(self):
        """Populates the drawing keybinding legend dynamically from get_drawing_keybindings() and active palette."""
        if not hasattr(self, '_drawing_shortcut_dots') or not self._drawing_shortcut_dots:
            return
        palette_name = (
            self.combo_drawing_palette.currentData()
            if hasattr(self, 'combo_drawing_palette') and self.combo_drawing_palette
            else (self.get_setting("drawing_palette", "modern") or "modern")
        )
        if palette_name == "custom":
            palette = getattr(self, '_drawing_custom_colors', None) or DRAWING_PALETTES["modern"]
        else:
            palette = DRAWING_PALETTES.get(palette_name, DRAWING_PALETTES["modern"])
        custom_bindings = self.get_setting("drawing_keybindings", None)
        bindings = get_drawing_keybindings(custom_bindings)
        lang = getattr(translator, "current_lang", None) or self.get_setting("ui_language", "de") or "de"

        for col_key, dot in self._drawing_shortcut_dots.items():
            hex_col = palette.get(col_key, "#22C55E")
            dot.setStyleSheet(
                f"background-color: {hex_col}; border: 1px solid rgba(15, 23, 42, 0.22); border-radius: {scale(3)}px;"
            )
            lbl = self._drawing_shortcut_labels.get(col_key)
            if lbl is not None:
                lbl.setText(format_drawing_shortcut(bindings.get(col_key, []), lang=lang))

    def _apply_drawing_style_settings(self):
        palette = self.combo_drawing_palette.currentData() if hasattr(self, 'combo_drawing_palette') else "modern"
        custom_cols = getattr(self, '_drawing_custom_colors', None)
        hl_style = self.combo_drawing_hl_style.currentData() if hasattr(self, 'combo_drawing_hl_style') else "frame"
        frame_fill = self.chk_drawing_frame_fill.isChecked() if hasattr(self, 'chk_drawing_frame_fill') else False
        frame_fill_op = self.slider_drawing_frame_fill_op.value() if hasattr(self, 'slider_drawing_frame_fill_op') else 15
        thickness = self.slider_drawing_thickness.value() if hasattr(self, 'slider_drawing_thickness') else 7
        arr_style = self.combo_drawing_arrow_style.currentData() if hasattr(self, 'combo_drawing_arrow_style') else "lichess"
        arr_op = self.slider_drawing_arrow_op.value() if hasattr(self, 'slider_drawing_arrow_op') else 100
        hl_op = self.slider_drawing_hl_op.value() if hasattr(self, 'slider_drawing_hl_op') else 100

        if hasattr(self, 'w_custom_drawing_colors') and self.w_custom_drawing_colors:
            self.w_custom_drawing_colors.setVisible(palette == "custom")
        if hasattr(self, 'row_drawing_frame_fill') and self.row_drawing_frame_fill:
            self.row_drawing_frame_fill.setVisible(hl_style == "frame")
        self._refresh_drawing_shortcut_legend()
        if hasattr(self, '_lbl_legend_creator_dot') and self._lbl_legend_creator_dot:
            creator_green_hex = (
                (custom_cols or DRAWING_PALETTES["modern"]).get("green", "#22C55E")
                if palette == "custom"
                else DRAWING_PALETTES.get(palette, DRAWING_PALETTES["modern"]).get("green", "#22C55E")
            )
            self._lbl_legend_creator_dot.setStyleSheet(
                f"background-color: {creator_green_hex}; border: 1px solid rgba(15, 23, 42, 0.2); border-radius: {scale(3)}px;"
            )
        if hasattr(self, 'solution_arrow_preview_widget') and self.solution_arrow_preview_widget:
            self.solution_arrow_preview_widget.set_preview_state(
                creator_palette=palette,
                creator_custom_colors=custom_cols,
                creator_arrow_opacity=arr_op,
                creator_arrow_thickness=thickness,
                creator_arrow_style=arr_style,
            )
        if hasattr(self, 'creator_drawings_preview_widget') and self.creator_drawings_preview_widget:
            theme_name = self.combo_theme.currentData() if hasattr(self, 'combo_theme') else None
            self.creator_drawings_preview_widget.set_preview_state(
                theme_key=theme_name,
                palette=palette,
                custom_colors=custom_cols,
                highlight_style=hl_style,
                frame_fill_enabled=frame_fill,
                frame_fill_opacity=frame_fill_op,
                arrow_opacity=arr_op,
                highlight_opacity=hl_op,
                arrow_thickness=thickness,
                arrow_style=arr_style,
            )
        if self.main_window and hasattr(self.main_window, 'board_widget') and hasattr(self.main_window.board_widget, 'set_drawing_style'):
            self.main_window.board_widget.set_drawing_style(
                palette=palette,
                custom_colors=custom_cols,
                highlight_style=hl_style,
                frame_fill_enabled=frame_fill,
                frame_fill_opacity=frame_fill_op,
                arrow_opacity=arr_op,
                highlight_opacity=hl_op,
                arrow_thickness=thickness,
                arrow_style=arr_style,
            )
        app = QApplication.instance()
        if app:
            for w in app.topLevelWidgets():
                try:
                    if not sip.isdeleted(w) and hasattr(w, 'board_widget') and hasattr(w.board_widget, 'set_drawing_style'):
                        w.board_widget.set_drawing_style(
                            palette=palette,
                            custom_colors=custom_cols,
                            highlight_style=hl_style,
                            frame_fill_enabled=frame_fill,
                            frame_fill_opacity=frame_fill_op,
                            arrow_opacity=arr_op,
                            highlight_opacity=hl_op,
                            arrow_thickness=thickness,
                            arrow_style=arr_style,
                        )
                except Exception:
                    pass

    def on_drawing_frame_fill_toggled(self, checked: bool):
        enabled = bool(checked)
        if hasattr(self, 'slider_drawing_frame_fill_op') and self.slider_drawing_frame_fill_op:
            self.slider_drawing_frame_fill_op.setEnabled(enabled)
        if hasattr(self, 'lbl_drawing_frame_fill_op') and self.lbl_drawing_frame_fill_op:
            self.lbl_drawing_frame_fill_op.setEnabled(enabled)
        self.set_setting("drawing_frame_fill_enabled", enabled)
        self._apply_drawing_style_settings()

    def on_drawing_frame_fill_opacity_changed(self, value: int):
        val = max(0, min(100, int(value)))
        if hasattr(self, 'lbl_drawing_frame_fill_op') and self.lbl_drawing_frame_fill_op:
            self.lbl_drawing_frame_fill_op.setText(f"{val}%")
        self.set_setting("drawing_frame_fill_opacity", val)
        self._apply_drawing_style_settings()

    def on_drawing_style_changed(self, *args):
        if hasattr(self, 'combo_drawing_palette'):
            self.set_setting("drawing_palette", self.combo_drawing_palette.currentData() or "modern")
        if hasattr(self, 'combo_drawing_hl_style'):
            self.set_setting("drawing_highlight_style", self.combo_drawing_hl_style.currentData() or "frame")
        if hasattr(self, 'combo_drawing_arrow_style'):
            self.set_setting("drawing_arrow_style", self.combo_drawing_arrow_style.currentData() or "lichess")
        self._apply_drawing_style_settings()

    def on_drawing_thickness_changed(self, value: int):
        val = max(0, min(100, int(value)))
        if hasattr(self, 'lbl_drawing_thickness') and self.lbl_drawing_thickness:
            self.lbl_drawing_thickness.setText(f"{round(drawing_thickness_to_scale(val) * 100)}%")
        self.set_setting("drawing_arrow_thickness", val)
        self._apply_drawing_style_settings()

    def on_drawing_arrow_opacity_changed(self, value: int):
        val = max(20, min(100, int(value)))
        if hasattr(self, 'lbl_drawing_arrow_op') and self.lbl_drawing_arrow_op:
            self.lbl_drawing_arrow_op.setText(f"{val}%")
        self.set_setting("drawing_arrow_opacity", val)
        self._apply_drawing_style_settings()

    def on_drawing_hl_opacity_changed(self, value: int):
        val = max(20, min(100, int(value)))
        if hasattr(self, 'lbl_drawing_hl_op') and self.lbl_drawing_hl_op:
            self.lbl_drawing_hl_op.setText(f"{val}%")
        self.set_setting("drawing_highlight_opacity", val)
        self._apply_drawing_style_settings()

    def on_drawing_visibility_changed(self, *args):
        if hasattr(self, 'chk_drawings_learn_new'):
            self.set_setting("show_drawings_learn_new", bool(self.chk_drawings_learn_new.isChecked()))
        if hasattr(self, 'chk_drawings_review_end'):
            self.set_setting("show_drawings_review_end", bool(self.chk_drawings_review_end.isChecked()))

    def on_drawing_style_reset(self):
        """Resets all Creator drawing appearance & visibility settings to defaults."""
        self._drawing_custom_colors = dict(DRAWING_PALETTES["modern"])
        defaults = {
            "drawing_palette": "modern",
            "drawing_custom_colors": dict(DRAWING_PALETTES["modern"]),
            "drawing_highlight_style": "frame",
            "drawing_frame_fill_enabled": False,
            "drawing_frame_fill_opacity": 15,
            "drawing_arrow_style": "lichess",
            "drawing_arrow_thickness": 7,
            "drawing_arrow_opacity": 100,
            "drawing_highlight_opacity": 100,
            "show_drawings_learn_new": True,
            "show_drawings_review_end": True,
        }
        for k, v in defaults.items():
            self.set_setting(k, v)
        for combo, val in [
            (self.combo_drawing_palette, "modern"),
            (self.combo_drawing_hl_style, "frame"),
            (self.combo_drawing_arrow_style, "lichess"),
        ]:
            idx = combo.findData(val)
            if idx >= 0:
                combo.blockSignals(True)
                combo.setCurrentIndex(idx)
                combo.blockSignals(False)
        self._refresh_custom_drawing_color_buttons()
        if hasattr(self, 'chk_drawing_frame_fill'):
            self.chk_drawing_frame_fill.blockSignals(True)
            self.chk_drawing_frame_fill.setChecked(False)
            self.chk_drawing_frame_fill.blockSignals(False)
            self.slider_drawing_frame_fill_op.blockSignals(True)
            self.slider_drawing_frame_fill_op.setValue(15)
            self.slider_drawing_frame_fill_op.setEnabled(False)
            self.slider_drawing_frame_fill_op.blockSignals(False)
            self.lbl_drawing_frame_fill_op.setText("15%")
            self.lbl_drawing_frame_fill_op.setEnabled(False)
        self.slider_drawing_thickness.blockSignals(True)
        self.slider_drawing_thickness.setValue(7)
        self.slider_drawing_thickness.blockSignals(False)
        self.lbl_drawing_thickness.setText("70%")
        self.slider_drawing_arrow_op.blockSignals(True)
        self.slider_drawing_arrow_op.setValue(100)
        self.slider_drawing_arrow_op.blockSignals(False)
        self.lbl_drawing_arrow_op.setText("100%")
        self.slider_drawing_hl_op.blockSignals(True)
        self.slider_drawing_hl_op.setValue(100)
        self.slider_drawing_hl_op.blockSignals(False)
        self.lbl_drawing_hl_op.setText("100%")
        self.chk_drawings_learn_new.blockSignals(True)
        self.chk_drawings_learn_new.setChecked(True)
        self.chk_drawings_learn_new.blockSignals(False)
        self.chk_drawings_review_end.blockSignals(True)
        self.chk_drawings_review_end.setChecked(True)
        self.chk_drawings_review_end.blockSignals(False)
        self._apply_drawing_style_settings()

    def on_volume_changed(self, value):
        self.lbl_volume.setText(f"{value}%")
        self.set_setting("master_volume", value)
        if self.main_window and hasattr(self.main_window, 'set_master_volume'):
            self.main_window.set_master_volume(value)
        elif self.main_window and hasattr(self.main_window, 'sounds'):
            gain = volume_percent_to_gain(value)
            for s in self.main_window.sounds.values():
                s.setVolume(gain)

    def on_volume_slider_released(self):
        if not hasattr(self, 'volume_slider') or self.volume_slider.value() <= 0:
            return
        if self.main_window and hasattr(self.main_window, 'play_sound'):
            try:
                self.main_window.play_sound("move")
            except Exception:
                pass

    def on_notation_language_changed(self, *args):
        lang = self.combo_notation.currentData()
        self.set_setting("notation_language", lang)
        if self.main_window and hasattr(self.main_window, "update_notation_display"):
            self.main_window.update_notation_display()
        for w in QApplication.instance().topLevelWidgets():
            try:
                if hasattr(w, "update_ui_from_fen") and not sip.isdeleted(w):
                    w.update_ui_from_fen()
            except: pass

    def on_ui_language_changed(self, *args):
        new_lang = self.combo_ui_lang.currentData()
        curr_lang = self.get_setting("ui_language", "de")
        if not new_lang or new_lang == curr_lang:
            return

        title = tr_ui("settings.lang_change_title", "Sprachwechsel")
        msg = tr_ui("settings.lang_change_restart_prompt", "Das Ändern der Sprache erfordert einen Neustart des Programms. Möchtest du die Sprache jetzt ändern und das Programm neu starten?")

        reply = QMessageBox.question(
            self,
            title,
            msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes
        )

        if reply == QMessageBox.StandardButton.Yes:
            self.set_setting("ui_language", new_lang)
            try:
                import os
                import json
                from opening_fenix.core.data_tools import get_user_dir
                config_path = os.path.join(get_user_dir(), "config.json")
                config = {}
                if os.path.exists(config_path):
                    with open(config_path, "r", encoding="utf-8") as f:
                        config = json.load(f)
                config["ui_language"] = new_lang
                with open(config_path, "w", encoding="utf-8") as f:
                    json.dump(config, f, indent=4)
            except Exception as e:
                logger.error(f"Failed to update ui_language in config.json: {e}")

            self.restart_application()
        else:
            self.combo_ui_lang.blockSignals(True)
            idx = self.combo_ui_lang.findData(curr_lang)
            if idx >= 0:
                self.combo_ui_lang.setCurrentIndex(idx)
            self.combo_ui_lang.blockSignals(False)

    def restart_application(self):
        """
        Restarts the application cleanly.
        Flags main.py to relaunch AFTER DB cleanup, shutdown cloud push, and session lock release
        so the new instance never races against the closing instance.
        """
        from opening_fenix.core.utils import request_app_restart
        from opening_fenix.gui.native_close_filter import close_all_windows_and_quit
        request_app_restart(True)
        close_all_windows_and_quit()

    def save_creator_tab_settings(self):
        active = []
        if self.chk_details.isChecked(): active.append("DETAILS")
        if self.chk_analysis.isChecked(): active.append("ANALYSIS")
        if self.chk_transpositions.isChecked(): active.append("TRANSPOSITIONS")
        if self.chk_holes.isChecked(): active.append("HOLES")
        if self.chk_kontrolle.isChecked(): active.append("KONTROLLE")
        cfg = self.get_config()
        cfg["creator_active_tabs"] = active
        self.save_config()
        if self.main_window and hasattr(self.main_window, 'apply_tab_visibility'):
            self.main_window.apply_tab_visibility()

    # ─── PAGE 1.2: Chess Engine, Lichess APIs & Fairplay (Global) ───────────

    def init_page_engine_apis(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(18))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.nav_engine_apis", "🤖 Schach-Engine, Lichess APIs & Fairplay"),
            tr_ui("settings.engine_page_sub", "Verbinde Stockfish für lokale Stellungsanalysen und verwalte deinen Lichess API-Zugang sowie den Fairplay-Schutz.")
        ))

        # 🤖 Stockfish Engine Card
        g_engine = QGroupBox(tr_widget("settings.engine_config_title", "🤖 Schach-Engine Konfiguration"))
        v_engine = QVBoxLayout(g_engine)
        v_engine.setSpacing(0)

        self.txt_engine_path = QLineEdit(self.get_config().get("engine_path", ""))
        self.txt_engine_path.setMinimumWidth(scale(240))
        self.txt_engine_path.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.txt_engine_path.textChanged.connect(lambda t: self.set_setting("engine_path", t))
        btn_browse = QPushButton(tr_widget("common.browse", "Durchsuchen..."))
        btn_browse.clicked.connect(self.browse_engine_path)
        btn_download = QPushButton(tr_widget("settings.btn_download_engine", "⚡ Stockfish herunterladen"))
        btn_download.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_download.clicked.connect(self.download_stockfish_engine)

        w_epath = QWidget()
        h_epath = QHBoxLayout(w_epath)
        h_epath.setContentsMargins(0, 0, 0, 0)
        h_epath.setSpacing(scale(8))
        h_epath.addWidget(self.txt_engine_path, 1)
        h_epath.addWidget(btn_browse)
        h_epath.addWidget(btn_download)

        v_engine.addWidget(self._make_hairline_row(
            tr_ui("settings.engine_path", "Engine Pfad (.exe):"),
            tr_ui("settings.engine_path_sub", "Pfad zur lokalen Stockfish-Binärdatei oder automatischer 1-Klick-Download."),
            w_epath,
            control_stretch=2
        ))

        self.combo_engine_threads = NoWheelComboBox()
        self.combo_engine_threads.setMinimumWidth(scale(140))
        cpu_cnt = multiprocessing.cpu_count()
        for i in range(1, cpu_cnt + 1):
            self.combo_engine_threads.addItem(str(i), i)
        def_threads = self.get_config().get("engine_threads", max(1, int(cpu_cnt * 0.5)))
        idx_th = self.combo_engine_threads.findData(def_threads)
        if idx_th >= 0: self.combo_engine_threads.setCurrentIndex(idx_th)
        self.combo_engine_threads.currentIndexChanged.connect(lambda: self.set_setting("engine_threads", self.combo_engine_threads.currentData()))
        v_engine.addWidget(self._make_hairline_row(
            tr_ui("settings.engine_threads", "Standard Threads:"),
            tr_ui("settings.engine_threads_sub", "Anzahl der CPU-Threads für die Live-Analyse (System: {cpu_cnt} Kerne verfügbar).", cpu_cnt=cpu_cnt),
            self.combo_engine_threads
        ))

        cfg = self.get_config()
        if migrate_legacy_engine_hash(cfg):
            self.set_setting("engine_hash", cfg.get("engine_hash", "auto"))
            self.set_setting("engine_hash_auto_migrated", True)

        default_hash = get_default_engine_hash()
        self.combo_engine_hash = NoWheelComboBox()
        self.combo_engine_hash.setMinimumWidth(scale(160))
        self.combo_engine_hash.addItem(
            tr_ui("settings.engine_hash_auto", "Auto ({hash_mb} MB)", hash_mb=default_hash),
            "auto",
        )
        for h_mb in ENGINE_HASH_OPTIONS:
            self.combo_engine_hash.addItem(f"{h_mb} MB", h_mb)

        raw_hash = cfg.get("engine_hash", "auto")
        if raw_hash is None or str(raw_hash).strip().lower() in ("", "auto", "0"):
            self.combo_engine_hash.setCurrentIndex(0)
        else:
            try:
                idx_h = self.combo_engine_hash.findData(int(raw_hash))
                self.combo_engine_hash.setCurrentIndex(idx_h if idx_h >= 0 else 0)
            except (ValueError, TypeError):
                self.combo_engine_hash.setCurrentIndex(0)

        self.combo_engine_hash.currentIndexChanged.connect(lambda: self.set_setting("engine_hash", self.combo_engine_hash.currentData()))
        v_engine.addWidget(self._make_hairline_row(
            tr_ui("settings.engine_hash", "Hash-Größe (RAM):"),
            tr_ui(
                "settings.engine_hash_sub",
                "Arbeitsspeicher für die Engine-Transpositionstabelle (Auto: ~5 % RAM = {default_hash} MB; wird bei Inaktivität und im Hintergrund freigegeben).",
                default_hash=default_hash,
            ),
            self.combo_engine_hash,
        ))

        self.chk_stockfish_auto_update = QCheckBox(
            tr_widget("settings.stockfish_auto_update_chk", "Automatisch nach Stockfish-Updates suchen")
        )
        self.chk_stockfish_auto_update.setChecked(self.get_config().get("stockfish_auto_check_updates", True))
        self.chk_stockfish_auto_update.toggled.connect(self._on_stockfish_auto_update_toggled)
        v_engine.addWidget(self._make_hairline_row(
            tr_ui("settings.stockfish_auto_update_title", "Automatische Stockfish-Updates:"),
            tr_ui("settings.stockfish_auto_update_sub", "Beim Start prüfen, ob eine neue offizielle Stockfish-Version auf GitHub verfügbar ist (gilt nur für Stockfish)."),
            self.chk_stockfish_auto_update,
        ))

        self.btn_check_stockfish_update = QPushButton(
            tr_widget("settings.btn_check_stockfish_update", "🔄 Nach Stockfish-Updates suchen")
        )
        self.btn_check_stockfish_update.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_check_stockfish_update.clicked.connect(self.run_manual_stockfish_update_check)
        v_engine.addWidget(self._make_hairline_row(
            tr_ui("settings.stockfish_manual_check_title", "Stockfish-Version prüfen:"),
            tr_ui("settings.stockfish_manual_check_sub", "Prüft sofort, ob deine konfigurierte Stockfish-Engine aktuell ist."),
            self.btn_check_stockfish_update,
            is_last=True,
        ))

        layout.addWidget(g_engine)

        # 🌐 Lichess API & Fairplay Lockout
        g_lich = QGroupBox(tr_widget("settings.lichess_fairplay_title", "🌐 Lichess API & Fairplay Lockout"))
        v_lich = QVBoxLayout(g_lich)
        v_lich.setSpacing(scale(10))

        self.txt_lichess_token = QLineEdit(self.get_config().get("lichess_token", ""))
        self.txt_lichess_token.setMinimumWidth(scale(260))
        self.txt_lichess_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.txt_lichess_token.textChanged.connect(lambda t: self.set_setting("lichess_token", t))
        self.txt_lichess_token.textChanged.connect(lambda _: self._refresh_token_status_card())
        btn_eye = QPushButton("👁️")
        btn_eye.setFixedWidth(scale(42))
        btn_eye.setCheckable(True)
        btn_eye.toggled.connect(lambda c: self.txt_lichess_token.setEchoMode(QLineEdit.EchoMode.Normal if c else QLineEdit.EchoMode.Password))

        w_tok = QWidget()
        h_tok = QHBoxLayout(w_tok)
        h_tok.setContentsMargins(0, 0, 0, 0)
        h_tok.setSpacing(scale(6))
        h_tok.addWidget(self.txt_lichess_token)
        h_tok.addWidget(btn_eye)

        v_lich.addWidget(self._make_hairline_row(
            tr_ui("settings.lichess_token", "Lichess API-Token:"),
            tr_ui("settings.lichess_token_sub", "Persönlicher OAuth-Token für schnelle Lichess Opening-Explorer Abfragen ohne Rate-Limit."),
            w_tok
        ))

        # Token action row: Test + Create link
        h_token_actions = QHBoxLayout()
        h_token_actions.setSpacing(scale(8))
        btn_token_test_global = QPushButton(tr_widget("lichess_token.btn_test", "🧪 Verbindung testen"))
        btn_token_test_global.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_token_test_global.clicked.connect(self._test_global_lichess_token)
        btn_token_create = QPushButton(tr_widget("lichess_token.btn_open_lichess", "🌐 Token auf Lichess erstellen"))
        btn_token_create.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_token_create.clicked.connect(lambda: __import__('PyQt6.QtGui', fromlist=['QDesktopServices']).QDesktopServices.openUrl(
            __import__('PyQt6.QtCore', fromlist=['QUrl']).QUrl("https://lichess.org/account/oauth/token")
        ))
        h_token_actions.addWidget(btn_token_test_global)
        h_token_actions.addWidget(btn_token_create)
        h_token_actions.addStretch()
        v_lich.addLayout(h_token_actions)

        self.lbl_global_token_status = QLabel("")
        self.lbl_global_token_status.setWordWrap(True)
        self.lbl_global_token_status.setStyleSheet(f"font-size: {scale(12)}px; padding: {scale(2)}px 0;")
        v_lich.addWidget(self.lbl_global_token_status)

        # Fairplay Lockout Banner
        fairplay_box = QFrame()
        fairplay_box.setStyleSheet("""
            QFrame {
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: 8px;
                padding: 10px;
            }
        """)
        v_fp = QVBoxLayout(fairplay_box)
        v_fp.setSpacing(scale(8))

        lbl_fairplay = QLabel(tr_ui("settings.fairplay_desc", "<b>🛡️ Lichess Fairplay Schutz:</b> Blockiert auf Wunsch den Zugriff auf Eröffnungsdaten während du ein gewertetes Spiel auf Lichess spielst, um versehentliche Account-Sperren zu verhindern."))
        lbl_fairplay.setWordWrap(True)
        lbl_fairplay.setStyleSheet(f"color: #334155; font-size: {scale(12)}px; border: none; background: transparent;")
        v_fp.addWidget(lbl_fairplay)

        self.chk_lockout_enabled = QCheckBox(tr_widget("settings.lockout_enabled", "Fairplay Lockout-Schutz aktivieren"))
        self.chk_lockout_enabled.setChecked(self.get_config().get("lichess_lockout_enabled", False))
        self.chk_lockout_enabled.toggled.connect(lambda c: self.set_setting("lichess_lockout_enabled", c))
        v_fp.addWidget(self.chk_lockout_enabled)

        self.chk_lockout_use_token = QCheckBox(tr_widget("settings.lockout_use_token", "Account automatisch über obigen Lichess-Token identifizieren"))
        self.chk_lockout_use_token.setChecked(self.get_config().get("lichess_lockout_use_token", True))
        self.chk_lockout_use_token.toggled.connect(lambda c: self.set_setting("lichess_lockout_use_token", c))
        v_fp.addWidget(self.chk_lockout_use_token)

        v_lich.addWidget(fairplay_box)

        self.txt_lockout_users = QLineEdit(self.get_config().get("lichess_lockout_usernames", ""))
        self.txt_lockout_users.setMinimumWidth(scale(260))
        self.txt_lockout_users.setPlaceholderText(tr_ui("settings.lockout_placeholder", "Benutzername1, Benutzername2"))
        self.txt_lockout_users.textChanged.connect(lambda t: self.set_setting("lichess_lockout_usernames", t))
        v_lich.addWidget(self._make_hairline_row(
            tr_ui("settings.lockout_usernames", "Zu überwachende Spielernamen:"),
            tr_ui("settings.lockout_usernames_sub", "Kommagetrennte Lichess-Accounts, die zusätzlich auf laufende Partien geprüft werden."),
            self.txt_lockout_users,
            is_last=True
        ))

        layout.addWidget(g_lich)
        layout.addStretch()

    def browse_engine_path(self):
        p, _ = QFileDialog.getOpenFileName(self, "Stockfish Engine wählen", "", "*.exe")
        if p:
            self.txt_engine_path.setText(p)
            self.set_setting("engine_path", p)

    def download_stockfish_engine(self):
        from opening_fenix.gui.dialogs.engine_setup_dialog import EngineDownloadProgressDialog
        dl_dlg = EngineDownloadProgressDialog(self)
        if dl_dlg.exec() == QDialog.DialogCode.Accepted and dl_dlg.engine_path:
            self.txt_engine_path.setText(dl_dlg.engine_path)
            self.set_setting("engine_path", dl_dlg.engine_path)

    def _on_stockfish_auto_update_toggled(self, checked: bool):
        from opening_fenix.core.services.stockfish_update_service import set_stockfish_auto_check
        set_stockfish_auto_check(checked)
        self.set_setting("stockfish_auto_check_updates", checked)

    def run_manual_stockfish_update_check(self):
        from opening_fenix.core.services.stockfish_update_service import StockfishUpdateCheckWorker
        from opening_fenix.gui.dialogs.stockfish_update_dialog import StockfishUpdateDialog

        self.btn_check_stockfish_update.setEnabled(False)
        self.btn_check_stockfish_update.setText(
            tr_widget("settings.checking_stockfish_updates", "Suche läuft...")
        )

        def _restore_btn():
            self.btn_check_stockfish_update.setEnabled(True)
            self.btn_check_stockfish_update.setText(
                tr_widget("settings.btn_check_stockfish_update", "🔄 Nach Stockfish-Updates suchen")
            )

        def _on_found(release_info: dict):
            _restore_btn()
            dlg = StockfishUpdateDialog(release_info, self)
            dlg.exec()
            if dlg.updated_engine_path:
                self.txt_engine_path.blockSignals(True)
                self.txt_engine_path.setText(dlg.updated_engine_path)
                self.txt_engine_path.blockSignals(False)
                self.set_setting("engine_path", dlg.updated_engine_path)
            if hasattr(self, "chk_stockfish_auto_update") and self.chk_stockfish_auto_update:
                self.chk_stockfish_auto_update.blockSignals(True)
                self.chk_stockfish_auto_update.setChecked(
                    bool(self.get_config().get("stockfish_auto_check_updates", True))
                )
                self.chk_stockfish_auto_update.blockSignals(False)

        def _on_none(info: dict):
            _restore_btn()
            reason = (info or {}).get("reason", "up_to_date")
            if reason == "no_engine":
                QMessageBox.information(
                    self,
                    tr_ui("settings.stockfish_no_engine_title", "Keine Engine eingerichtet"),
                    tr_ui("settings.stockfish_no_engine_msg", "Bitte wähle zuerst eine Stockfish-Engine aus oder lade sie herunter."),
                )
            elif reason == "not_stockfish":
                QMessageBox.information(
                    self,
                    tr_ui("settings.stockfish_not_stockfish_title", "Benutzerdefinierte Engine"),
                    tr_ui("settings.stockfish_not_stockfish_msg", "Die konfigurierte Engine ist keine offizielle stabile Stockfish-Version. Automatische Stockfish-Updates sind nur für offizielle Stockfish-Releases verfügbar."),
                )
            else:
                local_name = (info or {}).get("local_name") or "Stockfish"
                QMessageBox.information(
                    self,
                    tr_ui("settings.stockfish_up_to_date_title", "Stockfish ist aktuell"),
                    tr_ui("settings.stockfish_up_to_date_msg", "Du nutzt bereits die aktuellste Stockfish-Version ({version}).", version=local_name),
                )

        def _on_error(err: str):
            _restore_btn()
            QMessageBox.warning(
                self,
                tr_ui("settings.stockfish_update_error_title", "Fehler bei Stockfish-Update-Prüfung"),
                str(err),
            )

        self.stockfish_update_worker = StockfishUpdateCheckWorker(manual=True, parent=self)
        self.stockfish_update_worker.update_found.connect(_on_found)
        self.stockfish_update_worker.no_update_found.connect(_on_none)
        self.stockfish_update_worker.check_error.connect(_on_error)
        self.stockfish_update_worker.start()

    # ─── PAGE 1.3: Storage & Data (Global) ──────────────────────────────────

    def init_page_storage(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(18))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.nav_storage", "💾 Speicherort & Daten"),
            tr_ui("settings.storage_page_sub", "Lege fest, wie Repertoires, Profile und Backups gespeichert und zwischen PC & Laptop synchronisiert werden.")
        ))

        # ── Card 1: Cloud Synchronization (Google Drive / OneDrive) ──
        g_storage = QGroupBox(tr_widget("settings.storage_title", "🔄 Cloud-Synchronisation (Multi-PC: Google Drive / OneDrive)"))
        v_storage = QVBoxLayout(g_storage)
        v_storage.setSpacing(scale(12))

        self.lbl_cloud_sync_status = QLabel()
        self.lbl_cloud_sync_status.setWordWrap(True)
        self.lbl_cloud_sync_status.setMinimumHeight(scale(36))
        v_storage.addWidget(self.lbl_cloud_sync_status)

        lbl_storage_desc = QLabel(tr_ui(
            "settings.storage_desc",
            "Cloud-Sync-Ordner (für geprüfte Snapshots & Backups, z. B. in Google Drive oder OneDrive):"
        ))
        lbl_storage_desc.setWordWrap(True)
        lbl_storage_desc.setStyleSheet(f"color: #475569; font-size: {scale(12)}px; font-weight: 600;")
        v_storage.addWidget(lbl_storage_desc)

        h_path = QHBoxLayout()
        h_path.setSpacing(scale(8))
        self.txt_storage_path = QLineEdit()
        self.txt_storage_path.setReadOnly(True)
        self.txt_storage_path.setMinimumHeight(scale(38))
        self.txt_storage_path.setStyleSheet("background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 7px; padding: 6px 12px; font-weight: 600; color: #0f172a;")
        h_path.addWidget(self.txt_storage_path, 1)

        self.btn_change_storage = QPushButton(tr_widget("settings.storage_btn_change", "📁 Cloud-Ordner wählen..."))
        self.btn_change_storage.setMinimumHeight(scale(38))
        self.btn_change_storage.clicked.connect(self.change_storage_directory)
        h_path.addWidget(self.btn_change_storage)
        v_storage.addLayout(h_path)

        h_cloud_actions = QHBoxLayout()
        h_cloud_actions.setSpacing(scale(10))

        self.btn_sync_now = QPushButton(tr_widget("settings.storage_btn_sync_now", "🔄 Jetzt synchronisieren"))
        self.btn_sync_now.setMinimumHeight(scale(38))
        self.btn_sync_now.clicked.connect(self.trigger_manual_cloud_sync)
        h_cloud_actions.addWidget(self.btn_sync_now)

        self.btn_open_cloud_folder = QPushButton(tr_widget("settings.storage_btn_open_cloud", "📁 Cloud-Ordner öffnen"))
        self.btn_open_cloud_folder.setMinimumHeight(scale(38))
        self.btn_open_cloud_folder.clicked.connect(self.open_cloud_sync_folder)
        h_cloud_actions.addWidget(self.btn_open_cloud_folder)

        self.btn_reset_storage = QPushButton(tr_widget("settings.storage_btn_reset", "🔌 Cloud-Sync trennen"))
        self.btn_reset_storage.setMinimumHeight(scale(38))
        self.btn_reset_storage.clicked.connect(self.reset_storage_directory)
        h_cloud_actions.addWidget(self.btn_reset_storage)

        self.btn_restart_storage = QPushButton(tr_widget("settings.btn_restart_app", "\U0001f504 Anwendung neu starten"))
        self.btn_restart_storage.setMinimumHeight(scale(38))
        self.btn_restart_storage.setVisible(False)
        self.btn_restart_storage.clicked.connect(self.restart_application)
        h_cloud_actions.addWidget(self.btn_restart_storage)
        h_cloud_actions.addStretch()
        v_storage.addLayout(h_cloud_actions)

        lbl_safety_note = QLabel(tr_ui(
            "settings.storage_safety_note",
            "🛡️ Schutz vor Datenbank-Korruption: Deine SQLite-Datenbanken laufen lokal mit voller Geschwindigkeit "
            "und werden beim Start, nach dem Training und beim Beenden automatisch als geprüfte Snapshots mit diesem Cloud-Ordner abgeglichen."
        ))
        lbl_safety_note.setWordWrap(True)
        lbl_safety_note.setStyleSheet(
            f"background: #f1f5f9; color: #334155; border: 1px solid #cbd5e1; "
            f"border-radius: 7px; padding: {scale(10)}px {scale(12)}px; font-size: {scale(12)}px;"
        )
        v_storage.addWidget(lbl_safety_note)

        layout.addWidget(g_storage)

        # ── Card 2: Cloud Sync Options (Portable Settings, Dictionary, Engine Cache) ──
        g_opts = QGroupBox(tr_widget("settings.cloud_options_title", "⚙️ Synchronisierte Zusatzdaten"))
        v_opts = QVBoxLayout(g_opts)
        v_opts.setSpacing(scale(8))

        self.chk_sync_portable_settings = QCheckBox(
            tr_ui(
                "settings.cloud_opt_settings",
                "App-Einstellungen synchronisieren (Theme, Sprache, Audio, Creator-Tabs — ohne lokale Engine-Pfade)",
            )
        )
        self.chk_sync_user_dict = QCheckBox(
            tr_ui(
                "settings.cloud_opt_dictionary",
                "Benutzer-Wörterbuch für Rechtschreibprüfung synchronisieren (verlustfreie Zusammenführung)",
            )
        )
        self.chk_sync_engine_cache = QCheckBox(
            tr_ui(
                "settings.cloud_opt_engine_cache",
                "Stockfish Engine-Evaluierungs-Cache synchronisieren (optional — kann größer sein)",
            )
        )
        for cb in (self.chk_sync_portable_settings, self.chk_sync_user_dict, self.chk_sync_engine_cache):
            cb.toggled.connect(self._on_cloud_sync_option_toggled)
            v_opts.addWidget(cb)
        layout.addWidget(g_opts)

        # ── Card 3: Sync Inspector (Per-Item Status & Selective Sync) ──
        g_insp = QGroupBox(tr_widget("settings.cloud_inspector_title", "📋 Sync-Inspektor (Repertoires & Profile)"))
        v_insp = QVBoxLayout(g_insp)
        v_insp.setSpacing(scale(10))

        h_insp_hdr = QHBoxLayout()
        lbl_insp_sub = QLabel(
            tr_ui(
                "settings.cloud_inspector_sub",
                "Prüfe den Sync-Status einzelner Repertoires & Profile, schließe einzelne Kurse vom Sync aus oder erzwinge Push/Pull.",
            )
        )
        lbl_insp_sub.setWordWrap(True)
        lbl_insp_sub.setStyleSheet(f"color: #64748b; font-size: {scale(12)}px;")
        h_insp_hdr.addWidget(lbl_insp_sub, 1)

        self.btn_refresh_inspector = QPushButton(tr_widget("settings.cloud_inspector_refresh", "🔄 Aktualisieren"))
        self.btn_refresh_inspector.setFixedHeight(scale(32))
        self.btn_refresh_inspector.clicked.connect(self._refresh_cloud_storage_ui)
        h_insp_hdr.addWidget(self.btn_refresh_inspector)
        v_insp.addLayout(h_insp_hdr)

        self.tbl_cloud_inspector = QTableWidget(0, 6)
        self.tbl_cloud_inspector.setHorizontalHeaderLabels([
            tr_ui("settings.cloud_col_item", "Element"),
            tr_ui("settings.cloud_col_type", "Typ"),
            tr_ui("settings.cloud_col_status", "Status"),
            tr_ui("settings.cloud_col_updated", "Letzte Änderung"),
            tr_ui("settings.cloud_col_size", "Größe"),
            tr_ui("settings.cloud_col_actions", "Aktionen"),
        ])
        self.tbl_cloud_inspector.verticalHeader().setVisible(False)
        self.tbl_cloud_inspector.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.tbl_cloud_inspector.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_cloud_inspector.setAlternatingRowColors(True)
        self.tbl_cloud_inspector.setMinimumHeight(scale(180))
        self.tbl_cloud_inspector.setMaximumHeight(scale(300))
        hdr_insp = self.tbl_cloud_inspector.horizontalHeader()
        hdr_insp.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 6):
            hdr_insp.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        hdr_insp.setStyleSheet(f"QHeaderView::section {{ padding: {scale(8)}px {scale(14)}px; }}")
        v_insp.addWidget(self.tbl_cloud_inspector)
        layout.addWidget(g_insp)

        # ── Card 4: Local Workspace (Active SQLite Databases) ──
        g_local = QGroupBox(tr_widget("settings.local_workspace_title", "💻 Lokaler Arbeitsordner (SQLite-Datenbanken auf diesem Gerät)"))
        v_local = QVBoxLayout(g_local)
        v_local.setSpacing(scale(10))

        lbl_local_desc = QLabel(tr_ui(
            "settings.local_workspace_desc",
            "Aktiver lokaler Arbeitsordner (hier laufen die geöffneten Datenbanken geschützt vor Cloud-Sync-Konflikten):"
        ))
        lbl_local_desc.setWordWrap(True)
        lbl_local_desc.setStyleSheet(f"color: #64748b; font-size: {scale(12)}px;")
        v_local.addWidget(lbl_local_desc)

        self.txt_local_workspace_path = QLineEdit(get_user_dir())
        self.txt_local_workspace_path.setReadOnly(True)
        self.txt_local_workspace_path.setMinimumHeight(scale(36))
        self.txt_local_workspace_path.setStyleSheet("background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 7px; padding: 6px 12px; color: #334155;")
        v_local.addWidget(self.txt_local_workspace_path)

        h_open = QHBoxLayout()
        h_open.setSpacing(scale(10))
        btn_open_repos = QPushButton(tr_widget("settings.btn_open_repertoires_folder", "📁 Repertoires-Ordner im Explorer öffnen"))
        btn_open_repos.setMinimumHeight(scale(38))
        btn_open_repos.clicked.connect(self.open_repertoires_folder)
        btn_open_profs = QPushButton(tr_widget("settings.btn_open_profiles_folder", "📁 Profile-Ordner im Explorer öffnen"))
        btn_open_profs.setMinimumHeight(scale(38))
        btn_open_profs.clicked.connect(self.open_profiles_folder)
        h_open.addWidget(btn_open_repos)
        h_open.addWidget(btn_open_profs)
        h_open.addStretch()
        v_local.addLayout(h_open)

        layout.addWidget(g_local)
        layout.addStretch()

        self._refresh_cloud_storage_ui()

    def _on_cloud_sync_option_toggled(self):
        from opening_fenix.core.services.cloud_sync_service import CloudSyncService
        if not hasattr(self, "chk_sync_portable_settings"):
            return
        CloudSyncService.set_sync_options(
            sync_portable_settings=self.chk_sync_portable_settings.isChecked(),
            sync_user_dictionary=self.chk_sync_user_dict.isChecked(),
            sync_engine_cache=self.chk_sync_engine_cache.isChecked(),
        )

    def _format_engine_cache_checkbox_label(self, local_dir: str, cloud_dir: str | None = None) -> str:
        size_bytes = 0
        if local_dir:
            local_cache_db = os.path.join(local_dir, "cache", "engine_eval_cache.db")
            for p in (local_cache_db, local_cache_db + "-wal"):
                try:
                    if os.path.isfile(p):
                        size_bytes += os.path.getsize(p)
                except OSError:
                    pass
        if size_bytes <= 0 and cloud_dir:
            cloud_zip = os.path.join(cloud_dir, "cloud_sync", "engine_eval_cache.fenixsync.zip")
            try:
                if os.path.isfile(cloud_zip):
                    size_bytes = os.path.getsize(cloud_zip)
            except OSError:
                pass

        if size_bytes > 0:
            if size_bytes >= 1024 * 1024 * 1024:
                sz_text = f"{_fmt_float(size_bytes / (1024 * 1024 * 1024), 2)} GB"
            elif size_bytes >= 1024 * 1024:
                sz_text = f"{_fmt_float(size_bytes / (1024 * 1024), 1)} MB"
            elif size_bytes >= 1024:
                sz_text = f"{size_bytes / 1024:.0f} KB"
            else:
                sz_text = f"{size_bytes} B"
            return tr_ui(
                "settings.cloud_opt_engine_cache_sized",
                "Stockfish Engine-Evaluierungs-Cache synchronisieren (optional — aktuell {size})",
                size=sz_text,
            )
        return tr_ui(
            "settings.cloud_opt_engine_cache",
            "Stockfish Engine-Evaluierungs-Cache synchronisieren (optional — kann größer sein)",
        )

    def _refresh_cloud_storage_ui(self):
        from opening_fenix.core.services.cloud_sync_service import CloudSyncService, format_relative_time
        status = CloudSyncService.get_sync_status()
        configured = status.get("configured", False)
        offline = status.get("offline", False)
        enabled = status.get("enabled", False)
        cloud_dir = status.get("cloud_dir")
        local_dir = status.get("local_dir") or get_user_dir()

        if hasattr(self, "txt_local_workspace_path"):
            self.txt_local_workspace_path.setText(local_dir)

        # Refresh sync options checkboxes without triggering saves
        opts = CloudSyncService.get_sync_options()
        if hasattr(self, "chk_sync_portable_settings"):
            self.chk_sync_engine_cache.setText(
                self._format_engine_cache_checkbox_label(local_dir, cloud_dir)
            )
            for cb, key in (
                (self.chk_sync_portable_settings, "sync_portable_settings"),
                (self.chk_sync_user_dict, "sync_user_dictionary"),
                (self.chk_sync_engine_cache, "sync_engine_cache"),
            ):
                cb.blockSignals(True)
                cb.setChecked(bool(opts.get(key)))
                cb.setEnabled(configured)
                cb.blockSignals(False)

        if configured and offline:
            self.txt_storage_path.setText(cloud_dir or "")
            self.btn_sync_now.setEnabled(False)
            self.btn_open_cloud_folder.setEnabled(False)
            self.btn_reset_storage.setEnabled(True)
            self.lbl_cloud_sync_status.setText(
                tr_ui(
                    "settings.cloud_status_offline",
                    "🟠 Cloud-Ordner aktuell offline / nicht eingebunden   •   Du arbeitest sicher im lokalen Arbeitsordner. Sync startet automatisch bei Wiederverbindung.",
                )
            )
            self.lbl_cloud_sync_status.setStyleSheet(
                f"background: #fef3c7; color: #92400e; border: 1px solid #f59e0b; "
                f"border-radius: 7px; padding: {scale(8)}px {scale(12)}px; font-weight: 600; font-size: {scale(12)}px;"
            )
        elif enabled and cloud_dir:
            self.txt_storage_path.setText(cloud_dir)
            self.btn_sync_now.setEnabled(True)
            self.btn_open_cloud_folder.setEnabled(True)
            self.btn_reset_storage.setEnabled(True)

            last_sync = status.get("last_sync_at")
            last_dev = status.get("last_sync_device")
            other_sess = status.get("other_active_session")
            provider_conflicts = status.get("provider_conflict_files") or []

            if provider_conflicts:
                banner_text = tr_ui(
                    "settings.cloud_status_provider_conflicts",
                    "⚠️ {count} Cloud-Konfliktdatei(en) im Cloud-Ordner erkannt (Google Drive / OneDrive). Bitte prüfen!",
                    count=len(provider_conflicts),
                )
                self.lbl_cloud_sync_status.setStyleSheet(
                    f"background: #fef2f2; color: #991b1b; border: 1px solid #fca5a5; "
                    f"border-radius: 7px; padding: {scale(8)}px {scale(12)}px; font-weight: 600; font-size: {scale(12)}px;"
                )
            elif other_sess:
                other_dev = other_sess.get("device_name", "Unknown")
                banner_text = tr_ui(
                    "settings.cloud_status_other_active",
                    "🟡 Anderes Gerät aktiv ({device})  •  Bitte erst dort schließen, bevor du hier arbeitest.",
                    device=other_dev,
                )
                self.lbl_cloud_sync_status.setStyleSheet(
                    f"background: #fef9c3; color: #854d0e; border: 1px solid #fde047; "
                    f"border-radius: 7px; padding: {scale(8)}px {scale(12)}px; font-weight: 600; font-size: {scale(12)}px;"
                )
            else:
                rel_t = format_relative_time(last_sync) if last_sync else ""
                sync_info = rel_t or (f"{last_sync}" if last_sync else tr_ui("settings.cloud_status_ready", "Bereit"))
                if last_dev:
                    sync_info = f"{sync_info} ({last_dev})"
                banner_text = tr_ui(
                    "settings.cloud_status_active",
                    "🟢 Sicherer Cloud-Sync aktiv   •   Letzte Synchronisation: {info}",
                    info=sync_info,
                )
                self.lbl_cloud_sync_status.setStyleSheet(
                    f"background: #dcfce7; color: #166534; border: 1px solid #86efac; "
                    f"border-radius: 7px; padding: {scale(8)}px {scale(12)}px; font-weight: 600; font-size: {scale(12)}px;"
                )
            self.lbl_cloud_sync_status.setText(banner_text)
        else:
            self.txt_storage_path.setText(tr_ui("settings.cloud_not_configured_path", "Nicht eingerichtet (Nur lokal gespeichert)"))
            self.btn_sync_now.setEnabled(False)
            self.btn_open_cloud_folder.setEnabled(False)
            self.btn_reset_storage.setEnabled(False)
            self.lbl_cloud_sync_status.setText(tr_ui(
                "settings.cloud_status_local_only",
                "⚪ Nur lokal gespeichert   •   Wähle einen Google Drive / OneDrive Ordner für Multi-PC-Synchronisation."
            ))
            self.lbl_cloud_sync_status.setStyleSheet(
                f"background: #f1f5f9; color: #475569; border: 1px solid #cbd5e1; "
                f"border-radius: 7px; padding: {scale(8)}px {scale(12)}px; font-weight: 600; font-size: {scale(12)}px;"
            )

        self._refresh_cloud_inspector_table()

    def _refresh_cloud_inspector_table(self):
        if not hasattr(self, "tbl_cloud_inspector"):
            return
        from opening_fenix.core.services.cloud_sync_service import CloudSyncService, format_relative_time

        items = CloudSyncService.get_detailed_items_status()
        online = CloudSyncService.is_enabled()
        tbl = self.tbl_cloud_inspector
        tbl.setUpdatesEnabled(False)
        try:
            clear_table_safely(tbl, widget_cols=(5,))
            tbl.setRowCount(len(items))

            state_labels = {
                "synced": (tr_ui("settings.cloud_item_synced", "✓ Synchron"), "#166534"),
                "local_changes": (tr_ui("settings.cloud_item_local_changes", "↑ Lokale Änderungen"), "#1d4ed8"),
                "cloud_newer": (tr_ui("settings.cloud_item_cloud_newer", "↓ Cloud neuer"), "#7c3aed"),
                "conflict": (tr_ui("settings.cloud_item_conflict", "⚠️ Konflikt"), "#b45309"),
                "excluded": (tr_ui("settings.cloud_item_excluded", "🚫 Ausgeschlossen"), "#64748b"),
                "offline": (tr_ui("settings.cloud_item_offline", "🟠 Offline"), "#b45309"),
                "local_only": (tr_ui("settings.cloud_item_local_only", "💻 Nur lokal"), "#475569"),
                "cloud_only": (tr_ui("settings.cloud_item_cloud_only", "☁️ Nur in Cloud"), "#0369a1"),
            }

            row_h = scale(38)
            row_h_computed = False

            for row_idx, item in enumerate(items):
                kind = item["kind"]
                name = item["name"]
                st_key = item["state"]
                st_text, st_color = state_labels.get(st_key, (st_key, "#334155"))
                kind_label = (
                    tr_ui("settings.cloud_type_repo", "📚 Repertoire")
                    if kind == "repertoire"
                    else tr_ui("settings.cloud_type_profile", "👤 Profil")
                )
                rel_t = format_relative_time(item.get("updated_at")) if item.get("updated_at") else "—"
                upd_by = item.get("updated_by") or ""
                upd_text = f"{rel_t} ({upd_by})" if upd_by and rel_t != "—" else rel_t

                sz = item.get("size_bytes") or 0
                if sz >= 1024 * 1024:
                    sz_text = f"{_fmt_float(sz / (1024 * 1024), 1)} MB"
                elif sz >= 1024:
                    sz_text = f"{sz / 1024:.0f} KB"
                elif sz > 0:
                    sz_text = f"{sz} B"
                else:
                    sz_text = "—"

                it_name = QTableWidgetItem(name)
                it_kind = QTableWidgetItem(kind_label)
                it_kind.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

                st_item = QTableWidgetItem(st_text)
                st_item.setForeground(QBrush(QColor(st_color)))
                st_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

                it_upd = QTableWidgetItem(upd_text)
                it_upd.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

                it_sz = QTableWidgetItem(sz_text)
                it_sz.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

                tbl.setItem(row_idx, 0, it_name)
                tbl.setItem(row_idx, 1, it_kind)
                tbl.setItem(row_idx, 2, st_item)
                tbl.setItem(row_idx, 3, it_upd)
                tbl.setItem(row_idx, 4, it_sz)

                # Action cell widget
                act_w = QWidget()
                act_l = QHBoxLayout(act_w)
                act_l.setContentsMargins(scale(4), scale(3), scale(4), scale(3))
                act_l.setSpacing(scale(5))

                if kind == "repertoire":
                    is_excl = bool(item.get("excluded"))
                    btn_excl = QPushButton(
                        tr_ui("settings.cloud_btn_include", "Aktivieren")
                        if is_excl
                        else tr_ui("settings.cloud_btn_exclude", "Ausschließen")
                    )
                    btn_excl.setProperty("class", "TableCompactBtn")
                    btn_excl.setCursor(Qt.CursorShape.PointingHandCursor)
                    btn_excl.setMinimumHeight(scale(28))
                    btn_excl.clicked.connect(
                        lambda _=False, r=name, ex=not is_excl: self._toggle_repertoire_cloud_exclusion(r, ex)
                    )
                    act_l.addWidget(btn_excl)

                if online and not item.get("excluded"):
                    if item.get("local_exists"):
                        btn_push = QPushButton("↑")
                        btn_push.setProperty("class", "TableIconBtn")
                        btn_push.setCursor(Qt.CursorShape.PointingHandCursor)
                        btn_push.setFixedSize(scale(30), scale(28))
                        btn_push.setToolTip(tr_ui("settings.cloud_btn_force_push_tip", "Lokal → Cloud erzwingen"))
                        btn_push.clicked.connect(lambda _=False, k=kind, n=name: self._force_sync_item("push", k, n))
                        act_l.addWidget(btn_push)
                    if item.get("cloud_exists"):
                        btn_pull = QPushButton("↓")
                        btn_pull.setProperty("class", "TableIconBtn")
                        btn_pull.setCursor(Qt.CursorShape.PointingHandCursor)
                        btn_pull.setFixedSize(scale(30), scale(28))
                        btn_pull.setToolTip(tr_ui("settings.cloud_btn_force_pull_tip", "Cloud → Lokal erzwingen (mit Sicherheits-Backup)"))
                        btn_pull.clicked.connect(lambda _=False, k=kind, n=name: self._force_sync_item("pull", k, n))
                        act_l.addWidget(btn_pull)

                act_l.addStretch()
                if not row_h_computed and act_l.count() > 1:
                    row_h = max(row_h, act_w.sizeHint().height() + scale(4))
                    row_h_computed = True
                tbl.setCellWidget(row_idx, 5, act_w)
                tbl.setRowHeight(row_idx, row_h)

            tbl.resizeColumnToContents(5)
        finally:
            tbl.setUpdatesEnabled(True)

    def _toggle_repertoire_cloud_exclusion(self, repo_name: str, excluded: bool):
        from opening_fenix.core.services.cloud_sync_service import CloudSyncService
        CloudSyncService.set_repertoire_excluded(repo_name, excluded)
        self._refresh_cloud_storage_ui()

    def _force_sync_item(self, mode: str, kind: str, name: str):
        from opening_fenix.core.services.cloud_sync_service import CloudSyncService
        from opening_fenix.core.services.cloud_sync_manager import CloudSyncManager
        if mode == "push":
            ok, msg = CloudSyncService.force_push_item(kind, name)
        else:
            ok, msg = CloudSyncService.force_pull_item(kind, name)
        self._refresh_cloud_storage_ui()
        CloudSyncManager.instance().refresh_status()
        if ok:
            self.populate_active_repo_dropdown()
            self.refresh_trainer_repertoire_cards()
        else:
            QMessageBox.warning(
                self,
                tr_ui("settings.cloud_sync_done_title", "Cloud-Synchronisation"),
                str(msg),
            )

    def trigger_manual_cloud_sync(self):
        from opening_fenix.core.services.cloud_sync_service import CloudSyncService
        from opening_fenix.core.services.cloud_sync_manager import CloudSyncManager
        from opening_fenix.gui.widgets.cloud_sync_widgets import (
            run_sync_with_progress,
            CloudSyncConflictDialog,
        )
        if not CloudSyncService.is_enabled():
            return
        self.btn_sync_now.setEnabled(False)
        self.btn_sync_now.setText(tr_ui("settings.storage_btn_syncing", "⏳ Synchronisiere..."))
        try:
            summary = run_sync_with_progress(
                direction="both",
                title=tr_ui("settings.cloud_sync_done_title", "Cloud-Synchronisation"),
                subtitle=tr_ui("cloud_sync.progress_starting", "Synchronisiere Daten mit dem Cloud-Ordner..."),
                parent=self,
            )
            self._refresh_cloud_storage_ui()
            CloudSyncManager.instance().refresh_status()
            self.populate_active_repo_dropdown()
            self.refresh_trainer_repertoire_cards()

            if summary.get("conflicts") or summary.get("provider_conflict_files"):
                CloudSyncConflictDialog(
                    conflicts=summary.get("conflicts"),
                    merged_profiles=summary.get("merged_profiles"),
                    provider_conflict_files=summary.get("provider_conflict_files"),
                    parent=self,
                ).exec()
                self._refresh_cloud_storage_ui()

            pulled = len(summary.get("pulled_repertoires", [])) + len(summary.get("pulled_profiles", []))
            pushed = len(summary.get("pushed_repertoires", [])) + len(summary.get("pushed_profiles", []))
            migrated = len(summary.get("migrated_repertoires", [])) + len(summary.get("migrated_profiles", []))
            errors = summary.get("errors", [])
            if errors:
                QMessageBox.warning(
                    self,
                    tr_ui("settings.cloud_sync_done_title", "Cloud-Synchronisation"),
                    tr_ui(
                        "settings.cloud_sync_error_msg",
                        "Synchronisation mit Hinweisen abgeschlossen:\n{errors}",
                        errors="\n".join(errors),
                    ),
                )
            else:
                QMessageBox.information(
                    self,
                    tr_ui("settings.cloud_sync_done_title", "Cloud-Synchronisation"),
                    tr_ui(
                        "settings.cloud_sync_done_msg",
                        "Cloud-Synchronisation erfolgreich abgeschlossen!\n\n"
                        "• Heruntergeladen (Cloud → Lokal): {pulled}\n"
                        "• Hochgeladen (Lokal → Cloud): {pushed}\n"
                        "• Migriert: {migrated}",
                        pulled=pulled,
                        pushed=pushed,
                        migrated=migrated,
                    ),
                )
        finally:
            self.btn_sync_now.setText(tr_ui("settings.storage_btn_sync_now", "🔄 Jetzt synchronisieren"))
            self.btn_sync_now.setEnabled(CloudSyncService.is_enabled())

    def open_cloud_sync_folder(self):
        from PyQt6.QtGui import QDesktopServices
        from PyQt6.QtCore import QUrl
        cloud_dir = get_custom_data_dir()
        if cloud_dir and os.path.exists(cloud_dir):
            QDesktopServices.openUrl(QUrl.fromLocalFile(cloud_dir))

    def change_storage_directory(self):
        from opening_fenix.gui.widgets.cloud_sync_widgets import (
            CloudFolderSetupDialog,
            run_sync_with_progress,
            CloudSyncConflictDialog,
        )
        from opening_fenix.core.services.cloud_sync_service import CloudSyncService
        from opening_fenix.core.services.cloud_sync_manager import CloudSyncManager

        dlg = CloudFolderSetupDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.selected_folder:
            return
        selected_dir = os.path.abspath(dlg.selected_folder.strip())
        if get_custom_data_dir() and os.path.normcase(selected_dir) == os.path.normcase(os.path.abspath(get_custom_data_dir())):
            return

        prev_local_dir = get_user_dir()
        set_custom_data_dir(selected_dir)
        new_local_dir = get_user_dir()

        # Copy existing local repertoires & profiles into local_workspace before initial sync
        if os.path.normcase(os.path.abspath(prev_local_dir)) != os.path.normcase(os.path.abspath(new_local_dir)):
            migrate_user_data(prev_local_dir, new_local_dir)

        CloudSyncService.acquire_session_lock(selected_dir)
        summary = run_sync_with_progress(
            direction="both",
            title=tr_ui("settings.cloud_sync_done_title", "Cloud-Synchronisation"),
            subtitle=tr_ui("cloud_sync.setup_syncing_subtitle", "Lade Repertoires & Profile aus dem Cloud-Ordner..."),
            parent=self,
        )
        CloudSyncManager.instance().start_heartbeat()
        CloudSyncManager.instance().refresh_status()

        if summary.get("conflicts") or summary.get("provider_conflict_files"):
            CloudSyncConflictDialog(
                conflicts=summary.get("conflicts"),
                merged_profiles=summary.get("merged_profiles"),
                provider_conflict_files=summary.get("provider_conflict_files"),
                parent=self,
            ).exec()

        self._refresh_cloud_storage_ui()
        self.populate_active_repo_dropdown()
        self.refresh_trainer_repertoire_cards()
        self._prompt_storage_restart(selected_dir)

    def reset_storage_directory(self):
        from opening_fenix.core.services.cloud_sync_service import CloudSyncService
        from opening_fenix.core.services.cloud_sync_manager import CloudSyncManager
        if not CloudSyncService.is_configured():
            return
        if QMessageBox.question(self, tr_ui("settings.storage_reset_confirm_title", "Cloud-Sync trennen?"),
            tr_ui("settings.storage_reset_confirm_msg", "Möchtest du die Cloud-Synchronisation trennen und nur noch lokal auf diesem Gerät speichern?\n(Deine lokalen Repertoires und Profile bleiben vollständig erhalten.)"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            CloudSyncService.release_session_lock()
            set_custom_data_dir(None)
            CloudSyncManager.instance().refresh_status()
            new_path = get_user_dir()
            self._refresh_cloud_storage_ui()
            self.populate_active_repo_dropdown()
            self.refresh_trainer_repertoire_cards()
            self._prompt_storage_restart(new_path)

    def _prompt_storage_restart(self, new_path: str):
        if hasattr(self, "btn_restart_storage"):
            self.btn_restart_storage.setVisible(True)
        msg_box = QMessageBox(self)
        msg_box.setIcon(QMessageBox.Icon.Information)
        msg_box.setWindowTitle(tr_ui("settings.storage_success_title", "Speicherort geändert"))
        msg_box.setText(tr_ui(
            "settings.storage_success_msg",
            "Speicherort erfolgreich geändert:\n{path}\nBitte starte die Anwendung neu, damit alle Datenbanken aktiv übernommen werden.",
            path=new_path
        ))
        btn_restart = msg_box.addButton(tr_ui("settings.btn_restart_now", "Jetzt neu starten"), QMessageBox.ButtonRole.AcceptRole)
        msg_box.addButton(tr_ui("settings.btn_restart_later", "Später"), QMessageBox.ButtonRole.RejectRole)
        msg_box.setDefaultButton(btn_restart)
        msg_box.exec()
        if msg_box.clickedButton() == btn_restart:
            self.restart_application()

    def open_repertoires_folder(self):
        from PyQt6.QtGui import QDesktopServices
        from PyQt6.QtCore import QUrl
        p = os.path.join(get_user_dir(), "repertoires")
        os.makedirs(p, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(p))

    def open_profiles_folder(self):
        from PyQt6.QtGui import QDesktopServices
        from PyQt6.QtCore import QUrl
        p = os.path.join(get_user_dir(), "profiles")
        os.makedirs(p, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(p))

    # ─── PAGE 1.4: Software Updates (Global) ────────────────────────────────

    def init_page_updates(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(18))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.nav_updates", "🔄 Software-Updates"),
            tr_ui("settings.updates_page_sub", "Prüfe auf neue Versionen und verwalte automatische Update-Benachrichtigungen."),
            badge_text=f"v{APP_VERSION}"
        ))

        g_updates = QGroupBox(tr_widget("settings.update_title", "🔄 Versionsstatus & Update-Prüfung"))
        v_updates = QVBoxLayout(g_updates)
        v_updates.setSpacing(0)

        self.lbl_current_version = QLabel(f"v{APP_VERSION}")
        self.lbl_current_version.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #cbd5e1;
            border-radius: {scale(8)}px;
            padding: {scale(4)}px {scale(12)}px;
            font-weight: 800;
            font-size: {scale(13)}px;
        """)
        v_updates.addWidget(self._make_hairline_row(
            tr_ui("settings.current_version_label", "Installierte Version:"),
            tr_ui("settings.current_version_sub", "Aktuell ausgeführte Programmversion von Opening Fenix."),
            self.lbl_current_version
        ))

        from opening_fenix.core.utils import is_store_version
        if is_store_version():
            lbl_store_status = QLabel(tr_ui("settings.store_updates_badge", "Automatisch (Microsoft Store)"))
            lbl_store_status.setStyleSheet(f"""
                background-color: #ecfdf5;
                color: #065f46;
                border: 1px solid #a7f3d0;
                border-radius: {scale(8)}px;
                padding: {scale(4)}px {scale(12)}px;
                font-weight: 700;
                font-size: {scale(13)}px;
            """)
            v_updates.addWidget(self._make_hairline_row(
                tr_ui("settings.store_updates_row_title", "Microsoft Store Updates:"),
                tr_ui("settings.store_updates_row_sub", "Updates für Opening Fenix Chess werden automatisch über den Microsoft Store installiert."),
                lbl_store_status
            ))

            btn_open_store = QPushButton(tr_widget("settings.btn_open_ms_store", "🏪 Im Microsoft Store öffnen"))
            def _open_ms_store():
                from PyQt6.QtGui import QDesktopServices
                from PyQt6.QtCore import QUrl
                QDesktopServices.openUrl(QUrl("ms-windows-store://pdp/?ProductId=9MVN5X4QZ1KL"))
            btn_open_store.clicked.connect(_open_ms_store)
            v_updates.addWidget(self._make_hairline_row(
                tr_ui("settings.store_open_row_title", "Microsoft Store:"),
                tr_ui("settings.store_open_row_sub", "Öffne die App-Seite im Microsoft Store, um manuell nach Updates zu suchen."),
                btn_open_store,
                is_last=True
            ))

            layout.addWidget(g_updates)
            layout.addStretch()
            return

        self.lbl_last_check = QLabel("-")
        self.lbl_last_check.setStyleSheet(f"font-weight: 600; color: #334155; font-size: {scale(13)}px;")
        v_updates.addWidget(self._make_hairline_row(
            tr_ui("settings.last_check_label", "Letzte Prüfung:"),
            tr_ui("settings.last_check_sub", "Zeitpunkt der letzten Verbindung mit dem GitHub Release-Server."),
            self.lbl_last_check
        ))

        chk_auto = QCheckBox(tr_widget("settings.auto_check_updates", "Bei Start nach Update suchen"))
        chk_auto.setChecked(self.get_config().get("auto_check_updates", True))
        chk_auto.toggled.connect(lambda c: self.set_setting("auto_check_updates", c))
        v_updates.addWidget(self._make_hairline_row(
            tr_ui("settings.auto_check_row_title", "Automatische Update-Prüfung:"),
            tr_ui("settings.auto_check_row_sub", "Beim Programmstart im Hintergrund nach neuen Versionen suchen."),
            chk_auto
        ))

        self.btn_manual_update = QPushButton(tr_widget("settings.btn_check_updates_now", "🔄 Jetzt nach Updates suchen"))
        self.btn_manual_update.clicked.connect(self.run_manual_update_check)
        v_updates.addWidget(self._make_hairline_row(
            tr_ui("settings.manual_check_row_title", "Manuelle Prüfung:"),
            tr_ui("settings.manual_check_row_sub", "Sofort prüfen, ob ein neues Release auf GitHub verfügbar ist."),
            self.btn_manual_update,
            is_last=True
        ))

        layout.addWidget(g_updates)
        layout.addStretch()

        try: update_signals.check_completed.connect(self.refresh_update_info)
        except: pass
        self.refresh_update_info()

    def refresh_update_info(self, timestamp=None):
        if not timestamp or not isinstance(timestamp, str):
            timestamp = get_last_update_check_time()
        if hasattr(self, 'lbl_last_check') and self.lbl_last_check:
            self.lbl_last_check.setText(str(timestamp) if timestamp else tr_ui("settings.update_never", "Noch nie"))

    def run_manual_update_check(self):
        self.btn_manual_update.setEnabled(False)
        self.btn_manual_update.setText(tr_widget("settings.checking_updates", "Suche läuft..."))
        self.update_worker = UpdateCheckWorker(manual=True, parent=self)
        self.update_worker.update_found.connect(lambda r: (self.refresh_update_info(), self.btn_manual_update.setEnabled(True), self.btn_manual_update.setText(tr_widget("settings.btn_check_updates_now", "🔄 Jetzt nach Updates suchen")), UpdateDialog(r, self).exec()))
        self.update_worker.no_update_found.connect(lambda: (self.refresh_update_info(), self.btn_manual_update.setEnabled(True), self.btn_manual_update.setText(tr_widget("settings.btn_check_updates_now", "🔄 Jetzt nach Updates suchen")), QMessageBox.information(self, tr_ui("settings.no_update_title", "Auf dem neuesten Stand"), tr_ui("settings.no_update_msg", "Du nutzt bereits die aktuellste Version ({version}).", version=APP_VERSION))))
        self.update_worker.check_error.connect(lambda err: (self.refresh_update_info(), self.btn_manual_update.setEnabled(True), self.btn_manual_update.setText(tr_widget("settings.btn_check_updates_now", "🔄 Jetzt nach Updates suchen")), QMessageBox.warning(self, tr_ui("settings.update_error_title", "Fehler bei Update-Prüfung"), str(err))))
        self.update_worker.start()

    # ─── PAGE 2.1 & 2.2: Help & About ───────────────────────────────────────

    def init_page_faq(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(16))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings_faq.title", "📖 Häufig gestellte Fragen (FAQ)"),
            tr_ui("settings_faq.subtitle", "Antworten auf die wichtigsten Fragen zu Spaced Repetition, Leveln, Engine-Analyse und Lichess-Import.")
        ))

        from opening_fenix.gui.dialogs.faq_dialog import FAQItem, get_faq_items
        scroll = QScrollArea()
        scroll.setObjectName("FaqScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea#FaqScroll { background: transparent; border: none; }")
        scroll.viewport().setStyleSheet("background: transparent;")
        c_w = QWidget()
        c_w.setObjectName("FaqScrollContent")
        c_w.setStyleSheet("QWidget#FaqScrollContent { background: transparent; }")
        c_lay = QVBoxLayout(c_w)
        c_lay.setContentsMargins(0, 0, scale(10), 0)
        c_lay.setSpacing(scale(10))
        for q, a in get_faq_items():
            c_lay.addWidget(FAQItem(q, a))
        c_lay.addStretch()
        scroll.setWidget(c_w)
        c_w.setAutoFillBackground(False)
        layout.addWidget(scroll, 1)

    def init_page_about(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(18))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.nav_about", "ℹ️ Über Opening-Fenix"),
            tr_ui("settings.about_page_sub", "Projektinformationen, Lizenz und Community-Links."),
            badge_text=f"v{APP_VERSION}"
        ))

        card = QFrame()
        card.setObjectName("AboutCard")
        card.setStyleSheet(f"QFrame#AboutCard {{ background: #ffffff; border: 1px solid #e2e8f0; border-radius: {scale(12)}px; }}")
        v_card = QVBoxLayout(card)
        v_card.setContentsMargins(scale(24), scale(22), scale(24), scale(22))
        v_card.setSpacing(scale(12))

        lbl_h = QLabel(f"Opening Fenix v{APP_VERSION}")
        lbl_h.setStyleSheet(f"font-size: {scale(22)}px; font-weight: 900; color: {COLORS['burnt_orange']}; border: none;")
        v_card.addWidget(lbl_h)

        lbl_desc = QLabel(tr_ui("settings.about_desc", "Schach-Eröffnungs-Trainer & Repertoire-Manager mit Leitner Spaced-Repetition System (SRS), Lichess Master-Datenbank und Stockfish-Integration."))
        lbl_desc.setWordWrap(True)
        lbl_desc.setStyleSheet(f"font-size: {scale(13)}px; color: #334155; border: none;")
        v_card.addWidget(lbl_desc)

        lbl_author = QLabel(tr_ui("settings.about_author", "Entwickelt von Felix. Open Source & frei für die Community."))
        lbl_author.setStyleSheet(f"color: #64748b; font-size: {scale(12)}px; border: none;")
        v_card.addWidget(lbl_author)

        lbl_notice = QLabel(
            tr_ui(
                "settings.about_notice",
                "<b>Opening Fenix is free, open-source software available for free at "
                "<a href='https://github.com/Takais-Chess/Opening-Fenix' style='color: #d35400;'>github.com/Takais-Chess/Opening-Fenix</a></b><br>"
                "<span style='color: #64748b; font-size: {size}px;'>Licensed under the GNU General Public License v3.0 (GPLv3).</span>",
                size=scale(12)
            )
        )
        lbl_notice.setOpenExternalLinks(True)
        lbl_notice.setWordWrap(True)
        lbl_notice.setStyleSheet(f"font-size: {scale(13)}px; margin-top: {scale(6)}px; border: none;")
        v_card.addWidget(lbl_notice)

        layout.addWidget(card)
        layout.addStretch()

    # ─── PAGE 3.1: Repertoire Configuration (Trainer) ───────────────────────

    def init_page_trainer_repos(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(16))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.nav_trainer_repos", "📚 Repertoire-Konfiguration"),
            tr_ui("settings.trainer_repos_page_sub", "Aktiviere deine Trainings-Kurse, wähle das aktive Ziel-Level pro Kurs und prüfe detaillierte Repertoire-Statistiken."),
            badge_text=tr_ui("settings.badge_trainer_repos", "🎯 Trainer · Kurse")
        ))

        # Repertoire-Cards Bereich mit weißem Hintergrund
        g_cards = QGroupBox(tr_widget("settings.repo_selection_title", "📂 Repertoire Auswahl & Status"))
        v_cards = QVBoxLayout(g_cards)
        v_cards.setContentsMargins(scale(12), scale(12), scale(12), scale(12))
        v_cards.setSpacing(0)
        
        self.scroll_trainer_cards = QScrollArea()
        self.scroll_trainer_cards.setObjectName("TrainerCardsScroll")
        self.scroll_trainer_cards.setWidgetResizable(True)
        # Height sized to accommodate 2.5 rows of extended repertoire cards
        self.scroll_trainer_cards.setMinimumHeight(scale(450))
        self.scroll_trainer_cards.setMaximumHeight(scale(460))
        self.scroll_trainer_cards.viewport().setObjectName("qt_scrollarea_viewport")
        self.scroll_cards = self.scroll_trainer_cards

        self.trainer_cards_container = QWidget()
        self.trainer_cards_container.setObjectName("TrainerCardsContainer")
        self.trainer_cards_layout = QGridLayout(self.trainer_cards_container)
        self.trainer_cards_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.trainer_cards_layout.setContentsMargins(scale(4), scale(4), scale(4), scale(4))
        self.trainer_cards_layout.setSpacing(scale(10))
        self.card_layout = self.trainer_cards_layout
        self.card_container = self.trainer_cards_container

        self.refresh_trainer_repertoire_cards()
        self._trainer_cards_dirty = False

        self.scroll_trainer_cards.setWidget(self.trainer_cards_container)
        self.scroll_trainer_cards.viewport().installEventFilter(self)
        v_cards.addWidget(self.scroll_trainer_cards)
        layout.addWidget(g_cards)

        # Repertoire Informationen (Vollständige Anzeige mit Cover, Farbe, Elo, Kommentaren, Levels & Beschreibung)
        self.grp_trainer_details = QGroupBox(tr_widget("settings.repo_info_title", "ℹ️ Repertoire Informationen"))
        self.grp_trainer_details.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.MinimumExpanding)
        self.grp_info = self.grp_trainer_details
        info_outer_layout = QVBoxLayout(self.grp_trainer_details)
        info_outer_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        info_outer_layout.setContentsMargins(scale(16), scale(14), scale(16), scale(14))
        info_outer_layout.setSpacing(0)

        # Empty State Placeholder
        self.info_empty_widget = QWidget()
        empty_layout = QVBoxLayout(self.info_empty_widget)
        empty_layout.setContentsMargins(scale(10), scale(20), scale(10), scale(20))
        empty_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_info_empty = QLabel(tr_ui("settings.select_repo_to_show_data", "Wähle ein Repertoire aus, um Daten anzuzeigen"))
        self.lbl_info_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_info_empty.setStyleSheet(f"color: #64748b; font-size: {scale(13)}px; font-weight: 600; font-style: italic; background: transparent;")
        empty_layout.addWidget(self.lbl_info_empty)
        info_outer_layout.addWidget(self.info_empty_widget)

        # Full Content Widget
        self.info_content_widget = QWidget()
        info_main_layout = QHBoxLayout(self.info_content_widget)
        info_main_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        info_main_layout.setContentsMargins(0, 0, 0, 0)
        info_main_layout.setSpacing(scale(24))

        # Linke Spalte (Cover, Name, Farbe, Meta Pill [Datenbank Elo, Kommentare], Level-Liste)
        left_col_widget = QWidget()
        left_col_widget.setFixedWidth(scale(180))
        left_col = QVBoxLayout(left_col_widget)
        left_col.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(scale(8))

        self.lbl_info_cover = QLabel()
        self.lbl_info_cover.setFixedSize(scale(180), scale(180))
        self.lbl_info_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left_col.addWidget(self.lbl_info_cover)

        self.lbl_trainer_repo_name = QLabel("-")
        self.lbl_trainer_repo_name.setWordWrap(True)
        self.lbl_trainer_repo_name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_trainer_repo_name.setStyleSheet(f"font-weight: 800; font-size: {scale(15)}px; color: #0f172a;")
        self.lbl_name = self.lbl_trainer_repo_name
        left_col.addWidget(self.lbl_trainer_repo_name)

        self.lbl_color = QLabel("-")
        self.lbl_color.setWordWrap(True)
        self.lbl_color.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left_col.addWidget(self.lbl_color)

        self.meta_pill = QFrame()
        self.meta_pill.setStyleSheet(f"background: #f8fafc; border: 1px solid #e2e8f0; border-radius: {scale(10)}px;")
        meta_lay = QVBoxLayout(self.meta_pill)
        meta_lay.setContentsMargins(scale(10), scale(8), scale(10), scale(8))
        meta_lay.setSpacing(scale(4))

        self.lbl_db_info = QLabel("-")
        self.lbl_db_info.setWordWrap(True)
        self.lbl_db_info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_db_info.setStyleSheet(f"color: #334155; font-size: {scale(11)}px; font-weight: 700; background: transparent; border: none;")

        self.lbl_comment_stats = QLabel("-")
        self.lbl_comment_stats.setWordWrap(True)
        self.lbl_comment_stats.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_comment_stats.setStyleSheet(f"color: #334155; font-size: {scale(11)}px; font-weight: 700; background: transparent; border: none;")

        meta_lay.addWidget(self.lbl_db_info)
        meta_lay.addWidget(self.lbl_comment_stats)
        left_col.addWidget(self.meta_pill)

        self.lbl_levels = QLabel("-")
        self.levels_container = QWidget()
        self.levels_layout = QVBoxLayout(self.levels_container)
        self.levels_layout.setContentsMargins(0, 0, 0, 0)
        self.levels_layout.setSpacing(scale(6))
        left_col.addWidget(self.levels_container)

        self.lbl_depth = QLabel("-")
        self.lbl_moves = QLabel("-")
        self.lbl_depth.hide()
        self.lbl_moves.hide()

        left_col.addStretch(1)

        info_main_layout.addWidget(left_col_widget, 0)

        # Rechte Spalte (Beschreibung - lesbar und rahmenlos)
        self.txt_trainer_description = QTextEdit()
        self.txt_trainer_description.setReadOnly(True)
        self.txt_trainer_description.setPlaceholderText(tr_ui("settings.no_description", "Keine Beschreibung vorhanden."))
        self.txt_trainer_description.setStyleSheet(
            f"background: #f8fafc; border: 1px solid #f1f5f9; border-radius: {scale(8)}px; padding: {scale(12)}px; font-size: {scale(13)}px; color: #334155; line-height: 1.45;"
        )
        self.txt_trainer_description.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        info_main_layout.addWidget(self.txt_trainer_description, 1)

        info_outer_layout.addWidget(self.info_content_widget)
        layout.addWidget(self.grp_trainer_details)

        # Gefahrenzone (Scannable 2-Column Row)
        g_danger = QGroupBox(tr_widget("settings.danger_title", "⚠️ Gefahrenzone"))
        v_danger = QVBoxLayout(g_danger)
        v_danger.setSpacing(0)

        self.btn_reset_trainer_progress = QPushButton(tr_widget("settings.danger_btn", "🗑️ Trainingsfortschritt zurücksetzen"))
        self.btn_reset_trainer_progress.setProperty("class", "Danger")
        self.btn_reset_trainer_progress.clicked.connect(self.reset_trainer_repo_progress)
        self.btn_reset = self.btn_reset_trainer_progress

        v_danger.addWidget(self._make_hairline_row(
            tr_ui("settings.danger_row_title", "Trainingsfortschritt zurücksetzen:"),
            tr_ui("settings.danger_desc", "Das Zurücksetzen löscht deinen gesamten Trainingsfortschritt für dieses Repertoire."),
            self.btn_reset_trainer_progress,
            is_last=True
        ))
        layout.addWidget(g_danger)

        # Initial-Auswahl: Aktives Repertoire oder None
        active_repo = None
        if self.main_window and hasattr(self.main_window, 'repertoire_manager'):
            active_repo = getattr(self.main_window.repertoire_manager, 'active_repertoire_name', None)
        if active_repo:
            self.on_trainer_repo_selected(active_repo)
        else:
            self.on_trainer_repo_selected(None)

        layout.addStretch()

    def refresh_trainer_repertoire_cards(self):
        if hasattr(self, "page_trainer_repos") and not self._is_page_built(self.page_trainer_repos):
            self._ensure_page_built(self.page_trainer_repos)
            return
        try:
            repos = RepertoireService().get_all_repertoires()
        except OSError:
            repos = []
        active_repos = []
        inactive_repos = []
        tm = getattr(self.main_window, 'training_manager', None)
        if tm is not None and hasattr(tm, '_get_all_user_settings_map'):
            try:
                tm._all_user_settings_cache = None
                tm._get_all_user_settings_map()
            except Exception:
                pass
        visibility_map = {}
        for r_name in repos:
            is_active = tm.is_repo_visible(r_name) if (tm and hasattr(tm, 'is_repo_visible')) else True
            visibility_map[r_name] = is_active
            if is_active:
                active_repos.append(r_name)
            else:
                inactive_repos.append(r_name)
                
        sorted_repos = sorted(active_repos) + sorted(inactive_repos)

        # Check if existing cards can be reused in-place (even when order changes after toggle)
        existing_cards_map: Dict[str, RepertoireConfigCard] = {}
        existing_names = []
        for i in range(self.trainer_cards_layout.count()):
            it = self.trainer_cards_layout.itemAt(i)
            if it and it.widget() and isinstance(it.widget(), RepertoireConfigCard):
                w = it.widget()
                existing_cards_map[w.repo_name] = w
                existing_names.append(w.repo_name)

        if existing_names == sorted_repos:
            # Exact order match! Update state in-place without layout changes
            for card in existing_cards_map.values():
                self._sync_trainer_card_state(card, visibility_map.get(card.repo_name, True))
            self.trainer_cards_layout.invalidate()
            self.trainer_cards_container.updateGeometry()
            return

        self.trainer_cards_container.setUpdatesEnabled(False)
        try:
            if existing_cards_map and set(existing_names) == set(sorted_repos):
                # Same set of repos, just reordered (e.g. after toggling active/inactive)
                for card in existing_cards_map.values():
                    self.trainer_cards_layout.removeWidget(card)
                cols = getattr(self, '_current_cols', 3)
                for idx, r_name in enumerate(sorted_repos):
                    card = existing_cards_map[r_name]
                    self._sync_trainer_card_state(card, visibility_map.get(r_name, True))
                    self.trainer_cards_layout.addWidget(card, idx // cols, idx % cols, Qt.AlignmentFlag.AlignTop)
                self.trainer_cards_layout.invalidate()
                self.trainer_cards_container.updateGeometry()
                return

            while self.trainer_cards_layout.count():
                item = self.trainer_cards_layout.takeAt(0)
                if item.widget(): item.widget().deleteLater()

            # Compute column count upfront based on viewport width
            width = self.scroll_trainer_cards.viewport().width() if 'scroll_trainer_cards' in self.__dict__ else 0
            card_min_width = scale(250)
            spacing = scale(8)
            margins = self.trainer_cards_layout.contentsMargins()
            avail_width = width - (margins.left() + margins.right()) - scale(8)
            cols = max(1, avail_width // (card_min_width + spacing)) if width > 10 else 3
            self._current_cols = cols

            for c in range(max(cols, 10)):
                self.trainer_cards_layout.setColumnStretch(c, 1 if c < cols else 0)

            for idx, r_name in enumerate(sorted_repos):
                is_active = visibility_map.get(r_name, True)
                card = RepertoireConfigCard(r_name, is_active, self)
                card.clicked.connect(lambda n=r_name: self.on_trainer_repo_selected(n))
                r = idx // cols
                c = idx % cols
                self.trainer_cards_layout.addWidget(card, r, c, Qt.AlignmentFlag.AlignTop)
        finally:
            self.trainer_cards_container.setUpdatesEnabled(True)

    def _sync_trainer_card_state(self, card: RepertoireConfigCard, is_active: bool):
        if card.is_active != is_active:
            card.is_active = is_active
            card.btn_toggle.blockSignals(True)
            card.btn_toggle.setChecked(is_active)
            card.btn_toggle.blockSignals(False)
            card.lbl_elo.setVisible(is_active)
            card.combo_level.setVisible(is_active)
            card.combo_lang.setVisible(is_active)
            if is_active:
                card.populate_levels()
                card.populate_comment_languages()
                card.populate_priority_elos()
            card._apply_prio_elo_visibility()
            card._apply_active_card_height()
            card._last_title_font_key = None
            card.adjust_title_font()
        elif is_active:
            # Refresh Elo list in-place in case a new Elo was imported while the dialog stayed open
            card.populate_priority_elos()
            card._apply_prio_elo_visibility()
            card._apply_active_card_height()
        card.update_style()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Resize:
            scroll_tc = self.__dict__.get("scroll_trainer_cards")
            if scroll_tc is not None and obj == scroll_tc.viewport():
                if not getattr(self, "_trainer_cards_rearrange_pending", False):
                    self._trainer_cards_rearrange_pending = True
                    QTimer.singleShot(0, self._run_deferred_trainer_cards_rearrange)
            elif obj == self.__dict__.get("levels_container"):
                if not getattr(self, "_levels_rearrange_pending", False):
                    self._levels_rearrange_pending = True
                    QTimer.singleShot(0, self._run_deferred_levels_rearrange)
        return False

    def _run_deferred_trainer_cards_rearrange(self):
        self._trainer_cards_rearrange_pending = False
        if not sip.isdeleted(self):
            self.rearrange_trainer_cards_grid()

    def _run_deferred_levels_rearrange(self):
        self._levels_rearrange_pending = False
        if not sip.isdeleted(self):
            self.rearrange_levels_grid()

    def rearrange_trainer_cards_grid(self):
        if getattr(self, "_rearranging_trainer_cards", False):
            return
        if "scroll_trainer_cards" not in self.__dict__ or "trainer_cards_layout" not in self.__dict__:
            return

        # Use outer scroll area width minus fixed scrollbar allowance so column count
        # cannot oscillate when the vertical scrollbar toggles visibility.
        outer_w = self.scroll_trainer_cards.width()
        width = outer_w - scale(18) if outer_w > scale(30) else self.scroll_trainer_cards.viewport().width()
        if width <= 10:
            return

        card_min_width = scale(250)
        spacing = scale(8)
        margins = self.trainer_cards_layout.contentsMargins()
        avail_width = width - (margins.left() + margins.right()) - scale(8)

        cols = max(1, avail_width // (card_min_width + spacing))

        if hasattr(self, "_current_cols") and self._current_cols == cols:
            return
        self._current_cols = cols

        self._rearranging_trainer_cards = True
        try:
            cards = []
            for i in range(self.trainer_cards_layout.count()):
                item = self.trainer_cards_layout.itemAt(i)
                if item and item.widget():
                    cards.append(item.widget())

            for card in cards:
                self.trainer_cards_layout.removeWidget(card)

            for c in range(max(cols, 10)):
                self.trainer_cards_layout.setColumnStretch(c, 1 if c < cols else 0)

            for idx, card in enumerate(cards):
                r = idx // cols
                c = idx % cols
                self.trainer_cards_layout.addWidget(card, r, c, Qt.AlignmentFlag.AlignTop)
        finally:
            self._rearranging_trainer_cards = False

    def rearrange_levels_grid(self):
        if getattr(self, "_rearranging_levels", False):
            return
        if not hasattr(self, "level_pills") or not self.level_pills or "levels_layout" not in self.__dict__:
            return
        container = self.__dict__.get("levels_container")
        cur_w = container.width() if container is not None else 0
        if getattr(self, "_last_levels_container_w", None) == cur_w:
            return
        self._last_levels_container_w = cur_w
        self._rearranging_levels = True
        try:
            for pill in self.level_pills:
                self.levels_layout.removeWidget(pill)
            for pill in self.level_pills:
                self.levels_layout.addWidget(pill)
        finally:
            self._rearranging_levels = False

    def start_loading_animation(self):
        if not getattr(self, 'loading_timer', None):
            self.loading_timer = QTimer(self)
            self.loading_timer.timeout.connect(self.update_loading_dots)
        self.loading_timer.start(500)
        self.loading_dots = 0

    def _check_stop_loading_timer(self):
        trainer_running = getattr(self, 'stats_loader', None) and self.stats_loader.isRunning()
        creator_running = getattr(self, 'creator_stats_loader', None) and self.creator_stats_loader.isRunning()
        maintenance_running = getattr(self, 'stats_worker', None) and self.stats_worker.isRunning()
        m_thread_running = getattr(self, 'm_thread', None) and self.m_thread.isRunning()
        if not trainer_running and not creator_running and not maintenance_running and not m_thread_running:
            if hasattr(self, 'loading_timer') and self.loading_timer:
                try: self.loading_timer.stop()
                except Exception: pass

    def update_loading_dots(self):
        self.loading_dots = (getattr(self, 'loading_dots', 0) + 1) % 4
        dots = "." * self.loading_dots
        text = f"Laden{dots}"
        
        d = self.__dict__
        labels = [d.get('lbl_db_info'), d.get('lbl_levels'),
                  d.get('lbl_cr_ana_status'), d.get('lbl_cr_db_cov'),
                  d.get('lbl_cr_comment_stats')]
        for lbl in labels:
            if lbl and not sip.isdeleted(lbl) and "Laden" in lbl.text():
                lbl.setText(text)

        lbl_m_ov = d.get('lbl_m_overall')
        if lbl_m_ov and not sip.isdeleted(lbl_m_ov):
            cur = lbl_m_ov.text()
            if "Wartung wird gestoppt" in cur:
                lbl_m_ov.setText(f"Wartung wird gestoppt{dots}")

        m_tbl = d.get('main_table')
        if m_tbl and not sip.isdeleted(m_tbl):
            for r in range(m_tbl.rowCount()):
                it_elo = m_tbl.item(r, 2)
                if it_elo and "Laden" in it_elo.text():
                    it_elo.setText(text)

                cell_a = self._get_row_dual_cell(r, 3)
                if cell_a and not sip.isdeleted(cell_a):
                    if not cell_a.label.isHidden() and "Laden" in cell_a.label.text():
                        cell_a.update_loading_text(text)
                    elif not cell_a.progress_bar.isHidden():
                        cell_a.update_heartbeat(dots)

                cell_c = self._get_row_dual_cell(r, 4)
                if cell_c and not sip.isdeleted(cell_c):
                    if not cell_c.label.isHidden() and "Laden" in cell_c.label.text():
                        cell_c.update_loading_text(text)
                    elif not cell_c.progress_bar.isHidden():
                        cell_c.update_heartbeat(dots)

    def _cancel_worker_async(self, attr_name: str):
        """Disconnects and interrupts a background QThread without blocking the GUI thread."""
        worker = getattr(self, attr_name, None)
        if not worker:
            return
        setattr(self, attr_name, None)
        try:
            worker.stats_ready.disconnect()
        except Exception:
            pass
        if worker.isRunning():
            worker.requestInterruption()
            if worker not in _detached_threads_keepalive:
                _detached_threads_keepalive.append(worker)
                worker.finished.connect(
                    lambda obj=worker: _detached_threads_keepalive.remove(obj) if obj in _detached_threads_keepalive else None
                )

    def on_trainer_repo_selected(self, repo_name):
        if hasattr(self, "page_trainer_repos") and not self._is_page_built(self.page_trainer_repos):
            self._ensure_page_built(self.page_trainer_repos)
        self.selected_trainer_repo = repo_name
        self.selected_repo = repo_name
        if not repo_name:
            if hasattr(self, 'info_empty_widget'): self.info_empty_widget.show()
            if hasattr(self, 'info_content_widget'): self.info_content_widget.hide()
            if hasattr(self, 'btn_reset'): self.btn_reset.setEnabled(False)
            self.update_trainer_card_selection_highlights()
            return

        if hasattr(self, 'info_empty_widget'): self.info_empty_widget.hide()
        if hasattr(self, 'info_content_widget'): self.info_content_widget.show()
        if hasattr(self, 'btn_reset'): self.btn_reset.setEnabled(True)
        self.update_trainer_card_selection_highlights()

        # Stop existing loader asynchronously without blocking GUI thread
        self._cancel_worker_async("stats_loader")

        # Fast Load metadata via direct sqlite query without heavy DatabaseManager overhead
        meta = get_repertoire_meta_fast(repo_name)
        display_name = meta.get('name', repo_name) or repo_name
        color = meta.get('color', 'w') or 'w'
        description = meta.get('description', '') or ''

        if hasattr(self, 'lbl_trainer_repo_name'):
            self.lbl_trainer_repo_name.setText(display_name)
        if hasattr(self, 'lbl_name'):
            self.lbl_name.setText(display_name)

        if hasattr(self, 'lbl_comment_stats'):
            self.lbl_comment_stats.setText(tr_ui("settings.comments_format", "💬 Kommentare: {stats}", stats=tr_ui("settings.loading_text", "Laden...")))
        
        if hasattr(self, 'lbl_color'):
            if color == 'w':
                self.lbl_color.setText(tr_ui("settings.repo_color_white", "Weiß ♙"))
            else:
                self.lbl_color.setText(tr_ui("settings.repo_color_black", "Schwarz ♟️"))
            self.lbl_color.setStyleSheet(
                f"padding: {scale(4)}px {scale(8)}px; border-radius: {scale(10)}px; background: white; color: #0f172a; font-size: {scale(11)}px; font-weight: bold; border: 1px solid #e2e8f0;"
            )
            
        if hasattr(self, 'txt_trainer_description'):
            self.txt_trainer_description.setPlainText(description)
        if hasattr(self, 'lbl_db_info'):
            self.lbl_db_info.setText(tr_ui("settings.db_loading", "📚 Datenbank: Laden..."))

        # Load cover image (cached)
        from opening_fenix.creator.repo_selection_dialog import get_repertoire_cover_path
        if hasattr(self, 'lbl_info_cover'):
            cover_path = get_repertoire_cover_path(repo_name)
            pix = get_cached_scaled_pixmap(cover_path, scale(180), scale(180))
            self.lbl_info_cover.setPixmap(pix)
            self.lbl_info_cover.setStyleSheet("border: 1px solid #e2e8f0; border-radius: 8px; background: white;")

        # Clear levels and set loading
        self.level_pills = []
        if hasattr(self, 'levels_layout'):
            while self.levels_layout.count():
                item = self.levels_layout.takeAt(0)
                if item.widget(): item.widget().deleteLater()
            self.lbl_levels = QLabel(tr_ui("settings.loading_text", "Laden..."))
            self.lbl_levels.setStyleSheet(f"color: #64748b; font-size: {scale(12)}px;")
            self.levels_layout.addWidget(self.lbl_levels)

        # Start animation and worker
        self.start_loading_animation()
        self.stats_loader = TrainerRepoStatsWorker(self.main_window, repo_name)
        self.stats_loader.stats_ready.connect(self.on_trainer_stats_loaded)
        self.stats_loader.start()

    def on_trainer_stats_loaded(self, info):
        if sip.isdeleted(self): return
        self._check_stop_loading_timer()
        
        # Update name if available
        if "name" in info and hasattr(self, 'lbl_trainer_repo_name'):
            disp_name = info.get("name") or self.selected_trainer_repo
            self.lbl_trainer_repo_name.setText(disp_name)
            if hasattr(self, 'lbl_name'):
                self.lbl_name.setText(disp_name)

        # Update color if available
        if "color" in info and hasattr(self, 'lbl_color'):
            color = info.get("color", "w") or "w"
            if color == 'w':
                self.lbl_color.setText(tr_ui("settings.repo_color_white", "Weiß ♙"))
            else:
                self.lbl_color.setText(tr_ui("settings.repo_color_black", "Schwarz ♟️"))
            self.lbl_color.setStyleSheet(
                f"padding: {scale(4)}px {scale(8)}px; border-radius: {scale(10)}px; background: white; color: #0f172a; font-size: {scale(11)}px; font-weight: bold; border: 1px solid #e2e8f0;"
            )

        # Update description if loaded
        if "description" in info and hasattr(self, 'txt_trainer_description'):
            desc = info.get("description", "") or ""
            self.txt_trainer_description.setPlainText(desc)

        # Update Database Elo rating info
        elo_cat = info.get("elo", "-")
        rating_info = get_elo_display(elo_cat)
        if hasattr(self, 'lbl_db_info'):
            self.lbl_db_info.setText(tr_ui("settings.db_info_format", "📚 Datenbank: {rating_info}", rating_info=rating_info))

        # Update Comment stats if loaded
        if "comment_stats" in info and hasattr(self, 'lbl_comment_stats'):
            comment_stats_str = info["comment_stats"]
            if not comment_stats_str or comment_stats_str in ("Keine Kommentare", "No comments", tr_ui("settings.no_comments", "Keine Kommentare"), tr_ui("repo_settings.no_comments", "Keine Kommentare")):
                stats_display = tr_ui("settings.no_comments", "Keine Kommentare")
            else:
                stats_display = comment_stats_str
            self.lbl_comment_stats.setText(tr_ui("settings.comments_format", "💬 Kommentare: {stats}", stats=stats_display))
        
        # Clear and build levels list as a single combined pill container
        self.level_pills = []
        if hasattr(self, 'levels_layout'):
            while self.levels_layout.count():
                item = self.levels_layout.takeAt(0)
                if item.widget(): item.widget().deleteLater()
                
            lvl_details = info.get("level_details", [])
            if not lvl_details:
                lbl = QLabel("-")
                lbl.setStyleSheet(f"color: #64748b; font-size: {scale(13)}px;")
                self.levels_layout.addWidget(lbl)
            else:
                single_levels_pill = QFrame()
                single_levels_pill.setStyleSheet(f"background: #f8fafc; border: 1px solid #e2e8f0; border-radius: {scale(10)}px;")
                p_lay = QVBoxLayout(single_levels_pill)
                p_lay.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
                p_lay.setContentsMargins(scale(10), scale(8), scale(10), scale(8))
                p_lay.setSpacing(scale(6))

                for ld in lvl_details:
                    moves_val = ld.get('moves')
                    if moves_val is None:
                        moves_val = 0
                    from opening_fenix.core.translation import translator
                    if translator.current_lang == "en":
                        moves_formatted = f"{moves_val:,}"
                    else:
                        moves_formatted = f"{moves_val:,}".replace(",", ".")
                    p_lbl = QLabel(tr_ui("settings.level_pill_format", "Lvl {order}: {name} ({target_elo} Elo) - {moves} Züge", order=ld['order'], name=ld['name'], target_elo=ld['target_elo'], moves=moves_formatted))
                    p_lbl.setStyleSheet(f"color: #334155; font-size: {scale(11)}px; font-weight: 700; background: transparent; border: none;")
                    p_lbl.setWordWrap(True)
                    p_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    p_lay.addWidget(p_lbl)

                self.level_pills = [single_levels_pill]
                self.rearrange_levels_grid()

    def update_trainer_card_selection_highlights(self):
        if not hasattr(self, 'trainer_cards_layout'):
            return
        for i in range(self.trainer_cards_layout.count()):
            it = self.trainer_cards_layout.itemAt(i)
            if it and it.widget() and hasattr(it.widget(), 'update_style'):
                it.widget().update_style()

    def reset_trainer_repo_progress(self):
        if not getattr(self, 'selected_trainer_repo', None):
            return
        if QMessageBox.warning(
            self, tr_ui("settings.reset_title", "Fortschritt zurücksetzen"),
            tr_ui("settings.reset_confirm", "Trainingsfortschritt für '{repo_name}' wirklich löschen?\n\nDies kann nicht rückgängig gemacht werden.", repo_name=self.selected_trainer_repo),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        ) == QMessageBox.StandardButton.Yes:
            if self.main_window and hasattr(self.main_window, 'training_manager'):
                original_repo = getattr(self.main_window.repertoire_manager, 'active_repertoire_name', None) if hasattr(self.main_window, 'repertoire_manager') else None
                if hasattr(self.main_window, 'repertoire_manager') and hasattr(self.main_window.repertoire_manager, 'set_active_repertoire'):
                    self.main_window.repertoire_manager.set_active_repertoire(self.selected_trainer_repo)
                self.main_window.training_manager.reset_repertoire_progress()
                if original_repo and original_repo != self.selected_trainer_repo and hasattr(self.main_window, 'repertoire_manager') and hasattr(self.main_window.repertoire_manager, 'set_active_repertoire'):
                    self.main_window.repertoire_manager.set_active_repertoire(original_repo)
                if hasattr(self.main_window, 'refresh_repertoire_buttons'):
                    self.main_window.refresh_repertoire_buttons()
                if hasattr(self.main_window, '_do_update_stats_display'):
                    self.main_window._do_update_stats_display()
            QMessageBox.information(self, tr_ui("settings.reset_title", "Fortschritt zurücksetzen"), "Trainingsfortschritt erfolgreich zurückgesetzt.")

    # ─── PAGE 3.2: Training Behavior (Trainer) ──────────────────────────────

    def init_page_trainer_behavior(self, page):
        from opening_fenix.core.services.training_service import DEFAULT_BOX_INTERVALS
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(18))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.nav_trainer_behavior", "🎯 Trainingsverhalten"),
            tr_ui("settings.trainer_behavior_page_sub", "Konfiguriere Leitner Spaced-Repetition Intervalle, Alternativ-Zug-Wertung und Sitzungs-Limits."),
            badge_text=tr_ui("settings.badge_trainer_srs", "🎯 Trainer · SRS")
        ))

        # 1. Spaced Repetition Intervals Card
        g_intervals = QGroupBox(tr_widget("settings.intervals_title", "⏳ Wiederholungsintervalle (Spaced Repetition)"))
        v_intervals = QVBoxLayout(g_intervals)
        v_intervals.setSpacing(scale(10))

        self.combo_interval_preset = NoWheelComboBox()
        self.combo_interval_preset.setMinimumWidth(scale(240))
        self.combo_interval_preset.addItem(tr_ui("settings.preset_standard", "Standard (Leitner 7-Box)"), "standard")
        self.combo_interval_preset.addItem(tr_ui("settings.preset_relaxed", "Relaxed (Langzeit)"), "relaxed")
        self.combo_interval_preset.addItem(tr_ui("settings.preset_custom", "Benutzerdefiniert"), "custom")
        curr_pr = self.get_setting("interval_preset", "standard")
        idx_pr = self.combo_interval_preset.findData(curr_pr)
        if idx_pr >= 0: self.combo_interval_preset.setCurrentIndex(idx_pr)

        v_intervals.addWidget(self._make_hairline_row(
            tr_ui("settings.preset_label", "Intervall-Vorlage:"),
            tr_ui("settings.preset_sub", "Bestimmt die Wartezeit pro Leitner-Box (1–7) nach einer richtigen Antwort."),
            self.combo_interval_preset
        ))

        # Custom boxes in clean 2-column pill grid
        self.box_spinboxes = {}
        self.box_unit_combos = {}
        custom_saved = self.get_setting("custom_intervals", {})

        g_boxes = QFrame()
        g_boxes.setStyleSheet(f"""
            QFrame {{
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: {scale(8)}px;
                padding: {scale(8)}px;
            }}
        """)
        grid_boxes = QGridLayout(g_boxes)
        grid_boxes.setSpacing(scale(10))

        unit_labels = {
            "minutes": tr_ui("common.unit_minutes", "Minuten"),
            "hours": tr_ui("common.unit_hours", "Stunden"),
            "days": tr_ui("common.unit_days", "Tage"),
            "months": tr_ui("common.unit_months", "Monate")
        }
        spin_font = QFont(self.font())
        spin_font.setPixelSize(max(12, scale(13)))
        spin_fm = QFontMetrics(spin_font)
        box_spin_w = max(92, scale(96), spin_fm.horizontalAdvance("9999") + max(48, scale(52)))
        max_unit_w = max(spin_fm.horizontalAdvance(lbl) for lbl in unit_labels.values())
        unit_combo_w = max(scale(136), max_unit_w + scale(54))
        for box_num in range(1, 8):
            row = (box_num - 1) // 2
            col_offset = ((box_num - 1) % 2) * 3
            lbl_box = QLabel(f"📦 Box {box_num}:")
            lbl_box.setStyleSheet(f"font-weight: 700; color: #0f172a; font-size: {scale(12)}px; border: none; background: transparent;")
            spin_val = NoWheelSpinBox(); spin_val.setRange(1, 999); spin_val.setFixedWidth(box_spin_w)
            combo_unit = NoWheelComboBox()
            for uk, uv in unit_labels.items(): combo_unit.addItem(uv, uk)
            combo_unit.setFixedWidth(unit_combo_w)

            b_data = custom_saved.get(str(box_num)) or custom_saved.get(box_num)
            if isinstance(b_data, dict): v, u = int(b_data.get("value", 1)), b_data.get("unit", "days")
            else: v, u = DEFAULT_BOX_INTERVALS["standard"].get(box_num, (1, "days"))
            spin_val.setValue(v)
            idx_u = combo_unit.findData(u)
            if idx_u >= 0: combo_unit.setCurrentIndex(idx_u)

            spin_val.valueChanged.connect(self.on_custom_intervals_changed)
            combo_unit.currentIndexChanged.connect(self.on_custom_intervals_changed)
            self.box_spinboxes[box_num] = spin_val
            self.box_unit_combos[box_num] = combo_unit

            self._update_box_unit_labels(box_num)
            spin_val.valueChanged.connect(lambda _v, bn=box_num: self._update_box_unit_labels(bn))

            grid_boxes.addWidget(lbl_box, row, col_offset)
            grid_boxes.addWidget(spin_val, row, col_offset + 1)
            grid_boxes.addWidget(combo_unit, row, col_offset + 2)

        v_intervals.addWidget(g_boxes)
        self.combo_interval_preset.currentIndexChanged.connect(self.on_interval_preset_changed)
        self.update_interval_inputs_state()
        layout.addWidget(g_intervals)

        # 2. Alternative Good Moves & Queue Priority Card
        g_alt = QGroupBox(tr_widget("settings.alt_moves_title", "🔀 Alternative Züge & Priorität"))
        v_alt = QVBoxLayout(g_alt)
        v_alt.setSpacing(0)

        self.combo_alt_policy = NoWheelComboBox()
        self.combo_alt_policy.setMinimumWidth(scale(260))
        self.combo_alt_policy.addItem(tr_ui("settings.alt_no_penalty", "Keine Auswirkung [Empfohlen]"), "no_penalty")
        self.combo_alt_policy.addItem(tr_ui("settings.alt_keep_box", "Box nicht erhöhen"), "keep_box")
        self.combo_alt_policy.addItem(tr_ui("settings.alt_mistake", "Als Fehler werten (Zurück auf Box 1)"), "mistake")
        curr_alt = self.get_setting("alternate_move_policy", "no_penalty")
        idx_a = self.combo_alt_policy.findData(curr_alt)
        if idx_a >= 0: self.combo_alt_policy.setCurrentIndex(idx_a)
        self.combo_alt_policy.currentIndexChanged.connect(lambda: self.set_setting("alternate_move_policy", self.combo_alt_policy.currentData()))
        v_alt.addWidget(self._make_hairline_row(
            tr_ui("settings.alt_moves_label", "Verhalten bei alternativen Zügen:"),
            tr_ui("settings.alt_moves_sub", "Wie objektiv gute Züge außerhalb deines Haupt-Repertoires gewertet werden."),
            self.combo_alt_policy
        ))

        self.combo_prio_order = NoWheelComboBox()
        self.combo_prio_order.setMinimumWidth(scale(260))
        self.combo_prio_order.addItem(tr_ui("settings.prio_priority_first", "Repertoire-Priorität zuerst"), "priority_first")
        self.combo_prio_order.addItem(tr_ui("settings.prio_box_first", "Niedrigste Box zuerst"), "box_first")
        curr_prio = self.get_setting("queue_priority_order", "priority_first")
        idx_p = self.combo_prio_order.findData(curr_prio)
        if idx_p >= 0: self.combo_prio_order.setCurrentIndex(idx_p)
        self.combo_prio_order.currentIndexChanged.connect(lambda: self.set_setting("queue_priority_order", self.combo_prio_order.currentData()))
        v_alt.addWidget(self._make_hairline_row(
            tr_ui("settings.prio_order_label", "Testkarten-Reihenfolge:"),
            tr_ui("settings.prio_order_sub", "Sortierung fälliger Stellungen nach Partie-Wahrscheinlichkeit oder Leitner-Box."),
            self.combo_prio_order,
            is_last=True
        ))
        layout.addWidget(g_alt)

        # 3. Limits & Auto-advance Card
        g_limits = QGroupBox(tr_widget("settings.limits_title", "🛑 Tages-Limits & Ablauf"))
        v_limits = QVBoxLayout(g_limits)
        v_limits.setSpacing(0)

        self.spin_max_new = NoWheelSpinBox()
        self.spin_max_new.setRange(0, 500)
        self.spin_max_new.setMinimumWidth(scale(140))
        self.spin_max_new.setSpecialValueText(tr_ui("settings.unlimited", "Unbegrenzt"))
        self.spin_max_new.setValue(int(self.get_setting("max_new_cards_per_day", 0)))
        self.spin_max_new.valueChanged.connect(lambda v: self.set_setting("max_new_cards_per_day", v))
        v_limits.addWidget(self._make_hairline_row(
            tr_ui("settings.max_new_label", "Max. neue Züge pro Tag:"),
            tr_ui("settings.max_new_sub", "Obergrenze für neu gelernte Stellungen pro Kalendertag (0 = Unbegrenzt)."),
            self.spin_max_new
        ))

        self.spin_max_reviews = NoWheelSpinBox()
        self.spin_max_reviews.setRange(0, 500)
        self.spin_max_reviews.setMinimumWidth(scale(140))
        self.spin_max_reviews.setSpecialValueText(tr_ui("settings.unlimited", "Unbegrenzt"))
        self.spin_max_reviews.setValue(int(self.get_setting("max_reviews_per_session", 0)))
        self.spin_max_reviews.valueChanged.connect(lambda v: self.set_setting("max_reviews_per_session", v))
        v_limits.addWidget(self._make_hairline_row(
            tr_ui("settings.max_reviews_label", "Max. Wiederholungen pro Session:"),
            tr_ui("settings.max_reviews_sub", "Maximale Anzahl fälliger Wiederholungen pro Trainingssitzung (0 = Unbegrenzt)."),
            self.spin_max_reviews
        ))

        self.chk_limit_after_var = QCheckBox(tr_widget("settings.chk_limit_after_var", "Limits erst nach Abschluss der aktuellen Variante anwenden"))
        chk_val = self.get_setting("enforce_limit_after_variation", True)
        self.chk_limit_after_var.setChecked(bool(chk_val))
        self.chk_limit_after_var.toggled.connect(lambda c: self.set_setting("enforce_limit_after_variation", c))
        v_limits.addWidget(self._make_hairline_row(
            tr_ui("settings.limit_after_var_title", "Varianten immer vollständig beenden:"),
            tr_ui("settings.limit_after_var_sub", "Verhindert das Abbrechen mitten in einer laufenden Zugfolge bei Erreichen des Limits."),
            self.chk_limit_after_var
        ))

        self.spin_delay = NoWheelSpinBox()
        self.spin_delay.setRange(0, 2000)
        self.spin_delay.setSingleStep(50)
        self.spin_delay.setSuffix(" ms")
        self.spin_delay.setMinimumWidth(scale(140))
        self.spin_delay.setValue(int(self.get_setting("auto_delay", 0)))
        self.spin_delay.valueChanged.connect(lambda v: self.set_setting("auto_delay", v))
        v_limits.addWidget(self._make_hairline_row(
            tr_ui("settings.auto_delay", "Verzögerung Auto-Weiter:"),
            tr_ui("settings.auto_delay_sub", "Kurze Pause vor dem nächsten Zug nach einer korrekten Antwort."),
            self.spin_delay,
            is_last=True
        ))

        layout.addWidget(g_limits)

        # 4. Lead-up Animation Card
        g_leadup = QGroupBox(tr_widget("settings.leadup_title", "\u23ed\ufe0f Lead-up Animation (Varianten-Intro)"))
        v_leadup = QVBoxLayout(g_leadup)
        v_leadup.setSpacing(0)

        self.combo_leadup_mode = NoWheelComboBox()
        self.combo_leadup_mode.setMinimumWidth(scale(260))
        self.combo_leadup_mode.addItem(tr_ui("settings.leadup_mode_off", "Aus (Immer ab Zug 1)"), "off")
        self.combo_leadup_mode.addItem(tr_ui("settings.leadup_mode_leitner", "Nach Leitner-Box der Hinf\u00fchrung"), "leitner_box")
        self.combo_leadup_mode.addItem(tr_ui("settings.leadup_mode_once", "Einmal pro aktiver Session"), "once_per_session")
        self.combo_leadup_mode.addItem(tr_ui("settings.leadup_mode_session_count", "Nach N-mal pro aktiver Session"), "session_count")
        self.combo_leadup_mode.addItem(tr_ui("settings.leadup_mode_always", "Immer am Varianten-Start beginnen"), "always")
        curr_l_mode = self.get_setting("leadup_skip_mode", "leitner_box")
        idx_lm = self.combo_leadup_mode.findData(curr_l_mode)
        if idx_lm >= 0: self.combo_leadup_mode.setCurrentIndex(idx_lm)
        self.combo_leadup_mode.currentIndexChanged.connect(self._on_leadup_mode_changed)
        v_leadup.addWidget(self._make_hairline_row(
            tr_ui("settings.leadup_mode_label", "Intro \u00fcberspringen (Wiederholung):"),
            tr_ui("settings.leadup_mode_sub", "Wann die Z\u00fcge bis zum Start der Variante \u00fcbersprungen werden."),
            self.combo_leadup_mode
        ))

        self.spin_leadup_box = NoWheelSpinBox()
        self.spin_leadup_box.setRange(1, 7)
        self.spin_leadup_box.setMinimumWidth(scale(140))
        self.spin_leadup_box.setValue(int(self.get_setting("leadup_target_box", 3)))
        self.spin_leadup_box.valueChanged.connect(lambda v: self.set_setting("leadup_target_box", v))
        v_leadup.addWidget(self._make_hairline_row(
            tr_ui("settings.leadup_box_label", "Ziel-Leitner-Box:"),
            tr_ui("settings.leadup_box_sub", "Mindest-Box aller eigenen Z\u00fcge vor der Variante, um das Intro zu \u00fcberspringen."),
            self.spin_leadup_box
        ))

        self.spin_leadup_session_limit = NoWheelSpinBox()
        self.spin_leadup_session_limit.setRange(1, 20)
        self.spin_leadup_session_limit.setMinimumWidth(scale(140))
        self.spin_leadup_session_limit.setValue(int(self.get_setting("leadup_session_limit", 3)))
        self.spin_leadup_session_limit.valueChanged.connect(lambda v: self.set_setting("leadup_session_limit", v))
        v_leadup.addWidget(self._make_hairline_row(
            tr_ui("settings.leadup_session_limit_label", "Session-Intro-Limit:"),
            tr_ui("settings.leadup_session_limit_sub", "Wie oft das Intro pro Variante in einer Session gezeigt wird, bevor es \u00fcbersprungen wird."),
            self.spin_leadup_session_limit
        ))

        self.chk_leadup_once_per_session = QCheckBox(tr_widget("settings.chk_leadup_once", "Intro mindestens 1\u00d7 pro Session zeigen"))
        self.chk_leadup_once_per_session.setChecked(bool(self.get_setting("leadup_show_once_per_session", True)))
        self.chk_leadup_once_per_session.toggled.connect(lambda c: self.set_setting("leadup_show_once_per_session", c))
        v_leadup.addWidget(self._make_hairline_row(
            tr_ui("settings.leadup_once_title", "Session-Auffrischung:"),
            tr_ui("settings.leadup_once_sub", "Zeigt das Intro beim ersten Erscheinen einer Variante pro Session einmal an, auch wenn es danach \u00fcbersprungen wird."),
            self.chk_leadup_once_per_session
        ))

        self.combo_leadup_new_moves = NoWheelComboBox()
        self.combo_leadup_new_moves.setMinimumWidth(scale(260))
        self.combo_leadup_new_moves.addItem(tr_ui("settings.leadup_new_always_start", "Immer ab Zug 1 abspielen"), "always_from_start")
        self.combo_leadup_new_moves.addItem(tr_ui("settings.leadup_new_follow", "Wie Wiederholungen behandeln"), "follow_review")
        self.combo_leadup_new_moves.addItem(tr_ui("settings.leadup_new_always_skip", "Immer am Varianten-Start beginnen"), "always_skip")
        curr_l_new = self.get_setting("leadup_new_moves_mode", "always_from_start")
        idx_ln = self.combo_leadup_new_moves.findData(curr_l_new)
        if idx_ln >= 0: self.combo_leadup_new_moves.setCurrentIndex(idx_ln)
        self.combo_leadup_new_moves.currentIndexChanged.connect(lambda: self.set_setting("leadup_new_moves_mode", self.combo_leadup_new_moves.currentData()))
        v_leadup.addWidget(self._make_hairline_row(
            tr_ui("settings.leadup_new_label", "Verhalten bei neuen Z\u00fcgen:"),
            tr_ui("settings.leadup_new_sub", "Wie die Hinf\u00fchrung beim erstmaligen Lernen neuer Z\u00fcge animiert wird."),
            self.combo_leadup_new_moves
        ))

        self.combo_leadup_style = NoWheelComboBox()
        self.combo_leadup_style.setMinimumWidth(scale(260))
        self.combo_leadup_style.addItem(tr_ui("settings.leadup_style_instant", "Sofort-Sprung zum Varianten-Start"), "instant")
        self.combo_leadup_style.addItem(tr_ui("settings.leadup_style_turbo", "Turbo-Animation (Schnelldurchlauf)"), "turbo")
        curr_l_style = self.get_setting("leadup_skip_style", "instant")
        idx_ls = self.combo_leadup_style.findData(curr_l_style)
        if idx_ls >= 0: self.combo_leadup_style.setCurrentIndex(idx_ls)
        self.combo_leadup_style.currentIndexChanged.connect(lambda: self.set_setting("leadup_skip_style", self.combo_leadup_style.currentData()))
        v_leadup.addWidget(self._make_hairline_row(
            tr_ui("settings.leadup_style_label", "\u00dcberspring-Stil:"),
            tr_ui("settings.leadup_style_sub", "Ob direkt zur Variante gesprungen oder die Hinf\u00fchrung im Zeitraffer abgespielt wird."),
            self.combo_leadup_style,
            is_last=True
        ))

        self._update_leadup_controls_state()
        layout.addWidget(g_leadup)
        layout.addStretch()

    def _on_leadup_mode_changed(self):
        self.set_setting("leadup_skip_mode", self.combo_leadup_mode.currentData())
        self._update_leadup_controls_state()

    def _update_leadup_controls_state(self):
        mode = self.combo_leadup_mode.currentData()
        self.spin_leadup_box.setEnabled(mode == "leitner_box")
        self.spin_leadup_session_limit.setEnabled(mode == "session_count")
        self.chk_leadup_once_per_session.setEnabled(mode != "off")

    def _update_box_unit_labels(self, box_num: int):
        """Updates box interval unit combo texts to singular (value == 1) or plural."""
        spin = self.box_spinboxes.get(box_num)
        combo = self.box_unit_combos.get(box_num)
        if not spin or not combo:
            return
        is_singular = (spin.value() == 1)
        if is_singular:
            labels = {
                "minutes": tr_ui("common.unit_minute", "Minute"),
                "hours": tr_ui("common.unit_hour", "Stunde"),
                "days": tr_ui("common.unit_day", "Tag"),
                "months": tr_ui("common.unit_month", "Monat"),
            }
        else:
            labels = {
                "minutes": tr_ui("common.unit_minutes", "Minuten"),
                "hours": tr_ui("common.unit_hours", "Stunden"),
                "days": tr_ui("common.unit_days", "Tage"),
                "months": tr_ui("common.unit_months", "Monate"),
            }
        for i in range(combo.count()):
            unit_key = combo.itemData(i)
            if unit_key in labels:
                combo.setItemText(i, labels[unit_key])

    def on_interval_preset_changed(self):
        from opening_fenix.core.services.training_service import DEFAULT_BOX_INTERVALS
        preset = self.combo_interval_preset.currentData()
        self.set_setting("interval_preset", preset)
        if preset in DEFAULT_BOX_INTERVALS:
            def_dict = DEFAULT_BOX_INTERVALS[preset]
            for box_num in range(1, 8):
                if box_num in def_dict:
                    val, unit = def_dict[box_num]
                    spin = self.box_spinboxes.get(box_num)
                    combo = self.box_unit_combos.get(box_num)
                    if spin and combo:
                        spin.blockSignals(True); combo.blockSignals(True)
                        spin.setValue(val)
                        u_idx = combo.findData(unit)
                        if u_idx >= 0: combo.setCurrentIndex(u_idx)
                        spin.blockSignals(False); combo.blockSignals(False)
                        self._update_box_unit_labels(box_num)
        self.update_interval_inputs_state()

    def update_interval_inputs_state(self):
        is_custom = (self.combo_interval_preset.currentData() == "custom")
        for spin in self.box_spinboxes.values(): spin.setEnabled(is_custom)
        for combo in self.box_unit_combos.values(): combo.setEnabled(is_custom)

    def on_custom_intervals_changed(self):
        if self.combo_interval_preset.currentData() != "custom": return
        custom_data = {}
        for box_num in range(1, 8):
            spin = self.box_spinboxes.get(box_num)
            combo = self.box_unit_combos.get(box_num)
            if spin and combo:
                custom_data[str(box_num)] = {"value": spin.value(), "unit": combo.currentData()}
        self.set_setting("custom_intervals", custom_data)

    # ─── PAGE 4.1: Repertoire Identity & Levels (Creator) ───────────────────

    def init_page_creator_identity(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(16))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.nav_creator_identity", "📋 Repertoire-Identität & Level"),
            tr_ui("settings.creator_identity_page_sub", "Verwalte Kurs-Metadaten, Spielerfarbe, Prio-Elo, Cover-Bild und die mehrstufige Level-Struktur.")
        ))

        # Identity Card
        g_id = QGroupBox(tr_widget("repo_settings.identity_title", "📋 Repertoire Identität"))
        v_id = QVBoxLayout(g_id)
        v_id.setSpacing(scale(10))

        # Header Row (Title & Rename Button)
        card_header = QFrame()
        card_header.setStyleSheet(f"""
            QFrame {{
                background: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: {scale(8)}px;
                padding: {scale(6)}px {scale(10)}px;
            }}
        """)
        h_hdr = QHBoxLayout(card_header)
        self.lbl_cr_header_icon = QLabel("🏆")
        self.lbl_cr_header_icon.setFixedSize(scale(40), scale(40))
        self.lbl_cr_header_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_cr_header_icon.setStyleSheet(f"font-size: {scale(22)}px; border: none; background: transparent;")
        self.lbl_cr_name = QLabel("-")
        self.lbl_cr_name.setStyleSheet(f"font-weight: 800; font-size: {scale(18)}px; color: #0f172a; border: none; background: transparent;")
        btn_rename = QPushButton(tr_widget("repo_settings.btn_rename", "✎ Umbenennen"))
        btn_rename.clicked.connect(self.rename_active_repertoire)
        h_hdr.addWidget(self.lbl_cr_header_icon)
        h_hdr.addWidget(self.lbl_cr_name, 1)
        h_hdr.addWidget(btn_rename)
        v_id.addWidget(card_header)

        # Meta Grid (2x3)
        grid_meta = QGridLayout()
        grid_meta.setSpacing(scale(10))

        self.combo_cr_elo = NoWheelComboBox()
        self.combo_cr_elo.addItems([get_elo_display(k) for k in ELO_DISPLAY_MAP.keys()])
        self.combo_cr_elo.currentTextChanged.connect(self.save_creator_elo)
        self.combo_cr_elo.currentTextChanged.connect(lambda _: self._update_delete_lichess_button_text())

        self.combo_cr_color = NoWheelComboBox()
        self.combo_cr_color.addItem(tr_ui("repo_settings.color_white", "♔ Weiß"), "w")
        self.combo_cr_color.addItem(tr_ui("repo_settings.color_black", "♚ Schwarz"), "b")
        self.combo_cr_color.currentIndexChanged.connect(self.save_creator_color)

        self.lbl_cr_ana_status = QLabel("-")
        self.lbl_cr_ana_status.setStyleSheet("font-weight: 700; color: #0f172a; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; padding: 4px 10px;")
        self.lbl_cr_db_cov = QLabel("-")
        self.lbl_cr_db_cov.setStyleSheet("font-weight: 700; color: #0f172a; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; padding: 4px 10px;")

        self.combo_cr_comment_lang = NoWheelComboBox()
        self.combo_cr_comment_lang.addItem(tr_ui("repo_settings.comment_lang_auto", "Automatisch"), "auto")
        self.combo_cr_comment_lang.addItem(tr_ui("repo_settings.comment_lang_de", "🇩🇪 Deutsch"), "de")
        self.combo_cr_comment_lang.addItem(tr_ui("repo_settings.comment_lang_en", "🇬🇧 English"), "en")
        self.combo_cr_comment_lang.currentIndexChanged.connect(self.save_creator_comment_lang)

        self.lbl_cr_comment_stats = QLabel("-")
        self.lbl_cr_comment_stats.setStyleSheet("font-weight: 700; color: #0f172a; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; padding: 4px 10px;")

        grid_meta.addWidget(QLabel(tr_ui("repo_settings.label_prio_elo", "🎯 Prio-Score ELO:")), 0, 0); grid_meta.addWidget(self.combo_cr_elo, 0, 1)
        grid_meta.addWidget(QLabel(tr_ui("repo_settings.label_color", "🎨 Deine Farbe:")), 0, 2); grid_meta.addWidget(self.combo_cr_color, 0, 3)
        grid_meta.addWidget(QLabel(tr_ui("repo_settings.label_analysis_status", "🔍 Analyse-Status:")), 1, 0); grid_meta.addWidget(self.lbl_cr_ana_status, 1, 1)
        grid_meta.addWidget(QLabel(tr_ui("repo_settings.label_db_coverage", "🎯 Positionen mit Prio-Score:")), 1, 2); grid_meta.addWidget(self.lbl_cr_db_cov, 1, 3)
        grid_meta.addWidget(QLabel(tr_ui("repo_settings.label_comment_lang", "💬 Kommentar-Sprache:")), 2, 0); grid_meta.addWidget(self.combo_cr_comment_lang, 2, 1)
        grid_meta.addWidget(QLabel(tr_ui("repo_settings.label_comment_stats", "💬 Kommentare im Kurs:")), 2, 2); grid_meta.addWidget(self.lbl_cr_comment_stats, 2, 3)

        # Multi-Elo summary: only visible if the course carries 2+ Elo brackets
        self.lbl_cr_elos_caption = QLabel(tr_ui("repo_settings.label_included_elos", "📚 Enthaltene Elo-Stufen:"))
        self.lbl_cr_elos = QLabel("-")
        self.lbl_cr_elos.setWordWrap(True)
        self.lbl_cr_elos.setStyleSheet("font-weight: 700; color: #0f172a; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; padding: 4px 10px;")
        self.lbl_cr_elos.setToolTip(tr_ui(
            "repo_settings.tip_included_elos",
            "Lernende können im Trainer zwischen diesen Elo-Stufen wechseln. Weitere Stufen importierst du im Task-Center."
        ))
        grid_meta.addWidget(self.lbl_cr_elos_caption, 3, 0); grid_meta.addWidget(self.lbl_cr_elos, 3, 1, 1, 3)
        self.lbl_cr_elos_caption.setVisible(False)
        self.lbl_cr_elos.setVisible(False)
        v_id.addLayout(grid_meta)

        # Description
        self.txt_cr_desc = QPlainTextEdit()
        self.txt_cr_desc.setPlaceholderText(tr_ui("repo_settings.description_placeholder", "Beschreibe dein Repertoire hier..."))
        self.txt_cr_desc.setFixedHeight(scale(130))
        self.txt_cr_desc.textChanged.connect(self._schedule_creator_description_save)

        from opening_fenix.gui.widgets.spell_text_edit import attach_spell_check
        self.txt_cr_desc_highlighter = attach_spell_check(
            self.txt_cr_desc,
            get_lang_fn=lambda: getattr(self, "current_repo_comment_lang", "de")
        )
        lbl_desc_hdr = QLabel(tr_ui("repo_settings.label_description", "📝 Beschreibung:"))
        lbl_desc_hdr.setStyleSheet(f"font-weight: 600; color: #0f172a; font-size: {scale(13)}px;")
        v_id.addWidget(lbl_desc_hdr)
        v_id.addWidget(self.txt_cr_desc)

        # Cover Image Row
        w_cov = QWidget()
        h_cov = QHBoxLayout(w_cov)
        h_cov.setContentsMargins(0, 0, 0, 0)
        h_cov.setSpacing(scale(10))
        self.lbl_cr_cover_preview = QLabel(tr_ui("repo_settings.no_image", "Kein Bild"))
        self.lbl_cr_cover_preview.setFixedSize(scale(56), scale(56))
        self.lbl_cr_cover_preview.setStyleSheet("border: 1px dashed #cbd5e1; border-radius: 8px; background: #f8fafc; color: #64748b; font-size: 11px;")
        self.lbl_cr_cover_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        btn_sel_cov = QPushButton(tr_widget("repo_settings.btn_select_image", "Bild wählen...")); btn_sel_cov.clicked.connect(self.select_creator_cover)
        self.btn_rem_cov = QPushButton(tr_widget("repo_settings.btn_remove", "Entfernen")); self.btn_rem_cov.clicked.connect(self.remove_creator_cover)
        h_cov.addWidget(self.lbl_cr_cover_preview)
        h_cov.addWidget(btn_sel_cov)
        h_cov.addWidget(self.btn_rem_cov)

        v_id.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.label_cover_image", "🖼️ Cover-Bild:"),
            tr_ui("repo_settings.cover_image_sub", "Vorschaubild für die Repertoire-Karten im Trainer und Creator."),
            w_cov,
            is_last=True
        ))
        layout.addWidget(g_id)

        # 📈 Level-Struktur (Merged into this page as requested)
        self.g_cr_levels = QGroupBox(tr_widget("repo_settings.levels_title", "📈 Level-Struktur"))
        self.g_cr_levels.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.g_levels = self.g_cr_levels
        v_lvl = QVBoxLayout(self.g_cr_levels)
        v_lvl.setSpacing(scale(10))

        self.tbl_cr_levels = QTableWidget()
        self.tbl_cr_levels.setColumnCount(3)
        self.tbl_cr_levels.setHorizontalHeaderLabels([
            tr_ui("repo_settings.header_lvl", "Lvl"),
            tr_ui("repo_settings.header_name", "Bezeichnung"),
            tr_ui("repo_settings.header_target_elo", "Ziel-Elo (Trainer)")
        ])
        header = self.tbl_cr_levels.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.tbl_cr_levels.setColumnWidth(0, scale(65))
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.tbl_cr_levels.setColumnWidth(2, scale(180))
        self.tbl_cr_levels.verticalHeader().setVisible(False)
        self.tbl_cr_levels.verticalHeader().setDefaultSectionSize(scale(44))
        self.tbl_cr_levels.setMinimumHeight(scale(160))
        self.tbl_cr_levels.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_cr_levels.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_cr_levels.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tbl_cr_levels.setShowGrid(True)
        self.tbl_cr_levels.setStyleSheet(f"""
            QTableWidget {{
                background-color: #ffffff;
                border: 1px solid #e2e8f0;
                border-radius: {scale(8)}px;
                gridline-color: #f1f5f9;
            }}
            QHeaderView::section {{
                background-color: #f8fafc;
                color: #475569;
                font-weight: 700;
                padding: {scale(6)}px;
                border: none;
                border-bottom: 1px solid #e2e8f0;
            }}
            QTableWidget::item {{
                border-bottom: 1px solid #f1f5f9;
                padding: {scale(4)}px;
                color: #0f172a;
            }}
            QTableWidget::item:hover {{
                background-color: #f8fafc;
            }}
            QTableWidget::item:selected {{
                background-color: #f1f5f9;
                color: #0f172a;
                font-weight: 700;
            }}
        """)
        self.tbl_cr_levels.cellClicked.connect(self.on_creator_level_cell_clicked)
        self.tbl_cr_levels.cellDoubleClicked.connect(self.on_creator_level_cell_double_clicked)
        self.tbl_cr_levels.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        v_lvl.addWidget(self.tbl_cr_levels)

        h_lvl_btns = QHBoxLayout()
        btn_add_lvl = QPushButton(tr_widget("repo_settings.btn_add_level", "➕ Level hinzufügen"))
        btn_add_lvl.setProperty("class", "Primary")
        btn_add_lvl.clicked.connect(self.add_creator_level)
        btn_del_lvl = QPushButton(tr_widget("repo_settings.btn_delete_level", "🗑️ Level löschen"))
        btn_del_lvl.setProperty("class", "Danger")
        btn_del_lvl.clicked.connect(self.delete_creator_level)
        h_lvl_btns.addWidget(btn_add_lvl)
        h_lvl_btns.addWidget(btn_del_lvl)
        h_lvl_btns.addStretch()
        v_lvl.addLayout(h_lvl_btns)
        layout.addWidget(self.g_cr_levels)

        # Danger Zone: Delete Repertoire Permanently
        g_danger = QGroupBox(tr_widget("repo_settings.danger_zone_title", "⚠️ Gefahrenzone"))
        v_danger = QVBoxLayout(g_danger)
        v_danger.setSpacing(0)
        btn_del_repo = QPushButton(tr_widget("repo_settings.btn_delete_repertoire", "🗑️ Repertoire unwiderruflich löschen"))
        btn_del_repo.setProperty("class", "Danger")
        btn_del_repo.clicked.connect(self.delete_creator_repertoire)
        v_danger.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.danger_del_repo_title", "Kurs dauerhaft entfernen:"),
            tr_ui("repo_settings.danger_del_repo_sub", "Löscht die Datenbank und alle Varianten dieses Repertoires unwiderruflich."),
            btn_del_repo,
            is_last=True
        ))
        layout.addWidget(g_danger)

        self.l_n = self.lbl_cr_name
        self.txt_description = self.txt_cr_desc
        self.combo_repertoire_elo = self.combo_cr_elo
        self.combo_repertoire_color = self.combo_cr_color
        self.tbl_levels = self.tbl_cr_levels
        self.g_levels = self.g_cr_levels
        self.lbl_cover_preview = self.lbl_cr_cover_preview
        self.btn_remove_cover = self.btn_rem_cov

        layout.addStretch()

    def _populate_creator_tool_level_combos(self, levels=None):
        if 'combo_prio_target' not in self.__dict__:
            return
        if levels is None:
            backend = self.ensure_backend_for_active_repo()
            levels = backend.get_repertoire_levels() if backend else []
        self.combo_prio_target.clear()
        self.combo_global_level.clear()
        self.combo_prune_target_level.clear()
        self.combo_prune_target_level.addItem(tr_ui("repo_settings.all_levels", "Alle Level"), None)
        for lvl in levels:
            self.combo_prio_target.addItem(f"Lvl {lvl['order']}: {lvl['name']}", lvl['order'])
            self.combo_global_level.addItem(f"Lvl {lvl['order']}: {lvl['name']}", lvl['order'])
            self.combo_prune_target_level.addItem(f"Lvl {lvl['order']}: {lvl['name']}", lvl['order'])

    def refresh_creator_info(self):
        if getattr(self, "_in_refresh_creator_info", False):
            return
        self._in_refresh_creator_info = True
        try:
            if hasattr(self, "page_cr_identity") and not self._is_page_built(self.page_cr_identity):
                self._ensure_page_built(self.page_cr_identity)
            backend = self.ensure_backend_for_active_repo()
            if not backend:
                return
            
            info = backend.get_repertoire_info(fast_only=True)
            r_name = info.get('name') or backend.active_repo_name or "-"
            self.lbl_cr_name.setText(r_name)
            
            self.txt_cr_desc.blockSignals(True)
            self.txt_cr_desc.setPlainText(info.get('description', '') or '')
            self.txt_cr_desc.blockSignals(False)

            elo = backend.get_meta("elo", "high").lower()
            self.combo_cr_elo.blockSignals(True)
            self.combo_cr_elo.setCurrentText(get_elo_display(elo))
            self.combo_cr_elo.blockSignals(False)

            # Multi-Elo summary line (hidden for single-Elo courses)
            try:
                from opening_fenix.core.services.repertoire_core_service import get_repertoire_lichess_elos_fast
                _def_elo, _elos = get_repertoire_lichess_elos_fast(backend.active_repo_name)
            except Exception:
                _def_elo, _elos = None, []
            if 'lbl_cr_elos' in self.__dict__:
                multi = len(_elos) > 1
                self.lbl_cr_elos_caption.setVisible(multi)
                self.lbl_cr_elos.setVisible(multi)
                if multi:
                    self.lbl_cr_elos.setText("  ·  ".join(
                        f"{get_elo_display(e)} ★" if e == _def_elo else get_elo_display(e) for e in _elos
                    ))

            color = backend.get_meta("color", "w")
            self.combo_cr_color.blockSignals(True)
            idx_col = self.combo_cr_color.findData(color)
            if idx_col >= 0: self.combo_cr_color.setCurrentIndex(idx_col)
            self.combo_cr_color.blockSignals(False)

            comment_lang = backend.get_meta("comment_language", "auto")
            self.combo_cr_comment_lang.blockSignals(True)
            idx_cl = self.combo_cr_comment_lang.findData(comment_lang)
            if idx_cl >= 0: self.combo_cr_comment_lang.setCurrentIndex(idx_cl)
            self.combo_cr_comment_lang.blockSignals(False)

            if getattr(backend, 'session', None) and 'lbl_cr_comment_stats' in self.__dict__:
                self.lbl_cr_comment_stats.setText(tr_ui("repo_settings.status_loading", "Laden..."))

            # Levels Table
            levels = backend.get_repertoire_levels()
            self.tbl_cr_levels.setUpdatesEnabled(False)
            try:
                self.tbl_cr_levels.setRowCount(0)

                if 'combo_prio_target' in self.__dict__:
                    self._populate_creator_tool_level_combos(levels=levels)

                for idx, lvl in enumerate(levels):
                    self.tbl_cr_levels.insertRow(idx)
                    it_ord = QTableWidgetItem(str(lvl['order']))
                    it_ord.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    it_ord.setFlags(it_ord.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    it_ord.setToolTip(tr_ui("repo_settings.click_to_select_level", "Klicken zum Auswählen (für Löschen)"))
                    self.tbl_cr_levels.setItem(idx, 0, it_ord)

                    it_nm = QTableWidgetItem(lvl['name'])
                    it_nm.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    it_nm.setFlags(it_nm.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    it_nm.setToolTip(tr_ui("repo_settings.click_to_rename", "Klicken zum Umbenennen"))
                    self.tbl_cr_levels.setItem(idx, 1, it_nm)

                    target_elo = int(lvl.get('target_elo') or 1500)
                    it_elo = QTableWidgetItem(f"{target_elo} Elo")
                    it_elo.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    it_elo.setFlags(it_elo.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    it_elo.setData(Qt.ItemDataRole.UserRole, target_elo)
                    it_elo.setToolTip(tr_ui("repo_settings.click_to_edit_elo", "Klicken zum Ändern der Ziel-Elo"))
                    self.tbl_cr_levels.setItem(idx, 2, it_elo)
                    self.tbl_cr_levels.setRowHeight(idx, scale(44))

                self._update_levels_table_height()
            finally:
                self.tbl_cr_levels.setUpdatesEnabled(True)

            if hasattr(self, 'selected_creator_level_order') and self.selected_creator_level_order is not None:
                for idx in range(self.tbl_cr_levels.rowCount()):
                    it = self.tbl_cr_levels.item(idx, 0)
                    if it and it.text() == str(self.selected_creator_level_order):
                        self.tbl_cr_levels.selectRow(idx)
                        break

            # Update extra info rows (Analyse-Status & Positionen mit Prio-Score)
            if 'lbl_cr_ana_status' in self.__dict__ and 'lbl_cr_db_cov' in self.__dict__ and backend.active_repo_name:
                self._cancel_worker_async("creator_stats_loader")

                self.lbl_cr_ana_status.setText(tr_ui("repo_settings.status_loading", "Laden..."))
                self.lbl_cr_db_cov.setText(tr_ui("repo_settings.status_loading", "Laden..."))
                self.start_loading_animation()

                self.creator_stats_loader = TrainerRepoStatsWorker(self.main_window, backend.active_repo_name)
                self.creator_stats_loader.stats_ready.connect(self.on_creator_stats_loaded)
                self.creator_stats_loader.start()

            # Cover Preview
            self.update_creator_cover_preview(r_name)
            self._update_delete_lichess_button_text()
            self._loaded_creator_repo = backend.active_repo_name
            self._creator_info_dirty = False
        finally:
            self._in_refresh_creator_info = False

    def _update_levels_table_height(self):
        if not hasattr(self, "tbl_cr_levels"): return
        self.tbl_cr_levels.verticalHeader().setDefaultSectionSize(scale(44))
        header_h = self.tbl_cr_levels.horizontalHeader().height()
        if header_h <= 0:
            header_h = scale(38)
        row_cnt = self.tbl_cr_levels.rowCount()
        rows_h = 0
        for i in range(row_cnt):
            r_h = self.tbl_cr_levels.rowHeight(i)
            rows_h += r_h if r_h > 0 else scale(44)
        total_h = header_h + rows_h + scale(8)
        self.tbl_cr_levels.setFixedHeight(max(scale(160), total_h))

    def on_creator_stats_loaded(self, info):
        if sip.isdeleted(self): return
        self._check_stop_loading_timer()
        if 'lbl_cr_ana_status' in self.__dict__ and not sip.isdeleted(self.lbl_cr_ana_status):
            self.lbl_cr_ana_status.setText(info.get('depth', '-'))

        if "comment_stats" in info and 'lbl_cr_comment_stats' in self.__dict__ and not sip.isdeleted(self.lbl_cr_comment_stats):
            raw_stats = info["comment_stats"]
            if not raw_stats or raw_stats in ("Keine Kommentare", "No comments"):
                display_stats = tr_ui("repo_settings.no_comments", "Keine Kommentare")
            else:
                display_stats = raw_stats
            self.lbl_cr_comment_stats.setText(display_stats)

        if 'lbl_cr_db_cov' in self.__dict__ and not sip.isdeleted(self.lbl_cr_db_cov):
            cov = info.get("coverage_pct", 0)
            covered = info.get("covered_pos", 0)
            total = info.get("total_pos", 0)
            from opening_fenix.core.translation import translator
            if translator.current_lang == "en":
                cov_str = f"{covered:,} / {total:,} ({cov:.1f}%)"
            else:
                cov_str = f"{covered:,} / {total:,}".replace(",", ".") + f" ({cov:.1f}%)".replace(".", ",")
            self.lbl_cr_db_cov.setText(cov_str)

    def update_creator_cover_preview(self, name):
        from opening_fenix.gui.dialogs import repo_settings_dialog
        u_dir = getattr(repo_settings_dialog, 'get_user_dir', get_user_dir)()
        cover_path = os.path.join(u_dir, "repertoires", name, "cover.png")
        if not os.path.exists(cover_path):
            from opening_fenix.creator.repo_selection_dialog import get_repertoire_cover_path
            cover_path = get_repertoire_cover_path(name)
        if cover_path and os.path.exists(cover_path):
            pix = get_cached_scaled_pixmap(cover_path, scale(56), scale(56))
            self.lbl_cr_cover_preview.setPixmap(pix)
            self.btn_rem_cov.setEnabled(True)
        else:
            self.lbl_cr_cover_preview.clear()
            self.lbl_cr_cover_preview.setText("Kein Bild")
            self.btn_rem_cov.setEnabled(False)

    def rename_active_repertoire(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend: return
        old_name = backend.active_repo_name
        new_name, ok = QInputDialog.getText(self, "Umbenennen", "Neuer Name für das Repertoire:", QLineEdit.EchoMode.Normal, old_name)
        if ok and new_name and new_name != old_name:
            if hasattr(backend, "rename_repertoire"):
                succ, msg = backend.rename_repertoire(old_name, new_name)
                if succ:
                    # Update all windows in application
                    for w in QApplication.topLevelWidgets():
                        if hasattr(w, "backend") and getattr(w.backend, 'active_repo_name', None) == old_name:
                            try:
                                if hasattr(w, "active_repo_name"):
                                    w.active_repo_name = new_name
                                w.setWindowTitle(f"Creator - {new_name}")
                                if hasattr(w, 'btn_load_repo') and w.btn_load_repo:
                                    w.btn_load_repo.update_repo(new_name)
                            except Exception: pass
                        elif hasattr(w, "change_repertoire"):
                            # MainWindow
                            try:
                                if getattr(getattr(w, "repertoire_manager", None), "active_repertoire_name", None) == old_name:
                                    w.change_repertoire(new_name)
                                w.refresh_repertoire_buttons()
                            except Exception: pass

                    self.populate_active_repo_dropdown()
                    idx = self.combo_active_repo.findData(new_name)
                    if idx >= 0: self.combo_active_repo.setCurrentIndex(idx)
                    self.refresh_creator_info()
                    QMessageBox.information(self, tr_ui("common.success", "Erfolg"), msg)
                else: QMessageBox.warning(self, "Fehler", msg)

    def save_creator_elo(self, val):
        backend = self.ensure_backend_for_active_repo()
        if not backend or not getattr(backend, 'session', None): return
        internal_elo = get_elo_internal(val)
        backend.set_meta("elo", internal_elo)
        backend.set_meta("lichess_elo", internal_elo)
        try:
            # Multi-Elo: make Move.priority_score follow the new default (no-op if nothing stored for it yet)
            from opening_fenix.core.services.priority_service import sync_move_priorities_to_default_elo
            sync_move_priorities_to_default_elo(backend.session, internal_elo)
        except Exception:
            pass
        try:
            backend.session.commit()
        except:
            pass
        self.refresh_creator_info()
        if self.main_window and hasattr(self.main_window, 'set_repertoire_elo'):
            mw_backend = getattr(self.main_window, 'backend', None)
            if mw_backend and getattr(mw_backend, 'active_repo_name', None) == getattr(backend, 'active_repo_name', None):
                self.main_window.set_repertoire_elo(internal_elo)


    def save_creator_color(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend or not getattr(backend, 'session', None): return
        backend.set_meta("color", self.combo_cr_color.currentData())
        backend.session.commit()

    def save_creator_comment_lang(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend or not getattr(backend, 'session', None): return
        backend.set_meta("comment_language", self.combo_cr_comment_lang.currentData())
        backend.session.commit()

    def _schedule_creator_description_save(self):
        if hasattr(self, "_desc_save_timer") and self._desc_save_timer:
            self._desc_save_timer.start()
        else:
            self.save_creator_description()

    def _flush_pending_description(self):
        if hasattr(self, "_desc_save_timer") and self._desc_save_timer and self._desc_save_timer.isActive():
            self._desc_save_timer.stop()
            self.save_creator_description()

    def save_creator_description(self):
        if hasattr(self, "_desc_save_timer") and self._desc_save_timer and self._desc_save_timer.isActive():
            self._desc_save_timer.stop()
        backend = self.ensure_backend_for_active_repo()
        if not backend or not getattr(backend, 'session', None): return
        backend.set_meta("description", self.txt_cr_desc.toPlainText())
        backend.session.commit()

    def select_creator_cover(self):
        import shutil
        name = self.combo_active_repo.currentData() if hasattr(self, 'combo_active_repo') else None
        if not name and hasattr(self, 'l_n'):
            name = self.l_n.text()
        if not name or name == "-": return
        f_path, _ = QFileDialog.getOpenFileName(self, "Cover-Bild auswählen", "", "Bilder (*.png *.jpg *.jpeg)")
        if not f_path: return
        from opening_fenix.gui.dialogs import repo_settings_dialog
        u_dir = getattr(repo_settings_dialog, 'get_user_dir', get_user_dir)()
        repo_dir = os.path.join(u_dir, "repertoires", name)
        os.makedirs(repo_dir, exist_ok=True)
        ext = f_path.lower().split(".")[-1]
        if ext not in ("png", "jpg", "jpeg"): ext = "png"
        for f in os.listdir(repo_dir):
            if f.lower().startswith("cover."):
                try: os.remove(os.path.join(repo_dir, f))
                except: pass
        shutil.copy(f_path, os.path.join(repo_dir, f"cover.{ext}"))
        _scaled_pixmap_cache.clear()
        self.update_creator_cover_preview(name)
        if self.main_window:
            if hasattr(self.main_window, 'btn_load_repo') and self.main_window.btn_load_repo:
                mw_backend = getattr(self.main_window, 'backend', None)
                if mw_backend and getattr(mw_backend, 'active_repo_name', None) == name:
                    self.main_window.btn_load_repo.update_repo(name)
            elif hasattr(self.main_window, 'refresh_active_repo_cover'):
                self.main_window.refresh_active_repo_cover()

    def remove_creator_cover(self):
        name = self.combo_active_repo.currentData() if hasattr(self, 'combo_active_repo') else None
        if not name and hasattr(self, 'l_n'):
            name = self.l_n.text()
        if not name or name == "-": return
        from opening_fenix.gui.dialogs import repo_settings_dialog
        u_dir = getattr(repo_settings_dialog, 'get_user_dir', get_user_dir)()
        repo_dir = os.path.join(u_dir, "repertoires", name)
        if os.path.exists(repo_dir):
            for f in os.listdir(repo_dir):
                if f.lower().startswith("cover."):
                    try: os.remove(os.path.join(repo_dir, f))
                    except: pass
        _scaled_pixmap_cache.clear()
        self.update_creator_cover_preview(name)
        if self.main_window:
            if hasattr(self.main_window, 'btn_load_repo') and self.main_window.btn_load_repo:
                mw_backend = getattr(self.main_window, 'backend', None)
                if mw_backend and getattr(mw_backend, 'active_repo_name', None) == name:
                    self.main_window.btn_load_repo.update_repo(name)
            elif hasattr(self.main_window, 'refresh_active_repo_cover'):
                self.main_window.refresh_active_repo_cover()


    def add_creator_level(self, default_order=None):
        backend = self.ensure_backend_for_active_repo()
        if not backend: return
        levels = backend.get_repertoire_levels()

        if default_order is None:
            if hasattr(self, 'selected_creator_level_order') and self.selected_creator_level_order is not None:
                default_order = self.selected_creator_level_order
            elif hasattr(self, 'tbl_cr_levels') and self.tbl_cr_levels.selectionModel():
                selected_rows = self.tbl_cr_levels.selectionModel().selectedRows()
                if selected_rows:
                    row = selected_rows[0].row()
                    item_ord = self.tbl_cr_levels.item(row, 0)
                    if item_ord:
                        try:
                            default_order = int(item_ord.text())
                        except ValueError:
                            pass

        dlg = AddLevelDialog(levels, default_order=default_order, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            name, pos, target_elo, take_moves = dlg.get_data()
            if name:
                backend.add_repertoire_level(name, idx=pos, target_elo=target_elo, take_moves=take_moves)
                invalidate_repertoire_levels_cache(backend.active_repo_name, clear_comment_languages=True)
                self.selected_creator_level_order = None
                self.refresh_creator_info()

    def rename_creator_level(self, item):
        if item.column() != 1: return
        backend = self.ensure_backend_for_active_repo()
        if not backend: return
        lvl_ord = int(self.tbl_cr_levels.item(item.row(), 0).text())
        new_name, ok = QInputDialog.getText(
            self,
            tr_ui("repo_settings.rename_level_title", "Level umbenennen"),
            tr_ui("repo_settings.rename_level_prompt", "Neuer Name für dieses Level:"),
            QLineEdit.EchoMode.Normal,
            item.text()
        )
        if ok and new_name and new_name.strip() and new_name.strip() != item.text():
            backend.update_level_name(lvl_ord, new_name.strip())
            invalidate_repertoire_levels_cache(backend.active_repo_name)
            self.refresh_creator_info()

    def delete_creator_level(self, default_order=None):
        backend = self.ensure_backend_for_active_repo()
        if not backend: return
        levels = backend.get_repertoire_levels()
        if len(levels) <= 1:
            QMessageBox.warning(
                self,
                tr_ui("repo_settings.dlg_error", "Fehler"),
                tr_ui("repo_settings.min_level_error", "Mindestens 1 Level ist erforderlich.")
            )
            return

        if default_order is None:
            if hasattr(self, 'selected_creator_level_order') and self.selected_creator_level_order is not None:
                default_order = self.selected_creator_level_order
            elif hasattr(self, 'tbl_cr_levels') and self.tbl_cr_levels.selectionModel():
                selected_rows = self.tbl_cr_levels.selectionModel().selectedRows()
                if selected_rows:
                    row = selected_rows[0].row()
                    item_ord = self.tbl_cr_levels.item(row, 0)
                    if item_ord:
                        try:
                            default_order = int(item_ord.text())
                        except ValueError:
                            pass

        dlg = DeleteLevelDialog(levels, default_del_order=default_order, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            del_ord, target_ord, delete_moves = dlg.get_selection()
            if del_ord:
                backend.delete_repertoire_level(del_ord, target_level_order=target_ord, delete_moves=delete_moves)
                invalidate_repertoire_levels_cache(backend.active_repo_name, clear_comment_languages=True)
                self.selected_creator_level_order = None
                self.refresh_creator_info()

    def on_creator_level_cell_clicked(self, row, col):
        if col == 0:
            self.tbl_cr_levels.selectRow(row)
            item = self.tbl_cr_levels.item(row, 0)
            if item:
                try:
                    self.selected_creator_level_order = int(item.text())
                except ValueError:
                    self.selected_creator_level_order = None
        elif col == 1:
            item = self.tbl_cr_levels.item(row, col)
            if item:
                self.rename_creator_level(item)
        elif col == 2:
            self.edit_creator_level_elo(row)

    def on_creator_level_cell_double_clicked(self, row, col):
        if col == 0:
            item = self.tbl_cr_levels.item(row, 0)
            if item:
                try:
                    lvl_ord = int(item.text())
                    self.selected_creator_level_order = lvl_ord
                    self.delete_creator_level(default_order=lvl_ord)
                except ValueError:
                    pass

    def edit_creator_level_elo(self, row):
        backend = self.ensure_backend_for_active_repo()
        if not backend: return
        item_ord = self.tbl_cr_levels.item(row, 0)
        item_elo = self.tbl_cr_levels.item(row, 2)
        if not item_ord or not item_elo: return

        lvl_ord = int(item_ord.text())
        current_elo = int(item_elo.data(Qt.ItemDataRole.UserRole) or 1500)

        new_elo, ok = QInputDialog.getInt(
            self,
            tr_ui("repo_settings.edit_elo_title", "Ziel-Elo bearbeiten"),
            tr_ui("repo_settings.edit_elo_prompt", "Ziel-Elo (Trainer) für dieses Level:"),
            current_elo,
            800,
            4000,
            50
        )
        if ok and new_elo and new_elo != current_elo:
            backend.update_level_elo(lvl_ord, new_elo)
            invalidate_repertoire_levels_cache(backend.active_repo_name)
            self.refresh_creator_info()

    def edit_level_elo(self, row):
        self.edit_creator_level_elo(row)

    def delete_creator_repertoire(self):
        name = self.combo_active_repo.currentData()
        if not name: return
        if QMessageBox.warning(self, "Löschen", f"Möchtest du '{name}' wirklich unwiderruflich löschen?", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            # 1. First stop any running background stats loaders in settings dialog
            if hasattr(self, 'creator_stats_loader') and self.creator_stats_loader:
                try:
                    self.creator_stats_loader.requestInterruption()
                    self.creator_stats_loader.wait(2000)
                except Exception:
                    pass
                self.creator_stats_loader = None

            if hasattr(self, 'stats_loader') and self.stats_loader:
                try:
                    self.stats_loader.requestInterruption()
                    self.stats_loader.wait(2000)
                except Exception:
                    pass
                self.stats_loader = None

            # 2. Delete repertoire via CreatorWindow action or directly
            if self.main_window and hasattr(self.main_window, 'delete_repertoire_action'):
                res = self.main_window.delete_repertoire_action(name)
                succ = res[0] if isinstance(res, tuple) else bool(res)
                if not succ:
                    return
            else:
                if self.backend and getattr(self.backend, 'active_repo_name', None) == name:
                    self.backend.close()
                    self.backend.active_repo_name = None
                from opening_fenix.core.data_tools import delete_repertoire_db
                succ, msg = delete_repertoire_db(name)
                if not succ:
                    QMessageBox.critical(self, tr_ui("creator.dlg_delete_error_title", "Fehler beim Löschen"),
                        f"Das Repertoire konnte nicht vollständig gelöscht werden.\nWindows verweigert den Zugriff (Datei evtl. noch gesperrt).\n\nDetails: {msg}")
                    return

            # Ensure backend is cleared if it was pointing to this repo
            if self.backend and getattr(self.backend, 'active_repo_name', None) == name:
                self.backend.close()
                self.backend.active_repo_name = None

            # 3. Notify all application windows
            for w in QApplication.topLevelWidgets():
                if hasattr(w, "on_repertoire_deleted"):
                    try: w.on_repertoire_deleted()
                    except Exception: pass
                if hasattr(w, "change_repertoire"):
                    try:
                        if getattr(getattr(w, "repertoire_manager", None), "active_repertoire_name", None) == name:
                            w.repertoire_manager.core.active_repertoire_name = None
                            if hasattr(w, "sorted_repo_names") and w.sorted_repo_names and name in w.sorted_repo_names:
                                w.sorted_repo_names.remove(name)
                            next_repo = w.sorted_repo_names[0] if getattr(w, "sorted_repo_names", None) else None
                            w.change_repertoire(next_repo)
                        w.refresh_repertoire_buttons()
                    except Exception: pass

            invalidate_repertoire_levels_cache()
            _scaled_pixmap_cache.clear()

            # 4. Refresh dropdown with the first remaining repo, or clear
            remaining_repos = RepertoireService().get_all_repertoires()
            next_target = remaining_repos[0] if remaining_repos else None
            self.populate_active_repo_dropdown(target_repo=next_target)
            if next_target:
                self.ensure_backend_for_active_repo()
                self.refresh_creator_info()
            else:
                if self.backend:
                    self.backend.close()
                    self.backend.active_repo_name = None
                self.lbl_cr_name.setText("-")
                self.txt_cr_desc.clear()
                self.tbl_cr_levels.setRowCount(0)

            # Also refresh trainer cards if page exists
            if hasattr(self, 'refresh_trainer_repertoire_cards'):
                if getattr(self, 'initial_section', 'trainer') == 'trainer' and self._is_page_built(getattr(self, 'page_trainer_repos', None)):
                    self.refresh_trainer_repertoire_cards()
                else:
                    self._trainer_cards_dirty = True

            QMessageBox.information(self, tr_ui("common.success", "Erfolg"), f"Repertoire '{name}' wurde gelöscht.")

    # ─── PAGE 4.2: Analyse & Wartung (Task-Center) & Data Reset (Creator) ────

    def init_page_creator_alt_moves(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(20))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.page_cr_analysis_title", "Analyse & Wartung (Task-Center)"),
            tr_ui("settings.page_cr_analysis_sub", "Starte Lichess-Datenbank-Imports, Stockfish Engine-Scans und verwalte gespeicherte Analysedaten."),
            tr_ui("settings.badge_cr_analysis", "🛠️ Creator · Analyse")
        ))

        # 1. ⚡ Task-Center Launchpad Card
        g_hub = QGroupBox(tr_widget("repo_settings.task_center_card_title", "⚡ Aufgaben- & Analyse-Zentrum (Hintergrund)"))
        v_hub = QVBoxLayout(g_hub)
        v_hub.setSpacing(scale(14))

        lbl_hub_desc = QLabel(tr_ui(
            "repo_settings.task_center_card_desc",
            "Starte Lichess-Datenbank-Imports, Stockfish Engine-Scans (Alternativ gute Züge & Überleitungen) sowie die "
            "Multi-Repertoire Batch-Wartung im eigenständigen <b>Aufgaben- & Analyse-Zentrum</b>.<br>"
            "<span style='color: #64748b;'>Alle Aufgaben laufen vollständig entkoppelt im Hintergrund – du kannst die Einstellungen "
            "schließen, ungestört im Repertoire weiterarbeiten oder jederzeit zwischen Kursen wechseln.</span>"
        ))
        lbl_hub_desc.setWordWrap(True)
        lbl_hub_desc.setStyleSheet(f"font-size: {scale(12)}px; color: #334155; line-height: 1.4;")
        v_hub.addWidget(lbl_hub_desc)

        # Live background status banner inside card
        self.lbl_hub_live_status = QLabel()
        self.lbl_hub_live_status.setWordWrap(True)
        v_hub.addWidget(self.lbl_hub_live_status)

        # Launchpad Action Buttons
        h_hub_btns = QHBoxLayout()
        h_hub_btns.setSpacing(scale(10))

        self.btn_open_task_single = QPushButton(tr_ui("repo_settings.btn_open_task_single", "🎯 Einzelnes Repertoire analysieren"))
        self.btn_open_task_single.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_task_single.clicked.connect(lambda: self.open_task_center(initial_tab=0))

        self.btn_open_task_batch = QPushButton(tr_ui("repo_settings.btn_open_task_batch", "🚜 Wartungs-Batch (Multi) öffnen"))
        self.btn_open_task_batch.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_task_batch.clicked.connect(lambda: self.open_task_center(initial_tab=1))

        self.btn_open_task_queue = QPushButton(tr_ui("repo_settings.btn_open_task_queue", "📋 Warteschlange & Verlauf").replace("&", "&&").replace("&&&&", "&&"))
        self.btn_open_task_queue.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_task_queue.clicked.connect(lambda: self.open_task_center(initial_tab=2))

        h_hub_btns.addWidget(self.btn_open_task_single, stretch=2)
        h_hub_btns.addWidget(self.btn_open_task_batch, stretch=2)
        h_hub_btns.addWidget(self.btn_open_task_queue, stretch=1)
        v_hub.addLayout(h_hub_btns)

        layout.addWidget(g_hub)

        # 2. 🔑 Lichess API-Token Status Card
        g_token = QGroupBox(tr_widget("repo_settings.lichess_token_card_title", "🔑 Lichess API-Token Status"))
        v_token = QVBoxLayout(g_token)
        v_token.setSpacing(scale(10))

        self.lbl_lich_token_status = QLabel()
        self.lbl_lich_token_status.setWordWrap(True)
        self.lbl_lich_token_status.setStyleSheet(f"font-size: {scale(12)}px; padding: {scale(2)}px 0;")
        v_token.addWidget(self.lbl_lich_token_status)

        h_token_btns = QHBoxLayout()
        self.btn_token_setup = QPushButton(tr_widget("lichess_token.btn_setup_card", "🔑 Token einrichten"))
        self.btn_token_setup.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_token_setup.clicked.connect(self.open_lichess_token_dialog)
        self.btn_token_test = QPushButton(tr_widget("lichess_token.btn_test_card", "🧪 Testen"))
        self.btn_token_test.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_token_test.clicked.connect(self.test_lichess_token_quick)
        self.btn_token_edit = QPushButton(tr_widget("lichess_token.btn_edit_card", "✏️ Ändern"))
        self.btn_token_edit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_token_edit.clicked.connect(self.open_lichess_token_dialog)
        h_token_btns.addWidget(self.btn_token_setup)
        h_token_btns.addWidget(self.btn_token_test)
        h_token_btns.addWidget(self.btn_token_edit)
        h_token_btns.addStretch()
        v_token.addLayout(h_token_btns)

        self.btn_lich_fix_token = QPushButton(tr_widget("lichess_token.btn_fix_token", "🔑 Token jetzt korrigieren / erneuern"))
        self.btn_lich_fix_token.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_lich_fix_token.setProperty("class", "Danger")
        self.btn_lich_fix_token.clicked.connect(self.open_lichess_token_dialog)
        self.btn_lich_fix_token.setVisible(False)
        v_token.addWidget(self.btn_lich_fix_token)

        layout.addWidget(g_token)

        # 3. 🗑️ Data Reset & Cleanup Card
        g_reset = QGroupBox(tr_widget("repo_settings.data_reset_card_title", "🗑️ Analyse- & Lichess-Daten zurücksetzen"))
        v_reset = QVBoxLayout(g_reset)
        v_reset.setSpacing(0)

        self.btn_reset_eng = QPushButton(tr_widget("repo_settings.btn_reset_engine", "🗑️ Analysen zurücksetzen..."))
        self.btn_reset_eng.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reset_eng.setToolTip(tr_ui("repo_settings.btn_reset_engine_tip", "Setzt vorhandene Engine-Analysen (Tiefe, Alternativ-Züge) für dieses oder alle Repertoires zurück."))
        self.btn_reset_eng.clicked.connect(self.prompt_reset_engine_analysis)
        v_reset.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.lbl_engine_reset_section_clean", "Stockfish Engine-Analysen (Alternativ-Züge & Tiefe)"),
            tr_ui("repo_settings.lbl_engine_reset_sub", "Setzt gespeicherte Engine-Analysen zurück, ohne deine Züge oder Kommentare zu verändern."),
            self.btn_reset_eng,
            is_last=False
        ))

        w_del_lich = QWidget()
        h_del = QHBoxLayout(w_del_lich)
        h_del.setContentsMargins(0, 0, 0, 0)
        h_del.setSpacing(scale(8))
        self.btn_del_lich = QPushButton()
        self.btn_del_lich.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_del_lich.clicked.connect(self.delete_active_lichess_data)

        self.btn_del_all_lich = QPushButton(tr_widget("repo_settings.btn_delete_all_lichess", "🗑️ Alle Elo-Bereiche löschen"))
        self.btn_del_all_lich.setProperty("class", "Danger")
        self.btn_del_all_lich.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_del_all_lich.setToolTip(tr_ui("repo_settings.btn_delete_all_lichess_tooltip", "Löscht alle Lichess-Daten sämtlicher Elo-Bereiche aus diesem Repertoire."))
        self.btn_del_all_lich.clicked.connect(self.delete_all_lichess_data)

        h_del.addWidget(self.btn_del_lich)
        h_del.addWidget(self.btn_del_all_lich)
        v_reset.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.lbl_lichess_reset_section_clean", "Lichess-Datenbank & Popularitäts-Daten"),
            tr_ui("repo_settings.lbl_lichess_reset_sub", "Löscht heruntergeladene Lichess-Statistiken für die aktuelle Elo-Stufe oder alle Elo-Bereiche."),
            w_del_lich,
            is_last=True
        ))

        self._update_delete_lichess_button_text()
        layout.addWidget(g_reset)

        # Unparented compatibility widgets for legacy callers / tests
        self.spin_scan_depth = NoWheelSpinBox(); self.spin_scan_depth.setRange(10, 50); self.spin_scan_depth.setValue(18)
        self.combo_scan_threads = NoWheelComboBox()
        for i in range(1, multiprocessing.cpu_count() + 1): self.combo_scan_threads.addItem(str(i))
        self.combo_scan_threads.setCurrentText(str(max(1, int(multiprocessing.cpu_count() * 0.25))))
        self.chk_eng_reuse_courses = QCheckBox()
        self.chk_eng_reuse_courses.setChecked(self.get_config().get("engine_reuse_courses", True))
        self.btn_start_eng_scan = QPushButton(tr_widget("repo_settings.btn_start_scan", "🚀 Engine-Scan starten"))
        self.pb_scan = QProgressBar()
        self.lbl_scan_status = QLabel(tr_ui("repo_settings.status_ready", "Bereit"))
        self.chk_lich_reuse_courses = QCheckBox()
        self.chk_lich_reuse_courses.setChecked(self.get_config().get("lichess_reuse_courses", True))
        self.combo_lich_max_age = NoWheelComboBox()
        self.combo_lich_max_age.addItem(tr_ui("repo_settings.age_180_days", "Max. 6 Monate alt (Empfohlen)"), 180)
        self.btn_start_lich_fetch = QPushButton(tr_widget("repo_settings.btn_fetch", "📡 Daten laden & Scores berechnen"))
        self.pb_lich = QProgressBar()
        self.lbl_lich_status = QLabel(tr_ui("repo_settings.status_waiting", "Warte auf Start..."))

        self.s_d = self.spin_scan_depth
        self.c_threads = self.combo_scan_threads
        self.btn_fetch = self.btn_start_lich_fetch
        self.btn_delete_lichess = self.btn_del_lich
        self.btn_delete_all_lichess = self.btn_del_all_lich
        self.btn_start_eng = self.btn_start_eng_scan
        self.pb_eng = self.pb_scan
        self.l_eng_status = self.lbl_scan_status

        layout.addStretch()
        self._refresh_token_status_card()
        self._connect_task_manager_status()

    def _connect_task_manager_status(self):
        from opening_fenix.core.services.task_manager_service import get_task_manager
        tm = get_task_manager()
        tm.task_started.connect(lambda *_: self._refresh_hub_live_status())
        tm.task_progress.connect(lambda *_: self._refresh_hub_live_status())
        tm.task_finished.connect(lambda *_: self._refresh_hub_live_status())
        tm.queue_updated.connect(self._refresh_hub_live_status)
        self._refresh_hub_live_status()

    def _refresh_hub_live_status(self):
        if 'lbl_hub_live_status' not in self.__dict__ or not self.lbl_hub_live_status:
            return
        from PyQt6 import sip
        if sip.isdeleted(self.lbl_hub_live_status):
            return
        from opening_fenix.core.services.task_manager_service import get_task_manager
        tm = get_task_manager()
        job = tm.get_current_job()
        if job:
            q_len = len(tm.get_queue())
            q_info = f" (+{q_len})" if q_len > 0 else ""
            status_txt = tr_ui(
                "repo_settings.hub_status_running",
                "⚡ <b>Aktiv im Hintergrund:</b> {title}{queue} — {pct}% ({status})",
                title=job.title, queue=q_info, pct=job.progress, status=job.status_message or "..."
            )
            self.lbl_hub_live_status.setText(status_txt)
            self.lbl_hub_live_status.setStyleSheet(f"""
                QLabel {{
                    background-color: rgba(2, 132, 199, 0.10);
                    color: #0369a1;
                    border: 1px solid rgba(2, 132, 199, 0.30);
                    border-radius: {scale(6)}px;
                    padding: {scale(8)}px {scale(12)}px;
                    font-size: {scale(12)}px;
                }}
            """)
        else:
            self.lbl_hub_live_status.setText(tr_ui("repo_settings.hub_status_idle", "🟢 <b>Status:</b> Bereit – aktuell laufen keine Hintergrund-Aufgaben."))
            self.lbl_hub_live_status.setStyleSheet(f"""
                QLabel {{
                    background-color: #f8fafc;
                    color: #475569;
                    border: 1px solid #e2e8f0;
                    border-radius: {scale(6)}px;
                    padding: {scale(8)}px {scale(12)}px;
                    font-size: {scale(12)}px;
                }}
            """)

    def toggle_engine_scan(self):
        self.open_task_center(initial_tab=0)

    def prompt_reset_engine_analysis(self):
        from opening_fenix.core.services.task_manager_service import get_task_manager
        if (hasattr(self, 'w_eng') and self.w_eng and self.w_eng.isRunning()) or get_task_manager().is_running():
            QMessageBox.warning(self, tr_ui("common.warning", "Hinweis"),
                                tr_ui("repo_settings.err_analysis_running", "Bitte stoppe zuerst die laufende Engine-Analyse."))
            return

        backend = self.ensure_backend_for_active_repo()
        active_repo = backend.active_repo_name if backend else None

        from opening_fenix.core.services.repertoire_service import RepertoireService
        all_repos = RepertoireService().get_all_repertoires()
        if not all_repos:
            QMessageBox.information(self, tr_ui("common.info", "Info"), tr_ui("repo_settings.no_repertoires", "Keine Repertoires gefunden."))
            return

        dlg = QDialog(self)
        dlg.setWindowTitle(tr_ui("repo_settings.reset_engine_title", "⚠️ Engine-Analysen zurücksetzen"))
        dlg.setMinimumWidth(scale(480))
        layout = QVBoxLayout(dlg)
        layout.setSpacing(scale(14))

        # Warning Card Box
        warn_card = QFrame()
        warn_card.setStyleSheet("""
            QFrame {
                background-color: #fff8e1;
                border: 1px solid #ffe082;
                border-radius: 6px;
                padding: 10px;
            }
        """)
        v_warn = QVBoxLayout(warn_card)
        lbl_warn_title = QLabel(tr_ui("repo_settings.reset_warn_heading", "<b>⚠️ Achtung: Was bewirkt das Zurücksetzen?</b>"))
        lbl_warn_title.setStyleSheet("color: #b78103; font-size: 13px;")
        v_warn.addWidget(lbl_warn_title)

        lbl_warn_body = QLabel(tr_ui(
            "repo_settings.reset_warn_body",
            "• Gespeicherte Suchtiefen, Alternativ-Züge und Engine-Bewertungen werden gelöscht.<br>"
            "• <b>Deine Repertoire-Züge, Varianten, Notizen und Trainings-Fortschritte (Leitner-Boxen) bleiben zu 100% erhalten!</b><br>"
            "• Nach dem Zurücksetzen kannst du den Engine-Scan neu starten, um alle Stellungen mit dem neuen, vollständigen System zu analysieren."
        ))
        lbl_warn_body.setWordWrap(True)
        lbl_warn_body.setStyleSheet("color: #444; font-size: 12px; line-height: 1.4;")
        v_warn.addWidget(lbl_warn_body)
        layout.addWidget(warn_card)

        # Scope selection
        lbl_scope = QLabel(tr_ui("repo_settings.reset_scope_label", "<b>Umfang auswählen:</b>"))
        layout.addWidget(lbl_scope)

        rb_current = QRadioButton(tr_ui("repo_settings.reset_scope_current", "Nur aktuelles Repertoire zurücksetzen ('{repo}')", repo=active_repo or "Keines"))
        rb_all = QRadioButton(tr_ui("repo_settings.reset_scope_all", "Für ALLE Repertoires im Profil zurücksetzen ({count} Repertoires)", count=len(all_repos)))
        if active_repo:
            rb_current.setChecked(True)
        else:
            rb_current.setEnabled(False)
            rb_all.setChecked(True)

        layout.addWidget(rb_current)
        layout.addWidget(rb_all)

        # Checkbox for global engine cache
        chk_cache = QCheckBox(tr_ui("repo_settings.reset_clear_cache", "Auch gespeicherte Alternativ-Züge aus dem globalen Engine-Cache entfernen"))
        chk_cache.setChecked(True)
        chk_cache.setToolTip(tr_ui("repo_settings.reset_clear_cache_tip", "Empfohlen: Stellt sicher, dass alte, unvollständige Alternativ-Züge nicht erneut übernommen werden."))
        layout.addWidget(chk_cache)

        # Dialog Buttons
        h_btns = QHBoxLayout()
        btn_cancel = QPushButton(tr_ui("common.cancel", "Abbrechen"))
        btn_cancel.clicked.connect(dlg.reject)

        btn_confirm = QPushButton(tr_ui("repo_settings.btn_confirm_reset", "🗑️ Jetzt zurücksetzen"))
        btn_confirm.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_confirm.setStyleSheet("""
            QPushButton {
                background-color: #d32f2f;
                color: white;
                font-weight: bold;
                border-radius: 4px;
                padding: 6px 16px;
            }
            QPushButton:hover {
                background-color: #b71c1c;
            }
        """)
        btn_confirm.clicked.connect(dlg.accept)

        h_btns.addStretch()
        h_btns.addWidget(btn_cancel)
        h_btns.addWidget(btn_confirm)
        layout.addLayout(h_btns)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        from opening_fenix.core.services.analysis_service import (
            reset_repertoire_engine_analysis,
            reset_all_repertoires_engine_analysis
        )
        clear_cache = chk_cache.isChecked()

        try:
            if rb_current.isChecked() and active_repo:
                count = reset_repertoire_engine_analysis(active_repo)
                if clear_cache:
                    from opening_fenix.core.services.engine_cache_service import EngineCacheService
                    EngineCacheService().clear_alternate_moves()
                msg = tr_ui(
                    "repo_settings.reset_success_single",
                    "Die Engine-Analysen von {count} Stellungen im Repertoire '{repo}' wurden erfolgreich zurückgesetzt.",
                    count=count, repo=active_repo
                )
            else:
                total, details = reset_all_repertoires_engine_analysis(clear_global_cache=clear_cache)
                msg = tr_ui(
                    "repo_settings.reset_success_all",
                    "Die Engine-Analysen von insgesamt {count} Stellungen in {num_repos} Repertoires wurden erfolgreich zurückgesetzt.",
                    count=total, num_repos=len(all_repos)
                )

            QMessageBox.information(self, tr_ui("common.success", "Erfolg"), msg)
            self.lbl_scan_status.setText(tr_ui("repo_settings.status_reset_done", "Analysen zurückgesetzt. Bereit für neuen Scan."))
            self.pb_scan.setValue(0)
            self.refresh_creator_info()
        except Exception as e:
            QMessageBox.critical(self, tr_ui("common.error", "Fehler"), f"Fehler beim Zurücksetzen der Analysen: {e}")

    def toggle_lichess_fetch(self):
        self.open_task_center(initial_tab=0)

    def _update_delete_lichess_button_text(self):
        if 'btn_del_lich' not in self.__dict__ or not self.btn_del_lich:
            return
        elo_display = ""
        if 'combo_cr_elo' in self.__dict__ and self.combo_cr_elo:
            elo_display = self.combo_cr_elo.currentText()
        if not elo_display:
            elo_display = get_elo_display("high")
        text = tr_widget("repo_settings.btn_delete_lichess", "🗑️ Daten für diese Elo löschen: {elo}", elo=elo_display)
        if elo_display not in text:
            text = f"{text}: {elo_display}"
        self.btn_del_lich.setText(text)
        self.btn_del_lich.setToolTip(tr_ui("repo_settings.btn_delete_lichess_tooltip", "Löscht nur die Lichess-Daten für die aktuell ausgewählte Elo-Stufe ({elo}).", elo=elo_display))

    def delete_active_lichess_data(self):
        from opening_fenix.core.services.task_manager_service import get_task_manager
        if (hasattr(self, 'w_lich') and self.w_lich and self.w_lich.isRunning()) or get_task_manager().is_running():
            QMessageBox.warning(self, tr_ui("common.warning", "Hinweis"),
                                tr_ui("repo_settings.err_import_running", "Bitte warte, bis der laufende Import abgeschlossen ist."))
            return

        backend = self.ensure_backend_for_active_repo()
        if not backend or not backend.active_repo_name: return
        elo_display = self.combo_cr_elo.currentText() if hasattr(self, 'combo_cr_elo') and self.combo_cr_elo else get_elo_display("high")
        title = tr_ui("repo_settings.dialog_delete_title", "Löschen")
        prompt = tr_ui("repo_settings.dialog_delete_single_elo_prompt",
                       "Lichess-Daten für '{elo}' wirklich löschen?",
                       elo=elo_display)
        if QMessageBox.question(self, title, prompt, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            target_elo = get_elo_internal(elo_display)
            cnt = 0
            if hasattr(backend, 'delete_lichess_data') and getattr(backend, 'session', None):
                ok, msg = backend.delete_lichess_data(target_elo)
                try:
                    cnt = int(msg.split()[0])
                except (ValueError, IndexError):
                    cnt = 0
            else:
                from opening_fenix.core.db.database import DatabaseManager
                from opening_fenix.core.db.models import LichessData
                db = DatabaseManager(get_repertoire_db_path(backend.active_repo_name))
                sess = db.get_session()
                cnt = sess.query(LichessData).filter(LichessData.elo_range == target_elo).delete()
                sess.commit()
                sess.close()
                db.close()
            success_msg = tr_ui("repo_settings.dialog_delete_single_elo_success",
                                "{count} Lichess-Einträge für '{elo}' gelöscht.",
                                count=cnt, elo=elo_display)
            QMessageBox.information(self, tr_ui("common.success", "Erfolg"), success_msg)
            self.refresh_creator_info()

    def delete_all_lichess_data(self):
        from opening_fenix.core.services.task_manager_service import get_task_manager
        if (hasattr(self, 'w_lich') and self.w_lich and self.w_lich.isRunning()) or get_task_manager().is_running():
            QMessageBox.warning(self, tr_ui("common.warning", "Hinweis"),
                                tr_ui("repo_settings.err_import_running", "Bitte warte, bis der laufende Import abgeschlossen ist."))
            return

        backend = self.ensure_backend_for_active_repo()
        if not backend or not backend.active_repo_name: return
        repo_name = backend.active_repo_name
        title = tr_ui("repo_settings.dialog_delete_title", "Löschen")
        prompt = tr_ui("repo_settings.dialog_delete_all_elo_prompt",
                       "Möchtest du wirklich die Lichess-Daten aller Elo-Bereiche für das Repertoire '{repo}' löschen?",
                       repo=repo_name)
        if QMessageBox.question(self, title, prompt, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            cnt = 0
            if hasattr(backend, 'delete_lichess_data') and getattr(backend, 'session', None):
                ok, msg = backend.delete_lichess_data(None)
                try:
                    cnt = int(msg.split()[0])
                except (ValueError, IndexError):
                    cnt = 0
            else:
                from opening_fenix.core.db.database import DatabaseManager
                from opening_fenix.core.db.models import LichessData, Metadata
                db = DatabaseManager(get_repertoire_db_path(backend.active_repo_name))
                sess = db.get_session()
                cnt = sess.query(LichessData).delete()
                sess.query(Metadata).filter_by(key="lichess_elo").delete()
                sess.commit()
                sess.close()
                db.close()
            success_msg = tr_ui("repo_settings.dialog_delete_all_elo_success",
                                "{count} Lichess-Einträge aller Elo-Bereiche für '{repo}' gelöscht.",
                                count=cnt, repo=repo_name)
            QMessageBox.information(self, tr_ui("common.success", "Erfolg"), success_msg)
            self.refresh_creator_info()

    def _refresh_token_status_card(self):
        """Update the token status label and button visibility in the Lichess scan page."""
        if 'lbl_lich_token_status' not in self.__dict__:
            return
        from opening_fenix.core.services.lichess_service import is_valid_token_string
        token = self.get_config().get("lichess_token", "")
        has_token = is_valid_token_string(token)
        if has_token:
            self.lbl_lich_token_status.setText(
                tr_ui("lichess_token.status_configured", "🔑 Lichess API-Token: Hinterlegt")
            )
            self.lbl_lich_token_status.setStyleSheet(f"color: #27ae60; font-size: {scale(12)}px; font-weight: 500;")
            self.btn_token_setup.setVisible(False)
            self.btn_token_test.setVisible(True)
            self.btn_token_edit.setVisible(True)
        else:
            self.lbl_lich_token_status.setText(
                tr_ui("lichess_token.status_missing_card", "Kein Lichess API-Token eingerichtet (Abfragen anonym mit strikten Limits)")
            )
            self.lbl_lich_token_status.setStyleSheet(f"color: #e67e22; font-size: {scale(12)}px; font-weight: 500;")
            self.btn_token_setup.setVisible(True)
            self.btn_token_test.setVisible(False)
            self.btn_token_edit.setVisible(False)

    def open_lichess_token_dialog(self):
        """Open the LichessTokenDialog and sync the token back to the settings."""
        from opening_fenix.gui.dialogs.lichess_token_dialog import LichessTokenDialog
        current_token = self.get_config().get("lichess_token", "")
        dlg = LichessTokenDialog(self, current_token=current_token)
        if dlg.exec():
            new_token = dlg.get_token()
            self.set_setting("lichess_token", new_token)
            if hasattr(self, 'txt_lichess_token'):
                self.txt_lichess_token.blockSignals(True)
                self.txt_lichess_token.setText(new_token)
                self.txt_lichess_token.blockSignals(False)
            self._refresh_token_status_card()

    def test_lichess_token_quick(self):
        """Quick in-place token test from the status card."""
        from opening_fenix.core.services.lichess_service import verify_lichess_token, is_valid_token_string
        token = self.get_config().get("lichess_token", "")
        if not is_valid_token_string(token):
            if hasattr(self, 'lbl_lich_token_status'):
                self.lbl_lich_token_status.setText("❌ " + tr_ui("lichess_token.status_none", "Noch kein Lichess-Token hinterlegt."))
                self.lbl_lich_token_status.setStyleSheet(f"color: #e74c3c; font-size: {scale(12)}px; font-weight: bold;")
            return
        if hasattr(self, 'lbl_lich_token_status'):
            self.lbl_lich_token_status.setText("⏳ " + tr_ui("lichess_token.checking", "Prüfe Token bei Lichess..."))
            self.lbl_lich_token_status.setStyleSheet(f"color: #2980b9; font-size: {scale(12)}px; font-weight: 500;")
        from opening_fenix.core.threads import QThread, pyqtSignal as _pySig

        class _TestWorker(QThread):
            done = _pySig(bool, str)
            def __init__(self, tok):
                super().__init__()
                self._tok = tok
            def run(self):
                from opening_fenix.core.services.lichess_service import verify_lichess_token as _v
                self.done.emit(*_v(self._tok))

        self._token_test_worker = _TestWorker(token)

        def on_result(success, msg):
            if not hasattr(self, 'lbl_lich_token_status'):
                return
            if success:
                self.lbl_lich_token_status.setText("✅ " + msg)
                self.lbl_lich_token_status.setStyleSheet(f"color: #27ae60; font-size: {scale(12)}px; font-weight: bold;")
            else:
                self.lbl_lich_token_status.setText("❌ " + msg)
                self.lbl_lich_token_status.setStyleSheet(f"color: #e74c3c; font-size: {scale(12)}px; font-weight: bold;")

        self._token_test_worker.done.connect(on_result)
        self._token_test_worker.start()

    def _test_global_lichess_token(self):
        """Quick in-place token test for the global trainer Analysis page."""
        from opening_fenix.core.services.lichess_service import verify_lichess_token, is_valid_token_string
        token = self.get_config().get("lichess_token", "")
        if not hasattr(self, 'lbl_global_token_status'):
            return
        if not is_valid_token_string(token):
            self.lbl_global_token_status.setText("❌ " + tr_ui("lichess_token.status_none", "Noch kein Lichess-Token hinterlegt."))
            self.lbl_global_token_status.setStyleSheet(f"color: #e74c3c; font-size: {scale(12)}px; font-weight: bold;")
            return
        self.lbl_global_token_status.setText("⏳ " + tr_ui("lichess_token.checking", "Prüfe Token bei Lichess..."))
        self.lbl_global_token_status.setStyleSheet(f"color: #2980b9; font-size: {scale(12)}px; font-weight: 500;")
        from opening_fenix.core.threads import QThread, pyqtSignal as _pySig

        class _GlobalTestWorker(QThread):
            done = _pySig(bool, str)
            def __init__(self, tok):
                super().__init__()
                self._tok = tok
            def run(self):
                from opening_fenix.core.services.lichess_service import verify_lichess_token as _v
                self.done.emit(*_v(self._tok))

        self._global_token_test_worker = _GlobalTestWorker(token)

        def on_result(success, msg):
            if not hasattr(self, 'lbl_global_token_status'):
                return
            if success:
                self.lbl_global_token_status.setText("✅ " + msg)
                self.lbl_global_token_status.setStyleSheet(f"color: #27ae60; font-size: {scale(12)}px; font-weight: bold;")
            else:
                self.lbl_global_token_status.setText("❌ " + msg)
                self.lbl_global_token_status.setStyleSheet(f"color: #e74c3c; font-size: {scale(12)}px; font-weight: bold;")

        self._global_token_test_worker.done.connect(on_result)
        self._global_token_test_worker.start()

    # ─── PAGE 4.3: Import & Export (Creator) ────────────────────────────────

    def init_page_creator_imex(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(20))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.page_cr_imex_title", "Import & Export"),
            tr_ui("settings.page_cr_imex_sub", "Importiere PGN-Dateien oder Chessable-Kurse und exportiere dein Repertoire in verschiedenen Formaten."),
            tr_ui("settings.badge_cr_imex", "🛠️ Creator · Datenaustausch")
        ))

        g_imp = QGroupBox(tr_widget("repo_settings.import_title", "📥 Import"))
        v_imp = QVBoxLayout(g_imp)
        v_imp.setSpacing(0)

        w_imp_pgn = QWidget()
        h_imp = QHBoxLayout(w_imp_pgn)
        h_imp.setContentsMargins(0, 0, 0, 0)
        h_imp.setSpacing(scale(8))
        btn_paste = QPushButton(tr_widget("repo_settings.btn_paste_pgn", "📋 PGN Text einfügen"))
        btn_paste.clicked.connect(lambda: self.main_window.paste_pgn_dialog() if self.main_window and hasattr(self.main_window, 'paste_pgn_dialog') else None)
        btn_file = QPushButton(tr_widget("repo_settings.btn_select_pgn_file", "📄 PGN Datei auswählen"))
        btn_file.clicked.connect(lambda: self.main_window.import_pgn_file_dialog() if self.main_window and hasattr(self.main_window, 'import_pgn_file_dialog') else None)
        h_imp.addWidget(btn_paste); h_imp.addWidget(btn_file)
        v_imp.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.lbl_import_pgn_row", "PGN-Varianten importieren"),
            tr_ui("repo_settings.lbl_import_pgn_sub", "Fügt PGN-Text aus der Zwischenablage oder einer Datei in das aktuelle Repertoire ein."),
            w_imp_pgn,
            is_last=False
        ))

        w_imp_draw = QWidget()
        h_imp_draw = QHBoxLayout(w_imp_draw)
        h_imp_draw.setContentsMargins(0, 0, 0, 0)
        h_imp_draw.setSpacing(scale(8))
        btn_draw_paste = QPushButton(tr_widget("repo_settings.btn_paste_pgn", "📋 PGN Text einfügen"))
        btn_draw_paste.clicked.connect(lambda: self.main_window.paste_pgn_drawings_dialog() if self.main_window and hasattr(self.main_window, 'paste_pgn_drawings_dialog') else None)
        btn_draw_file = QPushButton(tr_widget("repo_settings.btn_select_pgn_file", "📄 PGN Datei auswählen"))
        btn_draw_file.clicked.connect(lambda: self.main_window.import_pgn_drawings_file_dialog() if self.main_window and hasattr(self.main_window, 'import_pgn_drawings_file_dialog') else None)
        h_imp_draw.addWidget(btn_draw_paste); h_imp_draw.addWidget(btn_draw_file)
        v_imp.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.lbl_import_drawings_row", "Nur Zeichnungen aus PGN importieren"),
            tr_ui("repo_settings.lbl_import_drawings_sub", "Übernimmt ausschließlich Pfeile und Feldmarkierungen für bereits vorhandene Positionen (ohne Züge oder Level)."),
            w_imp_draw,
            is_last=False
        ))

        btn_course_assistant = QPushButton(tr_widget("repo_settings.btn_course_assistant", "⚡ Kurs-Import-Assistent (Chessable PGN)"))
        btn_course_assistant.clicked.connect(lambda: self.main_window.import_course_dialog() if self.main_window and hasattr(self.main_window, 'import_course_dialog') else None)
        v_imp.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.lbl_course_assistant_row", "Kurs-Import-Assistent"),
            tr_ui("repo_settings.lbl_course_assistant_sub", "Strukturierter Import kompletter PGN-Kurse mit automatischer Level-Erkennung."),
            btn_course_assistant,
            is_last=True
        ))
        layout.addWidget(g_imp)

        g_exp = QGroupBox(tr_widget("repo_settings.export_management_title", "📤 Export & Management"))
        v_exp = QVBoxLayout(g_exp)
        v_exp.setSpacing(0)

        w_exp_btns = QWidget()
        h_exp = QHBoxLayout(w_exp_btns)
        h_exp.setContentsMargins(0, 0, 0, 0)
        h_exp.setSpacing(scale(8))
        btn_book = QPushButton(tr_widget("repo_settings.btn_export_book", "📖 Lehrbuch (PDF)"))
        btn_book.clicked.connect(self.export_book_direct_dialog)
        btn_export = QPushButton(tr_widget("repo_settings.btn_export_simple", "📤 Export (PGN/DB)"))
        btn_export.clicked.connect(self.export_repertoire_dialog)
        btn_copy = QPushButton(tr_widget("repo_settings.btn_copy_course", "👯 Gesamten Kurs kopieren"))
        btn_copy.clicked.connect(self.copy_active_course)
        h_exp.addWidget(btn_book); h_exp.addWidget(btn_export); h_exp.addWidget(btn_copy)
        v_exp.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.lbl_export_row", "Repertoire exportieren oder duplizieren"),
            tr_ui("repo_settings.lbl_export_sub", "Exportiert als druckfertiges Lehrbuch (PDF/HTML), PGN, Datenbank oder erstellt eine Kopie."),
            w_exp_btns,
            is_last=False
        ))

        btn_share = QPushButton(tr_widget("repo_settings.btn_prepare_share", "🚀 Gesamten Kurs zum Teilen vorbereiten"))
        btn_share.clicked.connect(self.prepare_course_share)
        v_exp.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.lbl_share_row", "Kurs-Paket zum Teilen erstellen"),
            tr_ui("repo_settings.lbl_share_sub", "Exportiert alle Level als separate PGN-Dateien in das Kursverzeichnis."),
            btn_share,
            is_last=True
        ))
        layout.addWidget(g_exp)

        layout.addStretch()

    def export_book_direct_dialog(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend: return
        d = ExportDialog(backend, self)
        d.r_book.setChecked(True)
        if d.exec() == QDialog.DialogCode.Accepted:
            self._handle_export_result(backend, d.result_data)

    def export_repertoire_dialog(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend: return
        d = ExportDialog(backend, self)
        if d.exec() == QDialog.DialogCode.Accepted:
            self._handle_export_result(backend, d.result_data)

    def _handle_export_result(self, backend, result):
        if not result:
            return
        fmt, scope, transpos, max_l, lang = result[:5]
        est = result[5] if len(result) > 5 else None
        est_total = est.get("estimated_moves", 0) if isinstance(est, dict) else 0

        if fmt == "pgn":
            start_fen = None
            if scope == "current":
                if hasattr(backend, "window") and backend.window and hasattr(backend.window, "board_widget"):
                    start_fen = backend.window.board_widget.board.fen()

            p = QProgressDialog(tr_ui("export.progress_label", "Exportiere Züge..."), tr_ui("export.btn_cancel", "Abbrechen"), 0, est_total or 0, self)
            p.setWindowModality(Qt.WindowModality.WindowModal)
            p.setMinimumDuration(300)

            def update_progress(count):
                if est_total > 0:
                    p.setValue(min(count, est_total))
                    p.setLabelText(tr_ui("export.progress_label", "Exportiere Züge ({curr} / {total})...", curr=f"{count:,}", total=f"{est_total:,}"))
                else:
                    p.setValue(count)
                return p.wasCanceled()

            pgn = backend.export_pgn(start_fen, transpos, update_progress, max_l, language=lang)
            if pgn:
                path, _ = QFileDialog.getSaveFileName(self, "Export Speichern", f"{backend.active_repo_name}.pgn", "PGN (*.pgn)")
                if path:
                    with open(path, "w", encoding="utf-8") as f: f.write(pgn)
                    QMessageBox.information(self, "Erfolg", "PGN erfolgreich exportiert.")

        elif fmt == "book":
            book_fmt = est.get("book_format", "pdf") if isinstance(est, dict) else "pdf"
            ext_filter = "PDF-Dokument (*.pdf)" if book_fmt == "pdf" else "HTML-Webseite (*.html)"
            default_ext = ".pdf" if book_fmt == "pdf" else ".html"
            default_name = f"{backend.active_repo_name} - Lehrbuch{default_ext}"
            doc_dir = os.path.expanduser("~/Documents")
            if not os.path.isdir(doc_dir):
                doc_dir = os.path.expanduser("~")
            initial_path = os.path.join(doc_dir, default_name)

            path, _ = QFileDialog.getSaveFileName(self, "Lehrbuch Speichern", initial_path, ext_filter)
            if not path:
                return

            from opening_fenix.core.threads import BookExportThread
            db_path = getattr(backend, "db_path", None) or get_repertoire_db_path(backend.active_repo_name)

            p = QProgressDialog(tr_ui("export.progress_book", "Erstelle Repertoire-Lehrbuch..."), tr_ui("export.btn_cancel", "Abbrechen"), 0, 100, self)
            p.setWindowModality(Qt.WindowModality.WindowModal)
            p.setMinimumDuration(0)
            p.setAutoClose(False)
            p.setAutoReset(False)
            p.setValue(5)
            self._book_export_progress = p

            self._book_export_thread = BookExportThread(
                db_path=db_path,
                output_path=path,
                output_format=book_fmt,
                level=max_l,
                language=lang
            )

            def cleanup_progress():
                dlg = getattr(self, "_book_export_progress", None)
                if dlg:
                    self._book_export_progress = None
                    try:
                        dlg.blockSignals(True)
                        dlg.close()
                        dlg.deleteLater()
                    except Exception:
                        pass

            def on_progress(pct, msg):
                dlg = getattr(self, "_book_export_progress", None)
                if dlg:
                    dlg.setValue(pct)
                    dlg.setLabelText(msg)

            def on_success(final_file):
                cleanup_progress()
                res = QMessageBox.information(
                    self,
                    "Lehrbuch exportiert",
                    f"Das Repertoire-Lehrbuch wurde erfolgreich als {book_fmt.upper()} gespeichert:\n\n{final_file}\n\nMöchten Sie die Datei jetzt öffnen?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes
                )
                if res == QMessageBox.StandardButton.Yes:
                    try:
                        os.startfile(final_file)
                    except Exception:
                        import webbrowser
                        webbrowser.open(final_file)

            def on_error(err_msg):
                cleanup_progress()
                p_w = self if (self and self.isVisible()) else None
                QMessageBox.critical(p_w, "Exportfehler", f"Fehler beim Erstellen des Lehrbuchs:\n{err_msg}")

            def on_cancel():
                if hasattr(self, "_book_export_thread") and self._book_export_thread and self._book_export_thread.isRunning():
                    self._book_export_thread.cancel()
                cleanup_progress()

            p.canceled.connect(on_cancel)
            self._book_export_thread.progress_signal.connect(on_progress)
            self._book_export_thread.success_signal.connect(on_success)
            self._book_export_thread.error_signal.connect(on_error)

            self._book_export_thread.start()

    def copy_active_course(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend or not backend.active_repo_name: return
        old_name = backend.active_repo_name
        new_name, ok = QInputDialog.getText(self, "Kurs kopieren", "Name für die Kopie:", QLineEdit.EchoMode.Normal, f"{old_name} - Kopie")
        if not (ok and new_name and new_name != old_name): return
        import shutil
        old_dir = get_repertoire_dir(old_name)
        new_dir = os.path.join(os.path.dirname(old_dir), new_name)
        try:
            shutil.copytree(old_dir, new_dir)
            old_db = os.path.join(new_dir, f"{old_name}.db")
            new_db = os.path.join(new_dir, f"{new_name}.db")
            if os.path.exists(old_db): os.rename(old_db, new_db)
            self.populate_active_repo_dropdown()
            QMessageBox.information(self, "Erfolg", f"Kurs wurde als '{new_name}' kopiert.")
        except Exception as e: QMessageBox.critical(self, "Fehler", str(e))

    def prepare_course_share(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend or not backend.active_repo_name: return
        levels = backend.get_repertoire_levels()
        repo_dir = get_repertoire_dir(backend.active_repo_name)
        safe_name = re.sub(r'[\\/*?:"<>|]', '_', backend.active_repo_name)
        for lvl in levels:
            pgn = backend.export_pgn(max_l=lvl['order'], transpos_mode=2, language="en")
            if pgn:
                safe_lvl = re.sub(r'[\\/*?:"<>|]', '_', lvl['name'])
                with open(os.path.join(repo_dir, f"{safe_name} L{lvl['order']}-{safe_lvl}.pgn"), "w", encoding="utf-8") as f:
                    f.write(pgn)
        QMessageBox.information(self, "Fertig", "Alle Level wurden als separate PGNs exportiert.")
        try: os.startfile(os.path.abspath(repo_dir))
        except: pass

    # ─── PAGE 4.4: Backups & Restore (Creator) ──────────────────────────────

    def format_backup_details_text(self, b: dict) -> str:
        en_cnt = b.get("en_comments", 0)
        de_cnt = b.get("de_comments", 0)
        levels = b.get("levels_info", [])
        total_moves = b.get("total_moves", 0)
        pgns = b.get("pgn_resources", {})

        lines = []

        # 1. Comments
        if en_cnt > 0 or de_cnt > 0:
            lines.append(f"💬 {_fmt_int(en_cnt)} EN | {_fmt_int(de_cnt)} DE")
        else:
            lines.append(f"💬 {tr_ui('repo_settings.no_comments', 'Keine Kommentare')}")

        # 2. Levels (each level on a new line)
        if levels:
            levels_word = tr_ui("repo_settings.levels_label", "Level")
            tot_word = tr_ui("repo_settings.total_moves_unit", "Züge gesamt")
            moves_word = tr_ui("repo_settings.moves_unit", "Züge")
            lines.append(f"🎯 {len(levels)} {levels_word} [{_fmt_int(total_moves)} {tot_word}]:")
            for item in levels:
                lines.append(f"   • L{item['level']} ({item['name']}): {_fmt_int(item['moves'])} {moves_word}")
        else:
            lines.append(f"🎯 {tr_ui('repo_settings.no_levels', 'Keine Level')}")

        # 3. PGNs (each PGN resource category on a new line)
        if pgns:
            cat_map = {
                "Haupt-PGN": tr_ui("repo_settings.main_pgn", "Haupt-PGN"),
                "Typical Ideas": tr_ui("repo_settings.pgn_cat_typical_ideas", "Typische Ideen"),
                "Typical Motives": tr_ui("repo_settings.pgn_cat_typical_motives", "Typische Motive"),
                "Model Games": tr_ui("repo_settings.pgn_cat_model_games", "Musterpartien"),
                "Tactics": tr_ui("repo_settings.pgn_cat_tactics", "Taktiken"),
            }
            lines.append(f"📚 {tr_ui('repo_settings.pgn_resources_header', 'Extra-PGNs:')}")
            for cat, files_list in sorted(pgns.items()):
                cat_display = cat_map.get(cat, cat)
                if isinstance(files_list, list):
                    file_names = ", ".join(files_list[:3])
                    if len(files_list) > 3:
                        file_names += f" +{len(files_list)-3}"
                    lines.append(f"   • {cat_display}: {file_names}")
                elif isinstance(files_list, int):
                    lines.append(f"   • {cat_display}: {files_list}")
        else:
            lines.append(f"📚 {tr_ui('repo_settings.no_extra_pgns', 'Keine Extra-PGNs')}")

        return "\n".join(lines)

    def init_page_creator_backups(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(16))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("repo_settings.backups_title", "Repertoire-Backups & Wiederherstellung"),
            tr_ui("repo_settings.backups_sub", "Automatische und manuelle Sicherungspunkte deines Repertoires inklusive aller Partien, Kommentare und PGN-Ressourcen."),
            tr_ui("settings.badge_cr_backups", "🛠️ Creator · Backups")
        ))

        h_bar = QHBoxLayout()
        h_bar.setSpacing(scale(8))
        btn_now = QPushButton(tr_widget("repo_settings.btn_create_backup_now", "📸 Manuelles Backup jetzt erstellen"))
        btn_now.clicked.connect(self.create_manual_backup)
        h_bar.addWidget(btn_now)

        self.btn_export_backup_zip = QPushButton(tr_widget("repo_settings.btn_export_backup_zip", "📤 Backup exportieren (.zip)..."))
        self.btn_export_backup_zip.clicked.connect(self.export_external_backup_zip)
        h_bar.addWidget(self.btn_export_backup_zip)

        self.btn_import_backup_zip = QPushButton(tr_widget("repo_settings.btn_import_backup_zip", "📥 Backup importieren (.zip)..."))
        self.btn_import_backup_zip.clicked.connect(lambda: self.import_external_backup_zip())
        h_bar.addWidget(self.btn_import_backup_zip)

        h_bar.addStretch()
        layout.addLayout(h_bar)

        self.tbl_backups = QTableWidget()
        self.tbl_backups.setObjectName("BackupsTable")
        self.tbl_backups.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.tbl_backups.setColumnCount(4)
        self.tbl_backups.setHorizontalHeaderLabels([
            tr_ui("repo_settings.col_backup_date", "Datum & Uhrzeit"),
            tr_ui("repo_settings.col_backup_details", "Repertoire-Details"),
            tr_ui("repo_settings.col_backup_size", "Größe"),
            tr_ui("repo_settings.col_backup_action", "Aktion")
        ])
        self.tbl_backups.verticalHeader().setVisible(False)
        self.tbl_backups.setWordWrap(True)
        self.tbl_backups.horizontalHeader().setMinimumHeight(scale(38))
        self.tbl_backups.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.tbl_backups.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.tbl_backups.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_backups.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.tbl_backups.setColumnWidth(0, scale(155))
        self.tbl_backups.setColumnWidth(3, scale(180))
        self.tbl_backups.horizontalHeader().sectionResized.connect(self._on_backups_header_resized)
        layout.addWidget(self.tbl_backups)

    def _on_backups_header_resized(self, logical_index: int, old_size: int, new_size: int):
        if logical_index == 1 and old_size != new_size:
            self._schedule_backups_row_resize()

    def _schedule_backups_row_resize(self):
        if not getattr(self, "_backups_row_resize_pending", False):
            self._backups_row_resize_pending = True
            QTimer.singleShot(0, self._run_deferred_backups_row_resize)

    def _run_deferred_backups_row_resize(self):
        self._backups_row_resize_pending = False
        if not sip.isdeleted(self):
            self._adjust_backups_row_heights()

    def _adjust_backups_row_heights(self, force: bool = False):
        tbl = getattr(self, "tbl_backups", None)
        if tbl is None or sip.isdeleted(tbl) or tbl.rowCount() == 0:
            return
        col1_w = tbl.columnWidth(1)
        if not force and getattr(self, "_last_backups_col1_w", None) == col1_w:
            return
        self._last_backups_col1_w = col1_w
        min_row_h = getattr(self, "_backups_min_row_h", scale(85))
        tbl.resizeRowsToContents()
        pad_v = scale(12)
        for r in range(tbl.rowCount()):
            target_h = max(tbl.rowHeight(r) + pad_v, min_row_h)
            tbl.setRowHeight(r, target_h)

    def refresh_backups_list(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend or not backend.active_repo_name or not hasattr(self, 'tbl_backups'): return
        self._backups_dirty = False
        backups = list_repertoire_backups(backend.active_repo_name)
        self.tbl_backups.setUpdatesEnabled(False)
        try:
            clear_table_safely(self.tbl_backups, widget_cols=(3,))
            self.tbl_backups.setRowCount(len(backups))
            min_row_h = scale(85)
            for row, b in enumerate(backups):
                dt_str = b["created_at"].strftime("%d.%m.%Y %H:%M:%S")
                size_mb = f"{_fmt_float(b['size_bytes'] / (1024 * 1024), 2)} MB"
                summary_txt = self.format_backup_details_text(b)

                it_date = QTableWidgetItem(dt_str)
                it_date.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

                it_details = QTableWidgetItem(summary_txt)
                it_details.setToolTip(summary_txt)
                it_details.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

                it_size = QTableWidgetItem(size_mb)
                it_size.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

                self.tbl_backups.setItem(row, 0, it_date)
                self.tbl_backups.setItem(row, 1, it_details)
                self.tbl_backups.setItem(row, 2, it_size)

                btn_restore = QPushButton(tr_ui("repo_settings.btn_restore", "⏮️ Wiederherstellen"))
                btn_restore.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_restore.setFixedHeight(scale(28))
                btn_restore.setStyleSheet(f"QPushButton {{ background-color: #ffffff; color: #2c3e50; border: 1px solid #4a90e2; border-radius: {scale(4)}px; font-size: {scale(11)}px; font-weight: 600; padding: {scale(2)}px {scale(6)}px; }} QPushButton:hover {{ background-color: #ebf5ff; }}")
                btn_restore.clicked.connect(lambda _, p=b["path"], d=dt_str: self.restore_backup(p, d))

                btn_delete = QPushButton(tr_ui("repo_settings.btn_delete_backup", "🗑️ Löschen"))
                btn_delete.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_delete.setFixedHeight(scale(28))
                btn_delete.setStyleSheet(f"QPushButton {{ background-color: #ffffff; color: #c93b2b; border: 1px solid #e74c3c; border-radius: {scale(4)}px; font-size: {scale(11)}px; font-weight: 600; padding: {scale(2)}px {scale(6)}px; }} QPushButton:hover {{ background-color: #fadbd8; }}")
                btn_delete.clicked.connect(lambda _, p=b["path"], d=dt_str: self.delete_backup_selected(p, d))

                cell_w = QWidget()
                cell_l = QVBoxLayout(cell_w)
                cell_l.setContentsMargins(scale(4), scale(4), scale(4), scale(4))
                cell_l.setSpacing(scale(4))
                cell_l.setAlignment(Qt.AlignmentFlag.AlignVCenter)
                cell_l.addWidget(btn_restore)
                cell_l.addWidget(btn_delete)
                if row == 0:
                    min_row_h = max(min_row_h, cell_w.sizeHint().height() + scale(8))
                self.tbl_backups.setCellWidget(row, 3, cell_w)

            self._backups_min_row_h = min_row_h
            self._last_backups_col1_w = None
            if self.tbl_backups.isVisible():
                self._adjust_backups_row_heights(force=True)
            else:
                self._schedule_backups_row_resize()
        finally:
            self.tbl_backups.setUpdatesEnabled(True)

    def create_manual_backup(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend or not backend.active_repo_name: return
        res = create_repertoire_backup(backend.active_repo_name, trigger_type="manual")
        self.refresh_backups_list()
        if res:
            QMessageBox.information(self, tr_ui("repo_settings.dlg_backup_created_title", "Backup erstellt"),
                                    tr_ui("repo_settings.dlg_backup_created_msg", "Manuelles Backup erfolgreich gespeichert!"))
        else:
            QMessageBox.information(self, tr_ui("repo_settings.dlg_backup_created_title", "Backup unverändert"),
                                    tr_ui("repo_settings.dlg_backup_unchanged_msg", "Seit dem letzten Backup gab es keine Änderungen im Kurs."))

    create_manual_backup_now = create_manual_backup

    def delete_backup_selected(self, path, dt_str):
        reply = QMessageBox.question(
            self,
            tr_ui("repo_settings.dlg_delete_confirm_title", "Backup löschen"),
            tr_ui("repo_settings.dlg_delete_confirm_msg", "Möchtest du das Backup vom {date} wirklich dauerhaft löschen?", date=dt_str),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            try:
                if os.path.exists(path):
                    os.remove(path)
                self.refresh_backups_list()
                QMessageBox.information(self, tr_ui("repo_settings.dlg_delete_success_title", "Gelöscht"),
                                        tr_ui("repo_settings.dlg_delete_success_msg", "Das Backup wurde erfolgreich gelöscht."))
            except Exception as e:
                QMessageBox.warning(self, tr_ui("repo_settings.dlg_delete_error_title", "Fehler"),
                                    tr_ui("repo_settings.dlg_delete_error_msg", f"Fehler beim Löschen des Backups: {e}"))

    def restore_backup(self, path, dt_str):
        backend = self.ensure_backend_for_active_repo()
        if not backend or not backend.active_repo_name: return
        repo_name = backend.active_repo_name

        msg = tr_ui("repo_settings.dlg_restore_confirm_msg",
                    "Möchtest du das Repertoire '{repo}' wirklich auf den Stand vom {date} zurücksetzen?\n\nVor dem Überschreiben wird automatisch ein Sicherheitsschnappschuss erstellt.",
                    repo=repo_name, date=dt_str)
        if QMessageBox.question(self, tr_ui("repo_settings.dlg_restore_confirm_title", "Wiederherstellen bestätigen"),
                                msg, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            # Explicitly close active backend and DB sessions before restoring files
            backend.close()
            if self.main_window and hasattr(self.main_window, 'repertoire_manager'):
                if getattr(self.main_window.repertoire_manager, 'active_repertoire_name', None) == repo_name:
                    self.main_window.repertoire_manager.close()

            ok = restore_repertoire_from_backup(repo_name, path)

            # Reload backend session so in-memory cache is fully synced
            backend.load_repertoire(repo_name)
            self.refresh_creator_info()
            self.refresh_backups_list()

            # If main window has this repo active, reload it too
            if self.main_window and hasattr(self.main_window, 'repertoire_manager'):
                if getattr(self.main_window.repertoire_manager, 'active_repertoire_name', None) == repo_name:
                    self.main_window.repertoire_manager.load_repertoire(repo_name)
                    if hasattr(self.main_window, 'update_structure_tree'):
                        self.main_window.update_structure_tree()
            elif self.main_window and hasattr(self.main_window, 'update_structure_tree'):
                self.main_window.update_structure_tree()
                if hasattr(self.main_window, 'board_widget'):
                    self.main_window.board_widget.update()

            if ok:
                QMessageBox.information(self, tr_ui("repo_settings.dlg_restore_success_title", "Erfolgreich"),
                                        tr_ui("repo_settings.dlg_restore_success_msg", "Repertoire wurde erfolgreich auf den Stand vom {date} zurückgesetzt!", date=dt_str))
            else:
                QMessageBox.warning(self, tr_ui("repo_settings.dlg_restore_error_title", "Fehler"),
                                    tr_ui("repo_settings.dlg_restore_error_msg", "Fehler beim Wiederherstellen des Backups."))

    restore_backup_selected = restore_backup

    def export_external_backup_zip(self):
        """Exports a portable `.zip` backup of the currently active repertoire to a user-chosen path."""
        backend = self.ensure_backend_for_active_repo()
        if not backend or not backend.active_repo_name:
            return
        repo_name = backend.active_repo_name
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_repo = re.sub(r'[\\/:*?"<>|]', "_", repo_name)
        default_dir = os.path.expanduser("~/Desktop")
        if not os.path.isdir(default_dir):
            default_dir = get_user_dir()
        suggested = os.path.join(default_dir, f"{safe_repo}_backup_{stamp}.zip")

        out_path, _ = QFileDialog.getSaveFileName(
            self,
            tr_ui("repo_settings.dlg_export_backup_title", "Portables Backup exportieren (.zip)"),
            suggested,
            "ZIP Archive (*.zip)",
        )
        if not out_path:
            return
        if not out_path.lower().endswith(".zip"):
            out_path += ".zip"

        ok = export_portable_backup_zip(repo_name, out_path)
        if ok:
            QMessageBox.information(
                self,
                tr_ui("repo_settings.dlg_export_backup_success_title", "Backup exportiert"),
                tr_ui(
                    "repo_settings.dlg_export_backup_success_msg",
                    "Portables Repertoire-Backup wurde gespeichert:\n{path}",
                    path=out_path,
                ),
            )
        else:
            QMessageBox.warning(
                self,
                tr_ui("repo_settings.dlg_error", "Fehler"),
                tr_ui(
                    "repo_settings.dlg_export_backup_error_msg",
                    "Das Backup konnte nicht exportiert werden.",
                ),
            )

    def import_external_backup_zip(self, zip_path: str | None = None):
        """Imports or restores an external repertoire `.zip` backup archive."""
        backend = self.ensure_backend_for_active_repo()
        active_repo = backend.active_repo_name if (backend and getattr(backend, "active_repo_name", None)) else None

        def _close_sessions(target_repo: str):
            if backend and getattr(backend, "active_repo_name", None) == target_repo:
                backend.close()
            if self.main_window and hasattr(self.main_window, "repertoire_manager"):
                if getattr(self.main_window.repertoire_manager, "active_repertoire_name", None) == target_repo:
                    self.main_window.repertoire_manager.close()

        imported_target = run_external_backup_import_flow(
            self,
            zip_path=zip_path,
            active_repo=active_repo,
            close_sessions_fn=_close_sessions,
        )
        if imported_target is None:
            return

        if backend and active_repo:
            backend.load_repertoire(active_repo)
        self.refresh_creator_info()
        self.refresh_backups_list()

        if self.main_window:
            if hasattr(self.main_window, "sorted_repo_names"):
                self.main_window.sorted_repo_names = None
            if hasattr(self.main_window, "refresh_repertoire_buttons"):
                self.main_window.refresh_repertoire_buttons()
            if hasattr(self.main_window, "repertoire_manager"):
                if getattr(self.main_window.repertoire_manager, "active_repertoire_name", None) == imported_target:
                    self.main_window.repertoire_manager.load_repertoire(imported_target)
                    if hasattr(self.main_window, "change_repertoire"):
                        self.main_window.change_repertoire(imported_target, clear_persistent_stats=True)
            if hasattr(self.main_window, "load_repertoire") and active_repo == imported_target:
                self.main_window.load_repertoire(imported_target)

    # ─── PAGE 4.5: Different Tools (Creator) ────────────────────────────────

    def init_page_creator_tools(self, page):
        scroll = QScrollArea(page)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setSpacing(scale(20))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.page_cr_tools_title", "Verschiedene Tools & Level-Optimierung"),
            tr_ui("settings.page_cr_tools_sub", "Bereinige Kommentare, stufe wichtige Züge intelligent hoch oder bereinige seltene Nebenvarianten."),
            tr_ui("settings.badge_cr_tools", "🛠️ Creator · Werkzeuge")
        ))

        # 🧹 Comments Cleaning & Translation
        g_clean = QGroupBox(tr_widget("repo_settings.tools_comments_title", "🧹 Kommentare bereinigen & übersetzen"))
        v_clean = QVBoxLayout(g_clean)
        v_clean.setSpacing(0)
        btn_dedupe = QPushButton(tr_widget("repo_settings.btn_dedupe", "🔄 Doppelte Texte in Kommentaren entfernen"))
        btn_dedupe.clicked.connect(lambda: QMessageBox.information(self, tr_ui("repo_settings.dlg_cleanup_title", "Bereinigung"), f"{self.ensure_backend_for_active_repo().deduplicate_comments_in_repo()} Kommentare bereinigt."))
        v_clean.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.lbl_dedupe_row", "Doppelte Kommentarblöcke entfernen"),
            tr_ui("repo_settings.lbl_dedupe_sub", "Bereinigt mehrfach identisch eingefügte Absätze innerhalb von Zugkommentaren."),
            btn_dedupe,
            is_last=False
        ))
        btn_parens = QPushButton(tr_widget("repo_settings.btn_parens", "🧹 Äußere Klammern ( ) um Kommentare entfernen"))
        btn_parens.clicked.connect(self._clean_repo_parentheses)
        v_clean.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.lbl_parens_row", "Umschließende runde Klammern entfernen"),
            tr_ui("repo_settings.lbl_parens_sub", "Entfernt überflüssige ( ) um ganze Kommentare oder Abschnitte. Klammern innerhalb von Sätzen bleiben erhalten."),
            btn_parens,
            is_last=False
        ))
        btn_trans = QPushButton(tr_widget("repo_settings.btn_transfer_comments", "🌐 Kommentare kopieren..."))
        btn_trans.clicked.connect(self.open_transfer_dialog)
        v_clean.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.lbl_transfer_row", "Kommentare zwischen Sprachen kopieren / verschieben"),
            tr_ui("repo_settings.lbl_transfer_sub", "Kopiert vorhandene Kommentare von einer Sprachspalte (z. B. DE) in eine andere (z. B. EN)."),
            btn_trans,
            is_last=False
        ))
        btn_trans_var = QPushButton(tr_widget("repo_settings.btn_transfer_variations", "🏷️ Variantennamen kopieren..."))
        btn_trans_var.clicked.connect(self.open_variation_transfer_dialog)
        v_clean.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.lbl_transfer_var_row", "Variantennamen zwischen Sprachen kopieren / verschieben"),
            tr_ui("repo_settings.lbl_transfer_var_sub", "Kopiert alle Variantennamen (V1, V2, V3) von einer Sprache (z. B. DE) in eine andere (z. B. EN)."),
            btn_trans_var,
            is_last=True
        ))
        layout.addWidget(g_clean)

        # ⚡ Card 1: Priority Leveling (Smart Promotion)
        g_prio = QGroupBox(tr_widget("repo_settings.prio_leveling_title", "⚡ Prio-Leveling (Intelligente Hochstufung)"))
        v_prio = QVBoxLayout(g_prio)
        v_prio.setSpacing(scale(10))

        lbl_prio_desc = QLabel(tr_ui("repo_settings.tools_prio_desc",
            "Stuft häufig gespielte Züge (Prio-Score ≥ Schwellenwert) aus tieferen Leveln automatisch in das gewählte Ziel-Level hoch. Folgevarianten werden zur Wahrung der Konsistenz angepasst."))
        lbl_prio_desc.setWordWrap(True)
        lbl_prio_desc.setStyleSheet(f"color: {COLORS['bw_sub_text']}; font-size: {scale(12)}px;")
        v_prio.addWidget(lbl_prio_desc)

        self.spin_prio_threshold = NoWheelDoubleSpinBox()
        self.spin_prio_threshold.setRange(0.1, 100.0)
        self.spin_prio_threshold.setDecimals(2)
        self.spin_prio_threshold.setSingleStep(0.5)
        self.spin_prio_threshold.setValue(10.0)
        self.spin_prio_threshold.setSuffix(" %")
        self.spin_prio_threshold.setMinimumWidth(scale(120))
        v_prio.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.prio_threshold_label", "Schwellenwert (Prio ≥ X%):"),
            tr_ui("repo_settings.prio_threshold_sub", "Minimale relative Zug-Popularität für die automatische Hochstufung."),
            self.spin_prio_threshold,
            is_last=False
        ))

        self.combo_prio_target = NoWheelComboBox()
        self.combo_prio_target.setMinimumWidth(scale(200))
        v_prio.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.target_level_label", "Ziel-Level:"),
            tr_ui("repo_settings.target_level_sub", "Qualifizierte Züge aus höheren Level-Nummern werden hierhin hochgestuft."),
            self.combo_prio_target,
            is_last=False
        ))

        h_prio = QHBoxLayout()
        btn_p_prev = AutoAdjustButton(tr_widget("repo_settings.btn_prio_preview", "🔍 Vorschau"))
        btn_p_prev.clicked.connect(self._preview_prio_level_impact)
        btn_p_app = AutoAdjustButton(tr_widget("repo_settings.btn_prio_apply", "🚀 Level anpassen"))
        btn_p_app.clicked.connect(self._apply_prio_level_adjustment)
        h_prio.addWidget(btn_p_prev)
        h_prio.addWidget(btn_p_app)
        v_prio.addLayout(h_prio)
        layout.addWidget(g_prio)

        # 🏗️ Card 2: Bulk Level Assignment (Assign All Moves)
        g_glob = QGroupBox(tr_widget("repo_settings.global_leveling_title", "🏗️ Globale Zuweisung (Alle Züge)"))
        v_glob = QVBoxLayout(g_glob)
        v_glob.setSpacing(scale(10))

        lbl_glob_desc = QLabel(tr_ui("repo_settings.global_leveling_desc",
            "Weist ausnahmslos allen Zügen dieses Repertoires ein einheitliches Level zu. Ideal zum Verflachen oder Neuaufbau der Level-Struktur vor einer Reorganisation."))
        lbl_glob_desc.setWordWrap(True)
        lbl_glob_desc.setStyleSheet(f"color: {COLORS['bw_sub_text']}; font-size: {scale(12)}px;")
        v_glob.addWidget(lbl_glob_desc)

        # Warning banner
        banner_glob = QFrame()
        banner_glob.setStyleSheet(f"""
            QFrame {{
                background-color: #fff9db;
                border: 1px solid #f59f00;
                border-radius: {scale(6)}px;
                padding: {scale(6)}px {scale(10)}px;
            }}
        """)
        h_banner = QHBoxLayout(banner_glob)
        h_banner.setContentsMargins(0, 0, 0, 0)
        lbl_banner = QLabel(tr_ui("repo_settings.global_leveling_warning_banner",
            "⚠️ Vorsicht: Diese Aktion überschreibt die Level-Zuordnung aller Züge im aktuellen Repertoire."))
        lbl_banner.setWordWrap(True)
        lbl_banner.setStyleSheet("color: #7b4700; font-size: 12px; font-weight: 500; border: none;")
        h_banner.addWidget(lbl_banner)
        v_glob.addWidget(banner_glob)

        self.combo_global_level = NoWheelComboBox()
        self.combo_global_level.setMinimumWidth(scale(200))
        v_glob.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.global_target_level_label", "Ziel-Level für alle Züge:"),
            tr_ui("repo_settings.global_target_level_sub", "Sämtliche Züge im Repertoire erhalten dieses Level."),
            self.combo_global_level,
            is_last=False
        ))

        h_glob = QHBoxLayout()
        btn_glob_prev = AutoAdjustButton(tr_widget("repo_settings.btn_global_preview", "🔍 Vorschau"))
        btn_glob_prev.clicked.connect(self._preview_global_move_impact)

        btn_glob = AutoAdjustButton(tr_widget("repo_settings.btn_global_apply", "⚠️ Alle Züge auf dieses Level setzen"))
        btn_glob.setProperty("class", "Danger")
        btn_glob.clicked.connect(self._apply_global_move_assignment)

        h_glob.addWidget(btn_glob_prev)
        h_glob.addWidget(btn_glob)
        v_glob.addLayout(h_glob)
        layout.addWidget(g_glob)

        # 🗑️ Mass Prune
        g_prune = QGroupBox(tr_widget("repo_settings.tools_prune_title", "🗑️ Massen-Löschung nach Popularität"))
        v_prune = QVBoxLayout(g_prune)
        v_prune.setSpacing(scale(10))
        self.spin_prune_threshold = NoWheelDoubleSpinBox()
        self.spin_prune_threshold.setRange(0.1, 90.0)
        self.spin_prune_threshold.setDecimals(2)
        self.spin_prune_threshold.setSingleStep(0.5)
        self.spin_prune_threshold.setValue(5.0)
        self.spin_prune_threshold.setSuffix(" %")
        self.spin_prune_threshold.setMinimumWidth(scale(120))
        v_prune.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.prune_threshold_label", "Prio < X%:"),
            tr_ui("repo_settings.prune_threshold_sub", "Züge unterhalb dieser Popularitätsschwelle werden samt Teilbaum entfernt."),
            self.spin_prune_threshold,
            is_last=False
        ))
        self.combo_prune_target_level = NoWheelComboBox()
        self.combo_prune_target_level.setMinimumWidth(scale(200))
        v_prune.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.prune_target_level_label", "Fokus Level:"),
            tr_ui("repo_settings.prune_target_level_sub", "Beschränkt das Löschen auf ein bestimmtes Level oder alle Level."),
            self.combo_prune_target_level,
            is_last=False
        ))

        h_prune = QHBoxLayout()
        btn_pr_prev = AutoAdjustButton(tr_widget("repo_settings.btn_prune_preview", "🔍 Vorschau"))
        btn_pr_prev.clicked.connect(lambda: QMessageBox.information(self, tr_ui("repo_settings.dlg_preview_title", "Vorschau"), f"{self.ensure_backend_for_active_repo().get_low_popularity_prune_impact(self.spin_prune_threshold.value(), self.combo_prune_target_level.currentData())[0]} Züge werden gelöscht."))
        btn_pr_app = AutoAdjustButton(tr_widget("repo_settings.btn_prune_apply", "🗑️ Züge löschen"))
        btn_pr_app.setProperty("class", "Danger")
        btn_pr_app.clicked.connect(lambda: (self.ensure_backend_for_active_repo().apply_low_popularity_prune(self.spin_prune_threshold.value(), self.combo_prune_target_level.currentData()), self.refresh_creator_info(), QMessageBox.information(self, tr_ui("repo_settings.dlg_done", "Fertig"), "Züge gelöscht.")))
        h_prune.addWidget(btn_pr_prev); h_prune.addWidget(btn_pr_app)
        v_prune.addLayout(h_prune)
        layout.addWidget(g_prune)

        layout.addStretch()
        scroll.setWidget(content)

        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.addWidget(scroll)
        self._populate_creator_tool_level_combos()

    def _preview_prio_level_impact(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend or not backend.active_repo_name:
            QMessageBox.warning(self, tr_ui("common.warning", "Hinweis"), tr_ui("repo_settings.msg_select_one", "Bitte mindestens ein Repertoire wählen."))
            return
        threshold_val = self.spin_prio_threshold.value()
        threshold_str = str(int(threshold_val)) if threshold_val == int(threshold_val) else f"{threshold_val:g}"
        target_data = self.combo_prio_target.currentData()
        target_text = self.combo_prio_target.currentText()
        if target_data is None:
            return

        count = backend.get_priority_level_impact(threshold_val, target_data)
        if count == 0:
            msg = tr_ui(
                "repo_settings.dlg_prio_preview_zero",
                "Keine Züge mit Priorität ≥ {threshold}% in tieferen Leveln gefunden.\nAlle qualifizierten Züge sind bereits auf oder über '{target}'.",
                threshold=threshold_str,
                target=target_text
            )
        else:
            msg = tr_ui(
                "repo_settings.dlg_prio_preview_msg",
                "{count} Züge mit Priorität ≥ {threshold}% in tieferen Leveln gefunden.\n\nDurch das Anwenden werden diese Züge (sowie deren Folgevarianten) auf das Level '{target}' hochgestuft.",
                count=count,
                threshold=threshold_str,
                target=target_text
            )
        QMessageBox.information(self, tr_ui("repo_settings.dlg_prio_preview_title", "Prio-Leveling Vorschau"), msg)

    def _apply_prio_level_adjustment(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend or not backend.active_repo_name:
            QMessageBox.warning(self, tr_ui("common.warning", "Hinweis"), tr_ui("repo_settings.msg_select_one", "Bitte mindestens ein Repertoire wählen."))
            return
        threshold_val = self.spin_prio_threshold.value()
        target_data = self.combo_prio_target.currentData()
        target_text = self.combo_prio_target.currentText()
        if target_data is None:
            return

        modified = backend.apply_priority_level_update(threshold_val, target_data)
        self.refresh_creator_info()
        if modified > 0:
            msg = tr_ui("repo_settings.dlg_prio_applied", "{count} Züge erfolgreich auf '{target}' angepasst.", count=modified, target=target_text)
        else:
            msg = tr_ui("repo_settings.dlg_prio_no_changes", "Keine Züge mussten angepasst werden.")
        QMessageBox.information(self, tr_ui("repo_settings.dlg_done", "Fertig"), msg)

    def _preview_global_move_impact(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend or not backend.active_repo_name:
            QMessageBox.warning(self, tr_ui("common.warning", "Hinweis"), tr_ui("repo_settings.msg_select_one", "Bitte mindestens ein Repertoire wählen."))
            return
        target_data = self.combo_global_level.currentData()
        target_text = self.combo_global_level.currentText()
        if target_data is None:
            return

        impact = backend.get_move_all_to_level_impact(target_data)
        if impact['total_moves'] == 0:
            QMessageBox.information(
                self,
                tr_ui("repo_settings.dlg_global_preview_title", "Globale Zuweisung – Vorschau"),
                tr_ui("repo_settings.dlg_global_no_moves", "Das Repertoire enthält keine Züge.")
            )
            return

        breakdown_lines = []
        for item in impact['distribution']:
            if item['is_target']:
                breakdown_lines.append(f"  • {item['name']}: {item['count']} Züge (bleiben unverändert)")
            else:
                breakdown_lines.append(f"  • {item['name']}: {item['count']} Züge ➔ wechseln zu {target_text}")
        breakdown_str = "\n".join(breakdown_lines)

        msg = tr_ui(
            "repo_settings.dlg_global_preview_msg",
            "Vorschau für Repertoire '{repo}':\n\nZiel-Level: {target}\nGesamtzahl Züge: {total}\n\nAktuelle Verteilung:\n{breakdown}\n\nAuswirkung:\n• {changing} Züge wechseln zu '{target}'\n• {unchanged} Züge befinden sich bereits auf '{target}'",
            repo=backend.active_repo_name,
            target=target_text,
            total=impact['total_moves'],
            breakdown=breakdown_str,
            changing=impact['moves_changing'],
            unchanged=impact['moves_unchanged']
        )
        QMessageBox.information(self, tr_ui("repo_settings.dlg_global_preview_title", "Globale Zuweisung – Vorschau"), msg)

    def _apply_global_move_assignment(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend or not backend.active_repo_name:
            QMessageBox.warning(self, tr_ui("common.warning", "Hinweis"), tr_ui("repo_settings.msg_select_one", "Bitte mindestens ein Repertoire wählen."))
            return
        target_data = self.combo_global_level.currentData()
        target_text = self.combo_global_level.currentText()
        if target_data is None:
            return

        impact = backend.get_move_all_to_level_impact(target_data)
        if impact['total_moves'] == 0:
            QMessageBox.information(
                self,
                tr_ui("repo_settings.dlg_done", "Fertig"),
                tr_ui("repo_settings.dlg_global_no_moves", "Das Repertoire enthält keine Züge.")
            )
            return

        if impact['moves_changing'] == 0:
            QMessageBox.information(
                self,
                tr_ui("repo_settings.dlg_done", "Fertig"),
                tr_ui("repo_settings.dlg_global_all_already", "Alle {total} Züge befinden sich bereits auf '{target}'. Keine Änderungen erforderlich.", total=impact['total_moves'], target=target_text)
            )
            return

        breakdown_lines = []
        for item in impact['distribution']:
            if item['is_target']:
                breakdown_lines.append(f"  • {item['name']}: {item['count']} Züge (bleiben unverändert)")
            else:
                breakdown_lines.append(f"  • {item['name']}: {item['count']} Züge ➔ wechseln zu {target_text}")
        breakdown_str = "\n".join(breakdown_lines)

        msg_box = QMessageBox(self)
        msg_box.setIcon(QMessageBox.Icon.Warning)
        msg_box.setWindowTitle(tr_ui("repo_settings.dlg_global_confirm_title", "⚠️ Warnung: Alle Züge zuweisen"))
        msg_box.setText(tr_ui(
            "repo_settings.dlg_global_confirm_msg",
            "Möchtest du wirklich alle {total} Züge im Repertoire '{repo}' auf das Level '{target}' setzen?\n\nAktuelle Verteilung:\n{breakdown}\n\nAuswirkung:\n• {changing} Züge wechseln zu '{target}'\n• {unchanged} Züge befinden sich bereits auf '{target}'\n\n⚠️ ACHTUNG: Die bisherige Level-Einteilung dieses Repertoires geht dabei unwiderruflich verloren!",
            total=impact['total_moves'],
            repo=backend.active_repo_name,
            target=target_text,
            breakdown=breakdown_str,
            changing=impact['moves_changing'],
            unchanged=impact['moves_unchanged']
        ))
        btn_confirm = msg_box.addButton(tr_ui("repo_settings.dlg_global_btn_confirm", "Ja, alle Züge zuweisen"), QMessageBox.ButtonRole.AcceptRole)
        btn_confirm.setProperty("class", "Danger")
        btn_cancel = msg_box.addButton(tr_ui("common.cancel", "Abbrechen"), QMessageBox.ButtonRole.RejectRole)
        msg_box.setDefaultButton(btn_cancel)

        msg_box.exec()
        if msg_box.clickedButton() == btn_confirm:
            updated = backend.move_all_to_level(target_data)
            self.refresh_creator_info()
            QMessageBox.information(
                self,
                tr_ui("repo_settings.dlg_done", "Fertig"),
                tr_ui("repo_settings.dlg_global_done", "Alle {count} Züge wurden erfolgreich auf '{target}' gesetzt.", count=updated, target=target_text)
            )

    def _clean_repo_parentheses(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend:
            QMessageBox.warning(self, tr_ui("repo_settings.dlg_cleanup_title", "Bereinigung"), tr_ui("repo_settings.msg_db_not_found", "Repertoire-Datenbank nicht gefunden."))
            return
        count = backend.clean_parentheses_in_repo()
        QMessageBox.information(self, tr_ui("repo_settings.dlg_cleanup_title", "Bereinigung"), tr_ui("repo_settings.msg_parens_cleaned", "{count} Kommentare bereinigt.", count=count))

    def open_transfer_dialog(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend or not backend.active_repo_name: return
        dlg = QDialog(self)
        dlg.setWindowTitle(tr_ui("repo_settings.dlg_transfer_title", "Kommentare kopieren"))
        dlg.setMinimumWidth(scale(340))
        v = QVBoxLayout(dlg)
        f = QFormLayout()
        c_s = NoWheelComboBox(); c_s.addItems(["DE", "EN", "ES", "FR", "IT", "RU"]); c_s.setCurrentText("DE")
        c_t = NoWheelComboBox(); c_t.addItems(["EN", "DE", "ES", "FR", "IT", "RU"]); c_t.setCurrentText("EN")
        f.addRow(tr_ui("repo_settings.dlg_transfer_source", "Quelle:"), c_s); f.addRow(tr_ui("repo_settings.dlg_transfer_target", "Ziel:"), c_t)
        v.addLayout(f)
        chk_o = QCheckBox(tr_widget("repo_settings.dlg_transfer_overwrite", "Vorhandene überschreiben")); v.addWidget(chk_o)
        chk_r = QCheckBox(tr_widget("repo_settings.dlg_transfer_move", "Quelle nach Kopieren löschen (Verschieben)")); v.addWidget(chk_r)
        btn = QPushButton(tr_widget("repo_settings.dlg_transfer_btn", "Kopieren")); btn.setProperty("class", "Primary")
        chk_r.toggled.connect(lambda checked: btn.setText(
            tr_ui("repo_settings.dlg_transfer_btn_move", "Verschieben") if checked else tr_ui("repo_settings.dlg_transfer_btn", "Kopieren")
        ))
        btn.clicked.connect(lambda: (copy_repertoire_comments(backend.active_repo_name, c_s.currentText().lower(), c_t.currentText().lower(), chk_o.isChecked(), chk_r.isChecked()), dlg.accept(), self.refresh_creator_info(), QMessageBox.information(self, "Erfolg", "Kommentare kopiert.")))
        v.addWidget(btn); dlg.exec()

    def open_variation_transfer_dialog(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend or not backend.active_repo_name: return
        dlg = QDialog(self)
        dlg.setWindowTitle(tr_ui("repo_settings.dlg_transfer_var_title", "Variantennamen kopieren"))
        dlg.setMinimumWidth(scale(340))
        v = QVBoxLayout(dlg)
        f = QFormLayout()
        c_s = NoWheelComboBox(); c_s.addItems(["DE", "EN", "ES", "FR", "IT", "RU"]); c_s.setCurrentText("DE")
        c_t = NoWheelComboBox(); c_t.addItems(["EN", "DE", "ES", "FR", "IT", "RU"]); c_t.setCurrentText("EN")
        f.addRow(tr_ui("repo_settings.dlg_transfer_source", "Quelle:"), c_s)
        f.addRow(tr_ui("repo_settings.dlg_transfer_target", "Ziel:"), c_t)
        v.addLayout(f)
        chk_o = QCheckBox(tr_widget("repo_settings.dlg_transfer_overwrite", "Vorhandene überschreiben"))
        v.addWidget(chk_o)
        chk_r = QCheckBox(tr_widget("repo_settings.dlg_transfer_move", "Quelle nach Kopieren löschen (Verschieben)"))
        v.addWidget(chk_r)
        btn = QPushButton(tr_widget("repo_settings.dlg_transfer_btn", "Kopieren"))
        btn.setProperty("class", "Primary")
        chk_r.toggled.connect(lambda checked: btn.setText(
            tr_ui("repo_settings.dlg_transfer_btn_move", "Verschieben") if checked else tr_ui("repo_settings.dlg_transfer_btn", "Kopieren")
        ))
        def _exec():
            btn.setEnabled(False)
            from PyQt6.QtWidgets import QApplication
            from PyQt6.QtCore import Qt
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                success, msg, count = copy_repertoire_variations(
                    backend.active_repo_name,
                    c_s.currentText().lower(),
                    c_t.currentText().lower(),
                    overwrite=chk_o.isChecked(),
                    remove_source=chk_r.isChecked()
                )
            finally:
                QApplication.restoreOverrideCursor()
                btn.setEnabled(True)

            dlg.accept()
            self.refresh_creator_info()
            if hasattr(self, 'main_window') and hasattr(self.main_window, 'creator_window') and self.main_window.creator_window:
                self.main_window.creator_window.update_structure_tree()
                if hasattr(self.main_window.creator_window, '_update_variant_inputs_display'):
                    self.main_window.creator_window._update_variant_inputs_display()
            if success:
                QMessageBox.information(self, tr_ui("repo_settings.dlg_done", "Fertig"), msg)
            else:
                QMessageBox.warning(self, tr_ui("repo_settings.dlg_cleanup_title", "Hinweis"), msg)
        btn.clicked.connect(_exec)
        v.addWidget(btn); dlg.exec()

    # ─── PAGE 4.6: Database Diagnostics (Creator) ───────────────────────────

    def init_page_creator_diagnostics(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(20))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("repo_settings.diag_full_title", "Datenbank-Diagnose & Reparatur"),
            tr_ui("settings.page_cr_diag_sub", "Überprüfe die Datenbankintegrität deines Kurses, berechne ECO-Variantennamen neu und bereinige verwaiste Einträge."),
            tr_ui("settings.badge_cr_diag", "🛠️ Creator · Diagnose")
        ))

        g_diag = QGroupBox(tr_widget("repo_settings.diag_full_title", "🔍 Datenbank-Diagnose & Reparatur"))
        v_diag = QVBoxLayout(g_diag)
        v_diag.setSpacing(0)

        btn_run_diag = QPushButton(tr_widget("repo_settings.btn_run_full_diag", "🔎 Datenbank-Diagnose & Reparatur ausführen"))
        btn_run_diag.clicked.connect(lambda: (DiagnosticDialog(self.ensure_backend_for_active_repo(), self).exec(), self.refresh_creator_info()))
        v_diag.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.lbl_diag_run_row", "Vollständige Datenbank-Diagnose"),
            tr_ui("repo_settings.lbl_diag_run_sub", "Prüft Zugbaum, Zyklen, verwaiste Knoten und repariert Inkonsistenzen interaktiv."),
            btn_run_diag,
            is_last=False
        ))

        btn_var_names = QPushButton(tr_widget("repo_settings.btn_recalc_var_names", "🏷️ Variantennamen neu berechnen"))
        btn_var_names.clicked.connect(lambda: (self.ensure_backend_for_active_repo().reset_and_repair_variation_names(), QMessageBox.information(self, tr_ui("repo_settings.dlg_done", "Fertig"), "Variantennamen neu berechnet.")))
        v_diag.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.lbl_diag_varnames_row", "ECO-Eröffnungsnamen aktualisieren"),
            tr_ui("repo_settings.lbl_diag_varnames_sub", "Ordnet allen Varianten im Repertoire die passenden ECO-Eröffnungsnamen neu zu."),
            btn_var_names,
            is_last=False
        ))

        btn_orphans = QPushButton(tr_widget("repo_settings.btn_clean_orphans", "🧹 Verwaiste Lichess-Daten bereinigen"))
        btn_orphans.clicked.connect(lambda: QMessageBox.information(self, tr_ui("repo_settings.dlg_done", "Fertig"), f"{self.ensure_backend_for_active_repo().cleanup_orphaned_lichess_data()} verwaiste Einträge gelöscht."))
        v_diag.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.lbl_diag_orphans_row", "Verwaiste Lichess-Cache-Einträge bereinigen"),
            tr_ui("repo_settings.lbl_diag_orphans_sub", "Entfernt gespeicherte Lichess-Statistiken für Stellungen, die nicht mehr im Kurs enthalten sind."),
            btn_orphans,
            is_last=True
        ))

        layout.addWidget(g_diag)
        layout.addStretch()

    # ─── PAGE 4.7: Batch Maintenance Center (Creator) ───────────────────────

    def init_page_creator_maintenance(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(16))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("repo_settings.maintenance_center_title", "Wartungs-Center (Stapelverarbeitung)"),
            tr_ui("settings.page_cr_maint_sub", "Führe Engine-Scans, Lichess-Imports und Datenbank-Wartungen für mehrere Repertoires gleichzeitig durch."),
            tr_ui("settings.badge_cr_maint", "🛠️ Creator · Batch-Wartung")
        ))

        # Hub Banner Card
        card_hub = QFrame()
        card_hub.setStyleSheet(f"""
            QFrame {{
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: {scale(8)}px;
                padding: {scale(12)}px;
            }}
        """)
        h_hub = QHBoxLayout(card_hub)
        lbl_hub = QLabel(tr_ui("repo_settings.hub_maintenance_text", "<b>⚡ Batch-Wartung im Hintergrund:</b><br><span style='color: #64748b; font-size: 11px;'>Wartungsaufgaben können im neuen Aufgaben-Zentrum gestartet werden und laufen ungestört weiter, auch wenn du die Einstellungen schließt.</span>"))
        lbl_hub.setWordWrap(True)
        lbl_hub.setStyleSheet("border: none; background: transparent;")
        h_hub.addWidget(lbl_hub, 1)

        btn_open_hub = QPushButton(tr_ui("repo_settings.btn_open_task_hub", "⚡ Aufgaben-Zentrum öffnen"))
        btn_open_hub.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_open_hub.clicked.connect(self.open_task_center)
        h_hub.addWidget(btn_open_hub)
        layout.addWidget(card_hub)

        g_main = QGroupBox(tr_widget("repo_settings.maintenance_center_title", "🚜 Wartungs-Center (Stapelverarbeitung)"))
        v_main = QVBoxLayout(g_main)
        v_main.setSpacing(scale(14))

        # Top Bar above table: Repertoire Selection counter & Action buttons
        h_ctrl = QHBoxLayout()
        h_ctrl.setContentsMargins(0, 0, 0, scale(2))

        self.lbl_m_repo_count = QLabel()
        self.lbl_m_repo_count.setStyleSheet(f"font-weight: 600; color: {COLORS['bw_sub_text']}; font-size: {scale(13)}px;")
        h_ctrl.addWidget(self.lbl_m_repo_count)
        h_ctrl.addStretch()

        btn_all = QPushButton(tr_widget("repo_settings.btn_all", "Alle"))
        btn_all.setProperty("class", "SmallBtn")
        btn_all.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_all.clicked.connect(lambda: self._select_all_maintenance(True))

        btn_none = QPushButton(tr_widget("repo_settings.btn_none", "Keine"))
        btn_none.setProperty("class", "SmallBtn")
        btn_none.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_none.clicked.connect(lambda: self._select_all_maintenance(False))

        h_ctrl.addWidget(btn_all)
        h_ctrl.addWidget(btn_none)
        v_main.addLayout(h_ctrl)

        # Table
        self.main_table = QTableWidget()
        self.main_table.setColumnCount(6)
        self.main_table.setHorizontalHeaderLabels([
            "",
            tr_ui("repo_settings.col_repertoire", "Repertoire"),
            tr_ui("repo_settings.col_prio_elo", "Prio Elo"),
            tr_ui("repo_settings.col_analysis", "Analyse"),
            tr_ui("repo_settings.col_coverage", "Coverage"),
            tr_ui("repo_settings.col_progress", "Fortschritt")
        ])
        self.main_table.verticalHeader().setVisible(False)
        self.main_table.setAlternatingRowColors(True)
        self.main_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.main_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.main_table.setShowGrid(False)
        self.main_table.setMinimumHeight(scale(240))
        self.main_table.verticalHeader().setDefaultSectionSize(scale(34))

        header = self.main_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.main_table.setColumnWidth(0, scale(44))

        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)

        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.main_table.setColumnWidth(2, scale(145))

        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.main_table.setColumnWidth(3, scale(165))

        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.main_table.setColumnWidth(4, scale(110))

        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.main_table.setColumnWidth(5, scale(140))

        v_main.addWidget(self.main_table)

        # Configuration Cards: Tasks & Engine Settings (Side-by-Side)
        h_config = QHBoxLayout()
        h_config.setSpacing(scale(16))

        # Tasks Box
        grp_tasks = QGroupBox(tr_ui("repo_settings.tasks_group_title", "📋 Aufgaben"))
        v_tasks = QVBoxLayout(grp_tasks)
        v_tasks.setSpacing(scale(8))
        v_tasks.setContentsMargins(scale(16), scale(16), scale(16), scale(16))

        self.chk_m_engine = QCheckBox(tr_widget("repo_settings.task_engine", "Engine Analyse (Alternativen)"))
        self.chk_m_engine.setChecked(True)
        self.chk_m_transpos = QCheckBox(tr_widget("repo_settings.task_transpositions", "Überleitungen scannen (2-Züge)"))
        self.chk_m_transpos.setToolTip(tr_ui("repo_settings.task_transpositions_tip", "Sucht mit der Engine nach 2-zügigen Überleitungen und speichert sie im Repertoire. Im Creator können sie anschließend sofort über 🔄 ohne Rechenzeit angezeigt werden."))
        self.chk_m_transpos.setChecked(False)
        self.chk_m_lichess = QCheckBox(tr_widget("repo_settings.task_lichess", "Lichess Import (Trend-Daten)"))
        self.chk_m_lichess.setChecked(True)

        # Cross-course Lichess options
        cfg_m = self.get_config()
        self.chk_batch_reuse_courses = QCheckBox(tr_ui("repo_settings.chk_batch_reuse_courses", "⚡ Daten aus anderen Kursen nutzen"))
        self.chk_batch_reuse_courses.setToolTip(tr_ui("repo_settings.chk_batch_reuse_courses_tip", "Beschleunigt den Batch-Import massiv, indem vorhandene Lichess-Daten aus anderen Kursen übernommen werden."))
        self.chk_batch_reuse_courses.setChecked(cfg_m.get("lichess_reuse_courses", True))

        self.combo_batch_max_age = NoWheelComboBox()
        self.combo_batch_max_age.addItem(tr_ui("repo_settings.age_90_days", "Max. 3 Monate"), 90)
        self.combo_batch_max_age.addItem(tr_ui("repo_settings.age_180_days", "Max. 6 Monate (Empfohlen)"), 180)
        self.combo_batch_max_age.addItem(tr_ui("repo_settings.age_365_days", "Max. 1 Jahr"), 365)
        self.combo_batch_max_age.addItem(tr_ui("repo_settings.age_unlimited", "Beliebig"), None)

        idx_b_age = self.combo_batch_max_age.findData(cfg_m.get("lichess_max_age_days", 180))
        if idx_b_age >= 0:
            self.combo_batch_max_age.setCurrentIndex(idx_b_age)

        h_batch_reuse = QHBoxLayout()
        h_batch_reuse.setContentsMargins(scale(22), 0, 0, 0)
        h_batch_reuse.addWidget(self.chk_batch_reuse_courses)
        h_batch_reuse.addWidget(self.combo_batch_max_age)
        h_batch_reuse.addStretch()

        self.combo_batch_max_age.setEnabled(self.chk_m_lichess.isChecked() and self.chk_batch_reuse_courses.isChecked())
        self.chk_batch_reuse_courses.setEnabled(self.chk_m_lichess.isChecked())
        self.chk_m_lichess.toggled.connect(lambda on: self.chk_batch_reuse_courses.setEnabled(on))
        self.chk_m_lichess.toggled.connect(lambda on: self.combo_batch_max_age.setEnabled(on and self.chk_batch_reuse_courses.isChecked()))
        self.chk_batch_reuse_courses.toggled.connect(lambda on: self.combo_batch_max_age.setEnabled(on and self.chk_m_lichess.isChecked()))

        self.chk_m_cleanup = QCheckBox(tr_widget("repo_settings.task_cleanup_lichess", "Verwaiste Lichess-Daten bereinigen"))
        self.chk_m_cleanup.setChecked(True)
        self.chk_m_stats = QCheckBox(tr_widget("repo_settings.task_stats", "Statistiken & Prioritäten berechnen"))
        self.chk_m_stats.setChecked(True)

        self.chk_m_engine.toggled.connect(self._update_idle_progress_format)
        self.chk_m_transpos.toggled.connect(self._update_idle_progress_format)
        self.chk_m_lichess.toggled.connect(self._update_idle_progress_format)
        self.chk_m_cleanup.toggled.connect(self._update_idle_progress_format)
        self.chk_m_stats.toggled.connect(self._update_idle_progress_format)

        v_tasks.addWidget(self.chk_m_engine)
        v_tasks.addWidget(self.chk_m_transpos)
        v_tasks.addWidget(self.chk_m_lichess)
        v_tasks.addLayout(h_batch_reuse)
        v_tasks.addWidget(self.chk_m_cleanup)
        v_tasks.addWidget(self.chk_m_stats)
        v_tasks.addStretch()

        # Engine Options Box
        self.grp_m_engine = QGroupBox(tr_ui("repo_settings.engine_options_title", "⚙️ Engine-Einstellungen"))
        v_engine = QVBoxLayout(self.grp_m_engine)
        v_engine.setSpacing(scale(10))
        v_engine.setContentsMargins(scale(16), scale(16), scale(16), scale(16))

        f_eng = QFormLayout()
        f_eng.setSpacing(scale(10))

        self.spin_m_engine_depth = NoWheelSpinBox()
        self.spin_m_engine_depth.setRange(10, 50)
        self.spin_m_engine_depth.setValue(18)
        self.spin_m_engine_depth.setSuffix(f" {tr_ui('repo_settings.moves_unit', 'Züge')}")

        self.spin_m_transpos_depth = NoWheelSpinBox()
        self.spin_m_transpos_depth.setRange(10, 50)
        self.spin_m_transpos_depth.setValue(25)
        self.spin_m_transpos_depth.setSuffix(f" {tr_ui('repo_settings.moves_unit', 'Züge')}")

        self.combo_m_engine_threads = NoWheelComboBox()
        max_cpu = multiprocessing.cpu_count()
        for i in range(1, max_cpu + 1):
            self.combo_m_engine_threads.addItem(f"{i} Thread{'s' if i > 1 else ''}", i)

        default_threads = max(1, int(max_cpu * 0.25))
        idx_def = self.combo_m_engine_threads.findData(default_threads)
        if idx_def >= 0:
            self.combo_m_engine_threads.setCurrentIndex(idx_def)

        f_eng.addRow(tr_ui("repo_settings.engine_depth_label", "Engine-Tiefe:"), self.spin_m_engine_depth)
        f_eng.addRow(tr_ui("repo_settings.transpos_depth_label", "Überleitungen-Tiefe:"), self.spin_m_transpos_depth)
        f_eng.addRow(tr_ui("repo_settings.engine_threads_label", "Threads:"), self.combo_m_engine_threads)
        v_engine.addLayout(f_eng)

        lbl_eng_hint = QLabel(tr_ui("repo_settings.engine_threads_hint", "Standard: 25% der CPU-Kerne ({threads} von {max} Threads)", threads=default_threads, max=max_cpu))
        lbl_eng_hint.setStyleSheet(f"color: {COLORS['bw_sub_text']}; font-size: {scale(11)}px;")
        v_engine.addWidget(lbl_eng_hint)
        v_engine.addStretch()

        def _update_engine_group_enabled():
            eng_on = self.chk_m_engine.isChecked()
            trans_on = self.chk_m_transpos.isChecked()
            self.grp_m_engine.setEnabled(eng_on or trans_on)
            self.spin_m_engine_depth.setEnabled(eng_on)
            self.spin_m_transpos_depth.setEnabled(trans_on)

        self.chk_m_engine.toggled.connect(lambda _: _update_engine_group_enabled())
        self.chk_m_transpos.toggled.connect(lambda _: _update_engine_group_enabled())
        _update_engine_group_enabled()

        h_config.addWidget(grp_tasks, stretch=1)
        h_config.addWidget(self.grp_m_engine, stretch=1)
        v_main.addLayout(h_config)

        # Action & Progress Section
        v_action = QVBoxLayout()
        v_action.setSpacing(scale(10))

        # Warning Notice for Background Tasks
        lbl_batch_warn = QLabel(tr_ui("repo_settings.bg_batch_warning", "💡 <b>Hinweis:</b> Bitte bearbeite die ausgewählten Repertoires im Creator nicht, solange Hintergrund-Aufgaben laufen, um Datenkonflikte zu vermeiden."))
        lbl_batch_warn.setWordWrap(True)
        lbl_batch_warn.setStyleSheet(f"""
            QLabel {{
                background-color: #fff9db;
                color: #856404;
                border: 1px solid #ffeeba;
                border-radius: {scale(6)}px;
                padding: {scale(8)}px {scale(14)}px;
                font-size: {scale(12)}px;
            }}
        """)
        v_action.addWidget(lbl_batch_warn)

        h_btn = QHBoxLayout()
        self.btn_start_batch = QPushButton(tr_widget("repo_settings.btn_start_batch_run", "🚀 Wartungs-Batch starten"))
        self.btn_start_batch.setProperty("class", "BatchActionBtn")
        self.btn_start_batch.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_start_batch.setFixedHeight(scale(42))
        self.btn_start_batch.setMinimumWidth(scale(280))
        self.btn_start_batch.clicked.connect(self.toggle_batch_maintenance)
        h_btn.addStretch()
        h_btn.addWidget(self.btn_start_batch)
        h_btn.addStretch()
        v_action.addLayout(h_btn)

        v_prog = QVBoxLayout()
        v_prog.setSpacing(scale(4))
        self.lbl_m_overall = QLabel(tr_ui("repo_settings.status_ready", "Bereit"))
        self.lbl_m_overall.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_m_overall.setStyleSheet(f"font-weight: 600; color: {COLORS['bw_text']}; font-size: {scale(13)}px;")

        self.pb_m_overall = QProgressBar()
        self.pb_m_overall.setFixedHeight(scale(22))
        self.pb_m_overall.setTextVisible(True)
        self.pb_m_overall.setAlignment(Qt.AlignmentFlag.AlignCenter)

        v_prog.addWidget(self.lbl_m_overall)
        v_prog.addWidget(self.pb_m_overall)
        v_action.addLayout(v_prog)

        v_main.addLayout(v_action)

        layout.addWidget(g_main)
        layout.addStretch()
        # Maintenance table is lazily populated on navigation to avoid slowing dialog startup

    def _get_row_checkbox(self, row: int) -> Optional[QCheckBox]:
        w = self.main_table.cellWidget(row, 0)
        if isinstance(w, QCheckBox):
            return w
        if w and hasattr(w, "checkbox"):
            return w.checkbox
        return None

    def _get_row_progressbar(self, row: int) -> Optional[QProgressBar]:
        w = self.main_table.cellWidget(row, 5)
        if isinstance(w, QProgressBar):
            return w
        if w and hasattr(w, "progress_bar"):
            return w.progress_bar
        return None

    def _get_row_dual_cell(self, row: int, col: int) -> Optional[DualModeCell]:
        w = self.main_table.cellWidget(row, col)
        if isinstance(w, DualModeCell):
            return w
        return None

    def _update_idle_progress_format(self):
        if hasattr(self, 'm_thread') and self.m_thread and self.m_thread.isRunning():
            return
        total_tasks = sum([
            self.chk_m_engine.isChecked(),
            self.chk_m_transpos.isChecked() if hasattr(self, 'chk_m_transpos') else False,
            self.chk_m_lichess.isChecked(),
            self.chk_m_cleanup.isChecked(),
            self.chk_m_stats.isChecked()
        ]) or 1
        for r in range(self.main_table.rowCount()):
            pb = self._get_row_progressbar(r)
            if pb and pb.value() == 0:
                pb.setRange(0, total_tasks)
                pb.setFormat(f"0/{total_tasks} {tr_ui('repo_settings.progress_done', 'erledigt')}")

    def _update_maintenance_selection_count(self):
        total = self.main_table.rowCount()
        selected = 0
        for r in range(total):
            cb = self._get_row_checkbox(r)
            if cb and cb.isChecked():
                selected += 1
        self.lbl_m_repo_count.setText(f"Ausgewählt: {selected} von {total} Repertoires")

    def _select_all_maintenance(self, checked: bool):
        for r in range(self.main_table.rowCount()):
            cb = self._get_row_checkbox(r)
            if cb:
                cb.setChecked(checked)
        self._update_maintenance_selection_count()

    def refresh_maintenance_table(self, start_stats_worker=True):
        all_repos = list_all_repertoires(include_elo=False)
        self.main_table.setRowCount(len(all_repos))
        worker_data = []
        total_tasks = sum([
            self.chk_m_engine.isChecked(),
            self.chk_m_transpos.isChecked() if hasattr(self, 'chk_m_transpos') else False,
            self.chk_m_lichess.isChecked(),
            self.chk_m_cleanup.isChecked(),
            self.chk_m_stats.isChecked()
        ]) or 4

        for row, r in enumerate(all_repos):
            # Centered checkbox in column 0
            container = QWidget()
            h_cb = QHBoxLayout(container)
            h_cb.setContentsMargins(0, 0, 0, 0)
            h_cb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cb = QCheckBox()
            cb.setChecked(True)
            cb.toggled.connect(self._update_maintenance_selection_count)
            h_cb.addWidget(cb)
            container.checkbox = cb
            self.main_table.setCellWidget(row, 0, container)

            # Column 1: Repertoire Name
            item_name = QTableWidgetItem(r['name'])
            item_name.setToolTip(r['name'])
            item_name.setFlags(item_name.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.main_table.setItem(row, 1, item_name)

            # Column 2: Prio Elo
            elo_val = get_elo_display(r['elo'])
            item_elo = QTableWidgetItem(elo_val)
            item_elo.setToolTip(elo_val)
            item_elo.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            item_elo.setFlags(item_elo.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.main_table.setItem(row, 2, item_elo)

            # Column 3: Analysis status (DualModeCell)
            cell_ana = DualModeCell(tr_ui("analysis.loading", "Laden..."))
            self.main_table.setCellWidget(row, 3, cell_ana)

            # Column 4: Coverage (DualModeCell)
            cell_cov = DualModeCell(tr_ui("analysis.loading", "Laden..."))
            self.main_table.setCellWidget(row, 4, cell_cov)

            # Column 5: Progress Bar (padded to keep clearance from scrollbar)
            pb_container = QWidget()
            h_pb = QHBoxLayout(pb_container)
            h_pb.setContentsMargins(scale(6), scale(3), scale(12), scale(3))
            pb = QProgressBar()
            pb.setFixedHeight(scale(20))
            pb.setRange(0, total_tasks)
            pb.setValue(0)
            pb.setTextVisible(True)
            pb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pb.setFormat(f"0/{total_tasks} {tr_ui('repo_settings.progress_done', 'erledigt')}")
            h_pb.addWidget(pb)
            pb_container.progress_bar = pb
            self.main_table.setCellWidget(row, 5, pb_container)

            worker_data.append({'row': row, 'name': r['name']})

        self._update_maintenance_selection_count()

        if start_stats_worker:
            if hasattr(self, 'stats_worker') and self.stats_worker and self.stats_worker.isRunning():
                try: self.stats_worker.disconnect()
                except Exception: pass
                self.stats_worker.stop()
                self.stats_worker.wait(200)

            self.stats_worker = RepertoireStatsWorker(worker_data)
            def _on_stats(row, status, cov, elo):
                if row < self.main_table.rowCount():
                    cell_a = self._get_row_dual_cell(row, 3)
                    if cell_a and "Laden" in cell_a.label.text():
                        status_str = str(status)
                        cell_a.show_text(status_str, f"Analyse: {status_str}")
                    cell_c = self._get_row_dual_cell(row, 4)
                    if cell_c and "Laden" in cell_c.label.text():
                        cov_str = f"{cov:.1f}%"
                        cell_c.show_text(cov_str, f"Coverage: {cov_str}")
                    if elo:
                        item_e = self.main_table.item(row, 2)
                        if item_e and "Laden" in item_e.text():
                            disp = get_elo_display(elo)
                            item_e.setText(disp)
                            item_e.setToolTip(disp)
            self.stats_worker.stats_ready.connect(_on_stats)
            self.stats_worker.finished.connect(self._check_stop_loading_timer)
            self.start_loading_animation()
            self.stats_worker.start()

    def toggle_batch_maintenance(self):
        if hasattr(self, 'm_thread') and self.m_thread and self.m_thread.isRunning():
            self.lbl_m_overall.setText(tr_ui("repo_settings.stopping_maintenance", "Wartung wird gestoppt..."))
            self.btn_start_batch.setEnabled(False)
            self.start_loading_animation()
            self.m_thread.cancel()
            return

        if hasattr(self, 'stats_worker') and self.stats_worker and self.stats_worker.isRunning():
            try: self.stats_worker.disconnect()
            except Exception: pass
            self.stats_worker.stop()
            self.stats_worker.wait(200)

        configs = []
        name_to_row = {}
        for r in range(self.main_table.rowCount()):
            cb = self._get_row_checkbox(r)
            if cb and cb.isChecked():
                nm = self.main_table.item(r, 1).text()
                elo_d = self.main_table.item(r, 2).text()
                configs.append({'name': nm, 'elo': get_elo_internal(elo_d)})
                name_to_row[nm] = r

        if not configs:
            QMessageBox.warning(self, tr_ui("repo_settings.title", "Wartung"), tr_ui("repo_settings.msg_select_one", "Bitte mindestens ein Repertoire wählen."))
            return

        batch_reuse = self.chk_batch_reuse_courses.isChecked() if hasattr(self, 'chk_batch_reuse_courses') else True
        batch_max_age = self.combo_batch_max_age.currentData() if hasattr(self, 'combo_batch_max_age') else 180
        self.set_setting("lichess_reuse_courses", batch_reuse)
        self.set_setting("lichess_max_age_days", batch_max_age)

        tasks = {
            'engine': self.chk_m_engine.isChecked(),
            'transpositions': self.chk_m_transpos.isChecked() if hasattr(self, 'chk_m_transpos') else False,
            'lichess': self.chk_m_lichess.isChecked(),
            'cleanup': self.chk_m_cleanup.isChecked(),
            'stats': self.chk_m_stats.isChecked(),
            'lichess_reuse_courses': batch_reuse,
            'lichess_max_age_days': batch_max_age
        }

        if not any(tasks.values()):
            QMessageBox.warning(self, tr_ui("repo_settings.title", "Wartung"), "Bitte mindestens eine Aufgabe auswählen.")
            return

        engine_path = self.get_config().get("engine_path", "")
        if tasks['engine'] or tasks['transpositions']:
            from opening_fenix.gui.dialogs.engine_setup_dialog import prompt_engine_if_missing
            ep = prompt_engine_if_missing(self, self.get_config())
            if not ep:
                return
            engine_path = ep
            self.set_setting("engine_path", ep)

        depth = self.spin_m_engine_depth.value()
        transpos_depth = self.spin_m_transpos_depth.value() if hasattr(self, 'spin_m_transpos_depth') else 25
        threads = int(self.combo_m_engine_threads.currentData() or self.combo_m_engine_threads.currentText().split()[0])
        settings = {'depth': depth, 'transpos_depth': transpos_depth, 'threads': threads, 'path': engine_path}

        active_tasks = [t for t in ['cleanup', 'lichess', 'stats', 'engine', 'transpositions'] if tasks.get(t)]
        total_tasks_count = len(active_tasks)

        task_labels = {
            'cleanup': ('🧹', tr_ui("repo_settings.task_lbl_cleanup", "Bereinigung")),
            'lichess': ('🌐', tr_ui("repo_settings.task_lbl_lichess", "Lichess-Import")),
            'engine': ('🤖', tr_ui("repo_settings.task_lbl_engine", "Engine-Analyse")),
            'stats': ('📊', tr_ui("repo_settings.task_lbl_stats", "Statistiken & Prio")),
            'transpositions': ('🔄', tr_ui("repo_settings.task_lbl_transpos", "Überleitungen (2-Züge)"))
        }

        completed_tasks = {cfg['name']: set() for cfg in configs}
        task_status_map = {cfg['name']: {t: (0, "Wartend") for t in active_tasks} for cfg in configs}

        # Reset row states
        for r in range(self.main_table.rowCount()):
            pb = self._get_row_progressbar(r)
            if r in name_to_row.values():
                if pb:
                    pb.setProperty("class", "")
                    pb.style().unpolish(pb)
                    pb.style().polish(pb)
                    pb.setRange(0, total_tasks_count)
                    pb.setValue(0)
                    pb.setFormat(f"0/{total_tasks_count} {tr_ui('repo_settings.progress_done', 'erledigt')}")
                    pb.setToolTip(f"0 von {total_tasks_count} Aufgaben erledigt")

                cell_a = self._get_row_dual_cell(r, 3)
                if cell_a:
                    if tasks.get('engine') and tasks.get('transpositions'):
                        cell_a.setToolTip(f"In Warteschlange (Analyse: Tiefe {depth}, Überleitungen: Tiefe {transpos_depth})")
                    elif tasks.get('engine'):
                        cell_a.setToolTip(tr_ui("repo_settings.engine_queued_tooltip", "In Warteschlange für Analyse (Ziel-Tiefe: {depth})", depth=depth))
                    elif tasks.get('transpositions'):
                        cell_a.setToolTip(f"In Warteschlange für Überleitungen (Ziel-Tiefe: {transpos_depth})")

                cell_c = self._get_row_dual_cell(r, 4)
                if cell_c and tasks.get('lichess'):
                    cell_c.setToolTip("In Warteschlange für Lichess-Import")
            else:
                if pb:
                    pb.setValue(0)
                    pb.setFormat("-")
                    pb.setToolTip("Nicht für Wartung ausgewählt")

        self.m_thread = MaintenanceThread(configs, tasks, settings)
        self.pb_m_overall.setRange(0, len(configs))
        self.pb_m_overall.setValue(0)
        self.lbl_m_overall.setText(f"Starte parallele Wartung für {len(configs)} Repertoires...")
        self.btn_start_batch.setText(tr_ui("repo_settings.btn_stop_batch_run", "🛑 Wartungs-Batch stoppen"))
        self.start_loading_animation()

        # Overall progress: (completed_count, total_repos, last_completed_name)
        self.m_thread.overall_progress_signal.connect(
            lambda c, t, n: (
                self.pb_m_overall.setValue(c),
                self.lbl_m_overall.setText(f"Gesamtfortschritt ({c}/{t}): {n} erledigt ✓")
            )
        )

        def _on_repo_status(name, task_type, pct, status_text):
            r = name_to_row.get(name)
            if r is None or r >= self.main_table.rowCount():
                return

            if name in task_status_map and task_type in task_status_map[name]:
                if task_status_map[name].get(task_type) == (pct, status_text):
                    return  # Redundant update, skip layout recalculation
                task_status_map[name][task_type] = (pct, status_text)

            # 1. Engine Analysis column (Col 3)
            if task_type == "engine":
                cell_a = self._get_row_dual_cell(r, 3)
                if cell_a:
                    if pct < 100:
                        fmt = f"{pct}% ({status_text})" if status_text and status_text != "Analysiere..." else f"{pct}%"
                        cell_a.show_progress(pct, f"{tr_ui('repo_settings.task_lbl_engine', 'Engine-Analyse')}: {pct}% ({status_text})", format_str=fmt)
                    else:
                        if status_text == "Fehlgeschlagen":
                            cell_a.show_text(f"{tr_ui('repo_settings.dlg_error', 'Fehler')} ⚠️", tr_ui("repo_settings.engine_failed", "Engine-Analyse fehlgeschlagen"))
                        else:
                            depth_str = tr_ui("analysis.depth", "Tiefe: {depth}", depth=depth)
                            cell_a.show_text(f"{depth_str} ✓", tr_ui("repo_settings.engine_done_tooltip", "Engine-Analyse abgeschlossen ({depth_str})", depth_str=depth_str))
            elif task_type == "transpositions":
                cell_a = self._get_row_dual_cell(r, 3)
                if cell_a:
                    if pct < 100:
                        fmt = f"{pct}% ({status_text})" if status_text and status_text != "Überleitungen..." else f"{pct}%"
                        cell_a.show_progress(pct, f"{tr_ui('repo_settings.task_lbl_transpos', 'Überleitungen (2-Züge)')}: {pct}% ({status_text})", format_str=fmt)
                    elif not tasks.get('engine'):
                        depth_str = tr_ui("analysis.depth", "Tiefe: {depth}", depth=transpos_depth)
                        cell_a.show_text(f"{depth_str} ✓", f"Überleitungen abgeschlossen ({depth_str})")

            # 2. Coverage column (Col 4)
            if task_type == "lichess":
                cell_c = self._get_row_dual_cell(r, 4)
                if cell_c:
                    if pct < 100:
                        fmt = f"{pct}% ({status_text})" if status_text and not status_text.endswith("%") else f"{pct}%"
                        cell_c.show_progress(pct, f"Lichess-Import: {status_text} ({pct}%)", format_str=fmt)
                    else:
                        if status_text == "Fehlgeschlagen":
                            cell_c.show_text("Fehler ⚠️", "Lichess-Import fehlgeschlagen")
                        else:
                            try:
                                from opening_fenix.core.db.database import DatabaseManager
                                from opening_fenix.core.services.repertoire_core_service import fetch_repertoire_info
                                from opening_fenix.core.utils import get_repertoire_db_path
                                db_path = get_repertoire_db_path(name)
                                db_m = DatabaseManager(db_path, read_only=True)
                                s = db_m.get_session()
                                info = fetch_repertoire_info(s, name, fast_only=False)
                                s.close()
                                db_m.close()
                                actual_cov = info.get("coverage_pct", 0.0)
                                cov_str = f"{actual_cov:.1f}% ✓"
                                cell_c.show_text(cov_str, f"Lichess-Import abgeschlossen (Coverage: {actual_cov:.1f}%)")
                            except Exception:
                                cell_c.show_text("Fertig ✓", "Lichess-Import abgeschlossen")

            # 3. Fortschritt column (Col 5)
            if pct >= 100 and task_type in active_tasks:
                if name in completed_tasks and task_type not in completed_tasks[name]:
                    completed_tasks[name].add(task_type)

            done_count = len(completed_tasks.get(name, set()))
            pb = self._get_row_progressbar(r)
            if pb:
                pb.setValue(done_count)
                if done_count >= total_tasks_count:
                    pb.setFormat(f"{total_tasks_count}/{total_tasks_count} Fertig ✓")
                    pb.setProperty("class", "SuccessBar")
                    pb.style().unpolish(pb)
                    pb.style().polish(pb)
                else:
                    pb.setFormat(f"{done_count}/{total_tasks_count} {tr_ui('repo_settings.progress_done', 'erledigt')}")

                # Build rich multi-task tooltip
                tooltip_lines = [f"<b>Aufgaben für {name} ({done_count}/{total_tasks_count}):</b>"]
                for t in active_tasks:
                    t_icon, t_name = task_labels[t]
                    t_pct, t_st = task_status_map[name].get(t, (0, "Wartend"))
                    if t in completed_tasks.get(name, set()):
                        badge = "✓ Fertig"
                    elif t_pct > 0 or t == task_type:
                        badge = f"▶ {t_pct}% ({t_st})"
                    else:
                        badge = "⏳ Ausstehend"
                    tooltip_lines.append(f"• {t_icon} {t_name}: <b>{badge}</b>")
                pb.setToolTip("<br>".join(tooltip_lines))

        self.m_thread.repo_status_signal.connect(_on_repo_status)

        def on_batch_done(success, message):
            self.btn_start_batch.setEnabled(True)
            self.btn_start_batch.setText(tr_ui("repo_settings.btn_start_batch_run", "🚀 Wartungs-Batch starten"))
            if success:
                self.lbl_m_overall.setText(f"{tr_ui('repo_settings.status_done', 'Fertig')}: {message}")
            else:
                self.lbl_m_overall.setText(f"{tr_ui('repo_settings.status_aborted', 'Abgebrochen')}: {message}")
            self.refresh_creator_info()

            if not success:
                # 1. Update Fortschritt column (Col 5) to cleanly reflect stopped state
                for cfg in configs:
                    name = cfg['name']
                    r = name_to_row.get(name)
                    if r is None or r >= self.main_table.rowCount():
                        continue
                    done_set = completed_tasks.get(name, set())
                    done_count = len(done_set)
                    pb = self._get_row_progressbar(r)
                    if pb:
                        pb.setValue(done_count)
                        if done_count >= total_tasks_count:
                            pb.setFormat(f"{total_tasks_count}/{total_tasks_count} Fertig ✓")
                            pb.setProperty("class", "SuccessBar")
                            pb.style().unpolish(pb)
                            pb.style().polish(pb)
                        else:
                            stopped_str = tr_ui("repo_settings.progress_stopped_format", "{done}/{total} Gestoppt", done=done_count, total=total_tasks_count)
                            pb.setFormat(stopped_str)
                            pb.setProperty("class", "")
                            pb.style().unpolish(pb)
                            pb.style().polish(pb)

                        tooltip_lines = [f"<b>{tr_ui('repo_settings.tasks_for', 'Aufgaben für {name}', name=name)} ({done_count}/{total_tasks_count}) - {tr_ui('repo_settings.status_aborted_short', 'Gestoppt')}:</b>"]
                        for t in active_tasks:
                            t_icon, t_name = task_labels[t]
                            if t in done_set:
                                badge = "✓ Fertig"
                            else:
                                badge = f"⏹ {tr_ui('repo_settings.status_aborted_short', 'Gestoppt')}"
                            tooltip_lines.append(f"• {t_icon} {t_name}: <b>{badge}</b>")
                        pb.setToolTip("<br>".join(tooltip_lines))

                # 2. Put Col 3 and Col 4 in loading mode for incomplete tasks
                repos_to_refresh = []
                for cfg in configs:
                    name = cfg['name']
                    r = name_to_row.get(name)
                    if r is None or r >= self.main_table.rowCount():
                        continue
                    done_set = completed_tasks.get(name, set())

                    cell_a = self._get_row_dual_cell(r, 3)
                    if cell_a and (('engine' not in done_set and 'transpositions' not in done_set) or cell_a.label.isHidden()):
                        cell_a.show_text(tr_ui("analysis.loading", "Laden..."), tr_ui("analysis.loading", "Laden..."))

                    cell_c = self._get_row_dual_cell(r, 4)
                    if cell_c and ('lichess' not in done_set or cell_c.label.isHidden()):
                        cell_c.show_text(tr_ui("analysis.loading", "Laden..."), tr_ui("analysis.loading", "Laden..."))

                    repos_to_refresh.append({'row': r, 'name': name})

                # 3. Reload stats in background via RepertoireStatsWorker without freezing
                if repos_to_refresh:
                    if hasattr(self, 'stats_worker') and self.stats_worker and self.stats_worker.isRunning():
                        try: self.stats_worker.disconnect()
                        except Exception: pass
                        self.stats_worker.stop()
                        self.stats_worker.wait(200)

                    self.stats_worker = RepertoireStatsWorker(repos_to_refresh)

                    def _on_stats_after_batch(row, status, cov, elo):
                        if row < self.main_table.rowCount():
                            cell_a = self._get_row_dual_cell(row, 3)
                            if cell_a and "Laden" in cell_a.label.text():
                                status_str = str(status)
                                cell_a.show_text(status_str, f"Analyse: {status_str}")
                            cell_c = self._get_row_dual_cell(row, 4)
                            if cell_c and "Laden" in cell_c.label.text():
                                cov_str = f"{cov:.1f}%"
                                cell_c.show_text(cov_str, f"Coverage: {cov_str}")
                            if elo:
                                item_e = self.main_table.item(row, 2)
                                if item_e and "Laden" in item_e.text():
                                    disp = get_elo_display(elo)
                                    item_e.setText(disp)
                                    item_e.setToolTip(disp)

                    self.stats_worker.stats_ready.connect(_on_stats_after_batch)
                    self.stats_worker.finished.connect(self._check_stop_loading_timer)
                    self.start_loading_animation()
                    self.stats_worker.start()
                else:
                    self._check_stop_loading_timer()
            else:
                self._check_stop_loading_timer()

        self.m_thread.finished_signal.connect(on_batch_done)
        self.m_thread.start(QThread.Priority.LowPriority)

    # ─── Cleanup ────────────────────────────────────────────────────────────

    def stop_all_workers(self):
        workers = [getattr(self, 'stats_loader', None), getattr(self, 'creator_stats_loader', None),
                   getattr(self, 'stats_worker', None), getattr(self, 'w_eng', None),
                   getattr(self, 'w_lich', None), getattr(self, 'm_thread', None),
                   getattr(self, 'update_worker', None), getattr(self, 'stockfish_update_worker', None),
                   getattr(self, '_book_export_thread', None), getattr(self, '_global_token_worker', None)]
        for w in workers:
            if w and not (isinstance(w, sip.simplewrapper) and sip.isdeleted(w)) and w.isRunning():
                try: w.disconnect()
                except Exception: pass
                if hasattr(w, 'cancel'): w.cancel()
                if hasattr(w, 'stop'): w.stop()
                w.requestInterruption()
                if not w.wait(200):
                    try:
                        w.setParent(None)
                    except Exception:
                        pass
                    if w not in _detached_threads_keepalive:
                        _detached_threads_keepalive.append(w)
                        try:
                            w.finished.connect(lambda obj=w: _detached_threads_keepalive.remove(obj) if obj in _detached_threads_keepalive else None)
                        except Exception:
                            pass
                    
        if hasattr(self, "loading_timer") and self.loading_timer:
            try: self.loading_timer.stop()
            except Exception: pass

    def reject(self):
        self._flush_pending_description()
        self.stop_all_workers()
        super().reject()

    def accept(self):
        self._flush_pending_description()
        self.stop_all_workers()
        super().accept()

    def closeEvent(self, event):
        self._flush_pending_description()
        self.stop_all_workers()
        if self._owned_backend:
            try: self._owned_backend.close()
            except Exception: pass
        super().closeEvent(event)
