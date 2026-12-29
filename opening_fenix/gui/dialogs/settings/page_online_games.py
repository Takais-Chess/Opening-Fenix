import os
import sys
from typing import Dict, List, Optional, Tuple

from PyQt6 import sip
from PyQt6.QtCore import QDate, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QDateEdit,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from opening_fenix.core.db.database import DatabaseManager
from opening_fenix.core.logger import logger
from opening_fenix.core.db.models import UserBase
from opening_fenix.core.services.game_deviation_service import (
    clear_online_game_history,
    count_imported_games,
    count_pending_user_deviations,
    get_last_sync_timestamp,
)
from opening_fenix.core.services.game_fetch_service import (
    parse_username_list,
    verify_platform_username,
)
from opening_fenix.core.threads import GameSyncThread
from opening_fenix.core.translation import tr_ui, tr_widget
from opening_fenix.core.utils import get_user_dir, is_free_training_profile
from opening_fenix.gui.scaling import scale
from opening_fenix.gui.widgets.controls import NoWheelComboBox, NoWheelSpinBox, ToggleSwitch


_TOKEN_USERNAME_CACHE: Dict[str, str] = {}


class _ResolveLichessTokenWorker(QThread):
    resolved_signal = pyqtSignal(str, str)  # (token, username)

    def __init__(self, token: str, parent=None):
        super().__init__(parent)
        self.token = token

    def run(self):
        from opening_fenix.core.services.lichess_lockout_service import resolve_token_username
        uname = ""
        try:
            uname = (resolve_token_username(self.token) or "").strip()
        except Exception:
            uname = ""
        self.resolved_signal.emit(self.token, uname)


class _VerifyAccountsWorker(QThread):
    finished_signal = pyqtSignal(list)

    def __init__(self, accounts: List[Tuple[str, str]], token: Optional[str] = None, parent=None):
        super().__init__(parent)
        self.accounts = list(accounts)
        self.token = token

    def run(self):
        results = []
        for platform, username in self.accounts:
            ok, msg = verify_platform_username(platform, username, token=self.token)
            results.append((platform, username, ok, msg))
        self.finished_signal.emit(results)


