import os
import re
import datetime
import multiprocessing

from PyQt6 import sip
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QWidget, QFormLayout, QLabel, QScrollArea, QFrame, QGroupBox, QPushButton, QCheckBox, QProgressBar, QLineEdit, QFileDialog, 
    QMessageBox, QPlainTextEdit, QGridLayout, 
    QApplication, QSizePolicy, QHeaderView, QTableWidget, QTableWidgetItem, QProgressDialog, QRadioButton,
    QInputDialog, QAbstractItemView
)
from PyQt6.QtCore import Qt, QTimer

from opening_fenix.core.data_tools import (
    get_user_dir, copy_repertoire_comments, copy_repertoire_variations
)
from opening_fenix.core.utils import (
    get_repertoire_db_path, get_repertoire_dir, get_elo_display, get_elo_internal,
    ELO_DISPLAY_MAP
)
from opening_fenix.core.translation import tr_ui, tr_widget
from opening_fenix.core.services.repertoire_core_service import (
    RepertoireService, invalidate_repertoire_levels_cache
)
from opening_fenix.core.services.backup_service import (
    create_repertoire_backup, list_repertoire_backups, restore_repertoire_from_backup,
    export_portable_backup_zip,
)
from opening_fenix.gui.widgets.common import AutoAdjustButton, clear_table_safely
from opening_fenix.gui.dialogs.export_dialog import ExportDialog
from opening_fenix.gui.styles import COLORS
from opening_fenix.gui.scaling import scale


from opening_fenix.gui.widgets.controls import (
    NoWheelComboBox, NoWheelSpinBox, NoWheelDoubleSpinBox,
)
from opening_fenix.gui.dialogs.settings.subdialogs import (
    _fmt_int, _fmt_float,
    _scaled_pixmap_cache, get_cached_scaled_pixmap,
    TrainerRepoStatsWorker, run_external_backup_import_flow,
)

def _usd_mod():
    import opening_fenix.gui.dialogs.unified_settings_dialog as _usd
    return _usd


# Keeps background priority-calculation threads alive even if the settings dialog closes mid-run
_prio_calc_workers_keepalive = []


