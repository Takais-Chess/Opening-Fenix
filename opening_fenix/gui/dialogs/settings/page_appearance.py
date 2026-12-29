
import os
from PyQt6 import sip
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QWidget, QLabel, QFrame, QGroupBox, QPushButton, QCheckBox, QMessageBox, QGridLayout, 
    QApplication, QSizePolicy, QColorDialog, QMenu, QFileDialog, QInputDialog
)
from PyQt6.QtCore import Qt, QSize
from PyQt6.QtGui import QIcon, QPixmap, QPainter, QPainterPath, QColor, QPen
from PyQt6.QtCore import QRectF

from opening_fenix.core.logger import logger
from opening_fenix.core.utils import (
    volume_percent_to_gain
)
from opening_fenix.core.translation import tr_ui, tr_widget, translator
from opening_fenix.gui.piece_set_manager import (
    DEFAULT_PIECE_SET,
    list_available_piece_sets,
    is_custom_piece_set,
    make_piece_set_preview_icon,
    import_custom_piece_set,
    delete_custom_piece_set,
    clamp_piece_scale,
)
from opening_fenix.gui.widgets.board_widget import (
    THEMES, THEME_FALLBACKS, CUSTOM_THEME_KEY,
    HIGHLIGHT_COLORS, HIGHLIGHT_COLOR_FALLBACKS, CUSTOM_HIGHLIGHT_KEY,
    normalize_text_encoding, resolve_board_theme_colors,
    DRAWING_PALETTES, get_drawing_keybindings,
    format_drawing_shortcut, drawing_thickness_to_scale, normalize_drawing_thickness_slider,
)
from opening_fenix.gui.scaling import scale
from opening_fenix.gui.styles import get_chevron_icon_path


from opening_fenix.gui.widgets.controls import (
    NoWheelComboBox, NoWheelSpinBox, NoWheelSlider,
)
from opening_fenix.gui.widgets.board_previews import (
    ResponsiveSplitCardBody, LiveBoardPreviewWidget,
    SolutionArrowPreviewWidget, CreatorDrawingsPreviewWidget,
    CreatorMoveArrowPreviewWidget,
)


