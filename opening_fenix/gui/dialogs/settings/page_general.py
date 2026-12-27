import os
import multiprocessing

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QWidget, QLabel, QScrollArea, QFrame, QGroupBox, QPushButton, QCheckBox, QLineEdit, QFileDialog, 
    QMessageBox, QSizePolicy, QHeaderView, QTableWidget, QTableWidgetItem, QAbstractItemView
)
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QBrush

from opening_fenix.core.version import APP_VERSION
from opening_fenix.core.data_tools import (
    get_user_dir, get_custom_data_dir,
    set_custom_data_dir, migrate_user_data
)
from opening_fenix.core.utils import (
    ENGINE_HASH_OPTIONS, get_default_engine_hash, migrate_legacy_engine_hash
)
from opening_fenix.core.translation import tr_ui, tr_widget
from opening_fenix.core.services.update_service import (
    UpdateCheckWorker, get_last_update_check_time, update_signals
)
from opening_fenix.gui.widgets.common import clear_table_safely
from opening_fenix.gui.dialogs.update_dialog import UpdateDialog
from opening_fenix.gui.styles import COLORS
from opening_fenix.gui.scaling import scale


from opening_fenix.gui.widgets.controls import (
    NoWheelComboBox,
)
from opening_fenix.gui.dialogs.settings.subdialogs import (
    _fmt_float,
)


