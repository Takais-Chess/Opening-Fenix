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


from opening_fenix.core.paths import get_repertoire_cover_path
from opening_fenix.gui.widgets.controls import (
    NoWheelComboBox, NoWheelSpinBox, CenteredSpinBoxCell,
    NoWheelDoubleSpinBox, NoWheelSlider, ToggleSwitch, DualModeCell,
)
from opening_fenix.gui.widgets.board_previews import (
    _get_preview_piece_renderer, ResizablePreviewBoardFrame,
    ResponsiveSplitCardBody, LiveBoardPreviewWidget,
    SolutionArrowPreviewWidget, CreatorDrawingsPreviewWidget,
)
from opening_fenix.gui.dialogs.settings.subdialogs import (
    _detached_threads_keepalive, _fmt_int, _fmt_float,
    _MAX_PIXMAP_CACHE, invalidate_scaled_pixmap_cache, predecode_scaled_qimage,
    _PREWARM_ASSETS_LOCK, get_priority_prewarm_repertoires,
    prewarm_priority_repertoire_assets, get_cached_scaled_pixmap,
    TrainerRepoStatsWorker, _get_title_font_metrics, RepertoireConfigCard,
    DiagnosticDialog, AddLevelDialog, DeleteLevelDialog,
    _SidebarItemCompat, _SidebarCompat, TRAINER_SETTINGS_KEYS,
    SettingsStackedWidget, _PAGE_ATTR_MAP, run_external_backup_import_flow,
)


class MaintenancePageMixin:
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