class AppearancePageMixin:

    def init_page_general_app(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(18))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.nav_general_audio", "⚙️ Allgemein & Audio"),
            tr_ui("settings.general_audio_page_sub", "Lege Anwendungs- und Notationssprache, Animationstempo sowie Lautstärke fest.")
        ))

        # 🌐 Language & Notation Card
        g_lang = QGroupBox(tr_widget("settings.language_card_title", "🌐 Sprache & Notation"))
        v_lang_card = QVBoxLayout(g_lang)
        v_lang_card.setSpacing(0)

        self.combo_ui_lang = NoWheelComboBox()
        self.combo_ui_lang.setMinimumWidth(scale(200))
        self.combo_ui_lang.addItem("Deutsch (DE)", "de")
        self.combo_ui_lang.addItem("English (EN)", "en")
        curr_ui_l = self.get_setting("ui_language", "de")
        idx_ui_l = self.combo_ui_lang.findData(curr_ui_l)
        if idx_ui_l >= 0:
            self.combo_ui_lang.setCurrentIndex(idx_ui_l)
        self.combo_ui_lang.currentIndexChanged.connect(self.on_ui_language_changed)

        w_lang = QWidget()
        v_lang = QVBoxLayout(w_lang)
        v_lang.setContentsMargins(0, 0, 0, 0)
        v_lang.setSpacing(scale(4))
        v_lang.addWidget(self.combo_ui_lang, 0, Qt.AlignmentFlag.AlignRight)
        self.lbl_lang_hint = QLabel(tr_ui("settings.ui_lang_hint", "⚠️ Änderung erfordert einen Neustart des Programms."))
        self.lbl_lang_hint.setWordWrap(True)
        self.lbl_lang_hint.setStyleSheet(f"color: #64748b; font-size: {scale(10)}px; border: none; background: transparent;")
        v_lang.addWidget(self.lbl_lang_hint, 0, Qt.AlignmentFlag.AlignRight)

        v_lang_card.addWidget(self._make_hairline_row(
            tr_ui("settings.ui_lang_label", "Anwendungs-Sprache:"),
            tr_ui("settings.ui_lang_sub", "Sprache aller Menüs, Dialoge und Hinweise in Opening Fenix."),
            w_lang,
        ))

        self.combo_notation = NoWheelComboBox()
        self.combo_notation.setMinimumWidth(scale(200))
        self.combo_notation.addItem(tr_ui("settings.notation_standard", "Standard (English) – K, Q, R, B, N"), "en")
        self.combo_notation.addItem(tr_ui("settings.notation_german", "Deutsch – K, D, T, L, S"), "de")
        curr_not = self.get_setting("notation_language", "en")
        idx_not = self.combo_notation.findData(curr_not)
        if idx_not >= 0:
            self.combo_notation.setCurrentIndex(idx_not)
        self.combo_notation.currentIndexChanged.connect(self.on_notation_language_changed)
        v_lang_card.addWidget(self._make_hairline_row(
            tr_ui("settings.notation_lang_label", "Notation-Sprache:"),
            tr_ui("settings.notation_lang_sub", "Darstellung der Figurenbuchstaben in Variantenbaum und PGN-Ansicht."),
            self.combo_notation,
            is_last=True,
        ))
        layout.addWidget(g_lang)

        # 🔊 Animation & Audio Card
        g_audio = QGroupBox(tr_widget("settings.motion_audio_card_title", "🔊 Animation & Audio"))
        v_audio = QVBoxLayout(g_audio)
        v_audio.setSpacing(0)

        self.spin_anim = NoWheelSpinBox()
        self.spin_anim.setRange(50, 1000)
        self.spin_anim.setSingleStep(50)
        self.spin_anim.setSuffix(" ms")
        self.spin_anim.setMinimumWidth(scale(120))
        self.spin_anim.setValue(self.get_setting("anim_speed", 300))
        self.spin_anim.valueChanged.connect(lambda v: self.set_setting("anim_speed", v))
        v_audio.addWidget(self._make_hairline_row(
            tr_ui("settings.anim_speed", "Animations-Tempo:"),
            tr_ui("settings.anim_speed_sub", "Dauer einer Figurenbewegung in Millisekunden (kleiner = schneller)."),
            self.spin_anim,
        ))

        self.volume_slider = NoWheelSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setFixedWidth(scale(200))
        self.volume_slider.setValue(int(self.get_setting("master_volume", 100)))
        self.volume_slider.valueChanged.connect(self.on_volume_changed)
        self.volume_slider.sliderReleased.connect(self.on_volume_slider_released)

        self.lbl_volume = QLabel(f"{self.volume_slider.value()}%")
        self.lbl_volume.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_volume.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(8)}px;
            font-weight: 700;
            min-width: {scale(44)}px;
        """)
        w_vol = QWidget()
        h_vol = QHBoxLayout(w_vol)
        h_vol.setContentsMargins(0, 0, 0, 0)
        h_vol.setSpacing(scale(10))
        h_vol.addWidget(self.volume_slider)
        h_vol.addWidget(self.lbl_volume)

        v_audio.addWidget(self._make_hairline_row(
            tr_ui("settings.volume", "Gesamtlautstärke:"),
            tr_ui("settings.volume_sub", "Lautstärke für Zuggeräusche, Schlag-Effekte und Trainings-Feedback."),
            w_vol,
            is_last=True,
        ))
        layout.addWidget(g_audio)

        self.slider_vol = self.volume_slider
        self.combo_not = self.combo_notation
        layout.addStretch()

    def init_page_creator_workspace(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(18))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.nav_creator_workspace", "🧱 Arbeitsbereich & Editor"),
            tr_ui("settings.creator_workspace_page_sub", "Konfiguriere sichtbare Tabs und den Kommentar-Editor für die Creator-Ansicht (gilt für alle Kurse).")
        ))

        # 🧱 Creator Workspace Tab Visibility Card
        g_tabs = QGroupBox(tr_widget("repo_settings.tab_config_title", "🧱 Creator Tab-Konfiguration"))
        v_tabs = QVBoxLayout(g_tabs)
        v_tabs.setSpacing(scale(8))
        lbl_tab_info = QLabel(tr_ui("repo_settings.tab_info", "Wähle aus, welche Tabs in der Creator-Ansicht (unten rechts) angezeigt werden sollen:"))
        lbl_tab_info.setWordWrap(True)
        lbl_tab_info.setStyleSheet(f"color: #64748b; font-size: {scale(12)}px; margin-bottom: {scale(4)}px;")
        v_tabs.addWidget(lbl_tab_info)

        active_tabs = self.get_config().get("creator_active_tabs", ["DETAILS", "ANALYSIS"])
        self.chk_details = QCheckBox(tr_widget("repo_settings.tab_details", "📋 Details (Position-Infos)"))
        self.chk_analysis = QCheckBox(tr_widget("repo_settings.tab_analysis", "🧠 Analyse (Engine & Lichess)"))
        self.chk_transpositions = QCheckBox(tr_widget("repo_settings.tab_transpositions", "🔄 Transpositionen"))
        self.chk_holes = QCheckBox(tr_widget("repo_settings.tab_search_mode", "🕳️ Suchmodus (Lücken)"))
        self.chk_kontrolle = QCheckBox(tr_widget("repo_settings.tab_control", "✅ Kontrolle (Varianten-Filter)"))

        grid_tabs = QGridLayout()
        grid_tabs.setSpacing(scale(10))
        tab_items = [
            (self.chk_details, "DETAILS"),
            (self.chk_analysis, "ANALYSIS"),
            (self.chk_transpositions, "TRANSPOSITIONS"),
            (self.chk_holes, "HOLES"),
            (self.chk_kontrolle, "KONTROLLE")
        ]
        for idx_t, (chk, key) in enumerate(tab_items):
            chk.setChecked(key in active_tabs)
            chk.toggled.connect(self.save_creator_tab_settings)
            grid_tabs.addWidget(chk, idx_t // 2, idx_t % 2)
        v_tabs.addLayout(grid_tabs)
        layout.addWidget(g_tabs)

        # ✍️ Editor & Rechtschreibung Group
        g_editor = QGroupBox(tr_widget("repo_settings.group_editor", "✍️ Kommentar-Editor & Rechtschreibung"))
        v_editor = QVBoxLayout(g_editor)
        v_editor.setContentsMargins(scale(16), scale(16), scale(16), scale(16))
        v_editor.setSpacing(scale(8))
        self.chk_spellcheck = QCheckBox(tr_widget("repo_settings.chk_spellcheck", "Automatische Rechtschreibprüfung in Kommentaren aktivieren"))
        from opening_fenix.core.spellcheck_service import get_spellcheck_service
        self.chk_spellcheck.setChecked(get_spellcheck_service().is_enabled())
        self.chk_spellcheck.toggled.connect(self.on_spellcheck_toggled)
        v_editor.addWidget(self.chk_spellcheck)
        layout.addWidget(g_editor)

        layout.addStretch()

    def init_page_appearance(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(18))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        layout.addWidget(self._make_page_header(
            tr_ui("settings.nav_appearance", "🎨 Brett & Darstellung"),
            tr_ui("settings.appearance_page_sub", "Passe Schachbrett-Design, Figuren, Zug-Hervorhebung, Hinweis-Pfeile und Kommentar-Zeichnungen mit Live-Vorschau an.")
        ))

        # 🌙 Experimental Dark Mode Card
        g_app_theme = QGroupBox(tr_widget("settings.app_theme_card_title", "🌙 Anwendungs-Design"))
        v_app_theme = QVBoxLayout(g_app_theme)
        v_app_theme.setSpacing(0)

        w_dark_ctrl = QWidget()
        h_dark_ctrl = QHBoxLayout(w_dark_ctrl)
        h_dark_ctrl.setContentsMargins(0, 0, 0, 0)
        h_dark_ctrl.setSpacing(scale(10))

        self.lbl_dark_mode_badge = QLabel(tr_ui("settings.dark_mode_experimental_badge", "🧪 Experimentell"))
        self.lbl_dark_mode_badge.setStyleSheet(f"""
            background-color: rgba(245, 158, 11, 0.16);
            color: #b45309;
            border: 1px solid rgba(245, 158, 11, 0.45);
            border-radius: {scale(10)}px;
            padding: {scale(2)}px {scale(8)}px;
            font-size: {scale(11)}px;
            font-weight: 700;
        """)
        h_dark_ctrl.addWidget(self.lbl_dark_mode_badge)

        from opening_fenix.gui.styles import load_dark_mode_from_config
        self._dark_mode_enabled = bool(load_dark_mode_from_config())
        self.chk_dark_mode = QCheckBox(tr_ui("settings.dark_mode_toggle", "Aktivieren"))
        self.chk_dark_mode.setChecked(self._dark_mode_enabled)
        self.chk_dark_mode.toggled.connect(self.on_dark_mode_toggled)
        h_dark_ctrl.addWidget(self.chk_dark_mode)

        v_app_theme.addWidget(self._make_hairline_row(
            tr_ui("settings.dark_mode_label", "Dark Mode"),
            tr_ui("settings.dark_mode_sub", "Dunkles Farbschema für Menüs und Fenster. Experimenteller Modus mit wahrscheinlich mehr visuellen Fehlern – erfordert einen Neustart. Falls dir etwas auffällt, sende bitte einen Fehlerbericht."),
            w_dark_ctrl,
            is_last=False,
        ))

        self.chk_dark_separate_design = QCheckBox(tr_ui("settings.dark_mode_toggle", "Aktivieren"))
        self.chk_dark_separate_design.setChecked(bool(self.get_setting("dark_mode_separate_design", True)))
        self.chk_dark_separate_design.toggled.connect(self.on_dark_separate_design_toggled)
        v_app_theme.addWidget(self._make_hairline_row(
            tr_ui("settings.dark_mode_separate_design_label", "Separate Design-Einstellungen im Dark Mode"),
            tr_ui("settings.dark_mode_separate_design_sub", "Speichert Schachbrett, Figuren sowie Hinweis-, Kommentar- und Zug-Pfeile getrennt für den Dark Mode (mit dunklen Standards)."),
            self.chk_dark_separate_design,
            is_last=False,
        ))

        self.dark_design_actions_row = QWidget()
        h_dd_actions = QHBoxLayout(self.dark_design_actions_row)
        h_dd_actions.setContentsMargins(scale(14), scale(8), scale(14), scale(10))
        h_dd_actions.setSpacing(scale(8))
        h_dd_actions.addStretch()

        self.btn_dark_copy_from_light = QPushButton(tr_ui("settings.dark_mode_copy_from_light", "Aus Hell-Modus übernehmen"))
        self.btn_dark_copy_from_light.setProperty("class", "SmallBtn")
        self.btn_dark_copy_from_light.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_dark_copy_from_light.clicked.connect(self.on_dark_copy_from_light)
        h_dd_actions.addWidget(self.btn_dark_copy_from_light)

        self.btn_dark_reset_defaults = QPushButton(tr_ui("settings.dark_mode_reset_defaults", "Dark-Standard zurücksetzen"))
        self.btn_dark_reset_defaults.setProperty("class", "SmallBtn")
        self.btn_dark_reset_defaults.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_dark_reset_defaults.clicked.connect(self.on_dark_reset_defaults)
        h_dd_actions.addWidget(self.btn_dark_reset_defaults)

        v_app_theme.addWidget(self.dark_design_actions_row)
        self._update_dark_design_actions_visibility()
        layout.addWidget(g_app_theme)

        # ♟️ Chessboard & Pieces Card (Responsive Split Layout: Live Board Preview left + Compact Tooltip Rows right)
        g_design = QGroupBox(tr_widget("settings.optics_title", "♟️ Schachbrett & Figuren"))
        v_design = QVBoxLayout(g_design)
        v_design.setContentsMargins(scale(14), scale(14), scale(14), scale(12))
        v_design.setSpacing(0)

        self._custom_board_light = str(self.get_setting("custom_board_light", "#F0D9B5") or "#F0D9B5")
        self._custom_board_dark = str(self.get_setting("custom_board_dark", "#B58863") or "#B58863")
        raw_c_themes = self.get_setting("custom_board_themes", {})
        self._custom_board_themes = dict(raw_c_themes) if isinstance(raw_c_themes, dict) else {}

        self._custom_hl_color = str(self.get_setting("custom_highlight_color", "#FFFF00") or "#FFFF00")
        raw_hl_op = self.get_setting("custom_highlight_opacity", 39)
        self._custom_hl_opacity = 39 if raw_hl_op is None else max(15, min(90, int(raw_hl_op)))

        self._piece_set = str(self.get_setting("piece_set", DEFAULT_PIECE_SET) or DEFAULT_PIECE_SET)
        self._piece_scale = clamp_piece_scale(self.get_setting("piece_scale", 100))

        self.combo_theme = NoWheelComboBox()
        self.combo_theme.setMinimumWidth(scale(165))
        current_theme = self.get_setting("theme", "Braun (Klassisch)")
        if isinstance(current_theme, str):
            current_theme = normalize_text_encoding(current_theme)
        self._populate_theme_combo(select_theme=current_theme)
        self.combo_theme.currentIndexChanged.connect(self.on_theme_changed)

        self.combo_highlight = NoWheelComboBox()
        self.combo_highlight.setMinimumWidth(scale(165))
        for hl_key in HIGHLIGHT_COLORS.keys():
            self.combo_highlight.addItem(tr_ui(f"highlight_colors.{hl_key}", hl_key), hl_key)
        current_hl = self.get_setting("highlight_color", "Gelb (Standard)")
        if isinstance(current_hl, str):
            current_hl = normalize_text_encoding(current_hl)
        idx_hl = self.combo_highlight.findData(current_hl)
        if idx_hl < 0: idx_hl = self.combo_highlight.findText(current_hl)
        if idx_hl < 0 and current_hl in HIGHLIGHT_COLOR_FALLBACKS:
            idx_hl = self.combo_highlight.findData(HIGHLIGHT_COLOR_FALLBACKS[current_hl])
        if idx_hl >= 0: self.combo_highlight.setCurrentIndex(idx_hl)
        self.combo_highlight.currentIndexChanged.connect(self.on_highlight_color_changed)

        # Left Preview Pane
        preview_banner = QFrame()
        preview_banner.setObjectName("OpticsPreviewPane")
        preview_banner.setStyleSheet(f"""
            QFrame#OpticsPreviewPane {{
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: {scale(10)}px;
            }}
        """)
        v_prev_pane = QVBoxLayout(preview_banner)
        v_prev_pane.setContentsMargins(scale(12), scale(10), scale(12), scale(10))
        v_prev_pane.setSpacing(scale(8))

        lbl_prev_title = QLabel(tr_ui("settings.live_board_preview_title", "♟️ Live Schachbrett-Vorschau"))
        lbl_prev_title.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 700; color: #0f172a; border: none; background: transparent;")
        lbl_prev_title.setToolTip(tr_ui("settings.live_board_preview_desc", "Änderungen am Brett-Design oder der Zug-Hervorhebung werden sofort in Echtzeit dargestellt."))
        v_prev_pane.addWidget(lbl_prev_title)

        self.board_preview_widget = LiveBoardPreviewWidget(
            self.combo_theme.currentData() or "Braun (Klassisch)",
            self.combo_highlight.currentData() or "Gelb (Standard)",
            custom_light=self._custom_board_light,
            custom_dark=self._custom_board_dark,
            custom_themes=self._custom_board_themes,
            custom_hl_hex=self._custom_hl_color,
            custom_hl_opacity=self._custom_hl_opacity,
            piece_set=self._piece_set,
            piece_scale=self._piece_scale,
        )
        v_prev_pane.addWidget(self.board_preview_widget, 0, Qt.AlignmentFlag.AlignLeft)

        # Compact 4x2 Quick Theme Swatch Pills below preview
        grid_swatches = QGridLayout()
        grid_swatches.setContentsMargins(0, 0, 0, 0)
        grid_swatches.setHorizontalSpacing(scale(6))
        grid_swatches.setVerticalSpacing(scale(6))
        swatch_px = max(11, scale(11))
        preset_swatch_items = [(k, v) for k, v in THEMES.items() if k != CUSTOM_THEME_KEY][:8]
        for s_idx, (t_key, t_colors) in enumerate(preset_swatch_items):
            swatch_label = tr_ui(f"themes.{t_key}", t_key).split(" ")[0]
            btn_sw = QPushButton(f" {swatch_label}")
            btn_sw.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_sw.setFixedHeight(scale(24))
            if isinstance(t_colors, (tuple, list)) and len(t_colors) >= 2:
                raw_light, raw_dark = t_colors[0], t_colors[1]
            elif isinstance(t_colors, dict):
                raw_light, raw_dark = t_colors.get("light", "#f0d9b5"), t_colors.get("dark", "#b58863")
            else:
                raw_light, raw_dark = "#f0d9b5", "#b58863"
            c_light = raw_light if isinstance(raw_light, QColor) else QColor(str(raw_light))
            c_dark = raw_dark if isinstance(raw_dark, QColor) else QColor(str(raw_dark))

            sw_pix = QPixmap(swatch_px * 2, swatch_px * 2)
            sw_pix.fill(Qt.GlobalColor.transparent)
            sw_pix.setDevicePixelRatio(2)
            painter = QPainter(sw_pix)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            clip_path = QPainterPath()
            clip_path.addRoundedRect(QRectF(0.5, 0.5, swatch_px - 1, swatch_px - 1), 3.0, 3.0)
            painter.setClipPath(clip_path)
            painter.fillRect(QRectF(0, 0, swatch_px / 2.0, swatch_px), c_light)
            painter.fillRect(QRectF(swatch_px / 2.0, 0, swatch_px / 2.0, swatch_px), c_dark)
            painter.setClipping(False)
            painter.setPen(QColor(15, 23, 42, 46))
            painter.drawRoundedRect(QRectF(0.5, 0.5, swatch_px - 1, swatch_px - 1), 3.0, 3.0)
            painter.end()

            btn_sw.setIcon(QIcon(sw_pix))
            btn_sw.setIconSize(QSize(swatch_px, swatch_px))
            btn_sw.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            btn_sw.setStyleSheet(f"""
                QPushButton {{
                    background-color: #ffffff;
                    color: #334155;
                    border: 1px solid #cbd5e1;
                    border-radius: {scale(6)}px;
                    padding: {scale(2)}px {scale(8)}px;
                    font-size: {scale(11)}px;
                    font-weight: 600;
                }}
                QPushButton:hover {{
                    border-color: #0f172a;
                    background-color: #f8fafc;
                }}
            """)
            btn_sw.clicked.connect(lambda _, tk=t_key: self.change_board_theme(tk))
            grid_swatches.addWidget(btn_sw, s_idx // 4, s_idx % 4)
        grid_swatches.setColumnStretch(4, 1)
        v_prev_pane.addLayout(grid_swatches)

        # Right Controls Pane
        w_design_controls = QWidget()
        v_design_controls = QVBoxLayout(w_design_controls)
        v_design_controls.setContentsMargins(0, 0, 0, 0)
        v_design_controls.setSpacing(0)

        v_design_controls.addWidget(self._make_compact_row(
            tr_ui("settings.board_design", "Schachbrett-Design:"),
            tr_ui("settings.board_design_sub", "Farbschema der hellen und dunklen Felder auf dem Trainings- und Analysebrett."),
            self.combo_theme,
        ))

        # Collapsible Custom Board Colors sub-panel
        self.w_custom_board_colors = QFrame()
        self.w_custom_board_colors.setObjectName("CustomBoardColorsPanel")
        self.w_custom_board_colors.setStyleSheet(f"""
            QFrame#CustomBoardColorsPanel {{
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: {scale(8)}px;
                margin: {scale(4)}px 0 {scale(6)}px 0;
            }}
        """)
        v_cb = QVBoxLayout(self.w_custom_board_colors)
        v_cb.setContentsMargins(scale(10), scale(8), scale(10), scale(8))
        v_cb.setSpacing(scale(6))

        h_cb_pickers = QHBoxLayout()
        h_cb_pickers.setContentsMargins(0, 0, 0, 0)
        h_cb_pickers.setSpacing(scale(8))

        self.btn_custom_board_light = QPushButton()
        self.btn_custom_board_light.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_custom_board_light.setFixedHeight(scale(28))
        self.btn_custom_board_light.clicked.connect(lambda: self._on_custom_board_color_clicked(True))
        h_cb_pickers.addWidget(self.btn_custom_board_light)

        self.btn_custom_board_dark = QPushButton()
        self.btn_custom_board_dark.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_custom_board_dark.setFixedHeight(scale(28))
        self.btn_custom_board_dark.clicked.connect(lambda: self._on_custom_board_color_clicked(False))
        h_cb_pickers.addWidget(self.btn_custom_board_dark)
        h_cb_pickers.addStretch()
        v_cb.addLayout(h_cb_pickers)

        h_cb_presets = QHBoxLayout()
        h_cb_presets.setContentsMargins(0, 0, 0, 0)
        h_cb_presets.setSpacing(scale(8))

        self.btn_save_board_preset = QPushButton(tr_ui("settings.save_board_preset", "Als Vorlage speichern…"))
        self.btn_save_board_preset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_save_board_preset.setFixedHeight(scale(26))
        self.btn_save_board_preset.setStyleSheet(f"""
            QPushButton {{
                background-color: #ffffff;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: {scale(6)}px;
                padding: {scale(2)}px {scale(10)}px;
                font-size: {scale(11)}px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: #f1f5f9;
                border-color: #64748b;
            }}
        """)
        self.btn_save_board_preset.clicked.connect(self._on_save_board_preset_clicked)
        h_cb_presets.addWidget(self.btn_save_board_preset)

        self.btn_delete_board_preset = QPushButton(tr_ui("settings.delete_board_preset", "Vorlage löschen"))
        self.btn_delete_board_preset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_delete_board_preset.setFixedHeight(scale(26))
        self.btn_delete_board_preset.setStyleSheet(f"""
            QPushButton {{
                background-color: #fef2f2;
                color: #b91c1c;
                border: 1px solid #fecaca;
                border-radius: {scale(6)}px;
                padding: {scale(2)}px {scale(10)}px;
                font-size: {scale(11)}px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: #fee2e2;
                border-color: #ef4444;
            }}
        """)
        self.btn_delete_board_preset.clicked.connect(self._on_delete_board_preset_clicked)
        h_cb_presets.addWidget(self.btn_delete_board_preset)
        h_cb_presets.addStretch()
        v_cb.addLayout(h_cb_presets)

        v_design_controls.addWidget(self.w_custom_board_colors)
        self._refresh_custom_board_color_buttons()

        v_design_controls.addWidget(self._make_compact_row(
            tr_ui("settings.highlight_color", "Farbe Zug-Hervorhebung:"),
            tr_ui("settings.highlight_color_sub", "Markierungsfarbe für den zuletzt gespielten Zug und ausgewählte Felder."),
            self.combo_highlight,
        ))

        # Collapsible Custom Highlight Color & Opacity sub-panel
        self.w_custom_highlight = QFrame()
        self.w_custom_highlight.setObjectName("CustomHighlightPanel")
        self.w_custom_highlight.setStyleSheet(f"""
            QFrame#CustomHighlightPanel {{
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: {scale(8)}px;
                margin: {scale(4)}px 0 {scale(6)}px 0;
            }}
        """)
        h_chl = QHBoxLayout(self.w_custom_highlight)
        h_chl.setContentsMargins(scale(10), scale(8), scale(10), scale(8))
        h_chl.setSpacing(scale(10))

        self.btn_custom_highlight_color = QPushButton()
        self.btn_custom_highlight_color.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_custom_highlight_color.setFixedHeight(scale(28))
        self.btn_custom_highlight_color.clicked.connect(self._on_custom_highlight_color_clicked)
        h_chl.addWidget(self.btn_custom_highlight_color)

        lbl_chl_op_title = QLabel(tr_ui("settings.custom_highlight_opacity", "Deckkraft:"))
        lbl_chl_op_title.setStyleSheet(f"font-size: {scale(11)}px; font-weight: 600; color: #334155; border: none; background: transparent;")
        h_chl.addWidget(lbl_chl_op_title)

        self.slider_custom_highlight_opacity = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_custom_highlight_opacity.setRange(15, 90)
        self.slider_custom_highlight_opacity.setSingleStep(5)
        self.slider_custom_highlight_opacity.setPageStep(10)
        self.slider_custom_highlight_opacity.setFixedWidth(scale(110))
        self.slider_custom_highlight_opacity.setValue(self._custom_hl_opacity)
        self.slider_custom_highlight_opacity.valueChanged.connect(self._on_custom_highlight_opacity_changed)
        h_chl.addWidget(self.slider_custom_highlight_opacity)

        self.lbl_custom_highlight_opacity = QLabel(f"{self._custom_hl_opacity}%")
        self.lbl_custom_highlight_opacity.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_custom_highlight_opacity.setFixedWidth(scale(44))
        self.lbl_custom_highlight_opacity.setStyleSheet(f"""
            background-color: #ffffff;
            color: #0f172a;
            border: 1px solid #cbd5e1;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        h_chl.addWidget(self.lbl_custom_highlight_opacity)
        h_chl.addStretch()

        v_design_controls.addWidget(self.w_custom_highlight)
        self._refresh_custom_highlight_controls()

        # Piece Set Selector + Import / Delete
        self.combo_piece_set = NoWheelComboBox()
        self.combo_piece_set.setMinimumWidth(scale(200))
        self.combo_piece_set.setSizeAdjustPolicy(NoWheelComboBox.SizeAdjustPolicy.AdjustToContents)
        self.combo_piece_set.setIconSize(QSize(scale(20), scale(20)))
        self._populate_piece_set_combo(select_set=self._piece_set)
        self.combo_piece_set.currentIndexChanged.connect(self._on_piece_set_changed)

        self.btn_import_piece_set = QPushButton(tr_ui("settings.piece_import_btn", "Importieren…"))
        self.btn_import_piece_set.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_import_piece_set.setFixedHeight(scale(28))
        self.btn_import_piece_set.setStyleSheet(f"""
            QPushButton {{
                background-color: #ffffff;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: {scale(6)}px;
                padding: {scale(2)}px {scale(24)}px {scale(2)}px {scale(10)}px;
                font-size: {scale(11)}px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: #f1f5f9;
                border-color: #64748b;
            }}
            QPushButton::menu-indicator {{
                image: url("{get_chevron_icon_path()}");
                subcontrol-origin: padding;
                subcontrol-position: center right;
                right: {scale(8)}px;
                width: {scale(10)}px;
                height: {scale(10)}px;
            }}
        """)
        import_menu = QMenu(self.btn_import_piece_set)
        act_zip = import_menu.addAction(tr_ui("settings.piece_import_zip", "📦 ZIP-Paket importieren…"))
        act_dir = import_menu.addAction(tr_ui("settings.piece_import_folder", "📁 Ordner importieren…"))
        act_zip.triggered.connect(self._on_import_piece_set_zip)
        act_dir.triggered.connect(self._on_import_piece_set_folder)
        self.btn_import_piece_set.setMenu(import_menu)

        self.btn_delete_piece_set = QPushButton("✕")
        self.btn_delete_piece_set.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_delete_piece_set.setFixedSize(scale(28), scale(28))
        self.btn_delete_piece_set.setToolTip(tr_ui("settings.piece_delete_tooltip", "Importierten Figurensatz löschen"))
        self.btn_delete_piece_set.setStyleSheet(f"""
            QPushButton {{
                background-color: #fef2f2;
                color: #b91c1c;
                border: 1px solid #fecaca;
                border-radius: {scale(6)}px;
                font-size: {scale(12)}px;
                font-weight: 700;
            }}
            QPushButton:hover {{
                background-color: #fee2e2;
                border-color: #ef4444;
            }}
        """)
        self.btn_delete_piece_set.clicked.connect(self._on_delete_piece_set_clicked)
        self.btn_delete_piece_set.setVisible(is_custom_piece_set(self.combo_piece_set.currentData()))

        w_piece_ctrl = QWidget()
        h_piece_ctrl = QHBoxLayout(w_piece_ctrl)
        h_piece_ctrl.setContentsMargins(0, 0, 0, 0)
        h_piece_ctrl.setSpacing(scale(6))
        h_piece_ctrl.addWidget(self.combo_piece_set)
        h_piece_ctrl.addWidget(self.btn_import_piece_set)
        h_piece_ctrl.addWidget(self.btn_delete_piece_set)

        v_design_controls.addWidget(self._make_compact_row(
            tr_ui("settings.piece_set", "Figurensatz:"),
            tr_ui("settings.piece_set_sub", "Wähle einen integrierten Figurenstil oder importiere eigene SVG/PNG-Figuren."),
            w_piece_ctrl,
        ))

        # Piece Scale Slider (75% - 100%)
        self.slider_piece_scale = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_piece_scale.setRange(75, 100)
        self.slider_piece_scale.setSingleStep(1)
        self.slider_piece_scale.setPageStep(5)
        self.slider_piece_scale.setFixedWidth(scale(130))
        self.slider_piece_scale.setValue(self._piece_scale)
        self.slider_piece_scale.valueChanged.connect(self._on_piece_scale_changed)

        self.lbl_piece_scale = QLabel(f"{self._piece_scale}%")
        self.lbl_piece_scale.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_piece_scale.setFixedWidth(scale(48))
        self.lbl_piece_scale.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)

        w_pscale = QWidget()
        h_pscale = QHBoxLayout(w_pscale)
        h_pscale.setContentsMargins(0, 0, 0, 0)
        h_pscale.setSpacing(scale(8))
        h_pscale.addWidget(self.slider_piece_scale)
        h_pscale.addWidget(self.lbl_piece_scale)

        v_design_controls.addWidget(self._make_compact_row(
            tr_ui("settings.piece_scale", "Figuren-Größe:"),
            tr_ui("settings.piece_scale_sub", "Skalierung der Schachfiguren innerhalb jedes Feldes (75 % – 100 %)."),
            w_pscale,
        ))

        self.chk_legal_moves = QCheckBox(tr_ui("settings.show_legal_moves_chk", "Aktiviert"))
        curr_legal = self.get_setting("show_legal_moves", True)
        self.chk_legal_moves.setChecked(True if curr_legal is None else bool(curr_legal))
        self.chk_legal_moves.toggled.connect(self.on_legal_moves_toggled)
        v_design_controls.addWidget(self._make_compact_row(
            tr_ui("settings.show_legal_moves", "Legale Züge anzeigen:"),
            tr_ui("settings.show_legal_moves_sub", "Zeigt dezente Punkte und Ringe für mögliche Zielfelder beim Auswählen oder Ziehen einer Figur."),
            self.chk_legal_moves,
            is_last=True,
        ))

        v_design.addWidget(ResponsiveSplitCardBody(preview_banner, w_design_controls))
        layout.addWidget(g_design)

        # ➡️ Move-Hint Arrow (Learning & Solution) Card
        g_sol_arrow = QGroupBox(tr_widget("settings.solution_arrow_title", "➡️ Zug-Hinweis-Pfeil (Neue Züge lernen)"))
        v_sol = QVBoxLayout(g_sol_arrow)
        v_sol.setContentsMargins(scale(14), scale(14), scale(14), scale(12))
        v_sol.setSpacing(0)

        curr_sol_color = self.get_setting("solution_arrow_color", "#81CDFF") or "#81CDFF"
        curr_sol_opacity = self.get_setting("solution_arrow_opacity", 90)
        curr_sol_opacity = 90 if curr_sol_opacity is None else max(0, min(100, int(curr_sol_opacity)))
        curr_sol_outline = self.get_setting("solution_arrow_outline", True)
        curr_sol_outline = True if curr_sol_outline is None else bool(curr_sol_outline)
        curr_sol_outline_w = self.get_setting("solution_arrow_outline_width", 100)
        curr_sol_outline_w = 100 if curr_sol_outline_w is None else max(20, min(250, int(curr_sol_outline_w)))
        curr_sol_thk = normalize_drawing_thickness_slider(self.get_setting("solution_arrow_thickness", 50))
        curr_sol_st = self.get_setting("solution_arrow_style", "lichess") or "lichess"
        self._solution_arrow_color = str(curr_sol_color)

        # Pre-load Creator drawing style so Move-Hint preview immediately reflects active Creator arrows
        curr_d_pal = self.get_setting("drawing_palette", "modern") or "modern"
        curr_d_custom = self.get_setting("drawing_custom_colors", None)
        self._drawing_custom_colors = dict(DRAWING_PALETTES["modern"])
        if isinstance(curr_d_custom, dict):
            for ck, cv in curr_d_custom.items():
                if ck in self._drawing_custom_colors and QColor(str(cv)).isValid():
                    self._drawing_custom_colors[ck] = QColor(str(cv)).name().upper()
        curr_d_thk = normalize_drawing_thickness_slider(self.get_setting("drawing_arrow_thickness", 7))
        curr_d_st = self.get_setting("drawing_arrow_style", "lichess") or "lichess"
        curr_d_aop = self.get_setting("drawing_arrow_opacity", 100)
        curr_d_aop = 100 if curr_d_aop is None else max(20, min(100, int(curr_d_aop)))

        sol_preview_banner = QFrame()
        sol_preview_banner.setObjectName("SolutionArrowPreviewBanner")
        sol_preview_banner.setStyleSheet(f"""
            QFrame#SolutionArrowPreviewBanner {{
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: {scale(10)}px;
            }}
        """)
        v_sol_pane = QVBoxLayout(sol_preview_banner)
        v_sol_pane.setContentsMargins(scale(12), scale(10), scale(12), scale(10))
        v_sol_pane.setSpacing(scale(8))

        h_sol_header = QHBoxLayout()
        h_sol_header.setContentsMargins(0, 0, 0, 0)
        h_sol_header.setSpacing(scale(8))
        lbl_sol_prev_title = QLabel(tr_ui("settings.solution_arrow_preview_title", "Live Pfeil-Vorschau"))
        lbl_sol_prev_title.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 700; color: #0f172a; border: none; background: transparent;")
        h_sol_header.addWidget(lbl_sol_prev_title)
        h_sol_header.addStretch()

        self.btn_sol_arrow_reset = QPushButton(tr_ui("settings.solution_arrow_reset_btn", "Standard wiederherstellen"))
        self.btn_sol_arrow_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sol_arrow_reset.setFixedHeight(scale(24))
        self.btn_sol_arrow_reset.setToolTip(tr_ui("settings.solution_arrow_reset_tooltip", "Setzt Farbe (Himmelblau), Pfeil-Stärke (100%), Deckkraft (90%) und weiße Umrandung auf Standard zurück."))
        self.btn_sol_arrow_reset.setStyleSheet(f"""
            QPushButton {{
                background-color: #ffffff;
                color: #334155;
                border: 1px solid #cbd5e1;
                border-radius: {scale(6)}px;
                padding: {scale(1)}px {scale(8)}px;
                font-size: {scale(10)}px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: #f1f5f9;
                border-color: #64748b;
            }}
        """)
        self.btn_sol_arrow_reset.clicked.connect(self.on_solution_arrow_reset)
        h_sol_header.addWidget(self.btn_sol_arrow_reset)
        v_sol_pane.addLayout(h_sol_header)

        self.solution_arrow_preview_widget = SolutionArrowPreviewWidget(
            theme_key=self.combo_theme.currentData() or "Braun (Klassisch)",
            arrow_color=self._solution_arrow_color,
            arrow_opacity=curr_sol_opacity,
            arrow_outline=curr_sol_outline,
            arrow_outline_width=curr_sol_outline_w,
            arrow_thickness=curr_sol_thk,
            arrow_style=curr_sol_st,
            creator_palette=curr_d_pal,
            creator_custom_colors=self._drawing_custom_colors,
            creator_arrow_opacity=curr_d_aop,
            creator_arrow_thickness=curr_d_thk,
            creator_arrow_style=curr_d_st,
            custom_light=self._custom_board_light,
            custom_dark=self._custom_board_dark,
            custom_themes=self._custom_board_themes,
            piece_set=self._piece_set,
            piece_scale=self._piece_scale,
        )
        v_sol_pane.addWidget(self.solution_arrow_preview_widget, 0, Qt.AlignmentFlag.AlignLeft)

        # Compact 2-item vertical legend below preview
        v_sol_legend = QVBoxLayout()
        v_sol_legend.setContentsMargins(0, 0, 0, 0)
        v_sol_legend.setSpacing(scale(4))

        self._lbl_legend_hint_dot = QLabel()
        self._lbl_legend_hint_dot.setFixedSize(scale(11), scale(11))
        lbl_legend_hint = QLabel(tr_ui("settings.solution_arrow_legend_hint", "Oben: Dein Zug-Hinweis-Pfeil"))
        lbl_legend_hint.setStyleSheet(f"font-size: {scale(11)}px; font-weight: 600; color: #0f172a; border: none; background: transparent;")
        h_leg_1 = QHBoxLayout()
        h_leg_1.setContentsMargins(0, 0, 0, 0)
        h_leg_1.setSpacing(scale(6))
        h_leg_1.addWidget(self._lbl_legend_hint_dot)
        h_leg_1.addWidget(lbl_legend_hint)
        h_leg_1.addStretch()
        v_sol_legend.addLayout(h_leg_1)

        self._lbl_legend_creator_dot = QLabel()
        self._lbl_legend_creator_dot.setFixedSize(scale(11), scale(11))
        creator_green_hex = (
            self._drawing_custom_colors.get("green", "#22C55E")
            if curr_d_pal == "custom"
            else DRAWING_PALETTES.get(curr_d_pal, DRAWING_PALETTES["modern"]).get("green", "#22C55E")
        )
        self._lbl_legend_creator_dot.setStyleSheet(f"background-color: {creator_green_hex}; border: 1px solid rgba(15, 23, 42, 0.2); border-radius: {scale(3)}px;")
        lbl_legend_creator = QLabel(tr_ui("settings.solution_arrow_legend_creator", "Unten: Kommentar-Pfeil (Creator)"))
        lbl_legend_creator.setStyleSheet(f"font-size: {scale(11)}px; font-weight: 500; color: #475569; border: none; background: transparent;")
        h_leg_2 = QHBoxLayout()
        h_leg_2.setContentsMargins(0, 0, 0, 0)
        h_leg_2.setSpacing(scale(6))
        h_leg_2.addWidget(self._lbl_legend_creator_dot)
        h_leg_2.addWidget(lbl_legend_creator)
        h_leg_2.addStretch()
        v_sol_legend.addLayout(h_leg_2)
        v_sol_pane.addLayout(v_sol_legend)

        # Right Controls Pane
        w_sol_controls = QWidget()
        v_sol_controls = QVBoxLayout(w_sol_controls)
        v_sol_controls.setContentsMargins(0, 0, 0, 0)
        v_sol_controls.setSpacing(0)

        self.btn_sol_arrow_color = QPushButton()
        self.btn_sol_arrow_color.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sol_arrow_color.setFixedHeight(scale(30))
        self.btn_sol_arrow_color.setMinimumWidth(scale(165))
        self.btn_sol_arrow_color.clicked.connect(self.on_solution_arrow_color_clicked)
        self._update_solution_arrow_color_button()

        v_sol_controls.addWidget(self._make_compact_row(
            tr_ui("settings.solution_arrow_color", "Pfeilfarbe:"),
            tr_ui("settings.solution_arrow_color_sub", "Beliebige Farbe für den Zug-Hinweis-Pfeil beim Lernen neuer Züge und bei Lösungen."),
            self.btn_sol_arrow_color,
        ))

        self.combo_sol_arrow_style = self._create_arrow_style_combo(curr_sol_st)
        self.combo_sol_arrow_style.setMinimumWidth(scale(165))
        self.combo_sol_arrow_style.currentIndexChanged.connect(self.on_solution_arrow_style_changed)
        v_sol_controls.addWidget(self._make_compact_row(
            tr_ui("settings.arrow_style", "Pfeil-Stil:"),
            tr_ui("settings.solution_arrow_style_sub", "Form des Zug-Hinweis-Pfeils (Standard = Lichess-Stil)."),
            self.combo_sol_arrow_style,
        ))

        self.slider_sol_arrow_thickness = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_sol_arrow_thickness.setRange(0, 100)
        self.slider_sol_arrow_thickness.setSingleStep(5)
        self.slider_sol_arrow_thickness.setPageStep(10)
        self.slider_sol_arrow_thickness.setFixedWidth(scale(150))
        self.slider_sol_arrow_thickness.setValue(curr_sol_thk)
        self.slider_sol_arrow_thickness.valueChanged.connect(self.on_solution_arrow_thickness_changed)

        self.lbl_sol_arrow_thickness = QLabel(f"{round(drawing_thickness_to_scale(curr_sol_thk) * 100)}%")
        self.lbl_sol_arrow_thickness.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_sol_arrow_thickness.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        self.lbl_sol_arrow_thickness.setFixedWidth(scale(50))

        w_sol_thk = QWidget()
        h_sol_thk = QHBoxLayout(w_sol_thk)
        h_sol_thk.setContentsMargins(0, 0, 0, 0)
        h_sol_thk.setSpacing(scale(8))
        h_sol_thk.addWidget(self.slider_sol_arrow_thickness)
        h_sol_thk.addWidget(self.lbl_sol_arrow_thickness)

        v_sol_controls.addWidget(self._make_compact_row(
            tr_ui("settings.solution_arrow_thickness", "Pfeil-Stärke:"),
            tr_ui("settings.solution_arrow_thickness_sub", "Stufenlose Breite für den Zug-Hinweis-Pfeil (feine Steuerung um 100 %, stärkere Anpassung an den Rändern)."),
            w_sol_thk,
        ))

        self.slider_sol_arrow_opacity = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_sol_arrow_opacity.setRange(0, 100)
        self.slider_sol_arrow_opacity.setSingleStep(5)
        self.slider_sol_arrow_opacity.setPageStep(10)
        self.slider_sol_arrow_opacity.setFixedWidth(scale(150))
        self.slider_sol_arrow_opacity.setValue(curr_sol_opacity)
        self.slider_sol_arrow_opacity.valueChanged.connect(self.on_solution_arrow_opacity_changed)

        self.lbl_sol_arrow_opacity = QLabel(f"{curr_sol_opacity}%")
        self.lbl_sol_arrow_opacity.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_sol_arrow_opacity.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        self.lbl_sol_arrow_opacity.setFixedWidth(scale(50))

        w_sol_op = QWidget()
        h_sol_op = QHBoxLayout(w_sol_op)
        h_sol_op.setContentsMargins(0, 0, 0, 0)
        h_sol_op.setSpacing(scale(8))
        h_sol_op.addWidget(self.slider_sol_arrow_opacity)
        h_sol_op.addWidget(self.lbl_sol_arrow_opacity)

        v_sol_controls.addWidget(self._make_compact_row(
            tr_ui("settings.solution_arrow_opacity", "Deckkraft (Transparenz):"),
            tr_ui("settings.solution_arrow_opacity_sub", "Steuert wie kräftig oder dezent der Pfeil ist (0% = unsichtbar, nur Schattenfigur)."),
            w_sol_op,
        ))

        self.chk_sol_arrow_outline = QCheckBox(tr_ui("settings.solution_arrow_outline_chk", "Aktiviert"))
        self.chk_sol_arrow_outline.setChecked(curr_sol_outline)
        self.chk_sol_arrow_outline.toggled.connect(self.on_solution_arrow_outline_toggled)

        self.slider_sol_arrow_outline_width = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_sol_arrow_outline_width.setRange(20, 250)
        self.slider_sol_arrow_outline_width.setSingleStep(5)
        self.slider_sol_arrow_outline_width.setPageStep(20)
        self.slider_sol_arrow_outline_width.setFixedWidth(scale(115))
        self.slider_sol_arrow_outline_width.setValue(curr_sol_outline_w)
        self.slider_sol_arrow_outline_width.setEnabled(curr_sol_outline)
        self.slider_sol_arrow_outline_width.valueChanged.connect(self.on_solution_arrow_outline_width_changed)

        self.lbl_sol_arrow_outline_width = QLabel(f"{curr_sol_outline_w}%")
        self.lbl_sol_arrow_outline_width.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_sol_arrow_outline_width.setEnabled(curr_sol_outline)
        self.lbl_sol_arrow_outline_width.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        self.lbl_sol_arrow_outline_width.setFixedWidth(scale(50))

        w_sol_out = QWidget()
        h_sol_out = QHBoxLayout(w_sol_out)
        h_sol_out.setContentsMargins(0, 0, 0, 0)
        h_sol_out.setSpacing(scale(8))
        h_sol_out.addWidget(self.chk_sol_arrow_outline)
        h_sol_out.addWidget(self.slider_sol_arrow_outline_width)
        h_sol_out.addWidget(self.lbl_sol_arrow_outline_width)

        v_sol_controls.addWidget(self._make_compact_row(
            tr_ui("settings.solution_arrow_outline", "Weiße Umrandung:"),
            tr_ui("settings.solution_arrow_outline_sub", "Zeichnet eine helle Kontur um den Pfeil und steuert deren Breite für maximalen Kontrast auf jedem Brett-Design."),
            w_sol_out,
            is_last=True,
        ))

        v_sol.addWidget(ResponsiveSplitCardBody(sol_preview_banner, w_sol_controls))
        layout.addWidget(g_sol_arrow)

        # 🎨 Comment Arrows & Square Highlights (Creator Drawings) Card
        g_drawings = QGroupBox(tr_widget("settings.drawings_title", "🎨 Kommentar-Pfeile & Feld-Markierungen"))
        v_draw = QVBoxLayout(g_drawings)
        v_draw.setContentsMargins(scale(14), scale(14), scale(14), scale(12))
        v_draw.setSpacing(0)

        curr_d_hl = self.get_setting("drawing_highlight_style", "frame") or "frame"
        curr_d_ff = self.get_setting("drawing_frame_fill_enabled", False)
        curr_d_ff = False if curr_d_ff is None else bool(curr_d_ff)
        curr_d_ffo = self.get_setting("drawing_frame_fill_opacity", 15)
        curr_d_ffo = 15 if curr_d_ffo is None else max(0, min(100, int(curr_d_ffo)))
        curr_d_hop = self.get_setting("drawing_highlight_opacity", 100)
        curr_d_hop = 100 if curr_d_hop is None else max(20, min(100, int(curr_d_hop)))
        curr_d_learn = self.get_setting("show_drawings_learn_new", True)
        curr_d_learn = True if curr_d_learn is None else bool(curr_d_learn)
        curr_d_end = self.get_setting("show_drawings_review_end", True)
        curr_d_end = True if curr_d_end is None else bool(curr_d_end)

        draw_preview_banner = QFrame()
        draw_preview_banner.setObjectName("CreatorDrawingsPreviewBanner")
        draw_preview_banner.setStyleSheet(f"""
            QFrame#CreatorDrawingsPreviewBanner {{
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: {scale(10)}px;
            }}
        """)
        v_draw_pane = QVBoxLayout(draw_preview_banner)
        v_draw_pane.setContentsMargins(scale(12), scale(10), scale(12), scale(10))
        v_draw_pane.setSpacing(scale(8))

        h_draw_header = QHBoxLayout()
        h_draw_header.setContentsMargins(0, 0, 0, 0)
        h_draw_header.setSpacing(scale(8))
        lbl_draw_prev_title = QLabel(tr_ui("settings.drawings_preview_title", "Live Zeichnungs-Vorschau"))
        lbl_draw_prev_title.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 700; color: #0f172a; border: none; background: transparent;")
        h_draw_header.addWidget(lbl_draw_prev_title)
        h_draw_header.addStretch()

        self.btn_drawings_reset = QPushButton(tr_ui("settings.solution_arrow_reset_btn", "Standard wiederherstellen"))
        self.btn_drawings_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_drawings_reset.setFixedHeight(scale(24))
        self.btn_drawings_reset.setToolTip(tr_ui("settings.drawings_reset_tooltip", "Setzt alle Zeichnungs-Einstellungen auf den Opening-Fenix-Standard zurück."))
        self.btn_drawings_reset.setStyleSheet(f"""
            QPushButton {{
                background-color: #ffffff;
                color: #334155;
                border: 1px solid #cbd5e1;
                border-radius: {scale(6)}px;
                padding: {scale(1)}px {scale(8)}px;
                font-size: {scale(10)}px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: #f1f5f9;
                border-color: #64748b;
            }}
        """)
        self.btn_drawings_reset.clicked.connect(self.on_drawing_style_reset)
        h_draw_header.addWidget(self.btn_drawings_reset)
        v_draw_pane.addLayout(h_draw_header)

        self.creator_drawings_preview_widget = CreatorDrawingsPreviewWidget(
            theme_key=self.combo_theme.currentData() or "Braun (Klassisch)",
            palette=curr_d_pal,
            custom_colors=self._drawing_custom_colors,
            highlight_style=curr_d_hl,
            frame_fill_enabled=curr_d_ff,
            frame_fill_opacity=curr_d_ffo,
            arrow_opacity=curr_d_aop,
            highlight_opacity=curr_d_hop,
            arrow_thickness=curr_d_thk,
            arrow_style=curr_d_st,
            custom_light=self._custom_board_light,
            custom_dark=self._custom_board_dark,
            custom_themes=self._custom_board_themes,
            piece_set=self._piece_set,
            piece_scale=self._piece_scale,
        )
        v_draw_pane.addWidget(self.creator_drawings_preview_widget, 0, Qt.AlignmentFlag.AlignLeft)

        lbl_draw_how = QLabel(tr_ui(
            "settings.drawings_controls_hint",
            "Rechtsklick = Feld markieren  ·  Rechtsklick + Ziehen = Pfeil zeichnen"
        ))
        lbl_draw_how.setWordWrap(True)
        lbl_draw_how.setStyleSheet(f"font-size: {scale(11)}px; font-weight: 600; color: #334155; border: none; background: transparent;")
        v_draw_pane.addWidget(lbl_draw_how)

        # Dynamic keybinding color legend below preview
        self._drawing_shortcut_grid = QGridLayout()
        self._drawing_shortcut_grid.setContentsMargins(0, 0, 0, 0)
        self._drawing_shortcut_grid.setHorizontalSpacing(scale(10))
        self._drawing_shortcut_grid.setVerticalSpacing(scale(4))
        self._drawing_shortcut_dots = {}
        self._drawing_shortcut_labels = {}
        for idx_c, col_key in enumerate(["green", "red", "yellow", "blue", "orange"]):
            w_pill = QWidget()
            w_pill.setAutoFillBackground(False)
            h_pill = QHBoxLayout(w_pill)
            h_pill.setContentsMargins(0, 0, 0, 0)
            h_pill.setSpacing(scale(5))
            dot = QLabel()
            dot.setFixedSize(scale(10), scale(10))
            lbl = QLabel()
            lbl.setStyleSheet(f"font-size: {scale(11)}px; font-weight: 500; color: #475569; border: none; background: transparent;")
            h_pill.addWidget(dot)
            h_pill.addWidget(lbl)
            h_pill.addStretch()
            self._drawing_shortcut_dots[col_key] = dot
            self._drawing_shortcut_labels[col_key] = lbl
            self._drawing_shortcut_grid.addWidget(w_pill, idx_c // 2, idx_c % 2)
        v_draw_pane.addLayout(self._drawing_shortcut_grid)

        # Right Controls Pane
        w_draw_controls = QWidget()
        v_draw_controls = QVBoxLayout(w_draw_controls)
        v_draw_controls.setContentsMargins(0, 0, 0, 0)
        v_draw_controls.setSpacing(0)

        self.combo_drawing_palette = NoWheelComboBox()
        self.combo_drawing_palette.setMinimumWidth(scale(185))
        self.combo_drawing_palette.addItem(tr_ui("settings.drawing_palette_modern", "Opening Fenix (Modern)"), "modern")
        self.combo_drawing_palette.addItem(tr_ui("settings.drawing_palette_lichess", "Lichess Klassisch"), "lichess")
        self.combo_drawing_palette.addItem(tr_ui("settings.drawing_palette_chessbase", "ChessBase Klassisch"), "chessbase")
        self.combo_drawing_palette.addItem(tr_ui("settings.drawing_palette_colorblind", "Farbenblind-freundlich"), "colorblind")
        self.combo_drawing_palette.addItem(tr_ui("settings.drawing_palette_custom", "Benutzerdefiniert…"), "custom")
        idx_dp = self.combo_drawing_palette.findData(curr_d_pal)
        if idx_dp >= 0:
            self.combo_drawing_palette.setCurrentIndex(idx_dp)
        self.combo_drawing_palette.currentIndexChanged.connect(self.on_drawing_style_changed)
        v_draw_controls.addWidget(self._make_compact_row(
            tr_ui("settings.drawing_palette", "Farbpalette:"),
            tr_ui("settings.drawing_palette_sub", "Behält die PGN-Standardfarben (Grün, Rot, Gelb, Blau, Orange) bei und passt den Farbstil an."),
            self.combo_drawing_palette,
        ))

        # Collapsible Custom Colors sub-panel (visible when "custom" palette is selected)
        self.w_custom_drawing_colors = QFrame()
        self.w_custom_drawing_colors.setObjectName("CustomDrawingColorsPanel")
        self.w_custom_drawing_colors.setStyleSheet(f"""
            QFrame#CustomDrawingColorsPanel {{
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: {scale(8)}px;
                margin: {scale(4)}px 0 {scale(6)}px 0;
            }}
        """)
        v_cust = QVBoxLayout(self.w_custom_drawing_colors)
        v_cust.setContentsMargins(scale(10), scale(8), scale(10), scale(8))
        v_cust.setSpacing(scale(6))

        lbl_pgn_info = QLabel(tr_ui(
            "settings.drawing_custom_pgn_info",
            "ℹ️ Schach-Standard (PGN [%cal] / [%csl]): Schachprogramme (ChessBase, Lichess, Chess.com) speichern "
            "Zeichnungen in festen Bedeutungs-Slots (Grün = Hauptidee, Rot = Drohung/Fehler, Gelb = Alternative, "
            "Blau = Nebenplan, Orange = Extra). Deine benutzerdefinierten Farben ändern nur die Darstellung bei dir — "
            "exportierte PGNs bleiben 100 % standardkompatibel."
        ))
        lbl_pgn_info.setWordWrap(True)
        lbl_pgn_info.setStyleSheet(f"font-size: {scale(10)}px; color: #475569; border: none; background: transparent;")
        v_cust.addWidget(lbl_pgn_info)

        h_cust_btns = QHBoxLayout()
        h_cust_btns.setContentsMargins(0, 0, 0, 0)
        h_cust_btns.setSpacing(scale(6))
        self._custom_drawing_color_buttons = {}
        slot_labels = {
            "green": tr_ui("settings.drawing_slot_green", "Grün"),
            "red": tr_ui("settings.drawing_slot_red", "Rot"),
            "yellow": tr_ui("settings.drawing_slot_yellow", "Gelb"),
            "blue": tr_ui("settings.drawing_slot_blue", "Blau"),
            "orange": tr_ui("settings.drawing_slot_orange", "Orange"),
        }
        for col_key, slot_name in slot_labels.items():
            btn = QPushButton()
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(scale(26))
            btn.clicked.connect(lambda _=False, ck=col_key: self.on_custom_drawing_color_clicked(ck))
            self._custom_drawing_color_buttons[col_key] = (btn, slot_name)
            h_cust_btns.addWidget(btn)
        h_cust_btns.addStretch()
        v_cust.addLayout(h_cust_btns)
        self._refresh_custom_drawing_color_buttons()
        self.w_custom_drawing_colors.setVisible(curr_d_pal == "custom")
        v_draw_controls.addWidget(self.w_custom_drawing_colors)

        # 2. Square highlight style
        self.combo_drawing_hl_style = NoWheelComboBox()
        self.combo_drawing_hl_style.setMinimumWidth(scale(185))
        self.combo_drawing_hl_style.addItem(tr_ui("settings.drawing_hl_circle", "Ring / Kreis (Standard)"), "circle")
        self.combo_drawing_hl_style.addItem(tr_ui("settings.drawing_hl_fill", "Gefülltes Feld (Chess.com / ChessBase)"), "fill")
        self.combo_drawing_hl_style.addItem(tr_ui("settings.drawing_hl_frame", "Abgerundeter Rahmen"), "frame")
        idx_dh = self.combo_drawing_hl_style.findData(curr_d_hl)
        if idx_dh >= 0:
            self.combo_drawing_hl_style.setCurrentIndex(idx_dh)
        self.combo_drawing_hl_style.currentIndexChanged.connect(self.on_drawing_style_changed)
        v_draw_controls.addWidget(self._make_compact_row(
            tr_ui("settings.drawing_hl_style", "Feld-Markierungsstil:"),
            tr_ui("settings.drawing_hl_style_sub", "Darstellung von markierten Feldern ([%csl]) im Creator und im Trainer."),
            self.combo_drawing_hl_style,
        ))

        # 2b. Conditional Rounded Frame inner-fill toggle + opacity slider (visible when "frame" is selected)
        self.chk_drawing_frame_fill = QCheckBox(tr_ui("settings.drawing_frame_fill_chk", "Füllung"))
        self.chk_drawing_frame_fill.setChecked(curr_d_ff)
        self.chk_drawing_frame_fill.toggled.connect(self.on_drawing_frame_fill_toggled)

        self.slider_drawing_frame_fill_op = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_drawing_frame_fill_op.setRange(0, 100)
        self.slider_drawing_frame_fill_op.setSingleStep(5)
        self.slider_drawing_frame_fill_op.setPageStep(10)
        self.slider_drawing_frame_fill_op.setFixedWidth(scale(120))
        self.slider_drawing_frame_fill_op.setValue(curr_d_ffo)
        self.slider_drawing_frame_fill_op.setEnabled(curr_d_ff)
        self.slider_drawing_frame_fill_op.valueChanged.connect(self.on_drawing_frame_fill_opacity_changed)

        self.lbl_drawing_frame_fill_op = QLabel(f"{curr_d_ffo}%")
        self.lbl_drawing_frame_fill_op.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_drawing_frame_fill_op.setEnabled(curr_d_ff)
        self.lbl_drawing_frame_fill_op.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        self.lbl_drawing_frame_fill_op.setFixedWidth(scale(50))

        w_frame_fill = QWidget()
        h_frame_fill = QHBoxLayout(w_frame_fill)
        h_frame_fill.setContentsMargins(0, 0, 0, 0)
        h_frame_fill.setSpacing(scale(8))
        h_frame_fill.addWidget(self.chk_drawing_frame_fill)
        h_frame_fill.addWidget(self.slider_drawing_frame_fill_op)
        h_frame_fill.addWidget(self.lbl_drawing_frame_fill_op)

        self.row_drawing_frame_fill = self._make_compact_row(
            tr_ui("settings.drawing_frame_fill", "Innenfüllung im Rahmen:"),
            tr_ui("settings.drawing_frame_fill_sub", "Legt fest, ob das Feld innerhalb des abgerundeten Rahmens farbig getönt wird und wie stark."),
            w_frame_fill,
        )
        self.row_drawing_frame_fill.setVisible(curr_d_hl == "frame")
        v_draw_controls.addWidget(self.row_drawing_frame_fill)

        # 3. Arrow shape style dropdown
        self.combo_drawing_arrow_style = self._create_arrow_style_combo(curr_d_st)
        self.combo_drawing_arrow_style.setMinimumWidth(scale(185))
        self.combo_drawing_arrow_style.currentIndexChanged.connect(self.on_drawing_style_changed)
        v_draw_controls.addWidget(self._make_compact_row(
            tr_ui("settings.arrow_style", "Pfeil-Stil:"),
            tr_ui("settings.drawing_arrow_style_sub", "Form der Kommentar-Pfeile auf dem Brett (Standard = Lichess-Stil)."),
            self.combo_drawing_arrow_style,
        ))

        # 4. Arrow thickness
        self.slider_drawing_thickness = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_drawing_thickness.setRange(0, 100)
        self.slider_drawing_thickness.setSingleStep(5)
        self.slider_drawing_thickness.setPageStep(10)
        self.slider_drawing_thickness.setFixedWidth(scale(150))
        self.slider_drawing_thickness.setValue(curr_d_thk)
        self.slider_drawing_thickness.valueChanged.connect(self.on_drawing_thickness_changed)

        self.lbl_drawing_thickness = QLabel(f"{round(drawing_thickness_to_scale(curr_d_thk) * 100)}%")
        self.lbl_drawing_thickness.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_drawing_thickness.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        self.lbl_drawing_thickness.setFixedWidth(scale(50))

        w_d_thk = QWidget()
        h_d_thk = QHBoxLayout(w_d_thk)
        h_d_thk.setContentsMargins(0, 0, 0, 0)
        h_d_thk.setSpacing(scale(8))
        h_d_thk.addWidget(self.slider_drawing_thickness)
        h_d_thk.addWidget(self.lbl_drawing_thickness)

        v_draw_controls.addWidget(self._make_compact_row(
            tr_ui("settings.drawing_thickness", "Pfeil-Stärke:"),
            tr_ui("settings.drawing_thickness_sub", "Stufenlose Breite für Kommentar-Pfeile (feine Steuerung um 100 %, stärkere Anpassung an den Rändern)."),
            w_d_thk,
        ))

        # 5. Arrow opacity
        self.slider_drawing_arrow_op = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_drawing_arrow_op.setRange(20, 100)
        self.slider_drawing_arrow_op.setSingleStep(5)
        self.slider_drawing_arrow_op.setPageStep(10)
        self.slider_drawing_arrow_op.setFixedWidth(scale(150))
        self.slider_drawing_arrow_op.setValue(curr_d_aop)
        self.slider_drawing_arrow_op.valueChanged.connect(self.on_drawing_arrow_opacity_changed)

        self.lbl_drawing_arrow_op = QLabel(f"{curr_d_aop}%")
        self.lbl_drawing_arrow_op.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_drawing_arrow_op.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        self.lbl_drawing_arrow_op.setFixedWidth(scale(50))

        w_d_aop = QWidget()
        h_d_aop = QHBoxLayout(w_d_aop)
        h_d_aop.setContentsMargins(0, 0, 0, 0)
        h_d_aop.setSpacing(scale(8))
        h_d_aop.addWidget(self.slider_drawing_arrow_op)
        h_d_aop.addWidget(self.lbl_drawing_arrow_op)

        v_draw_controls.addWidget(self._make_compact_row(
            tr_ui("settings.drawing_arrow_opacity", "Deckkraft Pfeile:"),
            tr_ui("settings.drawing_arrow_opacity_sub", "Transparenz für Kommentar-Pfeile ([%cal]) unabhängig von Feld-Markierungen."),
            w_d_aop,
        ))

        # 6. Square highlight opacity
        self.slider_drawing_hl_op = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_drawing_hl_op.setRange(20, 100)
        self.slider_drawing_hl_op.setSingleStep(5)
        self.slider_drawing_hl_op.setPageStep(10)
        self.slider_drawing_hl_op.setFixedWidth(scale(150))
        self.slider_drawing_hl_op.setValue(curr_d_hop)
        self.slider_drawing_hl_op.valueChanged.connect(self.on_drawing_hl_opacity_changed)

        self.lbl_drawing_hl_op = QLabel(f"{curr_d_hop}%")
        self.lbl_drawing_hl_op.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_drawing_hl_op.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        self.lbl_drawing_hl_op.setFixedWidth(scale(50))

        w_d_hop = QWidget()
        h_d_hop = QHBoxLayout(w_d_hop)
        h_d_hop.setContentsMargins(0, 0, 0, 0)
        h_d_hop.setSpacing(scale(8))
        h_d_hop.addWidget(self.slider_drawing_hl_op)
        h_d_hop.addWidget(self.lbl_drawing_hl_op)

        v_draw_controls.addWidget(self._make_compact_row(
            tr_ui("settings.drawing_hl_opacity", "Deckkraft Feld-Markierungen:"),
            tr_ui("settings.drawing_hl_opacity_sub", "Separate Transparenz für Kreise, Rahmen oder gefüllte Felder ([%csl])."),
            w_d_hop,
        ))

        # 7. Trainer visibility checkboxes (tight vertical stack so labels never clip on HiDPI)
        self.chk_drawings_learn_new = QCheckBox(tr_ui("settings.drawings_show_learn_new", "Beim Lernen neuer Züge"))
        self.chk_drawings_learn_new.setChecked(curr_d_learn)
        self.chk_drawings_learn_new.toggled.connect(self.on_drawing_visibility_changed)

        self.chk_drawings_review_end = QCheckBox(tr_ui("settings.drawings_show_review_end", "Am Variantenende (Gelernte Züge)"))
        self.chk_drawings_review_end.setChecked(curr_d_end)
        self.chk_drawings_review_end.toggled.connect(self.on_drawing_visibility_changed)

        w_d_vis = QWidget()
        v_d_vis = QVBoxLayout(w_d_vis)
        v_d_vis.setContentsMargins(0, 0, 0, 0)
        v_d_vis.setSpacing(scale(4))
        v_d_vis.addWidget(self.chk_drawings_learn_new)
        v_d_vis.addWidget(self.chk_drawings_review_end)

        v_draw_controls.addWidget(self._make_compact_row(
            tr_ui("settings.drawings_trainer_visibility", "Im Trainer anzeigen:"),
            tr_ui("settings.drawings_trainer_visibility_sub", "Steuert, wann im Creator eingegebene Pfeile und Feld-Markierungen beim Training eingeblendet werden."),
            w_d_vis,
            is_last=True,
        ))

        self._refresh_drawing_shortcut_legend()
        v_draw.addWidget(ResponsiveSplitCardBody(draw_preview_banner, w_draw_controls))
        layout.addWidget(g_drawings)

        # 🧭 Creator Move Arrows ("Zug-Pfeile anzeigen") Card
        g_cma = QGroupBox(tr_widget("settings.creator_move_arrows_title", "🧭 Zug-Pfeile (Creator)"))
        v_cma = QVBoxLayout(g_cma)
        v_cma.setContentsMargins(scale(14), scale(14), scale(14), scale(12))
        v_cma.setSpacing(0)

        curr_cma_color = self.get_setting("creator_move_arrow_color", "#143C96") or "#143C96"
        curr_cma_opacity = self.get_setting("creator_move_arrow_opacity", 87)
        curr_cma_opacity = 87 if curr_cma_opacity is None else max(10, min(100, int(curr_cma_opacity)))
        curr_cma_thk = normalize_drawing_thickness_slider(self.get_setting("creator_move_arrow_thickness", 50))
        curr_cma_st = self.get_setting("creator_move_arrow_style", "lichess") or "lichess"
        curr_cma_outline = self.get_setting("creator_move_arrow_outline", True)
        curr_cma_outline = True if curr_cma_outline is None else bool(curr_cma_outline)
        curr_cma_outline_w = self.get_setting("creator_move_arrow_outline_width", 40)
        curr_cma_outline_w = 40 if curr_cma_outline_w is None else max(20, min(250, int(curr_cma_outline_w)))
        curr_cma_prio_mode = self.get_setting("creator_move_arrow_prio_mode", "opacity") or "opacity"
        curr_cma_prio_op_str = self.get_setting("creator_move_arrow_prio_opacity_strength", 80)
        curr_cma_prio_op_str = 80 if curr_cma_prio_op_str is None else max(10, min(100, int(curr_cma_prio_op_str)))
        curr_cma_prio_thk_str = self.get_setting("creator_move_arrow_prio_thickness_strength", 55)
        curr_cma_prio_thk_str = 55 if curr_cma_prio_thk_str is None else max(10, min(100, int(curr_cma_prio_thk_str)))
        self._creator_move_arrow_color = str(curr_cma_color)

        cma_preview_banner = QFrame()
        cma_preview_banner.setObjectName("CreatorMoveArrowPreviewBanner")
        cma_preview_banner.setStyleSheet(f"""
            QFrame#CreatorMoveArrowPreviewBanner {{
                background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: {scale(10)}px;
            }}
        """)
        v_cma_pane = QVBoxLayout(cma_preview_banner)
        v_cma_pane.setContentsMargins(scale(12), scale(10), scale(12), scale(10))
        v_cma_pane.setSpacing(scale(8))

        h_cma_header = QHBoxLayout()
        h_cma_header.setContentsMargins(0, 0, 0, 0)
        h_cma_header.setSpacing(scale(8))
        lbl_cma_prev_title = QLabel(tr_ui("settings.solution_arrow_preview_title", "Live Pfeil-Vorschau"))
        lbl_cma_prev_title.setStyleSheet(f"font-size: {scale(13)}px; font-weight: 700; color: #0f172a; border: none; background: transparent;")
        h_cma_header.addWidget(lbl_cma_prev_title)
        h_cma_header.addStretch()

        self.btn_cma_reset = QPushButton(tr_ui("settings.solution_arrow_reset_btn", "Standard wiederherstellen"))
        self.btn_cma_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cma_reset.setFixedHeight(scale(24))
        self.btn_cma_reset.setToolTip(tr_ui("settings.creator_move_arrows_reset_tooltip", "Setzt alle Einstellungen für die Creator-Zug-Pfeile auf Standard zurück."))
        self.btn_cma_reset.setStyleSheet(f"""
            QPushButton {{
                background-color: #ffffff;
                color: #334155;
                border: 1px solid #cbd5e1;
                border-radius: {scale(6)}px;
                padding: {scale(1)}px {scale(8)}px;
                font-size: {scale(10)}px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: #f1f5f9;
                border-color: #64748b;
            }}
        """)
        self.btn_cma_reset.clicked.connect(self.on_creator_move_arrow_reset)
        h_cma_header.addWidget(self.btn_cma_reset)
        v_cma_pane.addLayout(h_cma_header)

        self.creator_move_arrow_preview_widget = CreatorMoveArrowPreviewWidget(
            theme_key=self.combo_theme.currentData() or "Braun (Klassisch)",
            arrow_color=self._creator_move_arrow_color,
            arrow_opacity=curr_cma_opacity,
            arrow_thickness=curr_cma_thk,
            arrow_style=curr_cma_st,
            arrow_outline=curr_cma_outline,
            arrow_outline_width=curr_cma_outline_w,
            prio_mode=curr_cma_prio_mode,
            prio_opacity_strength=curr_cma_prio_op_str,
            prio_thickness_strength=curr_cma_prio_thk_str,
            custom_light=self._custom_board_light,
            custom_dark=self._custom_board_dark,
            custom_themes=self._custom_board_themes,
            piece_set=self._piece_set,
            piece_scale=self._piece_scale,
        )
        v_cma_pane.addWidget(self.creator_move_arrow_preview_widget, 0, Qt.AlignmentFlag.AlignLeft)

        v_cma_legend = QVBoxLayout()
        v_cma_legend.setContentsMargins(0, 0, 0, 0)
        v_cma_legend.setSpacing(scale(4))

        self._lbl_cma_legend_high_dot = QLabel()
        self._lbl_cma_legend_high_dot.setFixedSize(scale(11), scale(11))
        lbl_cma_leg_high = QLabel(tr_ui("settings.creator_move_arrows_legend_high", "Oben: Höchste Pos.-Prio"))
        lbl_cma_leg_high.setStyleSheet(f"font-size: {scale(11)}px; font-weight: 600; color: #0f172a; border: none; background: transparent;")
        h_cma_leg_1 = QHBoxLayout()
        h_cma_leg_1.setContentsMargins(0, 0, 0, 0)
        h_cma_leg_1.setSpacing(scale(6))
        h_cma_leg_1.addWidget(self._lbl_cma_legend_high_dot)
        h_cma_leg_1.addWidget(lbl_cma_leg_high)
        h_cma_leg_1.addStretch()
        v_cma_legend.addLayout(h_cma_leg_1)

        self._lbl_cma_legend_low_dot = QLabel()
        self._lbl_cma_legend_low_dot.setFixedSize(scale(11), scale(11))
        lbl_cma_leg_low = QLabel(tr_ui("settings.creator_move_arrows_legend_low", "Unten: Niedrige Pos.-Prio"))
        lbl_cma_leg_low.setStyleSheet(f"font-size: {scale(11)}px; font-weight: 500; color: #475569; border: none; background: transparent;")
        h_cma_leg_2 = QHBoxLayout()
        h_cma_leg_2.setContentsMargins(0, 0, 0, 0)
        h_cma_leg_2.setSpacing(scale(6))
        h_cma_leg_2.addWidget(self._lbl_cma_legend_low_dot)
        h_cma_leg_2.addWidget(lbl_cma_leg_low)
        h_cma_leg_2.addStretch()
        v_cma_legend.addLayout(h_cma_leg_2)
        v_cma_pane.addLayout(v_cma_legend)

        # Right Controls Pane
        w_cma_controls = QWidget()
        v_cma_controls = QVBoxLayout(w_cma_controls)
        v_cma_controls.setContentsMargins(0, 0, 0, 0)
        v_cma_controls.setSpacing(0)

        self.btn_cma_color = QPushButton()
        self.btn_cma_color.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cma_color.setFixedHeight(scale(30))
        self.btn_cma_color.setMinimumWidth(scale(165))
        self.btn_cma_color.clicked.connect(self.on_creator_move_arrow_color_clicked)
        self._update_creator_move_arrow_color_button()

        v_cma_controls.addWidget(self._make_compact_row(
            tr_ui("settings.solution_arrow_color", "Pfeilfarbe:"),
            tr_ui("settings.creator_move_arrows_color_sub", "Beliebige Farbe für die Repertoire-Zug-Pfeile im Creator („Zug-Pfeile anzeigen“)."),
            self.btn_cma_color,
        ))

        self.combo_cma_prio_mode = NoWheelComboBox()
        self.combo_cma_prio_mode.setMinimumWidth(scale(220))
        self.combo_cma_prio_mode.addItem(tr_ui("settings.creator_move_arrows_prio_uniform", "Alle Pfeile gleich"), "uniform")
        self.combo_cma_prio_mode.addItem(tr_ui("settings.creator_move_arrows_prio_opacity", "Höhere Pos.-Prio dunkler"), "opacity")
        self.combo_cma_prio_mode.addItem(tr_ui("settings.creator_move_arrows_prio_thickness", "Höhere Pos.-Prio dicker"), "thickness")
        self.combo_cma_prio_mode.addItem(tr_ui("settings.creator_move_arrows_prio_both", "Höhere Pos.-Prio dunkler & dicker"), "both")
        idx_pm = self.combo_cma_prio_mode.findData(curr_cma_prio_mode)
        if idx_pm >= 0:
            self.combo_cma_prio_mode.setCurrentIndex(idx_pm)
        self.combo_cma_prio_mode.currentIndexChanged.connect(self.on_creator_move_arrow_prio_mode_changed)
        v_cma_controls.addWidget(self._make_compact_row(
            tr_ui("settings.creator_move_arrows_prio_mode", "Pos.-Prio-Gewichtung:"),
            tr_ui("settings.creator_move_arrows_prio_mode_sub", "Hebt Züge mit höherer Positions-Priorität über Deckkraft, Pfeil-Stärke oder beides hervor, oder stellt alle Pfeile einheitlich dar."),
            self.combo_cma_prio_mode,
        ))

        # Conditional strength slider: Opacity fade intensity (visible in "opacity" & "both")
        self.slider_cma_prio_op_strength = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_cma_prio_op_strength.setRange(10, 100)
        self.slider_cma_prio_op_strength.setSingleStep(5)
        self.slider_cma_prio_op_strength.setPageStep(10)
        self.slider_cma_prio_op_strength.setFixedWidth(scale(150))
        self.slider_cma_prio_op_strength.setValue(curr_cma_prio_op_str)
        self.slider_cma_prio_op_strength.valueChanged.connect(self.on_creator_move_arrow_prio_opacity_strength_changed)

        self.lbl_cma_prio_op_strength = QLabel(f"{curr_cma_prio_op_str}%")
        self.lbl_cma_prio_op_strength.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_cma_prio_op_strength.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        self.lbl_cma_prio_op_strength.setFixedWidth(scale(50))

        w_cma_pos = QWidget()
        h_cma_pos = QHBoxLayout(w_cma_pos)
        h_cma_pos.setContentsMargins(0, 0, 0, 0)
        h_cma_pos.setSpacing(scale(8))
        h_cma_pos.addWidget(self.slider_cma_prio_op_strength)
        h_cma_pos.addWidget(self.lbl_cma_prio_op_strength)

        self.row_cma_prio_op_strength = self._make_compact_row(
            tr_ui("settings.creator_move_arrows_prio_op_strength", "Prio-Verblassen:"),
            tr_ui("settings.creator_move_arrows_prio_op_strength_sub", "Steuert, wie stark Züge mit niedrigerer Pos.-Prio transparenter werden (höher = stärkerer Kontrast)."),
            w_cma_pos,
        )
        self.row_cma_prio_op_strength.setVisible(curr_cma_prio_mode in ("opacity", "both"))
        v_cma_controls.addWidget(self.row_cma_prio_op_strength)

        # Conditional strength slider: Thickness scaling intensity (visible in "thickness" & "both")
        self.slider_cma_prio_thk_strength = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_cma_prio_thk_strength.setRange(10, 100)
        self.slider_cma_prio_thk_strength.setSingleStep(5)
        self.slider_cma_prio_thk_strength.setPageStep(10)
        self.slider_cma_prio_thk_strength.setFixedWidth(scale(150))
        self.slider_cma_prio_thk_strength.setValue(curr_cma_prio_thk_str)
        self.slider_cma_prio_thk_strength.valueChanged.connect(self.on_creator_move_arrow_prio_thickness_strength_changed)

        self.lbl_cma_prio_thk_strength = QLabel(f"{curr_cma_prio_thk_str}%")
        self.lbl_cma_prio_thk_strength.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_cma_prio_thk_strength.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        self.lbl_cma_prio_thk_strength.setFixedWidth(scale(50))

        w_cma_pts = QWidget()
        h_cma_pts = QHBoxLayout(w_cma_pts)
        h_cma_pts.setContentsMargins(0, 0, 0, 0)
        h_cma_pts.setSpacing(scale(8))
        h_cma_pts.addWidget(self.slider_cma_prio_thk_strength)
        h_cma_pts.addWidget(self.lbl_cma_prio_thk_strength)

        self.row_cma_prio_thk_strength = self._make_compact_row(
            tr_ui("settings.creator_move_arrows_prio_thk_strength", "Prio-Größenunterschied:"),
            tr_ui("settings.creator_move_arrows_prio_thk_strength_sub", "Steuert, wie stark Züge mit niedrigerer Pos.-Prio schmaler dargestellt werden (höher = deutlicherer Größenunterschied)."),
            w_cma_pts,
        )
        self.row_cma_prio_thk_strength.setVisible(curr_cma_prio_mode in ("thickness", "both"))
        v_cma_controls.addWidget(self.row_cma_prio_thk_strength)

        self.combo_cma_style = self._create_arrow_style_combo(curr_cma_st)
        self.combo_cma_style.setMinimumWidth(scale(220))
        self.combo_cma_style.currentIndexChanged.connect(self.on_creator_move_arrow_style_changed)
        v_cma_controls.addWidget(self._make_compact_row(
            tr_ui("settings.arrow_style", "Pfeil-Stil:"),
            tr_ui("settings.creator_move_arrows_style_sub", "Form der Repertoire-Zug-Pfeile im Creator (Standard = Lichess-Stil)."),
            self.combo_cma_style,
        ))

        self.slider_cma_thickness = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_cma_thickness.setRange(0, 100)
        self.slider_cma_thickness.setSingleStep(5)
        self.slider_cma_thickness.setPageStep(10)
        self.slider_cma_thickness.setFixedWidth(scale(150))
        self.slider_cma_thickness.setValue(curr_cma_thk)
        self.slider_cma_thickness.valueChanged.connect(self.on_creator_move_arrow_thickness_changed)

        self.lbl_cma_thickness = QLabel(f"{round(drawing_thickness_to_scale(curr_cma_thk) * 100)}%")
        self.lbl_cma_thickness.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_cma_thickness.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        self.lbl_cma_thickness.setFixedWidth(scale(50))

        w_cma_thk = QWidget()
        h_cma_thk = QHBoxLayout(w_cma_thk)
        h_cma_thk.setContentsMargins(0, 0, 0, 0)
        h_cma_thk.setSpacing(scale(8))
        h_cma_thk.addWidget(self.slider_cma_thickness)
        h_cma_thk.addWidget(self.lbl_cma_thickness)

        v_cma_controls.addWidget(self._make_compact_row(
            tr_ui("settings.solution_arrow_thickness", "Pfeil-Stärke:"),
            tr_ui("settings.creator_move_arrows_thickness_sub", "Stufenlose Basis-Breite für Creator-Zug-Pfeile (im Modus „Höhere Pos.-Prio dicker“ die maximale Breite)."),
            w_cma_thk,
        ))

        self.slider_cma_opacity = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_cma_opacity.setRange(10, 100)
        self.slider_cma_opacity.setSingleStep(5)
        self.slider_cma_opacity.setPageStep(10)
        self.slider_cma_opacity.setFixedWidth(scale(150))
        self.slider_cma_opacity.setValue(curr_cma_opacity)
        self.slider_cma_opacity.valueChanged.connect(self.on_creator_move_arrow_opacity_changed)

        self.lbl_cma_opacity = QLabel(f"{curr_cma_opacity}%")
        self.lbl_cma_opacity.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_cma_opacity.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        self.lbl_cma_opacity.setFixedWidth(scale(50))

        w_cma_op = QWidget()
        h_cma_op = QHBoxLayout(w_cma_op)
        h_cma_op.setContentsMargins(0, 0, 0, 0)
        h_cma_op.setSpacing(scale(8))
        h_cma_op.addWidget(self.slider_cma_opacity)
        h_cma_op.addWidget(self.lbl_cma_opacity)

        v_cma_controls.addWidget(self._make_compact_row(
            tr_ui("settings.solution_arrow_opacity", "Deckkraft (Transparenz):"),
            tr_ui("settings.creator_move_arrows_opacity_sub", "Basis-Deckkraft für Creator-Zug-Pfeile (im Modus „Höhere Pos.-Prio dunkler“ die maximale Deckkraft)."),
            w_cma_op,
        ))

        self.chk_cma_outline = QCheckBox(tr_ui("settings.solution_arrow_outline_chk", "Aktiviert"))
        self.chk_cma_outline.setChecked(curr_cma_outline)
        self.chk_cma_outline.toggled.connect(self.on_creator_move_arrow_outline_toggled)

        self.slider_cma_outline_width = NoWheelSlider(Qt.Orientation.Horizontal)
        self.slider_cma_outline_width.setRange(20, 250)
        self.slider_cma_outline_width.setSingleStep(5)
        self.slider_cma_outline_width.setPageStep(20)
        self.slider_cma_outline_width.setFixedWidth(scale(115))
        self.slider_cma_outline_width.setValue(curr_cma_outline_w)
        self.slider_cma_outline_width.setEnabled(curr_cma_outline)
        self.slider_cma_outline_width.valueChanged.connect(self.on_creator_move_arrow_outline_width_changed)

        self.lbl_cma_outline_width = QLabel(f"{curr_cma_outline_w}%")
        self.lbl_cma_outline_width.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_cma_outline_width.setEnabled(curr_cma_outline)
        self.lbl_cma_outline_width.setStyleSheet(f"""
            background-color: #f1f5f9;
            color: #0f172a;
            border: 1px solid #e2e8f0;
            border-radius: {scale(6)}px;
            padding: {scale(2)}px {scale(6)}px;
            font-weight: 700;
            font-size: {scale(11)}px;
        """)
        self.lbl_cma_outline_width.setFixedWidth(scale(50))

        w_cma_out = QWidget()
        h_cma_out = QHBoxLayout(w_cma_out)
        h_cma_out.setContentsMargins(0, 0, 0, 0)
        h_cma_out.setSpacing(scale(8))
        h_cma_out.addWidget(self.chk_cma_outline)
        h_cma_out.addWidget(self.slider_cma_outline_width)
        h_cma_out.addWidget(self.lbl_cma_outline_width)

        v_cma_controls.addWidget(self._make_compact_row(
            tr_ui("settings.solution_arrow_outline", "Weiße Umrandung:"),
            tr_ui("settings.creator_move_arrows_outline_sub", "Zeichnet eine weiße Kontur um die Creator-Zug-Pfeile und steuert deren Breite unabhängig vom Trainings-Pfeil."),
            w_cma_out,
            is_last=True,
        ))

        v_cma.addWidget(ResponsiveSplitCardBody(cma_preview_banner, w_cma_controls))
        layout.addWidget(g_cma)

        layout.addStretch()

    def on_dark_mode_toggled(self, checked: bool):
        enabled = bool(checked)
        curr_enabled = bool(getattr(self, "_dark_mode_enabled", self.get_setting("dark_mode", False)))
        if enabled == curr_enabled:
            return

        title = tr_ui("settings.dark_mode_change_title", "Dark Mode")
        msg = tr_ui(
            "settings.dark_mode_restart_prompt",
            "Das Umschalten des Dark Mode erfordert einen Neustart des Programms. Möchtest du die Änderung jetzt übernehmen und das Programm neu starten?",
        )

        reply = QMessageBox.question(
            self,
            title,
            msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )

        if reply == QMessageBox.StandardButton.Yes:
            self._dark_mode_enabled = enabled
            self.set_setting("dark_mode", enabled)
            try:
                import os
                import json
                from opening_fenix.core.data_tools import get_user_dir
                config_path = os.path.join(get_user_dir(), "config.json")
                config = {}
                if os.path.exists(config_path):
                    with open(config_path, "r", encoding="utf-8") as f:
                        config = json.load(f)
                config["dark_mode"] = enabled
                with open(config_path, "w", encoding="utf-8") as f:
                    json.dump(config, f, indent=4)
            except Exception as e:
                logger.error(f"Failed to update dark_mode in config.json: {e}")

            self.restart_application()
        else:
            self.chk_dark_mode.blockSignals(True)
            self.chk_dark_mode.setChecked(curr_enabled)
            self.chk_dark_mode.blockSignals(False)

    def _update_dark_design_actions_visibility(self):
        from opening_fenix.gui.styles import is_dark_mode
        row = getattr(self, "dark_design_actions_row", None)
        chk_sep = getattr(self, "chk_dark_separate_design", None)
        if row is not None and chk_sep is not None:
            row.setVisible(bool(is_dark_mode() and chk_sep.isChecked()))

    def on_dark_separate_design_toggled(self, checked: bool):
        enabled = bool(checked)
        self.set_setting("dark_mode_separate_design", enabled)
        self._update_dark_design_actions_visibility()
        self._reload_appearance_controls()

    def on_dark_copy_from_light(self):
        from opening_fenix.gui.styles import DARK_MODE_DESIGN_KEYS
        from opening_fenix.core.services.update_service import save_config_dict

        cfg = self.get_config()
        copied = {}
        for k in DARK_MODE_DESIGN_KEYS:
            val = self.get_light_setting(k, None)
            if val is not None:
                copied[k] = dict(val) if isinstance(val, dict) else val
        cfg["dark_mode_design"] = copied
        save_config_dict(cfg)
        if self.main_window and hasattr(self.main_window, "config") and isinstance(self.main_window.config, dict):
            self.main_window.config["dark_mode_design"] = dict(copied)
        self._reload_appearance_controls()

    def on_dark_reset_defaults(self):
        from opening_fenix.gui.styles import DARK_MODE_DESIGN_DEFAULTS
        from opening_fenix.core.services.update_service import save_config_dict

        cfg = self.get_config()
        cfg["dark_mode_design"] = dict(DARK_MODE_DESIGN_DEFAULTS)
        save_config_dict(cfg)
        if self.main_window and hasattr(self.main_window, "config") and isinstance(self.main_window.config, dict):
            self.main_window.config["dark_mode_design"] = dict(DARK_MODE_DESIGN_DEFAULTS)
        self._reload_appearance_controls()

    def _reload_appearance_controls(self):
        """Refreshes the 4 visual design cards from the currently active design profile and applies live."""
        # Board theme & highlight
        if hasattr(self, "combo_theme"):
            self._custom_board_light = str(self.get_setting("custom_board_light", "#F0D9B5") or "#F0D9B5")
            self._custom_board_dark = str(self.get_setting("custom_board_dark", "#B58863") or "#B58863")
            t_val = self.get_setting("theme", "Braun (Klassisch)")
            if isinstance(t_val, str):
                t_val = normalize_text_encoding(t_val)
            self.combo_theme.blockSignals(True)
            idx = self.combo_theme.findData(t_val)
            if idx < 0:
                idx = self.combo_theme.findText(str(t_val))
            if idx >= 0:
                self.combo_theme.setCurrentIndex(idx)
            self.combo_theme.blockSignals(False)

        if hasattr(self, "combo_highlight"):
            self._custom_hl_color = str(self.get_setting("custom_highlight_color", "#FFFF00") or "#FFFF00")
            raw_hl_op = self.get_setting("custom_highlight_opacity", 39)
            self._custom_hl_opacity = 39 if raw_hl_op is None else max(15, min(90, int(raw_hl_op)))
            hl_val = self.get_setting("highlight_color", "Gelb (Standard)")
            if isinstance(hl_val, str):
                hl_val = normalize_text_encoding(hl_val)
            self.combo_highlight.blockSignals(True)
            idx_hl = self.combo_highlight.findData(hl_val)
            if idx_hl < 0:
                idx_hl = self.combo_highlight.findText(str(hl_val))
            if idx_hl >= 0:
                self.combo_highlight.setCurrentIndex(idx_hl)
            self.combo_highlight.blockSignals(False)

        if hasattr(self, "combo_piece_set"):
            p_val = str(self.get_setting("piece_set", DEFAULT_PIECE_SET) or DEFAULT_PIECE_SET)
            self._piece_set = p_val
            self.combo_piece_set.blockSignals(True)
            idx_p = self.combo_piece_set.findData(p_val)
            if idx_p >= 0:
                self.combo_piece_set.setCurrentIndex(idx_p)
            self.combo_piece_set.blockSignals(False)

        if hasattr(self, "_sync_custom_board_and_piece_controls"):
            self._sync_custom_board_and_piece_controls()
        if hasattr(self, "_refresh_custom_board_color_buttons"):
            self._refresh_custom_board_color_buttons()
        if hasattr(self, "_refresh_custom_highlight_controls"):
            self._refresh_custom_highlight_controls()
        if hasattr(self, "_apply_board_optics_live"):
            self._apply_board_optics_live()

        # Solution arrow
        self._solution_arrow_color = str(self.get_setting("solution_arrow_color", "#81CDFF") or "#81CDFF")
        if hasattr(self, "_update_solution_arrow_color_button"):
            self._update_solution_arrow_color_button()
        if hasattr(self, "combo_sol_arrow_style"):
            self.combo_sol_arrow_style.blockSignals(True)
            idx_s = self.combo_sol_arrow_style.findData(self.get_setting("solution_arrow_style", "lichess"))
            if idx_s >= 0:
                self.combo_sol_arrow_style.setCurrentIndex(idx_s)
            self.combo_sol_arrow_style.blockSignals(False)
        for attr, key, default in (
            ("slider_sol_arrow_thickness", "solution_arrow_thickness", 50),
            ("slider_sol_arrow_opacity", "solution_arrow_opacity", 90),
            ("slider_sol_arrow_outline_width", "solution_arrow_outline_width", 100),
        ):
            w = getattr(self, attr, None)
            if w is not None:
                v = self.get_setting(key, default)
                w.blockSignals(True)
                w.setValue(int(default if v is None else v))
                w.blockSignals(False)
        if hasattr(self, "chk_sol_arrow_outline"):
            v = self.get_setting("solution_arrow_outline", True)
            self.chk_sol_arrow_outline.blockSignals(True)
            self.chk_sol_arrow_outline.setChecked(True if v is None else bool(v))
            self.chk_sol_arrow_outline.blockSignals(False)
        if hasattr(self, "_apply_solution_arrow_settings"):
            self._apply_solution_arrow_settings()

        # Comment drawings
        raw_dc = self.get_setting("drawing_custom_colors", None)
        if isinstance(raw_dc, dict):
            self._drawing_custom_colors = dict(raw_dc)
        if hasattr(self, "_refresh_custom_drawing_color_buttons"):
            self._refresh_custom_drawing_color_buttons()
        for attr, key, default in (
            ("combo_drawing_palette", "drawing_palette", "modern"),
            ("combo_drawing_hl_style", "drawing_highlight_style", "frame"),
            ("combo_drawing_arrow_style", "drawing_arrow_style", "lichess"),
        ):
            w = getattr(self, attr, None)
            if w is not None:
                w.blockSignals(True)
                idx = w.findData(self.get_setting(key, default))
                if idx >= 0:
                    w.setCurrentIndex(idx)
                w.blockSignals(False)
        if hasattr(self, "chk_drawing_frame_fill"):
            v = self.get_setting("drawing_frame_fill_enabled", False)
            self.chk_drawing_frame_fill.blockSignals(True)
            self.chk_drawing_frame_fill.setChecked(False if v is None else bool(v))
            self.chk_drawing_frame_fill.blockSignals(False)
        for attr, key, default in (
            ("slider_drawing_frame_fill_opacity", "drawing_frame_fill_opacity", 15),
            ("slider_drawing_thickness", "drawing_arrow_thickness", 7),
            ("slider_drawing_arrow_opacity", "drawing_arrow_opacity", 100),
            ("slider_drawing_hl_opacity", "drawing_highlight_opacity", 100),
        ):
            w = getattr(self, attr, None)
            if w is not None:
                v = self.get_setting(key, default)
                w.blockSignals(True)
                w.setValue(int(default if v is None else v))
                w.blockSignals(False)
        if hasattr(self, "_apply_drawing_style_settings"):
            self._apply_drawing_style_settings()

        # Creator move arrows
        self._creator_move_arrow_color = str(self.get_setting("creator_move_arrow_color", "#143C96") or "#143C96")
        if hasattr(self, "_update_creator_move_arrow_color_button"):
            self._update_creator_move_arrow_color_button()
        for attr, key, default in (
            ("combo_cma_prio_mode", "creator_move_arrow_prio_mode", "opacity"),
            ("combo_cma_style", "creator_move_arrow_style", "lichess"),
        ):
            w = getattr(self, attr, None)
            if w is not None:
                w.blockSignals(True)
                idx = w.findData(self.get_setting(key, default))
                if idx >= 0:
                    w.setCurrentIndex(idx)
                w.blockSignals(False)
        for attr, key, default in (
            ("slider_cma_prio_opacity_strength", "creator_move_arrow_prio_opacity_strength", 80),
            ("slider_cma_prio_thickness_strength", "creator_move_arrow_prio_thickness_strength", 55),
            ("slider_cma_thickness", "creator_move_arrow_thickness", 50),
            ("slider_cma_opacity", "creator_move_arrow_opacity", 87),
            ("slider_cma_outline_width", "creator_move_arrow_outline_width", 40),
        ):
            w = getattr(self, attr, None)
            if w is not None:
                v = self.get_setting(key, default)
                w.blockSignals(True)
                w.setValue(int(default if v is None else v))
                w.blockSignals(False)
        if hasattr(self, "chk_cma_outline"):
            v = self.get_setting("creator_move_arrow_outline", True)
            self.chk_cma_outline.blockSignals(True)
            self.chk_cma_outline.setChecked(True if v is None else bool(v))
            self.chk_cma_outline.blockSignals(False)
        if hasattr(self, "_apply_creator_move_arrow_settings"):
            self._apply_creator_move_arrow_settings()

        # Also refresh open main/creator windows live
        if self.main_window and hasattr(self.main_window, "apply_theme"):
            try:
                self.main_window.apply_theme()
            except Exception:
                pass
        if self.main_window and hasattr(self.main_window, "apply_visual_settings"):
            try:
                self.main_window.apply_visual_settings()
            except Exception:
                pass

    def on_spellcheck_toggled(self, checked):
        from opening_fenix.core.spellcheck_service import get_spellcheck_service
        get_spellcheck_service().set_enabled(checked)
        if self.main_window and hasattr(self.main_window, '_refresh_spell_checkers'):
            self.main_window._refresh_spell_checkers()

    def _populate_theme_combo(self, select_theme=None):
        if not hasattr(self, 'combo_theme'):
            return
        prev_data = select_theme if select_theme is not None else self.combo_theme.currentData()
        self.combo_theme.blockSignals(True)
        self.combo_theme.clear()
        for t_key in THEMES.keys():
            self.combo_theme.addItem(tr_ui(f"themes.{t_key}", t_key), t_key)
        custom_themes = getattr(self, '_custom_board_themes', None) or {}
        for preset_name in sorted(custom_themes.keys(), key=lambda s: s.lower()):
            self.combo_theme.addItem(f"★ {preset_name}", f"user:{preset_name}")
        target = prev_data or "Braun (Klassisch)"
        if isinstance(target, str):
            target = normalize_text_encoding(target)
        idx = self.combo_theme.findData(target)
        if idx < 0:
            idx = self.combo_theme.findText(target)
        if idx < 0 and target in THEME_FALLBACKS:
            idx = self.combo_theme.findData(THEME_FALLBACKS[target])
        if idx >= 0:
            self.combo_theme.setCurrentIndex(idx)
        self.combo_theme.blockSignals(False)

    def _populate_piece_set_combo(self, select_set=None):
        if not hasattr(self, 'combo_piece_set'):
            return
        target = select_set if select_set is not None else (self.combo_piece_set.currentData() or DEFAULT_PIECE_SET)
        self.combo_piece_set.blockSignals(True)
        self.combo_piece_set.clear()
        for entry in list_available_piece_sets():
            sid = entry["id"]
            label = tr_ui(entry["label_key"], entry["fallback_label"]) if entry["label_key"] else entry["fallback_label"]
            icon = make_piece_set_preview_icon(sid, size_px=max(16, scale(18)))
            self.combo_piece_set.addItem(icon, label, sid)
        idx = self.combo_piece_set.findData(target)
        if idx < 0:
            idx = self.combo_piece_set.findData(DEFAULT_PIECE_SET)
        if idx >= 0:
            self.combo_piece_set.setCurrentIndex(idx)
        self.combo_piece_set.blockSignals(False)

    def _make_swatch_button_style(self, hex_color: str, label_text: str, btn: QPushButton):
        c = QColor(str(hex_color))
        if not c.isValid():
            c = QColor("#F0D9B5")
        sw_px = max(13, scale(13))
        pix = QPixmap(sw_px * 2, sw_px * 2)
        pix.fill(Qt.GlobalColor.transparent)
        pix.setDevicePixelRatio(2)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(c)
        p.setPen(QPen(QColor(15, 23, 42, 70), 1.0))
        p.drawRoundedRect(QRectF(0.5, 0.5, sw_px - 1, sw_px - 1), 3.0, 3.0)
        p.end()
        btn.setIcon(QIcon(pix))
        btn.setIconSize(QSize(sw_px, sw_px))
        btn.setText(f" {label_text}")
        btn.setToolTip(c.name().upper())
        btn.setStyleSheet(f"""
            QPushButton {{
                background-color: #ffffff;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: {scale(6)}px;
                padding: {scale(2)}px {scale(10)}px;
                font-size: {scale(11)}px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: #f1f5f9;
                border-color: #64748b;
            }}
        """)

    def _refresh_custom_board_color_buttons(self):
        theme_data = self.combo_theme.currentData() if hasattr(self, 'combo_theme') else None
        is_custom = theme_data == CUSTOM_THEME_KEY
        is_user_preset = isinstance(theme_data, str) and theme_data.startswith("user:")
        if hasattr(self, 'w_custom_board_colors') and self.w_custom_board_colors:
            self.w_custom_board_colors.setVisible(is_custom or is_user_preset)
        if hasattr(self, 'btn_delete_board_preset') and self.btn_delete_board_preset:
            self.btn_delete_board_preset.setVisible(is_user_preset)
        c_light, c_dark = resolve_board_theme_colors(
            theme_data or CUSTOM_THEME_KEY,
            custom_light=getattr(self, '_custom_board_light', "#F0D9B5"),
            custom_dark=getattr(self, '_custom_board_dark', "#B58863"),
            custom_themes=getattr(self, '_custom_board_themes', {}),
        )
        if hasattr(self, 'btn_custom_board_light') and self.btn_custom_board_light:
            self._make_swatch_button_style(
                c_light.name().upper(),
                tr_ui("settings.custom_light_squares", "Helle Felder"),
                self.btn_custom_board_light,
            )
        if hasattr(self, 'btn_custom_board_dark') and self.btn_custom_board_dark:
            self._make_swatch_button_style(
                c_dark.name().upper(),
                tr_ui("settings.custom_dark_squares", "Dunkle Felder"),
                self.btn_custom_board_dark,
            )

    def _refresh_custom_highlight_controls(self):
        hl_data = self.combo_highlight.currentData() if hasattr(self, 'combo_highlight') else None
        if hasattr(self, 'w_custom_highlight') and self.w_custom_highlight:
            self.w_custom_highlight.setVisible(hl_data == CUSTOM_HIGHLIGHT_KEY)
        if hasattr(self, 'btn_custom_highlight_color') and self.btn_custom_highlight_color:
            col_hex = getattr(self, '_custom_hl_color', "#FFFF00") or "#FFFF00"
            self._make_swatch_button_style(
                col_hex,
                tr_ui("settings.custom_highlight_color_btn", "Farbe"),
                self.btn_custom_highlight_color,
            )
        if hasattr(self, 'slider_custom_highlight_opacity') and self.slider_custom_highlight_opacity:
            op = getattr(self, '_custom_hl_opacity', 39)
            self.slider_custom_highlight_opacity.blockSignals(True)
            self.slider_custom_highlight_opacity.setValue(op)
            self.slider_custom_highlight_opacity.blockSignals(False)
            if hasattr(self, 'lbl_custom_highlight_opacity') and self.lbl_custom_highlight_opacity:
                self.lbl_custom_highlight_opacity.setText(f"{op}%")

    def _apply_board_optics_live(self):
        theme_name = self.combo_theme.currentData() or self.combo_theme.currentText()
        hl_name = self.combo_highlight.currentData() or self.combo_highlight.currentText()
        c_light = getattr(self, '_custom_board_light', None)
        c_dark = getattr(self, '_custom_board_dark', None)
        c_themes = getattr(self, '_custom_board_themes', {})
        c_hl_hex = getattr(self, '_custom_hl_color', None)
        c_hl_op = getattr(self, '_custom_hl_opacity', 39)
        p_set = getattr(self, '_piece_set', DEFAULT_PIECE_SET)
        p_scale = getattr(self, '_piece_scale', 100)

        if hasattr(self, 'board_preview_widget') and self.board_preview_widget:
            self.board_preview_widget.set_preview_state(
                theme_key=theme_name,
                hl_key=hl_name,
                custom_light=c_light,
                custom_dark=c_dark,
                custom_themes=c_themes,
                custom_hl_hex=c_hl_hex,
                custom_hl_opacity=c_hl_op,
                piece_set=p_set,
                piece_scale=p_scale,
            )
        if hasattr(self, 'solution_arrow_preview_widget') and self.solution_arrow_preview_widget:
            self.solution_arrow_preview_widget.set_preview_state(
                theme_key=theme_name,
                custom_light=c_light,
                custom_dark=c_dark,
                custom_themes=c_themes,
                piece_set=p_set,
                piece_scale=p_scale,
            )
        if hasattr(self, 'creator_drawings_preview_widget') and self.creator_drawings_preview_widget:
            self.creator_drawings_preview_widget.set_preview_state(
                theme_key=theme_name,
                custom_light=c_light,
                custom_dark=c_dark,
                custom_themes=c_themes,
                piece_set=p_set,
                piece_scale=p_scale,
            )
        if hasattr(self, 'creator_move_arrow_preview_widget') and self.creator_move_arrow_preview_widget:
            self.creator_move_arrow_preview_widget.set_preview_state(
                theme_key=theme_name,
                custom_light=c_light,
                custom_dark=c_dark,
                custom_themes=c_themes,
                piece_set=p_set,
                piece_scale=p_scale,
            )

        if self.main_window and hasattr(self.main_window, 'apply_theme'):
            self.main_window.apply_theme()

        def _update_board_widget(bw):
            if hasattr(bw, 'set_theme'):
                bw.set_theme(theme_name, custom_light=c_light, custom_dark=c_dark, custom_themes=c_themes)
            if hasattr(bw, 'set_highlight_color'):
                bw.set_highlight_color(hl_name, custom_hex=c_hl_hex, custom_opacity_pct=c_hl_op)
            if hasattr(bw, 'set_piece_set'):
                bw.set_piece_set(p_set, piece_scale=p_scale)

        if self.main_window and hasattr(self.main_window, 'board_widget') and self.main_window.board_widget:
            _update_board_widget(self.main_window.board_widget)

        app = QApplication.instance()
        if app:
            for w in app.topLevelWidgets():
                try:
                    if not sip.isdeleted(w) and hasattr(w, 'board_widget') and w.board_widget is not None:
                        _update_board_widget(w.board_widget)
                except Exception:
                    pass

    def _sync_custom_board_and_piece_controls(self):
        self._custom_board_light = str(self.get_setting("custom_board_light", "#F0D9B5") or "#F0D9B5")
        self._custom_board_dark = str(self.get_setting("custom_board_dark", "#B58863") or "#B58863")
        raw_c_themes = self.get_setting("custom_board_themes", {})
        self._custom_board_themes = dict(raw_c_themes) if isinstance(raw_c_themes, dict) else {}
        self._custom_hl_color = str(self.get_setting("custom_highlight_color", "#FFFF00") or "#FFFF00")
        raw_hl_op = self.get_setting("custom_highlight_opacity", 39)
        self._custom_hl_opacity = 39 if raw_hl_op is None else max(15, min(90, int(raw_hl_op)))
        self._piece_set = str(self.get_setting("piece_set", DEFAULT_PIECE_SET) or DEFAULT_PIECE_SET)
        self._piece_scale = clamp_piece_scale(self.get_setting("piece_scale", 100))

        current_theme = self.get_setting("theme", "Braun (Klassisch)")
        self._populate_theme_combo(select_theme=current_theme)
        self._refresh_custom_board_color_buttons()
        self._refresh_custom_highlight_controls()
        self._populate_piece_set_combo(select_set=self._piece_set)
        if hasattr(self, 'btn_delete_piece_set') and self.btn_delete_piece_set:
            self.btn_delete_piece_set.setVisible(is_custom_piece_set(self._piece_set))
        if hasattr(self, 'slider_piece_scale') and self.slider_piece_scale:
            self.slider_piece_scale.blockSignals(True)
            self.slider_piece_scale.setValue(self._piece_scale)
            self.slider_piece_scale.blockSignals(False)
            if hasattr(self, 'lbl_piece_scale') and self.lbl_piece_scale:
                self.lbl_piece_scale.setText(f"{self._piece_scale}%")
        self._apply_board_optics_live()

    def on_theme_changed(self, *args):
        theme_name = self.combo_theme.currentData() or self.combo_theme.currentText()
        self.set_setting("theme", theme_name)
        self._refresh_custom_board_color_buttons()
        self._apply_board_optics_live()

    def on_highlight_color_changed(self, *args):
        color_name = self.combo_highlight.currentData() or self.combo_highlight.currentText()
        self.set_setting("highlight_color", color_name)
        self._refresh_custom_highlight_controls()
        self._apply_board_optics_live()

    def _on_custom_board_color_clicked(self, is_light: bool):
        theme_data = self.combo_theme.currentData()
        if isinstance(theme_data, str) and theme_data.startswith("user:"):
            c_light, c_dark = resolve_board_theme_colors(
                theme_data,
                custom_light=self._custom_board_light,
                custom_dark=self._custom_board_dark,
                custom_themes=self._custom_board_themes,
            )
            self._custom_board_light = c_light.name().upper()
            self._custom_board_dark = c_dark.name().upper()
            self.set_setting("custom_board_light", self._custom_board_light)
            self.set_setting("custom_board_dark", self._custom_board_dark)
            self.combo_theme.blockSignals(True)
            idx = self.combo_theme.findData(CUSTOM_THEME_KEY)
            if idx >= 0:
                self.combo_theme.setCurrentIndex(idx)
            self.combo_theme.blockSignals(False)
            self.set_setting("theme", CUSTOM_THEME_KEY)

        orig_hex = self._custom_board_light if is_light else self._custom_board_dark
        current = QColor(orig_hex)
        if not current.isValid():
            current = QColor("#F0D9B5" if is_light else "#B58863")

        dlg = QColorDialog(current, self)
        dlg.setWindowTitle(
            tr_ui("settings.custom_light_squares", "Helle Felder")
            if is_light
            else tr_ui("settings.custom_dark_squares", "Dunkle Felder")
        )
        dlg.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog, True)

        def _on_live(col: QColor):
            if col.isValid():
                if is_light:
                    self._custom_board_light = col.name().upper()
                else:
                    self._custom_board_dark = col.name().upper()
                self._refresh_custom_board_color_buttons()
                self._apply_board_optics_live()

        dlg.currentColorChanged.connect(_on_live)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selectedColor().isValid():
            chosen = dlg.selectedColor().name().upper()
            if is_light:
                self._custom_board_light = chosen
                self.set_setting("custom_board_light", chosen)
            else:
                self._custom_board_dark = chosen
                self.set_setting("custom_board_dark", chosen)
        else:
            if is_light:
                self._custom_board_light = orig_hex
            else:
                self._custom_board_dark = orig_hex
        self._refresh_custom_board_color_buttons()
        self._apply_board_optics_live()

    def _on_save_board_preset_clicked(self):
        name, ok = QInputDialog.getText(
            self,
            tr_ui("settings.save_board_preset_title", "Brett-Vorlage speichern"),
            tr_ui("settings.save_board_preset_prompt", "Name für deine Farbvorlage:"),
        )
        if not ok or not name or not name.strip():
            return
        preset_name = name.strip()
        c_light, c_dark = resolve_board_theme_colors(
            self.combo_theme.currentData() or CUSTOM_THEME_KEY,
            custom_light=self._custom_board_light,
            custom_dark=self._custom_board_dark,
            custom_themes=self._custom_board_themes,
        )
        self._custom_board_themes[preset_name] = {
            "light": c_light.name().upper(),
            "dark": c_dark.name().upper(),
        }
        self.set_setting("custom_board_themes", dict(self._custom_board_themes))
        user_key = f"user:{preset_name}"
        self.set_setting("theme", user_key)
        self._populate_theme_combo(select_theme=user_key)
        self._refresh_custom_board_color_buttons()
        self._apply_board_optics_live()

    def _on_delete_board_preset_clicked(self):
        theme_data = self.combo_theme.currentData()
        if not isinstance(theme_data, str) or not theme_data.startswith("user:"):
            return
        preset_name = theme_data[5:]
        if preset_name in self._custom_board_themes:
            self._custom_board_themes.pop(preset_name, None)
            self.set_setting("custom_board_themes", dict(self._custom_board_themes))
        self.set_setting("theme", CUSTOM_THEME_KEY)
        self._populate_theme_combo(select_theme=CUSTOM_THEME_KEY)
        self._refresh_custom_board_color_buttons()
        self._apply_board_optics_live()

    def _on_custom_highlight_color_clicked(self):
        orig_hex = self._custom_hl_color or "#FFFF00"
        current = QColor(orig_hex)
        if not current.isValid():
            current = QColor("#FFFF00")
        dlg = QColorDialog(current, self)
        dlg.setWindowTitle(tr_ui("settings.custom_highlight_dlg_title", "Hervorhebungsfarbe auswählen"))
        dlg.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog, True)

        def _on_live(col: QColor):
            if col.isValid():
                self._custom_hl_color = col.name().upper()
                self._refresh_custom_highlight_controls()
                self._apply_board_optics_live()

        dlg.currentColorChanged.connect(_on_live)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selectedColor().isValid():
            self._custom_hl_color = dlg.selectedColor().name().upper()
            self.set_setting("custom_highlight_color", self._custom_hl_color)
        else:
            self._custom_hl_color = orig_hex
        self._refresh_custom_highlight_controls()
        self._apply_board_optics_live()

    def _on_custom_highlight_opacity_changed(self, value: int):
        val = max(15, min(90, int(value)))
        self._custom_hl_opacity = val
        if hasattr(self, 'lbl_custom_highlight_opacity') and self.lbl_custom_highlight_opacity:
            self.lbl_custom_highlight_opacity.setText(f"{val}%")
        self.set_setting("custom_highlight_opacity", val)
        self._apply_board_optics_live()

    def _on_piece_set_changed(self, *args):
        sid = self.combo_piece_set.currentData() or DEFAULT_PIECE_SET
        self._piece_set = sid
        self.set_setting("piece_set", sid)
        if hasattr(self, 'btn_delete_piece_set') and self.btn_delete_piece_set:
            self.btn_delete_piece_set.setVisible(is_custom_piece_set(sid))
        self._apply_board_optics_live()

    def _on_import_piece_set_zip(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr_ui("settings.piece_import_zip_title", "Figurensatz-ZIP auswählen"),
            "",
            "ZIP (*.zip)",
        )
        if path:
            default_name = os.path.splitext(os.path.basename(path))[0]
            self._run_piece_set_import(path, default_name)

    def _on_import_piece_set_folder(self):
        path = QFileDialog.getExistingDirectory(
            self,
            tr_ui("settings.piece_import_folder_title", "Figurensatz-Ordner auswählen"),
        )
        if path:
            default_name = os.path.basename(os.path.abspath(path))
            self._run_piece_set_import(path, default_name)

    def _run_piece_set_import(self, source_path: str, default_name: str):
        name, ok = QInputDialog.getText(
            self,
            tr_ui("settings.piece_import_name_title", "Figurensatz benennen"),
            tr_ui("settings.piece_import_name_prompt", "Name für den importierten Figurensatz:"),
            text=default_name,
        )
        if not ok or not name or not name.strip():
            return
        success, msg, new_id = import_custom_piece_set(source_path, set_name=name.strip())
        if not success or not new_id:
            QMessageBox.warning(
                self,
                tr_ui("settings.piece_import_error_title", "Import fehlgeschlagen"),
                msg,
            )
            return
        self._piece_set = new_id
        self.set_setting("piece_set", new_id)
        self._populate_piece_set_combo(select_set=new_id)
        if hasattr(self, 'btn_delete_piece_set') and self.btn_delete_piece_set:
            self.btn_delete_piece_set.setVisible(True)
        self._apply_board_optics_live()

    def _on_delete_piece_set_clicked(self):
        sid = self.combo_piece_set.currentData()
        if not is_custom_piece_set(sid):
            return
        name = sid[len("custom:"):]
        reply = QMessageBox.question(
            self,
            tr_ui("settings.piece_delete_confirm_title", "Figurensatz löschen"),
            tr_ui("settings.piece_delete_confirm_msg", "Möchtest du den Figurensatz '{name}' wirklich löschen?", name=name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        delete_custom_piece_set(sid)
        self._piece_set = DEFAULT_PIECE_SET
        self.set_setting("piece_set", DEFAULT_PIECE_SET)
        self._populate_piece_set_combo(select_set=DEFAULT_PIECE_SET)
        if hasattr(self, 'btn_delete_piece_set') and self.btn_delete_piece_set:
            self.btn_delete_piece_set.setVisible(False)
        self._apply_board_optics_live()

    def _on_piece_scale_changed(self, value: int):
        val = clamp_piece_scale(value)
        self._piece_scale = val
        if hasattr(self, 'lbl_piece_scale') and self.lbl_piece_scale:
            self.lbl_piece_scale.setText(f"{val}%")
        self.set_setting("piece_scale", val)
        self._apply_board_optics_live()

    def on_legal_moves_toggled(self, checked: bool):
        self.set_setting("show_legal_moves", bool(checked))
        if self.main_window and hasattr(self.main_window, 'board_widget') and hasattr(self.main_window.board_widget, 'set_show_legal_moves'):
            self.main_window.board_widget.set_show_legal_moves(bool(checked))
        app = QApplication.instance()
        if app:
            for w in app.topLevelWidgets():
                try:
                    if not sip.isdeleted(w) and hasattr(w, 'board_widget') and hasattr(w.board_widget, 'set_show_legal_moves'):
                        w.board_widget.set_show_legal_moves(bool(checked))
                except Exception:
                    pass

    def _update_solution_arrow_color_button(self):
        if not hasattr(self, 'btn_sol_arrow_color') or not self.btn_sol_arrow_color:
            return
        col_hex = (getattr(self, '_solution_arrow_color', '#81CDFF') or '#81CDFF').upper()
        c = QColor(col_hex)
        if not c.isValid():
            c = QColor('#81CDFF')
            col_hex = '#81CDFF'
        sw_px = max(14, scale(14))
        pix = QPixmap(sw_px * 2, sw_px * 2)
        pix.fill(Qt.GlobalColor.transparent)
        pix.setDevicePixelRatio(2)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(c)
        p.setPen(QPen(QColor(15, 23, 42, 70), 1.0))
        p.drawRoundedRect(QRectF(0.5, 0.5, sw_px - 1, sw_px - 1), 3.5, 3.5)
        p.end()
        self.btn_sol_arrow_color.setIcon(QIcon(pix))
        self.btn_sol_arrow_color.setIconSize(QSize(sw_px, sw_px))
        if col_hex == "#81CDFF":
            label_text = tr_ui("settings.solution_arrow_color_sky_blue", "Himmelblau")
        else:
            label_text = col_hex
        self.btn_sol_arrow_color.setText(f"  {label_text}")
        self.btn_sol_arrow_color.setToolTip(col_hex)
        self.btn_sol_arrow_color.setStyleSheet(f"""
            QPushButton {{
                background-color: #ffffff;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: {scale(6)}px;
                padding: {scale(2)}px {scale(10)}px;
                font-size: {scale(12)}px;
                font-weight: 600;
                text-align: left;
            }}
            QPushButton:hover {{
                background-color: #f8fafc;
                border-color: #64748b;
            }}
        """)
        if hasattr(self, '_lbl_legend_hint_dot') and self._lbl_legend_hint_dot:
            self._lbl_legend_hint_dot.setStyleSheet(
                f"background-color: {col_hex}; border: 1px solid rgba(15, 23, 42, 0.25); border-radius: {scale(3)}px;"
            )

    def _create_arrow_style_combo(self, current_style: str = "lichess") -> NoWheelComboBox:
        """Creates a localized arrow-shape selector defaulting to Lichess style."""
        combo = NoWheelComboBox()
        combo.setMinimumWidth(scale(220))
        combo.addItem(tr_ui("settings.arrow_style_lichess", "Lichess (Standard)"), "lichess")
        combo.addItem(tr_ui("settings.arrow_style_chessbase", "ChessBase (Verjüngt)"), "chessbase")
        combo.addItem(tr_ui("settings.arrow_style_chevron", "Modern / Spitz (Chevron)"), "chevron")
        combo.addItem(tr_ui("settings.arrow_style_hollow", "Hohl / Kontur (Umriss)"), "hollow")
        idx = combo.findData(current_style)
        if idx >= 0:
            combo.setCurrentIndex(idx)
        return combo

    def _apply_solution_arrow_settings(self):
        col = getattr(self, '_solution_arrow_color', '#81CDFF') or '#81CDFF'
        opacity = self.slider_sol_arrow_opacity.value() if hasattr(self, 'slider_sol_arrow_opacity') else 90
        outline = self.chk_sol_arrow_outline.isChecked() if hasattr(self, 'chk_sol_arrow_outline') else True
        outline_width = self.slider_sol_arrow_outline_width.value() if hasattr(self, 'slider_sol_arrow_outline_width') else 100
        thickness = self.slider_sol_arrow_thickness.value() if hasattr(self, 'slider_sol_arrow_thickness') else 50
        style = self.combo_sol_arrow_style.currentData() if hasattr(self, 'combo_sol_arrow_style') else "lichess"

        if hasattr(self, 'solution_arrow_preview_widget') and self.solution_arrow_preview_widget:
            theme_name = self.combo_theme.currentData() if hasattr(self, 'combo_theme') else None
            self.solution_arrow_preview_widget.set_preview_state(
                theme_key=theme_name,
                arrow_color=col,
                arrow_opacity=opacity,
                arrow_outline=outline,
                arrow_outline_width=outline_width,
                arrow_thickness=thickness,
                arrow_style=style,
            )
        if self.main_window and hasattr(self.main_window, 'board_widget') and hasattr(self.main_window.board_widget, 'set_solution_arrow_style'):
            self.main_window.board_widget.set_solution_arrow_style(
                color=col, opacity=opacity, outline=outline, outline_width=outline_width, thickness=thickness, style=style
            )
        app = QApplication.instance()
        if app:
            for w in app.topLevelWidgets():
                try:
                    if not sip.isdeleted(w) and hasattr(w, 'board_widget') and hasattr(w.board_widget, 'set_solution_arrow_style'):
                        w.board_widget.set_solution_arrow_style(
                            color=col, opacity=opacity, outline=outline, outline_width=outline_width, thickness=thickness, style=style
                        )
                except Exception:
                    pass

    def on_solution_arrow_color_clicked(self):
        original_hex = getattr(self, '_solution_arrow_color', '#81CDFF') or '#81CDFF'
        current = QColor(original_hex)
        if not current.isValid():
            current = QColor('#81CDFF')
            original_hex = '#81CDFF'

        dlg = QColorDialog(current, self)
        dlg.setWindowTitle(tr_ui("settings.solution_arrow_color_dlg_title", "Pfeilfarbe auswählen"))
        dlg.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog, True)

        def _on_live_color(col: QColor):
            if col.isValid():
                self._solution_arrow_color = col.name().upper()
                self._update_solution_arrow_color_button()
                self._apply_solution_arrow_settings()

        dlg.currentColorChanged.connect(_on_live_color)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selectedColor().isValid():
            self._solution_arrow_color = dlg.selectedColor().name().upper()
            self.set_setting("solution_arrow_color", self._solution_arrow_color)
            self._update_solution_arrow_color_button()
            self._apply_solution_arrow_settings()
        else:
            # Revert live preview back to the original color on Cancel
            self._solution_arrow_color = original_hex
            self._update_solution_arrow_color_button()
            self._apply_solution_arrow_settings()

    def on_solution_arrow_reset(self):
        """Resets all move-hint arrow settings to the Sky Blue (#81CDFF), Lichess style, 100% thickness, 90% opacity, white outline preset."""
        self._solution_arrow_color = "#81CDFF"
        self.set_setting("solution_arrow_color", "#81CDFF")
        self.set_setting("solution_arrow_style", "lichess")
        self.set_setting("solution_arrow_thickness", 50)
        self.set_setting("solution_arrow_opacity", 90)
        self.set_setting("solution_arrow_outline", True)
        self.set_setting("solution_arrow_outline_width", 100)
        self._update_solution_arrow_color_button()
        if hasattr(self, 'combo_sol_arrow_style') and self.combo_sol_arrow_style:
            idx_ss = self.combo_sol_arrow_style.findData("lichess")
            if idx_ss >= 0:
                self.combo_sol_arrow_style.blockSignals(True)
                self.combo_sol_arrow_style.setCurrentIndex(idx_ss)
                self.combo_sol_arrow_style.blockSignals(False)
        if hasattr(self, 'slider_sol_arrow_thickness') and self.slider_sol_arrow_thickness:
            self.slider_sol_arrow_thickness.blockSignals(True)
            self.slider_sol_arrow_thickness.setValue(50)
            self.slider_sol_arrow_thickness.blockSignals(False)
        if hasattr(self, 'lbl_sol_arrow_thickness') and self.lbl_sol_arrow_thickness:
            self.lbl_sol_arrow_thickness.setText("100%")
        if hasattr(self, 'slider_sol_arrow_opacity') and self.slider_sol_arrow_opacity:
            self.slider_sol_arrow_opacity.blockSignals(True)
            self.slider_sol_arrow_opacity.setValue(90)
            self.slider_sol_arrow_opacity.blockSignals(False)
        if hasattr(self, 'lbl_sol_arrow_opacity') and self.lbl_sol_arrow_opacity:
            self.lbl_sol_arrow_opacity.setText("90%")
        if hasattr(self, 'chk_sol_arrow_outline') and self.chk_sol_arrow_outline:
            self.chk_sol_arrow_outline.blockSignals(True)
            self.chk_sol_arrow_outline.setChecked(True)
            self.chk_sol_arrow_outline.blockSignals(False)
        if hasattr(self, 'slider_sol_arrow_outline_width') and self.slider_sol_arrow_outline_width:
            self.slider_sol_arrow_outline_width.blockSignals(True)
            self.slider_sol_arrow_outline_width.setValue(100)
            self.slider_sol_arrow_outline_width.setEnabled(True)
            self.slider_sol_arrow_outline_width.blockSignals(False)
        if hasattr(self, 'lbl_sol_arrow_outline_width') and self.lbl_sol_arrow_outline_width:
            self.lbl_sol_arrow_outline_width.setText("100%")
            self.lbl_sol_arrow_outline_width.setEnabled(True)
        self._apply_solution_arrow_settings()

    def on_solution_arrow_style_changed(self, *args):
        if hasattr(self, 'combo_sol_arrow_style'):
            self.set_setting("solution_arrow_style", self.combo_sol_arrow_style.currentData() or "lichess")
        self._apply_solution_arrow_settings()

    def on_solution_arrow_thickness_changed(self, value: int):
        val = max(0, min(100, int(value)))
        if hasattr(self, 'lbl_sol_arrow_thickness') and self.lbl_sol_arrow_thickness:
            self.lbl_sol_arrow_thickness.setText(f"{round(drawing_thickness_to_scale(val) * 100)}%")
        self.set_setting("solution_arrow_thickness", val)
        self._apply_solution_arrow_settings()

    def on_solution_arrow_opacity_changed(self, value: int):
        val = max(0, min(100, int(value)))
        if hasattr(self, 'lbl_sol_arrow_opacity') and self.lbl_sol_arrow_opacity:
            self.lbl_sol_arrow_opacity.setText(f"{val}%")
        self.set_setting("solution_arrow_opacity", val)
        self._apply_solution_arrow_settings()

    def on_solution_arrow_outline_toggled(self, checked: bool):
        is_on = bool(checked)
        if hasattr(self, 'slider_sol_arrow_outline_width') and self.slider_sol_arrow_outline_width:
            self.slider_sol_arrow_outline_width.setEnabled(is_on)
        if hasattr(self, 'lbl_sol_arrow_outline_width') and self.lbl_sol_arrow_outline_width:
            self.lbl_sol_arrow_outline_width.setEnabled(is_on)
        self.set_setting("solution_arrow_outline", is_on)
        self._apply_solution_arrow_settings()

    def on_solution_arrow_outline_width_changed(self, value: int):
        val = max(20, min(250, int(value)))
        if hasattr(self, 'lbl_sol_arrow_outline_width') and self.lbl_sol_arrow_outline_width:
            self.lbl_sol_arrow_outline_width.setText(f"{val}%")
        self.set_setting("solution_arrow_outline_width", val)
        self._apply_solution_arrow_settings()

    def _update_creator_move_arrow_color_button(self):
        if not hasattr(self, 'btn_cma_color') or not self.btn_cma_color:
            return
        col_hex = (getattr(self, '_creator_move_arrow_color', '#143C96') or '#143C96').upper()
        c = QColor(col_hex)
        if not c.isValid():
            c = QColor('#143C96')
            col_hex = '#143C96'
        sw_px = max(14, scale(14))
        pix = QPixmap(sw_px * 2, sw_px * 2)
        pix.fill(Qt.GlobalColor.transparent)
        pix.setDevicePixelRatio(2)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(c)
        p.setPen(QPen(QColor(15, 23, 42, 70), 1.0))
        p.drawRoundedRect(QRectF(0.5, 0.5, sw_px - 1, sw_px - 1), 3.5, 3.5)
        p.end()
        self.btn_cma_color.setIcon(QIcon(pix))
        self.btn_cma_color.setIconSize(QSize(sw_px, sw_px))
        if col_hex == "#143C96":
            label_text = tr_ui("settings.creator_move_arrows_color_royal_blue", "Königsblau")
        else:
            label_text = col_hex
        self.btn_cma_color.setText(f"  {label_text}")
        self.btn_cma_color.setToolTip(col_hex)
        self.btn_cma_color.setStyleSheet(f"""
            QPushButton {{
                background-color: #ffffff;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: {scale(6)}px;
                padding: {scale(2)}px {scale(10)}px;
                font-size: {scale(12)}px;
                font-weight: 600;
                text-align: left;
            }}
            QPushButton:hover {{
                border-color: #0f172a;
                background-color: #f8fafc;
            }}
        """)
        if hasattr(self, '_lbl_cma_legend_high_dot') and self._lbl_cma_legend_high_dot:
            self._lbl_cma_legend_high_dot.setStyleSheet(
                f"background-color: {col_hex}; border: 1px solid rgba(15, 23, 42, 0.25); border-radius: {scale(3)}px;"
            )
        if hasattr(self, '_lbl_cma_legend_low_dot') and self._lbl_cma_legend_low_dot:
            self._lbl_cma_legend_low_dot.setStyleSheet(
                f"background-color: rgba({c.red()}, {c.green()}, {c.blue()}, 0.40); border: 1px solid rgba(15, 23, 42, 0.2); border-radius: {scale(3)}px;"
            )

    def _apply_creator_move_arrow_settings(self):
        col = getattr(self, '_creator_move_arrow_color', '#143C96') or '#143C96'
        opacity = self.slider_cma_opacity.value() if hasattr(self, 'slider_cma_opacity') else 87
        thickness = self.slider_cma_thickness.value() if hasattr(self, 'slider_cma_thickness') else 50
        style = self.combo_cma_style.currentData() if hasattr(self, 'combo_cma_style') else "lichess"
        outline = self.chk_cma_outline.isChecked() if hasattr(self, 'chk_cma_outline') else True
        outline_width = self.slider_cma_outline_width.value() if hasattr(self, 'slider_cma_outline_width') else 40
        prio_mode = self.combo_cma_prio_mode.currentData() if hasattr(self, 'combo_cma_prio_mode') else "opacity"
        prio_op_str = self.slider_cma_prio_op_strength.value() if hasattr(self, 'slider_cma_prio_op_strength') else 80
        prio_thk_str = self.slider_cma_prio_thk_strength.value() if hasattr(self, 'slider_cma_prio_thk_strength') else 55

        if hasattr(self, 'creator_move_arrow_preview_widget') and self.creator_move_arrow_preview_widget:
            theme_name = self.combo_theme.currentData() if hasattr(self, 'combo_theme') else None
            self.creator_move_arrow_preview_widget.set_preview_state(
                theme_key=theme_name,
                arrow_color=col,
                arrow_opacity=opacity,
                arrow_thickness=thickness,
                arrow_style=style,
                arrow_outline=outline,
                arrow_outline_width=outline_width,
                prio_mode=prio_mode,
                prio_opacity_strength=prio_op_str,
                prio_thickness_strength=prio_thk_str,
            )

        def _push_to_window(w):
            if w and not sip.isdeleted(w):
                if hasattr(w, 'board_widget') and hasattr(w.board_widget, 'set_creator_move_arrow_style'):
                    w.board_widget.set_creator_move_arrow_style(
                        color=col,
                        opacity=opacity,
                        thickness=thickness,
                        style=style,
                        outline=outline,
                        outline_width=outline_width,
                        prio_mode=prio_mode,
                        prio_opacity_strength=prio_op_str,
                        prio_thickness_strength=prio_thk_str,
                    )
                if hasattr(w, 'update_board_arrows'):
                    w.update_board_arrows()

        _push_to_window(self.main_window)
        app = QApplication.instance()
        if app:
            for w in app.topLevelWidgets():
                try:
                    if w is not self.main_window:
                        _push_to_window(w)
                except Exception:
                    pass

    def on_creator_move_arrow_color_clicked(self):
        original_hex = getattr(self, '_creator_move_arrow_color', '#143C96') or '#143C96'
        current = QColor(original_hex)
        if not current.isValid():
            current = QColor('#143C96')
            original_hex = '#143C96'

        dlg = QColorDialog(current, self)
        dlg.setWindowTitle(tr_ui("settings.solution_arrow_color_dlg_title", "Pfeilfarbe auswählen"))
        dlg.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog, True)

        def _on_live_color(col: QColor):
            if col.isValid():
                self._creator_move_arrow_color = col.name().upper()
                self._update_creator_move_arrow_color_button()
                self._apply_creator_move_arrow_settings()

        dlg.currentColorChanged.connect(_on_live_color)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selectedColor().isValid():
            self._creator_move_arrow_color = dlg.selectedColor().name().upper()
            self.set_setting("creator_move_arrow_color", self._creator_move_arrow_color)
            self._update_creator_move_arrow_color_button()
            self._apply_creator_move_arrow_settings()
        else:
            self._creator_move_arrow_color = original_hex
            self._update_creator_move_arrow_color_button()
            self._apply_creator_move_arrow_settings()

    def on_creator_move_arrow_reset(self):
        """Resets all Creator move arrow settings to defaults."""
        self._creator_move_arrow_color = "#143C96"
        self.set_setting("creator_move_arrow_color", "#143C96")
        self.set_setting("creator_move_arrow_prio_mode", "opacity")
        self.set_setting("creator_move_arrow_prio_opacity_strength", 80)
        self.set_setting("creator_move_arrow_prio_thickness_strength", 55)
        self.set_setting("creator_move_arrow_style", "lichess")
        self.set_setting("creator_move_arrow_thickness", 50)
        self.set_setting("creator_move_arrow_opacity", 87)
        self.set_setting("creator_move_arrow_outline", True)
        self.set_setting("creator_move_arrow_outline_width", 40)
        self._update_creator_move_arrow_color_button()
        if hasattr(self, 'combo_cma_prio_mode') and self.combo_cma_prio_mode:
            idx_pm = self.combo_cma_prio_mode.findData("opacity")
            if idx_pm >= 0:
                self.combo_cma_prio_mode.blockSignals(True)
                self.combo_cma_prio_mode.setCurrentIndex(idx_pm)
                self.combo_cma_prio_mode.blockSignals(False)
        if hasattr(self, 'slider_cma_prio_op_strength') and self.slider_cma_prio_op_strength:
            self.slider_cma_prio_op_strength.blockSignals(True)
            self.slider_cma_prio_op_strength.setValue(80)
            self.slider_cma_prio_op_strength.blockSignals(False)
        if hasattr(self, 'lbl_cma_prio_op_strength') and self.lbl_cma_prio_op_strength:
            self.lbl_cma_prio_op_strength.setText("80%")
        if hasattr(self, 'row_cma_prio_op_strength') and self.row_cma_prio_op_strength:
            self.row_cma_prio_op_strength.setVisible(True)
        if hasattr(self, 'slider_cma_prio_thk_strength') and self.slider_cma_prio_thk_strength:
            self.slider_cma_prio_thk_strength.blockSignals(True)
            self.slider_cma_prio_thk_strength.setValue(55)
            self.slider_cma_prio_thk_strength.blockSignals(False)
        if hasattr(self, 'lbl_cma_prio_thk_strength') and self.lbl_cma_prio_thk_strength:
            self.lbl_cma_prio_thk_strength.setText("55%")
        if hasattr(self, 'row_cma_prio_thk_strength') and self.row_cma_prio_thk_strength:
            self.row_cma_prio_thk_strength.setVisible(False)
        if hasattr(self, 'combo_cma_style') and self.combo_cma_style:
            idx_st = self.combo_cma_style.findData("lichess")
            if idx_st >= 0:
                self.combo_cma_style.blockSignals(True)
                self.combo_cma_style.setCurrentIndex(idx_st)
                self.combo_cma_style.blockSignals(False)
        if hasattr(self, 'slider_cma_thickness') and self.slider_cma_thickness:
            self.slider_cma_thickness.blockSignals(True)
            self.slider_cma_thickness.setValue(50)
            self.slider_cma_thickness.blockSignals(False)
        if hasattr(self, 'lbl_cma_thickness') and self.lbl_cma_thickness:
            self.lbl_cma_thickness.setText("100%")
        if hasattr(self, 'slider_cma_opacity') and self.slider_cma_opacity:
            self.slider_cma_opacity.blockSignals(True)
            self.slider_cma_opacity.setValue(87)
            self.slider_cma_opacity.blockSignals(False)
        if hasattr(self, 'lbl_cma_opacity') and self.lbl_cma_opacity:
            self.lbl_cma_opacity.setText("87%")
        if hasattr(self, 'chk_cma_outline') and self.chk_cma_outline:
            self.chk_cma_outline.blockSignals(True)
            self.chk_cma_outline.setChecked(True)
            self.chk_cma_outline.blockSignals(False)
        if hasattr(self, 'slider_cma_outline_width') and self.slider_cma_outline_width:
            self.slider_cma_outline_width.blockSignals(True)
            self.slider_cma_outline_width.setValue(40)
            self.slider_cma_outline_width.setEnabled(True)
            self.slider_cma_outline_width.blockSignals(False)
        if hasattr(self, 'lbl_cma_outline_width') and self.lbl_cma_outline_width:
            self.lbl_cma_outline_width.setText("40%")
            self.lbl_cma_outline_width.setEnabled(True)
        self._apply_creator_move_arrow_settings()

    def on_creator_move_arrow_prio_mode_changed(self, *args):
        mode = self.combo_cma_prio_mode.currentData() if hasattr(self, 'combo_cma_prio_mode') else "opacity"
        mode = mode or "opacity"
        if hasattr(self, 'row_cma_prio_op_strength') and self.row_cma_prio_op_strength:
            self.row_cma_prio_op_strength.setVisible(mode in ("opacity", "both"))
        if hasattr(self, 'row_cma_prio_thk_strength') and self.row_cma_prio_thk_strength:
            self.row_cma_prio_thk_strength.setVisible(mode in ("thickness", "both"))
        self.set_setting("creator_move_arrow_prio_mode", mode)
        self._apply_creator_move_arrow_settings()

    def on_creator_move_arrow_prio_opacity_strength_changed(self, value: int):
        val = max(10, min(100, int(value)))
        if hasattr(self, 'lbl_cma_prio_op_strength') and self.lbl_cma_prio_op_strength:
            self.lbl_cma_prio_op_strength.setText(f"{val}%")
        self.set_setting("creator_move_arrow_prio_opacity_strength", val)
        self._apply_creator_move_arrow_settings()

    def on_creator_move_arrow_prio_thickness_strength_changed(self, value: int):
        val = max(10, min(100, int(value)))
        if hasattr(self, 'lbl_cma_prio_thk_strength') and self.lbl_cma_prio_thk_strength:
            self.lbl_cma_prio_thk_strength.setText(f"{val}%")
        self.set_setting("creator_move_arrow_prio_thickness_strength", val)
        self._apply_creator_move_arrow_settings()

    def on_creator_move_arrow_style_changed(self, *args):
        if hasattr(self, 'combo_cma_style'):
            self.set_setting("creator_move_arrow_style", self.combo_cma_style.currentData() or "lichess")
        self._apply_creator_move_arrow_settings()

    def on_creator_move_arrow_thickness_changed(self, value: int):
        val = max(0, min(100, int(value)))
        if hasattr(self, 'lbl_cma_thickness') and self.lbl_cma_thickness:
            self.lbl_cma_thickness.setText(f"{round(drawing_thickness_to_scale(val) * 100)}%")
        self.set_setting("creator_move_arrow_thickness", val)
        self._apply_creator_move_arrow_settings()

    def on_creator_move_arrow_opacity_changed(self, value: int):
        val = max(10, min(100, int(value)))
        if hasattr(self, 'lbl_cma_opacity') and self.lbl_cma_opacity:
            self.lbl_cma_opacity.setText(f"{val}%")
        self.set_setting("creator_move_arrow_opacity", val)
        self._apply_creator_move_arrow_settings()

    def on_creator_move_arrow_outline_toggled(self, checked: bool):
        is_on = bool(checked)
        if hasattr(self, 'slider_cma_outline_width') and self.slider_cma_outline_width:
            self.slider_cma_outline_width.setEnabled(is_on)
        if hasattr(self, 'lbl_cma_outline_width') and self.lbl_cma_outline_width:
            self.lbl_cma_outline_width.setEnabled(is_on)
        self.set_setting("creator_move_arrow_outline", is_on)
        self._apply_creator_move_arrow_settings()

    def on_creator_move_arrow_outline_width_changed(self, value: int):
        val = max(20, min(250, int(value)))
        if hasattr(self, 'lbl_cma_outline_width') and self.lbl_cma_outline_width:
            self.lbl_cma_outline_width.setText(f"{val}%")
        self.set_setting("creator_move_arrow_outline_width", val)
        self._apply_creator_move_arrow_settings()

    def _refresh_custom_drawing_color_buttons(self):
        if not hasattr(self, '_custom_drawing_color_buttons'):
            return
        custom = getattr(self, '_drawing_custom_colors', None) or dict(DRAWING_PALETTES["modern"])
        sw_px = max(12, scale(12))
        for col_key, (btn, slot_name) in self._custom_drawing_color_buttons.items():
            hex_col = custom.get(col_key, DRAWING_PALETTES["modern"][col_key])
            c = QColor(hex_col)
            if not c.isValid():
                c = QColor(DRAWING_PALETTES["modern"][col_key])
                hex_col = c.name().upper()
            pix = QPixmap(sw_px * 2, sw_px * 2)
            pix.fill(Qt.GlobalColor.transparent)
            pix.setDevicePixelRatio(2)
            p = QPainter(pix)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setBrush(c)
            p.setPen(QPen(QColor(15, 23, 42, 70), 1.0))
            p.drawRoundedRect(QRectF(0.5, 0.5, sw_px - 1, sw_px - 1), 3.0, 3.0)
            p.end()
            btn.setIcon(QIcon(pix))
            btn.setIconSize(QSize(sw_px, sw_px))
            btn.setText(f" {slot_name}")
            btn.setToolTip(hex_col)
            btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: #ffffff;
                    color: #0f172a;
                    border: 1px solid #cbd5e1;
                    border-radius: {scale(6)}px;
                    padding: {scale(2)}px {scale(10)}px;
                    font-size: {scale(11)}px;
                    font-weight: 600;
                }}
                QPushButton:hover {{
                    background-color: #f1f5f9;
                    border-color: #64748b;
                }}
            """)

    def on_custom_drawing_color_clicked(self, col_key: str):
        custom = getattr(self, '_drawing_custom_colors', None)
        if not isinstance(custom, dict):
            custom = dict(DRAWING_PALETTES["modern"])
            self._drawing_custom_colors = custom
        original_hex = custom.get(col_key, DRAWING_PALETTES["modern"][col_key])
        current = QColor(original_hex)
        if not current.isValid():
            current = QColor(DRAWING_PALETTES["modern"][col_key])

        dlg = QColorDialog(current, self)
        dlg.setWindowTitle(tr_ui("settings.solution_arrow_color_dlg_title", "Pfeilfarbe auswählen"))
        dlg.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog, True)

        def _on_live_color(col: QColor):
            if col.isValid():
                self._drawing_custom_colors[col_key] = col.name().upper()
                self._refresh_custom_drawing_color_buttons()
                self._apply_drawing_style_settings()

        dlg.currentColorChanged.connect(_on_live_color)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selectedColor().isValid():
            self._drawing_custom_colors[col_key] = dlg.selectedColor().name().upper()
            self.set_setting("drawing_custom_colors", dict(self._drawing_custom_colors))
            self._refresh_custom_drawing_color_buttons()
            self._apply_drawing_style_settings()
        else:
            self._drawing_custom_colors[col_key] = original_hex
            self._refresh_custom_drawing_color_buttons()
            self._apply_drawing_style_settings()

    def _refresh_drawing_shortcut_legend(self):
        """Populates the drawing keybinding legend dynamically from get_drawing_keybindings() and active palette."""
        if not hasattr(self, '_drawing_shortcut_dots') or not self._drawing_shortcut_dots:
            return
        palette_name = (
            self.combo_drawing_palette.currentData()
            if hasattr(self, 'combo_drawing_palette') and self.combo_drawing_palette
            else (self.get_setting("drawing_palette", "modern") or "modern")
        )
        if palette_name == "custom":
            palette = getattr(self, '_drawing_custom_colors', None) or DRAWING_PALETTES["modern"]
        else:
            palette = DRAWING_PALETTES.get(palette_name, DRAWING_PALETTES["modern"])
        custom_bindings = self.get_setting("drawing_keybindings", None)
        bindings = get_drawing_keybindings(custom_bindings)
        lang = getattr(translator, "current_lang", None) or self.get_setting("ui_language", "de") or "de"

        for col_key, dot in self._drawing_shortcut_dots.items():
            hex_col = palette.get(col_key, "#22C55E")
            dot.setStyleSheet(
                f"background-color: {hex_col}; border: 1px solid rgba(15, 23, 42, 0.22); border-radius: {scale(3)}px;"
            )
            lbl = self._drawing_shortcut_labels.get(col_key)
            if lbl is not None:
                lbl.setText(format_drawing_shortcut(bindings.get(col_key, []), lang=lang))

    def _apply_drawing_style_settings(self):
        palette = self.combo_drawing_palette.currentData() if hasattr(self, 'combo_drawing_palette') else "modern"
        custom_cols = getattr(self, '_drawing_custom_colors', None)
        hl_style = self.combo_drawing_hl_style.currentData() if hasattr(self, 'combo_drawing_hl_style') else "frame"
        frame_fill = self.chk_drawing_frame_fill.isChecked() if hasattr(self, 'chk_drawing_frame_fill') else False
        frame_fill_op = self.slider_drawing_frame_fill_op.value() if hasattr(self, 'slider_drawing_frame_fill_op') else 15
        thickness = self.slider_drawing_thickness.value() if hasattr(self, 'slider_drawing_thickness') else 7
        arr_style = self.combo_drawing_arrow_style.currentData() if hasattr(self, 'combo_drawing_arrow_style') else "lichess"
        arr_op = self.slider_drawing_arrow_op.value() if hasattr(self, 'slider_drawing_arrow_op') else 100
        hl_op = self.slider_drawing_hl_op.value() if hasattr(self, 'slider_drawing_hl_op') else 100

        if hasattr(self, 'w_custom_drawing_colors') and self.w_custom_drawing_colors:
            self.w_custom_drawing_colors.setVisible(palette == "custom")
        if hasattr(self, 'row_drawing_frame_fill') and self.row_drawing_frame_fill:
            self.row_drawing_frame_fill.setVisible(hl_style == "frame")
        self._refresh_drawing_shortcut_legend()
        if hasattr(self, '_lbl_legend_creator_dot') and self._lbl_legend_creator_dot:
            creator_green_hex = (
                (custom_cols or DRAWING_PALETTES["modern"]).get("green", "#22C55E")
                if palette == "custom"
                else DRAWING_PALETTES.get(palette, DRAWING_PALETTES["modern"]).get("green", "#22C55E")
            )
            self._lbl_legend_creator_dot.setStyleSheet(
                f"background-color: {creator_green_hex}; border: 1px solid rgba(15, 23, 42, 0.2); border-radius: {scale(3)}px;"
            )
        if hasattr(self, 'solution_arrow_preview_widget') and self.solution_arrow_preview_widget:
            self.solution_arrow_preview_widget.set_preview_state(
                creator_palette=palette,
                creator_custom_colors=custom_cols,
                creator_arrow_opacity=arr_op,
                creator_arrow_thickness=thickness,
                creator_arrow_style=arr_style,
            )
        if hasattr(self, 'creator_drawings_preview_widget') and self.creator_drawings_preview_widget:
            theme_name = self.combo_theme.currentData() if hasattr(self, 'combo_theme') else None
            self.creator_drawings_preview_widget.set_preview_state(
                theme_key=theme_name,
                palette=palette,
                custom_colors=custom_cols,
                highlight_style=hl_style,
                frame_fill_enabled=frame_fill,
                frame_fill_opacity=frame_fill_op,
                arrow_opacity=arr_op,
                highlight_opacity=hl_op,
                arrow_thickness=thickness,
                arrow_style=arr_style,
            )
        if self.main_window and hasattr(self.main_window, 'board_widget') and hasattr(self.main_window.board_widget, 'set_drawing_style'):
            self.main_window.board_widget.set_drawing_style(
                palette=palette,
                custom_colors=custom_cols,
                highlight_style=hl_style,
                frame_fill_enabled=frame_fill,
                frame_fill_opacity=frame_fill_op,
                arrow_opacity=arr_op,
                highlight_opacity=hl_op,
                arrow_thickness=thickness,
                arrow_style=arr_style,
            )
        app = QApplication.instance()
        if app:
            for w in app.topLevelWidgets():
                try:
                    if not sip.isdeleted(w) and hasattr(w, 'board_widget') and hasattr(w.board_widget, 'set_drawing_style'):
                        w.board_widget.set_drawing_style(
                            palette=palette,
                            custom_colors=custom_cols,
                            highlight_style=hl_style,
                            frame_fill_enabled=frame_fill,
                            frame_fill_opacity=frame_fill_op,
                            arrow_opacity=arr_op,
                            highlight_opacity=hl_op,
                            arrow_thickness=thickness,
                            arrow_style=arr_style,
                        )
                except Exception:
                    pass

    def on_drawing_frame_fill_toggled(self, checked: bool):
        enabled = bool(checked)
        if hasattr(self, 'slider_drawing_frame_fill_op') and self.slider_drawing_frame_fill_op:
            self.slider_drawing_frame_fill_op.setEnabled(enabled)
        if hasattr(self, 'lbl_drawing_frame_fill_op') and self.lbl_drawing_frame_fill_op:
            self.lbl_drawing_frame_fill_op.setEnabled(enabled)
        self.set_setting("drawing_frame_fill_enabled", enabled)
        self._apply_drawing_style_settings()

    def on_drawing_frame_fill_opacity_changed(self, value: int):
        val = max(0, min(100, int(value)))
        if hasattr(self, 'lbl_drawing_frame_fill_op') and self.lbl_drawing_frame_fill_op:
            self.lbl_drawing_frame_fill_op.setText(f"{val}%")
        self.set_setting("drawing_frame_fill_opacity", val)
        self._apply_drawing_style_settings()

    def on_drawing_style_changed(self, *args):
        if hasattr(self, 'combo_drawing_palette'):
            self.set_setting("drawing_palette", self.combo_drawing_palette.currentData() or "modern")
        if hasattr(self, 'combo_drawing_hl_style'):
            self.set_setting("drawing_highlight_style", self.combo_drawing_hl_style.currentData() or "frame")
        if hasattr(self, 'combo_drawing_arrow_style'):
            self.set_setting("drawing_arrow_style", self.combo_drawing_arrow_style.currentData() or "lichess")
        self._apply_drawing_style_settings()

    def on_drawing_thickness_changed(self, value: int):
        val = max(0, min(100, int(value)))
        if hasattr(self, 'lbl_drawing_thickness') and self.lbl_drawing_thickness:
            self.lbl_drawing_thickness.setText(f"{round(drawing_thickness_to_scale(val) * 100)}%")
        self.set_setting("drawing_arrow_thickness", val)
        self._apply_drawing_style_settings()

    def on_drawing_arrow_opacity_changed(self, value: int):
        val = max(20, min(100, int(value)))
        if hasattr(self, 'lbl_drawing_arrow_op') and self.lbl_drawing_arrow_op:
            self.lbl_drawing_arrow_op.setText(f"{val}%")
        self.set_setting("drawing_arrow_opacity", val)
        self._apply_drawing_style_settings()

    def on_drawing_hl_opacity_changed(self, value: int):
        val = max(20, min(100, int(value)))
        if hasattr(self, 'lbl_drawing_hl_op') and self.lbl_drawing_hl_op:
            self.lbl_drawing_hl_op.setText(f"{val}%")
        self.set_setting("drawing_highlight_opacity", val)
        self._apply_drawing_style_settings()

    def on_drawing_visibility_changed(self, *args):
        if hasattr(self, 'chk_drawings_learn_new'):
            self.set_setting("show_drawings_learn_new", bool(self.chk_drawings_learn_new.isChecked()))
        if hasattr(self, 'chk_drawings_review_end'):
            self.set_setting("show_drawings_review_end", bool(self.chk_drawings_review_end.isChecked()))

    def on_drawing_style_reset(self):
        """Resets all Creator drawing appearance & visibility settings to defaults."""
        self._drawing_custom_colors = dict(DRAWING_PALETTES["modern"])
        defaults = {
            "drawing_palette": "modern",
            "drawing_custom_colors": dict(DRAWING_PALETTES["modern"]),
            "drawing_highlight_style": "frame",
            "drawing_frame_fill_enabled": False,
            "drawing_frame_fill_opacity": 15,
            "drawing_arrow_style": "lichess",
            "drawing_arrow_thickness": 7,
            "drawing_arrow_opacity": 100,
            "drawing_highlight_opacity": 100,
            "show_drawings_learn_new": True,
            "show_drawings_review_end": True,
        }
        for k, v in defaults.items():
            self.set_setting(k, v)
        for combo, val in [
            (self.combo_drawing_palette, "modern"),
            (self.combo_drawing_hl_style, "frame"),
            (self.combo_drawing_arrow_style, "lichess"),
        ]:
            idx = combo.findData(val)
            if idx >= 0:
                combo.blockSignals(True)
                combo.setCurrentIndex(idx)
                combo.blockSignals(False)
        self._refresh_custom_drawing_color_buttons()
        if hasattr(self, 'chk_drawing_frame_fill'):
            self.chk_drawing_frame_fill.blockSignals(True)
            self.chk_drawing_frame_fill.setChecked(False)
            self.chk_drawing_frame_fill.blockSignals(False)
            self.slider_drawing_frame_fill_op.blockSignals(True)
            self.slider_drawing_frame_fill_op.setValue(15)
            self.slider_drawing_frame_fill_op.setEnabled(False)
            self.slider_drawing_frame_fill_op.blockSignals(False)
            self.lbl_drawing_frame_fill_op.setText("15%")
            self.lbl_drawing_frame_fill_op.setEnabled(False)
        self.slider_drawing_thickness.blockSignals(True)
        self.slider_drawing_thickness.setValue(7)
        self.slider_drawing_thickness.blockSignals(False)
        self.lbl_drawing_thickness.setText("70%")
        self.slider_drawing_arrow_op.blockSignals(True)
        self.slider_drawing_arrow_op.setValue(100)
        self.slider_drawing_arrow_op.blockSignals(False)
        self.lbl_drawing_arrow_op.setText("100%")
        self.slider_drawing_hl_op.blockSignals(True)
        self.slider_drawing_hl_op.setValue(100)
        self.slider_drawing_hl_op.blockSignals(False)
        self.lbl_drawing_hl_op.setText("100%")
        self.chk_drawings_learn_new.blockSignals(True)
        self.chk_drawings_learn_new.setChecked(True)
        self.chk_drawings_learn_new.blockSignals(False)
        self.chk_drawings_review_end.blockSignals(True)
        self.chk_drawings_review_end.setChecked(True)
        self.chk_drawings_review_end.blockSignals(False)
        self._apply_drawing_style_settings()

    def on_volume_changed(self, value):
        self.lbl_volume.setText(f"{value}%")
        self.set_setting("master_volume", value)
        if self.main_window and hasattr(self.main_window, 'set_master_volume'):
            self.main_window.set_master_volume(value)
        elif self.main_window and hasattr(self.main_window, 'sounds'):
            gain = volume_percent_to_gain(value)
            for s in self.main_window.sounds.values():
                s.setVolume(gain)

    def on_volume_slider_released(self):
        if not hasattr(self, 'volume_slider') or self.volume_slider.value() <= 0:
            return
        if self.main_window and hasattr(self.main_window, 'play_sound'):
            try:
                self.main_window.play_sound("move")
            except Exception:
                pass

    def on_notation_language_changed(self, *args):
        lang = self.combo_notation.currentData()
        self.set_setting("notation_language", lang)
        if self.main_window and hasattr(self.main_window, "update_notation_display"):
            self.main_window.update_notation_display()
        for w in QApplication.instance().topLevelWidgets():
            try:
                if hasattr(w, "update_ui_from_fen") and not sip.isdeleted(w):
                    w.update_ui_from_fen()
            except Exception: pass

    def on_ui_language_changed(self, *args):
        new_lang = self.combo_ui_lang.currentData()
        curr_lang = self.get_setting("ui_language", "de")
        if not new_lang or new_lang == curr_lang:
            return

        title = tr_ui("settings.lang_change_title", "Sprachwechsel")
        msg = tr_ui("settings.lang_change_restart_prompt", "Das Ändern der Sprache erfordert einen Neustart des Programms. Möchtest du die Sprache jetzt ändern und das Programm neu starten?")

        reply = QMessageBox.question(
            self,
            title,
            msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes
        )

        if reply == QMessageBox.StandardButton.Yes:
            self.set_setting("ui_language", new_lang)
            try:
                import os
                import json
                from opening_fenix.core.data_tools import get_user_dir
                config_path = os.path.join(get_user_dir(), "config.json")
                config = {}
                if os.path.exists(config_path):
                    with open(config_path, "r", encoding="utf-8") as f:
                        config = json.load(f)
                config["ui_language"] = new_lang
                with open(config_path, "w", encoding="utf-8") as f:
                    json.dump(config, f, indent=4)
            except Exception as e:
                logger.error(f"Failed to update ui_language in config.json: {e}")

            self.restart_application()
        else:
            self.combo_ui_lang.blockSignals(True)
            idx = self.combo_ui_lang.findData(curr_lang)
            if idx >= 0:
                self.combo_ui_lang.setCurrentIndex(idx)
            self.combo_ui_lang.blockSignals(False)

    def restart_application(self):
        """
        Restarts the application cleanly.
        Flags main.py to relaunch AFTER DB cleanup, shutdown cloud push, and session lock release
        so the new instance never races against the closing instance.
        """
        from opening_fenix.core.utils import request_app_restart
        from opening_fenix.gui.native_close_filter import close_all_windows_and_quit
        request_app_restart(True)
        close_all_windows_and_quit()

    def save_creator_tab_settings(self):
        active = []
        if self.chk_details.isChecked(): active.append("DETAILS")
        if self.chk_analysis.isChecked(): active.append("ANALYSIS")
        if self.chk_transpositions.isChecked(): active.append("TRANSPOSITIONS")
        if self.chk_holes.isChecked(): active.append("HOLES")
        if self.chk_kontrolle.isChecked(): active.append("KONTROLLE")
        cfg = self.get_config()
        cfg["creator_active_tabs"] = active
        self.save_config()
        if self.main_window and hasattr(self.main_window, 'apply_tab_visibility'):
            self.main_window.apply_tab_visibility()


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
