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


from opening_fenix.creator.widgets import (
    SortableTreeWidgetItem, CandidateMoveItemDelegate, get_rounded_pixmap,
    ActiveRepoButton, ElidedStatusLabel, AutoShrinkPillButton,
    BackParentsMenu, CommentTranslationThread, _ClickableAuditFrame,
)


def _cw_mod():
    import opening_fenix.creator.creator_window as _cw
    return _cw


class ControlOverhaulTabMixin:
    def init_kontrolle_tab(self):
        layout = QVBoxLayout(self.tab_kontrolle)
        layout.setContentsMargins(0, scale(5), 0, 0)
        layout.setSpacing(scale(12))

        # Single Unified Outer Glass Card (matches HoleFinderMainCard)
        self.card_main = QFrame()
        self.card_main.setObjectName("OverhaulMainCard")
        self.card_main.setStyleSheet(f"""
            #OverhaulMainCard {{
                background-color: {COLORS['glass_bg']};
                border: 1px solid {COLORS['glass_border']};
                border-radius: {scale(15)}px;
            }}
        """)
        self.repolish(self.card_main)

        card_outer = QVBoxLayout(self.card_main)
        card_outer.setContentsMargins(scale(4), scale(4), scale(4), scale(4))
        card_outer.setSpacing(0)

        self.overhaul_scroll = QScrollArea()
        self.overhaul_scroll.setWidgetResizable(True)
        self.overhaul_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.overhaul_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.overhaul_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        card_outer.addWidget(self.overhaul_scroll, 1)

        overhaul_content = QWidget()
        overhaul_content.setStyleSheet("background: transparent;")
        main_layout = QVBoxLayout(overhaul_content)
        main_layout.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)
        main_layout.setContentsMargins(scale(8), scale(8), scale(8), scale(8))
        main_layout.setSpacing(scale(10))
        self.overhaul_scroll.setWidget(overhaul_content)

        # ── Inset Status, Progress & Scope Card ──
        self.overhaul_status_card = QFrame()
        self.overhaul_status_card.setObjectName("OverhaulStatusCard")
        self.overhaul_status_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.overhaul_status_card.setStyleSheet(f"""
            QFrame#OverhaulStatusCard {{
                background-color: rgba(255, 255, 255, 0.66);
                border: 1px solid rgba(62, 39, 35, 0.12);
                border-radius: {scale(12)}px;
            }}
        """)
        sc_layout = QVBoxLayout(self.overhaul_status_card)
        sc_layout.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)
        sc_layout.setContentsMargins(scale(14), scale(12), scale(14), scale(12))
        sc_layout.setSpacing(scale(9))

        # Top row: Status pill left | Count, left & percentage right
        top_row = QHBoxLayout()
        top_row.setSpacing(scale(8))

        self.lbl_overhaul_status = QLabel(tr_ui("creator.overhaul_status_no_session", "Keine aktive Session"))
        self.lbl_overhaul_status.setWordWrap(False)
        self.lbl_overhaul_status.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        top_row.addWidget(self.lbl_overhaul_status)

        top_row.addStretch(1)

        self.lbl_overhaul_count = QLabel(tr_ui("creator.overhaul_progress_count", "{checked} / {total} Stellungen", checked=0, total=0))
        self.lbl_overhaul_count.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['light_text']}; font-weight: 600; background: transparent;")
        top_row.addWidget(self.lbl_overhaul_count)

        self.lbl_overhaul_left = QLabel("")
        self.lbl_overhaul_left.setStyleSheet(f"font-size: {scale(11)}px; color: #78716c; font-weight: 600; background: transparent;")
        self.lbl_overhaul_left.setVisible(False)
        top_row.addWidget(self.lbl_overhaul_left)

        self.lbl_overhaul_pct = QLabel("0%")
        self.lbl_overhaul_pct.setStyleSheet(f"font-size: {scale(13)}px; color: {COLORS['brown_text']}; font-weight: 700; background: transparent;")
        top_row.addWidget(self.lbl_overhaul_pct)
        sc_layout.addLayout(top_row)

        # Slim modern progress bar
        self.pb_overhaul = QProgressBar()
        self.pb_overhaul.setValue(0)
        self.pb_overhaul.setTextVisible(False)
        self.pb_overhaul.setFixedHeight(scale(10))
        self.pb_overhaul.setStyleSheet(self._overhaul_progress_style(completed=False))
        sc_layout.addWidget(self.pb_overhaul)

        # Compact current-position status pill row (shown during active/paused sessions)
        pos_row = QHBoxLayout()
        pos_row.setContentsMargins(0, 0, 0, 0)
        pos_row.setSpacing(scale(6))
        self.lbl_overhaul_pos_status = QLabel("")
        self.lbl_overhaul_pos_status.setWordWrap(False)
        self.lbl_overhaul_pos_status.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.lbl_overhaul_pos_status.setVisible(False)
        pos_row.addWidget(self.lbl_overhaul_pos_status)
        pos_row.addStretch(1)
        sc_layout.addLayout(pos_row)

        # Subtle hairline divider
        div = QFrame()
        div.setFixedHeight(1)
        div.setStyleSheet("background-color: rgba(62, 39, 35, 0.08); border: none;")
        sc_layout.addWidget(div)

        # Scope Filter Grid (clean aligned 2-row form so combos never clip on narrow panes)
        settings_grid = QGridLayout()
        settings_grid.setContentsMargins(0, 0, 0, 0)
        settings_grid.setHorizontalSpacing(scale(10))
        settings_grid.setVerticalSpacing(scale(6))

        lbl_level = QLabel(tr_ui("creator.overhaul_label_level", "Prüf-Level:"))
        lbl_level.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 600; color: {COLORS['light_text']}; background: transparent;")
        settings_grid.addWidget(lbl_level, 0, 0)

        self.combo_overhaul_level = QComboBox()
        self.combo_overhaul_level.setFixedHeight(scale(30))
        self.combo_overhaul_level.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_overhaul_level.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_overhaul_level.setMinimumContentsLength(10)
        self.combo_overhaul_level.setStyleSheet(self._hole_combo_style(font_size=12, height=28))
        settings_grid.addWidget(self.combo_overhaul_level, 0, 1)

        lbl_variation = QLabel(tr_ui("creator.overhaul_label_variation", "Variante:"))
        lbl_variation.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 600; color: {COLORS['light_text']}; background: transparent;")
        settings_grid.addWidget(lbl_variation, 1, 0)

        self.combo_overhaul_variation = QComboBox()
        self.combo_overhaul_variation.addItem(tr_ui("creator.overhaul_variation_all", "Alle Varianten"), userData=None)
        self.combo_overhaul_variation.setFixedHeight(scale(30))
        self.combo_overhaul_variation.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_overhaul_variation.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_overhaul_variation.setMinimumContentsLength(10)
        self.combo_overhaul_variation.setStyleSheet(self._hole_combo_style(font_size=12, height=28))
        settings_grid.addWidget(self.combo_overhaul_variation, 1, 1)
        settings_grid.setColumnStretch(1, 1)

        sc_layout.addLayout(settings_grid)

        main_layout.addWidget(self.overhaul_status_card)

        # ── Contextual Helper & Centered Action Area (capped max-width for wide monitors) ──
        self.lbl_overhaul_idle_hint = QLabel(
            tr_ui("creator.overhaul_idle_hint", "Starte eine Session, um geprüfte Stellungen beim Durchgehen deines Repertoires automatisch zu markieren.")
        )
        self.lbl_overhaul_idle_hint.setWordWrap(True)
        self.lbl_overhaul_idle_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_overhaul_idle_hint.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['light_text']}; padding: {scale(2)}px {scale(8)}px; background: transparent;")
        main_layout.addWidget(self.lbl_overhaul_idle_hint)

        actions_outer = QHBoxLayout()
        actions_outer.setContentsMargins(0, 0, 0, 0)
        self.overhaul_actions_wrap = QWidget()
        self.overhaul_actions_wrap.setMaximumWidth(scale(520))
        self.overhaul_actions_wrap.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.overhaul_actions_wrap.setStyleSheet("background: transparent;")
        aw_layout = QVBoxLayout(self.overhaul_actions_wrap)
        aw_layout.setContentsMargins(0, 0, 0, 0)
        aw_layout.setSpacing(scale(8))

        # Primary CTA when Active: Next Unchecked Position
        self.btn_overhaul_next = QPushButton(tr_ui("creator.overhaul_btn_next", "Nächste unkontrollierte Stellung →"))
        self.btn_overhaul_next.setIcon(get_audit_icon("skip_next", 15))
        self.btn_overhaul_next.setIconSize(QSize(scale(15), scale(15)))
        self.btn_overhaul_next.setFixedHeight(scale(38))
        self.btn_overhaul_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_overhaul_next.setStyleSheet(self._hole_primary_btn_style(dirty=False, radius=19))
        self.btn_overhaul_next.clicked.connect(self.jump_to_next_unchecked)
        self.btn_overhaul_next.setEnabled(False)
        self.btn_overhaul_next.setVisible(False)
        aw_layout.addWidget(self.btn_overhaul_next)

        # Primary / Secondary Session Controls Row
        self.overhaul_controls_row = QHBoxLayout()
        self.overhaul_controls_row.setSpacing(scale(10))

        self.btn_overhaul_pause = QPushButton(tr_ui("creator.overhaul_btn_pause", "Pause"))
        self.btn_overhaul_pause.setIcon(get_audit_icon("pause", 14))
        self.btn_overhaul_pause.setIconSize(QSize(scale(14), scale(14)))
        self.btn_overhaul_pause.setFixedHeight(scale(32))
        self.btn_overhaul_pause.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_overhaul_pause.setStyleSheet(self._hole_ghost_btn_style(radius=16))
        self.btn_overhaul_pause.clicked.connect(self.toggle_overhaul_pause)
        self.btn_overhaul_pause.setVisible(False)
        self.overhaul_controls_row.addWidget(self.btn_overhaul_pause)

        self.btn_overhaul_start = QPushButton(tr_ui("creator.overhaul_btn_start", "Session Starten"))
        self.btn_overhaul_start.setIcon(get_audit_icon("play", 15))
        self.btn_overhaul_start.setIconSize(QSize(scale(15), scale(15)))
        self.btn_overhaul_start.setFixedHeight(scale(38))
        self.btn_overhaul_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_overhaul_start.setStyleSheet(self._hole_primary_btn_style(dirty=False, radius=19))
        self.btn_overhaul_start.clicked.connect(self.toggle_overhaul_session)
        self.overhaul_controls_row.addWidget(self.btn_overhaul_start, 1)

        self.btn_overhaul_reset = QPushButton(tr_ui("creator.overhaul_btn_reset", "Session beenden"))
        self.btn_overhaul_reset.setIcon(get_audit_icon("stop", 14))
        self.btn_overhaul_reset.setIconSize(QSize(scale(14), scale(14)))
        self.btn_overhaul_reset.setFixedHeight(scale(32))
        self.btn_overhaul_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_overhaul_reset.setStyleSheet(self._hole_stop_btn_style(radius=16))
        self.btn_overhaul_reset.clicked.connect(self.reset_overhaul_session)
        self.btn_overhaul_reset.setVisible(False)
        self.overhaul_controls_row.addWidget(self.btn_overhaul_reset)

        aw_layout.addLayout(self.overhaul_controls_row)
        actions_outer.addStretch(1)
        actions_outer.addWidget(self.overhaul_actions_wrap, 10)
        actions_outer.addStretch(1)
        main_layout.addLayout(actions_outer)

        # ── Progress by Variation Breakdown Card ──
        self.overhaul_breakdown_card = QFrame()
        self.overhaul_breakdown_card.setObjectName("OverhaulBreakdownCard")
        self.overhaul_breakdown_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.overhaul_breakdown_card.setStyleSheet(f"""
            QFrame#OverhaulBreakdownCard {{
                background-color: rgba(255, 255, 255, 0.56);
                border: 1px solid rgba(62, 39, 35, 0.10);
                border-radius: {scale(12)}px;
            }}
        """)
        bd_outer = QVBoxLayout(self.overhaul_breakdown_card)
        bd_outer.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)
        bd_outer.setContentsMargins(scale(12), scale(10), scale(12), scale(8))
        bd_outer.setSpacing(scale(6))

        bd_hdr = QHBoxLayout()
        bd_hdr.setSpacing(scale(8))
        self.lbl_overhaul_bd_title = QLabel(tr_ui("creator.overhaul_breakdown_title", "Fortschritt nach Variante"))
        self.lbl_overhaul_bd_title.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        bd_hdr.addWidget(self.lbl_overhaul_bd_title)
        bd_hdr.addStretch(1)
        self.lbl_overhaul_bd_hint = QLabel("")
        self.lbl_overhaul_bd_hint.setStyleSheet(f"font-size: {scale(11)}px; color: #78716c; background: transparent;")
        bd_hdr.addWidget(self.lbl_overhaul_bd_hint)
        bd_outer.addLayout(bd_hdr)

        self.overhaul_breakdown_list_widget = QWidget()
        self.overhaul_breakdown_list_widget.setStyleSheet("background: transparent;")
        self.overhaul_breakdown_list_layout = QVBoxLayout(self.overhaul_breakdown_list_widget)
        self.overhaul_breakdown_list_layout.setContentsMargins(0, 0, 0, 0)
        self.overhaul_breakdown_list_layout.setSpacing(scale(2))
        bd_outer.addWidget(self.overhaul_breakdown_list_widget)

        self.overhaul_breakdown_card.setVisible(False)
        main_layout.addWidget(self.overhaul_breakdown_card)
        main_layout.addStretch(1)

        layout.addWidget(self.card_main, 1)
        self._update_overhaul_ui_state()


    def toggle_overhaul_pause(self):
        self.overhaul_paused = not self.overhaul_paused
        self._update_overhaul_ui_state()
        self.update_ui_from_fen() # Refresh to show/hide checkmarks

    def _update_overhaul_ui_state(self):
        badge_idle = f"""
            background-color: rgba(62, 39, 35, 0.07);
            color: {COLORS['light_text']};
            border-radius: {scale(10)}px;
            padding: {scale(3)}px {scale(10)}px;
            font-size: {scale(11)}px;
            font-weight: 600;
        """
        badge_active = f"""
            background-color: rgba(22, 163, 74, 0.13);
            color: #166534;
            border-radius: {scale(10)}px;
            padding: {scale(3)}px {scale(10)}px;
            font-size: {scale(11)}px;
            font-weight: 700;
        """
        badge_paused = f"""
            background-color: #fef3c7;
            color: #92400e;
            border-radius: {scale(10)}px;
            padding: {scale(3)}px {scale(10)}px;
            font-size: {scale(11)}px;
            font-weight: 700;
        """

        if not self.overhaul_active:
            self.btn_overhaul_start.setText(tr_ui("creator.overhaul_btn_start", "Session Starten"))
            self.btn_overhaul_start.setIcon(get_audit_icon("play", 15))
            self.btn_overhaul_start.setFixedHeight(scale(38))
            self.btn_overhaul_start.setStyleSheet(self._hole_primary_btn_style(dirty=False, radius=19))
            self.btn_overhaul_start.setVisible(True)

            self.btn_overhaul_pause.setVisible(False)
            self.btn_overhaul_reset.setVisible(False)
            self.btn_overhaul_next.setEnabled(False)
            self.btn_overhaul_next.setVisible(False)

            self.lbl_overhaul_status.setText("● " + tr_ui("creator.overhaul_status_no_session", "Keine aktive Session"))
            self.lbl_overhaul_status.setStyleSheet(badge_idle)
            if hasattr(self, "lbl_overhaul_idle_hint"):
                self.lbl_overhaul_idle_hint.setVisible(True)
            self.combo_overhaul_level.setEnabled(True)
            self.combo_overhaul_variation.setEnabled(True)
            self.combo_overhaul_level.setToolTip("")
            self.combo_overhaul_variation.setToolTip("")
        else:
            if hasattr(self, "lbl_overhaul_idle_hint"):
                self.lbl_overhaul_idle_hint.setVisible(False)
            lock_tip = tr_ui("creator.overhaul_filters_locked_hint", "Filter sind während einer aktiven Session gesperrt.")
            self.combo_overhaul_level.setToolTip(lock_tip)
            self.combo_overhaul_variation.setToolTip(lock_tip)

            if self.overhaul_paused:
                self.btn_overhaul_start.setText(tr_ui("creator.overhaul_btn_resume", "Session Fortsetzen"))
                self.btn_overhaul_start.setIcon(get_audit_icon("play", 15, color="#166534"))
                self.btn_overhaul_start.setFixedHeight(scale(38))
                self.btn_overhaul_start.setStyleSheet(self._overhaul_emerald_btn_style(radius=19))
                self.btn_overhaul_start.setVisible(True)

                self.btn_overhaul_pause.setVisible(False)
                self.btn_overhaul_reset.setText(tr_ui("creator.overhaul_btn_reset", "Session beenden"))
                self.btn_overhaul_reset.setFixedHeight(scale(38))
                self.btn_overhaul_reset.setStyleSheet(self._hole_stop_btn_style(radius=19))
                self.btn_overhaul_reset.setVisible(True)

                self.btn_overhaul_next.setEnabled(False)
                self.btn_overhaul_next.setVisible(False)

                self.lbl_overhaul_status.setText("● " + tr_ui("creator.overhaul_status_paused", "Session Pausiert (Start: {time})", time=self.overhaul_start.strftime('%H:%M')))
                self.lbl_overhaul_status.setStyleSheet(badge_paused)
                self.overhaul_controls_row.setStretchFactor(self.btn_overhaul_start, 2)
                self.overhaul_controls_row.setStretchFactor(self.btn_overhaul_reset, 1)
            else:
                self.btn_overhaul_next.setEnabled(True)
                self.btn_overhaul_next.setVisible(True)

                self.btn_overhaul_pause.setVisible(True)
                self.btn_overhaul_pause.setText(tr_ui("creator.overhaul_btn_pause", "Pause"))
                self.btn_overhaul_pause.setFixedHeight(scale(32))
                self.btn_overhaul_pause.setStyleSheet(self._hole_ghost_btn_style(radius=16))

                self.btn_overhaul_start.setText(tr_ui("creator.overhaul_btn_stop", "Session beenden"))
                self.btn_overhaul_start.setIcon(get_audit_icon("stop", 14))
                self.btn_overhaul_start.setFixedHeight(scale(32))
                self.btn_overhaul_start.setStyleSheet(self._hole_stop_btn_style(radius=16))
                self.btn_overhaul_start.setVisible(True)

                self.btn_overhaul_reset.setVisible(False)
                self.overhaul_controls_row.setStretchFactor(self.btn_overhaul_pause, 1)
                self.overhaul_controls_row.setStretchFactor(self.btn_overhaul_start, 1)

                self.lbl_overhaul_status.setText("● " + tr_ui("creator.overhaul_status_active", "Session Aktiv (Seit: {time})", time=self.overhaul_start.strftime('%H:%M')))
                self.lbl_overhaul_status.setStyleSheet(badge_active)

            # FILTERS REMAIN LOCKED AS LONG AS SESSION IS ACTIVE (including paused)
            self.combo_overhaul_level.setEnabled(False)
            self.combo_overhaul_variation.setEnabled(False)

        self.repolish(self.btn_overhaul_start)
        self.update_overhaul_progress()

    def on_overhaul_filter_changed(self):
        """Called when Level or Variation filter dropdowns are changed."""
        lvl = self.combo_overhaul_level.currentData()
        var = self.combo_overhaul_variation.currentData() # This is now a tuple (v1, v2) or None
        
        # Persistence: Save to metadata
        # Levels are integers/None, Variations are tuples/None
        self.backend.set_meta("overhaul_selected_level", lvl if lvl is not None else 99)
        self.backend.set_meta("overhaul_selected_variation_v2", json.dumps(var) if var is not None else "All")
        
        # Trigger live update of progress bar
        self.update_overhaul_progress()

    def init_management_slots(self, preserve_current=False):
        curr_hole_lvl = self.combo_hole_level.currentData() if (preserve_current and hasattr(self, "combo_hole_level") and self.combo_hole_level) else None
        curr_overhaul_lvl = self.combo_overhaul_level.currentData() if (preserve_current and hasattr(self, "combo_overhaul_level") and self.combo_overhaul_level) else None

        self.combo_overhaul_level.blockSignals(True)
        self.combo_overhaul_level.clear()
        self.combo_overhaul_level.addItem(tr_ui("creator.overhaul_level_all", "Alle Level (1–99)"), userData=99)
        levels = self.backend.get_repertoire_levels() if self.backend else []
        if not levels:
            self.combo_overhaul_level.addItem("Standard (Level 1)", userData=1)
        else:
            for lvl in levels:
                self.combo_overhaul_level.addItem(f"Level {lvl['order']} ({lvl['name']})", userData=lvl['order'])
        self.combo_overhaul_level.blockSignals(False)
        self.update_hole_level_combo()
        if hasattr(self, "_refresh_hole_hub_level_availability"):
            self._refresh_hole_hub_level_availability()
        
        # Overhaul V3: Hierarchical Variation Filter (Parent -> Child)
        self.combo_overhaul_variation.blockSignals(True)
        self.combo_overhaul_variation.clear()
        self.combo_overhaul_variation.addItem(tr_ui("creator.overhaul_variation_all", "Alle Varianten"), userData=None)
        
        # Build tree structure using localized variation names (prevents raw JSON like '{"en": "Owen Defence"}')
        lang = self.get_notation_lang() if hasattr(self, "get_notation_lang") else None
        structure = self.backend.get_variation_structure(lang=lang) if self.backend else {}
        for v1, v2_list in structure.items():
            # Add Parent
            self.combo_overhaul_variation.addItem(v1, userData=(v1, None))
            # Add Children indented
            for v2 in v2_list:
                self.combo_overhaul_variation.addItem(f"  └ {v2}", userData=(v1, v2))
        
        self.combo_overhaul_variation.blockSignals(False)
        
        # Persistence Restore: Load from metadata
        # If an overhaul session is active, restore the level locked to this session
        session_lvl = self.backend.get_overhaul_session_level() if (self.overhaul_active and self.backend) else None
        saved_lvl = session_lvl if session_lvl is not None else (self.backend.get_meta("overhaul_selected_level", "99") if self.backend else "99")
        saved_var_json = self.backend.get_meta("overhaul_selected_variation_v2", "All") if self.backend else "All"
        
        # Restore Level index (prefer currently active selection only if preserve_current is True and valid, otherwise saved_lvl)
        restore_lvl = curr_overhaul_lvl if (curr_overhaul_lvl is not None and preserve_current) else saved_lvl
        
        # Disconnect signals before setting index to avoid unintentional metadata writes
        try: self.combo_overhaul_level.currentIndexChanged.disconnect(self.on_overhaul_filter_changed)
        except: pass
        try: self.combo_overhaul_variation.currentIndexChanged.disconnect(self.on_overhaul_filter_changed)
        except: pass

        self.combo_overhaul_level.blockSignals(True)
        matched_level = False
        for i in range(self.combo_overhaul_level.count()):
            if str(self.combo_overhaul_level.itemData(i)) == str(restore_lvl):
                self.combo_overhaul_level.setCurrentIndex(i)
                matched_level = True
                break
        if not matched_level:
            self.combo_overhaul_level.setCurrentIndex(0)
        self.combo_overhaul_level.blockSignals(False)
        
        # Restore Variation index (json.loads decodes arrays as list, while combo itemData stores tuple)
        self.combo_overhaul_variation.blockSignals(True)
        try:
            raw_target = json.loads(saved_var_json) if saved_var_json not in (None, "", "All") else None
            if isinstance(raw_target, list):
                target_data = tuple(raw_target)
            elif isinstance(raw_target, str):
                target_data = (raw_target, None)
            else:
                target_data = raw_target

            def _normalize_var_part(val):
                if not isinstance(val, str):
                    return val
                s = val.strip()
                if s.startswith("{") and s.endswith("}"):
                    try:
                        from opening_fenix.core.utils import parse_variation_name
                        return parse_variation_name(s, lang=lang)
                    except Exception:
                        try:
                            d = json.loads(s)
                            if isinstance(d, dict) and d:
                                return d.get(lang) or d.get("en") or next(iter(d.values()))
                        except Exception:
                            pass
                return val

            norm_target = (
                tuple(_normalize_var_part(p) for p in target_data)
                if isinstance(target_data, tuple)
                else target_data
            )

            matched_var = False
            for i in range(self.combo_overhaul_variation.count()):
                item_d = self.combo_overhaul_variation.itemData(i)
                if item_d == target_data or item_d == norm_target:
                    self.combo_overhaul_variation.setCurrentIndex(i)
                    matched_var = True
                    break
            if not matched_var:
                self.combo_overhaul_variation.setCurrentIndex(0)
        except Exception:
            self.combo_overhaul_variation.setCurrentIndex(0)
        self.combo_overhaul_variation.blockSignals(False)
        
        self.combo_overhaul_level.currentIndexChanged.connect(self.on_overhaul_filter_changed)
        self.combo_overhaul_variation.currentIndexChanged.connect(self.on_overhaul_filter_changed)

        # Always sync UI state (reflects active, paused, or no session)
        self._update_overhaul_ui_state()


    def toggle_overhaul_session(self):
        if not self.overhaul_active:
            # START NEW SESSION
            lvl = self.combo_overhaul_level.currentData()
            if lvl is None:
                QMessageBox.warning(self, tr_ui("creator.dlg_error", "Fehler"), "Bitte wähle zuerst ein Level aus.")
                return

            self.overhaul_active = True
            self.overhaul_paused = False
            self.overhaul_start = datetime.datetime.now()
            
            # Save to metadata for persistence
            self.backend.save_overhaul_session_start(self.overhaul_start)
            self.backend.save_overhaul_session_level(lvl)
            self.backend.set_meta("overhaul_selected_level", lvl)
            cur_var = self.combo_overhaul_variation.currentData()
            self.backend.set_meta("overhaul_selected_variation_v2", json.dumps(list(cur_var)) if cur_var is not None else "All")
            
            # Mark current if valid
            f = self.board_widget.board.fen()
            self.backend.mark_position_reviewed(f)
        else:
            if self.overhaul_paused:
                # RESUME
                self.overhaul_paused = False
            else:
                # STOP/CLOSE SESSION
                if QMessageBox.question(self, tr_ui("creator.dlg_end_session_title", "Session beenden"), tr_ui("creator.overhaul_dlg_end_confirm", "Möchtest du diese Session wirklich beenden?")) == QMessageBox.StandardButton.No:
                    return
                self.overhaul_active = False
                self.overhaul_paused = False
                self.overhaul_start = None
                self.backend.save_overhaul_session_start(None)
                self.backend.save_overhaul_session_level(None)
        
        self._update_overhaul_ui_state()
        self.update_ui_from_fen()

    def reset_overhaul_session(self):
        if not self.overhaul_active:
            # If no session active, just reset progress bar to general total view
            self.overhaul_start = None
            self.backend.save_overhaul_session_start(None)
            self.backend.save_overhaul_session_level(None)
            self.update_overhaul_progress()
            self._update_overhaul_ui_state()
            return

        if QMessageBox.question(self, tr_ui("creator.dlg_end_session_title", "Session beenden"), tr_ui("creator.overhaul_dlg_reset_confirm", "Möchtest du die aktuelle Session wirklich beenden?\nDies ermöglicht es dir, die Filter neu zu setzen.")) == QMessageBox.StandardButton.Yes:
            self.overhaul_active = False
            self.overhaul_paused = False
            self.overhaul_start = None
            self.backend.save_overhaul_session_start(None)
            self.backend.save_overhaul_session_level(None)
            self._update_overhaul_ui_state()
            self.update_ui_from_fen()

    def update_overhaul_progress(self):
        lvl = self.combo_overhaul_level.currentData()
        var = self.combo_overhaul_variation.currentData()
        if not self.overhaul_start:
            res = self.backend.get_overhaul_stats(lvl, var) if self.backend else (0, 0)
            total = res[1] if (isinstance(res, (tuple, list)) and len(res) == 2) else 0
            checked = 0
        else:
            res = self.backend.get_overhaul_stats(lvl, var, self.overhaul_start) if self.backend else (0, 0)
            if isinstance(res, (tuple, list)) and len(res) == 2:
                checked, total = res
            else:
                checked, total = 0, 0

        self.pb_overhaul.setMaximum(max(1, total) if total > 0 else 1)
        self.pb_overhaul.setValue(min(checked, total) if total > 0 else 0)
        pct = int(round((checked / total) * 100)) if total > 0 else 0
        left = max(0, total - checked)
        completed = (total > 0 and checked >= total)
        if hasattr(self, "_overhaul_progress_style"):
            self.pb_overhaul.setStyleSheet(self._overhaul_progress_style(completed=completed))
        if hasattr(self, "lbl_overhaul_count") and self.lbl_overhaul_count:
            self.lbl_overhaul_count.setText(tr_ui("creator.overhaul_progress_count", "{checked} / {total} Stellungen", checked=checked, total=total))
        if hasattr(self, "lbl_overhaul_left") and self.lbl_overhaul_left:
            if total > 0 and left > 0 and self.overhaul_active:
                self.lbl_overhaul_left.setText("· " + tr_ui("creator.overhaul_progress_left", "{left} offen", left=left))
                self.lbl_overhaul_left.setVisible(True)
            else:
                self.lbl_overhaul_left.setVisible(False)
        if hasattr(self, "lbl_overhaul_pct") and self.lbl_overhaul_pct:
            pct_col = "#166534" if completed else COLORS['brown_text']
            self.lbl_overhaul_pct.setStyleSheet(f"font-size: {scale(13)}px; color: {pct_col}; font-weight: 700; background: transparent;")
            self.lbl_overhaul_pct.setText(f"{pct}%")

        self._update_overhaul_current_pos_badge()
        self._update_overhaul_breakdown()

    def _update_overhaul_current_pos_badge(self):
        lbl = getattr(self, "lbl_overhaul_pos_status", None)
        if lbl is None:
            return
        if not self.overhaul_active or not self.overhaul_start or not self.backend or not hasattr(self, "board_widget"):
            lbl.setVisible(False)
            return
        fen = self.board_widget.board.fen()
        reviewed = self.backend.is_position_reviewed_in_session(fen, self.overhaul_start)
        if reviewed is None:
            lbl.setVisible(False)
            return
        if reviewed:
            lbl.setText(tr_ui("creator.overhaul_pos_reviewed", "✓ Stellung geprüft"))
            lbl.setStyleSheet(f"""
                background-color: rgba(22, 163, 74, 0.11);
                color: #166534;
                border-radius: {scale(10)}px;
                padding: {scale(3)}px {scale(8)}px;
                font-size: {scale(11)}px;
                font-weight: 600;
            """)
        else:
            lbl.setText(tr_ui("creator.overhaul_pos_unchecked", "○ Stellung ungeprüft"))
            lbl.setStyleSheet(f"""
                background-color: rgba(62, 39, 35, 0.06);
                color: {COLORS['light_text']};
                border-radius: {scale(10)}px;
                padding: {scale(3)}px {scale(8)}px;
                font-size: {scale(11)}px;
                font-weight: 600;
            """)
        lbl.setVisible(True)

    def _update_overhaul_breakdown(self):
        card = getattr(self, "overhaul_breakdown_card", None)
        list_l = getattr(self, "overhaul_breakdown_list_layout", None)
        if card is None or list_l is None or not self.backend:
            return

        lvl = self.combo_overhaul_level.currentData()
        var = self.combo_overhaul_variation.currentData()
        lang = self.get_notation_lang() if hasattr(self, "get_notation_lang") else None
        items = self.backend.get_overhaul_variation_breakdown(
            level=lvl,
            variation_filter=var,
            session_start=self.overhaul_start if self.overhaul_active else None,
            lang=lang,
        )

        # Clear existing rows immediately (hide + detach before deleteLater to prevent ghost overlap)
        while list_l.count():
            child = list_l.takeAt(0)
            w = child.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        if not items:
            card.setVisible(False)
            return

        is_sub = bool(isinstance(var, (tuple, list)) and len(var) >= 1 and var[0])
        if hasattr(self, "lbl_overhaul_bd_title"):
            self.lbl_overhaul_bd_title.setText(
                tr_ui("creator.overhaul_breakdown_sub_title", "Fortschritt nach Untervariante")
                if is_sub
                else tr_ui("creator.overhaul_breakdown_title", "Fortschritt nach Variante")
            )
        if hasattr(self, "lbl_overhaul_bd_hint"):
            if self.overhaul_active and not self.overhaul_paused:
                self.lbl_overhaul_bd_hint.setText(tr_ui("creator.overhaul_breakdown_hint_jump", "Klick springt zur nächsten ungeprüften Stellung"))
                self.lbl_overhaul_bd_hint.setVisible(True)
            elif not self.overhaul_active:
                self.lbl_overhaul_bd_hint.setText(tr_ui("creator.overhaul_breakdown_hint_filter", "Klick wählt Variante als Filter"))
                self.lbl_overhaul_bd_hint.setVisible(True)
            else:
                self.lbl_overhaul_bd_hint.setVisible(False)

        row_qss = f"""
            QFrame#OverhaulBdRow {{
                background: transparent;
                border: none;
                border-radius: {scale(7)}px;
            }}
            QFrame#OverhaulBdRow:hover {{
                background-color: rgba(211, 84, 0, 0.06);
            }}
        """

        for entry in items:
            row_f = _ClickableAuditFrame()
            row_f.setObjectName("OverhaulBdRow")
            row_f.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            row_f.setStyleSheet(row_qss)
            row_f.clicked.connect(lambda f=entry["filter"]: self._on_overhaul_breakdown_row_clicked(f))

            rl = QHBoxLayout(row_f)
            rl.setContentsMargins(scale(6), scale(4), scale(6), scale(4))
            rl.setSpacing(scale(8))

            checked = entry["checked"]
            total = entry["total"]
            done = (total > 0 and checked >= total and self.overhaul_active)

            lbl_name = QLabel(entry["name"])
            lbl_name.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 600; color: {'#166534' if done else COLORS['brown_text']}; background: transparent;")
            rl.addWidget(lbl_name, 1)

            mini_pb = QProgressBar()
            mini_pb.setMaximum(max(1, total))
            mini_pb.setValue(min(checked, total))
            mini_pb.setTextVisible(False)
            mini_pb.setFixedSize(scale(68), scale(6))
            chunk_c = "#16a34a" if done else COLORS['burnt_orange']
            mini_pb.setStyleSheet(f"""
                QProgressBar {{ border: none; border-radius: {scale(3)}px; background-color: rgba(62, 39, 35, 0.09); }}
                QProgressBar::chunk {{ background-color: {chunk_c}; border-radius: {scale(3)}px; }}
            """)
            rl.addWidget(mini_pb)

            cnt_txt = f"✓ {checked} / {total}" if done else f"{checked} / {total}"
            lbl_cnt = QLabel(cnt_txt)
            lbl_cnt.setMinimumWidth(scale(56))
            lbl_cnt.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            lbl_cnt.setStyleSheet(f"font-size: {scale(11)}px; font-weight: 600; color: {'#166534' if done else COLORS['light_text']}; background: transparent;")
            rl.addWidget(lbl_cnt)

            list_l.addWidget(row_f)

        card.setVisible(True)

    def _on_overhaul_breakdown_row_clicked(self, var_filter):
        if self.overhaul_active and not self.overhaul_paused and self.overhaul_start:
            lvl = self.combo_overhaul_level.currentData()
            next_fen = self.backend.find_nearest_unreviewed(self.board_widget.board.fen(), lvl, var_filter, self.overhaul_start)
            if next_fen:
                self.set_board_to_fen(next_fen)
        elif not self.overhaul_active:
            for i in range(self.combo_overhaul_variation.count()):
                if self.combo_overhaul_variation.itemData(i) == var_filter:
                    self.combo_overhaul_variation.setCurrentIndex(i)
                    break

    def jump_to_next_unchecked(self):
        if not self.overhaul_active or not self.overhaul_start or self.overhaul_paused: return
        
        lvl = self.combo_overhaul_level.currentData()
        variation_filter = self.combo_overhaul_variation.currentData()
        
        # Backend-optimized strict filtering
        next_fen = self.backend.find_nearest_unreviewed(self.board_widget.board.fen(), lvl, variation_filter, self.overhaul_start)
        
        if next_fen:
            self.set_board_to_fen(next_fen)
        else:
            if variation_filter:
                var_label = " → ".join([v for v in variation_filter if v]) if isinstance(variation_filter, (tuple, list)) else str(variation_filter)
                msg = tr_ui("creator.overhaul_dlg_var_checked", "Glückwunsch! Alle Stellungen der Variante '{variation}' wurden geprüft.", variation=var_label)
            else:
                msg = tr_ui("creator.overhaul_dlg_all_checked", "Glückwunsch! Alle Stellungen wurden in der aktuellen Session geprüft.")
            
            QMessageBox.information(self, tr_ui("creator.dlg_done", "Fertig!"), msg)
            if not variation_filter:
                self.toggle_overhaul_session()

