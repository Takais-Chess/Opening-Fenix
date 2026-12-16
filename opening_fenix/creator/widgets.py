import sys
import os
import json
from typing import Optional, List, Dict, Any, Tuple, Set
from PyQt6 import sip
import chess
import chess.engine
import chess.pgn
import io
import datetime
import shutil
import multiprocessing
import re
import collections
import heapq
import webbrowser
import time
import stat
import unicodedata

from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QTreeWidget, QTreeWidgetItem, QLabel, QLineEdit,
    QPushButton, QFileDialog, QMessageBox, QSplitter, QFrame,
    QComboBox, QInputDialog, QCheckBox, QGroupBox, QFormLayout,
    QDialog, QTextEdit, QHeaderView, QMenu, QGridLayout,
    QScrollArea, QSlider, QSpinBox, QDoubleSpinBox, QRadioButton, QButtonGroup,
    QTabWidget, QProgressBar, QProgressDialog, QListWidget,
    QTableWidget, QTableWidgetItem, QApplication, QToolBar, QToolTip, QStyle, QListWidgetItem, QStackedWidget, QPlainTextEdit,
    QGraphicsDropShadowEffect, QAbstractItemView, QSizePolicy, QStyledItemDelegate, QStyleOptionViewItem
)
from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QPoint, QUrl, QRectF, QSize, QEvent, QThread
from PyQt6.QtGui import QIcon, QAction, QColor, QPainter, QBrush, QPen, QPolygonF, QPalette, QFontMetrics, QFont, QPainterPath, QPixmap, QImage
from PyQt6.QtMultimedia import QSoundEffect
from sqlalchemy import or_, func, desc, text
from sqlalchemy.orm import joinedload

from opening_fenix.core.models import DatabaseManager, Position, Move, RepertoireMove, RepertoireLevel, Metadata, LichessData, MovePriority
from opening_fenix.core.db.database import commit_with_retry, DatabaseCorruptedException
from opening_fenix.core.data_tools import get_base_path, get_user_dir, get_repertoire_analysis_status, calculate_local_priority_scores
from opening_fenix.core.utils import get_repertoire_db_path, get_repertoire_dir, initialize_repertoire_assets, localize_san, get_elo_display, get_elo_internal, parse_comment, get_multilingual_comment_dict, combine_comments, format_multilingual_comment, get_repertoire_comment_stats, format_move_notation, natural_sort_key, clean_chessbase_annotations, clean_comment_parentheses, extract_eval_symbol, strip_eval_symbol, has_meaningful_comment, get_lang_display_label, EVAL_SYMBOLS, translate_chess_comment, volume_percent_to_gain, get_default_engine_hash, resolve_engine_hash, migrate_legacy_engine_hash, AUX_PATH_QUALITY_MAX_HASH_MB
from opening_fenix.core.threads import AnalysisThread, LichessImportThread, IslandDetectionThread, BackgroundEnrichmentThread, PGNImportThread, MaintenanceThread, HoleFinderThread, FenIndexBuilderThread, BfsTranspositionThread, InstantMultiPVThread, PathQualityEvalThread

from opening_fenix.core.services.maintenance_service import list_all_repertoires
from opening_fenix.core.engine import EngineThread
from opening_fenix.gui.widgets.board_widget import ChessBoardWidget, THEMES
from opening_fenix.gui.dialogs.export_dialog import ExportDialog
from opening_fenix.gui.widgets.common import AspectRatioFrame, BoardCornerResizeController, WindowArrowKeyFilter
from opening_fenix.gui.dialogs.repo_settings_dialog import RepoSettingsDialog, DiagnosticDialog
from opening_fenix.gui.dialogs.hole_recommendation_dialog import HoleRecommendationSettingsDialog
from opening_fenix.gui.widgets.lichess_lockout_overlay import LichessLockoutOverlay
from opening_fenix.core.services.lichess_lockout_service import LichessLockoutWorker
from opening_fenix.core.logger import logger
from opening_fenix.core.version import APP_VERSION

