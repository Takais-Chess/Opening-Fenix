import os
from typing import Dict, List, Optional
from PyQt6.QtWidgets import (
    QDialog, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QComboBox, 
    QPushButton, QFrame, QGraphicsDropShadowEffect, QMessageBox
)
from PyQt6.QtGui import QColor, QFont

from opening_fenix.gui.scaling import scale
from opening_fenix.gui.styles import COLORS, get_chevron_icon_path
from opening_fenix.core.translation import tr_ui
from opening_fenix.core.utils import get_repertoire_db_path
from opening_fenix.core.db.database import DatabaseManager
from opening_fenix.core.services.repertoire_core_service import get_repertoire_levels_fast
from opening_fenix.core.services.tree_navigation_service import TreeNavigationService
from opening_fenix.gui.native_close_filter import install_taskbar_close_filter, uninstall_taskbar_close_filter


def fetch_variation_structure_for_repo(repo_name: str, lang: Optional[str] = None) -> Dict[str, List[str]]:
    """Helper to fetch variation structure for any repertoire by name, optionally localized to lang."""
    db_path = get_repertoire_db_path(repo_name)
    if not os.path.exists(db_path):
        return {}
    db_manager = DatabaseManager(db_path, read_only=True)
    session = db_manager.get_session()
    try:
        nav = TreeNavigationService(session)
        return nav.get_variation_structure(lang=lang)
    except Exception:
        return {}
    finally:
        session.close()
        db_manager.close()


