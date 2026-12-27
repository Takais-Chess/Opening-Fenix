import math

from PyQt6.QtCore import Qt, QRectF, QSize, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QSplitterHandle,
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from opening_fenix.core.translation import tr_ui
from opening_fenix.core.utils import get_elo_display, localize_san
from opening_fenix.gui.scaling import scale
from opening_fenix.gui.styles import COLORS, get_chevron_icon_path, get_tooltip_style, is_dark_mode

ROLE_IN_REPERTOIRE = Qt.ItemDataRole.UserRole + 1
ROLE_WDL_DATA = Qt.ItemDataRole.UserRole + 2
ROLE_POPULARITY = Qt.ItemDataRole.UserRole + 3

DB_CATEGORIES = ("low", "mid", "high", "masters")

# Lichess-style neutral W/D/L and evaluation bar palette (subtle vertical gradients)
_LICHESS_WHITE_TOP = QColor("#FFFFFF")
_LICHESS_WHITE_BOT = QColor("#E6E6E6")
_LICHESS_WHITE_FG = QColor("#333333")
_LICHESS_DRAW_TOP = QColor("#B5B5B5")
_LICHESS_DRAW_BOT = QColor("#9B9B9B")
_LICHESS_DRAW_FG = QColor("#FFFFFF")
_LICHESS_BLACK_TOP = QColor("#636363")
_LICHESS_BLACK_BOT = QColor("#4A4A4A")
_LICHESS_BLACK_FG = QColor("#FFFFFF")
_LICHESS_BAR_BORDER = QColor(0, 0, 0, 46)  # rgba(0, 0, 0, 0.18)


def _v_gradient(rect: QRectF, top_color: QColor, bot_color: QColor) -> QLinearGradient:
    grad = QLinearGradient(rect.left(), rect.top(), rect.left(), rect.bottom())
    grad.setColorAt(0.0, top_color)
    grad.setColorAt(1.0, bot_color)
    return grad


def format_game_count(games_count: int) -> str:
    if games_count >= 1_000_000:
        return f"{games_count / 1_000_000:.1f}M"
    if games_count >= 1_000:
        if games_count < 100_000:
            return f"{games_count / 1_000:.1f}k"
        return f"{games_count / 1_000:.0f}k"
    return str(games_count)


def _parse_score_to_white_ratio(score_str: str) -> float:
    """Converts a chess eval string (e.g. '+0.24', '-1.50', '#3', '-#2') to a 0.05..0.95 White fill ratio."""
    if not score_str:
        return 0.5
    s = str(score_str).strip().replace(",", ".")
    if s in ("...", "—", ""):
        return 0.5
    if "#" in s or "M" in s.upper():
        return 0.05 if s.startswith("-") else 0.95
    try:
        pawns = float(s)
    except ValueError:
        return 0.5
    # Smooth logistic curve mapping pawns -> [0.05, 0.95]
    ratio = 1.0 / (1.0 + math.exp(-0.55 * pawns))
    return max(0.05, min(0.95, ratio))


class MoveIndicatorDelegate(QStyledItemDelegate):
    """Paints bold move SAN text cleanly and prevents column clipping via sizeHint()."""

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        bold_font = QFont(option.font)
        bold_font.setBold(True)
        fm = QFontMetrics(bold_font)
        width = max(scale(44), fm.horizontalAdvance(text) + scale(18))
        return QSize(width, scale(30))

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        opt.text = ""

        widget = opt.widget
        style = widget.style() if widget else QApplication.style()
        style.drawPrimitive(QStyle.PrimitiveElement.PE_PanelItemViewItem, opt, painter, widget)

        painter.save()
        bold_font = QFont(opt.font)
        bold_font.setBold(True)
        painter.setFont(bold_font)
        painter.setPen(QColor(COLORS["brown_text"]))
        painter.drawText(opt.rect, int(Qt.AlignmentFlag.AlignCenter), text)
        painter.restore()