# Import centralized styles
from opening_fenix.gui.styles import get_creator_window_style, get_creator_toolbar_style, COLORS, set_consistent_icon, get_bw_glass_style, setup_light_palette, get_chevron_icon_path, get_tooltip_style, get_settings_gear_icon, get_audit_icon, bring_window_to_front
from opening_fenix.gui.widgets.title_bar import CustomTitleBar
from opening_fenix.gui.scaling import scale, scaler, get_available_geometry
from opening_fenix.core.translation import tr_ui



def _cw_mod():
    import opening_fenix.creator.creator_window as _cw
    return _cw


class SortableTreeWidgetItem(QTreeWidgetItem):
    def __lt__(self, other):
        col = self.treeWidget().sortColumn()
        if col in (1, 2): # Priority column (1) or Pos-Prio column (2)
            v1 = self.data(col, Qt.ItemDataRole.UserRole)
            v2 = other.data(col, Qt.ItemDataRole.UserRole)
            if v1 is None: v1 = -1.0
            if v2 is None: v2 = -1.0
            return v1 < v2
        return natural_sort_key(self.text(col)) < natural_sort_key(other.text(col))


class CandidateMoveItemDelegate(QStyledItemDelegate):
    """Paints a unified soft-tinted rounded pill across all columns of a selected move row."""

    def paint(self, painter, option, index):
        if option.state & QStyle.StateFlag.State_Selected:
            opt = QStyleOptionViewItem(option)
            self.initStyleOption(opt, index)
            widget = opt.widget
            header = widget.header() if hasattr(widget, "header") else None
            if header is not None and header.length() > 0:
                offset = header.offset()
                row_left = -offset
                row_right = header.length() - offset
            else:
                row_left = opt.rect.left()
                row_right = opt.rect.right() + 1

            is_hovered = bool(opt.state & QStyle.StateFlag.State_MouseOver)
            fill_color = QColor(
                COLORS["selection_soft_hover_bg"] if is_hovered else COLORS["selection_soft_bg"]
            )
            border_color = QColor(COLORS["burnt_orange"])

            painter.save()
            painter.setClipRect(opt.rect)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            border_w = 1.5
            # Inset keeps the outer stroke inside each cell's clip rect without row-edge clipping.
            inset = border_w / 2.0 + 0.25
            radius = float(max(4, scale(6)))
            row_rect = QRectF(
                row_left + inset,
                opt.rect.top() + inset,
                max(2.0, (row_right - row_left) - 2.0 * inset),
                max(2.0, opt.rect.height() - 2.0 * inset),
            )
            path = QPainterPath()
            path.addRoundedRect(row_rect, radius, radius)
            painter.fillPath(path, fill_color)
            pen = QPen(border_color, border_w)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.drawPath(path)
            painter.restore()

        super().paint(painter, option, index)


from .repo_selection_dialog import NewRepertoireDialog, get_repertoire_cover_path

