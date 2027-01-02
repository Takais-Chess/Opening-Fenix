import os
import json
from PyQt6.QtWidgets import (
    QApplication, QDialog, QVBoxLayout, QLabel, QPushButton, QFrame, QLineEdit, QMessageBox,
    QHBoxLayout, QCheckBox, QScrollArea, QWidget, QGridLayout, QMenu,
    QButtonGroup, QSizePolicy
)
from PyQt6.QtGui import QPixmap, QAction, QFontMetrics
from PyQt6.QtCore import Qt, QSize, QTimer, pyqtSignal

from opening_fenix.core.utils import get_base_path, get_user_dir, is_free_training_profile
# Import centralized styles
from opening_fenix.gui.styles import get_login_dialog_style, COLORS, set_consistent_icon, get_tooltip_style, is_dark_mode
from opening_fenix.gui.scaling import scale
from opening_fenix.gui.display_utils import start_window_system_move
from opening_fenix.core.translation import tr_ui
from opening_fenix.gui.native_close_filter import install_taskbar_close_filter, uninstall_taskbar_close_filter


_LOGO_PIXMAP_CACHE: dict = {}


class RepertoireButton(QPushButton):
    _STYLE_CACHE: dict = {}

    def __init__(self, name, parent=None):
        super().__init__(name, parent)
        self.repo_name = name
        self.setToolTip(name)
        self.setCheckable(True)
        self.setChecked(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(scale(50))
        self.setMinimumWidth(scale(180))
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.update_style()

        self.toggled.connect(self.update_style)

    def _update_elided_text(self):
        prefix = "✓  " if self.isChecked() else ""
        if self.width() < self.minimumWidth():
            self.setText(f"{prefix}{self.repo_name}")
            return
        fm = QFontMetrics(self.font())
        prefix_w = fm.horizontalAdvance(prefix)
        avail = max(scale(40), self.width() - prefix_w - scale(24))
        elided = fm.elidedText(self.repo_name, Qt.TextElideMode.ElideRight, avail)
        self.setText(f"{prefix}{elided}")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_elided_text()

    def update_style(self):
        checked = self.isChecked()
        key = (checked, scale(12), scale(13), scale(2), scale(10))
        style = RepertoireButton._STYLE_CACHE.get(key)
        if style is None:
            if checked:
                style = f"""
                QPushButton {{
                    background-color: #fde8d3;
                    color: #9a3412;
                    border: 2px solid {COLORS['burnt_orange']};
                    border-radius: {scale(12)}px;
                    font-size: {scale(13)}px;
                    font-weight: bold;
                    padding: {scale(2)}px {scale(10)}px;
                }}
                QPushButton:hover {{
                    background-color: #fbdcc0;
                }}
                {get_tooltip_style()}
            """
            else:
                style = f"""
                QPushButton {{
                    background-color: rgba(255, 255, 255, 0.48);
                    color: {COLORS['brown_text']};
                    border: 1px solid rgba(62, 39, 35, 0.16);
                    border-radius: {scale(12)}px;
                    font-size: {scale(13)}px;
                    font-weight: bold;
                    padding: {scale(2)}px {scale(10)}px;
                }}

                QPushButton:hover {{
                    background-color: rgba(255, 255, 255, 0.78);
                    border: 1px solid rgba(211, 84, 0, 0.45);
                }}
                {get_tooltip_style()}
            """
            RepertoireButton._STYLE_CACHE[key] = style
        self.setStyleSheet(style)
        self._update_elided_text()

class RepertoireSelectionDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        set_consistent_icon(self)
        self.setWindowTitle(tr_ui("login.repertoire_selection_title", "Repertoires wählen"))
        self.setMinimumSize(scale(800), scale(640))
        self.selected_repos = []
        self.selected_language = None

        self.repo_buttons = []
        self.empty_repos_label = None
        
        # Reuse Login Style for consistency
        self.setStyleSheet(get_login_dialog_style())
        self._taskbar_filter = install_taskbar_close_filter(self)
        
        
        layout = QVBoxLayout(self)
        layout.setContentsMargins(scale(30), scale(30), scale(30), scale(30))

        
        lbl_title = QLabel(tr_ui("login.repertoire_selection_title", "Repertoires wählen"))
        lbl_title.setObjectName("LoginTitle")
        lbl_title.setStyleSheet(f"font-size: {scale(24)}px;")
        layout.addWidget(lbl_title)

        
        lbl_sub = QLabel(tr_ui("login.repertoire_selection_subtitle", "Wähle die Repertoires für dein neues Profil:"))
        lbl_sub.setObjectName("LoginSubtitle")
        layout.addWidget(lbl_sub)
        
        layout.addSpacing(scale(20))


        # Scroll Area for Buttons
        self.scroll_area = QScrollArea()
        self.scroll_area.setObjectName("RepoScrollArea")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setStyleSheet("""
            QScrollArea#RepoScrollArea {
                background: transparent;
                border: none;
            }
            QScrollArea#RepoScrollArea > QWidget > QWidget {
                background: transparent;
            }
        """)
        
        self.scroll_widget = QWidget()
        self.scroll_widget.setObjectName("RepoScrollWidget")
        self.scroll_widget.setStyleSheet("#RepoScrollWidget { background: transparent; }")
        self.grid_layout = QGridLayout(self.scroll_widget)
        self.grid_layout.setContentsMargins(0, 0, scale(4), scale(8))
        self.grid_layout.setSpacing(scale(15))
        self.grid_layout.setColumnStretch(0, 1)
        self.grid_layout.setColumnStretch(1, 1)

        self._populate_repertoires()
        self.scroll_area.setWidget(self.scroll_widget)
        layout.addWidget(self.scroll_area)

        layout.addSpacing(scale(10))
        self.btn_create_empty_repo = QPushButton(
            "+  " + tr_ui("login.btn_create_empty_repo", "Neues leeres Repertoire erstellen")
        )
        self.btn_create_empty_repo.setObjectName("CreateEmptyRepoBtn")
        self.btn_create_empty_repo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_create_empty_repo.setFixedHeight(scale(42))
        self.btn_create_empty_repo.setStyleSheet(f"""
            QPushButton#CreateEmptyRepoBtn {{
                background-color: rgba(255, 255, 255, 0.55);
                color: #9a3412;
                border: 1.5px dashed {COLORS['burnt_orange']};
                border-radius: {scale(10)}px;
                font-size: {scale(14)}px;
                font-weight: bold;
                padding: 0 {scale(16)}px;
            }}
            QPushButton#CreateEmptyRepoBtn:hover {{
                background-color: #fde8d3;
                border: 1.5px solid {COLORS['burnt_orange']};
            }}
            QPushButton#CreateEmptyRepoBtn:pressed {{
                background-color: #fbdcc0;
            }}
        """)
        self.btn_create_empty_repo.clicked.connect(self.create_empty_repertoire_dialog)
        layout.addWidget(self.btn_create_empty_repo)
        layout.addSpacing(scale(12))

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFixedHeight(1)
        sep.setStyleSheet("background-color: rgba(62, 39, 35, 0.14); border: none; max-height: 1px;")
        layout.addWidget(sep)
        layout.addSpacing(scale(14))

        # Notation Language Selection
        lang_layout = QHBoxLayout()
        lbl_lang = QLabel(tr_ui("login.notation_language", "Notationssprache:"))
        lbl_lang.setStyleSheet(f"font-size: {scale(16)}px; color: {COLORS['brown_text']}; font-weight: bold;")
        
        self.lang_group = QButtonGroup(self)
        btn_en = QPushButton("English (EN)")
        btn_en.setObjectName("LangBtn_en")
        btn_de = QPushButton("Deutsch (DE)")
        btn_de.setObjectName("LangBtn_de")
        
        for btn, code in [(btn_en, "en"), (btn_de, "de")]:
            btn.setCheckable(True)
            btn.setProperty("lang_code", code)
            btn.setFixedHeight(scale(50))
            btn.setMinimumWidth(scale(140))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            
            # Soft tinted selection + accent border to match RepertoireButton
            style = f"""
                QPushButton {{
                    background-color: rgba(255, 255, 255, 0.48);
                    color: {COLORS['brown_text']};
                    border: 1px solid rgba(62, 39, 35, 0.16);
                    border-radius: {scale(12)}px;
                    font-size: {scale(16)}px;
                    font-weight: bold;
                    padding: {scale(2)}px {scale(15)}px;
                }}
                QPushButton:checked {{
                    background-color: #fde8d3;
                    color: #9a3412;
                    border: 2px solid {COLORS['burnt_orange']};
                }}
                QPushButton:checked:hover {{
                    background-color: #fbdcc0;
                }}
                QPushButton:hover:!checked {{
                    background-color: rgba(255, 255, 255, 0.78);
                    border: 1px solid rgba(211, 84, 0, 0.45);
                }}
            """
            btn.setStyleSheet(style)
            self.lang_group.addButton(btn)
            lang_layout.addWidget(btn)

        from opening_fenix.core.translation import translator
        default_lang = "de" if getattr(translator, "current_lang", None) == "de" else "en"
        (btn_de if default_lang == "de" else btn_en).setChecked(True)

        self.lang_group.buttonClicked.connect(self.validate_selection)
        
        lang_layout.insertWidget(0, lbl_lang)
        lang_layout.addStretch()
        layout.addLayout(lang_layout)
        
        layout.addSpacing(scale(14))

        self.lbl_selection_hint = QLabel(
            tr_ui("login.select_at_least_one_hint", "Bitte mindestens 1 Repertoire auswählen.")
        )
        self.lbl_selection_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_selection_hint.setStyleSheet(
            f"color: #8d6e63; font-size: {scale(12)}px; font-weight: 600; background: transparent;"
        )
        layout.addWidget(self.lbl_selection_hint)
        layout.addSpacing(scale(6))

        self.btn_ok = QPushButton("✔  " + tr_ui("login.create", "Profil erstellen"))
        self.btn_ok.setObjectName("PrimaryAction")
        self.btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ok.setFixedHeight(scale(48))
        self.btn_ok.setStyleSheet(f"""
            QPushButton#PrimaryAction {{
                background-color: {COLORS['burnt_orange']};
                color: white;
                border: none;
                border-radius: {scale(12)}px;
                font-size: {scale(15)}px;
                font-weight: bold;
            }}
            QPushButton#PrimaryAction:hover {{
                background-color: #e67e22;
            }}
            QPushButton#PrimaryAction:pressed {{
                background-color: #ba4a00;
            }}
            QPushButton#PrimaryAction:disabled {{
                background-color: {'#2c323e' if is_dark_mode() else 'rgba(121, 85, 72, 0.25)'};
                color: {'#94a3b8' if is_dark_mode() else 'rgba(62, 39, 35, 0.45)'};
            }}
        """)
        self.btn_ok.setEnabled(False)
        self.btn_ok.clicked.connect(self.on_accept)
        layout.addWidget(self.btn_ok)
        self.validate_selection()

    def _populate_repertoires(self, auto_select_names=None):
        """Populates or refreshes the repertoire grid while preserving checked selections."""
        checked_names = {btn.repo_name for btn in self.repo_buttons if btn.isChecked()}
        if auto_select_names:
            checked_names.update(auto_select_names)

        for r in range(self.grid_layout.rowCount()):
            self.grid_layout.setRowStretch(r, 0)

        while self.grid_layout.count():
            item = self.grid_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        self.repo_buttons = []
        self.empty_repos_label = None

        from opening_fenix.core.services.repertoire_core_service import RepertoireService
        repo_names = RepertoireService().get_all_repertoires()

        if not repo_names:
            self.empty_repos_label = QLabel(
                tr_ui(
                    "login.no_repertoires_hint",
                    "Noch keine Repertoires vorhanden.\nErstelle unten ein neues leeres Repertoire, um dein Profil anzulegen.",
                )
            )
            self.empty_repos_label.setObjectName("EmptyReposHint")
            self.empty_repos_label.setWordWrap(True)
            self.empty_repos_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.empty_repos_label.setStyleSheet(
                f"color: #795548; font-size: {scale(14)}px; padding: {scale(24)}px; background: transparent;"
            )
            self.grid_layout.addWidget(self.empty_repos_label, 0, 0, 1, 2, Qt.AlignmentFlag.AlignCenter)
            self.grid_layout.setRowStretch(1, 1)
            self.validate_selection()
            return

        row, col = 0, 0
        for name in sorted(repo_names):
            btn = RepertoireButton(name)
            if name in checked_names:
                btn.setChecked(True)
            btn.toggled.connect(self.validate_selection)
            self.repo_buttons.append(btn)
            self.grid_layout.addWidget(btn, row, col)
            col += 1
            if col > 1:
                col = 0
                row += 1

        self.grid_layout.setRowStretch(self.grid_layout.rowCount(), 1)
        self.validate_selection()

    def create_empty_repertoire_dialog(self):
        """Prompts to create a new empty repertoire, initializes it, and selects it automatically."""
        from opening_fenix.creator.repo_selection_dialog import NewRepertoireDialog
        from opening_fenix.core.services.repertoire_core_service import create_empty_repertoire

        dlg = NewRepertoireDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None

        name, color = dlg.get_data()
        try:
            created = create_empty_repertoire(name, color)
        except FileExistsError:
            QMessageBox.warning(
                self,
                tr_ui("login.empty_repo_exists_title", "Repertoire existiert bereits"),
                tr_ui(
                    "login.empty_repo_exists_msg",
                    "Ein Repertoire mit dem Namen '{name}' existiert bereits. Bitte wähle einen anderen Namen.",
                    name=name,
                ),
            )
            return None
        except ValueError:
            QMessageBox.warning(
                self,
                tr_ui("creator.new_repo_invalid_name_title", "Ungültiger Name"),
                tr_ui(
                    "login.empty_repo_invalid_name_msg",
                    "Der Repertoire-Name ist ungültig oder reserviert. Bitte wähle einen anderen Namen.",
                ),
            )
            return None
        except Exception as e:
            QMessageBox.critical(self, tr_ui("common.error", "Fehler"), str(e))
            return None

        self._populate_repertoires(auto_select_names={created})
        return created

    def flash_widget(self, widget):
        """Creates a bold red flash effect to draw attention."""
        original_style = widget.styleSheet()
        obj_name = widget.objectName()
        class_name = widget.metaObject().className()
        
        # Use selector if objectName exists, otherwise fallback to class name
        selector = f"#{obj_name}" if obj_name else class_name
        
        # Flash: Bold red border using !important to override existing styles
        flash_style = original_style + f" {selector} {{ border: 4px solid #e74c3c !important; }}"
        widget.setStyleSheet(flash_style)
        
        # Reset after a short delay (slightly longer for visibility)
        QTimer.singleShot(800, lambda: widget.setStyleSheet(original_style))

    def validate_selection(self):
        """Enables Confirm only when at least one repertoire and a notation language are selected."""
        has_repo = any(btn.isChecked() for btn in self.repo_buttons)
        has_lang = hasattr(self, "lang_group") and self.lang_group.checkedButton() is not None
        if hasattr(self, "btn_ok"):
            self.btn_ok.setEnabled(has_repo and has_lang)
        if hasattr(self, "lbl_selection_hint"):
            self.lbl_selection_hint.setVisible(not has_repo)

    def on_accept(self):
        selected_repos = []
        for btn in self.repo_buttons:
            if btn.isChecked():
                selected_repos.append(btn.repo_name)
        
        checked_lang = self.lang_group.checkedButton()
        
        # VALIDATION
        has_error = False
        if not selected_repos:
            # Flash the scroll area or buttons
            self.flash_widget(self.scroll_area)
            if not self.repo_buttons:
                self.flash_widget(self.btn_create_empty_repo)
            has_error = True
            
        if not checked_lang:
            # Flash the language buttons (we'll find the buttons in the group)
            for btn in self.lang_group.buttons():
                self.flash_widget(btn)
            has_error = True
            
        if has_error:
            return

        self.selected_repos = selected_repos
        self.selected_language = checked_lang.property("lang_code")
        self.accept()

    def closeEvent(self, event):
        uninstall_taskbar_close_filter(self._taskbar_filter)
        self._taskbar_filter = None
        super().closeEvent(event)

    def reject(self):
        uninstall_taskbar_close_filter(self._taskbar_filter)
        self._taskbar_filter = None
        super().reject()

    def accept(self):
        uninstall_taskbar_close_filter(self._taskbar_filter)
        self._taskbar_filter = None
        super().accept()

class ProfileGridButton(QPushButton):
    """Compact button for profile grid with centered text."""
    def __init__(self, name, parent=None):
        super().__init__(name, parent)
        self.profile_name = name
        self.setProperty("class", "ProfileGridButton")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(scale(50))
        self.setToolTip(name)


class LoginDialog(QDialog):
    profile_selected = pyqtSignal(str)
    
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Opening Fenix - Login")
        set_consistent_icon(self)
        self.setMinimumSize(scale(700), scale(520))
        self.selected_profile = None
        self.login_in_progress = False

        self.open_creator_requested = False
        self._auto_create_checked = False
        self._drag_start_pos = None
        self._drag_offset = None
        self._is_dragging = False

        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setStyleSheet(get_login_dialog_style())
        self._taskbar_filter = install_taskbar_close_filter(self)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(scale(30), scale(30), scale(30), scale(30))
        layout.setSpacing(0)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # Top bar for language switcher
        top_bar = QHBoxLayout()
        top_bar.setContentsMargins(0, 0, 0, 0)
        top_bar.addStretch()

        from opening_fenix.gui.dialogs.help_dialog import create_help_topic_button
        self.btn_help = create_help_topic_button("profiles_repertoires", parent=self, size=26)
        top_bar.addWidget(self.btn_help)
        
        from opening_fenix.core.translation import translator
        current_lang = translator.current_lang
        
        self.btn_lang_de = QPushButton("DE")
        self.btn_lang_de.setObjectName("LangBtn_DE")
        self.btn_lang_de.setCheckable(True)
        self.btn_lang_de.setChecked(current_lang == "de")
        self.btn_lang_de.setCursor(Qt.CursorShape.PointingHandCursor)
        
        self.btn_lang_en = QPushButton("EN")
        self.btn_lang_en.setObjectName("LangBtn_EN")
        self.btn_lang_en.setCheckable(True)
        self.btn_lang_en.setChecked(current_lang == "en")
        self.btn_lang_en.setCursor(Qt.CursorShape.PointingHandCursor)
        
        self.lang_group = QButtonGroup(self)
        self.lang_group.addButton(self.btn_lang_de)
        self.lang_group.addButton(self.btn_lang_en)
        
        self.btn_lang_de.clicked.connect(lambda: self.change_language("de"))
        self.btn_lang_en.clicked.connect(lambda: self.change_language("en"))
        
        top_bar.addWidget(self.btn_lang_de)
        top_bar.addWidget(self.btn_lang_en)
        top_bar.addSpacing(scale(10))

        self.btn_close = QPushButton("✕")
        self.btn_close.setObjectName("LoginCloseButton")
        self.btn_close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.setFixedSize(scale(32), scale(28))
        self.btn_close.setToolTip(tr_ui("common.close", "Schließen"))
        self.btn_close.setStyleSheet(f"""
            QPushButton#LoginCloseButton {{
                border: none;
                background: transparent;
                color: {COLORS['brown_text']};
                font-size: {scale(14)}px;
                font-weight: bold;
                border-radius: {scale(6)}px;
                padding: 0px;
            }}
            QPushButton#LoginCloseButton:hover {{
                background-color: {COLORS['burnt_orange']};
                color: white;
            }}
        """)
        self.btn_close.clicked.connect(self.reject)
        top_bar.addWidget(self.btn_close)
        layout.addLayout(top_bar)
        layout.addSpacing(scale(5))

        # Header Section (Tightened)
        header_layout = QVBoxLayout()
        header_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header_layout.setSpacing(scale(5))


        logo_label = QLabel()
        logo_path = os.path.join(get_base_path(), "assets", "Logo", "Logo.png")
        logo_w = scale(80)
        cached_logo = _LOGO_PIXMAP_CACHE.get((logo_path, logo_w))
        if cached_logo is not None and not cached_logo.isNull():
            logo_label.setPixmap(cached_logo)
        elif os.path.exists(logo_path):
            pixmap = QPixmap(logo_path)
            scaled_logo = pixmap.scaledToWidth(logo_w, Qt.TransformationMode.SmoothTransformation)
            _LOGO_PIXMAP_CACHE[(logo_path, logo_w)] = scaled_logo
            logo_label.setPixmap(scaled_logo)
        logo_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        header_layout.addWidget(logo_label)

        self.title_label = QLabel(tr_ui("login.title", "OPENING FENIX"))
        self.title_label.setObjectName("LoginTitle")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header_layout.addWidget(self.title_label)

        self.subtitle_label = QLabel(tr_ui("login.subtitle", "Wer trainiert heute?"))
        self.subtitle_label.setObjectName("LoginSubtitle")
        self.subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header_layout.addWidget(self.subtitle_label)

        layout.addLayout(header_layout)
        layout.addSpacing(scale(25))


        # Profile Grid Container
        self.grid_container = QFrame()
        self.grid_container.setObjectName("ProfileGridContainer")
        grid_container_layout = QVBoxLayout(self.grid_container)
        grid_container_layout.setContentsMargins(scale(20), scale(20), scale(20), scale(20))


        # Scroll Area for the Grid
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        
        self.scroll_content = QWidget()
        self.scroll_content.setObjectName("ProfileScrollContent")
        self.scroll_content.setStyleSheet("#ProfileScrollContent { background: transparent; }")
        self.profile_grid = QGridLayout(self.scroll_content)
        self.profile_grid.setSpacing(scale(15))
        self.profile_grid.setContentsMargins(0, 0, scale(12), scale(4))

        
        self.scroll_area.setWidget(self.scroll_content)
        grid_container_layout.addWidget(self.scroll_area)
        
        layout.addWidget(self.grid_container, 1)

        layout.addSpacing(scale(10))

        # Checkbox for automatic login + Quick Cloud Sync button
        meta_row = QHBoxLayout()
        meta_row.setSpacing(scale(10))
        self.chk_auto_login = QCheckBox(tr_ui("login.auto_login_checkbox", "Beim nächsten Start dieses Profil wieder verwenden"))
        self.chk_auto_login.setObjectName("AutoLoginCheckbox")
        self.chk_auto_login.setCursor(Qt.CursorShape.PointingHandCursor)
        meta_row.addWidget(self.chk_auto_login, 1)

        self.btn_cloud_sync = QPushButton()
        self.btn_cloud_sync.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cloud_sync.setFixedHeight(scale(32))
        self.btn_cloud_sync.clicked.connect(self.handle_cloud_sync_click)
        meta_row.addWidget(self.btn_cloud_sync)
        layout.addLayout(meta_row)
        self._refresh_cloud_sync_button()

        layout.addSpacing(scale(15))

        # Buttons in a horizontal layout at the bottom
        bottom_button_layout = QHBoxLayout()
        bottom_button_layout.setSpacing(scale(15))

        
        # Primary Action: Repertoire Creator
        self.btn_creator = QPushButton(tr_ui("login.creator_mode", "🛠  REPERTOIRE CREATOR"))
        self.btn_creator.setObjectName("PrimaryAction")
        self.btn_creator.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_creator.setFixedHeight(scale(60))
        self.btn_creator.clicked.connect(self.request_creator)

        bottom_button_layout.addWidget(self.btn_creator, 1)

        # Secondary Action: New Profile
        self.btn_new = QPushButton(tr_ui("login.create_profile", "+  NEUES PROFIL ERSTELLEN"))
        self.btn_new.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_new.setFixedHeight(scale(60))
        self.btn_new.clicked.connect(self.create_new_profile)

        bottom_button_layout.addWidget(self.btn_new, 1)

        layout.addLayout(bottom_button_layout)

        # Load initial profiles
        self.load_profiles()
        
        # Loading Overlay (initially hidden)
        self.loading_overlay = QFrame(self)
        self.loading_overlay.setObjectName("LoadingOverlay")
        self.loading_overlay.setStyleSheet(f"""
            QFrame#LoadingOverlay {{
                background-color: rgba(255, 255, 255, 0.85);
                border-radius: {scale(15)}px;
            }}
        """)
        overlay_layout = QVBoxLayout(self.loading_overlay)
        overlay_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        
        self.lbl_loading = QLabel(tr_ui("login.loading", "Wird geladen..."))
        self.lbl_loading.setStyleSheet(f"font-size: {scale(22)}px; font-weight: bold; color: {COLORS['brown_text']};")
        overlay_layout.addWidget(self.lbl_loading)
        
        self.loading_overlay.hide()

    def _refresh_cloud_sync_button(self):
        from opening_fenix.core.services.cloud_sync_service import CloudSyncService
        from opening_fenix.gui.styles import get_cloud_sync_icon
        if not hasattr(self, "btn_cloud_sync"):
            return
        self.btn_cloud_sync.setIconSize(QSize(scale(18), scale(18)))
        if CloudSyncService.is_offline():
            label = tr_ui("login.cloud_btn_offline", "Cloud Offline").replace("☁️", "").strip()
            self.btn_cloud_sync.setIcon(get_cloud_sync_icon("offline", size=18, color="#a16207"))
            self.btn_cloud_sync.setText(f" {label}")
            self.btn_cloud_sync.setToolTip(
                tr_ui(
                    "login.cloud_tip_offline",
                    "Cloud-Ordner aktuell nicht erreichbar ({path}). Klicken zum Ändern.",
                    path=CloudSyncService.get_configured_cloud_dir() or "",
                )
            )
            self.btn_cloud_sync.setStyleSheet(
                f"QPushButton {{ background: rgba(255, 255, 255, 0.55); color: #854d0e; border: 1px solid rgba(161, 98, 7, 0.35); "
                f"border-radius: {scale(10)}px; padding: {scale(4)}px {scale(12)}px; font-weight: 600; font-size: {scale(12)}px; }}"
                f"QPushButton:hover {{ background: rgba(255, 255, 255, 0.85); }}"
            )
        elif CloudSyncService.is_enabled():
            label = tr_ui("login.cloud_btn_sync", "Cloud Sync").replace("☁️", "").replace("✓", "").strip()
            self.btn_cloud_sync.setIcon(get_cloud_sync_icon("synced", size=18, color="#6d6475"))
            self.btn_cloud_sync.setText(f" {label}")
            self.btn_cloud_sync.setToolTip(
                tr_ui(
                    "login.cloud_tip_active",
                    "Verbunden mit: {path}\nKlicken, um jetzt Profile & Repertoires aus der Cloud zu aktualisieren.",
                    path=CloudSyncService.get_cloud_dir() or "",
                )
            )
            self.btn_cloud_sync.setStyleSheet(
                f"QPushButton {{ background: rgba(255, 255, 255, 0.52); color: {COLORS['brown_text']}; border: 1px solid rgba(139, 90, 43, 0.25); "
                f"border-radius: {scale(10)}px; padding: {scale(4)}px {scale(12)}px; font-weight: 600; font-size: {scale(12)}px; }}"
                f"QPushButton:hover {{ background: rgba(255, 255, 255, 0.85); }}"
            )
        else:
            label = tr_ui("login.cloud_btn_connect", "Cloud-Ordner verbinden").replace("☁️", "").strip()
            self.btn_cloud_sync.setIcon(get_cloud_sync_icon("connect", size=18, color=COLORS['brown_text']))
            self.btn_cloud_sync.setText(f" {label}")
            self.btn_cloud_sync.setToolTip(
                tr_ui(
                    "login.cloud_tip_connect",
                    "Verbinde Google Drive / OneDrive, um deine Profile & Repertoires von einem anderen PC sofort zu laden.",
                )
            )
            self.btn_cloud_sync.setStyleSheet(
                f"QPushButton {{ background: rgba(255, 255, 255, 0.52); color: {COLORS['brown_text']}; border: 1px solid rgba(139, 90, 43, 0.25); "
                f"border-radius: {scale(10)}px; padding: {scale(4)}px {scale(12)}px; font-weight: 600; font-size: {scale(12)}px; }}"
                f"QPushButton:hover {{ background: rgba(255, 255, 255, 0.85); }}"
            )

    def handle_cloud_sync_click(self):
        from opening_fenix.core.services.cloud_sync_service import CloudSyncService
        from opening_fenix.core.services.cloud_sync_manager import CloudSyncManager
        from opening_fenix.core.utils import set_custom_data_dir, migrate_user_data
        from opening_fenix.gui.widgets.cloud_sync_widgets import (
            CloudFolderSetupDialog,
            run_sync_with_progress,
            CloudSyncConflictDialog,
        )

        if CloudSyncService.is_enabled():
            summary = run_sync_with_progress(
                direction="both",
                title=tr_ui("cloud_sync.progress_title", "☁️ Cloud-Synchronisation"),
                subtitle=tr_ui("cloud_sync.startup_subtitle", "Prüfe Cloud-Ordner auf aktuelle Repertoires & Profile..."),
                parent=self,
            )
            if summary.get("conflicts") or summary.get("provider_conflict_files"):
                CloudSyncConflictDialog(
                    conflicts=summary.get("conflicts"),
                    merged_profiles=summary.get("merged_profiles"),
                    provider_conflict_files=summary.get("provider_conflict_files"),
                    parent=self,
                ).exec()
            self._refresh_cloud_sync_button()
            self.load_profiles()
            return

        dlg = CloudFolderSetupDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.selected_folder:
            return

        selected_dir = dlg.selected_folder
        prev_local_dir = get_user_dir()
        set_custom_data_dir(selected_dir)
        new_local_dir = get_user_dir()
        if os.path.normcase(os.path.abspath(prev_local_dir)) != os.path.normcase(os.path.abspath(new_local_dir)):
            migrate_user_data(prev_local_dir, new_local_dir)

        CloudSyncService.acquire_session_lock(selected_dir)
        summary = run_sync_with_progress(
            direction="both",
            title=tr_ui("cloud_sync.progress_title", "☁️ Cloud-Synchronisation"),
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
        self._refresh_cloud_sync_button()
        self.load_profiles()

    def closeEvent(self, event):
        uninstall_taskbar_close_filter(self._taskbar_filter)
        self._taskbar_filter = None
        super().closeEvent(event)

    def reject(self):
        uninstall_taskbar_close_filter(self._taskbar_filter)
        self._taskbar_filter = None
        super().reject()

    def accept(self):
        uninstall_taskbar_close_filter(self._taskbar_filter)
        self._taskbar_filter = None
        super().accept()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'loading_overlay'):
            self.loading_overlay.setGeometry(self.rect())

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self.login_in_progress:
            self._drag_start_pos = event.globalPosition().toPoint()
            self._drag_offset = self._drag_start_pos - self.frameGeometry().topLeft()
            self._is_dragging = True
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._is_dragging and self._drag_start_pos is not None:
            current_global = event.globalPosition().toPoint()
            drag_threshold = max(4, QApplication.startDragDistance())
            if (current_global - self._drag_start_pos).manhattanLength() < drag_threshold:
                return
            if start_window_system_move(self):
                self._is_dragging = False
                self._drag_start_pos = None
                self._drag_offset = None
                return
            if self._drag_offset is not None:
                self.move(current_global - self._drag_offset)
            self._drag_start_pos = current_global
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._is_dragging:
            self._is_dragging = False
            self._drag_start_pos = None
            self._drag_offset = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        if getattr(self, "login_in_progress", False) or getattr(self, "open_creator_requested", False):
            return
        if not getattr(self, '_auto_create_checked', False):
            self._auto_create_checked = True
            profiles_dir = os.path.join(get_user_dir(), "profiles")
            has_profiles = False
            if os.path.exists(profiles_dir):
                has_profiles = any(
                    (f.endswith(".db") or (f.endswith(".json") and not f.endswith("_settings.json")))
                    for f in os.listdir(profiles_dir)
                )
            if not has_profiles:
                QTimer.singleShot(0, self._auto_prompt_create_profile)
            else:
                QTimer.singleShot(80, self._start_idle_prewarm)
                QTimer.singleShot(150, self._check_for_updates_async)

    def _auto_prompt_create_profile(self):
        from PyQt6 import sip
        if sip.isdeleted(self) or not self.isVisible():
            return
        if getattr(self, "login_in_progress", False) or getattr(self, "open_creator_requested", False):
            return
        self.create_new_profile()

    def _start_idle_prewarm(self):
        import sys
        import threading
        if "pytest" in sys.modules:
            return
        def _bg():
            try:
                import opening_fenix.gui.main_window  # noqa: F401
                from opening_fenix.gui.dialogs.unified_settings_dialog import prewarm_priority_repertoire_assets
                prewarm_priority_repertoire_assets()
            except Exception:
                pass
        threading.Thread(target=_bg, daemon=True, name="LoginIdlePrewarm").start()

    def _check_for_updates_async(self):
        import sys
        from PyQt6 import sip
        if "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ:
            return
        if sip.isdeleted(self) or not self.isVisible() or not self.isEnabled():
            return
        if self.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
            return
        if getattr(self, "login_in_progress", False) or getattr(self, "open_creator_requested", False):
            return
        from opening_fenix.core.services.update_service import start_session_update_check
        start_session_update_check(self, self._on_update_found)
        from opening_fenix.core.services.stockfish_update_service import start_session_stockfish_update_check
        start_session_stockfish_update_check(self, self._on_stockfish_update_found)

    def _on_update_found(self, release_info: dict):
        from PyQt6 import sip
        if sip.isdeleted(self) or not self.isVisible() or not self.isEnabled():
            return
        if self.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
            return
        if getattr(self, "login_in_progress", False) or getattr(self, "open_creator_requested", False):
            return
        if QApplication.activeModalWidget() not in (None, self):
            QTimer.singleShot(1000, lambda info=release_info: self._on_update_found(info))
            return
        from opening_fenix.core.services.update_service import consume_session_update_prompt
        if not consume_session_update_prompt():
            return
        from opening_fenix.gui.dialogs.update_dialog import UpdateDialog
        UpdateDialog(release_info, self).exec()

    def _on_stockfish_update_found(self, release_info: dict):
        from PyQt6 import sip
        if sip.isdeleted(self) or not self.isVisible() or not self.isEnabled():
            return
        if self.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
            return
        if getattr(self, "login_in_progress", False) or getattr(self, "open_creator_requested", False):
            return
        if QApplication.activeModalWidget() not in (None, self):
            QTimer.singleShot(1000, lambda info=release_info: self._on_stockfish_update_found(info))
            return
        from opening_fenix.core.services.stockfish_update_service import consume_session_stockfish_update_prompt
        if not consume_session_stockfish_update_prompt():
            return
        from opening_fenix.gui.dialogs.stockfish_update_dialog import StockfishUpdateDialog
        StockfishUpdateDialog(release_info, self).exec()

    def show_loading_state(self, profile_name):
        """Displays a loading message and disables interaction."""
        self.login_in_progress = True
        self._auto_create_checked = True
        self.lbl_loading.setText(tr_ui("login.loading_trainer", "Trainer wird geladen...\n({profile_name})", profile_name=profile_name))
        self.loading_overlay.show()
        self.loading_overlay.raise_()
        self.setEnabled(True) # Ensure dialog is enabled to show overlay, but we'll block buttons
        
        # Disable all buttons manually for safety
        self.btn_creator.setEnabled(False)
        self.btn_new.setEnabled(False)
        for btn in self.findChildren(QPushButton):
            btn.setEnabled(False)
            
        QApplication.processEvents()

    def _get_relative_time(self, iso_date_str):
        """Helper to format ISO date string into a relative time like 'Vor 2 Stunden'."""
        if not iso_date_str: return None
        try:
            import datetime
            dt = datetime.datetime.fromisoformat(iso_date_str)
            now = datetime.datetime.now()
            diff = now - dt
            
            if diff.days > 0:
                if diff.days == 1: return tr_ui("login.relative_time_yesterday", "Gestern")
                return tr_ui("login.relative_time_days", "Vor {days} Tagen", days=diff.days)
            
            seconds = diff.seconds
            if seconds < 60: return tr_ui("login.relative_time_now", "Gerade eben")
            if seconds < 3600: return tr_ui("login.relative_time_minutes", "Vor {minutes} Min.", minutes=seconds // 60)
            return tr_ui("login.relative_time_hours", "Vor {hours} Std.", hours=seconds // 3600)
        except Exception: return None

    def load_profiles(self):
        self.scroll_content.setUpdatesEnabled(False)
        try:
            # Clear existing grid
            while self.profile_grid.count():
                child = self.profile_grid.takeAt(0)
                if child.widget():
                    child.widget().deleteLater()

            profiles_dir = os.path.join(get_user_dir(), "profiles")
            
            if not os.path.exists(profiles_dir):
                os.makedirs(profiles_dir)
                
            config_path = os.path.join(get_user_dir(), "config.json")
            last_used_map = {}
            if os.path.exists(config_path):
                try:
                    with open(config_path, "r") as f:
                        config = json.load(f)
                        last_used_map = config.get("profile_last_used", {})
                except Exception: pass

            # Get all profile names
            all_profile_names = {f.replace(".db", "") for f in os.listdir(profiles_dir) if f.endswith(".db")}
            all_profile_names.update({f.replace(".json", "") for f in os.listdir(profiles_dir) if f.endswith(".json") and not f.endswith("_settings.json")})
            
            # Create profile data list for sorting
            profile_data = []
            for name in all_profile_names:
                ts = last_used_map.get(name, "1970-01-01T00:00:00")
                profile_data.append((name, ts))

            # Sort by timestamp descending (most recent first)
            profile_data.sort(key=lambda x: x[1], reverse=True)

            # 1. Add special "Freies Training" button first
            free_btn = ProfileGridButton(tr_ui("login.free_training", "Freies Training"))
            # Special styling for the free training button
            free_btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: {COLORS['burnt_orange']};
                    border: 2px solid #e67e22;
                    font-weight: bold;
                    color: white;
                }}
                QPushButton:hover {{
                    background-color: #e67e22;
                }}
            """)
            free_btn.clicked.connect(lambda: self.select_profile("Freies Training"))
            self.profile_grid.addWidget(free_btn, 0, 0)

            row, col = 0, 1
            for name, ts in profile_data:
                btn = ProfileGridButton(name)
                btn.clicked.connect(lambda checked, n=name: self.select_profile(n))
                
                # Context menu for deletion
                btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                btn.customContextMenuRequested.connect(lambda pos, n=name: self.show_context_menu(pos, n))
                
                self.profile_grid.addWidget(btn, row, col)
                
                col += 1
                if col > 2: # 3 columns
                    col = 0
                    row += 1
            
            # Add stretch to fill rows if needed
            self.profile_grid.setRowStretch(row + 1, 1)
        finally:
            self.scroll_content.setUpdatesEnabled(True)

    def select_profile(self, name):
        if self.login_in_progress: return
        
        # Save auto-login setting and current profile choice to config.json
        try:
            import datetime
            from opening_fenix.core.translation import translator
            
            config_path = os.path.join(get_user_dir(), "config.json")
            config = {}
            if os.path.exists(config_path):
                with open(config_path, "r") as f:
                    config = json.load(f)
            
            # Save the language selection globally
            config["ui_language"] = translator.current_lang
            config["last_profile"] = name
            
            # Save or clear auto-login preference
            if self.chk_auto_login.isChecked():
                config["auto_login_profile"] = name
            else:
                config["auto_login_profile"] = None
                
            # Update last used timestamp
            last_used_map = config.setdefault("profile_last_used", {})
            last_used_map[name] = datetime.datetime.now().isoformat()
            
            with open(config_path, "w") as f:
                json.dump(config, f, indent=4)
                
            # Write profile-specific UI language setting (so MainWindow loads correctly)
            settings_path = os.path.join(get_user_dir(), "profiles", f"{name}_settings.json")
            profile_settings = {}
            if os.path.exists(settings_path):
                try:
                    with open(settings_path, "r") as f:
                        profile_settings = json.load(f)
                except Exception:
                    pass
            
            profile_settings["ui_language"] = translator.current_lang
            try:
                with open(settings_path, "w") as f:
                    json.dump(profile_settings, f, indent=4)
            except Exception:
                pass
        except Exception as e:
            from opening_fenix.core.logger import logger
            logger.error(f"Failed to save profile selections on login: {e}")
            
        self.selected_profile = name
        self.profile_selected.emit(name)

    def change_language(self, lang_code):
        from opening_fenix.core.translation import translator
        # Update translator
        translator.load_language(lang_code)
        
        # Save globally immediately in config.json
        try:
            config_path = os.path.join(get_user_dir(), "config.json")
            config = {}
            if os.path.exists(config_path):
                with open(config_path, "r") as f:
                    config = json.load(f)
            config["ui_language"] = lang_code
            with open(config_path, "w") as f:
                json.dump(config, f, indent=4)
        except Exception as e:
            from opening_fenix.core.logger import logger
            logger.error(f"Failed to save language setting: {e}")
            
        # Re-translate dialog UI elements
        self.retranslate_ui()

    def retranslate_ui(self):
        # Update switcher button checks just in case
        from opening_fenix.core.translation import translator
        self.btn_lang_de.setChecked(translator.current_lang == "de")
        self.btn_lang_en.setChecked(translator.current_lang == "en")
        
        # Retranslate texts
        self.title_label.setText(tr_ui("login.title", "OPENING FENIX"))
        self.subtitle_label.setText(tr_ui("login.subtitle", "Wer trainiert heute?"))
        self.chk_auto_login.setText(tr_ui("login.auto_login_checkbox", "Beim nächsten Start dieses Profil wieder verwenden"))
        self.btn_creator.setText(tr_ui("login.creator_mode", "🛠  REPERTOIRE CREATOR"))
        self.btn_new.setText(tr_ui("login.create_profile", "+  NEUES PROFIL ERSTELLEN"))
        self.lbl_loading.setText(tr_ui("login.loading", "Wird geladen..."))
        if hasattr(self, "btn_close") and self.btn_close is not None:
            self.btn_close.setToolTip(tr_ui("common.close", "Schließen"))
        
        # Rebuild grid so the "Freies Training" button and layout update
        self.load_profiles()

    def show_context_menu(self, pos, name):
        # We need to find the button that sent the event to map coordinates
        sender = self.sender()
        
        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu {{
                background-color: {COLORS['beige']};
                color: {COLORS['brown_text']};
                border: 1px solid {COLORS['border']};
                border-radius: {scale(8)}px;
                padding: {scale(4)}px 0px;
            }}
            QMenu::item {{
                padding: {scale(8)}px {scale(20)}px;
                color: {COLORS['brown_text']};
                font-size: {scale(14)}px;
                font-weight: 500;
            }}
            QMenu::item:selected {{
                background-color: rgba(211, 84, 0, 0.15);
                color: {COLORS['burnt_orange']};
                border-radius: {scale(4)}px;
                margin: 0px {scale(4)}px;
            }}
            QMenu::separator {{
                height: 1px;
                background-color: rgba(62, 39, 35, 0.15);
                margin: {scale(4)}px {scale(8)}px;
            }}
        """)
        
        rename_action = QAction(tr_ui("login.rename_profile_action", "'{name}' umbenennen", name=name), self)
        rename_action.triggered.connect(lambda: self.rename_profile(name))
        menu.addAction(rename_action)

        menu.addSeparator()

        delete_action = QAction(tr_ui("login.delete_profile_action", "'{name}' löschen", name=name), self)
        delete_action.triggered.connect(lambda: self.delete_profile(name))
        menu.addAction(delete_action)
        
        if sender:
            menu.exec(sender.mapToGlobal(pos))
        else:
            menu.exec(pos)

    def delete_profile(self, name):
        reply = QMessageBox.question(
            self, 
            tr_ui("login.delete_profile_title", "Profil löschen"),
            tr_ui("login.delete_profile_confirm", "Bist du sicher, dass du das Profil '{name}' löschen möchtest?\nAlle Trainingsdaten gehen verloren.", name=name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        
        if reply == QMessageBox.StandardButton.Yes:
            # 1. Clean up from active user directory
            dirs_to_clean = [os.path.join(get_user_dir(), "profiles")]
            
            # Also clean from base path if different and existing
            base_profiles = os.path.join(get_base_path(), "profiles")
            if os.path.exists(base_profiles) and base_profiles not in dirs_to_clean:
                dirs_to_clean.append(base_profiles)
                
            for profiles_dir in dirs_to_clean:
                if os.path.exists(profiles_dir):
                    for ext in [".db", ".json", "_settings.json", ".db-wal", ".db-shm"]:
                        path = os.path.join(profiles_dir, f"{name}{ext}")
                        if os.path.exists(path):
                            try:
                                os.remove(path)
                            except Exception:
                                pass
            
            # 2. Clean up config.json references
            try:
                config_path = os.path.join(get_user_dir(), "config.json")
                if os.path.exists(config_path):
                    with open(config_path, "r", encoding="utf-8") as f:
                        config = json.load(f)
                    changed = False
                    if config.get("last_profile") == name:
                        config.pop("last_profile", None)
                        changed = True
                    if config.get("auto_login_profile") == name:
                        config.pop("auto_login_profile", None)
                        changed = True
                    if "profile_last_used" in config and isinstance(config["profile_last_used"], dict):
                        if name in config["profile_last_used"]:
                            config["profile_last_used"].pop(name, None)
                            changed = True
                    # Ensure profiles_seeded is set to True so startup seeding never re-copies deleted profiles
                    if not config.get("profiles_seeded"):
                        config["profiles_seeded"] = True
                        changed = True
                    if changed:
                        with open(config_path, "w", encoding="utf-8") as f:
                            json.dump(config, f, indent=4, ensure_ascii=False)
            except Exception as e:
                from opening_fenix.core.logger import logger
                logger.warning(f"Error cleaning up deleted profile from config.json: {e}")
            
            self.load_profiles()

    def _ask_rename_profile(self, current_name):
        """Custom profile-rename input dialog."""
        dlg = QDialog(self, Qt.WindowType.Dialog)  # explicit non-frameless flags
        dlg.setWindowTitle(tr_ui("login.rename_profile_title", "Profil umbenennen"))
        dlg.setMinimumWidth(scale(360))
        dlg.setStyleSheet(self.styleSheet())

        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(scale(20), scale(20), scale(20), scale(20))
        layout.setSpacing(scale(12))

        lbl = QLabel(tr_ui("login.rename_profile_prompt_label", "Neuer Name für das Profil:"))
        lbl.setStyleSheet(f"font-size: {scale(14)}px; font-weight: bold; color: {COLORS['brown_text']};")
        layout.addWidget(lbl)

        line_edit = QLineEdit()
        line_edit.setText(current_name)
        line_edit.selectAll()
        line_edit.setFixedHeight(scale(40))
        line_edit.setStyleSheet(
            f"QLineEdit {{ border: 1px solid rgba(0,0,0,0.3); border-radius: {scale(8)}px;"
            f" padding: 0 {scale(8)}px; font-size: {scale(14)}px; background: white; color: black; }}"
        )
        layout.addWidget(line_edit)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(scale(10))

        btn_cancel = QPushButton(tr_ui("login.cancel", "Abbrechen"))
        btn_cancel.setFixedHeight(scale(40))
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.setStyleSheet(f"""
            QPushButton {{
                background-color: rgba(255, 255, 255, 0.4);
                border: 1px solid {COLORS['glass_border']};
                border-radius: {scale(8)}px;
                padding: 0 {scale(16)}px;
                color: {COLORS['brown_text']};
                font-size: {scale(14)}px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background-color: rgba(255, 255, 255, 0.8);
                border-color: {COLORS['burnt_orange']};
            }}
        """)

        btn_ok = QPushButton(tr_ui("login.rename_save", "Umbenennen"))
        btn_ok.setObjectName("PrimaryAction")
        btn_ok.setFixedHeight(scale(40))
        btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ok.setStyleSheet(f"""
            QPushButton {{
                background-color: {COLORS['burnt_orange']};
                border: none;
                border-radius: {scale(8)}px;
                padding: 0 {scale(16)}px;
                color: white;
                font-size: {scale(14)}px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background-color: #e67e22;
            }}
        """)

        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_ok)
        layout.addLayout(btn_row)

        btn_ok.clicked.connect(dlg.accept)
        btn_cancel.clicked.connect(dlg.reject)
        line_edit.returnPressed.connect(dlg.accept)

        result = dlg.exec()
        return line_edit.text(), result == QDialog.DialogCode.Accepted

    def rename_profile(self, old_name):
        from opening_fenix.core.logger import logger
        try:
            new_name, ok = self._ask_rename_profile(old_name)
            if not ok:
                return

            new_name = new_name.strip()
            if not new_name:
                QMessageBox.warning(
                    self,
                    tr_ui("login.invalid_name_error", "Ungültiger Name"),
                    tr_ui("login.invalid_name_error_msg", "Der Profilname darf nicht leer sein und keine Sonderzeichen enthalten.")
                )
                return

            # If name is unchanged, do nothing
            if new_name == old_name:
                return

            # Check forbidden filename characters
            if any(c in new_name for c in '/\\:*?"<>|'):
                QMessageBox.warning(
                    self,
                    tr_ui("login.invalid_name_error", "Ungültiger Name"),
                    tr_ui("login.invalid_name_error_msg", "Der Profilname darf nicht leer sein und keine Sonderzeichen enthalten.")
                )
                return

            # Check reserved system names
            if is_free_training_profile(new_name):
                QMessageBox.warning(
                    self,
                    tr_ui("login.reserved_name_error", "Reservierter Name"),
                    tr_ui("login.reserved_name_error_msg", "Dieser Name ist vom System reserviert und kann nicht verwendet werden.")
                )
                return

            # Check if profile already exists in user_dir or base_path
            dirs_to_check = [os.path.join(get_user_dir(), "profiles")]
            base_profiles = os.path.join(get_base_path(), "profiles")
            if os.path.exists(base_profiles) and base_profiles not in dirs_to_check:
                dirs_to_check.append(base_profiles)

            for p_dir in dirs_to_check:
                if os.path.exists(p_dir):
                    for ext in [".db", ".json", "_settings.json"]:
                        target_file = os.path.join(p_dir, f"{new_name}{ext}")
                        if os.path.exists(target_file):
                            QMessageBox.warning(
                                self,
                                tr_ui("login.profile_exists_error", "Profil existiert bereits!"),
                                tr_ui("login.profile_exists_error_msg", "Ein Profil mit dem Namen '{name}' existiert bereits. Wähle einen anderen Namen.", name=new_name)
                            )
                            return

            # Rename files in profile directories
            for p_dir in dirs_to_check:
                if os.path.exists(p_dir):
                    # Rename settings first
                    old_settings = os.path.join(p_dir, f"{old_name}_settings.json")
                    new_settings = os.path.join(p_dir, f"{new_name}_settings.json")
                    if os.path.exists(old_settings):
                        try:
                            os.replace(old_settings, new_settings)
                        except Exception as e:
                            logger.error(f"Failed to rename {old_settings} to {new_settings}: {e}")

                    # Rename DB, JSON, and WAL/SHM
                    for ext in [".db", ".json", ".db-wal", ".db-shm"]:
                        old_file = os.path.join(p_dir, f"{old_name}{ext}")
                        new_file = os.path.join(p_dir, f"{new_name}{ext}")
                        if os.path.exists(old_file):
                            try:
                                os.replace(old_file, new_file)
                            except Exception as e:
                                logger.error(f"Failed to rename {old_file} to {new_file}: {e}")

            # Update config.json references
            try:
                config_path = os.path.join(get_user_dir(), "config.json")
                if os.path.exists(config_path):
                    with open(config_path, "r", encoding="utf-8") as f:
                        config = json.load(f)
                    changed = False
                    if config.get("last_profile") == old_name:
                        config["last_profile"] = new_name
                        changed = True
                    if config.get("auto_login_profile") == old_name:
                        config["auto_login_profile"] = new_name
                        changed = True
                    if "profile_last_used" in config and isinstance(config["profile_last_used"], dict):
                        if old_name in config["profile_last_used"]:
                            ts = config["profile_last_used"].pop(old_name)
                            config["profile_last_used"][new_name] = ts
                            changed = True
                    if changed:
                        with open(config_path, "w", encoding="utf-8") as f:
                            json.dump(config, f, indent=4, ensure_ascii=False)
            except Exception as e:
                logger.warning(f"Error updating config.json for renamed profile: {e}")

            if self.selected_profile == old_name:
                self.selected_profile = new_name

            logger.info(f"Profile successfully renamed from '{old_name}' to '{new_name}'")
            self.load_profiles()

        except Exception as e:
            import traceback
            logger.critical(f"Crash in rename_profile: {traceback.format_exc()}")
            QMessageBox.critical(
                self,
                tr_ui("common.error", "Fehler"),
                f"Profil konnte nicht umbenannt werden:\n{e}"
            )

    def _ask_profile_name(self):
        """Custom profile-name input dialog that avoids Qt crashes caused by
        QInputDialog.getText() being parented to a FramelessWindowHint dialog."""
        dlg = QDialog(self, Qt.WindowType.Dialog)  # explicit non-frameless flags
        dlg.setWindowTitle(tr_ui("login.profile_name_prompt_title", "Neues Profil"))
        dlg.setMinimumWidth(scale(360))
        dlg.setStyleSheet(self.styleSheet())

        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(scale(20), scale(20), scale(20), scale(20))
        layout.setSpacing(scale(12))

        lbl = QLabel(tr_ui("login.profile_name_prompt_label", "Name des neuen Profils:"))
        lbl.setStyleSheet(f"font-size: {scale(14)}px; font-weight: bold;")
        layout.addWidget(lbl)

        line_edit = QLineEdit()
        line_edit.setPlaceholderText(tr_ui("login.profile_name_placeholder", "z.B. Felix"))
        line_edit.setFixedHeight(scale(40))
        line_edit.setStyleSheet(
            f"QLineEdit {{ border: 1px solid rgba(0,0,0,0.3); border-radius: {scale(8)}px;"
            f" padding: 0 {scale(8)}px; font-size: {scale(14)}px; background: white; color: black; }}"
        )
        layout.addWidget(line_edit)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(scale(10))

        btn_cancel = QPushButton(tr_ui("common.cancel", "Abbrechen"))
        btn_cancel.setFixedHeight(scale(40))
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.setStyleSheet(f"""
            QPushButton {{
                background-color: rgba(255, 255, 255, 0.4);
                border: 1px solid {COLORS['glass_border']};
                border-radius: {scale(8)}px;
                padding: 0 {scale(16)}px;
                color: {COLORS['brown_text']};
                font-size: {scale(14)}px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background-color: rgba(255, 255, 255, 0.8);
                border-color: {COLORS['burnt_orange']};
            }}
        """)

        btn_ok = QPushButton(tr_ui("login.create", "Erstellen"))
        btn_ok.setObjectName("PrimaryAction")
        btn_ok.setFixedHeight(scale(40))
        btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ok.setStyleSheet(f"""
            QPushButton {{
                background-color: {COLORS['burnt_orange']};
                border: none;
                border-radius: {scale(8)}px;
                padding: 0 {scale(16)}px;
                color: white;
                font-size: {scale(14)}px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background-color: #e67e22;
            }}
        """)

        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_ok)
        layout.addLayout(btn_row)

        btn_ok.clicked.connect(dlg.accept)
        btn_cancel.clicked.connect(dlg.reject)
        line_edit.returnPressed.connect(dlg.accept)

        result = dlg.exec()
        return line_edit.text(), result == QDialog.DialogCode.Accepted

    def create_new_profile(self):
        if getattr(self, "login_in_progress", False):
            return
        try:
            from opening_fenix.core.logger import logger
            logger.info("create_new_profile called")

            name, ok = self._ask_profile_name()
            if ok and name.strip():
                name = name.strip()
                logger.info(f"Profile name entered: '{name}'")
                # Basic validation
                if any(c in name for c in '/\\:*?"<>|') or name in (".", "..") or is_free_training_profile(name):
                    QMessageBox.warning(
                        self,
                        tr_ui("login.invalid_name_error", "Ungültiger Name"),
                        tr_ui("login.invalid_name_error_msg", "Der Profilname darf nicht leer sein und keine Sonderzeichen enthalten.")
                    )
                    return

                candidate_db = os.path.join(get_user_dir(), "profiles", f"{name}.db")
                if os.path.exists(candidate_db):
                    QMessageBox.warning(
                        self,
                        tr_ui("login.invalid_name_error", "Profil existiert bereits"),
                        tr_ui("login.profile_exists_error_msg", f"Ein Profil mit dem Namen '{name}' existiert bereits.")
                    )
                    return

                logger.info("Opening RepertoireSelectionDialog")
                sel_dialog = RepertoireSelectionDialog(self)
                if sel_dialog.exec() == QDialog.DialogCode.Accepted:
                    logger.info(f"Repos selected: {sel_dialog.selected_repos}, lang: {sel_dialog.selected_language}")
                    from opening_fenix.core.models import DatabaseManager, UserBase, UserRepertoireSettings
                    path = os.path.join(get_user_dir(), "profiles", f"{name}.db")
                    logger.info(f"Creating profile DB at: {path}")
                    db = DatabaseManager(path, base=UserBase)
                    session = db.get_session()
                    for repo in sel_dialog.selected_repos:
                        session.add(UserRepertoireSettings(repertoire_name=repo, active_level=1))
                    session.commit()
                    session.close()
                    db.close()
                    logger.info("Profile DB created successfully")

                    # Create initial settings file with selected notation language
                    settings_path = os.path.join(get_user_dir(), "profiles", f"{name}_settings.json")
                    initial_settings = {
                        "notation_language": sel_dialog.selected_language,
                        "stop_at_variation_end": True
                    }
                    try:
                        with open(settings_path, "w") as f:
                            json.dump(initial_settings, f, indent=4)
                        logger.info("Profile settings file created")
                    except Exception as e:
                        logger.error(f"Failed to create profile settings: {e}")

                    self.load_profiles()
                    self.select_profile(name)
        except Exception as e:
            import traceback
            from opening_fenix.core.logger import logger
            logger.critical(f"Crash in create_new_profile: {traceback.format_exc()}")
            QMessageBox.critical(
                self,
                tr_ui("common.error", "Error"),
                tr_ui("login.msg_profile_create_error", "Profile could not be created:\n{error}", error=e),
            )

    def request_creator(self):
        self.open_creator_requested = True
        self.setEnabled(False)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        QApplication.processEvents()
        self.accept()
