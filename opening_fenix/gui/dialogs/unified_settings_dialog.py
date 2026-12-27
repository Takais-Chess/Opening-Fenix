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
from opening_fenix.gui.styles import COLORS, get_bw_glass_style, set_consistent_icon, bring_window_to_front, install_global_no_wheel_filter
from opening_fenix.gui.scaling import scale


from opening_fenix.core.paths import get_repertoire_cover_path
from opening_fenix.gui.widgets.controls import (  # noqa: F401
    NoWheelComboBox, NoWheelSpinBox, CenteredSpinBoxCell,
    NoWheelDoubleSpinBox, NoWheelSlider, ToggleSwitch, DualModeCell,
)
from opening_fenix.gui.widgets.board_previews import (  # noqa: F401
    _get_preview_piece_renderer, ResizablePreviewBoardFrame,
    ResponsiveSplitCardBody, LiveBoardPreviewWidget,
    SolutionArrowPreviewWidget, CreatorDrawingsPreviewWidget,
)
from opening_fenix.gui.dialogs.settings.subdialogs import (  # noqa: F401
    _detached_threads_keepalive, _fmt_int, _fmt_float,
    _MAX_PIXMAP_CACHE, invalidate_scaled_pixmap_cache, predecode_scaled_qimage,
    _PREWARM_ASSETS_LOCK, get_priority_prewarm_repertoires,
    prewarm_priority_repertoire_assets, get_cached_scaled_pixmap,
    TrainerRepoStatsWorker, _get_title_font_metrics, RepertoireConfigCard,
    DiagnosticDialog, AddLevelDialog, DeleteLevelDialog,
    _SidebarItemCompat, _SidebarCompat, TRAINER_SETTINGS_KEYS,
    SettingsStackedWidget, _PAGE_ATTR_MAP, run_external_backup_import_flow,
)
from opening_fenix.gui.dialogs.settings.page_appearance import AppearancePageMixin
from opening_fenix.gui.dialogs.settings.page_keybindings import KeybindingsPageMixin
from opening_fenix.gui.dialogs.settings.page_general import GeneralPagesMixin
from opening_fenix.gui.dialogs.settings.page_trainer import TrainerPagesMixin
from opening_fenix.gui.dialogs.settings.page_online_games import OnlineGamesPageMixin
from opening_fenix.gui.dialogs.settings.page_creator import CreatorPagesMixin
from opening_fenix.gui.dialogs.settings.page_maintenance import MaintenancePageMixin


