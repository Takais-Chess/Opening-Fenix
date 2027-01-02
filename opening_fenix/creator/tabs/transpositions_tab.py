import os
import json
import chess
import chess.engine
import chess.pgn
import re
import collections

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QMessageBox, QFrame,
    QComboBox, QHeaderView, QMenu, QTableWidget, QTableWidgetItem, QApplication, QStackedWidget, QAbstractItemView, QSizePolicy
)
from PyQt6.QtCore import Qt, QTimer, QPoint, QSize, QThread
from PyQt6.QtGui import QColor, QFont

from sqlalchemy import func
from opening_fenix.core.models import Position, Move, RepertoireMove, LichessData
from opening_fenix.core.utils import get_repertoire_db_path, format_move_notation, resolve_engine_hash, AUX_PATH_QUALITY_MAX_HASH_MB
from opening_fenix.core.threads import HoleFinderThread, FenIndexBuilderThread, BfsTranspositionThread, PathQualityEvalThread


# Import centralized styles
from opening_fenix.gui.styles import COLORS, get_tooltip_style, get_settings_gear_icon, get_audit_icon, is_dark_mode
from opening_fenix.gui.scaling import scale
from opening_fenix.core.translation import tr_ui


from opening_fenix.creator.widgets import (
    ElidedStatusLabel, AutoShrinkPillButton,
    _ClickableAuditFrame, CandidateMoveItemDelegate,
)


def _cw_mod():
    import opening_fenix.creator.creator_window as _cw
    return _cw


