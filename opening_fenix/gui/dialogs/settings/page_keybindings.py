"""Keybindings & Shortcuts settings page mixin for UnifiedSettingsDialog."""

from typing import Dict

from PyQt6 import sip
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from opening_fenix.core.keybindings import (
    DEFAULT_DRAWING_KEYBINDINGS,
    DEFAULT_KEYBINDINGS,
    DRAWING_COLOR_SLOTS,
    DRAWING_KEYBINDING_PRESETS,
    SHORTCUT_SPEC_MAP,
    SHORTCUT_SPECS,
    VALID_DRAWING_MODIFIERS,
    detect_drawing_binding_conflicts,
    detect_drawing_preset,
    detect_keybinding_conflicts,
    format_drawing_shortcut,
    format_key_sequence_display,
    get_drawing_keybindings,
    get_keybindings,
    normalize_key_sequence_str,
)
from opening_fenix.core.translation import tr_ui, tr_widget, translator
from opening_fenix.gui.scaling import scale
from opening_fenix.gui.widgets.board_widget import DRAWING_PALETTES
from opening_fenix.gui.widgets.common import key_event_to_sequence_str
from opening_fenix.gui.widgets.controls import NoWheelComboBox


class ShortcutCaptureButton(QPushButton):
    """Click-to-record button that captures a portable Qt key sequence string."""

    shortcut_changed = pyqtSignal(str)

    def __init__(self, sequence: str = "", parent=None):
        super().__init__(parent)
        self._sequence = normalize_key_sequence_str(sequence)
        self._recording = False
        self._conflict = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumWidth(scale(136))
        self.setFixedHeight(scale(30))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clicked.connect(self._toggle_recording)
        self._update_appearance()

    def sequence(self) -> str:
        return self._sequence

    def set_sequence(self, seq: str) -> None:
        self._sequence = normalize_key_sequence_str(seq)
        if self._recording:
            self._recording = False
        self._update_appearance()

    def set_conflict(self, is_conflict: bool, tooltip: str = "") -> None:
        self._conflict = bool(is_conflict)
        self.setToolTip(tooltip or "")
        self._update_appearance()

    def _toggle_recording(self) -> None:
        self._recording = not self._recording
        self._update_appearance()
        if self._recording:
            self.setFocus()

    def _update_appearance(self) -> None:
        lang = getattr(translator, "current_lang", "de")
        if self._recording:
            self.setText(tr_ui("keybindings.press_key", "Taste drücken..."))
            self.setStyleSheet(
                f"QPushButton {{ background-color: #eff6ff; color: #1d4ed8; "
                f"border: 1.5px solid #2563eb; border-radius: {scale(6)}px; "
                f"font-weight: 700; font-size: {scale(12)}px; padding: 0 {scale(10)}px; }}"
            )
            return

        if self._sequence:
            self.setText(format_key_sequence_display(self._sequence, lang=lang))
            text_color = "#b45309" if self._conflict else "#0f172a"
            bg = "#fffbeb" if self._conflict else "#ffffff"
            border = "#d97706" if self._conflict else "#cbd5e1"
            self.setStyleSheet(
                f"QPushButton {{ background-color: {bg}; color: {text_color}; "
                f"border: 1.5px solid {border}; border-radius: {scale(6)}px; "
                f"font-weight: 600; font-size: {scale(12)}px; padding: 0 {scale(10)}px; }}"
                f"QPushButton:hover {{ border-color: #0f172a; background-color: #f8fafc; }}"
            )
        else:
            self.setText(tr_ui("keybindings.unbound", "Nicht belegt"))
            self.setStyleSheet(
                f"QPushButton {{ background-color: #f8fafc; color: #94a3b8; "
                f"border: 1px dashed #cbd5e1; border-radius: {scale(6)}px; "
                f"font-style: italic; font-size: {scale(11)}px; padding: 0 {scale(10)}px; }}"
                f"QPushButton:hover {{ border-color: #64748b; color: #475569; }}"
            )

    def keyPressEvent(self, event) -> None:
        if not self._recording:
            super().keyPressEvent(event)
            return

        key = event.key()
        mods = event.modifiers() if hasattr(event, "modifiers") else Qt.KeyboardModifier.NoModifier
        has_mods = bool(
            mods
            & (
                Qt.KeyboardModifier.ControlModifier
                | Qt.KeyboardModifier.AltModifier
                | Qt.KeyboardModifier.ShiftModifier
            )
        )
        # Bare Esc cancels recording without modifying the current binding
        if key == Qt.Key.Key_Escape and not has_mods:
            self._recording = False
            self._update_appearance()
            event.accept()
            return

        seq = key_event_to_sequence_str(event)
        if not seq:
            # Bare modifier key pressed; keep waiting
            event.accept()
            return

        self._sequence = seq
        self._recording = False
        self._update_appearance()
        self.shortcut_changed.emit(seq)
        event.accept()

    def focusOutEvent(self, event) -> None:
        if self._recording:
            self._recording = False
            self._update_appearance()
        super().focusOutEvent(event)