class WdlBarDelegate(QStyledItemDelegate):
    """Paints a Lichess-style pill-shaped stacked White / Draw / Black bar."""

    _EMPTY_BG = QColor(62, 39, 35, 18)
    _EMPTY_BORDER = QColor(62, 39, 35, 36)
    _EMPTY_FG = QColor(93, 64, 55, 200)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""

        widget = opt.widget
        style = widget.style() if widget else QApplication.style()
        style.drawPrimitive(QStyle.PrimitiveElement.PE_PanelItemViewItem, opt, painter, widget)

        wdl = index.data(ROLE_WDL_DATA)
        if not wdl or len(wdl) < 4:
            return

        w_pct, d_pct, b_pct, has_wdl = wdl

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        pad_x = scale(4)
        bar_h = min(max(scale(16), opt.rect.height() - scale(10)), scale(20))
        bar_w = max(0, opt.rect.width() - pad_x * 2)
        if bar_w <= 4:
            painter.restore()
            return

        bar_y = opt.rect.top() + (opt.rect.height() - bar_h) / 2.0
        bar_rect = QRectF(opt.rect.left() + pad_x, bar_y, bar_w, bar_h)
        radius = bar_h / 2.0

        font = QFont(opt.font)
        font_pt = max(6.5, min(font.pointSizeF() if font.pointSizeF() > 0 else 8.5, 9.0))
        font.setPointSizeF(font_pt)
        font.setBold(False)
        painter.setFont(font)

        if has_wdl:
            total = max(0.0, float(w_pct)) + max(0.0, float(d_pct)) + max(0.0, float(b_pct))
            if total <= 0.0:
                painter.restore()
                return

            w_width = bar_w * (max(0.0, float(w_pct)) / total)
            d_width = bar_w * (max(0.0, float(d_pct)) / total)
            b_width = bar_w - w_width - d_width

            clip_path = QPainterPath()
            clip_path.addRoundedRect(bar_rect, radius, radius)
            painter.setClipPath(clip_path)

            x = bar_rect.left()
            segments = (
                (w_width, _LICHESS_WHITE_TOP, _LICHESS_WHITE_BOT, _LICHESS_WHITE_FG, round(w_pct)),
                (d_width, _LICHESS_DRAW_TOP, _LICHESS_DRAW_BOT, _LICHESS_DRAW_FG, round(d_pct)),
                (b_width, _LICHESS_BLACK_TOP, _LICHESS_BLACK_BOT, _LICHESS_BLACK_FG, round(b_pct)),
            )
            min_label_w = scale(28)
            painter.setPen(Qt.PenStyle.NoPen)
            for seg_w, top_c, bot_c, fg_color, pct_int in segments:
                if seg_w <= 0.2:
                    continue
                seg_rect = QRectF(x, bar_y, seg_w + 0.5, bar_h)
                painter.fillRect(seg_rect, _v_gradient(seg_rect, top_c, bot_c))
                if seg_w >= min_label_w:
                    painter.setPen(fg_color)
                    painter.drawText(
                        QRectF(x, bar_y, seg_w, bar_h),
                        int(Qt.AlignmentFlag.AlignCenter),
                        f"{pct_int}%",
                    )
                    painter.setPen(Qt.PenStyle.NoPen)
                x += seg_w

            painter.setClipping(False)
            painter.setPen(QPen(_LICHESS_BAR_BORDER, 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(bar_rect, radius, radius)
        else:
            painter.setBrush(self._EMPTY_BG)
            painter.setPen(QPen(self._EMPTY_BORDER, 1.0))
            painter.drawRoundedRect(bar_rect, radius, radius)
            painter.setPen(self._EMPTY_FG)
            fallback_txt = f"½ {round(d_pct)}%" if d_pct > 0 else "—"
            painter.drawText(bar_rect, int(Qt.AlignmentFlag.AlignCenter), fallback_txt)

        painter.restore()


class EngineToggleSwitch(QPushButton):
    """Lichess-inspired pill toggle switch in Opening Fenix's warm terracotta palette.
    Preserves QPushButton text() for accessibility and test compatibility while painting a clean switch."""

    _OFF_TRACK = QColor("#C5BCB4")
    _OFF_TRACK_HOVER = QColor("#B4AAA1")
    _ON_TRACK = QColor(COLORS["burnt_orange"])       # #D35400
    _ON_TRACK_HOVER = QColor("#B84800")
    _DISABLED_TRACK = QColor("#DCD6D0")
    _KNOB_BG = QColor("#FFFFFF")
    _KNOB_BORDER = QColor(62, 39, 35, 36)
    _ICON_OFF = QColor("#8D837A")
    _ICON_ON = QColor(COLORS["burnt_orange"])

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(scale(46), scale(26))
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._hovered = False

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())
        track_rect = QRectF(1.0, 1.0, w - 2.0, h - 2.0)
        radius = track_rect.height() / 2.0

        if not self.isEnabled():
            track_color = self._DISABLED_TRACK
        elif self.isChecked():
            track_color = self._ON_TRACK_HOVER if self._hovered else self._ON_TRACK
        else:
            track_color = self._OFF_TRACK_HOVER if self._hovered else self._OFF_TRACK

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track_color)
        painter.drawRoundedRect(track_rect, radius, radius)

        # Sliding circular knob
        margin = 3.0
        knob_d = h - margin * 2.0
        knob_x = (w - margin - knob_d) if self.isChecked() else margin
        knob_rect = QRectF(knob_x, margin, knob_d, knob_d)

        painter.setBrush(self._KNOB_BG)
        painter.setPen(QPen(self._KNOB_BORDER, 1.0))
        painter.drawEllipse(knob_rect)

        # Crisp checkmark (ON) or X (OFF) inside knob
        cx = knob_rect.center().x()
        cy = knob_rect.center().y()
        s = knob_d * 0.22
        if self.isChecked():
            pen = QPen(self._ICON_ON, max(1.6, scale(2)))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.drawLine(int(cx - s), int(cy), int(cx - s * 0.2), int(cy + s * 0.85))
            painter.drawLine(int(cx - s * 0.2), int(cy + s * 0.85), int(cx + s * 1.1), int(cy - s * 0.8))
        else:
            pen = QPen(self._ICON_OFF, max(1.6, scale(2)))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(int(cx - s * 0.85), int(cy - s * 0.85), int(cx + s * 0.85), int(cy + s * 0.85))
            painter.drawLine(int(cx + s * 0.85), int(cy - s * 0.85), int(cx - s * 0.85), int(cy + s * 0.85))