class TranspositionsTabMixin:
    def init_transpositions_tab(self):
        outer = QVBoxLayout(self.tab_transpositions)
        outer.setContentsMargins(0, scale(4), 0, 0)
        outer.setSpacing(scale(6))

        # ── Single Unified Card Container ──────────────────────────────
        self.card_transpos_main = QFrame()
        self.card_transpos_main.setObjectName("TranspositionMainCard")
        self.card_transpos_main.setMinimumWidth(0)
        self.card_transpos_main.setStyleSheet(f"""
            #TranspositionMainCard {{
                background-color: {COLORS['glass_bg']};
                border: 1px solid {COLORS['glass_border']};
                border-radius: {scale(15)}px;
            }}
        """)
        self.repolish(self.card_transpos_main)
        inner = QVBoxLayout(self.card_transpos_main)
        inner.setContentsMargins(scale(10), scale(8), scale(10), scale(8))
        inner.setSpacing(scale(8))

        # ── Single-Line Header Toolbar ──────────────────────────────────
        h_toolbar = QHBoxLayout()
        h_toolbar.setSpacing(scale(6))

        # Left: Local action (Deep Search) | Hairline divider | Repertoire actions (Scan + Saved)
        self.btn_deep_transpos = AutoShrinkPillButton(tr_ui("creator.transpos_btn_deep_clean", "Tiefensuche"))
        self.btn_deep_transpos.setIcon(get_audit_icon("search", 13, "#5d4037"))
        self.btn_deep_transpos.setIconSize(QSize(scale(13), scale(13)))
        self.btn_deep_transpos.setMinimumHeight(scale(28))
        self.btn_deep_transpos.setStyleSheet(re.sub(r"font-size:\s*\d+px;", "", self._hole_ghost_btn_style(radius=14)) + f"\nQPushButton {{ padding: 0 {scale(10)}px; }}")
        self.btn_deep_transpos.setToolTip(tr_ui("creator.transpositions_btn_start_tooltip", "Sucht nach 3-, 4- und mehrzügigen Zugfolgen, die aus dieser Stellung zurück ins Repertoire führen."))
        self.btn_deep_transpos.setEnabled(False)
        self.btn_deep_transpos.clicked.connect(self.on_deep_transpos_button_clicked)
        h_toolbar.addWidget(self.btn_deep_transpos)

        sep_scope = QFrame()
        sep_scope.setFixedSize(1, scale(18))
        sep_scope.setStyleSheet("background-color: rgba(62, 39, 35, 0.16); border: none;")
        h_toolbar.addWidget(sep_scope)

        self.btn_global_transpos_scan = AutoShrinkPillButton(tr_ui("creator.transpos_btn_scan_clean", "2-Zug-Scan"))
        self.btn_global_transpos_scan.setIcon(get_audit_icon("globe", 13, "#5d4037"))
        self.btn_global_transpos_scan.setIconSize(QSize(scale(13), scale(13)))
        self.btn_global_transpos_scan.setMinimumHeight(scale(28))
        self.btn_global_transpos_scan.setStyleSheet(re.sub(r"font-size:\s*\d+px;", "", self._hole_ghost_btn_style(radius=14)) + f"\nQPushButton {{ padding: 0 {scale(10)}px; }}")
        self.btn_global_transpos_scan.setToolTip(tr_ui("creator.transpos_btn_scan_tooltip", "Scannt das gesamte Repertoire nach möglichen Überleitungen und Zugumstellungen."))
        self.btn_global_transpos_scan.clicked.connect(self.run_global_transpos_scan)
        h_toolbar.addWidget(self.btn_global_transpos_scan)

        self.btn_show_unadded = QPushButton(tr_ui("creator.transpos_btn_saved_short", "Gespeichert"))
        self.btn_show_unadded.setIcon(get_audit_icon("history", 13, "#5d4037"))
        self.btn_show_unadded.setIconSize(QSize(scale(13), scale(13)))
        self.btn_show_unadded.setCheckable(True)
        self.btn_show_unadded.setMinimumHeight(scale(28))
        self.btn_show_unadded.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_show_unadded.setProperty("class", "GlassPill")
        self.btn_show_unadded.setToolTip(tr_ui("creator.transpos_tooltip_show_unadded", "Nicht übernommene Züge anzeigen\n\nZeigt gespeicherte, bisher nicht übernommene Überleitungen sofort an, ohne das Repertoire erneut scannen zu müssen."))
        self.btn_show_unadded.setChecked(False)
        self._update_show_unadded_btn_style(False)
        self.btn_show_unadded.toggled.connect(self._on_show_unadded_toggled)
        h_toolbar.addWidget(self.btn_show_unadded)

        # Backwards compatibility alias for tests and legacy callers
        self.btn_recheck_unadded = self.btn_show_unadded

        # Middle: Live Status Pill (hidden when empty)
        self.lbl_transpos_status = ElidedStatusLabel("")
        self.lbl_transpos_status.setStyleSheet(f"color: {COLORS['light_text']}; font-size: {scale(12)}px; background: transparent; border: none;")
        self.lbl_transpos_status.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.lbl_transpos_status.setMaximumWidth(scale(380))
        self.lbl_transpos_status.setVisible(False)
        h_toolbar.addWidget(self.lbl_transpos_status)
        h_toolbar.addStretch(1)
        self.lbl_global_transpos_status = self.lbl_transpos_status

        # Right: Compact ? Help button + Engine Depth Popover Gear
        from opening_fenix.gui.widgets.title_bar import _create_subtle_help_icon
        self.btn_transpos_info = QPushButton()
        self.btn_transpos_info.setFixedSize(scale(28), scale(28))
        self.btn_transpos_info.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_transpos_info.setIcon(_create_subtle_help_icon(COLORS["brown_text"], 16))
        self.btn_transpos_info.setIconSize(QSize(scale(16), scale(16)))
        self.btn_transpos_info.setToolTip(tr_ui("creator.transpositions_info_btn_tooltip", "Hilfe zu Überleitungen & Funktionen anzeigen"))
        self.btn_transpos_info.setStyleSheet(self._hole_ghost_btn_style(radius=14) + "\nQPushButton { padding: 0px; }")
        self.btn_transpos_info.clicked.connect(self.show_transpositions_info_dialog)
        h_toolbar.addWidget(self.btn_transpos_info)

        self.btn_transpos_settings = QPushButton()
        self.btn_transpos_settings.setIcon(get_settings_gear_icon(14))
        self.btn_transpos_settings.setIconSize(QSize(scale(14), scale(14)))
        self.btn_transpos_settings.setFixedSize(scale(28), scale(28))
        self.btn_transpos_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_transpos_settings.setToolTip(tr_ui("creator.transpos_settings_tooltip", "Engine-Tiefe & Hilfe zu Überleitungen"))
        self.btn_transpos_settings.setStyleSheet(self._hole_ghost_btn_style(radius=14) + "\nQPushButton { padding: 0px; }")
        self.btn_transpos_settings.clicked.connect(lambda: self._open_transpos_settings_popover(self.btn_transpos_settings))
        h_toolbar.addWidget(self.btn_transpos_settings)

        self._build_transpos_settings_popover()

        inner.addLayout(h_toolbar)

        # ── Stacked Content: Table (Page 0) | Actionable Empty State (Page 1) ──
        self.transpos_view_stack = QStackedWidget()
        self.transpos_view_stack.setAutoFillBackground(False)

        # ── Unified 5-Column Table ──────────────────────────────────────
        self.table_transpositions = QTableWidget(0, 5)
        self.table_transpositions.setObjectName("TranspositionsTable")
        self.table_transpositions.setItemDelegate(CandidateMoveItemDelegate(self.table_transpositions))
        self.table_transpositions.setWordWrap(True)
        self.table_transpositions.setHorizontalHeaderLabels([
            tr_ui("creator.transpositions_header_move", "Zug / Zugfolge"),
            tr_ui("creator.tree_col_prio", "Prio"),
            tr_ui("creator.transpositions_header_pos_prio", "Pos-Prio"),
            tr_ui("creator.hole_header_quality", "Qualität"),
            tr_ui("creator.transpositions_header_add_level", "Zu Level")
        ])
        self.table_transpositions.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table_transpositions.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table_transpositions.verticalHeader().setVisible(False)
        self.table_transpositions.verticalHeader().setDefaultSectionSize(scale(38))
        self.table_transpositions.verticalHeader().setMinimumSectionSize(scale(36))
        self.table_transpositions.setAlternatingRowColors(False)
        self.table_transpositions.itemDoubleClicked.connect(self.on_transposition_double_clicked)
        self.table_transpositions.itemClicked.connect(self.on_transposition_clicked)
        self.table_transpositions.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table_transpositions.customContextMenuRequested.connect(self.on_transposition_context_menu)
        self.table_transpositions.setStyleSheet(f"""
            QTableWidget#TranspositionsTable {{
                background-color: transparent;
                border: none;
                outline: none;
                selection-background-color: transparent;
                selection-color: {COLORS['selection_soft_text']};
            }}
            QTableWidget#TranspositionsTable::item {{
                border-bottom: 1px solid rgba(0, 0, 0, 0.05);
                padding: {scale(4)}px;
                border-radius: 0px;
            }}
            QTableWidget#TranspositionsTable::item:hover:!selected {{
                background-color: rgba(211, 84, 0, 0.08);
            }}
            QTableWidget#TranspositionsTable::item:selected,
            QTableWidget#TranspositionsTable::item:selected:!active,
            QTableWidget#TranspositionsTable::item:selected:hover {{
                background-color: transparent;
                color: {COLORS['selection_soft_text']};
                border-bottom: 1px solid transparent;
                border-radius: 0px;
            }}
            {get_tooltip_style()}
        """)

        hdr = self.table_transpositions.horizontalHeader()
        hdr.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        if self.table_transpositions.horizontalHeaderItem(0):
            self.table_transpositions.horizontalHeaderItem(0).setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.table_transpositions.setShowGrid(False)
        self.table_transpositions.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table_transpositions.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table_transpositions.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table_transpositions.setColumnHidden(3, True) # Quality hidden until depth >= 2
        self.transpos_view_stack.addWidget(self.table_transpositions)

        # Page 1: Actionable Empty State with Two Explanatory Choice Cards
        self.transpos_empty_state = QWidget()
        self.transpos_empty_state.setAutoFillBackground(False)
        es_layout = QVBoxLayout(self.transpos_empty_state)
        es_layout.setContentsMargins(scale(16), scale(14), scale(16), scale(14))
        es_layout.setSpacing(scale(10))
        es_layout.addStretch(1)

        lbl_es_icon = QLabel()
        lbl_es_icon.setFixedSize(scale(30), scale(30))
        lbl_es_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_es_icon.setPixmap(get_audit_icon("shuffle", 24, "#8d6e63").pixmap(scale(24), scale(24)))
        lbl_es_icon.setStyleSheet("background: transparent; border: none;")
        es_layout.addWidget(lbl_es_icon, 0, Qt.AlignmentFlag.AlignHCenter)

        lbl_es_title = QLabel(tr_ui("creator.transpositions_no_moves", "Keine direkten Überleitungen aus dieser Stellung"))
        lbl_es_title.setWordWrap(True)
        lbl_es_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_es_title.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        es_layout.addWidget(lbl_es_title)

        # Centered 2-card choice row explaining Deep Search vs. Scan Repertoire for 2-Move Transpositions
        cards_outer = QHBoxLayout()
        cards_outer.setContentsMargins(0, scale(4), 0, 0)
        cards_wrap = QWidget()
        cards_wrap.setMaximumWidth(scale(620))
        cards_wrap.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        cards_wrap.setAutoFillBackground(False)
        cards_row = QHBoxLayout(cards_wrap)
        cards_row.setContentsMargins(0, 0, 0, 0)
        cards_row.setSpacing(scale(10))

        choice_card_qss = f"""
            QFrame#TransposChoiceCard {{
                background-color: rgba(255, 255, 255, 0.62);
                border: 1px solid rgba(62, 39, 35, 0.12);
                border-radius: {scale(12)}px;
            }}
            QFrame#TransposChoiceCard:hover {{
                background-color: rgba(255, 255, 255, 0.82);
                border-color: rgba(211, 84, 0, 0.34);
            }}
        """

        # Card 1: Deep Search (This Position)
        card_deep = _ClickableAuditFrame()
        card_deep.setObjectName("TransposChoiceCard")
        card_deep.setStyleSheet(choice_card_qss)
        card_deep.clicked.connect(self.on_deep_transpos_button_clicked)
        cd_l = QVBoxLayout(card_deep)
        cd_l.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)
        cd_l.setContentsMargins(scale(12), scale(10), scale(12), scale(10))
        cd_l.setSpacing(scale(6))

        cd_hdr = QHBoxLayout()
        cd_hdr.setSpacing(scale(6))
        cd_ico = QLabel()
        cd_ico.setPixmap(get_audit_icon("search", 15, "#5d4037").pixmap(scale(15), scale(15)))
        cd_ico.setStyleSheet("background: transparent;")
        cd_hdr.addWidget(cd_ico, 0, Qt.AlignmentFlag.AlignTop)
        cd_title = QLabel(tr_ui("creator.transpos_card_deep_title", "Tiefensuche (Aktuelle Stellung)"))
        cd_title.setWordWrap(True)
        cd_title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        cd_title.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        cd_hdr.addWidget(cd_title, 1)
        cd_l.addLayout(cd_hdr)

        cd_sub = QLabel(tr_ui("creator.transpos_card_deep_sub", "Findet 2-, 3- und mehrzügige Wege ab diesem Brett zurück ins Repertoire."))
        cd_sub.setWordWrap(True)
        cd_sub.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        cd_sub.setStyleSheet(f"font-size: {scale(11)}px; color: {COLORS['light_text']}; background: transparent;")
        cd_l.addWidget(cd_sub)
        cd_l.addStretch(1)

        cd_foot = QHBoxLayout()
        cd_foot.addStretch(1)
        self.btn_empty_deep_transpos = QPushButton(tr_ui("creator.transpos_card_deep_cta", "Suchen →"))
        self.btn_empty_deep_transpos.setFixedHeight(scale(28))
        self.btn_empty_deep_transpos.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_empty_deep_transpos.setStyleSheet(self._hole_ghost_btn_style(radius=12) + f"\nQPushButton {{ padding: 0 {scale(12)}px; font-size: {scale(11)}px; }}")
        self.btn_empty_deep_transpos.setEnabled(False)
        self.btn_empty_deep_transpos.clicked.connect(self.on_deep_transpos_button_clicked)
        cd_foot.addWidget(self.btn_empty_deep_transpos)
        cd_l.addLayout(cd_foot)
        cards_row.addWidget(card_deep, 1)

        # Card 2: Scan Repertoire for 2-Move Transpositions
        card_scan = _ClickableAuditFrame()
        card_scan.setObjectName("TransposChoiceCard")
        card_scan.setStyleSheet(choice_card_qss)
        card_scan.clicked.connect(self.run_global_transpos_scan)
        cs_l = QVBoxLayout(card_scan)
        cs_l.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)
        cs_l.setContentsMargins(scale(12), scale(10), scale(12), scale(10))
        cs_l.setSpacing(scale(6))

        cs_hdr = QHBoxLayout()
        cs_hdr.setSpacing(scale(6))
        cs_ico = QLabel()
        cs_ico.setPixmap(get_audit_icon("globe", 15, "#5d4037").pixmap(scale(15), scale(15)))
        cs_ico.setStyleSheet("background: transparent;")
        cs_hdr.addWidget(cs_ico, 0, Qt.AlignmentFlag.AlignTop)
        cs_title = QLabel(tr_ui("creator.transpos_card_scan_title", "Repertoire nach 2-Zug-Überleitungen scannen"))
        cs_title.setWordWrap(True)
        cs_title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        cs_title.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        cs_hdr.addWidget(cs_title, 1)
        cs_l.addLayout(cs_hdr)

        cs_sub = QLabel(tr_ui("creator.transpos_card_scan_sub", "Durchsucht dein gesamtes Repertoire nach allen 1- & 2-Zug-Überleitungen."))
        cs_sub.setWordWrap(True)
        cs_sub.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        cs_sub.setStyleSheet(f"font-size: {scale(11)}px; color: {COLORS['light_text']}; background: transparent;")
        cs_l.addWidget(cs_sub)
        cs_l.addStretch(1)

        cs_foot = QHBoxLayout()
        cs_foot.addStretch(1)
        self.btn_empty_scan_all = QPushButton(tr_ui("creator.transpos_card_scan_cta", "Scannen →"))
        self.btn_empty_scan_all.setFixedHeight(scale(28))
        self.btn_empty_scan_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_empty_scan_all.setStyleSheet(self._hole_ghost_btn_style(radius=12) + f"\nQPushButton {{ padding: 0 {scale(12)}px; font-size: {scale(11)}px; }}")
        self.btn_empty_scan_all.clicked.connect(self.run_global_transpos_scan)
        cs_foot.addWidget(self.btn_empty_scan_all)
        cs_l.addLayout(cs_foot)
        cards_row.addWidget(card_scan, 1)

        cards_outer.addStretch(1)
        cards_outer.addWidget(cards_wrap, 10)
        cards_outer.addStretch(1)
        es_layout.addLayout(cards_outer)
        es_layout.addStretch(1)

        self.transpos_view_stack.addWidget(self.transpos_empty_state)
        self.transpos_view_stack.setCurrentIndex(1)
        inner.addWidget(self.transpos_view_stack, 1)

        # Contextual Footer Bar for Batch 1-Move Addition (calm neutral ghost pill)
        self.transpos_1move_footer = QWidget()
        self.transpos_1move_footer.setAutoFillBackground(False)
        f_layout = QHBoxLayout(self.transpos_1move_footer)
        f_layout.setContentsMargins(scale(2), scale(2), scale(2), 0)
        f_layout.setSpacing(scale(8))
        f_layout.addStretch(1)

        self.btn_add_all_1move = AutoShrinkPillButton(tr_ui("creator.transpos_btn_add_1move_clean", "Alle 1-Zug"))
        self.btn_add_all_1move.setIcon(get_audit_icon("sparkles", 13, "#5d4037"))
        self.btn_add_all_1move.setIconSize(QSize(scale(13), scale(13)))
        self.btn_add_all_1move.setMinimumHeight(scale(28))
        self.btn_add_all_1move.setStyleSheet(self._hole_ghost_btn_style(radius=14) + f"\nQPushButton {{ padding: 0 {scale(12)}px; font-size: {scale(12)}px; }}")
        self.btn_add_all_1move.setToolTip(tr_ui("creator.transpos_btn_add_all_1move_tooltip", "Fügt alle 1-Zug-Überleitungen zu ihren empfohlenen Repertoire-Levels hinzu."))
        self.btn_add_all_1move.clicked.connect(self.add_all_1move_transpositions)
        f_layout.addWidget(self.btn_add_all_1move)

        self.transpos_1move_footer.setVisible(False)
        inner.addWidget(self.transpos_1move_footer)

        # Backwards compatibility aliases for tests and external callers
        self.table_global_transpositions = self.table_transpositions
        self.transpos_splitter = None

        self._adjust_transposition_table_columns()

        outer.addWidget(self.card_transpos_main, 1)

        # Results & BFS state
        self._global_transpos_results = []
        self._pending_global_transpos = []
        self._global_transpos_batch_timer = QTimer(self)
        self._global_transpos_batch_timer.setInterval(60)
        self._global_transpos_batch_timer.timeout.connect(self._flush_pending_global_transpositions)
        self._transpos_suggestion_cache = {}
        self._current_outgoing_items = []
        self._current_bfs_items = []

        # Internal BFS state
        self._bfs_thread = None
        self._fen_index_thread = None
        self._path_quality_thread = None
        self._instant_multipv_thread = None
        self._global_transpos_thread = None
        self._bfs_next_depth = 2           # first click searches depth 2 (2-move transpositions)
        self._bfs_start_fen = None         # FEN at time BFS was started
        self._bfs_running = False

        # FEN index is built lazily after each repertoire load (see load_repertoire)

    def _build_transpos_settings_popover(self):
        """Compact floating settings popover for Transpositions (Engine Depth + Help)."""
        self.transpos_settings_popover = QFrame(
            self,
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.transpos_settings_popover.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        outer = QVBoxLayout(self.transpos_settings_popover)
        outer.setContentsMargins(scale(6), scale(6), scale(6), scale(6))

        card = QFrame()
        card.setObjectName("TransposSettingsCard")
        card.setStyleSheet(f"""
            QFrame#TransposSettingsCard {{
                background-color: #fbf8f4;
                border: 1px solid rgba(62, 39, 35, 0.16);
                border-radius: {scale(12)}px;
            }}
        """)
        pl = QVBoxLayout(card)
        pl.setContentsMargins(scale(14), scale(12), scale(14), scale(12))
        pl.setSpacing(scale(10))

        lbl_title = QLabel(tr_ui("creator.hole_settings_title", "Einstellungen"))
        lbl_title.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        pl.addWidget(lbl_title)

        # Row 1: Engine Depth
        depth_tooltip = tr_ui("creator.transpos_engine_depth_tooltip", "Stockfish-Rechentiefe: Bestimmt, wie gründlich die Engine prüft, ob 2-zügige Überleitungen taktisch solide sind.")
        r_depth = QHBoxLayout()
        r_depth.setSpacing(scale(12))
        lbl_depth = QLabel(tr_ui("creator.transpos_popover_depth_label", "Engine-Tiefe:"))
        lbl_depth.setToolTip(depth_tooltip)
        lbl_depth.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['brown_text']}; background: transparent;\n{get_tooltip_style()}")
        r_depth.addWidget(lbl_depth)
        r_depth.addStretch(1)

        self.combo_transpos_depth = QComboBox()
        self.combo_transpos_depth.setFixedWidth(scale(74))
        self.combo_transpos_depth.addItems(["15", "18", "20", "22", "25", "28", "30"])
        saved_depth = str(self.config.get("transposition_depth", "25"))
        if self.combo_transpos_depth.findText(saved_depth) != -1:
            self.combo_transpos_depth.setCurrentText(saved_depth)
        else:
            self.combo_transpos_depth.setCurrentText("25")
        self.combo_transpos_depth.setToolTip(depth_tooltip)
        self.combo_transpos_depth.setStyleSheet(self._hole_combo_style(font_size=12, height=26))
        self.combo_transpos_depth.currentTextChanged.connect(self._on_transpos_depth_changed)
        r_depth.addWidget(self.combo_transpos_depth)
        pl.addLayout(r_depth)

        lbl_hint = QLabel(tr_ui("creator.transpos_popover_depth_hint", "Bestimmt, wie gründlich Stockfish 2-zügige Überleitungen prüft."))
        lbl_hint.setWordWrap(True)
        lbl_hint.setStyleSheet(f"font-size: {scale(11)}px; color: {COLORS['light_text']}; background: transparent;")
        pl.addWidget(lbl_hint)

        sep_ex = QFrame()
        sep_ex.setFrameShape(QFrame.Shape.HLine)
        sep_ex.setStyleSheet("background-color: rgba(62, 39, 35, 0.12); border: none; max-height: 1px;")
        pl.addWidget(sep_ex)

        r_ex = QHBoxLayout()
        r_ex.setSpacing(scale(8))
        self.lbl_transpos_popover_exempt = QLabel(tr_ui("creator.hole_popover_ignored_count", "{count} Stellungen ignoriert", count=0))
        self.lbl_transpos_popover_exempt.setStyleSheet(f"font-size: {scale(11)}px; color: {COLORS['light_text']}; background: transparent;")
        r_ex.addWidget(self.lbl_transpos_popover_exempt)
        r_ex.addStretch(1)
        self.btn_transpos_clear_exempt = QPushButton(tr_ui("creator.hole_popover_btn_reset", "Zurücksetzen"))
        self.btn_transpos_clear_exempt.setFixedHeight(scale(24))
        self.btn_transpos_clear_exempt.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_transpos_clear_exempt.setStyleSheet(self._hole_ghost_btn_style(radius=8))
        self.btn_transpos_clear_exempt.clicked.connect(self.clear_transposition_exemptions)
        r_ex.addWidget(self.btn_transpos_clear_exempt)
        pl.addLayout(r_ex)

        outer.addWidget(card)
        self.transpos_settings_popover.setMinimumWidth(scale(260))

    def _refresh_transpos_exemption_ui(self):
        count = (
            self.backend.get_hole_exemption_count(mode="transpositions")
            if (self.backend and hasattr(self.backend, "get_hole_exemption_count"))
            else 0
        )
        if hasattr(self, "lbl_transpos_popover_exempt") and self.lbl_transpos_popover_exempt:
            if count == 1:
                self.lbl_transpos_popover_exempt.setText(tr_ui("creator.hole_popover_ignored_one", "1 Stellung ignoriert"))
            else:
                self.lbl_transpos_popover_exempt.setText(tr_ui("creator.hole_popover_ignored_count", "{count} Stellungen ignoriert", count=count))
        if hasattr(self, "btn_transpos_clear_exempt") and self.btn_transpos_clear_exempt:
            self.btn_transpos_clear_exempt.setEnabled(count > 0)

    def clear_transposition_exemptions(self):
        if not self.backend:
            return
        reply = QMessageBox.question(
            self,
            tr_ui("creator.dlg_reset_ignored_title", "Ignorierte Stellungen zurücksetzen"),
            tr_ui("creator.dlg_reset_ignored_confirm", "Möchtest du wirklich alle ignorierten Stellungen für dieses Repertoire zurücksetzen?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        count = self.backend.reset_hole_exemptions(mode="transpositions")
        self._refresh_transpos_exemption_ui()
        if count > 0:
            QMessageBox.information(
                self,
                tr_ui("creator.dlg_success", "Erfolg"),
                tr_ui("creator.dlg_reset_ignored_done", f"Alle ignorierten Stellungen wurden zurückgesetzt ({count} Stellung(en)).", count=count),
            )
        else:
            QMessageBox.information(
                self,
                tr_ui("creator.dlg_info", "Info"),
                tr_ui("creator.dlg_reset_ignored_none", "Es sind keine ignorierten Stellungen vorhanden."),
            )

    def exempt_transposition_row(self, data: dict):
        if not data or not self.backend:
            return

        def _clean(f):
            if not f:
                return ""
            return " ".join(str(f).strip().split()[:4])

        fen = (
            data.get("search_fen")
            or data.get("fen")
            or (
                self.board_widget.board.fen()
                if hasattr(self, "board_widget") and self.board_widget and getattr(self.board_widget, "board", None)
                else None
            )
        )
        if not fen:
            return
        clean_fen = _clean(fen)
        self.backend.set_position_hole_exempt(fen, True, mode="transpositions")

        # Prune matching entries from in-memory global and outgoing lists
        if hasattr(self, "_global_transpos_results") and isinstance(self._global_transpos_results, list):
            before = len(self._global_transpos_results)
            self._global_transpos_results = [
                it for it in self._global_transpos_results
                if _clean(it.get("search_fen") or it.get("fen")) != clean_fen
            ]
            if len(self._global_transpos_results) != before and hasattr(self, "_save_cached_transpositions"):
                self._save_cached_transpositions(self._global_transpos_results, merge=False, validate=False)

        if hasattr(self, "_current_outgoing_items") and isinstance(self._current_outgoing_items, list):
            self._current_outgoing_items = [
                it for it in self._current_outgoing_items
                if not (it is data or (_clean(it.get("search_fen") or it.get("fen")) == clean_fen))
            ]

        if hasattr(self, "table_transpositions") and self.table_transpositions:
            for r in range(self.table_transpositions.rowCount() - 1, -1, -1):
                it0 = self.table_transpositions.item(r, 0)
                if not it0:
                    continue
                d = it0.data(Qt.ItemDataRole.UserRole)
                h = it0.data(Qt.ItemDataRole.UserRole + 10)
                if d == "__separator__":
                    continue
                matched = False
                if isinstance(d, dict):
                    d_fen = _clean(d.get("search_fen") or d.get("fen"))
                    if d is data or (d_fen and d_fen == clean_fen) or (not d_fen and d == data):
                        matched = True
                elif isinstance(d, str) and _clean(d) == clean_fen:
                    matched = True
                if not matched and isinstance(h, dict):
                    h_fen = _clean(h.get("search_fen") or h.get("fen"))
                    if h_fen and h_fen == clean_fen:
                        matched = True
                if matched:
                    self.table_transpositions.removeRow(r)

        if hasattr(self, "_update_transpos_1move_btn"):
            self._update_transpos_1move_btn()
        self._refresh_transpos_exemption_ui()

    def _open_transpos_settings_popover(self, anchor_btn: QWidget):
        self._refresh_transpos_exemption_ui()
        self.transpos_settings_popover.adjustSize()
        pos = anchor_btn.mapToGlobal(QPoint(anchor_btn.width() - self.transpos_settings_popover.width() + scale(6), anchor_btn.height() + scale(2)))
        screen = anchor_btn.screen() or QApplication.primaryScreen()
        if screen:
            avail = screen.availableGeometry()
            pos.setX(max(avail.left() + 4, min(pos.x(), avail.right() - self.transpos_settings_popover.width() - 4)))
            pos.setY(max(avail.top() + 4, min(pos.y(), avail.bottom() - self.transpos_settings_popover.height() - 4)))
        self.transpos_settings_popover.move(pos)
        self.transpos_settings_popover.show()

    def _find_transpos_separator_row(self) -> int:
        """Returns the row index of the global transpositions separator row, or -1."""
        for r in range(self.table_transpositions.rowCount()):
            it = self.table_transpositions.item(r, 0)
            if it and it.data(Qt.ItemDataRole.UserRole) == "__separator__":
                return r
        return -1

    def _update_transpos_1move_btn(self):
        """Show contextual 'Add 1-Move (N)' button only when 1-move transpositions are present."""
        btn = getattr(self, "btn_add_all_1move", None)
        if not btn:
            return
        seen = set()
        for it in getattr(self, "_current_outgoing_items", []) or []:
            uci = it.get("move_uci") or it.get("uci")
            fen = it.get("fen") or (self.board_widget.board.fen() if hasattr(self, "board_widget") else "")
            if uci:
                seen.add((" ".join(str(fen).strip().split()[:4]), uci))
        for h in getattr(self, "_global_transpos_results", []) or []:
            if h.get("depth", 1) == 1:
                uci = h.get("move_uci") or (h.get("path_ucis", [None])[0] if h.get("path_ucis") else None)
                fen = h.get("search_fen") or h.get("fen") or ""
                if uci:
                    seen.add((" ".join(str(fen).strip().split()[:4]), uci))
        cnt = len(seen)
        footer = getattr(self, "transpos_1move_footer", None)
        if cnt > 0:
            btn.setText(tr_ui("creator.transpos_btn_add_1move_count", "Alle 1-Zug ({count})", count=cnt))
            btn.setVisible(True)
            if footer is not None:
                footer.setVisible(True)
        else:
            btn.setText(tr_ui("creator.transpos_btn_add_1move_clean", "Alle 1-Zug"))
            btn.setVisible(False)
            if footer is not None:
                footer.setVisible(False)

    def _save_cached_transpositions(self, items: list, merge: bool = False, validate: bool = True):
        """Saves unadded transposition items to repertoire metadata, pruning already-added moves."""
        if not self.backend or not self.backend.session:
            return
        from opening_fenix.core.services.hole_finder_service import save_cached_transpositions
        save_cached_transpositions(self.backend.session, items, merge=merge, validate=validate)

    def _load_cached_transpositions(self) -> list:
        """Loads saved unadded transpositions from repertoire metadata, pruning any already added."""
        if not self.backend or not self.backend.session:
            return []
        from opening_fenix.core.services.hole_finder_service import load_cached_transpositions
        return load_cached_transpositions(self.backend.session)

    def _update_show_unadded_btn_style(self, checked):
        btn = getattr(self, "btn_show_unadded", None) or getattr(self, "btn_recheck_unadded", None)
        if not btn:
            return
        if not checked:
            btn.setIcon(get_audit_icon("history", 14, "#5d4037"))
            btn.setStyleSheet(f"""
                QPushButton {{
                    padding: 0 {scale(10)}px;
                    font-size: {scale(12)}px;
                    font-weight: 600;
                    color: {COLORS['brown_text']};
                    background-color: rgba(255, 255, 255, 0.58);
                    border: 1px solid rgba(62, 39, 35, 0.14);
                    border-radius: {scale(15)}px;
                }}
                QPushButton:hover {{
                    background-color: rgba(255, 255, 255, 0.85);
                    border-color: rgba(62, 39, 35, 0.24);
                }}
                {get_tooltip_style()}
            """)
        else:
            btn.setIcon(get_audit_icon("history", 14, COLORS['selection_soft_text']))
            btn.setStyleSheet(f"""
                QPushButton {{
                    padding: 0 {scale(10)}px;
                    font-size: {scale(12)}px;
                    font-weight: 700;
                    background-color: {COLORS['selection_soft_bg']};
                    color: {COLORS['selection_soft_text']};
                    border: 1.5px solid {COLORS['burnt_orange']};
                    border-radius: {scale(15)}px;
                }}
                QPushButton:hover {{
                    background-color: {COLORS['selection_soft_hover_bg']};
                    border-color: {COLORS['burnt_orange']};
                }}
                {get_tooltip_style()}
            """)

    def _apply_quality_item_style(self, item: QTableWidgetItem, quality: str, label: str):
        """Applies high-contrast, readable foreground colors and weight to quality cells."""
        q = (quality or "").lower()
        lbl = label or ""
        if lbl.strip() == "—":
            item.setForeground(QColor(COLORS['light_text']))
            return
        dark = is_dark_mode()
        if q == "ausgezeichnet" or "🟢" in lbl:
            item.setForeground(QColor("#4ade80" if dark else "#166534"))
        elif q in ("solide", "möglich") or "🟡" in lbl:
            item.setForeground(QColor("#fcd34d" if dark else "#92400e"))
        elif q == "fehler" or "🔴" in lbl:
            item.setForeground(QColor("#fca5a5" if dark else "#b91c1c"))
        else:
            item.setForeground(QColor(COLORS['light_text']))
        if q != "loading":
            f = item.font()
            f.setWeight(QFont.Weight.DemiBold)
            item.setFont(f)

    def _on_show_unadded_toggled(self, checked):
        self._update_show_unadded_btn_style(checked)
        self.config["transpos_show_unadded"] = checked
        self.config["transpos_recheck_unadded"] = checked
        if hasattr(self, "chk_recheck_unadded") and self.chk_recheck_unadded.isChecked() != checked:
            self.chk_recheck_unadded.blockSignals(True)
            self.chk_recheck_unadded.setChecked(checked)
            self.chk_recheck_unadded.blockSignals(False)
        self.save_config()

        if checked:
            cached_items = self._load_cached_transpositions()
            if cached_items:
                self._global_transpos_results = list(cached_items)
                self._render_transpositions_table(rebuild_global=True)
                if hasattr(self, "lbl_global_transpos_status"):
                    self.lbl_global_transpos_status.setText("")
                    self.lbl_global_transpos_status.setStyleSheet("background: transparent; border: none;")
                    self.lbl_global_transpos_status.setVisible(False)
            else:
                self._global_transpos_results = []
                self._render_transpositions_table(rebuild_global=True)
                if hasattr(self, "lbl_global_transpos_status"):
                    self.lbl_global_transpos_status.setText(
                        tr_ui("creator.transpos_status_no_unadded_cached", "Keine gespeicherten nicht übernommenen Überleitungen vorhanden. Führe zuerst einen Scan durch.")
                    )
                    self.lbl_global_transpos_status.setStyleSheet(
                        f"background-color: rgba(0, 0, 0, 0.05); color: #555555; "
                        f"font-size: {scale(12)}px; padding: {scale(3)}px {scale(10)}px; border-radius: {scale(10)}px; border: 1px solid rgba(0, 0, 0, 0.14);"
                    )
                    self.lbl_global_transpos_status.setVisible(True)
        else:
            self._global_transpos_results = []
            self._render_transpositions_table(rebuild_global=True)
            if hasattr(self, "lbl_global_transpos_status"):
                self.lbl_global_transpos_status.setText("")
                self.lbl_global_transpos_status.setStyleSheet("background: transparent; border: none;")
                self.lbl_global_transpos_status.setVisible(False)

    def _on_chk_recheck_unadded_toggled(self, checked):
        btn = getattr(self, "btn_show_unadded", None) or getattr(self, "btn_recheck_unadded", None)
        if btn and btn.isChecked() != checked:
            btn.setChecked(checked)
        else:
            self.config["transpos_show_unadded"] = checked
            self.config["transpos_recheck_unadded"] = checked
            self.save_config()

    def show_transpositions_info_dialog(self):
        """Opens the Handbook directly at the Transpositions section."""
        from opening_fenix.gui.dialogs.help_dialog import open_help_handbook
        open_help_handbook(self, topic_id="transpositions")

    def update_transpositions_tab(self, outgoing=None):
        fen = self.board_widget.board.fen()
        if not fen:
            return

        # ── Outgoing immediate transpositions (1-move) ───────────────────────────
        if outgoing is None:
            outgoing = self.backend.find_outgoing_transpositions(fen)
        self._populate_outgoing_table(outgoing)

        # Check for preset transposition from Hole Finder / Move Finder
        preset = getattr(self, "_preset_transposition", None)
        from_global = getattr(self, "_from_global_click", False)
        saved_scroll = getattr(self, "_global_click_scroll_val", None)
        active_row_data = getattr(self, "_global_click_row_data", None)

        if preset and isinstance(preset, dict):
            p_fen = " ".join(preset.get('fen', '').strip().split()[:4])
            curr_fen = " ".join(fen.strip().split()[:4])
            if p_fen == curr_fen:
                p_depth = preset.get('depth', 1)
                p_sans = preset.get('path_sans', [])
                p_ucis = preset.get('path_ucis', [])
                p_move_san = preset.get('move_san', ' '.join(p_sans))
                p_target = preset.get('target_fen', '')
                p_qual = preset.get('quality', '')
                p_qual_label = preset.get('quality_label', '')

                u1 = p_ucis[0] if p_ucis else None
                found_row = -1

                sep_row = self._find_transpos_separator_row()

                if from_global and sep_row != -1:
                    search_ranges = [range(sep_row + 1, self.table_transpositions.rowCount()), range(0, sep_row)]
                else:
                    search_ranges = [range(self.table_transpositions.rowCount())]

                for r_range in search_ranges:
                    for r in r_range:
                        it0 = self.table_transpositions.item(r, 0)
                        if not it0:
                            continue
                        h_data = it0.data(Qt.ItemDataRole.UserRole + 10)
                        if h_data and isinstance(h_data, dict):
                            if active_row_data:
                                if h_data == active_row_data:
                                    found_row = r
                                    break
                                continue
                            if p_depth == 1:
                                h_u = h_data.get('move_uci') or (h_data.get('path_ucis') and h_data.get('path_ucis')[0])
                                if (u1 and h_u == u1 and (not p_move_san or h_data.get('move_san') == p_move_san)) or h_data.get('move_san') == p_move_san:
                                    found_row = r
                                    break
                            else:
                                if h_data.get('path_ucis') == p_ucis or (p_sans and h_data.get('path_sans') == p_sans) or h_data.get('move_san') == p_move_san:
                                    found_row = r
                                    break
                        data = it0.data(Qt.ItemDataRole.UserRole)
                        if not active_row_data and data and isinstance(data, dict):
                            if p_depth == 1:
                                if (u1 and data.get('move_uci') == u1 and (not p_move_san or data.get('move_san') == p_move_san)) or data.get('move_san') == p_move_san:
                                    found_row = r
                                    break
                            else:
                                if data.get('path_ucis') == p_ucis or (p_sans and data.get('path_sans') == p_sans):
                                    found_row = r
                                    break
                    if found_row != -1:
                        break

                if found_row == -1:
                    if self.table_transpositions.rowCount() == 1 and self.table_transpositions.columnSpan(0, 0) > 1:
                        self.table_transpositions.clearSpans()
                        self.table_transpositions.setRowCount(0)

                    # Insert before the global separator so it remains in the current position section
                    sep_row = self._find_transpos_separator_row()
                    insert_r = sep_row if sep_row != -1 else self.table_transpositions.rowCount()
                    self.table_transpositions.insertRow(insert_r)

                    prio_val = preset.get('priority_score', 0.0)
                    pos_prio_val = preset.get('pos_prio', None)
                    if pos_prio_val is None:
                        pop = preset.get('popularity', 0)
                        pos_prio_val = pop / 100.0 if pop > 0 else 0.0

                    prio_pct = (prio_val or 0.0) * 100.0
                    prio_str = self._format_transpos_pct(prio_pct) if (prio_val and prio_val > 0) else "<0.01%"
                    pos_prio_pct = (pos_prio_val or 0.0) * 100.0
                    pos_prio_str = self._format_transpos_pct(pos_prio_pct) if (pos_prio_val and pos_prio_val > 0) else "<0.01%"

                    if p_depth == 1:
                        disp_move = format_move_notation(self.board_widget.board, p_move_san)
                        m_item = QTableWidgetItem(disp_move)
                        row_data = {
                            "type": "direct",
                            "target_fen": p_target,
                            "move_uci": u1,
                            "move_san": p_move_san,
                            "depth": 1,
                            "pos_prio": pos_prio_val,
                            "priority_score": prio_val,
                        }
                        m_item.setData(Qt.ItemDataRole.UserRole, row_data)
                        m_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        self.table_transpositions.setItem(insert_r, 0, m_item)

                        prio_item = QTableWidgetItem(prio_str)
                        prio_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        self.table_transpositions.setItem(insert_r, 1, prio_item)

                        pos_prio_item = QTableWidgetItem(pos_prio_str)
                        pos_prio_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        self.table_transpositions.setItem(insert_r, 2, pos_prio_item)

                        q_item = QTableWidgetItem(p_qual_label if p_qual_label else "—")
                        q_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        q_item.setForeground(QColor(COLORS['light_text']))
                        self.table_transpositions.setItem(insert_r, 3, q_item)

                        lvl_cell = self._create_transposition_level_cell(row_data)
                        self.table_transpositions.setCellWidget(insert_r, 4, lvl_cell)
                    else:
                        seq_str = "  ".join(p_sans) if p_sans else p_move_san
                        disp_seq = format_move_notation(self.board_widget.board, seq_str)
                        seq_item = QTableWidgetItem(disp_seq)
                        row_data = {
                            "type": "bfs",
                            "search_fen": fen,
                            "path_ucis": p_ucis,
                            "path_sans": p_sans,
                            "target_fen": p_target,
                            "depth": 2,
                            "quality": p_qual,
                            "quality_label": p_qual_label,
                            "pos_prio": pos_prio_val,
                            "priority_score": prio_val,
                        }
                        seq_item.setData(Qt.ItemDataRole.UserRole, row_data)
                        seq_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        self.table_transpositions.setItem(insert_r, 0, seq_item)

                        prio_item = QTableWidgetItem(prio_str)
                        prio_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        self.table_transpositions.setItem(insert_r, 1, prio_item)

                        pos_prio_item = QTableWidgetItem(pos_prio_str)
                        pos_prio_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        self.table_transpositions.setItem(insert_r, 2, pos_prio_item)

                        if not p_qual_label:
                            p_qual_label = tr_ui("creator.tag_quality_excellent", "🟢 Ausgezeichnet") if p_qual == "ausgezeichnet" else tr_ui("creator.tag_quality_sound", "🟡 Solide")
                        qual_item = QTableWidgetItem(p_qual_label)
                        qual_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        self._apply_quality_item_style(qual_item, p_qual, p_qual_label)
                        self.table_transpositions.setItem(insert_r, 3, qual_item)

                        lvl_cell = self._create_transposition_level_cell(row_data)
                        self.table_transpositions.setCellWidget(insert_r, 4, lvl_cell)

                    found_row = insert_r

                if found_row >= 0:
                    self.table_transpositions.selectRow(found_row)
                    if from_global and saved_scroll is not None:
                        self.table_transpositions.verticalScrollBar().setValue(saved_scroll)
            else:
                self._preset_transposition = None

        self._from_global_click = False
        self._global_click_scroll_val = None
        self._global_click_row_data = None
        
        # MultiPV engine analysis for 1-move transpositions is disabled
        if hasattr(self, "_instant_multipv_thread") and self._instant_multipv_thread and self._instant_multipv_thread.isRunning():
            try:
                self._instant_multipv_thread.finished.disconnect()
            except Exception:
                pass
            self._instant_multipv_thread.requestInterruption()
            self._instant_multipv_thread = None
        
        # Clear deep state + reset button state when position changes
        self._bfs_start_fen = None
        self._bfs_next_depth = 2
        self._bfs_running = False
        self._update_deep_button_state()
        self._adjust_transposition_table_columns()

    def _populate_outgoing_table(self, items):
        self._current_outgoing_items = items or []
        self._current_bfs_items = []
        self._render_transpositions_table(rebuild_global=False)

    def _populate_deep_table(self, classified_paths):
        """Fill the deep results table with classified BFS paths."""
        self._current_bfs_items = classified_paths or []
        self._render_transpositions_table(rebuild_global=False)

    @staticmethod
    def _format_transpos_pct(val_pct) -> str:
        """Formats priority or popularity percentage cleanly with 2 significant digits:
        - >= 10%: whole numbers (e.g. 14%, 85%)
        - 1.0% - 9.9%: 1 decimal place (e.g. 3.5%, 7.1%)
        - 0.01% - 0.99%: 2 decimal places (e.g. 0.45%, 0.04%)
        - < 0.01%: '<0.01%'
        - 0 or None: '—'
        """
        if val_pct is None or val_pct <= 0:
            return "—"
        if val_pct >= 9.95:
            return f"{round(val_pct):.0f}%"
        elif val_pct >= 0.995:
            return f"{val_pct:.1f}%"
        elif val_pct >= 0.0095:
            return f"{val_pct:.2f}%"
        else:
            return "<0.01%"

    @staticmethod
    def _compute_pos_prio(common_moves, total_games, move_uci, move_san):
        """Calculates (pos_share, pos_prio_str) matching transposition tab logic."""
        m_stat = next((m for m in common_moves if m.get('uci') == move_uci or m.get('san') == move_san), None)
        if m_stat and total_games > 0:
            pos_share = m_stat.get('total', 0) / total_games
            pos_share_pct = pos_share * 100.0
            pos_prio_str = _cw_mod().CreatorWindow._format_transpos_pct(pos_share_pct)
            return pos_share, pos_prio_str
        return None, "—"

    def _get_transposition_current_context(self) -> tuple:
        curr_fen = self.board_widget.board.fen() if (hasattr(self, "board_widget") and self.board_widget) else ""
        cat = self.combo_lichess_cat.currentText() if hasattr(self, "combo_lichess_cat") else "high"
        common_moves = self.backend.get_lichess_common_moves(curr_fen, cat) if (curr_fen and self.backend) else []
        total_games = sum(m.get('total', 0) for m in common_moves)
        p_reach = 1.0
        if curr_fen and self.backend and self.backend.session:
            clean_fen = " ".join(curr_fen.strip().split()[:4])
            clean_root = " ".join(chess.STARTING_FEN.split()[:4])
            if clean_fen == clean_root:
                p_reach = 1.0
            else:
                db_p = self.backend._get_pos_by_fen(clean_fen)
                if db_p:
                    p_reach = self.backend._get_pos_prio(db_p.id)
                else:
                    p_reach = 0.0
        return common_moves, total_games, p_reach

    def _insert_direct_transpos_row(self, r: int, it: dict, curr_context: tuple = None):
        """Inserts a single 1-move outgoing transposition row into the table."""
        self.table_transpositions.insertRow(r)
        if curr_context is not None:
            common_moves, total_games, p_reach = curr_context
        else:
            curr_fen = self.board_widget.board.fen() if (hasattr(self, "board_widget") and self.board_widget) else ""
            cat = self.combo_lichess_cat.currentText() if hasattr(self, "combo_lichess_cat") else "high"
            common_moves = self.backend.get_lichess_common_moves(curr_fen, cat) if (curr_fen and self.backend) else []
            total_games = sum(m.get('total', 0) for m in common_moves)
            p_reach = 1.0
            if curr_fen and self.backend and self.backend.session:
                clean_fen = " ".join(curr_fen.strip().split()[:4])
                clean_root = " ".join(chess.STARTING_FEN.split()[:4])
                if clean_fen == clean_root:
                    p_reach = 1.0
                else:
                    db_p = self.backend._get_pos_by_fen(clean_fen)
                    if db_p:
                        p_reach = self.backend._get_pos_prio(db_p.id)
                    else:
                        p_reach = 0.0

        disp_move = format_move_notation(self.board_widget.board, it['move_san'])
        move_item = QTableWidgetItem(disp_move)
        move_item.setToolTip(f"{disp_move}\n" + tr_ui("creator.tooltip_click_play_move", "Klicken, um Zug auf dem Brett auszuführen."))

        # Calculate Prio and Pos-Prio
        pos_prio_num, pos_prio_str = self._compute_pos_prio(common_moves, total_games, it['move_uci'], it['move_san'])
        if pos_prio_num is not None and pos_prio_num > 0:
            prio_val = (p_reach or 1.0) * pos_prio_num
            prio_pct = prio_val * 100.0
            prio_str = self._format_transpos_pct(prio_pct)
        else:
            prio_str = "<0.01%"
            pos_prio_str = "<0.01%"

        data = {
            "type": "direct",
            "target_fen": it['target_fen'],
            "move_uci": it['move_uci'],
            "move_san": it['move_san'],
            "depth": 1,
            "pos_prio": pos_prio_num,
        }
        move_item.setData(Qt.ItemDataRole.UserRole, data)
        move_item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table_transpositions.setItem(r, 0, move_item)

        prio_item = QTableWidgetItem(prio_str)
        prio_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table_transpositions.setItem(r, 1, prio_item)

        pos_prio_item = QTableWidgetItem(pos_prio_str)
        pos_prio_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table_transpositions.setItem(r, 2, pos_prio_item)

        # Col 3: Qualität (— for 1-move transpositions)
        rank_item = QTableWidgetItem("—")
        rank_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        rank_item.setForeground(QColor(COLORS['light_text']))
        self.table_transpositions.setItem(r, 3, rank_item)

        # Col 4: Level Buttons
        lvl_cell = self._create_transposition_level_cell(data)
        self.table_transpositions.setCellWidget(r, 4, lvl_cell)

    def _insert_bfs_transpos_row(self, r: int, p: dict):
        """Inserts a single BFS multi-move transposition row into the table."""
        self.table_transpositions.insertRow(r)
        data = {
            "type": "bfs",
            "search_fen": self._bfs_start_fen,
            "path_ucis": p["path_ucis"],
            "path_sans": p["path_sans"],
            "target_fen": p["target_fen"],
            "depth": p["depth"],
            "quality": p.get("quality"),
            "quality_label": p.get("quality_label"),
        }

        # Col 0: Zugfolge
        seq_str = "  ".join(p["path_sans"])
        disp_seq = format_move_notation(self.board_widget.board, seq_str)
        seq_item = QTableWidgetItem(disp_seq)
        seq_item.setData(Qt.ItemDataRole.UserRole, data)
        seq_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table_transpositions.setItem(r, 0, seq_item)

        # Col 1: Prio
        prio_item = QTableWidgetItem("—")
        prio_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table_transpositions.setItem(r, 1, prio_item)

        # Col 2: Pos-Prio
        pos_prio_item = QTableWidgetItem("—")
        pos_prio_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table_transpositions.setItem(r, 2, pos_prio_item)

        # Col 3: Qualität
        q = p.get("quality")
        if q == "ausgezeichnet":
            quality_label = tr_ui("creator.tag_quality_excellent", "🟢 Ausgezeichnet")
        elif q == "solide" or q == "möglich":
            quality_label = p.get("quality_label", tr_ui("creator.tag_quality_sound", "🟡 Solide"))
        elif q == "fehler":
            quality_label = tr_ui("creator.transpositions_quality_errors", "🔴 mit Fehlern")
        elif q == "loading":
            quality_label = tr_ui("creator.transpositions_quality_loading", "⏳ Laden...")
        else:
            quality_label = p.get("quality_label", tr_ui("creator.transpositions_quality_possible", "🟡 Möglich"))

        qual_item = QTableWidgetItem(quality_label)
        qual_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self._apply_quality_item_style(qual_item, q, quality_label)
        self.table_transpositions.setItem(r, 3, qual_item)

        # Col 4: Level Buttons
        lvl_cell = self._create_transposition_level_cell(data)
        self.table_transpositions.setCellWidget(r, 4, lvl_cell)

    def _render_transpositions_table(self, rebuild_global=False):
        """Renders both current position transpositions and global scan results into the single table."""
        self.table_transpositions.setUpdatesEnabled(False)
        try:
            outgoing_items = getattr(self, "_current_outgoing_items", []) or []
            bfs_items = getattr(self, "_current_bfs_items", []) or []
            global_items = getattr(self, "_global_transpos_results", []) or []

            current_pos_count = len(outgoing_items) + len(bfs_items)

            # Check if global separator already exists in the table
            sep_row = self._find_transpos_separator_row()

            # Fast path: if not rebuild_global, and separator exists, and we have global_items:
            # We ONLY update rows 0 to sep_row - 1 without touching or recreating global rows!
            if not rebuild_global and global_items and sep_row != -1:
                # Save scrollbar position
                saved_scroll = getattr(self, "_global_click_scroll_val", None)
                if saved_scroll is None:
                    saved_scroll = self.table_transpositions.verticalScrollBar().value()

                # Save currently selected global item if any
                sel_rows = self.table_transpositions.selectionModel().selectedRows() if self.table_transpositions.selectionModel() else []
                selected_global_data = getattr(self, "_global_click_row_data", None)
                if not selected_global_data and sel_rows and sel_rows[0].row() > sep_row:
                    it_sel = self.table_transpositions.item(sel_rows[0].row(), 0)
                    if it_sel:
                        selected_global_data = it_sel.data(Qt.ItemDataRole.UserRole + 10)

                # Remove old current position rows
                for _ in range(sep_row):
                    self.table_transpositions.removeRow(0)

                curr_context = self._get_transposition_current_context() if outgoing_items else None
                # Now row 0 is the separator. Insert new current-position rows before the separator
                insert_row = 0
                for it in outgoing_items:
                    self._insert_direct_transpos_row(insert_row, it, curr_context=curr_context)
                    insert_row += 1

                for p in bfs_items:
                    self._insert_bfs_transpos_row(insert_row, p)
                    insert_row += 1

                # Restore selection on previously selected global row if any
                if selected_global_data is not None:
                    new_sep = insert_row
                    for r in range(new_sep + 1, self.table_transpositions.rowCount()):
                        it_chk = self.table_transpositions.item(r, 0)
                        if it_chk and it_chk.data(Qt.ItemDataRole.UserRole + 10) == selected_global_data:
                            self.table_transpositions.selectRow(r)
                            break

                if saved_scroll is not None:
                    self.table_transpositions.verticalScrollBar().setValue(saved_scroll)

                if hasattr(self, "transpos_view_stack"):
                    self.transpos_view_stack.setCurrentIndex(0)
                self._update_transpos_1move_btn()
                self._adjust_transposition_table_columns()
                return

            # Full rebuild path
            self.table_transpositions.clearSpans()
            self.table_transpositions.setRowCount(0)

            # If completely empty (no current position transpositions and no global scan results)
            if current_pos_count == 0 and not global_items:
                if hasattr(self, "transpos_view_stack"):
                    self.transpos_view_stack.setCurrentIndex(1)
                self._update_transpos_1move_btn()
                self._adjust_transposition_table_columns()
                return

            if hasattr(self, "transpos_view_stack"):
                self.transpos_view_stack.setCurrentIndex(0)

            curr_context = self._get_transposition_current_context() if outgoing_items else None
            # Insert direct outgoing items
            insert_row = 0
            for it in outgoing_items:
                self._insert_direct_transpos_row(insert_row, it, curr_context=curr_context)
                insert_row += 1

            # Insert BFS items
            for p in bfs_items:
                self._insert_bfs_transpos_row(insert_row, p)
                insert_row += 1

            # Global Repertoire Items (if available)
            if global_items:
                sep_r = self.table_transpositions.rowCount()
                self.table_transpositions.insertRow(sep_r)
                self.table_transpositions.setRowHeight(sep_r, scale(32))
                sep_text = tr_ui(
                    "creator.transpositions_global_separator",
                    f"Gesamtes Repertoire ({len(global_items)} Überleitungen gefunden)",
                    count=len(global_items)
                )
                sep_item = QTableWidgetItem(sep_text)
                sep_item.setIcon(get_audit_icon("globe", 14, "#5d4037"))
                sep_item.setData(Qt.ItemDataRole.UserRole, "__separator__")
                sep_item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                sep_item.setForeground(QColor(COLORS['brown_text']))
                f = sep_item.font()
                f.setBold(True)
                f.setPixelSize(scale(13))
                sep_item.setFont(f)
                sep_item.setBackground(QColor(COLORS['dark_beige']) if is_dark_mode() else QColor(238, 234, 228))
                sep_item.setFlags(Qt.ItemFlag.NoItemFlags)
                self.table_transpositions.setItem(sep_r, 0, sep_item)
                self.table_transpositions.setSpan(sep_r, 0, 1, 5)

                if hasattr(self, "_preload_target_level_cache"):
                    self._preload_target_level_cache([h.get("target_fen") for h in global_items if h.get("target_fen")])
                for h in global_items:
                    self._add_single_global_transpos_row(h)

            self._update_transpos_1move_btn()
            self._adjust_transposition_table_columns()
        finally:
            self.table_transpositions.setUpdatesEnabled(True)

    def _insert_global_transpos_row_at(self, r: int, h: dict):
        """Inserts a single global transposition item at row r in the transpositions table."""
        self.table_transpositions.insertRow(r)

        d = h.get('depth', 1)
        q = h.get('quality', '')
        q_label = h.get('quality_label', '')
        move_seq = h.get('move_san', '—')
        fen = h.get('fen', '')
        disp_move = format_move_notation(fen, move_seq, ply_depth=h.get('ply_depth'))

        # Col 0: Zug / Folge
        it_move = QTableWidgetItem(disp_move)
        it_move.setData(Qt.ItemDataRole.UserRole, fen)
        it_move.setData(Qt.ItemDataRole.UserRole + 10, h)
        it_move.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        it_move.setToolTip(f"{disp_move}\n" + tr_ui("creator.tooltip_click_board", "Klicken, um Stellung auf dem Brett zu laden."))
        self.table_transpositions.setItem(r, 0, it_move)

        # Col 1: Prio
        prio_val = h.get('priority_score', 0.0)
        prio_pct = (prio_val or 0.0) * 100.0
        prio_str = self._format_transpos_pct(prio_pct)
        if prio_str == "—":
            prio_str = "<0.01%"
        it_prio = QTableWidgetItem(prio_str)
        it_prio.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table_transpositions.setItem(r, 1, it_prio)

        # Col 2: Pos-Prio
        pos_prio_val = h.get('pos_prio', None)
        if pos_prio_val is None:
            pop = h.get('popularity', 0)
            pos_prio_val = pop / 100.0 if pop > 0 else 0.0
        pos_prio_pct = (pos_prio_val or 0.0) * 100.0
        pos_prio_str = self._format_transpos_pct(pos_prio_pct)
        if pos_prio_str == "—":
            pos_prio_str = "<0.01%"
        it_pos_prio = QTableWidgetItem(pos_prio_str)
        it_pos_prio.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table_transpositions.setItem(r, 2, it_pos_prio)

        # Col 3: Qualität
        if d == 1:
            item_qual = QTableWidgetItem("—")
            self._apply_quality_item_style(item_qual, "", "—")
        else:
            if not q_label:
                q_label = tr_ui("creator.tag_quality_excellent", "🟢 Ausgezeichnet") if q == "ausgezeichnet" else tr_ui("creator.tag_quality_sound", "🟡 Solide")
            item_qual = QTableWidgetItem(q_label)
            self._apply_quality_item_style(item_qual, q, q_label)
        item_qual.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table_transpositions.setItem(r, 3, item_qual)

        # Col 4: Zu Level
        h_copy = dict(h)
        h_copy["search_fen"] = h.get("fen")
        lvl_cell = self._create_transposition_level_cell(h_copy)
        self.table_transpositions.setCellWidget(r, 4, lvl_cell)

    def _add_single_global_transpos_row(self, h):
        """Appends a single global transposition item to the transpositions table."""
        self._insert_global_transpos_row_at(self.table_transpositions.rowCount(), h)

    def _flush_pending_global_transpositions(self, flush_all: bool = False):
        """Flushes buffered global transposition search results into the table incrementally."""
        if not hasattr(self, "_pending_global_transpos") or not self._pending_global_transpos:
            return

        if not flush_all and len(self._pending_global_transpos) > 15:
            batch = self._pending_global_transpos[:15]
            del self._pending_global_transpos[:15]
            has_more = True
        else:
            batch = list(self._pending_global_transpos)
            self._pending_global_transpos.clear()
            has_more = False

        if hasattr(self, "_preload_target_level_cache"):
            self._preload_target_level_cache([h.get("target_fen") for h in batch if h.get("target_fen")])

        self.table_transpositions.setUpdatesEnabled(False)
        try:
            if hasattr(self, "transpos_view_stack"):
                self.transpos_view_stack.setCurrentIndex(0)
            # If a legacy placeholder is showing, remove it
            if self.table_transpositions.rowCount() == 1:
                it0 = self.table_transpositions.item(0, 0)
                if it0 and it0.data(Qt.ItemDataRole.UserRole) is None and self.table_transpositions.columnSpan(0, 0) > 1:
                    self.table_transpositions.clearSpans()
                    self.table_transpositions.setRowCount(0)

            # Find separator row if it exists
            sep_row = self._find_transpos_separator_row()

            total_global_count = len(getattr(self, "_global_transpos_results", []))
            sep_text = tr_ui(
                "creator.transpositions_global_separator",
                f"Gesamtes Repertoire ({total_global_count} Überleitungen gefunden)",
                count=total_global_count
            )

            if sep_row == -1:
                sep_r = self.table_transpositions.rowCount()
                self.table_transpositions.insertRow(sep_r)
                self.table_transpositions.setRowHeight(sep_r, scale(32))
                sep_item = QTableWidgetItem(sep_text)
                sep_item.setIcon(get_audit_icon("globe", 14, "#5d4037"))
                sep_item.setData(Qt.ItemDataRole.UserRole, "__separator__")
                sep_item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                sep_item.setForeground(QColor(COLORS['brown_text']))
                f = sep_item.font()
                f.setBold(True)
                f.setPixelSize(scale(13))
                sep_item.setFont(f)
                sep_item.setBackground(QColor(COLORS['dark_beige']) if is_dark_mode() else QColor(238, 234, 228))
                sep_item.setFlags(Qt.ItemFlag.NoItemFlags)
                self.table_transpositions.setItem(sep_r, 0, sep_item)
                self.table_transpositions.setSpan(sep_r, 0, 1, 5)
            else:
                sep_item = self.table_transpositions.item(sep_row, 0)
                if sep_item:
                    sep_item.setText(sep_text)

            has_deep = False
            for h in batch:
                if h.get("depth", 1) > 1:
                    has_deep = True
                self._add_single_global_transpos_row(h)

        # Also trigger initial column fit only on initial separator creation
            if has_deep:
                self.table_transpositions.setColumnHidden(3, False)

            if sep_row == -1:
                self._update_transpos_1move_btn()
                self._adjust_transposition_table_columns()
        finally:
            self.table_transpositions.setUpdatesEnabled(True)

        if has_more and hasattr(self, "_global_transpos_batch_timer"):
            self._global_transpos_batch_timer.start(16)

    # ── BFS Deep Search helpers ─────────────────────────────────────────────────

    def _build_fen_index(self):
        """Launch a background thread to build the FEN index — zero main-thread blocking."""
        if (
            getattr(self, "_is_closing", False)
            or not self.backend
            or not self.backend.session
            or not self.backend.active_repo_name
            or not isinstance(self.backend.active_repo_name, str)
            or not self.backend.active_repo_name.strip()
        ):
            return
        db_path = get_repertoire_db_path(
            self.backend.active_repo_name, self.backend.is_test
        )
        # Stop any previous build still running
        if hasattr(self, "_fen_index_thread") and self._fen_index_thread and self._fen_index_thread.isRunning():
            self._fen_index_thread.requestInterruption()
            self._fen_index_thread.wait()
        t = FenIndexBuilderThread(db_path)
        t.ready.connect(self._on_fen_index_ready)
        t.start()
        self._fen_index_thread = t

    def _on_fen_index_ready(self, fen_set, repo_adj, min_reach_cache=None):
        """Receive completed FEN index + repo adjacency from background thread."""
        self.backend._fen_index = fen_set
        self.backend._repo_adjacency = repo_adj
        if min_reach_cache:
            self.backend._min_reachable_level_cache = min_reach_cache
        if hasattr(self, "btn_deep_transpos"):
            self._update_deep_button_state()

    def _update_deep_button_state(self):
        """Sync the deep search button label and enabled-state with current BFS state."""
        index_ready = getattr(self.backend, "_fen_index", None) is not None
        empty_btn = getattr(self, "btn_empty_deep_transpos", None)
        if not index_ready:
            self.btn_deep_transpos.setEnabled(False)
            self.btn_deep_transpos.setIcon(get_audit_icon("search", 14, "#78716c"))
            self.btn_deep_transpos.setText(tr_ui("creator.transpos_btn_deep_indexing", "Index wird aufgebaut…"))
            self.btn_deep_transpos.setStyleSheet(self._hole_ghost_btn_style(radius=15))
            if empty_btn is not None:
                empty_btn.setEnabled(False)
            self.lbl_transpos_status.setText(tr_ui("creator.transpositions_indexing_status", "FEN-Index wird aufgebaut…"))
            self.lbl_transpos_status.setVisible(True)
            return

        if self.lbl_transpos_status.text() == tr_ui("creator.transpositions_indexing_status", "FEN-Index wird aufgebaut…"):
            self.lbl_transpos_status.setText("")
            self.lbl_transpos_status.setStyleSheet(f"color: {COLORS['light_text']}; font-size: {scale(12)}px; background: transparent; border: none;")
            self.lbl_transpos_status.setVisible(False)

        if self._bfs_running:
            depth = self._bfs_next_depth  # depth currently being searched
            self.btn_deep_transpos.setEnabled(True)
            self.btn_deep_transpos.setIcon(get_audit_icon("stop", 14, "#b91c1c"))
            self.btn_deep_transpos.setText(tr_ui("creator.transpos_btn_deep_stop", "Tiefe {depth} — Stoppen", depth=depth))
            self.btn_deep_transpos.setStyleSheet(self._hole_stop_btn_style(radius=15))
            if empty_btn is not None:
                empty_btn.setEnabled(True)
        elif self._bfs_start_fen is None:
            # Not yet started for this position
            self.btn_deep_transpos.setEnabled(True)
            self.btn_deep_transpos.setIcon(get_audit_icon("search", 14, "#5d4037"))
            self.btn_deep_transpos.setText(tr_ui("creator.transpos_btn_deep_clean", "Tiefensuche"))
            self.btn_deep_transpos.setStyleSheet(self._hole_ghost_btn_style(radius=15))
            if empty_btn is not None:
                empty_btn.setEnabled(True)
        else:
            # Completed at least one depth level
            next_d = self._bfs_next_depth
            self.btn_deep_transpos.setEnabled(True)
            self.btn_deep_transpos.setIcon(get_audit_icon("arrow_down", 14, "#5d4037"))
            self.btn_deep_transpos.setText(tr_ui("creator.transpos_btn_deep_next", "Tiefe {next_d} suchen", next_d=next_d))
            self.btn_deep_transpos.setStyleSheet(self._hole_ghost_btn_style(radius=15))
            if empty_btn is not None:
                empty_btn.setEnabled(True)

    def on_deep_transpos_button_clicked(self):
        """Handle deep search button: start, stop, or go one depth deeper."""
        if self._bfs_running:
            # Act as stop button
            if self._bfs_thread:
                self._bfs_thread.stop()
            if hasattr(self, "_path_quality_thread") and self._path_quality_thread:
                self._path_quality_thread.stop()
            self._bfs_running = False
            self._update_deep_button_state()
            self.lbl_transpos_status.setText(tr_ui("creator.transpositions_status_stopped", "Suche gestoppt."))
            self.lbl_transpos_status.setStyleSheet(
                f"background-color: rgba(0, 0, 0, 0.05); color: {COLORS['light_text']}; "
                f"font-size: {scale(12)}px; padding: {scale(3)}px {scale(10)}px; border-radius: {scale(10)}px; border: 1px solid rgba(0, 0, 0, 0.08);"
            )
            self.lbl_transpos_status.setVisible(True)
            return

        fen = self.board_widget.board.fen()
        if not fen:
            return
        if not getattr(self.backend, "_fen_index", None):
            return

        from opening_fenix.gui.dialogs.engine_setup_dialog import prompt_engine_if_missing
        ep = prompt_engine_if_missing(self, self.config)
        if not ep:
            return
        self.config["engine_path"] = ep

        # First click: reset start FEN and accumulated results
        if self._bfs_start_fen is None:
            self._bfs_start_fen = fen
            # We don't want to clear direct transpositions, only BFS ones
            rows_to_remove = []
            for row in range(self.table_transpositions.rowCount()):
                item = self.table_transpositions.item(row, 0)
                if item:
                    data = item.data(Qt.ItemDataRole.UserRole)
                    if data and isinstance(data, dict) and data.get("type") == "bfs":
                        rows_to_remove.append(row)
            for row in reversed(rows_to_remove):
                self.table_transpositions.removeRow(row)

        target_depth = self._bfs_next_depth
        self._bfs_running = True
        self._update_deep_button_state()
        self.lbl_transpos_status.setText(tr_ui("creator.transpositions_status_searching_to", "Suche bis Tiefe {target_depth}…", target_depth=target_depth))
        self.lbl_transpos_status.setVisible(True)

        t = BfsTranspositionThread(
            self._bfs_start_fen,
            self.backend._fen_index,
            target_depth,
            # Repo adjacency is used inside the thread to compute exclusions
            # with zero main-thread blocking
            repo_adjacency=getattr(self.backend, "_repo_adjacency", {}),
        )
        t.depth_complete.connect(self._on_bfs_depth_complete)
        t.progress_update.connect(self._on_bfs_progress)
        t.start()
        self._bfs_thread = t

    def _on_bfs_progress(self, depth):
        """Show progress as the BFS thread moves from one depth to another."""
        self.lbl_transpos_status.setText(tr_ui("creator.transpositions_status_searching", "Suche Tiefe {depth}…", depth=depth))
        self.lbl_transpos_status.setVisible(True)

    def _on_bfs_depth_complete(self, depth, raw_paths):
        """Called by BfsTranspositionThread ONLY when target_depth is finished."""
        self._bfs_running = False
        
        n = len(raw_paths)
        if n == 0:
            # We finished the FULL search up to target_depth and found nothing
            self.lbl_transpos_status.setText(tr_ui("creator.transpositions_no_transpos_found", "Keine Transpositionen bis Tiefe {depth} gefunden.", depth=depth))
            self.lbl_transpos_status.setVisible(True)
            # ONLY move to the next depth if everything was empty
            self._bfs_next_depth = depth + 1
            self._update_deep_button_state()
            return

        # If we found items, we keep the next_depth at the current successful depth + 1
        # so the next search starts "cleanly" from there
        self._bfs_next_depth = depth + 1
        self._update_deep_button_state()

        self.lbl_transpos_status.setText(
            tr_ui("creator.transpositions_depth_complete", "Tiefe {depth} fertig — {count} Pfad/Pfade gefunden. Qualität wird bewertet…", depth=depth, count=n)
        )
        self.lbl_transpos_status.setVisible(True)
        self._update_deep_button_state()

        ep = self.config.get("engine_path", "")
        if not ep or not os.path.exists(ep) or not raw_paths:
            # Show without classification
            self._populate_deep_table([
                {**p, "quality": "möglich", "quality_label": "🟡 Möglich"} for p in raw_paths
            ])
            return

        if hasattr(self, "_path_quality_thread") and self._path_quality_thread and self._path_quality_thread.isRunning():
            self._path_quality_thread.stop()
            self._path_quality_thread.wait(500)

        # Pre-populate table with unclassified paths to provide instant user feedback
        loading_paths = [{**p, "quality": "loading", "quality_label": "⏳ Laden..."} for p in raw_paths]
        self._populate_deep_table(loading_paths)
        self.lbl_transpos_status.setText(tr_ui("creator.transpositions_engine_loading", "Tiefe {depth} fertig — {count} Pfad/Pfade gefunden. Engine lädt (0 / {total})…", depth=depth, count=n, total=n))

        hash_val = min(resolve_engine_hash(self.config.get("engine_hash")), AUX_PATH_QUALITY_MAX_HASH_MB)
        pq = PathQualityEvalThread(
            raw_paths,
            self._bfs_start_fen,
            ep,
            threads_count=int(self.combo_threads.currentText()),
            hash_size=hash_val,
        )
        pq.progress.connect(self._on_path_quality_progress)
        pq.finished.connect(self._on_path_quality_ready)
        pq.start()
        self._path_quality_thread = pq

    def _on_path_quality_progress(self, current_pos, total_pos):
        """Update the progress label with current eval status."""
        self.lbl_transpos_status.setText(
            tr_ui("creator.transpositions_evaluating_paths", "Bewerte Pfade... {current} / {total} Zwischenstellungen analysiert.", current=current_pos, total=total_pos)
        )

    def _on_path_quality_ready(self, classified_paths):
        """Called by PathQualityEvalThread when classification is complete."""
        n_ok = sum(1 for p in classified_paths if p["quality"] == "möglich")
        n_err = len(classified_paths) - n_ok
        self.lbl_transpos_status.setText(
            tr_ui("creator.transpositions_summary_format", "✦ {count} Transposition(en): {possible} 🟡 Möglich, {errors} 🔴 mit Fehlern", count=len(classified_paths), possible=n_ok, errors=n_err)
        )
        self._populate_deep_table(classified_paths)

    # ── Click & Double-click handlers ────────────────────────────────────────────

    def on_transposition_clicked(self, item):
        tw = item.tableWidget() if hasattr(item, "tableWidget") else self.table_transpositions
        if not tw:
            return
        row = item.row()
        it0 = tw.item(row, 0)
        if not it0:
            return
        data = it0.data(Qt.ItemDataRole.UserRole)
        if data == "__separator__":
            return

        # Global row clicked -> navigate board to position and highlight move
        h_data = it0.data(Qt.ItemDataRole.UserRole + 10)
        if h_data and isinstance(h_data, dict):
            self.on_global_transposition_activated(it0)
            return

        if not data or not isinstance(data, dict):
            return

        move_uci = None
        if data.get("type") in ("direct", "outgoing"):
            move_uci = data.get("move_uci")
            if not move_uci and data.get("move_san"):
                try:
                    m = self.board_widget.board.parse_san(data["move_san"])
                    move_uci = m.uci()
                except Exception:
                    pass
        elif data.get("type") == "bfs":
            search_fen = data.get("search_fen")
            if search_fen:
                curr_fen_4 = " ".join(self.board_widget.board.fen().strip().split()[:4])
                target_fen_4 = " ".join(search_fen.strip().split()[:4])
                if curr_fen_4 != target_fen_4:
                    self.set_board_to_fen(search_fen)

            path_ucis = data.get("path_ucis", [])
            if path_ucis:
                move_uci = path_ucis[0]
            elif data.get("path_sans"):
                try:
                    m = self.board_widget.board.parse_san(data["path_sans"][0])
                    move_uci = m.uci()
                except Exception:
                    pass

        if move_uci and len(move_uci) >= 4:
            import chess
            try:
                self._transposition_highlight_fen = " ".join(self.board_widget.board.fen().strip().split()[:4])
                self._transposition_highlight_move = chess.Move.from_uci(move_uci[:4])
                self.board_widget.last_move = self._transposition_highlight_move
                self.board_widget.update()
            except Exception:
                pass

    def on_transposition_double_clicked(self, item):
        tw = item.tableWidget()
        if not tw:
            return
        it0 = tw.item(item.row(), 0)
        if not it0:
            return
        data = it0.data(Qt.ItemDataRole.UserRole)
        if data == "__separator__":
            return

        h_data = it0.data(Qt.ItemDataRole.UserRole + 10)
        if h_data and isinstance(h_data, dict):
            self.on_global_transposition_activated(it0)
            return

        if not data or not isinstance(data, dict):
            return

        m_type = data.get("type")

        if m_type == "direct" or m_type == "outgoing":
            # Play the single move and save it to the repertoire
            uci = data.get("move_uci")
            san = data.get("move_san")
            move = None
            if uci:
                try:
                    move = chess.Move.from_uci(uci)
                except Exception:
                    pass
            if not move and san:
                try:
                    move = self.board_widget.board.parse_san(san)
                except Exception:
                    pass
            if move and move in self.board_widget.board.legal_moves:
                self.on_board_move(move)

        elif m_type == "bfs":
            # Replay move sequence from the FEN when BFS was launched
            search_fen = data.get("search_fen") or self._bfs_start_fen
            ucis = data.get("path_ucis", [])
            sans = data.get("path_sans", [])

            if search_fen and (ucis or sans):
                self.save_current_details_now()
                self.set_board_to_fen(search_fen)

                steps = list(zip(ucis, sans)) if (ucis and sans and len(ucis) == len(sans)) else []
                if not steps and sans:
                    temp_b = chess.Board(search_fen)
                    for s in sans:
                        try:
                            m = temp_b.parse_san(s)
                            steps.append((m.uci(), s))
                            temp_b.push(m)
                        except Exception:
                            break
                elif not steps and ucis:
                    temp_b = chess.Board(search_fen)
                    for u in ucis:
                        try:
                            m = chess.Move.from_uci(u)
                            s = temp_b.san(m)
                            steps.append((u, s))
                            temp_b.push(m)
                        except Exception:
                            break

                added_fens = []
                for u, s in steps:
                    f_fen = self.board_widget.board.fen()
                    try:
                        m = chess.Move.from_uci(u)
                        if m in self.board_widget.board.legal_moves:
                            self.board_widget.board.push(m)
                            self.backend.add_move(f_fen, u, s)
                            if hasattr(self, "remove_resolved_hole_move"):
                                self.remove_resolved_hole_move(f_fen, u, s)
                            added_fens.append(self.board_widget.board.fen())
                        else:
                            break
                    except Exception:
                        break

                self.board_widget.update()
                self.play_sound("move")
                self.update_ui_from_fen()
                for fen_to_enrich in added_fens:
                    self.trigger_background_enrichment(fen_to_enrich)
            elif data.get("target_fen"):
                self.set_board_to_fen(data["target_fen"])

    # ── Level Suggestion & Addition for Transpositions ─────────────────────────

    def clear_transposition_caches(self, reset_min_reach: bool = True):
        """Clears all in-memory transposition level suggestion and target level caches."""
        if hasattr(self, "_transpos_suggestion_cache"):
            self._transpos_suggestion_cache.clear()
        if hasattr(self, "_target_level_cache"):
            self._target_level_cache.clear()
        if hasattr(self, "backend") and self.backend:
            if reset_min_reach:
                self.backend._min_reachable_level_cache = None
            self.backend._outgoing_transpositions_cache = {}

    def _preload_target_level_cache(self, target_fens):
        """Batch-preloads _target_level_cache for many target FENs in 1-2 SQL queries (eliminates N+1)."""
        if not self.backend or not self.backend.session or not target_fens:
            return
        if not hasattr(self, "_target_level_cache"):
            self._target_level_cache = {}
        missing = []
        seen = set()
        for tf in target_fens:
            if not tf:
                continue
            cf = " ".join(tf.strip().split()[:4])
            if cf and cf not in self._target_level_cache and cf not in seen:
                seen.add(cf)
                missing.append(cf)
        if not missing:
            return

        fen_to_id = {}
        for i in range(0, len(missing), 500):
            chunk = missing[i:i + 500]
            rows = self.backend.session.query(Position.id, Position.fen).filter(Position.fen.in_(chunk)).all()
            for pid, pfen in rows:
                if pfen:
                    fen_to_id[" ".join(pfen.strip().split()[:4])] = pid

        ids = list(set(fen_to_id.values()))
        out_min = {}
        in_min = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            for pid, min_lvl in (
                self.backend.session.query(Move.from_position_id, func.min(RepertoireMove.level))
                .join(RepertoireMove, RepertoireMove.move_id == Move.id)
                .filter(Move.from_position_id.in_(chunk), RepertoireMove.is_active == True)
                .group_by(Move.from_position_id)
                .all()
            ):
                out_min[pid] = min_lvl
            missing_out = [pid for pid in chunk if pid not in out_min]
            if missing_out:
                for pid, min_lvl in (
                    self.backend.session.query(Move.to_position_id, func.min(RepertoireMove.level))
                    .join(RepertoireMove, RepertoireMove.move_id == Move.id)
                    .filter(Move.to_position_id.in_(missing_out), RepertoireMove.is_active == True)
                    .group_by(Move.to_position_id)
                    .all()
                ):
                    in_min[pid] = min_lvl

        for cf in missing:
            pid = fen_to_id.get(cf)
            if pid is None:
                self._target_level_cache[cf] = None
            else:
                self._target_level_cache[cf] = out_min.get(pid, in_min.get(pid))

    def suggest_transposition_level(self, data: dict, min_reach_level: int = None):
        """
        Suggests an optimal repertoire level for a transposition based on:
        1. Reachable Level Hierarchy: filters out levels lower than the minimum level required to reach origin.
        2. Target Continuation Alignment: X_base = max(L_origin, L_target)
        3. Low Frequency Penalty: if opponent's move frequency < 5% from origin, suggest min(X_base + 1, L_max).
        Returns (suggested_order, reason_string).
        """
        if not self.backend or not self.backend.session:
            return 1, ""

        levels = self.backend.get_repertoire_levels()
        if not levels:
            return 1, ""

        # 1. Determine origin FEN and target FEN
        origin_fen = data.get("search_fen") or (self.board_widget.board.fen() if hasattr(self, "board_widget") and self.board_widget else None)
        target_fen = data.get("target_fen")

        clean_origin = " ".join(origin_fen.strip().split()[:4]) if origin_fen else None
        clean_target = " ".join(target_fen.strip().split()[:4]) if target_fen else None

        first_uci = None
        first_san = None
        if data.get("type") == "direct" or "move_uci" in data:
            first_uci = data.get("move_uci")
            first_san = data.get("move_san")
        elif "path_ucis" in data and data["path_ucis"]:
            first_uci = data["path_ucis"][0]
            if "path_sans" in data and data["path_sans"]:
                first_san = data["path_sans"][0]

        cache_key = (clean_origin, clean_target, first_uci)
        if hasattr(self, "_transpos_suggestion_cache") and cache_key in self._transpos_suggestion_cache:
            return self._transpos_suggestion_cache[cache_key]

        # Determine minimum level required to reach the origin position
        if min_reach_level is None:
            min_reach_level = self.backend.get_position_min_reachable_level(origin_fen) if origin_fen else 1

        available_levels = [lvl for lvl in levels if lvl.get("order", 1) >= min_reach_level]
        if not available_levels:
            available_levels = sorted(levels, key=lambda x: x.get("order", 1))

        levels_sorted = sorted(available_levels, key=lambda x: x.get("order", 1))
        min_level = levels_sorted[0]["order"]
        max_level = levels_sorted[-1]["order"]

        # 2. Determine L_origin (incoming level to origin position)
        l_origin = min_reach_level

        # 3. Determine L_target (outgoing continuations from target position)
        l_target = None
        if clean_target:
            if not hasattr(self, "_target_level_cache"):
                self._target_level_cache = {}
            if clean_target in self._target_level_cache:
                l_target = self._target_level_cache[clean_target]
            else:
                target_pos = self.backend._get_pos_by_fen(clean_target)
                if target_pos:
                    # First check outgoing moves from target position
                    target_levels = [
                        rm.level for rm in self.backend.session.query(RepertoireMove.level)
                        .join(Move, RepertoireMove.move_id == Move.id)
                        .filter(Move.from_position_id == target_pos.id, RepertoireMove.is_active == True)
                        .all()
                    ]
                    if target_levels:
                        l_target = min(target_levels)
                    else:
                        # Fallback to incoming moves to target position
                        target_in_levels = [
                            rm.level for rm in self.backend.session.query(RepertoireMove.level)
                            .join(Move, RepertoireMove.move_id == Move.id)
                            .filter(Move.to_position_id == target_pos.id, RepertoireMove.is_active == True)
                            .all()
                        ]
                        if target_in_levels:
                            l_target = min(target_in_levels)
                self._target_level_cache[clean_target] = l_target

        # 4. Compute Base Level
        if l_target is not None and l_origin is not None:
            x_base = max(l_origin, l_target)
        elif l_target is not None:
            x_base = l_target
        elif l_origin is not None:
            x_base = l_origin
        else:
            x_base = min_level

        x_base = max(min_level, min(x_base, max_level))

        # 5. Check Frequency of first move (< 5% check)
        # Note: 5% frequency penalty is only active when considering Level 1 (x_base == 1)
        is_low_freq = False
        if x_base == 1:
            pos_prio_val = data.get("pos_prio")
            if pos_prio_val is not None:
                if pos_prio_val < 0.05:
                    is_low_freq = True
            elif first_uci and clean_origin:
                castling_aliases = {
                    'e1g1': 'e1h1', 'e1h1': 'e1g1',
                    'e1c1': 'e1a1', 'e1a1': 'e1c1',
                    'e8g8': 'e8h8', 'e8h8': 'e8g8',
                    'e8c8': 'e8a8', 'e8a8': 'e8c8'
                }
                alt_first_uci = castling_aliases.get(first_uci) if first_uci else None
                try:
                    ld_list = self.backend.session.query(LichessData).filter_by(fen=clean_origin).all()
                    if ld_list:
                        total_pos_games = 0
                        move_games = 0
                        for ld in ld_list:
                            if ld.moves_json:
                                m_dict = json.loads(ld.moves_json)
                                for u, st in m_dict.items():
                                    if isinstance(st, dict):
                                        w = st.get('white', 0)
                                        d = st.get('draws', 0)
                                        b = st.get('black', 0)
                                        tot = st.get('total', w + d + b)
                                        total_pos_games += tot
                                        m_san = st.get('san')
                                        if u == first_uci or (alt_first_uci and u == alt_first_uci) or (first_san and m_san and m_san == first_san):
                                            move_games += tot
                        if total_pos_games >= 20:
                            freq = move_games / total_pos_games
                            if freq < 0.05:
                                is_low_freq = True
                except Exception:
                    pass

        # 6. Final Suggested Level & Reason
        if is_low_freq:
            x_suggested = min(x_base + 1, max_level)
            reason = tr_ui("creator.transpositions_reason_low_freq", "Schließt an Level {base_level} an, aber Häufigkeit < 5% → Level {level}", base_level=x_base, level=x_suggested)
        else:
            x_suggested = x_base
            if l_target is not None and (l_origin is None or l_target >= l_origin):
                reason = tr_ui("creator.transpositions_reason_target_match", "Schließt an Level {level} Züge in der Zielstellung an", level=x_suggested)
            elif l_origin is not None:
                reason = tr_ui("creator.transpositions_reason_origin_match", "Entspricht Level {level} der Ausgangsstellung", level=x_suggested)
            else:
                reason = tr_ui("creator.transpositions_reason_target_match", "Schließt an Level {level} Züge in der Zielstellung an", level=x_suggested)

        if not hasattr(self, "_transpos_suggestion_cache"):
            self._transpos_suggestion_cache = {}
        self._transpos_suggestion_cache[cache_key] = (x_suggested, reason)
        return x_suggested, reason

    def add_transposition_to_level(self, data: dict, level_order: int):
        """Adds transposition move(s) to the given repertoire level and removes transposition markers."""
        if not data or not self.backend:
            return

        m_type = data.get("type")
        move_label = ""
        origin_fen = data.get("search_fen") or data.get("fen") or (self.board_widget.board.fen() if hasattr(self, "board_widget") and self.board_widget else "")
        added_fens = []

        if m_type == "direct" or ("move_uci" in data and "path_ucis" not in data):
            uci = data.get("move_uci")
            san = data.get("move_san")
            if not san and uci and origin_fen:
                try:
                    b = chess.Board(origin_fen)
                    m = chess.Move.from_uci(uci)
                    san = b.san(m)
                except Exception:
                    san = uci
            if origin_fen and uci:
                self.backend.add_move(origin_fen, uci, san or uci, level_order=level_order)
                if hasattr(self, "remove_resolved_hole_move"):
                    self.remove_resolved_hole_move(origin_fen, uci, san or uci)
                move_label = san or uci
                target = data.get("target_fen")
                if not target:
                    try:
                        b = chess.Board(origin_fen)
                        m = chess.Move.from_uci(uci)
                        if m in b.legal_moves:
                            b.push(m)
                            target = b.fen()
                    except Exception:
                        pass
                if target:
                    added_fens.append(target)

        elif m_type == "bfs" or "path_ucis" in data:
            search_fen = data.get("search_fen") or data.get("fen") or getattr(self, "_bfs_start_fen", None) or origin_fen
            path_ucis = data.get("path_ucis", [])
            path_sans = data.get("path_sans", [])

            if search_fen and (path_ucis or path_sans):
                temp_b = chess.Board(search_fen)
                steps = []
                if path_ucis and path_sans and len(path_ucis) == len(path_sans):
                    steps = list(zip(path_ucis, path_sans))
                elif path_sans:
                    for s in path_sans:
                        try:
                            m = temp_b.parse_san(s)
                            steps.append((m.uci(), s))
                            temp_b.push(m)
                        except Exception:
                            break
                    temp_b = chess.Board(search_fen)
                elif path_ucis:
                    for u in path_ucis:
                        try:
                            m = chess.Move.from_uci(u)
                            s = temp_b.san(m)
                            steps.append((u, s))
                            temp_b.push(m)
                        except Exception:
                            break
                    temp_b = chess.Board(search_fen)

                bulk_steps = []
                for u, s in steps:
                    curr_fen = temp_b.fen()
                    try:
                        m = chess.Move.from_uci(u)
                        if m in temp_b.legal_moves:
                            bulk_steps.append((curr_fen, u, s, level_order))
                            temp_b.push(m)
                            added_fens.append(temp_b.fen())
                        else:
                            break
                    except Exception:
                        break
                if bulk_steps:
                    if hasattr(self.backend, "add_moves_bulk"):
                        self.backend.add_moves_bulk(bulk_steps)
                    else:
                        for curr_fen, u, s, lo in bulk_steps:
                            self.backend.add_move(curr_fen, u, s, level_order=lo)
                            if hasattr(self, "remove_resolved_hole_move"):
                                self.remove_resolved_hole_move(curr_fen, u, s)

                move_label = " ".join(path_sans) if path_sans else " ".join(path_ucis)

        # Clear preset transposition and remove marker
        self._preset_transposition = None

        # Remove matching transposition from table_holes if open / present
        if hasattr(self, "table_holes") and self.table_holes:
            rows_to_del = []
            clean_orig = " ".join(origin_fen.strip().split()[:4]) if origin_fen else ""
            for r in range(self.table_holes.rowCount()):
                it0 = self.table_holes.item(r, 0)
                if it0:
                    h_fen = it0.data(Qt.ItemDataRole.UserRole)
                    h_data = it0.data(Qt.ItemDataRole.UserRole + 10)
                    if h_fen and clean_orig and " ".join(h_fen.strip().split()[:4]) == clean_orig:
                        if h_data and isinstance(h_data, dict):
                            if h_data.get("target_fen") == data.get("target_fen") or h_data.get("move_san") == move_label:
                                rows_to_del.append(r)
            for r in reversed(rows_to_del):
                self.table_holes.removeRow(r)

        # Remove matching transposition from global results if present
        clean_orig = " ".join(origin_fen.strip().split()[:4]) if origin_fen else ""
        if hasattr(self, "_global_transpos_results") and self._global_transpos_results:
            self._global_transpos_results = [
                h for h in self._global_transpos_results
                if not (
                    clean_orig and " ".join(h.get("fen", "").strip().split()[:4]) == clean_orig
                    and (h.get("target_fen") == data.get("target_fen") or h.get("move_san") == move_label)
                )
            ]
        self._save_cached_transpositions(getattr(self, "_global_transpos_results", []), merge=False, validate=False)

        # Remove matching transposition from table_global_transpositions if present
        if hasattr(self, "table_global_transpositions") and self.table_global_transpositions:
            rows_to_del = []
            for r in range(self.table_global_transpositions.rowCount()):
                it0 = self.table_global_transpositions.item(r, 0)
                if it0:
                    h_fen = it0.data(Qt.ItemDataRole.UserRole)
                    h_data = it0.data(Qt.ItemDataRole.UserRole + 10)
                    if isinstance(h_fen, str) and clean_orig and " ".join(h_fen.strip().split()[:4]) == clean_orig:
                        if h_data and isinstance(h_data, dict):
                            if h_data.get("target_fen") == data.get("target_fen") or h_data.get("move_san") == move_label:
                                rows_to_del.append(r)
            for r in reversed(rows_to_del):
                self.table_global_transpositions.removeRow(r)

            # Update separator text or remove if no more global items
            sep_row = self._find_transpos_separator_row()
            if sep_row != -1:
                g_count = len(getattr(self, "_global_transpos_results", []))
                if g_count == 0:
                    self.table_transpositions.removeRow(sep_row)
                else:
                    sep_text = tr_ui(
                        "creator.transpositions_global_separator",
                        f"Gesamtes Repertoire ({g_count} Überleitungen gefunden)",
                        count=g_count
                    )
                    it_sep = self.table_transpositions.item(sep_row, 0)
                    if it_sep:
                        it_sep.setText(sep_text)

            self._adjust_transposition_table_columns()

        # Invalidate transposition caches
        self.clear_transposition_caches()

        # Feedback & UI updates
        self.play_sound("move")
        self.update_ui_from_fen()

        # Trigger background enrichment (Lichess data + light engine analysis)
        # for all added positions (intermediate & target)
        for fen_to_enrich in added_fens:
            self.trigger_background_enrichment(fen_to_enrich)

        lvl_name = f"Level {level_order}"
        for lvl in self.backend.get_repertoire_levels():
            if lvl.get("order") == level_order:
                lvl_name = lvl.get("name", lvl_name)
                break

        if hasattr(self, "lbl_transpos_status"):
            self.lbl_transpos_status.setText(
                tr_ui("creator.transpositions_added_success", "✓ {move} zu Level {level} hinzugefügt.", move=move_label, level=f"{level_order} ({lvl_name})")
            )
            self.lbl_transpos_status.setVisible(True)

    def add_all_1move_transpositions(self):
        """Adds all 1-move transpositions across the repertoire to their recommended levels."""
        if not self.backend or not self.backend.active_repo_name or not self.backend.session:
            QMessageBox.warning(self, tr_ui("creator.dlg_error", "Fehler"), tr_ui("creator.msg_load_repo_first", "Bitte lade zuerst ein Repertoire."))
            return

        if hasattr(self, "global_transpos_thread") and self.global_transpos_thread and self.global_transpos_thread.isRunning():
            QMessageBox.information(
                self,
                tr_ui("creator.transpos_title", "Überleitungen"),
                tr_ui("creator.transpositions_scan_running_wait", "Bitte warte, bis der aktuelle Scan abgeschlossen ist, oder stoppe ihn zuerst.")
            )
            return

        # 1. Collect candidate 1-move transpositions
        # Prefer already-scanned global results, then visible local outgoing 1-move items, else on-demand 1-move scan
        candidates = []
        if hasattr(self, "_global_transpos_results") and self._global_transpos_results:
            candidates = [dict(h) for h in self._global_transpos_results if h.get("depth", 1) == 1]
        elif hasattr(self, "_current_outgoing_items") and self._current_outgoing_items:
            curr_fen = self.board_widget.board.fen() if (hasattr(self, "board_widget") and self.board_widget) else ""
            for it in self._current_outgoing_items:
                c = dict(it)
                if not c.get("search_fen") and not c.get("fen") and curr_fen:
                    c["search_fen"] = curr_fen
                candidates.append(c)

        if not candidates:
            elo = self.combo_lichess_cat.currentText() if hasattr(self, "combo_lichess_cat") else "high"
            from opening_fenix.core.services.hole_finder_service import find_repertoire_transpositions
            candidates = find_repertoire_transpositions(self.backend.session, elo_range=elo, only_1move=True)

        # Preload target level cache in 1-2 SQL queries before computing suggestions (no N+1)
        self._preload_target_level_cache([c.get("target_fen") for c in candidates if c.get("target_fen")])

        # Filter candidates and compute suggested level for each
        items_to_add = []
        seen_keys = set()
        level_counts = collections.defaultdict(int)

        for c in candidates:
            orig_fen = c.get("search_fen") or c.get("fen")
            if not orig_fen:
                continue
            clean_orig = " ".join(orig_fen.strip().split()[:4])
            c_copy = dict(c)
            c_copy["search_fen"] = orig_fen

            uci = c.get("move_uci") or (c.get("path_ucis", [None])[0] if c.get("path_ucis") else None)
            san = c.get("move_san") or (c.get("path_sans", [None])[0] if c.get("path_sans") else None)
            if not uci:
                continue

            dedup_key = (clean_orig, uci)
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            sugg_lvl, sugg_reason = self.suggest_transposition_level(c_copy)
            items_to_add.append((c_copy, sugg_lvl, uci, san))
            level_counts[sugg_lvl] += 1

        if not items_to_add:
            if hasattr(self, "lbl_transpos_status"):
                self.lbl_transpos_status.setText(tr_ui("creator.transpos_status_none_found", "Keine neuen 1-Zug-Überleitungen gefunden."))
                self.lbl_transpos_status.setVisible(True)
            QMessageBox.information(
                self,
                tr_ui("creator.transpos_dlg_add_all_title", "1-Zug-Überleitungen übernehmen"),
                tr_ui("creator.transpos_status_none_found", "Keine neuen 1-Zug-Überleitungen gefunden.")
            )
            return

        # 2. Build breakdown summary for the confirmation dialog
        levels_meta = {lvl.get("order"): lvl.get("name", f"Level {lvl.get('order')}") for lvl in self.backend.get_repertoire_levels()}
        breakdown_lines = []
        for lvl_order in sorted(level_counts.keys()):
            lvl_name = levels_meta.get(lvl_order, f"Level {lvl_order}")
            cnt = level_counts[lvl_order]
            breakdown_lines.append(f"• {lvl_name} (Level {lvl_order}): {cnt}")
        breakdown_str = "\n".join(breakdown_lines)

        confirm_msg = tr_ui(
            "creator.transpos_dlg_add_all_msg",
            "{count} 1-Zug-Überleitung(en) gefunden:\n\n{breakdown}\n\nMöchtest du diese Züge zu ihren empfohlenen Levels hinzufügen?",
            count=len(items_to_add),
            breakdown=breakdown_str
        )

        reply = QMessageBox.question(
            self,
            tr_ui("creator.transpos_dlg_add_all_title", "1-Zug-Überleitungen übernehmen"),
            confirm_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        # 3. Add all moves to the repertoire in a single bulk transaction
        existing_fens = set()
        if getattr(self.backend, "_fen_index", None) is not None:
            existing_fens = set(self.backend._fen_index)
        else:
            existing_fens = {
                " ".join(r[0].split()[:4])
                for r in self.backend.session.query(Position.fen).all()
                if r[0]
            }

        added_count = 0
        added_fens = []
        added_pairs = set()
        bulk_items = []

        for c_copy, lvl_order, uci, san in items_to_add:
            orig_fen = c_copy.get("search_fen") or c_copy.get("fen")
            clean_orig = " ".join(orig_fen.strip().split()[:4])

            if not san and uci and orig_fen:
                try:
                    b = chess.Board(orig_fen)
                    m = chess.Move.from_uci(uci)
                    san = b.san(m)
                except Exception:
                    san = uci

            bulk_items.append((orig_fen, uci, san or uci, lvl_order))
            added_count += 1
            added_pairs.add((clean_orig, uci))
            if san:
                added_pairs.add((clean_orig, san))

            target_fen = c_copy.get("target_fen")
            if not target_fen:
                try:
                    b = chess.Board(orig_fen)
                    m = chess.Move.from_uci(uci)
                    if m in b.legal_moves:
                        b.push(m)
                        target_fen = b.fen()
                except Exception:
                    pass
            if target_fen:
                clean_target = " ".join(target_fen.strip().split()[:4])
                # Skip redundant enrichment for target positions already in the repertoire
                if clean_target not in existing_fens:
                    added_fens.append(target_fen)

        if bulk_items:
            if hasattr(self.backend, "add_moves_bulk"):
                self.backend.add_moves_bulk(bulk_items)
            else:
                for orig_fen, uci, san_val, lvl_order in bulk_items:
                    self.backend.add_move(orig_fen, uci, san_val, level_order=lvl_order)
                    if hasattr(self, "remove_resolved_hole_move"):
                        self.remove_resolved_hole_move(orig_fen, uci, san_val)

        # 4. Clean up UI and global results
        if hasattr(self, "_global_transpos_results") and self._global_transpos_results:
            def was_added(h):
                h_fen = " ".join((h.get("search_fen") or h.get("fen") or "").strip().split()[:4])
                h_uci = (h.get("path_ucis", [None])[0] if h.get("path_ucis") else None) or h.get("move_uci")
                h_san = h.get("move_san")
                return (h_fen, h_uci) in added_pairs or (h_fen, h_san) in added_pairs

            self._global_transpos_results = [h for h in self._global_transpos_results if not was_added(h)]
            self._save_cached_transpositions(self._global_transpos_results, merge=False, validate=False)

        # Clear suggestion cache (keep min reachable level cache warm)
        self.clear_transposition_caches(reset_min_reach=False)

        # Refresh UI once (update_ui_from_fen refreshes transpositions table unless absent)
        curr_fen = self.board_widget.board.fen() if hasattr(self, "board_widget") and self.board_widget else None
        if curr_fen:
            self._current_outgoing_items = self.backend.find_outgoing_transpositions(curr_fen) or []
            self._current_bfs_items = []
        self._render_transpositions_table(rebuild_global=True)

        self.play_sound("move")
        self.update_ui_from_fen()

        for fen_to_enrich in added_fens:
            self.trigger_background_enrichment(fen_to_enrich)

        success_msg = tr_ui(
            "creator.transpos_status_added_all",
            f"✓ {added_count} 1-Zug-Überleitung(en) zu empfohlenen Levels hinzugefügt.",
            count=added_count
        )
        if hasattr(self, "lbl_transpos_status"):
            self.lbl_transpos_status.setText(success_msg)
            self.lbl_transpos_status.setVisible(True)

    def _adjust_transposition_table_columns(self):
        """Ensures all columns in the transpositions table have optimal sizing without clipping."""
        # Determine if any multi-move (depth > 1) transpositions are present
        has_deep = False
        for r in range(self.table_transpositions.rowCount()):
            it0 = self.table_transpositions.item(r, 0)
            if it0:
                d = it0.data(Qt.ItemDataRole.UserRole)
                if d and isinstance(d, dict) and (d.get("depth", 1) > 1 or d.get("type") == "bfs"):
                    has_deep = True
                    break
                h = it0.data(Qt.ItemDataRole.UserRole + 10)
                if h and isinstance(h, dict) and h.get("depth", 1) > 1:
                    has_deep = True
                    break

        self.table_transpositions.setColumnHidden(3, not has_deep)
        if has_deep:
            self.table_transpositions.resizeColumnToContents(3)

        self.table_transpositions.resizeColumnToContents(1)
        self.table_transpositions.resizeColumnToContents(2)

        levels = self.backend.get_repertoire_levels() if self.backend else []
        levels_count = max(1, len(levels))
        
        # Check actual cell widget sizes if populated
        max_cell_w = 0
        for r in range(min(15, self.table_transpositions.rowCount())):
            w = self.table_transpositions.cellWidget(r, 4)
            if w:
                max_cell_w = max(max_cell_w, w.sizeHint().width())

        if max_cell_w > 0:
            needed_buttons_w = max_cell_w + scale(10)
        else:
            # Compact formula for split level pill: primary (~62px) + dropdown (~22px) + margins
            needed_buttons_w = scale(92) if levels_count > 1 else scale(66)

        hdr_item = self.table_transpositions.horizontalHeaderItem(4)
        hdr_text = hdr_item.text() if hdr_item else "Zu Level"
        hdr_w = self.table_transpositions.fontMetrics().horizontalAdvance(hdr_text) + scale(18)

        final_w = max(needed_buttons_w, hdr_w)
        self.table_transpositions.setColumnWidth(4, int(final_w))

    def _create_transposition_level_cell(self, data: dict) -> QWidget:
        """Creates a compact split pill button: one-click suggested level plus dropdown for other reachable levels."""
        container = QWidget()
        container.setAutoFillBackground(False)
        layout = QHBoxLayout(container)
        layout.setContentsMargins(scale(2), scale(1), scale(2), scale(1))
        layout.setSpacing(0)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        origin_fen = data.get("search_fen") or (self.board_widget.board.fen() if hasattr(self, "board_widget") and self.board_widget else None)
        min_reach_level = self.backend.get_position_min_reachable_level(origin_fen) if (self.backend and origin_fen) else 1

        levels = self.backend.get_repertoire_levels() if self.backend else []
        if not levels:
            levels = [{"name": "Level 1", "order": 1}]

        # Filter out levels lower than min_reach_level (cannot reach position in those levels)
        available_levels = sorted(
            [lvl for lvl in levels if lvl.get("order", 1) >= min_reach_level],
            key=lambda x: x.get("order", 1),
        )
        if not available_levels:
            available_levels = sorted(levels, key=lambda x: x.get("order", 1))

        suggested_order, suggested_reason = self.suggest_transposition_level(data, min_reach_level=min_reach_level)
        suggested_lvl = next(
            (lvl for lvl in available_levels if lvl.get("order", 1) == suggested_order),
            available_levels[0],
        )
        primary_order = suggested_lvl.get("order", 1)
        primary_name = suggested_lvl.get("name", f"Level {primary_order}")

        has_menu = len(available_levels) > 1
        btn_h = scale(24)
        rad = max(6, scale(12))

        primary_btn = QPushButton(f"★ L{primary_order}")
        primary_btn.setFixedHeight(btn_h)
        primary_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        primary_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        primary_btn.setToolTip(
            tr_ui(
                "creator.transpositions_tooltip_suggested",
                "Empfohlen: Level {order} ({name}) — {reason}",
                order=primary_order,
                name=primary_name,
                reason=suggested_reason,
            )
        )
        if has_menu:
            primary_radius_css = (
                f"border-top-left-radius: {rad}px; border-bottom-left-radius: {rad}px; "
                f"border-top-right-radius: 0px; border-bottom-right-radius: 0px;"
            )
            primary_border_right = "border-right: 1px solid rgba(217, 119, 6, 0.28);"
        else:
            primary_radius_css = f"border-radius: {rad}px;"
            primary_border_right = ""

        primary_btn.setStyleSheet(
            f"""
            QPushButton {{
                background-color: rgba(245, 158, 11, 0.18);
                color: #92400e;
                font-weight: 700;
                font-size: {scale(11)}px;
                {primary_radius_css}
                padding: 0 {scale(10)}px;
                border: 1px solid rgba(217, 119, 6, 0.42);
                {primary_border_right}
            }}
            QPushButton:hover {{
                background-color: rgba(245, 158, 11, 0.28);
                border-color: rgba(217, 119, 6, 0.65);
            }}
            QPushButton:pressed {{
                background-color: rgba(217, 119, 6, 0.34);
            }}
            {get_tooltip_style()}
            """
        )
        primary_min_w = primary_btn.fontMetrics().horizontalAdvance(primary_btn.text()) + scale(22)
        primary_btn.setMinimumWidth(primary_min_w)
        primary_btn.clicked.connect(lambda checked, d=data, o=primary_order: self.add_transposition_to_level(d, o))
        layout.addWidget(primary_btn)

        if has_menu:
            drop_btn = QPushButton("▾")
            drop_btn.setFixedSize(scale(22), btn_h)
            drop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            drop_btn.setToolTip(
                tr_ui("creator.transpositions_tooltip_other_levels", "Anderes Level wählen")
            )
            drop_btn.setStyleSheet(
                f"""
                QPushButton {{
                    background-color: rgba(245, 158, 11, 0.14);
                    color: #92400e;
                    font-weight: 700;
                    font-size: {scale(11)}px;
                    border-top-left-radius: 0px;
                    border-bottom-left-radius: 0px;
                    border-top-right-radius: {rad}px;
                    border-bottom-right-radius: {rad}px;
                    padding: 0px;
                    border: 1px solid rgba(217, 119, 6, 0.42);
                    border-left: none;
                }}
                QPushButton:hover {{
                    background-color: rgba(245, 158, 11, 0.28);
                    border-color: rgba(217, 119, 6, 0.65);
                }}
                QPushButton:pressed {{
                    background-color: rgba(217, 119, 6, 0.34);
                }}
                {get_tooltip_style()}
                """
            )

            def _open_level_menu(_checked=False, anchor=drop_btn, d=data, lvls=available_levels, rec_order=primary_order):
                menu = QMenu(anchor)
                menu.setStyleSheet(f"""
                    QMenu {{
                        background-color: #ffffff;
                        border: 1px solid rgba(62, 39, 35, 0.16);
                        border-radius: {scale(8)}px;
                        padding: {scale(4)}px;
                        color: {COLORS['brown_text']};
                        font-size: {scale(12)}px;
                    }}
                    QMenu::item {{
                        padding: {scale(5)}px {scale(12)}px;
                        border-radius: {scale(5)}px;
                    }}
                    QMenu::item:selected {{
                        background-color: {COLORS['selection_soft_bg']};
                        color: {COLORS['selection_soft_text']};
                    }}
                """)
                for lvl in lvls:
                    order = lvl.get("order", 1)
                    name = lvl.get("name", f"Level {order}")
                    prefix = "★ " if order == rec_order else "   "
                    action = menu.addAction(f"{prefix}L{order} — {name}")
                    action.triggered.connect(lambda _c=False, dd=d, oo=order: self.add_transposition_to_level(dd, oo))
                menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height() + scale(2))))

            drop_btn.clicked.connect(_open_level_menu)
            layout.addWidget(drop_btn)

        btn_ignore = QPushButton()
        btn_ignore.setIcon(get_audit_icon("close", 12))
        btn_ignore.setIconSize(QSize(scale(12), scale(12)))
        btn_ignore.setFixedSize(scale(22), scale(22))
        btn_ignore.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ignore.setToolTip(tr_ui("creator.hole_inline_ignore_tooltip", "Diese Stellung ignorieren"))
        btn_ignore.setStyleSheet(self._hole_inline_ignore_btn_style())
        btn_ignore.clicked.connect(lambda _c=False, d=data: self.exempt_transposition_row(d))
        layout.addWidget(btn_ignore)

        return container

    def on_transposition_context_menu(self, pos):
        """Shows a context menu when right-clicking on a transposition row."""
        item = self.table_transpositions.itemAt(pos)
        if not item:
            return
        row = item.row()
        it0 = self.table_transpositions.item(row, 0)
        if not it0:
            return
        data = it0.data(Qt.ItemDataRole.UserRole)
        if not data or not isinstance(data, dict) or data.get("type") not in ("direct", "bfs"):
            return

        origin_fen = data.get("search_fen") or (self.board_widget.board.fen() if hasattr(self, "board_widget") and self.board_widget else None)
        min_reach_level = self.backend.get_position_min_reachable_level(origin_fen) if (self.backend and origin_fen) else 1

        menu = QMenu(self)
        levels = self.backend.get_repertoire_levels() if self.backend else []
        if not levels:
            levels = [{"name": "Level 1", "order": 1}]

        available_levels = [lvl for lvl in levels if lvl.get("order", 1) >= min_reach_level]
        if not available_levels:
            available_levels = levels

        suggested_order, _ = self.suggest_transposition_level(data)

        for lvl in sorted(available_levels, key=lambda x: x.get("order", 1)):
            order = lvl.get("order", 1)
            name = lvl.get("name", f"Level {order}")
            if order == suggested_order:
                title = tr_ui(
                    "creator.transpositions_ctx_add_level_suggested",
                    "⭐ Zu {name} (Level {order}) hinzufügen (Empfohlen)",
                    name=name,
                    order=order,
                )
            else:
                title = tr_ui(
                    "creator.transpositions_ctx_add_level",
                    "Zu {name} (Level {order}) hinzufügen",
                    name=name,
                    order=order,
                )
            act = menu.addAction(title)
            act.triggered.connect(lambda checked, d=data, o=order: self.add_transposition_to_level(d, o))

        menu.exec(self.table_transpositions.viewport().mapToGlobal(pos))

    def _on_transpos_depth_changed(self, text):
        if text and text.isdigit():
            self.config["transposition_depth"] = text
            self.save_config()

    def run_global_transpos_scan(self):
        if not self.backend or not self.backend.active_repo_name:
            QMessageBox.warning(
                self,
                tr_ui("creator.dlg_error", "Error"),
                tr_ui("creator.msg_load_repo_first", "Please load a repertoire first."),
            )
            return

        if hasattr(self, "global_transpos_thread") and self.global_transpos_thread and self.global_transpos_thread.isRunning():
            if hasattr(self, "_global_transpos_batch_timer"):
                self._global_transpos_batch_timer.stop()
            self._flush_pending_global_transpositions(flush_all=True)
            self.global_transpos_thread.stop()
            self.global_transpos_thread.wait(500)
            self.global_transpos_thread = None
            self.btn_global_transpos_scan.setText(tr_ui("creator.transpos_btn_scan_clean", "Alles scannen"))
            self.btn_global_transpos_scan.setIcon(get_audit_icon("globe", 13, "#5d4037"))
            self.btn_global_transpos_scan.setStyleSheet(re.sub(r"font-size:\s*\d+px;", "", self._hole_ghost_btn_style(radius=14)) + f"\nQPushButton {{ padding: 0 {scale(10)}px; }}")
            self.btn_global_transpos_scan.setEnabled(True)
            self.lbl_global_transpos_status.setText(tr_ui("creator.transpositions_status_stopped", "Scan gestoppt."))
            self.lbl_global_transpos_status.setStyleSheet(
                f"background-color: rgba(0, 0, 0, 0.05); color: {COLORS['light_text']}; "
                f"font-size: {scale(12)}px; padding: {scale(3)}px {scale(10)}px; border-radius: {scale(10)}px; border: 1px solid rgba(0, 0, 0, 0.08);"
            )
            self.lbl_global_transpos_status.setVisible(True)
            return

        depth_val = 25
        if hasattr(self, "combo_transpos_depth"):
            try:
                depth_val = int(self.combo_transpos_depth.currentText())
            except Exception:
                depth_val = 25

        self.btn_global_transpos_scan.setText(tr_ui("creator.scanning", "Scannend..."))
        self.btn_global_transpos_scan.setIcon(get_audit_icon("stop", 14, "#b91c1c"))
        self.btn_global_transpos_scan.setStyleSheet(self._hole_stop_btn_style(radius=15))
        self.lbl_global_transpos_status.setText(
            tr_ui("creator.transpositions_scan_running_depth", f"Scan läuft... (Tiefe {depth_val})", depth=depth_val)
        )
        self.lbl_global_transpos_status.setStyleSheet(
            f"background-color: rgba(0, 0, 0, 0.05); color: #555555; "
            f"font-weight: bold; font-size: {scale(12)}px; padding: {scale(3)}px {scale(10)}px; border-radius: {scale(10)}px; border: 1px solid rgba(0, 0, 0, 0.14);"
        )
        self.lbl_global_transpos_status.setVisible(True)
        if hasattr(self, "_global_transpos_batch_timer"):
            self._global_transpos_batch_timer.stop()
        self._pending_global_transpos = []
        self._global_transpos_results = []
        self.clear_transposition_caches(reset_min_reach=False)
        self._render_transpositions_table()

        elo = self.combo_lichess_cat.currentText() if hasattr(self, "combo_lichess_cat") else "high"
        ep = self.config.get("engine_path", "")
        threads = int(self.combo_threads.currentText()) if hasattr(self, "combo_threads") else 1
        btn_unadded = getattr(self, "btn_show_unadded", None) or getattr(self, "btn_recheck_unadded", None)
        recheck = btn_unadded.isChecked() if btn_unadded else bool(self.config.get("transpos_recheck_unadded", False))

        hash_val = resolve_engine_hash(self.config.get("engine_hash"))
        self.global_transpos_thread = HoleFinderThread(
            self.backend.active_repo_name,
            self.backend.is_test,
            threshold=1.0,
            elo_range=elo,
            mode="transpositions",
            engine_path=ep,
            threads_count=threads,
            depth=depth_val,
            recheck_unadded=recheck,
            hash_size=hash_val,
        )
        self.global_transpos_thread.item_found_signal.connect(self._on_global_transpos_item_found)
        self.global_transpos_thread.progress_signal.connect(self._on_global_transpos_progress)
        self.global_transpos_thread.finished_signal.connect(self._on_global_transpos_scan_finished)
        self.global_transpos_thread.start(QThread.Priority.LowPriority)

    def _on_global_transpos_progress(self, current: int, total: int, msg: str):
        if total <= 0:
            return
        pct = max(0, min(100, int(current / total * 100)))
        count = len(getattr(self, "_global_transpos_results", []))
        self.lbl_global_transpos_status.setText(
            tr_ui(
                "creator.transpositions_scan_progress",
                "Scanning... [{pct}%] {current}/{total} ({count} found)",
                pct=pct,
                current=current,
                total=total,
                count=count,
            )
        )
        self.lbl_global_transpos_status.setVisible(True)

    def _add_global_transpos_row(self, h):
        if not hasattr(self, "_global_transpos_results"):
            self._global_transpos_results = []
        self._global_transpos_results.append(h)
        if not hasattr(self, "_pending_global_transpos"):
            self._pending_global_transpos = []
        self._pending_global_transpos.append(h)
        self._flush_pending_global_transpositions(flush_all=True)

    def _on_global_transpos_item_found(self, h, mode):
        if not hasattr(self, "_global_transpos_results"):
            self._global_transpos_results = []
        self._global_transpos_results.append(h)
        if not hasattr(self, "_pending_global_transpos"):
            self._pending_global_transpos = []
        self._pending_global_transpos.append(h)

        count = len(self._global_transpos_results)
        self.lbl_global_transpos_status.setText(
            tr_ui("creator.transpositions_scan_running_count", f"Scan läuft... {count} gefunden", count=count)
        )
        self.lbl_global_transpos_status.setVisible(True)

        if hasattr(self, "_global_transpos_batch_timer"):
            if not self._global_transpos_batch_timer.isActive():
                self._global_transpos_batch_timer.start(60)
        else:
            self._flush_pending_global_transpositions()

    def _on_global_transpos_scan_finished(self, holes, mode):
        if hasattr(self, "_global_transpos_batch_timer"):
            self._global_transpos_batch_timer.stop()
        if hasattr(self, "_flush_pending_global_transpositions"):
            self._flush_pending_global_transpositions(flush_all=True)

        self.btn_global_transpos_scan.setText(tr_ui("creator.transpos_btn_scan_clean", "Alles scannen"))
        self.btn_global_transpos_scan.setIcon(get_audit_icon("globe", 13, "#5d4037"))
        self.btn_global_transpos_scan.setStyleSheet(re.sub(r"font-size:\s*\d+px;", "", self._hole_ghost_btn_style(radius=14)) + f"\nQPushButton {{ padding: 0 {scale(10)}px; }}")
        self.btn_global_transpos_scan.setEnabled(True)

        final_list = list(holes or [])
        if final_list and len(final_list) != len(getattr(self, "_global_transpos_results", [])):
            self._global_transpos_results = final_list
            self._render_transpositions_table()
        elif not getattr(self, "_global_transpos_results", []):
            self._global_transpos_results = final_list
            self._render_transpositions_table()

        count = len(self._global_transpos_results)
        if count > 0:
            # Section header already displays the exact count; hide redundant green status pill
            self.lbl_global_transpos_status.setText("")
            self.lbl_global_transpos_status.setStyleSheet("background: transparent; border: none;")
            self.lbl_global_transpos_status.setVisible(False)
        else:
            self.lbl_global_transpos_status.setText(
                tr_ui("creator.transpositions_found_count", f"✓ {count} Überleitung(en) gefunden.", count=count)
            )
            self.lbl_global_transpos_status.setStyleSheet(
                f"background-color: rgba(0, 0, 0, 0.05); color: {COLORS['light_text']}; "
                f"font-size: {scale(12)}px; padding: {scale(3)}px {scale(10)}px; border-radius: {scale(10)}px; border: 1px solid rgba(0, 0, 0, 0.12);"
            )
            self.lbl_global_transpos_status.setVisible(True)

        self._adjust_transposition_table_columns()
        self._save_cached_transpositions(self._global_transpos_results, merge=True)
        btn_unadded = getattr(self, "btn_show_unadded", None) or getattr(self, "btn_recheck_unadded", None)
        if btn_unadded:
            btn_unadded.blockSignals(True)
            btn_unadded.setChecked(True)
            self._update_show_unadded_btn_style(True)
            btn_unadded.blockSignals(False)
            self.config["transpos_show_unadded"] = True
            self.config["transpos_recheck_unadded"] = True
            self.save_config()

    def on_global_transposition_activated(self, item):
        row = item.row()
        item0 = self.table_global_transpositions.item(row, 0)
        if not item0:
            return
        h_data = item0.data(Qt.ItemDataRole.UserRole + 10)
        fen = None
        if h_data and isinstance(h_data, dict):
            fen = h_data.get('fen') or h_data.get('search_fen')
        if not fen:
            u_data = item0.data(Qt.ItemDataRole.UserRole)
            if isinstance(u_data, str) and u_data != "__separator__":
                fen = u_data
            elif isinstance(u_data, dict):
                fen = u_data.get('fen') or u_data.get('search_fen')
        if not fen or fen == "__separator__":
            return
        if h_data and isinstance(h_data, dict):
            self._preset_transposition = h_data
            path_ucis = h_data.get('path_ucis', [])
            move_uci = path_ucis[0] if (path_ucis and len(path_ucis[0]) >= 4) else None
            if not move_uci and h_data.get('move_san'):
                try:
                    tb = chess.Board(fen)
                    m = tb.parse_san(h_data['move_san'].split()[0])
                    move_uci = m.uci()
                except Exception:
                    pass
            if move_uci and len(move_uci) >= 4:
                try:
                    self._transposition_highlight_fen = " ".join(fen.strip().split()[:4])
                    self._transposition_highlight_move = chess.Move.from_uci(move_uci[:4])
                except Exception:
                    self._transposition_highlight_fen = None
                    self._transposition_highlight_move = None
            else:
                self._transposition_highlight_fen = None
                self._transposition_highlight_move = None
        else:
            self._transposition_highlight_fen = None
            self._transposition_highlight_move = None

        self._from_global_click = True
        self._global_click_scroll_val = self.table_transpositions.verticalScrollBar().value()
        self._global_click_row_data = h_data if (h_data and isinstance(h_data, dict)) else None

        self.set_board_to_fen(fen)


