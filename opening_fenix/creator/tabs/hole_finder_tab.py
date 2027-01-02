from typing import Optional
import chess
import chess.engine
import chess.pgn

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QMessageBox, QFrame,
    QComboBox, QCheckBox, QDialog, QHeaderView, QGridLayout,
    QScrollArea, QRadioButton, QButtonGroup, QMenu,
    QTableWidget, QTableWidgetItem, QApplication, QStackedWidget, QGraphicsDropShadowEffect, QAbstractItemView, QSizePolicy
)
from PyQt6.QtCore import Qt, QTimer, QPoint, QSize
from PyQt6.QtGui import QColor, QBrush

from opening_fenix.core.utils import get_elo_display, format_move_notation, resolve_engine_hash
from opening_fenix.core.threads import HoleFinderThread, HoleEvalQueueThread


# Import centralized styles
from opening_fenix.gui.styles import COLORS, get_bw_glass_style, get_tooltip_style, get_settings_gear_icon, get_audit_icon
from opening_fenix.gui.scaling import scale
from opening_fenix.core.translation import tr_ui


from opening_fenix.creator.widgets import (
    _ClickableAuditFrame,
)


def _cw_mod():
    import opening_fenix.creator.creator_window as _cw
    return _cw


class _ClickableCellContainer(QWidget):
    """Cell widget wrapper that forwards clicks on empty background to activate the table row."""

    def __init__(self, on_bg_click=None, parent=None):
        super().__init__(parent)
        self._on_bg_click = on_bg_click
        self.setAutoFillBackground(False)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and callable(self._on_bg_click):
            self._on_bg_click()
            event.accept()
            return
        super().mousePressEvent(event)


class _ResponsiveHoleLevelCell(_ClickableCellContainer):
    """Shows full '+ L1 / + L2 / ★ + L3' pills when wide, or a compact dropdown button when narrow."""

    def __init__(self, pills_widget: QWidget, compact_btn: QPushButton, pills_needed_w: int, compact_min_w: int, on_bg_click=None, parent=None):
        super().__init__(on_bg_click=on_bg_click, parent=parent)
        self.pills_widget = pills_widget
        self.compact_btn = compact_btn
        self._pills_needed_w = pills_needed_w
        self._compact_min_w = compact_min_w
        self._is_compact = False

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(self.pills_widget)
        outer.addWidget(self.compact_btn)
        self.compact_btn.hide()
        self.setMinimumWidth(compact_min_w)

    def _update_mode(self, width: int):
        use_compact = width < self._pills_needed_w
        if use_compact != self._is_compact:
            self._is_compact = use_compact
            self.pills_widget.setVisible(not use_compact)
            self.compact_btn.setVisible(use_compact)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_mode(event.size().width())


_EVAL_DOT_FRAMES = ("• · ·", "· • ·", "· · •")