class EngineEvalBar(QWidget):
    """Sleek Lichess-style thin horizontal evaluation bar matching the database W/D/L bars."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._score_str = ""
        self._depth_str = ""
        self._white_ratio = 0.5
        self.setFixedHeight(scale(8))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_evaluation(self, score_str: str, depth_str: str = ""):
        self._score_str = str(score_str or "").strip()
        self._depth_str = str(depth_str or "").strip()
        self._white_ratio = _parse_score_to_white_ratio(self._score_str)
        self.update()

    def reset(self):
        self._score_str = ""
        self._depth_str = ""
        self._white_ratio = 0.5
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(scale(2), 1.0, max(0, self.width() - scale(4)), max(0, self.height() - 2.0))
        if rect.width() <= 4 or rect.height() <= 2:
            return
        radius = rect.height() / 2.0

        clip_path = QPainterPath()
        clip_path.addRoundedRect(rect, radius, radius)
        painter.setClipPath(clip_path)

        white_w = rect.width() * self._white_ratio
        white_rect = QRectF(rect.left(), rect.top(), white_w + 0.5, rect.height())
        black_rect = QRectF(rect.left() + white_w, rect.top(), rect.width() - white_w + 0.5, rect.height())
        painter.fillRect(white_rect, _v_gradient(white_rect, _LICHESS_WHITE_TOP, _LICHESS_WHITE_BOT))
        painter.fillRect(black_rect, _v_gradient(black_rect, _LICHESS_BLACK_TOP, _LICHESS_BLACK_BOT))

        # Subtle center tick at 0.00
        mid_x = rect.left() + rect.width() / 2.0
        painter.setPen(QPen(QColor(0, 0, 0, 64), 1.0))
        painter.drawLine(int(mid_x), int(rect.top()), int(mid_x), int(rect.bottom()))

        painter.setClipping(False)
        painter.setPen(QPen(_LICHESS_BAR_BORDER, 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, radius, radius)


class EngineScoreTextDelegate(QStyledItemDelegate):
    """Renders engine evaluations as clean, unbadged bold text to avoid jarring contrast near 0.00."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = str(opt.text or "").strip()
        opt.text = ""

        widget = opt.widget
        style = widget.style() if widget else QApplication.style()
        style.drawPrimitive(QStyle.PrimitiveElement.PE_PanelItemViewItem, opt, painter, widget)

        if not text:
            return

        painter.save()
        font = QFont(opt.font)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor(COLORS["brown_text"]))
        painter.drawText(opt.rect, int(Qt.AlignmentFlag.AlignCenter), text)
        painter.restore()


# Backwards-compatible alias in case anything imports the old name
EngineScoreBadgeDelegate = EngineScoreTextDelegate