class OpenTrainingSetupDialog(QDialog):
    """
    Setup dialog presented when launching or configuring Freies Training (Open Training).
    Asks the user what they want to train: Repertoire, Level, and Variation.
    """
    def __init__(self, main_window, parent=None):
        parent_widget = parent if parent is not None else (main_window if isinstance(main_window, QWidget) else None)
        super().__init__(parent_widget)
        self.main_window = main_window
        self.repertoire_manager = main_window.repertoire_manager
        self.training_manager = main_window.training_manager

        self.setWindowTitle(tr_ui("open_training.dialog_title", "Freies Training"))
        self.setFixedWidth(scale(480))
        self._taskbar_filter = install_taskbar_close_filter(self)
        self.setStyleSheet(f"""
            QDialog {{
                background-color: {COLORS['beige']};
                border: 2px solid {COLORS['burnt_orange']};
                border-radius: {scale(12)}px;
            }}
            QLabel {{
                color: {COLORS['brown_text']};
                font-size: {scale(14)}px;
            }}
            QComboBox {{
                background-color: white;
                color: {COLORS['brown_text']};
                border: 1px solid rgba(0, 0, 0, 0.18);
                border-radius: {scale(8)}px;
                padding-left: {scale(10)}px;
                padding-right: {scale(28)}px;
                padding-top: {scale(6)}px;
                padding-bottom: {scale(6)}px;
                font-size: {scale(14)}px;
                font-weight: 500;
            }}
            QComboBox:hover {{
                background-color: #fafafa;
                border-color: rgba(0, 0, 0, 0.3);
            }}
            QComboBox::drop-down {{
                subcontrol-origin: padding;
                subcontrol-position: center right;
                width: {scale(24)}px;
                border: none;
                background: transparent;
            }}
            QComboBox::down-arrow {{
                image: url("{get_chevron_icon_path()}");
                width: {scale(11)}px;
                height: {scale(11)}px;
            }}
            QComboBox QAbstractItemView {{
                min-width: {scale(75)}px;
                background-color: white;
                color: {COLORS['brown_text']};
                selection-background-color: rgba(211, 84, 0, 0.15);
                selection-color: {COLORS['burnt_orange']};
                border: 1px solid rgba(0, 0, 0, 0.15);
                border-radius: {scale(8)}px;
                padding: {scale(4)}px;
                outline: none;
            }}
            QComboBox QAbstractItemView::item {{
                padding: {scale(6)}px {scale(10)}px;
                min-height: {scale(24)}px;
                color: {COLORS['brown_text']};
            }}
            QComboBox QAbstractItemView::item:selected {{
                background-color: rgba(211, 84, 0, 0.15);
                color: {COLORS['burnt_orange']};
                border-radius: {scale(4)}px;
            }}
        """)

        self.selected_repo = None
        self.selected_level = 999
        self.selected_variation = None

        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(18)

        # Header Title
        header_row = QHBoxLayout()
        lbl_header = QLabel(tr_ui("open_training.header", "🎯 Freies Training Setup"))
        font_header = QFont()
        font_header.setPointSize(scale(18))
        font_header.setBold(True)
        lbl_header.setFont(font_header)
        lbl_header.setStyleSheet(f"color: {COLORS['burnt_orange']};")
        header_row.addWidget(lbl_header)
        header_row.addStretch()
        from opening_fenix.gui.dialogs.help_dialog import create_help_topic_button
        self.btn_help = create_help_topic_button("training_modes", parent=self, size=26)
        header_row.addWidget(self.btn_help)
        layout.addLayout(header_row)

        # Subtitle prompt
        lbl_prompt = QLabel(tr_ui("open_training.prompt", "Was möchtest du trainieren?"))
        font_prompt = QFont()
        font_prompt.setPointSize(scale(13))
        font_prompt.setBold(True)
        lbl_prompt.setFont(font_prompt)
        layout.addWidget(lbl_prompt)

        # Divider line
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        line.setStyleSheet("background-color: #d1c7bd;")
        layout.addWidget(line)

        # 1. Repertoire Selection
        lbl_repo = QLabel(tr_ui("open_training.lbl_repertoire", "Repertoire:"))
        lbl_repo.setStyleSheet("font-weight: bold;")
        layout.addWidget(lbl_repo)

        self.combo_repo = QComboBox()
        layout.addWidget(self.combo_repo)

        # 2. Level Selection
        lbl_level = QLabel(tr_ui("open_training.lbl_level", "Level:"))
        lbl_level.setStyleSheet("font-weight: bold;")
        layout.addWidget(lbl_level)

        self.combo_level = QComboBox()
        layout.addWidget(self.combo_level)

        # 3. Variation Selection
        lbl_var = QLabel(tr_ui("open_training.lbl_variation", "Variante:"))
        lbl_var.setStyleSheet("font-weight: bold;")
        layout.addWidget(lbl_var)

        self.combo_variation = QComboBox()
        layout.addWidget(self.combo_variation)

        # 4. Comment Language Selection
        lbl_comment_lang = QLabel(tr_ui("open_training.lbl_comment_lang", "Kommentarsprache:"))
        lbl_comment_lang.setStyleSheet("font-weight: bold;")
        layout.addWidget(lbl_comment_lang)

        self.combo_comment_lang = QComboBox()
        self.combo_comment_lang.addItem(tr_ui("open_training.comment_lang_auto", "Automatisch (Programmsprache)"), "auto")
        self.combo_comment_lang.addItem(tr_ui("open_training.comment_lang_all", "Alle"), "all")
        self.combo_comment_lang.addItem(tr_ui("open_training.comment_lang_en", "Englisch (EN)"), "en")
        self.combo_comment_lang.addItem(tr_ui("open_training.comment_lang_de", "Deutsch (DE)"), "de")

        curr_comment_lang = self.training_manager.get_setting("comment_language") or "auto" if self.training_manager else "auto"
        idx_clang = self.combo_comment_lang.findData(curr_comment_lang)
        if idx_clang != -1:
            self.combo_comment_lang.setCurrentIndex(idx_clang)

        layout.addWidget(self.combo_comment_lang)

        # Populate Repertoires
        all_repos = self.repertoire_manager.get_all_repertoires() if self.repertoire_manager else []
        if not all_repos:
            self.combo_repo.addItem(tr_ui("open_training.no_repos_item", "(Keine Repertoires)"), None)
            self.combo_repo.setEnabled(False)
            self.combo_level.setEnabled(False)
            self.combo_variation.setEnabled(False)
            self.combo_comment_lang.setEnabled(False)
        else:
            for repo_name in all_repos:
                self.combo_repo.addItem(repo_name, repo_name)
            
            # Pre-select active repertoire if valid
            active = self.repertoire_manager.active_repertoire_name
            if active in all_repos:
                idx = self.combo_repo.findData(active)
                if idx != -1:
                    self.combo_repo.setCurrentIndex(idx)

        # Connect repertoire change to update level & variation dropdowns
        self.combo_repo.currentIndexChanged.connect(self._on_repo_changed)
        self.combo_level.currentIndexChanged.connect(self._on_level_changed)
        self.combo_comment_lang.currentIndexChanged.connect(self._on_comment_lang_changed)

        # Initial populate of level and variation for selected repo
        self._on_repo_changed()

        # Action Buttons Layout
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(12)

        self.btn_cancel = QPushButton(tr_ui("open_training.btn_cancel", "Abbrechen"))
        self.btn_cancel.setStyleSheet(f"""
            QPushButton {{
                background-color: #e0e0e0;
                color: #333333;
                border: none;
                border-radius: {scale(8)}px;
                padding: {scale(10)}px {scale(16)}px;
                font-weight: bold;
                font-size: {scale(14)}px;
            }}
            QPushButton:hover {{
                background-color: #d0d0d0;
            }}
        """)
        self.btn_cancel.clicked.connect(self.reject)

        self.btn_start = QPushButton(tr_ui("open_training.btn_start", "🚀 Training starten"))
        self.btn_start.setStyleSheet(f"""
            QPushButton {{
                background-color: {COLORS['burnt_orange']};
                color: white;
                border: none;
                border-radius: {scale(8)}px;
                padding: {scale(10)}px {scale(20)}px;
                font-weight: bold;
                font-size: {scale(14)}px;
            }}
            QPushButton:hover {{
                background-color: #e67e22;
            }}
        """)
        self.btn_start.clicked.connect(self._on_start_clicked)

        btn_layout.addWidget(self.btn_cancel)
        btn_layout.addWidget(self.btn_start)

        layout.addSpacing(10)
        layout.addLayout(btn_layout)

        # Shadow effect
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(20)
        shadow.setColor(QColor(0, 0, 0, 80))
        shadow.setOffset(0, 8)
        self.setGraphicsEffect(shadow)

    def _get_target_variation_language(self) -> Optional[str]:
        curr_comment_lang = self.combo_comment_lang.currentData() or "auto"
        if curr_comment_lang == "auto":
            repo_name = self.combo_repo.currentData() if hasattr(self, 'combo_repo') else None
            level = self.combo_level.currentData() if hasattr(self, 'combo_level') else None
            if hasattr(self, 'main_window') and hasattr(self.main_window, 'get_effective_comment_language'):
                try:
                    return self.main_window.get_effective_comment_language(repo_name=repo_name, level=level)
                except TypeError:
                    return self.main_window.get_effective_comment_language(repo_name=repo_name)
            return "de"
        return curr_comment_lang

    def _update_variations_dropdown(self, repo_name: str):
        if not repo_name:
            self.combo_variation.clear()
            return

        prev_selected = self.combo_variation.currentData()
        self.combo_variation.blockSignals(True)
        self.combo_variation.clear()

        self.combo_variation.addItem(tr_ui("open_training.all_variations", "Alle Varianten"), None)

        target_lang = self._get_target_variation_language()
        active_repo = getattr(self.repertoire_manager, "active_repertoire_name", None)
        active_sess = getattr(self.repertoire_manager, "session", None)
        if repo_name == active_repo and active_sess is not None:
            try:
                structure = TreeNavigationService(active_sess).get_variation_structure(lang=target_lang)
            except Exception:
                structure = fetch_variation_structure_for_repo(repo_name, lang=target_lang)
        else:
            structure = fetch_variation_structure_for_repo(repo_name, lang=target_lang)
        for v1, v2_list in structure.items():
            self.combo_variation.addItem(v1, v1)
            if v2_list:
                for v2 in v2_list:
                    self.combo_variation.addItem(f"  └ {v2}", v2)

        # Restore previous selection or active variation filter if applicable
        target_select = prev_selected or (self.main_window.active_variation_filter if (hasattr(self, 'main_window') and repo_name == self.repertoire_manager.active_repertoire_name) else None)
        if target_select:
            idx_var = self.combo_variation.findData(target_select)
            if idx_var != -1:
                self.combo_variation.setCurrentIndex(idx_var)
            else:
                self.combo_variation.setCurrentIndex(0)
        else:
            self.combo_variation.setCurrentIndex(0)

        self.combo_variation.blockSignals(False)

    def _on_level_changed(self):
        if (self.combo_comment_lang.currentData() or "auto") == "auto":
            repo_name = self.combo_repo.currentData()
            if repo_name:
                self._update_variations_dropdown(repo_name)

    def _on_comment_lang_changed(self):
        repo_name = self.combo_repo.currentData()
        if repo_name:
            self._update_variations_dropdown(repo_name)

    def _on_repo_changed(self):
        repo_name = self.combo_repo.currentData()
        if not repo_name:
            self.combo_level.clear()
            self.combo_variation.clear()
            return

        # 1. Update Levels dropdown
        self.combo_level.blockSignals(True)
        self.combo_level.clear()

        # Add "All Levels" option
        self.combo_level.addItem(tr_ui("open_training.all_levels", "Alle Level (1 - Max)"), 999)

        try:
            levels = get_repertoire_levels_fast(repo_name)
            for lvl in levels:
                lbl = f"Level {lvl['order']}: {lvl['name']}" if lvl['name'] else f"Level {lvl['order']}"
                self.combo_level.addItem(lbl, lvl['order'])
        except Exception:
            pass

        # Pre-select currently active level if possible
        curr_lvl = self.training_manager.get_active_level(repo_name)
        idx_lvl = self.combo_level.findData(curr_lvl)
        if idx_lvl != -1:
            self.combo_level.setCurrentIndex(idx_lvl)
        else:
            self.combo_level.setCurrentIndex(0)

        self.combo_level.blockSignals(False)

        # 2. Update Variations dropdown
        self._update_variations_dropdown(repo_name)

        # 3. Update Comment Language dropdown
        from opening_fenix.core.services.repertoire_core_service import get_repertoire_comment_languages_fast
        from opening_fenix.core.utils import get_lang_display_label
        available_langs = get_repertoire_comment_languages_fast(repo_name)
        curr_comment_lang = "auto"
        if self.training_manager and hasattr(self.training_manager, 'get_comment_language'):
            curr_comment_lang = self.training_manager.get_comment_language(repo_name) or "auto"
        if curr_comment_lang == "auto" and self.training_manager:
            curr_comment_lang = self.training_manager.get_setting("comment_language") or "auto"

        self.combo_comment_lang.blockSignals(True)
        self.combo_comment_lang.clear()

        if not available_langs:
            self.combo_comment_lang.addItem(tr_ui("open_training.no_comments", "Keine Kommentare"), "auto")
            self.combo_comment_lang.setEnabled(False)
        else:
            self.combo_comment_lang.setEnabled(True)
            self.combo_comment_lang.addItem(tr_ui("open_training.comment_lang_auto", "Automatisch (Programmsprache)"), "auto")
            if len(available_langs) > 1 or curr_comment_lang == "all":
                self.combo_comment_lang.addItem(tr_ui("open_training.comment_lang_all", "Alle"), "all")
            for lang_code in available_langs:
                code_lower = lang_code.lower()
                if code_lower == "de":
                    lbl = tr_ui("open_training.comment_lang_de", "Deutsch (DE)")
                elif code_lower == "en":
                    lbl = tr_ui("open_training.comment_lang_en", "Englisch (EN)")
                else:
                    lbl = f"{get_lang_display_label(code_lower)} ({code_lower.upper()})"
                self.combo_comment_lang.addItem(lbl, code_lower)

        idx_clang = self.combo_comment_lang.findData(curr_comment_lang)
        if idx_clang != -1:
            self.combo_comment_lang.setCurrentIndex(idx_clang)
        else:
            self.combo_comment_lang.setCurrentIndex(0)
        self.combo_comment_lang.blockSignals(False)

    def _on_start_clicked(self):
        repo_name = self.combo_repo.currentData()
        if not repo_name:
            QMessageBox.warning(
                self, 
                tr_ui("open_training.no_repo_title", "Kein Repertoire"), 
                tr_ui("open_training.no_repo_msg", "Bitte erstelle oder importiere erst ein Repertoire.")
            )
            return

        self.selected_repo = repo_name
        self.selected_level = self.combo_level.currentData() if self.combo_level.currentData() is not None else 999
        self.selected_variation = self.combo_variation.currentData()
        self.selected_comment_lang = self.combo_comment_lang.currentData() or "auto"
        if self.training_manager:
            self.training_manager.set_setting("comment_language", self.selected_comment_lang)
            if hasattr(self.training_manager, 'set_comment_language') and self.selected_repo:
                self.training_manager.set_comment_language(self.selected_comment_lang, self.selected_repo)
        uninstall_taskbar_close_filter(self._taskbar_filter)
        self._taskbar_filter = None
        self.accept()

    def reject(self):
        uninstall_taskbar_close_filter(self._taskbar_filter)
        self._taskbar_filter = None
        super().reject()

    def closeEvent(self, event):
        uninstall_taskbar_close_filter(self._taskbar_filter)
        self._taskbar_filter = None
        super().closeEvent(event)

    def get_selections(self):
        return self.selected_repo, self.selected_level, self.selected_variation, getattr(self, 'selected_comment_lang', 'auto')