class OnlineGamesPageMixin:
    # ─── PAGE 3.3: Online Games (Lichess & Chess.com) — Profile-scoped ──────

    def _get_online_game_setting(self, key: str, default=None):
        if self.main_window and getattr(self.main_window, "training_manager", None):
            val = self.main_window.training_manager.get_setting(key)
            if val is not None:
                return val
            return default
        if hasattr(self, "profile_settings") and isinstance(self.profile_settings, dict):
            if key in self.profile_settings and self.profile_settings[key] is not None:
                return self.profile_settings[key]
        return default

    def _set_online_game_setting(self, key: str, value):
        """Stores online game settings strictly per-profile (never leaks into global config.json)."""
        if self.main_window and getattr(self.main_window, "training_manager", None):
            self.main_window.training_manager.set_setting(key, value)
        elif getattr(self, "profile_name", None):
            if not hasattr(self, "profile_settings") or self.profile_settings is None:
                self.profile_settings = {}
            self.profile_settings[key] = value
            self._save_profile_settings(self.profile_name, self.profile_settings)

    def _get_all_online_game_settings(self) -> dict:
        if self.main_window and getattr(self.main_window, "training_manager", None):
            return dict(self.main_window.training_manager.settings)
        if hasattr(self, "profile_settings") and isinstance(self.profile_settings, dict):
            return dict(self.profile_settings)
        return {}

    def _get_profile_visible_repos_for_online(self) -> List[str]:
        if self.main_window and getattr(self.main_window, "training_manager", None):
            try:
                return list(self.main_window.training_manager.get_visible_repos())
            except Exception:
                return []
        return []

    def _format_interval_preview_for_box(self, box: int) -> str:
        tm = getattr(self.main_window, "training_manager", None) if self.main_window else None
        if tm is not None and hasattr(tm, "format_box_interval_label"):
            return tm.format_box_interval_label(box)
        fallback = {1: "5 min", 2: "1 day", 3: "3 days", 4: "9 days", 5: "21 days", 6: "63 days", 7: "180 days"}
        return fallback.get(max(1, min(7, int(box))), "1 day")

    def init_page_trainer_online_games(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(16))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.nav_trainer_online_games", "🌐 Online-Partien (Lichess & Chess.com)"),
            tr_ui(
                "online_games.settings_page_sub",
                "Analysiere deine gespielten Lichess- und Chess.com-Partien gegen deine aktiven Repertoires und übe eigene Abweichungen gezielt nach.",
            ),
            badge_text=tr_ui("online_games.settings_badge", "🎯 Trainer · Online"),
            help_topic_id="game_review",
        ))

        self._og_sync_worker: Optional[GameSyncThread] = None
        self._og_verify_worker: Optional[_VerifyAccountsWorker] = None
        self._og_repo_date_widgets: Dict[str, Tuple[QCheckBox, QDateEdit]] = {}
        is_free = is_free_training_profile(self.profile_name)

        if is_free:
            free_banner = QFrame()
            free_banner.setObjectName("OnlineGamesFreeBanner")
            free_banner.setStyleSheet(f"""
                QFrame#OnlineGamesFreeBanner {{
                    background-color: #fef3c7;
                    border: 1px solid #f59e0b;
                    border-radius: {scale(8)}px;
                }}
            """)
            fb_lay = QHBoxLayout(free_banner)
            fb_lay.setContentsMargins(scale(12), scale(10), scale(12), scale(10))
            lbl_free = QLabel(tr_ui(
                "online_games.free_training_notice",
                "ℹ️ Online-Partien-Analyse ist im Freien Training nicht verfügbar. Bitte erstelle oder wähle ein normales Profil.",
            ))
            lbl_free.setWordWrap(True)
            lbl_free.setStyleSheet(f"color: #92400e; font-size: {scale(12)}px; font-weight: 600; background: transparent; border: none;")
            fb_lay.addWidget(lbl_free)
            layout.addWidget(free_banner)

        # ── Card 1: Activation & Sync ────────────────────────────────────────
        g_act = QGroupBox(tr_widget("online_games.grp_activation", "⚙️ Aktivierung & Synchronisation"))
        v_act = QVBoxLayout(g_act)
        v_act.setSpacing(scale(4))

        self.chk_og_enabled = ToggleSwitch()
        self.chk_og_enabled.setChecked(bool(self._get_online_game_setting("game_sync_enabled", False)) and not is_free)
        self.chk_og_enabled.setEnabled(not is_free)
        self.chk_og_enabled.toggled.connect(self._on_og_enabled_toggled)
        v_act.addWidget(self._make_hairline_row(
            tr_ui("online_games.enable_title", "Online-Partien-Analyse aktivieren"),
            tr_ui(
                "online_games.enable_sub",
                "Prüft beim Start dezent im Hintergrund auf neue beendete Partien. Deaktiviert = keinerlei API-Abfragen und ausgeblendetes Menü.",
            ),
            self.chk_og_enabled,
        ))

        actions_row = QWidget()
        actions_row.setObjectName("OnlineGamesActionsRow")
        actions_row.setStyleSheet("#OnlineGamesActionsRow { background-color: transparent; }")
        h_actions = QHBoxLayout(actions_row)
        h_actions.setContentsMargins(0, scale(6), 0, scale(4))
        h_actions.setSpacing(scale(10))

        self.btn_og_sync_now = QPushButton(tr_widget("online_games.btn_sync_now", "🔄 Jetzt synchronisieren"))
        self.btn_og_sync_now.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_og_sync_now.clicked.connect(self._on_og_sync_now)

        self.btn_og_clear_history = QPushButton(tr_widget("online_games.btn_clear_history", "🗑️ Verlauf löschen"))
        self.btn_og_clear_history.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_og_clear_history.clicked.connect(self._on_og_clear_history)

        self.lbl_og_sync_status = QLabel("")
        self.lbl_og_sync_status.setWordWrap(True)
        self.lbl_og_sync_status.setStyleSheet(f"color: #475569; font-size: {scale(12)}px; background: transparent; border: none;")

        h_actions.addWidget(self.btn_og_sync_now)
        h_actions.addWidget(self.btn_og_clear_history)
        h_actions.addWidget(self.lbl_og_sync_status, 1)
        v_act.addWidget(actions_row)

        self.pb_og_sync = QProgressBar()
        self.pb_og_sync.setRange(0, 0)
        self.pb_og_sync.setTextVisible(False)
        self.pb_og_sync.setFixedHeight(scale(6))
        self.pb_og_sync.setStyleSheet(f"""
            QProgressBar {{
                background-color: #f1f5f9;
                border: none;
                border-radius: {scale(3)}px;
            }}
            QProgressBar::chunk {{
                background-color: #d35400;
                border-radius: {scale(3)}px;
            }}
        """)
        self.pb_og_sync.setVisible(False)
        v_act.addWidget(self.pb_og_sync)
        layout.addWidget(g_act)

        # Container whose children enable/disable with master toggle
        self.og_body_container = QWidget()
        self.og_body_container.setObjectName("OnlineGamesBodyContainer")
        self.og_body_container.setStyleSheet("#OnlineGamesBodyContainer { background-color: transparent; }")
        v_body = QVBoxLayout(self.og_body_container)
        v_body.setContentsMargins(0, 0, 0, 0)
        v_body.setSpacing(scale(16))

        # ── Card 2: Connected Accounts (Multi-Username) ──────────────────────
        g_acc = QGroupBox(tr_widget("online_games.grp_accounts", "👤 Verknüpfte Accounts (mehrere Namen möglich)"))
        v_acc = QVBoxLayout(g_acc)
        v_acc.setSpacing(scale(10))

        self.chk_og_use_token = QCheckBox(
            tr_widget("online_games.use_token_account", "Account aus dem globalen Lichess API-Token automatisch einbeziehen")
        )
        self.chk_og_use_token.setChecked(bool(self._get_online_game_setting("game_sync_lichess_use_token", True)))
        self.chk_og_use_token.toggled.connect(self._on_og_use_token_toggled)
        v_acc.addWidget(self.chk_og_use_token)

        # Lichess usernames block
        v_acc.addWidget(self._build_og_platform_header(tr_ui("online_games.lichess_usernames_label", "Lichess-Benutzernamen:")))
        self.txt_og_lichess_add = QLineEdit()
        self.txt_og_lichess_add.setPlaceholderText(tr_ui("online_games.username_placeholder", "Benutzername eingeben (Komma für mehrere)..."))
        self.txt_og_lichess_add.returnPressed.connect(lambda: self._add_og_usernames("lichess"))
        btn_add_l = QPushButton(tr_widget("online_games.btn_add_username", "+ Hinzufügen"))
        btn_add_l.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_add_l.clicked.connect(lambda: self._add_og_usernames("lichess"))
        h_l_in = QHBoxLayout()
        h_l_in.setSpacing(scale(8))
        h_l_in.addWidget(self.txt_og_lichess_add, 1)
        h_l_in.addWidget(btn_add_l)
        v_acc.addLayout(h_l_in)

        self.og_lichess_chips_host = QWidget()
        self.og_lichess_chips_host.setObjectName("OnlineGamesLichessChips")
        self.og_lichess_chips_host.setStyleSheet("#OnlineGamesLichessChips { background-color: transparent; }")
        self.og_lichess_chips_layout = QHBoxLayout(self.og_lichess_chips_host)
        self.og_lichess_chips_layout.setContentsMargins(0, scale(2), 0, scale(2))
        self.og_lichess_chips_layout.setSpacing(scale(6))
        v_acc.addWidget(self.og_lichess_chips_host)

        # Chess.com usernames block
        v_acc.addWidget(self._build_og_platform_header(tr_ui("online_games.chesscom_usernames_label", "Chess.com-Benutzernamen:")))
        self.txt_og_chesscom_add = QLineEdit()
        self.txt_og_chesscom_add.setPlaceholderText(tr_ui("online_games.username_placeholder", "Benutzername eingeben (Komma für mehrere)..."))
        self.txt_og_chesscom_add.returnPressed.connect(lambda: self._add_og_usernames("chesscom"))
        btn_add_c = QPushButton(tr_widget("online_games.btn_add_username", "+ Hinzufügen"))
        btn_add_c.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_add_c.clicked.connect(lambda: self._add_og_usernames("chesscom"))
        h_c_in = QHBoxLayout()
        h_c_in.setSpacing(scale(8))
        h_c_in.addWidget(self.txt_og_chesscom_add, 1)
        h_c_in.addWidget(btn_add_c)
        v_acc.addLayout(h_c_in)

        self.og_chesscom_chips_host = QWidget()
        self.og_chesscom_chips_host.setObjectName("OnlineGamesChesscomChips")
        self.og_chesscom_chips_host.setStyleSheet("#OnlineGamesChesscomChips { background-color: transparent; }")
        self.og_chesscom_chips_layout = QHBoxLayout(self.og_chesscom_chips_host)
        self.og_chesscom_chips_layout.setContentsMargins(0, scale(2), 0, scale(2))
        self.og_chesscom_chips_layout.setSpacing(scale(6))
        v_acc.addWidget(self.og_chesscom_chips_host)

        # Verify accounts row
        h_verify = QHBoxLayout()
        h_verify.setSpacing(scale(10))
        self.btn_og_verify = QPushButton(tr_widget("online_games.btn_verify_accounts", "🧪 Accounts prüfen"))
        self.btn_og_verify.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_og_verify.clicked.connect(self._on_og_verify_accounts)
        self.lbl_og_verify_status = QLabel("")
        self.lbl_og_verify_status.setWordWrap(True)
        self.lbl_og_verify_status.setStyleSheet(f"color: #475569; font-size: {scale(12)}px; background: transparent; border: none;")
        h_verify.addWidget(self.btn_og_verify)
        h_verify.addWidget(self.lbl_og_verify_status, 1)
        v_acc.addLayout(h_verify)

        v_body.addWidget(g_acc)

        # ── Card 3: Filters & Start Date ─────────────────────────────────────
        g_flt = QGroupBox(tr_widget("online_games.grp_filters", "📅 Zeitkontrollen & Startdatum"))
        v_flt = QVBoxLayout(g_flt)
        v_flt.setSpacing(scale(8))

        tc_widget = QWidget()
        tc_widget.setObjectName("OnlineGamesTimeControls")
        tc_widget.setStyleSheet("#OnlineGamesTimeControls { background-color: transparent; }")
        h_tc = QHBoxLayout(tc_widget)
        h_tc.setContentsMargins(0, 0, 0, 0)
        h_tc.setSpacing(scale(12))
        saved_tcs = set(self._get_online_game_setting("game_sync_time_controls", ["classical", "rapid", "blitz"]) or [])
        self.og_tc_checkboxes: Dict[str, QCheckBox] = {}
        tc_defs = [
            ("classical", tr_ui("online_games.tc_classical", "Classical")),
            ("rapid", tr_ui("online_games.tc_rapid", "Rapid")),
            ("blitz", tr_ui("online_games.tc_blitz", "Blitz")),
            ("bullet", tr_ui("online_games.tc_bullet", "Bullet")),
            ("daily", tr_ui("online_games.tc_daily", "Daily")),
        ]
        for key, label in tc_defs:
            cb = QCheckBox(label)
            cb.setChecked(key in saved_tcs)
            cb.toggled.connect(self._on_og_time_controls_changed)
            self.og_tc_checkboxes[key] = cb
            h_tc.addWidget(cb)
        v_flt.addWidget(self._make_hairline_row(
            tr_ui("online_games.time_controls_title", "Zeitkontrollen:"),
            tr_ui("online_games.time_controls_sub", "Bullet ist standardmäßig deaktiviert, um Maus-Ausrutscher zu vermeiden."),
            tc_widget,
        ))

        self.date_og_since = QDateEdit()
        self.date_og_since.setCalendarPopup(True)
        self.date_og_since.setDisplayFormat("dd.MM.yyyy")
        self.date_og_since.setMinimumWidth(scale(160))
        self.date_og_since.setFixedHeight(scale(34))
        self._style_og_date_edit(self.date_og_since)
        saved_since = str(self._get_online_game_setting("game_sync_since_date", "") or "").strip()
        parsed_qdate = QDate.fromString(saved_since, "yyyy-MM-dd") if saved_since else QDate()
        default_six_months = QDate.currentDate().addMonths(-6)
        self.date_og_since.setDate(parsed_qdate if parsed_qdate.isValid() else default_six_months)
        self.date_og_since.dateChanged.connect(self._on_og_global_since_changed)
        v_flt.addWidget(self._make_hairline_row(
            tr_ui("online_games.since_date_title", "Partien berücksichtigen ab:"),
            tr_ui("online_games.since_date_sub", "Ältere Partien vor diesem Datum werden ignoriert – ideal, wenn du ein neues Repertoire gerade erst lernst."),
            self.date_og_since,
        ))

        # Per-repertoire start date overrides
        lbl_repo_dates = QLabel(tr_ui("online_games.repo_since_title", "Individuelles Startdatum pro Repertoire (optional):"))
        lbl_repo_dates.setStyleSheet(f"font-weight: 600; font-size: {scale(12)}px; color: #1e293b; background: transparent; border: none; padding-top: {scale(4)}px;")
        v_flt.addWidget(lbl_repo_dates)

        self.tbl_og_repo_dates = QTableWidget(0, 3)
        self.tbl_og_repo_dates.setHorizontalHeaderLabels([
            tr_ui("online_games.col_repertoire", "Repertoire"),
            tr_ui("online_games.col_custom_date", "Eigenes Datum"),
            tr_ui("online_games.col_start_date", "Startdatum"),
        ])
        self.tbl_og_repo_dates.verticalHeader().setVisible(False)
        self.tbl_og_repo_dates.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.tbl_og_repo_dates.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_og_repo_dates.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_og_repo_dates.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_og_repo_dates.setMinimumHeight(scale(110))
        self.tbl_og_repo_dates.setMaximumHeight(scale(220))
        v_flt.addWidget(self.tbl_og_repo_dates)
        v_body.addWidget(g_flt)

        # ── Card 4: Leitner SRS Impact ───────────────────────────────────────
        g_srs = QGroupBox(tr_widget("online_games.grp_srs", "📦 Auswirkung auf Leitner-Trainingsdaten"))
        v_srs = QVBoxLayout(g_srs)
        v_srs.setSpacing(scale(4))

        self.chk_og_srs_enabled = ToggleSwitch()
        self.chk_og_srs_enabled.setChecked(bool(self._get_online_game_setting("game_sync_srs_enabled", False)))
        self.chk_og_srs_enabled.toggled.connect(self._on_og_srs_changed)
        v_srs.addWidget(self._make_hairline_row(
            tr_ui("online_games.srs_enable_title", "Trainingsfortschritt bei Abweichungs-Quiz anpassen"),
            tr_ui("online_games.srs_enable_sub", "Aus = reine Übung (deine Leitner-Boxen und Fälligkeitsdaten bleiben unverändert)."),
            self.chk_og_srs_enabled,
        ))

        self.og_srs_options_box = QWidget()
        self.og_srs_options_box.setObjectName("OnlineGamesSrsOptions")
        self.og_srs_options_box.setStyleSheet("#OnlineGamesSrsOptions { background-color: transparent; }")
        v_srs_opt = QVBoxLayout(self.og_srs_options_box)
        v_srs_opt.setContentsMargins(0, 0, 0, 0)
        v_srs_opt.setSpacing(scale(6))

        self.combo_og_srs_mode = NoWheelComboBox()
        self.combo_og_srs_mode.setMinimumWidth(scale(320))
        self.combo_og_srs_mode.addItem(
            tr_ui("online_games.srs_mode_box2", "Nach korrektem Zug auf Box 2 setzen"),
            "move_to_box_2_after_correct",
        )
        self.combo_og_srs_mode.addItem(
            tr_ui("online_games.srs_mode_step_down", "Um X Boxen zurückstufen"),
            "step_down_by",
        )
        self.combo_og_srs_mode.addItem(
            tr_ui("online_games.srs_mode_set_box", "Auf Box X zurückstufen"),
            "set_to_box",
        )
        saved_mode = str(self._get_online_game_setting("game_sync_srs_mode", "move_to_box_2_after_correct"))
        idx_m = self.combo_og_srs_mode.findData(saved_mode)
        if idx_m >= 0:
            self.combo_og_srs_mode.setCurrentIndex(idx_m)
        self.combo_og_srs_mode.currentIndexChanged.connect(self._on_og_srs_changed)
        v_srs_opt.addWidget(self._make_hairline_row(
            tr_ui("online_games.srs_mode_label", "Verhalten nach gelöster Abweichung:"),
            tr_ui("online_games.srs_mode_sub", "Wähle, wie der Zug nach dem richtigen Nachspielen in deinem Leitner-System eingeordnet wird."),
            self.combo_og_srs_mode,
        ))

        self.spin_og_step_down = NoWheelSpinBox()
        self.spin_og_step_down.setRange(1, 6)
        self.spin_og_step_down.setValue(max(1, min(6, int(self._get_online_game_setting("game_sync_srs_step_down", 1) or 1))))
        self.spin_og_step_down.valueChanged.connect(self._on_og_srs_changed)
        self.row_og_step_down = self._make_hairline_row(
            tr_ui("online_games.srs_step_down_label", "Anzahl Boxen zurückstufen:"),
            tr_ui("online_games.srs_step_down_sub", "Reduziert die aktuelle Box des Zugs um X (mindestens Box 1)."),
            self.spin_og_step_down,
        )
        v_srs_opt.addWidget(self.row_og_step_down)

        self.spin_og_target_box = NoWheelSpinBox()
        self.spin_og_target_box.setRange(1, 7)
        self.spin_og_target_box.setValue(max(1, min(7, int(self._get_online_game_setting("game_sync_srs_target_box", 2) or 2))))
        self.spin_og_target_box.valueChanged.connect(self._on_og_srs_changed)
        self.row_og_target_box = self._make_hairline_row(
            tr_ui("online_games.srs_target_box_label", "Ziel-Box:"),
            tr_ui("online_games.srs_target_box_sub", "Stuft höhere Boxen auf diese Box herunter (niedrigere Boxen bleiben unverändert)."),
            self.spin_og_target_box,
        )
        v_srs_opt.addWidget(self.row_og_target_box)

        self.lbl_og_srs_preview = QLabel("")
        self.lbl_og_srs_preview.setWordWrap(True)
        self.lbl_og_srs_preview.setStyleSheet(f"color: #334155; font-size: {scale(12)}px; font-style: italic; background: transparent; border: none; padding: {scale(4)}px;")
        v_srs_opt.addWidget(self.lbl_og_srs_preview)

        v_srs.addWidget(self.og_srs_options_box)
        v_body.addWidget(g_srs)

        layout.addWidget(self.og_body_container)
        layout.addStretch()

        self.refresh_online_games_page()

    def _build_og_platform_header(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(f"font-weight: 700; font-size: {scale(12)}px; color: #0f172a; background: transparent; border: none;")
        return lbl

    def _style_og_date_edit(self, date_edit: QDateEdit):
        from opening_fenix.core.data_tools import get_base_path
        chevron_path = os.path.join(get_base_path(), "assets", "Icons", "chevron_down.svg").replace("\\", "/")
        arrow_css = (
            f"image: url({chevron_path}); width: {scale(12)}px; height: {scale(12)}px;"
            if os.path.exists(chevron_path)
            else f"width: {scale(10)}px; height: {scale(10)}px;"
        )
        date_edit.setObjectName("OnlineGamesDateEdit")
        date_edit.setCursor(Qt.CursorShape.PointingHandCursor)
        date_edit.setStyleSheet(f"""
            QDateEdit#OnlineGamesDateEdit {{
                background-color: #ffffff;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: {scale(8)}px;
                padding: {scale(4)}px {scale(28)}px {scale(4)}px {scale(12)}px;
                font-size: {scale(12)}px;
                font-weight: 600;
            }}
            QDateEdit#OnlineGamesDateEdit:hover {{
                border-color: #94a3b8;
            }}
            QDateEdit#OnlineGamesDateEdit:focus {{
                border: 1.5px solid #d35400;
            }}
            QDateEdit#OnlineGamesDateEdit:disabled {{
                background-color: #f1f5f9;
                color: #94a3b8;
                border-color: #e2e8f0;
            }}
            QDateEdit#OnlineGamesDateEdit::drop-down {{
                subcontrol-origin: padding;
                subcontrol-position: top right;
                width: {scale(26)}px;
                border-left: 1px solid #e2e8f0;
                border-top-right-radius: {scale(8)}px;
                border-bottom-right-radius: {scale(8)}px;
                background-color: #f8fafc;
            }}
            QDateEdit#OnlineGamesDateEdit::drop-down:hover {{
                background-color: #e2e8f0;
            }}
            QDateEdit#OnlineGamesDateEdit::down-arrow {{
                {arrow_css}
            }}
            QCalendarWidget QWidget#qt_calendar_navigationbar {{
                background-color: #0f172a;
            }}
            QCalendarWidget QToolButton {{
                color: #ffffff;
                background: transparent;
                border: none;
                font-weight: 700;
                padding: {scale(4)}px {scale(8)}px;
            }}
            QCalendarWidget QToolButton:hover {{
                background-color: rgba(255, 255, 255, 0.14);
                border-radius: {scale(4)}px;
            }}
            QCalendarWidget QAbstractItemView:enabled {{
                background-color: #ffffff;
                color: #0f172a;
                selection-background-color: #d35400;
                selection-color: #ffffff;
                font-size: {scale(12)}px;
            }}
            QCalendarWidget QAbstractItemView:disabled {{
                color: #94a3b8;
            }}
        """)

    def refresh_online_games_page(self):
        if not hasattr(self, "chk_og_enabled") or sip.isdeleted(self.chk_og_enabled):
            return
        is_free = is_free_training_profile(self.profile_name)
        enabled = bool(self._get_online_game_setting("game_sync_enabled", False)) and not is_free

        self.chk_og_enabled.blockSignals(True)
        self.chk_og_enabled.setChecked(enabled)
        self.chk_og_enabled.setEnabled(not is_free)
        self.chk_og_enabled.blockSignals(False)

        self.og_body_container.setEnabled(enabled)
        self.btn_og_sync_now.setEnabled(enabled)
        self.btn_og_clear_history.setEnabled(not is_free)

        self._render_og_username_chips("lichess")
        self._render_og_username_chips("chesscom")
        self._populate_og_repo_dates_table()
        self._update_og_srs_visibility_and_preview()
        self._refresh_og_sync_status_label()
        if not is_free:
            self._maybe_auto_add_lichess_token_username()

    def _render_og_username_chips(self, platform: str):
        key = "game_sync_lichess_usernames" if platform == "lichess" else "game_sync_chesscom_usernames"
        lay = self.og_lichess_chips_layout if platform == "lichess" else self.og_chesscom_chips_layout
        while lay.count():
            item = lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        users = parse_username_list(self._get_online_game_setting(key, []))
        if not users:
            lbl_empty = QLabel(tr_ui("online_games.no_usernames_added", "Noch keine Benutzernamen hinzugefügt."))
            lbl_empty.setStyleSheet(f"color: #64748b; font-size: {scale(11)}px; font-style: italic; background: transparent; border: none;")
            lay.addWidget(lbl_empty)
            lay.addStretch()
            return

        for uname in users:
            chip = QFrame()
            chip.setObjectName("OnlineGamesUserChip")
            chip.setStyleSheet(f"""
                QFrame#OnlineGamesUserChip {{
                    background-color: #ffffff;
                    border: 1px solid #cbd5e1;
                    border-radius: {scale(12)}px;
                }}
            """)
            hc = QHBoxLayout(chip)
            hc.setContentsMargins(scale(10), scale(3), scale(6), scale(3))
            hc.setSpacing(scale(6))
            lbl_u = QLabel(uname)
            lbl_u.setStyleSheet(f"color: #0f172a; font-size: {scale(12)}px; font-weight: 600; background: transparent; border: none;")
            btn_rm = QPushButton("×")
            btn_rm.setFixedSize(scale(18), scale(18))
            btn_rm.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_rm.setStyleSheet(f"""
                QPushButton {{
                    border: none;
                    background: transparent;
                    color: #64748b;
                    font-weight: bold;
                    font-size: {scale(13)}px;
                    padding: 0;
                }}
                QPushButton:hover {{ color: #dc2626; }}
            """)
            btn_rm.clicked.connect(lambda _c=False, p=platform, u=uname: self._remove_og_username(p, u))
            hc.addWidget(lbl_u)
            hc.addWidget(btn_rm)
            lay.addWidget(chip)
        lay.addStretch()

    def _on_og_use_token_toggled(self, checked: bool):
        self._set_online_game_setting("game_sync_lichess_use_token", bool(checked))
        if checked:
            self._maybe_auto_add_lichess_token_username()

    def _maybe_auto_add_lichess_token_username(self):
        """Resolves the global Lichess API token username (async) and adds it to the chip list if not present."""
        if not bool(self._get_online_game_setting("game_sync_lichess_use_token", True)):
            return
        token = str((self.get_config() or {}).get("lichess_token") or "").strip()
        if not token or token == "YOUR_TOKEN_HERE":
            return

        cached = _TOKEN_USERNAME_CACHE.get(token)
        if cached:
            self._apply_resolved_lichess_token_username(cached)
            return

        if "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ:
            return

        existing_worker = getattr(self, "_og_token_worker", None)
        if existing_worker is not None and not sip.isdeleted(existing_worker) and existing_worker.isRunning():
            return

        worker = _ResolveLichessTokenWorker(token, parent=self)
        self._og_token_worker = worker

        def _on_resolved(tok: str, uname: str):
            if uname:
                _TOKEN_USERNAME_CACHE[tok] = uname
            if sip.isdeleted(self) or not hasattr(self, "og_lichess_chips_layout"):
                return
            if uname:
                self._apply_resolved_lichess_token_username(uname)

        worker.resolved_signal.connect(_on_resolved)
        worker.start()

    def _apply_resolved_lichess_token_username(self, uname: str) -> bool:
        """Inserts a resolved Lichess token username into the profile's Lichess list if missing."""
        uname = (uname or "").strip()
        if not uname:
            return False
        if not bool(self._get_online_game_setting("game_sync_lichess_use_token", True)):
            return False
        existing = parse_username_list(self._get_online_game_setting("game_sync_lichess_usernames", []))
        if uname.lower() in {u.lower() for u in existing}:
            return False
        updated = [uname] + existing
        self._set_online_game_setting("game_sync_lichess_usernames", updated)
        if hasattr(self, "og_lichess_chips_layout") and not sip.isdeleted(self.og_lichess_chips_host):
            self._render_og_username_chips("lichess")
        self._schedule_og_auto_sync()
        return True

    def _schedule_og_auto_sync(self, delay_ms: int = 1200):
        """Schedules a debounced sync after usernames are added; hands off to MainWindow if Settings closes first."""
        if is_free_training_profile(self.profile_name):
            return
        self._og_needs_sync_on_close = True
        if not bool(self._get_online_game_setting("game_sync_enabled", False)):
            return
        if "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ:
            return
        timer = getattr(self, "_og_auto_sync_timer", None)
        if timer is None or sip.isdeleted(timer):
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._run_scheduled_og_auto_sync)
            self._og_auto_sync_timer = timer
        timer.start(delay_ms)

    def _run_scheduled_og_auto_sync(self):
        if sip.isdeleted(self) or not hasattr(self, "btn_og_sync_now") or sip.isdeleted(self.btn_og_sync_now):
            return
        if not bool(self._get_online_game_setting("game_sync_enabled", False)):
            return
        worker = getattr(self, "_og_sync_worker", None)
        if worker is not None and not sip.isdeleted(worker) and worker.isRunning():
            self._og_resync_after_current = True
            return
        self._og_needs_sync_on_close = False
        self._on_og_sync_now()

    def _handoff_og_sync_on_close(self):
        """If a username was added or a sync was interrupted by closing Settings, run it on MainWindow."""
        timer = getattr(self, "_og_auto_sync_timer", None)
        if timer is not None and not sip.isdeleted(timer) and timer.isActive():
            timer.stop()
            self._og_needs_sync_on_close = True
        worker = getattr(self, "_og_sync_worker", None)
        was_running = bool(worker is not None and not sip.isdeleted(worker) and worker.isRunning())
        needs_sync = bool(getattr(self, "_og_needs_sync_on_close", False)) or was_running
        self._og_needs_sync_on_close = False
        self._og_resync_after_current = False
        if needs_sync and self.main_window and hasattr(self.main_window, "_maybe_run_bg_game_sync"):
            self.main_window._maybe_run_bg_game_sync(force=True)

    def _add_og_usernames(self, platform: str):
        key = "game_sync_lichess_usernames" if platform == "lichess" else "game_sync_chesscom_usernames"
        txt = self.txt_og_lichess_add if platform == "lichess" else self.txt_og_chesscom_add
        raw = txt.text().strip()
        if not raw:
            return
        existing = parse_username_list(self._get_online_game_setting(key, []))
        merged = parse_username_list(existing + parse_username_list(raw))
        self._set_online_game_setting(key, merged)
        txt.clear()
        self._render_og_username_chips(platform)
        if len(merged) > len(existing):
            self._schedule_og_auto_sync()

    def _remove_og_username(self, platform: str, username: str):
        key = "game_sync_lichess_usernames" if platform == "lichess" else "game_sync_chesscom_usernames"
        existing = parse_username_list(self._get_online_game_setting(key, []))
        updated = [u for u in existing if u.lower() != username.lower()]
        self._set_online_game_setting(key, updated)
        if platform == "lichess":
            token = str((self.get_config() or {}).get("lichess_token") or "").strip()
            cached_tok_user = _TOKEN_USERNAME_CACHE.get(token, "")
            if cached_tok_user and cached_tok_user.lower() == username.lower():
                self._set_online_game_setting("game_sync_lichess_use_token", False)
                if hasattr(self, "chk_og_use_token") and not sip.isdeleted(self.chk_og_use_token):
                    self.chk_og_use_token.blockSignals(True)
                    self.chk_og_use_token.setChecked(False)
                    self.chk_og_use_token.blockSignals(False)
        self._render_og_username_chips(platform)

    def _populate_og_repo_dates_table(self):
        self._og_repo_date_widgets.clear()
        repos = self._get_profile_visible_repos_for_online()
        overrides = self._get_online_game_setting("game_sync_repo_since_dates", {}) or {}
        global_date = self.date_og_since.date()
        self.tbl_og_repo_dates.setRowCount(len(repos))

        for row_idx, repo_name in enumerate(repos):
            item_name = QTableWidgetItem(repo_name)
            item_name.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.tbl_og_repo_dates.setItem(row_idx, 0, item_name)

            raw_ov = str(overrides.get(repo_name) or "").strip() if isinstance(overrides, dict) else ""
            has_ov = bool(raw_ov)

            chk_host = QWidget()
            chk_host.setObjectName("OgChkHost")
            chk_host.setStyleSheet("#OgChkHost { background-color: transparent; }")
            h_chk = QHBoxLayout(chk_host)
            h_chk.setContentsMargins(scale(8), 0, scale(8), 0)
            h_chk.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cb = QCheckBox()
            cb.setChecked(has_ov)
            h_chk.addWidget(cb)
            self.tbl_og_repo_dates.setCellWidget(row_idx, 1, chk_host)

            de = QDateEdit()
            de.setCalendarPopup(True)
            de.setDisplayFormat("dd.MM.yyyy")
            de.setMinimumWidth(scale(140))
            de.setFixedHeight(scale(30))
            self._style_og_date_edit(de)
            ov_date = QDate.fromString(raw_ov, "yyyy-MM-dd") if has_ov else QDate()
            de.setDate(ov_date if ov_date.isValid() else global_date)
            de.setEnabled(has_ov)
            self.tbl_og_repo_dates.setCellWidget(row_idx, 2, de)

            cb.toggled.connect(lambda c, r=repo_name, d=de: self._on_og_repo_date_toggled(r, c, d))
            de.dateChanged.connect(lambda qd, r=repo_name, c=cb: self._on_og_repo_date_changed(r, qd, c))
            self._og_repo_date_widgets[repo_name] = (cb, de)

    def _on_og_enabled_toggled(self, checked: bool):
        self._set_online_game_setting("game_sync_enabled", bool(checked))
        if checked:
            self._set_online_game_setting("game_sync_prompt_state", "configured")
            if not str(self._get_online_game_setting("game_sync_since_date", "") or "").strip():
                six_months_q = QDate.currentDate().addMonths(-6)
                self._set_online_game_setting("game_sync_since_date", six_months_q.toString("yyyy-MM-dd"))
                self.date_og_since.blockSignals(True)
                self.date_og_since.setDate(six_months_q)
                self.date_og_since.blockSignals(False)
        self.og_body_container.setEnabled(bool(checked))
        self.btn_og_sync_now.setEnabled(bool(checked))
        if checked:
            self._maybe_auto_add_lichess_token_username()
            has_users = bool(
                parse_username_list(self._get_online_game_setting("game_sync_lichess_usernames", []))
                or parse_username_list(self._get_online_game_setting("game_sync_chesscom_usernames", []))
            )
            if has_users and getattr(self, "_og_needs_sync_on_close", False):
                self._schedule_og_auto_sync()
        if self.main_window and hasattr(self.main_window, "refresh_online_games_ui"):
            self.main_window.refresh_online_games_ui()

    def _on_og_time_controls_changed(self):
        selected = [k for k, cb in self.og_tc_checkboxes.items() if cb.isChecked()]
        self._set_online_game_setting("game_sync_time_controls", selected)

    def _prune_og_cache_for_since_dates(self):
        tm = getattr(self.main_window, "training_manager", None) if self.main_window else None
        session = getattr(tm, "user_session", None) if tm else None
        if session is None:
            return
        try:
            from opening_fenix.core.services.game_deviation_service import prune_online_game_cache_before_since_dates
            visible_repos = self._get_profile_visible_repos_for_online()
            settings = self._get_all_online_game_settings()
            res = prune_online_game_cache_before_since_dates(session, visible_repos, settings)
            if res.get("games_deleted") or res.get("deviations_deleted"):
                self._refresh_og_sync_status_label()
                if self.main_window and hasattr(self.main_window, "refresh_online_games_ui"):
                    self.main_window.refresh_online_games_ui()
        except Exception as exc:
            logger.warning(f"Failed to prune online game cache for updated start date: {exc}")

    def _on_og_global_since_changed(self, qdate: QDate):
        new_iso = qdate.toString("yyyy-MM-dd")
        old_iso = str(self._get_online_game_setting("game_sync_since_date", "") or "")
        self._set_online_game_setting("game_sync_since_date", new_iso)
        if not old_iso or new_iso < old_iso:
            self._set_online_game_setting("game_sync_rescan_needed", True)
        self._prune_og_cache_for_since_dates()

    def _on_og_repo_date_toggled(self, repo_name: str, checked: bool, date_edit: QDateEdit):
        date_edit.setEnabled(bool(checked))
        overrides = dict(self._get_online_game_setting("game_sync_repo_since_dates", {}) or {})
        if checked:
            overrides[repo_name] = date_edit.date().toString("yyyy-MM-dd")
            self._set_online_game_setting("game_sync_rescan_needed", True)
        else:
            overrides.pop(repo_name, None)
        self._set_online_game_setting("game_sync_repo_since_dates", overrides)
        self._prune_og_cache_for_since_dates()

    def _on_og_repo_date_changed(self, repo_name: str, qdate: QDate, checkbox: QCheckBox):
        if not checkbox.isChecked():
            return
        overrides = dict(self._get_online_game_setting("game_sync_repo_since_dates", {}) or {})
        old_iso = str(overrides.get(repo_name) or "")
        new_iso = qdate.toString("yyyy-MM-dd")
        overrides[repo_name] = new_iso
        self._set_online_game_setting("game_sync_repo_since_dates", overrides)
        if not old_iso or new_iso < old_iso:
            self._set_online_game_setting("game_sync_rescan_needed", True)
        self._prune_og_cache_for_since_dates()

    def _on_og_srs_changed(self):
        enabled = bool(self.chk_og_srs_enabled.isChecked())
        mode = str(self.combo_og_srs_mode.currentData() or "move_to_box_2_after_correct")
        step_down = int(self.spin_og_step_down.value())
        target_box = int(self.spin_og_target_box.value())
        self._set_online_game_setting("game_sync_srs_enabled", enabled)
        self._set_online_game_setting("game_sync_srs_mode", mode)
        self._set_online_game_setting("game_sync_srs_step_down", step_down)
        self._set_online_game_setting("game_sync_srs_target_box", target_box)
        self._update_og_srs_visibility_and_preview()

    def _update_og_srs_visibility_and_preview(self):
        enabled = bool(self.chk_og_srs_enabled.isChecked())
        mode = str(self.combo_og_srs_mode.currentData() or "move_to_box_2_after_correct")
        self.og_srs_options_box.setVisible(enabled)
        self.row_og_step_down.setVisible(enabled and mode == "step_down_by")
        self.row_og_target_box.setVisible(enabled and mode == "set_to_box")
        if not enabled:
            return
        if mode == "move_to_box_2_after_correct":
            lbl = self._format_interval_preview_for_box(2)
            self.lbl_og_srs_preview.setText(tr_ui(
                "online_games.srs_preview_box2",
                "ℹ️ Box 2 → nächste Wiederholung in {interval} (gemäß deinem aktiven Intervall-Preset).",
                interval=lbl,
            ))
        elif mode == "step_down_by":
            step = int(self.spin_og_step_down.value())
            self.lbl_og_srs_preview.setText(tr_ui(
                "online_games.srs_preview_step_down",
                "ℹ️ Beispiel: Ein Zug in Box 5 wird auf Box {new_box} gesetzt ({interval} bis zur nächsten Wiederholung).",
                new_box=max(1, 5 - step),
                interval=self._format_interval_preview_for_box(max(1, 5 - step)),
            ))
        else:
            tbox = int(self.spin_og_target_box.value())
            self.lbl_og_srs_preview.setText(tr_ui(
                "online_games.srs_preview_target_box",
                "ℹ️ Box {box} → nächste Wiederholung in {interval} (gemäß deinem aktiven Intervall-Preset).",
                box=tbox,
                interval=self._format_interval_preview_for_box(tbox),
            ))

    def _refresh_og_sync_status_label(self):
        if not hasattr(self, "lbl_og_sync_status") or sip.isdeleted(self.lbl_og_sync_status):
            return
        if is_free_training_profile(self.profile_name):
            self.lbl_og_sync_status.setText("")
            return
        db_path = os.path.join(get_user_dir(), "profiles", f"{self.profile_name}.db")
        if not os.path.exists(db_path):
            self.lbl_og_sync_status.setText(tr_ui("online_games.status_never_synced", "Noch nicht synchronisiert."))
            return
        tm = getattr(self.main_window, "training_manager", None) if self.main_window else None
        if tm is not None and tm.user_session is not None:
            last_dt = get_last_sync_timestamp(tm.user_session)
            games_count = count_imported_games(tm.user_session)
            pending = count_pending_user_deviations(tm.user_session)
        else:
            db = DatabaseManager(db_path, base=UserBase, read_only=True)
            sess = db.get_session()
            try:
                last_dt = get_last_sync_timestamp(sess)
                games_count = count_imported_games(sess)
                pending = count_pending_user_deviations(sess)
            finally:
                sess.close()
                db.close()

        if last_dt is None:
            self.lbl_og_sync_status.setText(tr_ui("online_games.status_never_synced", "Noch nicht synchronisiert."))
        else:
            ts_str = last_dt.strftime("%Y-%m-%d %H:%M UTC")
            self.lbl_og_sync_status.setText(tr_ui(
                "online_games.status_summary",
                "Zuletzt geprüft: {time} · {games} Partien geprüft · {count} offene Abweichungen",
                time=ts_str,
                games=games_count,
                count=pending,
            ))

    def _on_og_verify_accounts(self):
        from opening_fenix.core.services.game_deviation_service import get_effective_accounts
        token = self.get_config().get("lichess_token")
        lichess_u, chesscom_u = get_effective_accounts(self._get_all_online_game_settings(), lichess_token=token)
        accounts = [("lichess", u) for u in lichess_u] + [("chesscom", u) for u in chesscom_u]
        if not accounts:
            self.lbl_og_verify_status.setText(tr_ui("online_games.verify_none", "Bitte füge zuerst mindestens einen Benutzernamen hinzu."))
            return

        self.btn_og_verify.setEnabled(False)
        self.lbl_og_verify_status.setText(tr_ui("online_games.verify_checking", "⏳ Prüfe Accounts..."))
        self._og_verify_worker = _VerifyAccountsWorker(accounts, token=token, parent=self)

        def _done(results):
            if sip.isdeleted(self) or not hasattr(self, "lbl_og_verify_status") or sip.isdeleted(self.lbl_og_verify_status):
                return
            self.btn_og_verify.setEnabled(True)
            parts = []
            for plat, uname, ok, msg in results:
                tag = "Lichess" if plat == "lichess" else "Chess.com"
                parts.append(f"{'✅' if ok else '❌'} {tag}: {uname}" + ("" if ok else f" ({msg})"))
            self.lbl_og_verify_status.setText("  ·  ".join(parts))

        self._og_verify_worker.finished_signal.connect(_done)
        self._og_verify_worker.start()

    def _on_og_sync_now(self):
        if is_free_training_profile(self.profile_name):
            return
        existing_w = getattr(self, "_og_sync_worker", None)
        if existing_w is not None and not sip.isdeleted(existing_w) and existing_w.isRunning():
            return
        self._og_needs_sync_on_close = False
        self.btn_og_sync_now.setEnabled(False)
        self.pb_og_sync.setVisible(True)
        self.lbl_og_sync_status.setText(tr_ui("online_games.syncing", "⏳ Synchronisiere Partien..."))
        settings = self._get_all_online_game_settings()
        force_rescan = bool(settings.get("game_sync_rescan_needed", False))
        self._og_sync_worker = GameSyncThread(
            profile_name=self.profile_name,
            settings=settings,
            config=self.get_config(),
            force_rescan_since=force_rescan,
            parent=self,
        )

        def _on_prog(msg: str):
            if not sip.isdeleted(self) and not sip.isdeleted(self.lbl_og_sync_status):
                self.lbl_og_sync_status.setText(msg)

        def _on_ok(summary: dict):
            if sip.isdeleted(self) or sip.isdeleted(self.btn_og_sync_now):
                return
            self.btn_og_sync_now.setEnabled(bool(self._get_online_game_setting("game_sync_enabled", False)))
            self.pb_og_sync.setVisible(False)
            if force_rescan:
                self._set_online_game_setting("game_sync_rescan_needed", False)
            self._refresh_og_sync_status_label()
            errs = summary.get("errors") or []
            if errs:
                self.lbl_og_sync_status.setText(
                    self.lbl_og_sync_status.text() + f"  ·  ⚠️ {errs[0]}"
                )
            if self.main_window and hasattr(self.main_window, "refresh_online_games_ui"):
                self.main_window.refresh_online_games_ui()
            if getattr(self, "_og_resync_after_current", False):
                self._og_resync_after_current = False
                self._schedule_og_auto_sync(delay_ms=250)

        def _on_err(msg: str):
            if sip.isdeleted(self) or sip.isdeleted(self.btn_og_sync_now):
                return
            self.btn_og_sync_now.setEnabled(bool(self._get_online_game_setting("game_sync_enabled", False)))
            self.pb_og_sync.setVisible(False)
            self.lbl_og_sync_status.setText(f"❌ {msg}")

        self._og_sync_worker.progress_signal.connect(_on_prog)
        self._og_sync_worker.finished_signal.connect(_on_ok)
        self._og_sync_worker.failed_signal.connect(_on_err)
        self._og_sync_worker.start()

    def _on_og_clear_history(self):
        ans = QMessageBox.question(
            self,
            tr_ui("online_games.clear_confirm_title", "Partien-Verlauf löschen"),
            tr_ui(
                "online_games.clear_confirm_msg",
                "Möchtest du alle gespeicherten Online-Partien und Abweichungen für dieses Profil löschen? Deine Repertoires und Leitner-Fortschritte bleiben unberührt.",
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        tm = getattr(self.main_window, "training_manager", None) if self.main_window else None
        if tm is not None and tm.user_session is not None:
            clear_online_game_history(tm.user_session)
        else:
            db_path = os.path.join(get_user_dir(), "profiles", f"{self.profile_name}.db")
            if os.path.exists(db_path):
                db = DatabaseManager(db_path, base=UserBase)
                sess = db.get_session()
                try:
                    clear_online_game_history(sess)
                finally:
                    sess.close()
                    db.close()
        self._set_online_game_setting("game_sync_rescan_needed", True)
        self._refresh_og_sync_status_label()
        if self.main_window and hasattr(self.main_window, "refresh_online_games_ui"):
            self.main_window.refresh_online_games_ui()