class _SectionDividerHandle(QSplitterHandle):
    """Full-width hairline separator with 3 tiny centered grip dots (clearly not a scrollbar)."""

    def __init__(self, orientation, parent):
        super().__init__(orientation, parent)
        self._hovered = False
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setCursor(Qt.CursorShape.SplitVCursor)

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = self.width()
        mid_y = self.height() / 2.0
        if is_dark_mode():
            line_color = QColor(204, 111, 51, 145) if self._hovered else QColor(229, 231, 235, 42)
            dot_color = QColor(204, 111, 51, 210) if self._hovered else QColor(229, 231, 235, 105)
        else:
            line_color = QColor(211, 84, 0, 115) if self._hovered else QColor(62, 39, 35, 38)
            dot_color = QColor(211, 84, 0, 175) if self._hovered else QColor(62, 39, 35, 85)

        # Full-width hairline with a small gap around the 3 centered grip dots
        center_x = w / 2.0
        gap_half = scale(18)
        pen = QPen(line_color, 1.0)
        painter.setPen(pen)
        painter.drawLine(scale(6), int(mid_y), int(center_x - gap_half), int(mid_y))
        painter.drawLine(int(center_x + gap_half), int(mid_y), w - scale(6), int(mid_y))

        # 3 small centered grip dots
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(dot_color)
        r = max(1.2, scale(1.5))
        for offset in (-scale(7), 0, scale(7)):
            painter.drawEllipse(QRectF(center_x + offset - r, mid_y - r, r * 2, r * 2))


class SectionDividerSplitter(QSplitter):
    """Vertical QSplitter that uses a hairline + grip-dots handle between stacked databases."""

    def createHandle(self):
        return _SectionDividerHandle(self.orientation(), self)


