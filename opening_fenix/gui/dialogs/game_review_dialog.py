import webbrowser
from typing import List, Optional

from PyQt6 import sip
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from opening_fenix.core.services.game_deviation_service import (
    count_imported_games,
    get_last_sync_timestamp,
    get_pending_user_deviations,
    get_recent_imported_games,
    set_deviation_status,
)
from opening_fenix.core.services.update_service import get_config_dict
from opening_fenix.core.threads import GameSyncThread
from opening_fenix.core.translation import tr_ui, tr_widget
from opening_fenix.gui.scaling import scale
from opening_fenix.gui.styles import COLORS, get_bw_glass_style, set_consistent_icon, is_dark_mode
from opening_fenix.gui.widgets.controls import NoWheelComboBox


def _format_ply_label(ply: Optional[int], user_color: str = "w") -> str:
    if not ply or ply <= 0:
        return "—"
    move_num = (ply + 1) // 2
    if ply % 2 == 1:
        return f"{move_num}."
    return f"{move_num}..."


class GameReviewDialog(QDialog):
    """
    Central hub for reviewing imported Lichess & Chess.com games:
    - Tab 1: My Deviations (interactive quiz queue)
    - Tab 2: Opponent Sidelines (placeholder for planned future feature)
    - Tab 3: Recent Games (matched status overview)
    """
    start_quiz_requested = pyqtSignal(list)
    open_settings_requested = pyqtSignal()

    def __init__(self, parent=None, training_manager=None, profile_name: Optional[str] = None):
        super().__init__(parent)
        set_consistent_icon(self)
        self.training_manager = training_manager
        self.profile_name = profile_name or (getattr(training_manager, "profile_name", "") if training_manager else "")
        self._sync_worker: Optional[GameSyncThread] = None
        self._deviation_rows: List[dict] = []
        self._recent_rows: List[dict] = []

        self.setWindowTitle(tr_ui("online_games.dialog_title", "🌐 Online-Partien & Abweichungen"))
        self.setMinimumSize(scale(860), scale(560))
        self.resize(scale(980), scale(640))
        self.setStyleSheet(get_bw_glass_style())

        self._init_ui()
        self.refresh_all()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(scale(20), scale(18), scale(20), scale(18))
        root.setSpacing(scale(14))

        # ── Header ───────────────────────────────────────────────────────────
        hdr = QHBoxLayout()
        hdr.setSpacing(scale(12))

        title_col = QVBoxLayout()
        title_col.setSpacing(scale(2))
        lbl_title = QLabel(tr_ui("online_games.dialog_header", "Online-Partien & Abweichungen"))
        lbl_title.setStyleSheet(f"font-size: {scale(20)}px; font-weight: 800; color: #0f172a; background: transparent;")
        self.lbl_sync_info = QLabel("")
        self.lbl_sync_info.setStyleSheet(f"font-size: {scale(12)}px; color: #64748b; background: transparent;")
        title_col.addWidget(lbl_title)
        title_col.addWidget(self.lbl_sync_info)
        hdr.addLayout(title_col, 1)

        self.btn_sync = QPushButton(tr_ui("online_games.btn_sync_now", "🔄 Jetzt synchronisieren"))
        self.btn_sync.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sync.clicked.connect(self._on_sync_clicked)
        hdr.addWidget(self.btn_sync)

        self.btn_settings = QPushButton(tr_ui("online_games.btn_open_settings", "⚙️ Einstellungen"))
        self.btn_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_settings.clicked.connect(self._on_settings_clicked)
        hdr.addWidget(self.btn_settings)
        from opening_fenix.gui.dialogs.help_dialog import create_help_topic_button
        self.btn_help = create_help_topic_button("game_review", parent=self, size=28)
        hdr.addWidget(self.btn_help)
        root.addLayout(hdr)

        # Slim indeterminate loading indicator shown while syncing
        self.sync_progress_bar = QProgressBar()
        self.sync_progress_bar.setRange(0, 0)
        self.sync_progress_bar.setTextVisible(False)
        self.sync_progress_bar.setFixedHeight(scale(6))
        self.sync_progress_bar.setStyleSheet(f"""
            QProgressBar {{
                background-color: #f1eae0;
                border: none;
                border-radius: {scale(3)}px;
            }}
            QProgressBar::chunk {{
                background-color: {COLORS['burnt_orange']};
                border-radius: {scale(3)}px;
            }}
        """)
        self.sync_progress_bar.setVisible(False)
        root.addWidget(self.sync_progress_bar)

        # ── Tabs ─────────────────────────────────────────────────────────────
        self.tabs = QTabWidget()
        self.tabs.setObjectName("GameReviewTabs")
        self.tabs.setStyleSheet(f"""
            QTabWidget#GameReviewTabs::pane {{
                border: 1px solid {'#353b48' if is_dark_mode() else COLORS['border']};
                border-radius: {scale(8)}px;
                background-color: {'#1e222a' if is_dark_mode() else 'transparent'};
            }}
            QTabWidget#GameReviewTabs QTabBar::tab {{
                background-color: {'#22262e' if is_dark_mode() else COLORS['dark_beige']};
                color: {'#9ca3af' if is_dark_mode() else COLORS['light_text']};
                border: 1px solid {'#353b48' if is_dark_mode() else COLORS['border']};
                border-bottom: none;
                border-top-left-radius: {scale(6)}px;
                border-top-right-radius: {scale(6)}px;
                padding: {scale(6)}px {scale(14)}px;
                margin-right: {scale(4)}px;
                font-weight: 600;
            }}
            QTabWidget#GameReviewTabs QTabBar::tab:selected {{
                background-color: {'#262b35' if is_dark_mode() else '#ffffff'};
                color: {'#f1f5f9' if is_dark_mode() else COLORS['brown_text']};
                border-bottom: 2px solid {COLORS['burnt_orange']};
            }}
        """)

        self.tab_deviations = self._build_deviations_tab()
        self.tab_opponent = self._build_opponent_placeholder_tab()
        self.tab_recent = self._build_recent_games_tab()

        self.tabs.addTab(self.tab_deviations, tr_ui("online_games.tab_my_deviations", "🎯 Meine Abweichungen"))
        self.tabs.addTab(self.tab_opponent, tr_ui("online_games.tab_opponent_sidelines", "🔍 Gegner-Nebenvarianten"))
        self.tabs.addTab(self.tab_recent, tr_ui("online_games.tab_recent_games", "📋 Letzte Partien"))
        root.addWidget(self.tabs, 1)

    def _build_deviations_tab(self) -> QWidget:
        w = QWidget()
        w.setObjectName("GameReviewDevTab")
        w.setStyleSheet("#GameReviewDevTab { background-color: transparent; }")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(scale(10), scale(12), scale(10), scale(10))
        lay.setSpacing(scale(10))

        # Prominent Training Callout Card (makes the quiz purpose unmistakable)
        self.dev_callout_card = QFrame()
        self.dev_callout_card.setObjectName("DevTrainingCallout")
        self.dev_callout_card.setStyleSheet(f"""
            QFrame#DevTrainingCallout {{
                background-color: #fff8ee;
                border: 1px solid rgba(211, 84, 0, 0.32);
                border-left: {scale(4)}px solid {COLORS['burnt_orange']};
                border-radius: {scale(10)}px;
            }}
        """)
        c_lay = QHBoxLayout(self.dev_callout_card)
        c_lay.setContentsMargins(scale(16), scale(12), scale(16), scale(12))
        c_lay.setSpacing(scale(16))

        c_txt = QVBoxLayout()
        c_txt.setSpacing(scale(2))
        self.lbl_dev_callout_title = QLabel(tr_ui("online_games.callout_title_zero", "🎉 Alle Abweichungen geübt!"))
        self.lbl_dev_callout_title.setStyleSheet(f"font-size: {scale(15)}px; font-weight: 800; color: {COLORS['brown_text']}; background: transparent; border: none;")
        self.lbl_dev_callout_sub = QLabel(tr_ui(
            "online_games.callout_sub",
            "Trainiere genau die Züge aus deinen echten Partien, in denen du dein Repertoire verlassen hast.",
        ))
        self.lbl_dev_callout_sub.setWordWrap(True)
        self.lbl_dev_callout_sub.setStyleSheet(f"font-size: {scale(12)}px; color: #5d4037; background: transparent; border: none;")
        c_txt.addWidget(self.lbl_dev_callout_title)
        c_txt.addWidget(self.lbl_dev_callout_sub)
        c_lay.addLayout(c_txt, 1)

        self.btn_drill_all = QPushButton(tr_ui("online_games.btn_drill_all", "▶ Alle offenen üben"))
        self.btn_drill_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_drill_all.setMinimumHeight(scale(40))
        self.btn_drill_all.setStyleSheet(f"""
            QPushButton {{
                background-color: {COLORS['burnt_orange']};
                color: #ffffff;
                border: none;
                border-radius: {scale(9)}px;
                padding: {scale(10)}px {scale(22)}px;
                font-size: {scale(14)}px;
                font-weight: 800;
            }}
            QPushButton:hover {{ background-color: #b84700; }}
            QPushButton:disabled {{
                background-color: {'#2c323e' if is_dark_mode() else '#ece6dc'};
                color: {'#94a3b8' if is_dark_mode() else '#6d5349'};
                border: {'1px solid #3d4454' if is_dark_mode() else '1px solid #d5cab9'};
            }}
        """)
        self.btn_drill_all.clicked.connect(self._on_drill_all)
        c_lay.addWidget(self.btn_drill_all, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.dev_callout_card)

        # Filter bar
        flt = QHBoxLayout()
        flt.setSpacing(scale(10))
        lbl_repo = QLabel(tr_ui("online_games.filter_repertoire", "Repertoire:"))
        lbl_repo.setStyleSheet(f"font-weight: 600; font-size: {scale(12)}px; color: #5d4037; background: transparent;")
        self.combo_repo_filter = NoWheelComboBox()
        self.combo_repo_filter.setMinimumWidth(scale(270))
        self.combo_repo_filter.currentIndexChanged.connect(self._refresh_deviations_table)

        self.chk_show_resolved = QCheckBox(
            tr_widget("online_games.show_resolved_chk", "Gelöste, akzeptierte & ignorierte anzeigen")
        )
        self.chk_show_resolved.toggled.connect(self._refresh_deviations_table)

        flt.addWidget(lbl_repo)
        flt.addWidget(self.combo_repo_filter)
        flt.addSpacing(scale(10))
        flt.addWidget(self.chk_show_resolved)
        flt.addStretch()
        lay.addLayout(flt)

        # Table (5 crisp columns — combined move # + played move, no expected move spoiler)
        self.tbl_deviations = QTableWidget(0, 5)
        self.tbl_deviations.setObjectName("GameReviewTable")
        self.tbl_deviations.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tbl_deviations.setAlternatingRowColors(True)
        self.tbl_deviations.setShowGrid(False)
        self.tbl_deviations.setWordWrap(False)
        self.tbl_deviations.setStyleSheet(f"""
            QTableWidget#GameReviewTable {{
                background-color: #ffffff;
                alternate-background-color: #faf7f2;
                border: 1px solid #e2d9cd;
                border-radius: {scale(10)}px;
                selection-background-color: #fde8d3;
                selection-color: #3e2723;
                font-size: {scale(13)}px;
                color: #3e2723;
                outline: none;
            }}
            QTableWidget#GameReviewTable::item {{
                padding: {scale(8)}px {scale(14)}px;
                border-bottom: 1px solid #f1eae0;
                outline: none;
            }}
            QHeaderView::section {{
                background-color: #f5efe6;
                color: #5d4037;
                font-weight: 700;
                font-size: {scale(12)}px;
                padding: {scale(8)}px {scale(14)}px;
                border: none;
                border-bottom: 1px solid #e2d9cd;
            }}
        """)
        self.tbl_deviations.setHorizontalHeaderLabels([
            tr_ui("online_games.col_repertoire", "Repertoire"),
            tr_ui("online_games.col_played", "Dein Zug"),
            tr_ui("online_games.col_count", "Häufigkeit"),
            tr_ui("online_games.col_last_game", "Letzte Partie"),
            tr_ui("online_games.col_status", "Status"),
        ])
        self.tbl_deviations.verticalHeader().setVisible(False)
        self.tbl_deviations.verticalHeader().setDefaultSectionSize(scale(42))
        self.tbl_deviations.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_deviations.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tbl_deviations.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hh = self.tbl_deviations.horizontalHeader()
        hh.setStretchLastSection(False)
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_deviations.itemDoubleClicked.connect(lambda _it: self._on_drill_selected())
        self.tbl_deviations.itemSelectionChanged.connect(self._update_row_action_buttons_state)
        lay.addWidget(self.tbl_deviations, 1)

        self.lbl_dev_empty = QLabel(
            tr_ui("online_games.empty_deviations", "Keine offenen Abweichungen gefunden – stark gespielt! 🎉")
        )
        self.lbl_dev_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_dev_empty.setStyleSheet(f"color: #64748b; font-size: {scale(13)}px; font-style: italic; padding: {scale(12)}px; background: transparent;")
        self.lbl_dev_empty.setVisible(False)
        lay.addWidget(self.lbl_dev_empty)

        # Secondary row actions bar
        act = QHBoxLayout()
        act.setSpacing(scale(8))

        self.btn_drill_selected = QPushButton(tr_ui("online_games.btn_drill_selected", "▶ Auswahl üben"))
        self.btn_drill_selected.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_drill_selected.clicked.connect(self._on_drill_selected)

        self.btn_accept_dev = QPushButton(tr_ui("online_games.btn_accept_move", "✓ Meinen Zug akzeptieren"))
        self.btn_accept_dev.setToolTip(tr_ui(
            "online_games.btn_accept_move_tooltip",
            "Akzeptiert deinen online gespielten Zug, damit er künftig nicht erneut markiert wird.",
        ))
        self.btn_accept_dev.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_accept_dev.clicked.connect(self._on_accept_selected)

        self.btn_dismiss_dev = QPushButton(tr_ui("online_games.btn_dismiss", "Ignorieren"))
        self.btn_dismiss_dev.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_dismiss_dev.clicked.connect(self._on_dismiss_selected)

        self.btn_reopen_dev = QPushButton(tr_ui("online_games.btn_reopen", "↩ Wieder öffnen"))
        self.btn_reopen_dev.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reopen_dev.clicked.connect(self._on_reopen_selected)

        self.btn_open_game = QPushButton(tr_ui("online_games.btn_open_game", "🌐 Partie öffnen"))
        self.btn_open_game.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_game.clicked.connect(self._on_open_selected_game)

        act.addWidget(self.btn_drill_selected)
        act.addStretch()
        act.addWidget(self.btn_accept_dev)
        act.addWidget(self.btn_dismiss_dev)
        act.addWidget(self.btn_reopen_dev)
        act.addWidget(self.btn_open_game)
        lay.addLayout(act)
        self._update_row_action_buttons_state()
        return w

    def _update_row_action_buttons_state(self):
        has_sel = bool(hasattr(self, "tbl_deviations") and self.tbl_deviations.selectionModel() and self.tbl_deviations.selectionModel().hasSelection())
        for btn_name in (
            "btn_drill_selected",
            "btn_accept_dev",
            "btn_dismiss_dev",
            "btn_reopen_dev",
            "btn_open_game",
        ):
            btn = getattr(self, btn_name, None)
            if btn is not None:
                btn.setEnabled(has_sel)

    def _build_opponent_placeholder_tab(self) -> QWidget:
        w = QWidget()
        w.setObjectName("GameReviewOpponentTab")
        w.setStyleSheet("#GameReviewOpponentTab { background-color: transparent; }")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(scale(28), scale(28), scale(28), scale(28))
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        card = QFrame()
        card.setObjectName("OpponentPlaceholderCard")
        card.setMaximumWidth(scale(620))
        card.setStyleSheet(f"""
            QFrame#OpponentPlaceholderCard {{
                background-color: #ffffff;
                border: 1px dashed #cbd5e1;
                border-radius: {scale(14)}px;
            }}
        """)
        vc = QVBoxLayout(card)
        vc.setContentsMargins(scale(28), scale(26), scale(28), scale(26))
        vc.setSpacing(scale(12))
        vc.setAlignment(Qt.AlignmentFlag.AlignCenter)

        badge = QLabel(tr_ui("online_games.opponent_placeholder_badge", "🚧 Demnächst / Geplant"))
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setStyleSheet(f"""
            background-color: #fef3c7;
            color: #92400e;
            border: 1px solid #f59e0b;
            border-radius: {scale(12)}px;
            padding: {scale(4)}px {scale(12)}px;
            font-size: {scale(12)}px;
            font-weight: 700;
        """)
        vc.addWidget(badge, 0, Qt.AlignmentFlag.AlignCenter)

        lbl_h = QLabel(tr_ui("online_games.opponent_placeholder_title", "Gegner-Nebenvarianten & Repertoire-Vorschläge"))
        lbl_h.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_h.setWordWrap(True)
        lbl_h.setStyleSheet(f"font-size: {scale(18)}px; font-weight: 800; color: #0f172a; background: transparent; border: none;")
        vc.addWidget(lbl_h)

        lbl_desc = QLabel(tr_ui(
            "online_games.opponent_placeholder_desc",
            "Hier erscheint zukünftig eine Übersicht aller Züge, mit denen deine Gegner dein Repertoire verlassen haben:\n\n"
            "• Häufigkeit & persönliche Bilanz (Siege / Remis / Niederlagen)\n"
            "• Beliebtheit laut Lichess-Datenbank & Level-Empfehlung\n"
            "• Erkennung von Varianten, die bereits in höheren Leveln enthalten sind\n"
            "• 1-Klick-Übernahme in den Creator oder ins Repertoire"
        ))
        lbl_desc.setWordWrap(True)
        lbl_desc.setAlignment(Qt.AlignmentFlag.AlignLeft)
        lbl_desc.setStyleSheet(f"font-size: {scale(13)}px; color: #475569; line-height: 1.5; background: transparent; border: none;")
        vc.addWidget(lbl_desc)

        lay.addWidget(card)
        return w

    def _build_recent_games_tab(self) -> QWidget:
        w = QWidget()
        w.setObjectName("GameReviewRecentTab")
        w.setStyleSheet("#GameReviewRecentTab { background-color: transparent; }")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(scale(10), scale(12), scale(10), scale(10))
        lay.setSpacing(scale(10))

        self.tbl_recent = QTableWidget(0, 7)
        self.tbl_recent.setObjectName("GameReviewRecentTable")
        self.tbl_recent.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tbl_recent.setAlternatingRowColors(True)
        self.tbl_recent.setShowGrid(False)
        self.tbl_recent.setWordWrap(False)
        self.tbl_recent.setStyleSheet(f"""
            QTableWidget#GameReviewRecentTable {{
                background-color: #ffffff;
                alternate-background-color: #faf7f2;
                border: 1px solid #e2d9cd;
                border-radius: {scale(10)}px;
                selection-background-color: #fde8d3;
                selection-color: #3e2723;
                font-size: {scale(13)}px;
                color: #3e2723;
                outline: none;
            }}
            QTableWidget#GameReviewRecentTable::item {{
                padding: {scale(8)}px {scale(12)}px;
                border-bottom: 1px solid #f1eae0;
                outline: none;
            }}
            QHeaderView::section {{
                background-color: #f5efe6;
                color: #5d4037;
                font-weight: 700;
                font-size: {scale(12)}px;
                padding: {scale(8)}px {scale(12)}px;
                border: none;
                border-bottom: 1px solid #e2d9cd;
            }}
        """)
        self.tbl_recent.setHorizontalHeaderLabels([
            tr_ui("online_games.col_date", "Datum"),
            tr_ui("online_games.col_platform", "Plattform"),
            tr_ui("online_games.col_opponent", "Gegner"),
            tr_ui("online_games.col_time_control", "Tempo"),
            tr_ui("online_games.col_repertoire", "Repertoire"),
            tr_ui("online_games.col_result", "Ergebnis"),
            tr_ui("online_games.col_status", "Status"),
        ])
        self.tbl_recent.verticalHeader().setVisible(False)
        self.tbl_recent.verticalHeader().setDefaultSectionSize(scale(40))
        self.tbl_recent.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_recent.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_recent.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hh = self.tbl_recent.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_recent.itemDoubleClicked.connect(lambda _it: self._on_open_recent_game())
        lay.addWidget(self.tbl_recent, 1)

        row_btn = QHBoxLayout()
        row_btn.addStretch()
        btn_open_r = QPushButton(tr_ui("online_games.btn_open_game", "🌐 Partie öffnen"))
        btn_open_r.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_open_r.clicked.connect(self._on_open_recent_game)
        row_btn.addWidget(btn_open_r)
        lay.addLayout(row_btn)
        return w

    def refresh_all(self):
        self._refresh_repo_filter_combo()
        self._refresh_deviations_table()
        self._refresh_recent_games_table()
        self._refresh_sync_header()

    def _refresh_sync_header(self):
        sess = getattr(self.training_manager, "user_session", None) if self.training_manager else None
        last_dt = get_last_sync_timestamp(sess)
        games_count = count_imported_games(sess)
        if getattr(self, "_deviation_rows", None) is not None and (
            not self.combo_repo_filter.currentData()
        ):
            pending_count = sum(
                1 for r in self._deviation_rows if getattr(r, "status", "pending") == "pending"
            )
        else:
            pending_count = sum(1 for _ in get_pending_user_deviations(sess, include_resolved=False))
        self.tabs.setTabText(
            0,
            tr_ui("online_games.tab_my_deviations_count", "🎯 Meine Abweichungen ({count})", count=pending_count),
        )
        if last_dt is None:
            self.lbl_sync_info.setText(tr_ui("online_games.status_never_synced", "Noch nicht synchronisiert."))
        else:
            self.lbl_sync_info.setText(tr_ui(
                "online_games.status_summary",
                "Zuletzt geprüft: {time} · {games} Partien geprüft · {count} offene Abweichungen",
                time=last_dt.strftime("%Y-%m-%d %H:%M UTC"),
                games=games_count,
                count=pending_count,
            ))

    def _refresh_repo_filter_combo(self):
        prev = self.combo_repo_filter.currentData()
        self.combo_repo_filter.blockSignals(True)
        self.combo_repo_filter.clear()
        self.combo_repo_filter.addItem(
            tr_ui("online_games.all_repertoires", "Deine aktiven Repertoires (dein Level)"),
            None,
        )
        repos = []
        if self.training_manager is not None:
            try:
                repos = list(self.training_manager.get_visible_repos())
            except Exception:
                repos = []
        for r in repos:
            self.combo_repo_filter.addItem(r, r)
        idx = self.combo_repo_filter.findData(prev)
        self.combo_repo_filter.setCurrentIndex(idx if idx >= 0 else 0)
        self.combo_repo_filter.blockSignals(False)

    def _refresh_deviations_table(self):
        sess = getattr(self.training_manager, "user_session", None) if self.training_manager else None
        repo_filter = self.combo_repo_filter.currentData()
        include_res = bool(self.chk_show_resolved.isChecked())
        rows = get_pending_user_deviations(sess, repertoire_name=repo_filter, include_resolved=include_res)
        self._deviation_rows = rows

        status_labels = {
            "pending": tr_ui("online_games.status_pending", "Offen"),
            "resolved": tr_ui("online_games.status_resolved", "Gelöst"),
            "accepted": tr_ui("online_games.status_accepted", "Akzeptiert"),
            "dismissed": tr_ui("online_games.status_dismissed", "Ignoriert"),
        }

        self.tbl_deviations.setRowCount(len(rows))
        for i, row in enumerate(rows):
            ply_label = _format_ply_label(row.get("deviation_ply"), row.get("user_color", "w"))
            played_move = row.get("last_played_san") or row.get("last_played_uci") or ""
            combined_move = f"{ply_label} {played_move}".strip() if ply_label != "—" else played_move
            plat = "Lichess" if row.get("platform") == "lichess" else ("Chess.com" if row.get("platform") == "chesscom" else "")
            opp = row.get("opponent_name") or ""
            dt_str = row["last_seen_at"].strftime("%Y-%m-%d") if row.get("last_seen_at") else ""
            last_game_txt = " · ".join(p for p in [f"vs. {opp}" if opp else "", plat, dt_str] if p)

            vals = [
                row.get("repertoire_name") or "",
                combined_move,
                f"{row.get('occurrences', 1)}×",
                last_game_txt,
                status_labels.get(row["status"], row["status"]),
            ]
            for col, val in enumerate(vals):
                item = QTableWidgetItem(str(val))
                if col in (1, 2, 4):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.tbl_deviations.setItem(i, col, item)

        self.tbl_deviations.resizeColumnToContents(0)
        self.tbl_deviations.resizeColumnToContents(1)
        self.tbl_deviations.resizeColumnToContents(2)
        self.tbl_deviations.resizeColumnToContents(4)

        has_rows = len(rows) > 0
        self.lbl_dev_empty.setVisible(not has_rows)
        pending_cnt = sum(1 for r in rows if r["status"] == "pending")
        self.btn_drill_all.setEnabled(pending_cnt > 0)
        if hasattr(self, "lbl_dev_callout_title"):
            if pending_cnt == 0:
                self.lbl_dev_callout_title.setText(tr_ui("online_games.callout_title_zero", "🎉 Alle Abweichungen geübt!"))
            elif pending_cnt == 1:
                self.lbl_dev_callout_title.setText(tr_ui("online_games.callout_title_one", "🎯 1 offene Abweichung zum Üben"))
            else:
                self.lbl_dev_callout_title.setText(tr_ui(
                    "online_games.callout_title_many",
                    "🎯 {count} offene Abweichungen zum Üben",
                    count=pending_cnt,
                ))
        if hasattr(self, "btn_reopen_dev"):
            self.btn_reopen_dev.setVisible(include_res)
        self._update_row_action_buttons_state()

    def _refresh_recent_games_table(self):
        sess = getattr(self.training_manager, "user_session", None) if self.training_manager else None
        rows = get_recent_imported_games(sess, limit=50)
        self._recent_rows = rows

        dev_labels = {
            "user": tr_ui("online_games.badge_user_dev", "Eigene Abweichung"),
            "opponent": tr_ui("online_games.badge_opp_dev", "Gegner-Abweichung"),
            "none": tr_ui("online_games.badge_in_book", "Im Repertoire"),
            "unmatched": tr_ui("online_games.badge_unmatched", "Nicht zugeordnet"),
        }
        res_labels = {
            "win": tr_ui("online_games.result_win", "Sieg"),
            "loss": tr_ui("online_games.result_loss", "Niederlage"),
            "draw": tr_ui("online_games.result_draw", "Remis"),
        }

        self.tbl_recent.setRowCount(len(rows))
        for i, row in enumerate(rows):
            dt_str = row["played_at"].strftime("%Y-%m-%d %H:%M") if row.get("played_at") else ""
            plat = "Lichess" if row["platform"] == "lichess" else "Chess.com"
            opp = row.get("opponent_name") or ""
            if row.get("opponent_rating"):
                opp = f"{opp} ({row['opponent_rating']})"
            vals = [
                dt_str,
                plat,
                opp,
                str(row.get("time_control") or "").capitalize(),
                row.get("matched_repertoire") or "—",
                res_labels.get(row.get("result"), row.get("result") or ""),
                dev_labels.get(row.get("deviation_type"), row.get("deviation_type") or ""),
            ]
            for col, val in enumerate(vals):
                item = QTableWidgetItem(str(val))
                if col in (0, 1, 3, 5, 6):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.tbl_recent.setItem(i, col, item)

    def _selected_deviation_rows(self) -> List[dict]:
        selected = sorted({idx.row() for idx in self.tbl_deviations.selectedIndexes()})
        return [self._deviation_rows[r] for r in selected if 0 <= r < len(self._deviation_rows)]

    def _on_drill_all(self):
        pending = [r for r in self._deviation_rows if r.get("status") == "pending"]
        if pending:
            self.start_quiz_requested.emit(pending)
            self.accept()

    def _on_drill_selected(self):
        sel = self._selected_deviation_rows()
        if sel:
            self.start_quiz_requested.emit(sel)
            self.accept()

    def _on_accept_selected(self):
        sess = getattr(self.training_manager, "user_session", None) if self.training_manager else None
        for r in self._selected_deviation_rows():
            set_deviation_status(sess, r["id"], "accepted")
        self.refresh_all()

    def _on_dismiss_selected(self):
        sess = getattr(self.training_manager, "user_session", None) if self.training_manager else None
        for r in self._selected_deviation_rows():
            set_deviation_status(sess, r["id"], "dismissed")
        self.refresh_all()

    def _on_reopen_selected(self):
        sess = getattr(self.training_manager, "user_session", None) if self.training_manager else None
        for r in self._selected_deviation_rows():
            set_deviation_status(sess, r["id"], "pending")
        self.refresh_all()

    def _on_open_selected_game(self):
        sel = self._selected_deviation_rows()
        if sel and sel[0].get("game_url"):
            webbrowser.open(sel[0]["game_url"])

    def _on_open_recent_game(self):
        selected = sorted({idx.row() for idx in self.tbl_recent.selectedIndexes()})
        if selected and 0 <= selected[0] < len(self._recent_rows):
            url = self._recent_rows[selected[0]].get("game_url")
            if url:
                webbrowser.open(url)

    def _on_settings_clicked(self):
        self.open_settings_requested.emit()
        self.accept()

    def _on_sync_clicked(self):
        if not self.training_manager:
            return
        self.btn_sync.setEnabled(False)
        self.sync_progress_bar.setVisible(True)
        self.lbl_sync_info.setText(tr_ui("online_games.syncing", "⏳ Synchronisiere Partien..."))
        settings = dict(self.training_manager.settings)
        force_rescan = bool(settings.get("game_sync_rescan_needed", False))
        self._sync_worker = GameSyncThread(
            profile_name=self.profile_name,
            settings=settings,
            config=get_config_dict(),
            force_rescan_since=force_rescan,
            parent=self,
        )

        def _prog(msg: str):
            if not sip.isdeleted(self) and not sip.isdeleted(self.lbl_sync_info):
                self.lbl_sync_info.setText(msg)

        def _done(_summary: dict):
            if sip.isdeleted(self):
                return
            self.btn_sync.setEnabled(True)
            self.sync_progress_bar.setVisible(False)
            if force_rescan:
                self.training_manager.set_setting("game_sync_rescan_needed", False)
            self.refresh_all()

        def _fail(msg: str):
            if sip.isdeleted(self):
                return
            self.btn_sync.setEnabled(True)
            self.sync_progress_bar.setVisible(False)
            self.lbl_sync_info.setText(f"❌ {msg}")

        self._sync_worker.progress_signal.connect(_prog)
        self._sync_worker.finished_signal.connect(_done)
        self._sync_worker.failed_signal.connect(_fail)
        self._sync_worker.start()