class GeneralPagesMixin:
    # ─── PAGE 1.2: Chess Engine, Lichess APIs & Fairplay (Global) ───────────

    def init_page_engine_apis(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(18))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.nav_engine_apis", "🤖 Schach-Engine, Lichess APIs & Fairplay"),
            tr_ui("settings.engine_page_sub", "Verbinde Stockfish für lokale Stellungsanalysen und verwalte deinen Lichess API-Zugang sowie den Fairplay-Schutz."),
            help_topic_id="mistakes_lichess",
        ))

        # 🤖 Stockfish Engine Card
        g_engine = QGroupBox(tr_widget("settings.engine_config_title", "🤖 Schach-Engine Konfiguration"))
        v_engine = QVBoxLayout(g_engine)
        v_engine.setSpacing(0)

        init_engine_path = self.get_config().get("engine_path", "")
        self.txt_engine_path = QLineEdit(init_engine_path)
        self.txt_engine_path.setMinimumWidth(scale(280))
        self.txt_engine_path.setToolTip(init_engine_path)
        self.txt_engine_path.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.txt_engine_path.textChanged.connect(lambda t: (self.txt_engine_path.setToolTip(t), self.set_setting("engine_path", t)))
        btn_browse = QPushButton(tr_widget("common.browse", "Durchsuchen..."))
        btn_browse.clicked.connect(self.browse_engine_path)
        btn_download = QPushButton(tr_widget("settings.btn_download_engine", "⚡ Stockfish herunterladen"))
        btn_download.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_download.clicked.connect(self.download_stockfish_engine)

        w_epath = QWidget()
        v_epath = QVBoxLayout(w_epath)
        v_epath.setContentsMargins(0, 0, 0, 0)
        v_epath.setSpacing(scale(6))
        v_epath.addWidget(self.txt_engine_path)

        h_ebtns = QHBoxLayout()
        h_ebtns.setContentsMargins(0, 0, 0, 0)
        h_ebtns.setSpacing(scale(8))
        h_ebtns.addWidget(btn_browse)
        h_ebtns.addWidget(btn_download)
        h_ebtns.addStretch(1)
        v_epath.addLayout(h_ebtns)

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

        # 🌐 Lichess API & Fairplay Protection
        g_lich = QGroupBox(tr_widget("settings.lichess_fairplay_title", "🌐 Lichess API & Fairplay-Schutz"))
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

        self.chk_lockout_enabled = QCheckBox(tr_widget("settings.lockout_enabled", "Fairplay-Schutz aktivieren"))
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
            tr_ui("settings.storage_page_sub", "Lege fest, wie Repertoires, Profile und Backups gespeichert und zwischen PC & Laptop synchronisiert werden."),
            help_topic_id="cloud_sync",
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

                    from opening_fenix.core.services import cloud_sync_safety as safety
                    if safety.list_cloud_history(kind, name):
                        btn_hist = QPushButton("🕘")
                        btn_hist.setProperty("class", "TableIconBtn")
                        btn_hist.setCursor(Qt.CursorShape.PointingHandCursor)
                        btn_hist.setFixedSize(scale(30), scale(28))
                        btn_hist.setToolTip(tr_ui("settings.cloud_btn_history_tip", "Vorherige Cloud-Versionen anzeigen & wiederherstellen"))
                        btn_hist.clicked.connect(lambda _=False, k=kind, n=name: self._open_cloud_history(k, n))
                        act_l.addWidget(btn_hist)

                act_l.addStretch()
                if not row_h_computed and act_l.count() > 1:
                    row_h = max(row_h, act_w.sizeHint().height() + scale(4))
                    row_h_computed = True
                tbl.setCellWidget(row_idx, 5, act_w)
                tbl.setRowHeight(row_idx, row_h)

            tbl.resizeColumnToContents(5)
        finally:
            tbl.setUpdatesEnabled(True)

    def _open_cloud_history(self, kind: str, name: str):
        from opening_fenix.gui.widgets.cloud_sync_widgets import CloudHistoryDialog
        from opening_fenix.core.services.cloud_sync_manager import CloudSyncManager
        dlg = CloudHistoryDialog(kind=kind, name=name, parent=self)
        dlg.exec()
        if dlg.restored:
            self._refresh_cloud_storage_ui()
            CloudSyncManager.instance().refresh_status()
            self.populate_active_repo_dropdown()
            self.refresh_trainer_repertoire_cards()

    def _toggle_repertoire_cloud_exclusion(self, repo_name: str, excluded: bool):
        from opening_fenix.core.services.cloud_sync_service import CloudSyncService
        CloudSyncService.set_repertoire_excluded(repo_name, excluded)
        self._refresh_cloud_storage_ui()

    def _force_sync_item(self, mode: str, kind: str, name: str):
        from opening_fenix.core.services.cloud_sync_service import CloudSyncService
        from opening_fenix.core.services.cloud_sync_manager import CloudSyncManager
        if mode == "push":
            confirm_msg = tr_ui(
                "settings.cloud_force_push_confirm",
                "Möchtest du '{name}' in der Cloud wirklich mit deiner lokalen Version überschreiben? (Lokal → Cloud)",
                name=name,
            )
        else:
            confirm_msg = tr_ui(
                "settings.cloud_force_pull_confirm",
                "Möchtest du '{name}' lokal wirklich mit der Cloud-Version überschreiben? Vorher wird ein lokales Sicherheits-Backup erstellt. (Cloud → Lokal)",
                name=name,
            )
        reply = QMessageBox.warning(
            self,
            tr_ui("settings.cloud_force_confirm_title", "Überschreiben bestätigen"),
            confirm_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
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
        except Exception: pass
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

        handbook_row = QHBoxLayout()
        btn_handbook = QPushButton(
            tr_ui("help.btn_open_handbook", "📖 Vollständiges Nachschlagewerk öffnen (F1)")
        )
        btn_handbook.setObjectName("OpenHelpHandbookButton")
        btn_handbook.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_handbook.setStyleSheet(
            f"QPushButton#OpenHelpHandbookButton {{ "
            f"background-color: {COLORS['burnt_orange']}; color: #ffffff; "
            f"border: none; border-radius: {scale(8)}px; "
            f"padding: {scale(8)}px {scale(16)}px; font-weight: 700; font-size: {scale(13)}px; }}"
        )
        from opening_fenix.gui.dialogs.help_dialog import open_help_handbook
        btn_handbook.clicked.connect(lambda: open_help_handbook(self))
        handbook_row.addWidget(btn_handbook)
        handbook_row.addStretch()
        layout.addLayout(handbook_row)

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