class UnifiedSettingsDialog(
    AppearancePageMixin,
    KeybindingsPageMixin,
    GeneralPagesMixin,
    TrainerPagesMixin,
    OnlineGamesPageMixin,
    CreatorPagesMixin,
    MaintenancePageMixin,
    QDialog,
):
    """
    Central, consolidated settings dialog with a hierarchical, collapsible sidebar navigation.
    Replaces both SettingsDialog (Trainer) and RepoSettingsDialog (Creator).
    """
    def __init__(self, parent=None, backend=None, initial_section: str = "trainer", initial_page: Optional[str] = None):
        super().__init__(parent)
        install_global_no_wheel_filter()
        # Do not set WA_DeleteOnClose so dialog instance can be reused instantly
        set_consistent_icon(self)
        
        self.main_window = parent
        self._parent_backend = backend
        self.backend = backend
        self._owned_backend = None
        self.initial_section = initial_section
        self._initial_page = initial_page
        self._built_pages = set()
        self._page_builders = {}
        self._page_scroll_wrappers = {}
        self._in_refresh_creator_info = False
        
        # Determine active profile name
        self.profile_name = "Default"
        if self.main_window:
            if getattr(self.main_window, 'profile_name', None):
                self.profile_name = self.main_window.profile_name
            elif getattr(self.main_window, 'training_manager', None) and getattr(self.main_window.training_manager, 'profile_name', None):
                self.profile_name = self.main_window.training_manager.profile_name
        
        if not self.profile_name or self.profile_name == "Default":
            self.profile_name = get_last_active_profile_name()

        # Load standalone profile settings dictionary if no active training manager is attached
        self.profile_settings = self._load_profile_settings(self.profile_name)

        display_profile = tr_ui("login.free_training", "Freies Training") if is_free_training_profile(self.profile_name) else self.profile_name
        if self.initial_section == "creator":
            repo_name = getattr(self.backend, 'active_repo_name', None) if self.backend else None
            self.setWindowTitle(tr_ui("settings.unified_window_title_creator", "Creator-Einstellungen – Opening Fenix ({repo})", repo=repo_name or "Repertoire"))
        else:
            self.setWindowTitle(tr_ui("settings.unified_window_title_trainer", "Trainer-Einstellungen – Opening Fenix ({profile})", profile=display_profile))
        self.setMinimumSize(scale(960), scale(560))
        from opening_fenix.gui.scaling import get_available_geometry
        avail_w, avail_h = get_available_geometry()
        target_w = min(scale(1380), int(avail_w * 0.92))
        target_h = min(scale(750), int(avail_h * 0.90))
        self.resize(target_w, target_h)
        self.setWindowFlags(
            Qt.WindowType.Window |
            Qt.WindowType.WindowMinMaxButtonsHint |
            Qt.WindowType.WindowCloseButtonHint
        )
        self.setModal(False)
        
        if QApplication.instance():
            QApplication.instance().aboutToQuit.connect(self.reject)
            
        self.maintenance_loaded = False
        self._trainer_cards_dirty = False
        self._backups_dirty = True
        self._desc_save_timer = QTimer(self)
        self._desc_save_timer.setSingleShot(True)
        self._desc_save_timer.setInterval(300)
        self._desc_save_timer.timeout.connect(self.save_creator_description)
        self.stats_loader = None
        self.loading_dots = 0
        self.loading_timer = None
        self.selected_trainer_repo = None
        self.selected_creator_level_order = None
        self._loaded_creator_repo = None
        self._creator_info_dirty = True

        # Compatibility method aliases for legacy code and test suites
        self.on_repo_selected = self.on_trainer_repo_selected
        self.reset_repo_progress = self.reset_trainer_repo_progress
        self.refresh_repertoire_cards = self.refresh_trainer_repertoire_cards
        self.update_card_selection_highlights = self.update_trainer_card_selection_highlights
        self.rearrange_cards_grid = self.rearrange_trainer_cards_grid
        self.refresh_info = self.refresh_creator_info

        # Set consolidated stylesheet upfront on empty dialog to avoid multi-pass cascading across 2000+ child widgets
        self.setStyleSheet(self._get_unified_dialog_stylesheet())
        self.init_ui()
        self.navigate_initial_section(self.initial_section, initial_page=self._initial_page)
        self.sidebar = _SidebarCompat(self, is_creator=(self.initial_section == "creator"))

    def __getattr__(self, name: str):
        page_attr = _PAGE_ATTR_MAP.get(name)
        if page_attr is not None and "_page_builders" in self.__dict__:
            page_widget = self.__dict__.get(page_attr)
            if page_widget is not None and page_widget not in self._built_pages:
                self._ensure_page_built(page_widget)
                if name in self.__dict__:
                    return self.__dict__[name]
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'")

    def _is_page_built(self, page_widget: Optional[QWidget]) -> bool:
        return page_widget is not None and page_widget in getattr(self, "_built_pages", set())

    def apply_theme_stylesheet(self):
        self.setStyleSheet(self._get_unified_dialog_stylesheet())

    def _get_unified_dialog_stylesheet(self) -> str:
        return get_bw_glass_style() + f"""
            QFrame#SidebarPanel {{
                background-color: #f1f5f9;
                border-right: 1px solid #e2e8f0;
            }}
            QLineEdit#SidebarSearch {{
                background-color: #ffffff;
                border: 1px solid #cbd5e1;
                border-radius: {scale(8)}px;
                padding: {scale(4)}px {scale(10)}px;
                font-size: {scale(12)}px;
                color: #0f172a;
            }}
            QLineEdit#SidebarSearch:focus {{
                border: 1.5px solid #0f172a;
            }}
            QTreeWidget#SidebarTree {{
                background-color: transparent;
                border: none;
                padding: {scale(2)}px 0px;
                outline: none;
                selection-background-color: transparent;
            }}
            QTreeWidget#SidebarTree::item {{
                height: {scale(34)}px;
                border-radius: {scale(7)}px;
                padding-left: {scale(8)}px;
                padding-right: {scale(8)}px;
                margin-bottom: {scale(2)}px;
                color: #334155;
                font-weight: 500;
                font-size: {scale(13)}px;
            }}
            QTreeWidget#SidebarTree::item:hover {{
                background-color: rgba(15, 23, 42, 0.05);
                color: #0f172a;
            }}
            QTreeWidget#SidebarTree::item:selected {{
                background-color: #ffffff;
                color: #0f172a;
                font-weight: 700;
                border: 1px solid #cbd5e1;
            }}
            QTreeWidget#SidebarTree::branch:selected,
            QTreeWidget#SidebarTree::branch:selected:!active,
            QTreeWidget#SidebarTree::branch:hover {{
                background-color: #f1f5f9;
                border: none;
            }}
            QWidget#ContentContainer {{
                background-color: #f8fafc;
            }}
            QFrame#CreatorHeaderBar {{
                background-color: #f1f5f9;
                border-bottom: 1px solid #e2e8f0;
            }}
            QScrollArea {{
                background: transparent;
                border: none;
            }}
            QScrollArea#TrainerCardsScroll, QScrollArea#TrainerCardsScroll QWidget#qt_scrollarea_viewport {{
                border: none;
                background-color: #ffffff;
            }}
            QTableWidget#BackupsTable::item {{
                padding: {scale(6)}px {scale(8)}px;
            }}
            QTableWidget#BackupsTable QScrollBar:vertical {{
                width: {scale(12)}px;
                background: #f8fafc;
                border-left: 1px solid #e2e8f0;
                margin: 0px;
                padding: {scale(2)}px;
            }}
            QTableWidget#BackupsTable QScrollBar::handle:vertical {{
                background: #94a3b8;
                border-radius: {scale(4)}px;
                min-height: {scale(30)}px;
            }}
            QTableWidget#BackupsTable QScrollBar::handle:vertical:hover {{
                background: #64748b;
            }}
            QLabel#PageHeaderTitle {{
                font-size: {scale(20)}px;
                font-weight: 800;
                color: #0f172a;
                background: transparent;
                border: none;
            }}
            QLabel#PageHeaderSub {{
                font-size: {scale(13)}px;
                color: #64748b;
                background: transparent;
                border: none;
            }}
            QLabel#PageHeaderBadge {{
                background-color: #f1f5f9;
                color: #475569;
                border: 1px solid #e2e8f0;
                border-radius: {scale(12)}px;
                padding: {scale(3)}px {scale(10)}px;
                font-size: {scale(11)}px;
                font-weight: 600;
            }}
            QLabel#HairlineTitle {{
                font-size: {scale(13)}px;
                font-weight: 600;
                color: #0f172a;
                border: none;
                background: transparent;
            }}
            QLabel#HairlineSub {{
                font-size: {scale(12)}px;
                color: #64748b;
                border: none;
                background: transparent;
            }}
            #TrainerCardsContainer {{
                background-color: #ffffff;
            }}
            RepertoireConfigCard[active="true"] {{
                background-color: #ffffff;
                border: 1px solid #e2e8f0;
                border-radius: {scale(10)}px;
            }}
            RepertoireConfigCard[active="true"][selected="true"] {{
                background-color: #fffaf5;
                border: 2px solid #d35400;
            }}
            RepertoireConfigCard[active="false"] {{
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: {scale(10)}px;
            }}
            RepertoireConfigCard[active="false"][selected="true"] {{
                border: 2px dashed #d35400;
            }}
            RepertoireConfigCard QWidget {{
                background: transparent;
            }}
            RepertoireConfigCard QLabel#RepoCover {{
                border: 1px solid #e2e8f0;
                border-radius: {scale(8)}px;
                background: transparent;
            }}
            RepertoireConfigCard QLabel#RepoCover[active="true"] {{
                background: white;
            }}
            RepertoireConfigCard QLabel#RepoName {{
                color: #0f172a;
                font-weight: 700;
                font-size: {scale(15)}px;
                background: transparent;
            }}
            RepertoireConfigCard QLabel#RepoName[active="false"] {{
                color: #64748b;
            }}
            RepertoireConfigCard QLabel#RepoElo {{
                color: #64748b;
                font-weight: 600;
                background: transparent;
            }}
            RepertoireConfigCard QComboBox {{
                background-color: #f8fafc;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: {scale(6)}px;
                padding-left: {scale(7)}px;
                padding-right: {scale(20)}px;
                font-size: {scale(11)}px;
                font-weight: 600;
            }}
        """

    def on_reopen(self):
        """Called when dialog is re-opened from an existing retained instance.
        Reloads all repertoire data, cards, and settings freshly from scratch."""
        # 1. Update active profile name and reload profile settings from disk
        if self.main_window:
            if getattr(self.main_window, 'profile_name', None):
                self.profile_name = self.main_window.profile_name
            elif getattr(self.main_window, 'training_manager', None) and getattr(self.main_window.training_manager, 'profile_name', None):
                self.profile_name = self.main_window.training_manager.profile_name
        self.profile_settings = self._load_profile_settings(self.profile_name)

        display_profile = tr_ui("login.free_training", "Freies Training") if is_free_training_profile(self.profile_name) else self.profile_name

        # Determine currently open/active repertoire
        if self.backend is not None and self.backend is not self._owned_backend:
            self._parent_backend = self.backend
        elif getattr(self, '_parent_backend', None) is not None:
            self.backend = self._parent_backend
        curr_open = None
        if self.backend and getattr(self.backend, 'active_repo_name', None):
            curr_open = self.backend.active_repo_name
        elif self.main_window and hasattr(self.main_window, 'active_repo_name') and getattr(self.main_window, 'active_repo_name', None):
            curr_open = self.main_window.active_repo_name
        elif self.main_window and hasattr(self.main_window, 'backend') and getattr(self.main_window.backend, 'active_repo_name', None):
            curr_open = self.main_window.backend.active_repo_name
        elif self.main_window and hasattr(self.main_window, 'repertoire_manager'):
            curr_open = getattr(self.main_window.repertoire_manager, 'active_repertoire_name', None)

        # In Creator mode or when an active course is open, ALWAYS auto-select the currently open course.
        # Only fall back to previous dropdown selection if no active repo is open.
        if curr_open:
            self.populate_active_repo_dropdown(target_repo=curr_open)
        else:
            previous_selection = self.combo_active_repo.currentData() if hasattr(self, 'combo_active_repo') else None
            self.populate_active_repo_dropdown()
            if previous_selection:
                idx = self.combo_active_repo.findData(previous_selection)
                if idx >= 0:
                    self.combo_active_repo.blockSignals(True)
                    self.combo_active_repo.setCurrentIndex(idx)
                    self.combo_active_repo.blockSignals(False)

        if self.initial_section == "creator":
            repo_name = self.combo_active_repo.currentData() or (getattr(self.backend, 'active_repo_name', None) if self.backend else None)
            self.setWindowTitle(tr_ui("settings.unified_window_title_creator", "Creator-Einstellungen – Opening Fenix ({repo})", repo=repo_name or "Repertoire"))
            self._creator_info_dirty = True
            self._trainer_cards_dirty = True
            self._backups_dirty = True
            self.ensure_backend_for_active_repo()
            if self._is_page_built(getattr(self, 'page_cr_identity', None)):
                self.refresh_creator_info()
            if self._is_page_built(getattr(self, 'page_cr_backups', None)) and self.pages.currentWidget() == self.page_cr_backups:
                self.refresh_backups_list()
        else:
            self._creator_info_dirty = True
            self.setWindowTitle(tr_ui("settings.unified_window_title_trainer", "Trainer-Einstellungen – Opening Fenix ({profile})", profile=display_profile))
            # Reload / sync trainer repertoire cards and active selection
            if self._is_page_built(getattr(self, 'page_trainer_repos', None)):
                self.refresh_trainer_repertoire_cards()

                active_repo = None
                if self.main_window and hasattr(self.main_window, 'repertoire_manager'):
                    active_repo = getattr(self.main_window.repertoire_manager, 'active_repertoire_name', None)
                target_repo = active_repo or getattr(self, 'selected_trainer_repo', None)
                if target_repo:
                    self.on_trainer_repo_selected(target_repo)
                    self.update_trainer_card_selection_highlights()
            else:
                self._trainer_cards_dirty = True

        # Reset maintenance loaded flag so maintenance center queries latest data when viewed
        self.maintenance_loaded = False

        # Re-synchronize live tab configuration and appearance controls without firing change signals
        self.sync_creator_tab_checkboxes()
        self.sync_appearance_controls()
        cur_page = self.pages.currentWidget() if hasattr(self, 'pages') and self.pages else None
        for attr, flag, fn in (
            ('page_keybindings', '_keybindings_dirty', self._reload_keybindings_page),
            ('page_trainer_online_games', '_online_games_dirty', self.refresh_online_games_page),
        ):
            pg = getattr(self, attr, None)
            if self._is_page_built(pg):
                setattr(self, flag, cur_page != pg)
                if cur_page == pg: fn()

    def sync_creator_tab_checkboxes(self):
        """Synchronizes tab checkboxes with the live creator_active_tabs config without triggering save signals."""
        if not self._is_page_built(getattr(self, 'page_cr_workspace', None)) or 'chk_details' not in self.__dict__:
            return
        active_tabs = self.get_config().get("creator_active_tabs", ["DETAILS", "ANALYSIS"])
        for chk, key in [(self.chk_details, "DETAILS"), (self.chk_analysis, "ANALYSIS"), 
                         (self.chk_transpositions, "TRANSPOSITIONS"),
                         (self.chk_holes, "HOLES"), (self.chk_kontrolle, "KONTROLLE")]:
            chk.blockSignals(True)
            chk.setChecked(key in active_tabs)
            chk.blockSignals(False)

    def sync_appearance_controls(self):
        """Synchronizes theme, highlight color, volume, spellcheck, etc. with live settings."""
        if self._is_page_built(getattr(self, 'page_cr_workspace', None)) and 'chk_spellcheck' in self.__dict__:
            from opening_fenix.core.spellcheck_service import get_spellcheck_service
            self.chk_spellcheck.blockSignals(True)
            self.chk_spellcheck.setChecked(get_spellcheck_service().is_enabled())
            self.chk_spellcheck.blockSignals(False)

        if self._is_page_built(getattr(self, 'page_general', None)):
            if 'spin_anim' in self.__dict__:
                self.spin_anim.blockSignals(True)
                self.spin_anim.setValue(int(self.get_setting("anim_speed", 300)))
                self.spin_anim.blockSignals(False)
            if 'volume_slider' in self.__dict__:
                vol = int(self.get_setting("master_volume", 100))
                self.volume_slider.blockSignals(True)
                self.volume_slider.setValue(vol)
                self.volume_slider.blockSignals(False)
                if 'lbl_volume' in self.__dict__:
                    self.lbl_volume.setText(f"{vol}%")

        if not self._is_page_built(getattr(self, 'page_appearance', None)):
            return

        if 'combo_theme' in self.__dict__:
            current_theme = self.get_setting("theme", "Braun (Klassisch)")
            if isinstance(current_theme, str):
                current_theme = normalize_text_encoding(current_theme)
            idx = self.combo_theme.findData(current_theme)
            if idx < 0: idx = self.combo_theme.findText(current_theme)
            if idx < 0 and current_theme in THEME_FALLBACKS:
                idx = self.combo_theme.findData(THEME_FALLBACKS[current_theme])
            if idx >= 0:
                self.combo_theme.blockSignals(True)
                self.combo_theme.setCurrentIndex(idx)
                self.combo_theme.blockSignals(False)

        if 'chk_legal_moves' in self.__dict__:
            show_legal = self.get_setting("show_legal_moves", True)
            if show_legal is None:
                show_legal = True
            self.chk_legal_moves.blockSignals(True)
            self.chk_legal_moves.setChecked(bool(show_legal))
            self.chk_legal_moves.blockSignals(False)

        if 'slider_sol_arrow_opacity' in self.__dict__:
            sol_color = self.get_setting("solution_arrow_color", "#81CDFF") or "#81CDFF"
            sol_opacity = self.get_setting("solution_arrow_opacity", 90)
            sol_opacity = 90 if sol_opacity is None else max(0, min(100, int(sol_opacity)))
            sol_outline = self.get_setting("solution_arrow_outline", True)
            sol_outline = True if sol_outline is None else bool(sol_outline)
            sol_outline_w = self.get_setting("solution_arrow_outline_width", 100)
            sol_outline_w = 100 if sol_outline_w is None else max(20, min(250, int(sol_outline_w)))
            sol_thk = normalize_drawing_thickness_slider(self.get_setting("solution_arrow_thickness", 50))
            sol_st = self.get_setting("solution_arrow_style", "lichess") or "lichess"
            self._solution_arrow_color = str(sol_color)
            self._update_solution_arrow_color_button()
            if 'combo_sol_arrow_style' in self.__dict__:
                idx_ss = self.combo_sol_arrow_style.findData(sol_st)
                if idx_ss >= 0:
                    self.combo_sol_arrow_style.blockSignals(True)
                    self.combo_sol_arrow_style.setCurrentIndex(idx_ss)
                    self.combo_sol_arrow_style.blockSignals(False)
            self.slider_sol_arrow_opacity.blockSignals(True)
            self.slider_sol_arrow_opacity.setValue(sol_opacity)
            self.slider_sol_arrow_opacity.blockSignals(False)
            if 'lbl_sol_arrow_opacity' in self.__dict__:
                self.lbl_sol_arrow_opacity.setText(f"{sol_opacity}%")
            if 'slider_sol_arrow_thickness' in self.__dict__:
                self.slider_sol_arrow_thickness.blockSignals(True)
                self.slider_sol_arrow_thickness.setValue(sol_thk)
                self.slider_sol_arrow_thickness.blockSignals(False)
                self.lbl_sol_arrow_thickness.setText(f"{round(drawing_thickness_to_scale(sol_thk) * 100)}%")
            if 'chk_sol_arrow_outline' in self.__dict__:
                self.chk_sol_arrow_outline.blockSignals(True)
                self.chk_sol_arrow_outline.setChecked(sol_outline)
                self.chk_sol_arrow_outline.blockSignals(False)
            if 'slider_sol_arrow_outline_width' in self.__dict__:
                self.slider_sol_arrow_outline_width.blockSignals(True)
                self.slider_sol_arrow_outline_width.setValue(sol_outline_w)
                self.slider_sol_arrow_outline_width.setEnabled(sol_outline)
                self.slider_sol_arrow_outline_width.blockSignals(False)
            if 'lbl_sol_arrow_outline_width' in self.__dict__:
                self.lbl_sol_arrow_outline_width.setText(f"{sol_outline_w}%")
                self.lbl_sol_arrow_outline_width.setEnabled(sol_outline)
            if 'solution_arrow_preview_widget' in self.__dict__ and self.solution_arrow_preview_widget:
                theme_name = self.combo_theme.currentData() if 'combo_theme' in self.__dict__ else self.get_setting("theme", "Braun (Klassisch)")
                d_pal_now = self.get_setting("drawing_palette", "modern") or "modern"
                d_aop_now = self.get_setting("drawing_arrow_opacity", 100)
                d_aop_now = 100 if d_aop_now is None else max(20, min(100, int(d_aop_now)))
                d_thk_now = normalize_drawing_thickness_slider(self.get_setting("drawing_arrow_thickness", 7))
                d_st_now = self.get_setting("drawing_arrow_style", "lichess") or "lichess"
                d_cust_now = getattr(self, '_drawing_custom_colors', None)
                self.solution_arrow_preview_widget.set_preview_state(
                    theme_key=theme_name,
                    arrow_color=self._solution_arrow_color,
                    arrow_opacity=sol_opacity,
                    arrow_outline=sol_outline,
                    arrow_outline_width=sol_outline_w,
                    arrow_thickness=sol_thk,
                    arrow_style=sol_st,
                    creator_palette=d_pal_now,
                    creator_custom_colors=d_cust_now,
                    creator_arrow_opacity=d_aop_now,
                    creator_arrow_thickness=d_thk_now,
                    creator_arrow_style=d_st_now,
                )

        if 'slider_cma_opacity' in self.__dict__:
            cma_color = self.get_setting("creator_move_arrow_color", "#143C96") or "#143C96"
            cma_opacity = self.get_setting("creator_move_arrow_opacity", 87)
            cma_opacity = 87 if cma_opacity is None else max(10, min(100, int(cma_opacity)))
            cma_thk = normalize_drawing_thickness_slider(self.get_setting("creator_move_arrow_thickness", 50))
            cma_st = self.get_setting("creator_move_arrow_style", "lichess") or "lichess"
            cma_outline = self.get_setting("creator_move_arrow_outline", True)
            cma_outline = True if cma_outline is None else bool(cma_outline)
            cma_outline_w = self.get_setting("creator_move_arrow_outline_width", 40)
            cma_outline_w = 40 if cma_outline_w is None else max(20, min(250, int(cma_outline_w)))
            cma_pm = self.get_setting("creator_move_arrow_prio_mode", "opacity") or "opacity"
            cma_pos = self.get_setting("creator_move_arrow_prio_opacity_strength", 80)
            cma_pos = 80 if cma_pos is None else max(10, min(100, int(cma_pos)))
            cma_pts = self.get_setting("creator_move_arrow_prio_thickness_strength", 55)
            cma_pts = 55 if cma_pts is None else max(10, min(100, int(cma_pts)))
            self._creator_move_arrow_color = str(cma_color)
            self._update_creator_move_arrow_color_button()
            if 'combo_cma_prio_mode' in self.__dict__:
                idx_pm = self.combo_cma_prio_mode.findData(cma_pm)
                if idx_pm >= 0:
                    self.combo_cma_prio_mode.blockSignals(True)
                    self.combo_cma_prio_mode.setCurrentIndex(idx_pm)
                    self.combo_cma_prio_mode.blockSignals(False)
            if 'slider_cma_prio_op_strength' in self.__dict__:
                self.slider_cma_prio_op_strength.blockSignals(True)
                self.slider_cma_prio_op_strength.setValue(cma_pos)
                self.slider_cma_prio_op_strength.blockSignals(False)
            if 'lbl_cma_prio_op_strength' in self.__dict__:
                self.lbl_cma_prio_op_strength.setText(f"{cma_pos}%")
            if 'row_cma_prio_op_strength' in self.__dict__:
                self.row_cma_prio_op_strength.setVisible(cma_pm in ("opacity", "both"))
            if 'slider_cma_prio_thk_strength' in self.__dict__:
                self.slider_cma_prio_thk_strength.blockSignals(True)
                self.slider_cma_prio_thk_strength.setValue(cma_pts)
                self.slider_cma_prio_thk_strength.blockSignals(False)
            if 'lbl_cma_prio_thk_strength' in self.__dict__:
                self.lbl_cma_prio_thk_strength.setText(f"{cma_pts}%")
            if 'row_cma_prio_thk_strength' in self.__dict__:
                self.row_cma_prio_thk_strength.setVisible(cma_pm in ("thickness", "both"))
            if 'combo_cma_style' in self.__dict__:
                idx_cs = self.combo_cma_style.findData(cma_st)
                if idx_cs >= 0:
                    self.combo_cma_style.blockSignals(True)
                    self.combo_cma_style.setCurrentIndex(idx_cs)
                    self.combo_cma_style.blockSignals(False)
            self.slider_cma_opacity.blockSignals(True)
            self.slider_cma_opacity.setValue(cma_opacity)
            self.slider_cma_opacity.blockSignals(False)
            if 'lbl_cma_opacity' in self.__dict__:
                self.lbl_cma_opacity.setText(f"{cma_opacity}%")
            if 'slider_cma_thickness' in self.__dict__:
                self.slider_cma_thickness.blockSignals(True)
                self.slider_cma_thickness.setValue(cma_thk)
                self.slider_cma_thickness.blockSignals(False)
            if 'lbl_cma_thickness' in self.__dict__:
                self.lbl_cma_thickness.setText(f"{round(drawing_thickness_to_scale(cma_thk) * 100)}%")
            if 'chk_cma_outline' in self.__dict__:
                self.chk_cma_outline.blockSignals(True)
                self.chk_cma_outline.setChecked(cma_outline)
                self.chk_cma_outline.blockSignals(False)
            if 'slider_cma_outline_width' in self.__dict__:
                self.slider_cma_outline_width.blockSignals(True)
                self.slider_cma_outline_width.setValue(cma_outline_w)
                self.slider_cma_outline_width.setEnabled(cma_outline)
                self.slider_cma_outline_width.blockSignals(False)
            if 'lbl_cma_outline_width' in self.__dict__:
                self.lbl_cma_outline_width.setText(f"{cma_outline_w}%")
                self.lbl_cma_outline_width.setEnabled(cma_outline)
            if 'creator_move_arrow_preview_widget' in self.__dict__ and self.creator_move_arrow_preview_widget:
                theme_name = self.combo_theme.currentData() if 'combo_theme' in self.__dict__ else self.get_setting("theme", "Braun (Klassisch)")
                self.creator_move_arrow_preview_widget.set_preview_state(
                    theme_key=theme_name,
                    arrow_color=self._creator_move_arrow_color,
                    arrow_opacity=cma_opacity,
                    arrow_thickness=cma_thk,
                    arrow_style=cma_st,
                    arrow_outline=cma_outline,
                    arrow_outline_width=cma_outline_w,
                    prio_mode=cma_pm,
                    prio_opacity_strength=cma_pos,
                    prio_thickness_strength=cma_pts,
                )

        if 'combo_drawing_palette' in self.__dict__:
            d_pal = self.get_setting("drawing_palette", "modern") or "modern"
            d_custom = self.get_setting("drawing_custom_colors", None)
            self._drawing_custom_colors = dict(DRAWING_PALETTES["modern"])
            if isinstance(d_custom, dict):
                for ck, cv in d_custom.items():
                    if ck in self._drawing_custom_colors and QColor(str(cv)).isValid():
                        self._drawing_custom_colors[ck] = QColor(str(cv)).name().upper()
            d_hl = self.get_setting("drawing_highlight_style", "frame") or "frame"
            d_ff = self.get_setting("drawing_frame_fill_enabled", False)
            d_ff = False if d_ff is None else bool(d_ff)
            d_ffo = self.get_setting("drawing_frame_fill_opacity", 15)
            d_ffo = 15 if d_ffo is None else max(0, min(100, int(d_ffo)))
            d_thk = normalize_drawing_thickness_slider(self.get_setting("drawing_arrow_thickness", 7))
            d_st = self.get_setting("drawing_arrow_style", "lichess") or "lichess"
            d_aop = self.get_setting("drawing_arrow_opacity", 100)
            d_aop = 100 if d_aop is None else max(20, min(100, int(d_aop)))
            d_hop = self.get_setting("drawing_highlight_opacity", 100)
            d_hop = 100 if d_hop is None else max(20, min(100, int(d_hop)))
            d_learn = self.get_setting("show_drawings_learn_new", True)
            d_learn = True if d_learn is None else bool(d_learn)
            d_end = self.get_setting("show_drawings_review_end", True)
            d_end = True if d_end is None else bool(d_end)

            for combo, val in [
                (self.combo_drawing_palette, d_pal),
                (self.combo_drawing_hl_style, d_hl),
                (self.combo_drawing_arrow_style, d_st),
            ]:
                idx = combo.findData(val)
                if idx >= 0:
                    combo.blockSignals(True)
                    combo.setCurrentIndex(idx)
                    combo.blockSignals(False)
            if 'w_custom_drawing_colors' in self.__dict__:
                self.w_custom_drawing_colors.setVisible(d_pal == "custom")
                self._refresh_custom_drawing_color_buttons()
            if 'row_drawing_frame_fill' in self.__dict__:
                self.row_drawing_frame_fill.setVisible(d_hl == "frame")
                self.chk_drawing_frame_fill.blockSignals(True)
                self.chk_drawing_frame_fill.setChecked(d_ff)
                self.chk_drawing_frame_fill.blockSignals(False)
                self.slider_drawing_frame_fill_op.blockSignals(True)
                self.slider_drawing_frame_fill_op.setValue(d_ffo)
                self.slider_drawing_frame_fill_op.setEnabled(d_ff)
                self.slider_drawing_frame_fill_op.blockSignals(False)
                self.lbl_drawing_frame_fill_op.setText(f"{d_ffo}%")
                self.lbl_drawing_frame_fill_op.setEnabled(d_ff)
            if 'slider_drawing_thickness' in self.__dict__:
                self.slider_drawing_thickness.blockSignals(True)
                self.slider_drawing_thickness.setValue(d_thk)
                self.slider_drawing_thickness.blockSignals(False)
                self.lbl_drawing_thickness.setText(f"{round(drawing_thickness_to_scale(d_thk) * 100)}%")
            self.slider_drawing_arrow_op.blockSignals(True)
            self.slider_drawing_arrow_op.setValue(d_aop)
            self.slider_drawing_arrow_op.blockSignals(False)
            self.lbl_drawing_arrow_op.setText(f"{d_aop}%")
            self.slider_drawing_hl_op.blockSignals(True)
            self.slider_drawing_hl_op.setValue(d_hop)
            self.slider_drawing_hl_op.blockSignals(False)
            self.lbl_drawing_hl_op.setText(f"{d_hop}%")
            self.chk_drawings_learn_new.blockSignals(True)
            self.chk_drawings_learn_new.setChecked(d_learn)
            self.chk_drawings_learn_new.blockSignals(False)
            self.chk_drawings_review_end.blockSignals(True)
            self.chk_drawings_review_end.setChecked(d_end)
            self.chk_drawings_review_end.blockSignals(False)
            self._refresh_drawing_shortcut_legend()
            if 'creator_drawings_preview_widget' in self.__dict__ and self.creator_drawings_preview_widget:
                theme_name = self.combo_theme.currentData() if 'combo_theme' in self.__dict__ else self.get_setting("theme", "Braun (Klassisch)")
                self.creator_drawings_preview_widget.set_preview_state(
                    theme_key=theme_name,
                    palette=d_pal,
                    custom_colors=self._drawing_custom_colors,
                    highlight_style=d_hl,
                    frame_fill_enabled=d_ff,
                    frame_fill_opacity=d_ffo,
                    arrow_opacity=d_aop,
                    highlight_opacity=d_hop,
                    arrow_thickness=d_thk,
                    arrow_style=d_st,
                )
            if 'solution_arrow_preview_widget' in self.__dict__ and self.solution_arrow_preview_widget:
                self.solution_arrow_preview_widget.set_preview_state(
                    creator_palette=d_pal,
                    creator_custom_colors=self._drawing_custom_colors,
                    creator_arrow_opacity=d_aop,
                    creator_arrow_thickness=d_thk,
                    creator_arrow_style=d_st,
                )
            if '_lbl_legend_creator_dot' in self.__dict__ and self._lbl_legend_creator_dot:
                creator_green_hex = (
                    self._drawing_custom_colors.get("green", "#22C55E")
                    if d_pal == "custom"
                    else DRAWING_PALETTES.get(d_pal, DRAWING_PALETTES["modern"]).get("green", "#22C55E")
                )
                self._lbl_legend_creator_dot.setStyleSheet(
                    f"background-color: {creator_green_hex}; border: 1px solid rgba(15, 23, 42, 0.2); border-radius: {scale(3)}px;"
                )

        if 'combo_highlight' in self.__dict__:
            current_hl = self.get_setting("highlight_color", "Gelb (Standard)")
            if isinstance(current_hl, str):
                current_hl = normalize_text_encoding(current_hl)
            idx_hl = self.combo_highlight.findData(current_hl)
            if idx_hl < 0: idx_hl = self.combo_highlight.findText(current_hl)
            if idx_hl < 0 and current_hl in HIGHLIGHT_COLOR_FALLBACKS:
                idx_hl = self.combo_highlight.findData(HIGHLIGHT_COLOR_FALLBACKS[current_hl])
            if idx_hl >= 0:
                self.combo_highlight.blockSignals(True)
                self.combo_highlight.setCurrentIndex(idx_hl)
                self.combo_highlight.blockSignals(False)

        if hasattr(self, '_sync_custom_board_and_piece_controls'):
            self._sync_custom_board_and_piece_controls()

    @property
    def selected_repo(self):
        return self.selected_trainer_repo

    @selected_repo.setter
    def selected_repo(self, val):
        self.selected_trainer_repo = val

    def on_auto_check_updates_toggled(self, checked: bool):
        cfg = get_config_dict()
        cfg["auto_check_updates"] = checked
        save_config_dict(cfg)
        self.set_setting("auto_check_updates", checked)

    def save_repertoire_elo(self, val=None):
        backend = getattr(self, 'backend', None)
        if not backend or not getattr(backend, 'session', None):
            return
        if val is None and hasattr(self, 'combo_repertoire_elo'):
            val = self.combo_repertoire_elo.currentText()
        if val:
            internal_elo = get_elo_internal(val)
            backend.set_meta("elo", internal_elo)
            backend.set_meta("lichess_elo", internal_elo)
            try: backend.session.commit()
            except Exception: pass
            if self.main_window and hasattr(self.main_window, 'set_repertoire_elo'):
                mw_backend = getattr(self.main_window, 'backend', None)
                if mw_backend and getattr(mw_backend, 'active_repo_name', None) == getattr(backend, 'active_repo_name', None):
                    self.main_window.set_repertoire_elo(internal_elo)


    def save_description(self):
        backend = getattr(self, 'backend', None)
        if not backend or not getattr(backend, 'session', None):
            return
        desc = self.txt_description.toPlainText() if hasattr(self, 'txt_description') else ""
        backend.set_meta("description", desc)
        try: backend.session.commit()
        except Exception: pass

    def add_level(self):
        self.add_creator_level()

    def edit_level_elo(self, row):
        self.edit_creator_level_elo(row)

    def rename_repertoire(self):
        self.rename_active_repertoire()

    def select_cover_image(self):
        self.select_creator_cover()

    def remove_cover_image(self):
        self.remove_creator_cover()

    def change_board_theme(self, theme_name):
        if isinstance(theme_name, str):
            theme_name = normalize_text_encoding(theme_name)
        if 'combo_theme' in self.__dict__:
            idx = self.combo_theme.findData(theme_name)
            if idx < 0: idx = self.combo_theme.findText(theme_name)
            if idx < 0 and theme_name in THEME_FALLBACKS:
                idx = self.combo_theme.findData(THEME_FALLBACKS[theme_name])
            if idx >= 0:
                self.combo_theme.setCurrentIndex(idx)
        self.set_setting("theme", theme_name)
        if hasattr(self, '_apply_board_optics_live'):
            self._apply_board_optics_live()
        elif self.main_window and hasattr(self.main_window, 'board_widget') and hasattr(self.main_window.board_widget, 'set_theme'):
            self.main_window.board_widget.set_theme(theme_name)

    def change_highlight_color(self, color_name):
        if isinstance(color_name, str):
            color_name = normalize_text_encoding(color_name)
        if 'combo_highlight' in self.__dict__:
            idx = self.combo_highlight.findData(color_name)
            if idx < 0: idx = self.combo_highlight.findText(color_name)
            if idx < 0 and color_name in HIGHLIGHT_COLOR_FALLBACKS:
                idx = self.combo_highlight.findData(HIGHLIGHT_COLOR_FALLBACKS[color_name])
            if idx >= 0:
                self.combo_highlight.setCurrentIndex(idx)
        self.set_setting("highlight_color", color_name)
        if hasattr(self, '_apply_board_optics_live'):
            self._apply_board_optics_live()
        elif self.main_window and hasattr(self.main_window, 'board_widget') and hasattr(self.main_window.board_widget, 'set_highlight_color'):
            self.main_window.board_widget.set_highlight_color(color_name)

    def change_volume(self, val):
        if 'volume_slider' in self.__dict__:
            self.volume_slider.setValue(val)
        self.set_setting("master_volume", val)

    def save_tab_settings(self):
        self.save_creator_tab_settings()

    def paste_pgn_dialog(self):
        if self.main_window and hasattr(self.main_window, 'paste_pgn_dialog'):
            self.main_window.paste_pgn_dialog()

    def import_pgn_file_dialog(self):
        if self.main_window and hasattr(self.main_window, 'import_pgn_file_dialog'):
            self.main_window.import_pgn_file_dialog()

    def on_token_changed(self, token):
        if 'txt_lichess_token' in self.__dict__:
            self.txt_lichess_token.setText(token)
        self.set_setting("lichess_token", token)
        if 'lbl_lich_token_status' in self.__dict__:
            self._refresh_token_status_card()

    def _test_global_lichess_token(self):
        """Test the token currently in the global settings text field."""
        from opening_fenix.core.services.lichess_service import is_valid_token_string
        token = self.txt_lichess_token.text().strip() if hasattr(self, 'txt_lichess_token') else ""
        if not hasattr(self, 'lbl_global_token_status'):
            return
        if not is_valid_token_string(token):
            self.lbl_global_token_status.setText("⚠️ " + tr_ui("lichess_token.status_none", "Noch kein Lichess-Token hinterlegt."))
            self.lbl_global_token_status.setStyleSheet(f"color: #e67e22; font-size: {scale(12)}px;")
            return
        self.lbl_global_token_status.setText("⏳ " + tr_ui("lichess_token.checking", "Prüfe Token bei Lichess..."))
        self.lbl_global_token_status.setStyleSheet(f"color: #2980b9; font-size: {scale(12)}px;")
        from PyQt6.QtCore import QThread, pyqtSignal as _pySig

        class _GlobalTestWorker(QThread):
            done = _pySig(bool, str)
            def __init__(self, tok):
                super().__init__()
                self._tok = tok
            def run(self):
                from opening_fenix.core.services.lichess_service import verify_lichess_token as _v
                self.done.emit(*_v(self._tok))

        self._global_token_worker = _GlobalTestWorker(token)

        def on_result(success, msg):
            from PyQt6 import sip
            if sip.isdeleted(self) or not hasattr(self, 'lbl_global_token_status') or sip.isdeleted(self.lbl_global_token_status):
                return
            if success:
                self.lbl_global_token_status.setText("✅ " + msg)
                self.lbl_global_token_status.setStyleSheet(f"color: #27ae60; font-size: {scale(12)}px; font-weight: bold;")
            else:
                self.lbl_global_token_status.setText("❌ " + msg)
                self.lbl_global_token_status.setStyleSheet(f"color: #e74c3c; font-size: {scale(12)}px; font-weight: bold;")

        self._global_token_worker.done.connect(on_result)
        self._global_token_worker.start()

    def run_variation_name_repair(self):
        backend = self.ensure_backend_for_active_repo()
        if backend and hasattr(backend, 'reset_and_repair_variation_names'):
            backend.reset_and_repair_variation_names()

    def start_analysis(self):
        self.open_task_center(initial_tab=0)

    def open_task_center(self, initial_tab=None):
        backend = self.ensure_backend_for_active_repo()
        active_repo = (self.combo_active_repo.currentData() if hasattr(self, 'combo_active_repo') and self.combo_active_repo else None) or (backend.active_repo_name if backend else None)
        if self.main_window and hasattr(self.main_window, 'open_task_center'):
            self.main_window.open_task_center(initial_tab=initial_tab)
            if active_repo and hasattr(self.main_window, 'task_center_dialog') and self.main_window.task_center_dialog:
                if hasattr(self.main_window.task_center_dialog, 'set_active_repertoire'):
                    self.main_window.task_center_dialog.set_active_repertoire(active_repo)
            return
        from opening_fenix.gui.dialogs.task_center_dialog import TaskCenterDialog
        from PyQt6 import sip
        if not hasattr(self, 'task_center_dialog') or not self.task_center_dialog or sip.isdeleted(self.task_center_dialog):
            self.task_center_dialog = TaskCenterDialog(None, active_repo_name=active_repo)
        else:
            if active_repo and hasattr(self.task_center_dialog, 'set_active_repertoire'):
                self.task_center_dialog.set_active_repertoire(active_repo)
        if initial_tab is not None and not isinstance(initial_tab, bool) and hasattr(self.task_center_dialog, 'tabs'):
            self.task_center_dialog.tabs.setCurrentIndex(int(initial_tab))
        bring_window_to_front(self.task_center_dialog)

    def _select_all_maintenance_repos(self, checked):
        self._select_all_maintenance(checked)

    def _load_profile_settings(self, profile_name: str) -> dict:
        if not profile_name:
            return {}
        profiles_dir = os.path.join(get_user_dir(), "profiles")
        settings_path = os.path.join(profiles_dir, f"{profile_name}_settings.json")
        if os.path.exists(settings_path):
            try:
                with open(settings_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {}

    def _save_profile_settings(self, profile_name: str, settings_dict: dict):
        if not profile_name:
            return
        profiles_dir = os.path.join(get_user_dir(), "profiles")
        os.makedirs(profiles_dir, exist_ok=True)
        settings_path = os.path.join(profiles_dir, f"{profile_name}_settings.json")
        try:
            with open(settings_path, "w", encoding="utf-8") as f:
                json.dump(settings_dict, f, indent=4)
        except Exception:
            pass

    def get_config(self) -> Dict[str, Any]:
        """Helper to get global config dict."""
        if self.main_window and hasattr(self.main_window, 'config') and isinstance(self.main_window.config, dict):
            return self.main_window.config
        return get_config_dict()

    def save_config(self):
        """Helper to persist global config dict."""
        if self.main_window and hasattr(self.main_window, 'save_config'):
            self.main_window.save_config()
        elif self.main_window and hasattr(self.main_window, 'config') and isinstance(self.main_window.config, dict):
            save_config_dict(self.main_window.config)

    def get_light_setting(self, key, default=None):
        """Retrieves the underlying Light Mode profile or config setting directly."""
        if self.main_window and getattr(self.main_window, 'training_manager', None):
            val = self.main_window.training_manager.get_setting(key)
            if val is not None:
                return val
            if self.initial_section == "trainer":
                return default
        elif hasattr(self, 'profile_settings') and isinstance(self.profile_settings, dict):
            if key in TRAINER_SETTINGS_KEYS:
                if key in self.profile_settings and self.profile_settings[key] is not None:
                    return self.profile_settings[key]
                if self.initial_section == "trainer":
                    return default
        return self.get_config().get(key, default)

    def get_setting(self, key, default=None):
        """Helper to retrieve profile or config setting, respecting separate Dark Mode design."""
        from opening_fenix.gui.styles import (
            DARK_MODE_DESIGN_KEYS,
            get_effective_design_setting,
        )
        light_val = self.get_light_setting(key, default)
        if key in DARK_MODE_DESIGN_KEYS:
            return get_effective_design_setting(key, light_val, self.get_config())
        return light_val

    def set_setting(self, key, value):
        """Helper to save setting both globally and in current/last active profile."""
        from opening_fenix.gui.styles import (
            DARK_MODE_DESIGN_KEYS,
            is_separate_dark_design_active,
        )
        cfg = self.get_config()
        if key in DARK_MODE_DESIGN_KEYS and is_separate_dark_design_active(cfg):
            dark_design = cfg.get("dark_mode_design")
            if not isinstance(dark_design, dict):
                dark_design = {}
            dark_design[key] = value
            cfg["dark_mode_design"] = dark_design
            save_config_dict(cfg)
            if self.main_window and hasattr(self.main_window, 'config') and isinstance(self.main_window.config, dict):
                self.main_window.config["dark_mode_design"] = dict(dark_design)
            if self.main_window and hasattr(self.main_window, 'save_config'):
                try: self.main_window.save_config()
                except Exception: pass
            return

        cfg[key] = value
        save_config_dict(cfg)
        if self.main_window and hasattr(self.main_window, 'config') and isinstance(self.main_window.config, dict):
            self.main_window.config[key] = value
        if self.main_window and hasattr(self.main_window, 'save_config'):
            try: self.main_window.save_config()
            except Exception: pass
        if self.main_window and getattr(self.main_window, 'training_manager', None):
            self.main_window.training_manager.set_setting(key, value)
        elif getattr(self, 'profile_name', None):
            if not hasattr(self, 'profile_settings') or self.profile_settings is None:
                self.profile_settings = {}
            if key in TRAINER_SETTINGS_KEYS or not self.main_window or not hasattr(self.main_window, 'config'):
                self.profile_settings[key] = value
                self._save_profile_settings(self.profile_name, self.profile_settings)

        if self.main_window and hasattr(self.main_window, 'set_setting'):
            try: self.main_window.set_setting(key, value)
            except Exception: pass

        if key == "anim_speed" and self.main_window and hasattr(self.main_window, 'board_widget') and self.main_window.board_widget:
            try: self.main_window.board_widget.update_animation_metrics(value)
            except Exception: pass

    # ─── Concept 2 / Hybrid Scannable UI Helpers ────────────────────────────

    def _make_page_header(self, title: str, subtitle: str = "", badge_text: str = "", help_topic_id: str = "") -> QWidget:
        """Creates a clean Concept 2 page header with bold title, muted subtitle, and optional badge / help button."""
        hdr = QFrame()
        hdr.setObjectName("PageHeader")
        h_lay = QHBoxLayout(hdr)
        h_lay.setContentsMargins(0, 0, 0, scale(4))
        h_lay.setSpacing(scale(16))

        v_txt = QVBoxLayout()
        v_txt.setContentsMargins(0, 0, 0, 0)
        v_txt.setSpacing(scale(3))
        lbl_t = QLabel(title)
        lbl_t.setObjectName("PageHeaderTitle")
        v_txt.addWidget(lbl_t)
        if subtitle:
            lbl_s = QLabel(subtitle)
            lbl_s.setObjectName("PageHeaderSub")
            lbl_s.setWordWrap(True)
            v_txt.addWidget(lbl_s)
        h_lay.addLayout(v_txt, 1)

        if badge_text:
            lbl_b = QLabel(badge_text)
            lbl_b.setObjectName("PageHeaderBadge")
            h_lay.addWidget(lbl_b, 0, Qt.AlignmentFlag.AlignTop)
        if help_topic_id:
            from opening_fenix.gui.dialogs.help_dialog import create_help_topic_button
            h_lay.addWidget(create_help_topic_button(help_topic_id, parent=self, size=26), 0, Qt.AlignmentFlag.AlignTop)
        return hdr

    def _make_hairline_row(self, title: str, subtitle: str, control: QWidget, is_last: bool = False, control_stretch: int = 0) -> QFrame:
        """Creates a Concept 2 two-column scannable row with title + muted description on left, control on right, and 1px hairline divider."""
        row = QFrame()
        row.setObjectName("HairlineRowLast" if is_last else "HairlineRow")
        h_lay = QHBoxLayout(row)
        h_lay.setContentsMargins(scale(4), scale(10), scale(4), scale(10))
        h_lay.setSpacing(scale(20))

        v_left = QVBoxLayout()
        v_left.setContentsMargins(0, 0, 0, 0)
        v_left.setSpacing(scale(2))

        lbl_t = QLabel(title)
        lbl_t.setObjectName("HairlineTitle")
        lbl_t.setWordWrap(True)
        v_left.addWidget(lbl_t)

        if subtitle:
            lbl_sub = QLabel(subtitle)
            lbl_sub.setObjectName("HairlineSub")
            lbl_sub.setWordWrap(True)
            v_left.addWidget(lbl_sub)

        h_lay.addLayout(v_left, 1)
        if control is not None:
            if control_stretch > 0:
                h_lay.addWidget(control, control_stretch, Qt.AlignmentFlag.AlignVCenter)
            else:
                h_lay.addWidget(control, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return row

    def _make_compact_row(
        self,
        title: str,
        tooltip: str,
        control: QWidget,
        is_last: bool = False,
        inline_hint: Optional[str] = None,
    ) -> QFrame:
        """Creates a compact single-line setting row with hover tooltip and optional subtle '?' badge."""
        row = QFrame()
        row.setObjectName("HairlineRowLast" if is_last else "HairlineRow")
        h_lay = QHBoxLayout(row)
        h_lay.setContentsMargins(scale(2), scale(6), scale(2), scale(6))
        h_lay.setSpacing(scale(12))

        h_lbl = QHBoxLayout()
        h_lbl.setContentsMargins(0, 0, 0, 0)
        h_lbl.setSpacing(scale(6))

        lbl_t = QLabel(title)
        lbl_t.setObjectName("HairlineTitle")
        lbl_t.setWordWrap(True)
        lbl_t.setStyleSheet(f"font-size: {scale(12)}px; font-weight: 600; color: #1e293b; border: none; background: transparent;")
        h_lbl.addWidget(lbl_t)

        if tooltip:
            lbl_q = QLabel("?")
            lbl_q.setAlignment(Qt.AlignmentFlag.AlignCenter)
            q_sz = scale(15)
            lbl_q.setFixedSize(q_sz, q_sz)
            lbl_q.setStyleSheet(f"""
                QLabel {{
                    background-color: #f1f5f9;
                    color: #64748b;
                    border: 1px solid #cbd5e1;
                    border-radius: {q_sz // 2}px;
                    font-size: {scale(10)}px;
                    font-weight: 700;
                }}
            """)
            lbl_q.setToolTip(tooltip)
            lbl_t.setToolTip(tooltip)
            row.setToolTip(tooltip)
            if control is not None and not control.toolTip():
                control.setToolTip(tooltip)
            h_lbl.addWidget(lbl_q)

        h_lbl.addStretch()
        h_lay.addLayout(h_lbl, 1)

        if control is not None:
            if inline_hint:
                w_right = QWidget()
                v_right = QVBoxLayout(w_right)
                v_right.setContentsMargins(0, 0, 0, 0)
                v_right.setSpacing(scale(3))
                v_right.addWidget(control, 0, Qt.AlignmentFlag.AlignRight)
                lbl_hint = QLabel(inline_hint)
                lbl_hint.setWordWrap(True)
                lbl_hint.setStyleSheet(f"color: #64748b; font-size: {scale(10)}px; border: none; background: transparent;")
                v_right.addWidget(lbl_hint, 0, Qt.AlignmentFlag.AlignRight)
                h_lay.addWidget(w_right, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            else:
                h_lay.addWidget(control, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return row

    # ─── UI Architecture ────────────────────────────────────────────────────

    def init_ui(self):
        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 1. Left Sidebar Panel (Search Filter + Hierarchical QTreeWidget)
        self.sidebar_panel = QFrame()
        self.sidebar_panel.setObjectName("SidebarPanel")
        self.sidebar_panel.setFixedWidth(scale(315))
        v_side = QVBoxLayout(self.sidebar_panel)
        v_side.setContentsMargins(scale(12), scale(14), scale(12), scale(12))
        v_side.setSpacing(scale(10))

        # Sidebar Header + Search Filter
        h_brand = QHBoxLayout()
        h_brand.setContentsMargins(scale(4), 0, scale(4), 0)
        lbl_side_brand = QLabel(tr_ui("settings.sidebar_brand", "⚙️ Einstellungen"))
        lbl_side_brand.setStyleSheet(f"font-size: {scale(15)}px; font-weight: 800; color: #0f172a; background: transparent;")
        lbl_ver_pill = QLabel(f"v{APP_VERSION}")
        lbl_ver_pill.setStyleSheet(f"""
            background-color: #e2e8f0;
            color: #475569;
            border-radius: {scale(8)}px;
            padding: {scale(2)}px {scale(8)}px;
            font-size: {scale(11)}px;
            font-weight: 700;
        """)
        h_brand.addWidget(lbl_side_brand)
        h_brand.addStretch()
        h_brand.addWidget(lbl_ver_pill)
        v_side.addLayout(h_brand)

        # Profile Badge (clean, calm badge in sidebar)
        h_prof = QHBoxLayout()
        h_prof.setContentsMargins(scale(4), 0, scale(4), 0)
        display_profile = tr_ui("login.free_training", "Freies Training") if is_free_training_profile(self.profile_name) else self.profile_name
        self.lbl_profile_badge = QLabel(f"👤 {display_profile}")
        self.lbl_profile_badge.setStyleSheet(f"""
            background-color: #ffffff;
            color: #334155;
            border: 1px solid #cbd5e1;
            border-radius: {scale(10)}px;
            padding: {scale(3)}px {scale(10)}px;
            font-size: {scale(11)}px;
            font-weight: 600;
        """)
        h_prof.addWidget(self.lbl_profile_badge)
        h_prof.addStretch()
        v_side.addLayout(h_prof)

        self.txt_sidebar_search = QLineEdit()
        self.txt_sidebar_search.setObjectName("SidebarSearch")
        self.txt_sidebar_search.setPlaceholderText(tr_ui("settings.search_placeholder", "🔍 Einstellungen filtern..."))
        self.txt_sidebar_search.setClearButtonEnabled(True)
        self.txt_sidebar_search.setFixedHeight(scale(34))
        self.txt_sidebar_search.textChanged.connect(self.filter_sidebar_tree)
        v_side.addWidget(self.txt_sidebar_search)

        self.sidebar_tree = QTreeWidget()
        self.sidebar_tree.setHeaderHidden(True)
        self.sidebar_tree.setObjectName("SidebarTree")
        self.sidebar_tree.setIndentation(scale(12))
        self.sidebar_tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.sidebar_tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sidebar_tree.itemClicked.connect(self.on_tree_item_clicked)
        v_side.addWidget(self.sidebar_tree, 1)

        main_layout.addWidget(self.sidebar_panel)

        # 2. Right Content Area (Repertoire Bar + Stacked Pages)
        self.content_container = QWidget()
        self.content_container.setObjectName("ContentContainer")
        v_right = QVBoxLayout(self.content_container)
        v_right.setContentsMargins(0, 0, 0, 0)
        v_right.setSpacing(0)

        self.ctx_buttons = {}

        # Course Selector Bar (Shown only when a Creator tab is selected)
        self.creator_header_bar = QFrame()
        self.creator_header_bar.setObjectName("CreatorHeaderBar")
        h_cr_bar = QHBoxLayout(self.creator_header_bar)
        h_cr_bar.setContentsMargins(scale(28), scale(8), scale(28), scale(8))
        h_cr_bar.setSpacing(scale(12))

        lbl_cr_prompt = QLabel(tr_ui("settings.editing_course_label", "📚 Kurs bearbeiten:"))
        lbl_cr_prompt.setStyleSheet(f"font-weight: 700; font-size: {scale(13)}px; color: #1e293b; border: none; background: transparent;")
        self.combo_active_repo = NoWheelComboBox()
        self.combo_active_repo.setMinimumWidth(scale(260))
        self.combo_active_repo.setFixedHeight(scale(32))
        self.populate_active_repo_dropdown()
        self.combo_active_repo.currentIndexChanged.connect(self.on_creator_repo_switched)

        h_cr_bar.addWidget(lbl_cr_prompt)
        h_cr_bar.addWidget(self.combo_active_repo)
        h_cr_bar.addStretch()
        self.creator_header_bar.hide()
        v_right.addWidget(self.creator_header_bar)

        # Content Pages Stack (single-layer scroll per page, no double-nested QScrollArea)
        self.pages = SettingsStackedWidget(self)
        self.page_item_map = {}

        self.build_all_pages()

        v_right.addWidget(self.pages, 1)

        main_layout.addWidget(self.content_container, 1)

    @property
    def main_scroll(self) -> Optional[QScrollArea]:
        """Returns the active page's QScrollArea (compatibility for scroll-reset callers & tests)."""
        if not hasattr(self, 'pages') or not self.pages:
            return None
        w = QStackedWidget.currentWidget(self.pages)
        if isinstance(w, QScrollArea):
            return w
        if w is not None:
            return w.findChild(QScrollArea)
        return None

    def _get_page_widget_by_index(self, idx: Optional[int]) -> Optional[QWidget]:
        if idx is None or not hasattr(self, "pages") or not (0 <= int(idx) < self.pages.count()):
            return None
        slot = QStackedWidget.widget(self.pages, int(idx))
        return getattr(slot, "_wrapped_page", None) or slot

    def _get_page_search_corpus(self, page_widget: Optional[QWidget]) -> str:
        if page_widget is None:
            return ""
        static_keywords = {
            getattr(self, "page_general", None): (
                "general allgemein language sprache ui notation animation speed tempo "
                "audio volume lautstärke sound ton"
            ),
            getattr(self, "page_appearance", None): (
                "theme brett board farbe color highlight piece figur legal moves arrow pfeil lösungspfeil "
                "solution arrow drawing zeichnungen shortcut tastenkürzel"
            ),
            getattr(self, "page_keybindings", None): (
                "keybindings keyboard shortcut tastenkürzel tastatur hotkeys steuerung controls "
                "drawing zeichnungen modifier strg ctrl alt shift lichess chessbase flip drehen "
                "engine space leertaste reset zurücksetzen"
            ),
            getattr(self, "page_engine", None): (
                "stockfish engine uci hash ram threads kerne cores lichess api token "
                "fairplay lockout sperre spielerkennung"
            ),
            getattr(self, "page_storage", None): (
                "storage speicherort ordner folder cloud sync google drive onedrive "
                "local workspace conflict konflikt exclude ausschließen force push force pull"
            ),
            getattr(self, "page_updates", None): (
                "update version github stockfish update automatisch store changelog"
            ),
            getattr(self, "page_faq", None): (
                "faq hilfe help fragen questions anleitung guide tour"
            ),
            getattr(self, "page_about", None): (
                "about über license lizenz privacy datenschutz credits bug report"
            ),
            getattr(self, "page_trainer_repos", None): (
                "repertoire course kurs active aktiv level elo kommentar comment language "
                "reset progress fortschritt zurücksetzen"
            ),
            getattr(self, "page_trainer_behavior", None): (
                "leitner srs box interval intervall spaced repetition preset standard relaxed custom "
                "alternate move alternativzug queue priority priorität daily limit tageslimit "
                "max new max reviews lead-up hinführung varianten-intro animation speed geschwindigkeit "
                "turbo auto delay auto-weiter stop at variation"
            ),
            getattr(self, "page_trainer_online_games", None): (
                "online games partien lichess chess.com chesscom deviation abweichung "
                "sync username benutzername startdatum since date leitner srs quiz"
            ),
            getattr(self, "page_cr_identity", None): (
                "identity identität name rename umbenennen color farbe description beschreibung "
                "cover titelbild level ziel-elo target elo delete repertoire gefahrenzone danger zone"
            ),
            getattr(self, "page_cr_alt_moves", None): (
                "analysis analyse maintenance wartung task center task-center batch lichess stockfish "
                "alternative moves gute züge good moves priority priorität multi-elo"
            ),
            getattr(self, "page_cr_imex", None): (
                "import export pgn pdf book lehrbuch textbook zip copy kopieren duplicate duplizieren translate übersetzen"
            ),
            getattr(self, "page_cr_backups", None): (
                "backup sicherung restore wiederherstellen snapshot zip portable auto backup"
            ),
            getattr(self, "page_cr_tools", None): (
                "tools werkzeuge priority leveling prio threshold schwellenwert global level alle züge "
                "prune massen-löschung löschen cleanup bereinigung duplicate comment transfer kommentare kopieren"
            ),
            getattr(self, "page_cr_diag", None): (
                "diagnose diagnostics database datenbank islands isolierte stellungen orphans verwaiste züge "
                "integrity integrität repair reparieren variation names variantennamen"
            ),
            getattr(self, "page_cr_maintenance", None): (
                "maintenance wartung batch lichess engine cleanup stats"
            ),
            getattr(self, "page_cr_workspace", None): (
                "creator workspace arbeitsbereich tabs tab visibility sichtbarkeit details "
                "analysis analyse transpositions holes lücken kontrolle editor comment kommentar "
                "spellcheck rechtschreibung"
            ),
        }
        parts = [static_keywords.get(page_widget, "")]
        if self._is_page_built(page_widget):
            for grp in page_widget.findChildren(QGroupBox):
                if grp.title():
                    parts.append(grp.title())
            for cls in (QLabel, QCheckBox, QPushButton):
                for w in page_widget.findChildren(cls):
                    txt = w.text()
                    if txt:
                        parts.append(txt)
        return " ".join(parts).lower()

    def _scroll_active_page_to_search_match(self, query: str) -> None:
        q = (query or "").strip().lower()
        if not q:
            return
        scroll = self.main_scroll
        page = self._get_page_widget_by_index(self.pages.currentIndex()) if hasattr(self, "pages") else None
        if not scroll or page is None:
            return
        terms = [t for t in q.split() if t]
        if not terms:
            return
        for grp in page.findChildren(QGroupBox):
            title = (grp.title() or "").lower()
            if all(t in title for t in terms):
                scroll.ensureWidgetVisible(grp, 0, scale(24))
                return
        for cls in (QCheckBox, QLabel, QPushButton):
            for w in page.findChildren(cls):
                txt = (w.text() or "").lower()
                if txt and all(t in txt for t in terms):
                    scroll.ensureWidgetVisible(w, 0, scale(24))
                    return

    def filter_sidebar_tree(self, query: str):
        """Filters sidebar tree items by title AND setting keywords/labels across all pages."""
        q = (query or "").strip().lower()
        terms = [t for t in q.split() if t]
        root = self.sidebar_tree.invisibleRootItem()
        first_visible_child = None
        current_item = self.sidebar_tree.currentItem()

        for i in range(root.childCount()):
            sec_item = root.child(i)
            sec_text = sec_item.text(0).lower()
            any_child_visible = False
            for j in range(sec_item.childCount()):
                child = sec_item.child(j)
                if not terms:
                    match = True
                else:
                    child_text = child.text(0).lower()
                    page_widget = self._get_page_widget_by_index(child.data(0, Qt.ItemDataRole.UserRole))
                    corpus = f"{sec_text} {child_text} {self._get_page_search_corpus(page_widget)}"
                    match = all(t in corpus for t in terms)
                child.setHidden(not match)
                if match:
                    any_child_visible = True
                    if first_visible_child is None:
                        first_visible_child = child
            sec_item.setHidden(bool(terms) and not any_child_visible)
            if terms and any_child_visible:
                sec_item.setExpanded(True)

        if terms and first_visible_child is not None:
            if current_item is None or current_item.isHidden() or current_item.data(0, Qt.ItemDataRole.UserRole) is None:
                self.sidebar_tree.setCurrentItem(first_visible_child)
                self.on_tree_item_clicked(first_visible_child, 0)
            else:
                self._scroll_active_page_to_search_match(q)

    def _update_context_pills(self, active_ctx: str):
        pass

    def on_context_pill_clicked(self, ctx_key: str):
        section_map = {
            "global": getattr(self, "sec_global", None),
            "trainer": getattr(self, "sec_trainer", None),
            "creator": getattr(self, "sec_creator", None),
            "help": getattr(self, "sec_help", None),
        }
        sec_item = section_map.get(ctx_key)
        if sec_item and sec_item.childCount() > 0:
            sec_item.setExpanded(True)
            first_child = sec_item.child(0)
            self.sidebar_tree.setCurrentItem(first_child)
            self.on_tree_item_clicked(first_child, 0)

    def populate_active_repo_dropdown(self, target_repo=None):
        self.combo_active_repo.blockSignals(True)
        self.combo_active_repo.clear()
        try:
            repos = sorted(RepertoireService().get_all_repertoires())
        except OSError:
            repos = []
        if self.backend and getattr(self.backend, 'active_repo_name', None) and isinstance(self.backend.active_repo_name, str):
            if self.backend.active_repo_name not in repos:
                repos.append(self.backend.active_repo_name)
        for r in repos:
            self.combo_active_repo.addItem(r, r)

        curr_active = target_repo
        if not curr_active:
            if self.backend and getattr(self.backend, 'active_repo_name', None) in repos:
                curr_active = self.backend.active_repo_name
            elif self.main_window and hasattr(self.main_window, 'active_repo_name') and getattr(self.main_window, 'active_repo_name', None) in repos:
                curr_active = self.main_window.active_repo_name
            elif self.main_window and hasattr(self.main_window, 'backend') and getattr(self.main_window.backend, 'active_repo_name', None) in repos:
                curr_active = self.main_window.backend.active_repo_name
            elif self.main_window and hasattr(self.main_window, 'repertoire_manager'):
                act = getattr(self.main_window.repertoire_manager, 'active_repertoire_name', None)
                if act in repos:
                    curr_active = act

        if curr_active and curr_active in repos:
            idx = self.combo_active_repo.findData(curr_active)
            if idx >= 0:
                self.combo_active_repo.setCurrentIndex(idx)
        elif repos:
            self.combo_active_repo.setCurrentIndex(0)
        else:
            self.combo_active_repo.setCurrentIndex(-1)
        self.combo_active_repo.blockSignals(False)

    def select_course(self, repo_name: str):
        """Explicitly selects the given course/repertoire in the creator dropdown and refreshes its view."""
        if not repo_name or not hasattr(self, 'combo_active_repo'):
            return
        idx = self.combo_active_repo.findData(repo_name)
        if idx < 0:
            self.combo_active_repo.addItem(repo_name, repo_name)
            idx = self.combo_active_repo.findData(repo_name)
        if idx >= 0:
            self._flush_pending_description()
            changed = (self.combo_active_repo.currentIndex() != idx)
            if changed:
                self.combo_active_repo.blockSignals(True)
                self.combo_active_repo.setCurrentIndex(idx)
                self.combo_active_repo.blockSignals(False)
                self._creator_info_dirty = True
                self._backups_dirty = True
            self.ensure_backend_for_active_repo()
            if changed or getattr(self, '_creator_info_dirty', True) or getattr(self, '_loaded_creator_repo', None) != repo_name:
                if self._is_page_built(getattr(self, 'page_cr_identity', None)) or self.initial_section == "creator":
                    self.refresh_creator_info()
            if self._is_page_built(getattr(self, 'page_cr_backups', None)) and hasattr(self, 'pages') and self.pages.currentIndex() == self.pages.indexOf(self.page_cr_backups):
                if getattr(self, '_backups_dirty', True):
                    self.refresh_backups_list()
            if self.initial_section == "creator":
                self.setWindowTitle(tr_ui("settings.unified_window_title_creator", "Creator-Einstellungen – Opening Fenix ({repo})", repo=repo_name or "Repertoire"))

    def ensure_backend_for_active_repo(self):
        repo_name = None
        if hasattr(self, 'combo_active_repo') and self.combo_active_repo:
            repo_name = self.combo_active_repo.currentData() or self.combo_active_repo.currentText()
        if not repo_name and self.backend:
            repo_name = getattr(self.backend, 'active_repo_name', None)
        if not repo_name and hasattr(self, 'selected_trainer_repo') and self.selected_trainer_repo:
            repo_name = self.selected_trainer_repo
        if not repo_name:
            return None

        # Verify repo actually exists before attempting to load or create backend!
        db_path = get_repertoire_db_path(repo_name)
        if not db_path or not os.path.exists(db_path):
            if self.backend and hasattr(self.backend, '_mock_name') and getattr(self.backend, 'active_repo_name', None) == repo_name:
                return self.backend
            return None

        from opening_fenix.creator.creator_window import CreatorBackend
        parent_backend = getattr(self, '_parent_backend', None)
        if parent_backend is None and self.backend is not None and self.backend is not self._owned_backend:
            parent_backend = self.backend
            self._parent_backend = parent_backend

        # Reuse parent's live backend only when viewing the same repertoire it has open.
        # Never call load_repertoire() on the parent's shared backend for another course,
        # because this dialog is non-modal and CreatorWindow still relies on it.
        if parent_backend is not None and getattr(parent_backend, 'active_repo_name', None) == repo_name:
            self.backend = parent_backend
            return self.backend

        if not self._owned_backend:
            self._owned_backend = CreatorBackend()
        self.backend = self._owned_backend

        if getattr(self._owned_backend, 'active_repo_name', None) != repo_name:
            try:
                self._owned_backend.load_repertoire(repo_name)
            except Exception as e:
                from opening_fenix.core.logger import logger
                logger.error(f"Error loading repertoire {repo_name} into backend: {e}")
        return self.backend

    def on_creator_repo_switched(self):
        self._flush_pending_description()
        self._creator_info_dirty = True
        self._backups_dirty = True
        self.ensure_backend_for_active_repo()
        if self._is_page_built(getattr(self, 'page_cr_identity', None)):
            self.refresh_creator_info()
        if self._is_page_built(getattr(self, 'page_cr_backups', None)) and hasattr(self, 'pages') and self.pages.currentIndex() == self.pages.indexOf(self.page_cr_backups):
            self.refresh_backups_list()
        if self.initial_section == "creator":
            repo_name = self.combo_active_repo.currentData() or self.combo_active_repo.currentText()
            self.setWindowTitle(tr_ui("settings.unified_window_title_creator", "Creator-Einstellungen – Opening Fenix ({repo})", repo=repo_name or "Repertoire"))

    # ─── Sidebar Tree & Navigation ──────────────────────────────────────────

    def _wrap_page_if_needed(self, page_widget: QWidget) -> QWidget:
        if isinstance(page_widget, QScrollArea):
            return page_widget
        # If the page already has a top-level full-page QScrollArea (e.g. FAQ or Creator Tools):
        if getattr(page_widget, "_no_outer_scroll", False):
            return page_widget
        if page_widget == getattr(self, "page_faq", None) or page_widget == getattr(self, "page_cr_tools", None):
            return page_widget

        existing = getattr(self, "_page_scroll_wrappers", {}).get(page_widget)
        if existing is not None:
            return existing

        scroll = QScrollArea()
        scroll._wrapped_page = page_widget
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        if hasattr(self, "_page_scroll_wrappers"):
            self._page_scroll_wrappers[page_widget] = scroll
        if self._is_page_built(page_widget) and scroll.widget() is None:
            scroll.setWidget(page_widget)
        return scroll

    def _ensure_page_built_by_index(self, index: int) -> None:
        if not hasattr(self, "pages") or not (0 <= index < self.pages.count()):
            return
        slot = QStackedWidget.widget(self.pages, index)
        page_widget = getattr(slot, "_wrapped_page", None) or slot
        self._ensure_page_built(page_widget)

    def _ensure_page_built(self, page_widget: Optional[QWidget]) -> None:
        if page_widget is None or page_widget in self._built_pages:
            return
        builder_name = self._page_builders.get(page_widget)
        if not builder_name:
            return
        self._built_pages.add(page_widget)
        getattr(self, builder_name)(page_widget)
        scroll = self._page_scroll_wrappers.get(page_widget)
        if scroll is not None and scroll.widget() is None:
            scroll.setWidget(page_widget)

        # Post-build synchronization when pages are built lazily on demand
        if page_widget == getattr(self, "page_cr_identity", None):
            if not getattr(self, "_in_refresh_creator_info", False) and getattr(self, "_creator_info_dirty", True):
                if self.backend or (hasattr(self, "combo_active_repo") and self.combo_active_repo.currentData()):
                    self.refresh_creator_info()
        elif page_widget == getattr(self, "page_cr_tools", None):
            self._populate_creator_tool_level_combos()
        elif page_widget == getattr(self, "page_cr_backups", None):
            if getattr(self, "_backups_dirty", True):
                self.refresh_backups_list()

    def build_all_pages(self):
        self.all_registered_pages = []
        self.pages.setUpdatesEnabled(False)
        self.sidebar_tree.setUpdatesEnabled(False)

        # Instantiate lightweight page shells; contents are built lazily on first visit or attribute access
        self.page_general = QWidget()
        self.page_appearance = QWidget()
        self.page_keybindings = QWidget()
        self.page_engine = QWidget()
        self.page_storage = QWidget()
        self.page_updates = QWidget()
        self.page_faq = QWidget()
        self.page_about = QWidget()
        self.page_trainer_repos = QWidget()
        self.page_trainer_behavior = QWidget()
        self.page_trainer_online_games = QWidget()
        self.page_cr_identity = QWidget()
        self.page_cr_alt_moves = QWidget()
        self.page_cr_imex = QWidget()
        self.page_cr_backups = QWidget()
        self.page_cr_tools = QWidget()
        self.page_cr_diag = QWidget()
        self.page_cr_maintenance = QWidget()
        self.page_cr_workspace = QWidget()

        self._page_builders = {
            self.page_general: "init_page_general_app",
            self.page_appearance: "init_page_appearance",
            self.page_keybindings: "init_page_keybindings",
            self.page_engine: "init_page_engine_apis",
            self.page_storage: "init_page_storage",
            self.page_updates: "init_page_updates",
            self.page_faq: "init_page_faq",
            self.page_about: "init_page_about",
            self.page_trainer_repos: "init_page_trainer_repos",
            self.page_trainer_behavior: "init_page_trainer_behavior",
            self.page_trainer_online_games: "init_page_trainer_online_games",
            self.page_cr_identity: "init_page_creator_identity",
            self.page_cr_alt_moves: "init_page_creator_alt_moves",
            self.page_cr_imex: "init_page_creator_imex",
            self.page_cr_backups: "init_page_creator_backups",
            self.page_cr_tools: "init_page_creator_tools",
            self.page_cr_diag: "init_page_creator_diagnostics",
            self.page_cr_maintenance: "init_page_creator_maintenance",
            self.page_cr_workspace: "init_page_creator_workspace",
        }

        # Pre-register primary pages to self.pages so legacy indices 0..N match expectations
        if self.initial_section == "creator":
            ordered_primaries = [
                self.page_cr_identity,      # 0: Identity & Levels
                self.page_appearance,       # 1: Design & Tabs
                self.page_cr_imex,          # 2: Import & Export
                self.page_cr_alt_moves,     # 3: Analysis & Engine
                self.page_cr_tools,         # 4: Tools & Filter
                self.page_cr_maintenance,   # 5: Batch Maintenance Center
                self.page_updates           # 6: Software Updates
            ]
        else:
            ordered_primaries = [
                self.page_appearance,       # 0: Appearance
                self.page_trainer_behavior, # 1: Training Behavior
                self.page_trainer_repos,    # 2: Repertoire Configuration
                self.page_updates,          # 3: Software Updates
                self.page_faq               # 4: FAQ
            ]
        for p in ordered_primaries:
            self.pages.addWidget(self._wrap_page_if_needed(p))
            self.all_registered_pages.append(p)

        # 1. GLOBAL SETTINGS
        self.sec_global = self.add_section_header(tr_ui("settings.sec_global", "🌐 GLOBALE EINSTELLUNGEN"))
        self.add_nav_item(self.sec_global, tr_ui("settings.nav_general_audio", "⚙️ Allgemein & Audio"), self.page_general)
        self.add_nav_item(self.sec_global, tr_ui("settings.nav_appearance", "🎨 Brett & Darstellung"), self.page_appearance)
        self.item_keybindings = self.add_nav_item(self.sec_global, tr_ui("settings.nav_keybindings", "⌨️ Tastenkürzel & Steuerung"), self.page_keybindings)
        self.add_nav_item(self.sec_global, tr_ui("settings.nav_engine_apis", "🤖 Schach-Engine, Lichess APIs & Fairplay"), self.page_engine)
        self.item_storage = self.add_nav_item(self.sec_global, tr_ui("settings.nav_storage", "💾 Speicherort & Daten"), self.page_storage)
        self.add_nav_item(self.sec_global, tr_ui("settings.nav_updates", "🔄 Software-Updates"), self.page_updates)

        # 2. HELP & ABOUT (Between Global and Trainer)
        self.sec_help = self.add_section_header(tr_ui("settings.sec_help", "❓ HILFE & ÜBER OPENING-FENIX"))
        self.add_nav_item(self.sec_help, tr_ui("settings.nav_faq", "📖 FAQ"), self.page_faq)
        self.add_nav_item(self.sec_help, tr_ui("settings.nav_about", "ℹ️ Über Opening-Fenix"), self.page_about)

        # 3. TRAINER SETTINGS ("Profile: Felix")
        display_profile = tr_ui("login.free_training", "Freies Training") if is_free_training_profile(self.profile_name) else self.profile_name
        self.sec_trainer = self.add_section_header(tr_ui("settings.sec_trainer", "🎯 TRAINER-EINSTELLUNGEN ({profile})", profile=display_profile))
        self.item_trainer_repos = self.add_nav_item(self.sec_trainer, tr_ui("settings.nav_trainer_repos", "📚 Repertoire-Konfiguration"), self.page_trainer_repos)
        self.add_nav_item(self.sec_trainer, tr_ui("settings.nav_trainer_behavior", "🎯 Trainingsverhalten"), self.page_trainer_behavior)
        self.item_trainer_online_games = self.add_nav_item(self.sec_trainer, tr_ui("settings.nav_trainer_online_games", "🌐 Online-Partien"), self.page_trainer_online_games)

        # 4. CREATOR (Course Authoring)
        self.sec_creator = self.add_section_header(tr_ui("settings.sec_creator", "🛠️ CREATOR (Kurs-Editor)"))
        self.item_creator_identity = self.add_nav_item(self.sec_creator, tr_ui("settings.nav_creator_identity", "📋 Repertoire-Identität & Level"), self.page_cr_identity, is_creator=True)
        self.item_creator_alt_moves = self.add_nav_item(self.sec_creator, tr_ui("settings.nav_creator_alt_moves", "⚡ Analyse & Wartung (Task-Center)"), self.page_cr_alt_moves, is_creator=True)
        self.add_nav_item(self.sec_creator, tr_ui("settings.nav_creator_imex", "📥 Import & Export"), self.page_cr_imex, is_creator=True)
        self.add_nav_item(self.sec_creator, tr_ui("settings.nav_creator_backups", "⏮️ Backups & Wiederherstellung"), self.page_cr_backups, is_creator=True)
        self.add_nav_item(self.sec_creator, tr_ui("settings.nav_creator_tools", "🔧 Verschiedene Werkzeuge"), self.page_cr_tools, is_creator=True)
        self.add_nav_item(self.sec_creator, tr_ui("settings.nav_creator_diag", "🔍 Datenbank-Diagnose"), self.page_cr_diag, is_creator=True)
        self.item_creator_workspace = self.add_nav_item(self.sec_creator, tr_ui("settings.nav_creator_workspace", "🧱 Arbeitsbereich & Editor"), self.page_cr_workspace, is_creator=True)
        self.pages.setUpdatesEnabled(True)
        self.sidebar_tree.setUpdatesEnabled(True)
        self._fit_sidebar_width()

    def _fit_sidebar_width(self):
        """Sizes the sidebar once from bold nav label metrics so items do not elide across languages/DPIs."""
        if not hasattr(self, "sidebar_panel") or not hasattr(self, "sidebar_tree"):
            return
        bold_font = QFont(self.sidebar_tree.font())
        bold_font.setPixelSize(max(12, scale(13)))
        bold_font.setBold(True)
        fm = QFontMetrics(bold_font)
        max_w = 0
        root = self.sidebar_tree.invisibleRootItem()
        for i in range(root.childCount()):
            sec = root.child(i)
            for j in range(sec.childCount()):
                txt = sec.child(j).text(0)
                w = fm.horizontalAdvance(txt)
                if w > max_w:
                    max_w = w
        # Account for panel margins, tree indentation, item padding, selected border, and scrollbar
        needed_w = max_w + max(84, scale(96))
        target_w = max(scale(315), min(scale(390), needed_w))
        self.sidebar_panel.setFixedWidth(target_w)

    def add_section_header(self, text: str) -> QTreeWidgetItem:
        header = QTreeWidgetItem(self.sidebar_tree)
        header.setText(0, text)
        header.setFlags(Qt.ItemFlag.ItemIsEnabled)
        font = header.font(0)
        font.setBold(True)
        font.setPointSize(scale(9))
        header.setFont(0, font)
        header.setForeground(0, QBrush(QColor("#64748b")))
        header.setSizeHint(0, QSize(0, scale(32)))
        return header

    def add_nav_item(self, parent_header: QTreeWidgetItem, text: str, page_widget: QWidget, is_creator: bool = False) -> QTreeWidgetItem:
        if page_widget not in self.all_registered_pages:
            wrapped = self._wrap_page_if_needed(page_widget)
            idx = self.pages.addWidget(wrapped)
            self.all_registered_pages.append(page_widget)
        else:
            idx = self.pages.indexOf(page_widget)
        item = QTreeWidgetItem(parent_header)
        item.setText(0, text)
        item.setToolTip(0, text)
        item.setData(0, Qt.ItemDataRole.UserRole, idx)
        item.setData(0, Qt.ItemDataRole.UserRole + 1, is_creator)
        return item

    def on_tree_item_clicked(self, item: QTreeWidgetItem, column: int):
        idx = item.data(0, Qt.ItemDataRole.UserRole)
        if idx is not None:
            if self.main_scroll:
                self.main_scroll.verticalScrollBar().setValue(0)
            if hasattr(self, "txt_sidebar_search") and self.txt_sidebar_search.text().strip():
                self._scroll_active_page_to_search_match(self.txt_sidebar_search.text())
            self.pages.setCurrentIndex(idx)
            is_creator = item.data(0, Qt.ItemDataRole.UserRole + 1)
            is_maintenance = (idx == self.pages.indexOf(self.page_cr_maintenance))
            is_cr_workspace = (idx == self.pages.indexOf(self.page_cr_workspace))
            self.creator_header_bar.setVisible(bool(is_creator) and not is_maintenance and not is_cr_workspace)

            if is_maintenance:
                if hasattr(self, 'chk_m_transpos'):
                    self.chk_m_transpos.setChecked(False)
                if not self.maintenance_loaded:
                    self.maintenance_loaded = True
                    self.refresh_maintenance_table(start_stats_worker=True)
            elif is_creator and not is_maintenance and not is_cr_workspace:
                backend = self.ensure_backend_for_active_repo()
                active_name = getattr(backend, 'active_repo_name', None) if backend else None
                if getattr(self, '_creator_info_dirty', True) or getattr(self, '_loaded_creator_repo', None) != active_name:
                    self.refresh_creator_info()
                if hasattr(self, 'page_cr_backups') and idx == self.pages.indexOf(self.page_cr_backups):
                    if getattr(self, '_backups_dirty', True):
                        self.refresh_backups_list()
            elif hasattr(self, 'page_trainer_repos') and idx == self.pages.indexOf(self.page_trainer_repos):
                if getattr(self, '_trainer_cards_dirty', False):
                    self._trainer_cards_dirty = False
                    self.refresh_trainer_repertoire_cards()
                    if hasattr(self, 'update_trainer_card_selection_highlights'): self.update_trainer_card_selection_highlights()
            elif hasattr(self, 'page_keybindings') and idx == self.pages.indexOf(self.page_keybindings) and getattr(self, '_keybindings_dirty', False):
                self._keybindings_dirty = False; self._reload_keybindings_page()
            elif hasattr(self, 'page_trainer_online_games') and idx == self.pages.indexOf(self.page_trainer_online_games) and getattr(self, '_online_games_dirty', False):
                self._online_games_dirty = False; self.refresh_online_games_page()
            if self.main_scroll:
                self.main_scroll.verticalScrollBar().setValue(0)
            if hasattr(self, "txt_sidebar_search") and self.txt_sidebar_search.text().strip():
                self._scroll_active_page_to_search_match(self.txt_sidebar_search.text())
        else:
            item.setExpanded(not item.isExpanded())

    def navigate_to_storage(self):
        """Navigates directly to the Storage & Cloud Sync page and refreshes live status."""
        if hasattr(self, "sec_global"):
            self.sec_global.setExpanded(True)
        if hasattr(self, "item_storage") and self.item_storage is not None:
            was_built = self._is_page_built(getattr(self, "page_storage", None))
            self.sidebar_tree.setCurrentItem(self.item_storage)
            self.on_tree_item_clicked(self.item_storage, 0)
            if was_built and hasattr(self, "_refresh_cloud_storage_ui"):
                self._refresh_cloud_storage_ui()

    def navigate_to_online_games(self):
        """Navigates directly to Trainer -> Online Games and refreshes status."""
        if hasattr(self, "sec_trainer"):
            self.sec_trainer.setExpanded(True)
        if hasattr(self, "item_trainer_online_games") and self.item_trainer_online_games is not None:
            was_built = self._is_page_built(getattr(self, "page_trainer_online_games", None))
            self.sidebar_tree.setCurrentItem(self.item_trainer_online_games)
            self.on_tree_item_clicked(self.item_trainer_online_games, 0)
            if was_built and hasattr(self, "refresh_online_games_page"):
                self.refresh_online_games_page()

    def navigate_to_creator_workspace(self):
        """Navigates directly to Creator -> Workspace & Editor (tab visibility & spellcheck)."""
        if hasattr(self, "sec_creator"):
            self.sec_creator.setExpanded(True)
        if hasattr(self, "item_creator_workspace") and self.item_creator_workspace is not None:
            self.sidebar_tree.setCurrentItem(self.item_creator_workspace)
            self.on_tree_item_clicked(self.item_creator_workspace, 0)
            if hasattr(self, "sync_creator_tab_checkboxes"):
                self.sync_creator_tab_checkboxes()

    def navigate_initial_section(self, section: str, initial_page: Optional[str] = None):
        self.sec_global.setExpanded(True)
        self.sec_help.setExpanded(False)
        if section == "creator":
            self.sec_trainer.setExpanded(False)
            self.sec_creator.setExpanded(True)
            self.sidebar_tree.setCurrentItem(self.item_creator_identity)
            self.on_tree_item_clicked(self.item_creator_identity, 0)
        elif initial_page == "online_games" and hasattr(self, "item_trainer_online_games"):
            self.sec_creator.setExpanded(False)
            self.sec_trainer.setExpanded(True)
            self.sidebar_tree.setCurrentItem(self.item_trainer_online_games)
            self.on_tree_item_clicked(self.item_trainer_online_games, 0)
        else:
            self.sec_creator.setExpanded(False)
            self.sec_trainer.setExpanded(True)
            self.sidebar_tree.setCurrentItem(self.item_trainer_repos)
            self.on_tree_item_clicked(self.item_trainer_repos, 0)

    # ─── PAGE 1.1: Appearance & Sound (Global) ──────────────────────────────

    # ─── Cleanup ────────────────────────────────────────────────────────────

    def stop_all_workers(self):
        workers = [getattr(self, 'stats_loader', None), getattr(self, 'creator_stats_loader', None),
                   getattr(self, 'stats_worker', None), getattr(self, 'w_eng', None),
                   getattr(self, 'w_lich', None), getattr(self, 'm_thread', None),
                   getattr(self, 'update_worker', None), getattr(self, 'stockfish_update_worker', None),
                   getattr(self, '_book_export_thread', None), getattr(self, '_global_token_worker', None),
                   getattr(self, '_og_token_worker', None), getattr(self, '_og_verify_worker', None),
                   getattr(self, '_og_sync_worker', None)]
        for w in workers:
            if w and not (isinstance(w, sip.simplewrapper) and sip.isdeleted(w)) and w.isRunning():
                try: w.disconnect()
                except Exception: pass
                if hasattr(w, 'cancel'): w.cancel()
                if hasattr(w, 'stop'): w.stop()
                w.requestInterruption()
                if not w.wait(200):
                    try:
                        w.setParent(None)
                    except Exception:
                        pass
                    if w not in _detached_threads_keepalive:
                        _detached_threads_keepalive.append(w)
                        try:
                            w.finished.connect(lambda obj=w: _detached_threads_keepalive.remove(obj) if obj in _detached_threads_keepalive else None)
                        except Exception:
                            pass
                    
        if hasattr(self, "loading_timer") and self.loading_timer:
            try: self.loading_timer.stop()
            except Exception: pass

    def _release_owned_backend(self):
        if self._owned_backend:
            try:
                self._owned_backend.close()
            except Exception:
                pass
            self._owned_backend = None
        if getattr(self, "_parent_backend", None) is not None:
            self.backend = self._parent_backend

    def reject(self):
        self._flush_pending_description()
        if hasattr(self, "_handoff_og_sync_on_close"):
            self._handoff_og_sync_on_close()
        self.stop_all_workers()
        self._release_owned_backend()
        super().reject()

    def accept(self):
        self._flush_pending_description()
        if hasattr(self, "_handoff_og_sync_on_close"):
            self._handoff_og_sync_on_close()
        self.stop_all_workers()
        self._release_owned_backend()
        super().accept()

    def closeEvent(self, event):
        self._flush_pending_description()
        if hasattr(self, "_handoff_og_sync_on_close"):
            self._handoff_og_sync_on_close()
        self.stop_all_workers()
        self._release_owned_backend()
        super().closeEvent(event)