class HoleFinderTabMixin:
    def init_hole_finder_tab(self):
        self._hole_ui_initialized = False
        self._hole_filters_dirty = False
        self._hole_session_counts = {}
        self._last_level_health_results = []
        self._last_ignored_hole = None
        self._hole_undo_timer = QTimer(self)
        self._hole_undo_timer.setSingleShot(True)
        self._hole_undo_timer.timeout.connect(self._hide_hole_undo_bar)
        self._hole_eval_anim_phase = 0
        self._hole_eval_anim_timer = QTimer(self)
        self._hole_eval_anim_timer.setInterval(260)
        self._hole_eval_anim_timer.timeout.connect(self._tick_hole_eval_anim)
        self._hole_batch_queue = []
        self._hole_batch_mode = None
        self._hole_batch_idx = 0
        self._hole_batch_gen = 0
        self._hole_eval_thread = None

        layout = QVBoxLayout(self.tab_holes)
        layout.setContentsMargins(0, scale(5), 0, 0)
        layout.setSpacing(scale(12))

        # Main Outer Glass Card
        self.card_hole_main = QFrame()
        self.card_hole_main.setObjectName("HoleFinderMainCard")
        self.card_hole_main.setStyleSheet(f"""
            #HoleFinderMainCard {{
                background-color: {COLORS['glass_bg']};
                border: 1px solid {COLORS['glass_border']};
                border-radius: {scale(15)}px;
            }}
        """)
        main_layout = QVBoxLayout(self.card_hole_main)
        main_layout.setContentsMargins(scale(12), scale(10), scale(12), scale(10))
        main_layout.setSpacing(scale(10))

        # Shared Lichess Data Coverage Warning Banner
        self.hole_data_warning_banner = QFrame()
        self.hole_data_warning_banner.setObjectName("HoleDataWarningBanner")
        self.hole_data_warning_banner.setStyleSheet(f"""
            QFrame#HoleDataWarningBanner {{
                background-color: #fef3c7;
                border: 1px solid rgba(217, 119, 6, 0.45);
                border-radius: {scale(10)}px;
            }}
        """)
        warn_layout = QHBoxLayout(self.hole_data_warning_banner)
        warn_layout.setContentsMargins(scale(10), scale(7), scale(10), scale(7))
        warn_layout.setSpacing(scale(10))

        self.lbl_hole_data_warning = QLabel("")
        self.lbl_hole_data_warning.setWordWrap(True)
        self.lbl_hole_data_warning.setStyleSheet(f"color: #92400e; font-size: {scale(12)}px; font-weight: 600; background: transparent; border: none;")
        warn_layout.addWidget(self.lbl_hole_data_warning, 1)

        self.btn_hole_fetch_lichess = QPushButton(tr_ui("creator.hole_btn_fetch_lichess", "Lichess-Daten laden"))
        self.btn_hole_fetch_lichess.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hole_fetch_lichess.setFixedHeight(scale(28))
        self.btn_hole_fetch_lichess.setStyleSheet(f"""
            QPushButton {{
                background-color: rgba(217, 119, 6, 0.16);
                color: #92400e;
                border: 1px solid rgba(217, 119, 6, 0.45);
                border-radius: {scale(8)}px;
                padding: 0 {scale(10)}px;
                font-weight: 600;
                font-size: {scale(11)}px;
            }}
            QPushButton:hover {{
                background-color: rgba(217, 119, 6, 0.25);
                border-color: rgba(217, 119, 6, 0.70);
            }}
        """)
        self.btn_hole_fetch_lichess.clicked.connect(lambda: self.open_task_center(0))
        warn_layout.addWidget(self.btn_hole_fetch_lichess, 0)
        self.hole_data_warning_banner.setVisible(False)
        main_layout.addWidget(self.hole_data_warning_banner)

        # Two-page Stack: Page 0 (Hub) <-> Page 1 (Results Workspace)
        self.hole_stack = QStackedWidget()
        self.hole_stack.setObjectName("HoleFinderStack")
        self.hole_stack.setStyleSheet("#HoleFinderStack { background: transparent; border: none; }")
        self._build_hole_hub_page()
        self._build_hole_results_page()
        self._build_hole_settings_popover()

        self.hole_stack.addWidget(self.hole_hub_scroll)
        self.hole_stack.addWidget(self.hole_results_page)
        main_layout.addWidget(self.hole_stack, 1)

        layout.addWidget(self.card_hole_main, 1)

        # Connect mode change
        self.combo_hole_mode.currentIndexChanged.connect(self.on_hole_mode_change)

        # Initial state setup (stay on Page 0 Hub on startup)
        self.on_hole_mode_change()
        self._refresh_hole_hub_level_availability()
        self._refresh_hole_exemption_ui()
        self._hole_ui_initialized = True
        self.hole_stack.setCurrentIndex(0)
        self.card_hole_main.installEventFilter(self)
        QTimer.singleShot(0, self._update_hole_responsive_layout)

    def _build_hole_hub_page(self):
        self.hole_hub_scroll = QScrollArea()
        self.hole_hub_scroll.setObjectName("HoleHubScroll")
        self.hole_hub_scroll.setWidgetResizable(True)
        self.hole_hub_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.hole_hub_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.hole_hub_scroll.setStyleSheet("#HoleHubScroll { background: transparent; border: none; }")
        self.hole_hub_scroll.viewport().setObjectName("HoleHubScrollViewport")
        self.hole_hub_scroll.viewport().setAutoFillBackground(False)
        self.hole_hub_scroll.viewport().setStyleSheet("#HoleHubScrollViewport { background: transparent; border: none; }")

        self.hole_hub_page = QWidget()
        self.hole_hub_page.setObjectName("HoleHubPage")
        self.hole_hub_page.setAutoFillBackground(False)
        self.hole_hub_page.setStyleSheet("#HoleHubPage { background: transparent; border: none; }")
        hub_layout = QVBoxLayout(self.hole_hub_page)
        hub_layout.setContentsMargins(scale(2), scale(2), scale(2), scale(2))
        hub_layout.setSpacing(scale(12))

        # ── Hub Scope Filter Row ──
        hdr_scope = QHBoxLayout()
        hdr_scope.setSpacing(scale(8))
        lbl_hub_var = QLabel(tr_ui("creator.hole_label_variation", "Variante:"))
        lbl_hub_var.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 600; color: {COLORS['light_text']}; background: transparent;")
        hdr_scope.addWidget(lbl_hub_var)

        self.combo_hub_variation = QComboBox()
        self.combo_hub_variation.setMinimumWidth(scale(100))
        self.combo_hub_variation.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_hub_variation.setMinimumContentsLength(8)
        self.combo_hub_variation.addItem(tr_ui("creator.overhaul_variation_all", "Alle Varianten"), userData=None)
        self.combo_hub_variation.setStyleSheet(self._hole_combo_style(font_size=12, height=28))
        self.combo_hub_variation.currentIndexChanged.connect(lambda idx: self._sync_variation_combos(source="hub"))
        hdr_scope.addWidget(self.combo_hub_variation, 1)

        lbl_hub_ply = QLabel(tr_ui("creator.hole_label_max_depth", "Bis Zug:"))
        lbl_hub_ply.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 600; color: {COLORS['light_text']}; background: transparent;")
        hdr_scope.addWidget(lbl_hub_ply)

        self.combo_hub_max_ply = QComboBox()
        self.combo_hub_max_ply.setMinimumWidth(scale(95))
        self.combo_hub_max_ply.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_hub_max_ply.setMinimumContentsLength(7)
        self.combo_hub_max_ply.addItem(tr_ui("creator.hole_depth_all", "Alle Züge"), userData=None)
        for moves_num in (5, 8, 10, 12, 15, 20):
            ply_num = moves_num * 2
            self.combo_hub_max_ply.addItem(
                tr_ui("creator.hole_depth_moves_opt", "≤ {moves} Züge ({plies} Halbzüge)", moves=moves_num, plies=ply_num),
                userData=ply_num,
            )
        self.combo_hub_max_ply.setStyleSheet(self._hole_combo_style(font_size=12, height=28))
        self.combo_hub_max_ply.currentIndexChanged.connect(lambda idx: self._sync_max_ply_combos(source="hub"))
        hdr_scope.addWidget(self.combo_hub_max_ply)

        from opening_fenix.gui.dialogs.help_dialog import create_help_topic_button
        self.btn_hole_hub_info = create_help_topic_button("hole_finder", parent=self, size=28)
        hdr_scope.addWidget(self.btn_hole_hub_info)
        hub_layout.addLayout(hdr_scope)

        # ── Tier 1: Two Hero Audit Cards (Responsive Grid) ──
        self.hole_hub_tier1_grid = QGridLayout()
        self.hole_hub_tier1_grid.setSpacing(scale(10))

        card_qss = f"""
            QFrame#HubHeroCard {{
                background-color: rgba(255, 255, 255, 0.66);
                border: 1px solid rgba(62, 39, 35, 0.12);
                border-radius: {scale(12)}px;
            }}
            QFrame#HubHeroCard:hover {{
                background-color: rgba(255, 255, 255, 0.86);
                border-color: rgba(211, 84, 0, 0.36);
            }}
        """

        # Card 1: Fehlende Gegnerzüge
        self.hub_card_holes = _ClickableAuditFrame()
        self.hub_card_holes.setObjectName("HubHeroCard")
        self.hub_card_holes.setStyleSheet(card_qss)
        self.hub_card_holes.clicked.connect(lambda: self._open_hole_mode_from_hub("holes", auto_scan=True))
        c1 = QVBoxLayout(self.hub_card_holes)
        c1.setContentsMargins(scale(14), scale(11), scale(14), scale(11))
        c1.setSpacing(scale(7))

        c1_top = QHBoxLayout()
        c1_top.setSpacing(scale(8))
        c1_ico = QLabel()
        c1_ico.setPixmap(get_audit_icon("search_plus", 18).pixmap(scale(18), scale(18)))
        c1_ico.setFixedSize(scale(20), scale(20))
        c1_ico.setStyleSheet("background: transparent; border: none;")
        c1_top.addWidget(c1_ico)
        c1_title = QLabel(tr_ui("creator.hole_mode_unanalyzed", "Fehlende Gegnerzüge"))
        c1_title.setStyleSheet(f"font-size: {scale(14)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        c1_top.addWidget(c1_title, 1)
        self.lbl_hub_badge_holes = QLabel("")
        self.lbl_hub_badge_holes.setVisible(False)
        c1_top.addWidget(self.lbl_hub_badge_holes)
        c1.addLayout(c1_top)

        c1_sub = QLabel(tr_ui("creator.hole_hub_holes_sub", "Populäre Züge finden, die noch nicht im Repertoire sind"))
        c1_sub.setWordWrap(True)
        c1_sub.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['light_text']}; background: transparent;")
        c1.addWidget(c1_sub)
        c1.addStretch(1)

        c1_btm = QHBoxLayout()
        c1_btm.setSpacing(scale(8))
        self.combo_hub_threshold = QComboBox()
        self.combo_hub_threshold.setMinimumWidth(scale(96))
        self.combo_hub_threshold.addItem(tr_ui("creator.hole_pop_top50", "Alle (Top 50)"), 0.0)
        for val in (0.1, 0.5, 1.0, 2.0, 5.0, 10.0):
            pct_str = f"{val:.1f}%"
            self.combo_hub_threshold.addItem(tr_ui("creator.hole_hub_pop_prefix", "Ab {pct}", pct=pct_str), val)
        idx_default_hub = self.combo_hub_threshold.findData(1.0)
        self.combo_hub_threshold.setCurrentIndex(idx_default_hub if idx_default_hub >= 0 else 0)
        self.combo_hub_threshold.setStyleSheet(self._hole_combo_style(font_size=11, height=26))
        self.combo_hub_threshold.currentIndexChanged.connect(lambda idx: self._sync_threshold_combos(source="hub"))
        c1_btm.addWidget(self.combo_hub_threshold)

        self.btn_hub_holes_meta = QPushButton(tr_ui("creator.hole_hub_btn_rules", "Regeln"))
        self.btn_hub_holes_meta.setFixedHeight(scale(26))
        self.btn_hub_holes_meta.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hub_holes_meta.setToolTip(tr_ui("creator.hole_settings_tooltip", "Engine-Tiefe, Empfehlungsregeln & ignorierte Stellungen"))
        self.btn_hub_holes_meta.setStyleSheet(f"""
            QPushButton {{
                background-color: rgba(255, 255, 255, 0.56);
                color: {COLORS['light_text']};
                border: 1px solid rgba(62, 39, 35, 0.14);
                border-radius: {max(6, scale(13) - 2)}px;
                padding: 0 {scale(10)}px;
                font-size: {scale(11)}px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: rgba(255, 255, 255, 0.88);
                border-color: rgba(211, 84, 0, 0.42);
                color: #9a3412;
            }}
            {get_tooltip_style()}
        """)
        self.btn_hub_holes_meta.clicked.connect(lambda: self._open_hole_settings_popover(self.btn_hub_holes_meta))
        c1_btm.addWidget(self.btn_hub_holes_meta)
        c1_btm.addStretch(1)

        self.btn_hub_run_holes = QPushButton(tr_ui("creator.hole_hub_btn_check", "Prüfen →"))
        self.btn_hub_run_holes.setFixedHeight(scale(28))
        self.btn_hub_run_holes.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hub_run_holes.setStyleSheet(self._hole_primary_btn_style(radius=14))
        self.btn_hub_run_holes.clicked.connect(lambda: self._open_hole_mode_from_hub("holes", auto_scan=True))
        c1_btm.addWidget(self.btn_hub_run_holes)
        c1.addLayout(c1_btm)

        # Card 2: Unbeantwortete Züge
        self.hub_card_unanswered = _ClickableAuditFrame()
        self.hub_card_unanswered.setObjectName("HubHeroCard")
        self.hub_card_unanswered.setStyleSheet(card_qss)
        self.hub_card_unanswered.clicked.connect(lambda: self._open_hole_mode_from_hub("unanswered", auto_scan=True))
        c2 = QVBoxLayout(self.hub_card_unanswered)
        c2.setContentsMargins(scale(14), scale(11), scale(14), scale(11))
        c2.setSpacing(scale(7))

        c2_top = QHBoxLayout()
        c2_top.setSpacing(scale(8))
        c2_ico = QLabel()
        c2_ico.setPixmap(get_audit_icon("target", 18).pixmap(scale(18), scale(18)))
        c2_ico.setFixedSize(scale(20), scale(20))
        c2_ico.setStyleSheet("background: transparent; border: none;")
        c2_top.addWidget(c2_ico)
        c2_title = QLabel(tr_ui("creator.hole_mode_unanswered", "Unbeantwortete Züge"))
        c2_title.setStyleSheet(f"font-size: {scale(14)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        c2_top.addWidget(c2_title, 1)
        self.lbl_hub_badge_unanswered = QLabel("")
        self.lbl_hub_badge_unanswered.setVisible(False)
        c2_top.addWidget(self.lbl_hub_badge_unanswered)
        c2.addLayout(c2_top)

        c2_sub = QLabel(tr_ui("creator.hole_hub_unanswered_sub", "Stellungen ohne eigene Antwort im Repertoire finden"))
        c2_sub.setWordWrap(True)
        c2_sub.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['light_text']}; background: transparent;")
        c2.addWidget(c2_sub)
        c2.addStretch(1)

        c2_btm = QHBoxLayout()
        c2_btm.setSpacing(scale(8))
        c2_btm.addStretch(1)

        self.btn_hub_run_unanswered = QPushButton(tr_ui("creator.hole_hub_btn_check", "Prüfen →"))
        self.btn_hub_run_unanswered.setFixedHeight(scale(28))
        self.btn_hub_run_unanswered.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hub_run_unanswered.setStyleSheet(self._hole_primary_btn_style(radius=14))
        self.btn_hub_run_unanswered.clicked.connect(lambda: self._open_hole_mode_from_hub("unanswered", auto_scan=True))
        c2_btm.addWidget(self.btn_hub_run_unanswered)
        c2.addLayout(c2_btm)

        # Default to 1-column until resize event measures width
        self._hole_hub_two_col = False
        self.hole_hub_tier1_grid.addWidget(self.hub_card_holes, 0, 0)
        self.hole_hub_tier1_grid.addWidget(self.hub_card_unanswered, 1, 0)
        self.hole_hub_tier1_grid.setColumnStretch(0, 1)
        hub_layout.addLayout(self.hole_hub_tier1_grid)

        # ── Tier 2: Level Optimization Card ──
        self.hub_card_levels = QFrame()
        self.hub_card_levels.setObjectName("HoleLevelsHubCard")
        self.hub_card_levels.setStyleSheet(f"""
            QFrame#HoleLevelsHubCard {{
                background-color: rgba(255, 255, 255, 0.62);
                border: 1px solid rgba(62, 39, 35, 0.12);
                border-radius: {scale(12)}px;
            }}
        """)
        lvl_layout = QVBoxLayout(self.hub_card_levels)
        lvl_layout.setContentsMargins(scale(14), scale(11), scale(14), scale(10))
        lvl_layout.setSpacing(scale(4))

        lvl_hdr = QVBoxLayout()
        lvl_hdr.setSpacing(scale(1))
        lbl_lvls_title = QLabel(tr_ui("creator.hole_hub_levels_title", "Level-Optimierung"))
        lbl_lvls_title.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        lvl_hdr.addWidget(lbl_lvls_title)
        lbl_lvls_sub = QLabel(tr_ui("creator.hole_hub_levels_sub", "Züge zwischen Levels ausbalancieren & Struktur prüfen"))
        lbl_lvls_sub.setWordWrap(True)
        lbl_lvls_sub.setStyleSheet(f"font-size: {scale(11)}px; color: {COLORS['light_text']}; background: transparent;")
        lvl_hdr.addWidget(lbl_lvls_sub)
        lvl_layout.addLayout(lvl_hdr)
        lvl_layout.addSpacing(scale(4))

        row_qss = f"""
            QFrame#HubLevelRow {{
                background-color: transparent;
                border: none;
                border-radius: {scale(8)}px;
            }}
            QFrame#HubLevelRow:hover {{
                background-color: rgba(211, 84, 0, 0.06);
            }}
        """

        def _make_level_row(mode_key: str, icon_kind: str, title_txt: str, sub_txt: str):
            row_f = _ClickableAuditFrame()
            row_f.setObjectName("HubLevelRow")
            row_f.setStyleSheet(row_qss)
            row_f.clicked.connect(lambda m=mode_key: self._open_hole_mode_from_hub(m, auto_scan=True))
            rl = QHBoxLayout(row_f)
            rl.setContentsMargins(scale(6), scale(6), scale(6), scale(6))
            rl.setSpacing(scale(10))

            ico = QLabel()
            ico.setPixmap(get_audit_icon(icon_kind, 16).pixmap(scale(16), scale(16)))
            ico.setFixedSize(scale(18), scale(18))
            ico.setStyleSheet("background: transparent; border: none;")
            rl.addWidget(ico, 0, Qt.AlignmentFlag.AlignTop)

            txt_col = QVBoxLayout()
            txt_col.setContentsMargins(0, 0, 0, 0)
            txt_col.setSpacing(scale(1))
            lbl_t = QLabel(title_txt)
            lbl_t.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 600; color: {COLORS['brown_text']}; background: transparent;")
            txt_col.addWidget(lbl_t)

            lbl_s = QLabel(sub_txt)
            lbl_s.setStyleSheet(f"font-size: {scale(11)}px; color: {COLORS['light_text']}; background: transparent;")
            lbl_s.setWordWrap(True)
            txt_col.addWidget(lbl_s)
            rl.addLayout(txt_col, 1)

            lbl_badge = QLabel("")
            lbl_badge.setVisible(False)
            rl.addWidget(lbl_badge)

            btn = QPushButton(tr_ui("creator.hole_hub_btn_check", "Prüfen →"))
            btn.setFixedHeight(scale(26))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(self._hole_ghost_btn_style(radius=13))
            btn.clicked.connect(lambda _=False, m=mode_key: self._open_hole_mode_from_hub(m, auto_scan=True))
            rl.addWidget(btn)
            return row_f, lbl_s, lbl_badge, btn

        def _make_divider():
            d = QFrame()
            d.setFixedHeight(1)
            d.setStyleSheet("background-color: rgba(62, 39, 35, 0.07); border: none;")
            return d

        self.hub_row_priority, self.lbl_hub_prio_sub, self.lbl_hub_badge_priority, self.btn_hub_run_priority = _make_level_row(
            "priority",
            "arrow_up",
            tr_ui("creator.hole_mode_priority", "Level-Aufstieg"),
            tr_ui("creator.hole_hub_prio_sub", "Häufige Züge in ein wichtigeres Level heben"),
        )
        self.hub_row_level_down, self.lbl_hub_down_sub, self.lbl_hub_badge_level_down, self.btn_hub_run_level_down = _make_level_row(
            "level_down",
            "arrow_down",
            tr_ui("creator.hole_mode_level_down", "Level-Abstieg"),
            tr_ui("creator.hole_hub_down_sub", "Seltene Züge in ein tieferes Level stufen"),
        )
        self.hub_row_level_check, self.lbl_hub_health_sub, self.lbl_hub_badge_level_check, self.btn_hub_run_level_check = _make_level_row(
            "level_check",
            "shield_check",
            tr_ui("creator.hole_mode_level_check", "Level-Gesundheit"),
            tr_ui("creator.hole_hub_health_sub", "Lücken & isolierte Züge im Level-Baum finden"),
        )

        lvl_layout.addWidget(self.hub_row_priority)
        lvl_layout.addWidget(_make_divider())
        lvl_layout.addWidget(self.hub_row_level_down)
        lvl_layout.addWidget(_make_divider())
        lvl_layout.addWidget(self.hub_row_level_check)

        hub_layout.addWidget(self.hub_card_levels)
        hub_layout.addStretch(1)
        self.hole_hub_scroll.setWidget(self.hole_hub_page)

    def _build_hole_results_page(self):
        self.hole_results_page = QWidget()
        self.hole_results_page.setAutoFillBackground(False)
        res_layout = QVBoxLayout(self.hole_results_page)
        res_layout.setContentsMargins(0, 0, 0, 0)
        res_layout.setSpacing(scale(8))

        # ── Zone 1: Header Bar ──
        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(scale(6))

        self.btn_hole_back = QPushButton(tr_ui("creator.hole_hub_btn_back", "Übersicht"))
        self.btn_hole_back.setIcon(get_audit_icon("arrow_left", 14))
        self.btn_hole_back.setIconSize(QSize(scale(14), scale(14)))
        self.btn_hole_back.setFixedHeight(scale(30))
        self.btn_hole_back.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.btn_hole_back.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hole_back.setStyleSheet(self._hole_ghost_btn_style(radius=15))
        self.btn_hole_back.clicked.connect(self._return_to_hole_hub)
        hdr_row.addWidget(self.btn_hole_back)

        self.combo_hole_mode = QComboBox()
        self.combo_hole_mode.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_hole_mode.setMinimumWidth(scale(115))
        self.combo_hole_mode.setMaximumWidth(scale(260))
        self.combo_hole_mode.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_hole_mode.setMinimumContentsLength(10)
        self.combo_hole_mode.addItem(tr_ui("creator.hole_mode_unanalyzed", "Fehlende Gegnerzüge"), "holes")
        self.combo_hole_mode.addItem(tr_ui("creator.hole_mode_unanswered", "Unbeantwortete Züge"), "unanswered")
        self.combo_hole_mode.addItem(tr_ui("creator.hole_mode_priority", "Level-Aufstieg"), "priority")
        self.combo_hole_mode.addItem(tr_ui("creator.hole_mode_level_down", "Level-Abstieg"), "level_down")
        self.combo_hole_mode.addItem(tr_ui("creator.hole_mode_level_check", "Level-Gesundheit"), "level_check")

        self.combo_hole_mode.setItemData(0, tr_ui("creator.hole_mode_unanalyzed_tooltip", "Sucht nach Zügen, die noch nicht im Repertoire sind."), Qt.ItemDataRole.ToolTipRole)
        self.combo_hole_mode.setItemData(1, tr_ui("creator.hole_mode_unanswered_tooltip", "Findet Stellungen, in denen das Repertoire nach einem Gegnerzug endet und noch keine eigene Antwort vorliegt."), Qt.ItemDataRole.ToolTipRole)
        self.combo_hole_mode.setItemData(2, tr_ui("creator.hole_mode_priority_tooltip", "Prüft, ob Züge im Repertoire das richtige Level haben."), Qt.ItemDataRole.ToolTipRole)
        self.combo_hole_mode.setItemData(3, tr_ui("creator.hole_mode_level_down_tooltip", "Findet Züge, die abstellen sollten, weil sie selten vorkommen."), Qt.ItemDataRole.ToolTipRole)
        self.combo_hole_mode.setItemData(4, tr_ui("creator.hole_mode_level_check_tooltip", "Findet Repertoire-Lücken zwischen Leveln."), Qt.ItemDataRole.ToolTipRole)
        self.combo_hole_mode.setStyleSheet(self._hole_combo_style(bold=True, font_size=13, height=30))
        hdr_row.addWidget(self.combo_hole_mode, 1)

        hdr_row.addStretch(1)

        from opening_fenix.gui.dialogs.help_dialog import create_help_topic_button
        self.btn_hole_info = create_help_topic_button("hole_finder", parent=self, size=30)
        hdr_row.addWidget(self.btn_hole_info)

        self.btn_hole_settings = QPushButton()
        self.btn_hole_settings.setIcon(get_settings_gear_icon(16, color="#5d4037"))
        self.btn_hole_settings.setIconSize(QSize(scale(16), scale(16)))
        self.btn_hole_settings.setFixedSize(scale(30), scale(30))
        self.btn_hole_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hole_settings.setToolTip(tr_ui("creator.hole_settings_tooltip", "Engine-Tiefe, Empfehlungsregeln & ignorierte Stellungen"))
        self.btn_hole_settings.setStyleSheet(self._hole_gear_btn_style())
        self.btn_hole_settings.clicked.connect(lambda: self._open_hole_settings_popover(self.btn_hole_settings))
        hdr_row.addWidget(self.btn_hole_settings)

        self.btn_hole_scan = QPushButton(tr_ui("creator.hole_btn_scan", "Suchen"))
        self.btn_hole_scan.setIcon(get_audit_icon("search", 14))
        self.btn_hole_scan.setIconSize(QSize(scale(14), scale(14)))
        self.btn_hole_scan.setFixedHeight(scale(30))
        self.btn_hole_scan.setMinimumWidth(scale(92))
        self.btn_hole_scan.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.btn_hole_scan.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hole_scan.setStyleSheet(self._hole_primary_btn_style(dirty=False, radius=15))
        self.btn_hole_scan.clicked.connect(self.run_hole_scan)
        hdr_row.addWidget(self.btn_hole_scan)

        res_layout.addLayout(hdr_row)

        # ── Zone 2: Contextual Filter Strip (Responsive 1-row wide / 2-row narrow) ──
        self.hole_filter_strip = QFrame()
        self.hole_filter_strip.setObjectName("HoleFilterStrip")
        self.hole_filter_strip.setStyleSheet(f"""
            QFrame#HoleFilterStrip {{
                background-color: rgba(255, 255, 255, 0.48);
                border: 1px solid rgba(62, 39, 35, 0.10);
                border-radius: {scale(10)}px;
            }}
            QFrame#HoleFilterStrip QLabel {{
                font-size: {scale(12)}px;
                color: {COLORS['light_text']};
                font-weight: 600;
                background: transparent;
            }}
        """)
        self.hole_filter_grid = QGridLayout(self.hole_filter_strip)
        self.hole_filter_grid.setContentsMargins(scale(10), scale(5), scale(10), scale(5))
        self.hole_filter_grid.setHorizontalSpacing(scale(10))
        self.hole_filter_grid.setVerticalSpacing(scale(5))

        # Sub-row A: Mode-specific parameters (Level + Min./Max. Pop)
        self.hole_filter_row_params = QWidget()
        self.hole_filter_row_params.setAutoFillBackground(False)
        fp_l = QHBoxLayout(self.hole_filter_row_params)
        fp_l.setContentsMargins(0, 0, 0, 0)
        fp_l.setSpacing(scale(8))

        self.lbl_hole_level = QLabel(tr_ui("creator.hole_label_level", "Prüfe:"))
        self.lbl_hole_level.setWordWrap(False)
        self.combo_hole_level = QComboBox()
        self.combo_hole_level.setMinimumWidth(scale(140))
        self.combo_hole_level.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_hole_level.setMinimumContentsLength(12)
        self.combo_hole_level.setStyleSheet(self._hole_combo_style(font_size=12, height=26))
        self.combo_hole_level.currentIndexChanged.connect(self._on_hole_level_or_threshold_changed)
        self.combo_hole_level.activated.connect(self._on_user_hole_filter_activated)
        self.lbl_hole_level.setVisible(False)
        self.combo_hole_level.setVisible(False)
        fp_l.addWidget(self.lbl_hole_level)
        fp_l.addWidget(self.combo_hole_level)

        self.lbl_hole_threshold = QLabel(tr_ui("creator.hole_label_popularity", "Min. Pop:"))
        self.lbl_hole_threshold.setWordWrap(False)
        self.combo_hole_threshold = QComboBox()
        self.combo_hole_threshold.setMinimumWidth(scale(92))
        self.combo_hole_threshold.addItem(tr_ui("creator.hole_pop_top50", "Alle (Top 50)"), 0.0)
        for val in (0.1, 0.5, 1.0, 2.0, 5.0, 10.0):
            self.combo_hole_threshold.addItem(f"{val:.1f}%", val)
        self.combo_hole_threshold.setCurrentText("1.0%")
        self.combo_hole_threshold.setStyleSheet(self._hole_combo_style(font_size=12, height=26))
        self.combo_hole_threshold.currentIndexChanged.connect(self._on_hole_level_or_threshold_changed)
        self.combo_hole_threshold.currentIndexChanged.connect(lambda idx: self._sync_threshold_combos(source="results"))
        self.combo_hole_threshold.activated.connect(self._on_user_hole_filter_activated)
        fp_l.addWidget(self.lbl_hole_threshold)
        fp_l.addWidget(self.combo_hole_threshold)

        # Level-Gesundheit controls (only visible in mode == "level_check")
        self.chk_level_health_group_entries = QCheckBox(
            tr_ui("creator.hole_level_health_group_entries", "Nur Ursachen gruppieren")
        )
        self.chk_level_health_group_entries.setChecked(True)
        self.chk_level_health_group_entries.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_level_health_group_entries.setStyleSheet(f"""
            QCheckBox {{
                font-size: {scale(12)}px;
                font-weight: 600;
                color: {COLORS['brown_text']};
                background: transparent;
                spacing: {scale(6)}px;
            }}
        """)
        self.chk_level_health_group_entries.toggled.connect(self._on_level_health_group_toggled)
        self.chk_level_health_group_entries.setVisible(False)
        fp_l.addWidget(self.chk_level_health_group_entries)

        self.btn_level_health_fix_all = QPushButton(
            tr_ui("creator.hole_level_health_fix_all", "Alle sicher reparieren")
        )
        self.btn_level_health_fix_all.setFixedHeight(scale(26))
        self.btn_level_health_fix_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_level_health_fix_all.setStyleSheet(self._hole_primary_btn_style(dirty=False, radius=13))
        self.btn_level_health_fix_all.clicked.connect(self.apply_all_level_health_repairs)
        self.btn_level_health_fix_all.setVisible(False)
        fp_l.addWidget(self.btn_level_health_fix_all)

        fp_l.addStretch(1)

        # Sub-row B: Scope filters (Variation + Max-Ply)
        self.hole_filter_row_scope = QWidget()
        self.hole_filter_row_scope.setAutoFillBackground(False)
        fs_l = QHBoxLayout(self.hole_filter_row_scope)
        fs_l.setContentsMargins(0, 0, 0, 0)
        fs_l.setSpacing(scale(8))

        self.lbl_hole_variation = QLabel(tr_ui("creator.hole_label_variation", "Variante:"))
        self.lbl_hole_variation.setWordWrap(False)
        self.combo_hole_variation = QComboBox()
        self.combo_hole_variation.setMinimumWidth(scale(100))
        self.combo_hole_variation.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_hole_variation.setMinimumContentsLength(8)
        self.combo_hole_variation.addItem(tr_ui("creator.overhaul_variation_all", "Alle Varianten"), userData=None)
        self.combo_hole_variation.setStyleSheet(self._hole_combo_style(font_size=12, height=26))
        self.combo_hole_variation.currentIndexChanged.connect(lambda idx: self._sync_variation_combos(source="results"))
        self.combo_hole_variation.activated.connect(self._on_user_hole_filter_activated)
        fs_l.addWidget(self.lbl_hole_variation)
        fs_l.addWidget(self.combo_hole_variation, 1)

        self.lbl_hole_max_ply = QLabel(tr_ui("creator.hole_label_max_depth", "Bis Zug:"))
        self.lbl_hole_max_ply.setWordWrap(False)
        self.combo_hole_max_ply = QComboBox()
        self.combo_hole_max_ply.setMinimumWidth(scale(95))
        self.combo_hole_max_ply.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_hole_max_ply.setMinimumContentsLength(7)
        self.combo_hole_max_ply.addItem(tr_ui("creator.hole_depth_all", "Alle Züge"), userData=None)
        for moves_num in (5, 8, 10, 12, 15, 20):
            ply_num = moves_num * 2
            self.combo_hole_max_ply.addItem(
                tr_ui("creator.hole_depth_moves_opt", "≤ {moves} Züge ({plies} Halbzüge)", moves=moves_num, plies=ply_num),
                userData=ply_num,
            )
        self.combo_hole_max_ply.setStyleSheet(self._hole_combo_style(font_size=12, height=26))
        self.combo_hole_max_ply.currentIndexChanged.connect(lambda idx: self._sync_max_ply_combos(source="results"))
        self.combo_hole_max_ply.activated.connect(self._on_user_hole_filter_activated)
        fs_l.addWidget(self.lbl_hole_max_ply)
        fs_l.addWidget(self.combo_hole_max_ply)

        self._hole_filter_one_row = False
        self.hole_filter_grid.addWidget(self.hole_filter_row_params, 0, 0)
        self.hole_filter_grid.addWidget(self.hole_filter_row_scope, 1, 0)
        self.hole_filter_grid.setColumnStretch(0, 1)

        res_layout.addWidget(self.hole_filter_strip)

        # Hidden compatibility widgets preserved for tests & legacy callers
        self.lbl_mode_desc = QLabel("")
        self.lbl_mode_desc.setVisible(False)
        self.chk_recheck_unadded = QCheckBox(tr_ui("creator.transpos_btn_recheck_unadded", "🔄 Nicht übernommene Züge prüfen"))
        self.chk_recheck_unadded.setChecked(bool(self.config.get("transpos_recheck_unadded", False)))
        self.chk_recheck_unadded.setVisible(False)
        self.chk_recheck_unadded.toggled.connect(self._on_chk_recheck_unadded_toggled)

        # ── Zone 3: Inset Results Surface ──
        self.hole_results_card = QFrame()
        self.hole_results_card.setObjectName("HoleResultsInsetCard")
        self.hole_results_card.setStyleSheet(f"""
            QFrame#HoleResultsInsetCard {{
                background-color: rgba(255, 255, 255, 0.68);
                border: 1px solid rgba(62, 39, 35, 0.12);
                border-radius: {scale(12)}px;
            }}
        """)
        rc_layout = QVBoxLayout(self.hole_results_card)
        rc_layout.setContentsMargins(scale(6), scale(4), scale(6), scale(4))
        rc_layout.setSpacing(0)

        self.hole_table_stack = QStackedWidget()
        self.hole_table_stack.setObjectName("HoleFinderTableStack")
        self.hole_table_stack.setStyleSheet("#HoleFinderTableStack { background: transparent; border: none; }")

        # Index 0: Results Table
        self.table_holes = QTableWidget(0, 4)
        self.table_holes.setWordWrap(True)
        self.table_holes.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table_holes.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table_holes.verticalHeader().setVisible(False)
        self.table_holes.verticalHeader().setDefaultSectionSize(scale(38))
        self.table_holes.verticalHeader().setMinimumSectionSize(scale(36))
        self.table_holes.setAlternatingRowColors(False)
        self.table_holes.setShowGrid(False)
        self.table_holes.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table_holes.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table_holes.itemDoubleClicked.connect(self.on_hole_double_click)
        self.table_holes.itemClicked.connect(self.on_hole_click)
        self.table_holes.setStyleSheet(f"""
            QTableWidget {{
                background-color: transparent;
                border: none;
                outline: none;
                selection-background-color: #fde8d3;
                selection-color: {COLORS['brown_text']};
            }}
            QHeaderView::section {{
                background-color: transparent;
                color: {COLORS['light_text']};
                font-weight: 700;
                font-size: {scale(12)}px;
                padding: {scale(6)}px {scale(6)}px;
                border: none;
                border-bottom: 1px solid rgba(62, 39, 35, 0.10);
            }}
            QTableWidget::item {{
                border-bottom: 1px solid rgba(62, 39, 35, 0.06);
                padding: {scale(4)}px;
                border-radius: 0px;
            }}
            QTableWidget::item:hover {{
                background-color: rgba(211, 84, 0, 0.06);
            }}
            QTableWidget::item:selected {{
                background-color: #fde8d3;
                color: {COLORS['brown_text']};
                border-radius: 0px;
            }}
            {get_tooltip_style()}
        """)
        self.hole_table_stack.addWidget(self.table_holes)

        # Index 1: Centered Empty / Scanning / Clean State
        self.hole_empty_state = QWidget()
        self.hole_empty_state.setAutoFillBackground(False)
        es_layout = QVBoxLayout(self.hole_empty_state)
        es_layout.setContentsMargins(scale(20), scale(24), scale(20), scale(24))
        es_layout.setSpacing(scale(8))
        es_layout.addStretch(1)

        self.lbl_hole_empty_icon = QLabel()
        self.lbl_hole_empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_hole_empty_icon.setStyleSheet("background: transparent; border: none;")
        es_layout.addWidget(self.lbl_hole_empty_icon)

        self.lbl_hole_empty_title = QLabel("")
        self.lbl_hole_empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_hole_empty_title.setStyleSheet(f"font-size: {scale(14)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        es_layout.addWidget(self.lbl_hole_empty_title)

        self.lbl_hole_empty_sub = QLabel("")
        self.lbl_hole_empty_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_hole_empty_sub.setWordWrap(True)
        self.lbl_hole_empty_sub.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['light_text']}; background: transparent;")
        es_layout.addWidget(self.lbl_hole_empty_sub)

        self.btn_hole_reset_filters = QPushButton(tr_ui("creator.hole_empty_reset_filters", "Filter zurücksetzen"))
        self.btn_hole_reset_filters.setFixedHeight(scale(28))
        self.btn_hole_reset_filters.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hole_reset_filters.setStyleSheet(self._hole_ghost_btn_style(radius=14))
        self.btn_hole_reset_filters.clicked.connect(self._reset_hole_scope_filters)
        self.btn_hole_reset_filters.setVisible(False)
        es_layout.addWidget(self.btn_hole_reset_filters, 0, Qt.AlignmentFlag.AlignCenter)

        es_layout.addStretch(1)
        self.hole_table_stack.addWidget(self.hole_empty_state)

        rc_layout.addWidget(self.hole_table_stack, 1)
        res_layout.addWidget(self.hole_results_card, 1)

        # ── Zone 4: Slim Status & Inline Undo Footer ──
        footer_row = QHBoxLayout()
        footer_row.setContentsMargins(scale(2), scale(2), scale(2), 0)
        footer_row.setSpacing(scale(10))

        self.hole_undo_bar = QFrame()
        self.hole_undo_bar.setStyleSheet(f"""
            QFrame {{
                background-color: #fde8d3;
                border: 1px solid rgba(211, 84, 0, 0.30);
                border-radius: {scale(12)}px;
            }}
        """)
        undo_l = QHBoxLayout(self.hole_undo_bar)
        undo_l.setContentsMargins(scale(10), scale(3), scale(10), scale(3))
        undo_l.setSpacing(scale(8))
        self.lbl_hole_undo_text = QLabel("")
        self.lbl_hole_undo_text.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['brown_text']}; background: transparent; border: none;")
        undo_l.addWidget(self.lbl_hole_undo_text)
        self.btn_hole_undo = QPushButton(tr_ui("creator.hole_undo_action", "Rückgängig"))
        self.btn_hole_undo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hole_undo.setFlat(True)
        self.btn_hole_undo.setStyleSheet(f"QPushButton {{ background: transparent; border: none; color: #9a3412; font-weight: 700; font-size: {scale(12)}px; padding: 0; }} QPushButton:hover {{ text-decoration: underline; }}")
        self.btn_hole_undo.clicked.connect(self._undo_last_hole_exemption)
        undo_l.addWidget(self.btn_hole_undo)
        self.hole_undo_bar.setVisible(False)
        footer_row.addWidget(self.hole_undo_bar)

        self.lbl_hole_scan_res = QLabel("")
        self.lbl_hole_scan_res.setStyleSheet(f"color: {COLORS['light_text']}; font-size: {scale(12)}px; font-weight: 600; background: transparent;")
        self.lbl_hole_scan_res.setWordWrap(True)
        footer_row.addWidget(self.lbl_hole_scan_res, 1)

        # Backwards-compatible hidden button for legacy callers
        self.btn_hole_exempt = QPushButton(tr_ui("creator.hole_btn_ignore", "🚫 Auswahl ignorieren"))
        self.btn_hole_exempt.clicked.connect(self.exempt_selected_hole)
        self.btn_hole_exempt.setVisible(False)

        self.btn_hole_clear_exempt = QPushButton("")
        self.btn_hole_clear_exempt.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hole_clear_exempt.setFlat(True)
        self.btn_hole_clear_exempt.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                border: none;
                color: {COLORS['light_text']};
                font-size: {scale(12)}px;
                padding: {scale(2)}px {scale(4)}px;
            }}
            QPushButton:hover {{
                color: #9a3412;
                text-decoration: underline;
            }}
        """)
        self.btn_hole_clear_exempt.clicked.connect(self.clear_all_hole_exemptions)
        self.btn_hole_clear_exempt.setVisible(False)
        footer_row.addWidget(self.btn_hole_clear_exempt, 0)

        res_layout.addLayout(footer_row)

    def _build_hole_settings_popover(self):
        self.hole_settings_popover = QFrame(
            self,
            Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.hole_settings_popover.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.hole_settings_popover.setObjectName("HoleSettingsPopover")
        self.hole_settings_popover.setStyleSheet(f"#HoleSettingsPopover {{ background: transparent; border: none; }} {get_tooltip_style()}")
        outer = QVBoxLayout(self.hole_settings_popover)
        outer.setContentsMargins(scale(8), scale(6), scale(8), scale(10))

        card = QFrame()
        card.setObjectName("HoleSettingsPopoverCard")
        card.setStyleSheet(f"""
            QFrame#HoleSettingsPopoverCard {{
                background-color: #fffdf9;
                border: 1px solid rgba(62, 39, 35, 0.15);
                border-radius: {scale(12)}px;
            }}
        """)
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(scale(18))
        shadow.setOffset(0, scale(4))
        shadow.setColor(QColor(62, 39, 35, 42))
        card.setGraphicsEffect(shadow)

        pl = QVBoxLayout(card)
        pl.setContentsMargins(scale(14), scale(12), scale(14), scale(12))
        pl.setSpacing(scale(10))

        lbl_title = QLabel(tr_ui("creator.hole_settings_title", "Einstellungen"))
        lbl_title.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 700; color: {COLORS['brown_text']}; background: transparent;")
        pl.addWidget(lbl_title)

        # Row 1: Engine Depth
        r_depth = QHBoxLayout()
        r_depth.setSpacing(scale(12))
        self.lbl_hole_engine_depth = QLabel(tr_ui("creator.hole_engine_depth_label", "Engine-Tiefe:"))
        self.lbl_hole_engine_depth.setToolTip(tr_ui("creator.hole_engine_depth_tooltip", "Stockfish-Rechentiefe für die Verlust-Analyse unanalysierter Gegnerzüge."))
        self.lbl_hole_engine_depth.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['brown_text']}; background: transparent;\n{get_tooltip_style()}")
        r_depth.addWidget(self.lbl_hole_engine_depth)
        r_depth.addStretch(1)

        self.combo_hole_engine_depth = QComboBox()
        self.combo_hole_engine_depth.setFixedWidth(scale(74))
        self.combo_hole_engine_depth.addItems(["12", "14", "16", "18", "20", "22", "25", "28", "30"])
        saved_depth = str(self.config.get("hole_engine_depth", "22"))
        if self.combo_hole_engine_depth.findText(saved_depth) != -1:
            self.combo_hole_engine_depth.setCurrentText(saved_depth)
        else:
            self.combo_hole_engine_depth.setCurrentText("22")
        self.combo_hole_engine_depth.setStyleSheet(self._hole_combo_style(font_size=12, height=26))
        self.combo_hole_engine_depth.currentTextChanged.connect(self._on_hole_engine_depth_changed)
        r_depth.addWidget(self.combo_hole_engine_depth)
        pl.addLayout(r_depth)

        # Row 1b: Eval Top-N Moves
        r_top_n = QHBoxLayout()
        r_top_n.setSpacing(scale(12))
        self.lbl_hole_eval_top_n = QLabel(tr_ui("creator.hole_eval_top_n_label", "Eval für Top-Züge:"))
        self.lbl_hole_eval_top_n.setToolTip(
            tr_ui(
                "creator.hole_eval_top_n_tooltip",
                "Maximale Anzahl der wichtigsten Züge, die mit Stockfish bewertet werden (sortiert nach Pop %).",
            )
        )
        self.lbl_hole_eval_top_n.setStyleSheet(f"font-size: {scale(12)}px; color: {COLORS['brown_text']}; background: transparent;\n{get_tooltip_style()}")
        r_top_n.addWidget(self.lbl_hole_eval_top_n)
        r_top_n.addStretch(1)

        self.combo_hole_eval_top_n = QComboBox()
        self.combo_hole_eval_top_n.setFixedWidth(scale(74))
        for n_val in (5, 10, 15, 20, 25, 50):
            self.combo_hole_eval_top_n.addItem(str(n_val), n_val)
        self.combo_hole_eval_top_n.addItem(tr_ui("creator.hole_eval_top_all", "Alle"), 0)
        saved_top_n = self.config.get("hole_eval_top_n", 5)
        try:
            saved_top_n_int = int(saved_top_n) if saved_top_n is not None else 5
        except (ValueError, TypeError):
            saved_top_n_int = 5
        idx_top_n = self.combo_hole_eval_top_n.findData(saved_top_n_int)
        if idx_top_n >= 0:
            self.combo_hole_eval_top_n.setCurrentIndex(idx_top_n)
        else:
            idx_def = self.combo_hole_eval_top_n.findData(5)
            self.combo_hole_eval_top_n.setCurrentIndex(idx_def if idx_def >= 0 else 0)
        self.combo_hole_eval_top_n.setStyleSheet(self._hole_combo_style(font_size=12, height=26))
        self.combo_hole_eval_top_n.currentIndexChanged.connect(self._on_hole_eval_top_n_changed)
        r_top_n.addWidget(self.combo_hole_eval_top_n)
        pl.addLayout(r_top_n)

        # Row 2: Recommendation Rules
        self.btn_hole_rec_settings = QPushButton(tr_ui("creator.hole_btn_rec_settings", "Empfehlungsregeln öffnen…"))
        self.btn_hole_rec_settings.setToolTip(tr_ui("creator.hole_btn_rec_settings_tooltip", "Regeln für automatische Level-Empfehlungen konfigurieren (Schwellenwerte für Popularität & Engine-Verlust)"))
        self.btn_hole_rec_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_hole_rec_settings.setFixedHeight(scale(30))
        self.btn_hole_rec_settings.setStyleSheet(self._hole_ghost_btn_style(radius=8))
        self.btn_hole_rec_settings.clicked.connect(self._open_hole_rec_from_popover)
        pl.addWidget(self.btn_hole_rec_settings)

        # Divider
        div = QFrame()
        div.setFixedHeight(1)
        div.setStyleSheet("background-color: rgba(62, 39, 35, 0.09); border: none;")
        pl.addWidget(div)

        # Row 3: Ignored Positions
        r_ign = QHBoxLayout()
        r_ign.setSpacing(scale(10))
        self.lbl_popover_exempt = QLabel("")
        self.lbl_popover_exempt.setStyleSheet(f"font-size: {scale(11)}px; color: {COLORS['light_text']}; background: transparent;")
        r_ign.addWidget(self.lbl_popover_exempt, 1)

        self.btn_popover_clear_exempt = QPushButton(tr_ui("creator.hole_popover_clear", "Aufheben"))
        self.btn_popover_clear_exempt.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_popover_clear_exempt.setFlat(True)
        self.btn_popover_clear_exempt.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                border: none;
                color: #9a3412;
                font-weight: 600;
                font-size: {scale(11)}px;
                padding: {scale(2)}px {scale(4)}px;
            }}
            QPushButton:hover {{ text-decoration: underline; }}
            QPushButton:disabled {{ color: rgba(62, 39, 35, 0.30); }}
        """)
        self.btn_popover_clear_exempt.clicked.connect(self._clear_exemptions_from_popover)
        r_ign.addWidget(self.btn_popover_clear_exempt)
        pl.addLayout(r_ign)

        outer.addWidget(card)
        self.hole_settings_popover.setMinimumWidth(scale(255))

    def _open_hole_settings_popover(self, anchor_btn: QWidget):
        self._refresh_hole_exemption_ui()
        self.hole_settings_popover.adjustSize()
        pos = anchor_btn.mapToGlobal(QPoint(anchor_btn.width() - self.hole_settings_popover.width() + scale(8), anchor_btn.height() + scale(2)))
        screen = anchor_btn.screen() or QApplication.primaryScreen()
        if screen:
            avail = screen.availableGeometry()
            pos.setX(max(avail.left() + 4, min(pos.x(), avail.right() - self.hole_settings_popover.width() - 4)))
            pos.setY(max(avail.top() + 4, min(pos.y(), avail.bottom() - self.hole_settings_popover.height() - 4)))
        self.hole_settings_popover.move(pos)
        self.hole_settings_popover.show()

    def _open_hole_rec_from_popover(self):
        if hasattr(self, "hole_settings_popover") and self.hole_settings_popover:
            self.hole_settings_popover.hide()
        self.open_hole_recommendation_settings_dialog()

    def _clear_exemptions_from_popover(self):
        if hasattr(self, "hole_settings_popover") and self.hole_settings_popover:
            self.hole_settings_popover.hide()
        self.clear_all_hole_exemptions()

    def _sync_combo_by_data(self, src: QComboBox, dst: QComboBox):
        if not src or not dst:
            return
        val = src.currentData()
        dst.blockSignals(True)
        matched = False
        for i in range(dst.count()):
            if dst.itemData(i) == val:
                dst.setCurrentIndex(i)
                matched = True
                break
        if not matched and dst.count() > 0:
            dst.setCurrentIndex(0)
        dst.blockSignals(False)

    def _sync_variation_combos(self, source: str):
        if source == "hub":
            self._sync_combo_by_data(self.combo_hub_variation, self.combo_hole_variation)
        else:
            self._sync_combo_by_data(self.combo_hole_variation, self.combo_hub_variation)

    def _sync_max_ply_combos(self, source: str):
        if source == "hub":
            self._sync_combo_by_data(self.combo_hub_max_ply, self.combo_hole_max_ply)
        else:
            self._sync_combo_by_data(self.combo_hole_max_ply, self.combo_hub_max_ply)

    def _sync_threshold_combos(self, source: str):
        if source == "hub":
            self._sync_combo_by_data(self.combo_hub_threshold, self.combo_hole_threshold)
        else:
            self._sync_combo_by_data(self.combo_hole_threshold, self.combo_hub_threshold)

    def _refresh_hole_hub_level_availability(self):
        levels = self.backend.get_repertoire_levels() if self.backend else []
        can_multi = len(levels) >= 2
        hint = tr_ui("creator.hole_hub_min_levels_hint", "Mind. 2 Levels nötig")
        for row_attr, sub_attr, btn_attr, default_sub in (
            ("hub_row_priority", "lbl_hub_prio_sub", "btn_hub_run_priority", tr_ui("creator.hole_hub_prio_sub", "Häufige Züge in ein wichtigeres Level heben")),
            ("hub_row_level_down", "lbl_hub_down_sub", "btn_hub_run_level_down", tr_ui("creator.hole_hub_down_sub", "Seltene Züge in ein tieferes Level stufen")),
        ):
            row_w = getattr(self, row_attr, None)
            sub_w = getattr(self, sub_attr, None)
            btn_w = getattr(self, btn_attr, None)
            if row_w:
                row_w.setEnabled(can_multi)
            if btn_w:
                btn_w.setEnabled(can_multi)
            if sub_w:
                sub_w.setText(default_sub if can_multi else hint)

    def _refresh_hole_hub_badges(self):
        counts = getattr(self, "_hole_session_counts", {}) or {}
        mapping = {
            "holes": getattr(self, "lbl_hub_badge_holes", None),
            "unanswered": getattr(self, "lbl_hub_badge_unanswered", None),
            "priority": getattr(self, "lbl_hub_badge_priority", None),
            "level_down": getattr(self, "lbl_hub_badge_level_down", None),
            "level_check": getattr(self, "lbl_hub_badge_level_check", None),
        }
        for mode_key, lbl in mapping.items():
            if not lbl:
                continue
            if mode_key not in counts:
                lbl.setVisible(False)
                continue
            cnt = int(counts[mode_key])
            if cnt == 0:
                lbl.setText(tr_ui("creator.hole_hub_badge_clean", "✓ 0"))
                lbl.setStyleSheet(f"""
                    background-color: rgba(22, 163, 74, 0.12);
                    color: #166534;
                    border-radius: {scale(8)}px;
                    padding: {scale(2)}px {scale(7)}px;
                    font-size: {scale(11)}px;
                    font-weight: 700;
                """)
            else:
                lbl.setText(tr_ui("creator.hole_hub_badge_open", "{count} offen", count=cnt))
                lbl.setStyleSheet(f"""
                    background-color: rgba(211, 84, 0, 0.12);
                    color: #9a3412;
                    border-radius: {scale(8)}px;
                    padding: {scale(2)}px {scale(7)}px;
                    font-size: {scale(11)}px;
                    font-weight: 700;
                """)
            lbl.setVisible(True)

    def _refresh_hole_exemption_ui(self):
        mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else None
        count = (
            self.backend.get_hole_exemption_count(mode=mode)
            if (self.backend and hasattr(self.backend, "get_hole_exemption_count"))
            else 0
        )
        if hasattr(self, "lbl_popover_exempt") and self.lbl_popover_exempt:
            if count == 1:
                self.lbl_popover_exempt.setText(tr_ui("creator.hole_popover_ignored_one", "1 Stellung ignoriert"))
            else:
                self.lbl_popover_exempt.setText(tr_ui("creator.hole_popover_ignored_count", "{count} Stellungen ignoriert", count=count))
        if hasattr(self, "btn_popover_clear_exempt") and self.btn_popover_clear_exempt:
            self.btn_popover_clear_exempt.setEnabled(count > 0)
        if hasattr(self, "btn_hole_clear_exempt") and self.btn_hole_clear_exempt:
            can_exempt = mode in ("holes", "unanswered", "level_check", "priority", "level_down", "transpositions")
            self.btn_hole_clear_exempt.setVisible(can_exempt and count > 0)
            if count > 0:
                self.btn_hole_clear_exempt.setText(tr_ui("creator.hole_footer_ignored_reset", "{count} ignoriert · Zurücksetzen", count=count))

    def _set_hole_empty_state(self, state: str):
        if not hasattr(self, "hole_table_stack") or not self.hole_table_stack:
            return
        if state == "table":
            self.hole_table_stack.setCurrentWidget(self.table_holes)
            return
        if state == "scanning":
            self.lbl_hole_empty_icon.setPixmap(get_audit_icon("search", 28, color="#9a3412").pixmap(scale(28), scale(28)))
            self.lbl_hole_empty_title.setText(tr_ui("creator.hole_empty_scanning_title", "Suche läuft…"))
            self.lbl_hole_empty_sub.setText(tr_ui("creator.hole_empty_scanning_sub", "Stellungen werden analysiert…"))
            self.btn_hole_reset_filters.setVisible(False)
        elif state == "clean":
            self.lbl_hole_empty_icon.setPixmap(get_audit_icon("check_circle", 30, color="#15803d").pixmap(scale(30), scale(30)))
            self.lbl_hole_empty_title.setText(tr_ui("creator.hole_empty_clean_title", "Alles abgedeckt!"))
            self.lbl_hole_empty_sub.setText(tr_ui("creator.hole_empty_clean_sub", "Für die aktuellen Filter wurden keine Probleme gefunden."))
            has_filters = bool(
                (hasattr(self, "combo_hole_variation") and self.combo_hole_variation.currentData() is not None)
                or (hasattr(self, "combo_hole_max_ply") and self.combo_hole_max_ply.currentData() is not None)
            )
            self.btn_hole_reset_filters.setVisible(has_filters)
        else:  # idle
            self.lbl_hole_empty_icon.setPixmap(get_audit_icon("search", 26, color="#78716c").pixmap(scale(26), scale(26)))
            mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else ""
            self.lbl_hole_empty_title.setText(self.combo_hole_mode.currentText() if hasattr(self, "combo_hole_mode") else "")
            self.lbl_hole_empty_sub.setText(tr_ui("creator.hole_empty_idle_hint", "Klicke auf Suchen, um die Prüfung zu starten."))
            self.btn_hole_reset_filters.setVisible(False)
        self.hole_table_stack.setCurrentWidget(self.hole_empty_state)

    def _reset_hole_scope_filters(self):
        if hasattr(self, "combo_hole_variation") and self.combo_hole_variation:
            self.combo_hole_variation.setCurrentIndex(0)
        if hasattr(self, "combo_hole_max_ply") and self.combo_hole_max_ply:
            self.combo_hole_max_ply.setCurrentIndex(0)
        self.run_hole_scan()

    def _open_hole_mode_from_hub(self, mode: str, auto_scan: bool = True):
        if not hasattr(self, "combo_hole_mode") or not self.combo_hole_mode:
            return
        idx = self.combo_hole_mode.findData(mode)
        if idx == -1:
            return
        prev_mode = getattr(self, "_active_hole_mode", None)
        already_populated = (prev_mode == mode and self.table_holes.rowCount() > 0 and not getattr(self, "_hole_filters_dirty", False))

        if self.combo_hole_mode.currentIndex() != idx:
            self.combo_hole_mode.setCurrentIndex(idx)
        else:
            self.on_hole_mode_change()
        self.hole_stack.setCurrentIndex(1)

        if mode in ("priority", "level_down"):
            self.update_hole_level_combo()
            if self.combo_hole_level.currentData() is None and self.combo_hole_level.count() > 1:
                self.combo_hole_level.setCurrentIndex(1)

        if auto_scan and not already_populated:
            self.run_hole_scan()
        elif already_populated:
            self.hole_table_stack.setCurrentWidget(self.table_holes)

    def _return_to_hole_hub(self):
        if hasattr(self, "hole_thread") and self.hole_thread and self.hole_thread.isRunning():
            self.stop_hole_scan(silent=True)
        self._refresh_hole_hub_level_availability()
        self._refresh_hole_hub_badges()
        self._refresh_hole_exemption_ui()
        if hasattr(self, "hole_stack") and self.hole_stack:
            self.hole_stack.setCurrentIndex(0)

    def _on_user_hole_filter_activated(self, _index: int = 0):
        mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else None
        if mode in ("holes", "priority", "level_down"):
            self._hole_filters_dirty = True
            if mode in ("priority", "level_down"):
                if hasattr(self, "hole_thread") and self.hole_thread and self.hole_thread.isRunning():
                    self.stop_hole_scan(silent=True)
                if hasattr(self, "table_holes") and self.table_holes:
                    self.table_holes.setRowCount(0)
                if hasattr(self, "lbl_hole_scan_res") and self.lbl_hole_scan_res:
                    self.lbl_hole_scan_res.setText("")
                if hasattr(self, "_set_hole_empty_state"):
                    self._set_hole_empty_state("idle")
            if hasattr(self, "btn_hole_scan") and self.btn_hole_scan and not (hasattr(self, "hole_thread") and self.hole_thread and self.hole_thread.isRunning()):
                self.btn_hole_scan.setStyleSheet(self._hole_primary_btn_style(dirty=True, radius=15))
        elif mode in ("unanswered", "level_check"):
            self.run_hole_scan()

    def _set_hole_table_headers_for_mode(self, mode: str):
        if not hasattr(self, "table_holes") or not self.table_holes:
            return
        self.table_holes.setRowCount(0)
        self.table_holes.setColumnHidden(0, False)
        hdr = self.table_holes.horizontalHeader()
        hdr.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)

        if mode == "holes":
            try:
                cur_depth = int(self.combo_hole_engine_depth.currentText()) if hasattr(self, "combo_hole_engine_depth") else int(self.config.get("hole_engine_depth", 22))
            except (ValueError, TypeError):
                cur_depth = 22
            self.table_holes.setColumnCount(7)
            self.table_holes.setHorizontalHeaderLabels([
                tr_ui("creator.hole_header_pop", "Pop %"),
                tr_ui("creator.hole_header_pos_prio", "Pos. Prio"),
                tr_ui("creator.hole_header_move", "Zug"),
                tr_ui("creator.hole_header_eval_loss_depth", "Verlust (T{depth})", depth=cur_depth),
                tr_ui("creator.hole_header_action_level", "Zu Level"),
                tr_ui("creator.hole_header_inspect", "Ansehen"),
                tr_ui("creator.hole_header_ignore", "Ignor."),
            ])
            hdr_tips = {
                0: tr_ui("creator.hole_header_pop_tooltip", "Globale Wahrscheinlichkeit, diese Stellung zu erreichen und diesen Zug zu sehen"),
                1: tr_ui("creator.hole_header_pos_prio_tooltip", "Wahrscheinlichkeit, dass dieser Zug in genau dieser Stellung gespielt wird"),
                3: tr_ui("creator.hole_engine_depth_tooltip", "Stockfish-Rechentiefe für die Verlust-Analyse unanalysierter Gegnerzüge."),
                5: tr_ui("creator.hole_btn_inspect_tooltip", "Stellung im Analyse-Tab öffnen"),
                6: tr_ui("creator.hole_header_ignore_tooltip", "Stellung in zukünftigen Suchen ignorieren"),
            }
            for col_i, tip in hdr_tips.items():
                hi = self.table_holes.horizontalHeaderItem(col_i)
                if hi:
                    hi.setToolTip(tip)
            hdr.setMinimumSectionSize(scale(42))
            hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
            hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
            self.table_holes.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            if not getattr(self, "_hole_hdr_guard_connected", False):
                self._hole_hdr_guard_connected = True
                hdr.sectionResized.connect(lambda _idx, _old, _new: self._enforce_hole_level_col_min_width())
                hdr.geometriesChanged.connect(self._enforce_hole_level_col_min_width)
            self.table_holes.setStyleSheet(f"""
                QTableWidget {{
                    background-color: transparent;
                    border: none;
                    outline: none;
                    font-size: {scale(11)}px;
                    selection-background-color: #fde8d3;
                    selection-color: {COLORS['brown_text']};
                }}
                QHeaderView::section {{
                    background-color: transparent;
                    color: {COLORS['light_text']};
                    font-weight: 700;
                    font-size: {scale(11)}px;
                    padding: {scale(5)}px {scale(4)}px;
                    border: none;
                    border-bottom: 1px solid rgba(62, 39, 35, 0.10);
                }}
                QTableWidget::item {{
                    border-bottom: 1px solid rgba(62, 39, 35, 0.06);
                    padding: {scale(3)}px {scale(4)}px;
                    border-radius: 0px;
                }}
                QTableWidget::item:hover {{
                    background-color: rgba(211, 84, 0, 0.06);
                }}
                QTableWidget::item:selected {{
                    background-color: #fde8d3;
                    color: {COLORS['brown_text']};
                    border-radius: 0px;
                }}
                {get_tooltip_style()}
            """)
        elif mode == "unanswered":
            self.table_holes.setColumnCount(2)
            self.table_holes.setHorizontalHeaderLabels([
                tr_ui("creator.hole_header_last_move", "Letzter Zug"),
                tr_ui("creator.hole_header_action", "Aktion")
            ])
            hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        elif mode == "transpositions":
            self.table_holes.setColumnCount(3)
            self.table_holes.setHorizontalHeaderLabels([
                tr_ui("creator.hole_header_quality", "Qualität"),
                tr_ui("creator.hole_header_depth_type", "Tiefe / Typ"),
                tr_ui("creator.hole_header_move", "Zug")
            ])
            hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        elif mode == "level_check":
            self.table_holes.setColumnCount(4)
            self.table_holes.setHorizontalHeaderLabels([
                tr_ui("creator.tree_col_info", "Info"),
                tr_ui("creator.tree_col_analysis", "Analyse"),
                tr_ui("creator.tree_col_our_move", "Unser Zug"),
                tr_ui("creator.hole_header_action", "Aktion"),
            ])
            hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        elif mode in ("priority", "level_down"):
            self.table_holes.setColumnCount(4)
            self.table_holes.setHorizontalHeaderLabels([
                tr_ui("creator.hole_header_pop", "Frequenz"),
                tr_ui("creator.hole_header_status", "Status"),
                tr_ui("creator.hole_header_move", "Zug"),
                tr_ui("creator.hole_header_action_level_change", "Level ändern")
            ])
            hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        else:
            self.table_holes.setColumnCount(3)
            self.table_holes.setHorizontalHeaderLabels([
                tr_ui("creator.hole_header_pop", "Frequenz"),
                tr_ui("creator.hole_header_status", "Status"),
                tr_ui("creator.hole_header_move", "Zug")
            ])
            hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)

    def _update_hole_eval_loss_header(self):
        if not hasattr(self, "table_holes") or not self.table_holes:
            return
        mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else None
        if mode != "holes" or self.table_holes.columnCount() < 4:
            return
        try:
            cur_depth = int(self.combo_hole_engine_depth.currentText()) if hasattr(self, "combo_hole_engine_depth") else int(self.config.get("hole_engine_depth", 22))
        except (ValueError, TypeError):
            cur_depth = 22
        hi = self.table_holes.horizontalHeaderItem(3)
        lbl = tr_ui("creator.hole_header_eval_loss_depth", "Verlust (T{depth})", depth=cur_depth)
        if hi:
            hi.setText(lbl)

    def _on_hole_engine_depth_changed(self, text: str):
        """Saves user-selected Stockfish engine depth for hole finder and refreshes column header."""
        self.set_setting("hole_engine_depth", text)
        self._update_hole_eval_loss_header()

    def _on_hole_eval_top_n_changed(self, _index: int = 0):
        """Saves user-selected Top-N limit for Stockfish hole evaluations."""
        if hasattr(self, "combo_hole_eval_top_n") and self.combo_hole_eval_top_n:
            val = self.combo_hole_eval_top_n.currentData()
            self.set_setting("hole_eval_top_n", int(val) if val is not None else 5)
            mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else None
            if mode == "holes":
                self._hole_filters_dirty = True
                if hasattr(self, "btn_hole_scan") and self.btn_hole_scan and not (hasattr(self, "hole_thread") and self.hole_thread and self.hole_thread.isRunning()):
                    self.btn_hole_scan.setStyleSheet(self._hole_primary_btn_style(dirty=True, radius=15))

    def _populate_hole_threshold_combo(self, mode: Optional[str]):
        """Ensures the 'All (Top 50)' (0.0%) option is available only in Missing Opponent Moves mode."""
        combo = getattr(self, "combo_hole_threshold", None)
        if not combo:
            return
        include_top50 = (mode == "holes")
        has_top50 = (combo.findData(0.0) != -1)
        if include_top50 == has_top50:
            return
        prev_val = combo.currentData()
        combo.blockSignals(True)
        combo.clear()
        if include_top50:
            combo.addItem(tr_ui("creator.hole_pop_top50", "Alle (Top 50)"), 0.0)
        for val in (0.1, 0.5, 1.0, 2.0, 5.0, 10.0):
            combo.addItem(f"{val:.1f}%", val)
        idx = combo.findData(prev_val)
        if idx == -1:
            idx = combo.findData(1.0)
        if idx >= 0:
            combo.setCurrentIndex(idx)
        combo.blockSignals(False)

    def on_hole_mode_change(self):
        mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else None
        prev_mode = getattr(self, "_active_hole_mode", None)
        mode_changed = (prev_mode != mode)
        self._active_hole_mode = mode

        if mode_changed:
            self._hole_filters_dirty = False
            if hasattr(self, "hole_thread") and self.hole_thread and self.hole_thread.isRunning():
                self.stop_hole_scan(silent=True)
            if hasattr(self, "lbl_hole_scan_res") and self.lbl_hole_scan_res:
                self.lbl_hole_scan_res.setText("")
            if prev_mode is not None and getattr(self, "_hole_ui_initialized", False) and hasattr(self, "hole_stack") and self.hole_stack:
                self.hole_stack.setCurrentIndex(1)

        is_prio_or_down = (mode in ("priority", "level_down"))
        is_level_check = (mode == "level_check")
        has_threshold = mode in ("holes", "priority", "level_down")

        if hasattr(self, "lbl_hole_threshold") and self.lbl_hole_threshold:
            self.lbl_hole_threshold.setVisible(has_threshold)
            if mode == "level_down":
                self.lbl_hole_threshold.setText(tr_ui("creator.hole_label_max_popularity", "Max. Pop:"))
            else:
                self.lbl_hole_threshold.setText(tr_ui("creator.hole_label_popularity", "Min. Pop:"))
        if hasattr(self, "combo_hole_threshold") and self.combo_hole_threshold:
            self._populate_hole_threshold_combo(mode)
            self.combo_hole_threshold.setVisible(has_threshold)

        if hasattr(self, "lbl_hole_level") and self.lbl_hole_level:
            self.lbl_hole_level.setVisible(is_prio_or_down)
        if hasattr(self, "combo_hole_level") and self.combo_hole_level:
            self.combo_hole_level.setVisible(is_prio_or_down)
        if hasattr(self, "chk_level_health_group_entries") and self.chk_level_health_group_entries:
            self.chk_level_health_group_entries.setVisible(is_level_check)
        if hasattr(self, "btn_level_health_fix_all") and self.btn_level_health_fix_all:
            has_lh_rows = is_level_check and bool(getattr(self, "_last_level_health_results", None))
            self.btn_level_health_fix_all.setVisible(has_lh_rows)
        if hasattr(self, "hole_filter_row_params") and self.hole_filter_row_params:
            self.hole_filter_row_params.setVisible(has_threshold or is_prio_or_down or is_level_check)

        show_var_depth_filters = (mode != "transpositions")
        for attr in ("lbl_hole_variation", "combo_hole_variation", "lbl_hole_max_ply", "combo_hole_max_ply"):
            w = getattr(self, attr, None)
            if w is not None:
                w.setVisible(show_var_depth_filters)

        if is_prio_or_down:
            self.update_hole_level_combo()

        if hasattr(self, "lbl_mode_desc") and self.lbl_mode_desc:
            if mode == "holes":
                self.lbl_mode_desc.setText(tr_ui("creator.hole_mode_holes_desc", "Sucht unbekannte Züge, welche laut Datenbank eine gewisse Popularität haben."))
            elif mode == "unanswered":
                self.lbl_mode_desc.setText(tr_ui("creator.hole_mode_unanswered_desc", "Findet Stellungen, in denen der Gegner gezogen hat, du aber noch keine Antwort im Repertoire hinterlegt hast."))
            elif mode == "priority":
                self.lbl_mode_desc.setText(tr_ui("creator.hole_mode_priority_desc", "Findet Züge ab dem gewählten Level (und tiefer), die häufiger als die angegebene Popularität gespielt werden."))
            elif mode == "level_down":
                self.lbl_mode_desc.setText(tr_ui("creator.hole_mode_level_down_desc", "Findet Züge bis zum gewählten Level (und höher), die seltener als die angegebene Popularität gespielt werden."))
            elif mode == "level_check":
                self.lbl_mode_desc.setText(tr_ui("creator.hole_mode_level_check_desc", "Findet Probleme mit der Level einstufung"))
            elif mode == "transpositions":
                self.lbl_mode_desc.setText(tr_ui("creator.hole_mode_transpositions_desc", "Findet 1- und 2-zügige Überleitungen im gesamten Repertoire, die noch nicht verknüpft sind."))

        if mode_changed:
            self._set_hole_table_headers_for_mode(mode)
            self._set_hole_empty_state("idle")
        self._refresh_hole_exemption_ui()
        self.update_hole_data_warning()

    def update_hole_variation_combo(self):
        """Populates combo_hole_variation and combo_hub_variation with hierarchical V1 -> V2 structure."""
        combos = [c for c in (getattr(self, "combo_hole_variation", None), getattr(self, "combo_hub_variation", None)) if c is not None]
        if not combos:
            return
        prev_data = combos[0].currentData()
        structure = {}
        if self.backend and self.backend.session:
            lang = self.get_notation_lang() if hasattr(self, "get_notation_lang") else None
            structure = self.backend.get_variation_structure(lang=lang)

        for combo in combos:
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(tr_ui("creator.overhaul_variation_all", "Alle Varianten"), userData=None)
            for v1, v2_list in structure.items():
                combo.addItem(v1, userData=(v1, None))
                for v2 in v2_list:
                    combo.addItem(f"  └ {v2}", userData=(v1, v2))
            if prev_data is not None:
                for i in range(combo.count()):
                    if combo.itemData(i) == prev_data:
                        combo.setCurrentIndex(i)
                        break
            combo.blockSignals(False)

    def update_hole_data_warning(self):
        """Checks cached Lichess Explorer coverage for the active repo and updates the Hole Finder warning banner."""
        banner = getattr(self, "hole_data_warning_banner", None)
        lbl = getattr(self, "lbl_hole_data_warning", None)
        if banner is None or lbl is None:
            return

        mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else None
        if not self.backend or not self.backend.session or not self.backend.active_repo_name or mode not in ("holes", "priority", "level_down"):
            banner.setVisible(False)
            return

        elo = self.combo_lichess_cat.currentText() if hasattr(self, "combo_lichess_cat") and self.combo_lichess_cat else "high"
        try:
            from opening_fenix.core.services.hole_finder_service import get_lichess_data_coverage
            cov = get_lichess_data_coverage(self.backend.session, elo_range=elo)
        except Exception:
            banner.setVisible(False)
            return

        total = cov.get("total_positions", 0)
        covered = cov.get("covered_positions", 0)
        pct = cov.get("coverage_pct", 100.0)
        has_req = cov.get("has_requested_elo", True)
        eff_elo = cov.get("effective_elo")

        if total > 0 and covered == 0:
            lbl.setText(
                tr_ui(
                    "creator.hole_warn_no_lichess_data",
                    "⚠️ Noch keine Lichess-Daten geladen. Ohne Lichess-Statistiken kann der Such-Modus keine fehlenden Züge finden."
                )
            )
            banner.setVisible(True)
        elif total > 0 and pct < 50.0:
            lbl.setText(
                tr_ui(
                    "creator.hole_warn_partial_lichess_data",
                    "⚠️ Nur {covered} von {total} Stellungen ({pct}%) haben Lichess-Daten. Unanalysierte Stellungen werden übersprungen.",
                    covered=covered,
                    total=total,
                    pct=f"{pct:.0f}",
                )
            )
            banner.setVisible(True)
        elif not has_req and eff_elo:
            lbl.setText(
                tr_ui(
                    "creator.hole_warn_fallback_elo",
                    "ℹ️ Für '{req}' sind noch keine Lichess-Daten geladen — es wird vorübergehend auf '{eff}' ausgewichen.",
                    req=get_elo_display(elo),
                    eff=get_elo_display(eff_elo),
                )
            )
            banner.setVisible(True)
        else:
            banner.setVisible(False)

    def stop_hole_scan(self, silent: bool = False):
        """Stops the active hole/search scan thread, resets button state and timer safely."""
        if hasattr(self, "hole_thread") and self.hole_thread:
            thread = self.hole_thread
            self.hole_thread = None
            try:
                thread.finished_signal.disconnect()
            except Exception:
                pass
            try:
                thread.item_found_signal.disconnect()
            except Exception:
                pass
            try:
                thread.progress_signal.disconnect()
            except Exception:
                pass
            thread.stop()
            if thread.isRunning():
                if not hasattr(self, "_dying_hole_threads"):
                    self._dying_hole_threads = set()
                self._dying_hole_threads.add(thread)
                thread.finished.connect(lambda t=thread: self._dying_hole_threads.discard(t))
                thread.wait(150)

        if hasattr(self, "hole_anim_timer") and self.hole_anim_timer.isActive():
            self.hole_anim_timer.stop()

        self._stop_hole_eval_queue()
        self._hole_batch_gen = getattr(self, "_hole_batch_gen", 0) + 1
        self._hole_batch_queue = []
        if hasattr(self, "_hole_eval_anim_timer") and self._hole_eval_anim_timer.isActive():
            self._hole_eval_anim_timer.stop()

        self._hole_scan_streamed = False
        self._hole_cached_levels = None
        self._hole_cached_rules = None

        if hasattr(self, "btn_hole_scan") and self.btn_hole_scan:
            self.btn_hole_scan.setEnabled(True)
            self.btn_hole_scan.setText(tr_ui("creator.hole_btn_scan", "Suchen"))
            self.btn_hole_scan.setIcon(get_audit_icon("search", 14))
            self.btn_hole_scan.setToolTip("")
            if hasattr(self, "_hole_primary_btn_style"):
                self.btn_hole_scan.setStyleSheet(self._hole_primary_btn_style(dirty=getattr(self, "_hole_filters_dirty", False), radius=15))

        if not silent and hasattr(self, "lbl_hole_scan_res") and self.lbl_hole_scan_res:
            row_count = self.table_holes.rowCount() if hasattr(self, "table_holes") and self.table_holes else 0
            if row_count > 0:
                self.lbl_hole_scan_res.setText(tr_ui("creator.scan_cancelled_with_count", "Scan abgebrochen ({count} Ergebnisse).", count=row_count))
            else:
                self.lbl_hole_scan_res.setText(tr_ui("creator.scan_cancelled", "Scan abgebrochen."))

    def clear_search_tab(self):
        """Clears search results, stops active scan threads, and resets search tab UI state."""
        self.stop_hole_scan(silent=True)
        self._active_hole_mode = None
        self._hole_scan_repo_name = None
        self._hole_filters_dirty = False
        self._hole_session_counts = {}
        self._last_ignored_hole = None
        if hasattr(self, "_hide_hole_undo_bar"):
            self._hide_hole_undo_bar()

        if hasattr(self, 'lbl_hole_scan_res') and self.lbl_hole_scan_res:
            self.lbl_hole_scan_res.setText("")

        if hasattr(self, 'table_holes') and self.table_holes:
            self.table_holes.setRowCount(0)
            self.table_holes.setColumnHidden(0, False)

        if hasattr(self, 'hole_stack') and self.hole_stack:
            self.hole_stack.setCurrentIndex(0)
        if hasattr(self, '_refresh_hole_hub_level_availability'):
            self._refresh_hole_hub_level_availability()
        if hasattr(self, '_refresh_hole_hub_badges'):
            self._refresh_hole_hub_badges()
        if hasattr(self, '_refresh_hole_exemption_ui'):
            self._refresh_hole_exemption_ui()

        if hasattr(self, 'global_transpos_thread') and self.global_transpos_thread and self.global_transpos_thread.isRunning():
            try:
                self.global_transpos_thread.stop()
                self.global_transpos_thread.wait(500)
            except Exception:
                pass
            self.global_transpos_thread = None

        if hasattr(self, 'btn_global_transpos_scan') and self.btn_global_transpos_scan:
            self.btn_global_transpos_scan.setEnabled(True)
            self.btn_global_transpos_scan.setText(tr_ui("creator.transpos_btn_scan_clean", "Alles scannen"))
            self.btn_global_transpos_scan.setIcon(get_audit_icon("globe", 14, "#9a3412"))
            self.btn_global_transpos_scan.setStyleSheet(self._hole_primary_btn_style(dirty=False, radius=15))

        if hasattr(self, 'lbl_global_transpos_status') and self.lbl_global_transpos_status:
            self.lbl_global_transpos_status.setText("")

        if hasattr(self, '_global_transpos_batch_timer'):
            self._global_transpos_batch_timer.stop()
        self._pending_global_transpos = []
        self.clear_transposition_caches()

        self._global_transpos_results = []
        btn_unadded = getattr(self, 'btn_show_unadded', None) or getattr(self, 'btn_recheck_unadded', None)
        if btn_unadded:
            btn_unadded.blockSignals(True)
            btn_unadded.setChecked(False)
            self._update_show_unadded_btn_style(False)
            btn_unadded.blockSignals(False)
        if hasattr(self, 'table_global_transpositions') and self.table_global_transpositions:
            self.table_global_transpositions.setRowCount(0)
            self.table_global_transpositions.setColumnHidden(3, True)

        self._preset_transposition = None
        self._transposition_highlight_fen = None
        self._transposition_highlight_move = None
        self._search_highlight_fen = None
        self._search_highlight_move = None
        self._pending_back_select_uci = None
        self._pending_back_select_fen = None
        if hasattr(self, "board_widget") and self.board_widget:
            if len(self.board_widget.board.move_stack) > 0:
                self.board_widget.last_move = self.board_widget.board.peek()
            else:
                self.board_widget.last_move = None
            if hasattr(self.board_widget, "_invalidate_snapshot"):
                self.board_widget._invalidate_snapshot()
            self.board_widget.update()

    def update_hole_level_combo(self):
        """Populates combo_hole_level filtering out redundant levels based on active mode."""
        if not hasattr(self, "combo_hole_level") or self.combo_hole_level is None:
            return

        mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode is not None else None
        levels = self.backend.get_repertoire_levels() if self.backend else []

        orders = [lvl['order'] for lvl in levels]
        target_items = []
        if mode == "priority":
            # Promotion: cannot promote the first level (e.g. Level 1);
            # selecting Level N searches N and all deeper levels, promoting directly to orders[idx - 1].
            avail_levels = levels[1:] if len(levels) > 1 else []
            for lvl in avail_levels:
                order = lvl['order']
                idx = orders.index(order)
                target = orders[idx - 1]
                if idx < len(orders) - 1:
                    label = tr_ui(
                        "creator.hole_level_and_deeper",
                        "Level {order} & tiefer (→ L{target})",
                        order=order,
                        target=target,
                    )
                else:
                    label = tr_ui(
                        "creator.hole_level_single_target",
                        "Level {order} ({name}) → L{target}",
                        order=order,
                        name=lvl['name'],
                        target=target,
                    )
                target_items.append((order, label))
        elif mode == "level_down":
            # Demotion: cannot demote the last level;
            # selecting Level N searches N and all higher-priority levels (first..N), demoting directly to orders[idx + 1].
            avail_levels = levels[:-1] if len(levels) > 1 else []
            first_order = orders[0] if orders else 1
            for lvl in avail_levels:
                order = lvl['order']
                idx = orders.index(order)
                target = orders[idx + 1]
                if idx > 0:
                    label = tr_ui(
                        "creator.hole_level_and_higher",
                        "Level {first}–{order} (→ L{target})",
                        first=first_order,
                        order=order,
                        target=target,
                    )
                else:
                    label = tr_ui(
                        "creator.hole_level_single_target",
                        "Level {order} ({name}) → L{target}",
                        order=order,
                        name=lvl['name'],
                        target=target,
                    )
                target_items.append((order, label))
        else:
            avail_levels = levels
            target_items = [(lvl['order'], f"Level {lvl['order']} ({lvl['name']})") for lvl in avail_levels]
        curr_items = [
            (self.combo_hole_level.itemData(i), self.combo_hole_level.itemText(i))
            for i in range(self.combo_hole_level.count())
            if self.combo_hole_level.itemData(i) is not None
        ]
        current_data = self.combo_hole_level.currentData()

        if curr_items == target_items and (current_data in [item[0] for item in target_items] or current_data is None):
            return

        self.combo_hole_level.blockSignals(True)
        self.combo_hole_level.clear()

        if not target_items:
            no_level_text = (
                tr_ui("creator.hole_no_promotion_levels", "Kein Aufstiegs-Level verfügbar")
                if mode == "priority"
                else tr_ui("creator.hole_no_demotion_levels", "Kein Abstiegs-Level verfügbar")
                if mode == "level_down"
                else tr_ui("creator.hole_no_levels", "Keine Level verfügbar")
            )
            self.combo_hole_level.addItem(no_level_text, userData=None)
        else:
            self.combo_hole_level.addItem(tr_ui("creator.hole_choose_level", "Wähle Level..."), userData=None)
            for order, text in target_items:
                self.combo_hole_level.addItem(text, userData=order)

            idx_to_select = 0
            if current_data is not None:
                for i in range(self.combo_hole_level.count()):
                    if self.combo_hole_level.itemData(i) == current_data:
                        idx_to_select = i
                        break
            self.combo_hole_level.setCurrentIndex(idx_to_select)

        self.combo_hole_level.blockSignals(False)

    def get_target_level_for_mode(self, mode: str, current_level: int = None) -> Optional[int]:
        """Calculates the target level for promotion or demotion based on the current level."""
        if not self.backend:
            return None
        if current_level is None:
            if hasattr(self, "combo_hole_level") and self.combo_hole_level:
                current_level = self.combo_hole_level.currentData()
            if current_level is None:
                return None

        levels = self.backend.get_repertoire_levels()
        orders = [lvl['order'] for lvl in levels]
        if current_level not in orders:
            return None

        idx = orders.index(current_level)
        if mode == "priority":
            if idx == 0:
                return None
            return orders[idx - 1]
        elif mode == "level_down":
            if idx >= len(orders) - 1:
                return None
            return orders[idx + 1]
        return None

    def _create_priority_action_cell(self, data: dict, mode: str) -> QWidget:
        """Creates a cell container widget with promote/demote button and position change info for a specific move row."""
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(scale(4), scale(2), scale(4), scale(2))
        layout.setSpacing(scale(8))
        layout.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        selected_lvl = (
            self.combo_hole_level.currentData()
            if hasattr(self, "combo_hole_level") and self.combo_hole_level
            else None
        )
        curr_lvl = data.get('current_level')
        if curr_lvl is None:
            curr_lvl = selected_lvl

        target_level = data.get('target_level')
        if target_level is None:
            basis_lvl = selected_lvl if selected_lvl is not None else curr_lvl
            if basis_lvl is not None:
                target_level = self.get_target_level_for_mode(mode, basis_lvl)

        impact = data.get('impact')
        if impact is None and self.backend and data.get('move_id') and target_level is not None:
            impact = self.backend.get_single_move_level_change_impact(data['move_id'], target_level)

        pos_cnt = impact.get('positions_changed', 0) if impact else 0
        mov_cnt = impact.get('moves_changed', 0) if impact else 0

        btn = QPushButton()
        btn.setFixedHeight(scale(22))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

        is_prio = (mode == "priority")
        if target_level is not None:
            btn_icon = "⬆️" if is_prio else "⬇️"
            btn.setText(f"{btn_icon} L{target_level}")
            btn.setEnabled(True)
            if is_prio:
                btn_tip = tr_ui(
                    "creator.hole_tooltip_promote_row",
                    "Diesen Zug zu Level {target} aufsteigen ({count} Stellungen ändern das Level)",
                    target=target_level,
                    count=pos_cnt
                )
            else:
                btn_tip = tr_ui(
                    "creator.hole_tooltip_demote_row",
                    "Diesen Zug zu Level {target} abstufen ({count} Stellungen ändern das Level)",
                    target=target_level,
                    count=pos_cnt
                )
        else:
            btn.setText("—")
            btn.setEnabled(False)
            btn_tip = ""

        btn.setToolTip(btn_tip)

        if not hasattr(self, "_prio_btn_promote_style") or self._prio_btn_promote_style is None:
            self._prio_btn_promote_style = f"""
                QPushButton {{
                    background-color: rgba(22, 163, 74, 0.13);
                    color: #166534;
                    font-weight: 600;
                    font-size: {scale(10)}px;
                    border-radius: {scale(11)}px;
                    padding: 0 {scale(8)}px;
                    border: 1px solid rgba(22, 163, 74, 0.40);
                }}
                QPushButton:hover {{
                    background-color: rgba(22, 163, 74, 0.22);
                    border-color: rgba(22, 163, 74, 0.65);
                }}
                QPushButton:pressed {{
                    background-color: rgba(22, 163, 74, 0.30);
                }}
                QPushButton:disabled {{
                    background: rgba(0, 0, 0, 0.05);
                    color: rgba(0, 0, 0, 0.3);
                    border-color: rgba(0, 0, 0, 0.08);
                }}
                {get_tooltip_style()}
            """
            self._prio_btn_demote_style = f"""
                QPushButton {{
                    background-color: rgba(211, 84, 0, 0.12);
                    color: #9a3412;
                    font-weight: 600;
                    font-size: {scale(10)}px;
                    border-radius: {scale(11)}px;
                    padding: 0 {scale(8)}px;
                    border: 1px solid rgba(211, 84, 0, 0.38);
                }}
                QPushButton:hover {{
                    background-color: rgba(211, 84, 0, 0.20);
                    border-color: rgba(211, 84, 0, 0.60);
                }}
                QPushButton:pressed {{
                    background-color: rgba(211, 84, 0, 0.28);
                }}
                QPushButton:disabled {{
                    background: rgba(0, 0, 0, 0.05);
                    color: rgba(0, 0, 0, 0.3);
                    border-color: rgba(0, 0, 0, 0.08);
                }}
                {get_tooltip_style()}
            """
            self._prio_lbl_style = f"""
                QLabel {{
                    color: {COLORS['light_text']};
                    font-size: {scale(11)}px;
                    font-weight: 600;
                    background: transparent;
                }}
                {get_tooltip_style()}
            """

        if is_prio:
            btn.setStyleSheet(self._prio_btn_promote_style)
        else:
            btn.setStyleSheet(self._prio_btn_demote_style)

        btn_min_w = btn.fontMetrics().horizontalAdvance(btn.text()) + scale(18)
        btn.setMinimumWidth(max(scale(55), btn_min_w))

        if target_level is not None:
            btn.clicked.connect(lambda checked, d=data, tl=target_level, m=mode: self.apply_single_move_level_action(d, tl, m))

        lbl_info = QLabel()
        if pos_cnt == 1:
            lbl_text = tr_ui("creator.hole_level_change_pos_one", "1 Stellung")
        else:
            lbl_text = tr_ui("creator.hole_level_change_pos_many", "{count} Stellungen", count=pos_cnt)

        lbl_info.setText(lbl_text)
        lbl_info.setStyleSheet(self._prio_lbl_style)
        if target_level is not None:
            detail_tip = tr_ui(
                "creator.hole_level_action_tooltip",
                "Bei Anwendung werden {pos_count} Stellungen ({move_count} Züge) von Level {curr} zu Level {target} verschoben.",
                pos_count=pos_cnt,
                move_count=mov_cnt,
                curr=curr_lvl,
                target=target_level
            )
            lbl_info.setToolTip(detail_tip)

        layout.addWidget(btn)
        layout.addWidget(lbl_info)
        layout.addStretch(1)

        btn_ignore = QPushButton()
        btn_ignore.setIcon(get_audit_icon("close", 12))
        btn_ignore.setIconSize(QSize(scale(12), scale(12)))
        btn_ignore.setFixedSize(scale(22), scale(22))
        btn_ignore.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ignore.setToolTip(tr_ui("creator.hole_inline_ignore_tooltip", "Diese Stellung ignorieren"))
        btn_ignore.setStyleSheet(self._hole_inline_ignore_btn_style())
        btn_ignore.clicked.connect(lambda checked=False, d=data: self.exempt_hole_row(d))
        layout.addWidget(btn_ignore)

        return container

    def _on_hole_level_or_threshold_changed(self):
        if hasattr(self, "hole_thread") and self.hole_thread and self.hole_thread.isRunning():
            self.stop_hole_scan(silent=True)
        if hasattr(self, "combo_hole_mode") and self.combo_hole_mode:
            mode = self.combo_hole_mode.currentData()
            if mode in ("priority", "level_down"):
                if hasattr(self, "table_holes") and self.table_holes:
                    self.table_holes.setRowCount(0)
                if hasattr(self, "lbl_hole_scan_res") and self.lbl_hole_scan_res:
                    self.lbl_hole_scan_res.setText("")
                if hasattr(self, "_set_hole_empty_state"):
                    self._set_hole_empty_state("idle")

    def apply_single_move_level_action(self, data: dict, target_level: int, mode: str):
        """Applies level change to a single move from a table row, refreshes the repertoire, and updates UI."""
        if not data or not self.backend:
            return

        move_id = data.get("move_id")
        if not move_id or target_level is None:
            return

        res = self.backend.apply_single_move_level_change(move_id, target_level)
        if not res.get("success", False):
            return

        # Update board and repertoire tree/views
        self.update_ui_from_fen()
        if hasattr(self, "update_structure_tree"):
            self.update_structure_tree()

        # Remove the row for this move (and any other rows already moved along with it by DAG reconciliation)
        changed_ids = set(res.get("changed_move_ids") or ())
        changed_ids.add(move_id)
        if hasattr(self, "table_holes") and self.table_holes:
            rows_to_del = []
            for r in range(self.table_holes.rowCount()):
                it0 = self.table_holes.item(r, 0)
                if not it0:
                    continue
                row_data = it0.data(Qt.ItemDataRole.UserRole + 10)
                if isinstance(row_data, dict) and row_data.get("move_id") in changed_ids:
                    rows_to_del.append(r)
            for r in reversed(rows_to_del):
                self.table_holes.removeRow(r)

            remaining = self.table_holes.rowCount()
            if hasattr(self, "_hole_session_counts"):
                self._hole_session_counts[mode] = remaining
                if hasattr(self, "_refresh_hole_hub_badges"):
                    self._refresh_hole_hub_badges()
            if remaining == 0:
                self.lbl_hole_scan_res.setText(tr_ui("creator.all_priority_moves_handled", "✓ Alle Züge wurden angepasst."))
                if hasattr(self, "_set_hole_empty_state"):
                    self._set_hole_empty_state("clean")
            else:
                self.lbl_hole_scan_res.setText(tr_ui("creator.hole_results_found", f"✓ {remaining} Ergebnisse gefunden.", count=remaining))

    def _create_level_health_action_cell(self, data: dict) -> QWidget:
        """Creates compact 1-click fix buttons for a Level-Gesundheit row."""
        container = QWidget()
        container.setAutoFillBackground(False)
        layout = QHBoxLayout(container)
        layout.setContentsMargins(scale(4), scale(2), scale(4), scale(2))
        layout.setSpacing(scale(6))

        issue_type = data.get("type", "")
        from_lvl = data.get("from_level", 1)
        to_lvl = data.get("to_level", 1)
        sub_cnt = data.get("subtree_count", 1)
        parent_prio = data.get("parent_priority", 0.0) or 0.0

        primary_style = f"""
            QPushButton {{
                background-color: rgba(211, 84, 0, 0.14);
                color: #9a3412;
                font-weight: 700;
                font-size: {scale(11)}px;
                border-radius: {max(6, scale(12) - 2)}px;
                padding: 0 {scale(10)}px;
                border: 1px solid rgba(211, 84, 0, 0.36);
            }}
            QPushButton:hover {{
                background-color: rgba(211, 84, 0, 0.24);
                border-color: rgba(211, 84, 0, 0.65);
            }}
            {get_tooltip_style()}
        """
        ghost_style = f"""
            QPushButton {{
                background-color: rgba(255, 255, 255, 0.65);
                color: {COLORS['light_text']};
                font-weight: 600;
                font-size: {scale(11)}px;
                border-radius: {max(6, scale(12) - 2)}px;
                padding: 0 {scale(9)}px;
                border: 1px solid rgba(62, 39, 35, 0.18);
            }}
            QPushButton:hover {{
                background-color: rgba(255, 255, 255, 0.92);
                border-color: rgba(211, 84, 0, 0.45);
                color: #9a3412;
            }}
            {get_tooltip_style()}
        """

        if issue_type == "orphaned_move":
            btn_primary = QPushButton(tr_ui("creator.hole_lh_btn_clamp", "→ L{lvl}", lvl=from_lvl))
            btn_primary.setFixedHeight(scale(25))
            btn_primary.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_primary.setStyleSheet(primary_style)
            btn_primary.setMinimumWidth(btn_primary.fontMetrics().horizontalAdvance(btn_primary.text()) + scale(18))
            btn_primary.setToolTip(
                tr_ui(
                    "creator.hole_lh_tip_clamp",
                    "Diesen isolierten Teilbaum ({count} Zug/Züge) sicher auf Level {lvl} anpassen (Eltern-Popularität: {prio:.2f}%).",
                    count=sub_cnt,
                    lvl=from_lvl,
                    prio=parent_prio,
                )
            )
            btn_primary.clicked.connect(lambda checked=False, d=data: self.apply_level_health_row_action(d, "clamp_to_path"))

            btn_secondary = QPushButton(tr_ui("creator.hole_lh_btn_promote_path", "Pfad → L{lvl}", lvl=to_lvl))
            btn_secondary.setFixedHeight(scale(25))
            btn_secondary.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_secondary.setStyleSheet(ghost_style)
            btn_secondary.setMinimumWidth(btn_secondary.fontMetrics().horizontalAdvance(btn_secondary.text()) + scale(18))
            btn_secondary.setToolTip(
                tr_ui(
                    "creator.hole_lh_tip_promote_path",
                    "Den hinführenden aktiven Pfad bis hierher auf Level {lvl} anheben.",
                    lvl=to_lvl,
                )
            )
            btn_secondary.clicked.connect(lambda checked=False, d=data: self.apply_level_health_row_action(d, "promote_path"))

            layout.addWidget(btn_primary)
            layout.addWidget(btn_secondary)
        else:
            btn_primary = QPushButton(tr_ui("creator.hole_lh_btn_promote_reply", "Antwort → L{lvl}", lvl=from_lvl))
            btn_primary.setFixedHeight(scale(25))
            btn_primary.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_primary.setStyleSheet(primary_style)
            btn_primary.setMinimumWidth(btn_primary.fontMetrics().horizontalAdvance(btn_primary.text()) + scale(18))
            btn_primary.setToolTip(
                tr_ui(
                    "creator.hole_lh_tip_promote_reply",
                    "Eigene Antwort auf Level {lvl} anheben, um die Lücke zu schließen.",
                    lvl=from_lvl,
                )
            )
            btn_primary.clicked.connect(lambda checked=False, d=data: self.apply_level_health_row_action(d, "promote_reply"))

            btn_secondary = QPushButton(tr_ui("creator.hole_lh_btn_demote_opp", "Gegner → L{lvl}", lvl=to_lvl))
            btn_secondary.setFixedHeight(scale(25))
            btn_secondary.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_secondary.setStyleSheet(ghost_style)
            btn_secondary.setMinimumWidth(btn_secondary.fontMetrics().horizontalAdvance(btn_secondary.text()) + scale(18))
            btn_secondary.setToolTip(
                tr_ui(
                    "creator.hole_lh_tip_demote_opp",
                    "Eingehende Gegnerzüge auf Level {lvl} absenken.",
                    lvl=to_lvl,
                )
            )
            btn_secondary.clicked.connect(lambda checked=False, d=data: self.apply_level_health_row_action(d, "demote_opponent"))

            layout.addWidget(btn_primary)
            layout.addWidget(btn_secondary)

        layout.addStretch(1)

        btn_ignore = QPushButton()
        btn_ignore.setIcon(get_audit_icon("close", 12))
        btn_ignore.setIconSize(QSize(scale(12), scale(12)))
        btn_ignore.setFixedSize(scale(22), scale(22))
        btn_ignore.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ignore.setToolTip(tr_ui("creator.hole_inline_ignore_tooltip", "Diese Stellung ignorieren"))
        btn_ignore.setStyleSheet(self._hole_inline_ignore_btn_style())
        btn_ignore.clicked.connect(lambda checked=False, d=data: self.exempt_hole_row(d))
        layout.addWidget(btn_ignore)

        return container

    def _on_level_health_group_toggled(self, checked: bool):
        if getattr(self, "_active_hole_mode", None) == "level_check":
            self._render_level_health_table()

    def _render_level_health_table(self):
        holes = list(getattr(self, "_last_level_health_results", []) or [])
        group_entries = bool(
            hasattr(self, "chk_level_health_group_entries")
            and self.chk_level_health_group_entries
            and self.chk_level_health_group_entries.isChecked()
        )
        displayed = (
            [h for h in holes if isinstance(h, dict) and h.get("is_entry_point", True)]
            if group_entries
            else holes
        )
        self._set_hole_table_headers_for_mode("level_check")
        if displayed:
            self.table_holes.setUpdatesEnabled(False)
            try:
                self.table_holes.setRowCount(len(displayed))
                for idx, h in enumerate(displayed):
                    self._add_hole_row(h, "level_check", row=idx)
            finally:
                self.table_holes.setUpdatesEnabled(True)
                self.table_holes.viewport().update()
                self.table_holes.update()

        if hasattr(self, "_set_hole_empty_state"):
            self._set_hole_empty_state("table" if displayed else "clean")
        if hasattr(self, "btn_level_health_fix_all") and self.btn_level_health_fix_all:
            self.btn_level_health_fix_all.setVisible(len(holes) > 0)

        if hasattr(self, "lbl_hole_scan_res") and self.lbl_hole_scan_res:
            if not holes:
                self.lbl_hole_scan_res.setText(tr_ui("creator.hole_results_found", "✓ 0 Ergebnisse gefunden.", count=0))
            elif group_entries and len(displayed) != len(holes):
                self.lbl_hole_scan_res.setText(
                    tr_ui(
                        "creator.hole_lh_grouped_status",
                        "✓ {entries} Ursachen ({total} betroffene Züge)",
                        entries=len(displayed),
                        total=len(holes),
                    )
                )
            else:
                self.lbl_hole_scan_res.setText(tr_ui("creator.hole_results_found", f"✓ {len(displayed)} Ergebnisse gefunden.", count=len(displayed)))

    def apply_level_health_row_action(self, data: dict, strategy: str):
        if not data or not self.backend:
            return
        move_id = data.get("move_id")
        issue_type = data.get("type")
        if not move_id or not issue_type:
            return
        res = self.backend.repair_single_level_health_issue(issue_type, move_id, strategy)
        if not res.get("success", False):
            return
        if hasattr(self, "update_ui_from_fen"):
            self.update_ui_from_fen()
        if hasattr(self, "update_structure_tree"):
            self.update_structure_tree()
        self.run_hole_scan()

    def apply_all_level_health_repairs(self):
        if not self.backend or not self.backend.session:
            return
        var_filter = self.combo_hole_variation.currentData() if hasattr(self, "combo_hole_variation") and self.combo_hole_variation else None
        max_ply = self.combo_hole_max_ply.currentData() if hasattr(self, "combo_hole_max_ply") and self.combo_hole_max_ply else None
        preview = self.backend.preview_level_health_repair(
            gap_strategy="none",
            variation_filter=var_filter,
            max_ply=max_ply,
        )
        iso_cnt = preview.get("isolated_moves", 0)
        entry_cnt = preview.get("isolated_entries", 0)
        gap_pos = preview.get("gap_positions", 0)
        if iso_cnt == 0 and gap_pos == 0:
            return

        dlg = QDialog(self)
        dlg.setWindowTitle(tr_ui("creator.hole_lh_fix_all_title", "Level-Gesundheit reparieren"))
        dlg.setStyleSheet(get_bw_glass_style())
        dlg.setMinimumWidth(scale(460))
        d_layout = QVBoxLayout(dlg)
        d_layout.setContentsMargins(scale(18), scale(16), scale(18), scale(16))
        d_layout.setSpacing(scale(12))

        lbl_sum = QLabel(
            tr_ui(
                "creator.hole_lh_fix_all_summary",
                "• <b>{iso}</b> isolierte Züge aus <b>{entries}</b> Ursache(n) werden sicher auf ihr aktives Pfad-Level angepasst.<br>"
                "• Zuvor wird automatisch ein Sicherheits-Backup erstellt.",
                iso=iso_cnt,
                entries=entry_cnt,
            )
        )
        lbl_sum.setWordWrap(True)
        d_layout.addWidget(lbl_sum)

        rb_group = None
        rb_none = rb_promote = rb_demote = None
        if gap_pos > 0:
            lbl_gaps = QLabel(
                tr_ui(
                    "creator.hole_lh_fix_all_gaps_hdr",
                    "Zusätzlich wurden <b>{gaps}</b> Level-Lücke(n) (eigene Züge) gefunden. Wie sollen Lücken behandelt werden?",
                    gaps=gap_pos,
                )
            )
            lbl_gaps.setWordWrap(True)
            d_layout.addWidget(lbl_gaps)

            rb_group = QButtonGroup(dlg)
            rb_none = QRadioButton(tr_ui("creator.hole_lh_gap_opt_none", "Lücken manuell prüfen (nur isolierte Züge reparieren)"))
            rb_promote = QRadioButton(tr_ui("creator.hole_lh_gap_opt_promote", "Eigene Antworten auf Pfad-Level anheben"))
            rb_demote = QRadioButton(tr_ui("creator.hole_lh_gap_opt_demote", "Eingehende Gegnerzüge absenken"))
            rb_none.setChecked(True)
            for rb in (rb_none, rb_promote, rb_demote):
                rb_group.addButton(rb)
                d_layout.addWidget(rb)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_cancel = QPushButton(tr_ui("creator.btn_cancel", "Abbrechen"))
        btn_cancel.clicked.connect(dlg.reject)
        btn_ok = QPushButton(tr_ui("creator.hole_lh_fix_all_confirm", "Reparatur starten"))
        btn_ok.setProperty("class", "Primary")
        btn_ok.clicked.connect(dlg.accept)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_ok)
        d_layout.addLayout(btn_row)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        gap_strategy = "none"
        if rb_promote and rb_promote.isChecked():
            gap_strategy = "promote_reply"
        elif rb_demote and rb_demote.isChecked():
            gap_strategy = "demote_opponent"

        self.backend.apply_level_health_repair(
            gap_strategy=gap_strategy,
            variation_filter=var_filter,
            max_ply=max_ply,
            create_backup=True,
        )
        if hasattr(self, "update_ui_from_fen"):
            self.update_ui_from_fen()
        if hasattr(self, "update_structure_tree"):
            self.update_structure_tree()
        self.run_hole_scan()

    def _overhaul_emerald_btn_style(self, radius: int = 19) -> str:
        """Restrained soft-emerald glass style for Resume Session CTA."""
        rad = max(6, scale(radius) - 2)
        return f"""
            QPushButton {{
                background-color: rgba(22, 163, 74, 0.13);
                color: #166534;
                border: 1px solid rgba(22, 163, 74, 0.42);
                border-radius: {rad}px;
                padding: 0 {scale(16)}px;
                font-weight: 600;
                font-size: {scale(13)}px;
            }}
            QPushButton:hover {{
                background-color: rgba(22, 163, 74, 0.22);
                border-color: rgba(22, 163, 74, 0.65);
            }}
            QPushButton:pressed {{
                background-color: rgba(22, 163, 74, 0.30);
            }}
            {get_tooltip_style()}
        """

    def _overhaul_progress_style(self, completed: bool = False) -> str:
        chunk_color = "#16a34a" if completed else COLORS['burnt_orange']
        return f"""
            QProgressBar {{
                border: none;
                border-radius: {scale(5)}px;
                background-color: rgba(62, 39, 35, 0.09);
            }}
            QProgressBar::chunk {{
                background-color: {chunk_color};
                border-radius: {scale(5)}px;
            }}
        """


    def run_hole_scan(self):
        if hasattr(self, "hole_thread") and self.hole_thread and self.hole_thread.isRunning():
            self.stop_hole_scan()
            return
            
        target_repo = getattr(self, "active_repo_name", None) or (self.backend.active_repo_name if self.backend else None)
        if not target_repo:
            QMessageBox.warning(
                self,
                tr_ui("creator.dlg_error", "Error"),
                tr_ui("creator.msg_load_repo_first", "Please load a repertoire first."),
            )
            return
            
        mode = self.combo_hole_mode.currentData()
        
        if mode in ("priority", "level_down", "holes"):
            threshold = self.combo_hole_threshold.currentData() if hasattr(self, "combo_hole_threshold") and self.combo_hole_threshold else 1.0
        elif mode == "unanswered":
            threshold = 0.0
        else:
            threshold = 1.0

        if mode in ("priority", "level_down"):
            level = self.combo_hole_level.currentData() if hasattr(self, "combo_hole_level") and self.combo_hole_level else None
            if level is None:
                QMessageBox.warning(self, tr_ui("creator.dlg_error", "Fehler"), tr_ui("creator.dlg_select_level_first", "Bitte wähle zuerst ein Level aus."))
                return
        elif mode == "holes":
            level = self.combo_hole_level.currentData() if hasattr(self, "combo_hole_level") and self.combo_hole_level else None
        else:
            level = None

        if hasattr(self, "hole_stack") and self.hole_stack:
            self.hole_stack.setCurrentIndex(1)
        self._hole_filters_dirty = False
        if hasattr(self, "_hide_hole_undo_bar"):
            self._hide_hole_undo_bar()

        self.btn_hole_scan.setEnabled(True)
        self.btn_hole_scan.setText(tr_ui("creator.hole_btn_stop", "Abbrechen"))
        self.btn_hole_scan.setIcon(get_audit_icon("stop", 14))
        self.btn_hole_scan.setToolTip(tr_ui("creator.hole_btn_stop_tooltip", "Laufende Suche abbrechen"))
        if hasattr(self, "_hole_stop_btn_style"):
            self.btn_hole_scan.setStyleSheet(self._hole_stop_btn_style(radius=15))
        self._hole_dots = 0
        self.hole_anim_timer.start(500)
        self.lbl_hole_scan_res.setText(tr_ui("creator.scan_running", "Scan läuft..."))
        
        # Pre-set headers and reset rows immediately so streaming items populate correctly
        self._set_hole_table_headers_for_mode(mode)
        if hasattr(self, "_set_hole_empty_state"):
            self._set_hole_empty_state("scanning")

        # Elo category and engine parameters
        elo = self.combo_lichess_cat.currentText()
        ep = self.config.get("engine_path", "")
        threads = int(self.combo_threads.currentText()) if hasattr(self, "combo_threads") else 1

        try:
            hole_depth = int(self.combo_hole_engine_depth.currentText()) if hasattr(self, "combo_hole_engine_depth") else 22
        except (ValueError, TypeError):
            hole_depth = 22

        try:
            raw_top_n = self.combo_hole_eval_top_n.currentData() if hasattr(self, "combo_hole_eval_top_n") else self.config.get("hole_eval_top_n", 5)
            top_n_val = int(raw_top_n) if raw_top_n is not None else 5
        except (ValueError, TypeError):
            top_n_val = 5
        max_eval_count = None if top_n_val <= 0 else top_n_val

        if hasattr(self, "hole_thread") and self.hole_thread and self.hole_thread.isRunning():
            self.stop_hole_scan(silent=True)

        if self.backend and self.backend.session:
            try:
                self.backend.session.commit()
            except Exception:
                pass

        btn_unadded = getattr(self, "btn_show_unadded", None) or getattr(self, "btn_recheck_unadded", None)
        recheck = (btn_unadded.isChecked() if btn_unadded else bool(self.config.get("transpos_recheck_unadded", False))) if mode == "transpositions" else False

        self._hole_cached_levels = self.backend.get_repertoire_levels() if self.backend else []
        self._hole_cached_rules = self.get_hole_recommendation_rules()
        self.update_hole_data_warning()

        var_filter = self.combo_hole_variation.currentData() if hasattr(self, "combo_hole_variation") and self.combo_hole_variation else None
        max_ply = self.combo_hole_max_ply.currentData() if hasattr(self, "combo_hole_max_ply") and self.combo_hole_max_ply else None

        hash_val = resolve_engine_hash(self.config.get("engine_hash"))
        max_results = 50 if (mode == "holes" and threshold == 0.0) else None
        self._hole_scan_repo_name = target_repo
        self.hole_thread = HoleFinderThread(
            target_repo,
            self.backend.is_test,
            threshold,
            elo,
            mode,
            level,
            find_rare=(mode == "level_down"),
            engine_path=ep,
            depth=hole_depth,
            threads_count=threads,
            recheck_unadded=recheck,
            hash_size=hash_val,
            variation_filter=var_filter,
            max_ply=max_ply,
            max_results=max_results,
            max_eval_count=max_eval_count,
        )
        self.hole_thread.initial_list_signal.connect(self._on_hole_initial_list)
        self.hole_thread.item_found_signal.connect(self._on_hole_item_found)
        self.hole_thread.finished_signal.connect(self._on_hole_scan_finished)
        self._hole_scan_streamed = (mode in ("transpositions", "holes", "unanswered"))
        self.hole_thread.start()

    def _animate_hole_button(self):
        self._hole_dots = (self._hole_dots + 1) % 4
        dots = "." * (self._hole_dots + 1)
        if hasattr(self, "lbl_hole_scan_res") and self.lbl_hole_scan_res:
            count = self.table_holes.rowCount() if hasattr(self, "table_holes") and self.table_holes else 0
            if count == 0:
                self.lbl_hole_scan_res.setText(f"{tr_ui('creator.scan_running_base', 'Scan läuft')}{dots}")

    def _add_hole_row(self, h, mode, cached_levels=None, cached_rules=None, row=None):
        if hasattr(self, "hole_table_stack") and self.hole_table_stack:
            self.hole_table_stack.setCurrentWidget(self.table_holes)
        if row is None:
            row = self.table_holes.rowCount()
            self.table_holes.insertRow(row)

        if mode == "holes":
            pop_val = h.get('popularity', 0)
            if 0 < pop_val < 0.01:
                pop_text = f"{pop_val:.3f}%"
            elif 0 < pop_val < 0.1:
                pop_text = f"{pop_val:.2f}%"
            else:
                pop_text = f"{pop_val:.1f}%"
            item_pop = QTableWidgetItem(pop_text)
            item_pop.setData(Qt.ItemDataRole.UserRole, h.get('fen'))
            item_pop.setData(Qt.ItemDataRole.UserRole + 10, h)
            if 'move_san' in h:
                item_pop.setData(Qt.ItemDataRole.UserRole + 1, h['move_san'])
            item_pop.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table_holes.setItem(row, 0, item_pop)

            pos_prio_val = h.get('pos_prio')
            if pos_prio_val is not None:
                if 0 < pos_prio_val < 0.1:
                    prio_text = f"{pos_prio_val:.2f}%"
                else:
                    prio_text = f"{pos_prio_val:.1f}%"
            else:
                prio_text = "—"
            it_prio = QTableWidgetItem(prio_text)
            it_prio.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_prio.setForeground(QBrush(QColor(COLORS['light_text'])))
            it_prio.setData(Qt.ItemDataRole.UserRole + 10, h)
            self.table_holes.setItem(row, 1, it_prio)

            raw_move = h.get('move_san', '—')
            fen = h.get('fen', '')
            disp_move = format_move_notation(fen, raw_move, ply_depth=h.get('ply_depth'))
            it_move = QTableWidgetItem(disp_move)
            f = it_move.font()
            f.setBold(True)
            it_move.setFont(f)
            it_move.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_move.setData(Qt.ItemDataRole.UserRole + 10, h)
            self.table_holes.setItem(row, 2, it_move)

            self._populate_hole_eval_cell(row, h)

            cell_widget = self._create_hole_level_cell(h, cached_levels=cached_levels, cached_rules=cached_rules)
            self.table_holes.setCellWidget(row, 4, cell_widget)

            # Col 5: Explicit Inspect button to jump to Analysis tab
            inspect_container = _ClickableCellContainer(on_bg_click=lambda d=h: self._activate_hole_by_data(d))
            ins_l = QHBoxLayout(inspect_container)
            ins_l.setContentsMargins(scale(2), scale(1), scale(2), scale(1))
            ins_l.setAlignment(Qt.AlignmentFlag.AlignCenter)
            btn_inspect = QPushButton(tr_ui("creator.hole_btn_inspect", "Ansehen"))
            btn_inspect.setFixedHeight(scale(23))
            btn_inspect.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_inspect.setToolTip(tr_ui("creator.hole_btn_inspect_tooltip", "Stellung im Analyse-Tab öffnen"))
            btn_inspect.setStyleSheet(f"""
                QPushButton {{
                    background-color: rgba(255, 255, 255, 0.78);
                    color: {COLORS['brown_text']};
                    font-weight: 600;
                    font-size: {scale(10)}px;
                    border-radius: {max(5, scale(11) - 2)}px;
                    padding: 0 {scale(7)}px;
                    border: 1px solid rgba(62, 39, 35, 0.18);
                }}
                QPushButton:hover {{
                    background-color: rgba(211, 84, 0, 0.12);
                    color: #9a3412;
                    border-color: rgba(211, 84, 0, 0.45);
                }}
                {get_tooltip_style()}
            """)
            btn_inspect.clicked.connect(lambda checked, d=h: self.open_hole_in_analysis(d))
            ins_l.addWidget(btn_inspect)
            self.table_holes.setCellWidget(row, 5, inspect_container)

            # Col 6: Dedicated Ignore button column
            ignore_container = _ClickableCellContainer(on_bg_click=lambda d=h: self._activate_hole_by_data(d))
            ign_l = QHBoxLayout(ignore_container)
            ign_l.setContentsMargins(scale(2), scale(1), scale(2), scale(1))
            ign_l.setAlignment(Qt.AlignmentFlag.AlignCenter)
            btn_ignore = QPushButton()
            btn_ignore.setIcon(get_audit_icon("close", 12))
            btn_ignore.setIconSize(QSize(scale(12), scale(12)))
            btn_ignore.setFixedSize(scale(22), scale(22))
            btn_ignore.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_ignore.setToolTip(tr_ui("creator.hole_inline_ignore_tooltip", "Diese Stellung ignorieren"))
            btn_ignore.setStyleSheet(self._hole_inline_ignore_btn_style())
            btn_ignore.clicked.connect(lambda checked, d=h: self.exempt_hole_row(d))
            ign_l.addWidget(btn_ignore)
            self.table_holes.setCellWidget(row, 6, ignore_container)

        elif mode == "unanswered":
            last_move = h.get('last_move_san', '—')
            fen = h.get('fen', '')
            from_fen = h.get('from_fen', fen)
            disp_move = format_move_notation(from_fen, last_move, ply_depth=h.get('ply_depth')) if last_move != '—' else '—'
            it_last_move = QTableWidgetItem(str(disp_move))
            f = it_last_move.font()
            f.setBold(True)
            it_last_move.setFont(f)
            it_last_move.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_last_move.setData(Qt.ItemDataRole.UserRole, fen)
            it_last_move.setData(Qt.ItemDataRole.UserRole + 10, h)
            if 'last_move_san' in h:
                it_last_move.setData(Qt.ItemDataRole.UserRole + 1, h['last_move_san'])
            self.table_holes.setItem(row, 0, it_last_move)

            btn_answer = QPushButton(tr_ui("creator.btn_find_answer", "Antwort finden →"))
            btn_answer.setFixedHeight(scale(26))
            btn_answer.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_answer.setStyleSheet(f"""
                QPushButton {{
                    background-color: rgba(211, 84, 0, 0.12);
                    color: #9a3412;
                    font-weight: 600;
                    font-size: {scale(11)}px;
                    border-radius: {max(6, scale(13) - 2)}px;
                    padding: 0 {scale(12)}px;
                    border: 1px solid rgba(211, 84, 0, 0.36);
                }}
                QPushButton:hover {{
                    background-color: rgba(211, 84, 0, 0.20);
                    border-color: rgba(211, 84, 0, 0.60);
                }}
            """)
            btn_answer.clicked.connect(lambda checked, d=h: self.go_to_unanswered_hole(d))

            btn_ignore = QPushButton()
            btn_ignore.setIcon(get_audit_icon("close", 12))
            btn_ignore.setIconSize(QSize(scale(12), scale(12)))
            btn_ignore.setFixedSize(scale(22), scale(22))
            btn_ignore.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_ignore.setToolTip(tr_ui("creator.hole_inline_ignore_tooltip", "Diese Stellung ignorieren"))
            btn_ignore.setStyleSheet(self._hole_inline_ignore_btn_style())
            btn_ignore.clicked.connect(lambda checked, d=h: self.exempt_hole_row(d))

            container = QWidget()
            container.setAutoFillBackground(False)
            c_layout = QHBoxLayout(container)
            c_layout.setContentsMargins(scale(6), scale(2), scale(6), scale(2))
            c_layout.setSpacing(scale(6))
            c_layout.addStretch(1)
            c_layout.addWidget(btn_answer)
            c_layout.addStretch(1)
            c_layout.addWidget(btn_ignore)
            self.table_holes.setCellWidget(row, 1, container)

        elif h.get('type') in ('transposition_1', 'transposition_2'):
            d = h.get('depth', 1)
            q = h.get('quality', '')
            q_label = h.get('quality_label', '')

            if d == 1:
                item_pop = QTableWidgetItem("—")
                item_pop.setForeground(QBrush(QColor(COLORS['light_text'])))
            else:
                if not q_label:
                    q_label = tr_ui("creator.tag_quality_excellent", "🟢 Ausgezeichnet") if q == "ausgezeichnet" else tr_ui("creator.tag_quality_sound", "🟡 Solide")
                item_pop = QTableWidgetItem(q_label)
                is_exc = (q == 'ausgezeichnet') or (q_label and '🟢' in q_label)
                if is_exc:
                    item_pop.setForeground(QBrush(QColor(COLORS['success_green'])))
                else:
                    item_pop.setForeground(QBrush(QColor("#f1c40f")))

            item_pop.setData(Qt.ItemDataRole.UserRole, h['fen'])
            item_pop.setData(Qt.ItemDataRole.UserRole + 10, h)
            if 'move_san' in h:
                item_pop.setData(Qt.ItemDataRole.UserRole + 1, h['move_san'])
            if 'target_fen' in h:
                item_pop.setData(Qt.ItemDataRole.UserRole + 2, h['target_fen'])

            t_str = tr_ui("creator.tag_transpos_1", "1-ZUG (GEGNER)") if d == 1 else tr_ui("creator.tag_transpos_2", "2-ZÜGE")
            item_type = QTableWidgetItem(t_str)
            item_type.setForeground(QBrush(QColor("#3498db" if d == 1 else "#9b59b6")))

            move_seq = h.get('move_san', '—')
            fen = h.get('fen', '')
            disp_move = format_move_notation(fen, move_seq, ply_depth=h.get('ply_depth'))
            it_move = QTableWidgetItem(disp_move)
            it_move.setData(Qt.ItemDataRole.UserRole + 10, h)

            item_pop.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            item_type.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_move.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table_holes.setItem(row, 0, item_pop)
            self.table_holes.setItem(row, 1, item_type)
            self.table_holes.setItem(row, 2, it_move)

        else:
            pop_val = h.get('popularity', 0)
            item_pop = QTableWidgetItem(f"{pop_val:.1f}%")
            item_pop.setData(Qt.ItemDataRole.UserRole, h.get('fen'))
            item_pop.setData(Qt.ItemDataRole.UserRole + 10, h)
            if 'move_san' in h:
                item_pop.setData(Qt.ItemDataRole.UserRole + 1, h['move_san'])
            
            item_type = QTableWidgetItem(h.get('type', '').upper())
            raw_move = h.get('move_san', '—')
            if h.get('type') == 'user':
                item_type.setForeground(QBrush(QColor(COLORS['success_green'])))
                item_type.setText(tr_ui("creator.tag_user", "BENUTZER"))
            elif h.get('type') == 'opponent':
                item_type.setForeground(QBrush(QColor(COLORS['error_red'])))
                item_type.setText(tr_ui("creator.tag_opponent", "GEGNER"))
            elif h.get('type') == 'priority_check':
                curr_l = h.get('current_level')
                if mode == "level_down":
                    item_type.setForeground(QBrush(QColor(COLORS['error_red'])))
                    tag_txt = tr_ui("creator.tag_too_rare", "ZU SELTEN?")
                else:
                    item_type.setForeground(QBrush(QColor("#f39c12")))
                    tag_txt = tr_ui("creator.tag_too_important", "ZU WICHTIG?")
                item_type.setText(f"L{curr_l} · {tag_txt}" if curr_l is not None else tag_txt)
            elif h.get('type') == 'level_mismatch':
                item_type.setForeground(QBrush(QColor("#9b59b6")))
                item_type.setText(tr_ui("creator.tag_promotion", "AUFSTIEG"))
                if 'from_level' in h and 'to_level' in h:
                    item_pop.setText(f"L{h['from_level']}→L{h['to_level']}")
            elif h.get('type') == 'orphaned_move':
                item_type.setForeground(QBrush(QColor(COLORS['error_red'])))
                item_type.setText(tr_ui("creator.tag_isolated", "ISOLIERT"))
                sub_cnt = h.get('subtree_count', 1)
                if sub_cnt > 1:
                    item_pop.setText(tr_ui("creator.hole_lh_subtree_count", "{count} Züge", count=sub_cnt))
                    item_pop.setToolTip(
                        tr_ui(
                            "creator.hole_lh_subtree_tip",
                            "1 Einstiegszug + {rest} isolierte Folgezüge",
                            rest=sub_cnt - 1,
                        )
                    )
                else:
                    item_pop.setText(tr_ui("creator.tag_inconsistent", "Unstimmig"))
                if 'from_level' in h and 'to_level' in h:
                    raw_move = f"{raw_move} (L{h['from_level']}→L{h['to_level']})"
            elif h.get('type') == 'repertoire_gap':
                item_type.setForeground(QBrush(QColor(COLORS['error_red'])))
                item_type.setText(tr_ui("creator.tag_gap", "LÜCKE"))
                item_pop.setText(tr_ui("creator.tag_unfinished", "Unfertig"))

            fen = h.get('fen', '')
            disp_move = format_move_notation(fen, raw_move, ply_depth=h.get('ply_depth'))
            it_move = QTableWidgetItem(disp_move)
            it_move.setData(Qt.ItemDataRole.UserRole + 10, h)

            item_pop.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            item_type.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_move.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table_holes.setItem(row, 0, item_pop)
            self.table_holes.setItem(row, 1, item_type)
            self.table_holes.setItem(row, 2, it_move)

            if mode in ("priority", "level_down"):
                cell_action = self._create_priority_action_cell(h, mode)
                self.table_holes.setCellWidget(row, 3, cell_action)
            elif mode == "level_check":
                cell_action = self._create_level_health_action_cell(h)
                self.table_holes.setCellWidget(row, 3, cell_action)

    def _activate_hole_by_data(self, data: dict):
        """Selects the matching row and activates it (used when clicking empty cell widget background)."""
        if not data or not hasattr(self, "table_holes") or not self.table_holes:
            return
        target_row = self._find_hole_row_index(data)
        if target_row < 0:
            return
        self.table_holes.selectRow(target_row)
        item0 = self.table_holes.item(target_row, 0)
        if item0:
            self._handle_hole_item_activated(item0)

    def _find_hole_row_index(self, data: dict) -> int:
        if not data or not hasattr(self, "table_holes") or not self.table_holes:
            return -1
        fen = data.get("fen") or ""
        norm_fen = " ".join(str(fen).strip().split(" ")[:4]) if fen else ""
        uci = str(data.get("move_uci") or "").strip().lower()
        for r in range(self.table_holes.rowCount()):
            it0 = self.table_holes.item(r, 0)
            if not it0:
                continue
            d = it0.data(Qt.ItemDataRole.UserRole + 10)
            if isinstance(d, dict) and d is data:
                return r
            if norm_fen and isinstance(d, dict):
                r_fen = " ".join(str(d.get("fen") or "").strip().split(" ")[:4])
                r_uci = str(d.get("move_uci") or "").strip().lower()
                if r_fen == norm_fen and (not uci or r_uci == uci):
                    return r
        return -1

    def _enforce_hole_level_col_min_width(self):
        """Prevents Col 4 (Add to Level) from ever being crushed below its compact dropdown width."""
        if getattr(self, "_in_hole_col_guard", False):
            return
        if not hasattr(self, "table_holes") or not self.table_holes:
            return
        if hasattr(self, "combo_hole_mode") and self.combo_hole_mode and self.combo_hole_mode.currentData() != "holes":
            return
        if self.table_holes.columnCount() < 7:
            return
        hdr = self.table_holes.horizontalHeader()
        min_col_w = scale(96)
        self._in_hole_col_guard = True
        try:
            other_w = sum(self.table_holes.columnWidth(c) for c in range(7) if c != 4)
            avail_w = self.table_holes.viewport().width()
            if avail_w > 0 and (avail_w - other_w) < min_col_w:
                if hdr.sectionResizeMode(4) != QHeaderView.ResizeMode.Fixed or self.table_holes.columnWidth(4) < min_col_w:
                    hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
                    self.table_holes.setColumnWidth(4, min_col_w)
            else:
                if hdr.sectionResizeMode(4) != QHeaderView.ResizeMode.Stretch:
                    hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        finally:
            self._in_hole_col_guard = False

    def _has_configured_hole_engine(self) -> bool:
        import os
        ep = self.config.get("engine_path", "") if hasattr(self, "config") and isinstance(self.config, dict) else ""
        return bool(ep and os.path.exists(ep))

    def _populate_hole_eval_cell(self, row: int, h: dict):
        fen = h.get("fen", "")
        loss = h.get("eval_loss") if h.get("eval_loss") is not None else h.get("engine_loss")
        eval_depth = h.get("eval_depth")
        if eval_depth is None:
            try:
                eval_depth = int(self.combo_hole_engine_depth.currentText()) if hasattr(self, "combo_hole_engine_depth") else int(self.config.get("hole_engine_depth", 22))
            except (ValueError, TypeError):
                eval_depth = 22

        # Clear any previous cell widget when transitioning to text item
        if loss is not None or h.get("eval_pending") or not h.get("eval_skipped") or not self._has_configured_hole_engine():
            if self.table_holes.cellWidget(row, 3) is not None:
                self.table_holes.removeCellWidget(row, 3)

        if loss is not None:
            if loss < 0.005:
                it_loss = QTableWidgetItem("0.00")
                it_loss.setForeground(QBrush(QColor("#15803d")))
                it_loss.setToolTip(
                    tr_ui("creator.hole_eval_best_tooltip", "Bester Engine-Zug (Tiefe {depth})", depth=eval_depth)
                )
            else:
                it_loss = QTableWidgetItem(f"+{loss:.2f}")
                if loss <= 0.20:
                    it_loss.setForeground(QBrush(QColor("#15803d")))
                elif loss <= 0.60:
                    it_loss.setForeground(QBrush(QColor("#b45309")))
                elif loss <= 1.50:
                    it_loss.setForeground(QBrush(QColor("#c2410c")))
                else:
                    it_loss.setForeground(QBrush(QColor("#b91c1c")))
                best_uci = h.get("best_move_uci")
                best_disp = best_uci or "—"
                if best_uci and fen:
                    try:
                        tb = chess.Board(fen)
                        bm = chess.Move.from_uci(best_uci)
                        if bm in tb.legal_moves:
                            best_disp = tb.san(bm)
                    except Exception:
                        pass
                it_loss.setToolTip(
                    tr_ui("creator.hole_eval_loss_tooltip", "Bester Engine-Zug: {best} (Tiefe {depth})", best=best_disp, depth=eval_depth)
                )
            lf = it_loss.font()
            lf.setBold(True)
            it_loss.setFont(lf)
        elif h.get("eval_pending"):
            phase = getattr(self, "_hole_eval_anim_phase", 0) % len(_EVAL_DOT_FRAMES)
            it_loss = QTableWidgetItem(_EVAL_DOT_FRAMES[phase])
            it_loss.setForeground(QBrush(QColor(COLORS["burnt_orange"])))
            lf = it_loss.font()
            lf.setBold(True)
            it_loss.setFont(lf)
            it_loss.setToolTip(tr_ui("creator.hole_eval_analyzing_tooltip", "Engine analysis in progress…"))
            if hasattr(self, "_hole_eval_anim_timer") and not self._hole_eval_anim_timer.isActive():
                self._hole_eval_anim_timer.start()
        elif h.get("eval_skipped"):
            try:
                top_n_cur = int(self.combo_hole_eval_top_n.currentData()) if hasattr(self, "combo_hole_eval_top_n") else int(self.config.get("hole_eval_top_n", 5))
            except (ValueError, TypeError):
                top_n_cur = 5
            if self._has_configured_hole_engine() and h.get("move_uci"):
                it_loss = QTableWidgetItem("")
                it_loss.setData(Qt.ItemDataRole.UserRole + 10, h)
                it_loss.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table_holes.setItem(row, 3, it_loss)
                btn_container = _ClickableCellContainer(on_bg_click=lambda d=h: self._activate_hole_by_data(d))
                bl = QHBoxLayout(btn_container)
                bl.setContentsMargins(scale(2), scale(1), scale(2), scale(1))
                bl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                btn_eval = QPushButton("⚡")
                btn_eval.setFixedSize(scale(28), scale(22))
                btn_eval.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_eval.setToolTip(
                    tr_ui("creator.hole_btn_eval_move_tooltip", "Calculate engine evaluation for this move")
                )
                btn_eval.setStyleSheet(f"""
                    QPushButton {{
                        background-color: rgba(255, 255, 255, 0.72);
                        color: {COLORS['brown_text']};
                        font-size: {scale(10)}px;
                        border-radius: {scale(6)}px;
                        border: 1px solid rgba(62, 39, 35, 0.16);
                        padding: 0;
                    }}
                    QPushButton:hover {{
                        background-color: rgba(211, 84, 0, 0.12);
                        border-color: rgba(211, 84, 0, 0.45);
                    }}
                    {get_tooltip_style()}
                """)
                btn_eval.clicked.connect(lambda checked, d=h: self._request_single_hole_eval(d))
                bl.addWidget(btn_eval)
                self.table_holes.setCellWidget(row, 3, btn_container)
                return
            it_loss = QTableWidgetItem("—")
            it_loss.setForeground(QBrush(QColor(COLORS["light_text"])))
            it_loss.setToolTip(
                tr_ui("creator.hole_eval_skipped_tooltip", "Nicht berechnet (außerhalb der Top-{count}-Einstellung)", count=top_n_cur)
            )
        else:
            it_loss = QTableWidgetItem("n/a")
            it_loss.setForeground(QBrush(QColor(COLORS["light_text"])))
            it_loss.setToolTip(tr_ui("creator.hole_eval_unavailable_tooltip", "Engine-Bewertung nicht verfügbar"))

        it_loss.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        it_loss.setData(Qt.ItemDataRole.UserRole + 10, h)
        self.table_holes.setItem(row, 3, it_loss)

    def _tick_hole_eval_anim(self):
        """Cycles jumping '• · ·' animation only on rows with eval_pending=True; auto-stops when idle."""
        if not hasattr(self, "table_holes") or not self.table_holes:
            self._hole_eval_anim_timer.stop()
            return
        self._hole_eval_anim_phase = (getattr(self, "_hole_eval_anim_phase", 0) + 1) % len(_EVAL_DOT_FRAMES)
        frame = _EVAL_DOT_FRAMES[self._hole_eval_anim_phase]
        any_pending = False
        for r in range(self.table_holes.rowCount()):
            it0 = self.table_holes.item(r, 0)
            if not it0:
                continue
            d = it0.data(Qt.ItemDataRole.UserRole + 10)
            if isinstance(d, dict) and d.get("eval_pending") and d.get("eval_loss") is None and d.get("engine_loss") is None:
                any_pending = True
                it3 = self.table_holes.item(r, 3)
                if it3:
                    it3.setText(frame)
        if not any_pending:
            self._hole_eval_anim_timer.stop()

    def _on_hole_initial_list(self, holes, mode):
        """Populates all discovered holes in batched chunks so the UI never freezes on large filters."""
        scan_repo = getattr(self, "_hole_scan_repo_name", None)
        current_repo = getattr(self, "active_repo_name", None) or (self.backend.active_repo_name if self.backend else None)
        if scan_repo and current_repo and scan_repo != current_repo:
            return
        if hasattr(self, "combo_hole_mode") and self.combo_hole_mode and self.combo_hole_mode.currentData() != mode:
            return

        self._hole_batch_gen = getattr(self, "_hole_batch_gen", 0) + 1
        gen = self._hole_batch_gen
        self._hole_batch_queue = list(holes or [])
        self._hole_batch_mode = mode
        self._hole_batch_idx = 0

        self.table_holes.setRowCount(0)
        total = len(self._hole_batch_queue)
        if total == 0:
            return
        if hasattr(self, "_set_hole_empty_state"):
            self._set_hole_empty_state("table")
        self.lbl_hole_scan_res.setText(tr_ui("creator.hole_streaming_status", "Scan läuft... {count} Ergebnisse gefunden.", count=total))
        self._pump_hole_batch(gen, chunk_size=60)

    def _pump_hole_batch(self, gen: int, chunk_size: int = 80):
        if gen != getattr(self, "_hole_batch_gen", 0):
            return
        queue = getattr(self, "_hole_batch_queue", [])
        idx = getattr(self, "_hole_batch_idx", 0)
        mode = getattr(self, "_hole_batch_mode", "holes")
        if idx >= len(queue):
            self._hole_batch_queue = []
            self._enforce_hole_level_col_min_width()
            return
        end = min(len(queue), idx + chunk_size)
        cached_levels = getattr(self, "_hole_cached_levels", None)
        cached_rules = getattr(self, "_hole_cached_rules", None)
        self.table_holes.setUpdatesEnabled(False)
        try:
            for i in range(idx, end):
                self._add_hole_row(queue[i], mode, cached_levels=cached_levels, cached_rules=cached_rules)
        finally:
            self.table_holes.setUpdatesEnabled(True)
            self.table_holes.viewport().update()
        self._hole_batch_idx = end
        self._enforce_hole_level_col_min_width()
        if end < len(queue):
            QTimer.singleShot(15, lambda g=gen: self._pump_hole_batch(g, chunk_size=80))
        else:
            self._hole_batch_queue = []

    def _request_single_hole_eval(self, data: dict):
        if not data or not data.get("fen") or not data.get("move_uci"):
            return
        if not self._has_configured_hole_engine():
            return
        data["eval_pending"] = True
        data["eval_skipped"] = False
        row = self._find_hole_row_index(data)
        if row >= 0:
            it0 = self.table_holes.item(row, 0)
            if it0:
                it0.setData(Qt.ItemDataRole.UserRole + 10, data)
            self._populate_hole_eval_cell(row, data)
        self._enqueue_hole_eval(data["fen"], data["move_uci"])

    def _enqueue_hole_eval(self, fen: str, move_uci: str):
        ep = self.config.get("engine_path", "")
        if not ep:
            return
        try:
            hole_depth = int(self.combo_hole_engine_depth.currentText()) if hasattr(self, "combo_hole_engine_depth") else int(self.config.get("hole_engine_depth", 22))
        except (ValueError, TypeError):
            hole_depth = 22
        threads = int(self.combo_threads.currentText()) if hasattr(self, "combo_threads") else 1
        hash_val = resolve_engine_hash(self.config.get("engine_hash"))

        t = getattr(self, "_hole_eval_thread", None)
        if t is None or not t.isRunning():
            t = HoleEvalQueueThread(
                engine_path=ep,
                depth=hole_depth,
                threads_count=threads,
                hash_size=hash_val,
                parent=self,
            )
            t.eval_done_signal.connect(self._on_single_hole_eval_done)
            self._hole_eval_thread = t
            t.enqueue(fen, move_uci)
            t.start()
        else:
            t.enqueue(fen, move_uci)

    def _stop_hole_eval_queue(self):
        t = getattr(self, "_hole_eval_thread", None)
        self._hole_eval_thread = None
        if t is not None:
            try:
                t.eval_done_signal.disconnect()
            except Exception:
                pass
            t.stop()
            if t.isRunning():
                if not hasattr(self, "_dying_hole_threads"):
                    self._dying_hole_threads = set()
                self._dying_hole_threads.add(t)
                t.finished.connect(lambda th=t: self._dying_hole_threads.discard(th))
                t.wait(150)

    def _on_single_hole_eval_done(self, clean_fen: str, move_uci: str, res: dict):
        if not hasattr(self, "table_holes") or not self.table_holes:
            return
        row = self._find_hole_row_index({"fen": clean_fen, "move_uci": move_uci})
        if row < 0:
            return
        it0 = self.table_holes.item(row, 0)
        if not it0:
            return
        d = it0.data(Qt.ItemDataRole.UserRole + 10)
        if not isinstance(d, dict):
            return
        d.update(res)
        d["eval_pending"] = False
        d["eval_skipped"] = False
        it0.setData(Qt.ItemDataRole.UserRole + 10, d)
        self._populate_hole_eval_cell(row, d)
        cell_w = self._create_hole_level_cell(d)
        self.table_holes.setCellWidget(row, 4, cell_w)

    def _ensure_top_n_holes_evaluated(self):
        """When a move is added/ignored, auto-enqueues eval for any newly exposed Top-N row missing eval."""
        if not hasattr(self, "table_holes") or not self.table_holes:
            return
        if not hasattr(self, "combo_hole_mode") or not self.combo_hole_mode or self.combo_hole_mode.currentData() != "holes":
            return
        if not self._has_configured_hole_engine():
            return
        try:
            raw_top_n = self.combo_hole_eval_top_n.currentData() if hasattr(self, "combo_hole_eval_top_n") else self.config.get("hole_eval_top_n", 5)
            top_n = int(raw_top_n) if raw_top_n is not None else 5
        except (ValueError, TypeError):
            top_n = 5
        if top_n <= 0:
            return
        limit = min(top_n, self.table_holes.rowCount())
        for r in range(limit):
            it0 = self.table_holes.item(r, 0)
            if not it0:
                continue
            d = it0.data(Qt.ItemDataRole.UserRole + 10)
            if not isinstance(d, dict):
                continue
            has_eval = (d.get("eval_loss") is not None) or (d.get("engine_loss") is not None)
            if not has_eval and not d.get("eval_pending") and d.get("move_uci") and d.get("fen"):
                d["eval_pending"] = True
                d["eval_skipped"] = False
                it0.setData(Qt.ItemDataRole.UserRole + 10, d)
                self._populate_hole_eval_cell(r, d)
                self._enqueue_hole_eval(d["fen"], d["move_uci"])

    def _on_hole_item_found(self, h, mode):
        scan_repo = getattr(self, "_hole_scan_repo_name", None)
        current_repo = getattr(self, "active_repo_name", None) or (self.backend.active_repo_name if self.backend else None)
        if scan_repo and current_repo and scan_repo != current_repo:
            return
        if hasattr(self, "combo_hole_mode") and self.combo_hole_mode:
            current_mode = self.combo_hole_mode.currentData()
            if current_mode != mode:
                return

        cached_levels = getattr(self, "_hole_cached_levels", None)
        cached_rules = getattr(self, "_hole_cached_rules", None)

        # If row already exists (from initial batched list), update eval & level recommendation in-place
        if mode == "holes":
            existing_row = self._find_hole_row_index(h)
            if existing_row >= 0:
                it0 = self.table_holes.item(existing_row, 0)
                if it0:
                    d = it0.data(Qt.ItemDataRole.UserRole + 10)
                    if isinstance(d, dict):
                        d.update(h)
                        d["eval_pending"] = False
                        it0.setData(Qt.ItemDataRole.UserRole + 10, d)
                        h = d
                self._populate_hole_eval_cell(existing_row, h)
                cell_w = self._create_hole_level_cell(h, cached_levels=cached_levels, cached_rules=cached_rules)
                self.table_holes.setCellWidget(existing_row, 4, cell_w)
                return

        self._add_hole_row(h, mode, cached_levels=cached_levels, cached_rules=cached_rules)
        count = self.table_holes.rowCount()
        if mode == "transpositions":
            has_deep_transpos = any(
                self.table_holes.item(r, 0) and self.table_holes.item(r, 0).text() != "—"
                for r in range(self.table_holes.rowCount())
            )
            self.table_holes.setColumnHidden(0, not has_deep_transpos)
            self.lbl_hole_scan_res.setText(tr_ui("creator.transpositions_streaming_status", f"Scan läuft... {count} Transposition(en) gefunden.", count=count))
        elif mode == "unanswered":
            self.lbl_hole_scan_res.setText(tr_ui("creator.unanswered_streaming_status", f"Scan läuft... {count} unbeantwortete Stellung(en) gefunden.", count=count))
        else:
            self.lbl_hole_scan_res.setText(tr_ui("creator.hole_streaming_status", "Scan läuft... {count} Ergebnisse gefunden.", count=count))

    def _on_hole_scan_finished(self, holes, mode):
        self.hole_thread = None
        self.hole_anim_timer.stop()
        try:
            scan_repo = getattr(self, "_hole_scan_repo_name", None)
            current_repo = getattr(self, "active_repo_name", None) or (self.backend.active_repo_name if self.backend else None)
            if scan_repo and current_repo and scan_repo != current_repo:
                return
            if hasattr(self, "combo_hole_mode") and self.combo_hole_mode:
                current_mode = self.combo_hole_mode.currentData()
                if current_mode != mode and mode != "transpositions":
                    return

            streamed = getattr(self, "_hole_scan_streamed", False)
            self._hole_scan_streamed = False

            if mode == "level_check":
                self._last_level_health_results = list(holes or [])
                self._render_level_health_table()
                count = len(self._last_level_health_results)
                if hasattr(self, "_hole_session_counts"):
                    self._hole_session_counts[mode] = count
                    if hasattr(self, "_refresh_hole_hub_badges"):
                        self._refresh_hole_hub_badges()
                return

            if not streamed or self.table_holes.rowCount() == 0:
                self.table_holes.setRowCount(0)
                if holes:
                    self.table_holes.setUpdatesEnabled(False)
                    try:
                        self.table_holes.setRowCount(len(holes))
                        cached_levels = getattr(self, "_hole_cached_levels", None) or (self.backend.get_repertoire_levels() if self.backend else [])
                        cached_rules = getattr(self, "_hole_cached_rules", None) or self.get_hole_recommendation_rules()
                        if mode in ("priority", "level_down") and self.backend:
                            selected_lvl = self.combo_hole_level.currentData() if hasattr(self, "combo_hole_level") and self.combo_hole_level else None
                            needs_impact = [h for h in holes if isinstance(h, dict) and ('impact' not in h or 'target_level' not in h) and h.get('move_id')]
                            if needs_impact:
                                snapshot = self.backend.get_repertoire_graph_snapshot()
                                for h in needs_impact:
                                    basis_lvl = selected_lvl if selected_lvl is not None else h.get('current_level')
                                    target_lvl = h.get('target_level')
                                    if target_lvl is None:
                                        target_lvl = self.get_target_level_for_mode(mode, basis_lvl)
                                        h['target_level'] = target_lvl
                                    if target_lvl is not None and 'impact' not in h:
                                        h['impact'] = self.backend.get_single_move_level_change_impact(h['move_id'], target_lvl, _snapshot=snapshot)
                            else:
                                for h in holes:
                                    if isinstance(h, dict) and 'target_level' not in h:
                                        basis_lvl = selected_lvl if selected_lvl is not None else h.get('current_level')
                                        h['target_level'] = self.get_target_level_for_mode(mode, basis_lvl)

                        for idx, h in enumerate(holes):
                            self._add_hole_row(h, mode, cached_levels=cached_levels, cached_rules=cached_rules, row=idx)
                    finally:
                        self.table_holes.setUpdatesEnabled(True)
                        self.table_holes.viewport().update()
                        self.table_holes.update()
            else:
                # Clear any leftover eval_pending flags once scan completes (unless queue thread is active)
                eval_t = getattr(self, "_hole_eval_thread", None)
                queue_active = bool(eval_t is not None and eval_t.isRunning())
                if mode == "holes" and not queue_active:
                    for r in range(self.table_holes.rowCount()):
                        it0 = self.table_holes.item(r, 0)
                        if not it0:
                            continue
                        d = it0.data(Qt.ItemDataRole.UserRole + 10)
                        if isinstance(d, dict) and d.get("eval_pending"):
                            d["eval_pending"] = False
                            it0.setData(Qt.ItemDataRole.UserRole + 10, d)
                            self._populate_hole_eval_cell(r, d)
                    if hasattr(self, "_hole_eval_anim_timer") and self._hole_eval_anim_timer.isActive():
                        self._hole_eval_anim_timer.stop()
                self.table_holes.viewport().update()
                self.table_holes.update()

            self._hole_cached_levels = None
            self._hole_cached_rules = None

            count = self.table_holes.rowCount()
            if hasattr(self, "_hole_session_counts"):
                self._hole_session_counts[mode] = count
                if hasattr(self, "_refresh_hole_hub_badges"):
                    self._refresh_hole_hub_badges()

            if hasattr(self, "_set_hole_empty_state"):
                self._set_hole_empty_state("table" if count > 0 else "clean")

            if mode == "transpositions":
                has_deep_transpos = any(
                    h.get('depth', 1) > 1 for h in holes if isinstance(h, dict) and h.get('type') in ('transposition_1', 'transposition_2')
                )
                self.table_holes.setColumnHidden(0, not has_deep_transpos)
                self.lbl_hole_scan_res.setText(tr_ui("creator.transpositions_found_count", f"✓ {count} Transposition(en) gefunden.", count=count))
                self._save_cached_transpositions(holes, merge=True)
            elif mode == "unanswered":
                self.lbl_hole_scan_res.setText(tr_ui("creator.unanswered_found_count", f"✓ {count} unbeantwortete Stellung(en) gefunden.", count=count))
            elif mode in ("priority", "level_down") and count > 0:
                base_msg = tr_ui("creator.hole_results_found", f"✓ {count} Ergebnisse gefunden.", count=count)
                hint_msg = tr_ui("creator.hole_footer_level_hint", "Klick zeigt Stellung auf dem Brett")
                self.lbl_hole_scan_res.setText(f"{base_msg} · {hint_msg}")
            else:
                self.lbl_hole_scan_res.setText(tr_ui("creator.hole_results_found", f"✓ {count} Ergebnisse gefunden.", count=count))
        finally:
            self.btn_hole_scan.setEnabled(True)
            self.btn_hole_scan.setText(tr_ui("creator.hole_btn_scan", "Suchen"))
            self.btn_hole_scan.setIcon(get_audit_icon("search", 14))
            self.btn_hole_scan.setToolTip("")
            if hasattr(self, "_hole_primary_btn_style"):
                self.btn_hole_scan.setStyleSheet(self._hole_primary_btn_style(dirty=getattr(self, "_hole_filters_dirty", False), radius=15))

    def on_hole_click(self, item):
        self._handle_hole_item_activated(item)

    def on_hole_double_click(self, item):
        self._handle_hole_item_activated(item)

    def _handle_hole_item_activated(self, item):
        row = item.row()
        item0 = self.table_holes.item(row, 0)
        if not item0:
            return
        h_data = item0.data(Qt.ItemDataRole.UserRole + 10)
        fen = item0.data(Qt.ItemDataRole.UserRole)
        if not fen:
            return

        mode = self.combo_hole_mode.currentData()
        if mode == "unanswered":
            self.go_to_unanswered_hole(h_data or {"fen": fen})
            return

        is_transpos = (
            mode == "transpositions" or
            (h_data and isinstance(h_data, dict) and h_data.get('type') in ('transposition_1', 'transposition_2'))
        )

        if is_transpos:
            active_tabs = self.config.get("creator_active_tabs", ["DETAILS", "ANALYSIS"])
            if "TRANSPOSITIONS" not in active_tabs:
                active_tabs.append("TRANSPOSITIONS")
                self.set_setting("creator_active_tabs", active_tabs)
                self.apply_tab_visibility()
                if hasattr(self, 'repo_settings_dialog') and self.repo_settings_dialog and hasattr(self.repo_settings_dialog, 'sync_creator_tab_checkboxes'):
                    self.repo_settings_dialog.sync_creator_tab_checkboxes()

            if h_data and isinstance(h_data, dict):
                self._preset_transposition = h_data
            else:
                move_san = self.table_holes.item(row, 2).text() if self.table_holes.item(row, 2) else ""
                self._preset_transposition = {
                    "fen": fen,
                    "move_san": move_san,
                    "depth": 1,
                    "type": "transposition_1",
                    "path_sans": [move_san],
                    "path_ucis": []
                }

            path_ucis = self._preset_transposition.get('path_ucis', [])
            move_uci = path_ucis[0] if (path_ucis and len(path_ucis[0]) >= 4) else None
            if not move_uci and self._preset_transposition.get('move_san'):
                import chess
                try:
                    tb = chess.Board(fen)
                    m = tb.parse_san(self._preset_transposition['move_san'].split()[0])
                    move_uci = m.uci()
                except Exception:
                    pass
            if move_uci and len(move_uci) >= 4:
                import chess
                try:
                    self._transposition_highlight_fen = " ".join(fen.strip().split()[:4])
                    self._transposition_highlight_move = chess.Move.from_uci(move_uci[:4])
                except Exception:
                    self._transposition_highlight_fen = None
                    self._transposition_highlight_move = None
            else:
                self._transposition_highlight_fen = None
                self._transposition_highlight_move = None

            self.set_board_to_fen(fen)

            idx = self.tabs.indexOf(self.tab_transpositions)
            if idx != -1:
                self.tabs.setCurrentIndex(idx)
            else:
                self.tabs.setCurrentWidget(self.tab_transpositions)

            self.update_transpositions_tab()
        else:
            self._transposition_highlight_fen = None
            self._transposition_highlight_move = None

            move_uci = None
            if h_data and isinstance(h_data, dict):
                move_uci = h_data.get('move_uci')
                if not move_uci and h_data.get('path_ucis'):
                    move_uci = h_data['path_ucis'][0]
                if not move_uci and h_data.get('move_san'):
                    san_clean = str(h_data['move_san']).split("(")[0].strip()
                    if san_clean and san_clean != "—":
                        import chess
                        try:
                            tb = chess.Board(fen)
                            san_token = san_clean.split()[-1]
                            m = tb.parse_san(san_token)
                            move_uci = m.uci()
                        except Exception:
                            try:
                                m = tb.parse_san(san_clean)
                                move_uci = m.uci()
                            except Exception:
                                pass
            if not move_uci:
                move_san_val = item0.data(Qt.ItemDataRole.UserRole + 1)
                if not move_san_val:
                    for c_idx in (1, 2):
                        c_it = self.table_holes.item(row, c_idx)
                        if c_it and c_it.text():
                            move_san_val = c_it.text()
                            break
                if move_san_val:
                    san_clean = str(move_san_val).split("(")[0].strip()
                    if san_clean and san_clean != "—":
                        import chess
                        try:
                            tb = chess.Board(fen)
                            san_token = san_clean.split()[-1]
                            m = tb.parse_san(san_token)
                            move_uci = m.uci()
                        except Exception:
                            try:
                                m = tb.parse_san(san_clean)
                                move_uci = m.uci()
                            except Exception:
                                pass

            if move_uci and len(move_uci) >= 4:
                import chess
                try:
                    self._search_highlight_fen = " ".join(fen.strip().split()[:4])
                    self._search_highlight_move = chess.Move.from_uci(move_uci[:4])
                except Exception:
                    self._search_highlight_fen = None
                    self._search_highlight_move = None
            else:
                self._search_highlight_fen = None
                self._search_highlight_move = None

            self.set_board_to_fen(fen)

            if self._search_highlight_move:
                self.board_widget.last_move = self._search_highlight_move
                self.board_widget.update()

            if mode not in ("holes", "priority", "level_down"):
                active_tabs = self.config.get("creator_active_tabs", ["DETAILS", "ANALYSIS"])
                if "ANALYSIS" not in active_tabs:
                    active_tabs.append("ANALYSIS")
                    self.set_setting("creator_active_tabs", active_tabs)
                    self.apply_tab_visibility()

                idx = self.tabs.indexOf(self.tab_analysis)
                if idx != -1:
                    self.tabs.setCurrentIndex(idx)
                else:
                    self.tabs.setCurrentWidget(self.tab_analysis)

    def open_hole_in_analysis(self, data: dict):
        """Previews the hole position on the board, highlights the candidate move, and opens the Analysis tab."""
        if not data or not isinstance(data, dict):
            return
        fen = data.get("fen")
        if not fen:
            return
        self._transposition_highlight_fen = None
        self._transposition_highlight_move = None

        move_uci = data.get("move_uci")
        if not move_uci and data.get("move_san"):
            san_clean = str(data["move_san"]).split("(")[0].strip()
            if san_clean and san_clean != "—":
                try:
                    tb = chess.Board(fen)
                    move_uci = tb.parse_san(san_clean.split()[-1]).uci()
                except Exception:
                    try:
                        tb = chess.Board(fen)
                        move_uci = tb.parse_san(san_clean).uci()
                    except Exception:
                        pass

        if move_uci and len(move_uci) >= 4:
            try:
                self._search_highlight_fen = " ".join(fen.strip().split()[:4])
                self._search_highlight_move = chess.Move.from_uci(move_uci[:4])
            except Exception:
                self._search_highlight_fen = None
                self._search_highlight_move = None
        else:
            self._search_highlight_fen = None
            self._search_highlight_move = None

        self.set_board_to_fen(fen)
        if self._search_highlight_move and hasattr(self, "board_widget") and self.board_widget:
            self.board_widget.last_move = self._search_highlight_move
            self.board_widget.update()

        active_tabs = self.config.get("creator_active_tabs", ["DETAILS", "ANALYSIS"])
        if "ANALYSIS" not in active_tabs:
            active_tabs.append("ANALYSIS")
            self.set_setting("creator_active_tabs", active_tabs)
            self.apply_tab_visibility()
        idx = self.tabs.indexOf(self.tab_analysis)
        if idx != -1:
            self.tabs.setCurrentIndex(idx)
        else:
            self.tabs.setCurrentWidget(self.tab_analysis)

    def get_hole_recommendation_rules(self) -> dict:
        """Retrieves user-configured recommendation rules from config."""
        rules = self.config.get("hole_recommendation_rules")
        if isinstance(rules, dict):
            return rules
        return {
            "max_engine_loss_enabled": True,
            "max_engine_loss": 2.0,
            "level_thresholds": {
                "1": 1.0,
                "2": 0.3,
                "3": 0.1
            }
        }

    def open_hole_recommendation_settings_dialog(self):
        """Opens the dialog to configure level recommendation rules."""
        from opening_fenix.gui.dialogs.hole_recommendation_dialog import HoleRecommendationSettingsDialog
        current_rules = self.get_hole_recommendation_rules()
        dlg = HoleRecommendationSettingsDialog(
            parent=self,
            backend=self.backend,
            current_rules=current_rules,
            on_save_callback=self._on_hole_recommendation_rules_saved
        )
        dlg.exec()

    def _on_hole_recommendation_rules_saved(self, new_rules: dict):
        """Saves recommendation rules to config and refreshes displayed recommendations."""
        self.set_setting("hole_recommendation_rules", new_rules)
        if self.combo_hole_mode.currentData() == "holes" and hasattr(self, "table_holes") and self.table_holes.rowCount() > 0:
            cached_levels = self.backend.get_repertoire_levels() if self.backend else []
            for r in range(self.table_holes.rowCount()):
                it0 = self.table_holes.item(r, 0)
                if it0:
                    d = it0.data(Qt.ItemDataRole.UserRole + 10)
                    if d and isinstance(d, dict):
                        cell_w = self._create_hole_level_cell(d, cached_levels=cached_levels, cached_rules=new_rules)
                        self.table_holes.setCellWidget(r, 4, cell_w)

    def suggest_hole_level(self, data: dict, rules: dict = None, levels: list = None, min_reach_level: int = None) -> tuple:
        """Determines the recommended level order and explanation reason for an unanalyzed move."""
        rules = rules or getattr(self, "_hole_cached_rules", None) or self.get_hole_recommendation_rules()
        if levels is None:
            levels = getattr(self, "_hole_cached_levels", None) or (self.backend.get_repertoire_levels() if self.backend else [])
        if not levels:
            levels = [{"name": "Level 1", "order": 1}]
        sorted_levels = sorted(levels, key=lambda x: x.get("order", 1))
        max_order = sorted_levels[-1].get("order", 1)

        origin_fen = data.get("fen")
        if min_reach_level is None:
            min_reach_level = self.backend.get_position_min_reachable_level(origin_fen) if (self.backend and origin_fen) else 1

        # 1. Engine Eval Loss Rule
        loss = data.get("eval_loss") if data.get("eval_loss") is not None else data.get("engine_loss")
        max_loss_enabled = bool(rules.get("max_engine_loss_enabled", True))
        max_loss_thresh = float(rules.get("max_engine_loss", 2.0))

        if max_loss_enabled and loss is not None and loss >= max_loss_thresh:
            target_order = max(max_order, min_reach_level)
            reason = tr_ui(
                "creator.hole_reason_eval_loss",
                "Engine-Verlust ({loss:.2f}) ≥ {thresh:.2f} → Höchstes Level",
                loss=loss,
                thresh=max_loss_thresh
            )
            return target_order, reason

        # 2. Popularity Rule
        pop = float(data.get("popularity", 0.0))
        saved_threshs = rules.get("level_thresholds", {})

        target_order = max_order
        found_match = False
        for lvl in sorted_levels:
            order = lvl.get("order", 1)
            default_val = 1.0 if order == 1 else (0.3 if order == 2 else (0.1 if order == 3 else 0.05))
            thresh = float(saved_threshs.get(str(order), default_val))
            if pop >= thresh:
                target_order = order
                found_match = True
                break

        if target_order < min_reach_level:
            target_order = min_reach_level

        if found_match:
            reason = tr_ui(
                "creator.hole_reason_popularity",
                "Popularität ({pop:.1f}%) ≥ Schwellenwert für Level {level}",
                pop=pop,
                level=target_order
            )
        else:
            reason = tr_ui(
                "creator.hole_reason_low_popularity",
                "Popularität ({pop:.1f}%) unter Schwellenwert → Level {level}",
                pop=pop,
                level=target_order
            )

        return target_order, reason

    def _create_hole_level_cell(self, data: dict, cached_levels: list = None, cached_rules: dict = None) -> QWidget:
        """Creates a responsive container with '+ L1', '★ + L2' pills when wide, or a compact dropdown when narrow."""
        pills_widget = QWidget()
        pills_widget.setAutoFillBackground(False)
        layout = QHBoxLayout(pills_widget)
        layout.setContentsMargins(scale(2), scale(1), scale(2), scale(1))
        layout.setSpacing(scale(4))
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        origin_fen = data.get("fen")
        min_reach_level = self.backend.get_position_min_reachable_level(origin_fen) if (self.backend and origin_fen) else 1

        levels = cached_levels if cached_levels is not None else getattr(self, "_hole_cached_levels", None)
        if levels is None:
            levels = self.backend.get_repertoire_levels() if self.backend else []
        if not levels:
            levels = [{"name": "Level 1", "order": 1}]

        available_levels = [lvl for lvl in levels if lvl.get("order", 1) >= min_reach_level]
        if not available_levels:
            available_levels = levels
        sorted_avail = sorted(available_levels, key=lambda x: x.get("order", 1))

        rules = cached_rules or getattr(self, "_hole_cached_rules", None)
        suggested_order, suggested_reason = self.suggest_hole_level(
            data,
            rules=rules,
            levels=levels,
            min_reach_level=min_reach_level,
        )

        lvl_rad = max(5, scale(11) - 2)
        style_suggested = f"""
            QPushButton {{
                background-color: rgba(245, 158, 11, 0.18);
                color: #92400e;
                font-weight: 700;
                font-size: {scale(10)}px;
                border-radius: {lvl_rad}px;
                padding: 0 {scale(6)}px;
                border: 1px solid rgba(217, 119, 6, 0.42);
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
        style_normal = f"""
            QPushButton {{
                background-color: rgba(255, 255, 255, 0.78);
                color: {COLORS['light_text']};
                font-weight: 600;
                font-size: {scale(10)}px;
                border-radius: {lvl_rad}px;
                padding: 0 {scale(6)}px;
                border: 1px solid rgba(62, 39, 35, 0.16);
            }}
            QPushButton:hover {{
                background-color: #ffffff;
                color: {COLORS['brown_text']};
                border-color: rgba(211, 84, 0, 0.42);
            }}
            QPushButton:pressed {{
                background-color: #fde8d3;
            }}
            {get_tooltip_style()}
        """

        pills_needed_w = scale(8)
        for idx_l, lvl in enumerate(sorted_avail):
            order = lvl.get("order", 1)
            name = lvl.get("name", f"Level {order}")
            btn = QPushButton()
            btn.setFixedHeight(scale(24))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

            if order == suggested_order:
                btn.setText(f"★ + L{order}")
                btn.setToolTip(
                    tr_ui(
                        "creator.hole_tooltip_suggested",
                        "Empfohlen: Level {order} ({name}) — {reason}",
                        order=order,
                        name=name,
                        reason=suggested_reason,
                    )
                )
                btn.setStyleSheet(style_suggested)
            else:
                btn.setText(f"+ L{order}")
                btn.setToolTip(
                    tr_ui(
                        "creator.hole_tooltip_level",
                        "Diesen Zug zu Level {order} ({name}) hinzufügen",
                        order=order,
                        name=name,
                    )
                )
                btn.setStyleSheet(style_normal)

            btn_min_w = btn.fontMetrics().horizontalAdvance(btn.text()) + scale(14)
            btn.setMinimumWidth(btn_min_w)
            btn.clicked.connect(lambda checked, d=data, o=order: self.add_unanalyzed_move_to_level(d, o))
            layout.addWidget(btn)
            pills_needed_w += btn_min_w + (scale(4) if idx_l > 0 else 0)

        # Compact dropdown button shown automatically when space is tight
        compact_btn = QPushButton(f"★ + L{suggested_order} ▾")
        compact_btn.setFixedHeight(scale(24))
        compact_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        compact_btn.setStyleSheet(style_suggested)
        compact_btn.setToolTip(
            tr_ui(
                "creator.hole_level_menu_tooltip",
                "Choose a level to add this move",
            )
        )
        compact_min_w = max(scale(84), compact_btn.fontMetrics().horizontalAdvance(compact_btn.text()) + scale(16))
        compact_btn.setMinimumWidth(compact_min_w)

        def _open_level_menu():
            menu = QMenu(compact_btn)
            for lvl in sorted_avail:
                o = lvl.get("order", 1)
                nm = lvl.get("name", f"Level {o}")
                label = f"★ + L{o} ({nm})" if o == suggested_order else f"+ L{o} ({nm})"
                act = menu.addAction(label)
                act.triggered.connect(lambda checked=False, d=data, lv=o: self.add_unanalyzed_move_to_level(d, lv))
            menu.exec(compact_btn.mapToGlobal(QPoint(0, compact_btn.height())))

        compact_btn.clicked.connect(_open_level_menu)

        return _ResponsiveHoleLevelCell(
            pills_widget=pills_widget,
            compact_btn=compact_btn,
            pills_needed_w=pills_needed_w,
            compact_min_w=compact_min_w + scale(4),
            on_bg_click=lambda d=data: self._activate_hole_by_data(d),
        )

    def remove_resolved_hole_move(self, origin_fen: str, move_uci: Optional[str] = None, move_san: Optional[str] = None):
        """Removes matching row(s) from the active Search Mode table after a move is manually added."""
        if not origin_fen or not hasattr(self, "table_holes") or not self.table_holes:
            return
        if self.table_holes.rowCount() == 0:
            return
        mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else None
        if mode not in ("holes", "unanswered"):
            return

        from opening_fenix.core.utils import CASTLING_ALT

        norm_origin = " ".join(str(origin_fen).strip().split(" ")[:4])
        norm_uci = str(move_uci).strip().lower() if move_uci else ""
        uci_variants = {norm_uci} if norm_uci else set()
        if norm_uci and norm_uci in CASTLING_ALT:
            uci_variants.add(CASTLING_ALT[norm_uci])
        norm_san = str(move_san).strip() if move_san else ""

        removed_any = False
        for r in range(self.table_holes.rowCount() - 1, -1, -1):
            it0 = self.table_holes.item(r, 0)
            if not it0:
                continue
            d = it0.data(Qt.ItemDataRole.UserRole + 10)
            row_fen = (d.get("fen") if isinstance(d, dict) else None) or it0.data(Qt.ItemDataRole.UserRole)
            if not row_fen:
                continue
            if " ".join(str(row_fen).strip().split(" ")[:4]) != norm_origin:
                continue

            if mode == "unanswered":
                self.table_holes.removeRow(r)
                removed_any = True
                continue

            row_uci = str(d.get("move_uci") or "").strip().lower() if isinstance(d, dict) else ""
            row_san = str(d.get("move_san") or "").strip() if isinstance(d, dict) else ""
            if (row_uci and row_uci in uci_variants) or (norm_san and row_san == norm_san):
                self.table_holes.removeRow(r)
                removed_any = True

        if removed_any:
            count = self.table_holes.rowCount()
            if hasattr(self, "_hole_session_counts"):
                self._hole_session_counts[mode] = count
                if hasattr(self, "_refresh_hole_hub_badges"):
                    self._refresh_hole_hub_badges()
            if count == 0 and hasattr(self, "_set_hole_empty_state"):
                self._set_hole_empty_state("clean")
            if hasattr(self, "lbl_hole_scan_res") and self.lbl_hole_scan_res:
                self.lbl_hole_scan_res.setText(tr_ui("creator.hole_results_found", f"✓ {count} Ergebnisse gefunden.", count=count))
            self._ensure_top_n_holes_evaluated()

    def add_unanalyzed_move_to_level(self, data: dict, level_order: int):
        """Adds an unanalyzed opponent move to the chosen level, sets the board, and switches to the Analysis tab."""
        if not data or not self.backend:
            return
            
        origin_fen = data.get("fen")
        move_uci = data.get("move_uci")
        move_san = data.get("move_san")
        
        if not origin_fen:
            return

        if not move_uci and move_san:
            try:
                b = chess.Board(origin_fen)
                san_clean = move_san.split()[-1]
                m = b.parse_san(san_clean)
                move_uci = m.uci()
            except Exception:
                try:
                    b = chess.Board(origin_fen)
                    m = b.parse_san(move_san)
                    move_uci = m.uci()
                except Exception:
                    pass

        if not move_uci:
            return

        self.backend.add_move(origin_fen, move_uci, move_san or move_uci, level_order=level_order)

        target_fen = None
        try:
            b = chess.Board(origin_fen)
            m = chess.Move.from_uci(move_uci)
            if m in b.legal_moves:
                b.push(m)
                target_fen = b.fen()
        except Exception:
            pass

        if hasattr(self, "table_holes") and self.table_holes:
            for r in range(self.table_holes.rowCount()):
                it0 = self.table_holes.item(r, 0)
                if it0:
                    d = it0.data(Qt.ItemDataRole.UserRole + 10)
                    if d and isinstance(d, dict) and d.get("fen") == origin_fen and (d.get("move_uci") == move_uci or d.get("move_san") == move_san):
                        self.table_holes.removeRow(r)
                        break
            count = self.table_holes.rowCount()
            if hasattr(self, "_hole_session_counts"):
                self._hole_session_counts["holes"] = count
                if hasattr(self, "_refresh_hole_hub_badges"):
                    self._refresh_hole_hub_badges()
            if count == 0 and hasattr(self, "_set_hole_empty_state"):
                self._set_hole_empty_state("clean")
            if hasattr(self, "lbl_hole_scan_res") and self.lbl_hole_scan_res:
                self.lbl_hole_scan_res.setText(tr_ui("creator.hole_results_found", f"✓ {count} Ergebnisse gefunden.", count=count))
            self._ensure_top_n_holes_evaluated()

        if target_fen:
            self.set_board_to_fen(target_fen)
            if hasattr(self, "board_widget") and self.board_widget:
                try:
                    self.board_widget.last_move = chess.Move.from_uci(move_uci)
                    self.board_widget.update()
                except Exception:
                    pass
            self.trigger_background_enrichment(target_fen)

        self.play_sound("move")
        self.update_ui_from_fen()

        active_tabs = self.config.get("creator_active_tabs", ["DETAILS", "ANALYSIS"])
        if "ANALYSIS" not in active_tabs:
            active_tabs.append("ANALYSIS")
            self.set_setting("creator_active_tabs", active_tabs)
            self.apply_tab_visibility()
        idx = self.tabs.indexOf(self.tab_analysis)
        if idx != -1:
            self.tabs.setCurrentIndex(idx)
        else:
            self.tabs.setCurrentWidget(self.tab_analysis)

    def go_to_unanswered_hole(self, data: dict):
        """Navigates to the unanswered position and opens the Analysis tab."""
        if not data:
            return
        fen = data.get("fen")
        if not fen:
            return
            
        self.set_board_to_fen(fen)
        last_uci = data.get("last_move_uci")
        if last_uci and hasattr(self, "board_widget") and self.board_widget:
            try:
                self._search_highlight_fen = " ".join(fen.strip().split()[:4])
                self._search_highlight_move = chess.Move.from_uci(last_uci)
                self.board_widget.last_move = self._search_highlight_move
                self.board_widget.update()
            except Exception:
                pass
        self.update_ui_from_fen()

        active_tabs = self.config.get("creator_active_tabs", ["DETAILS", "ANALYSIS"])
        if "ANALYSIS" not in active_tabs:
            active_tabs.append("ANALYSIS")
            self.set_setting("creator_active_tabs", active_tabs)
            self.apply_tab_visibility()
        idx = self.tabs.indexOf(self.tab_analysis)
        if idx != -1:
            self.tabs.setCurrentIndex(idx)
        else:
            self.tabs.setCurrentWidget(self.tab_analysis)

    def _hide_hole_undo_bar(self):
        if hasattr(self, "hole_undo_bar") and self.hole_undo_bar:
            self.hole_undo_bar.setVisible(False)
        self._last_ignored_hole = None

    def _undo_last_hole_exemption(self):
        info = getattr(self, "_last_ignored_hole", None)
        if not info or not self.backend:
            self._hide_hole_undo_bar()
            return
        fen = info.get("fen")
        data = info.get("data")
        orig_mode = info.get("mode")
        if fen:
            self.backend.set_position_hole_exempt(fen, False, mode=orig_mode)
        if hasattr(self, "_hole_undo_timer") and self._hole_undo_timer.isActive():
            self._hole_undo_timer.stop()
        self._hide_hole_undo_bar()

        curr_mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else None
        if orig_mode == "level_check" and data:
            lh = list(getattr(self, "_last_level_health_results", []) or [])
            if data not in lh:
                lh.append(data)
            self._last_level_health_results = lh
            if curr_mode == "level_check":
                self._render_level_health_table()
                count = len(lh)
                if hasattr(self, "_hole_session_counts"):
                    self._hole_session_counts[orig_mode] = count
                    self._refresh_hole_hub_badges()
        elif data and orig_mode == curr_mode and hasattr(self, "table_holes") and self.table_holes:
            self._add_hole_row(data, orig_mode)
            count = self.table_holes.rowCount()
            if hasattr(self, "_hole_session_counts"):
                self._hole_session_counts[orig_mode] = count
                self._refresh_hole_hub_badges()
            if hasattr(self, "lbl_hole_scan_res") and self.lbl_hole_scan_res:
                self.lbl_hole_scan_res.setText(tr_ui("creator.hole_results_found", f"✓ {count} Ergebnisse gefunden.", count=count))
        self._refresh_hole_exemption_ui()

    def exempt_hole_row(self, data: dict):
        if not data or not self.backend:
            return
        fen = data.get("fen")
        if not fen:
            return
        mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else None
        self.backend.set_position_hole_exempt(fen, True, mode=mode)

        if mode == "level_check" and hasattr(self, "_last_level_health_results"):
            self._last_level_health_results = [
                it for it in (self._last_level_health_results or [])
                if not (it is data or (it.get("fen") == fen and it.get("move_san") == data.get("move_san")))
            ]

        removed_row = -1
        if hasattr(self, "table_holes") and self.table_holes:
            for r in range(self.table_holes.rowCount()):
                it0 = self.table_holes.item(r, 0)
                if not it0:
                    continue
                d = it0.data(Qt.ItemDataRole.UserRole + 10)
                if (isinstance(d, dict) and d is data) or (it0.data(Qt.ItemDataRole.UserRole) == fen and (not isinstance(d, dict) or d.get("move_san") == data.get("move_san"))):
                    removed_row = r
                    self.table_holes.removeRow(r)
                    break

            count = self.table_holes.rowCount()
            if mode and hasattr(self, "_hole_session_counts"):
                self._hole_session_counts[mode] = count
                self._refresh_hole_hub_badges()
            if count == 0 and hasattr(self, "_set_hole_empty_state"):
                self._set_hole_empty_state("clean")
            if hasattr(self, "lbl_hole_scan_res") and self.lbl_hole_scan_res:
                self.lbl_hole_scan_res.setText(tr_ui("creator.hole_results_found", f"✓ {count} Ergebnisse gefunden.", count=count))
            self._ensure_top_n_holes_evaluated()

        raw_move = data.get("move_san") or data.get("last_move_san") or "—"
        disp_move = format_move_notation(fen, raw_move, ply_depth=data.get("ply_depth")) if raw_move != "—" else "—"
        self._last_ignored_hole = {"fen": fen, "data": data, "mode": mode, "row": removed_row}
        if hasattr(self, "lbl_hole_undo_text") and self.lbl_hole_undo_text:
            self.lbl_hole_undo_text.setText(tr_ui("creator.hole_undo_ignored", "Stellung {move} ignoriert", move=disp_move))
        if hasattr(self, "hole_undo_bar") and self.hole_undo_bar:
            self.hole_undo_bar.setVisible(True)
        if hasattr(self, "_hole_undo_timer"):
            self._hole_undo_timer.start(5000)
        self._refresh_hole_exemption_ui()

    def exempt_selected_hole(self):
        row = self.table_holes.currentRow()
        if row < 0:
            return
        it0 = self.table_holes.item(row, 0)
        if not it0:
            return
        data = it0.data(Qt.ItemDataRole.UserRole + 10)
        if isinstance(data, dict):
            self.exempt_hole_row(data)
            return
        fen = it0.data(Qt.ItemDataRole.UserRole)
        if fen:
            mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else None
            self.backend.set_position_hole_exempt(fen, True, mode=mode)
            self.table_holes.removeRow(row)
            self._refresh_hole_exemption_ui()

    def clear_all_hole_exemptions(self):
        mode = self.combo_hole_mode.currentData() if hasattr(self, "combo_hole_mode") and self.combo_hole_mode else None
        reply = QMessageBox.question(
            self,
            tr_ui("creator.dlg_reset_ignored_title", "Ignorierte Stellungen zurücksetzen"),
            tr_ui("creator.dlg_reset_ignored_confirm", "Möchtest du wirklich alle ignorierten Stellungen für dieses Repertoire zurücksetzen?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        count = self.backend.reset_hole_exemptions(mode=mode)
        if hasattr(self, "_hide_hole_undo_bar"):
            self._hide_hole_undo_bar()
        if hasattr(self, "_refresh_hole_exemption_ui"):
            self._refresh_hole_exemption_ui()
        if count > 0:
            QMessageBox.information(
                self,
                tr_ui("creator.dlg_success", "Erfolg"),
                tr_ui("creator.dlg_reset_ignored_done", f"Alle ignorierten Stellungen wurden zurückgesetzt ({count} Stellung(en)).", count=count)
            )
        else:
            QMessageBox.information(
                self,
                tr_ui("creator.dlg_info", "Info"),
                tr_ui("creator.dlg_reset_ignored_none", "Es sind keine ignorierten Stellungen vorhanden.")
            )