def get_rounded_pixmap(pixmap: QPixmap, size: QSize, radius: int) -> QPixmap:
    if size.width() <= 0 or size.height() <= 0:
        size = QSize(scale(28), scale(28))
    target = QPixmap(size)
    target.fill(Qt.GlobalColor.transparent)
    painter = QPainter(target)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    path = QPainterPath()
    path.addRoundedRect(0, 0, size.width(), size.height(), radius, radius)
    painter.setClipPath(path)
    scaled = pixmap.scaled(
        size,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation
    )
    x = max(0, (scaled.width() - size.width()) // 2)
    y = max(0, (scaled.height() - size.height()) // 2)
    painter.drawPixmap(0, 0, scaled, x, y, size.width(), size.height())
    painter.end()
    return target


class ActiveRepoButton(QPushButton):
    """
    Toolbar button displaying the active repertoire's cover thumbnail on the left,
    the repertoire name in the middle, and the load emoji + text '📂 Laden' on the right.
    Clicking it opens the Repertoire Selection dialog.
    """
    def __init__(self, parent=None):
        super().__init__("", parent)
        self.setObjectName("ActiveRepoButton")
        self.setProperty("class", "GlassPill")
        self.setFixedHeight(scale(40))
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tr_ui("creator.toolbar_load_tooltip", "Ein anderes Repertoire laden"))
        
        self.layout_h = QHBoxLayout(self)
        self.layout_h.setContentsMargins(scale(6), 0, scale(12), 0)
        self.layout_h.setSpacing(scale(5))
        self.layout_h.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.layout_h.setSizeConstraint(QHBoxLayout.SizeConstraint.SetMinimumSize)
        
        # Cover thumbnail
        self.lbl_cover = QLabel()
        self.lbl_cover.setFixedSize(scale(28), scale(28))
        self.lbl_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_cover.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.layout_h.addWidget(self.lbl_cover, 0, Qt.AlignmentFlag.AlignVCenter)
        
        # Repertoire name
        self.lbl_name = QLabel()
        self.lbl_name.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        self.lbl_name.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        f_name = QFont("Segoe UI")
        f_name.setPixelSize(scale(13))
        f_name.setBold(True)
        self.lbl_name.setFont(f_name)
        self.lbl_name.setStyleSheet(f"font-weight: bold; font-size: {scale(13)}px; color: {COLORS['brown_text']}; border: none; background: transparent; padding: 0px;")
        self.layout_h.addWidget(self.lbl_name, 0, Qt.AlignmentFlag.AlignVCenter)
        
        # Separator
        self.lbl_sep = QLabel("│")
        self.lbl_sep.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_sep.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.lbl_sep.setStyleSheet(f"color: rgba(62, 39, 35, 0.25); font-size: {scale(14)}px; font-weight: normal; border: none; background: transparent; padding: 0px;")
        self.layout_h.addWidget(self.lbl_sep, 0, Qt.AlignmentFlag.AlignVCenter)

        # Load action text
        self.lbl_load = QLabel(tr_ui("creator.toolbar_load", "📂 Laden"))
        self.lbl_load.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        self.lbl_load.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        f_load = QFont("Segoe UI")
        f_load.setPixelSize(scale(13))
        f_load.setBold(True)
        self.lbl_load.setFont(f_load)
        self.lbl_load.setStyleSheet(f"color: {COLORS['burnt_orange']}; font-size: {scale(13)}px; font-weight: bold; border: none; background: transparent; padding: 0px;")
        self.layout_h.addWidget(self.lbl_load, 0, Qt.AlignmentFlag.AlignVCenter)
        
        self.update_repo(None)

    def _calc_required_width(self) -> int:
        font_name = QFont("Segoe UI")
        font_name.setPixelSize(scale(13))
        font_name.setBold(True)
        fm_name = QFontMetrics(font_name)
        w_name = fm_name.horizontalAdvance(self.lbl_name.text() or "")
        
        font_load = QFont("Segoe UI")
        font_load.setPixelSize(scale(13))
        font_load.setBold(True)
        fm_load = QFontMetrics(font_load)
        w_load = fm_load.horizontalAdvance(self.lbl_load.text() or "")
        
        font_sep = QFont("Segoe UI")
        font_sep.setPixelSize(scale(14))
        fm_sep = QFontMetrics(font_sep)
        w_sep = fm_sep.horizontalAdvance(self.lbl_sep.text() or "│")
        
        # Margins (left 6 + right 12 = 18) + cover (28) + 3*spacing (3*5 = 15) + name + sep + load + buffer (2)
        total_w = scale(28) + w_name + w_sep + w_load + scale(35)
        return total_w

    def sizeHint(self) -> QSize:
        return QSize(self._calc_required_width(), scale(40))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def update_repo(self, name: str):
        if not name:
            self.lbl_name.setText(tr_ui("creator.no_repo_loaded", "Kein Repertoire"))
            self._set_default_cover()
        else:
            self.lbl_name.setText(name)
            cover_path = _cw_mod().get_repertoire_cover_path(name)
            if cover_path and os.path.exists(cover_path):
                try:
                    img = QImage(cover_path)
                    if not img.isNull():
                        pix = QPixmap.fromImage(img)
                        target_size = QSize(scale(28), scale(28))
                        rounded = get_rounded_pixmap(pix, target_size, scale(6))
                        self.lbl_cover.setText("")
                        self.lbl_cover.setPixmap(rounded)
                        self.lbl_cover.setStyleSheet("border: none; background: transparent;")
                    else:
                        self._set_default_cover()
                except Exception:
                    self._set_default_cover()
            else:
                self._set_default_cover()
                
        # Dynamically adjust minimum width to fit the content perfectly
        req_width = self._calc_required_width()
        self.setMinimumWidth(req_width)
        self.updateGeometry()

    def _set_default_cover(self):
        self.lbl_cover.setPixmap(QPixmap())
        self.lbl_cover.setText("♟")
        self.lbl_cover.setStyleSheet(f"""
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1, 
                stop:0 rgba(211, 84, 0, 0.25), 
                stop:1 rgba(211, 84, 0, 0.05));
            border-radius: {scale(6)}px;
            border: 1px solid rgba(211, 84, 0, 0.2);
            font-size: {scale(16)}px;
            color: {COLORS['burnt_orange']};
        """)


class ElidedStatusLabel(QLabel):
    """Single-line status label that elides long text with '...' without expanding the toolbar,
    and displays the complete message via tooltip."""
    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self._raw_text = text
        self.setWordWrap(False)
        self.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter)

    def setStyleSheet(self, style):
        # Always scope rules to QLabel so top-level tooltip popup doesn't inherit background-color / color
        if "QLabel" not in style and "{" not in style:
            styled = f"QLabel {{ {style} }}\n{get_tooltip_style()}"
        else:
            styled = f"{style}\n{get_tooltip_style()}"
        super().setStyleSheet(styled)

    def setText(self, text):
        self._raw_text = text or ""
        self.setToolTip(self._raw_text if self._raw_text else "")
        self.updateGeometry()
        self._apply_elided()

    def text(self):
        return self._raw_text if hasattr(self, "_raw_text") and self._raw_text is not None else super().text()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_elided()

    def sizeHint(self):
        if not self._raw_text:
            return QSize(0, 0)
        fm = self.fontMetrics()
        w = min(fm.horizontalAdvance(self._raw_text) + scale(24), scale(180))
        return QSize(w, scale(26))

    def minimumSizeHint(self):
        if not self._raw_text:
            return QSize(0, 0)
        return QSize(scale(60), scale(26))

    def _apply_elided(self):
        if not self._raw_text:
            super().setText("")
            return
        fm = self.fontMetrics()
        target_w = self.width() if self.width() > scale(30) else self.sizeHint().width()
        avail = max(10, target_w - scale(22))
        super().setText(fm.elidedText(self._raw_text, Qt.TextElideMode.ElideRight, avail))