class KeybindingsPageMixin:
    """Mixin providing the 'Keybindings & Shortcuts' page for UnifiedSettingsDialog."""

    def init_page_keybindings(self, page):
        layout = QVBoxLayout(page)
        layout.setSpacing(scale(18))
        layout.setContentsMargins(scale(28), scale(22), scale(28), scale(24))

        # Header row with Reset All button
        hdr_row = QHBoxLayout()
        hdr_row.setContentsMargins(0, 0, 0, 0)
        hdr_row.setSpacing(scale(12))
        hdr_row.addWidget(
            self._make_page_header(
                tr_ui("settings.nav_keybindings", "⌨️ Tastenkürzel & Steuerung"),
                tr_ui(
                    "keybindings.page_sub",
                    "Passe die Tasten für Brettzeichnungen, den Trainer und den Repertoire Creator nach deinen Vorlieben an.",
                ),
            ),
            1,
        )

        self.btn_kb_reset_all = QPushButton(tr_widget("keybindings.reset_all", "↺ Alle zurücksetzen"))
        self.btn_kb_reset_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_kb_reset_all.clicked.connect(self._on_kb_reset_all_clicked)
        hdr_row.addWidget(self.btn_kb_reset_all, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(hdr_row)

        # ── Card 1: Board Drawings (Right-Click + Modifier) ─────────────────
        g_draw = QGroupBox(tr_widget("keybindings.sec_drawings", "🎨 Brettzeichnungen (Rechtsklick + Taste)"))
        v_draw = QVBoxLayout(g_draw)
        v_draw.setSpacing(0)

        self.combo_drawing_kb_preset = NoWheelComboBox()
        self.combo_drawing_kb_preset.setMinimumWidth(scale(210))
        self.combo_drawing_kb_preset.addItem(
            tr_ui("keybindings.preset_chessbase", "ChessBase / Standard"), "chessbase"
        )
        self.combo_drawing_kb_preset.addItem(
            tr_ui("keybindings.preset_lichess", "Lichess"), "lichess"
        )
        self.combo_drawing_kb_preset.addItem(
            tr_ui("keybindings.preset_custom", "Benutzerdefiniert"), "custom"
        )
        self.combo_drawing_kb_preset.currentIndexChanged.connect(self._on_drawing_kb_preset_changed)

        v_draw.addWidget(
            self._make_hairline_row(
                tr_ui("keybindings.preset_label", "Vorlage:"),
                tr_ui(
                    "keybindings.preset_sub",
                    "Wähle ein bekanntes Farb-Schema oder stelle die Modifikator-Tasten einzeln ein.",
                ),
                self.combo_drawing_kb_preset,
            )
        )

        self._kb_drawing_checks: Dict[str, Dict[str, QCheckBox]] = {}
        self._kb_drawing_badges: Dict[str, QLabel] = {}
        self._kb_drawing_dots: Dict[str, QLabel] = {}

        color_labels = {
            "green": tr_ui("keybindings.color_green", "Grün"),
            "red": tr_ui("keybindings.color_red", "Rot"),
            "yellow": tr_ui("keybindings.color_yellow", "Gelb"),
            "blue": tr_ui("keybindings.color_blue", "Blau"),
            "orange": tr_ui("keybindings.color_orange", "Orange"),
        }

        lang = getattr(translator, "current_lang", "de")
        is_de = str(lang or "de").lower().startswith("de")
        mod_labels = {
            "Ctrl": "Strg" if is_de else "Ctrl",
            "Alt": "Alt",
            "Shift": "Shift",
        }

        for idx, slot in enumerate(DRAWING_COLOR_SLOTS):
            ctrl_box = QWidget()
            ctrl_box.setObjectName(f"KbDrawRow_{slot}")
            h_ctrl = QHBoxLayout(ctrl_box)
            h_ctrl.setContentsMargins(0, 0, 0, 0)
            h_ctrl.setSpacing(scale(10))

            checks = {}
            for mod in VALID_DRAWING_MODIFIERS:
                cb = QCheckBox(mod_labels[mod])
                cb.toggled.connect(lambda _checked, s=slot: self._on_drawing_kb_checkbox_changed(s))
                h_ctrl.addWidget(cb)
                checks[mod] = cb
            self._kb_drawing_checks[slot] = checks

            lbl_badge = QLabel()
            lbl_badge.setMinimumWidth(scale(150))
            lbl_badge.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            lbl_badge.setStyleSheet(
                f"color: #475569; font-size: {scale(11)}px; font-weight: 600; "
                f"background-color: #f1f5f9; border: 1px solid #e2e8f0; "
                f"border-radius: {scale(6)}px; padding: {scale(3)}px {scale(8)}px;"
            )
            h_ctrl.addWidget(lbl_badge)
            self._kb_drawing_badges[slot] = lbl_badge

            lbl_dot = QLabel()
            lbl_dot.setFixedSize(scale(14), scale(14))
            self._kb_drawing_dots[slot] = lbl_dot

            lbl_name = QWidget()
            lbl_name.setObjectName(f"KbDrawName_{slot}")
            h_name = QHBoxLayout(lbl_name)
            h_name.setContentsMargins(0, 0, 0, 0)
            h_name.setSpacing(scale(8))
            h_name.addWidget(lbl_dot)
            t_lbl = QLabel(color_labels[slot])
            t_lbl.setStyleSheet(f"font-weight: 600; color: #0f172a; font-size: {scale(13)}px;")
            h_name.addWidget(t_lbl)
            h_name.addStretch()

            row = QWidget()
            row.setObjectName(f"KbHairline_{slot}")
            h_row = QHBoxLayout(row)
            h_row.setContentsMargins(scale(4), scale(9), scale(4), scale(9))
            h_row.setSpacing(scale(12))
            h_row.addWidget(lbl_name, 1)
            h_row.addWidget(ctrl_box, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if idx < len(DRAWING_COLOR_SLOTS) - 1:
                row.setStyleSheet(f"#KbHairline_{slot} {{ border-bottom: 1px solid #f1f5f9; }}")
            v_draw.addWidget(row)

        self.lbl_drawing_kb_conflict = QLabel()
        self.lbl_drawing_kb_conflict.setWordWrap(True)
        self.lbl_drawing_kb_conflict.setStyleSheet(
            f"color: #b45309; background-color: #fffbeb; border: 1px solid #fcd34d; "
            f"border-radius: {scale(8)}px; padding: {scale(8)}px {scale(12)}px; "
            f"font-size: {scale(12)}px; font-weight: 600; margin-top: {scale(8)}px;"
        )
        self.lbl_drawing_kb_conflict.setVisible(False)
        v_draw.addWidget(self.lbl_drawing_kb_conflict)
        layout.addWidget(g_draw)

        # ── Action Conflict Banner ──────────────────────────────────────────
        self.lbl_action_kb_conflict = QLabel()
        self.lbl_action_kb_conflict.setWordWrap(True)
        self.lbl_action_kb_conflict.setStyleSheet(
            f"color: #b45309; background-color: #fffbeb; border: 1px solid #fcd34d; "
            f"border-radius: {scale(8)}px; padding: {scale(8)}px {scale(12)}px; "
            f"font-size: {scale(12)}px; font-weight: 600;"
        )
        self.lbl_action_kb_conflict.setVisible(False)
        layout.addWidget(self.lbl_action_kb_conflict)

        # ── Cards 2–4: Trainer / Creator / Global Shortcuts ─────────────────
        self._kb_action_buttons: Dict[str, ShortcutCaptureButton] = {}
        scope_sections = [
            ("trainer", tr_widget("keybindings.sec_trainer", "🎯 Trainer-Tastenkürzel")),
            ("creator", tr_widget("keybindings.sec_creator", "🛠️ Creator-Tastenkürzel")),
            ("global", tr_widget("keybindings.sec_global", "🌐 Globale Tastenkürzel")),
        ]
        for scope_key, section_title in scope_sections:
            specs = [s for s in SHORTCUT_SPECS if s["scope"] == scope_key]
            group = QGroupBox(section_title)
            v_grp = QVBoxLayout(group)
            v_grp.setSpacing(0)

            for idx, spec in enumerate(specs):
                aid = spec["action_id"]
                ctrl_wrap = QWidget()
                ctrl_wrap.setObjectName(f"KbActWrap_{idx}")
                h_act = QHBoxLayout(ctrl_wrap)
                h_act.setContentsMargins(0, 0, 0, 0)
                h_act.setSpacing(scale(6))

                btn_cap = ShortcutCaptureButton(spec["default_key"])
                btn_cap.shortcut_changed.connect(lambda seq, a=aid: self._on_action_kb_changed(a, seq))
                h_act.addWidget(btn_cap)
                self._kb_action_buttons[aid] = btn_cap

                icon_btn_style = (
                    f"QPushButton {{ padding: 0px; min-width: {scale(30)}px; max-width: {scale(30)}px; "
                    f"min-height: {scale(30)}px; max-height: {scale(30)}px; "
                    f"border-radius: {scale(6)}px; font-size: {scale(14)}px; font-weight: 700; }}"
                )
                btn_clear = QPushButton("×")
                btn_clear.setFixedSize(scale(30), scale(30))
                btn_clear.setStyleSheet(icon_btn_style)
                btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_clear.setToolTip(tr_ui("keybindings.clear_tooltip", "Belegung entfernen"))
                btn_clear.clicked.connect(lambda _checked=False, a=aid: self._on_action_kb_changed(a, ""))
                h_act.addWidget(btn_clear)

                btn_reset = QPushButton("↺")
                btn_reset.setFixedSize(scale(30), scale(30))
                btn_reset.setStyleSheet(icon_btn_style)
                btn_reset.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_reset.setToolTip(tr_ui("keybindings.reset_row_tooltip", "Auf Standard zurücksetzen"))
                btn_reset.clicked.connect(
                    lambda _checked=False, a=aid: self._on_action_kb_changed(a, DEFAULT_KEYBINDINGS[a])
                )
                h_act.addWidget(btn_reset)

                v_grp.addWidget(
                    self._make_hairline_row(
                        tr_ui(spec["label_key"], spec["label_default"]),
                        tr_ui(spec["desc_key"], spec["desc_default"]),
                        ctrl_wrap,
                        is_last=(idx == len(specs) - 1),
                    )
                )

            layout.addWidget(group)

        layout.addStretch()
        self._reload_keybindings_page()

    # ─── Loading & UI Refresh ───────────────────────────────────────────────

    def _reload_keybindings_page(self) -> None:
        if not hasattr(self, "_kb_drawing_checks") or not self._kb_drawing_checks:
            return

        # 1. Refresh color swatch dots from active drawing palette
        palette_key = self.get_setting("drawing_palette", "modern") or "modern"
        custom_colors = getattr(self, "_drawing_custom_colors", None) or {}
        palette_colors = (
            custom_colors if palette_key == "custom" else DRAWING_PALETTES.get(palette_key, DRAWING_PALETTES["modern"])
        )
        for slot, dot in self._kb_drawing_dots.items():
            hex_col = palette_colors.get(slot, DRAWING_PALETTES["modern"][slot])
            dot.setStyleSheet(
                f"background-color: {hex_col}; border: 1px solid rgba(15, 23, 42, 0.25); "
                f"border-radius: {scale(7)}px;"
            )

        # 2. Load drawing modifier bindings
        draw_bindings = get_drawing_keybindings(self.get_setting("drawing_keybindings", None))
        lang = getattr(translator, "current_lang", "de")
        for slot in DRAWING_COLOR_SLOTS:
            mods = draw_bindings.get(slot, [])
            for mod, cb in self._kb_drawing_checks[slot].items():
                cb.blockSignals(True)
                cb.setChecked(mod in mods)
                cb.blockSignals(False)
            self._kb_drawing_badges[slot].setText(format_drawing_shortcut(mods, lang=lang))

        preset = detect_drawing_preset(draw_bindings)
        idx = self.combo_drawing_kb_preset.findData(preset)
        if idx >= 0:
            self.combo_drawing_kb_preset.blockSignals(True)
            self.combo_drawing_kb_preset.setCurrentIndex(idx)
            self.combo_drawing_kb_preset.blockSignals(False)

        self._update_drawing_kb_conflict_banner(draw_bindings)

        # 3. Load action shortcut bindings
        action_bindings = get_keybindings(self.get_setting("keybindings", None))
        for aid, btn in self._kb_action_buttons.items():
            btn.set_sequence(action_bindings.get(aid, ""))
        self._update_action_kb_conflict_banner(action_bindings)

    def _update_drawing_kb_conflict_banner(self, draw_bindings: dict) -> None:
        conflicts = detect_drawing_binding_conflicts(draw_bindings)
        if not conflicts:
            self.lbl_drawing_kb_conflict.setVisible(False)
            return
        color_names = {
            "green": tr_ui("keybindings.color_green", "Grün"),
            "red": tr_ui("keybindings.color_red", "Rot"),
            "yellow": tr_ui("keybindings.color_yellow", "Gelb"),
            "blue": tr_ui("keybindings.color_blue", "Blau"),
            "orange": tr_ui("keybindings.color_orange", "Orange"),
        }
        lang = getattr(translator, "current_lang", "de")
        parts = []
        for combo, slots in conflicts.items():
            label = format_drawing_shortcut(list(combo), lang=lang)
            names = ", ".join(color_names.get(s, s) for s in slots)
            parts.append(f"{label} → {names}")
        msg = tr_ui(
            "keybindings.drawing_conflict_warning",
            "Doppelbelegung bei Zeichnungen: {details}",
            details=" | ".join(parts),
        )
        self.lbl_drawing_kb_conflict.setText(f"⚠️ {msg}")
        self.lbl_drawing_kb_conflict.setVisible(True)

    def _update_action_kb_conflict_banner(self, action_bindings: dict) -> None:
        conflicts = detect_keybinding_conflicts(action_bindings)
        lang = getattr(translator, "current_lang", "de")
        for aid, btn in self._kb_action_buttons.items():
            other_ids = conflicts.get(aid, [])
            if other_ids:
                other_labels = ", ".join(
                    tr_ui(SHORTCUT_SPEC_MAP[o]["label_key"], SHORTCUT_SPEC_MAP[o]["label_default"])
                    for o in other_ids
                    if o in SHORTCUT_SPEC_MAP
                )
                tip = tr_ui(
                    "keybindings.conflict_tooltip",
                    "Konflikt mit: {others}",
                    others=other_labels,
                )
                btn.set_conflict(True, tip)
            else:
                btn.set_conflict(False, "")

        if not conflicts:
            self.lbl_action_kb_conflict.setVisible(False)
            return

        seen_keys = []
        for aid in conflicts:
            seq = action_bindings.get(aid, "")
            if seq and seq not in seen_keys:
                seen_keys.append(seq)
        formatted = ", ".join(format_key_sequence_display(s, lang=lang) for s in seen_keys)
        self.lbl_action_kb_conflict.setText(
            "⚠️ "
            + tr_ui(
                "keybindings.action_conflict_warning",
                "Doppelbelegung erkannt bei: {keys}. Bitte wähle eindeutige Tasten pro Bereich.",
                keys=formatted,
            )
        )
        self.lbl_action_kb_conflict.setVisible(True)

    # ─── Handlers & Live Propagation ────────────────────────────────────────

    def _broadcast_keybindings_reload(self, draw_bindings: dict) -> None:
        if hasattr(self, "_refresh_drawing_shortcut_legend"):
            try:
                self._refresh_drawing_shortcut_legend()
            except Exception:
                pass

        seen = set()
        targets = []
        if getattr(self, "main_window", None) is not None:
            targets.append(self.main_window)
        app = QApplication.instance()
        if app is not None:
            targets.extend(app.topLevelWidgets())

        for w in targets:
            if w is None or id(w) in seen:
                continue
            seen.add(id(w))
            try:
                if isinstance(w, sip.simplewrapper) and sip.isdeleted(w):
                    continue
                if hasattr(w, "reload_keybindings"):
                    w.reload_keybindings()
                elif hasattr(w, "board_widget") and w.board_widget and hasattr(w.board_widget, "set_drawing_keybindings"):
                    w.board_widget.set_drawing_keybindings(draw_bindings)
            except Exception:
                pass

    def _on_drawing_kb_preset_changed(self, _index: int) -> None:
        preset = self.combo_drawing_kb_preset.currentData()
        if preset not in DRAWING_KEYBINDING_PRESETS:
            return
        new_bindings = {k: list(v) for k, v in DRAWING_KEYBINDING_PRESETS[preset].items()}
        self.set_setting("drawing_keybindings", new_bindings)
        self._reload_keybindings_page()
        self._broadcast_keybindings_reload(new_bindings)

    def _on_drawing_kb_checkbox_changed(self, _slot: str) -> None:
        new_bindings = {}
        for slot in DRAWING_COLOR_SLOTS:
            new_bindings[slot] = [
                mod for mod in VALID_DRAWING_MODIFIERS if self._kb_drawing_checks[slot][mod].isChecked()
            ]
        self.set_setting("drawing_keybindings", new_bindings)
        lang = getattr(translator, "current_lang", "de")
        for slot in DRAWING_COLOR_SLOTS:
            self._kb_drawing_badges[slot].setText(format_drawing_shortcut(new_bindings[slot], lang=lang))

        preset = detect_drawing_preset(new_bindings)
        idx = self.combo_drawing_kb_preset.findData(preset)
        if idx >= 0:
            self.combo_drawing_kb_preset.blockSignals(True)
            self.combo_drawing_kb_preset.setCurrentIndex(idx)
            self.combo_drawing_kb_preset.blockSignals(False)

        self._update_drawing_kb_conflict_banner(new_bindings)
        self._broadcast_keybindings_reload(new_bindings)

    def _on_action_kb_changed(self, action_id: str, new_seq: str) -> None:
        bindings = get_keybindings(self.get_setting("keybindings", None))
        bindings[action_id] = normalize_key_sequence_str(new_seq)
        self.set_setting("keybindings", bindings)

        btn = self._kb_action_buttons.get(action_id)
        if btn is not None and btn.sequence() != bindings[action_id]:
            btn.set_sequence(bindings[action_id])

        self._update_action_kb_conflict_banner(bindings)
        draw_bindings = get_drawing_keybindings(self.get_setting("drawing_keybindings", None))
        self._broadcast_keybindings_reload(draw_bindings)

    def _on_kb_reset_all_clicked(self) -> None:
        reply = QMessageBox.question(
            self,
            tr_ui("keybindings.reset_confirm_title", "Tastenkürzel zurücksetzen"),
            tr_ui(
                "keybindings.reset_confirm_msg",
                "Möchtest du alle Tastenkürzel und Zeichnungs-Modifikatoren auf die Standardwerte zurücksetzen?",
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        default_draw = {k: list(v) for k, v in DEFAULT_DRAWING_KEYBINDINGS.items()}
        default_actions = dict(DEFAULT_KEYBINDINGS)
        self.set_setting("drawing_keybindings", default_draw)
        self.set_setting("keybindings", default_actions)
        self._reload_keybindings_page()
        self._broadcast_keybindings_reload(default_draw)