class CreatorPagesMixin:
    # ─── PAGE 4.1: Repertoire Identity & Levels (Creator) ───────────────────

    def init_page_creator_identity(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(16))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.nav_creator_identity", "📋 Repertoire-Identität & Level"),
            tr_ui("settings.creator_identity_page_sub", "Verwalte Kurs-Metadaten, Spielerfarbe, Prio-Elo, Cover-Bild und die mehrstufige Level-Struktur."),
            help_topic_id="levels",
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
        self.tbl_cr_levels.setColumnCount(4)
        self.tbl_cr_levels.setHorizontalHeaderLabels([
            tr_ui("repo_settings.header_lvl", "Lvl"),
            tr_ui("repo_settings.header_name", "Bezeichnung"),
            tr_ui("repo_settings.header_target_elo", "Ziel-Elo (Trainer)"),
            tr_ui("repo_settings.header_actions", "Aktionen"),
        ])
        header = self.tbl_cr_levels.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.tbl_cr_levels.setColumnWidth(0, scale(58))
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.tbl_cr_levels.setColumnWidth(2, scale(145))
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.tbl_cr_levels.setColumnWidth(3, scale(128))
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
        self.tbl_cr_levels.viewport().setCursor(Qt.CursorShape.ArrowCursor)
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
                    self.tbl_cr_levels.setItem(idx, 0, it_ord)

                    it_nm = QTableWidgetItem(lvl['name'])
                    it_nm.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    it_nm.setFlags(it_nm.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self.tbl_cr_levels.setItem(idx, 1, it_nm)

                    target_elo = int(lvl.get('target_elo') or 1500)
                    it_elo = QTableWidgetItem(f"{target_elo} Elo")
                    it_elo.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    it_elo.setFlags(it_elo.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    it_elo.setData(Qt.ItemDataRole.UserRole, target_elo)
                    self.tbl_cr_levels.setItem(idx, 2, it_elo)

                    act_w = QWidget()
                    act_w.setObjectName("LevelActionsWidget")
                    act_w.setStyleSheet("QWidget#LevelActionsWidget { background: transparent; }")
                    act_l = QHBoxLayout(act_w)
                    act_l.setContentsMargins(scale(4), scale(2), scale(4), scale(2))
                    act_l.setSpacing(scale(4))
                    act_l.setAlignment(Qt.AlignmentFlag.AlignCenter)

                    btn_ren = QPushButton("✏️")
                    btn_ren.setObjectName("LevelRenameBtn")
                    btn_ren.setProperty("class", "TableIconBtn")
                    btn_ren.setCursor(Qt.CursorShape.PointingHandCursor)
                    btn_ren.setFixedSize(scale(30), scale(28))
                    btn_ren.setToolTip(tr_ui("repo_settings.tooltip_rename_level", "Level umbenennen"))
                    btn_ren.clicked.connect(lambda _=False, r=idx: self.rename_creator_level(self.tbl_cr_levels.item(r, 1)))

                    btn_elo = QPushButton("🎯")
                    btn_elo.setObjectName("LevelEditEloBtn")
                    btn_elo.setProperty("class", "TableIconBtn")
                    btn_elo.setCursor(Qt.CursorShape.PointingHandCursor)
                    btn_elo.setFixedSize(scale(30), scale(28))
                    btn_elo.setToolTip(tr_ui("repo_settings.tooltip_edit_elo", "Ziel-Elo ändern"))
                    btn_elo.clicked.connect(lambda _=False, r=idx: self.edit_creator_level_elo(r))

                    btn_del = QPushButton("🗑️")
                    btn_del.setObjectName("LevelDeleteBtn")
                    btn_del.setProperty("class", "TableIconBtn")
                    btn_del.setCursor(Qt.CursorShape.PointingHandCursor)
                    btn_del.setFixedSize(scale(30), scale(28))
                    btn_del.setEnabled(len(levels) > 1)
                    btn_del.setToolTip(tr_ui("repo_settings.tooltip_delete_level", "Level löschen"))
                    btn_del.clicked.connect(lambda _=False, lo=lvl['order']: self.delete_creator_level(default_order=lo))

                    act_l.addWidget(btn_ren)
                    act_l.addWidget(btn_elo)
                    act_l.addWidget(btn_del)
                    self.tbl_cr_levels.setCellWidget(idx, 3, act_w)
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
            from opening_fenix.core.paths import get_repertoire_cover_path
            cover_path = get_repertoire_cover_path(name)
        if cover_path and os.path.exists(cover_path):
            pix = get_cached_scaled_pixmap(cover_path, scale(56), scale(56))
            self.lbl_cr_cover_preview.setPixmap(pix)
            self.btn_rem_cov.setEnabled(True)
        else:
            self.lbl_cr_cover_preview.clear()
            self.lbl_cr_cover_preview.setText(tr_ui("creator.lbl_no_image", "No Image"))
            self.btn_rem_cov.setEnabled(False)

    def rename_active_repertoire(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend: return
        old_name = backend.active_repo_name
        new_name, ok = QInputDialog.getText(
            self,
            tr_ui("creator.dlg_rename_title", "Rename"),
            tr_ui("creator.dlg_rename_prompt", "New name for the repertoire:"),
            QLineEdit.EchoMode.Normal,
            old_name,
        )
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
                else: QMessageBox.warning(self, tr_ui("common.error", "Error"), msg)

    def save_creator_elo(self, val):
        backend = self.ensure_backend_for_active_repo()
        if not backend or not getattr(backend, 'session', None): return
        internal_elo = get_elo_internal(val)
        backend.set_meta("elo", internal_elo)
        backend.set_meta("lichess_elo", internal_elo)
        synced = False
        try:
            # Multi-Elo: make Move.priority_score follow the new default if scores are already stored for it
            from opening_fenix.core.services.priority_service import sync_move_priorities_to_default_elo
            synced = sync_move_priorities_to_default_elo(backend.session, internal_elo)
        except Exception:
            synced = False
        try:
            backend.session.commit()
        except Exception:
            pass
        self.refresh_creator_info()
        self._notify_main_window_repertoire_elo(backend, internal_elo)
        if not synced:
            self._start_creator_prio_calculation(backend, internal_elo)

    def _notify_main_window_repertoire_elo(self, backend, internal_elo):
        if self.main_window and hasattr(self.main_window, 'set_repertoire_elo'):
            mw_backend = getattr(self.main_window, 'backend', None)
            if mw_backend and getattr(mw_backend, 'active_repo_name', None) == getattr(backend, 'active_repo_name', None):
                self.main_window.set_repertoire_elo(internal_elo)

    def _start_creator_prio_calculation(self, backend, internal_elo):
        """Calculates priority scores for an Elo that has none stored yet (in the background)."""
        repo_name = getattr(backend, 'active_repo_name', None)
        if not repo_name:
            return
        try:
            from opening_fenix.core.db.models import LichessData
            has_data = backend.session.query(LichessData.id).filter_by(elo_range=internal_elo).first() is not None
        except Exception:
            has_data = False
        elo_display = get_elo_display(internal_elo)
        if not has_data:
            # Without Lichess data the calculation would only produce an even split and wipe useful scores
            QMessageBox.information(
                self,
                tr_ui("repo_settings.prio_calc_no_data_title", "Keine Lichess-Daten"),
                tr_ui(
                    "repo_settings.prio_calc_no_data_msg",
                    "Für '{elo}' sind noch keine Lichess-Daten vorhanden, daher können keine Prio-Scores berechnet werden.\n"
                    "Die bisherigen Prio-Scores bleiben erhalten. Starte einen Lichess-Import für diese Elo im Task-Center.",
                    elo=elo_display,
                ),
            )
            return

        from opening_fenix.core.threads import QThread, pyqtSignal as _pySig

        class _PrioCalcWorker(QThread):
            done = _pySig(bool, str)

            def __init__(self, repo, elo):
                super().__init__()
                self._repo = repo
                self._elo = elo

            def run(self):
                try:
                    from opening_fenix.core.services.priority_service import calculate_priority_scores
                    # update_move_column=None: Move.priority_score is only synced if this Elo is still the primary one
                    self.done.emit(*calculate_priority_scores(self._repo, self._elo))
                except Exception as e:
                    self.done.emit(False, str(e))

        worker = _PrioCalcWorker(repo_name, internal_elo)
        _prio_calc_workers_keepalive.append(worker)
        worker.finished.connect(
            lambda w=worker: _prio_calc_workers_keepalive.remove(w) if w in _prio_calc_workers_keepalive else None
        )
        self._creator_prio_calc_worker = worker

        if 'lbl_cr_db_cov' in self.__dict__ and not sip.isdeleted(self.lbl_cr_db_cov):
            self.lbl_cr_db_cov.setText(tr_ui("repo_settings.prio_calc_running", "⏳ Berechne Prio-Scores für {elo}...", elo=elo_display))

        def on_done(success, msg, w=worker):
            if sip.isdeleted(self):
                return
            if getattr(self, '_creator_prio_calc_worker', None) is w:
                self._creator_prio_calc_worker = None
            cur_backend = self.ensure_backend_for_active_repo()
            if cur_backend and getattr(cur_backend, 'active_repo_name', None) == repo_name:
                try:
                    # Scores were written via a separate connection; drop stale ORM state
                    cur_backend.session.expire_all()
                except Exception:
                    pass
                if hasattr(cur_backend, 'clear_cache'):
                    try:
                        cur_backend.clear_cache()
                    except Exception:
                        pass
                self.refresh_creator_info()
                current_elo = (cur_backend.get_meta("lichess_elo", "") or "").lower()
                if success and current_elo == internal_elo:
                    self._notify_main_window_repertoire_elo(cur_backend, internal_elo)
            if not success:
                QMessageBox.warning(self, tr_ui("repo_settings.prio_calc_failed_title", "Prio-Score-Berechnung fehlgeschlagen"), msg)

        worker.done.connect(on_done)
        worker.start()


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
                except Exception: pass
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
                    except Exception: pass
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

        dlg = _usd_mod().AddLevelDialog(levels, default_order=default_order, parent=self)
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

        dlg = _usd_mod().DeleteLevelDialog(levels, default_del_order=default_order, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            del_ord, target_ord, delete_moves = dlg.get_selection()
            if del_ord:
                backend.delete_repertoire_level(del_ord, target_level_order=target_ord, delete_moves=delete_moves)
                invalidate_repertoire_levels_cache(backend.active_repo_name, clear_comment_languages=True)
                self.selected_creator_level_order = None
                self.refresh_creator_info()

    def on_creator_level_cell_clicked(self, row, col):
        self.tbl_cr_levels.selectRow(row)
        item = self.tbl_cr_levels.item(row, 0)
        if item:
            try:
                self.selected_creator_level_order = int(item.text())
            except ValueError:
                self.selected_creator_level_order = None

    def on_creator_level_cell_double_clicked(self, row, col):
        # Double-clicking cells is intentionally a no-op; use inline action buttons in column 3.
        self.on_creator_level_cell_clicked(row, col)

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
        if QMessageBox.warning(
            self,
            tr_ui("repo_settings.dlg_delete_repo_title", "Löschen"),
            tr_ui("repo_settings.dlg_delete_repo_msg", "Möchtest du '{name}' wirklich unwiderruflich löschen?", name=name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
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
                    QMessageBox.critical(
                        self,
                        tr_ui("creator.dlg_delete_error_title", "Error deleting"),
                        tr_ui(
                            "creator.msg_repo_delete_failed",
                            "The repertoire could not be completely deleted.\nWindows denied access (a file may still be in use).\n\nError: {error}",
                            error=msg,
                        ),
                    )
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

            QMessageBox.information(
                self,
                tr_ui("common.success", "Erfolg"),
                tr_ui("repo_settings.dlg_repo_deleted_msg", "Repertoire '{name}' wurde gelöscht.", name=name),
            )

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

        self.btn_open_task_todo = QPushButton(tr_ui("repo_settings.btn_open_task_todo", "📝 Lichess To-Do"))
        self.btn_open_task_todo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_task_todo.clicked.connect(lambda: self.open_task_center(initial_tab=3))

        h_hub_btns.addWidget(self.btn_open_task_single, stretch=2)
        h_hub_btns.addWidget(self.btn_open_task_batch, stretch=2)
        h_hub_btns.addWidget(self.btn_open_task_queue, stretch=1)
        h_hub_btns.addWidget(self.btn_open_task_todo, stretch=1)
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

    def _on_task_manager_hub_signal(self, *_args):
        if not self.isVisible():
            return
        self._refresh_hub_live_status()

    def _connect_task_manager_status(self):
        if getattr(self, "_tm_hub_connected", False):
            self._refresh_hub_live_status()
            return
        from opening_fenix.core.services.task_manager_service import get_task_manager
        tm = get_task_manager()
        tm.task_started.connect(self._on_task_manager_hub_signal)
        tm.task_progress.connect(self._on_task_manager_hub_signal)
        tm.task_finished.connect(self._on_task_manager_hub_signal)
        tm.queue_updated.connect(self._on_task_manager_hub_signal)
        tm.todo_list_updated.connect(self._on_task_manager_hub_signal)
        self._tm_hub_connected = True
        self._refresh_hub_live_status()

    def _disconnect_task_manager_status(self):
        if not getattr(self, "_tm_hub_connected", False):
            return
        from opening_fenix.core.services.task_manager_service import get_task_manager
        tm = get_task_manager()
        for sig in (
            tm.task_started,
            tm.task_progress,
            tm.task_finished,
            tm.queue_updated,
            tm.todo_list_updated,
        ):
            try:
                sig.disconnect(self._on_task_manager_hub_signal)
            except Exception:
                pass
        self._tm_hub_connected = False

    def _refresh_hub_live_status(self):
        if 'lbl_hub_live_status' not in self.__dict__ or not self.lbl_hub_live_status:
            return
        from PyQt6 import sip
        if sip.isdeleted(self.lbl_hub_live_status):
            return
        from opening_fenix.core.services.task_manager_service import get_task_manager
        from opening_fenix.core.services.lichess_todo_service import get_todo_items, is_autostart_enabled
        tm = get_task_manager()
        todo_items = get_todo_items()
        todo_suffix = ""
        if todo_items:
            auto_txt = tr_ui("repo_settings.hub_todo_auto_on", "Auto-Start aktiv") if is_autostart_enabled() else tr_ui("repo_settings.hub_todo_auto_off", "Auto-Start aus")
            todo_suffix = "<br>" + tr_ui(
                "repo_settings.hub_todo_summary",
                "📝 <b>Lichess To-Do:</b> {count} offen ({auto})",
                count=len(todo_items), auto=auto_txt
            )
        job = tm.get_current_job()
        if job:
            q_len = len(tm.get_queue())
            q_info = f" (+{q_len})" if q_len > 0 else ""
            status_txt = tr_ui(
                "repo_settings.hub_status_running",
                "⚡ <b>Aktiv im Hintergrund:</b> {title}{queue} — {pct}% ({status})",
                title=job.title, queue=q_info, pct=job.progress, status=job.status_message or "..."
            )
            self.lbl_hub_live_status.setText(status_txt + todo_suffix)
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
            idle_txt = tr_ui("repo_settings.hub_status_idle", "🟢 <b>Status:</b> Bereit – aktuell laufen keine Hintergrund-Aufgaben.")
            self.lbl_hub_live_status.setText(idle_txt + todo_suffix)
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
            QMessageBox.critical(
                self,
                tr_ui("common.error", "Error"),
                tr_ui("creator.msg_reset_analysis_error", "Error resetting analyses: {error}", error=e),
            )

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
        from opening_fenix.core.services.lichess_service import is_valid_token_string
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
        from opening_fenix.core.services.lichess_service import is_valid_token_string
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
            tr_ui("settings.badge_cr_imex", "🛠️ Creator · Datenaustausch"),
            help_topic_id="imports_exports",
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

        if fmt == "zip":
            self.export_external_backup_zip()
            return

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
                    QMessageBox.information(
                        self,
                        tr_ui("common.success", "Erfolg"),
                        tr_ui("repo_settings.dlg_pgn_export_done", "PGN erfolgreich exportiert."),
                    )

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
                    tr_ui("creator.dlg_book_exported_title", "Textbook exported"),
                    tr_ui(
                        "creator.dlg_book_exported_text",
                        "The repertoire textbook was successfully saved as {fmt}:\n\n{path}\n\nWould you like to open the file now?",
                        fmt=book_fmt.upper(),
                        path=final_file,
                    ),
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
                QMessageBox.critical(
                    p_w,
                    tr_ui("repo_settings.dlg_book_export_error_title", "Exportfehler"),
                    tr_ui("repo_settings.dlg_book_export_error_msg", "Fehler beim Erstellen des Lehrbuchs:\n{error}", error=err_msg),
                )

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
            QMessageBox.information(
                self,
                tr_ui("common.success", "Erfolg"),
                tr_ui("repo_settings.dlg_course_copied_msg", "Kurs wurde als '{name}' kopiert.", name=new_name),
            )
        except Exception as e:
            QMessageBox.critical(self, tr_ui("common.error", "Fehler"), str(e))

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
        QMessageBox.information(
            self,
            tr_ui("repo_settings.dlg_done", "Fertig"),
            tr_ui("repo_settings.dlg_all_levels_exported_msg", "Alle Level wurden als separate PGNs exportiert."),
        )
        try: os.startfile(os.path.abspath(repo_dir))
        except Exception: pass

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
            tr_ui("settings.badge_cr_backups", "🛠️ Creator · Backups"),
            help_topic_id="cloud_sync",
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
            tr_ui("settings.badge_cr_tools", "🛠️ Creator · Werkzeuge"),
            help_topic_id="priorities",
        ))

        # 🧹 Comments Cleaning & Translation
        g_clean = QGroupBox(tr_widget("repo_settings.tools_comments_title", "🧹 Kommentare bereinigen & übersetzen"))
        v_clean = QVBoxLayout(g_clean)
        v_clean.setSpacing(0)
        btn_dedupe = QPushButton(tr_widget("repo_settings.btn_dedupe", "🔄 Doppelte Texte in Kommentaren entfernen"))
        btn_dedupe.clicked.connect(
            lambda: QMessageBox.information(
                self,
                tr_ui("repo_settings.dlg_cleanup_title", "Bereinigung"),
                tr_ui(
                    "repo_settings.dlg_dedupe_done_msg",
                    "{count} doppelte Kommentare bereinigt.",
                    count=self.ensure_backend_for_active_repo().deduplicate_comments_in_repo(),
                ),
            )
        )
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
            is_last=False
        ))
        btn_translate_var = QPushButton(tr_widget("repo_settings.btn_translate_variations", "🌐 Variantennamen übersetzen..."))
        btn_translate_var.clicked.connect(self.open_variation_translation_dialog)
        v_clean.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.lbl_translate_var_row", "Variantennamen schachbewusst übersetzen"),
            tr_ui("repo_settings.lbl_translate_var_sub", "Übersetzt alle Variantennamen (V1, V2, V3) mit Zugerkennung, ECO-Datenbank & Schachglossar und zeigt vorher eine bearbeitbare Vorschau."),
            btn_translate_var,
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
        btn_pr_prev.clicked.connect(self._preview_low_popularity_prune)
        btn_pr_app = AutoAdjustButton(tr_widget("repo_settings.btn_prune_apply", "🗑️ Züge löschen"))
        btn_pr_app.setProperty("class", "Danger")
        btn_pr_app.clicked.connect(self._apply_low_popularity_prune)
        h_prune.addWidget(btn_pr_prev); h_prune.addWidget(btn_pr_app)
        v_prune.addLayout(h_prune)
        layout.addWidget(g_prune)

        layout.addStretch()
        scroll.setWidget(content)

        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.addWidget(scroll)
        self._populate_creator_tool_level_combos()

    def _preview_low_popularity_prune(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend or not backend.active_repo_name:
            QMessageBox.warning(self, tr_ui("common.warning", "Hinweis"), tr_ui("repo_settings.msg_select_one", "Bitte mindestens ein Repertoire wählen."))
            return
        threshold_val = self.spin_prune_threshold.value()
        threshold_str = str(int(threshold_val)) if threshold_val == int(threshold_val) else f"{threshold_val:g}"
        target_lvl = self.combo_prune_target_level.currentData()
        count, _ = backend.get_low_popularity_prune_impact(threshold_val, target_lvl)
        if count == 0:
            msg = tr_ui(
                "repo_settings.dlg_prune_preview_zero",
                "Keine Züge mit Priorität < {threshold}% gefunden.",
                threshold=threshold_str,
            )
        else:
            msg = tr_ui(
                "repo_settings.dlg_prune_preview_msg",
                "{count} Züge (inkl. Teilbaum) mit Priorität < {threshold}% werden gelöscht.",
                count=count,
                threshold=threshold_str,
            )
        QMessageBox.information(self, tr_ui("repo_settings.dlg_preview_title", "Vorschau"), msg)

    def _apply_low_popularity_prune(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend or not backend.active_repo_name:
            QMessageBox.warning(self, tr_ui("common.warning", "Hinweis"), tr_ui("repo_settings.msg_select_one", "Bitte mindestens ein Repertoire wählen."))
            return
        threshold_val = self.spin_prune_threshold.value()
        threshold_str = str(int(threshold_val)) if threshold_val == int(threshold_val) else f"{threshold_val:g}"
        target_lvl = self.combo_prune_target_level.currentData()
        count, _ = backend.get_low_popularity_prune_impact(threshold_val, target_lvl)
        if count == 0:
            QMessageBox.information(
                self,
                tr_ui("repo_settings.dlg_preview_title", "Vorschau"),
                tr_ui(
                    "repo_settings.dlg_prune_preview_zero",
                    "Keine Züge mit Priorität < {threshold}% gefunden.",
                    threshold=threshold_str,
                ),
            )
            return
        reply = QMessageBox.warning(
            self,
            tr_ui("repo_settings.dlg_prune_confirm_title", "Züge unwiderruflich löschen?"),
            tr_ui(
                "repo_settings.dlg_prune_confirm_msg",
                "{count} Züge (inkl. Folgevarianten) unter {threshold}% Priorität werden unwiderruflich gelöscht.\n\nMöchtest du fortfahren?",
                count=count,
                threshold=threshold_str,
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        deleted = backend.apply_low_popularity_prune(threshold_val, target_lvl)
        self.refresh_creator_info()
        QMessageBox.information(
            self,
            tr_ui("repo_settings.dlg_done", "Fertig"),
            tr_ui("repo_settings.dlg_prune_done_msg", "{count} Züge gelöscht.", count=deleted),
        )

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
        threshold_str = str(int(threshold_val)) if threshold_val == int(threshold_val) else f"{threshold_val:g}"
        target_data = self.combo_prio_target.currentData()
        target_text = self.combo_prio_target.currentText()
        if target_data is None:
            return

        count = backend.get_priority_level_impact(threshold_val, target_data)
        if count == 0:
            QMessageBox.information(
                self,
                tr_ui("repo_settings.dlg_done", "Fertig"),
                tr_ui("repo_settings.dlg_prio_no_changes", "Keine Züge mussten angepasst werden."),
            )
            return

        reply = QMessageBox.question(
            self,
            tr_ui("repo_settings.dlg_prio_confirm_title", "Prio-Leveling anwenden?"),
            tr_ui(
                "repo_settings.dlg_prio_confirm_msg",
                "{count} Züge mit Priorität ≥ {threshold}% (inkl. Folgevarianten) werden auf '{target}' hochgestuft.\n\nMöchtest du fortfahren?",
                count=count,
                threshold=threshold_str,
                target=target_text,
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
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
        btn.clicked.connect(lambda: (copy_repertoire_comments(backend.active_repo_name, c_s.currentText().lower(), c_t.currentText().lower(), chk_o.isChecked(), chk_r.isChecked()), dlg.accept(), self.refresh_creator_info(), QMessageBox.information(self, tr_ui("common.success", "Erfolg"), tr_ui("repo_settings.dlg_comments_copied_msg", "Kommentare kopiert."))))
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

    def open_variation_translation_dialog(self):
        backend = self.ensure_backend_for_active_repo()
        if not backend or not backend.active_repo_name:
            return
        from opening_fenix.gui.dialogs.variation_translation_dialog import VariationTranslationDialog

        dlg = VariationTranslationDialog(
            backend.active_repo_name,
            parent=self,
            main_window=getattr(self, "main_window", None),
        )
        if dlg.exec():
            self.refresh_creator_info()
            cw = getattr(getattr(self, "main_window", None), "creator_window", None)
            if cw:
                cw.update_structure_tree()
                if hasattr(cw, "_update_variant_inputs_display"):
                    cw._update_variant_inputs_display()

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
        btn_run_diag.clicked.connect(lambda: (_usd_mod().DiagnosticDialog(self.ensure_backend_for_active_repo(), self).exec(), self.refresh_creator_info()))
        v_diag.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.lbl_diag_run_row", "Vollständige Datenbank-Diagnose"),
            tr_ui("repo_settings.lbl_diag_run_sub", "Prüft Zugbaum, Zyklen, verwaiste Knoten und repariert Inkonsistenzen interaktiv."),
            btn_run_diag,
            is_last=False
        ))

        btn_var_names = QPushButton(tr_widget("repo_settings.btn_recalc_var_names", "🏷️ Variantennamen neu berechnen"))
        btn_var_names.clicked.connect(lambda: (self.ensure_backend_for_active_repo().reset_and_repair_variation_names(), QMessageBox.information(self, tr_ui("repo_settings.dlg_done", "Fertig"), tr_ui("repo_settings.dlg_var_names_repaired_msg", "Variantennamen repariert."))))
        v_diag.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.lbl_diag_varnames_row", "ECO-Eröffnungsnamen aktualisieren"),
            tr_ui("repo_settings.lbl_diag_varnames_sub", "Ordnet allen Varianten im Repertoire die passenden ECO-Eröffnungsnamen neu zu."),
            btn_var_names,
            is_last=False
        ))

        btn_orphans = QPushButton(tr_widget("repo_settings.btn_clean_orphans", "🧹 Verwaiste Lichess-Daten bereinigen"))
        btn_orphans.clicked.connect(
            lambda: QMessageBox.information(
                self,
                tr_ui("repo_settings.dlg_done", "Fertig"),
                tr_ui(
                    "repo_settings.dlg_orphans_cleaned_msg",
                    "{count} verwaiste Züge bereinigt.",
                    count=self.ensure_backend_for_active_repo().cleanup_orphaned_lichess_data(),
                ),
            )
        )
        v_diag.addWidget(self._make_hairline_row(
            tr_ui("repo_settings.lbl_diag_orphans_row", "Verwaiste Lichess-Cache-Einträge bereinigen"),
            tr_ui("repo_settings.lbl_diag_orphans_sub", "Entfernt gespeicherte Lichess-Statistiken für Stellungen, die nicht mehr im Kurs enthalten sind."),
            btn_orphans,
            is_last=True
        ))

        layout.addWidget(g_diag)
        layout.addStretch()