class EnginePvDelegate(QStyledItemDelegate):
    """Paints engine variations with a bold first move and muted continuation, eliding cleanly."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = str(opt.text or "")
        opt.text = ""

        widget = opt.widget
        style = widget.style() if widget else QApplication.style()
        style.drawPrimitive(QStyle.PrimitiveElement.PE_PanelItemViewItem, opt, painter, widget)

        if not text:
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        first_uci = index.data(Qt.ItemDataRole.UserRole)
        text_rect = opt.rect.adjusted(scale(6), 0, -scale(6), 0)

        if not first_uci:
            # Status message (e.g. "Engine wird gestartet..." or "Partieende")
            painter.setFont(opt.font)
            painter.setPen(QColor(COLORS["light_text"]))
            painter.drawText(text_rect, int(Qt.AlignmentFlag.AlignCenter), text)
            painter.restore()
            return

        parts = text.split(" ", 1)
        first_move = parts[0]
        rest = (" " + parts[1]) if len(parts) > 1 else ""

        bold_font = QFont(opt.font)
        bold_font.setBold(True)
        fm_bold = QFontMetrics(bold_font)
        first_w = fm_bold.horizontalAdvance(first_move)

        painter.setFont(bold_font)
        painter.setPen(QColor(COLORS["brown_text"]))
        painter.drawText(
            QRectF(text_rect.left(), text_rect.top(), min(first_w + scale(2), text_rect.width()), text_rect.height()),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            first_move,
        )

        rem_w = text_rect.width() - first_w
        if rest and rem_w > scale(8):
            reg_font = QFont(opt.font)
            reg_font.setBold(False)
            fm_reg = QFontMetrics(reg_font)
            elided = fm_reg.elidedText(rest, Qt.TextElideMode.ElideRight, int(rem_w))
            painter.setFont(reg_font)
            painter.setPen(QColor(COLORS["light_text"]))
            painter.drawText(
                QRectF(text_rect.left() + first_w, text_rect.top(), rem_w, text_rect.height()),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                elided,
            )

        painter.restore()


class DatabaseMovesCard(QWidget):
    """Borderless opening database section designed to sit inside one unified #CommonMovesPill card."""

    category_changed = pyqtSignal(str)
    move_double_clicked = pyqtSignal(str)
    toggle_second_db_requested = pyqtSignal()
    close_requested = pyqtSignal()
    fetch_requested = pyqtSignal(str)
    token_setup_requested = pyqtSignal()

    def __init__(self, is_primary: bool = True, parent=None):
        super().__init__(parent)
        self.is_primary = is_primary
        self._is_loading = False
        self._error_code = ""
        self._second_db_open = False
        self.setMinimumWidth(scale(210))
        self.setMinimumHeight(scale(110))
        self.setObjectName("DatabaseMovesSection")
        self.setStyleSheet("#DatabaseMovesSection { background-color: transparent; }")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(scale(2), scale(4), scale(2), scale(4))
        layout.setSpacing(scale(5))

        # Header row: DB selector combo + optional "+ 2. DB" (only when closed) or rounded "✕"
        header_row = QHBoxLayout()
        header_row.setContentsMargins(scale(4), 0, scale(4), 0)
        header_row.setSpacing(scale(6))

        chevron_path = get_chevron_icon_path()
        self.combo_db = QComboBox()
        self.combo_db.setProperty("allow_wheel", True)
        self.combo_db.setProperty("class", "SmallCombo")
        self.combo_db.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_db.setMinimumContentsLength(10)
        self.combo_db.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_db.setCursor(Qt.CursorShape.PointingHandCursor)
        self.combo_db.setMinimumHeight(scale(26))
        for key in DB_CATEGORIES:
            self.combo_db.addItem(self._combo_label_for(key), key)
            self.combo_db.setItemData(self.combo_db.count() - 1, get_elo_display(key), Qt.ItemDataRole.ToolTipRole)
        self.combo_db.setStyleSheet(f"""
            QComboBox {{
                background-color: rgba(255, 255, 255, 0.65);
                color: {COLORS['brown_text']};
                border: 1px solid rgba(62, 39, 35, 0.16);
                border-radius: {scale(10)}px;
                padding: {scale(2)}px {scale(20)}px {scale(2)}px {scale(8)}px;
                font-size: {scale(11.5)}px;
                font-weight: bold;
            }}
            QComboBox:hover {{
                background-color: rgba(255, 255, 255, 0.92);
                border-color: {COLORS['burnt_orange']};
            }}
            QComboBox::drop-down {{
                subcontrol-origin: padding;
                subcontrol-position: top right;
                width: {scale(22)}px;
                border: none;
            }}
            QComboBox::down-arrow {{
                image: url({chevron_path});
                width: {scale(10)}px;
                height: {scale(10)}px;
            }}
            QComboBox QAbstractItemView {{
                background-color: {COLORS['beige']};
                color: {COLORS['brown_text']};
                border: 1px solid {COLORS['border']};
                selection-background-color: {COLORS['selection_soft_bg']};
                selection-color: {COLORS['selection_soft_text']};
            }}
            {get_tooltip_style()}
        """)
        self.combo_db.currentIndexChanged.connect(self._on_combo_changed)
        header_row.addWidget(self.combo_db, 1)

        if self.is_primary:
            self.btn_toggle_second_db = QPushButton(tr_ui("creator.btn_second_db_add", "+ 2. DB"))
            self.btn_toggle_second_db.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_toggle_second_db.setMinimumHeight(scale(26))
            self.btn_toggle_second_db.setToolTip(
                tr_ui("creator.btn_second_db_tooltip", "Zweite Datenbank zum Vergleichen öffnen")
            )
            self.btn_toggle_second_db.setStyleSheet(self._header_pill_style())
            self.btn_toggle_second_db.clicked.connect(self.toggle_second_db_requested.emit)
            header_row.addWidget(self.btn_toggle_second_db, 0)
            self.btn_close = None
        else:
            self.btn_toggle_second_db = None
            self.btn_close = QPushButton("✕")
            self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_close.setFixedSize(scale(26), scale(26))
            self.btn_close.setToolTip(
                tr_ui("creator.btn_second_db_close_tooltip", "Zweite Datenbank schließen")
            )
            self.btn_close.setStyleSheet(f"""
                QPushButton {{
                    background-color: rgba(255, 255, 255, 0.65);
                    color: {COLORS['light_text']};
                    border: 1px solid rgba(62, 39, 35, 0.16);
                    border-radius: {scale(10)}px;
                    font-size: {scale(11)}px;
                    font-weight: bold;
                    padding: 0px;
                    min-width: {scale(24)}px;
                    max-width: {scale(26)}px;
                }}
                QPushButton:hover {{
                    background-color: {COLORS['selection_soft_bg']};
                    color: {COLORS['selection_soft_text']};
                    border-color: {COLORS['burnt_orange']};
                }}
                {get_tooltip_style()}
            """)
            self.btn_close.clicked.connect(self.close_requested.emit)
            header_row.addWidget(self.btn_close, 0)

        layout.addLayout(header_row)

        # Moves table (3 columns: Move | Games/Popularity | W/D/L Bar)
        self.table = QTableWidget(0, 3)
        self.table.setWordWrap(False)
        self.table.setHorizontalHeaderLabels([
            tr_ui("creator.common_col_move", "Zug"),
            tr_ui("creator.common_col_games", "Partien"),
            tr_ui("creator.common_col_result", "Ergebnis"),
        ])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.table.verticalHeader().setDefaultSectionSize(scale(30))
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        self.move_delegate = MoveIndicatorDelegate(self.table)
        self.wdl_delegate = WdlBarDelegate(self.table)
        self.table.setItemDelegateForColumn(0, self.move_delegate)
        self.table.setItemDelegateForColumn(2, self.wdl_delegate)

        header = self.table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        header.setMinimumSectionSize(scale(28))
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)

        self.table.setStyleSheet(f"""
            QTableWidget {{
                background-color: transparent;
                alternate-background-color: rgba(62, 39, 35, 0.03);
                border: none;
            }}
            QHeaderView::section {{
                background-color: transparent;
                color: {COLORS['brown_text']};
                padding: {scale(3)}px {scale(4)}px;
                font-weight: bold;
                border: none;
                border-bottom: {scale(2)}px solid rgba(62, 39, 35, 0.14);
            }}
            QTableWidget::item {{
                padding: {scale(2)}px {scale(4)}px;
                border-bottom: 1px solid rgba(62, 39, 35, 0.07);
                color: {COLORS['brown_text']};
            }}
            QTableWidget::item:hover {{
                background-color: rgba(211, 84, 0, 0.07);
            }}
            QTableWidget::item:selected {{
                background-color: rgba(211, 84, 0, 0.13);
                color: {COLORS['brown_text']};
            }}
            {get_tooltip_style()}
        """)
        self.table.cellDoubleClicked.connect(self._on_cell_double_clicked)
        layout.addWidget(self.table, 1)

        # Empty / loading state widget with manual "Daten laden" button
        self.empty_state_widget = QWidget()
        self.empty_state_widget.setObjectName("DbEmptyState")
        self.empty_state_widget.setStyleSheet("#DbEmptyState { background-color: transparent; }")
        esl = QVBoxLayout(self.empty_state_widget)
        esl.setContentsMargins(scale(8), scale(10), scale(8), scale(10))
        esl.setSpacing(scale(8))
        esl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.lbl_empty_state = QLabel(tr_ui("creator.db_empty_state", "Keine Partien in dieser Datenbank."))
        self.lbl_empty_state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_empty_state.setWordWrap(True)
        self.lbl_empty_state.setStyleSheet(
            f"font-size: {scale(12)}px; color: {COLORS['light_text']}; background-color: transparent;"
        )
        esl.addWidget(self.lbl_empty_state)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(scale(8))
        btn_row.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.btn_load_data = QPushButton(tr_ui("creator.btn_db_load_data", "Daten laden"))
        self.btn_load_data.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_load_data.setMinimumHeight(scale(28))
        self.btn_load_data.setStyleSheet(self._header_pill_style())
        self.btn_load_data.clicked.connect(lambda: self.fetch_requested.emit(self.current_category()))
        btn_row.addWidget(self.btn_load_data)

        self.btn_setup_token = QPushButton(tr_ui("creator.btn_db_setup_token", "🔑 API-Token einrichten"))
        self.btn_setup_token.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_setup_token.setMinimumHeight(scale(28))
        self.btn_setup_token.setStyleSheet(f"""
            QPushButton {{
                background-color: {COLORS['selection_soft_bg']};
                color: {COLORS['selection_soft_text']};
                border: 1px solid {COLORS['burnt_orange']};
                border-radius: {scale(10)}px;
                padding: {scale(2)}px {scale(12)}px;
                font-size: {scale(11)}px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background-color: {COLORS['selection_soft_hover_bg']};
            }}
            {get_tooltip_style()}
        """)
        self.btn_setup_token.clicked.connect(self.token_setup_requested.emit)
        self.btn_setup_token.hide()
        btn_row.addWidget(self.btn_setup_token)

        esl.addLayout(btn_row)

        self.empty_state_widget.hide()
        layout.addWidget(self.empty_state_widget)

    def _header_pill_style(self) -> str:
        return f"""
            QPushButton {{
                background-color: rgba(255, 255, 255, 0.65);
                color: {COLORS['brown_text']};
                border: 1px solid rgba(62, 39, 35, 0.16);
                border-radius: {scale(10)}px;
                padding: {scale(2)}px {scale(12)}px;
                font-size: {scale(11)}px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background-color: {COLORS['selection_soft_bg']};
                border-color: {COLORS['burnt_orange']};
                color: {COLORS['selection_soft_text']};
            }}
            QPushButton:disabled {{
                color: {COLORS['light_text']};
                background-color: rgba(255, 255, 255, 0.35);
            }}
            {get_tooltip_style()}
        """

    def _on_combo_changed(self, idx: int):
        key = self.combo_db.itemData(idx)
        if key:
            self.category_changed.emit(str(key))

    def _on_cell_double_clicked(self, row: int, _column: int):
        item = self.table.item(row, 0)
        if item:
            uci = item.data(Qt.ItemDataRole.UserRole)
            if uci:
                self.move_double_clicked.emit(str(uci))

    def current_category(self) -> str:
        key = self.combo_db.currentData()
        return str(key) if key else "high"

    def set_category(self, internal_key: str, block_signals: bool = True):
        idx = self.combo_db.findData(internal_key)
        if idx == -1:
            return
        was_blocked = self.combo_db.signalsBlocked()
        if block_signals:
            self.combo_db.blockSignals(True)
        try:
            self.combo_db.setCurrentIndex(idx)
        finally:
            if block_signals:
                self.combo_db.blockSignals(was_blocked)

    @staticmethod
    def _combo_label_for(internal_key: str) -> str:
        compact_defaults = {
            "low": "Hobby (<1300)",
            "mid": "Vereins (~1700)",
            "high": "Lichess 2100+",
            "masters": "Meister",
        }
        return tr_ui(f"creator.db_combo_{internal_key}", compact_defaults.get(internal_key, get_elo_display(internal_key)))

    def refresh_category_labels(self):
        was_blocked = self.combo_db.signalsBlocked()
        self.combo_db.blockSignals(True)
        try:
            for i in range(self.combo_db.count()):
                key = self.combo_db.itemData(i)
                if key:
                    self.combo_db.setItemText(i, self._combo_label_for(str(key)))
                    self.combo_db.setItemData(i, get_elo_display(str(key)), Qt.ItemDataRole.ToolTipRole)
        finally:
            self.combo_db.blockSignals(was_blocked)

    def set_second_db_open(self, is_open: bool):
        self._second_db_open = bool(is_open)
        if self.btn_toggle_second_db is None:
            return
        # Hide "+ 2. DB" completely when DB 2 is open (DB 2 has its own close "✕" button)
        self.btn_toggle_second_db.setVisible(not self._second_db_open)

    def _apply_empty_state_ui(self):
        if self._is_loading:
            self.lbl_empty_state.setText(tr_ui("creator.db_loading_state", "Lade Datenbank..."))
            self.btn_load_data.setEnabled(False)
            self.btn_load_data.show()
            self.btn_setup_token.hide()
        elif self._error_code == "no_token":
            self.lbl_empty_state.setText(
                tr_ui(
                    "creator.db_error_no_token",
                    "Kein Lichess API-Token eingerichtet.\nDie Lichess-Datenbank erfordert ein kostenloses API-Token.",
                )
            )
            self.btn_load_data.hide()
            self.btn_setup_token.show()
        elif self._error_code == "unauthorized":
            self.lbl_empty_state.setText(
                tr_ui(
                    "creator.db_error_unauthorized",
                    "Lichess API-Token ungültig oder abgelaufen.\nBitte überprüfe dein Token in den Einstellungen.",
                )
            )
            self.btn_load_data.hide()
            self.btn_setup_token.show()
        elif self._error_code == "rate_limited":
            self.lbl_empty_state.setText(
                tr_ui(
                    "creator.db_error_rate_limited",
                    "Lichess-Abfragelimit erreicht. Bitte warte kurz und versuche es erneut.",
                )
            )
            self.btn_load_data.setEnabled(True)
            self.btn_load_data.show()
            self.btn_setup_token.hide()
        elif self._error_code == "network":
            self.lbl_empty_state.setText(
                tr_ui(
                    "creator.db_error_network",
                    "Verbindung zu Lichess fehlgeschlagen. Bitte prüfe deine Internetverbindung.",
                )
            )
            self.btn_load_data.setEnabled(True)
            self.btn_load_data.show()
            self.btn_setup_token.hide()
        else:
            self.lbl_empty_state.setText(tr_ui("creator.db_empty_state", "Keine Partien in dieser Datenbank."))
            self.btn_load_data.setEnabled(True)
            self.btn_load_data.show()
            self.btn_setup_token.hide()

    def set_error_state(self, error_code: str):
        self._is_loading = False
        self._error_code = str(error_code or "")
        if self.table.rowCount() == 0:
            self._apply_empty_state_ui()
            self.table.hide()
            self.empty_state_widget.show()

    def set_loading(self, loading: bool):
        self._is_loading = bool(loading)
        if self._is_loading:
            self._error_code = ""
        if self.table.rowCount() == 0:
            self._apply_empty_state_ui()
            self.table.hide()
            self.empty_state_widget.show()

    def populate(self, common_moves: list, total_games: int, repertoire_ucis: set, lang: str = "de"):
        display_moves = (common_moves or [])[:10]
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(display_moves))
            if not display_moves:
                self.table.hide()
                self._apply_empty_state_ui()
                self.empty_state_widget.show()
                return

            self._is_loading = False
            self._error_code = ""
            self.empty_state_widget.hide()
            self.table.show()

            for r, mv in enumerate(display_moves):
                uci = mv.get("uci", "")
                san_text = localize_san(mv.get("san", uci), lang)
                in_rep = uci in repertoire_ucis

                games_count = int(mv.get("total", 0))
                games_str = format_game_count(games_count)
                share_pct = round((games_count / total_games) * 100) if total_games > 0 else 0

                w_pct = float(mv.get("white_pct", 0.0))
                d_pct = float(mv.get("draw_pct", 0.0))
                b_pct = float(mv.get("black_pct", 0.0))
                has_wdl = (w_pct > 0.0) or (b_pct > 0.0) or (d_pct >= 99.0)

                tooltip_lines = [
                    tr_ui(
                        "creator.db_tooltip_summary",
                        "{move}: {games} Partien ({share}%)",
                        move=san_text,
                        games=f"{games_count:,}".replace(",", "."),
                        share=share_pct,
                    ),
                ]
                if has_wdl:
                    tooltip_lines.append(
                        tr_ui(
                            "creator.db_tooltip_wdl",
                            "Weiß {w}% · Remis {d}% · Schwarz {b}%",
                            w=round(w_pct),
                            d=round(d_pct),
                            b=round(b_pct),
                        )
                    )
                tooltip = "\n".join(tooltip_lines)

                # Column 0: Move SAN
                item_san = QTableWidgetItem(san_text)
                item_san.setData(Qt.ItemDataRole.UserRole, uci)
                item_san.setData(ROLE_IN_REPERTOIRE, in_rep)
                item_san.setToolTip(tooltip)
                self.table.setItem(r, 0, item_san)

                # Column 1: Popularity share % + game count (clean Lichess spacing)
                pop_text = f"{share_pct}%  {games_str}"
                item_games = QTableWidgetItem(pop_text)
                item_games.setData(ROLE_POPULARITY, (share_pct, games_str))
                item_games.setForeground(QColor(COLORS['light_text']))
                item_games.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                item_games.setToolTip(tooltip)
                self.table.setItem(r, 1, item_games)

                # Column 2: Stacked W/D/L bar
                item_wdl = QTableWidgetItem("")
                item_wdl.setData(ROLE_WDL_DATA, (w_pct, d_pct, b_pct, has_wdl))
                item_wdl.setToolTip(tooltip)
                self.table.setItem(r, 2, item_wdl)

            self.resize_columns()
        finally:
            self.table.setUpdatesEnabled(True)

    def resize_columns(self):
        if not hasattr(self, "table"):
            return
        total_width = self.table.viewport().width()
        if total_width <= 0:
            return

        if total_width < scale(220):
            fs = 8.0
        elif total_width < scale(280):
            fs = 8.5
        elif total_width < scale(340):
            fs = 9.0
        else:
            fs = 9.5

        font = self.table.font()
        font.setPointSizeF(float(fs))
        self.table.setFont(font)

        header = self.table.horizontalHeader()
        header_font = header.font()
        header_font.setPointSizeF(float(fs))
        header.setFont(header_font)

        if total_width < scale(250):
            labels = [
                tr_ui("creator.common_col_move_short", "Zug"),
                tr_ui("creator.common_col_games_short", "Part."),
                tr_ui("creator.common_col_result_short", "W / R / S"),
            ]
        else:
            labels = [
                tr_ui("creator.common_col_move", "Zug"),
                tr_ui("creator.common_col_games", "Partien"),
                tr_ui("creator.common_col_result", "Weiß / Remis / Schwarz"),
            ]

        current_labels = [
            self.table.horizontalHeaderItem(i).text()
            for i in range(3)
            if self.table.horizontalHeaderItem(i)
        ]
        if current_labels != labels:
            self.table.setHorizontalHeaderLabels(labels)

        compact_games = total_width < scale(225)
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 1)
            if not it:
                continue
            pop_data = it.data(ROLE_POPULARITY)
            if not pop_data or len(pop_data) < 2:
                continue
            share_pct, games_str = pop_data
            target_txt = games_str if compact_games else f"{share_pct}%  {games_str}"
            if it.text() != target_txt:
                it.setText(target_txt)

        header.blockSignals(True)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.blockSignals(False)