class AutoShrinkPillButton(QPushButton):
    """A GlassPill button that dynamically adjusts its font size (up to 50% smaller)
    when horizontal space is constrained, preventing button text clipping."""
    def __init__(self, text="", parent=None, base_size=12, min_ratio=0.5):
        super().__init__(text, parent)
        self.setProperty("class", "GlassPill")
        self._base_size = scale(base_size)
        self._min_size = max(scale(6), int(self._base_size * min_ratio))
        self._current_size = self._base_size
        self._raw_text = text or ""
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(scale(28))
        self.setStyleSheet(f"""
            QPushButton {{
                padding: {scale(3)}px {scale(8)}px;
                font-weight: 600;
            }}
            {get_tooltip_style()}
        """)
        self._apply_style(self._base_size)

    def _measure_text_width(self, text: str, pixel_size: int) -> int:
        if not text:
            return 0
        f = QFont(self.font())
        f.setPixelSize(pixel_size)
        f.setWeight(QFont.Weight.DemiBold)
        fm = QFontMetrics(f)
        return max(fm.horizontalAdvance(text), fm.boundingRect(text).width())

    def setText(self, text):
        self._raw_text = text or ""
        super().setText(text)
        self.updateGeometry()
        self._recalculate_font()

    def text(self):
        return self._raw_text if hasattr(self, "_raw_text") and self._raw_text is not None else super().text()

    def _apply_style(self, sz):
        self._current_size = sz
        f = QFont(self.font())
        f.setPixelSize(sz)
        f.setWeight(QFont.Weight.DemiBold)
        self.setFont(f)

    def _chrome_width(self) -> int:
        icon_extra = (self.iconSize().width() + scale(8)) if not self.icon().isNull() else 0
        txt = self.text()
        if not txt:
            return scale(24) + icon_extra
        sup_w = super().sizeHint().width()
        cur_w = self._measure_text_width(txt, self._current_size)
        return max(scale(26) + icon_extra, sup_w - cur_w)

    def minimumSizeHint(self):
        return QSize(self._measure_text_width(self.text(), self._min_size) + self._chrome_width(), scale(28))

    def sizeHint(self):
        return QSize(self._measure_text_width(self.text(), self._base_size) + self._chrome_width(), max(scale(30), super().sizeHint().height()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._recalculate_font()

    def showEvent(self, event):
        super().showEvent(event)
        self._recalculate_font()

    def _recalculate_font(self):
        txt = self.text()
        if not txt:
            return
        if self.width() >= self.sizeHint().width():
            best_sz = self._base_size
        else:
            avail = max(10, self.width() - self._chrome_width())
            best_sz = self._min_size
            for sz in range(self._base_size, self._min_size - 1, -1):
                if self._measure_text_width(txt, sz) <= avail:
                    best_sz = sz
                    break
        if best_sz != self._current_size:
            self._apply_style(best_sz)



class BackParentsMenu(QMenu):
    """Transposition Back menu that detects re-clicks on the Back button to auto-select the incoming move."""

    def __init__(self, parent=None, anchor_button=None):
        super().__init__(parent)
        self._anchor_button = anchor_button
        self.reclicked_anchor = False

    def _try_handle_anchor_reclick(self, event) -> bool:
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        if self.rect().contains(event.position().toPoint()):
            return False
        anchor = self._anchor_button
        if anchor is None:
            return False
        try:
            if (isinstance(anchor, sip.simplewrapper) and sip.isdeleted(anchor)) or anchor.isHidden():
                return False
            local_pos = anchor.mapFromGlobal(event.globalPosition().toPoint())
            if not anchor.rect().contains(local_pos):
                return False
        except RuntimeError:
            return False
        self.reclicked_anchor = True
        self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay, True)
        self.close()
        event.accept()
        return True

    def mousePressEvent(self, event):
        if self._try_handle_anchor_reclick(event):
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self._try_handle_anchor_reclick(event):
            return
        super().mouseDoubleClickEvent(event)


class CommentTranslationThread(QThread):
    finished_signal = pyqtSignal(str, bool)

    def __init__(self, text: str, src_lang: str = "en", tgt_lang: str = "de", parent=None):
        super().__init__(parent)
        self.text = text
        self.src_lang = src_lang
        self.tgt_lang = tgt_lang

    def run(self):
        from opening_fenix.core.utils import translate_chess_comment
        from opening_fenix.core.logger import logger
        try:
            import inspect
            sig = inspect.signature(translate_chess_comment)
            if 'raise_on_error' in sig.parameters:
                res = translate_chess_comment(self.text, src_lang=self.src_lang, tgt_lang=self.tgt_lang, raise_on_error=True)
            else:
                res = translate_chess_comment(self.text, src_lang=self.src_lang, tgt_lang=self.tgt_lang)
            self.finished_signal.emit(res, True)
        except Exception as e:
            logger.warning(f"CommentTranslationThread error: {e}")
            self.finished_signal.emit(self.text, False)


class _ClickableAuditFrame(QFrame):
    """Clickable glass card/row frame that emits `clicked` when not intercepted by an interactive child."""
    clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            child = self.childAt(event.position().toPoint())
            w = child
            while w is not None and w is not self:
                if isinstance(w, (QPushButton, QComboBox, QCheckBox)):
                    super().mouseReleaseEvent(event)
                    return
                w = w.parentWidget()
            if self.rect().contains(event.position().toPoint()):
                self.clicked.emit()
        super().mouseReleaseEvent(event)
